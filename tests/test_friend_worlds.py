"""Two isolated launcher exchanges. Discovery never grants a file or a game session."""
from pathlib import Path
import json
import tempfile
import time
import unittest
from unittest.mock import patch

from launcher import friend_worlds, room_exchange, room_transport
from launcher.store import Store
from tests.test_room_transport import MemoryProvider


class FriendDiscoveryTests(unittest.TestCase):
    def pair(self, *, guest_support=True):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        h, g = "steam:76561198000000001", "steam:76561198000000002"
        a, b = MemoryProvider(h), MemoryProvider(g)
        hosts, guests = room_transport.RoomTransport(a), room_transport.RoomTransport(b)
        self.host = room_exchange.RoomExchange(Store(root / "a"), hosts, source_resolver=self.fail, discovery=True)
        self.guest = room_exchange.RoomExchange(Store(root / "b"), guests, source_resolver=self.fail, discovery=guest_support)
        self.addCleanup(self.host.close)
        self.addCleanup(self.guest.close)
        self.assertEqual(a.starts + b.starts, 0)
        self.host.refresh()
        self.guest.refresh()
        # Each background poller may send hello immediately after authentication.
        # Publish both fixture links atomically before either can send a packet.
        with hosts._lock, guests._lock:
            ha, gb = hosts.authenticated(g, "Гость"), guests.authenticated(h, "Хозяин")
            a.links[ha], b.links[gb] = (b, gb), (a, ha)
        self.wait(lambda: self.host.current_peers() and self.guest.current_peers())
        self.host_peer, self.guest_peer = ha, gb

    def wait(self, predicate):
        end = time.monotonic() + 6
        while time.monotonic() < end:
            value = predicate()
            if value:
                return value
            time.sleep(.01)
        self.fail("Timed out waiting for friend presence")

    def test_steam_only_host_before_invite_request_and_world_change(self):
        self.pair()
        run, session = "a" * 32, "b" * 32
        self.host.observe_worlds([(run, "open-lan-required", None)])
        self.guest.refresh()
        self.wait(lambda: self.guest.worlds.remote)
        self.assertEqual(self.guest.world_state()["friends"], [])
        self.host.observe_worlds([(run, "ready", session)])
        self.guest.refresh()
        row = self.wait(lambda: self.guest.world_state()["friends"])[0]
        self.assertNotIn(session, json.dumps(row))
        self.assertNotIn(run, json.dumps(row))
        self.assertNotIn("765611980", json.dumps(row))
        self.assertFalse(row["waiting"])
        with self.assertRaises(ValueError):
            self.guest.ask_for_invite(row["peerId"], "c" * 32)
        self.guest.ask_for_invite(row["peerId"], row["token"])
        self.assertTrue(self.guest.world_state()["friends"][0]["waiting"])
        self.host.refresh()
        incoming = self.wait(lambda: self.host.world_state()["friends"])[0]
        self.assertTrue(incoming["requested"])
        for service in (self.host, self.guest):
            for name in ("rooms", "offers", "receives"):
                self.assertEqual(service.cached_state()[name], [])
        self.host.observe_worlds([(run, "ready", "d" * 32)])
        self.assertFalse(self.host.world_state()["friends"])
        self.guest.refresh()
        self.wait(lambda: any(item["token"] != row["token"] for item in self.guest.world_state()["friends"]))
        with self.assertRaises(ValueError):
            self.guest.ask_for_invite(row["peerId"], row["token"])
        self.host.observe_worlds([])
        self.guest.refresh()
        self.wait(lambda: not self.guest.world_state()["friends"])

    def test_previous_client_keeps_legacy_room_lists(self):
        self.pair(guest_support=False)
        self.host.observe_worlds([("a"*32, "ready", "b"*32)])
        with patch.object(self.guest, "_rooms_response", wraps=self.guest._rooms_response) as accept:
            self.guest.refresh()
            self.wait(lambda: accept.call_count)
            self.assertEqual(accept.call_args.args[1], [])
        self.assertTrue(self.guest.current_peers())
        self.assertFalse(self.host.worlds.tokens)
        self.assertEqual(self.guest.cached_state()["rooms"], [])

    def test_expired_or_forged_presence_cannot_authorize_or_be_replayed(self):
        self.pair()
        world = friend_worlds.FriendWorlds()
        peer = self.guest_peer
        with self.assertRaises(ValueError):
            world.receive(peer, 12, {"open":"a"*32, "ask":None, "rooms":[], "files":["data.jar"]})
        world.receive(peer, 13, {"open":"e"*32, "ask":None, "rooms":[]})
        world.receive(peer, 12, {"open":None, "ask":None, "rooms":[]})
        world.ask(peer, "e"*32)
        with patch.object(friend_worlds, "FRESH", -1):
            self.assertFalse(world.state([("g", peer)])["friends"])
            with self.assertRaises(ValueError):
                world.ask(peer, "e"*32)
        world.discard(peer)
        self.assertFalse(world.requests or world.remote)
