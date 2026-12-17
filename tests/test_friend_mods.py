"""Exact Steam join manifests, catalog authorization and additive publication."""
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, quote, urlsplit
import zipfile

from launcher import friend_mods as fm, lifecycle, modfiles, modrinth, product, skin_components, transfers


def jar(mid, loader="fabric", **attrs):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        if loader == "fabric":
            archive.writestr("fabric.mod.json", json.dumps({"id": mid, "version": "2", **attrs}))
        elif loader == "quilt":
            archive.writestr("quilt.mod.json", json.dumps({"quilt_loader": {"id": mid, "version": "2"}}))
        elif loader == "legacy":
            archive.writestr("mcmod.info", json.dumps([{"modid": mid, "version": "2"}]))
        else:
            filename = "mods.toml" if loader == "forge" else "neoforge.mods.toml"
            archive.writestr("META-INF/" + filename, f'[[mods]]\nmodId="{mid}"\nversion="2"\n')
    return buf.getvalue()


def sha(data):
    return hashlib.sha512(data).digest()


class Response(io.BytesIO):
    headers = {}

    def getcode(self):
        return 200


class Base(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(product, "_identity", product.make_identity("development", "f" * 40)))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.instance = self.root / "instance"
        self.instance.mkdir()
        self.mods = self.instance / "mods"
        self.progress = []
        self.loader, self.version = "fabric", "1.16.2"

    def prepare(self, remote, cancelled=lambda: False):
        plan = fm.prepare(self.instance, self.version, self.loader, remote, self.progress.append, cancelled)
        self.addCleanup(plan.close)
        return plan

    def inventory(self):
        return fm.inventory(self.instance, self.version, self.loader)


class ModSyncTests(Base):
    def setUp(self):
        super().setUp()
        self.versions, self.projects, self.files = {}, {}, {}
        self.api = self.enterContext(patch.object(modrinth, "_open", side_effect=self.open_api))
        self.cdn = self.enterContext(patch.object(transfers, "open_https", side_effect=self.open_cdn))

    def add(self, key, data=None, *, loader=None, name=None):
        filename = name or f"{key}+1.jar"
        data = data or jar(key)
        digest = sha(data)
        url = f"https://cdn.modrinth.com/data/{key}/versions/ver{key}/" + quote(filename)
        self.files[url] = data
        self.versions[digest.hex()] = {
            "id": "ver" + key, "project_id": key, "game_versions": [self.version],
            "loaders": [loader or self.loader], "status": "listed", "version_type": "release",
            "files": [{"filename": filename, "size": len(data), "url": url,
                       "hashes": {"sha512": digest.hex()}}]}
        self.projects[key] = {"id": key, "project_type": "mod", "versions": ["ver" + key],
                              "status": "approved", "client_side": "required"}
        return digest

    def open_api(self, url, hosts, body, timeout):
        self.assertEqual(hosts, {"api.modrinth.com"})
        self.assertLessEqual(timeout, 15)
        if url == "https://api.modrinth.com/v2/version_files":
            data = json.loads(body)
            self.assertEqual(set(data), {"hashes", "algorithm"})
            self.assertEqual(data["algorithm"], "sha512")
            result = {h: self.versions[h] for h in data["hashes"] if h in self.versions}
        else:
            self.assertTrue(url.startswith("https://api.modrinth.com/v2/projects?ids="))
            self.assertIsNone(body)
            ids = json.loads(parse_qs(urlsplit(url).query)["ids"][0])
            result = [self.projects[p] for p in ids if p in self.projects]
        return Response(json.dumps(result).encode())

    def open_cdn(self, url, hosts, timeout):
        self.assertEqual(hosts, modrinth._CDN_HOSTS)
        self.assertLessEqual(timeout, 15)
        return Response(self.files[url])

    def clean(self):
        self.assertFalse(list(self.instance.glob(".bh-join-*")))

    def test_invitation_adds_two_only_after_commit_and_reuses_exact_files(self):
        self.mods.mkdir()
        mine = self.mods / "renamed.jar"
        mine.write_bytes(jar("mine"))
        one = self.add("one", jar("one", depends={"two": "*", "mine": "*"}))
        two = self.add("two")
        remote = (one, two, sha(mine.read_bytes()))
        plan = self.prepare(remote)
        self.assertEqual(plan.count, 2)
        self.assertEqual(list(self.mods.iterdir()), [mine])
        self.assertEqual(self.api.call_count, 2)
        self.assertEqual(self.cdn.call_count, 2)
        self.assertNotIn(sha(mine.read_bytes()).hex(), self.api.call_args_list[0].args[2].decode())
        self.assertIn("2/2", self.progress[-1])
        self.assertEqual(plan.commit(), 2)
        with self.assertRaises(ValueError):
            plan.commit()
        plan.close()
        self.clean()
        self.assertEqual(self.inventory(), tuple(sorted(remote)))
        self.assertEqual(self.prepare(remote).count, 0)
        self.assertEqual(self.api.call_count, 2)
        self.assertEqual(self.cdn.call_count, 2)

    def test_loader_specific_descriptors_and_empty_directory(self):
        for loader, marker, version in (("fabric", "fabric", "1.16.2"), ("forge", "legacy", "1.12"),
                                        ("forge", "forge", "1.16.5"), ("neoforge", "neoforge", "1.21.1"),
                                        ("quilt", "quilt", "1.20.1")):
            with self.subTest(loader=loader, version=version):
                self.loader, self.version = loader, version
                digest = self.add(marker, jar("mod", marker))
                plan = self.prepare((digest,))
                self.assertFalse(self.mods.exists())
                self.assertEqual(plan.commit(), 1)
                self.assertEqual(self.inventory(), (digest,))
                plan.rollback()
                plan.close()
                self.assertFalse(self.mods.exists())
                self.clean()

    def test_legacy_forge_subfolder_and_inactive_files(self):
        self.loader, self.version = "forge", "1.12"
        current = self.mods / self.version
        current.mkdir(parents=True)
        (self.mods / "1.12.2").mkdir()
        (self.mods / "1.12.2" / "other.jar").write_bytes(b"not-current")
        (self.mods / "disabled.jar.disabled").write_bytes(b"d")
        (self.mods / "notes.txt").write_bytes(b"x")
        (self.mods / "active.jar").write_bytes(b"a")
        (current / "active2.jar").write_bytes(b"b")
        (current / "legacy.zip").write_bytes(b"c")
        self.assertEqual(set(self.inventory()), {sha(b"a"), sha(b"b"), sha(b"c")})
        self.loader = "fabric"
        self.assertEqual(self.inventory(), (sha(b"a"),))
        self.loader = "vanilla"
        self.assertEqual(self.inventory(), ())
        with self.assertRaises(ValueError):
            self.prepare((sha(b"mod"),))
        self.api.assert_not_called()

    def test_stable_vanilla_malformed_and_oversized_offers_never_download(self):
        with patch.object(product, "_identity", product.make_identity("stable", "1" * 40)):
            with self.assertRaises(ValueError):
                self.inventory()
            with self.assertRaises(ValueError):
                self.prepare((sha(b"x"),))
        for bad in (b"bad", ("not-a-digest",), (b"x",), (sha(b"z"),) * 2,
                    tuple(sha(str(i).encode()) for i in range(fm.MAX_MISSING + 1))):
            with self.assertRaises(ValueError):
                self.prepare(bad)
        self.api.assert_not_called()
        self.cdn.assert_not_called()
        self.assertFalse(self.mods.exists())

    def test_refuse_incomplete_or_too_large_snapshot(self):
        self.mods.mkdir()
        with patch.object(fm, "MAX_HASHES", 2):
            for n in range(3):
                (self.mods / f"{n}.jar").write_bytes(bytes([n]))
            with self.assertRaises(ValueError):
                self.inventory()

    @unittest.skipIf(os.name == "nt", "creating Windows symlinks can require elevation")
    def test_redirected_folders_files_and_hardlinks_are_rejected(self):
        outside = self.root / "outside"
        outside.mkdir()
        self.mods.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.inventory()
        self.mods.unlink()
        self.mods.mkdir()
        source = outside / "private"
        source.write_bytes(b"x")
        link = self.mods / "link.jar"
        link.symlink_to(source)
        with self.assertRaises(ValueError):
            self.inventory()
        link.unlink()
        os.link(source, link)
        with self.assertRaises(ValueError):
            self.inventory()
        self.api.assert_not_called()

    def test_server_only_can_join_without_install(self):
        digest = self.add("mod")
        self.versions[digest.hex()]["environment"] = "server_only"
        self.assertEqual(self.prepare((digest,)).count, 0)
        self.cdn.assert_not_called()
        self.clean()

    def test_progress_reflects_all_verified_bytes_not_just_file_count(self):
        one, two = self.add("first"), self.add("second")
        seen = []
        def status(message):
            self.progress.append(message)
        status.progress = lambda update: seen.append(update["friendDownload"])
        plan = fm.prepare(self.instance, self.version, self.loader, (one, two), status, lambda: False)
        self.addCleanup(plan.close)
        total = sum(map(len, self.files.values()))
        self.assertEqual(seen[0], {"done": 0, "total": total})
        self.assertEqual(seen[-2], {"done": total, "total": total})
        self.assertIsNone(seen[-1])
        self.assertEqual(sum(".jar" in msg for msg in self.progress), 2)

    def test_preflight_selects_only_client_capable_files_before_game_exit(self):
        one, two = self.add("one"), self.add("two")
        self.projects["two"]["client_side"] = "unsupported"
        files = fm.resolve((one, two), self.version, self.loader, lambda: False)
        self.assertIsInstance(files, tuple)
        self.assertEqual([item.digest for item in files], [one])
        self.assertFalse(self.mods.exists())
        self.cdn.assert_not_called()
        self.clean()

    def test_unknown_version_or_unapproved_project_or_untrusted_file(self):
        with self.assertRaises(ValueError):
            self.prepare((sha(b"unknown"),))
        for layer, attrs in (
                ("version", {"game_versions": ["1.16.5"]}), ("version", {"loaders": ["forge"]}),
                ("version", {"status": "unlisted"}), ("version", {"id": "unrelated"}),
                ("project", {"status": "rejected"}), ("project", {"project_type": "plugin"}),
                ("project", {"versions": []}),
                ("file", {"size": fm.MAX_DOWNLOAD + 1}), ("file", {"file_type": "dev-jar"}),
                ("file", {"filename": "../outside.jar"}), ("file", {"filename": "NUL.jar"}),
                ("file", {"hashes": {"sha512": "a" * 128}}),
                ("file", {"url": "http://cdn.modrinth.com/data/key/versions/verkey/key+1.jar"}),
                ("file", {"url": "https://cdn.modrinth.com/data/other/versions/verkey/key+1.jar"}),
                ("file", {"url": "https://cdn.modrinth.com.evil.test/data/key/versions/verkey/key+1.jar"})):
            with self.subTest(attrs=attrs):
                digest = self.add("key")
                row = self.versions[digest.hex()]
                target = {"version": row, "project": self.projects["key"], "file": row["files"][0]}[layer]
                target.update(attrs)
                with self.assertRaises(ValueError):
                    self.prepare((digest,))
                self.clean()
        self.cdn.assert_not_called()

    def test_legacy_cdn_escaped_names_and_leading_slashes(self):
        key = self.add("legacymod")
        item = self.versions[key.hex()]["files"][0]
        item["filename"] = "legacymod%2B1.jar"
        old = item["url"]
        item["url"] = old.replace("/data/", "//data/")
        self.files[item["url"]] = self.files[old]
        plan = self.prepare((key,))
        self.assertEqual(plan.count, 1)
        plan.close()

    def test_truncation_corruption_and_excess_data_never_publish(self):
        for contents in (lambda raw: raw[1:], lambda raw: bytes(len(raw)), lambda raw: raw + b"x"):
            digest = self.add("sample")
            url = self.versions[digest.hex()]["files"][0]["url"]
            self.files[url] = contents(self.files[url])
            with self.assertRaises(ValueError):
                self.prepare((digest,))
            self.assertFalse(self.mods.exists())
            self.clean()

    def test_nonmod_wrong_loader_server_or_missing_dependency(self):
        for data in (b"not-a-jar", jar("other", "quilt"), jar("mod", environment="server"),
                     jar("mod", depends={"absent": "*"})):
            with self.assertRaises(ValueError):
                self.prepare((self.add("sample", data),))
            self.assertFalse(self.mods.exists())
            self.clean()

    def test_same_id_or_deliberately_disabled_remains_untouched(self):
        self.mods.mkdir()
        for name in ("other.jar", "other.jar.disabled", "key+1.jar.disabled", "KEY+1.jar"):
            current = self.mods / name
            original = jar("same", title="previous")
            current.write_bytes(original)
            with self.assertRaises(ValueError):
                self.prepare((self.add("key", jar("same", title="new")),))
            self.assertEqual(current.read_bytes(), original)
            self.assertEqual(list(self.mods.iterdir()), [current])
            current.unlink()
            self.clean()

    def test_changed_game_or_staging_cannot_publish(self):
        self.mods.mkdir()
        for change in ("mods", "staged"):
            plan = self.prepare((self.add("mod"),))
            target = self.mods / "user.jar" if change == "mods" else next(iter(plan.files))
            target.write_bytes(b"changed")
            with self.assertRaises(ValueError):
                plan.commit()
            plan.close()
            self.assertFalse((self.mods / "mod+1.jar").exists())
            target.unlink(missing_ok=True)
            self.clean()

    def test_publish_race_reverts_only_our_own_files(self):
        plan = self.prepare((self.add("first"), self.add("second")))
        real = modfiles.publish_new

        def race(path, dest):
            if plan.written:
                dest.write_bytes(b"from user")
            real(path, dest)

        with patch.object(modfiles, "publish_new", side_effect=race), self.assertRaises(OSError):
            plan.commit()
        self.assertEqual([p.read_bytes() for p in self.mods.iterdir()], [b"from user"])
        plan.close()
        self.clean()

    def test_rollback_preserves_file_modified_after_install(self):
        plan = self.prepare((self.add("first"), self.add("second")))
        plan.commit()
        changed = next(iter(plan.written))
        changed.write_bytes(b"changed")
        plan.rollback()
        self.assertEqual(list(self.mods.iterdir()), [changed])
        self.assertEqual(changed.read_bytes(), b"changed")

    def test_rollback_after_launcher_cancellation(self):
        scope = lifecycle.CancellationScope()
        with lifecycle.bind(scope):
            plan = self.prepare((self.add("first"), self.add("second")))
            plan.commit()
            scope.cancel()
            plan.rollback()
            plan.close()
        self.assertFalse(self.mods.exists())
        self.clean()

    def test_cancel_between_downloads_keeps_mods_unchanged(self):
        with self.assertRaises(lifecycle.OperationCancelled):
            self.prepare((self.add("first"), self.add("second")), lambda: self.cdn.call_count == 1)
        self.assertEqual(self.cdn.call_count, 1)
        self.assertFalse(self.mods.exists())
        self.clean()


@unittest.skipUnless(os.environ.get("BH_LIVE_FRIEND_MODS") == "1", "explicit public Modrinth smoke")
class LiveCatalogTests(Base):
    def exercise(self, remote):
        from contextlib import closing

        remote = tuple(sorted(remote))
        self.assertEqual({item.digest for item in fm.resolve(remote, self.version, self.loader, lambda: False)},
                         set(remote))
        with closing(self.prepare(remote)) as plan:
            self.assertEqual(plan.count, len(remote))
            self.assertFalse(self.mods.exists())
            self.assertEqual(plan.commit(), len(remote))
            self.assertEqual(self.inventory(), remote)
            self.assertEqual(self.prepare(remote).count, 0)
            plan.rollback()
            self.assertFalse(self.mods.exists())

    def test_forge_architectury(self):
        self.version, self.loader = "1.20.1", "forge"
        self.exercise([bytes.fromhex(skin_components.release("architectury/forge/1.20.1").sha512)])

    def test_fabric_architectury_with_fabric_api(self):
        self.version = "1.20.1"
        self.exercise([bytes.fromhex(skin_components.release(key).sha512)
                       for key in ("architectury/fabric/1.20.1", "fabric-api/1.20.1")])

    def test_fabric_api_1162(self):
        # Public Fabric API 0.20.1 build 401, an actual Steam LAN target.
        # Obtain a host-side digest independently of the guest batch resolver.
        data = modrinth._get("/version/ybc5Fjql")
        self.assertEqual(data["id"], "ybc5Fjql")
        self.assertEqual(data["project_id"], "P7dR8mSH")
        self.assertIn(self.version, data["game_versions"])
        file = next((f for f in data["files"] if f["primary"]), data["files"][0])
        print("Fabric API legacy artifact", file["filename"], file["url"], file.get("file_type"), file["size"])
        self.exercise([bytes.fromhex(file["hashes"]["sha512"])])
