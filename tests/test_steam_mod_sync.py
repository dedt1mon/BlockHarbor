"""Two launchers on an in-memory authenticated carrier; no live Steam claim."""
from dataclasses import replace
import os
import socket
import struct
import sys
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from launcher import friend_join, room_wire, sessions, steam_lan_link as lan
from launcher.steam_invites import SteamInvites
from tests.test_lan_login import handshake
from tests.test_room_transport import Network
from tests.test_steam_lan_link import HOST, GUEST, OTHER
from tools.steam_bridge_smoke import EchoService


class ModHandshakeTests(unittest.TestCase):
    def setUp(self):
        self.net = Network()
        self.addCleanup(self.net.close)
        self.menu = "1" * 32
        self.world = SimpleNamespace(port=45567, valid=lambda: True, title="Мой мир")
        self.host = self.link(HOST)
        self.hashes = (b"a" * 64, b"b" * 64)
        self.host.inventory = Mock(return_value=self.hashes)
        self.connect()

    def link(self, name, version="1.12", loader="forge"):
        link = lan.SteamLanLink(version, self.net.add(name), clock=lambda: self.net.now)
        self.addCleanup(link.close)
        if loader:
            link.loader = loader
        self.assertTrue(link.start())
        return link

    def connect(self, *args):
        self.guest = self.link(GUEST, *args)
        self.hp, self.gp = self.net.connect(HOST, GUEST)
        self.api = SteamInvites(threading.RLock(), int(GUEST[6:]), None, clock=lambda: self.net.now)
        self.net.providers[GUEST].invite_api = lambda: self.api
        self.channel = Mock()
        self.channel.join.return_value = True

    def accept(self):
        self.api.receive(138, 0, struct.pack("!Q", int(HOST[6:])) + b"1.12")

    def pump(self, count=8, *, discover=False, step=0.05):
        for _ in range(count):
            self.net.now += step
            self.host.tick(self.world)
            rows = self.guest.tick(None, listening=self.menu, discover=discover)
        return rows

    def clicked(self):
        self.accept()
        self.pump()
        pending = self.guest.pending()
        self.assertIsNotNone(pending)
        return pending

    def restarted(self, pending):
        self.guest.close()
        self.connect()
        self.menu = "2" * 32
        self.assertFalse(self.guest.resume(pending, self.menu))  # waiting for authentication
        self.pump()
        self.assertTrue(self.guest.resume(pending, self.menu))
        self.pump()

    def test_listing_uses_sanitized_world_title_without_requesting_mods(self):
        self.world.title = "Мой мир §\u202e[/MOTD][AD]12[/AD]"
        self.guest.login_gate = object()
        rows = self.pump(discover=True)
        self.assertEqual(len(rows), 1)
        name, port = rows[0]
        self.assertTrue(name.startswith("Мой мир"))
        self.assertFalse(any(tag in name for tag in ("§", "[", "]", "\u202e")))
        self.assertEqual(self.guest._leases[self.gp].tunnel.address, ("127.0.0.1", port))
        self.assertIs(self.guest._tcp.login_gate, self.guest.login_gate)
        self.assertFalse(self.guest.joining())
        self.assertIsNone(self.guest.pending())
        self.assertFalse(self.guest.dispatch(self.channel))
        self.host.inventory.assert_not_called()

    def test_other_loader_version_or_old_build_cannot_negotiate(self):
        for args in (("1.12", "quilt"), ("1.12", "vanilla"), ("1.12.2", "forge"), ("1.12", None)):
            with self.subTest(args=args):
                self.guest.close()
                self.connect(*args)
                self.accept()
                self.assertEqual(self.pump(discover=True), ())
                self.assertFalse(self.guest.dispatch(self.channel))
                self.assertFalse(self.host._leases)
        self.host.inventory.assert_not_called()

    def test_first_announcement_waits_for_the_real_title_but_has_a_bounded_fallback(self):
        self.world.title = ""
        self.assertFalse(self.pump(discover=True))
        self.net.now += 2.6
        [(name, _)] = self.pump(discover=True)
        self.assertEqual(name, "Minecraft 1.12")
        self.host.title = "Тест"
        self.net.now += 2
        [(name, _)] = self.pump(discover=True)
        self.assertEqual(name, "Тест")

    def test_steam_acceptance_is_held_until_exact_preflight_approved_once(self):
        p = self.clicked()
        self.assertEqual((p.peer_id, p.menu, p.hashes, p.manual), (HOST, self.menu, self.hashes, False))
        self.assertFalse(self.guest.dispatch(self.channel))
        self.assertFalse(self.guest.approve(replace(p)))
        self.pump(20, step=2)  # slow catalog request while keepalive continues
        self.assertIs(p, self.guest.pending())
        self.assertTrue(self.guest.approve(p))
        self.assertFalse(self.guest.approve(p))
        self.assertIsNone(self.guest.pending())
        self.assertTrue(self.guest.dispatch(self.channel))
        self.assertFalse(self.guest.dispatch(self.channel))
        self.channel.join.assert_called_once()
        menu, port = self.channel.join.call_args.args
        self.assertEqual(menu, self.menu)
        self.assertTrue(self.guest.dispatched(port))
        self.assertFalse(self.guest.dispatched(port + 1))
        self.guest.abort()
        self.assertFalse(self.guest.dispatched(port))

    def test_manual_login_uses_existing_socket_and_never_requests_second_join(self):
        [(name, port)] = self.pump(discover=True)
        self.assertEqual(name, "Мой мир")
        self.assertFalse(self.guest.select(port + 1, "manual"))
        self.assertTrue(self.guest.select(port, "manual"))
        self.assertFalse(self.guest.select(port, "manual"))
        self.assertIsNone(self.guest.pending())
        self.pump(1)
        self.menu = False
        self.pump(12, step=0.15)
        p = self.guest.pending()
        self.assertTrue(p.manual)
        self.assertFalse(self.guest.dispatched(port))
        self.assertTrue(self.guest.approve(p))
        self.assertTrue(self.guest.dispatched(port))
        self.assertFalse(self.guest.dispatch(self.channel))
        self.channel.join.assert_not_called()
        self.menu = "3" * 32
        self.pump(discover=True)
        self.assertFalse(self.guest.dispatched(port))

    def test_manual_selection_restart_has_new_authority_and_same_world(self):
        [(_, port)] = self.pump(discover=True)
        self.menu = False
        self.assertTrue(self.guest.select(port, "manual"))
        self.pump(12, step=0.15)
        first = self.guest.pending()
        old_nonce = self.guest._leases[self.gp].tunnel.nonce
        self.restarted(first)
        second = self.guest.pending()
        self.assertNotEqual(old_nonce, self.guest._leases[self.gp].tunnel.nonce)
        self.assertFalse(second.manual)
        self.assertEqual(second.world, first.world)
        self.assertEqual(second.hashes, first.hashes)
        self.assertFalse(self.guest.approve(first))
        self.assertFalse(self.guest.dispatch(self.channel))
        self.assertTrue(self.guest.approve(second))
        self.assertTrue(self.guest.dispatch(self.channel))
        self.channel.join.assert_called_once()
        self.guest.abort()
        self.assertFalse(self.guest.resume(first, self.menu))  # one-shot continuation

    def test_same_host_reused_port_new_world_cannot_resume(self):
        p = self.clicked()
        self.world = SimpleNamespace(**vars(self.world))
        self.restarted(p)
        self.assertFalse(self.guest.joining())
        self.assertEqual(self.guest.failure(), "host-changed")
        self.assertFalse(self.guest.dispatch(self.channel))
        self.host.inventory.assert_called_once()

    def test_same_host_same_world_changed_inventory_cannot_resume(self):
        p = self.clicked()
        self.host.inventory.return_value = self.hashes[:1]
        self.restarted(p)
        self.assertFalse(self.guest.joining())
        self.assertEqual(self.guest.failure(), "inventory-changed")
        self.assertFalse(self.guest.dispatch(self.channel))

    def test_delayed_scan_empty_manifest_and_busy_transport(self):
        self.host.inventory.side_effect = [None, ()]
        self.accept()
        self.pump()
        self.assertIsNone(self.guest.pending())
        self.assertFalse(self.guest.dispatch(self.channel))
        with patch.object(self.net.transports[GUEST], "send_stream", side_effect=BufferError):
            self.pump(1, step=1)
        self.pump(10, step=0.1)
        p = self.guest.pending()
        self.assertEqual(p.hashes, ())
        self.assertTrue(self.guest.approve(p))
        self.assertTrue(self.guest.dispatch(self.channel))

    def test_host_failures_are_not_treated_as_an_empty_inventory(self):
        for data in (False, (b"x",), self.hashes * 2, tuple(i.to_bytes(64, "big") for i in range(281))):
            with self.subTest(kind=type(data)):
                self.host.inventory.return_value = data
                self.accept()
                self.pump(10, step=0.2)
                p = self.guest.pending()
                self.assertIs(p.hashes, False)
                self.assertFalse(self.guest.approve(p))
                self.assertFalse(self.guest.dispatch(self.channel))
                self.guest.abort()

    def test_original_240_hash_manifest_still_fits_one_frame(self):
        self.host.inventory.return_value = tuple(bytes([i]) * 64 for i in range(240))
        p = self.clicked()
        self.assertEqual(p.hashes, self.host.inventory.return_value)
        frames = [room_wire.decode(raw).payload for _, raw in self.net.providers[HOST].sent]
        self.assertEqual(sum(frame.startswith(lan._REPLY) for frame in frames), 1)
        self.assertLessEqual(max(map(len, frames)), room_wire.MAX_STREAM)

    def test_stale_click_and_expired_resume_cannot_approve(self):
        p = self.clicked()
        self.menu = "2" * 32
        self.pump()
        self.assertEqual(self.guest.failure(), "menu-changed")
        self.assertFalse(self.guest.approve(p))
        self.assertFalse(self.guest.dispatch(self.channel))
        self.net.now += lan._RESUME_SECONDS
        self.assertFalse(self.guest.resume(p, self.menu))

    def test_peer_loss_revokes_preflight_even_before_next_poll(self):
        p = self.clicked()
        self.net.providers[HOST].close_peer(self.hp)
        self.assertFalse(self.guest.approve(p))
        self.pump()
        self.assertFalse(self.guest.joining())
        self.assertEqual(self.guest.failure(), "disconnected")

    def test_bad_cookie_wrong_peer_and_malformed_hashes_cannot_release_gate(self):
        self.host.inventory.return_value = None
        self.accept()
        self.pump()
        job = self.guest._join
        prefix = lan._REPLY + job.tunnel.nonce + job.challenge
        transport = self.net.transports[HOST]
        for invalid in (lan._REPLY + bytes(48) + b"+", prefix + b"x", prefix + b"-x",
                        prefix + b"+" + bytes(63), prefix + b"+" + bytes(128),
                        prefix + b"+" + bytes(241 * 64)):
            transport.send_stream(self.hp, invalid)
        other = self.link(OTHER)
        wrong, _ = self.net.connect(OTHER, GUEST)
        for _ in range(5):
            other.tick(self.world)
            self.pump(1)
        self.net.transports[OTHER].send_stream(wrong, prefix + b"+")
        other.tick(self.world)
        self.pump()
        self.assertIsNone(self.guest.pending())
        self.assertFalse(self.guest.dispatch(self.channel))
        self.host.inventory.return_value = self.hashes
        self.pump(10, step=0.15)
        p = self.guest.pending()
        transport.send_stream(self.hp, prefix + b"+")
        self.pump()
        self.assertIs(p, self.guest.pending())
        self.assertEqual(p.hashes, self.hashes)

    def test_replayed_stale_or_wrong_lease_request_does_not_reveal_inventory(self):
        self.pump(discover=True)
        transport = self.net.transports[GUEST]
        transport.send_stream(self.gp, lan._ASK + bytes(48))
        self.pump(discover=True)
        self.host.inventory.assert_not_called()
        self.accept()
        self.pump(12, step=0.1)
        job = self.guest._join
        self.host.inventory.assert_called_once()
        transport.send_stream(self.gp, lan._ASK + job.tunnel.nonce + job.challenge)
        self.pump()
        self.host.inventory.assert_called_once()

    @unittest.skipUnless(sys.platform in {"win32", "linux"}, "Requires process-owned TCP sockets")
    def test_manual_login_restart_new_launcher_and_automatic_login_bytes(self):
        """Real sockets and two link pumps. Simulate only inventory, restart and remote Steam."""
        self.world = EchoService()
        self.world.title = "Остров"
        self.addCleanup(self.world.close)
        identity = sessions.process_identity(os.getpid())
        resume = []
        warnings = Mock()
        observed = SimpleNamespace(menu=self.menu, title=False, world=None, browsing=True,
                                   channel=SimpleNamespace(world=lambda: None))
        inventory = self.enterContext(patch.object(friend_join.friend_mods, "inventory", return_value=()))
        resolver = self.enterContext(patch.object(friend_join.friend_mods, "resolve",
            return_value=tuple(SimpleNamespace(digest=d) for d in self.hashes)))
        listing = self.enterContext(patch.object(friend_join, "announce"))

        def restart(ticket, old, still_selected):
            self.assertEqual(old, ())
            self.assertTrue(still_selected())
            resume.append(ticket)

        def start_guest(ticket=None):
            worker = friend_join.FriendJoin(None, "1.12", "forge", identity, restart, warnings, ticket)
            worker.attach(self.guest)
            self.addCleanup(worker.disconnect)
            return worker

        def until(done):
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline:
                self.net.now += 0.02
                self.host.tick(self.world)
                rows = self.guest.tick(None, listening=observed.menu, discover=not observed.title)
                worker.step(self.guest, observed, rows, self.net.now)
                self.guest.dispatch(self.channel)
                if done():
                    return
                time.sleep(0.004)
            self.fail("Steam mod-sync fixture timed out")

        worker = start_guest()
        until(lambda: listing.called and listing.call_args.args[0])
        [(name, port)] = listing.call_args.args[0]
        self.assertEqual(name, "Остров")
        self.host.inventory.assert_not_called()
        observed.menu, observed.browsing = False, False
        with socket.create_connection(("127.0.0.1", port), timeout=3) as sock:
            sock.sendall(handshake(port))
            until(lambda: resume)
            self.assertEqual(self.host._leases[self.hp].tunnel.snapshot()["streams"], 0)
            self.channel.join.assert_not_called()
            resolver.assert_called_once()
            self.assertEqual(resolver.call_args.args[0], self.hashes)
            worker.disconnect()
            self.guest.close()

        self.connect()
        inventory.return_value = self.hashes
        observed.menu, observed.title = "2" * 32, True
        worker = start_guest(resume[0])
        until(lambda: self.channel.join.called)
        menu, new_port = self.channel.join.call_args.args
        self.assertEqual(menu, observed.menu)
        observed.menu, observed.title = False, False
        with socket.create_connection(("127.0.0.1", new_port), timeout=3) as sock:
            packet = handshake(new_port) + b"\x02\0\0"
            sock.sendall(packet)
            sock.settimeout(0.01)
            echo = bytearray()

            def echoed():
                try:
                    echo.extend(sock.recv(128))
                except socket.timeout:
                    pass
                return len(echo) >= len(packet)

            until(echoed)
            self.assertEqual(echo, packet)
        self.channel.join.assert_called_once()
        self.assertEqual(len(resume), 1)
        self.assertEqual(self.host.inventory.call_count, 2)
        warnings.assert_not_called()


if __name__ == "__main__":
    unittest.main()
