"""Windows Development bridge: process binding and the complete guest Play transaction."""
from pathlib import Path
import hashlib
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from launcher import (build_errors, e4steam, friend_adapter as adapter, friend_mods,
                      friend_session, game, product, sessions, steam_lan)
from main import App
from tests import test_friend_mods as catalog
from tests.test_friend_session import ADDRESS


_NONCE = "a" * 32
_LOGIN = "JOIN " + _NONCE + " " + ADDRESS
_CLIENT = """
import os, socket, sys
for line in sys.stdin:
    if line.strip() == 'close': break
    with socket.create_connection(('127.0.0.1',int(os.environ['BH_SYNC_PORT'])),timeout=3) as conn:
        conn.sendall((os.environ['BH_SYNC_KEY']+' '+line).encode('ascii'))
        print(conn.recv(200).decode().strip(), flush=True)
"""


class TestAdapter(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        # Experimental handoff stays covered independently of the shipping mode.
        self.enterContext(patch.object(product, "DEVELOPMENT_JOIN_SYNC_ENABLED", True))
        self.enterContext(patch.object(product, "_identity", product.make_identity("development", "a"*40)))
        self.enterContext(patch.object(steam_lan, "_platform", return_value=True))
        self.enterContext(patch("launcher.aliases.ensure_skin_support"))
        self.enterContext(patch("launcher.e4steam.ensure"))
        self.enterContext(patch("launcher.skin_network.prepare_player", return_value={}))
        self.app = App(self.root / "Development")
        self.addCleanup(self.app.close)
        self.pid = self.app.store.create("Автосверка", "1.20.1", "forge")
        self.folder = self.app.store.folder(self.pid).resolve()
        self.world = self.folder / "saves/test/level.dat"
        self.world.parent.mkdir(parents=True)
        self.world.write_bytes(b"unchanged")
        self.enterContext(patch.object(self.app.experience, "prepare_game_wardrobe"))
        self.enterContext(patch.object(self.app, "_execution_factory", return_value=None))
        self.enterContext(patch.object(game, "install", return_value="installed"))
        self.enterContext(patch.object(game, "prepare_launch", return_value=SimpleNamespace(loader_version=None)))
        self.children = []
        self.addCleanup(self.cleanup)
        self.launch = self.enterContext(patch.object(game, "launch_local", side_effect=self.start))
        self.close = self.enterContext(patch.object(self.app.window, "close_game_for_mods", side_effect=self.exit_game))
        self.fetch = self.enterContext(patch.object(friend_session, "fetch", return_value=None))

    def start(self, *args, **kwargs):
        adapter_channel = adapter.Channel("test")
        env = adapter_channel.environment(os.environ, kwargs.get("friend_return", False))
        proc = subprocess.Popen([sys.executable, "-u", "-c", _CLIENT], env=env,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        proc.blockharbor_friend = adapter_channel
        self.children.append(proc)
        return proc

    def cleanup(self):
        for proc in self.children:
            if proc.poll() is None:
                proc.communicate(input=b"close\n", timeout=10)
            proc.blockharbor_friend.close()
        self.app.process_state()

    def exit_game(self, process, identity, selected):
        self.assertEqual(sessions.process_identity(process.pid), identity)
        self.assertTrue(selected())
        self.assertFalse(self.inventory())
        process.communicate(input=b"close\n", timeout=10)
        return True

    def inventory(self):
        return friend_mods.inventory(self.folder, "1.20.1", "forge")

    def wait(self):
        for _ in range(600):
            state = self.app.job_snapshot()
            if not state["busy"]:
                self.assertTrue(state["ok"], state["message"])
                return
            time.sleep(.02)
        self.fail("Play job timeout")

    def play(self):
        self.app.action("play", {"id": self.pid, "nickname": "TestGuest"})
        self.wait()
        self.assertEqual(len(self.children), 1)

    def send(self, message):
        child = self.children[-1]
        child.stdin.write((message + "\n").encode("ascii"))
        child.stdin.flush()
        return child.stdout.readline().decode("ascii").strip()

    def test_exact_forge_guest_missing_two_then_return_once(self):
        self.play()
        fx = catalog.ModSyncTests()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        fx.version, fx.loader = "1.20.1", "forge"
        manifest = tuple(sorted(fx.add(name, catalog.jar(name, "forge")) for name in ("mapmod", "maplib")))
        self.fetch.return_value = (manifest, ())
        self.assertEqual(self.send(_LOGIN), "WAIT")
        worker = self.children[0].blockharbor_friend
        for _ in range(60):
            time.sleep(.03)
            if worker.current and not worker.current.refreshed.is_set():
                self.assertEqual(self.send(_LOGIN), "WAIT")
                if worker.worker:
                    worker.worker.join(.3)
                    if not worker.worker.is_alive():
                        break
        worker.worker.join(4)
        self.assertEqual(self.close.call_count, 1)
        self.wait()
        self.assertEqual(len(self.children), 2)
        self.assertEqual(self.inventory(), manifest)
        self.assertTrue(self.launch.call_args.kwargs["friend_return"])
        self.assertEqual(self.launch.call_args.args[1:3], (self.folder, "TestGuest"))
        self.children[1].blockharbor_friend.scan.result(timeout=8)
        self.assertEqual(self.send("TITLE"), "JOIN " + ADDRESS)
        self.assertEqual(self.send("TITLE"), "PASS")
        self.assertEqual(self.send(_LOGIN), "PASS")
        self.assertEqual(self.fetch.call_count, 1)
        self.assertEqual(self.world.read_bytes(), b"unchanged")
        self.assertNotIn(ADDRESS, str(self.app.ui_job_snapshot()))

    def test_cancel_during_preflight_does_not_close_game(self):
        self.play()
        busy, done = threading.Event(), threading.Event()

        def hold(*args):
            busy.set()
            done.wait(4)
            return (bytes(64),), ()

        self.fetch.side_effect = hold
        self.assertEqual(self.send(_LOGIN), "WAIT")
        self.assertTrue(busy.wait(4))
        self.assertEqual(self.send("CANCEL " + _NONCE), "PASS")
        done.set()
        self.children[0].blockharbor_friend.worker.join(4)
        self.close.assert_not_called()
        self.assertEqual(self.inventory(), ())

    def test_session_key_from_another_process_cannot_authorize_login(self):
        self.play()
        channel = self.children[0].blockharbor_friend
        with socket.create_connection(channel.listener.getsockname(), timeout=3) as other:
            other.sendall((channel.key + " " + _LOGIN + "\n").encode())
            self.assertEqual(other.recv(80), b"")
        self.fetch.assert_not_called()
        self.close.assert_not_called()

    def test_failed_check_records_reason_without_invitation(self):
        self.play()
        self.fetch.side_effect = ValueError("Некорректный адрес " + ADDRESS)
        self.assertEqual(self.send(_LOGIN), "WAIT")
        self.children[0].blockharbor_friend.worker.join(4)
        self.assertEqual(self.send(_LOGIN), "PASS")
        self.close.assert_not_called()
        history = str(build_errors.history(self.app.store, self.pid))
        self.assertIn("доустановить", history)
        self.assertNotIn(ADDRESS, history)

    def test_pinned_development_adapter_only(self):
        natives = self.folder / ".blockharbor-natives/launch-test"
        natives.mkdir(parents=True)
        self.assertEqual(hashlib.sha256(adapter._JAR.read_bytes()).hexdigest(), adapter._SHA256)
        for loader in ("vanilla", "bta"):
            self.assertIsNone(adapter.prepare(self.folder, natives, "1.20.1", loader))
        self.assertIsNone(adapter.prepare(self.folder, natives, "1.12.2", "forge"))
        with patch.object(e4steam, "_verified", return_value=True):
            with patch.object(product, "_identity", product.make_identity("stable", "b"*40)):
                self.assertIsNone(adapter.prepare(self.folder, natives, "1.20.1", "forge"))
            channel = adapter.prepare(self.folder, natives, "1.20.1", "forge")
            self.addCleanup(channel.close)
            self.assertEqual((natives / "bh-friend.jar").read_bytes(), adapter._JAR.read_bytes())
            self.assertNotIn(channel.key, channel.argument)
