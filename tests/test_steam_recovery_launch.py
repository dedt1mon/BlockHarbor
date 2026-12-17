"""Exercise the shipped Development Play hooks, with an owned child in place of Java."""
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from launcher import friend_join, game, privacy, product, steam_lan, steam_lan_link
from main import App


class SteamLaunchRecovery(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "BlockHarbor-Dev"
        self.enterContext(patch.object(product, "_identity", product.make_identity("development", "a"*40)))
        self.enterContext(patch.object(steam_lan, "_platform", return_value=True))
        self.enterContext(patch.object(friend_join, "FriendJoin", side_effect=AssertionError("in-game mod sync")))
        self.enterContext(patch("launcher.e4steam.ensure"))
        self.skin = self.enterContext(patch("launcher.skin_network.prepare_player", return_value={}))
        self.app = App(self.root)
        self.addCleanup(self.app.close)
        self.pid = self.app.store.create("Дом", "1.8", "vanilla")
        self.folder = self.app.store.folder(self.pid).resolve()
        self.world = self.folder / "saves" / "OldWorld" / "level.dat"
        self.world.parent.mkdir(parents=True)
        self.world.write_bytes(b"original")
        self.enterContext(patch.object(self.app.experience, "prepare_game_wardrobe"))
        self.enterContext(patch.object(self.app, "_execution_factory", return_value=None))
        self.install = self.enterContext(patch.object(game, "install", side_effect=lambda v, *args: v))
        self.prep = self.enterContext(patch.object(game, "prepare_launch", return_value=SimpleNamespace(loader_version=None)))
        self.transport = self.enterContext(patch.object(steam_lan, "attach"))
        self.children = []
        self.addCleanup(self.cleanup)
        self.launch = self.enterContext(patch.object(game, "launch_local", side_effect=self.start))
        self.close = self.enterContext(patch.object(self.app.window, "close_game_for_mods",
                                                   side_effect=AssertionError("No forced restart")))

    def start(self, *args, **opts):
        opts["before_start"]()
        child = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
        self.children.append(child)
        child.blockharbor_lan = SimpleNamespace(skins=SimpleNamespace())
        return child

    def cleanup(self):
        for child in self.children:
            if child.poll() is None:
                child.communicate(input=b"exit\n", timeout=8)
        self.app.process_state()

    def play(self, pid, **params):
        self.app.action("play", {"id":pid, "nickname":"HarborGuest", **params})
        for _ in range(500):
            state = self.app.job_snapshot()
            if not state["busy"]:
                self.assertTrue(state["ok"], state["message"])
                break
            time.sleep(.02)
        else:
            self.fail("Play timed out")
        args = self.transport.call_args.kwargs
        self.assertIsNone(args.get("sync"))
        self.assertIs(args["channel"], self.children[-1].blockharbor_lan)
        self.assertTrue(callable(args["channel"].skins.allow_exchange))
        self.close.assert_not_called()

    def test_ordinary_18_invitation_redirects_guest_once_without_mod_sync(self):
        self.app.store.set("nickname", "HarborGuest")
        self.play(self.pid)
        self.assertEqual(self.install.call_args.args[:2], ("1.8", "vanilla"))
        callback = self.transport.call_args.kwargs["legacy_restart"]
        self.assertNotIn("legacy_resume", self.transport.call_args.kwargs)
        invite = steam_lan_link.Pending("steam:76561198000000001", b"w" * 16, (), "a" * 32, False,
                                        "1.8", "vanilla", time.monotonic() + 600)
        with self.assertRaises(ValueError):
            callback(invite, lambda: False)
        self.close.assert_not_called()
        self.assertEqual(len(self.children), 1)

        def close_menu(child, identity, selected):
            self.assertIs(child, self.children[0])
            self.assertTrue(selected())
            child.communicate(input=b"exit\n", timeout=8)
            return True
        self.close.side_effect = close_menu
        callback(invite, lambda: True)
        for _ in range(500):
            state = self.app.job_snapshot()
            if not state["busy"]:
                break
            time.sleep(.02)
        self.assertFalse(state["busy"])
        self.assertTrue(state["ok"], state["message"])
        self.assertEqual(len(self.children), 2)
        self.assertEqual(self.install.call_args.args[:2], ("1.8.9", "vanilla"))
        self.assertTrue(self.launch.call_args.kwargs["require_lan"])
        self.assertEqual(self.transport.call_args.args[2]["version"], "1.8")
        self.assertIs(self.transport.call_args.kwargs["legacy_resume"], invite)
        self.assertNotIn("legacy_restart", self.transport.call_args.kwargs)
        self.assertNotIn("sync", self.transport.call_args.kwargs)
        self.assertNotIn("steam:", str(self.app.ui_job_snapshot()))
        self.assertEqual(self.world.read_bytes(), b"original")
        self.close.assert_called_once()

    def test_launch_and_automatic_after_game_success_do_not_notify_but_errors_do(self):
        history = self.app.experience
        before = history.notification_state()
        self.play(self.pid)
        self.cleanup()
        self.assertEqual(history.notification_state(), before)
        def run(task, action):
            self.app.start_job(task, job_data={"action": action})
            for _ in range(500):
                if not self.app.job_snapshot()["busy"]:
                    return
                time.sleep(.02)
            self.fail("Timeout waiting for job")
        run(lambda _: "Game closed", "afterGame")
        self.assertEqual(history.notification_state(), before)
        run(lambda _: "Useful message", "other")
        self.assertEqual(history.notification_unread(), before["notificationUnread"] + 1)
        def fail(_):
            raise ValueError("Test launch error")
        run(fail, "play")
        self.assertEqual(history.notification_unread(), before["notificationUnread"] + 2)

    def test_explicit_guest_uses_189_before_the_first_invite_and_keeps_host_on_18(self):
        self.assertTrue(self.app.state()["steam"]["vanilla18Guest"])
        self.play(self.pid, vanilla18Guest=True, allowWithoutSteam=False)
        self.assertEqual(len(self.children), 1)
        guest = self.root / "game-runs" / self.pid / "lan-1.8.9"
        self.assertEqual(self.launch.call_args.args[1:3], (guest, "HarborGuest"))
        self.assertTrue(self.launch.call_args.kwargs["require_lan"])
        self.assertEqual(self.install.call_args.args[:2], ("1.8.9","vanilla"))
        self.assertEqual(self.prep.call_args.kwargs["expected_version"], "1.8.9")
        self.assertEqual(self.skin.call_args.args[2], "1.8.9")
        self.assertEqual(self.transport.call_args.args[2]["version"], "1.8")
        self.assertEqual(list((guest / "saves").iterdir()), [])
        self.assertEqual(self.app.store.profile(self.pid)["version"], "1.8")
        self.assertEqual(self.world.read_bytes(), b"original")
        with self.assertRaises(ValueError):
            self.app.action("play", {"id":self.pid,"vanilla18Guest":True})
        self.cleanup()
        self.play(self.pid)
        self.assertEqual(self.install.call_args.args[:2], ("1.8","vanilla"))
        self.assertEqual(self.launch.call_args.args[1], self.folder)
        self.assertEqual(self.world.read_bytes(), b"original")

    def test_ordinary_invite_has_no_sync_when_private_sharing_is_allowed(self):
        self.app.store.set("allowPrivateMods", privacy.PRIVATE_AUTO)
        self.assertTrue(privacy.private_mods_enabled(self.app.store))
        for v in ("1.12", "1.16.2", "1.16.5"):
            pid = self.app.store.create("Тест "+v, v, "vanilla")
            self.play(pid)
            self.assertEqual(self.transport.call_args.args[2]["version"], v)
            self.assertEqual(self.install.call_args.args[:2], (v,"vanilla"))
            self.cleanup()

    def test_guest_switch_is_scoped_to_development_local_vanilla_18(self):
        other = self.app.store.create("Сосед", "1.8.9", "vanilla")
        for pid, flag in ((other,True),(self.pid, "true"),(self.pid,1),(self.pid,False)):
            with self.assertRaises(ValueError):
                self.app.action("play", {"id":pid,"vanilla18Guest":flag})
        for mode in ("prism","direct"):
            self.app.store.set("mode", mode)
            with self.assertRaises(ValueError):
                self.app.action("play", {"id":self.pid,"vanilla18Guest": True})
        self.app.store.set("mode", "local")
        with patch.object(product, "_identity", product.make_identity("stable","c"*40)):
            with self.assertRaises(ValueError):
                self.app.action("play", {"id":self.pid,"vanilla18Guest":True})
        self.launch.assert_not_called()
        self.install.assert_not_called()
