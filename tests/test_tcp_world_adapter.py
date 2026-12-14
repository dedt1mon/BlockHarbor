"""Owned-process authority and late/replayed Vanilla observation regressions."""
import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from launcher import execution_world_route as paths, sessions, tcp_world_adapter as adapter, tcp_world_launch as launch
from launcher.room_join_adapter import AdapterUnavailable


class TcpWorldAdapterTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.channel = self.root / "tcp-world"; self.channel.mkdir()
        descriptor = self.root / "inputs/a/tcp-world.txt"; descriptor.parent.mkdir(parents=True)
        raw = b"controlled private descriptor\n"; descriptor.write_bytes(raw)
        self.info = {"recipe": launch.RECIPE, "runId": "a" * 32, "profileId": "b" * 32, "slot": 0,
                     "nonce": "c" * 64, "inputDigest": "d" * 64}
        self.plan = launch.TcpWorldPlan(self.channel, descriptor, hashlib.sha256(raw).hexdigest(), self.info, raw,
                                       paths._parents(descriptor) + paths._parents(self.channel / "status.json"))
        self.process = SimpleNamespace(pid=os.getpid(), poll=lambda: None)
        self.identity = sessions.process_identity(os.getpid())
        self.bridge = adapter.TcpWorldBridge(self.plan)
        self.bridge.attach(self.process, self.identity)
        self.addCleanup(self.bridge.close)
        self.value = {"format": adapter.FORMAT, **self.info, "pid": os.getpid(), "sequence": 1,
                      "state": "ready", "ready": True, "worldSessionId": "e" * 32, "port": 25565}

    def publish(self, **changes):
        self.value.update(changes)
        path = self.channel / "next.tmp"
        path.write_text(json.dumps(self.value), encoding="utf-8")
        os.replace(path, self.channel / "status.json")

    def ready(self):
        self.publish()
        with self.assertRaises(AdapterUnavailable):
            self.bridge.read()
        self.publish(sequence=2)
        return self.bridge.read()

    def test_saved_status_needs_fresh_progress_before_authority(self):
        self.publish()
        for _ in range(3):
            with self.assertRaises(AdapterUnavailable) as error:
                self.bridge.read()
            self.assertEqual(error.exception.reason, "waiting")
        self.publish(sequence=2)
        self.assertEqual(self.bridge.read()["worldSessionId"], "e" * 32)

    def test_heartbeat_expires_without_advancement(self):
        with patch.object(adapter.time, "monotonic", return_value=10):
            self.ready()
        with patch.object(adapter.time, "monotonic", return_value=16):
            with self.assertRaises(AdapterUnavailable) as error:
                self.bridge.read()
            self.assertEqual(error.exception.reason, "adapter-unavailable")
        self.publish(sequence=3)
        with self.assertRaises(AdapterUnavailable):
            self.bridge.read()

    def test_replaced_ready_is_reread_as_closed_never_old_snapshot(self):
        self.ready()
        original, calls = adapter._read, []
        def racing_read(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                self.publish(sequence=3, state="closed", ready=False, worldSessionId=None, port=None)
                raise adapter._ReportChanged()
            return original(*args, **kwargs)
        with patch.object(adapter, "_read", side_effect=racing_read):
            current = self.bridge.read()
        self.assertEqual(len(calls), 2)
        self.assertEqual(current["state"], "closed")
        self.assertIsNone(current["port"])
        self.publish(sequence=4, state="ready", ready=True, worldSessionId="e" * 32, port=25565)
        with self.assertRaises(AdapterUnavailable):
            self.bridge.read()

    def test_observer_gap_cannot_be_hidden_by_a_late_advanced_sequence(self):
        with patch.object(adapter.time, "monotonic", return_value=10):
            self.ready()
        self.publish(sequence=99)
        with patch.object(adapter.time, "monotonic", return_value=16):
            with self.assertRaises(AdapterUnavailable) as error:
                self.bridge.read()
        self.assertEqual(error.exception.reason, "adapter-unavailable")

    def test_repeated_report_replacement_refuses_cached_ready(self):
        self.ready()
        with patch.object(adapter, "_read", side_effect=adapter._ReportChanged()) as read:
            with self.assertRaises(AdapterUnavailable) as error:
                self.bridge.read()
        self.assertEqual(read.call_count, 2)
        self.assertEqual(error.exception.reason, "waiting")

    def test_terminal_marker_is_checked_after_status_read(self):
        self.ready(); original = adapter._read
        def revoke_during_read(*args, **kwargs):
            raw = original(*args, **kwargs)
            (self.channel / "revoked").write_bytes(b"\x01")
            return raw
        with patch.object(adapter, "_read", side_effect=revoke_during_read):
            with self.assertRaises(AdapterUnavailable):
                self.bridge.read()
        (self.channel / "revoked").unlink()
        self.publish(sequence=3)
        with self.assertRaises(AdapterUnavailable):
            self.bridge.read()

    def test_same_sequence_cannot_change_world_or_port(self):
        self.ready(); self.publish(port=25566)
        with self.assertRaises(AdapterUnavailable):
            self.bridge.read()
        self.publish(sequence=3, port=25565)
        with self.assertRaises(AdapterUnavailable):
            self.bridge.read()

    def test_regressed_sequence_remains_terminal(self):
        self.ready(); self.publish(sequence=1)
        with self.assertRaises(AdapterUnavailable):
            self.bridge.read()
        self.publish(sequence=9)
        with self.assertRaises(AdapterUnavailable):
            self.bridge.read()

    def test_world_switch_requires_new_id_and_cannot_revive_retired_id(self):
        self.ready(); self.publish(sequence=3, worldSessionId="f" * 32)
        self.assertEqual(self.bridge.read()["worldSessionId"], "f" * 32)
        self.publish(sequence=4, worldSessionId="e" * 32)
        with self.assertRaises(AdapterUnavailable):
            self.bridge.read()

    def test_port_change_requires_a_fresh_world_epoch(self):
        self.ready(); self.publish(sequence=3, port=25566)
        with self.assertRaises(AdapterUnavailable):
            self.bridge.read()

    def test_departure_revokes_endpoint_and_old_world_id(self):
        self.ready(); self.publish(sequence=3, ready=False, state="closed", worldSessionId=None, port=None)
        self.assertIsNone(self.bridge.read()["port"])
        self.publish(sequence=4, ready=True, state="ready", worldSessionId="e" * 32, port=25565)
        with self.assertRaises(AdapterUnavailable):
            self.bridge.read()

    def test_menu_remote_and_unpublished_states_have_no_endpoint(self):
        self.ready()
        for sequence, state in enumerate(("menu", "remote", "waiting-game", "open-lan-required"), 3):
            self.publish(sequence=sequence, ready=False, state=state, worldSessionId=None, port=None)
            value = self.bridge.read()
            self.assertFalse(value["ready"])
            self.assertIsNone(value["port"])

    def test_wrong_process_generation_retires_observer(self):
        self.ready()
        with patch.object(sessions, "process_identity", return_value={"pid": os.getpid(), "birth": "1"}):
            with self.assertRaises(AdapterUnavailable) as error:
                self.bridge.read()
            self.assertEqual(error.exception.reason, "process-ended")
        with self.assertRaises(AdapterUnavailable):
            self.bridge.read()

    def test_modified_private_descriptor_revokes_observer(self):
        self.ready(); self.plan.descriptor.write_bytes(b"changed descriptor")
        with self.assertRaises(AdapterUnavailable):
            self.bridge.read()

    def test_mismatched_report_identity_cannot_be_adopted(self):
        for key, value in (("runId", "f" * 32), ("nonce", "f" * 64), ("inputDigest", "f" * 64), ("pid", os.getpid() + 1)):
            with self.subTest(key=key):
                bridge = adapter.TcpWorldBridge(self.plan); bridge.attach(self.process, self.identity)
                self.addCleanup(bridge.close)
                saved = copy.deepcopy(self.value)
                self.publish(**{key: value})
                with self.assertRaises(AdapterUnavailable):
                    bridge.read()
                self.value = saved

    def test_boolean_numeric_or_unknown_public_fields_are_refused(self):
        for delta in ({"port": True}, {"slot": False}, {"sequence": True}, {"pid": True}, {"state": "host"}, {"extra": "path"},
                      {"ready": False}, {"worldSessionId": "wrong"}, {"port": 0}, {"sequence": 2**53}):
            with self.subTest(delta=delta), self.assertRaises(ValueError):
                adapter.validate_status({**self.value, **delta})

    def test_report_copy_does_not_expose_mutable_authority(self):
        value = self.ready(); value["worldSessionId"] = "f" * 32
        self.assertEqual(self.bridge.read()["worldSessionId"], "e" * 32)

    def test_duplicate_or_unowned_registration_is_refused(self):
        manager = adapter.TcpWorldAdapters(); self.addCleanup(manager.close)
        manager.register(self.plan)
        self.assertIsNotNone(manager.get("a" * 32))
        with self.assertRaises(ValueError):
            manager.register(self.plan)
        with self.assertRaises(ValueError):
            manager.register({"runId": "a" * 32})
        manager.discard("a" * 32)
        self.assertIsNone(manager.get("a" * 32))
        manager.close()
        with self.assertRaises(ValueError):
            manager.register(self.plan)

    def test_bridge_will_not_attach_twice_or_adopt_unknown_birth(self):
        with self.assertRaises(ValueError):
            self.bridge.attach(self.process, self.identity)
        bridge = adapter.TcpWorldBridge(self.plan); self.addCleanup(bridge.close)
        with self.assertRaises(ValueError):
            bridge.attach(self.process, {"pid": os.getpid(), "birth": "unknown"})


if __name__ == "__main__":
    unittest.main()
