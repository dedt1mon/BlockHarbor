"""Preservation receipts must detect loss and cannot certify untested gameplay."""

import contextlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from tools import platform_acceptance as acceptance


class PlatformAcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name).resolve()
        self.root = self.base / "fresh"
        acceptance.initialize(self.root)
        with contextlib.closing(sqlite3.connect(self.root / "settings.sqlite3")) as db, db:
            db.executescript("""
                CREATE TABLE profiles(id TEXT PRIMARY KEY, name TEXT, version TEXT, loader TEXT);
                CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT);
                CREATE TABLE deleted_profiles(id TEXT PRIMARY KEY, name TEXT, version TEXT, loader TEXT);
                INSERT INTO profiles VALUES ('test', 'Test build', '1.21.1', 'vanilla');
                INSERT INTO settings VALUES ('memory', '2048');
                INSERT INTO settings VALUES ('testSecret', 'NEVER_IN_RECEIPT');
            """)
        self.world = self.root / "instances/test/saves/Test world/level.dat"
        self.world.parent.mkdir(parents=True)
        self.world.write_bytes(b"a deterministic world fixture, not a gameplay result")

    def test_package_replacement_preserves_test_data_with_honest_scope(self):
        before = acceptance.snapshot(self.root)
        (self.base / "BlockHarbor-package.bin").write_bytes(b"updated application")
        result = acceptance.compare(before, acceptance.snapshot(self.root))
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["coverageAfter"]["worldMetadataFiles"], 1)
        self.assertEqual(result["coverageAfter"]["profiles"], 1)
        for claim in ("gameplayVerified", "updateDeliveryVerified", "platformAccepted"):
            self.assertFalse(result[claim])
        self.assertNotIn("NEVER_IN_RECEIPT", json.dumps(before))

    def test_modified_world_and_deleted_world_are_detected(self):
        before = acceptance.snapshot(self.root)
        self.world.write_bytes(b"modified")
        result = acceptance.compare(before, acceptance.snapshot(self.root))
        self.assertEqual(result["status"], "FAIL")
        self.assertEqual(result["changedFiles"], ["instances/test/saves/Test world/level.dat"])
        self.world.unlink()
        result = acceptance.compare(before, acceptance.snapshot(self.root))
        self.assertEqual(result["removedFiles"], ["instances/test/saves/Test world/level.dat"])

    def test_changed_setting_is_detected_without_reporting_its_value(self):
        before = acceptance.snapshot(self.root)
        with contextlib.closing(sqlite3.connect(self.root / "settings.sqlite3")) as db, db:
            db.execute("UPDATE settings SET value='4096' WHERE key='memory'")
        result = acceptance.compare(before, acceptance.snapshot(self.root))
        self.assertFalse(result["databaseUnchanged"])
        self.assertEqual(result["status"], "FAIL")

    def test_missing_settings_database_is_detected(self):
        before = acceptance.snapshot(self.root)
        (self.root / "settings.sqlite3").unlink()
        self.assertEqual(acceptance.compare(before, acceptance.snapshot(self.root))["status"], "FAIL")

    def test_added_files_and_removed_empty_folders_are_detected(self):
        empty = self.root / "instances/test/datapacks"
        empty.mkdir()
        before = acceptance.snapshot(self.root)
        empty.rmdir()
        (self.root / "instances/test/added.txt").write_text("new")
        result = acceptance.compare(before, acceptance.snapshot(self.root))
        self.assertFalse(result["directoriesUnchanged"])
        self.assertEqual(result["addedFiles"], ["instances/test/added.txt"])

    def test_existing_player_data_cannot_be_marked(self):
        original = self.base / "original"
        original.mkdir()
        (original / "sentinel").write_text("keep")
        with self.assertRaisesRegex(ValueError, "empty"):
            acceptance.initialize(original)
        self.assertEqual((original / "sentinel").read_text(), "keep")
        self.assertFalse((original / acceptance.MARKER).exists())

    def test_unmarked_or_other_installation_cannot_be_compared(self):
        with self.assertRaises((ValueError, FileNotFoundError)):
            acceptance.snapshot(self.base)
        other = self.base / "other"
        acceptance.initialize(other)
        with self.assertRaisesRegex(ValueError, "different"):
            acceptance.compare(acceptance.snapshot(self.root), acceptance.snapshot(other))

    def test_symlink_outside_test_profile_is_rejected(self):
        outside = self.base / "private.txt"
        outside.write_text("PRIVATE")
        link = self.root / "instances/test/outside.txt"
        try:
            link.symlink_to(outside)
        except OSError as exc:
            self.skipTest("Symlink creation unavailable: " + str(exc))
        with self.assertRaisesRegex(ValueError, "symlink"):
            acceptance.snapshot(self.root)

    def test_empty_fixture_is_recorded_as_empty_not_a_world_test(self):
        root = self.base / "empty"
        acceptance.initialize(root)
        value = acceptance.snapshot(root)
        self.assertFalse(value["database"]["present"])
        self.assertEqual(value["coverage"], {"files": 0, "bytes": 0, "profiles": 0, "worldMetadataFiles": 0})
        result = acceptance.compare(value, acceptance.snapshot(root))
        self.assertEqual(result["status"], "PASS")
        self.assertFalse(result["platformAccepted"])

    def test_cli_writes_new_receipts_and_never_overwrites_player_files(self):
        before = self.base / "before.json"
        report = self.base / "report.json"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(acceptance.main(["snapshot", "--root", str(self.root), "--output", str(before)]), 0)
            self.assertEqual(acceptance.main(["compare", "--before", str(before), "--root", str(self.root),
                                              "--output", str(report)]), 0)
            with self.assertRaises(FileExistsError):
                acceptance.main(["snapshot", "--root", str(self.root), "--output", str(before)])
            with self.assertRaisesRegex(ValueError, "outside"):
                acceptance.main(["snapshot", "--root", str(self.root), "--output", str(self.world)])
        self.assertIn(b"fixture", self.world.read_bytes())


if __name__ == "__main__":
    unittest.main()
