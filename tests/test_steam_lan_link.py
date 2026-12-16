"""Steam LAN routing through real loopback sockets and a controlled carrier."""
from concurrent.futures import ThreadPoolExecutor
import socket
import struct
import threading
from types import SimpleNamespace
import time
import unittest
from unittest.mock import Mock, patch

from launcher import product, room_transport, room_wire, steam_lan_link as lan
from launcher.steam_invites import SteamInvites
from tests.test_room_transport import Network, MemoryProvider
from tools.steam_bridge_smoke import EchoService, probe


HOST = "steam:76561198000000001"
GUEST = "steam:76561198000000002"
OTHER = "steam:76561198000000003"


class SteamLanLinkTests(unittest.TestCase):
    def setUp(self):
        self.net = Network()
        self.addCleanup(self.net.close)
        self.world = SimpleNamespace(port=45567, valid=lambda: True)

    def link(self, name, version="1.16.2"):
        link = lan.SteamLanLink(version, self.net.add(name), clock=lambda: self.net.now)
        self.addCleanup(link.close)
        self.assertTrue(link.start())
        return link

    def pair(self, *, version="1.16.2", guest=GUEST):
        self.host = self.link(HOST)
        self.guest = self.link(guest, version)
        self.hp, self.gp = self.net.connect(HOST, guest)

    def pump(self, rounds=5):
        for _ in range(rounds):
            self.assertEqual(self.host.tick(self.world), ())
            result = self.guest.tick(None)
        return result

    def test_factory_uses_eligible_game_only_helper_and_leaves_rooms_frozen(self):
        with patch("launcher.steam_room_provider.SteamRoomProvider", return_value=MemoryProvider(HOST)) as factory:
            for profile in ("stable", "development"):
                with patch.object(product, "_identity", product.make_identity(profile, "1" * 40)):
                    if profile == "stable":
                        any_stable = product.local_execution_enabled()
                    link = lan.SteamLanLink("1.16.2")
                    self.addCleanup(link.close)
                    self.assertEqual(link.start(), product.game_features_enabled())
                    self.assertFalse(product.room_features_enabled())
                    self.assertEqual(room_transport.create_transport().capability(), room_transport.unavailable())
            self.assertEqual(factory.call_count, 1 + int(any_stable))
        for version in ("24w01a", "b1.7.3", "1.16.2-rc1", "", "1.2\x00", 1):
            with self.assertRaises(ValueError):
                lan.SteamLanLink(version)

    def test_1162_real_tcp_round_trip_keepalive_and_second_connection(self):
        self.pair()
        self.world = EchoService()
        self.addCleanup(self.world.close)
        first = self.pump()
        self.assertEqual(len(first), 1)
        name, port = first[0]
        self.assertTrue(name)
        self.assertTrue(0 < port <= 65535)
        grant = self.host._leases[self.hp].tunnel
        with ThreadPoolExecutor(max_workers=1) as executor:
            for size in (1024 * 1024, 213):
                result = executor.submit(probe, "127.0.0.1:" + str(port), size)
                deadline = time.monotonic() + 10
                while not result.done() and time.monotonic() < deadline:
                    self.assertEqual(self.pump(1), first)
                    time.sleep(0.001)
                self.assertEqual(result.result(timeout=1)["verifiedBytes"], size)
                for _ in range(9):
                    self.net.now += lan._INTERVAL
                    self.assertEqual(self.pump(), first)
                    self.assertIs(self.host._leases[self.hp].tunnel, grant)
        for provider in self.net.providers.values():
            for _, raw in provider.sent:
                self.assertIn(room_wire.decode(raw).header["type"], {"hello", "ready", "stream", "stream-ack"})

    def test_no_endpoint_no_tunnel_no_host_for_other_version(self):
        self.pair(version="1.16.5")
        self.assertEqual(self.pump(), ())
        self.assertFalse(self.host._leases)
        self.assertFalse(self.guest._leases)
        self.world = None
        self.net.now += lan._INTERVAL
        self.assertEqual(self.pump(), ())
        self.assertFalse(self.host._leases)

    def test_twelve_sequential_game_connections_and_idle_browsing(self):
        self.pair()
        self.world = EchoService()
        self.addCleanup(self.world.close)
        listing = self.pump()
        self.assertFalse(self.guest.guest_connected())
        port = listing[0][1]
        for number in range(12):
            with socket.create_connection(("127.0.0.1", port), timeout=2) as client:
                client.sendall(bytes([number]))
                client.settimeout(0.005)
                deadline = time.monotonic() + 2
                while True:
                    self.assertEqual(self.pump(1), listing)
                    try:
                        self.assertEqual(client.recv(1), bytes([number]))
                        break
                    except socket.timeout:
                        self.assertLess(time.monotonic(), deadline)
                self.assertTrue(self.guest.guest_connected())
            deadline = time.monotonic() + 2
            while self.guest.guest_connected():
                self.assertLess(time.monotonic(), deadline)
                self.pump(1)
                time.sleep(0.002)
            self.net.now += lan._INTERVAL
            self.assertEqual(self.pump(), listing)
            self.assertFalse(self.guest.guest_connected())

    def test_no_sharing_before_approval_or_for_unowned_port(self):
        self.pair()
        self.world = None
        self.assertEqual(self.pump(), ())
        self.world = SimpleNamespace(port=45567, valid=lambda: False)
        self.net.now += lan._INTERVAL
        self.assertEqual(self.pump(), ())
        self.assertFalse(self.host._leases)

    def test_invalid_identity_cannot_receive_grant(self):
        self.pair(guest="steam:invalid")
        self.assertFalse(self.pump())
        self.assertFalse(self.host._leases)
        self.assertFalse(self.host._tcp._handles)

    def test_expired_announcement_removed_and_recovered_with_fresh_grant(self):
        self.pair()
        self.assertTrue(self.pump())
        old = self.guest._leases[self.gp].tunnel
        self.net.now += lan._LIFETIME + 1
        self.assertEqual(self.guest.tick(None), ())
        self.assertIsNone(old.address)
        self.assertTrue(self.pump())
        self.assertNotEqual(self.guest._leases[self.gp].tunnel.nonce, old.nonce)

    def test_renew_dormant_invitation_before_native_deadline(self):
        self.pair()
        self.assertTrue(self.pump())
        old = self.host._leases[self.hp]
        old.renew_after = self.net.now
        self.net.now += lan._INTERVAL
        self.assertTrue(self.pump())
        self.assertFalse(old.alive())
        self.assertNotEqual(self.guest._leases[self.gp].tunnel.nonce, old.tunnel.nonce)

    def test_world_change_even_on_reused_port_revokes_grant_and_old_announcement(self):
        self.pair()
        self.assertTrue(self.pump())
        old = self.host._leases[self.hp].tunnel
        self.world = SimpleNamespace(port=self.world.port, valid=lambda: True)
        self.host.tick(self.world)
        self.assertTrue(old.snapshot()["closed"])
        deadline = time.monotonic() + 2
        while self.guest.tick(None) and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertFalse(self.guest.tick(None))
        self.net.now += lan._INTERVAL
        self.assertTrue(self.pump())
        new = self.host._leases[self.hp].tunnel
        self.assertNotEqual(new.nonce, old.nonce)
        self.host.tick(None)
        self.assertTrue(new.snapshot()["closed"])

    def test_disconnect_reconnect_binds_exact_new_epoch(self):
        self.pair()
        self.assertTrue(self.pump())
        old = self.host._leases[self.hp].tunnel
        self.net.providers[HOST].close_peer(self.hp)
        self.net.transports[HOST].disconnected(self.hp)
        self.assertEqual(self.pump(), ())
        self.assertTrue(old.snapshot()["closed"])
        hp, gp = self.net.connect(HOST, GUEST)
        self.assertTrue(self.pump())
        self.assertNotIn(self.hp, self.host._leases)
        self.assertNotIn(self.gp, self.guest._leases)
        self.assertNotEqual(self.host._leases[hp].tunnel.nonce, old.nonce)
        self.assertIn(gp, self.guest._leases)

    def test_one_independent_grant_for_each_friend(self):
        self.pair()
        second = self.link(OTHER)
        hp, gp = self.net.connect(HOST, OTHER)
        for _ in range(8):
            self.pump(1)
            second.tick(None)
        self.assertEqual(len(self.host._leases), 2)
        one = self.guest._leases[self.gp].tunnel.nonce
        two = second._leases[gp].tunnel.nonce
        self.assertNotEqual(one, two)
        self.assertEqual(self.host._leases[hp].tunnel.nonce, two)
        second.close()
        self.assertTrue(self.pump())
        self.assertEqual(self.host._leases[self.hp].tunnel.nonce, one)

    def test_unsolicited_wrong_ticket_and_replayed_offers_cannot_renew(self):
        self.pair()
        self.net.pump(3)
        transport = self.net.transports[HOST]
        transport.send_stream(self.hp, self.host._offer + bytes(48))
        self.assertFalse(self.guest.tick(None))
        ticket = self.guest._tickets[self.gp].cookie
        offer = self.host._offer + ticket + b"1" * 32
        for bad in (offer + b"x", offer[0:-1], self.host._offer + b"Z" * 48):
            transport.send_stream(self.hp, bad)
            self.assertFalse(self.guest.tick(None))
        transport.send_stream(self.hp, offer)
        self.assertTrue(self.guest.tick(None))
        deadline = self.guest._leases[self.gp].expires
        self.net.now += 1
        transport.send_stream(self.hp, offer)
        self.guest.tick(None)
        self.assertEqual(self.guest._leases[self.gp].expires, deadline)
        self.assertFalse(transport._connections[GUEST].stream_outgoing)

    def test_delayed_responses_survive_a_retry_but_expired_ones_are_ignored(self):
        self.pair()
        self.net.pump(3)
        self.guest.tick(None)
        transport = self.net.transports[HOST]
        first = self.guest._tickets[self.gp]
        self.net.now = first.expires
        transport.send_stream(self.hp, self.host._offer + first.cookie + bytes(32))
        self.assertFalse(self.guest.tick(None))
        second = self.guest._tickets[self.gp]
        self.net.now += lan._INTERVAL + 1
        self.assertFalse(self.guest.tick(None))
        transport.send_stream(self.hp, self.host._offer + second.cookie + b"1" * 32)
        self.assertTrue(self.guest.tick(None))

    def test_poll_recovers_after_short_credit_exhaustion(self):
        self.pair()
        with patch.object(self.net.transports[GUEST], "send_stream", side_effect=BufferError):
            self.assertEqual(self.pump(), ())
        self.net.now += 0.2
        self.assertTrue(self.pump())

    def test_provider_loss_raises_for_retry_and_closes_listener(self):
        self.pair()
        self.assertTrue(self.pump())
        old = self.guest._leases[self.gp].tunnel
        with patch.object(self.net.providers[GUEST], "capability", return_value=room_transport.unavailable()):
            with self.assertRaises(OSError):
                self.guest.tick(None)
        self.assertIsNone(old.address)
        self.guest.close()
        self.guest.close()
        self.assertFalse(self.guest.start())

    def test_steam_names_are_safe_for_lan_motd(self):
        for text in ("[/MOTD][AD]9[/AD]§4\u202e", "\u202e", "Тест _🌏- игрок" * 10):
            safe = lan._name(SimpleNamespace(display_name=text))
            self.assertTrue(1 <= len(safe) <= 32)
            self.assertTrue(all(c.isalnum() or c in " ._-" for c in safe))

    def guest_menu(self, version="1.16.2"):
        self.pair(version=version)
        self.api = SteamInvites(threading.RLock(), int(GUEST[6:]), None, clock=lambda: self.net.now)
        self.net.providers[GUEST].invite_api = lambda: self.api
        self.menu = "9" * 32
        self.channel = Mock()
        self.channel.join.return_value = True

    def accept(self, name=HOST, version="1.16.2"):
        self.api.receive(138, 0, struct.pack("!Q", int(name[6:])) + version.encode("ascii"))

    def direct(self, rounds=5):
        for _ in range(rounds):
            self.host.tick(self.world)
            self.assertEqual(self.guest.tick(None, listening=self.menu, discover=False), ())
            self.guest.dispatch(self.channel)

    def test_title_idle_peer_frames_and_unsolicited_offers_never_join(self):
        self.guest_menu()
        self.direct()
        for packet in (lan._PREFIX + b"I1.16.2\0" + bytes(32), self.host._offer + bytes(48)):
            self.net.transports[HOST].send_stream(self.hp, packet)
        self.direct()
        self.assertFalse(self.guest.joining())
        self.assertFalse(self.guest._leases)
        self.assertFalse(self.host._leases)
        self.channel.join.assert_not_called()

    def test_accept_routes_one_authenticated_peer_and_stream_survives_leaving_title(self):
        self.guest_menu()
        self.world = EchoService()
        self.addCleanup(self.world.close)
        self.direct()
        self.accept()
        self.direct()
        self.assertTrue(self.guest.joining())
        self.channel.join.assert_called_once()
        menu, port = self.channel.join.call_args.args
        self.assertEqual(menu, self.menu)
        self.assertEqual(self.guest._leases[self.gp].tunnel.address, ("127.0.0.1", port))
        self.accept()
        self.direct()
        self.menu = False
        with socket.create_connection(("127.0.0.1", port), timeout=2) as sock:
            sock.settimeout(0.01)
            for _ in range(16):
                self.net.now += lan._INTERVAL
                sock.sendall(b"abc")
                deadline = time.monotonic() + 3
                response = b""
                while len(response) < 3 and time.monotonic() < deadline:
                    self.direct(1)
                    try:
                        response += sock.recv(3 - len(response))
                    except socket.timeout:
                        pass
                self.assertEqual(response, b"abc")
            self.assertTrue(self.guest.guest_connected())
            self.assertTrue(self.guest.joining())
        self.menu = "c" * 32
        self.direct()
        self.assertFalse(self.guest.joining())
        self.assertFalse(self.guest._leases)
        self.channel.join.assert_called_once()

    def test_accept_cannot_pick_a_namesake_or_open_a_listener_for_another_friend(self):
        self.guest_menu()
        other = self.link(OTHER)
        _, second = self.net.connect(OTHER, GUEST)
        # Same display name and separate Steam identities.
        with patch.object(lan, "_name", return_value="Player"):
            self.accept(OTHER)
            for _ in range(6):
                other.tick(self.world)
                self.direct(1)
        self.assertFalse(self.host._leases)
        self.assertEqual(list(self.guest._leases), [second])
        self.channel.join.assert_called_once_with(self.menu, self.guest._leases[second].tunnel.address[1])

    def test_wrong_version_and_world_closure_do_not_jump_to_another_server(self):
        self.guest_menu()
        self.accept(version="1.12")
        self.direct()
        self.assertFalse(self.guest.joining())
        self.world = None
        self.accept()
        self.direct()
        self.net.now += lan._LIFETIME + 1
        self.direct()
        self.assertFalse(self.guest.joining())
        self.assertFalse(self.guest._leases)
        self.channel.join.assert_not_called()

    def test_old_browser_grant_cannot_trigger_direct_play_without_fresh_response(self):
        self.guest_menu()
        self.assertTrue(self.pump())
        self.accept()
        self.guest.tick(None, listening=self.menu, discover=True)
        self.assertFalse(self.guest.dispatch(self.channel))
        self.host.tick(None)
        self.net.now += lan._LIFETIME + 1
        self.guest.tick(None, listening=self.menu, discover=False)
        self.assertFalse(self.guest.joining())
        self.channel.join.assert_not_called()

    def test_menu_change_before_handshake_discards_queued_request(self):
        self.guest_menu()
        self.direct()
        self.accept()
        self.direct(1)
        self.assertTrue(self.guest.joining())
        self.menu = "d" * 32
        self.direct()
        self.assertFalse(self.guest.joining())
        self.channel.join.assert_not_called()

    def test_host_or_busy_guest_does_not_defer_acceptance_until_next_title(self):
        self.guest_menu()
        self.accept()
        self.guest.tick(self.world, listening=self.menu)
        self.direct()
        self.menu = False
        self.accept()
        self.direct()
        self.menu = "b" * 32
        self.direct()
        self.assertFalse(self.guest.joining())
        self.channel.join.assert_not_called()

    def test_stale_peer_epoch_cannot_reuse_acceptance_after_reconnect(self):
        self.guest_menu()
        self.direct()
        self.accept()
        self.direct(1)
        self.assertTrue(self.guest.joining())
        self.net.providers[GUEST].close_peer(self.gp)
        self.net.transports[GUEST].disconnected(self.gp)
        self.direct()
        self.assertFalse(self.guest.joining())
        self.hp, self.gp = self.net.connect(HOST, GUEST)
        self.direct()
        self.assertFalse(self.guest.joining())
        self.channel.join.assert_not_called()
