"""Deterministic tests for Vanilla 1.16.5, using no live Steam account."""
from io import BytesIO
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from launcher import friends, lan_chat, steam_lan, steam_lan_link
from launcher import steam_room_provider as native


class Recovery(unittest.TestCase):
    def setUp(self):
        self.now = 20.0
        self.channel = Mock()
        self.channel.clicked.return_value = False
        self.report, self.notify = Mock(), Mock()
        self.lan = steam_lan.GameLan(None, "host", "1.16.5", {}, "ru", self.notify,
                                      report=self.report, channel=self.channel)
        self.world = steam_lan._World(SimpleNamespace(port=51123, valid=lambda: True), "a" * 32, self.now)
        self.observer = self.lan.discovery
        self.observer.world = self.world
        self.observer.attached = True
        self.observer.update = Mock()
        self.links = []
        self.errors = []
        self.handoff = Mock()
        self.handoff.helper_busy.return_value = False
        self.handoff.yield_idle.return_value = False
        self.enterContext(patch.object(steam_lan, "_PlayPriority", return_value=self.handoff))
        self.enterContext(patch.object(steam_lan, "time", SimpleNamespace(monotonic=lambda: self.now)))
        self.enterContext(patch.object(steam_lan_link, "SteamLanLink", side_effect=self.new_link))
        self.bring_up = self.enterContext(patch.object(friends, "start_background"))
        self.lan.stop.wait = self.advance

    def advance(self, duration):
        self.now += max(0.25, duration)
        if self.now > 65:
            self.fail("loop did not recover")

    def new_link(self, version):
        self.assertEqual(version, self.lan.version)
        link = Mock()
        reason = self.errors.pop(0) if self.errors else None
        link.start.return_value = not reason
        link.failure_reason.return_value = reason
        link.failure_detail.return_value = "phase=before-ready event=read-eof exit=0xC0000005" if reason == "disconnected" else ""
        link.guest_connected.return_value = False
        link.joining.return_value = False
        link.tick.side_effect = self.tick
        self.links.append(link)
        return link

    def tick(self, host, **kwargs):
        if host is not None:
            self.assertIs(host, self.world)
            self.lan.stop.set()
        return ()

    def test_temporary_delay_retry_without_false_warning_or_repeated_client_start(self):
        self.errors = ["steam-client-not-running", "initialization-failed", "login-required"]
        self.lan._run()
        self.assertEqual(len(self.links), 4)
        for link in self.links:
            link.close.assert_called_once()
        self.bring_up.assert_called_once()
        self.channel.publish.assert_called_once_with(self.world, "ru", True)
        self.report.assert_not_called()
        self.notify.assert_not_called()

    def test_report_only_sustained_failure_then_recover_automatically(self):
        self.errors = ["login-required"] * 6
        self.lan._run()
        self.assertEqual(len(self.links), 7)
        self.bring_up.assert_not_called()
        self.channel.publish.assert_any_call(self.world, "ru", False, reason="login-required")
        self.channel.publish.assert_called_with(self.world, "ru", True)
        self.report.assert_called_once_with("login-required", steam_lan._REASONS["login-required"][0], 5, True, "")
        self.notify.assert_called_once()

    def test_five_native_exits_report_stage_and_recover_without_reopening_world(self):
        self.errors = ["disconnected"] * 5
        self.lan._run()
        self.assertEqual(len(self.links), 6)
        self.report.assert_called_once_with("disconnected", steam_lan._REASONS["disconnected"][0],
                                            5, True, "phase=before-ready event=read-eof exit=0xC0000005")
        self.channel.publish.assert_called_with(self.world, "ru", True)
        self.bring_up.assert_not_called()

    def test_1162_direct_browser_only_hides_the_synthetic_udp_listing(self):
        self.lan.version = "1.16.2"
        self.observer.world = None
        self.observer.browsing = True
        self.observer.attached = False
        self.observer.menu = None
        def tick(host, *, listening, discover):
            self.assertIsNone(host)
            self.assertTrue(discover)
            if self.now < 21:
                self.assertFalse(listening)
            elif not self.observer.attached:
                self.observer.attached = True
                self.observer.menu = "b" * 32
            elif self.now >= 22:
                self.assertEqual(listening, "b" * 32)
                self.links[0].joining.return_value = True
                self.lan.stop.set()
            return [("Friend", 55055)]
        self.tick = tick
        with patch.object(steam_lan.socket, "socket") as udp:
            self.lan._run()
        udp.assert_not_called()
        self.links[0].dispatch.assert_called_once_with(self.channel)
        self.report.assert_not_called()

    def test_no_tunnel_rows_across_launchers_with_or_without_hook(self):
        import json
        from launcher import e4steam
        from pathlib import Path
        catalog = json.loads(Path(steam_lan.__file__).with_name("vanilla_lan_catalog.json").read_bytes())
        self.observer.world = None
        self.observer.browsing = True
        def tick(*args, **kwargs):
            self.lan.stop.set()
            return [("Ded_Timon", 55055), ("Steam", 55555)]
        self.tick = tick
        pairs = set()
        with patch.object(steam_lan.socket, "socket") as udp:
            for loader in steam_lan._LOADERS:
                for version in steam_lan._RELEASES:
                    if (loader != "vanilla" and version not in steam_lan._published()[loader]) or e4steam.support(version, loader):
                        continue
                    self.assertIn(version, catalog["releases"])
                    if loader != "vanilla":
                        self.assertIn(version + "+" + loader, catalog["loaders"])
                    pairs.add((version, loader))
                    for channel in (None, self.channel):
                        self.lan.version = version
                        self.observer.channel = channel
                        self.observer.browsing = True
                        self.lan.stop.clear()
                        self.now = 20.0
                        self.lan._run()
                        self.links[-1].tick.assert_called_once()
                        udp.assert_not_called()
        self.assertIn(("1.12", "forge"), pairs)
        self.assertEqual(set(steam_lan._LOADERS), {l for v,l in pairs})
        self.assertGreaterEqual(len(pairs), 160)
        self.report.assert_not_called()

    def test_busy_helper_is_not_reported_as_missing_steam(self):
        self.handoff.helper_busy.side_effect = [True] * 5 + [False]
        self.lan._run()
        self.assertEqual(len(self.links), 1)
        self.assertEqual(self.report.call_args.args[0], "helper-busy")
        self.bring_up.assert_not_called()

    def test_title_to_singleplayer_to_open_world_keeps_one_link_and_no_early_discovery(self):
        self.observer.world = None
        self.observer.title = True
        def state():
            self.observer.title = self.now < 21
            self.observer.menu = "a" * 32 if self.observer.title else None
            if self.now >= 24:
                self.observer.world = self.world
        self.observer.update.side_effect = state
        self.lan._run()
        self.assertEqual(len(self.links), 1)
        link = self.links[0]
        link.tick.assert_any_call(None, listening="a" * 32, discover=False)
        link.tick.assert_any_call(None, listening=False, discover=False)
        link.tick.assert_called_with(self.world, listening=False, discover=False)
        self.notify.assert_not_called()

    def test_accepted_title_join_keeps_selected_socket_alive_while_game_changes_screen(self):
        self.observer.world = None
        self.observer.title = True
        self.observer.menu = "b" * 32
        def tick(host, *, listening, discover):
            link = self.links[0]
            self.assertIsNone(host)
            self.assertFalse(discover)
            if listening:
                self.assertEqual(listening, "b" * 32)
                link.joining.return_value = True
                self.observer.menu = None
                self.observer.title = False
            else:
                self.assertTrue(link.dispatch.called)
                self.assertTrue(link.joining())
                self.lan.stop.set()
            return ()
        self.tick = tick
        self.lan._run()
        self.assertEqual(len(self.links), 1)
        self.links[0].dispatch.assert_called_with(self.channel)
        self.channel.cancel_join.assert_called()
        self.report.assert_not_called()

    def test_priority_marker_yields_only_an_idle_window_and_closes_its_own_handle(self):
        with patch.object(steam_lan, "os", SimpleNamespace(name="test")):
            # The worker factory is patched in setUp, use the saved class here.
            marker = Marker()
        api = marker.kernel = Mock()
        api.CreateMutexW.return_value = 100
        api.OpenMutexW.return_value = 102
        self.assertFalse(marker.yield_idle(True, 1))
        self.assertFalse(marker.yield_idle(True, 2))
        api.CreateMutexW.assert_called_once()
        self.assertTrue(marker.yield_idle(False, 3))
        api.CloseHandle.assert_any_call(100)
        api.CloseHandle.assert_any_call(102)
        api.OpenMutexW.return_value = None
        self.assertFalse(marker.yield_idle(False, 4))

    def test_channel_can_read_longest_reason_and_clear_it(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        ch = lan_chat.Channel(root,"test")
        record = "51123 " + self.world.source
        (root / "bh-lan.world").write_text(record, encoding="ascii")
        for code in steam_lan._REASONS:
            ch.publish(self.world, "ru", False, reason=code)
            self.assertEqual(ch._read("offline").decode(), record+" ru "+code)
        ch.publish(self.world,"ru", True)
        self.assertIsNone(ch._read("offline"))
        self.assertEqual(ch._read("state").decode(), record+" ru")


Marker = steam_lan._PlayPriority


class SteamStartupFrames(unittest.TestCase):
    def test_steam_sdk_diagnostics_must_be_known_complete_bounded_and_before_ready(self):
        ready = native._envelope(native._READY, 1, struct.pack("!BIQ", 1, 480, 76561198000000001))
        line = b"[S_API] SteamAPI_Init(): Loaded local 'steamclient64.dll' OK.\r\n"
        stream = BytesIO(line+b"Setting breakpad minidump AppID = 480\n"+ready)
        self.assertEqual(native._frame_size(stream, starting=True),len(ready)-4)
        self.assertEqual(stream.read(), ready[4:])
        for suspect in (line*7, b"[S_API] unrecognized\n",line[:-1]+b"\0\n",
                        line[:-2]+b"a"*512+b"\n", struct.pack("!I",native.MAX_IPC+1)):
            with self.assertRaises(ValueError):
                native._frame_size(BytesIO(suspect+ready), starting=True)
        with self.assertRaises(ValueError):
            native._frame_size(BytesIO(line+ready), starting=False)
