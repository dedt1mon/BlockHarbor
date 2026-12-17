"""Vanilla 1.8 → 1.8.9 under two distinct authenticated helper generations."""
from contextlib import closing
from hashlib import sha256
import hmac
import os
from pathlib import Path
import socket
import struct
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import Mock, patch

from launcher import lan_chat, product, sessions, steam_lan, steam_lan_link
from launcher.steam_invites import SteamInvites
from tests.test_room_transport import Network
from tests.test_steam_recovery_transport import GUEST, HOST, _controls, _login
from tools.steam_bridge_smoke import EchoService


class Legacy18Tests(unittest.TestCase):
    def setUp(self):
        self.net = Network()
        self.addCleanup(self.net.close)
        self.enterContext(patch.object(product, "_identity", product.make_identity("development", "e"*40)))
        self.world = self.enterContext(closing(EchoService()))
        self.host = self.link(HOST)
        self.host.enable_legacy18()
        self.host.title = "Мой мир"
        self.restart = Mock()
        self.notify = Mock()
        self.spawn("1.8", legacy_restart=self.restart)

    def link(self, user):
        link = steam_lan_link.SteamLanLink("1.8", self.net.add(user), clock=lambda: self.net.now)
        self.addCleanup(link.close)
        self.net.providers[user].local_identity = lambda: user[6:]
        self.assertTrue(link.start())
        return link

    def spawn(self, client, **args):
        if hasattr(self, "guest"):
            self.legacy.disconnect()
            self.guest.close()
            self.host.tick(self.world)
            self.net.now += 2
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.channel = lan_chat.Channel(root, "-javaagent:bh-lan.jar=" + client)
        self.menu = ("e" if client == "1.8" else "f") * 32
        (root / "bh-lan.menu").write_text(self.menu, encoding="ascii")
        self.lan = steam_lan.GameLan(None, "guest", "1.8", sessions.process_identity(os.getpid()),
                                     "ru", self.notify, channel=self.channel, **args)
        self.obs = self.lan.discovery
        self.obs.menu, self.obs.title = self.menu, True
        self.legacy = self.lan.legacy
        self.guest = self.link(GUEST)
        self.legacy.attach(self.guest)
        self.net.connect(HOST, GUEST)
        self.api = SteamInvites(threading.RLock(), int(GUEST[6:]), None, clock=lambda: self.net.now)
        self.net.providers[GUEST].invite_api = lambda: self.api

    def accept(self, version=b"1.8"):
        self.api.receive(138, 0, struct.pack("!Q", int(HOST[6:])) + version)

    def pump(self, count=24):
        for _ in range(count):
            self.net.now += .05
            self.host.tick(self.world)
            entries = self.guest.tick(None, listening=self.obs.menu or False, discover=self.obs.browsing)
            self.legacy.step(self.guest, entries, self.net.now)
            self.guest.dispatch(self.channel)
        return entries

    def receipt(self):
        self.accept()
        self.pump()
        self.restart.assert_called_once()
        receipt, selected = self.restart.call_args.args
        self.assertTrue(selected())
        self.assertEqual(receipt.peer_id, HOST)
        self.assertEqual(receipt.hashes, ())
        self.assertFalse(receipt.manual)
        self.assertEqual(receipt.menu, self.menu)
        self.assertFalse((self.channel.root / "bh-lan.join").exists())
        return receipt

    def test_accept_while_both_play_18_then_resume_on_new_guest_without_second_invite(self):
        receipt = self.receipt()
        before = _controls(self.net.providers[GUEST])
        challenge = next(before)
        self.spawn("1.8.9", legacy_resume=receipt)
        self.pump()
        self.assertTrue(receipt._consumed)
        self.assertFalse(self.guest.resume(receipt, self.menu))
        self.assertNotEqual(challenge, next(_controls(self.net.providers[GUEST])))
        self.restart.assert_called_once()
        self.notify.assert_not_called()
        record = (self.channel.root / "bh-lan.join").read_bytes()
        message, signature = record.rsplit(b" ", 1)
        self.assertEqual(signature, hmac.new(self.channel.join_key, message, sha256).hexdigest().encode())
        menu, port, _ = message.split()
        self.assertEqual(menu.decode(), self.menu)
        with socket.create_connection(("127.0.0.1", int(port)), timeout=3) as sock:
            sock.settimeout(.01)
            data = _login(int(port), 47, "vanilla")
            sock.sendall(data)
            deadline = time.monotonic() + 5
            received = bytearray()
            while len(received) < len(data) and time.monotonic() < deadline:
                self.pump(1)
                try:
                    received.extend(sock.recv(2048))
                except socket.timeout:
                    pass
            self.assertEqual(received, data)

    def test_world_replaced_on_same_host_cannot_reuse_acceptance(self):
        receipt = self.receipt()
        self.host.tick(None)
        self.spawn("1.8.9", legacy_resume=receipt)
        self.pump()
        self.assertTrue(receipt._consumed)
        self.assertFalse((self.channel.root / "bh-lan.join").exists())
        self.assertEqual(self.guest.failure(), "host-changed")

    def test_expired_selection_and_changed_steam_account_rejected(self):
        receipt = self.receipt()
        self.spawn("1.8.9", legacy_resume=receipt)
        self.net.providers[GUEST].local_identity = lambda: HOST[6:]
        self.pump()
        self.assertFalse(receipt._consumed)
        self.net.providers[GUEST].local_identity = lambda: GUEST[6:]
        self.net.now = receipt._expires + 1
        self.pump()
        self.assertFalse(receipt._consumed)
        self.assertFalse((self.channel.root / "bh-lan.join").exists())

    def test_changed_menu_revokes_return(self):
        receipt = self.receipt()
        self.spawn("1.8.9", legacy_resume=receipt)
        self.pump(1)
        self.obs.menu = "d"*32
        self.pump()
        self.assertFalse((self.channel.root / "bh-lan.join").exists())
        self.assertFalse(self.guest.joining())

    def test_old_menu_or_wrong_version_cannot_close_a_game(self):
        self.accept(b"1.8.9")
        self.pump()
        self.accept()
        self.pump(1)
        self.obs.menu = None
        self.obs.title = False
        self.pump()
        self.restart.assert_not_called()

    def test_signed_browser_view_without_nickname_or_synthetic_udp_and_no_implicit_join(self):
        self.obs.browsing = True
        self.obs.title = False
        entries = self.pump(50)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0][0], self.host.title)
        record = (self.channel.root / "bh-lan.worlds").read_bytes()
        message, signature = record.rsplit(b"\n", 1)
        self.assertEqual(signature, hmac.new(self.channel.join_key, message, sha256).hexdigest().encode())
        self.assertIn(self.host.title.encode(), message)
        self.assertNotIn(b"Fixture", message)
        self.assertNotIn(b"127.0.0.1", message)
        self.assertNotIn(b"steam:", message)
        self.restart.assert_not_called()
        self.assertFalse(self.guest.joining())
        self.assertFalse(self.channel.legacy_worlds("0"*32, entries))

    def test_owned_menu_with_unavailable_multicast_still_shows_a_single_steam_world(self):
        (self.channel.root / "bh-lan.ready").touch()
        with patch.object(steam_lan, "_udp_ports", side_effect=AssertionError("Multicast unavailable")):
            self.obs.update()
            self.assertTrue(self.obs.browsing)
            self.assertEqual(len(self.pump(48)), 1)
            (self.channel.root / "bh-lan.title").touch()
            self.obs.update()
            self.assertFalse(self.obs.browsing)
            (self.channel.root / "bh-lan.menu").unlink()
            self.obs.update()
            self.assertFalse(self.obs.browsing)
        self.restart.assert_not_called()

    def test_replayed_world_metadata_cannot_satisfy_fresh_challenge(self):
        self.obs.browsing = True
        self.obs.title = False
        self.pump(48)
        previous = [b for b in _controls(self.net.providers[HOST]) if b.startswith(steam_lan_link._LEGACY_WORLD)][-1]
        original = self.host._send
        def stale(peer, raw):
            return original(peer, previous if raw.startswith(steam_lan_link._LEGACY_WORLD) else raw)
        with patch.object(self.host, "_send", side_effect=stale):
            self.accept()
            self.pump(65)
        self.restart.assert_not_called()
        self.assertIsNone(self.guest.pending())

    def test_browser_click_requires_owned_login_status_ping_does_not_restart(self):
        self.obs.browsing = True
        self.obs.title = False
        port = self.pump(50)[0][1]
        header = _login(port, 47, "vanilla")
        for intent in (1, 2):
            with socket.create_connection(("127.0.0.1", port), timeout=3) as sock:
                sock.sendall(header[:-1] + bytes([intent]))
                if intent == 2:
                    self.obs.menu = None
                for _ in range(120):
                    self.pump(1)
                    if self.restart.called:
                        break
                    time.sleep(.005)
                if intent == 1:
                    self.restart.assert_not_called()
                else:
                    self.restart.assert_called_once()
                    receipt, selected = self.restart.call_args.args
                    self.assertTrue(receipt.manual)
                    self.assertTrue(selected())

    def test_compatible_guest_without_resume_requires_own_explicit_invitation(self):
        self.spawn("1.8.9")
        self.pump()
        self.assertIsNone(self.legacy.gate)
        self.assertFalse((self.channel.root / "bh-lan.join").exists())
        self.accept()
        self.pump()
        self.assertTrue((self.channel.root / "bh-lan.join").is_file())
        self.restart.assert_not_called()
