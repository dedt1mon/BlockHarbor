"""Selected e4steam checks over two authenticated in-memory launcher carriers."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from launcher import (friend_mods, friend_session as sync, lifecycle,
                      privacy, private_mods, product, steam_lan, steam_lan_link)
from tests.test_friend_mods import jar, sha
from tests.test_room_transport import Network
from tests.test_steam_lan_link import HOST, GUEST, OTHER


def base36(value):
    result = ""
    while value:
        value, digit = divmod(value, 36)
        result = "0123456789abcdefghijklmnopqrstuvwxyz"[digit] + result
    return result or "0"


ADDRESS = "s-" + base36(int(HOST[6:])) + "-" + base36(2**128 - 1) + ".steam"
VERSION, LOADER = "1.20.1", "fabric"


def app(enabled=True):
    settings = {"allowPrivateMods": privacy.PRIVATE_AUTO if enabled else "0"}
    return SimpleNamespace(closing=threading.Event(), store=SimpleNamespace(get=settings.get))


class Session(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(product, "_identity", product.make_identity("development", "1" * 40)))
        self.enterContext(patch.object(steam_lan, "_platform", return_value=True))
        self.enterContext(patch.object(sync, "_DISCOVERY", 2))
        self.enterContext(patch.object(sync, "_RETRY", .1))
        self.api = self.enterContext(patch.object(friend_mods, "_metadata", return_value={}))
        self.net = Network()
        self.addCleanup(self.net.close)
        self.host, self.guest = self.add(HOST), self.add(GUEST)
        self.hp, self.gp = self.net.connect(HOST, GUEST)
        self.net.pump(4)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.source, self.target = self.root / "host", self.root / "guest"
        self.common = jar("common")
        for folder in (self.source, self.target):
            (folder / "mods").mkdir(parents=True)
            (folder / "mods" / "common.jar").write_bytes(self.common)
        self.content = jar("private", description="p" * 44000)
        self.status = Mock()

    def add(self, name):
        link = self.net.add(name)
        self.net.providers[name].local_identity = lambda: name[6:]
        return link

    def offer(self, enabled=True):
        stop = threading.Event()
        ready = threading.Event()

        def carrier():
            ready.set()
            return self.host

        factory = self.enterContext(patch.object(steam_lan_link, "_carrier", side_effect=carrier))
        pool = self.enterContext(ThreadPoolExecutor(max_workers=1))
        self.addCleanup(stop.set)
        host = pool.submit(sync.serve, app(enabled), self.source, VERSION, LOADER, ADDRESS,
                           lambda: not stop.is_set())
        self.assertTrue(ready.wait(1))
        factory.side_effect = None
        factory.return_value = self.guest
        return host, stop, factory

    def fetch(self, enabled=True, endpoint=ADDRESS, active=lambda: True):
        result = sync.fetch(app(enabled), self.target, VERSION, LOADER, endpoint, active, self.status)
        if result:
            self.addCleanup(private_mods.release, result[1])
        return result

    def test_server_only_does_not_trigger_relaunch(self):
        (self.source / "mods" / "server.jar").write_bytes(self.content)
        self.offer()
        with patch.object(friend_mods, "resolve", return_value=()):
            self.assertEqual(self.fetch(), ((sha(self.common),), ()))

    def test_canonical_owner_only(self):
        self.assertEqual(sync.owner(ADDRESS), HOST[6:])
        for bad in [None, b"", "", ADDRESS.upper(), ADDRESS + ".", ADDRESS + "\n",
                    ADDRESS + ":25565", "s-0-abc.steam", ADDRESS.replace("s-", "s-0"),
                    ADDRESS.replace(base36(2**128 - 1), base36(2**128)),
                    ADDRESS.replace(base36(int(HOST[6:])), base36(0x0110000100000000)),
                    "s-" + base36(0x0110000200000001) + "-a.steam"]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                sync.owner(bad)

    def test_private_before_login_verified_but_no_publication_and_no_code(self):
        (self.source / "mods" / "custom.jar").write_bytes(self.content)
        host, stop, _ = self.offer()
        hashes, files = self.fetch()
        self.assertEqual(set(hashes), {sha(self.common), sha(self.content)})
        self.assertEqual(len(files), 1)
        files[0].content.verify(files[0])
        self.assertEqual(files[0].content.chunk(0, len(self.content)), self.content)
        self.assertFalse((self.target / "mods" / "custom.jar").exists())
        messages = repr(self.status.mock_calls)
        self.assertNotIn("friendCode", messages)
        self.assertNotIn(ADDRESS, messages)
        self.assertIn("friendDownload", messages)
        self.assertFalse(any(ADDRESS.encode() in packet for p in self.net.providers.values()
                             for _, packet in p.sent))
        stop.set()
        host.result(timeout=2)

    def test_second_guest_after_decline_and_then_no_restart_when_matching(self):
        (self.source / "mods" / "custom.jar").write_bytes(self.content)
        host, stop, factory = self.offer()
        with self.assertRaisesRegex(ValueError, "приватности"):
            self.fetch(enabled=False)
        (self.target / "mods" / "custom.jar").write_bytes(self.content)
        other = self.add(OTHER)
        factory.return_value = other
        self.net.connect(HOST, OTHER)
        hashes, files = self.fetch(enabled=False)
        self.assertEqual(set(hashes), {sha(self.common), sha(self.content)})
        self.assertEqual(files, ())
        self.assertFalse(host.done())
        stop.set()
        host.result(timeout=2)

    def test_host_opt_out_aborts_after_proof(self):
        (self.source / "mods" / "custom.jar").write_bytes(self.content)
        self.offer(enabled=False)
        with self.assertRaisesRegex(ValueError, "приватности"):
            self.fetch()

    def test_unmatched_world_falls_back_without_catalog_or_guest_scan(self):
        self.offer()
        with patch.object(sync, "_DISCOVERY", .25), \
                patch.object(friend_mods, "_scan", wraps=friend_mods._scan) as scan:
            self.assertIsNone(self.fetch(endpoint=ADDRESS.rsplit("-", 1)[0] + "-1.steam"))
            self.assertNotIn(self.target, [call.args[0] for call in scan.call_args_list])
        self.api.assert_not_called()
        self.assertTrue(self.guest._closed)

    def test_matching_manifest_requires_no_private_permission_or_metadata(self):
        self.offer(enabled=False)
        self.assertEqual(self.fetch(enabled=False), ((sha(self.common),), ()))
        self.api.assert_not_called()

    def test_profile_change_after_binding_never_grants_another_steam_user(self):
        (self.source / "mods" / "custom.jar").write_bytes(self.content)
        self.offer()

        def change(*_):
            self.net.providers[GUEST].local_identity = lambda: OTHER[6:]
            return {}

        self.api.side_effect = change
        with self.assertRaisesRegex(ValueError, "Связь"):
            self.fetch()
        self.assertTrue(self.guest._closed)
        self.assertFalse((self.target / "mods" / "custom.jar").exists())

    def test_guest_cancels_mid_exchange_before_private_receipt(self):
        (self.source / "mods" / "custom.jar").write_bytes(self.content)
        self.offer()
        stop = threading.Event()

        def progress(update):
            if update.get("friendDownload"):
                stop.set()

        self.status.progress.side_effect = progress
        with self.assertRaises(lifecycle.OperationCancelled):
            self.fetch(active=lambda: not stop.is_set())
        self.assertTrue(self.guest._closed)
        self.assertFalse((self.target / "mods" / "custom.jar").exists())

    def test_declines_wrong_steam_owner_and_guest_proof_replay(self):
        owner = sync._WorldPair(self.host, VERSION, LOADER, ADDRESS, lambda: False,
                                host=True, deadline=float("inf"))
        guest = sync._WorldPair(self.guest, VERSION, LOADER, ADDRESS, lambda: False,
                                host=False, deadline=float("inf"))
        self.add(OTHER)
        _, wrong = self.net.connect(GUEST, OTHER)
        self.net.pump(3)
        # Even knowledge of the world and a valid tag does not make a third
        # friend the owner of the selected endpoint.
        challenge = b"H" + guest._nonce + owner._nonce
        guest._pair(wrong, challenge + guest._tag(wrong, challenge))
        self.assertIsNone(guest.peer)
        owner._pair(self.hp, b"Q" + guest._nonce + guest._tag(self.gp, b"Q" + guest._nonce))
        guest.poll()
        owner.poll()
        self.assertIs(owner.peer, self.hp)
        fresh = sync._WorldPair(self.host, VERSION, LOADER, ADDRESS, lambda: False,
                                 host=True, deadline=float("inf"))
        body = b"G" + guest._nonce + owner._nonce
        fresh._pair(self.hp, body + guest._tag(self.gp, body))
        self.assertIsNone(fresh.peer)

    def test_cancel_aborts_before_manifest_and_closes_guest(self):
        start = time.monotonic()
        with patch.object(steam_lan_link, "_carrier", return_value=self.guest):
            with self.assertRaises(lifecycle.OperationCancelled):
                self.fetch(active=lambda: time.monotonic() - start < .12)
        self.assertLess(time.monotonic() - start, 1)
        self.assertTrue(self.guest._closed)
        self.api.assert_not_called()

    def test_legacy_or_unavailable_helper_does_not_block_play(self):
        with patch.object(steam_lan_link, "_carrier", return_value=self.guest), \
                patch.object(self.guest, "refresh", return_value=False):
            self.assertIsNone(self.fetch())
        self.assertTrue(self.guest._closed)
        with patch.object(steam_lan_link, "_carrier") as carrier, \
                patch.object(product, "_identity", product.make_identity("stable", "c" * 40)):
            self.assertIsNone(self.fetch())
            carrier.assert_not_called()
