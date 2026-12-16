"""Release routing, game-only LAN announcements and host authority."""
import json
import os
from pathlib import Path
import socket
import struct
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from launcher import e4steam, loader_catalog, product, sessions, steam_lan as lan, store


class LanRouting(unittest.TestCase):
    def test_release_routes_keep_author_mod_separate_from_lan(self):
        with tempfile.TemporaryDirectory() as temp:
            bundled = loader_catalog._read_snapshot(Path(temp))
        dev = product.make_identity("development", "b" * 40)
        with patch.object(product, "_identity", dev), patch.object(lan, "_platform", return_value=True):
            self.assertFalse(product.room_features_enabled())
            for version in store.FALLBACK_VERSIONS:
                for entry in loader_catalog._availability(bundled, version)["loaders"]:
                    loader = entry["id"]
                    with self.subTest(version=version, loader=loader):
                        route = e4steam.compatibility(version, loader)
                        native = e4steam.support(version, loader)
                        if native:
                            self.assertEqual(route["reason"], "supported")
                            self.assertFalse(lan.eligible(version, loader))
                        elif entry["supported"] and tuple(map(int, version.split("."))) >= (1, 3, 1):
                            self.assertEqual(route["reason"], "steam-lan")
                            self.assertTrue(route["supported"])
                            self.assertFalse(route["artifactVerified"])
                            self.assertEqual(route["twoClientAcceptance"], "NOT_RUN")
                        else:
                            self.assertFalse(route["supported"])
            for loader in ("vanilla", "forge", "fabric", "quilt"):
                self.assertTrue(lan.eligible("1.16.2", loader))
            for loader in ("neoforge", "cleanroom", "bta", "invalid"):
                self.assertFalse(lan.eligible("1.16.2", loader))
            catalog = json.loads(Path(lan.__file__).with_name("minecraft_versions.json").read_bytes())
            for row in catalog:
                if row["type"] != "release":
                    info = e4steam.compatibility(row["id"], "vanilla")
                    self.assertFalse(info["supported"])
                    self.assertTrue(info["acknowledged"])
        with patch.object(product, "_identity", dev), patch.object(lan, "_platform", return_value=False):
            self.assertFalse(lan.eligible("1.16.2", "vanilla"))
        with patch.object(product, "_identity", product.make_identity("stable")), patch.object(lan, "_platform", return_value=True):
            self.assertFalse(lan.eligible("1.16.2", "vanilla"))

    def test_windows_udp_owner_tables_and_truncation(self):
        for family, pad in ((2, 4), (23, 20)):
            def row(port, pid):
                return bytes(pad) + struct.pack("!H", port) + bytes(2) + struct.pack("<I", pid)
            data = struct.pack("<I", 3) + row(50120, 55) + row(4445, 22) + row(4445, 55)
            self.assertEqual(lan._ports(data, family, 55), ({50120, 4445}, {4445}))
            for invalid in (b"", data[:-1], bytes([255]) * 4):
                with self.assertRaises(ValueError):
                    lan._ports(invalid, family, 55)

    def test_only_minecraft_announces_lan_worlds(self):
        self.assertFalse(hasattr(lan, "_advertise"))
        for version in ("1.3.1", "1.4.7", "1.5.2"):
            self.assertIn(version, lan._FULL_ADDRESS)
            self.assertEqual(lan._OLD_LAN.fullmatch(b"[MOTD]World[/MOTD][AD]127.0.0.1:55055[/AD]")[2], b"55055")
        for version in ("1.6.1", "1.6.4", "1.7.10", "1.12", "1.16.2", "26.4"):
            self.assertNotIn(version, lan._FULL_ADDRESS)
            self.assertEqual(lan._LAN.fullmatch(b"[MOTD]World[/MOTD][AD]55055[/AD]")[1], b"55055")

    def test_old_host_advertisement_cannot_redirect_or_skip_socket_ownership(self):
        src = self.discovery("1.3.1")
        def announcement(target, address="127.0.0.1"):
            return f"[MOTD]world[/MOTD][AD]{target}[/AD]".encode(), (address, 50978)
        invalid = ["203.0.113.1:50000", "127.0.0.2:50000", "localhost:50000", "50000",
                   "127.0.0.1:0", "127.0.0.1:99999", "127.0.0.1:05000",
                   "127.0.0.1:1[/AD][/MOTD][AD]127.0.0.1:50000"]
        self.receiver.recvfrom.side_effect = [
            *(announcement(value) for value in invalid),
            announcement("192.0.2.1:50000", "192.0.2.1"), announcement("127.0.0.1:50001"),
            announcement("0.0.0.0:50002"), announcement("0:0:0:0:0:0:0:0:50003"), BlockingIOError()]
        with patch.object(lan, "_local", side_effect=lambda address: address == "127.0.0.1"), \
                patch.object(lan, "GameEndpoint", side_effect=ValueError) as factory:
            src.update()
        self.assertEqual([call.args for call in factory.call_args_list],
                         [(src.coordinator, "game", port) for port in (50001, 50002, 50003)])
        self.assertIsNone(src.world)

    def test_old_host_advertisement_uses_owned_world_without_desktop_prompt(self):
        src = self.discovery("1.5.2")
        self.receiver.recvfrom.side_effect = [
            (b"[MOTD]demo[/MOTD][AD]0.0.0.0:12345[/AD]", ("127.0.0.1", 50978)), BlockingIOError()]
        with patch.object(lan, "GameEndpoint", return_value=SimpleNamespace(port=12345, valid=lambda: True)):
            src.update()
        self.assertEqual(src.world.port, 12345)
        self.assertTrue(src.world.valid())
        self.assertFalse(hasattr(src.world, "ask"))

    def discovery(self, version=None):
        ident = sessions.process_identity(os.getpid())
        obj = SimpleNamespace(closed=False, record_lock=threading.RLock(),
                              claims={"game": {"stage": "game", "process": ident}})
        self.ports = self.enterContext(patch.object(lan, "_udp_ports", return_value=({50978}, False)))
        self.receiver = Mock()
        self.enterContext(patch.object(lan, "_receiver", return_value=self.receiver))
        src = lan._Discovery(obj, "game", ident, version)
        self.addCleanup(src.close)
        return src

    def test_guest_browser_never_competes_with_multicast_listener(self):
        src = self.discovery()
        self.ports.return_value = ({4445}, True)
        src.update()
        self.assertTrue(src.browsing)
        self.assertIsNone(src.receiver)
        self.assertIsNone(src.world)

    def test_foreign_announcement_invalid_port_and_lost_session(self):
        src = self.discovery()
        local = ("127.0.0.1", 50978)
        def announce(port):
            return f"[MOTD]demo[/MOTD][AD]{port}[/AD]".encode()
        self.receiver.recvfrom.side_effect = [
            (announce(1234), ("127.0.0.1", 12222)), (announce(9876), ("192.0.2.42", 50978)),
            (announce(100000), local), (announce(65536), local), (announce(0), local),
            (b"fake", local), (announce(41234), local), BlockingIOError()]
        with patch.object(lan, "_local", side_effect=lambda address: address == "127.0.0.1"), \
                patch.object(lan, "GameEndpoint", side_effect=ValueError) as factory:
            src.update()
        factory.assert_called_once_with(src.coordinator, "game", 41234)
        self.assertIsNone(src.world)
        with patch.object(sessions, "process_identity", return_value=None), self.assertRaises(ProcessLookupError):
            src.update()

    def test_open_world_never_recovers_after_lost_ownership(self):
        src = self.discovery()
        endpoint = SimpleNamespace(port=45678, valid=Mock(return_value=True))
        packet = (b"[MOTD]world[/MOTD][AD]45678[/AD]", ("127.0.0.1", 50978))
        self.receiver.recvfrom.side_effect = [packet, BlockingIOError(), packet, BlockingIOError(), BlockingIOError()]
        with patch.object(lan, "GameEndpoint", return_value=endpoint):
            src.update()
            world = src.world
            self.assertTrue(world.valid())
            src.update()
            self.assertIs(src.world, world)
            endpoint.valid.return_value = False
            src.update()
            self.assertIsNone(src.world)
            endpoint.valid.return_value = True
            self.assertFalse(world.valid())

    def test_missing_heartbeat_or_close_revokes_world_permanently(self):
        for closed in (False, True):
            endpoint = SimpleNamespace(port=51234, valid=lambda: True)
            world = lan._World(endpoint, 45123, time.monotonic())
            self.assertTrue(world.valid())
            if closed:
                world.close()
            else:
                world.last_seen -= 12
            self.assertFalse(world.valid())
            world.last_seen = time.monotonic()
            self.assertFalse(world.valid())
