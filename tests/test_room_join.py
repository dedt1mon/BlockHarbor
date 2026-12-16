"""M4 through real local HTTP routes and two owned IPC child processes."""
import copy
from contextlib import contextmanager
import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
import time
import traceback
import unittest
from unittest.mock import Mock, call, patch
from urllib.error import HTTPError

from launcher import room_join_adapter, room_join_protocol, room_wire, sessions
from tools.fixtures import room_join as ipc_fixture
from tools.fixtures.room_join import Fixture, OwnedGame, HOST_STEAM, GUEST_STEAM, HOST_SESSION, WORLD


class RoomJoinFixtureWriterTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.path = self.root / "status.json"
        self.previous = {"sequence": 1, "whole": "previous report"}
        self.next_report = {"sequence": 2, "whole": "next report"}
        self.path.write_text(json.dumps(self.previous), encoding="utf-8")

    @staticmethod
    def denied(code=5):
        error = PermissionError("Controlled Windows publication denial")
        error.winerror = code
        return error

    def test_transient_windows_publication_retries_whole_report(self):
        replace = os.replace
        attempts = []
        def once_busy(temporary, target):
            attempts.append((temporary, target))
            self.assertEqual(json.loads(target.read_text("utf-8")), self.previous)
            self.assertEqual(json.loads(temporary.read_text("utf-8")), self.next_report)
            if len(attempts) == 1:
                raise self.denied()
            replace(temporary, target)
        with patch.object(ipc_fixture, "_WINDOWS", True), \
                patch.object(ipc_fixture.os, "replace", side_effect=once_busy), \
                patch.object(ipc_fixture.time, "monotonic", side_effect=[10.0, 10.1]), \
                patch.object(ipc_fixture.time, "sleep") as pause:
            ipc_fixture._atomic(self.path, self.next_report)
        self.assertEqual(len(attempts), 2)
        pause.assert_called_once_with(.01)
        self.assertEqual(json.loads(self.path.read_text("utf-8")), self.next_report)
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_persistent_windows_publication_fails_within_budget(self):
        with patch.object(ipc_fixture, "_WINDOWS", True), \
                patch.object(ipc_fixture.os, "replace", side_effect=self.denied()) as replace, \
                patch.object(ipc_fixture.time, "monotonic", side_effect=[10.0, 10.25, 10.75, 11.0]), \
                patch.object(ipc_fixture.time, "sleep") as pause:
            with self.assertRaises(PermissionError):
                ipc_fixture._atomic(self.path, self.next_report)
        self.assertEqual(replace.call_count, 3)
        self.assertEqual(pause.call_count, 2)
        self.assertEqual(json.loads(self.path.read_text("utf-8")), self.previous)
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_other_publication_failures_are_not_retried(self):
        for windows, error in ((False, self.denied()), (True, self.denied(87)),
                               (True, OSError("Controlled unrelated IO failure"))):
            with self.subTest(windows=windows, error=type(error).__name__), \
                    patch.object(ipc_fixture, "_WINDOWS", windows), \
                    patch.object(ipc_fixture.os, "replace", side_effect=error) as replace, \
                    patch.object(ipc_fixture.time, "sleep") as pause:
                with self.assertRaises(type(error)):
                    ipc_fixture._atomic(self.path, self.next_report)
            replace.assert_called_once()
            pause.assert_not_called()
            self.assertEqual(json.loads(self.path.read_text("utf-8")), self.previous)
            self.assertEqual(list(self.root.iterdir()), [self.path])


class RoomJoinFixtureShutdownTests(unittest.TestCase):
    def owned(self, alive_after_join, failure):
        child = OwnedGame.__new__(OwnedGame)
        child._process = Mock(pid=123)
        child._process.is_alive.side_effect = [True, alive_after_join]
        child.control = Mock()
        child.control.send.side_effect = failure
        events = Mock()
        events.attach_mock(child._process, "process")
        events.attach_mock(child.control, "control")
        return child, events

    def test_closing_pipe_still_reaps_owned_child_and_closes_parent_end(self):
        failure = BrokenPipeError(errno.EPIPE, "Owned child closed its control pipe")
        child, events = self.owned(False, failure)
        child.close()
        child.control.send.assert_called_once_with({"action": "stop"})
        child._process.join.assert_called_once_with(3)
        child._process.terminate.assert_not_called()
        child.control.close.assert_called_once_with()
        self.assertEqual(events.mock_calls[-1], call.control.close())

    def test_closing_pipe_uses_existing_owned_termination_bound_if_still_alive(self):
        failure = BrokenPipeError(errno.EPIPE, "Owned child closed its control pipe")
        child, events = self.owned(True, failure)
        child.close()
        child.control.send.assert_called_once_with({"action": "stop"})
        self.assertEqual(child._process.join.call_args_list, [call(3), call(3)])
        child._process.terminate.assert_called_once_with()
        self.assertEqual(events.mock_calls[-3:], [call.process.terminate(), call.process.join(3), call.control.close()])

    def test_unrelated_stop_errors_propagate_after_owned_cleanup(self):
        for failure in (OSError(errno.EIO, "Unrelated control IO failure"), RuntimeError("Unexpected stop failure")):
            with self.subTest(error=type(failure).__name__):
                child, events = self.owned(True, failure)
                with self.assertRaises(type(failure)) as raised:
                    child.close()
                self.assertIs(raised.exception, failure)
                child.control.send.assert_called_once_with({"action": "stop"})
                self.assertEqual(child._process.join.call_args_list, [call(3), call(3)])
                child._process.terminate.assert_called_once_with()
                self.assertEqual(events.mock_calls[-1], call.control.close())

    def test_acknowledged_freeze_is_bounded_and_requires_the_exact_reply(self):
        for available, response, error in ((False, None, TimeoutError),
                                           (True, {"action": "unrelated"}, ValueError)):
            with self.subTest(available=available):
                child = OwnedGame.__new__(OwnedGame)
                child.control = Mock()
                child.control.poll.return_value = available
                child.control.recv.return_value = response
                with self.assertRaises(error):
                    child.event("freeze", acknowledge=True)
                child.control.send.assert_called_once_with({"action": "freeze", "acknowledge": True})
                child.control.poll.assert_called_once_with(3)
                self.assertEqual(child.control.recv.call_count, int(available))

    def test_fault_requires_its_own_publication_acknowledgement(self):
        child = OwnedGame.__new__(OwnedGame)
        child.control = Mock()
        child.control.recv.return_value = {"action": "freeze-ack"}
        with self.assertRaises(ValueError):
            child.event("fault", acknowledge=True, fields={"ready": False})
        child.control.poll.assert_called_once_with(3)
        child.control.send.assert_called_once_with({"action": "fault", "acknowledge": True, "fields": {"ready": False}})

    def test_existing_unacknowledged_freeze_does_not_wait(self):
        child = OwnedGame.__new__(OwnedGame)
        child.control = Mock()
        child.event("freeze")
        child.control.send.assert_called_once_with({"action": "freeze"})
        child.control.poll.assert_not_called()
        child.control.recv.assert_not_called()


class RoomJoinFixtureReaderTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.path = self.root / "commands.json"
        self.previous = {"sequence": 1, "commands": [{"action": "revoke", "id": "a" * 32}]}
        self.next_command = {"sequence": 2, "commands": [{"action": "revoke", "id": "b" * 32}]}
        self.path.write_text(json.dumps(self.previous), encoding="utf-8")

    @staticmethod
    def denied():
        return PermissionError(errno.EACCES, "Controlled command open denial")

    def test_transient_windows_command_open_retries_complete_payload(self):
        read_text = Path.read_text
        attempts = []
        def replaced(path, encoding):
            attempts.append(path)
            if len(attempts) == 1:
                temporary = path.with_suffix(".next")
                temporary.write_text(json.dumps(self.next_command), encoding="utf-8")
                os.replace(temporary, path)
                raise self.denied()
            return read_text(path, encoding)
        with patch.object(ipc_fixture, "_WINDOWS", True), \
                patch.object(Path, "read_text", autospec=True, side_effect=replaced), \
                patch.object(ipc_fixture.time, "sleep") as pause:
            self.assertEqual(ipc_fixture._commands(self.path), self.next_command)
        self.assertEqual(attempts, [self.path, self.path])
        pause.assert_called_once_with(.005)
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_persistent_windows_command_denial_propagates_after_eight_reads(self):
        failure = self.denied()
        self.assertIsNone(getattr(failure, "winerror", None))
        with patch.object(ipc_fixture, "_WINDOWS", True), \
                patch.object(Path, "read_text", autospec=True, side_effect=failure) as read, \
                patch.object(ipc_fixture.time, "sleep") as pause:
            with self.assertRaises(PermissionError) as raised:
                ipc_fixture._commands(self.path)
        self.assertIs(raised.exception, failure)
        self.assertEqual(read.call_count, 8)
        self.assertEqual(pause.call_count, 7)
        self.assertTrue(all(call.args == (.005,) and not call.kwargs for call in pause.call_args_list))
        self.assertEqual(json.loads(self.path.read_text("utf-8")), self.previous)

    def test_other_command_read_failures_are_not_retried(self):
        for windows, failure in ((False, self.denied()),
                                 (True, PermissionError(errno.EPERM, "Unrelated permission failure")),
                                 (True, PermissionError("Missing errno")),
                                 (True, OSError(errno.EIO, "Unrelated IO failure")),
                                 (True, FileNotFoundError(errno.ENOENT, "Command disappeared"))):
            with self.subTest(windows=windows, error=type(failure).__name__, errno=failure.errno), \
                    patch.object(ipc_fixture, "_WINDOWS", windows), \
                    patch.object(Path, "read_text", autospec=True, side_effect=failure) as read, \
                    patch.object(ipc_fixture.time, "sleep") as pause:
                with self.assertRaises(type(failure)) as raised:
                    ipc_fixture._commands(self.path)
                self.assertIs(raised.exception, failure)
                read.assert_called_once_with(self.path, "utf-8")
                pause.assert_not_called()

    def test_malformed_commands_are_not_read_again(self):
        self.path.write_text('{"sequence":', encoding="utf-8")
        read_text = Path.read_text
        with patch.object(ipc_fixture, "_WINDOWS", True), \
                patch.object(Path, "read_text", autospec=True, side_effect=read_text) as read, \
                patch.object(ipc_fixture.time, "sleep") as pause:
            with self.assertRaises(json.JSONDecodeError):
                ipc_fixture._commands(self.path)
        read.assert_called_once_with(self.path, "utf-8")
        pause.assert_not_called()

    def test_command_denial_requires_an_ordinary_bounded_target(self):
        failure = self.denied()
        for mode in ("oversized", "replaced-by-directory"):
            with self.subTest(mode=mode):
                self.path.write_bytes(b"x" * (32769 if mode == "oversized" else 1))
                def denied(path, encoding):
                    if mode == "replaced-by-directory":
                        path.unlink()
                        path.mkdir()
                    raise failure
                with patch.object(ipc_fixture, "_WINDOWS", True), \
                        patch.object(Path, "read_text", autospec=True, side_effect=denied) as read, \
                        patch.object(ipc_fixture.time, "sleep") as pause:
                    with self.assertRaises(PermissionError) as raised:
                        ipc_fixture._commands(self.path)
                self.assertIs(raised.exception, failure)
                read.assert_called_once_with(self.path, "utf-8")
                pause.assert_not_called()
                if self.path.is_dir():
                    self.path.rmdir()


class RoomJoinTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.evidence = {}

    def fixture(self):
        return Fixture(self, self.root)

    def test_explicit_permission_and_independent_actual_game_receipts(self):
        f = self.fixture()
        with self.assertRaises(HTTPError):
            f.start()
        self.assertEqual(f.launches, [])
        with self.assertRaises(HTTPError):
            f.call(path="/api/room-join", auth=False)
        with self.assertRaises(HTTPError):
            f.call("roomJoinStart", targetId=f.target, revision=1, operationId=f.operation,
                   profileId=f.guest_files.pid, allowWithoutSteam=True)
        f.grant()
        ack = f.start()
        self.assertEqual(set(ack), {"roomJoin", "itemId", "job"})
        identifier = ack["itemId"]
        f.wait(lambda: f.joined_row(identifier)["phase"] == "connecting")
        child = f.launches[-1]["child"]
        f.wait(lambda: not f.guest_app.job_snapshot()["busy"])
        self.assertTrue(f.guest_app.job_snapshot()["ok"])
        self.assertEqual(f.guest_app.job_snapshot()["roomJoinId"], identifier)
        self.assertFalse(f.joined_row(identifier)["gameJoined"])
        child.event("guest", state="transport-connected")
        f.host_game.event("host", id=identifier, state="admitted")
        f.wait(lambda: f.joined_row(identifier)["transportConnected"])
        self.assertFalse(f.joined_row(identifier)["gameJoined"])
        child.event("guest", state="joined")
        time.sleep(.15)
        self.assertFalse(f.joined_row(identifier)["gameJoined"])
        f.host_game.event("host", id=identifier, state="joined")
        f.wait(lambda: f.joined_row(identifier)["gameJoined"])
        actual = f.call(path="/api/room-join")
        self.assertEqual(actual, room_join_protocol.validate_public_state(actual))
        self.assertFalse(f.joined_row(identifier)["canCancel"])
        with self.assertRaises(HTTPError):
            f.call("roomJoinCancel", joinId=identifier)
        identities = [sessions.process_identity(game.pid) for game in (f.host_game, child)]
        self.assertNotEqual(identities[0], identities[1])
        self.assertEqual(f.launches[-1]["guardCalls"], 3)
        self.evidence = {"processes": identities, "guardCalls": 3, "missingPermissionDenied": True,
            "extraFallbackDenied": True, "unauthenticatedDenied": True, "launchJobIsNotJoin": True,
            "transportIsNotJoin": True, "guestReceiptAloneIsNotJoin": True, "bothReceipts": "joined"}

    def test_source_loss_revokes_and_keeps_received_and_prepared_files(self):
        f = self.fixture()
        identifier, child = f.ready_attempt()
        before = (f.guest_files.folder / "mods/selected.jar").read_bytes()
        f.source.active = False
        f.wait(lambda: f.joined_row(identifier)["phase"] in room_join_protocol.TERMINAL)
        f.source.active = True
        with self.assertRaises(ValueError):
            f.gj.guard(identifier, f.operation, f.guest_files.pid)
        self.assertEqual(f.guest.resolve_received_target(f.target, 1), f.source.manifest)
        self.assertEqual(f.guest_app.guest_preparations.for_launch(f.operation, f.guest_files.pid)["manifest"], f.source.manifest)
        self.assertEqual((f.guest_files.folder / "mods/selected.jar").read_bytes(), before)
        self.assertIsNone(child.poll())
        self.evidence = {"phase": f.joined_row(identifier)["phase"], "oldGuardDenied": True,
                         "receivedFilesRetained": True, "preparedProfileRetained": True, "childNotKilled": True}

    def test_permission_regrant_does_not_revive_old_intent(self):
        f = self.fixture()
        f.grant()
        identifier = f.gj.begin(f.target, 1, f.operation, f.guest_files.pid)
        row = f.gj._joins[identifier]
        old = row["permissionId"]
        f.call("roomJoinRevoke", host=True, offerId=f.offer, revision=1)
        f.grant()
        self.assertNotEqual(old, f.hj._permissions[f.offer]["generation"])
        response = f.guest.join_request(row["context"], identifier, "admit", permission_id=old)
        self.assertEqual(response["state"], "unavailable")
        self.assertIsNone(response["alias"])
        self.assertFalse(f.hj._incoming)
        self.evidence = {"rotatedPermission": True, "oldGenerationDenied": True, "noAliasIssued": True}

    def test_cancel_survives_full_inspection_queue_and_never_reconnects(self):
        f = self.fixture()
        identifier, child = f.ready_attempt()
        # Stop inspection workers at a controlled callback while saturating the
        # optional queue. Critical cancellation has its own retained worker.
        gate = threading.Event()
        self.addCleanup(gate.set)
        for index in range(32):
            f.gj._submit(("owned-block", index), lambda: gate.wait(3))
        response = f.call("roomJoinCancel", joinId=identifier)
        self.assertEqual(next(row for row in response["roomJoin"]["joins"] if row["id"] == identifier)["phase"], "cancelled")
        bridge = f.gj.adapters.get(f.joined_row(identifier)["runId"])
        f.wait(lambda: (bridge.read()["guest"] or {}).get("state") == "cancelled")
        with self.assertRaises(ValueError):
            f.gj.guard(identifier, f.operation, f.guest_files.pid)
        self.assertIsNone(child.poll())
        self.assertEqual(f.guest.resolve_received_target(f.target, 1), f.source.manifest)
        gate.set()
        self.evidence = {"queueWasSaturated": True, "cancelAcknowledged": True, "oldGuardDenied": True,
                         "childNotKilled": True, "receivedFilesRetained": True}

    def test_reconnect_cannot_reuse_old_peer_context(self):
        f = self.fixture()
        identifier, _child = f.ready_attempt()
        old = f.gt.peers()[0]
        f.gt.disconnected(old)
        new = f.gt.authenticated(old.peer_id, old.display_name)
        self.assertIsNot(old, new)
        f.wait(lambda: f.joined_row(identifier)["phase"] in room_join_protocol.TERMINAL)
        with self.assertRaises(ValueError):
            f.gj.guard(identifier, f.operation, f.guest_files.pid)
        self.assertEqual(f.guest.resolve_received_target(f.target, 1), f.source.manifest)
        self.evidence = {"newPeerHandle": True, "oldContextDenied": True, "receivedFilesRetained": True}

    def test_final_guard_prevents_spawn_after_cancel_during_launch(self):
        f = self.fixture()
        f.grant()
        reached, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def delayed(*args, **options):
            reached.set()
            self.assertTrue(release.wait(5))
            options["before_start"]()
            raise AssertionError("Cancelled attempt reached the child spawn")
        from launcher import game
        with patch.object(game, "launch_local", side_effect=delayed):
            ack = f.start()
            self.assertTrue(reached.wait(5))
            f.call("roomJoinCancel", joinId=ack["itemId"])
            release.set()
            f.wait(lambda: not f.guest_app.job_snapshot()["busy"])
        self.assertFalse(f.guest_app.job_snapshot()["ok"])
        self.assertEqual(f.launches, [])
        self.assertEqual(f.joined_row(ack["itemId"])["phase"], "cancelled")
        self.evidence = {"finalGuardDenied": True, "spawnCount": 0, "phase": "cancelled"}

    def test_cancel_before_admission_reply_blocks_late_connect_publication(self):
        f = self.fixture()
        f.grant()
        reached, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        original = f.guest.join_request
        def delayed(context, join_id, operation, **kwargs):
            value = original(context, join_id, operation, **kwargs)
            if operation == "admit":
                reached.set()
                self.assertTrue(release.wait(5))
            return value
        with patch.object(f.guest, "join_request", side_effect=delayed):
            ack = f.start()
            self.assertTrue(reached.wait(5))
            identifier = ack["itemId"]
            f.call("roomJoinCancel", joinId=identifier)
            bridge = f.gj.adapters.get(f.joined_row(identifier)["runId"])
            f.wait(lambda: bridge.read()["commandSequence"] >= 1)
            release.set()
            f.wait(lambda: ("admit", identifier) not in f.gj._queued)
        self.assertIsNone(bridge.read()["guest"])
        self.assertEqual(f.joined_row(identifier)["phase"], "cancelled")
        self.evidence = {"cancelBeforeReply": True, "lateConnectDenied": True, "guestCommandState": None}

    def test_local_ipc_failure_does_not_suppress_remote_admission_revoke(self):
        f = self.fixture()
        identifier, child = f.ready_attempt()
        bridge = f.gj.adapters.get(f.joined_row(identifier)["runId"])
        original = bridge.command
        def unavailable(command, **kwargs):
            if command["action"] == "cancel":
                raise room_join_adapter.AdapterUnavailable("waiting")
            return original(command, **kwargs)
        with patch.object(bridge, "command", side_effect=unavailable):
            f.call("roomJoinCancel", joinId=identifier)
            f.wait(lambda: f.gj._joins[identifier].get("remoteCleanupDone"))
            f.wait(lambda: not any(row["id"] == identifier for row in f.hj._incoming.values()))
            self.assertIn(("cancel", identifier), f.gj._cleanups)
            self.assertFalse(f.gj._joins[identifier].get("localCleanupDone"))
        f.wait(lambda: ("cancel", identifier) not in f.gj._cleanups)
        self.assertEqual(bridge.read()["guest"]["state"], "cancelled")
        self.assertIsNone(child.poll())
        self.evidence = {"remoteRevokedWhileLocalUnavailable": True, "localRetryRetained": True,
                         "localRetryCompleted": True, "childNotKilled": True}

    def test_retired_admissions_are_pruned_without_replay_or_lifetime_exhaustion(self):
        f = self.fixture()
        f.grant()
        context = f.guest.guest_join_context(f.target, 1)
        permission = f.hj._permissions[f.offer]["generation"]
        def diagnostics():
            selected = f.hj._permissions[f.offer]
            bridge = selected["bridge"]
            current = sessions.process_identity(f.host_game.pid)
            with f.hj.adapters._lock:
                registered = f.hj.adapters._runs.get(bridge.info["runId"]) is bridge
            return {"attempt": index + 1, "permissionActive": selected["active"],
                    "childExit": f.host_game.poll(), "currentProcess": current,
                    "retainedProcess": bridge.process_identity,
                    "identityMatches": current == bridge.process_identity,
                    "bridgeRegistered": registered, "bridgeClosed": bridge._closed,
                    "closedReason": bridge._closed_reason, "submitted": bridge._submitted,
                    "ack": bridge._snapshot["commandSequence"] if bridge._snapshot else None,
                    "ipcFailures": f.ipc_failures[-3:]}
        for index in range(65):
            identifier = f"{index + 1:032x}"
            response = f.guest.join_request(context, identifier, "admit", permission_id=permission)
            if response["state"] != "ready":
                self.fail("Admission did not reach ready: " + repr({"state": response["state"],
                    "reason": response["reason"], **diagnostics()}))
            cancelled = f.guest.join_request(context, identifier, "cancel", permission_id=permission)
            self.assertEqual((cancelled["state"], cancelled["reason"]), ("revoked", "cancelled"))
            try:
                f.wait(lambda: not any(row["id"] == identifier for row in f.hj._incoming.values()))
            except AssertionError:
                self.fail("Retirement did not receive its native ACK: " + repr(diagnostics()))
        response = f.guest.join_request(context, identifier, "admit", permission_id=permission)
        self.assertEqual(response["state"], "unavailable")
        self.assertEqual(f.hj._incoming, {})
        self.assertEqual(len(f.hj._permissions[f.offer]["used"]), 65)
        self.evidence = {"completedAttempts": 65, "activeAttempts": 0, "consumedAttemptReplayDenied": True}

    def test_cancel_retries_non_ack_and_revokes_without_a_fresh_ipc_grant(self):
        f = self.fixture()
        identifier, child = f.ready_attempt()
        incoming = next(row for row in f.hj._incoming.values() if row["id"] == identifier)
        host_bridge = incoming["permission"]["bridge"]
        handler, permission = f.host._join_handler, f.hj._permission
        local = threading.local()
        calls, fresh_grants = [], []
        retry_entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def guarded_permission(context):
            if getattr(local, "cancel", False):
                fresh_grants.append(True)
                raise room_join_adapter.AdapterUnavailable("waiting")
            return permission(context)
        def cancellation(context, join_id, operation, generation):
            if operation != "cancel":
                return handler(context, join_id, operation, generation)
            calls.append(True)
            if len(calls) == 1:
                return room_join_protocol.reply("unavailable", "waiting")
            retry_entered.set()
            self.assertTrue(release.wait(3))
            local.cancel = True
            try:
                return handler(context, join_id, operation, generation)
            finally:
                local.cancel = False
        with patch.object(f.host, "_join_handler", new=cancellation), \
                patch.object(f.hj, "_permission", side_effect=guarded_permission):
            try:
                f.call("roomJoinCancel", joinId=identifier)
                self.assertTrue(retry_entered.wait(3))
                row = f.gj._joins[identifier]
                self.assertTrue(row["localCleanupDone"])
                self.assertFalse(row["remoteCleanupDone"])
                self.assertIn(("cancel", identifier), f.gj._cleanups)
                self.assertFalse(incoming["revoked"])
            finally:
                release.set()
            f.wait(lambda: ("cancel", identifier) not in f.gj._cleanups)
            f.wait(lambda: not any(row["id"] == identifier for row in f.hj._incoming.values()))
        self.assertEqual(fresh_grants, [])
        self.assertTrue(f.gj._joins[identifier]["remoteCleanupDone"])
        self.assertEqual(next(row for row in host_bridge.read()["grants"] if row["id"] == identifier)["state"], "revoked")
        self.assertIsNone(child.poll())
        # A late old-generation cleanup may still hold this retired row. Its
        # ACK cannot remove a replacement belonging to a newer generation.
        replacement = dict(incoming, permission=dict(incoming["permission"], generation="9" * 32))
        key = incoming["permission"]["context"].peer, identifier
        with f.hj._lock:
            f.hj._incoming[key] = replacement
            f.hj._revoke_admission(incoming)
        cleanup_key = "revoke", incoming["permission"]["generation"], identifier
        f.wait(lambda: cleanup_key not in f.hj._cleanups)
        self.assertIs(f.hj._incoming[key], replacement)
        with f.hj._lock:
            f.hj._incoming.pop(key)
        self.evidence = {"nonAckRetried": True, "existingCancelNeedsNoFreshGrant": True,
                         "nativeRevokeAcknowledged": True, "oldAckPreservesNewGeneration": True,
                         "childNotKilled": True}

    def test_cancel_before_admit_tombstones_the_exact_permission_generation(self):
        f = self.fixture()
        f.grant()
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        original = f.guest.join_request
        def delayed(context, join_id, operation, **kwargs):
            if operation == "admit":
                entered.set()
                self.assertTrue(release.wait(3))
            return original(context, join_id, operation, **kwargs)
        with patch.object(f.guest, "join_request", side_effect=delayed):
            ack = f.start()
            identifier = ack["itemId"]
            try:
                self.assertTrue(entered.wait(3))
                f.call("roomJoinCancel", joinId=identifier)
                f.wait(lambda: f.gj._joins[identifier].get("remoteCleanupDone"))
                permission = f.hj._permissions[f.offer]
                self.assertIn(identifier, permission["used"])
                self.assertFalse(any(row["id"] == identifier for row in f.hj._incoming.values()))
            finally:
                release.set()
            f.wait(lambda: ("admit", identifier) not in f.gj._queued)
        row = f.gj._joins[identifier]
        self.assertEqual(row["phase"], "cancelled")
        self.assertFalse(any(item["id"] == identifier for item in permission["bridge"].read()["grants"]))
        self.assertIsNone(f.gj.adapters.get(row["runId"]).read()["guest"])
        reply = original(row["context"], identifier, "cancel", permission_id=row["permissionId"])
        self.assertEqual((reply["state"], reply["reason"]), ("revoked", "cancelled"))
        self.assertEqual(len(permission["used"]), 1)
        unseen = "8" * 32
        reply = original(row["context"], unseen, "cancel", permission_id="0" * 32)
        self.assertEqual(reply["state"], "unavailable")
        self.assertNotIn(unseen, permission["used"])
        with f.hj._lock:
            permission["used"].update(f"{1000 + index:032x}" for index in range(255))
        reply = original(row["context"], unseen, "cancel", permission_id=row["permissionId"])
        self.assertEqual(reply["state"], "unavailable")
        self.assertEqual(len(permission["used"]), 256)
        self.assertNotIn(unseen, permission["used"])
        self.evidence = {"cancelBeforeAdmit": True, "generationTombstone": True,
                         "lateAllowDenied": True, "guestConnectAbsent": True,
                         "duplicateCancelIdempotent": True, "wrongGenerationDenied": True,
                         "tombstoneCapacityBounded": True}

    def test_custom_java_preserves_ordinary_play_but_rejects_required_join(self):
        f = self.fixture()
        from launcher import game
        from types import SimpleNamespace
        observed = []
        def boundary(*args, **options):
            observed.append(options)
            options["before_start"]()
            raise ValueError("controlled ordinary custom Java boundary")
        with patch.object(game, "prepare_launch", return_value=SimpleNamespace(
                version="1.21.1", loader="neoforge", loader_version="21.1.267", java="controlled-custom-java")), \
                patch.object(game, "launch_local", side_effect=boundary):
            f.call("play", id=f.guest_files.pid)
            f.wait(lambda: not f.guest_app.job_snapshot()["busy"])
            self.assertEqual(f.guest_app.job_snapshot()["message"], "controlled ordinary custom Java boundary")
            self.assertEqual(len(observed), 1)
            self.assertNotIn("join_context", observed[0])
            f.grant()
            ack = f.start()
            f.wait(lambda: not f.guest_app.job_snapshot()["busy"])
            self.assertFalse(f.guest_app.job_snapshot()["ok"])
            self.assertEqual(len(observed), 1)
            self.assertEqual(f.joined_row(ack["itemId"])["phase"], "failed")
        self.evidence = {"ordinaryBoundaryReached": True, "optionalAgentOmitted": True, "requiredJoinDeniedBeforeSpawn": True}

    def test_wire_and_public_dtos_refuse_ambiguous_authority(self):
        header = {"type": "join-request", "requestId": "1" * 32, "roomId": "2" * 32, "offerId": "3" * 32,
                  "snapshotId": "4" * 64, "revision": 1, "joinId": "5" * 32, "permissionId": "6" * 32, "operation": "admit"}
        self.assertEqual(room_wire.message(header), header)
        for changes in ({"peerId": "steam:" + HOST_STEAM}, {"operation": "switch-world"}, {"revision": True}, {"permissionId": None}):
            with self.assertRaises(ValueError):
                room_wire.message({**header, **changes})
        for operation in ([], {}, True, None):
            with self.assertRaises(room_wire.WireError):
                room_wire.message({**header, "operation": operation})
        with self.assertRaises(ValueError):
            room_wire.message(header, b"untrusted endpoint")
        with self.assertRaises(ValueError):
            room_join_protocol.reply("joined", "joined", worldSessionId=WORLD, hostSession="a" * 32, permissionId="b" * 32)
        self.evidence = {"peerIdentityRefused": True, "freeEndpointRefused": True, "unknownOperationRefused": True,
                         "falseJoinedRefused": True, "strictIntegerRevision": True}


class RoomJoinAdapterTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.evidence = {}

    def bridge(self, lease="lease"):
        child = OwnedGame(self.root / lease / "join", {"runId": "1" * 32, "profileId": "2" * 32,
                          "slot": 0, "expectedSteamId": HOST_STEAM}, "3" * 64, "host")
        bridge = room_join_adapter.RunBridge(child.plan)
        child.start()
        self.addCleanup(child.close)
        bridge.attach(child, sessions.process_identity(child.pid))
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                bridge.read()
                return child, bridge
            except room_join_adapter.AdapterUnavailable as error:
                self.assertEqual(error.reason, "waiting")
            time.sleep(.025)
        self.fail("Owned IPC child failed its progress baseline")

    def test_replaced_directory_cannot_adopt_copied_descriptor_and_report(self):
        child, bridge = self.bridge()
        child.event("freeze", acknowledge=True)
        self.assertIsNone(child.poll())
        before = child.directory
        moved = before.with_name("retired")
        before.rename(moved)
        shutil.copytree(moved, before)
        for name in ("descriptor.json", "status.json"):
            self.assertEqual((before / name).read_bytes(), (moved / name).read_bytes())
        self.assertIsNone(child.poll())
        with self.assertRaises(room_join_adapter.AdapterUnavailable) as rejected:
            bridge.read()
        self.assertEqual(rejected.exception.reason, "adapter-unavailable")
        self.assertIsNone(child.poll())
        self.evidence = {"replacedDirectoryDenied": True, "copiedDescriptorDenied": True}

    def test_wrong_nonce_and_pid_and_identity_do_not_become_ready(self):
        # Each mismatch has an independent live bridge, so an earlier terminal
        # identity failure cannot accidentally satisfy the nonce/PID assertions.
        for field in ("steamId", "nonce", "pid"):
            child, bridge = self.bridge("wrong-" + field)
            value = "76561198000000009" if field == "steamId" else "9" * 64 if field == "nonce" else child.pid + 1
            child.event("fault", acknowledge=True, fields={field: value})
            with self.assertRaises(room_join_adapter.AdapterUnavailable) as bad:
                bridge.read()
            self.assertEqual(bad.exception.reason, "identity-mismatch" if field == "steamId" else "adapter-unavailable")
        self.evidence = {"wrongIdentityDenied": True, "wrongNonceAndPidDenied": True}

    def test_report_regression_and_expired_progress_are_rejected(self):
        child, bridge = self.bridge()
        child.event("freeze", acknowledge=True)
        bridge.read()
        bridge._advanced = time.monotonic() - 10
        with self.assertRaises(room_join_adapter.AdapterUnavailable) as expired:
            bridge.read()
        self.assertEqual(expired.exception.reason, "waiting")
        bridge._sequence = 2**53 - 1
        with self.assertRaises(room_join_adapter.AdapterUnavailable):
            bridge.read()
        self.evidence = {"sequenceRegressionDenied": True, "expiredProgressDenied": True}

    def test_discard_closes_retained_bridge_reference(self):
        child, bridge = self.bridge()
        registry = room_join_adapter.JoinAdapters()
        registry._runs[child.info["runId"]] = bridge
        registry.discard(child.info["runId"])
        with self.assertRaises(room_join_adapter.AdapterUnavailable) as closed:
            bridge.read()
        self.assertEqual(closed.exception.reason, "process-ended")
        self.evidence = {"retainedReferenceClosed": True}

    def test_command_atomic_replace_retries_transient_sharing_but_is_bounded(self):
        child, bridge = self.bridge()
        original, calls = os.replace, []
        def sharing(source, target):
            calls.append(str(target))
            if len(calls) == 1:
                raise PermissionError("Controlled transient file sharing")
            return original(source, target)
        command = {"action": "allow", "id": "4" * 32, "alias": "5" * 32, "peerSteamId": GUEST_STEAM,
                   "worldSessionId": WORLD, "expiresAt": int(time.time() * 1000) + 60000}
        with patch.object(os, "replace", side_effect=sharing):
            value = bridge.command(command)
        self.assertEqual(value["commandSequence"], 1)
        self.assertGreaterEqual(len(calls), 2)
        before = time.monotonic()
        with patch.object(os, "replace", side_effect=PermissionError("Controlled persistent sharing")), self.assertRaises(PermissionError):
            bridge.command({"action": "revoke", "id": command["id"]}, timeout=.15)
        self.assertLess(time.monotonic() - before, 1)
        self.assertEqual(bridge._submitted, 1)
        self.assertEqual(list(child.directory.glob("command-*.tmp")), [])
        self.evidence = {"transientSharingRetried": True, "persistentSharingBounded": True,
                         "unpublishedSequenceNotAcknowledged": True, "temporaryFileRemoved": True}

    def test_identity_change_and_sequence_regression_never_revive_same_bridge(self):
        for index, (fault, why) in enumerate((("steamId", "identity-mismatch"), ("sequence", "session-changed"))):
            with self.subTest(fault=fault):
                child, bridge = self.bridge("lease-" + str(index))
                current = bridge.read()
                child.event("fault", acknowledge=True, fields={fault: "76561198000000009" if fault == "steamId" else 1})
                with self.assertRaises(room_join_adapter.AdapterUnavailable) as lost:
                    bridge.read()
                self.assertEqual(lost.exception.reason, why)
                child.event("fault", acknowledge=True, fields={fault: HOST_STEAM if fault == "steamId" else current["sequence"] + 100})
                with self.assertRaises(room_join_adapter.AdapterUnavailable) as reverted:
                    bridge.read()
                self.assertEqual(reverted.exception.reason, why)
        self.evidence = {"identityReversionDenied": True, "sequenceRecoveryDenied": True}

    def test_atomic_status_replacement_during_open_and_read_retries_old_inode(self):
        child, bridge = self.bridge()
        child.event("freeze", acknowledge=True)
        bridge.read()
        original = room_join_adapter._report_reader
        original_lstat = Path.lstat
        for moment in ("open", "read"):
            current = bridge.read()
            replacement = dict(current, sequence=current["sequence"] + 1)
            published = []
            reads = []
            held, final_checks = [None], []
            def final_path_stat(path, *args, **kwargs):
                if path == child.directory / "status.json" and moment == "read" and published and not final_checks:
                    self.assertIsNotNone(held[0])
                    self.assertFalse(held[0].closed, "Final path check released the old inode too early")
                    final_checks.append(True)
                return original_lstat(path, *args, **kwargs)
            def replace_report():
                path = child.directory / "replacement.tmp"
                path.write_bytes(room_wire.json_bytes(replacement))
                # The forced open-handle race needs Windows POSIX rename;
                # ordinary MoveFileEx rejects that still-open destination.
                sessions._replace_record(path, child.directory / "status.json")
                published.append(True)
            @contextmanager
            def replacing(path):
                if path.name == "status.json":
                    reads.append(True)
                with original(path) as stream:
                    if path.name != "status.json" or published:
                        yield stream
                        return
                    held[0] = stream
                    if moment == "open":
                        replace_report()
                        yield stream
                    else:
                        class DuringRead:
                            def fileno(self):
                                return stream.fileno()
                            def read(self, size):
                                data = stream.read(size)
                                replace_report()
                                return data
                        yield DuringRead()
            try:
                with patch.object(room_join_adapter, "_report_reader", new=replacing), \
                        patch.object(Path, "lstat", new=final_path_stat):
                    observed = bridge.read()
            except room_join_adapter.AdapterUnavailable as error:
                cause = error.__context__
                details = {"type": type(cause).__name__,
                           "frames": [Path(frame.filename).name + ":" + frame.name + ":" + str(frame.lineno)
                                      for frame in traceback.extract_tb(cause.__traceback__ if cause else None)]}
                for code in ("errno", "winerror"):
                    value = getattr(cause, code, None)
                    details[code] = value if type(value) is int else None
                self.fail("Atomic status replacement at " + moment + " failed: " + error.reason + "; " + repr(details))
            self.assertEqual(observed, replacement)
            self.assertFalse(bridge._closed)
            self.assertEqual(published, [True])
            self.assertEqual(len(reads), 2)
            self.assertEqual(final_checks, [True] if moment == "read" else [])
        self.evidence = {"replaceAfterOpenRetried": True, "replaceDuringReadRetried": True,
                         "newWholeReportAccepted": True, "oldUnlinkedInodeDiscarded": True,
                         "finalPathCheckKeepsSnapshotOpen": True}

    def test_preopen_stamp_mismatch_retries_only_a_proven_regular_replacement(self):
        original_reader, original_fstat = room_join_adapter._report_reader, os.fstat
        for mode in ("replacement", "same-inode", "hardlink", "descriptor"):
            with self.subTest(mode=mode):
                directory = self.root / mode
                directory.mkdir()
                target, temporary = directory / "status.json", directory / "replacement.tmp"
                target.write_bytes(b"old whole report")
                temporary.write_bytes(b"new whole report")
                if mode == "hardlink":
                    os.link(temporary, directory / "second-link")
                openings, byte_reads, published = [], [], []
                @contextmanager
                def receipt_order(path):
                    openings.append(True)
                    attempt = len(openings)
                    if attempt == 1:
                        # Produce a genuine changed same-inode stamp before
                        # opening, then schedule publication after the actual
                        # opened-stat receipt. No old bytes may be accepted.
                        before = path.stat()
                        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
                    with original_reader(path) as stream:
                        descriptor = stream.fileno()
                        class TrackedRead:
                            def fileno(self):
                                return descriptor
                            def read(self, size):
                                byte_reads.append(attempt)
                                return stream.read(size)
                        if attempt != 1:
                            yield TrackedRead()
                            return
                        observed = []
                        def opened_info(fd):
                            info = original_fstat(fd)
                            if fd == descriptor and not observed:
                                observed.append(True)
                                self.assertEqual(info.st_nlink, 1)
                                self.assertEqual((info.st_dev, info.st_ino), (before.st_dev, before.st_ino))
                                self.assertNotEqual(info.st_mtime_ns, before.st_mtime_ns)
                                if mode != "same-inode":
                                    sessions._replace_record(temporary, target)
                                    published.append(True)
                            return info
                        with patch.object(room_join_adapter.os, "fstat", side_effect=opened_info):
                            yield TrackedRead()
                with patch.object(room_join_adapter, "_report_reader", new=receipt_order):
                    if mode == "replacement":
                        self.assertEqual(room_join_adapter._read(target, 1024, mutable=True), b"new whole report")
                        self.assertEqual(len(openings), 2)
                        self.assertEqual(byte_reads, [2])
                    else:
                        with self.assertRaises(ValueError) as denied:
                            room_join_adapter._read(target, 1024, mutable=mode != "descriptor")
                        if mode == "descriptor":
                            self.assertEqual(str(denied.exception), "Immutable join descriptor changed")
                        self.assertEqual(len(openings), 1)
                        self.assertEqual(byte_reads, [])
                self.assertEqual(published, [] if mode == "same-inode" else [True])
        self.evidence = {"provenReplacementRetried": True, "sameInodeMutationDenied": True,
                         "hardlinkReplacementDenied": True, "immutableDescriptorDenied": True,
                         "oldReceiptDiscarded": True}

    def test_stale_unlinked_path_stat_requires_a_different_regular_target(self):
        from types import SimpleNamespace
        original_lstat, original_read_once = Path.lstat, room_join_adapter._read_once
        for moment in ("before-open", "after-read", "consecutive", "unresolved", "same-target"):
            with self.subTest(moment=moment):
                directory = self.root / moment
                directory.mkdir()
                target, temporary = directory / "status.json", directory / "replacement.tmp"
                target.write_bytes(b"old whole report")
                temporary.write_bytes(b"new whole report")
                intermediate = directory / "intermediate.tmp"
                if moment == "consecutive":
                    intermediate.write_bytes(b"discard this snapshot too")
                observations, published = [], []
                trigger = 2 if moment == "after-read" else 1
                def stale_receipt(path, *args, **kwargs):
                    info = original_lstat(path, *args, **kwargs)
                    if path != target:
                        return info
                    observations.append(True)
                    if (len(observations) != trigger and moment != "unresolved"
                            and not (moment == "consecutive" and len(observations) == 2)):
                        return info
                    if moment not in {"same-target", "unresolved"}:
                        # Hold the old snapshot while publishing an ordinary
                        # replacement. The controlled zero-link receipt also
                        # covers NT filesystems which expose pending deletion
                        # differently; current target identity remains real.
                        with sessions._record_reader(target) as held:
                            source = intermediate if moment == "consecutive" and len(observations) == 1 else temporary
                            sessions._replace_record(source, target)
                            info = os.fstat(held.fileno())
                        published.append(True)
                    fields = {name: getattr(info, name) for name in (
                        "st_mode", "st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")}
                    fields["st_file_attributes"] = getattr(info, "st_file_attributes", 0)
                    return SimpleNamespace(**fields, st_nlink=0)
                with patch.object(Path, "lstat", new=stale_receipt), \
                        patch.object(room_join_adapter, "_read_once", wraps=original_read_once) as attempts:
                    if moment in {"same-target", "unresolved"}:
                        with self.assertRaises(ValueError):
                            room_join_adapter._read(target, 1024, mutable=True)
                        self.assertEqual(attempts.call_count, 1)
                    else:
                        self.assertEqual(room_join_adapter._read(target, 1024, mutable=True), b"new whole report")
                        self.assertEqual(attempts.call_count, 2)
                if moment == "unresolved":
                    self.assertEqual(len(observations), 4)
                count = {"same-target": 0, "unresolved": 0, "consecutive": 2}.get(moment, 1)
                self.assertEqual(published, [True] * count)
        self.evidence = {"beforeOpenUnlinkedReceiptRetried": True, "afterReadUnlinkedReceiptRetried": True,
                         "sameTargetCannotProveReplacement": True, "newWholeReportAccepted": True}

    def test_java_fatal_reasons_are_terminal_but_guest_startup_is_recoverable(self):
        fatal = ("adapter-unavailable", "join-failed")
        recoverable = ("steam-starting", "steam-unavailable", "open-lan-required")
        for reason in (*fatal, *recoverable):
            with self.subTest(reason=reason):
                child, bridge = self.bridge(reason)
                child.event("fault", acknowledge=True, fields={"ready": False, "reason": reason, "steamId": None,
                                              "hostSession": None, "worldSessionId": None})
                if reason in fatal:
                    with self.assertRaises(room_join_adapter.AdapterUnavailable) as bad:
                        bridge.read()
                    self.assertEqual(bad.exception.reason, reason)
                else:
                    value = bridge.read()
                    self.assertEqual(value["reason"], reason)
                    self.assertFalse(value["ready"])
                    self.assertFalse(bridge._closed)
                child.event("fault", acknowledge=True, fields={"ready": True, "reason": "ready", "steamId": HOST_STEAM,
                                              "hostSession": HOST_SESSION, "worldSessionId": WORLD})
                if reason in fatal:
                    with self.assertRaises(room_join_adapter.AdapterUnavailable) as lost:
                        bridge.read()
                    self.assertEqual(lost.exception.reason, reason)
                else:
                    self.assertTrue(bridge.read()["ready"])
        self.evidence = {"fatalReasonsTerminal": True, "fatalReportCannotRecover": True,
                         "guestMenuAndSteamStartupRemainRecoverable": True}
