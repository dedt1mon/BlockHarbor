"""Historical clients need named resources in addition to downloaded objects."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from launcher import game, legacy_assets, lifecycle, preparation


class LegacyAssetsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cache, self.instance = self.root / "game-cache", self.root / "build"
        self.instance.mkdir()
        self.payload = b"original Mojang resource"
        self.digest = hashlib.sha1(self.payload).hexdigest()
        self.source = self.cache / "assets" / "objects" / self.digest[:2] / self.digest
        self.source.parent.mkdir(parents=True)
        self.source.write_bytes(self.payload)
        self.objects = {"sound/random/click.ogg": {"hash": self.digest, "size": len(self.payload)}}
        self.messages = []

    def metadata(self, identifier="legacy", *, objects=None, **flags):
        raw = json.dumps({"objects": self.objects if objects is None else objects, **flags}).encode()
        path = self.cache / "assets" / "indexes" / (identifier + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return {"assets": identifier, "assetIndex": {"id": identifier, "size": len(raw),
                "sha1": hashlib.sha1(raw).hexdigest()}}

    def prepare(self, metadata):
        return legacy_assets.prepare(self.cache, metadata, self.instance, self.messages.append)

    def test_virtual_and_pre16_resources_are_materialized_and_repaired_offline(self):
        for identifier, flag, root in (
                ("legacy", "virtual", self.cache / "assets" / "virtual" / "legacy"),
                ("pre-1.6", "map_to_resources", self.instance / "resources")):
            with self.subTest(index=identifier):
                metadata = self.metadata(identifier, **{flag: True})
                target = root / "sound/random/click.ogg"
                root.mkdir(parents=True, exist_ok=True)
                extra = root / "user-resource.txt"
                extra.write_text("user's unrelated resource")
                with patch.object(preparation, "_receive", side_effect=AssertionError("unexpected network")):
                    self.assertEqual(self.prepare(metadata), 1)
                    self.assertEqual(self.prepare(metadata), 0)
                    target.write_bytes(b"x" * len(self.payload))
                    self.assertEqual(self.prepare(metadata), 1)
                self.assertEqual(target.read_bytes(), self.payload)
                self.assertEqual(extra.read_text(), "user's unrelated resource")
                self.assertEqual(self.source.read_bytes(), self.payload)

    def test_same_size_corrupt_object_is_restored_from_its_checksum_pinned_mojang_url(self):
        metadata = self.metadata(virtual=True)
        self.source.write_bytes(b"x" * len(self.payload))

        def restore(_self, url, path, sha1, compressed, **kwargs):
            self.assertEqual(url, "https://resources.download.minecraft.net/" + self.digest[:2] + "/" + self.digest)
            self.assertEqual(sha1, self.digest)
            self.assertFalse(compressed)
            Path(path).write_bytes(self.payload)

        with patch.object(preparation.Download, "fetch", restore):
            self.assertEqual(self.prepare(metadata), 1)
        target = self.cache / "assets/virtual/legacy/sound/random/click.ogg"
        self.assertEqual(target.read_bytes(), self.payload)

    def test_modern_indexes_do_not_create_named_trees_or_make_network_requests(self):
        metadata = self.metadata("5")
        with patch.object(preparation.Download, "__call__", side_effect=AssertionError("unexpected download")):
            self.assertEqual(self.prepare(metadata), 0)
        self.assertFalse((self.cache / "assets/virtual").exists())
        self.assertFalse((self.instance / "resources").exists())

    def test_unverified_index_and_unsafe_names_cannot_publish_files(self):
        metadata = self.metadata(virtual=True)
        metadata["assetIndex"]["sha1"] = "f" * 40
        with self.assertRaisesRegex(ValueError, "Контрольная сумма"):
            self.prepare(metadata)
        for name in ("../outside", "/absolute", r"C:\outside", "a//file", "folder/CON.txt", "folder/name. "):
            with self.subTest(name=name):
                metadata = self.metadata(objects={name: next(iter(self.objects.values()))}, virtual=True)
                with self.assertRaises(ValueError):
                    self.prepare(metadata)
        self.assertFalse((self.cache / "assets/virtual").exists())
        self.assertFalse((self.root / "outside").exists())

    def test_windows_name_collisions_are_rejected_before_any_files_are_written(self):
        entry = next(iter(self.objects.values()))
        metadata = self.metadata(objects={"sounds/click.ogg": entry, "sounds/CLICK.ogg": entry}, virtual=True)
        with self.assertRaisesRegex(ValueError, "неверный файл"):
            self.prepare(metadata)
        self.assertFalse((self.cache / "assets/virtual").exists())

    def test_redirected_destination_and_object_are_rejected(self):
        outside = self.root / "outside"
        outside.mkdir()
        link = self.instance / "resources"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest("Symlink creation unavailable")
        metadata = self.metadata("pre-1.6", map_to_resources=True)
        with self.assertRaisesRegex(ValueError, "вне каталога|перенаправлена"):
            self.prepare(metadata)
        link.unlink()
        external = outside / "resource"
        external.write_bytes(self.payload)
        self.source.unlink()
        self.source.symlink_to(external)
        with self.assertRaisesRegex(ValueError, "вне каталога|перенаправлена"):
            self.prepare(metadata)
        self.assertEqual(list(outside.iterdir()), [external])

    def test_copy_cancellation_keeps_previous_resource_and_removes_partial_file(self):
        target = self.instance / "resources/sound/random/click.ogg"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"previous resource")
        entry = next(iter(self.objects.values()))
        with patch.object(lifecycle, "check", side_effect=lifecycle.OperationCancelled()), self.assertRaises(lifecycle.OperationCancelled):
            legacy_assets._copy(self.source, self.instance, "resources/sound/random/click.ogg", entry)
        self.assertEqual(target.read_bytes(), b"previous resource")
        self.assertEqual(list(target.parent.iterdir()), [target])

    def test_install_finishes_named_resources_before_publishing_ready_stamp(self):
        metadata = self.metadata("pre-1.6", map_to_resources=True)
        metadata.update(id="1.5.2", javaVersion={"component": "jre-legacy"})
        game._atomic_json(game._manifest_path(self.cache, "1.5.2"), metadata)
        with patch.object(game, "_missing_install_file", return_value=None), \
                patch.object(game, "_prepare_files", side_effect=AssertionError("complete local game")):
            self.assertEqual(game._install("1.5.2", "vanilla", self.cache, self.instance,
                                           self.messages.append, official=False), "1.5.2")
        self.assertEqual((self.instance / "resources/sound/random/click.ogg").read_bytes(), self.payload)
        self.assertEqual(json.loads((self.instance / game.STAMP).read_text())["version"], "1.5.2")


if __name__ == "__main__":
    unittest.main()
