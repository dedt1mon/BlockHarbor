"""A native ARM launcher must not promise an unverified legacy game recipe."""

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import test_bta as bta_fixtures
from launcher import bta, build_import, cleanroom, pinned_runtime
from launcher.build_care import BuildCare
from launcher.store import Store
from launcher.transfers import TransferManager

UNSUPPORTED = "Этот комплект Java/BTA проверен только для Windows и Linux x64; Apple Silicon не подтверждён."


class BTAPlatformLimitsTests(unittest.TestCase):
    def setUp(self):
        self.fixture = bta_fixtures.BTATests(methodName="runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = self.fixture.root

    def test_valid_official_archive_stays_recognized_but_cannot_reserve_on_unsupported_platform(self):
        store = Store(self.root / "data")
        original = store.create("Existing world", "1.21.1", "vanilla")
        sentinel = store.folder(original) / "keep.txt"
        sentinel.write_bytes(b"original profile bytes")
        transfers = TransferManager(store.root)
        self.addCleanup(transfers.close)
        service = build_import.ImportService(store, transfers)
        self.addCleanup(service.close)
        payload = bta_fixtures.archive_bytes(self.fixture.files.items())
        with patch.object(bta, "_platform", side_effect=ValueError(UNSUPPORTED)), \
                patch.object(transfers, "download", side_effect=AssertionError("No downloads before platform support")) as download, \
                patch.object(bta, "prepare_import", side_effect=AssertionError("Unsupported import started")) as prepare:
            preview = service.stage(io.BytesIO(payload), len(payload))
            self.assertEqual(preview["format"], "bta")
            self.assertEqual(preview["loaderVersion"], "8.0.1")
            self.assertFalse(preview["supported"])
            self.assertIn("Apple Silicon", preview["supportReason"])
            with self.assertRaisesRegex(ValueError, "Apple Silicon"):
                service.reserve(preview["token"], [], revision=preview["revision"])
            download.assert_not_called()
            prepare.assert_not_called()
        self.assertEqual([row["id"] for row in store.all()], [original])
        self.assertEqual(sentinel.read_bytes(), b"original profile bytes")

    def test_existing_bta_profile_refuses_runtime_preparation_before_downloads(self):
        cache, instance = self.root / "new-cache", self.root / "existing-instance"
        instance.mkdir()
        (instance / bta.RECEIPT).write_text(json.dumps(bta._receipt()))
        original = (instance / bta.RECEIPT).read_bytes()
        with patch.object(bta, "_platform", side_effect=ValueError(UNSUPPORTED)), \
                patch("launcher.transfers.TransferManager", side_effect=AssertionError("No transfer manager")) as manager:
            with self.assertRaisesRegex(ValueError, "Apple Silicon"):
                bta.prepare(cache, instance)
            manager.assert_not_called()
        self.assertFalse(cache.exists())
        self.assertEqual((instance / bta.RECEIPT).read_bytes(), original)

    def test_recipe_platform_selector_rejects_mac_and_linux_arm_even_when_x64_release_exists(self):
        for system, machine in (("Darwin", "arm64"), ("Darwin", "x86_64"), ("Linux", "aarch64")):
            # No filesystem operation while os.name is simulated (Path differs on Windows).
            with self.subTest(system=system, machine=machine), \
                    patch.object(bta.os, "name", "posix"), \
                    patch.object(bta.platform, "system", return_value=system), \
                    patch.object(bta.platform, "machine", return_value=machine), self.assertRaises(ValueError):
                bta._platform()


class CleanroomPlatformLimitsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = Store(self.root / "data")
        self.care = BuildCare(self.store)
        self.original = self.store.create("Original Forge", "1.12.2", "forge")
        self.world = self.store.folder(self.original) / "saves/test/level.dat"
        self.world.parent.mkdir(parents=True)
        self.world.write_bytes(b"untouched Forge save")

    def test_platform_is_still_blocked_if_x64_hardware_release_gate_is_open(self):
        with patch.object(cleanroom, "RELEASE_READY", True), \
                patch.object(pinned_runtime, "platform_id", side_effect=ValueError(UNSUPPORTED)):
            state = cleanroom.availability("1.12.2")
            self.assertFalse(state["supported"])
            self.assertFalse(state["visible"])
            self.assertIn("Apple Silicon", state["message"])
            with self.assertRaisesRegex(ValueError, "Apple Silicon"):
                cleanroom.create_profile(self.store, self.care, "Unsupported")
        self.assertEqual(len(self.store.all()), 1)
        self.assertEqual(self.world.read_bytes(), b"untouched Forge save")

    def test_manual_acceptance_copy_rejects_unsupported_platform_before_copy_or_download(self):
        with patch.object(pinned_runtime, "platform_id", side_effect=ValueError(UNSUPPORTED)), \
                patch.object(cleanroom, "_copy_sections", side_effect=AssertionError("No source copy")) as copy, \
                patch.object(cleanroom, "_download", side_effect=AssertionError("No downloads")) as download:
            with self.assertRaisesRegex(ValueError, "Apple Silicon"):
                cleanroom.create_test_profile(self.store, self.care, "Unsupported", source_pid=self.original)
            copy.assert_not_called()
            download.assert_not_called()
        self.assertEqual(len(self.store.all()), 1)
        self.assertEqual(self.world.read_bytes(), b"untouched Forge save")

    def test_existing_receipt_does_not_download_installer_mods_or_java_on_unsupported_platform(self):
        instance = self.root / "existing-cleanroom"
        instance.mkdir()
        receipt = instance / cleanroom.RECEIPT
        receipt.write_text(json.dumps({"format": 1, "recipeId": cleanroom.CATALOG["recipeId"]}))
        before = receipt.read_bytes()
        cache = self.root / "unused-cache"
        with patch.object(pinned_runtime, "platform_id", side_effect=ValueError(UNSUPPORTED)), \
                patch.object(cleanroom, "_download", side_effect=AssertionError("Installer/mod download")) as download, \
                patch.object(cleanroom, "TransferManager", side_effect=AssertionError("Download preparation")) as manager:
            with self.assertRaisesRegex(ValueError, "Apple Silicon"):
                cleanroom.prepare(cache, instance)
            download.assert_not_called()
            manager.assert_not_called()
        self.assertFalse(cache.exists())
        self.assertEqual(receipt.read_bytes(), before)

    def test_x64_platform_alone_does_not_open_the_unverified_release_gate(self):
        with patch.object(cleanroom, "RELEASE_READY", False), \
                patch.object(pinned_runtime, "platform_id", return_value="linux-x64"):
            self.assertFalse(cleanroom.availability("1.12.2")["visible"])
        with patch.object(cleanroom, "RELEASE_READY", True), \
                patch.object(pinned_runtime, "platform_id", return_value="linux-x64"):
            self.assertTrue(cleanroom.availability("1.12.2")["visible"])
            self.assertFalse(cleanroom.availability("1.20.1")["visible"])


if __name__ == "__main__":
    unittest.main()
