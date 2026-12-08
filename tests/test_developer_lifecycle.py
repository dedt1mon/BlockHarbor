"""Trusted in-process services follow one window's startup and cleanup."""

import builtins
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import io
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import main


class DeveloperLifecycleTests(unittest.TestCase):
    @contextmanager
    def window(self):
        calls = []

        def record(name):
            return lambda *args, **kwargs: calls.append(name)

        app = Mock()
        app.token = "test-session"
        app.closing.is_set.return_value = False
        app.initialize_first_run.side_effect = record("metadata")
        app.window.show.side_effect = record("window")
        app.start_steam_in_background.side_effect = record("steam-scheduled")
        app.updates.start_auto.side_effect = record("updates")
        app.close.side_effect = record("app-close")
        server = Mock()
        server.server_port = 18291
        server.serve_forever.side_effect = record("serve")
        server_context = Mock()
        server_context.__enter__ = Mock(return_value=server)
        server_context.__exit__ = Mock(return_value=False)
        monitor = Mock()
        monitor.start.side_effect = record("monitor-start")
        monitor.join.side_effect = record("monitor-join")
        service = Mock()
        service.close.side_effect = record("service-close")

        def make_service(received):
            calls.append("factory")
            return service

        factory = Mock(side_effect=make_service)
        with patch.object(main, "App", return_value=app) as create_app, \
                patch.object(main, "Server", return_value=server_context), \
                patch.object(main.threading, "Thread", return_value=monitor) as create_thread, \
                redirect_stdout(io.StringIO()):
            yield SimpleNamespace(app=app, server=server, service=service, factory=factory,
                                  monitor=monitor, create_app=create_app,
                                  create_thread=create_thread, calls=calls)

    def assert_closed(self, state, *, monitor_started=True):
        state.service.close.assert_called_once_with()
        state.app.close.assert_called_once_with()
        self.assertLess(state.calls.index("service-close"), state.calls.index("app-close"))
        if monitor_started:
            state.monitor.join.assert_called_once_with(timeout=2)
            self.assertLess(state.calls.index("app-close"), state.calls.index("monitor-join"))
        else:
            state.monitor.join.assert_not_called()

    def test_service_receives_the_actual_initialized_window_before_external_startup(self):
        for headless in (False, True):
            with self.subTest(headless=headless), self.window() as state:
                def factory(received):
                    self.assertIs(received, state.app)
                    self.assertIs(state.server.app, received)
                    self.assertIs(received.shutdown, state.server.shutdown)
                    received.initialize_first_run.assert_called_once_with()
                    state.monitor.start.assert_not_called()
                    received.window.show.assert_not_called()
                    state.calls.append("factory")
                    return state.service

                state.factory.side_effect = factory
                argv = ["--data", "developer-data"] + (["--no-browser"] if headless else [])
                main.run(argv, service_factory=state.factory)
                state.create_app.assert_called_once_with(Path("developer-data"))
                state.factory.assert_called_once_with(state.app)
                state.monitor.start.assert_called_once_with()
                state.server.serve_forever.assert_called_once_with(poll_interval=0.2)
                self.assertLess(state.calls.index("metadata"), state.calls.index("factory"))
                self.assertLess(state.calls.index("factory"), state.calls.index("monitor-start"))
                if headless:
                    state.app.window.show.assert_not_called()
                    state.app.start_steam_in_background.assert_not_called()
                    state.app.updates.start_auto.assert_not_called()
                else:
                    self.assertLess(state.calls.index("factory"), state.calls.index("window"))
                    self.assertLess(state.calls.index("window"), state.calls.index("steam-scheduled"))
                    self.assertLess(state.calls.index("steam-scheduled"), state.calls.index("updates"))
                self.assert_closed(state)

    def test_factory_failure_closes_app_without_starting_monitor_or_window(self):
        with self.window() as state:
            failure = RuntimeError("developer service could not start")
            state.factory.side_effect = failure
            with self.assertRaises(RuntimeError) as raised:
                main.run([], service_factory=state.factory)
            self.assertIs(raised.exception, failure)
            state.factory.assert_called_once_with(state.app)
            state.app.close.assert_called_once_with()
            state.service.close.assert_not_called()
            state.create_thread.assert_not_called()
            state.app.window.show.assert_not_called()
            state.server.serve_forever.assert_not_called()

    def test_window_or_server_failure_closes_the_owned_service_and_app(self):
        for stage in ("window", "serve"):
            with self.subTest(stage=stage), self.window() as state:
                failure = OSError(stage + " failed")
                operation = state.app.window.show if stage == "window" else state.server.serve_forever
                operation.side_effect = failure
                with self.assertRaises(OSError) as raised:
                    main.run([], service_factory=state.factory)
                self.assertIs(raised.exception, failure)
                self.assert_closed(state)

    def test_service_close_failure_cannot_skip_app_cleanup_or_monitor_join(self):
        with self.window() as state:
            failure = RuntimeError("developer service close failed")

            def close():
                state.calls.append("service-close")
                raise failure

            state.service.close.side_effect = close
            with self.assertRaises(RuntimeError) as raised:
                main.run(["--no-browser"], service_factory=state.factory)
            self.assertIs(raised.exception, failure)
            self.assert_closed(state)

    def test_ctrl_c_in_main_thread_closes_service_app_and_monitor(self):
        with self.window() as state:
            interruption = KeyboardInterrupt()
            state.server.serve_forever.side_effect = interruption
            with self.assertRaises(KeyboardInterrupt) as raised:
                main.run([], service_factory=state.factory)
            self.assertIs(raised.exception, interruption)
            state.server.serve_forever.assert_called_once_with(poll_interval=0.2)
            self.assert_closed(state)

    def test_ordinary_startup_does_not_import_a_developer_transport(self):
        original_import = builtins.__import__

        def guard(name, *args, **kwargs):
            if name.startswith(("launcher.steam_bridge", "tools.steam_bridge", "tools.steam_game")):
                raise AssertionError("Normal startup imported a developer transport")
            return original_import(name, *args, **kwargs)

        with self.window() as state, patch("builtins.__import__", side_effect=guard):
            main.run(["--no-browser"])
            state.app.initialize_first_run.assert_called_once_with()
            state.server.serve_forever.assert_called_once_with(poll_interval=0.2)
            state.app.close.assert_called_once_with()
            state.monitor.join.assert_called_once_with(timeout=2)
            state.service.close.assert_not_called()
            self.assertEqual(state.calls, ["metadata", "monitor-start", "serve", "app-close", "monitor-join"])

    def test_service_flags_are_rejected_before_any_app_is_created(self):
        for flag in ("--service-factory", "--service-directory", "--steam-development"):
            with self.subTest(flag=flag), self.window() as state, redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    main.run([flag, "untrusted-input"])
                self.assertEqual(raised.exception.code, 2)
                state.create_app.assert_not_called()
                state.create_thread.assert_not_called()
                state.factory.assert_not_called()


if __name__ == "__main__":
    unittest.main()
