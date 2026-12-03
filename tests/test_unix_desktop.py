"""Owned Unix window pipes, navigation isolation and portal selection policy."""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from launcher import desktop_host, platforms, system_browser, window


class DesktopOriginTests(unittest.TestCase):
    def test_only_the_authenticated_loopback_origin_stays_inside_window(self):
        origin = "http://127.0.0.1:42391/#test-secret"
        for url in (origin, "http://127.0.0.1:42391/?window=marker#another-fragment",
                    "http://127.0.0.1:42391/assets/icon.svg"):
            self.assertTrue(desktop_host.allowed_navigation(url, origin))
        for url in ("http://localhost:42391/", "http://127.0.0.1:42392/",
                    "https://127.0.0.1:42391/", "https://example.com/",
                    "http://127.0.0.1:42391@example.com/", "file:///etc/passwd",
                    "javascript:alert(1)", "data:text/html,test", "about:blank",
                    "http://127.0.0.1:65536/", "http://127.0.0.1:42391/\nexternal",
                    "http://user:pass@127.0.0.1:42391/", None):
            with self.subTest(url=url):
                self.assertFalse(desktop_host.allowed_navigation(url, origin))
        self.assertFalse(desktop_host.allowed_navigation("https://example.com/", "https://example.com/"))

    def test_external_links_cannot_invoke_local_program_schemes(self):
        self.assertTrue(desktop_host.external_https("https://login.microsoftonline.com/authorize?test=1"))
        for url in ("file:///tmp/game.sh", "steam://run/test", "javascript:alert(1)",
                    "http://example.com/", "https://user:password@example.com/",
                    "https://127.0.0.1:443/", "https://[::1]/", "https://localhost/",
                    "https://example.com:wrong/", "https://example.com/\n--shell", None):
            self.assertFalse(desktop_host.external_https(url))

    def test_command_stream_ignores_unknown_operations_and_closes_on_eof(self):
        stream = io.StringIO('\n'.join(['{"command":"execute"}', '["hide"]', 'not-json',
                                        '{"command":true}', '{"command":"hide"}',
                                        '{"command":"focus"}', '']))
        self.assertEqual(list(desktop_host.commands(stream)), ["hide", "focus", "close"])
        self.assertEqual(list(desktop_host.commands(io.StringIO("x" * (desktop_host.MAX_MESSAGE + 1)))), ["close"])

    def test_invalid_host_configuration_fails_without_printing_private_url(self):
        output, diagnostics = io.StringIO(), io.StringIO()
        value = {"url": "https://example.com/#DO_NOT_LOG_TOKEN", "profile": "/tmp"}
        with patch.object(desktop_host.sys, "stdin", io.StringIO(json.dumps(value) + "\n")), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(diagnostics):
            self.assertEqual(desktop_host.main(), 1)
        self.assertFalse(json.loads(output.getvalue())["ready"])
        self.assertNotIn("DO_NOT_LOG_TOKEN", output.getvalue() + diagnostics.getvalue())
        self.assertNotIn("example.com", output.getvalue() + diagnostics.getvalue())

    def test_native_failure_flushes_sanitized_frames_before_failure_reply(self):
        events = []

        class RecordingStream(io.StringIO):
            def __init__(self, label):
                super().__init__()
                self.label = label

            def flush(self):
                events.append((self.label, self.getvalue()))

        output, diagnostics = RecordingStream("reply"), RecordingStream("diagnostics")
        native = types.ModuleType("launcher.macos_window")

        def failing_native(config):
            raise TypeError("Native failure for " + config["url"])

        native.run = failing_native
        with tempfile.TemporaryDirectory() as directory:
            value = {"url": "http://127.0.0.1:42391/#DO_NOT_LOG_TOKEN", "profile": directory}
            with patch.object(desktop_host.sys, "platform", "darwin"), \
                    patch.object(desktop_host.sys, "stdin", io.StringIO(json.dumps(value) + "\n")), \
                    patch.dict(sys.modules, {"launcher.macos_window": native}), \
                    contextlib.redirect_stdout(output), contextlib.redirect_stderr(diagnostics):
                self.assertEqual(desktop_host.main(), 1)
        self.assertEqual(events[0][0], "diagnostics")
        self.assertEqual(events[-1][0], "reply")
        report = json.loads(diagnostics.getvalue())
        self.assertEqual(report["type"], "TypeError")
        self.assertEqual(report["frames"][-1]["function"], "failing_native")
        self.assertNotIn("DO_NOT_LOG_TOKEN", output.getvalue() + diagnostics.getvalue())
        self.assertNotIn("127.0.0.1", output.getvalue() + diagnostics.getvalue())

    def test_flatpak_auth_uses_portal_and_never_falls_back_to_host_commands(self):
        gio = types.SimpleNamespace(AppInfo=types.SimpleNamespace(launch_default_for_uri=Mock(return_value=True)))
        modules = {"gi": types.ModuleType("gi"), "gi.repository": types.ModuleType("gi.repository")}
        modules["gi.repository"].Gio = gio
        with patch.object(platforms, "flatpak", return_value=True), patch.dict(sys.modules, modules), \
                patch.object(system_browser.webbrowser, "open") as browser:
            self.assertTrue(system_browser.open("https://login.microsoftonline.com/authorize"))
            gio.AppInfo.launch_default_for_uri.assert_called_once_with("https://login.microsoftonline.com/authorize", None)
            gio.AppInfo.launch_default_for_uri.side_effect = OSError("portal unavailable")
            self.assertFalse(system_browser.open("https://login.microsoftonline.com/authorize"))
            self.assertFalse(system_browser.open("file:///tmp/script"))
            browser.assert_not_called()


@unittest.skipIf(os.name == "nt", "Actual Unix pipe/child lifecycle; Windows has its existing native suites")
class OwnedUnixPipeTests(unittest.TestCase):
    def setUp(self):
        self.directory = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.directory).resolve()
        self.receipt = self.root / "received.jsonl"
        self.host = window.DesktopWindow(self.root / "data", namespace="window-1")
        self.real_popen = subprocess.Popen
        self.children = []
        self.requested_commands = []
        self.script = self.root / "owned_host.py"
        self.script.write_text("""
import json, sys
from launcher.desktop_host import commands
config = json.loads(sys.stdin.readline())
with open(sys.argv[1], 'a', encoding='utf-8') as record:
    record.write(json.dumps({'config': config}) + '\\n'); record.flush()
    print('{"ready":true}', flush=True)
    for command in commands():
        record.write(json.dumps({'command': command}) + '\\n'); record.flush()
        if command == 'close':
            break
""", encoding="utf-8")
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.host.close(timeout=0.5)
        for child in self.children:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=3)
            for stream in (child.stdin, child.stdout, child.stderr):
                if stream is not None:
                    stream.close()

    def spawn(self, command, **kwargs):
        self.requested_commands.append(command)
        # Keep real process pipes, EOF, exit status and waiting. Replace only GTK
        # with a tiny interpreter of the same private desktop-host protocol.
        environment = dict(os.environ)
        environment["PYTHONPATH"] = str(window.PROJECT)
        child = self.real_popen([sys.executable, "-u", str(self.script), str(self.receipt)],
                                env=environment, **kwargs)
        self.children.append(child)
        return child

    def show(self, *, frozen=False):
        with patch.object(window.subprocess, "Popen", side_effect=self.spawn), \
                patch.object(window.sys, "platform", "linux"), \
                patch.object(window.sys, "frozen", frozen, create=True), \
                patch.object(window.webbrowser, "open", side_effect=AssertionError("No external UI browser")):
            self.host.show("http://127.0.0.1:42391/#TEST_ONLY_PRIVATE_FRAGMENT")

    def records(self):
        return [json.loads(line) for line in self.receipt.read_text().splitlines()]

    def test_owned_child_receives_private_url_only_through_pipe_and_reuses_window(self):
        self.show()
        process = self.host.host_process
        self.assertNotIn("TEST_ONLY_PRIVATE_FRAGMENT", " ".join(self.requested_commands[0]))
        self.assertIn("launcher.desktop_host", self.requested_commands[0])
        self.assertFalse(self.host.adjust("wrong-window"))
        self.assertFalse(self.host.native.register_host(process.pid + 1, self.host.marker))
        with self.assertRaises(ValueError):
            self.host.control("close", "wrong-window")
        self.assertTrue(self.host.adjust(self.host.marker))
        self.host.game_started()
        self.assertFalse(self.host.closed())
        self.host.game_ended()
        self.assertIs(self.host.host_process, process)
        self.assertEqual(len(self.requested_commands), 1)
        self.assertTrue(self.host.close(timeout=2))
        self.assertEqual(process.returncode, 0)
        self.assertTrue(process.stdin.closed)
        self.assertTrue(process.stdout.closed)
        rows = self.records()
        self.assertIn("TEST_ONLY_PRIVATE_FRAGMENT", rows[0]["config"]["url"])
        self.assertEqual([row["command"] for row in rows[1:]], ["hide", "focus", "close"])

    def test_game_end_restores_owned_window_before_frontend_marker_handshake(self):
        self.show()
        self.host.game_started()
        self.assertTrue(self.host.awaiting_registration)
        self.host.game_ended()
        self.host.close(timeout=2)
        commands = [row["command"] for row in self.records()[1:]]
        self.assertIn("focus", commands, "An already hidden owned Unix window must return even before page registration")
        self.assertLess(commands.index("hide"), commands.index("focus"))

    def test_exited_owned_child_has_no_browser_handoff_grace(self):
        self.show()
        self.host.native.close()
        self.host.host_process.wait(timeout=3)
        self.assertTrue(self.host.closed(), "An exited GTK/Cocoa owner cannot hand off to another process")

    def test_parent_pipe_eof_closes_child_and_does_not_touch_other_processes(self):
        unrelated = self.real_popen([sys.executable, "-c", "import sys;sys.stdin.buffer.read(1)"], stdin=subprocess.PIPE)
        self.children.append(unrelated)
        self.show(frozen=True)
        self.assertEqual(self.requested_commands[0], [sys.executable, "--desktop-host"])
        owned = self.host.host_process
        owned.stdin.close()
        owned.wait(timeout=3)
        self.assertIsNone(unrelated.poll())
        self.assertEqual(owned.returncode, 0)
        self.assertEqual(self.records()[-1], {"command": "close"})
        unrelated.communicate(b"x", timeout=3)

    def test_failed_ready_response_has_generic_error_and_reaps_child(self):
        self.script.write_text("import sys\nsys.stdin.readline()\nprint('{\"ready\":false,\"error\":\"TEST_ONLY_PRIVATE_FRAGMENT\"}', flush=True)\n", encoding="utf-8")
        with self.assertRaises(RuntimeError) as failure:
            self.show()
        self.assertNotIn("TEST_ONLY_PRIVATE_FRAGMENT", str(failure.exception))
        self.assertIsNotNone(self.children[0].poll())
        self.assertIsNone(self.host.host_process)
        self.assertIsNone(self.host.native)


if __name__ == "__main__":
    unittest.main()
