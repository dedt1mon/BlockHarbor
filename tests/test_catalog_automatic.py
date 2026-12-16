"""Desktop one-click catalog installs and real post-crash dependency repair."""
import hashlib
import io
import json
import time
import unittest
from unittest.mock import patch
import zipfile

from launcher import build_errors, catalog_batch, missing_mods, modrinth
from launcher.build_care import BuildCare
from main import App
import test_modrinth as fx


def mod(mid, **extra):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("fabric.mod.json", json.dumps({"id": mid, "version": "2.0.0", **extra}))
    return data.getvalue()


class AutomaticCatalogTests(unittest.TestCase):
    setUp = fx.ModrinthTests.setUp
    add = fx.ModrinthTests.add
    get = fx.ModrinthTests.get

    def install(self, version=None, *, extra=(), **kwargs):
        return catalog_batch.install(
            self.store, self.pid, [{"kind": "mods", "project": "root", "version": version}, *extra],
            lambda _: None, advisory=True, publisher=BuildCare(self.store).publish_addons, **kwargs,
        )

    def bytes_for(self, r):
        return self.data[r["files"][0]["url"]]

    def change_file(self, r, raw):
        f = r["files"][0]
        self.data[f["url"]] = raw
        f.update(hashes={"sha512": hashlib.sha512(raw).hexdigest()}, size=len(raw))

    def test_declared_conflict_chooses_another_compatible_release_before_publication(self):
        self.root["dependencies"].append({"dependency_type":"incompatible","project_id":"dep"})
        self.add("root","root0","alt.jar")
        result = self.install()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["items"][0]["version"],"root0")
        self.assertEqual({p.name for p in self.mods.iterdir()}, {"alt.jar"})
        self.assertEqual(build_errors.history(self.store,self.pid)["groups"], [])

    def test_fallback_on_actual_jar_loader_mismatch(self):
        bad = io.BytesIO()
        with zipfile.ZipFile(bad,"w") as z:
            z.writestr("META-INF/mods.toml",'[[mods]]\nmodId="foo"\nversion="1"\n')
        self.change_file(self.root,bad.getvalue())
        self.add("root","good","ok.jar")
        result=self.install()
        self.assertTrue(result["ok"],result)
        self.assertEqual({p.name for p in self.mods.iterdir()},{"ok.jar"})

    def test_pinned_request_is_never_rewritten(self):
        self.add("root","alt","alternative.jar")
        self.assertTrue(self.install("root1")["ok"])
        self.assertEqual({p.name for p in self.mods.iterdir()},{"root.jar","dep.jar"})

    def test_two_roots_resolve_divergent_transitive_pins(self):
        self.root["dependencies"][0]["version_id"]="dep1"
        self.add("dep","dep2","dep2.jar")
        self.add("other","first","first.jar",deps=[("required","dep","dep2")])
        self.add("other","second","second.jar",deps=[("required","dep","dep1")])
        result=self.install(extra=[{"kind":"mods","project":"other"}])
        self.assertTrue(result["ok"],result)
        self.assertEqual({p.name for p in self.mods.iterdir()},{"root.jar","dep.jar","second.jar"})

    def test_damaged_download_does_not_retry_other_releases(self):
        self.root["files"][0]["hashes"]["sha512"]="0"*128
        self.add("root","alt","alternative.jar")
        self.assertFalse(self.install()["ok"])
        self.assertEqual(list(self.mods.iterdir()),[])

    def test_transaction_replaces_only_the_known_project_and_keeps_user_pins(self):
        old=self.mods/"old.jar"
        old.write_bytes(self.bytes_for(self.root))
        new=self.add("root","fresh","new.jar")
        care=BuildCare(self.store)
        care.pin(self.pid,"mods",["old.jar"],True)
        self.assertFalse(self.install("fresh")["ok"])
        self.assertEqual(old.read_bytes(),self.bytes_for(self.root))
        care.pin(self.pid,"mods",["old.jar"],False)
        result=self.install("fresh")
        self.assertTrue(result["ok"],result)
        self.assertFalse(old.exists())
        self.assertEqual((self.mods/"new.jar").read_bytes(),self.bytes_for(new))

    def test_already_installed_conflicting_version_is_replaced_once(self):
        (self.mods/"root.jar").write_bytes(self.bytes_for(self.root))
        self.root["dependencies"].append({"dependency_type":"incompatible","project_id":"dep"})
        alt=self.add("root","fresh","new.jar")
        result=self.install()
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["summary"]["installed"],1)
        self.assertEqual({p.name for p in self.mods.iterdir()},{"new.jar"})
        self.assertEqual((self.mods/"new.jar").read_bytes(),self.bytes_for(alt))

    def test_confirmed_jar_conflict_drops_all_unpublished_staged_files(self):
        self.change_file(self.root,mod("root",breaks={"clash":"*"}))
        (self.mods/"keep.jar").write_bytes(mod("clash"))
        self.add("root","alt","alternative.jar")
        result=self.install()
        self.assertTrue(result["ok"],result)
        self.assertEqual({p.name for p in self.mods.iterdir()},{"keep.jar","alternative.jar"})

    def test_missing_after_failure_only_repair_exact_matching_jar(self):
        self.change_file(self.dep, mod("dep"))
        (self.mods/"requires.jar").write_bytes(mod("owner",depends={"dep":"*"}))
        app=App(self.store.root)
        self.addCleanup(app.close)
        app.game_exit={"id":"failure","profile":self.pid,"checkMissing":True}
        params={"id":self.pid,"event":"failure"}
        found=app.action("missingMods",params)
        self.assertEqual([x["id"] for x in found["items"]],["dep"])
        with self.assertRaises(ValueError):
            app.action("missingMods",{**params,"event":"outdated"})
        with self.assertRaises(ValueError):
            app.action("installMissingMods",{**params,"revision":found["revision"],"url":"extra"})
        with patch.object(app.transfers,"download",side_effect=lambda url,target,**kwargs:target.write_bytes(self.data[url])):
            app.action("installMissingMods",{**params,"revision":found["revision"]})
            for _ in range(600):
                result=app.job_snapshot()
                if not result["busy"]:
                    break
                time.sleep(.005)
            self.assertTrue(result["ok"],result)
            self.assertFalse(result["busy"],result)
        self.assertTrue((self.mods/"dep.jar").is_file())
        self.assertEqual(missing_mods.inspect(app.store,self.pid)["items"],[])

    def test_wrong_provider_and_stale_repair_do_not_write(self):
        self.change_file(self.dep, mod("other"))
        src=self.mods/"requires.jar"
        src.write_bytes(mod("owner",depends={"dep":"*"}))
        app=App(self.store.root)
        self.addCleanup(app.close)
        app.game_exit={"id":"failure","profile":self.pid,"checkMissing":True}
        req=missing_mods.inspect(app.store,self.pid)
        def run():
            return missing_mods.install(app,self.pid,"failure",req["revision"],lambda _:None)
        with patch.object(app.transfers,"download",side_effect=lambda url,target,**kwargs:target.write_bytes(self.data[url])):
            with self.assertRaisesRegex(ValueError,"не подтверждён"):
                run()
            self.assertEqual(list(self.mods.iterdir()),[src])
            src.unlink()
            with self.assertRaisesRegex(ValueError,"изменился"):
                run()

    def test_old_advice_never_appears_even_when_already_stored_in_r1(self):
        build_errors._save(self.store,self.pid,"catalog-advice","Warning","advice","install","legacy")
        self.assertEqual(build_errors.history(self.store,self.pid)["lastId"],0)
        build_errors.record_operation(self.store,self.pid,"launch",ValueError("real failure"))
        history=build_errors.history(self.store,self.pid)
        self.assertEqual(len(history["groups"]),1)
        self.assertEqual(history["groups"][0]["events"][0]["evidence"],"real failure")

    def test_log_cannot_supply_a_download_or_an_arbitrary_project(self):
        log=self.mods.parent/"logs/latest.log"
        log.parent.mkdir(exist_ok=True)
        log.write_text("Missing or unsupported mandatory dependencies: unknown server mod")
        self.assertTrue(build_errors.record_exit(self.store,self.pid,1,time.time()-2))
        self.assertEqual(missing_mods.inspect(self.store,self.pid)["items"],[])
        self.assertFalse(self.api.called)

    def test_change_keeps_old_when_existing_consumer_would_lose_provider(self):
        old = self.mods / "old.jar"
        old.write_bytes(self.bytes_for(self.root))
        (self.mods/"keep.jar").write_bytes(mod("consumer",depends={"root":"*"}))
        alternative=self.add("root","updated","new.jar")
        self.change_file(alternative,mod("other_id"))
        result=self.install("updated")
        self.assertFalse(result["ok"],result)
        self.assertEqual(old.read_bytes(),self.bytes_for(self.root))
        self.assertFalse((self.mods/"new.jar").exists())

    def test_existing_catalog_pin_blocks_automatic_dependency_change(self):
        (self.mods/"dep.jar").write_bytes(self.bytes_for(self.dep))
        other = self.add("other","other0","consumer.jar",deps=[("required","dep","dep1")])
        (self.mods/"consumer.jar").write_bytes(self.bytes_for(other))
        self.recognized.return_value={other["files"][0]["hashes"]["sha512"]:other}
        self.root["dependencies"][0]["version_id"]="dep2"
        self.add("dep","dep2","dep2.jar")
        result=self.install()
        self.assertFalse(result["ok"],result)
        self.assertEqual({p.name for p in self.mods.iterdir()},{"dep.jar","consumer.jar"})

    def test_verified_dependency_can_change_when_consumer_requires_it(self):
        (self.mods/"dep.jar").write_bytes(self.bytes_for(self.dep))
        self.root["dependencies"][0]["version_id"]="dep2"
        self.add("dep","dep2","dep2.jar")
        result=self.install()
        self.assertTrue(result["ok"],result)
        self.assertEqual({p.name for p in self.mods.iterdir()},{"dep2.jar","root.jar"})

    def test_suggested_dependency_with_wrong_id_uses_verified_alternative(self):
        self.change_file(self.dep, mod("wrong"))
        valid=self.add("dep","correct","valid.jar")
        self.change_file(valid,mod("dep"))
        (self.mods/"requires.jar").write_bytes(mod("owner",depends={"dep":"*"}))
        app=App(self.store.root)
        self.addCleanup(app.close)
        app.game_exit={"id":"failure","profile":self.pid,"checkMissing":True}
        revision=missing_mods.inspect(app.store,self.pid)["revision"]
        with patch.object(app.transfers,"download",side_effect=lambda url,target,**kwargs:target.write_bytes(self.data[url])):
            missing_mods.install(app,self.pid,"failure",revision,lambda _:None)
        self.assertEqual({p.name for p in self.mods.iterdir()},{"requires.jar","valid.jar"})
