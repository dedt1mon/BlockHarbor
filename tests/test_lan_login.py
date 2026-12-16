"""Exercise real local TCP and process ownership. The Steam carrier is simulated."""
import os
import socket
import sys
import time
import unittest

from launcher import lan_login, sessions, steam_bridge
from launcher.steam_bridge_endpoint import owns_connection
from tests.test_room_tcp import _TcpPair
from tests.test_steam_bridge import wait_until
from tools.steam_bridge_smoke import EchoService


def handshake(port, state=2, host=b"127.0.0.1\0FML2\0"):
    body = b"\0\xef\x05" + bytes([len(host)]) + host + port.to_bytes(2, "big") + bytes([state])
    return bytes([len(body)]) + body


class HandshakeTests(unittest.TestCase):
    def test_modern_forge_and_unmarked_legacy_game_entries(self):
        for host in (b"127.0.0.1", b"127.0.0.1\0FML\0", b"127.0.0.1\0FML2\0"):
            data = handshake(55555, host=host)
            for i in range(len(data)):
                self.assertIsNone(lan_login._intent(data[:i], 55555))
            self.assertEqual(lan_login._intent(data + b"\x02\0\0", 55555), "login")
            self.assertEqual(lan_login._intent(handshake(55555, 1, host), 55555), "status")
        self.assertEqual(lan_login._intent(b"\xfe\x01", 55555), "status")

    def test_malformed_handshakes_and_transfers_never_request_a_preflight(self):
        for payload in (b"\x80" * 5, b"\xff\x7f", b"\x81\0", handshake(45555), handshake(55555, 3),
                        handshake(55555, host=b"remote"), handshake(55555, 0)):
            with self.assertRaises(ValueError):
                lan_login._intent(payload, 55555)

    def test_before_1_7_legacy_connect(self):
        body = b"\x02\x4e\x00\x02\x00a\x00b\x00\x09" + "127.0.0.1".encode("utf-16-be") + (50001).to_bytes(4, "big")
        for i in range(len(body)):
            self.assertIsNone(lan_login._intent(body[:i], 50001, True))
        self.assertEqual(lan_login._intent(body, 50001, True), "login")
        self.assertEqual(lan_login._intent(b"\xfe", 50001, True), "status")
        with self.assertRaises(ValueError):
            lan_login._intent(body, 50000, True)


@unittest.skipUnless(sys.platform in {"win32", "linux"}, "Only supported on Windows and Linux")
class GateTests(unittest.TestCase):
    def setUp(self):
        self.identity = sessions.process_identity(os.getpid())
        self.gate = lan_login.LoginGate(self.identity)
        self.pair = pair = _TcpPair()
        self.echo = EchoService()
        self.addCleanup(self.echo.close)
        self.addCleanup(pair.close)
        self.host = pair.host.register_host(self.echo, alive=lambda: True)
        pair.host.allow_peer(self.host, pair.hp, alive=lambda: True)
        pair.guest.login_gate = self.gate
        self.guest = pair.guest.register_guest(pair.gp, self.host.nonce, alive=lambda: True)
        self.port = self.guest.address[1]

    def connect(self):
        sock = socket.create_connection(self.guest.address, timeout=3)
        self.addCleanup(sock.close)
        return sock

    def request(self):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            request = self.gate.poll()
            if request is not None:
                return request
            time.sleep(.01)
        self.fail("No login was held for preflight")

    def expect(self, sock, packet):
        result = bytearray()
        while len(result) < len(packet):
            data = sock.recv(len(packet) - len(result))
            self.assertTrue(data)
            result.extend(data)
        self.assertEqual(result, packet)

    def test_manual_click_waits_while_another_probe_can_continue(self):
        sock = self.connect()
        packet = handshake(self.port)
        sock.sendall(packet[:-1])
        time.sleep(.05)
        self.assertIsNone(self.gate.poll())
        self.assertEqual(self.host.snapshot()["streams"], 0)
        sock.sendall(packet[-1:] + b"\x01\0")
        request = self.request()
        self.assertTrue(request.confirmed())
        self.assertEqual(request.port, self.port)
        self.assertEqual(self.host.snapshot()["streams"], 0)
        status = self.connect()
        ping = handshake(self.port, 1) + b"\x01\0"
        status.sendall(ping)
        self.expect(status, ping)
        self.assertIsNone(self.gate.poll())
        self.assertTrue(request.alive())
        request.complete(True)
        request.complete(False)
        self.expect(sock, packet + b"\x01\0")
        self.assertFalse(request.alive())
        self.assertEqual(self.pair.errors, [])

    @unittest.skipUnless(socket.has_dualstack_ipv6(), "IPv4 mapped TCP unavailable")
    def test_dual_stack_guest_like_java(self):
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            sock.settimeout(3)
            sock.connect(("::ffff:127.0.0.1", self.port))
            packet = handshake(self.port, host=b"127.0.0.1")
            sock.sendall(packet)
            request = self.request()
            self.assertTrue(request.confirmed())
            request.complete(True)
            self.expect(sock, packet)

    def test_cancelled_login_cannot_trigger_late_approval(self):
        sock = self.connect()
        sock.sendall(handshake(self.port))
        request = self.request()
        sock.close()
        wait_until(lambda: not request.alive())
        self.assertFalse(request.confirmed())
        request.complete(True)
        wait_until(lambda: not self.guest.snapshot()["streams"])
        self.assertEqual(self.host.snapshot()["streams"], 0)

    def test_wrong_process_and_expired_request_fail_closed(self):
        sock = self.connect()
        sock.sendall(handshake(self.port))
        request = self.request()
        self.assertFalse(owns_connection(dict(self.identity, birth="unknown"), request._sock))
        self.assertFalse(owns_connection(dict(self.identity, birth=self.identity["birth"] + "0"), request._sock))
        request._deadline = 0
        request.complete(True)
        wait_until(lambda: not self.guest.snapshot()["streams"])
        self.assertEqual(self.host.snapshot()["streams"], 0)

    def test_declined_or_stale_login_never_opens_stream(self):
        sock = self.connect()
        sock.sendall(handshake(self.port))
        request = self.request()
        request.complete(False)
        request.complete(True)
        wait_until(lambda: not self.guest.snapshot()["streams"])
        self.assertEqual(self.host.snapshot()["streams"], 0)
        self.assertFalse(request.confirmed())

    def test_remote_ready_cannot_release_a_pending_local_login(self):
        sock = self.connect()
        sock.sendall(handshake(self.port))
        request = self.request()
        core = self.guest._bridge
        with self.assertRaises(steam_bridge.ProtocolError):
            core.receive(core.host, steam_bridge.encode(steam_bridge.READY, core.nonce, 1, 0))
        self.assertFalse(request.alive())
        request.complete(True)
        self.assertEqual(self.host.snapshot()["streams"], 0)


if __name__ == "__main__":
    unittest.main()
