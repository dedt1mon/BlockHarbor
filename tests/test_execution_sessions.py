import copy
import ctypes
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from launcher import execution_lifecycle as execution
from launcher import run_snapshots, sessions
from launcher.sessions import SessionCoordinator, atomic_json, process_identity


class ExecutionSessionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.profile = "a" * 32
        self.owner = process_identity(os.getpid())

    def coordinator(self):
        coordinator = SessionCoordinator(self.root)
        self.addCleanup(coordinator.close)
        return coordinator

    def lease(self, coordinator, run, *, slot=0):
        return execution.begin(self.root, profile_id=self.profile, run_id=run,
                               slot=slot, session=coordinator.session, owner=coordinator.owner)

    def self_process(self):
        # A real live identity isolates coordinator behavior from PID fixtures.
        return SimpleNamespace(pid=os.getpid(), poll=Mock(return_value=None))

    def test_stable_default_retains_existing_snapshot_and_record_schema(self):
        coordinator = self.coordinator()
        self.assertIsNone(coordinator.supplemental_runs)
        run = coordinator.claim(self.profile, concurrent=True)
        original = coordinator.active_runs()
        self.assertEqual(len(original), 1)
        self.assertEqual(original[0]["runId"], run)
        self.assertNotIn("execution", original[0])
        row = json.loads(coordinator.path.read_text())
        self.assertEqual(set(row), {"format", "session", "owner", "profiles"})
        self.assertEqual(coordinator.snapshot()["preparingProfiles"], [self.profile])

    def test_matching_live_child_is_merged_once_with_safe_execution_summary(self):
        coordinator = self.coordinator()
        with coordinator.operation():
            run = coordinator.claim(self.profile, concurrent=True)
            lease = self.lease(coordinator, run)
            lease.arm(SimpleNamespace(directory=lease.directory, revision_id="c" * 64,
                                      manifest={"files": [{"size": 12}]}))
            child = self.self_process()
            self.assertTrue(lease.attach(child))
            coordinator.attach(run, child)
        coordinator.supplemental_runs = lambda: execution.active_runs(self.root)
        runs = coordinator.active_runs()
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["execution"], {"status": "isolated", "scope": "classpath",
                         "revisionId": "c" * 64, "fileCount": 1, "byteCount": 12})
        state = coordinator.snapshot()
        self.assertEqual(state["runningCounts"], {self.profile: 1})
        self.assertEqual(state["launcherCount"], 1)
        self.assertEqual(state["preparingProfiles"], [])
        self.assertNotIn("execution", json.loads(coordinator.path.read_text())["profiles"][run])

    def test_pending_normal_claim_is_upgraded_by_immediate_child_handoff(self):
        coordinator = self.coordinator()
        with coordinator.operation():
            run = coordinator.claim(self.profile, concurrent=True)
            lease = self.lease(coordinator, run)
            lease.arm()
            self.assertTrue(lease.attach(self.self_process()))
        coordinator.supplemental_runs = lambda: execution.active_runs(self.root)
        self.assertIsNone(coordinator.claims[run]["process"])
        rows = coordinator.active_runs()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["process"], self.owner)
        self.assertEqual(rows[0]["stage"], "game")
        self.assertEqual(coordinator.snapshot()["runningCounts"], {self.profile: 1})

    def runtime_child(self, coordinator, run, *, config=False):
        lease = self.lease(coordinator, run)
        lease.arm_suspended(SimpleNamespace(directory=lease.directory, revision_id="c" * 64,
                                            manifest={"files": [{"size": 12}]},
                                            mod_inputs=config, config_inputs=config),
                            runtime_image=True, mod_inputs=config, config_inputs=config)
        child = self.self_process()
        child.identity = dict(self.owner)
        self.assertTrue(lease.bind_suspended(child))
        self.assertTrue(lease.attach(child))
        return lease, child

    def test_initial_config_marker_survives_matching_and_reopened_session_merge(self):
        from launcher import execution_config_route, execution_mod_route
        previous = self.coordinator()
        with previous.operation():
            run = previous.claim(self.profile, concurrent=True)
            lease, child = self.runtime_child(previous, run, config=True)
            previous.attach(run, child)
        previous.supplemental_runs = lambda: execution.active_runs(self.root)
        with patch.object(execution_mod_route, "confirmed", return_value=True), \
                patch.object(execution_config_route, "confirmed", return_value=True):
            merged = previous.active_runs()
            self.assertEqual(len(merged), 1)
            self.assertEqual(merged[0]["execution"]["initialConfig"], "neoforge-common-v1")
            previous.close()
            reopened = self.coordinator()
            reopened.supplemental_runs = lambda: execution.active_runs(self.root)
            self.assertNotEqual(reopened.session, execution._read(lease.directory)["session"])
            card = run_snapshots.RunSnapshots(self.root).state(reopened.active_runs())["runs"][0]
            self.assertEqual(card["execution"]["initialConfig"], "neoforge-common-v1")
            self.assertEqual(card["execution"]["scope"], "classpath-java-mods")
            self.assertFalse(card["shareable"])
            self.assertNotIn(str(self.root), json.dumps(card))
        with patch.object(execution_mod_route, "confirmed", return_value=False), \
                patch.object(execution_config_route, "confirmed", return_value=True):
            self.assertNotIn("initialConfig", reopened.active_runs()[0]["execution"])

    def test_session_merge_rejects_an_unreviewed_config_marker(self):
        coordinator = self.coordinator()
        run = coordinator.claim(self.profile, concurrent=True)
        coordinator.attach(run, self.self_process())
        extra = copy.deepcopy(coordinator.active_runs()[0])
        extra["execution"] = {"status": "isolated", "scope": "classpath-java-mods", "revisionId": "c" * 64,
                              "fileCount": 1, "byteCount": 12, "initialConfig": "all-player-settings"}
        coordinator.supplemental_runs = lambda: [extra]
        self.assertNotIn("execution", coordinator.active_runs()[0])

    def assert_runtime_card(self, coordinator, run):
        runs = coordinator.active_runs()
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["runId"], run)
        self.assertEqual(runs[0]["execution"]["scope"], "classpath-java")
        state = run_snapshots.RunSnapshots(self.root).state(runs)
        self.assertEqual(len(state["runs"]), 1)
        card = state["runs"][0]
        self.assertEqual(card["execution"], {"status": "isolated", "scope": "classpath-java",
                         "revisionId": "c" * 64, "fileCount": 1, "byteCount": 12})
        self.assertEqual(card["capture"], "unavailable")
        self.assertFalse(card["shareable"])
        self.assertEqual(card["compatibility"], "unconfirmed")
        self.assertNotIn('"pid"', json.dumps(state))
        self.assertNotIn('"birth"', json.dumps(state))
        self.assertNotIn(str(self.root), json.dumps(state))
        self.assertEqual(coordinator.snapshot()["runningCounts"], {self.profile: 1})

    def test_runtime_receipt_reaches_card_through_matching_session_merge(self):
        coordinator = self.coordinator()
        with coordinator.operation():
            run = coordinator.claim(self.profile, concurrent=True)
            _, child = self.runtime_child(coordinator, run)
            coordinator.attach(run, child)
        coordinator.supplemental_runs = lambda: execution.active_runs(self.root)
        self.assert_runtime_card(coordinator, run)
        self.assertNotIn("execution", json.loads(coordinator.path.read_text())["profiles"][run])

    def reopened_runtime(self, *, lose_session):
        previous = self.coordinator()
        with previous.operation():
            run = previous.claim(self.profile, concurrent=True)
            lease, child = self.runtime_child(previous, run)
            previous.attach(run, child)
        previous.close()
        if lose_session:
            for path in (self.root / "launcher-sessions").glob("*.json"):
                path.unlink()
        reopened = self.coordinator()
        reopened.supplemental_runs = lambda: execution.active_runs(self.root)
        self.assertNotEqual(reopened.session, execution._read(lease.directory)["session"])
        self.assert_runtime_card(reopened, run)
        with reopened.operation():
            another = reopened.claim(self.profile, concurrent=True)
        self.assertEqual(reopened.run_slot(another), 1)

    def test_reopened_card_keeps_runtime_receipt_from_previous_launcher_session(self):
        self.reopened_runtime(lose_session=False)

    def test_lost_session_card_recovers_runtime_receipt_from_execution_journal(self):
        self.reopened_runtime(lose_session=True)

    def test_runtime_card_still_requires_reviewed_scope_and_known_live_game(self):
        coordinator = self.coordinator()
        run = "b" * 32
        self.runtime_child(coordinator, run)
        original = execution.active_runs(self.root)[0]
        self.assertEqual(original["execution"]["scope"], "classpath-java")
        cases = [
            {**original, "execution": {**original["execution"], "scope": "whole-game"}},
            {**original, "execution": {**original["execution"], "path": "C:/private/java.exe"}},
            {**original, "stage": "preparing"},
            {**original, "processAlive": False},
            {**original, "process": {**original["process"], "birth": "unknown"}},
        ]
        for supplied in cases:
            with self.subTest(supplied=supplied):
                coordinator.supplemental_runs = lambda: [supplied]
                state = run_snapshots.RunSnapshots(self.root).state(coordinator.active_runs())
                self.assertEqual(state["runs"][0]["execution"], {"status": "unconfirmed"})
                self.assertNotIn("private", json.dumps(state))

    def test_lost_session_record_does_not_reuse_surviving_child_workspace(self):
        previous = self.coordinator()
        with previous.operation():
            run = previous.claim(self.profile, concurrent=True)
            lease = self.lease(previous, run)
            lease.arm()
            self.assertTrue(lease.attach(self.self_process()))
            previous.attach(run, self.self_process())
        previous.close()
        for path in (self.root / "launcher-sessions").glob("*.json"):
            path.unlink()
        reopened = self.coordinator()
        reopened.supplemental_runs = lambda: execution.active_runs(self.root)
        self.assertEqual(reopened.snapshot()["runningCounts"], {self.profile: 1})
        with reopened.operation():
            another = reopened.claim(self.profile, concurrent=True)
        self.assertEqual(reopened.run_slot(another), 1)
        self.assertEqual({row["slot"] for row in reopened.active_runs(self.profile)}, {0, 1})

    def test_abandoned_pending_spawn_reserves_slot_but_allows_a_separate_play(self):
        coordinator = self.coordinator()
        run = "b" * 32
        lease = self.lease(coordinator, run)
        lease.arm()
        coordinator.supplemental_runs = lambda: execution.active_runs(self.root)
        with patch.object(execution, "process_identity", return_value=None):
            self.assertEqual(coordinator.snapshot()["preparingProfiles"], [self.profile])
            with coordinator.operation():
                another = coordinator.claim(self.profile, concurrent=True)
            self.assertEqual(coordinator.run_slot(another), 1)
            self.assertTrue(lease.directory.exists())

    def test_corrupt_marker_uses_directory_binding_for_slot_reservation(self):
        coordinator = self.coordinator()
        lease = self.lease(coordinator, "b" * 32)
        (lease.directory / execution.MARKER).write_bytes(b"incomplete journal")
        coordinator.supplemental_runs = lambda: execution.active_runs(self.root)
        with coordinator.operation():
            another = coordinator.claim(self.profile, concurrent=True)
        self.assertEqual(coordinator.run_slot(another), 1)
        self.assertEqual(coordinator.snapshot()["runningCounts"], {})
        self.assertEqual(coordinator.snapshot()["preparingProfiles"], [self.profile])

    def test_different_child_identities_of_same_run_are_not_falsely_merged(self):
        coordinator = self.coordinator()
        run = coordinator.claim(self.profile, concurrent=True)
        coordinator.attach(run, self.self_process())
        extra = copy.deepcopy(coordinator.active_runs()[0])
        extra["process"]["birth"] = "different"
        extra["processAlive"] = False
        coordinator.supplemental_runs = lambda: [extra]
        self.assertEqual(len(coordinator.active_runs()), 2)
        self.assertEqual(coordinator.snapshot()["runningCounts"], {self.profile: 1})

    def test_same_run_from_different_sessions_is_not_falsely_merged(self):
        coordinator = self.coordinator()
        run = coordinator.claim(self.profile, concurrent=True)
        extra = copy.deepcopy(coordinator.active_runs()[0])
        extra["session"] = "e" * 24
        coordinator.supplemental_runs = lambda: [extra]
        self.assertEqual(len(coordinator.active_runs()), 2)

    def test_invalid_old_session_field_remains_reserved_and_never_hashes_or_merges(self):
        coordinator = self.coordinator()
        run = coordinator.claim(self.profile, concurrent=True)
        valid = copy.deepcopy(coordinator.active_runs()[0])
        coordinator.supplemental_runs = lambda: [valid]
        saved = json.loads(coordinator.path.read_text())
        for invalid in ([], {}, None, True, "unknown"):
            with self.subTest(session=invalid):
                atomic_json(coordinator.path, {**saved, "session": invalid})
                self.assertEqual(len(coordinator.active_runs()), 2)
                self.assertEqual(coordinator.snapshot()["runningProfiles"], [self.profile])
        atomic_json(coordinator.path, saved)

    def test_invalid_supplemental_rows_fail_with_controlled_error(self):
        coordinator = self.coordinator()
        coordinator.claim(self.profile, concurrent=True)
        valid = copy.deepcopy(coordinator.active_runs()[0])
        cases = [None, [], {}, {**valid, "stage": []}, {**valid, "slot": True},
                 {**valid, "session": []}, {**valid, "processAlive": True},
                 {**valid, "process": {"pid": True, "birth": "1"}}]
        for row in cases:
            with self.subTest(row=row):
                coordinator.supplemental_runs = lambda: [row]
                with self.assertRaises(ValueError):
                    coordinator.active_runs()
        coordinator.supplemental_runs = lambda: [valid] * (128 * 32 + 1)
        with self.assertRaises(ValueError):
            coordinator.snapshot()

    def test_provider_data_is_detached_and_arbitrary_fields_are_not_exposed(self):
        coordinator = self.coordinator()
        coordinator.claim(self.profile, concurrent=True)
        original = copy.deepcopy(coordinator.active_runs()[0])
        original["runId"] = "b" * 32
        original["slot"] = 1
        original["command"] = "private token"
        original["execution"] = {"status": "isolated", "scope": "classpath", "revisionId": "c" * 64,
                                 "fileCount": 1, "byteCount": 1, "command": "private token"}
        coordinator.supplemental_runs = lambda: [original]
        supplied = coordinator.active_runs()[-1]
        self.assertNotIn("command", supplied)
        self.assertNotIn("execution", supplied)
        self.assertEqual(original["command"], "private token")
        self.assertEqual(len(coordinator.active_runs("f" * 32)), 0)

    def windows_identity(self, pid, *, open_error=None, time_error=False, wait_state=258):
        def times(_handle, created, *_rest):
            created._obj.dwLowDateTime = 123
            return 0 if time_error else 1
        kernel = SimpleNamespace(OpenProcess=Mock(return_value=0 if open_error is not None else 42),
                                 CloseHandle=Mock(), GetProcessTimes=Mock(side_effect=times),
                                 WaitForSingleObject=Mock(return_value=wait_state),
                                 GetExitCodeProcess=Mock(return_value=0))
        with patch.object(sessions.os, "name", "nt"), \
                patch.object(ctypes, "WinDLL", return_value=kernel, create=True), \
                patch.object(ctypes, "get_last_error", return_value=open_error or 0, create=True):
            result = sessions.process_identity(pid)
        return result, kernel

    def test_windows_only_absent_pid_proves_exit_and_other_open_errors_are_unknown(self):
        absent, kernel = self.windows_identity(123, open_error=87)
        self.assertIsNone(absent)
        kernel.CloseHandle.assert_not_called()
        for error in (0, 5, 8, 6, 1450):
            with self.subTest(winerror=error):
                result, kernel = self.windows_identity(123, open_error=error)
                self.assertEqual(result, {"pid": 123, "birth": "unknown"})
                kernel.CloseHandle.assert_not_called()

    def test_windows_process_time_failure_is_unknown_and_closes_native_handle(self):
        result, kernel = self.windows_identity(123, time_error=True)
        self.assertEqual(result, {"pid": 123, "birth": "unknown"})
        kernel.CloseHandle.assert_called_once_with(42)

    def test_windows_signaled_process_is_dead_without_interpreting_exit_code_259(self):
        result, kernel = self.windows_identity(123, wait_state=0)
        self.assertIsNone(result)
        kernel.OpenProcess.assert_called_once_with(0x101000, False, 123)
        kernel.GetExitCodeProcess.assert_not_called()
        kernel.GetProcessTimes.assert_not_called()
        kernel.CloseHandle.assert_called_once_with(42)

    def test_windows_wait_failure_never_proves_exit(self):
        for state in (0xFFFFFFFF, 128, 17):
            with self.subTest(wait_state=state):
                result, kernel = self.windows_identity(123, wait_state=state)
                self.assertEqual(result, {"pid": 123, "birth": "unknown"})
                kernel.GetProcessTimes.assert_not_called()
                kernel.CloseHandle.assert_called_once_with(42)

    def test_windows_unsignaled_process_uses_creation_time_from_same_handle(self):
        result, kernel = self.windows_identity(123)
        self.assertEqual(result, {"pid": 123, "birth": "123"})
        kernel.WaitForSingleObject.assert_called_once_with(42, 0)
        self.assertEqual(kernel.GetProcessTimes.call_args.args[0], 42)
        kernel.CloseHandle.assert_called_once_with(42)

    def test_windows_resource_exhaustion_cannot_prune_a_live_revision(self):
        coordinator = self.coordinator()
        lease = self.lease(coordinator, "b" * 32)
        lease.arm()
        self.assertTrue(lease.attach(self.self_process()))
        uncertain, _ = self.windows_identity(os.getpid(), open_error=8)
        with patch.object(execution, "process_identity", return_value=uncertain):
            self.assertEqual(execution.prune(self.root), 0)
            with self.assertRaises(ValueError):
                execution.require_idle(self.root)
        self.assertTrue(lease.directory.exists())


if __name__ == "__main__":
    unittest.main()
