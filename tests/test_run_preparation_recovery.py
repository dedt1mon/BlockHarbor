"""Durable staging and native-publication recovery with real process exits."""

from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from launcher import game, lifecycle, run_preparation
from launcher.store import Store
from test_run_preparation import CopyFixture, FixtureInstaller, RUNTIME, replace_with_backup_fixture


PROJECT = Path(__file__).resolve().parents[1]
WORKER = r'''
import os, sys, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0, str(Path.cwd() / "tests"))
from launcher import lifecycle, run_preparation
from launcher.store import Store
from test_run_preparation import FixtureInstaller, replace_with_backup_fixture
root, profile_id, snapshot_id, operation_id, boundary = sys.argv[1:]
root = Path(root)
test = unittest.TestCase()
fixture = SimpleNamespace(root=root, folder=root / "instances" / profile_id)
FixtureInstaller(test, fixture).activate()
test.enterContext(patch.object(run_preparation, "_windows_x64", return_value=True))
if os.name != "nt":
    test.enterContext(patch.object(run_preparation, "_replace_stamp_with_backup", side_effect=replace_with_backup_fixture))
def checkpoint(name, context):
    if name == boundary:
        os._exit(73)
test.enterContext(patch.object(run_preparation, "_checkpoint", side_effect=checkpoint))
with lifecycle.bind(lifecycle.CancellationScope()):
    run_preparation.SnapshotPreparation(Store(root)).prepare(profile_id, snapshot_id, operation_id=operation_id)
test.doCleanups()
raise SystemExit("requested checkpoint was not reached")
'''


class SnapshotPreparationRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.root = (Path(self.enterContext(tempfile.TemporaryDirectory())) / "durable prep").resolve()
        self.store = Store(self.root)
        self.fixture = CopyFixture(self.store)
        self.service = run_preparation.SnapshotPreparation(self.store)
        self.operation_id = "a" * 32
        self.enterContext(patch.object(run_preparation, "_windows_x64", return_value=True))
        if os.name != "nt":
            self.enterContext(patch.object(run_preparation, "_replace_stamp_with_backup", side_effect=replace_with_backup_fixture))
        for name in ("create_connection", "getaddrinfo"):
            self.enterContext(patch.object(socket, name, side_effect=AssertionError("No network in preparation recovery tests")))
        self.enterContext(patch.object(socket.socket, "connect", side_effect=AssertionError("No network")))
        for name in ("launch", "launch_local"):
            self.enterContext(patch.object(game, name, side_effect=AssertionError("Recovery never launches a game")))
        self.installer = FixtureInstaller(self, self.fixture).activate()

    def prepare(self, **kwargs):
        return self.service.prepare(self.fixture.pid, self.fixture.snapshot.snapshot_id,
                                    operation_id=self.operation_id, **kwargs)

    def attempt(self):
        return run_preparation._Attempt.read(self.service, self.operation_id)

    def fail_at(self, boundary, error=None):
        def checkpoint(name, _context):
            if name == boundary:
                raise error if error is not None else RuntimeError("controlled interruption")
        with patch.object(run_preparation, "_checkpoint", side_effect=checkpoint):
            with self.assertRaises((RuntimeError, ValueError)):
                self.prepare()

    def crash(self, boundary):
        completed = subprocess.run([sys.executable, "-c", WORKER, str(self.root), self.fixture.pid,
                                    self.fixture.snapshot.snapshot_id, self.operation_id, boundary],
                                   cwd=PROJECT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=45)
        self.assertEqual(completed.returncode, 73, completed.stdout.decode(errors="replace") + completed.stderr.decode(errors="replace"))

    def assert_prepared(self, result):
        self.assertEqual(result, {"preparedProfile": self.fixture.pid,
                                  "sourceSnapshotId": self.fixture.snapshot.snapshot_id,
                                  "installedId": RUNTIME["installedId"]})
        self.fixture.assert_private(self)
        self.assertEqual(self.store.all(), self.fixture.profiles)
        self.assertEqual(self.store.get("active"), self.fixture.original)
        self.assertEqual(self.fixture.receipt.read_bytes(), self.fixture.receipt_bytes)
        self.assertEqual(self.fixture.config.read_bytes(), self.fixture.config_bytes)
        self.assertEqual(game._record(self.fixture.folder)["id"], RUNTIME["installedId"])

    def test_real_exits_recover_same_staging_and_do_not_repeat_completed_installer(self):
        boundaries = ("attempt-reserved", "attempt-directory-bound", "attempt-record-opened", "before-install",
                      "installed", "verified", "attempt-publishing", "before-publish", "published",
                      "attempt-publication-recorded")
        for index, boundary in enumerate(boundaries, 1):
            with self.subTest(boundary=boundary):
                self.operation_id = f"{index:032x}"
                self.crash(boundary)
                before = self.attempt()
                self.assertEqual(before.folder, self.root / ".snapshot-preparations" / self.operation_id)
                calls = len(self.installer.calls)
                result = self.prepare()
                self.assert_prepared(result)
                if boundary in boundaries[4:]:
                    self.assertEqual(len(self.installer.calls), calls, "Completed installer was repeated on recovery")
                after = self.attempt()
                self.assertEqual(after.value["phase"], "published")
                self.assertTrue(after.value["cleaned"])
                self.assertFalse(after.folder.exists())
                self.assertFalse(after.value["retained"])

    def test_unbound_directory_after_real_exit_is_never_adopted(self):
        self.crash("attempt-directory-created")
        attempt = self.attempt()
        self.assertIsNone(attempt.value["directoryIdentity"])
        self.assertTrue(attempt.folder.is_dir())
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertEqual(self.service.discard_attempt(self.operation_id), {"retained": True, "published": False})
        self.assertTrue(attempt.folder.is_dir())
        self.fixture.assert_unprepared(self)

    def test_repeated_errors_keep_one_tracked_staging_then_resume(self):
        for _ in range(3):
            self.fail_at("before-install")
            self.assertEqual(self.attempt().value["phase"], "installing")
            self.assertEqual([path.name for path in (self.root / ".snapshot-preparations").iterdir()], [self.operation_id])
            with self.store.connection() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM snapshot_preparation_attempts").fetchone()[0], 1)
        self.assertEqual(self.installer.calls, [])
        self.assert_prepared(self.prepare())
        self.assertEqual(len(self.installer.calls), 1)

    def test_unknown_staging_file_preserves_the_whole_tree(self):
        self.fail_at("before-install")
        folder = self.attempt().folder
        unknown = folder / "user-file.txt"
        unknown.write_bytes(b"keep this unrelated file")
        original = (folder / game.STAMP).read_bytes()
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertEqual(self.service.discard_attempt(self.operation_id), {"retained": True, "published": False})
        self.assertEqual(unknown.read_bytes(), b"keep this unrelated file")
        self.assertEqual((folder / game.STAMP).read_bytes(), original)
        self.fixture.assert_unprepared(self)

    def test_changed_owned_staging_file_is_not_erased(self):
        self.fail_at("installed")
        path = self.attempt().folder / game.STAMP
        path.write_bytes(b"changed by another writer")
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertTrue(self.service.discard_attempt(self.operation_id)["retained"])
        self.assertEqual(path.read_bytes(), b"changed by another writer")
        self.fixture.assert_unprepared(self)

    def test_target_directory_replacement_is_rejected_without_deleting_either_copy(self):
        self.fail_at("installed")
        saved = self.root / "preserved-target"
        self.fixture.folder.rename(saved)
        shutil.copytree(saved, self.fixture.folder)
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertEqual(self.fixture.stamp.read_bytes(), self.fixture.minimal_stamp)
        self.assertTrue(saved.is_dir())
        self.assertFalse(self.service.discard_attempt(self.operation_id)["retained"])
        self.assertTrue(saved.is_dir())
        self.fixture.assert_unprepared(self)

    def test_target_stamp_replacement_with_same_bytes_is_not_accepted(self):
        self.fail_at("installed")
        replacement = self.fixture.folder / "replacement.tmp"
        replacement.write_bytes(self.fixture.minimal_stamp)
        os.replace(replacement, self.fixture.stamp)
        with self.assertRaises(ValueError):
            self.prepare()
        self.fixture.assert_unprepared(self)

    def test_replaced_stage_directory_remains_unknown(self):
        self.fail_at("before-install")
        folder = self.attempt().folder
        saved = self.root / "saved-stage"
        folder.rename(saved)
        shutil.copytree(saved, folder)
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertTrue(self.service.discard_attempt(self.operation_id)["retained"])
        self.assertTrue(folder.is_dir())
        self.assertTrue(saved.is_dir())

    def test_cancel_cleans_only_proven_stage_and_preserves_target(self):
        self.fail_at("before-install")
        folder = self.attempt().folder
        self.assertEqual(self.service.discard_attempt(self.operation_id), {"retained": False, "published": False})
        self.assertFalse(folder.exists())
        self.assertEqual(self.attempt().value["phase"], "discarded")
        with self.assertRaises(ValueError):
            self.prepare()
        self.fixture.assert_unprepared(self)

    def test_offline_cancel_after_native_publication_reconciles_without_installer(self):
        self.crash("published")
        with patch.object(game, "install", side_effect=AssertionError("No installer on discard")), \
                patch.object(game, "prepare_launch", side_effect=AssertionError("No runtime work on discard")):
            result = self.service.discard_attempt(self.operation_id)
        self.assertEqual(result, {"retained": False, "published": True})
        self.assertFalse(self.attempt().folder.exists())
        self.assertEqual(game._record(self.fixture.folder)["id"], RUNTIME["installedId"])
        self.fixture.assert_private(self)

    def test_exception_after_native_publication_is_reconciled_without_reinstall(self):
        self.fail_at("published", OSError("injected lost result"))
        self.assertEqual(self.attempt().value["phase"], "publishing")
        calls = len(self.installer.calls)
        self.assert_prepared(self.prepare())
        self.assertEqual(len(self.installer.calls), calls)

    def test_last_writer_conflict_preserves_displaced_and_published_bytes(self):
        original_replace = run_preparation._replace_stamp_with_backup
        changed = b'{"manual": "last writer"}\n'
        candidate = []

        def replacing(source, prepared, backup):
            candidate.append(Path(prepared).read_bytes())
            Path(source).write_bytes(changed)
            return original_replace(source, prepared, backup)
        with patch.object(run_preparation, "_replace_stamp_with_backup", side_effect=replacing):
            with self.assertRaises(ValueError):
                self.prepare()
        attempt = self.attempt()
        self.assertEqual(attempt.value["phase"], "publishing")
        self.assertEqual((attempt.folder / "previous-install.json").read_bytes(), changed)
        self.assertEqual(self.fixture.stamp.read_bytes(), candidate[0])
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertTrue(self.service.discard_attempt(self.operation_id)["retained"])
        self.assertEqual((attempt.folder / "previous-install.json").read_bytes(), changed)
        self.assertEqual(self.fixture.stamp.read_bytes(), candidate[0])

    def test_terminal_attempt_does_not_resurrect_a_deleted_profile(self):
        self.assert_prepared(self.prepare())
        self.store.move_profile(self.fixture.pid)
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertFalse(self.fixture.folder.exists())
        self.assertEqual(self.attempt().value["phase"], "published")

    def test_other_operation_target_and_snapshot_cannot_rebind_attempt(self):
        self.fail_at("before-install")
        for profile_id, snapshot_id in ((self.fixture.original, self.fixture.snapshot.snapshot_id),
                                        (self.fixture.pid, "f" * 64)):
            with self.subTest(profile=profile_id, snapshot=snapshot_id), self.assertRaises(ValueError):
                self.service.prepare(profile_id, snapshot_id, operation_id=self.operation_id)
        self.fixture.assert_unprepared(self)

    def test_publication_callback_is_inside_write_transaction_through_native_replace(self):
        observed = []
        original_replace = run_preparation._replace_stamp_with_backup
        database = []

        def publication_check(db):
            self.assertTrue(db.in_transaction)
            database.append(db.execute("PRAGMA database_list").fetchone()[2])
            observed.append("check")

        def replacing(source, prepared, backup):
            self.assertEqual(observed, ["check"])
            # The SQLite context ends the transaction; closing owns the handle.
            with closing(sqlite3.connect(database[0], timeout=0)) as other, other:
                with self.assertRaises(sqlite3.OperationalError):
                    other.execute("BEGIN IMMEDIATE")
            observed.append("replace")
            return original_replace(source, prepared, backup)
        with patch.object(run_preparation, "_replace_stamp_with_backup", side_effect=replacing):
            self.assert_prepared(self.prepare(publication_check=publication_check))
        self.assertEqual(observed, ["check", "replace"])
        with closing(sqlite3.connect(database[0], timeout=0)) as other, other:
            other.execute("BEGIN IMMEDIATE")

    def test_publication_callback_cancellation_prevents_replace(self):
        def publication_check(db):
            self.assertTrue(db.in_transaction)
            raise lifecycle.OperationCancelled("explicit durable cancellation")
        with patch.object(run_preparation, "_replace_stamp_with_backup", side_effect=AssertionError("Cancelled publication")):
            with self.assertRaises(lifecycle.OperationCancelled):
                self.prepare(publication_check=publication_check)
        self.fixture.assert_unprepared(self)
        self.assertEqual(self.service.discard_attempt(self.operation_id), {"retained": False, "published": False})

    def test_oversized_or_unknown_journal_payload_is_preserved_without_io(self):
        self.fail_at("before-install")
        folder = self.attempt().folder
        for raw in ('{"format":"unknown"}', "x" * (run_preparation._ATTEMPT_LIMIT + 1)):
            with self.subTest(size=len(raw)):
                with self.store.connection() as db:
                    db.execute("UPDATE snapshot_preparation_attempts SET payload=? WHERE id=?", (raw, self.operation_id))
                with self.assertRaises(ValueError):
                    self.prepare()
                self.assertEqual(self.service.discard_attempt(self.operation_id), {"retained": True, "published": False})
                self.assertTrue(folder.is_dir())
        self.assertEqual(self.installer.calls, [])

    def test_discard_absent_attempt_is_read_only(self):
        before = sorted(str(path.relative_to(self.root)) for path in self.root.rglob("*"))
        self.assertEqual(self.service.discard_attempt(self.operation_id), {"retained": False, "published": False})
        after = sorted(str(path.relative_to(self.root)) for path in self.root.rglob("*"))
        self.assertEqual(after, before)
        with self.store.connection() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='snapshot_preparation_attempts'").fetchone())


if __name__ == "__main__":
    unittest.main()
