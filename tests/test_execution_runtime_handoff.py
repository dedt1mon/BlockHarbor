"""A private executable needs a stricter pending protocol than private JARs."""

import os
import secrets
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from launcher import execution_lifecycle as execution, sessions


class RuntimeSuspendedLeaseTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.owner = sessions.process_identity(os.getpid())
        self.identity = {"pid": 4294000000, "birth": "123456789"}
        self.process = SimpleNamespace(pid=self.identity["pid"], identity=dict(self.identity),
                                       poll=Mock(return_value=None))

    def lease(self):
        lease = execution.begin(self.root, profile_id="a" * 32, run_id=secrets.token_hex(16),
                                session="b" * 24, owner=self.owner)
        image = lease.directory / "inputs" / "r" / "bin" / "java.exe"
        image.parent.mkdir(parents=True)
        image.write_bytes(b"private runtime fixture")
        return lease

    def arm(self, lease):
        revision = SimpleNamespace(directory=lease.directory, revision_id="d" * 64,
                                   manifest={"files": [{"size": 23}]})
        lease.arm_suspended(revision, runtime_image=True)
        return execution._read(lease.directory)

    def probe(self, *, owner_alive=False, child_alive=True):
        def identity(pid):
            if pid == self.owner["pid"]:
                return self.owner if owner_alive else None
            if pid == self.process.pid:
                return self.process.identity if child_alive else None
            raise AssertionError("Unexpected process query")
        return patch.object(execution, "process_identity", side_effect=identity)

    def test_runtime_requires_an_exact_boolean_and_uses_a_distinct_tag(self):
        for value in (None, 0, 1, "false", "true", [], {}):
            with self.subTest(value=value):
                lease = self.lease()
                with self.assertRaises(ValueError):
                    lease.arm_suspended(runtime_image=value)
                self.assertEqual(execution._read(lease.directory)["state"], "preparing")
                self.assertTrue(lease.abort_before_spawn())
        old, runtime = self.lease(), self.lease()
        old.arm_suspended(runtime_image=False)
        row = self.arm(runtime)
        self.assertEqual(row["format"], execution.SUSPENDED_FORMAT)
        self.assertEqual(row["handoff"], execution.RUNTIME_SUSPENDED_HANDOFF)
        self.assertEqual(execution._read(old.directory)["handoff"], execution.SUSPENDED_HANDOFF)

    def test_unknown_runtime_pending_never_probes_or_cleans_by_owner_death(self):
        lease = self.lease()
        self.arm(lease)
        with patch.object(execution, "process_identity") as identity:
            self.assertEqual(execution.prune(self.root), 0)
            with self.assertRaises(ValueError):
                execution.require_idle(self.root)
            identity.assert_not_called()
        with self.probe(child_alive=False):
            rows = execution.active_runs(self.root)
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0]["ownerLive"])
        self.assertIsNone(rows[0]["process"])
        self.assertEqual(rows[0]["stage"], "preparing")
        self.assertNotIn("execution", rows[0])
        self.assertTrue((lease.directory / "inputs" / "r" / "bin" / "java.exe").exists())

    def test_bound_runtime_keeps_exact_child_lifetime_and_projects_java_scope(self):
        lease = self.lease()
        pending = self.arm(lease)
        with patch.object(execution, "process_identity", side_effect=AssertionError("Do not reopen PID")):
            self.assertTrue(lease.bind_suspended(self.process))
            self.assertTrue(lease.attach(self.process))
        with self.assertRaises(ValueError):
            execution._remove(lease.directory, pending)
        wrong = SimpleNamespace(pid=self.process.pid, identity={**self.identity, "birth": "99"}, poll=lambda: 0)
        self.assertFalse(lease.attach(wrong))
        self.assertFalse(lease.abort_before_spawn())
        with self.probe():
            self.assertEqual(execution.prune(self.root), 0)
            with self.assertRaises(ValueError):
                execution.require_idle(self.root)
            row = execution.active_runs(self.root)[0]
        self.assertEqual(row["execution"]["scope"], "classpath-java")
        self.assertEqual(row["execution"]["revisionId"], "d" * 64)
        self.assertFalse(row["ownerLive"])
        self.assertTrue(row["processAlive"])
        with self.probe(child_alive=False):
            execution.require_idle(self.root)
            self.assertEqual(execution.prune(self.root), 1)

    def test_exact_owned_handle_exit_can_finish_runtime_before_birth_query(self):
        lease = self.lease()
        self.arm(lease)
        child = SimpleNamespace(pid=123, identity=None, poll=lambda: 259)
        with patch.object(execution, "process_identity", side_effect=AssertionError("No PID query")):
            self.assertTrue(lease.attach(child))
        self.assertEqual(execution._read(lease.directory)["state"], "finished")
        self.assertTrue(lease.discard_finished())
        self.assertFalse(lease.directory.exists())

    def test_confirmed_no_creation_allows_only_local_abort(self):
        no_child, unknown = self.lease(), self.lease()
        self.arm(no_child)
        self.arm(unknown)
        # The owner knows no native call was attempted for no_child. This is
        # not a recovery decision made from a dead owner's pending marker.
        self.assertTrue(no_child.abort_before_spawn())
        self.assertFalse(no_child.directory.exists())
        with self.probe(child_alive=False):
            self.assertEqual(execution.prune(self.root), 0)
        self.assertTrue(unknown.directory.exists())

    def test_unbound_live_runtime_cannot_promote_or_abort(self):
        lease = self.lease()
        self.arm(lease)
        self.assertFalse(lease.attach(self.process))
        self.assertEqual(execution._read(lease.directory)["state"], "spawn-pending")
        self.assertFalse(lease.abort_before_spawn())
        self.assertFalse(lease.discard_finished())

    def test_bound_publication_failure_preserves_pending_or_bound_until_exit_proof(self):
        original = execution.atomic_json
        for published in (False, True):
            with self.subTest(published=published):
                lease = self.lease()
                self.arm(lease)
                def fail(path, row):
                    if published:
                        original(path, row)
                    raise OSError("journal failure")
                with patch.object(execution, "atomic_json", side_effect=fail), self.assertRaises(OSError):
                    lease.bind_suspended(self.process)
                self.assertFalse(lease.abort_before_spawn())
                self.assertFalse(lease.discard_finished())
                with self.probe():
                    self.assertEqual(execution.prune(self.root), 0)
                self.process.poll.return_value = 1
                self.assertEqual(lease.attach(self.process), not published)
                with self.probe(child_alive=False):
                    self.assertEqual(execution.prune(self.root), 1)
                self.process.poll.return_value = None

    def test_uncertain_pending_publication_retains_the_runtime_tree(self):
        original = execution.atomic_json
        for published in (False, True):
            with self.subTest(published=published):
                lease = self.lease()
                def fail(path, row):
                    if published:
                        original(path, row)
                    raise OSError("journal failure")
                with patch.object(execution, "atomic_json", side_effect=fail), self.assertRaises(OSError):
                    self.arm(lease)
                self.assertEqual(lease.abort_before_spawn(), not published)
                with self.probe(child_alive=False):
                    self.assertEqual(execution.prune(self.root), 0)
                self.assertEqual(lease.directory.exists(), published)


if __name__ == "__main__":
    unittest.main()
