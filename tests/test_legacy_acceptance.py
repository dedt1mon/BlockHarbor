import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from launcher import legacy_acceptance as acceptance
from launcher.store import Store


class LegacyAcceptanceSafetyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_unmarked_existing_store_is_rejected_without_writes(self):
        data = self.root / "real-data"
        store = Store(data)
        store.create("Original", "1.12.2", "forge")
        before = acceptance.fingerprint(data)
        with self.assertRaisesRegex(ValueError, "уже есть данные"):
            acceptance.prepare_root(data)
        self.assertEqual(before, acceptance.fingerprint(data))

    def test_default_directory_is_rejected_even_when_empty(self):
        with patch.dict(os.environ, {"LOCALAPPDATA": str(self.root)}):
            with self.assertRaisesRegex(ValueError, "обычные данные"):
                acceptance.prepare_root(self.root / "BlockHarbor")
        self.assertFalse((self.root / "BlockHarbor").exists())

    def test_new_directory_can_be_reused_only_with_exact_marker(self):
        data = acceptance.prepare_root(self.root / "test")
        self.assertEqual(data, acceptance.prepare_root(data))
        (data / acceptance.MARKER).write_text('{"purpose":"ordinary-profile"}')
        with self.assertRaisesRegex(ValueError, "не предназначена"):
            acceptance.prepare_root(data)

    @unittest.skipIf(os.name == "nt", "symlink privilege depends on Windows policy")
    def test_symlink_marker_and_parent_are_rejected(self):
        data = self.root / "data"
        data.mkdir()
        marker = self.root / "other.json"
        marker.write_text(json.dumps(acceptance.MARKER_VALUE))
        (data / acceptance.MARKER).symlink_to(marker)
        with self.assertRaisesRegex(ValueError, "ссылку"):
            acceptance.prepare_root(data)
        link = self.root / "link"
        link.symlink_to(data, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "ссылку"):
            acceptance.prepare_root(link / "new")

    def test_fingerprint_records_empty_directories_and_hidden_file_bytes(self):
        data = self.root / "source"
        (data / "empty").mkdir(parents=True)
        (data / ".metadata").write_bytes(b"original")
        before = acceptance.fingerprint(data)
        self.assertEqual(["empty"], before["directories"])
        (data / ".metadata").write_bytes(b"changed")
        self.assertNotEqual(before, acceptance.fingerprint(data))

    def source(self):
        data = acceptance.prepare_root(self.root / "isolated")
        store = Store(data)
        pid = store.create("Forge original", "1.12.2", "forge")
        (store.folder(pid) / "saves" / "World").mkdir(parents=True)
        (store.folder(pid) / "saves" / "World" / "level.dat").write_bytes(b"world-original")
        return data, store, pid

    def test_copy_observation_never_claims_gameplay_or_unlocks_gate(self):
        data, store, pid = self.source()
        original = acceptance.fingerprint(store.folder(pid))

        def copy(store, care, name, **kwargs):
            self.assertEqual(pid, kwargs["source_pid"])
            new = store.create(name, "1.12.2", "cleanroom", prepare=lambda dest:
                               shutil.copytree(store.folder(pid), dest, dirs_exist_ok=True))
            return {"id": new, "profile": store.profile(new)}

        with patch("launcher.cleanroom.create_test_profile", side_effect=copy):
            result = acceptance.prepare_data(data, source_pid=pid, status=lambda _: None)
        self.assertTrue(result["sourceUnchanged"])
        self.assertEqual(original, acceptance.fingerprint(store.folder(pid)))
        self.assertEqual("NOT_RUN", result["gameplay"])
        self.assertEqual("NOT_RUN", result["graphics"])
        self.assertEqual("NOT_RUN", result["performance"])
        self.assertFalse(result["releaseGateChanged"])
        self.assertNotEqual(pid, result["profiles"][0]["id"])

    def test_source_from_another_store_cannot_be_migrated(self):
        data, store, pid = self.source()
        foreign = Store(self.root / "foreign")
        other = foreign.create("Other", "1.12.2", "forge")
        with patch("launcher.cleanroom.create_test_profile") as create:
            with self.assertRaises(ValueError):
                acceptance.prepare_data(data, source_pid=other, status=lambda _: None)
            create.assert_not_called()

    def test_source_mutation_is_detected_without_success_receipt(self):
        data, store, pid = self.source()

        def corrupt_source(*args, **kwargs):
            (store.folder(pid) / "saves" / "World" / "level.dat").write_bytes(b"unexpected")
            return {"id": "test-copy"}

        with patch("launcher.cleanroom.create_test_profile", side_effect=corrupt_source):
            with self.assertRaisesRegex(RuntimeError, "изменилась"):
                acceptance.prepare_data(data, source_pid=pid, status=lambda _: None)
        self.assertFalse((data / "legacy-copy-preparation.json").exists())


if __name__ == "__main__":
    unittest.main()
