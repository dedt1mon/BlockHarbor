"""Datapacks survive existing archive/backup paths without changing authors' order."""

import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path

from launcher import build_archive, pack_sources
from launcher.build_care import BuildCare
from launcher.store import Store


class DatapackPortabilityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="bh-datapack-portability-")
        self.addCleanup(temporary.cleanup)
        self.store = Store(Path(temporary.name) / "data")
        self.pid = self.store.create("Author's Paxi profile", "1.21.1", "neoforge")
        self.root = self.store.folder(self.pid)
        self.files = {
            "mods/Paxi-author-named.jar": b"author-provided-paxi-jar",
            "config/paxi/datapack_load_order.json": b'{ "loadOrder" : ["root.zip", "local.zip"] }\n',
            "config/paxi-neoforge-1_21.toml": b'# author comment\nautoLoadRootDatapacks = true\n',
            "config/paxi/datapacks/local.zip": b"local pack bytes",
            "config/paxi/datapacks/off.zip.disabled": b"disabled pack bytes",
            "config/paxi/datapacks/unpacked/pack.mcmeta": b'{"pack":{"pack_format":48,"description":"author pack"}}',
            "config/paxi/datapacks/unpacked/data/example/function/check.mcfunction": b"say preserve function\n",
            "datapacks/root.zip": b"root pack bytes",
            "datapacks/unpacked/pack.mcmeta": b'{"pack":{"pack_format":48,"description":"root pack"}}',
            "datapacks/unpacked/data/example/function/root.mcfunction": b"say root\n",
        }
        for name, value in self.files.items():
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(value)

    def test_blockharbor_zip_preserves_paxi_config_and_payloads_exactly(self):
        (self.root / "config/accounts.json").write_bytes(b'{"password":"must not be exported"}')
        output = io.BytesIO()
        build_archive.export_build(self.store, self.pid, output)
        with zipfile.ZipFile(output) as archive:
            self.assertEqual(set(archive.namelist()), {build_archive.MANIFEST, *self.files})
            for name, expected in self.files.items():
                self.assertEqual(archive.read(name), expected, name)
        imported = build_archive.import_build(self.store, output)
        target = self.store.folder(imported["id"])
        for name, expected in self.files.items():
            self.assertEqual((target / name).read_bytes(), expected, name)
            self.assertEqual((self.root / name).read_bytes(), expected, name)
        self.assertNotEqual(imported["id"], self.pid)

    def test_build_snapshot_and_clone_include_root_and_paxi_datapacks(self):
        care = BuildCare(self.store)
        point = care.snapshot(self.pid)
        (self.root / "datapacks/root.zip").write_bytes(b"changed")
        (self.root / "config/paxi/datapacks/local.zip").unlink()
        care.restore(self.pid, point)
        for name, expected in self.files.items():
            self.assertEqual((self.root / name).read_bytes(), expected, name)
        care.clone(self.pid, "Copy with global packs")
        clone = next(row for row in self.store.all() if row["id"] != self.pid)
        for name, expected in self.files.items():
            self.assertEqual((self.store.folder(clone["id"]) / name).read_bytes(), expected, name)

    def test_large_paxi_zip_uses_pack_limit_not_plain_config_limit(self):
        # Paxi datapacks can exceed the 8 MiB limit for a text config file.
        payload = os.urandom(build_archive.MAX_CONFIG + 1)
        source = self.root / "config/paxi/datapacks/large.zip"
        source.write_bytes(payload)
        output = io.BytesIO()
        build_archive.export_build(self.store, self.pid, output)
        imported = build_archive.import_build(self.store, output)
        self.assertEqual((self.store.folder(imported["id"]) / "config/paxi/datapacks/large.zip").read_bytes(), payload)
        mrpack = self.store.root / "large.mrpack"
        with zipfile.ZipFile(mrpack, "w") as archive:
            archive.writestr("modrinth.index.json", json.dumps({
                "formatVersion": 1, "game": "minecraft", "versionId": "test", "name": "Paxi import",
                "dependencies": {"minecraft": "1.21.1", "neoforge": "21.1.267"}, "files": [],
            }))
            archive.writestr("overrides/config/paxi/datapacks/large.zip", payload)
            archive.writestr("overrides/config/paxi/datapack_load_order.json", self.files["config/paxi/datapack_load_order.json"])
        preview = pack_sources.inspect_archive(mrpack)
        rows = {row["path"]: row for row in preview["files"]}
        self.assertEqual(rows["config/paxi/datapacks/large.zip"]["size"], len(payload))
        self.assertIn("config/paxi/datapack_load_order.json", rows)

    def test_plain_configs_keep_their_original_size_and_privacy_limits(self):
        self.assertFalse(build_archive._allowed(("config", "accounts.json"), False))
        self.assertTrue(build_archive._private_config(("config", "renderer.json"), b'{"apiKey":"private"}'))
        self.assertFalse(build_archive._allowed(("config", "elsewhere", "ordinary.zip"), False))
        self.assertFalse(build_archive._allowed(("datapacks", "run.exe"), False))
        with self.assertRaises(ValueError):
            pack_sources._safe_content("config/auth/accounts.json")


if __name__ == "__main__":
    unittest.main()
