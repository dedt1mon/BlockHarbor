"""Actual App/process/listener ownership with SDK-free, non-Minecraft fixtures."""
from contextlib import redirect_stderr
import io
import json
import os
from pathlib import Path
import queue
import secrets
import stat
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import main
from launcher import game, skin_network
from launcher.steam_bridge_endpoint import owns_listener
from launcher.steam_bridge_session import DevelopmentSession, capability
from tests.test_steam_bridge import wait_until
from tools.smoke_multilaunch import attach_frame, wait_job
from tools import steam_game_dev as dev

ROOT = Path(__file__).resolve().parents[1]
LISTENER = """
import json, os, socket, sys, time
from pathlib import Path
ready, stop, close = map(Path, sys.argv[1:])
listener = socket.socket()
listener.bind(('127.0.0.1', 0)); listener.listen(4)
temporary = ready.with_suffix('.tmp')
temporary.write_text(json.dumps({'pid': os.getpid(), 'port': listener.getsockname()[1]}))
os.replace(temporary, ready)
deadline = time.monotonic() + 60
try:
    while not stop.exists() and time.monotonic() < deadline:
        if close.exists() and listener is not None:
            listener.close(); listener = None
        time.sleep(.02)
finally:
    if listener is not None: listener.close()
sys.exit(0 if stop.exists() else 97)
"""


class QueueConsole:
    """No terminal or blocked input() is needed by automated fixtures."""
    def __init__(self):
        self.commands = queue.Queue(maxsize=8)

    def read(self, stopped):
        while not stopped.wait(.01):
            try:
                line = self.commands.get_nowait()
            except queue.Empty:
                continue
            if line is None:
                raise EOFError
            return line
        raise EOFError


class DevelopmentDataTests(unittest.TestCase):
    def test_fresh_metadata_is_one_vanilla_profile_and_keeps_automatic_actions_off(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = dev.prepare_data(Path(temporary) / "fresh", "LanHost")
            app = main.App(root)
            try:
                app.initialize_first_run()
                rows = app.store.all()
                self.assertEqual(len(rows), 1)
                self.assertEqual((rows[0]["version"], rows[0]["loader"]), ("1.21.1", "vanilla"))
                self.assertEqual(app.store.get("nickname"), "LanHost")
                for name in ("starterPending", "steamAutoStart", "autoUpdate", "checkUpdatesOnStart"):
                    self.assertEqual(app.store.get(name), "0")
                self.assertEqual(app.games, {})
            finally:
                app.close()

    def test_existing_normal_redirected_and_invalid_roots_are_not_modified(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            existing = base / "existing"
            existing.mkdir()
            saved = existing / "world.txt"
            saved.write_bytes(b"keep")
            with self.assertRaises(FileExistsError):
                dev.prepare_data(existing, "LanHost")
            self.assertEqual(saved.read_bytes(), b"keep")
            self.assertEqual(list(existing.iterdir()), [saved])
            normal = base / "normal"
            with patch.object(main, "default_root", return_value=normal):
                for path in (normal, normal / "nested", base):
                    with self.subTest(path=path), self.assertRaises(ValueError):
                        dev.prepare_data(path, "LanHost")
            self.assertFalse(normal.exists())
            invalid = base / "invalid"
            with self.assertRaises(ValueError):
                dev.prepare_data(invalid, "not a nickname")
            self.assertFalse(invalid.exists())
            redirected = base / "alias"
            try:
                redirected.symlink_to(existing, target_is_directory=True)
            except OSError:
                return  # Creating a Windows symlink can require an unavailable privilege.
            with self.assertRaises(ValueError):
                dev.prepare_data(redirected / "new", "LanHost")
            self.assertFalse((existing / "new").exists())

    def test_existing_parent_dotdot_is_canonicalized_without_reusing_data(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            parent = base / "existing parent"
            parent.mkdir()
            supplied = parent / ".." / "fresh"
            root = dev.prepare_data(supplied, "LanHost")
            self.assertEqual(root, (base / "fresh").resolve())
            with self.assertRaises(FileExistsError):
                dev.prepare_data(supplied, "LanGuest")
            self.assertEqual(dev.Store(root).get("nickname"), "LanHost")

    def test_missing_parent_cannot_be_erased_by_canonicalization(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            with self.assertRaises(FileNotFoundError):
                dev.prepare_data(base / "missing" / ".." / "fresh", "LanHost")
            self.assertEqual(list(base.iterdir()), [])

    def test_reparse_attribute_is_rejected_before_resolving_or_creating_data(self):
        with tempfile.TemporaryDirectory() as temporary:
            parent = Path(temporary)
            original = Path.lstat

            def reparse_info(path, *args, **kwargs):
                info = original(path, *args, **kwargs)
                if path == parent:
                    return SimpleNamespace(st_mode=info.st_mode,
                                           st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
                return info

            with patch.object(Path, "lstat", reparse_info), patch.object(dev, "Store") as store:
                with self.assertRaisesRegex(ValueError, "redirected path components"):
                    dev.prepare_data(parent / "fresh", "LanHost")
                store.assert_not_called()
            self.assertEqual(list(parent.iterdir()), [])

    @unittest.skipIf(os.name == "nt", "Native Windows junctions are checked separately")
    def test_symlink_cannot_be_hidden_by_dotdot_or_a_dangling_leaf(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            target = base / "target"
            target.mkdir()
            redirected = base / "alias"
            redirected.symlink_to(target, target_is_directory=True)
            dangling = base / "dangling"
            dangling.symlink_to(base / "absent", target_is_directory=True)
            for path in (redirected / "fresh", redirected / ".." / "escaped", dangling):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    dev.prepare_data(path, "LanHost")
            self.assertEqual(list(target.iterdir()), [])
            self.assertFalse((base / "escaped").exists())
            self.assertFalse((base / "absent").exists())

    def test_cli_opt_in_is_required_before_data_or_helper_and_capability_stays_closed(self):
        with patch.object(dev, "prepare_data") as data, patch.object(dev, "inspect_build") as build, \
                redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            dev.main(["--build", "build", "--data", "new-data", "--nickname", "LanHost"])
        self.assertEqual(error.exception.code, 2)
        data.assert_not_called()
        build.assert_not_called()
        with patch.dict(os.environ, {"BLOCKHARBOR_STEAM_ENABLED": "1", "SteamAppId": "480"}):
            self.assertFalse(capability()["available"])
            self.assertEqual(capability()["twoClientAcceptance"], "NOT_RUN")


@unittest.skipUnless(os.name == "nt", "Requires real Windows path aliases and junctions")
class WindowsDevelopmentDataTests(unittest.TestCase):
    def short_path(self, path):
        import ctypes
        from ctypes import wintypes
        function = ctypes.WinDLL("kernel32", use_last_error=True).GetShortPathNameW
        function.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
        function.restype = wintypes.DWORD
        size = function(str(path), None, 0)
        self.assertGreater(size, 0, ctypes.get_last_error())
        self.assertLessEqual(size, 32768)
        buffer = ctypes.create_unicode_buffer(size)
        written = function(str(path), buffer, size)
        self.assertGreater(written, 0, ctypes.get_last_error())
        self.assertLess(written, size)
        short = Path(buffer.value)
        # An unchanged long name does not exercise the reported CI failure.
        # Hosted Windows must provide a real 8.3 alias; do not fake or skip it.
        self.assertNotEqual(short, path.resolve(), "The Windows fixture needs a real 8.3 path alias")
        self.assertEqual(short.resolve(), path.resolve())
        return short

    def test_native_short_path_initializes_once_and_preserves_normal_data_boundaries(self):
        with tempfile.TemporaryDirectory(prefix="BlockHarbor Steam path ") as temporary:
            parent = Path(temporary)
            short_parent = self.short_path(parent)
            supplied = short_parent / "fresh data"
            self.assertNotEqual(supplied, supplied.resolve())
            root = dev.prepare_data(supplied, "LanHost")
            self.assertEqual(root, (parent / "fresh data").resolve())
            rows = dev.Store(root).all()
            self.assertEqual(len(rows), 1)
            self.assertEqual((rows[0]["version"], rows[0]["loader"]), ("1.21.1", "vanilla"))
            for spelling in (supplied, root):
                with self.subTest(spelling=spelling), self.assertRaises(FileExistsError):
                    dev.prepare_data(spelling, "LanGuest")
            self.assertEqual(dev.Store(root).get("nickname"), "LanHost")
            normal = parent / "normal data"
            normal.mkdir()
            sentinel = normal / "world.txt"
            sentinel.write_bytes(b"keep")
            short_normal = self.short_path(normal)
            for normal_spelling, paths in (
                (normal.resolve(), (short_normal, short_normal / "nested", short_parent)),
                (short_normal, (normal.resolve(), normal.resolve() / "nested", parent.resolve())),
            ):
                with patch.object(main, "default_root", return_value=normal_spelling):
                    for path in paths:
                        with self.subTest(normal=normal_spelling, path=path), self.assertRaises(ValueError):
                            dev.prepare_data(path, "LanHost")
            self.assertEqual(list(normal.iterdir()), [sentinel])
            self.assertEqual(sentinel.read_bytes(), b"keep")

    def test_native_junction_is_rejected_before_canonicalization_and_preserves_target(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            target = base / "target"
            target.mkdir()
            sentinel = target / "world.txt"
            sentinel.write_bytes(b"keep")
            redirected = base / "junction"
            result = subprocess.run(
                ["cmd.exe", "/d", "/c", "mklink", "/J", str(redirected), str(target)],
                capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue(redirected.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
            for path in (redirected, redirected / "fresh", redirected / ".." / "escaped"):
                with self.subTest(path=path), self.assertRaisesRegex(ValueError, "redirected path components"):
                    dev.prepare_data(path, "LanHost")
            self.assertEqual(list(target.iterdir()), [sentinel])
            self.assertEqual(sentinel.read_bytes(), b"keep")
            self.assertFalse((base / "escaped").exists())


@unittest.skipUnless(sys.platform in ("win32", "linux"), "Native listener ownership adapter")
class SteamGameOwnershipTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.app = main.App(dev.prepare_data(self.root / "data", "LanHost"))
        attach_frame(self.app)
        self.addCleanup(self.app.close)
        self.profile = self.app.store.all()[0]["id"]

    def child(self, folder):
        name = secrets.token_hex(8)
        ready, stop, close = [self.root / (name + suffix) for suffix in (".json", ".stop", ".close")]
        process = subprocess.Popen(
            [sys.executable, "-B", "-c", LISTENER, str(ready), str(stop), str(close)],
            cwd=folder, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

        def cleanup():
            stop.touch()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)

        self.addCleanup(cleanup)
        wait_until(lambda: ready.is_file(), seconds=5)
        receipt = json.loads(ready.read_text())
        self.assertEqual(receipt["pid"], process.pid)
        return SimpleNamespace(process=process, port=receipt["port"], stop=stop, close=close)

    def launch(self, app=None, profile=None):
        app, profile = app or self.app, profile or self.profile
        children = []

        def spawn(cache, folder, nickname, *, before_start=None, **_kwargs):
            if before_start:
                before_start()
            child = self.child(folder)
            children.append(child)
            return child.process

        # Keep the real App.action -> claim -> workspace -> _track_game path.
        # Only game installation, network skins and the Java executable boundary
        # are replaced; this test does not run Minecraft or contact Steam.
        with patch.object(game, "install"), patch.object(game, "launch_local", side_effect=spawn), \
                patch.object(skin_network, "prepare_player", return_value={}):
            accepted = app.action("play", {"id": profile, "allowWithoutSteam": True})
            result = wait_job(app, accepted, time.monotonic() + 10)
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(children), 1)
        child = children[0]
        child.run_id = next(key for key, row in app.games.items() if row[0] is child.process)
        return child

    def session(self, *, unresponsive=False):
        original = subprocess.Popen

        def spawn(_args, **kwargs):
            if unresponsive:
                code = ("import sys,time; from launcher.steam_bridge_session import packet,ID; "
                        "sys.stdout.buffer.write(packet(128,0,ID.pack(101))); "
                        "sys.stdout.buffer.flush(); time.sleep(30)")
                command = [sys.executable, "-B", "-c", code]
            else:
                command = [sys.executable, "-B", str(ROOT / "tests/fixtures/steam_bridge_helper_fixture.py")]
            return original(command, **kwargs)

        with patch("launcher.steam_bridge_session.inspect_build", return_value=(ROOT, ROOT / "fixture")), \
                patch("launcher.steam_bridge_session.subprocess.Popen", side_effect=spawn):
            session = DevelopmentSession(ROOT, development=True)
        self.addCleanup(session.close)
        return session

    def controller(self, *, session=None):
        session = session or self.session()
        console = QueueConsole()
        with patch.object(dev, "DevelopmentSession", return_value=session):
            service = dev.GameConsole(self.app, ROOT, development=True, console=console, output=io.StringIO())
        self.addCleanup(service.close)
        return service, console

    def test_real_app_launch_selects_one_run_and_neighbour_exit_does_not_retarget_room(self):
        first, second = self.launch(), self.launch()
        service, _ = self.controller()
        self.assertEqual({row["runId"] for row in service.games()}, {first.run_id, second.run_id})
        self.assertEqual({row["slot"] for row in service.games()}, {0, 1})
        service.host_game(second.run_id, second.port)
        wait_until(lambda: service.session.snapshot()["state"] == "hosting")
        first.stop.touch()
        first.process.wait(timeout=3)
        self.app.game_running()
        self.assertEqual(service.session.snapshot()["state"], "hosting")
        self.assertEqual([row["runId"] for row in service.games()], [second.run_id])
        second.stop.touch()
        second.process.wait(timeout=3)
        self.app.game_running()
        wait_until(lambda: service.session.snapshot()["state"] == "idle")

    def test_foreign_listener_stale_birth_untracked_pid_and_non_game_claims_fail_before_host(self):
        child = self.launch()
        foreign = self.child(self.root)
        service, _ = self.controller()
        with patch.object(service.session, "host", wraps=service.session.host) as host:
            with self.assertRaises(ValueError):
                service.host_game(child.run_id, foreign.port)
            with self.assertRaises(ValueError):
                service.host_game("0" * 32, child.port)
            original = dict(self.app.coordinator.claims[child.run_id])
            for change in (
                {"stage": "preparing"}, {"stage": "prism"}, {"slot": 7},
                {"process": {**original["process"], "birth": "unknown"}},
                {"process": {**original["process"], "birth": original["process"]["birth"] + "0"}},
                {"process": {**original["process"], "pid": foreign.process.pid}},
            ):
                with self.subTest(change=change):
                    self.app.coordinator.claims[child.run_id] = {**original, **change}
                    with self.assertRaises(ValueError):
                        service.host_game(child.run_id, child.port)
            self.app.coordinator.claims[child.run_id] = original
            tracked = self.app.games[child.run_id]
            self.app.games[child.run_id] = (SimpleNamespace(pid=child.process.pid, poll=lambda: None), tracked[1])
            with self.assertRaises(ValueError):
                service.host_game(child.run_id, child.port)
            self.app.games[child.run_id] = tracked
            host.assert_not_called()

    def test_other_window_record_and_non_vanilla_version_cannot_authorize_hosting(self):
        other = main.App(self.app.store.root)
        self.addCleanup(other.close)
        attach_frame(other)
        foreign = self.launch(other, other.store.all()[0]["id"])
        self.assertIn(foreign.run_id, {row["runId"] for row in self.app.coordinator.active_runs()})
        child = self.launch()
        service, _ = self.controller()
        with patch.object(service.session, "host", wraps=service.session.host) as host:
            with self.assertRaises(ValueError):
                service.host_game(foreign.run_id, foreign.port)
            for version, loader in (("1.21.1", "neoforge"), ("1.20.1", "vanilla")):
                with self.app.store.connection() as db:
                    db.execute("UPDATE profiles SET version=?,loader=? WHERE id=?", (version, loader, self.profile))
                with self.assertRaisesRegex(ValueError, "only Vanilla 1.21.1"):
                    service.host_game(child.run_id, child.port)
            host.assert_not_called()

    def test_listener_loss_and_exact_popen_removal_revoke_without_killing_game(self):
        child = self.launch()
        neighbour = self.launch()
        service, _ = self.controller()
        service.host_game(child.run_id, child.port)
        wait_until(lambda: service.session.snapshot()["state"] == "hosting")
        tracked = self.app.games.pop(child.run_id)
        # The claim and OS listener still match. Losing App's exact owned Popen
        # alone must now invalidate the room's continuing authorization.
        self.assertTrue(owns_listener(self.app.coordinator.claims[child.run_id]["process"], child.port))
        wait_until(lambda: service.session.snapshot()["state"] == "idle")
        self.assertIsNone(child.process.poll())
        self.app.games[child.run_id] = tracked
        service.host_game(child.run_id, child.port)
        wait_until(lambda: service.session.snapshot()["state"] == "hosting")
        self.app.games[child.run_id] = (neighbour.process, tracked[1])
        wait_until(lambda: service.session.snapshot()["state"] == "idle")
        self.assertIsNone(child.process.poll())
        self.assertIsNone(neighbour.process.poll())
        self.app.games[child.run_id] = tracked
        service.host_game(child.run_id, child.port)
        wait_until(lambda: service.session.snapshot()["state"] == "hosting")
        child.close.touch()
        wait_until(lambda: service.session.snapshot()["state"] == "idle")
        self.assertIsNone(child.process.poll())

    def test_window_cancel_stops_helper_even_if_coordinator_cleanup_is_deferred(self):
        child = self.launch()
        service, _ = self.controller()
        service.host_game(child.run_id, child.port)
        wait_until(lambda: service.session.snapshot()["state"] == "hosting")
        with patch.object(self.app, "request_close", return_value=True):
            started = time.monotonic()
            self.app.scope.cancel()
            service.close()
        self.assertLess(time.monotonic() - started, 3)
        self.assertFalse(self.app.coordinator.closed)
        self.assertIsNone(child.process.poll())
        self.assertIsNotNone(service.session._process.poll())
        self.assertTrue(all(not thread.is_alive() for thread in
                            (service._worker, service._cleanup, service.session._writer,
                             service.session._reader, service.session._timer)))
        with self.assertRaises(ValueError):
            service.host_game(child.run_id, child.port)

    def test_quit_and_eof_close_only_developer_resources_and_preserve_live_game(self):
        for command in ("quit", None):
            with self.subTest(command=command):
                # Give each case its own real App; a closed App cannot be reused.
                if self.app.closing.is_set():
                    self.app = main.App(dev.prepare_data(self.root / "next", "LanHost"))
                    self.addCleanup(self.app.close)
                    attach_frame(self.app)
                    self.profile = self.app.store.all()[0]["id"]
                child = self.launch()
                service, console = self.controller()
                console.commands.put(command)
                wait_until(lambda: service.closed.is_set())
                service.close()
                self.assertIsNone(child.process.poll())
                self.assertTrue(self.app.closing.is_set())

    def test_hung_private_helper_is_terminated_within_bound_without_terminating_game(self):
        child = self.launch()
        service, _ = self.controller(session=self.session(unresponsive=True))
        started = time.monotonic()
        service.close()
        self.assertLess(time.monotonic() - started, 5)
        self.assertIsNotNone(service.session._process.poll())
        self.assertIsNone(child.process.poll())

    def test_partial_thread_start_failure_waits_for_the_actual_cleanup_owner(self):
        session = self.session()
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()
        original_close, original_start = session.close, threading.Thread.start
        errors = []

        def close():
            entered.set()
            if not release.wait(3):
                raise RuntimeError("fixture cleanup was not released")
            original_close()

        def start(thread):
            if thread.name == "steam-game-console":
                raise RuntimeError("fixture console thread start failed")
            return original_start(thread)

        def construct():
            try:
                dev.GameConsole(self.app, ROOT, development=True,
                                console=QueueConsole(), output=io.StringIO())
            except Exception as error:
                errors.append(error)
            finally:
                finished.set()

        with patch.object(dev, "DevelopmentSession", return_value=session), \
                patch.object(session, "close", side_effect=close), \
                patch.object(threading.Thread, "start", start):
            factory = threading.Thread(target=construct)
            factory.start()
            try:
                self.assertTrue(entered.wait(2))
                self.assertFalse(finished.wait(.1), "Factory escaped before helper cleanup finished")
            finally:
                release.set()
                factory.join(4)
        self.assertFalse(factory.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertIn("thread start failed", str(errors[0]))
        self.assertIsNotNone(session._process.poll())
        self.assertTrue(all(not thread.is_alive() for thread in (session._writer, session._reader, session._timer)))


class WindowsConsoleTests(unittest.TestCase):
    def test_polling_input_stops_without_a_keypress_and_never_reads_a_blocked_character(self):
        keys = SimpleNamespace(kbhit=lambda: False, getwch=Mock())
        stopped, finished = threading.Event(), threading.Event()
        with patch.object(sys, "platform", "win32"), patch.object(sys, "stdin") as source, \
                patch.dict(sys.modules, {"msvcrt": keys}):
            source.isatty.return_value = True
            console = dev.WindowsConsole(io.StringIO())

        def read():
            try:
                console.read(stopped)
            except EOFError:
                finished.set()

        reader = threading.Thread(target=read)
        reader.start()
        stopped.set()
        reader.join(1)
        self.assertTrue(finished.is_set())
        self.assertFalse(reader.is_alive())
        keys.getwch.assert_not_called()

    def test_bounded_command_and_eof_from_windows_console(self):
        for text, expected in (("status\r", "status"), ("\x1a", EOFError), ("x" * 1025 + "\r", ValueError)):
            with self.subTest(text=text[:8]):
                chars = iter(text)
                keys = SimpleNamespace(kbhit=lambda: True, getwch=lambda: next(chars))
                with patch.object(sys, "platform", "win32"), patch.object(sys, "stdin") as source, \
                        patch.dict(sys.modules, {"msvcrt": keys}):
                    source.isatty.return_value = True
                    console = dev.WindowsConsole(io.StringIO())
                stopped = Mock()
                stopped.wait.return_value = False
                if isinstance(expected, type):
                    with self.assertRaises(expected):
                        console.read(stopped)
                else:
                    self.assertEqual(console.read(stopped), expected)


if __name__ == "__main__":
    unittest.main()
