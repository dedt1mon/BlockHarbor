"""Fresh desktop metadata is one-time; Steam startup never opens a browser."""

import io
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing, contextmanager, nullcontext, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.request import ProxyHandler, Request, build_opener

import main
from launcher import friends, game, game_runs
from launcher.store import Store


class FirstDesktopRunTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "data"
        self.enterContext(patch("launcher.aliases.ensure_skin_support"))
        self.enterContext(patch.object(game, "install", side_effect=AssertionError("first run must not install Minecraft")))
        self.enterContext(patch("launcher.e4steam.ensure", side_effect=AssertionError("first run must not download mods")))

    def app(self):
        app = main.App(self.root)
        self.addCleanup(app.close)
        return app

    def test_noncanonical_data_root_uses_one_owner_and_prepares_each_game_window(self):
        intermediate = self.root.parent / "path-alias"
        intermediate.mkdir()
        supplied = intermediate / ".." / self.root.name
        self.assertNotEqual(supplied, self.root)
        app = main.App(supplied)
        self.addCleanup(app.close)
        pid = app.store.create("Проверка пути", "1.20.1", "forge")
        source = app.store.folder(pid)
        (source / "options.txt").write_bytes(b"kept settings")

        self.assertEqual(game_runs.prepare(app.store.root, pid, source, 0), self.root / "instances" / pid)
        extra = game_runs.prepare(app.store.root, pid, source, 1)
        self.assertEqual(extra, self.root / "game-runs" / pid / "slot-1")
        self.assertEqual((extra / "options.txt").read_bytes(), b"kept settings")
        self.assertEqual(app.coordinator.root, self.root)
        self.assertEqual(app.store.root, app.coordinator.root)

    def test_fresh_data_creates_one_forge_1201_profile_and_no_game_payload(self):
        app = self.app()
        self.assertEqual(app.store.all(), [])
        app.initialize_first_run()
        profiles = app.store.all()
        self.assertEqual([(p["name"], p["version"], p["loader"]) for p in profiles],
                         [("Моя сборка", "1.20.1", "forge")])
        self.assertEqual(app.store.get("active"), profiles[0]["id"])
        self.assertEqual(app.store.get("starterPending"), "0")
        app.initialize_first_run()
        self.assertEqual(app.store.all(), profiles)
        self.assertFalse((self.root / "game-cache/versions").exists())
        self.assertEqual(list(self.root.rglob("*.jar")), [])
        self.assertFalse((app.store.folder(profiles[0]["id"]) / game.STAMP).exists())

    def test_existing_empty_database_is_not_treated_as_a_fresh_install(self):
        Store(self.root)
        app = self.app()
        app.initialize_first_run()
        self.assertEqual(app.store.all(), [])

    def test_existing_profiles_selection_and_worlds_survive_initialization(self):
        store = Store(self.root)
        first = store.create("Старая сборка", "1.7.10", "forge")
        selected = store.create("Мой мир", "1.20.1", "vanilla")
        world = store.folder(first) / "saves" / "existing" / "level.dat"
        world.parent.mkdir(parents=True)
        world.write_bytes(b"existing world")
        expected = store.all()
        app = self.app()
        app.initialize_first_run()
        self.assertEqual(app.store.all(), expected)
        self.assertEqual(app.store.get("active"), selected)
        self.assertEqual(world.read_bytes(), b"existing world")

    def test_old_minimal_database_migrates_without_replacing_its_build_or_settings(self):
        self.root.mkdir(parents=True)
        pid = "1" * 32
        # sqlite3's transaction context commits but does not close the handle;
        # keep this fixture releasable before Windows removes its temp folder.
        with closing(sqlite3.connect(self.root / "settings.sqlite3")) as db, db:
            db.executescript("""
                CREATE TABLE profiles(id TEXT PRIMARY KEY, name TEXT NOT NULL, version TEXT NOT NULL, loader TEXT NOT NULL);
                CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            """)
            db.execute("INSERT INTO profiles VALUES (?, ?, ?, ?)", (pid, "Архивная сборка", "1.7.10", "forge"))
            db.executemany("INSERT INTO settings VALUES (?, ?)", [("active", pid), ("nickname", "PreviousPlayer")])
        world = self.root / "instances" / pid / "saves" / "existing" / "level.dat"
        world.parent.mkdir(parents=True)
        world.write_bytes(b"legacy world")
        app = self.app()
        app.initialize_first_run()
        self.assertEqual([(p["id"], p["name"], p["version"], p["loader"]) for p in app.store.all()],
                         [(pid, "Архивная сборка", "1.7.10", "forge")])
        self.assertEqual(app.store.get("active"), pid)
        self.assertEqual(app.store.get("nickname"), "PreviousPlayer")
        self.assertEqual(world.read_bytes(), b"legacy world")
        self.assertEqual(app.store.get("starterPending", "absent"), "absent")

    def test_new_window_with_pending_starter_keeps_a_profile_created_before_initialization(self):
        app = self.app()
        selected = app.store.create("Уже импортирована", "1.21.1", "neoforge")
        app.initialize_first_run()
        self.assertEqual([p["id"] for p in app.store.all()], [selected])
        self.assertEqual(app.store.get("active"), selected)
        self.assertEqual(app.store.get("starterPending"), "0")

    def test_two_windows_share_the_one_time_starter_decision(self):
        first, second = self.app(), self.app()
        second.initialize_first_run()
        first.initialize_first_run()
        self.assertEqual(len(first.store.all()), 1)
        self.assertEqual(first.store.all(), second.store.all())

    def test_deleted_starter_is_not_reseeded_in_the_same_or_a_reopened_app(self):
        app = self.app()
        app.initialize_first_run()
        pid = app.store.all()[0]["id"]
        app.store.move_profile(pid)
        app.store.purge_profile(pid)
        app.initialize_first_run()
        self.assertEqual(app.store.all(), [])
        app.close()
        reopened = self.app()
        reopened.initialize_first_run()
        self.assertEqual(reopened.store.all(), [])
        self.assertEqual(reopened.store.get("starterPending"), "0")

    def test_failed_metadata_creation_keeps_pending_flag_for_retry(self):
        app = self.app()
        with patch.object(app.store, "_create", side_effect=OSError("disk unavailable")), self.assertRaises(OSError):
            app.initialize_first_run()
        self.assertEqual(app.store.get("starterPending"), "1")
        self.assertEqual(app.store.all(), [])
        app.initialize_first_run()
        self.assertEqual(len(app.store.all()), 1)
        self.assertEqual(app.store.get("starterPending"), "0")


class DesktopRunSequenceTests(unittest.TestCase):
    def test_desktop_and_headless_startup_keep_first_run_and_external_actions_ordered(self):
        for headless in (False, True):
            with self.subTest(headless=headless):
                calls = []
                app = Mock()
                app.token = "test-session"
                app.window.startup_error = None
                app.closing.is_set.return_value = False
                app.initialize_first_run.side_effect = lambda: calls.append("metadata")
                app.window.show.side_effect = lambda _: calls.append("window")
                app.start_starter_components_in_background.side_effect = lambda: calls.append("components-scheduled")
                app.start_steam_in_background.side_effect = lambda: calls.append("steam-scheduled")
                app.updates.start_auto.side_effect = lambda: calls.append("updates")
                app.close.side_effect = lambda: calls.append("close")
                server = Mock()
                server.server_port = 18291
                server.serve_forever.side_effect = lambda **_: calls.append("serve")
                context = Mock()
                context.__enter__ = Mock(return_value=server)
                context.__exit__ = Mock(return_value=False)
                args = SimpleNamespace(data=Path("test-data"), profile=None, no_browser=headless,
                                       prepare_legacy_acceptance=False, legacy_forge_source=None)
                with patch.object(main.argparse.ArgumentParser, "parse_args", return_value=args), \
                        patch.object(main, "App", return_value=app), \
                        patch.object(main, "Server", return_value=context), \
                        patch.object(main.threading, "Thread") as thread, redirect_stdout(io.StringIO()) as output:
                    main.run()
                self.assertEqual(calls, ["metadata", "serve", "close"] if headless else
                                 ["metadata", "window", "components-scheduled", "steam-scheduled", "updates", "serve", "close"])
                app.start_steam.assert_not_called()
                thread.return_value.start.assert_called_once()
                thread.return_value.join.assert_called_once_with(timeout=2)
                if headless:
                    self.assertIn("http://127.0.0.1:18291/#test-session", output.getvalue())
                    app.window.show.assert_not_called()
                    app.start_starter_components_in_background.assert_not_called()
                    app.start_steam_in_background.assert_not_called()
                    app.updates.start_auto.assert_not_called()

    def test_slow_steam_discovery_does_not_block_http_and_close_prevents_late_spawn(self):
        for stage in ("registry", "process"):
            with self.subTest(stage=stage), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                executable = root / "steam.exe"
                executable.touch()
                app = main.App(root / "data")
                app.store.set("steamAutoStart", "1")
                app.store.set("autoUpdate", "0")
                entered, release = threading.Event(), threading.Event()

                def slow_registry():
                    if stage == "registry":
                        entered.set()
                        release.wait(5)
                    return True, executable

                @contextmanager
                def slow_process_probe(_):
                    if stage == "process":
                        entered.set()
                        release.wait(5)
                    yield True

                with main.Server(("127.0.0.1", 0), main.Handler) as server:
                    server.app = app
                    serving = threading.Thread(target=server.serve_forever, daemon=True)
                    worker = None
                    with (
                        patch.object(friends, "sys", SimpleNamespace(platform="win32")),
                        patch.object(friends, "_windows_steam", side_effect=slow_registry),
                        patch.object(friends, "startup_guard", side_effect=slow_process_probe),
                        patch.object(friends.subprocess, "Popen") as spawn,
                    ):
                        try:
                            worker = app.start_steam_in_background()
                            self.assertTrue(entered.wait(2))
                            self.assertTrue(worker.is_alive())
                            with app.lifecycle_lock:
                                self.assertIn(worker, app.workers)
                            self.assertIn(worker, app.scope.active_threads())
                            # Start the real HTTP loop only after scheduling
                            # Steam, as run() does. Its first state response must
                            # arrive while the Windows lookup remains blocked.
                            serving.start()
                            request = Request(f"http://127.0.0.1:{server.server_port}/api/state",
                                              headers={"Authorization": "Bearer " + app.token})
                            with build_opener(ProxyHandler({})).open(request, timeout=2) as response:
                                self.assertEqual(json.load(response)["appVersion"], main.VERSION)
                            self.assertTrue(worker.is_alive())
                            self.assertFalse(release.is_set())
                            app.close(timeout=0.05)
                            self.assertTrue(app.closing.is_set())
                            self.assertTrue(app.closed.is_set())
                            release.set()
                            worker.join(2)
                            self.assertFalse(worker.is_alive())
                            spawn.assert_not_called()
                            with app.lifecycle_lock:
                                self.assertNotIn(worker, app.workers)
                                self.assertEqual(app.timers, set())
                        finally:
                            release.set()
                            if worker:
                                worker.join(2)
                            if serving.is_alive():
                                server.shutdown()
                                serving.join(2)
                            app.close()
                            # Bounded close can defer the shared lease until the
                            # worker returns; ensure the fixture is releasable.
                            app.coordinator.close()


class SteamBackgroundStartupTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.browser = self.enterContext(patch.object(friends.webbrowser, "open"))
        self.shell = self.enterContext(patch.object(friends.os, "startfile", create=True))
        self.spawn = self.enterContext(patch.object(friends.subprocess, "Popen"))
        self.guard = self.enterContext(patch.object(friends, "startup_guard", side_effect=lambda _: nullcontext(True)))

    def test_missing_client_never_opens_steam_protocol_or_installation_page(self):
        with patch.object(friends.sys, "platform", "win32"), \
                patch.object(friends, "_windows_steam", return_value=(True, None)), \
                patch.dict(os.environ, {"ProgramFiles(x86)": str(self.root), "ProgramFiles": str(self.root)}):
            self.assertFalse(friends.start_background())
        self.browser.assert_not_called()
        self.shell.assert_not_called()
        self.spawn.assert_not_called()

    def test_registry_client_starts_silently_without_foreground_or_browser_fallback(self):
        executable = self.root / "steam.exe"
        executable.touch()
        with patch.object(friends.sys, "platform", "win32"), \
                patch.object(friends, "_windows_steam", return_value=(False, executable)):
            self.assertTrue(friends.start_background())
        self.spawn.assert_called_once()
        self.assertEqual(self.spawn.call_args.args[0], [str(executable), "-silent"])
        self.assertEqual(self.spawn.call_args.kwargs["cwd"], executable.parent)
        self.assertEqual(self.spawn.call_args.kwargs["stdin"], friends.subprocess.DEVNULL)
        self.assertTrue(self.spawn.call_args.kwargs["close_fds"])
        self.browser.assert_not_called()
        self.shell.assert_not_called()

    def test_installed_program_files_client_is_used_when_registry_has_no_executable(self):
        executable = self.root / "Steam/steam.exe"
        executable.parent.mkdir()
        executable.touch()
        with patch.object(friends.sys, "platform", "win32"), \
                patch.object(friends, "_windows_steam", return_value=(False, None)), \
                patch.dict(os.environ, {"ProgramFiles(x86)": str(self.root), "ProgramFiles": str(self.root / "absent")}):
            self.assertTrue(friends.start_background())
        self.assertEqual(self.spawn.call_args.args[0], [str(executable), "-silent"])
        self.browser.assert_not_called()

    def test_development_finds_machine_install_before_first_per_user_login(self):
        executable = self.root / "Игры" / "Custom Steam" / "steam.exe"
        executable.parent.mkdir(parents=True)
        executable.touch()
        registry = SimpleNamespace(HKEY_CURRENT_USER=1, HKEY_LOCAL_MACHINE=2, HKEY_CLASSES_ROOT=3,
                                   KEY_READ=1, KEY_WOW64_32KEY=2, KEY_WOW64_64KEY=4,
                                   OpenKey=Mock(), QueryValueEx=Mock(return_value=(str(executable.parent), 1)))
        registry.OpenKey.side_effect = [FileNotFoundError(), nullcontext("machine"), FileNotFoundError()]
        dev = main.product.make_identity("development", "c" * 40)
        with patch.object(main.product, "_identity", dev), \
                patch.object(friends.sys, "platform", "win32"), \
                patch.dict("sys.modules", winreg=registry):
            self.assertTrue(friends.start_background())
        registry.OpenKey.assert_any_call(2, r"Software\Valve\Steam", 0, registry.KEY_READ | registry.KEY_WOW64_32KEY)
        registry.QueryValueEx.assert_called_once_with("machine", "InstallPath")
        self.spawn.assert_called_once()
        self.assertEqual(self.spawn.call_args.args[0], [str(executable), "-silent"])
        self.shell.assert_not_called()
        self.browser.assert_not_called()

    def test_nonwindows_startup_does_not_probe_or_open_external_applications(self):
        with patch.object(friends.sys, "platform", "linux"), patch.object(friends, "_windows_steam") as locate:
            self.assertFalse(friends.start_background())
        locate.assert_not_called()
        self.spawn.assert_not_called()
        self.browser.assert_not_called()
        self.shell.assert_not_called()
        self.guard.assert_not_called()

    def test_running_or_inconclusive_client_never_receives_another_start_command(self):
        executable = self.root / "steam.exe"
        executable.touch()
        self.guard.side_effect = lambda _: nullcontext(False)
        with patch.object(friends.sys, "platform", "win32"), \
                patch.object(friends, "_windows_steam", return_value=(True, executable)):
            for _ in range(4):
                self.assertFalse(friends.start_background())
        self.spawn.assert_not_called()
        self.browser.assert_not_called()
        self.shell.assert_not_called()

    def test_reopening_launcher_only_starts_absent_steam_once(self):
        executable = self.root / "steam.exe"
        executable.touch()
        self.guard.side_effect = [nullcontext(True), nullcontext(False), nullcontext(False)]
        with patch.object(friends.sys, "platform", "win32"), \
                patch.object(friends, "_windows_steam", return_value=(True, executable)):
            self.assertTrue(friends.start_background())
            self.assertFalse(friends.start_background())
            self.assertFalse(friends.start_background())
        self.spawn.assert_called_once()
        self.assertEqual(self.spawn.call_args.args[0], [str(executable), "-silent"])
        self.shell.assert_not_called()

    def test_optional_steam_failure_does_not_abort_app_startup(self):
        app = SimpleNamespace(experience=Mock(), store=Mock())
        app.store.get.return_value = "1"
        with patch.object(friends, "start_background", side_effect=OSError("not available")):
            main.App.start_steam(app)
        self.assertEqual(app.experience.notify.call_args.args[1], "warning")
        app.experience.reset_mock()
        with patch.object(friends, "start_background", return_value=False):
            main.App.start_steam(app)
        app.experience.notify.assert_not_called()

    def test_windows_startup_uses_hidden_show_state_and_silent_argument(self):
        executable = self.root / "steam.exe"
        executable.touch()
        startup = SimpleNamespace(dwFlags=0, wShowWindow=99)
        with patch.object(friends.sys, "platform", "win32"), \
                patch.object(friends, "_windows_steam", return_value=(True, executable)), \
                patch.object(friends.subprocess, "STARTUPINFO", return_value=startup, create=True), \
                patch.object(friends.subprocess, "STARTF_USESHOWWINDOW", 1, create=True):
            self.assertTrue(friends.start_background())
        self.assertEqual(startup.dwFlags & 1, 1)
        self.assertEqual(startup.wShowWindow, 0)
        self.assertIs(self.spawn.call_args.kwargs["startupinfo"], startup)
        self.assertEqual(self.spawn.call_args.args[0], [str(executable), "-silent"])


class SteamConsentTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "data"
        self.enterContext(patch("launcher.aliases.ensure_skin_support"))
        self.app = main.App(self.root)
        self.addCleanup(self.app.close)
        self.launch = self.enterContext(patch.object(friends, "start_background"))

    def test_development_starts_steam_on_fresh_and_previously_disabled_installations(self):
        dev = main.product.make_identity("development", "c" * 40)
        with patch.object(main.product, "_identity", dev):
            self.assertTrue(self.app.state()["steamAutoStart"])
            self.app.start_steam()
            self.launch.assert_called_once()
            self.app.store.set("steamAutoStart", "0")
            self.assertTrue(self.app.state()["steamAutoStart"])
            worker = self.app.start_steam_in_background()
            worker.join(2)
            self.assertFalse(worker.is_alive())
            self.assertEqual(self.launch.call_count, 2)
            for revision, value in enumerate((False, True), 1):
                ack = self.app.action("settings", {"settingsSession": "f" * 32, "settingsRevision": revision,
                                                   "steamAutoStart": value, "memory": "6144"})
                self.assertEqual(ack["settings"], {"steamAutoStart": True, "memory": "6144"})
            self.assertTrue(self.app.state()["steamAutoStart"])
            self.assertEqual(Store(self.root).get("steamAutoStart"), "0")
        self.assertFalse(self.app.state()["steamAutoStart"])

    def test_missing_old_and_new_setting_never_grants_consent(self):
        for value in (None, "0", "false", "true", "yes"):
            if value is not None:
                self.app.store.set("steamAutoStart", value)
            self.app.start_steam()
            self.assertFalse(self.app.state()["steamAutoStart"])
        self.launch.assert_not_called()

    def test_explicit_consent_is_persisted_and_can_be_revoked(self):
        self.app.action("settings", {"steamAutoStart": True})
        self.assertTrue(self.app.state()["steamAutoStart"])
        # Saving consent changes the next startup, not foreground focus now.
        self.launch.assert_not_called()
        self.app.start_steam()
        self.launch.assert_called_once()
        self.app.action("settings", {})  # Old windows do not revoke or invent it.
        self.assertTrue(self.app.state()["steamAutoStart"])
        self.app.action("settings", {"steamAutoStart": False})
        self.app.start_steam()
        self.assertFalse(self.app.state()["steamAutoStart"])
        self.launch.assert_called_once()

    def test_strings_and_numbers_are_not_accepted_as_consent(self):
        for value in ("false", "true", 1, 0, None):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "Steam"):
                self.app.action("settings", {"steamAutoStart": value})
        self.assertEqual(self.app.store.get("steamAutoStart", "0"), "0")

    def test_closed_app_does_not_schedule_optional_steam_work(self):
        self.app.store.set("steamAutoStart", "1")
        self.app.close()
        self.assertIsNone(self.app.start_steam_in_background())
        self.launch.assert_not_called()
        self.assertEqual(self.app.timers, set())


if __name__ == "__main__":
    unittest.main()
