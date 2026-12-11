"""Journal state-machine recovery, shared Go corpus, and publication failures."""

import json
import os
import secrets
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from launcher import execution_lifecycle as execution, lifecycle, sessions


class SuspendedLeaseTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.owner = sessions.process_identity(os.getpid())
        self.identity = {"pid": 4294000000, "birth": "123456789"}
        self.process = SimpleNamespace(pid=self.identity["pid"], identity=dict(self.identity), poll=Mock(return_value=None))

    def lease(self):
        lease = execution.begin(self.root, profile_id="a" * 32, run_id=secrets.token_hex(16),
                                session="b" * 24, owner=self.owner)
        (lease.directory / "inputs").mkdir()
        (lease.directory / "inputs" / "game.jar").write_bytes(b"retained game input")
        return lease

    @staticmethod
    def read(lease):
        return execution._read(lease.directory)

    def probe(self, *, owner_alive=False, child_alive=True):
        def current(pid):
            if pid == self.owner["pid"]:
                return self.owner if owner_alive else None
            if pid == self.identity["pid"]:
                return self.identity if child_alive else None
            raise AssertionError("Unexpected PID")
        return patch.object(execution, "process_identity", side_effect=current)

    def test_pending_is_recoverable_only_under_new_protocol_with_dead_spawner(self):
        old, new = self.lease(), self.lease()
        old.arm()
        new.arm_suspended()
        self.assertEqual(self.read(old)["format"], execution.FORMAT)
        self.assertEqual(self.read(new)["handoff"], execution.SUSPENDED_HANDOFF)
        with self.probe(owner_alive=True):
            self.assertEqual(execution.prune(self.root), 0)
        with self.probe():
            self.assertEqual(execution.prune(self.root), 1)
            with self.assertRaises(ValueError):
                execution.require_idle(self.root)
        self.assertTrue(old.directory.exists())
        self.assertFalse(new.directory.exists())

    def test_bound_precedes_execution_and_survives_owner_exit(self):
        lease = self.lease()
        lease.arm_suspended()
        with patch.object(execution, "process_identity", side_effect=AssertionError("Do not reopen PID")):
            self.assertIs(lease.bind_suspended(self.process), True)
        self.assertEqual(self.read(lease)["state"], "bound")
        self.assertEqual(self.read(lease)["process"], self.identity)
        self.assertFalse(lease.abort_before_spawn())
        with self.probe():
            self.assertEqual(execution.prune(self.root), 0)
            runs = execution.active_runs(self.root)
            self.assertEqual(runs[0]["stage"], "game")
            self.assertTrue(runs[0]["processAlive"])
            with self.assertRaises(ValueError):
                execution.require_idle(self.root)
        with self.probe(child_alive=False):
            execution.require_idle(self.root)
            self.assertEqual(execution.prune(self.root), 1)

    def test_attach_cannot_turn_unbound_live_child_into_running(self):
        lease = self.lease()
        lease.arm_suspended()
        self.assertFalse(lease.attach(self.process))
        self.assertEqual(self.read(lease)["state"], "spawn-pending")
        self.assertFalse(lease.abort_before_spawn())

    def test_bind_rejects_unknown_mismatched_or_already_exited_process(self):
        for identity, pid, code in (({**self.identity, "birth": "unknown"}, self.identity["pid"], None),
                                    ({**self.identity, "birth": "darwin:1:2"}, self.identity["pid"], None),
                                    (self.identity, 123, None), (self.identity, self.identity["pid"], 259)):
            with self.subTest(identity=identity, pid=pid, code=code):
                lease = self.lease()
                lease.arm_suspended()
                child = SimpleNamespace(pid=pid, identity=identity, poll=lambda: code)
                with self.assertRaises(ValueError):
                    lease.bind_suspended(child)
                self.assertEqual(self.read(lease)["state"], "spawn-pending")
                self.assertFalse(lease.abort_before_spawn())

    def test_bound_and_running_require_exact_owned_process_even_after_exit(self):
        lease = self.lease()
        lease.arm_suspended()
        lease.bind_suspended(self.process)
        wrong = SimpleNamespace(pid=self.process.pid, identity={**self.identity, "birth": "987"}, poll=lambda: 0)
        self.assertFalse(lease.attach(wrong))
        self.assertEqual(self.read(lease)["state"], "bound")
        scope = lifecycle.CancellationScope()
        with lifecycle.bind(scope):
            scope.cancel()
            self.assertTrue(lease.attach(self.process))
        self.assertEqual(self.read(lease)["state"], "running")
        self.process.poll.return_value = 259
        self.assertTrue(lease.attach(self.process))
        self.assertEqual(self.read(lease)["state"], "finished")
        self.assertTrue(lease.discard_finished())
        self.assertFalse(lease.directory.exists())

    def test_rollback_exit_before_birth_query_can_finish_pending(self):
        lease = self.lease()
        lease.arm_suspended()
        process = SimpleNamespace(pid=123, identity=None, poll=lambda: 5)
        with patch.object(execution, "process_identity", side_effect=AssertionError("No PID query")):
            self.assertTrue(lease.attach(process))
        self.assertTrue(lease.discard_finished())

    def test_write_failure_before_or_after_publication_never_rolls_bound_back(self):
        original = execution.atomic_json
        for published in (False, True):
            with self.subTest(published=published):
                lease = self.lease()
                lease.arm_suspended()
                def fail(path, row):
                    if published:
                        original(path, row)
                    raise OSError("journal failure")
                with patch.object(execution, "atomic_json", side_effect=fail), self.assertRaises(OSError):
                    lease.bind_suspended(self.process)
                self.assertFalse(lease.abort_before_spawn())
                self.assertFalse(lease.discard_finished())
                self.assertEqual(self.read(lease)["state"], "bound" if published else "spawn-pending")
                self.process.poll.return_value = 1
                self.assertEqual(lease.attach(self.process), not published)
                self.process.poll.return_value = None

    def test_changed_marker_after_successful_write_does_not_authorize_resume(self):
        lease = self.lease()
        lease.arm_suspended()
        original = execution.atomic_json
        def replace(path, row):
            original(path, {**row, "session": "c" * 24})
        with patch.object(execution, "atomic_json", side_effect=replace), self.assertRaises(ValueError):
            lease.bind_suspended(self.process)
        self.assertFalse(lease.abort_before_spawn())
        self.assertFalse(lease.discard_finished())

    def test_stale_pending_snapshot_never_deletes_published_bound(self):
        lease = self.lease()
        lease.arm_suspended()
        pending = self.read(lease)
        lease.bind_suspended(self.process)
        with self.assertRaises(ValueError):
            execution._remove(lease.directory, pending)
        self.assertTrue((lease.directory / "inputs" / "game.jar").exists())

    def test_running_publication_failure_preserves_bound_for_recovery(self):
        lease = self.lease()
        lease.arm_suspended()
        lease.bind_suspended(self.process)
        with patch.object(execution, "atomic_json", side_effect=OSError("disk")):
            self.assertFalse(lease.attach(self.process))
        self.assertEqual(self.read(lease)["state"], "bound")
        with self.probe():
            self.assertEqual(execution.prune(self.root), 0)
        with self.probe(child_alive=False):
            self.assertEqual(execution.prune(self.root), 1)


class SharedHandoffCorpusTests(unittest.TestCase):
    def test_python_and_go_use_identical_recovery_decisions(self):
        path = Path(__file__).parent / "fixtures" / "execution-handoff.json"
        corpus = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(corpus["format"], "BlockHarborExecutionHandoffCases/1")
        self.assertGreaterEqual(len(corpus["cases"]), 96)
        self.assertGreaterEqual(sum(case["name"].startswith("runtime-") for case in corpus["cases"]), 32)
        self.assertGreaterEqual(sum(case["name"].startswith("mods-runtime-") for case in corpus["cases"]), 32)
        self.assertGreaterEqual(sum(case["name"].startswith("configs-runtime-") for case in corpus["cases"]), 32)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            for index, case in enumerate(corpus["cases"]):
                with self.subTest(name=case["name"]):
                    directory = root / str(index) / case["directory"]
                    directory.mkdir(parents=True)
                    (directory / execution.MARKER).write_text(case["wire"], encoding="utf-8")
                    observed = []
                    def probe(pid):
                        role = "owner" if pid == 101 else "process" if pid == 202 else "unexpected"
                        observed.append(role)
                        state = case[role + "Probe"]
                        identity = json.loads(case["wire"])["owner" if role == "owner" else "process"]
                        if state == "dead":
                            return None
                        if state == "unknown":
                            return {"pid": pid, "birth": "unknown"}
                        if state == "reused":
                            return {"pid": pid, "birth": "2" if identity["birth"] == "1" else "1"}
                        self.assertEqual(state, "alive")
                        return dict(identity)
                    with patch.object(execution, "process_identity", side_effect=probe):
                        try:
                            idle = execution._idle(execution._read(directory))
                        except (ValueError, OSError):
                            idle = False
                    self.assertEqual(idle, case["expectedIdle"])
                    self.assertEqual(observed, [] if case["expectedProbe"] is None else [case["expectedProbe"]])


if __name__ == "__main__":
    unittest.main()
