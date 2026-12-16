"""Local imports publish selected JARs before doing optional network work."""
import io
import json
import time
import zipfile
import unittest
from unittest.mock import patch

from launcher import build_errors, compatibility, lifecycle, modrinth, product
from main import App
import test_catalog_automatic as catalog_fixture
from test_catalog_automatic import mod


class LocalDependenciesTests(unittest.TestCase):
    add = catalog_fixture.AutomaticCatalogTests.add
    get = catalog_fixture.AutomaticCatalogTests.get
    change_file = catalog_fixture.AutomaticCatalogTests.change_file

    def setUp(self):
        catalog_fixture.AutomaticCatalogTests.setUp(self)
        self.enterContext(patch.object(product, "_identity", product.make_identity("development", "a" * 40)))
        self.app = App(self.store.root)
        self.addCleanup(self.app.close)
        self.change_file(self.dep, mod("dep"))
        self.dep["version_number"] = "2.0.0"
        self.fetch = self.enterContext(patch.object(self.app.transfers, "download", side_effect=self.download))

    def download(self, url, target, **kwargs):
        target.write_bytes(self.data[url])

    def upload(self, name, data):
        path = self.mods / name
        path.write_bytes(data)
        return self.app.local_imports.remember(self.pid, name, modrinth.file_stamp(path))

    def start(self, *receipts):
        return self.app.action("resolveLocalMods", {"id": self.pid, "receipts": list(receipts)})

    def resolve(self, *receipts):
        job = self.start(*receipts)["job"]
        end = time.monotonic() + 5
        while time.monotonic() < end:
            result = self.app.job_snapshot()
            if not result["busy"]:
                self.assertEqual(result["id"], job)
                self.assertEqual(result["kind"], "local-dependencies")
                self.assertNotIn("review", result)
                return result
            time.sleep(.01)
        self.fail("Local dependency worker did not finish")

    def test_batch_sees_its_own_files_ignores_optional_unrelated_and_platform(self):
        (self.mods / "earlier.jar").write_bytes(mod("earlier", depends={"absent": "*"}))
        t = self.upload("Локальный.jar", mod("root", depends={"dep": ">=1", "minecraft": "1.20.1",
            "java": ">=17", "fabricloader": ">=0.13"}, recommends={"bonus": "*"}, suggests={"extra": "*"}))
        result = self.resolve(t, self.upload("моя библиотека.jar", mod("dep")))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["missingDependencies"], 0)
        self.api.assert_not_called()
        self.fetch.assert_not_called()
        self.assertFalse(build_errors.history(self.store, self.pid)["groups"])

    def test_no_duplicate_download_for_shared_dep_and_transitive_dependency(self):
        self.change_file(self.dep, mod("dep", depends={"helper": "*"}))
        self.add("helper", "helper1", "helper.jar")
        tokens = [self.upload(key + ".jar", mod(key, depends={"dep": ">=1"})) for key in ("first", "second")]
        result = self.resolve(*tokens)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["missingDependencies"], 0)
        self.assertEqual(self.fetch.call_count, 2)
        self.assertEqual({p.name for p in self.mods.iterdir()}, {"first.jar", "second.jar", "dep.jar", "helper.jar"})
        self.assertFalse(build_errors.history(self.store, self.pid)["groups"])

    def test_independent_dependency_still_installs_and_failure_is_bound_to_build(self):
        def get(path, **params):
            if path.startswith("/project/absent"):
                raise modrinth.CatalogNotFound("Нет такого проекта")
            return self.get(path, **params)
        self.api.side_effect = get
        original = mod("local", depends={"absent": ">=2", "dep": "*"})
        result = self.resolve(self.upload("local.jar", original))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["missingDependencies"], 1)
        self.assertEqual((self.mods / "local.jar").read_bytes(), original)
        self.assertTrue((self.mods / "dep.jar").exists())
        error, = build_errors.history(self.store, self.pid)["groups"]
        self.assertIn("absent >=2", error["advice"])
        self.assertIn("local.jar", error["events"][0]["evidence"])
        self.assertNotIn("dep.jar", error["events"][0]["evidence"])
        other = self.store.create("Другая", "1.20.1", "fabric")
        self.assertFalse(build_errors.history(self.store, other)["groups"])

    def test_offline_keeps_original_and_stores_requirement_without_review(self):
        self.fetch.side_effect = TimeoutError("network timed out")
        original = mod("local", depends={"dep": ">=1"})
        result = self.resolve(self.upload("my.jar", original))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["missingDependencies"], 1)
        self.assertEqual((self.mods / "my.jar").read_bytes(), original)
        self.assertFalse((self.mods / "dep.jar").exists())
        error, = build_errors.history(self.store, self.pid)["groups"]
        self.assertIn("dep >=1", error["advice"])
        self.assertIn("network timed out", error["events"][0]["evidence"])

    def test_wrong_provider_is_not_published(self):
        self.change_file(self.dep, mod("other"))
        result = self.resolve(self.upload("my.jar", mod("local", depends={"dep": "*"})))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["missingDependencies"], 1)
        self.assertFalse((self.mods / "dep.jar").exists())

    def test_receipts_are_window_and_profile_bound_single_use_and_file_bound(self):
        t = self.upload("my.jar", mod("local", depends={"dep": "*"}))
        other = self.store.create("Другая", "1.20.1", "fabric")
        for params in ({"id":other, "receipts":[t]}, {"id":self.pid, "receipts":[t, t]},
                       {"id":self.pid, "receipts":[t], "project":"extra"},
                       {"id":self.pid, "receipts":["a" * 32]}):
            with self.assertRaises(ValueError):
                self.app.action("resolveLocalMods", params)
        (self.mods / "my.jar").write_bytes(mod("different"))
        self.assertFalse(self.resolve(t)["ok"])
        with self.assertRaises(ValueError):
            self.start(t)
        self.api.assert_not_called()

    def test_cancel_never_turns_into_a_dependency_error(self):
        self.fetch.side_effect = lifecycle.OperationCancelled()
        result = self.resolve(self.upload("my.jar", mod("local", depends={"dep": "*"})))
        self.assertTrue(result["cancelled"])
        self.assertTrue((self.mods / "my.jar").exists())
        self.assertFalse(build_errors.history(self.store, self.pid)["groups"])

    def test_skip_scan_when_no_libraries_declared(self):
        with patch.object(compatibility, "instance_report", side_effect=AssertionError("Unneeded scan")):
            token = self.upload("owner.jar", mod("local", depends={"java": ">=17", "minecraft": "*"}))
            self.assertTrue(self.resolve(token)["ok"])
        self.api.assert_not_called()

    def test_unavailable_catalog_is_not_retried_for_each_project(self):
        self.api.side_effect = modrinth.CatalogUnavailable("Каталог недоступен")
        requirements = {"a": "*", "b": "*", "dep": "*"}
        token = self.upload("owner.jar", mod("local", depends=requirements))
        result = self.resolve(token)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["missingDependencies"], 3)
        self.api.assert_called_once()
        self.fetch.assert_not_called()

    def test_forge_neoforge_and_quilt_client_requirements(self):
        def archive(loader, mid, library=False):
            data = io.BytesIO()
            with zipfile.ZipFile(data, "w") as z:
                if loader == "quilt":
                    meta = {"id": mid, "version": "2.0.0", "group": "test"}
                    if not library:
                        meta["depends"] = [{"id": "libquilt", "versions": ">=1"}, {"id": "extra", "optional": True}]
                    z.writestr("quilt.mod.json", json.dumps({"quilt_loader": meta}))
                else:
                    modern = loader == "neoforge"
                    contents = f'[[mods]]\nmodId="{mid}"\nversion="2.0.0"\n'
                    if not library:
                        for key, side in (("lib"+loader, "BOTH"), ("extra", "SERVER")):
                            contents += f'[[dependencies.{mid}]]\nmodId="{key}"\nside="{side}"\nversionRange="[1,)"\n'
                            contents += 'type="required"\n' if modern else 'mandatory=true\n'
                    z.writestr("META-INF/neoforge.mods.toml" if modern else "META-INF/mods.toml", contents)
            return data.getvalue()

        for loader, version in [("forge", "1.20.1"), ("neoforge", "1.21.1"), ("quilt", "1.20.1")]:
            with self.subTest(loader=loader):
                self.pid = self.store.create(loader, version, loader)
                self.mods = self.store.content_folder(self.pid, "mods")
                key = "lib" + loader
                release = self.add(key, key + "20", key + ".jar", loader=loader, game=version)
                release["version_number"] = "2.0.0"
                self.change_file(release, archive(loader, key, True))
                result = self.resolve(self.upload("my.jar", archive(loader, "owner")))
                self.assertTrue(result["ok"], result)
                self.assertEqual(result["missingDependencies"], 0)
                self.assertEqual({p.name for p in self.mods.iterdir()}, {"my.jar", key + ".jar"})

    def test_library_filename_cannot_overwrite_selected_jar(self):
        original = mod("local", depends={"dep": "*"})
        result = self.resolve(self.upload("dep.jar", original))
        self.assertTrue(result["ok"], result)
        self.assertEqual((self.mods / "dep.jar").read_bytes(), original)
        self.assertEqual(result["missingDependencies"], 1)
        self.assertEqual(len(build_errors.history(self.store, self.pid)["groups"]), 1)

    def test_failed_fetch_does_not_block_a_second_library_in_same_mod(self):
        self.add("independent", "independent1", "independent.jar")

        def fetch(url, target, **options):
            if url.endswith("/dep.jar"):
                raise OSError("HTTP 404")
            self.download(url, target, **options)

        self.fetch.side_effect = fetch
        token = self.upload("many.jar", mod("local", depends={"dep": "*", "independent": "*"}))
        result = self.resolve(token)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["missingDependencies"], 1)
        self.assertTrue((self.mods / "independent.jar").exists())
        error, = build_errors.history(self.store, self.pid)["groups"]
        self.assertIn("dep", error["advice"])
        self.assertNotIn("independent", error["advice"])
