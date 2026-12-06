import ctypes
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from launcher import lifecycle, prism, prism_watch
from main import App


class PrismRunLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.app = App(self.root)
        self.addCleanup(self.app.close)
        self.pid = self.app.store.create("Prism несколько окон", "1.20.1", "vanilla")
        self.app.store.set("mode", "prism")
        self.enterContext(patch.object(self.app, "start_job", side_effect=lambda fn, **_: fn(lambda _message: None)))
        self.enterContext(patch("main.skin_network.prepare_player"))
        self.enterContext(patch("main.e4steam.ensure_if_supported", return_value=False))
        self.enterContext(patch.object(self.app.experience, "prepare_game_wardrobe"))

    def child(self):
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        def cleanup():
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=5)
        self.addCleanup(cleanup)
        return process

    def launch(self, process, *, eager_done=False):
        callbacks = {}
        def start(*_, **kwargs):
            callbacks.update(kwargs)
            if eager_done:
                kwargs["on_done"]()
            return process
        with patch.object(prism, "launch", side_effect=start):
            self.app.action("play", {"id": self.pid})
        return callbacks

    def assert_waiting_reserved(self):
        state = self.app.job_snapshot()
        self.assertEqual(state["runningProfiles"], [self.pid])
        self.assertEqual(state["preparingProfiles"], [self.pid])
        self.assertEqual(state["runningCounts"], {})
        self.assertTrue(self.app.profile_running(self.pid))
        with self.assertRaises(ValueError):
            self.app.require_profile_idle(self.pid)

    def test_immediate_observer_failure_retains_live_returned_prism(self):
        gui = self.child()
        self.launch(gui, eager_done=True)
        self.assert_waiting_reserved()
        peer = App(self.root)
        self.addCleanup(peer.close)
        with self.assertRaises(ValueError):
            peer.require_profile_idle(self.pid)
        gui.terminate()
        gui.wait(timeout=5)
        self.app.process_state()
        self.assertFalse(self.app.profile_running(self.pid))

    def test_observer_failure_after_return_keeps_prism_until_exit(self):
        gui = self.child()
        callbacks = self.launch(gui)
        callbacks["on_done"]()
        self.assert_waiting_reserved()
        gui.terminate()
        gui.wait(timeout=5)
        self.app.process_state()
        self.assertEqual(self.app.coordinator.snapshot()["runningProfiles"], [])

    def test_closing_owner_preserves_pending_prism_gui_in_other_window(self):
        gui = self.child()
        self.launch(gui, eager_done=True)
        self.app.close()
        peer = App(self.root)
        self.addCleanup(peer.close)
        self.assertIn(self.pid, peer.coordinator.snapshot()["runningProfiles"])
        with self.assertRaises(ValueError):
            peer.require_profile_idle(self.pid)
        gui.terminate()
        gui.wait(timeout=5)
        self.assertNotIn(self.pid, peer.coordinator.snapshot()["runningProfiles"])

    def test_closing_before_game_preserves_gui_after_its_observer_stops(self):
        gui, watcher = self.child(), self.child()
        callbacks = self.launch(gui)
        callbacks["on_waiting"](gui)
        callbacks["on_waiting"](watcher)
        watcher.terminate()
        watcher.wait(timeout=5)
        self.app.close()

        peer = App(self.root)
        self.addCleanup(peer.close)
        self.assertIsNone(gui.poll())
        self.assertIn(self.pid, peer.coordinator.snapshot()["runningProfiles"])
        self.assertEqual(peer.coordinator.snapshot()["runningCounts"], {})
        with self.assertRaises(ValueError):
            peer.require_profile_idle(self.pid)
        gui.terminate()
        gui.wait(timeout=5)
        self.assertNotIn(self.pid, peer.coordinator.snapshot()["runningProfiles"])

    def test_exited_watcher_does_not_discard_its_buffered_game_callback(self):
        gui, game = self.child(), self.child()
        callbacks = self.launch(gui)
        watcher = Mock()
        watcher.poll.return_value = 0
        callbacks["on_waiting"](watcher)
        # The observer has already written GAME; its Python callback has not
        # acquired process_lock yet. on_done is the ordered end of observation.
        self.app.process_state()
        observed = prism_watch.ObservedGame(watcher, game.pid)
        callbacks["on_game"](observed)
        callbacks["on_done"]()
        state = self.app.job_snapshot()
        self.assertEqual(state["runningProfiles"], [self.pid])
        self.assertEqual(state["runningCounts"], {self.pid: 1})
        self.assertEqual(state["preparingProfiles"], [])
        runs = self.app.coordinator.active_runs(self.pid)
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["slot"], 0)
        game.terminate()
        game.wait(timeout=5)
        self.app.process_state()
        self.assertFalse(self.app.profile_running(self.pid))


class ObservedPrismGameTests(unittest.TestCase):
    def test_failed_observer_never_makes_live_java_appear_finished(self):
        game = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        def cleanup():
            if game.poll() is None:
                game.terminate()
            game.wait(timeout=5)
        self.addCleanup(cleanup)
        watcher = Mock()
        watcher.poll.return_value = 13
        observed = prism_watch.ObservedGame(watcher, game.pid)
        self.assertIsNone(observed.poll())
        game.terminate()
        game.wait(timeout=5)
        self.assertEqual(observed.poll(), 13)

    def test_observer_can_publish_final_exit_code_after_java_exits(self):
        watcher = Mock()
        watcher.poll.return_value = None
        with patch.object(prism_watch, "process_identity", return_value={"pid": 123, "birth": "original"}):
            observed = prism_watch.ObservedGame(watcher, 123)
        with patch.object(prism_watch, "process_alive", return_value=False):
            self.assertIsNone(observed.poll())
            watcher.poll.return_value = 7
            self.assertEqual(observed.poll(), 7)


class PrismEngineDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.engine = self.root / "private" / "prismlauncher.exe"

    @staticmethod
    def kernel(rows):
        table = dict(rows)
        entries = iter(rows)

        def advance(_snapshot, pointer):
            try:
                pid, image = next(entries)
            except StopIteration:
                return 0
            entry = pointer._obj
            assert entry.dwSize > 0
            entry.th32ProcessID = pid
            entry.szExeFile = Path(image).name
            return 1

        def image(handle, flags, buffer, length):
            assert flags == 0
            buffer.value = str(table[handle - 1000])
            length._obj.value = len(buffer.value)
            return 1

        return SimpleNamespace(
            CreateToolhelp32Snapshot=Mock(return_value=11),
            Process32FirstW=Mock(side_effect=advance),
            Process32NextW=Mock(side_effect=advance),
            OpenProcess=Mock(side_effect=lambda _rights, _inherit, pid: 1000 + pid),
            QueryFullProcessImageNameW=Mock(side_effect=image),
            CloseHandle=Mock(return_value=1),
        )

    def discover(self, kernel, identity):
        with (
            patch.object(prism_watch, "os", SimpleNamespace(name="nt")),
            patch.object(ctypes, "WinDLL", return_value=kernel, create=True),
            patch.object(prism_watch, "process_identity", return_value=identity) as lookup,
        ):
            result = prism_watch.engine_process(self.engine)
        return result, lookup

    def test_exact_image_path_and_original_birth_identity_are_required(self):
        kernel = self.kernel([(41, self.root / "other" / "prismlauncher.exe"), (42, self.engine)])
        identity = {"pid": 42, "birth": "original"}
        guardian, lookup = self.discover(kernel, identity)
        self.assertIsInstance(guardian, prism_watch.ObservedEngine)
        self.assertEqual(guardian.pid, 42)
        self.assertEqual(guardian.identity, identity)
        lookup.assert_called_once_with(42)
        self.assertEqual(kernel.CloseHandle.call_args_list, [call(1041), call(1042), call(11)])
        kernel.CreateToolhelp32Snapshot.assert_called_once_with(0x2, 0)
        with patch("launcher.sessions.process_identity", return_value=identity):
            self.assertIsNone(guardian.poll())
        # A new unrelated process with the same PID cannot keep the slot busy.
        with patch("launcher.sessions.process_identity", return_value={"pid": 42, "birth": "reused"}):
            self.assertEqual(guardian.poll(), 0)

    def test_foreign_prism_and_unidentifiable_processes_are_not_adopted(self):
        kernel = self.kernel([(41, self.root / "other" / "prismlauncher.exe")])
        guardian, lookup = self.discover(kernel, {"pid": 41, "birth": "foreign"})
        self.assertIsNone(guardian)
        lookup.assert_not_called()
        for identity in (None, {"pid": 42, "birth": "unknown"}):
            with self.subTest(identity=identity):
                kernel = self.kernel([(42, self.engine)])
                guardian, _ = self.discover(kernel, identity)
                self.assertIsNone(guardian)
                self.assertEqual(kernel.CloseHandle.call_args_list, [call(1042), call(11)])

    def test_query_failure_closes_handles_and_missing_snapshot_is_optional(self):
        kernel = self.kernel([(42, self.engine)])
        kernel.QueryFullProcessImageNameW.side_effect = OSError("Image query denied")
        guardian, _ = self.discover(kernel, {"pid": 42, "birth": "test"})
        self.assertIsNone(guardian)
        self.assertEqual(kernel.CloseHandle.call_args_list, [call(1042), call(11)])
        kernel = self.kernel([])
        kernel.CreateToolhelp32Snapshot.return_value = ctypes.c_void_p(-1).value
        guardian, _ = self.discover(kernel, None)
        self.assertIsNone(guardian)
        kernel.CloseHandle.assert_not_called()

    def test_non_windows_environment_does_not_initialize_native_api(self):
        with (
            patch.object(prism_watch, "os", SimpleNamespace(name="posix")),
            patch.object(ctypes, "WinDLL", create=True) as native,
        ):
            self.assertIsNone(prism_watch.engine_process(self.engine))
            native.assert_not_called()


class PrismIpcFallbackTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.folder = self.root / "game"
        self.folder.mkdir()
        self.engine = self.root / "engine" / "prismlauncher.exe"
        self.cli = Mock()
        self.cli.wait.return_value = 0
        self.cli.poll.return_value = 0
        self.enterContext(patch.object(prism.sys, "platform", "win32"))
        self.enterContext(patch.object(prism, "_engine", return_value=self.engine))
        self.enterContext(patch.object(prism, "_instance", return_value="example"))
        self.enterContext(patch.object(prism.subprocess, "Popen", return_value=self.cli))

    def launch(self):
        return prism.launch(self.root, self.folder, "Test", "1.20.1", "vanilla", 2048, on_game=Mock())

    def test_successful_ipc_uses_gui_identity_before_observation_callback(self):
        guardian = prism_watch.ObservedEngine({"pid": 42, "birth": "original"})
        order = []
        with (
            patch.object(prism_watch, "engine_process", side_effect=lambda _path: order.append("engine") or guardian) as lookup,
            patch.object(prism_watch, "observe", side_effect=lambda *_args, **_kwargs: order.append("observe")),
        ):
            self.assertIs(self.launch(), guardian)
        lookup.assert_called_once_with(self.engine)
        self.assertEqual(order, ["engine", "observe"])

    def test_pending_cli_retains_its_own_handle(self):
        self.cli.wait.side_effect = subprocess.TimeoutExpired("prism", 1.5)
        self.cli.poll.return_value = None
        with patch.object(prism_watch, "engine_process") as lookup, patch.object(prism_watch, "observe"):
            self.assertIs(self.launch(), self.cli)
            lookup.assert_not_called()

    def test_close_after_spawn_publishes_pending_gui_before_observer_cancellation(self):
        self.cli.wait.side_effect = subprocess.TimeoutExpired("prism", 1.5)
        self.cli.poll.return_value = None
        order = []
        def cancelled_observer(*_args, **_kwargs):
            order.append("observe")
            raise lifecycle.OperationCancelled("Closing")
        with patch.object(prism_watch, "observe", side_effect=cancelled_observer):
            with self.assertRaises(lifecycle.OperationCancelled):
                prism.launch(self.root, self.folder, "Test", "1.20.1", "vanilla", 2048,
                             on_game=Mock(), on_waiting=lambda process: order.append(process))
        self.assertEqual(order, [self.cli, "observe"])


if __name__ == "__main__":
    unittest.main()
