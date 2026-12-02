"""Native ownership, browser handoff, and the actual authenticated desktop API."""

import http.cookiejar
import io
import json
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener

from PIL import Image

import main
from launcher import file_exports, skins, window


def owned_frame():
    frame = window.NativeFrame.__new__(window.NativeFrame)
    frame.user = Mock()
    frame.hwnd, frame.pid = 17, 320
    frame.frame_property = "BlockHarbor.frame." + "a" * 24
    frame.registration_marker = "a" * 24
    frame.owned_host = True
    frame._identity = Mock(return_value=("Chrome_WidgetWin_1", "BlockHarbor", 320))
    frame.user.GetPropW.return_value = 1
    frame.user.IsZoomed.return_value = False
    frame.user.IsIconic.return_value = False
    frame.user.GetWindowLongPtrW.return_value = 0
    frame.user.SetWindowPos.return_value = 1
    frame.user.PostMessageW.return_value = 1
    frame.user.SendMessageTimeoutW.return_value = 1
    frame.set_icons = Mock(return_value=True)
    frame.set_identity = Mock(return_value=True)
    frame.constrain = Mock()
    return frame


class NativeWindowControlTests(unittest.TestCase):
    def setUp(self):
        self.frame = owned_frame()

    def test_controls_target_only_the_owned_hwnd_and_preserve_windows_semantics(self):
        self.frame.control("minimize")
        self.frame.control("maximize")
        self.frame.user.IsZoomed.return_value = True
        self.frame.control("maximize")
        commands = [item.args for item in self.frame.user.SendMessageTimeoutW.call_args_list]
        self.assertEqual([item[2] for item in commands],
                         [window.SC_MINIMIZE, window.SC_MAXIMIZE, window.SC_RESTORE])
        self.assertTrue(all(item[:2] == (17, window.WM_SYSCOMMAND)
                            and item[3:6] == (0, 3, 1000) for item in commands))
        self.frame.user.ShowWindow.assert_not_called()
        self.frame.control("move")
        self.frame.user.ReleaseCapture.assert_called_once()
        self.frame.control("close")
        self.assertEqual(self.frame.user.PostMessageW.call_args_list,
                         [call(17, 0x00A1, 2, 0), call(17, 0x0010, 0, 0)])

    def test_unknown_commands_and_lost_ownership_never_control_another_window(self):
        for identity, prop in (
                (("Chrome_WidgetWin_1", "BlockHarbor", 999), 1),
                (("Notepad", "BlockHarbor", 320), 1),
                (("Chrome_WidgetWin_1", "BlockHarbor", 320), 0)):
            with self.subTest(identity=identity, property=prop):
                self.frame._identity.return_value = identity
                self.frame.user.GetPropW.return_value = prop
                for command in ("minimize", "maximize", "move", "close"):
                    with self.assertRaises(ValueError):
                        self.frame.control(command)
        self.frame.user.ShowWindow.assert_not_called()
        self.frame.user.SendMessageTimeoutW.assert_not_called()
        self.frame.user.PostMessageW.assert_not_called()
        self.frame.user.ReleaseCapture.assert_not_called()
        self.frame = owned_frame()
        with self.assertRaisesRegex(ValueError, "Неизвестное"):
            self.frame.control("kill-all-browsers")
        self.frame.user.PostMessageW.assert_not_called()

    def test_failed_move_or_close_message_is_reported_instead_of_false_success(self):
        self.frame.user.PostMessageW.return_value = 0
        for command in ("move", "close"):
            with self.subTest(command=command), self.assertRaises(OSError):
                self.frame.control(command)

    def test_only_owned_helper_reports_custom_caption_without_modifying_browser_styles(self):
        for kind in (window.NATIVE_HOST_CLASS, "Chrome_WidgetWin_1", "MozillaWindowClass", "Notepad"):
            with self.subTest(kind=kind):
                self.frame._identity.return_value = (kind, "BlockHarbor", 320)
                self.assertEqual(self.frame.app_chrome(), kind == window.NATIVE_HOST_CLASS)
        self.frame._identity.return_value = (window.NATIVE_HOST_CLASS, "BlockHarbor", 320)
        self.frame.user.GetPropW.return_value = 0
        self.assertFalse(self.frame.app_chrome())
        self.frame.user.SetWindowLongPtrW.assert_not_called()
        self.frame.user.SetWindowPos.assert_not_called()


class BrowserHandoffTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.host = window.DesktopWindow(root)
        self.frame = owned_frame()
        self.frame.hwnd = None
        self.frame.register_host = Mock(return_value=False)
        self.host.native, self.host.marker = self.frame, "a" * 24
        self.host.opened_at = 100
        self.host.host_process = SimpleNamespace(pid=99, poll=lambda: 0)
        self.host.awaiting_registration = True
        self.app = SimpleNamespace(window=self.host, lifecycle_lock=threading.RLock(), page_close=None, page="")

    def test_successful_process_handoff_keeps_server_alive_for_bounded_page_registration(self):
        self.assertEqual(window.HOST_REGISTRATION_GRACE, 30)
        for now in (102.1, 110, 129.99, 130):
            with self.subTest(seconds=now - 100), patch.object(window.time, "monotonic", return_value=now):
                self.assertFalse(main.App.window_closed(self.app))
        with patch.object(window.time, "monotonic", return_value=130.01):
            self.assertTrue(main.App.window_closed(self.app))
        self.frame.register_host.assert_not_called()  # An exited forwarding PID is not an HWND owner.

    def test_late_authenticated_marker_registration_outlives_the_forwarding_process(self):
        self.frame.register = Mock(side_effect=lambda _: setattr(self.frame, "hwnd", 17) or True)
        with patch.object(window.time, "monotonic", return_value=125):
            self.assertTrue(self.host.adjust(self.host.marker))
        self.assertFalse(self.host.custom_chrome)  # A browser handoff retains its own frame.
        with patch.object(window.time, "monotonic", return_value=1000):
            self.assertFalse(main.App.window_closed(self.app))
        self.frame.user.GetPropW.return_value = 0  # WM_CLOSE removed the owned window property.
        self.assertTrue(main.App.window_closed(self.app))

    def test_failed_host_exits_immediately_and_foreign_markers_never_reach_native_controls(self):
        self.host.host_process.poll = lambda: 7
        with patch.object(window.time, "monotonic", return_value=100.1):
            self.assertTrue(main.App.window_closed(self.app))
        self.frame.control = Mock()
        for marker in (None, "", "b" * 24, 17):
            with self.subTest(marker=marker), self.assertRaisesRegex(ValueError, "другому окну"):
                self.host.control("close", marker)
        self.frame.control.assert_not_called()
        self.frame.register_host.assert_not_called()


class DesktopNativeApiTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.folder = self.root / "native-downloads"
        self.folder.mkdir()
        self.app = main.App(self.root / "data")
        self.pid = self.app.store.create("Сборка API", "1.20.1", "vanilla")
        self.frame = owned_frame()
        self.app.window.native, self.app.window.marker = self.frame, "a" * 24
        self.app.window.awaiting_registration = True
        self.server = main.Server(("127.0.0.1", 0), main.Handler)
        self.server.app = self.app
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.opener = build_opener(ProxyHandler({}), HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.enterContext(patch.object(file_exports, "downloads_directory", return_value=self.folder))
        self.browser = self.enterContext(patch.object(window.webbrowser, "open", side_effect=AssertionError("no browser export")))

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.app.window.native = None
        self.app.close()

    def request(self, path, data=None, *, auth=True, origin=None, raw=False):
        headers = {"Authorization": "Bearer " + self.app.token} if auth else {}
        if origin is not None:
            headers["Origin"] = origin
        payload = json.dumps(data, ensure_ascii=False).encode() if data is not None else None
        if payload is not None:
            headers["Content-Type"] = "application/json"
        with self.opener.open(Request(self.base + path, data=payload, headers=headers), timeout=5) as response:
            result = response.read()
            return (result if raw else json.loads(result)), response.headers

    def test_state_observes_genuine_page_and_fit_handshakes_without_triggering_them(self):
        self.frame._identity.return_value = (window.NATIVE_HOST_CLASS, "BlockHarbor", 320)
        with self.assertRaises(HTTPError) as failure:
            self.request("/api/state", auth=False)
        self.assertEqual(failure.exception.code, 403)
        original = self.app.window.registration_state

        def observe():
            self.assertFalse(self.app.lifecycle_lock._is_owned())
            return original()

        # Own-PID discovery already recorded an HWND. Read-only observation must
        # still wait for the page's load event and its own authenticated fit.
        with patch.object(self.app.window, "registration_state", side_effect=observe), \
                patch.object(self.app.window, "_discover", side_effect=AssertionError("state must not discover a window")), \
                patch.object(self.app.window, "adjust", side_effect=AssertionError("state must not register a window")):
            state, _ = self.request("/api/state")
            self.assertEqual(state["windowState"], {"pageOpened": False, "attached": False, "customChrome": False, "shellKind": None})
            page = "c" * 24
            self.request("/api/window", {"token": self.app.token, "event": "opened", "page": page})
            state, _ = self.request("/api/state")
            self.assertEqual(state["windowState"], {"pageOpened": True, "attached": False, "customChrome": False, "shellKind": None})
            self.frame.set_icons.assert_not_called()
            self.frame.constrain.assert_not_called()
            self.frame.user.EnumWindows.assert_not_called()

        self.request("/api/action", {"action": "fitWindow", "marker": self.app.window.marker})
        state, _ = self.request("/api/state")
        self.assertEqual(state["windowState"], {"pageOpened": True, "attached": True, "customChrome": True, "shellKind": "native"})
        self.assertTrue(all(type(state["windowState"][key]) is bool for key in ("pageOpened", "attached", "customChrome")))
        self.request("/api/window", {"token": self.app.token, "event": "closed", "page": page})
        state, _ = self.request("/api/state")
        self.assertFalse(state["windowState"]["pageOpened"])

    def test_state_distinguishes_classic_browser_and_stopped_host(self):
        self.app.page_event("opened", "d" * 24)
        self.request("/api/action", {"action": "fitWindow", "marker": self.app.window.marker})
        state, _ = self.request("/api/state")
        self.assertEqual(state["windowState"], {"pageOpened": True, "attached": True, "customChrome": False, "shellKind": "classic"})
        self.app.window.stopped = True
        state, _ = self.request("/api/state")
        self.assertEqual(state["windowState"], {"pageOpened": True, "attached": False, "customChrome": False, "shellKind": None})

    def test_window_route_requires_token_origin_and_issued_marker(self):
        data = {"action": "windowControl", "command": "minimize", "marker": self.app.window.marker, "hwnd": 999}
        for auth, origin in ((False, None), (True, "https://foreign.example")):
            with self.subTest(auth=auth, origin=origin), self.assertRaises(HTTPError) as failure:
                self.request("/api/action", data, auth=auth, origin=origin)
            self.assertEqual(failure.exception.code, 403)
        with self.assertRaises(HTTPError) as failure:
            self.request("/api/action", {**data, "marker": "b" * 24})
        self.assertEqual(failure.exception.code, 400)
        self.frame.user.ShowWindow.assert_not_called()
        self.frame.user.SendMessageTimeoutW.assert_not_called()
        self.app.job["busy"] = True  # Caption controls remain usable during preparation.
        result, _ = self.request("/api/action", data)
        self.assertTrue(result["ok"])
        self.assertEqual(self.frame.user.SendMessageTimeoutW.call_count, 1)
        self.assertEqual(self.frame.user.SendMessageTimeoutW.call_args.args[:6],
                         (17, window.WM_SYSCOMMAND, window.SC_MINIMIZE, 0, 3, 1000))

    def test_fit_window_reports_custom_caption_only_after_native_setup_and_errors_surface(self):
        self.frame._identity.return_value = (window.NATIVE_HOST_CLASS, "BlockHarbor", 320)
        result, _ = self.request("/api/action", {"action": "fitWindow", "marker": self.app.window.marker})
        self.assertEqual(result, {"attached": True, "customChrome": True})
        self.frame.user.SetWindowLongPtrW.assert_not_called()
        self.frame.user.PostMessageW.return_value = 0
        with self.assertRaises(HTTPError) as failure:
            self.request("/api/action", {"action": "windowControl", "command": "close", "marker": self.app.window.marker})
        self.assertEqual(failure.exception.code, 400)
        self.assertFalse(self.app.closing.is_set())

    def test_fit_window_keeps_browser_fallback_caption_and_hides_the_html_caption(self):
        result, _ = self.request("/api/action", {"action": "fitWindow", "marker": self.app.window.marker})
        self.assertEqual(result, {"attached": True, "customChrome": False})
        self.frame.user.SetWindowLongPtrW.assert_not_called()

    def test_downloads_control_is_authenticated_and_uses_native_folder_action(self):
        data = {"action": "windowControl", "command": "downloads", "marker": self.app.window.marker}
        with patch.object(file_exports, "open_downloads") as open_folder:
            with self.assertRaises(HTTPError) as failure:
                self.request("/api/action", data, auth=False)
            self.assertEqual(failure.exception.code, 403)
            open_folder.assert_not_called()
            result, _ = self.request("/api/action", data)
        self.assertTrue(result["ok"])
        open_folder.assert_called_once()
        self.frame.user.PostMessageW.assert_not_called()

    def test_native_build_zip_is_saved_outside_operation_locks_without_download_ticket(self):
        addon = self.app.store.folder(self.pid) / "mods/example.jar"
        addon.write_bytes(b"original addon bytes")
        original = file_exports.save_stream_to_downloads

        def save(name, stream):
            self.assertFalse(self.app.lock._is_owned())
            self.assertEqual(self.app.coordinator.depth, 0)
            return original(name, stream)

        with patch.object(file_exports, "save_stream_to_downloads", side_effect=save), \
                patch.object(self.app.downloads, "issue", side_effect=AssertionError("no download ticket")) as issue:
            result, headers = self.request("/api/build-export", {"id": self.pid, "saveToDownloads": True})
        self.assertTrue(result["saved"])
        self.assertNotIn("download", result)
        self.assertNotIn("Set-Cookie", headers)
        path = Path(result["path"])
        self.assertEqual(path.parent, self.folder)
        with zipfile.ZipFile(path) as archive:
            self.assertEqual(archive.read("mods/example.jar"), b"original addon bytes")
            self.assertEqual(json.loads(archive.read("blockharbor.json"))["minecraft"], "1.20.1")
        self.assertEqual(addon.read_bytes(), b"original addon bytes")
        issue.assert_not_called()
        self.browser.assert_not_called()

    def test_native_mrpack_is_valid_and_legacy_ticket_flow_remains_available(self):
        result, _ = self.request("/api/mrpack-export", {"id": self.pid, "saveToDownloads": True})
        with zipfile.ZipFile(result["path"]) as archive:
            self.assertEqual(json.loads(archive.read("modrinth.index.json"))["dependencies"]["minecraft"], "1.20.1")
        ticket, headers = self.request("/api/build-export", {"id": self.pid})
        self.assertIn("download", ticket)
        self.assertIn("Set-Cookie", headers)
        payload, _ = self.request(ticket["download"], auth=False, raw=True)
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            self.assertIn("blockharbor.json", archive.namelist())

    def test_failed_native_zip_save_closes_temporary_archive_and_returns_an_error(self):
        opened = []

        def fail(name, stream):
            self.assertFalse(self.app.lock._is_owned())
            self.assertEqual(self.app.coordinator.depth, 0)
            opened.append(stream)
            raise OSError("Downloads unavailable")

        with patch.object(file_exports, "save_stream_to_downloads", side_effect=fail), \
                patch.object(self.app.downloads, "issue") as issue, self.assertRaises(HTTPError) as failure:
            self.request("/api/build-export", {"id": self.pid, "saveToDownloads": True})
        self.assertEqual(failure.exception.code, 400)
        self.assertTrue(opened[0].closed)
        self.assertEqual(list(self.folder.iterdir()), [])
        issue.assert_not_called()

    def test_skin_and_diagnostic_exports_use_trusted_content_and_fixed_safe_names(self):
        image = self.root / "selected.png"
        Image.new("RGBA", (64, 64), (30, 70, 90, 255)).save(image)
        original = image.read_bytes()
        self.app.store.set("nickname", "HarborTest")
        with patch.object(self.app, "skin_path", return_value=image):
            saved, _ = self.request("/api/action", {"action": "saveSkin", "path": "untrusted", "name": "../escape.png"})
        self.assertEqual(saved["name"], "HarborTest.png")
        self.assertEqual(Path(saved["path"]).read_bytes(), skins.normalized_skin(image))
        self.assertEqual(image.read_bytes(), original)
        report = "Minecraft\nПроверка сохранения"
        saved, _ = self.request("/api/action", {"action": "saveDiagnostics", "text": report, "name": "../escape.txt"})
        self.assertEqual(saved["name"], "BlockHarbor-diagnostics.txt")
        self.assertEqual(Path(saved["path"]).read_bytes(), report.encode("utf-8-sig"))

    def test_diagnostics_reject_nontext_oversized_utf8_and_unauthenticated_saves(self):
        with patch.object(file_exports, "save_to_downloads") as save:
            for text in (None, {}, "я" * 600000):
                with self.subTest(kind=type(text).__name__), self.assertRaises(HTTPError) as failure:
                    self.request("/api/action", {"action": "saveDiagnostics", "text": text})
                self.assertEqual(failure.exception.code, 400)
            with self.assertRaises(HTTPError) as failure:
                self.request("/api/action", {"action": "saveDiagnostics", "text": "report"}, auth=False)
            self.assertEqual(failure.exception.code, 403)
        save.assert_not_called()


if __name__ == "__main__":
    unittest.main()
