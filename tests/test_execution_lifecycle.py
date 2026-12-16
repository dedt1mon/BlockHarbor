import json
import os
import secrets
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from launcher import execution_lifecycle as execution, lifecycle
from launcher.sessions import process_identity


class ExecutionLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.owner = process_identity(os.getpid())
        self.profile = "a" * 32
        self.session = "b" * 24
        self.child_identity = {"pid": 4_294_000_000, "birth": "123456789"}

    def begin(self, **kwargs):
        values = {"profile_id": self.profile, "run_id": secrets.token_hex(16),
                  "session": self.session, "owner": self.owner}
        values.update(kwargs)
        return execution.begin(self.root, **values)

    def payload(self, lease):
        target = lease.directory / "inputs" / "libraries" / "example.jar"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"private launch bytes")
        return target

    def row(self, lease):
        return json.loads((lease.directory / execution.MARKER).read_text(encoding="utf-8"))

    def rewrite(self, lease, row):
        (lease.directory / execution.MARKER).write_text(json.dumps(row), encoding="utf-8")

    def probe(self, identity=None, *, owner_alive=True):
        identity = self.child_identity if identity is None else identity
        def current(pid):
            if pid == self.child_identity["pid"]:
                return identity
            if pid == self.owner["pid"]:
                return self.owner if owner_alive else None
            return None
        return patch.object(execution, "process_identity", side_effect=current)

    def child(self):
        return SimpleNamespace(pid=self.child_identity["pid"], poll=Mock(return_value=None))

    def running(self, **kwargs):
        lease = self.begin(**kwargs)
        self.payload(lease)
        lease.arm()
        with self.probe():
            self.assertTrue(lease.attach(self.child()))
        return lease

    def link(self, target, source, *, directory=False):
        try:
            target.symlink_to(source, target_is_directory=directory)
        except (OSError, NotImplementedError) as error:
            self.skipTest("Symlink creation unavailable: " + str(error))

    def test_begin_uses_detached_owner_and_binds_directory_to_profile_slot_run(self):
        owner = dict(self.owner)
        run = "c" * 32
        lease = self.begin(owner=owner, run_id=run, slot=17)
        owner["birth"] = "999"
        self.assertRegex(lease.directory.name, rf"{self.profile}\.17\.{run}\.[a-f0-9]{{16}}")
        row = self.row(lease)
        self.assertEqual(row["owner"], self.owner)
        self.assertEqual(row["state"], "preparing")
        self.assertIsNone(row["process"])
        self.assertIsNone(row["revision"])
        self.assertEqual(execution.active_runs(self.root)[0]["slot"], 17)
        with self.assertRaises(ValueError):
            execution.require_idle(self.root, self.profile)

    def test_begin_rejects_invalid_identifiers_slots_and_unconfirmed_owner(self):
        cases = [{"profile_id": "../" + self.profile}, {"run_id": "c" * 31},
                 {"session": "b" * 23}, {"slot": True}, {"slot": -1}, {"slot": 128},
                 {"owner": {**self.owner, "birth": "unknown"}},
                 {"owner": {**self.owner, "birth": "1"}},
                 {"owner": {"pid": True, "birth": "1"}}]
        for values in cases:
            with self.subTest(values=values), self.assertRaises(ValueError):
                self.begin(**values)
        self.assertFalse((self.root / execution.DIRECTORY).exists())

    def test_failed_initial_record_does_not_leave_an_owned_directory(self):
        with patch.object(execution, "atomic_json", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                self.begin()
        self.assertEqual(list((self.root / execution.DIRECTORY).iterdir()), [])

    def test_cancelled_preparation_can_abort_without_touching_other_revision(self):
        first, second = self.begin(), self.begin()
        first_payload, second_payload = self.payload(first), self.payload(second)
        scope = lifecycle.CancellationScope()
        with lifecycle.bind(scope):
            scope.cancel()
            with self.assertRaises(lifecycle.OperationCancelled):
                first.arm()
            self.assertTrue(first.abort_before_spawn())
        self.assertFalse(first_payload.exists())
        self.assertTrue(second_payload.exists())
        self.assertTrue(first.abort_before_spawn())

    def test_arm_records_only_safe_revision_summary_and_explicit_failure_can_abort(self):
        lease = self.begin()
        self.payload(lease)
        revision = SimpleNamespace(directory=lease.directory, revision_id="d" * 64,
                                   command=("java", "private token"),
                                   manifest={"files": [{"path": "a.jar", "size": 11}, {"path": "b.json", "size": 7}]})
        lease.arm(revision)
        row = self.row(lease)
        self.assertEqual(row["state"], "spawn-pending")
        self.assertEqual(row["revision"], {"revisionId": "d" * 64, "fileCount": 2, "byteCount": 18})
        encoded = json.dumps(row)
        self.assertNotIn("private token", encoded)
        self.assertNotIn("a.jar", encoded)
        self.assertNotIn(str(self.root), encoded)
        self.assertTrue(lease.abort_before_spawn())
        self.assertFalse(lease.directory.exists())

    def test_arm_does_not_accept_a_revision_from_another_directory(self):
        first, second = self.begin(), self.begin()
        revision = SimpleNamespace(directory=second.directory, revision_id="d" * 64,
                                   manifest={"files": [{"size": 1}]})
        with self.assertRaises(ValueError):
            first.arm(revision)
        self.assertEqual(self.row(first)["state"], "preparing")

    def test_attach_after_cancellation_preserves_live_child_and_public_summary(self):
        lease = self.begin()
        payload = self.payload(lease)
        lease.arm(SimpleNamespace(directory=lease.directory, revision_id="e" * 64,
                                  manifest={"files": [{"size": payload.stat().st_size}]}))
        scope = lifecycle.CancellationScope()
        with lifecycle.bind(scope):
            scope.cancel()
            with self.probe(), patch.object(lifecycle, "check", side_effect=AssertionError("post-spawn cancellation")), \
                    patch.object(lifecycle, "guard", side_effect=AssertionError("post-spawn guard")):
                self.assertTrue(lease.attach(self.child()))
        self.assertFalse(lease.abort_before_spawn())
        with self.probe(owner_alive=False):
            self.assertEqual(execution.prune(self.root), 0)
            runs = execution.active_runs(self.root)
            self.assertTrue(runs[0]["processAlive"])
            self.assertFalse(runs[0]["ownerLive"])
            self.assertEqual(runs[0]["execution"]["scope"], "classpath")
            self.assertEqual(runs[0]["execution"]["revisionId"], "e" * 64)
            with self.assertRaises(ValueError):
                execution.require_idle(self.root)
        self.assertTrue(payload.exists())

    def test_attach_failure_retains_pending_marker_and_cannot_be_aborted(self):
        lease = self.begin()
        payload = self.payload(lease)
        lease.arm()
        with self.probe(), patch.object(execution, "atomic_json", side_effect=OSError("disk")):
            self.assertFalse(lease.attach(self.child()))
        self.assertEqual(self.row(lease)["state"], "spawn-pending")
        self.assertFalse(lease.abort_before_spawn())
        with self.probe(owner_alive=False):
            self.assertEqual(execution.prune(self.root), 0)
            self.assertEqual(len(execution.active_runs(self.root)), 1)
            with self.assertRaises(ValueError):
                execution.require_idle(self.root)
        self.assertTrue(payload.exists())

    def test_fast_popen_exit_is_finished_without_a_birth_query(self):
        lease = self.begin()
        self.payload(lease)
        lease.arm()
        child = self.child()
        child.poll.return_value = 7
        with patch.object(execution, "process_identity", side_effect=AssertionError("not needed")):
            self.assertTrue(lease.attach(child))
        self.assertEqual(self.row(lease)["state"], "finished")
        self.assertIsNone(self.row(lease)["process"])
        execution.require_idle(self.root)
        self.assertEqual(execution.active_runs(self.root), [])
        self.assertEqual(execution.prune(self.root), 1)

    def test_exit_during_failed_birth_probe_still_uses_owned_popen_proof(self):
        lease = self.begin()
        lease.arm()
        child = self.child()
        child.poll.side_effect = [None, 0]
        with patch.object(execution, "process_identity", side_effect=OSError("query failed")):
            self.assertTrue(lease.attach(child))
        self.assertEqual(self.row(lease)["state"], "finished")
        self.assertEqual(execution.prune(self.root), 1)

    def test_unknown_child_birth_stays_pending_and_never_claims_isolation(self):
        lease = self.begin()
        lease.arm()
        with self.probe({**self.child_identity, "birth": "unknown"}):
            self.assertFalse(lease.attach(self.child()))
            row = execution.active_runs(self.root)[0]
        self.assertNotIn("execution", row)
        self.assertIsNone(row["process"])
        self.assertEqual(row["stage"], "preparing")

    def test_stale_preparation_is_removed_after_its_owner_exits(self):
        lease = self.begin()
        self.payload(lease)
        with self.probe(owner_alive=False):
            execution.require_idle(self.root)
            self.assertEqual(execution.active_runs(self.root), [])
            self.assertEqual(execution.prune(self.root), 1)
        self.assertFalse(lease.directory.exists())

    def test_pending_after_owner_exit_remains_a_slot_reservation(self):
        lease = self.begin(slot=9)
        lease.arm()
        with self.probe(owner_alive=False):
            self.assertEqual(execution.prune(self.root), 0)
            row = execution.active_runs(self.root)[0]
            self.assertEqual(row["slot"], 9)
            self.assertEqual(row["stage"], "preparing")
            self.assertFalse(row["ownerLive"])
            with self.assertRaises(ValueError):
                execution.require_idle(self.root, self.profile)

    def test_pid_reuse_reclaims_only_the_completed_revision(self):
        first = self.running()
        second = self.begin(profile_id="f" * 32)
        payload = self.payload(second)
        with self.probe({**self.child_identity, "birth": "987654321"}):
            execution.require_idle(self.root, self.profile)
            self.assertEqual(execution.prune(self.root, self.profile), 1)
            with self.assertRaises(ValueError):
                execution.require_idle(self.root)
        self.assertFalse(first.directory.exists())
        self.assertTrue(payload.exists())

    def test_denied_or_unknown_runtime_probe_preserves_revision(self):
        lease = self.running()
        for probe in (Mock(return_value={**self.child_identity, "birth": "unknown"}), Mock(side_effect=OSError("denied"))):
            with self.subTest(probe=probe), patch.object(execution, "process_identity", probe):
                self.assertEqual(execution.prune(self.root), 0)
                self.assertNotIn("execution", execution.active_runs(self.root)[0])
                with self.assertRaises(ValueError):
                    execution.require_idle(self.root)
        self.assertTrue(lease.directory.exists())

    def test_corrupt_records_reserve_known_binding_and_refuse_destructive_cleanup(self):
        lease = self.begin(slot=3)
        payload = self.payload(lease)
        original = self.row(lease)
        cases = [None, [], {}, {**original, "state": []}, {**original, "state": {}},
                 {**original, "slot": True}, {**original, "slot": 2},
                 {**original, "runId": "f" * 32}, {**original, "format": "future"},
                 {**original, "owner": {"pid": 123, "birth": "18446744073709551616"}},
                 {**original, "revision": {"revisionId": "e" * 64, "fileCount": 1, "byteCount": 1}},
                 {**original, "state": "finished", "revision": {"revisionId": "e" * 64, "fileCount": 4097, "byteCount": 1}},
                 {**original, "state": "finished", "revision": {"revisionId": "e" * 64, "fileCount": 1, "byteCount": 8 * 1024**3 + 1}},
                 {**original, "state": "running", "process": None}]
        for value in cases:
            with self.subTest(value=value):
                self.rewrite(lease, value)
                with self.probe(owner_alive=False):
                    self.assertEqual(execution.prune(self.root), 0)
                    row = execution.active_runs(self.root)[0]
                    self.assertEqual((row["profile"], row["runId"], row["slot"]),
                                     (self.profile, original["runId"], 3))
                    self.assertIsNone(row["session"])
                    self.assertIsNone(row["process"])
                    with self.assertRaises(ValueError) as caught:
                        execution.require_idle(self.root)
                    self.assertNotIn(str(self.root), str(caught.exception))
                self.assertTrue(payload.exists())

    def test_duplicate_keys_oversized_and_deep_records_are_conservative(self):
        lease = self.begin()
        marker = lease.directory / execution.MARKER
        original = marker.read_bytes()
        values = [original[:-1] + b',"state":"finished"}', b" " * (execution.MAX_RECORD + 1),
                  b'{"state":' + b"[" * 2000 + b"0" + b"]" * 2000 + b"}", b"\xff"]
        for value in values:
            with self.subTest(length=len(value)):
                marker.write_bytes(value)
                self.assertEqual(execution.prune(self.root), 0)
                self.assertEqual(len(execution.active_runs(self.root)), 1)
                with self.assertRaises(ValueError):
                    execution.require_idle(self.root)

    def test_unknown_name_is_preserved_and_never_invented_as_a_run(self):
        parent = self.root / execution.DIRECTORY
        parent.mkdir()
        unknown = parent / "unrecognised"
        unknown.mkdir()
        (unknown / "personal.txt").write_text("preserve", encoding="utf-8")
        self.assertEqual(execution.prune(self.root), 0)
        self.assertEqual(execution.active_runs(self.root), [])
        with self.assertRaises(ValueError):
            execution.require_idle(self.root)
        self.assertTrue((unknown / "personal.txt").exists())

    def test_known_foreign_profile_binding_does_not_block_unrelated_profile_cleanup(self):
        foreign = self.begin(profile_id="f" * 32)
        (foreign.directory / execution.MARKER).write_bytes(b"interrupted")
        execution.require_idle(self.root, self.profile)
        with self.assertRaises(ValueError):
            execution.require_idle(self.root, "f" * 32)
        with self.assertRaises(ValueError):
            execution.require_idle(self.root)
        self.assertTrue(foreign.directory.exists())

    def test_symlinked_revision_parent_is_never_followed(self):
        external = self.root / "outside"
        external.mkdir()
        (external / "keep.txt").write_text("keep", encoding="utf-8")
        self.link(self.root / execution.DIRECTORY, external, directory=True)
        with self.assertRaises(ValueError):
            self.begin()
        with self.assertRaises(ValueError):
            execution.require_idle(self.root)
        self.assertEqual(execution.prune(self.root), 0)
        self.assertEqual((external / "keep.txt").read_text(), "keep")

    def test_payload_symlink_is_not_followed_or_removed_by_pruning(self):
        lease = self.begin()
        external = self.root / "external.txt"
        external.write_text("keep", encoding="utf-8")
        self.link(lease.directory / "escape.txt", external)
        with self.probe(owner_alive=False):
            self.assertEqual(execution.prune(self.root), 0)
        self.assertTrue((lease.directory / execution.MARKER).is_file())
        self.assertEqual(external.read_text(), "keep")

    def test_redirected_marker_never_authorizes_cleanup(self):
        lease = self.begin()
        original = lease.directory / execution.MARKER
        external = self.root / "external.json"
        original.rename(external)
        self.link(original, external)
        self.assertEqual(execution.prune(self.root), 0)
        self.assertFalse(lease.abort_before_spawn())
        self.assertIsNone(execution.active_runs(self.root)[0]["process"])
        with self.assertRaises(ValueError):
            execution.require_idle(self.root)
        self.assertTrue(external.is_file())

    def test_changed_ownership_does_not_authorize_explicit_abort(self):
        lease = self.begin()
        payload = self.payload(lease)
        row = self.row(lease)
        row["session"] = "e" * 24
        self.rewrite(lease, row)
        self.assertFalse(lease.abort_before_spawn())
        self.assertTrue(payload.exists())

    def test_partial_delete_keeps_marker_for_retry(self):
        lease = self.begin()
        self.payload(lease)
        with self.probe(owner_alive=False), patch.object(execution.shutil, "rmtree", side_effect=PermissionError("sharing violation")):
            self.assertEqual(execution.prune(self.root), 0)
        self.assertTrue((lease.directory / execution.MARKER).is_file())
        with self.probe(owner_alive=False):
            self.assertEqual(execution.prune(self.root), 1)

    def test_registry_is_bounded_without_deleting_excess_entries(self):
        self.begin()
        self.begin()
        with patch.object(execution, "MAX_REVISIONS", 1):
            with self.assertRaises(ValueError):
                execution.require_idle(self.root)
            with self.assertRaises(ValueError):
                execution.active_runs(self.root)
            with self.assertRaises(ValueError):
                self.begin()
        self.assertEqual(len(list((self.root / execution.DIRECTORY).iterdir())), 2)

    def test_saved_unknown_birth_never_proves_completion(self):
        lease = self.running()
        row = self.row(lease)
        row["process"]["birth"] = "unknown"
        self.rewrite(lease, row)
        with patch.object(execution, "process_identity", return_value=None):
            self.assertEqual(execution.prune(self.root), 0)
            self.assertFalse(execution.active_runs(self.root)[0]["processAlive"])
            with self.assertRaises(ValueError):
                execution.require_idle(self.root)


if __name__ == "__main__":
    unittest.main()
