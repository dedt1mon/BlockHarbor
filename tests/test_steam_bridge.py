import io
import os
import queue
import socket
import struct
import sys
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from launcher import steam_bridge as bridge
from launcher.sessions import process_identity
from launcher.steam_bridge_endpoint import GameEndpoint, owns_listener
from launcher.steam_bridge_session import MAX_IPC, capability, packet, read_packet
from tools.steam_bridge_smoke import EchoService, probe


def wait_until(predicate, seconds=3):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("Condition was not reached before the bounded deadline")


class LocalTransport:
    """Reliable asynchronous test transport; does not simulate Steam authentication."""
    def __init__(self):
        self.queue = queue.Queue(maxsize=128)
        self.targets = {}
        self.errors = []
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self.pump, daemon=True)
        self.thread.start()

    def sender(self, source):
        return lambda peer, raw: self.queue.put((source, peer, raw), timeout=1)

    def pump(self):
        while not self.stopped.is_set():
            try:
                source, peer, raw = self.queue.get(timeout=0.05)
            except queue.Empty:
                continue
            try:
                self.targets[peer].receive(source, raw)
            except (ValueError, KeyError) as error:
                self.errors.append(error)

    def close(self):
        self.stopped.set()
        self.thread.join(timeout=1)


class SteamBridgeTests(unittest.TestCase):
    def test_real_tcp_round_trip_large_payload_and_half_close(self):
        echo = EchoService()
        link = LocalTransport()
        host = bridge.HostBridge(echo.port, echo.valid, link.sender(101))
        guest = bridge.GuestBridge(101, host.nonce, link.sender(202))
        self.addCleanup(echo.close); self.addCleanup(link.close)
        self.addCleanup(host.close); self.addCleanup(guest.close)
        link.targets.update({101: host, 202: guest})
        host.allow_peer(202)
        result = probe("127.0.0.1:" + str(guest.address[1]), 1024 * 1024)
        self.assertEqual(result["verifiedBytes"], 1024 * 1024)
        wait_until(lambda: host.snapshot()["streams"] == guest.snapshot()["streams"] == 0)
        self.assertEqual(link.errors, [])

    def test_guest_connection_epoch_distinguishes_reconnect_after_all_streams_close(self):
        echo = EchoService(); link = LocalTransport()
        host = bridge.HostBridge(echo.port, echo.valid, link.sender(101))
        guest = bridge.GuestBridge(101, host.nonce, link.sender(202))
        self.addCleanup(echo.close); self.addCleanup(link.close)
        self.addCleanup(host.close); self.addCleanup(guest.close)
        link.targets.update({101: host, 202: guest}); host.allow_peer(202)
        self.assertEqual(guest.snapshot()["connectionEpoch"], 0)
        old_receipts = []
        for expected in (1, 2):
            probe("127.0.0.1:" + str(guest.address[1]), 1024)
            wait_until(lambda: guest.snapshot()["streams"] == 0)
            snapshot = guest.snapshot()
            self.assertEqual(snapshot["connectionEpoch"], expected)
            self.assertNotIn(snapshot["connectionEpoch"], old_receipts)
            old_receipts.append(snapshot["connectionEpoch"])
        guest.close()
        self.assertTrue(guest.snapshot()["closed"])
        self.assertEqual(guest.snapshot()["connectionEpoch"], 2)
        self.assertEqual(link.errors, [])

    def test_stream_order_serializes_a_delayed_first_send(self):
        first_entered, release, second_finished = threading.Event(), threading.Event(), threading.Event()
        sent = []
        def send(peer, raw):
            if bridge.decode(raw)[3] == 0:
                first_entered.set()
                self.assertTrue(release.wait(2))
            sent.append(bridge.decode(raw)[3])
        core = bridge._Bridge(b"a" * 32, send)
        self.addCleanup(core.close)
        stream = core._reserve(1, 1)
        first = threading.Thread(target=core._out, args=(stream, bridge.DATA, b"a"))
        def second():
            core._out(stream, bridge.CLOSE); second_finished.set()
        first.start()
        self.assertTrue(first_entered.wait(1))
        later = threading.Thread(target=second); later.start()
        self.assertFalse(second_finished.wait(0.05))
        # Transport backpressure must not hold the global room lock.
        self.assertEqual(core.snapshot()["streams"], 1)
        release.set(); first.join(1); later.join(1)
        self.assertEqual(sent, [0, 1])

    def test_close_rejects_new_streams_before_closing_existing_sockets(self):
        core = bridge._Bridge(b"b" * 32, lambda *_: self.fail("Close must not wait on a transport send"))
        self.addCleanup(core.close)
        left, right = socket.socketpair(); self.addCleanup(right.close)
        core._reserve(1, 1, left)
        original = core._drop
        def observe(stream):
            with self.assertRaises(bridge.ProtocolError):
                core._reserve(2, 2)
            original(stream)
        with patch.object(core, "_drop", side_effect=observe):
            core.close()
        self.assertEqual(core.snapshot()["streams"], 0)
        self.assertEqual(left.fileno(), -1)

    def test_half_closed_stream_expires_without_a_remaining_reader(self):
        now = [0.0]
        core = bridge._Bridge(b"c" * 32, lambda *_: None, idle_seconds=1, clock=lambda: now[0])
        self.addCleanup(core.close)
        left, right = socket.socketpair(); self.addCleanup(right.close)
        stream = core._reserve(1, 1, left); stream.local_eof = True
        now[0] = 2
        wait_until(lambda: core.snapshot()["streams"] == 0)
        self.assertEqual(left.fileno(), -1)

    def test_permission_expiry_wrong_nonce_replay_and_bounds(self):
        now = [0.0]
        host = bridge.HostBridge(1, lambda: True, lambda *_: None, clock=lambda: now[0])
        self.addCleanup(host.close)
        with patch.object(host, "_connect"):
            for peer in (4, 5, 6):
                host.allow_peer(peer, expires_in=1)
            with self.assertRaises(bridge.ProtocolError):
                host.receive(7, bridge.encode(bridge.OPEN, host.nonce, 1, 0))
            with self.assertRaises(bridge.ProtocolError):
                host.receive(4, bridge.encode(bridge.OPEN, b"z" * 32, 1, 0))
            self.assertNotIn(4, host._grants)
            host.receive(5, bridge.encode(bridge.OPEN, host.nonce, 1, 0))
            with self.assertRaises(bridge.ProtocolError):
                host.receive(5, bridge.encode(bridge.OPEN, host.nonce, 1, 0))
            self.assertNotIn(5, host._grants)
            now[0] = 2
            with self.assertRaises(bridge.ProtocolError):
                host.receive(6, bridge.encode(bridge.OPEN, host.nonce, 1, 0))
        for raw in (b"x" * (bridge.MAX_FRAME + 1), b"x" * 48):
            with self.assertRaises(bridge.ProtocolError):
                bridge.decode(raw)
        with self.assertRaises(bridge.ProtocolError):
            bridge.encode(bridge.OPEN, host.nonce, 10, 0, b"127.0.0.1:22")

    def test_peer_limit_and_endpoint_shutdown(self):
        valid = [True]
        host = bridge.HostBridge(1, lambda: valid[0], lambda *_: None)
        self.addCleanup(host.close)
        with patch.object(host, "_connect"):
            host.allow_peer(2)
            for number in range(1, 5):
                host.receive(2, bridge.encode(bridge.OPEN, host.nonce, number, 0))
            with self.assertRaises(bridge.ProtocolError):
                host.receive(2, bridge.encode(bridge.OPEN, host.nonce, 5, 0))
            self.assertEqual(host.snapshot()["streams"], 0)
        valid[0] = False
        wait_until(lambda: host.snapshot()["closed"])
        self.assertEqual(host.snapshot()["reason"], "endpoint-closed")

    @unittest.skipUnless(sys.platform in ("linux", "win32"), "OS ownership adapter is Linux/Windows only")
    def test_owner_identity_claim_and_port_must_all_match(self):
        echo = EchoService(); self.addCleanup(echo.close)
        identity = process_identity(os.getpid())
        self.assertTrue(owns_listener(identity, echo.port))
        self.assertFalse(owns_listener({**identity, "birth": "unknown"}, echo.port))
        self.assertFalse(owns_listener({**identity, "birth": identity["birth"] + "0"}, echo.port))
        coordinator = SimpleNamespace(record_lock=threading.RLock(), closed=False,
                                      claims={"run": {"stage": "game", "process": identity}})
        endpoint = GameEndpoint(coordinator, "run", echo.port)
        self.assertTrue(endpoint.valid())
        coordinator.claims.pop("run")
        self.assertFalse(endpoint.valid())
        with self.assertRaises(ValueError):
            GameEndpoint(coordinator, "arbitrary", echo.port)
        echo.close()
        self.assertFalse(owns_listener(identity, echo.port))

    def test_private_ipc_rejects_length_before_reading_body_and_truncation(self):
        self.assertEqual(read_packet(io.BytesIO(packet(5, 0, b"payload"))), (5, 0, b"payload"))
        for length in (0, 4, MAX_IPC + 1, 2**32 - 1):
            with self.assertRaises(bridge.ProtocolError):
                read_packet(io.BytesIO(struct.pack("!I", length)))
        with self.assertRaises(EOFError):
            read_packet(io.BytesIO(packet(1, 2)[:-1]))

    def test_production_gate_cannot_be_opened_by_environment(self):
        with patch.dict(os.environ, {"SteamAppId": "480", "BLOCKHARBOR_STEAM_ENABLED": "1"}):
            self.assertFalse(capability()["available"])
            self.assertIsNone(capability()["appId"])


if __name__ == "__main__":
    unittest.main()
