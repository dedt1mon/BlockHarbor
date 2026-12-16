"""Steam invitation routing with deterministic IPC and an owned world."""
import struct
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from launcher import lan_chat, room_transport, steam_lan_link, steam_room_provider as native
from launcher.steam_invites import SteamInvites, _roster

ME = 76561198000000001
FRIEND = ME + 1
OTHER = ME + 2
KEY = "steam:" + str(FRIEND)


def contacts(*rows):
    return struct.pack("!H", len(rows)) + b"".join(
        struct.pack("!QBH", uid, online, len(label)) + label for uid, online, label in rows)


class Invitations(unittest.TestCase):
    def setUp(self):
        self.now = 1
        self.calls = []
        def issue(kind, body):
            self.calls.append((kind, body))
            return len(self.calls)
        self.api = SteamInvites(threading.RLock(), ME, issue, clock=lambda: self.now)
        self.panel = lan_chat.Invites("ru", "1.16.2")
        self.addCleanup(self.panel.close)
        self.world = SimpleNamespace(port=50001, valid=Mock(return_value=True))
        self.link = Mock(spec_set=["invite_api"])
        self.link.invite_api.return_value = self.api
        self.picker = self.enterContext(patch.object(self.panel, "_show"))

    def poll(self, clicked=False):
        self.panel.poll(self.link, self.world, clicked=clicked)

    def fallback(self):
        self.poll(True)
        self.assertEqual(self.calls, [(7, b"")])
        get, send = self.picker.call_args.args[1][3:5]
        self.assertEqual(get.state, "loading")
        self.api.receive(135, 1, contacts((OTHER, 0, b"Offline"), (FRIEND, 1, "Вадим".encode())))
        self.poll()
        self.assertEqual(get.state, "ready")
        self.assertEqual([r[1:] for r in get()], [("Вадим", "online"), ("Offline", "offline")])
        return get, send

    def test_no_implicit_window_or_automatic_roster(self):
        for _ in range(10):
            self.poll()
            self.now += 50
        self.picker.assert_not_called()
        self.assertEqual(self.calls, [])
        self.poll(True)
        self.poll(True)
        self.assertEqual(self.calls, [(7, b"")])
        self.picker.assert_called_once()

    def test_manual_empty_list_can_refresh(self):
        self.poll(True)
        get = self.picker.call_args.args[1][3]
        self.api.receive(135, 1, contacts())
        self.poll()
        self.assertEqual(get.state, "empty")
        self.now += 3.1
        self.poll()
        self.assertEqual(self.calls[-1], (7, b""))
        self.api.receive(135, 2, contacts((FRIEND, 1, b"Back online")))
        self.poll()
        self.assertEqual(get()[0][1], "Back online")
        self.picker.assert_called_once()

    def test_obsolete_overlay_callbacks_rejected(self):
        self.poll(True)
        for kind in (134, 137, 139):
            with self.assertRaises(ValueError):
                self.api.receive(kind, 0, b"")
        self.now += 5.1
        self.poll()
        self.assertEqual(self.calls, [(7, b""), (7, b"")])
        self.picker.assert_called_once()

    def test_friend_only_in_steam_is_invitable_and_acceptance_is_not_delivery(self):
        get, send = self.fallback()
        self.assertNotIn(str(FRIEND), str(get()))
        self.assertFalse(send(KEY))
        self.assertFalse(send(get()[1][0]))
        key = get()[0][0]
        self.assertTrue(send(key))
        self.assertTrue(send(key))  # repeated click before next poll
        self.poll()
        self.poll()
        self.assertEqual(self.calls[1:], [(8, struct.pack("!Q", FRIEND) + b"1.16.2")])
        self.assertEqual(get()[0][2], "sending")
        self.assertFalse(send(key))
        self.api.receive(136, 2, struct.pack("!QB", FRIEND, 1))
        self.poll()
        self.assertEqual(get()[0][2], "steam-sent")
        self.assertFalse(send(key))

    def test_new_world_ignores_delayed_roster_and_old_keys(self):
        self.poll(True)
        self.world = SimpleNamespace(port=50001, valid=lambda: True)
        self.poll(True)
        self.assertEqual([k for k, _ in self.calls], [7, 7])
        self.api.receive(135, 1, contacts((FRIEND, 1, b"Stale")))
        self.assertFalse(self.api.send(KEY))
        self.api.receive(135, 2, contacts((OTHER, 1, b"Current")))
        self.assertEqual(self.api.friends(), (("steam:" + str(OTHER), "Current", "online"),))
        self.panel.poll(self.link, None)
        self.assertIsNone(self.api.friends())
        self.assertFalse(self.api.send("steam:" + str(OTHER)))

    def test_no_invite_after_listener_lost_or_choice_changed(self):
        get, send = self.fallback()
        key = get()[0][0]
        self.assertTrue(send(key))
        self.world.valid.return_value = False
        self.poll()
        self.assertEqual(len(self.calls), 1)
        self.world.valid.return_value = True
        self.now += 3.1
        self.poll()
        self.assertTrue(send(key))
        self.api.receive(135, 2, contacts((FRIEND, 1, b"New Name")))
        self.poll()
        self.assertEqual(get()[0][1:], ("New Name", "online"))
        self.assertEqual([kind for kind, _ in self.calls], [7, 7])
        self.assertFalse(send(key))
        self.assertTrue(send(get()[0][0]))
        self.poll()
        self.assertEqual(self.calls[2:], [(8, struct.pack("!Q", FRIEND) + b"1.16.2")])

    def test_guest_picker_never_consumes_join_or_opens_a_window(self):
        self.api.receive(138, 0, struct.pack("!Q", FRIEND) + b"1.16.2")
        for clicked in (False, True):
            self.panel.poll(self.link, None, clicked)
        self.picker.assert_not_called()
        self.link.invite_api.assert_not_called()
        self.assertEqual(self.api.take_join("1.16.2", {KEY: "Peer"}), "Peer")

    def test_missing_steam_api_shows_only_unavailable_host_view(self):
        self.link.invite_api.return_value = None
        self.poll(True)
        get, send = self.picker.call_args.args[1][3:5]
        self.assertEqual(get.state, "unavailable")
        self.assertEqual(get(), ())
        self.assertFalse(send(KEY))
        self.assertFalse(self.calls)

    def test_rejects_unknown_user_mismatched_result_and_bad_versions(self):
        with self.assertRaises(ValueError):
            self.api.open("1.12 -join")
        get, send = self.fallback()
        self.assertFalse(self.api.send("steam:" + str(ME)))
        self.assertTrue(send(get()[0][0]))
        self.poll()
        with self.assertRaises(ValueError):
            self.api.receive(136, 2, struct.pack("!QB", OTHER, 1))
        with self.assertRaises(ValueError):
            self.api.receive(138, 0, struct.pack("!Q", FRIEND) + b"1.12 x")

    def test_guest_needs_authenticated_peer_matching_version_and_recent_acceptance(self):
        data = struct.pack("!Q", FRIEND) + b"1.12"
        self.api.receive(138, 0, data)
        self.assertIsNone(self.api.take_join("1.16.2", {KEY: "Friend"}))
        self.api.receive(138, 0, data)
        self.assertIsNone(self.api.take_join("1.12", {}))
        self.assertEqual(self.api.take_join("1.12", {KEY: "Friend"}), "Friend")
        self.assertIsNone(self.api.take_join("1.12", {KEY: "Friend"}))
        self.api.receive(138, 0, data)
        self.now += 16
        self.assertIsNone(self.api.take_join("1.12", {KEY: "Friend"}))

    def test_steam_click_cannot_follow_a_menu_change_while_peer_authenticates(self):
        data = struct.pack("!Q", FRIEND) + b"1.16.2"
        self.api.receive(138, 0, data)
        self.assertIsNone(self.api.take_join("1.16.2", {}, menu="title"))
        self.assertIsNone(self.api.take_join("1.16.2", {KEY: "Friend"}, menu="browser"))
        self.assertIsNone(self.api.take_join("1.16.2", {KEY: "Friend"}, menu="title"))

    def test_roster_does_not_trust_names_counts_duplicates_or_foreign_ids(self):
        row = (FRIEND, 1, b"Friend")
        for body in (b"", b"\x01\xff", contacts(row, row), contacts(row)[:-1],
                     contacts(row) + b"!", contacts((ME, 0, b"me")), contacts((1, 0, b"x")),
                     contacts((OTHER, 2, b"x")), contacts((OTHER, 1, b"x" * 129))):
            with self.assertRaises(ValueError):
                _roster(body, ME)
        name = _roster(contacts((FRIEND, 1, "One\u202e\r\nTwo".encode())), ME)
        self.assertEqual(name[KEY], ("One Two", True))

    def test_native_provider_full_ipc_only_for_active_process(self):
        provider = native.SteamRoomProvider()
        attempt = native._Attempt(None, None)
        provider._attempt = attempt
        attempt.request = 1
        attempt.controls[1] = (native._INIT, 0)
        self.assertIsNone(provider.invite_api())
        provider._event(attempt, native._READY, 1, struct.pack("!BIQ", 1, 480, ME))
        transport = room_transport.RoomTransport(provider)
        link = steam_lan_link.SteamLanLink("1.12", transport)
        self.assertIsNone(link.invite_api())
        link._endpoint = self.world
        api = link.invite_api()
        api.open("1.12")
        self.assertTrue(attempt.outgoing.empty())
        self.assertIsNone(api.friends())
        self.assertEqual(attempt.outgoing.get_nowait(), native._envelope(7, 2))
        provider._event(attempt, 135, 2, contacts((FRIEND, 1, b"Friend")))
        self.assertEqual(api.friends(), ((KEY, "Friend", "online"),))
        self.assertTrue(api.send(KEY))
        self.assertEqual(attempt.outgoing.get_nowait(), native._envelope(8, 3, struct.pack("!Q", FRIEND)+b"1.12"))
        provider._event(attempt, 136, 3, struct.pack("!QB", FRIEND, 0))
        self.assertEqual(api.friends()[0][2], "failed")
        self.assertFalse(attempt.peers)
        attempt.stop.set()
        self.assertFalse(api.send(KEY))
        self.assertIsNone(link.invite_api())
        self.assertTrue(attempt.outgoing.empty())
