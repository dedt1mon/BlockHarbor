"""Exercise the real launcher job, file transaction, profile lock and game supervisor."""
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from launcher import friend_join, friend_mods, game, game_runs, product, sessions, steam_lan, steam_lan_link
from tests import test_friend_mods as catalog
from main import App


class LaunchCase(unittest.TestCase):
    version, loader = "1.16.2", "fabric"

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "BlockHarbor-Dev"
        # Experimental handoff stays covered independently of the shipping mode.
        self.enterContext(patch.object(product, "DEVELOPMENT_JOIN_SYNC_ENABLED", True))
        self.enterContext(patch.object(product, "_identity", product.make_identity("development", "a" * 40)))
        self.enterContext(patch("launcher.aliases.ensure_skin_support"))
        self.enterContext(patch("launcher.e4steam.ensure"))
        self.enterContext(patch("launcher.skin_network.prepare_player", return_value={}))
        self.app = app = App(self.root)
        self.addCleanup(app.close)
        self.pid = app.store.create("Гавань", self.version, self.loader)
        self.folder = app.store.folder(self.pid).resolve()
        self.world = self.folder / "saves/test/level.dat"
        self.world.parent.mkdir(parents=True)
        self.world.write_bytes(b"untouched")
        self.profile = app.store.profile(self.pid)
        self.enterContext(patch.object(app.experience, "prepare_game_wardrobe"))
        self.enterContext(patch.object(app, "_execution_factory", return_value=None))
        self.enterContext(patch.object(game, "install", return_value="installed"))
        self.enterContext(patch.object(game, "prepare_launch", return_value=SimpleNamespace(loader_version=None)))
        self.enterContext(patch.object(steam_lan, "eligible", return_value=True))
        self.attach = self.enterContext(patch.object(steam_lan, "attach"))
        self.children = []
        self.addCleanup(self.cleanup)
        self.launch = self.enterContext(patch.object(game, "launch_local", side_effect=self.start))
        self.close_game = self.enterContext(patch.object(app.window, "close_game_for_mods", side_effect=self.exit_game))
        app.action("play", {"id": self.pid, "nickname": "TestGuest"})
        result = self.wait()
        self.assertTrue(result["ok"], result["message"])
        self.assertEqual(len(self.children), 1)
        self.first = self.attach.call_args.kwargs["sync"]
        self.assertEqual(self.first.scan.result(timeout=10), ())

    def start(self, *args, **kwargs):
        child = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
        child.blockharbor_lan = SimpleNamespace(skins=None)
        self.children.append(child)
        return child

    def cleanup(self):
        for process in self.children:
            if process.poll() is None:
                process.communicate(input=b"close\n", timeout=10)
        self.app.process_state()

    def exit_game(self, process, identity, selected):
        self.assertEqual(identity, sessions.process_identity(process.pid))
        self.assertTrue(selected())
        self.assertEqual(friend_mods.inventory(self.folder, self.version, self.loader), ())
        process.communicate(input=b"close\n", timeout=10)
        return True

    def wait(self):
        for _ in range(500):
            result = self.app.job_snapshot()
            if not result["busy"]:
                return result
            time.sleep(0.02)
        self.fail("Play job failed to finish")

class Vanilla18GuestTests(LaunchCase):
    version, loader = "1.8", "vanilla"

    def setUp(self):
        super().setUp()
        self.invite = steam_lan_link.Pending("steam:76561198000000001", b"w"*16, (), "f"*32, False,
                                            self.version, self.loader, time.monotonic()+30)
        self.ticket = friend_join.ReturnToWorld(self.invite, frozenset(), lan_189=True)

    def test_scoped_guest_switch_reopens_same_world_without_writing_primary_instance(self):
        self.assertTrue(self.first.local_18)
        original = self.folder / "options.txt"
        original.write_bytes(b"lang:ru_RU")
        (self.folder / ".blockharbor-game.json").write_bytes(b"original")
        def launch(*args, **kwargs):
            kwargs["before_start"]()
            return self.start()
        self.launch.side_effect = launch
        with patch.object(friend_mods, "prepare", side_effect=AssertionError("No mods in vanilla")):
            self.first.restart(self.ticket, (), lambda: True)
            state = self.wait()
        self.assertTrue(state["ok"], state["message"])
        self.assertEqual(state["kind"], "lan-guest")
        self.assertEqual(len(self.children), 2)
        self.assertEqual(self.attach.call_args.args[2]["version"], "1.8")
        self.assertEqual(self.app.store.profile(self.pid)["version"], "1.8")
        self.assertEqual(game.install.call_args.args[:2], ("1.8.9", "vanilla"))
        self.assertEqual(game.prepare_launch.call_args.kwargs["expected_version"], "1.8.9")
        guest = self.root / "game-runs" / self.pid / "lan-1.8.9"
        self.assertEqual(self.launch.call_args.args[1:3], (guest, "TestGuest"))
        self.assertTrue(self.launch.call_args.kwargs["require_lan"])
        self.assertNotEqual(guest.resolve(), self.folder)
        self.assertEqual(list((guest / "saves").iterdir()), [])
        self.assertEqual(self.world.read_bytes(), b"untouched")
        self.assertEqual(original.read_bytes(), b"lang:ru_RU")
        self.assertEqual((self.folder / ".blockharbor-game.json").read_bytes(), b"original")
        again = self.attach.call_args.kwargs["sync"]
        self.assertFalse(again.local_18)
        self.assertIs(again.return_to.selection, self.invite)
        self.assertEqual(again.scan.result(5), ())
        self.assertNotIn("steam:", str(self.app.ui_job_snapshot()))
        self.children[-1].communicate(input=b"close\n", timeout=10)
        self.app.process_state()
        self.app.action("play", {"id": self.pid, "nickname": "TestGuest"})
        self.assertTrue(self.wait()["ok"])
        self.assertEqual(game.install.call_args.args[:2], ("1.8", "vanilla"))
        self.assertEqual(self.launch.call_args.args[1], self.folder)

    def test_cancel_invalid_target_and_mod_offer_never_close_18(self):
        with self.assertRaises(ValueError):
            self.first.restart(self.ticket, (), lambda: False)
        for key, bad in (("_version", "1.8.9"), ("_loader", "forge"), ("_consumed", True),
                         ("hashes", (b"a"*64,))):
            with self.subTest(key=key), patch.object(self.invite, key, bad), self.assertRaises(ValueError):
                self.first.restart(self.ticket, (), lambda: True)
        self.close_game.assert_not_called()
        self.assertIsNone(self.children[0].poll())

    def test_failed_guest_download_does_not_start_another_client(self):
        game.install.side_effect = ValueError("connection lost")
        self.first.restart(self.ticket, (), lambda: True)
        result = self.wait()
        self.assertFalse(result["ok"])
        self.assertEqual(len(self.children), 1)
        self.assertEqual(self.world.read_bytes(), b"untouched")
        self.assertEqual(self.app.store.profile(self.pid)["version"], "1.8")

    def test_redirected_guest_saves_rejected(self):
        guest = game_runs.vanilla_189_guest(self.root, self.pid)
        (guest / "saves").rmdir()
        try:
            (guest / "saves").symlink_to(self.folder / "saves", target_is_directory=True)
        except OSError:
            self.skipTest("Directory links unavailable")
        with self.assertRaises(ValueError):
            game_runs.vanilla_189_guest(self.root, self.pid)


class RestartTests(LaunchCase):
    def setUp(self):
        super().setUp()
        fixture = catalog.ModSyncTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        remote = (fixture.add("examplemod"), fixture.add("examplelib"))
        self.ticket = friend_join.ReturnToWorld(SimpleNamespace(hashes=remote), frozenset(remote))

    def test_two_additions_same_profile_same_player_handoff(self):
        self.first.restart(self.ticket, (), lambda: True)
        state = self.wait()
        self.assertTrue(state["ok"], state["message"])
        self.assertEqual(state["kind"], "friend-mods")
        self.assertEqual(len(self.children), 2)
        self.assertEqual(self.launch.call_args.args[1:3], (self.folder, "TestGuest"))
        self.assertEqual(len(self.app.coordinator.active_runs(self.pid)), 1)
        new = self.attach.call_args.kwargs["sync"]
        self.assertIs(new.return_to, self.ticket)
        self.assertEqual(set(new.scan.result(timeout=10)), self.ticket.required)
        self.assertEqual(self.world.read_bytes(), b"untouched")
        self.assertNotIn("returnToWorld", str(self.app.ui_job_snapshot()))
        self.assertFalse(list(self.folder.glob(".bh-join-*")))

    def test_launch_error_rolls_back_new_files_only(self):
        self.launch.side_effect = ValueError("startup failure")
        self.first.restart(self.ticket, (), lambda: True)
        result = self.wait()
        self.assertFalse(result["ok"])
        self.assertIn("startup failure", result["message"])
        self.assertEqual(friend_mods.inventory(self.folder, self.version, self.loader), ())
        self.assertEqual(self.world.read_bytes(), b"untouched")
        self.assertFalse(list(self.folder.glob(".bh-join-*")))

    def test_cancel_changed_user_and_busy_launcher_never_close_game(self):
        with self.assertRaises(ValueError):
            self.first.restart(self.ticket, (), lambda: False)
        self.app.store.set("nickname", "OtherPlayer")
        with self.assertRaises(ValueError):
            self.first.restart(self.ticket, (), lambda: True)
        self.app.store.set("nickname", "TestGuest")
        with patch.object(self.app, "job", {"busy": True}):
            with self.assertRaises(ValueError):
                self.first.restart(self.ticket, (), lambda: True)
        self.close_game.assert_not_called()
        self.assertIsNone(self.children[0].poll())


class Announcements(unittest.TestCase):
    def test_unicast_only_lan_title_cannot_add_address(self):
        with patch.object(friend_join.socket, "socket") as factory:
            sock = factory.return_value.__enter__.return_value
            friend_join.announce([("Остров[/MOTD][AD]10", 51001), ("oops", 80)])
            payload, target = sock.sendto.call_args.args
            self.assertEqual(payload.count(b"[AD]"), 1)
            self.assertTrue(payload.endswith(b"[AD]51001[/AD]"))
            self.assertEqual(target, ("127.0.0.1", 4445))
            self.assertEqual(sock.sendto.call_count, 1)
            friend_join.announce([("Остров", 51001)], full_address=True)
            self.assertTrue(sock.sendto.call_args.args[0].endswith(b"[AD]127.0.0.1:51001[/AD]"))
