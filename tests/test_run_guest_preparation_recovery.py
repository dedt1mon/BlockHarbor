"""Real process exits recover the whole guest operation and its one owned copy."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from launcher import game, lifecycle, run_copy_recovery, run_manifest, run_preparation
from launcher import run_guest_preparation as guest
from launcher.store import Store
from test_run_guest_preparation import GuestFixture


PROJECT = Path(__file__).resolve().parents[1]
EXIT_CODE = 89
SCRIPT = r'''
import io, os, sys, socket, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0, str(Path.cwd() / 'tests'))
from launcher import run_guest_preparation as guest, run_copy_recovery as copies, run_preparation, run_manifest
from launcher.store import Store
from test_run_preparation import FixtureInstaller, replace_with_backup_fixture

root, operation_id, boundary = sys.argv[1:]
test = unittest.TestCase()
store = Store(root)
service = guest.GuestPreparations(store)
row = service._row(operation_id)
test.enterContext(patch.object(run_preparation, '_windows_x64', return_value=True))
if sys.platform != 'win32':
    test.enterContext(patch.object(run_preparation, '_replace_stamp_with_backup', side_effect=replace_with_backup_fixture))
for name in ('create_connection', 'getaddrinfo'):
    test.enterContext(patch.object(socket, name, side_effect=AssertionError('No live network in crash fixture')))
test.enterContext(patch.object(socket.socket, 'connect', side_effect=AssertionError('No live network in crash fixture')))
FixtureInstaller(test, SimpleNamespace(root=Path(root), folder=store.instances / row['profile_id'])).activate()

def observe(namespace):
    def checkpoint(name, context):
        if namespace + ':' + name == boundary:
            os._exit(89)
    return checkpoint
guest._checkpoint = observe('guest')
copies._checkpoint = observe('copy')
run_preparation._checkpoint = observe('preparation')
if boundary == 'copy:partial-payload':
    original = run_manifest._read_file
    class Prefix:
        def __init__(self, output): self.output = output
        def write(self, data):
            self.output.write(data[:min(17, len(data))])
            self.output.flush()
            os.fsync(self.output.fileno())
            os._exit(89)
    def partial(path, *, output=None, **kwargs):
        if output is not None and not isinstance(output, io.BytesIO) and Path(path).parent.name == 'sha256' and Path(path).parent.parent.name == 'objects':
            output = Prefix(output)
        return original(path, output=output, **kwargs)
    run_manifest._read_file = partial
if boundary == 'copy:cancelled':
    service.cancel(operation_id)
else:
    service.run(operation_id)
raise AssertionError('Crash checkpoint was not reached: ' + boundary)
'''


def crash(root, operation_id, boundary):
    command = [sys.executable, "-c", SCRIPT, str(root), operation_id, boundary]
    return subprocess.run(command, cwd=PROJECT, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=35)


class GuestPreparationRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.fixture = GuestFixture(self)
        self.root, self.store, self.service = self.fixture.root, self.fixture.store, self.fixture.service

    def start(self):
        operation = self.fixture.reserve()["operationId"]
        profile = self.fixture.item(operation)["profileId"]
        return operation, profile

    def crash_at(self, boundary):
        operation, profile = self.start()
        result = crash(self.root, operation, boundary)
        self.assertEqual(result.returncode, EXIT_CODE, result.stderr.decode(errors="replace"))
        self.store = Store(self.root)
        self.service = guest.GuestPreparations(self.store)
        return operation, profile

    def finish(self, operation, profile):
        self.fixture.installer(profile)
        result = self.service.run(operation)
        self.assertEqual(result["profileId"], profile)
        self.assertEqual(result["sourceSnapshotId"], self.fixture.snapshot.snapshot_id)
        self.assertEqual(len(self.store.all()), 2)
        self.assertEqual(self.store.get("active"), self.fixture.shared.profile)
        self.assertEqual(self.service.state()["items"][0]["stage"], "ready")
        return result

    def test_real_exit_before_copy_commit_resumes_one_profile_and_prepares_it(self):
        operation, profile = self.crash_at("copy:before-commit")
        self.assertEqual(len(self.store.all()), 1)
        self.finish(operation, profile)

    def test_real_exit_after_copy_commit_before_outer_ack_reconciles_without_duplicate(self):
        operation, profile = self.crash_at("copy:committed")
        self.assertEqual(len(self.store.all()), 2)
        self.finish(operation, profile)

    def test_real_exit_after_outer_copy_stage_keeps_fixed_child_and_ready_result(self):
        operation, profile = self.crash_at("guest:copy-committed")
        self.finish(operation, profile)

    def test_real_exit_after_preparation_native_publication_reconciles_stamp(self):
        operation, profile = self.crash_at("preparation:published")
        self.assertEqual(game._record(self.store.instances / profile)["id"], run_preparation.RUNTIME["installedId"])
        self.finish(operation, profile)

    def test_real_exit_after_preparation_journal_commit_requires_no_second_install(self):
        operation, profile = self.crash_at("preparation:attempt-publication-recorded")
        with patch.object(game, "install", side_effect=AssertionError("Published preparation must reconcile offline")):
            result = self.service.run(operation)
        self.assertEqual(result["profileId"], profile)
        self.assertEqual(len(self.store.all()), 2)

    def test_real_exit_after_ready_replays_without_installer_and_preserves_newer_active(self):
        operation, profile = self.crash_at("guest:ready")
        newer = self.store.create("Поздний выбор", "1.21.1", "vanilla")
        with patch.object(game, "install", side_effect=AssertionError("Ready replay is read-only")):
            result = self.service.run(operation)
        self.assertEqual(result["profileId"], profile)
        self.assertEqual(self.store.get("active"), newer)
        self.assertEqual(len(self.store.all()), 3)

    def test_real_partial_exit_resumes_local_v4_without_gaining_catalogue_permission(self):
        operation, profile = self.crash_at("copy:partial-payload")
        child = run_copy_recovery.SnapshotCopies(self.store)
        row = child._row(profile)
        payload = json.loads(row["payload"])
        self.assertEqual(payload["format"], run_copy_recovery.WORKFLOW_FORMAT)
        self.assertEqual(payload["ownerId"], operation)
        self.assertIs(payload["allowCatalog"], False)
        self.assertIs(payload["selectOnCommit"], False)
        self.assertFalse(row["cancel_requested"])
        self.finish(operation, profile)

    def test_non_catalog_error_keeps_v4_journal_and_can_finish_without_new_profile_id(self):
        operation, profile = self.start()
        def failure(name, _ident):
            if name == "file-copied": raise OSError("SECRET_ABSOLUTE_PATH")
        with patch.object(run_copy_recovery, "_checkpoint", side_effect=failure):
            with self.assertRaises(ValueError) as raised: self.service.run(operation)
        self.assertNotIn("SECRET_ABSOLUTE_PATH", str(raised.exception))
        row = run_copy_recovery.SnapshotCopies(self.store)._row(profile)
        self.assertFalse(row["cancel_requested"])
        self.assertNotEqual(row["phase"], "cancelled")
        self.assertEqual(len(self.store.all()), 1)
        self.finish(operation, profile)

    def test_shutdown_during_local_v4_copy_retains_owned_empty_file_until_explicit_resume(self):
        operation, profile = self.start()
        scope = lifecycle.CancellationScope()
        def close(name, _ident):
            if name == "file-opened": scope.cancel()
        with patch.object(run_copy_recovery, "_checkpoint", side_effect=close), lifecycle.bind(scope):
            with self.assertRaises(lifecycle.OperationCancelled): self.service.run(operation)
        row = run_copy_recovery.SnapshotCopies(self.store)._row(profile)
        self.assertFalse(row["cancel_requested"])
        self.assertTrue(self.fixture.item(operation)["canResume"])
        self.finish(operation, profile)

    def test_explicit_cancel_cleans_owned_partial_without_installer_or_donor_network(self):
        operation, profile = self.crash_at("copy:partial-payload")
        self.assertTrue(self.service.request_cancel(operation)["accepted"])
        child = run_copy_recovery.SnapshotCopies(self.store)._row(profile)
        self.assertTrue(child["cancel_requested"])
        with patch.object(game, "install", side_effect=AssertionError("Cleanup cannot install")):
            result = self.service.cancel(operation)
        self.assertTrue(result["cancelled"])
        self.assertFalse((self.store.instances / profile).exists())
        self.assertEqual(len(self.store.all()), 1)

    def test_missing_pending_child_journal_is_not_recreated_from_its_owner_receipt(self):
        operation, profile = self.crash_at("copy:reserved")
        self.assertFalse((self.store.instances / profile).exists())
        with self.store.connection() as db:
            db.execute("DELETE FROM snapshot_copy_operations WHERE id=?", (profile,))
        with self.assertRaises(ValueError): self.service.run(operation)
        self.assertFalse((self.store.instances / profile).exists())
        self.assertEqual(len(self.store.all()), 1)

    def test_tampered_v4_owner_cannot_resume_or_publish_a_foreign_child(self):
        operation, profile = self.crash_at("copy:reserved")
        with self.store.connection() as db:
            raw = db.execute("SELECT payload FROM snapshot_copy_operations WHERE id=?", (profile,)).fetchone()[0]
            payload = json.loads(raw)
            payload["ownerId"] = "f" * 32
            db.execute("UPDATE snapshot_copy_operations SET payload=? WHERE id=?", (json.dumps(payload), profile))
        with self.assertRaises(ValueError): self.service.run(operation)
        self.assertFalse((self.store.instances / profile).exists())
        self.assertEqual(len(self.store.all()), 1)

    def test_unsafe_replacement_partial_is_preserved_on_cancel_without_publishing_profile(self):
        operation, profile = self.crash_at("copy:partial-payload")
        folder = self.store.instances / profile
        paths = [p for p in folder.rglob("*") if p.is_file()]
        self.assertEqual(len(paths), 1)
        changed = b"changed by another writer"
        paths[0].write_bytes(changed)
        result = self.service.cancel(operation)
        self.assertTrue(result["cancelled"])
        self.assertTrue(result["retained"])
        self.assertEqual(paths[0].read_bytes(), changed)
        self.assertEqual(len(self.store.all()), 1)

    def test_exit_after_child_cancel_preserves_retained_truth_when_child_receipt_is_pruned(self):
        operation, profile = self.crash_at("copy:partial-payload")
        folder = self.store.instances / profile
        unknown = folder / "user-added-private.txt"
        unknown.write_bytes(b"must remain and must be disclosed")
        result = crash(self.root, operation, "copy:cancelled")
        self.assertEqual(result.returncode, EXIT_CODE, result.stderr.decode(errors="replace"))
        with self.store.connection() as db:
            row = db.execute("SELECT phase,retained FROM snapshot_copy_operations WHERE id=?", (profile,)).fetchone()
            self.assertEqual((row["phase"], row["retained"]), ("cancelled", 1))
            db.execute("DELETE FROM snapshot_copy_operations WHERE id=?", (profile,))
        reopened = guest.GuestPreparations(Store(self.root))
        final = reopened.cancel(operation)
        self.assertTrue(final["cancelled"])
        self.assertTrue(final["retained"])
        self.assertEqual(unknown.read_bytes(), b"must remain and must be disclosed")
        self.assertEqual(len(self.store.all()), 1)


if __name__ == "__main__":
    unittest.main()
