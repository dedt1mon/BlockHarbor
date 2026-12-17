"""An accepted invitation must carry real TCP independently of mod exchange.

Only the Steam provider and the Minecraft application are fixtures. Exercise
the ordered carrier, host ownership checks and both loopback sockets. Match
the original discovery protocol on the wire, not just two matching peers.
"""
from contextlib import closing
import socket
import struct
import threading
import time
import unittest
from unittest.mock import Mock

from launcher import room_wire
from launcher.steam_invites import SteamInvites
from launcher.steam_lan_link import SteamLanLink
from tests.test_room_transport import Network
from tools.steam_bridge_smoke import EchoService


HOST = "steam:76561198000000001"
GUEST = "steam:76561198000000002"


def _varint(value):
    parts = bytearray()
    while value >= 128:
        parts.append(128 | (value & 127))
        value >>= 7
    parts.append(value)
    return bytes(parts)


def _login(port, protocol, loader):
    address = b"127.0.0.1" + (b"\0FML\0" if loader == "forge" else b"")
    body = b"\0" + _varint(protocol) + _varint(len(address)) + address + struct.pack("!HB", port, 2)
    return _varint(len(body)) + body


def _controls(provider):
    for _, raw in provider.sent:
        frame = room_wire.decode(raw)
        if frame.header["type"] == "stream" and frame.payload.startswith(b"BHSL"):
            yield frame.payload


class SteamRecoveryTransport(unittest.TestCase):
    def _round_trip(self, version, loader, protocol):
        network = Network()
        self.addCleanup(network.close)
        world = self.enterContext(closing(EchoService()))
        self.assertTrue(world.valid())

        def connect(name):
            link = SteamLanLink(version, network.add(name), clock=lambda: network.now)
            self.addCleanup(link.close)
            self.assertTrue(link.start())
            return link

        host, guest = connect(HOST), connect(GUEST)
        network.connect(HOST, GUEST)
        invitation = SteamInvites(threading.RLock(), int(GUEST[6:]), None, clock=lambda: network.now)
        network.providers[GUEST].invite_api = lambda: invitation
        channel = Mock()
        channel.join.return_value = True
        menu = "9" * 32

        def tick():
            network.now += .01
            host.tick(world)
            guest.tick(None, listening=menu, discover=False)
            guest.dispatch(channel)

        for _ in range(5):
            tick()
        channel.join.assert_not_called()
        encoded = version.encode("ascii")
        invitation.receive(138, 0, struct.pack("!Q", int(HOST[6:])) + encoded)
        for _ in range(12):
            tick()
        channel.join.assert_called_once()
        screen, port = channel.join.call_args.args
        self.assertEqual(screen, menu)
        self.assertTrue(1024 <= port <= 65535)

        # Exact v1 bytes: no loader tags, mod requests or new framing. Both
        # halves must work with a peer which only knows these two controls.
        queries = list(_controls(network.providers[GUEST]))
        replies = list(_controls(network.providers[HOST]))
        self.assertEqual(len(queries), 1)
        self.assertEqual(len(replies), 1)
        self.assertEqual(queries[0][:-16], b"BHSL\x01?" + encoded + b"\0")
        self.assertEqual(replies[0][:-32], b"BHSL\x01!" + encoded + b"\0" + queries[0][-16:])

        menu = None
        with socket.create_connection(("127.0.0.1", port), timeout=3) as sock:
            # Splitting the header checks that the transport forwards bytes
            # without waiting for a full Minecraft login or a manifest.
            data = _login(port, protocol, loader) + bytes(range(256)) * 128
            sock.settimeout(.02)
            for packet in (data[:1], data[1:]):
                sock.sendall(packet)
                echoed = bytearray()
                deadline = time.monotonic() + 5
                while len(echoed) < len(packet) and time.monotonic() < deadline:
                    tick()
                    try:
                        part = sock.recv(16384)
                    except socket.timeout:
                        continue
                    self.assertTrue(part, "Minecraft stream closed early")
                    echoed.extend(part)
                self.assertEqual(echoed, packet)
            self.assertTrue(guest.guest_connected())
            channel.join.assert_called_once()

    def test_vanilla_18(self):
        self._round_trip("1.8", "vanilla", 47)

    def test_vanilla_189(self):
        self._round_trip("1.8.9", "vanilla", 47)

    def test_vanilla_112(self):
        self._round_trip("1.12", "vanilla", 335)

    def test_forge_112(self):
        self._round_trip("1.12", "forge", 335)

    def test_vanilla_1162(self):
        self._round_trip("1.16.2", "vanilla", 751)

    def test_fabric_1162(self):
        self._round_trip("1.16.2", "fabric", 751)

    def test_quilt_1162(self):
        self._round_trip("1.16.2", "quilt", 751)

    def test_vanilla_1165(self):
        self._round_trip("1.16.5", "vanilla", 754)
