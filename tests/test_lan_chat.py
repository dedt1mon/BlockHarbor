"""Dev-only publishing, chat and invite flow. No Steam account is used here."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
import zipfile

import minecraft_launcher_lib as mc

from launcher import game, lan_chat, product, sessions, steam_lan, steam_lan_link, steam_room_provider
from tests.test_room_transport import Network
from tools.steam_bridge_smoke import EchoService, probe

HOST = 'steam:76561198000000001'
GUEST = 'steam:76561198000000002'
COOKIE = 'acef' * 8


class Chat(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.instance = self.tmp / "Сборка = 365"
        self.root = self.instance / ".blockharbor-natives" / "launch-example"
        self.root.mkdir(parents=True)
        self.channel = lan_chat.Channel(self.root, "fixture")
        self.identity = {"pid": 12345, "birth": "test"}
        self.enterContext(patch.object(product, "_identity", product.make_identity("development", "2" * 40)))

    def write(self, key, text=""):
        p = self.root / ("bh-lan." + key)
        p.write_text(text, encoding="ascii")
        return p

    def test_guest_189_needs_a_pinned_lan_client_before_spawn(self):
        self.enterContext(patch.object(steam_lan, "_platform", return_value=True))
        cache = self.tmp / "cache"
        version = "1.8.9"
        client = cache / "versions" / version / (version + ".jar")
        client.parent.mkdir(parents=True)
        client.write_bytes(b"mock-client")
        desc = dict(id=version, version=version, loader="vanilla", cache=str(cache))
        self.enterContext(patch.object(game, "_record", return_value=desc))
        self.enterContext(patch.object(mc.natives, "extract_natives"))
        self.enterContext(patch.object(game, "_minecraft_command", return_value=["java", "Game"]))
        with patch.object(subprocess, "Popen") as run:
            with self.assertRaisesRegex(ValueError, "проверить клиент"):
                game.launch_local(cache, self.instance, "Steve", require_lan=True)
            run.assert_not_called()
            digest = json.loads(lan_chat._CATALOG.read_bytes())["releases"][version]["sha1"]
            with patch.object(lan_chat.modfiles, "file_hash", return_value=digest):
                child = game.launch_local(cache, self.instance, "Steve", require_lan=True)
            self.assertTrue(child.blockharbor_lan.argument.endswith("bh-lan.jar=1.8.9"))
            self.assertIn(child.blockharbor_lan.argument, run.call_args.args[0])

    def test_game_command_is_relative_and_mismatched_loader_is_ignored(self):
        self.enterContext(patch.object(steam_lan, "_platform", return_value=True))
        self.enterContext(patch.object(steam_room_provider, "_supported", return_value=True))
        self.enterContext(patch.dict(os.environ, {"STEAMAPPID": "12", "SteamGameId": "34"}))
        cache = self.tmp / "cache"
        version = "1.21.1"
        client = cache / "versions" / version / (version + ".jar")
        client.parent.mkdir(parents=True)
        client.write_bytes(b"client")
        self.enterContext(patch.object(lan_chat.modfiles, "file_hash",
            return_value=json.loads(lan_chat._CATALOG.read_bytes())["releases"][version]["sha1"]))
        desc = dict(id=version, version=version, loader="vanilla", cache=str(cache))
        self.enterContext(patch.object(game, "_record", return_value=desc))
        self.enterContext(patch.object(mc.natives, "extract_natives"))
        self.enterContext(patch.object(game, "_minecraft_command", return_value=["java", "Game"]))
        with patch.object(subprocess, "Popen") as run:
            proc = game.launch_local(cache, self.instance, "Steve")
            arg = run.call_args.args[0][1]
            self.assertTrue(arg.startswith("-javaagent:.blockharbor-natives"))
            self.assertTrue(arg.endswith("bh-lan.jar=1.21.1"))
            self.assertTrue(arg.isascii())
            self.assertEqual(proc.blockharbor_lan.argument, arg)
            self.assertTrue(proc.blockharbor_lan.overlay)
            folder = proc.blockharbor_lan.root / "bh-overlay"
            self.assertEqual({p.name for p in folder.iterdir()},
                             {"steam_api64.dll", "blockharbor-steam-overlay.dll"})
            env = run.call_args.kwargs["env"]
            self.assertEqual({k: v for k, v in env.items() if k.casefold() in {"steamgameid", "steamappid"}},
                             {"SteamAppId": "480", "SteamGameId": "480"})
            self.assertEqual(os.environ["STEAMAPPID"], "12")
            self.assertEqual(env["BLOCKHARBOR_LAN_KEY"], proc.blockharbor_lan.join_key.hex())
            self.assertNotIn(env["BLOCKHARBOR_LAN_KEY"], arg)
            self.assertFalse((self.instance / "steam_appid.txt").exists())
            for loader in ("forge", "fabric", "neoforge", "quilt"):
                desc["loader"] = loader
                game.launch_local(cache, self.instance, "Steve")
                self.assertEqual(run.call_args.args[0], ["java", "Game"])

    def test_correct_game_binding_is_added_once_and_does_not_overlap_e4steam(self):
        self.enterContext(patch.object(steam_lan, "_platform", return_value=True))
        self.enterContext(patch.object(mc.natives, "extract_natives"))
        self.enterContext(patch.object(game, "_minecraft_command", return_value=["java", "Game"]))
        meta = json.loads(lan_chat._CATALOG.read_bytes())
        cache = self.tmp / "cache"
        for version, loader, wanted in [
                ("1.12", "forge", "1.12+forge"), ("1.16.2", "vanilla", "1.16.2"),
                ("1.16.2", "fabric", "1.16.2+fabric"), ("1.16.2", "quilt", "1.16.2+quilt"),
                ("26.4", "neoforge", "26.4+neoforge"), ("1.20.1", "forge", None)]:
            with self.subTest(loader=loader, version=version):
                client = cache / "versions" / version / (version + ".jar")
                client.parent.mkdir(parents=True, exist_ok=True)
                client.write_bytes(b"client")
                desc = dict(id=version if loader == "vanilla" else version + "-" + loader,
                            version=version, loader=loader, cache=str(cache))
                with patch.object(game, "_record", return_value=desc), patch.object(subprocess, "Popen") as run, \
                        patch.object(lan_chat.modfiles, "file_hash", return_value=meta["releases"][version]["sha1"]):
                    proc = game.launch_local(cache, self.instance, "Steve")
                adapters = [arg for arg in run.call_args.args[0] if "bh-lan.jar=" in arg]
                if wanted is not None:
                    self.assertEqual(adapters, [proc.blockharbor_lan.argument])
                    self.assertTrue(adapters[0].endswith("bh-lan.jar=" + wanted))
                else:
                    self.assertEqual(adapters, [])

    def test_frozen_fabric_launch_reads_its_verified_private_copy(self):
        version = "1.16.2"
        frozen = self.tmp / "private"
        client = frozen / "inputs" / "files" / "client.jar"
        client.parent.mkdir(parents=True)
        client.write_bytes(b"pinned")
        manifest = {"files": [{"kind": "client", "path": "files/client.jar"}]}
        revision = SimpleNamespace(directory=frozen, manifest=manifest)
        meta = json.loads(lan_chat._CATALOG.read_bytes())
        with patch.object(lan_chat.modfiles, "file_hash", return_value=meta["releases"][version]["sha1"]) as digest:
            ch = lan_chat.prepare(self.tmp / "missing", self.instance, self.root, version,
                                  loader="fabric", revision=revision)
            self.assertTrue(ch.argument.endswith("=1.16.2+fabric"))
            self.assertEqual(digest.call_args.args[0], client)

    def test_direct_join_requires_live_menu_and_a_signed_local_port(self):
        nonce = "0" * 32
        self.assertFalse(self.channel.join(nonce, 56789))
        self.write("menu", nonce)
        for value in (-1, 0, 65536, 443, "127.0.0.1:56789", None, True):
            self.assertFalse(self.channel.join(nonce, value))
        self.assertFalse(self.channel.join("a" * 32, 56789))
        self.assertTrue(self.channel.join(nonce, 56789))
        path = self.root / "bh-lan.join"
        content, digest = path.read_bytes().rsplit(b" ", 1)
        self.assertEqual(content.split()[:2], [nonce.encode(), b"56789"])
        self.assertEqual(digest, hmac.digest(self.channel.join_key, content, "sha256").hex().encode())
        other = lan_chat.Channel(self.root, "fixture")
        self.assertNotEqual(digest, hmac.digest(other.join_key, content, "sha256").hex().encode())
        self.channel.cancel_join()
        self.assertFalse(path.exists())
        self.write("world", "56789 " + "1" * 32)
        self.assertFalse(self.channel.join(nonce, 56789))
        self.write("menu", "bad")
        self.assertIsNone(self.channel.menu())

    def test_overlay_never_overwrites_preexisting_directory_and_degrades_locally(self):
        with patch.object(steam_room_provider, "overlay_libraries", side_effect=ValueError("bad DLL")):
            self.assertFalse(lan_chat._stage_overlay(self.root))
        folder = self.root / "bh-overlay"
        folder.mkdir()
        existing = folder / "steam_api64.dll"
        existing.write_bytes(b"unchanged")
        with patch.object(steam_room_provider, "_supported", return_value=True):
            self.assertFalse(lan_chat._stage_overlay(self.root))
        self.assertEqual(existing.read_bytes(), b"unchanged")

    def test_packaged_adapter_matches_sources_and_every_manifest_key(self):
        meta = json.loads(lan_chat._CATALOG.read_bytes())
        joins = json.loads((lan_chat._ROOT / "java/vanilla_lan/join_bindings.json").read_bytes())
        raw = lan_chat._JAR.read_bytes()
        self.assertEqual((len(raw), hashlib.sha256(raw).hexdigest()), (meta["size"], meta["sha256"]))
        with zipfile.ZipFile(lan_chat._JAR) as z:
            self.assertFalse(any(name.startswith("net/minecraft/") for name in z.namelist()))
            pins = dict(row.split("=") for row in z.read("META-INF/lan-overlay.properties").decode("ascii").splitlines())
            with patch.object(steam_room_provider, "_supported", return_value=True):
                libraries = steam_room_provider.overlay_libraries()
            self.assertEqual({name: hashlib.sha256(data).hexdigest() for name, data in libraries.items()}, pins)
            with patch.object(steam_lan, "_platform", return_value=True):
                eligible = {v if loader == "vanilla" else v + "+" + loader
                            for v in steam_lan._RELEASES for loader in steam_lan._LOADERS
                            if steam_lan.eligible(v, loader) or steam_lan.quilt_bridge(v, loader)}
            self.assertEqual(set(meta["releases"]) | set(meta["loaders"]), eligible)
            self.assertEqual(set(joins), eligible)
            for version in eligible:
                self.assertIn("META-INF/lan/" + version + ".properties", z.namelist())
                props = "".join(f"{k}={v}\n" for k, v in sorted(joins[version].items()))
                self.assertEqual(z.read(f"META-INF/join/{version}.properties"), props.encode("ascii"), version)
        for name, expected in meta.get("sourceSha256", {}).items():
            self.assertEqual(hashlib.sha256((lan_chat._ROOT / name).read_bytes()).hexdigest(), expected)

    def test_legacy_vanilla_invites_use_native_lan_entry_when_supported(self):
        joins = json.loads((lan_chat._ROOT / "java/vanilla_lan/join_bindings.json").read_bytes())
        # In 1.8 the data constructor takes only two strings. The LAN flag first appears in 1.8.1.
        self.assertNotIn("ServerData", joins["1.8"])
        expected = {"1.8.1": "cev", "1.8.2": "bdf", "1.8.3": "bdf", "1.12": "bsc", "1.16.2": "dwr"}
        expected.update({f"1.8.{patch}": "bde" for patch in range(4, 10)})
        for version, server_data in expected.items():
            with self.subTest(version=version):
                self.assertEqual(joins[version]["joinMode"], "constructor")
                self.assertEqual(joins[version]["ServerData"], server_data)

    def test_vanilla_19_to_116_lan_constructor_catalog(self):
        # Checked against each publisher JAR's JoinScreen, ConnectScreen and LAN entry.
        joins = json.loads((lan_chat._ROOT / "java/vanilla_lan/join_bindings.json").read_bytes())
        names = {
            9: ("bkx", "bku", "bku", "bkv", "bkv"),
            10: ("blq", "blq", "blq"),
            11: ("bnr", "bnt", "bnt"),
            12: ("bsc", "bse", "bse"),
            13: ("cqy", "cri", "crj"),
            14: ("dho", "dhq", "dhq", "dhu", "dki"),
            15: ("dnr", "dnr", "dnu"),
            16: ("dys", "dys", "dwr", "dwr", "dwz", "dwz"),
        }
        for minor, data_types in names.items():
            for release, name in enumerate(data_types):
                version = f"1.{minor}" + (f".{release}" if release else "")
                with self.subTest(version=version):
                    self.assertEqual(joins[version]["joinMode"], "constructor")
                    self.assertEqual(joins[version].get("ServerData"), name)

    def test_corrupt_or_unpinned_client_and_public_release_do_not_get_adapter(self):
        cache = self.tmp / "cache"
        client = cache / "versions/1.20.1/1.20.1.jar"
        client.parent.mkdir(parents=True)
        client.write_bytes(b"changed")
        self.assertIsNone(lan_chat.prepare(cache, self.instance, self.root, "1.20.1"))
        self.assertIsNone(lan_chat.prepare(cache, self.instance, self.root, "24w10a"))
        with patch.object(product, "_identity", product.make_identity("stable")):
            self.assertIsNone(lan_chat.prepare(cache, self.instance, self.root, "1.20.1"))
        self.assertFalse(list(self.root.iterdir()))

    def test_game_reports_are_bound_to_this_jvm_and_expire(self):
        self.enterContext(patch.object(sessions, "process_identity", return_value=self.identity))
        self.enterContext(patch.object(steam_lan, "_receiver", side_effect=AssertionError("unexpected UDP listener")))
        self.enterContext(patch.object(steam_lan, "_udp_ports", return_value=(set(), False)))
        src = steam_lan._Discovery(object(), "window", self.identity, "1.21.1", self.channel)
        self.write("ready")
        self.write("title")
        src.update()
        self.assertTrue(src.title)
        with patch.object(steam_lan, "GameEndpoint", side_effect=ValueError):
            self.write("world", "49152 " + COOKIE)
            with self.assertRaises(ValueError):
                src.update()
            self.assertIsNone(src.world)
        with patch.object(steam_lan, "GameEndpoint", return_value=SimpleNamespace(port=49152, valid=lambda: True)):
            src.update()
            first = src.world
            self.assertIsNotNone(first)
            self.assertFalse(src.title)
            flag = self.write("world", "49152 " + "a"*32)
            src.update()
            self.assertFalse(first.valid())
            self.assertNotEqual(first.source, src.world.source)
            os.utime(flag, (0, 0))
            src.update()
            self.assertIsNone(src.world)
        for bad in ("65536 " + COOKIE, "4444 " + COOKIE + "\n", "", "0 " + COOKIE, "123 " + "x"*32):
            self.write("world", bad)
            self.assertIsNone(self.channel.world())

    def test_click_is_local_one_shot_and_bound_to_the_published_world(self):
        world = SimpleNamespace(port=45789, source=COOKIE, valid=lambda: True)
        self.write("world", "45789 " + COOKIE)
        self.channel.publish(world, "ru", False)
        self.assertEqual(self.channel._read("offline"), f"45789 {COOKIE} ru".encode())
        self.write("invite", COOKIE)
        self.assertFalse(self.channel.clicked(world))
        self.channel.publish(world, "ru", True)
        self.assertIsNone(self.channel._read("offline"))
        self.assertEqual(self.channel._read("state"), f"45789 {COOKIE} ru".encode())
        self.write("invite", "b"*32)
        self.assertFalse(self.channel.clicked(world))
        self.write("invite", COOKIE)
        self.assertTrue(self.channel.clicked(world))
        self.assertFalse(self.channel.clicked(world))
        self.write("world", "45789 " + "b"*32)
        self.write("invite", COOKIE)
        self.assertFalse(self.channel.clicked(world))
        self.channel.clear()
        self.assertIsNone(self.channel._read("state"))

    def test_automatic_publication_no_native_question_no_early_link(self):
        self.enterContext(patch.object(sessions, "process_identity", return_value=self.identity))
        self.enterContext(patch.object(steam_lan, "_udp_ports", return_value=(set(), False)))
        self.enterContext(patch.object(steam_lan, "GameEndpoint", return_value=SimpleNamespace(port=45789, valid=lambda: True)))
        self.assertFalse(hasattr(steam_lan, "_confirm"))
        self.write("ready")
        self.write("world", "45789 " + COOKIE)
        worker = steam_lan.GameLan(object(), "run", "1.21.1", self.identity, "ru", MagicMock(),
                                   channel=self.channel)
        link = MagicMock()
        link.start.return_value = True
        link.tick.side_effect = lambda host, **kw: worker.stop.set()
        with patch.object(steam_lan_link, "SteamLanLink", return_value=link), patch.object(self.channel, "publish",
                           wraps=self.channel.publish) as publish:
            worker._run()
            link.start.assert_called_once()
            self.assertEqual(link.tick.call_args.args[0].port, 45789)
            self.assertTrue(publish.call_args.args[2])
            self.assertIsNone(self.channel._read("state"))
            link.close.assert_called_once()

    def test_backup_picker_uses_steam_for_running_peer_and_keeps_manual_multiplayer(self):
        net = Network()
        self.addCleanup(net.close)
        world = EchoService()
        self.addCleanup(world.close)
        world.source = COOKIE
        host, guest = (steam_lan_link.SteamLanLink("1.21.1", net.add(peer), clock=lambda: net.now)
                       for peer in (HOST, GUEST))
        for link in (host, guest):
            self.addCleanup(link.close)
            self.assertTrue(link.start())
        net.connect(HOST, GUEST)
        native = MagicMock()
        native.friends.return_value = ((GUEST, "Player", "online"),)
        net.providers[HOST].invite_api = lambda: native
        panel = lan_chat.Invites("ru", "1.21.1")
        inbox = lan_chat.Invites("ru", "1.21.1")
        self.addCleanup(panel.close)
        self.addCleanup(inbox.close)

        def pump(browser=False):
            for _ in range(5):
                host.tick(world)
                entries = guest.tick(None, listening=True, discover=browser)
            return entries

        self.assertFalse(pump())
        self.write("world", f"{world.port} {COOKIE}")
        self.channel.publish(world, "ru", True)
        self.write("invite", COOKIE)
        with patch.object(panel, "_show") as picker, patch.object(inbox, "_show") as toast:
            panel.poll(host, world, clicked=self.channel.clicked(world))
            _, args, closed = picker.call_args.args
            rows, send = args[3:5]
            self.assertEqual(len(rows()), 1)
            key = rows()[0][0]
            self.assertTrue(send(key))
            panel.poll(host, world)
            native.send.assert_called_once_with(GUEST)
            native.friends.return_value = ((GUEST, "Player", "steam-sent"),)
            self.assertFalse(pump())
            panel.poll(host, world)
            inbox.poll(guest, None)
            self.assertEqual(rows()[0][2], "steam-sent")
            toast.assert_not_called()
            self.assertFalse(guest._leases)
            panel.poll(host, None)
            self.assertTrue(closed.is_set())
            self.assertFalse(send(key))
        _, port = pump(browser=True)[0]
        with ThreadPoolExecutor(max_workers=1) as executor:
            result = executor.submit(probe, f"127.0.0.1:{port}", 65536)
            deadline = time.monotonic() + 6
            while not result.done() and time.monotonic() < deadline:
                host.tick(world)
                guest.tick(None, listening=True)
                time.sleep(0.001)
            self.assertEqual(result.result(timeout=1)["verifiedBytes"], 65536)
