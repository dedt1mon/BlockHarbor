import ctypes
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from launcher import window


class DesktopWindowTests(unittest.TestCase):
    def setUp(self):
        # Browser-specific cases must not depend on a helper built on the runner.
        self.helper = self.enterContext(patch.object(window, "native_host_executable", return_value=None))

    def test_initial_outer_frame_at_scale_and_negative_monitor_origin(self):
        self.assertEqual(
            window.window_bounds(
                (0, 0, 800, 600), (-2560, 0, 0, 1440), 144, opening=True
            ),
            (-2300, 90, 2040, 1260),
        )
        self.assertEqual(
            window.window_bounds((0, 0, 800, 600), (0, 0, 1366, 728), 96, opening=True),
            (3, 0, 1360, 728),
        )

    def test_user_resize_snap_and_maximize_are_not_limited_to_initial_size(self):
        work = (0, 0, 1920, 1040)
        for rect in ((50, 40, 1000, 600), (50, 40, 1500, 600), (0, 0, 960, 1040), work):
            with self.subTest(rect=rect):
                self.assertIsNone(window.window_bounds(rect, work, 96))
        for opening in (False, True):
            with self.subTest(opening=opening):
                self.assertIsNone(
                    window.window_bounds(work, work, 96, opening=opening, maximized=True)
                )

    def test_standalone_scopes_profile_and_registers_only_its_issued_marker(self):
        with tempfile.TemporaryDirectory() as temp:
            host = window.DesktopWindow(temp)
            self.helper.return_value = Path(temp) / "runtime" / "BlockHarborWindow.exe"
            api = Mock()
            api.hwnd = None
            api.app_chrome.return_value = False
            api.register.side_effect = lambda marker: setattr(api, "hwnd", 20) or True
            with (
                patch.object(window.sys, "platform", "win32"),
                patch.object(
                    window, "browser_executables", return_value=[Path(temp) / "chrome.exe"]
                ),
                patch.object(window, "NativeFrame", return_value=api),
                patch.object(window.subprocess, "Popen") as spawn,
            ):
                host.show("http://127.0.0.1:7501/#test-token")
                args = spawn.call_args.args[0]
                self.assertIn(
                    "--user-data-dir=" + str(window.host_profile(host.profile, Path(temp) / "chrome.exe")),
                    args,
                )
                self.assertIn(
                    "--app=http://127.0.0.1:7501/?window="
                    + host.marker
                    + "#test-token",
                    args,
                )
                self.assertIn("--window-size=1360,840", args)
                self.assertNotIn("--disable-pinch", args)
                self.helper.assert_not_called()
                self.assertFalse(host._native_helper)
                self.assertEqual(host.registration_state(), {"attached": False, "customChrome": False, "shellKind": None})
                self.assertFalse(host.adjust("another-marker"))
                api.register.assert_not_called()
                self.assertTrue(host.adjust(host.marker))
                self.assertFalse(host.custom_chrome)
                self.assertEqual(host.registration_state(), {"attached": True, "customChrome": False, "shellKind": "classic"})
                api.constrain.assert_called_with(opening=True)
                self.assertTrue(host.adjust(host.marker))
                api.constrain.assert_called_with(opening=False)
                api.focus.return_value = True
                host.show("http://127.0.0.1:7501/#test-token")
                self.assertEqual(spawn.call_count, 1)

    def test_helper_without_a_browser_keeps_separate_profile_and_owned_lifetime(self):
        with tempfile.TemporaryDirectory() as temp:
            host = window.DesktopWindow(temp, namespace="instance-one")
            helper = Path(temp) / "runtime" / "BlockHarborWindow.exe"
            browser = Path(temp) / "chrome.exe"
            self.helper.return_value = helper
            native, process, release = Mock(), Mock(), Mock()
            native.hwnd = None
            native.register.side_effect = lambda _: setattr(native, "hwnd", 20) or True
            native.app_chrome.return_value = True
            with (
                patch.object(window.sys, "platform", "win32"),
                patch.object(window, "browser_executables", return_value=[]),
                patch.object(window, "NativeFrame", return_value=native),
                patch.object(window.subprocess, "Popen", return_value=process) as spawn,
                patch.object(window.lifecycle, "own_process", return_value=release) as own,
                patch.object(window.webbrowser, "open") as default_browser,
            ):
                host.show("http://127.0.0.1:7501/#test-token")
                profile = host.profile.with_name("webview2-" + host.profile.name)
                spawn.assert_called_once()
                self.assertEqual(spawn.call_args.args[0], [
                    str(helper), "--url",
                    "http://127.0.0.1:7501/?window=" + host.marker + "#test-token",
                    "--profile", str(profile), "--icon", str(window.PROJECT / "ui" / "icon.ico"),
                ])
                self.assertTrue(profile.is_dir())
                self.assertNotEqual(profile, window.host_profile(host.profile, browser))
                other = window.DesktopWindow(temp, namespace="instance-two")
                self.assertNotEqual(profile, window.host_profile(other.profile, helper))
                self.assertFalse(spawn.call_args.kwargs.get("shell", False))
                own.assert_called_once_with(process)
                self.assertIs(host.host_process, process)
                self.assertTrue(host._native_helper)
                self.helper.assert_called_once()
                self.assertTrue(host.awaiting_registration)
                self.assertFalse(host.custom_chrome)
                self.assertFalse(host.adjust("unrelated-marker"))
                native.register.assert_not_called()
                self.assertTrue(host.adjust(host.marker))
                self.assertTrue(host.custom_chrome)
                self.assertEqual(host.registration_state(), {"attached": True, "customChrome": True, "shellKind": "native"})
                self.assertFalse(host.awaiting_registration)
                native.constrain.assert_called_once_with(opening=True)
                host.close()
                native.close.assert_called_once()
                process.wait.assert_called_once_with(timeout=1)
                release.assert_called_once()
                process.kill.assert_not_called()
                default_browser.assert_not_called()

    def test_browser_launch_failure_uses_the_separate_owned_native_fallback(self):
        with tempfile.TemporaryDirectory() as temp:
            host = window.DesktopWindow(temp)
            host.custom_chrome = True  # Do not retain a former helper's UI state.
            helper = Path(temp) / "BlockHarborWindow.exe"
            browser = Path(temp) / "chrome.exe"
            self.helper.return_value = helper
            native = Mock()
            native.hwnd = None
            native.register.side_effect = lambda _: setattr(native, "hwnd", 20) or True
            native.app_chrome.return_value = True
            with (
                patch.object(window.sys, "platform", "win32"),
                patch.object(window, "browser_executables", return_value=[browser]),
                patch.object(window, "NativeFrame", return_value=native),
                patch.object(window.subprocess, "Popen", side_effect=[OSError("cannot start browser"), Mock()]) as spawn,
                patch.object(window.lifecycle, "own_process", return_value=lambda: None) as own,
                patch.object(window.webbrowser, "open") as default_browser,
            ):
                host.show("http://127.0.0.1:7501/#test-token")
                self.assertEqual([item.args[0][0] for item in spawn.call_args_list], [str(browser), str(helper)])
                self.assertEqual(spawn.call_args.args[0], [str(helper), "--url",
                    "http://127.0.0.1:7501/?window=" + host.marker + "#test-token",
                    "--profile", str(window.host_profile(host.profile, helper)),
                    "--icon", str(window.PROJECT / "ui" / "icon.ico")])
                own.assert_called_once_with(host.host_process)
                self.assertTrue(host._native_helper)
                self.assertEqual(host.registration_state()["shellKind"], None)
                self.assertTrue(host.adjust(host.marker))
                self.assertTrue(host.custom_chrome)
                self.assertEqual(host.registration_state()["shellKind"], "native")
                default_browser.assert_not_called()

    def test_browser_discovery_prefers_non_edge_and_keeps_edge_optional(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            paths = [root / relative for relative in window.BROWSER_PATHS]
            for item in paths:
                item.parent.mkdir(parents=True, exist_ok=True)
                item.touch()
            with patch.dict(window.os.environ, {
                "ProgramW6432": temp, "ProgramFiles": temp,
                "ProgramFiles(x86)": temp, "LOCALAPPDATA": temp,
            }, clear=True):
                self.assertEqual(list(window.browser_executables()), paths)
                self.assertEqual(window.browser_executable(), paths[0])
                paths[-1].unlink()
                self.assertEqual(list(window.browser_executables()), paths[:-1])
                for item in paths[:-1]:
                    item.unlink()
                self.assertEqual(list(window.browser_executables()), [])
                self.assertIsNone(window.browser_executable())

    def test_browser_fallback_uses_separate_profile_and_no_default_tab(self):
        with tempfile.TemporaryDirectory() as temp:
            host = window.DesktopWindow(temp)
            chrome = Path(temp) / "chrome.exe"
            brave = Path(temp) / "brave.exe"
            native = Mock()
            with (
                patch.object(window.sys, "platform", "win32"),
                patch.object(window, "browser_executables", return_value=[chrome, brave]),
                patch.object(window, "NativeFrame", return_value=native),
                patch.object(window.subprocess, "Popen", side_effect=[OSError("failed browser"), Mock()]) as spawn,
                patch.object(window.lifecycle, "own_process", return_value=lambda: None),
                patch.object(window.webbrowser, "open") as fallback,
            ):
                host.show("http://127.0.0.1:80/#token")
                self.assertEqual(spawn.call_count, 2)
                first, second = (call.args[0] for call in spawn.call_args_list)
                self.assertEqual(first[0], str(chrome))
                self.assertEqual(second[0], str(brave))
                self.assertNotEqual(window.host_profile(host.profile, chrome), window.host_profile(host.profile, brave))
                self.assertIn("--user-data-dir=" + str(window.host_profile(host.profile, brave)), second)
                self.assertIs(host.native, native)
                self.helper.assert_not_called()
                fallback.assert_not_called()

    def test_all_failed_hosts_leave_no_registration_and_never_open_a_default_tab(self):
        with tempfile.TemporaryDirectory() as temp:
            host = window.DesktopWindow(temp)
            browsers = [Path(temp) / "chrome.exe", Path(temp) / "brave.exe"]
            helper = Path(temp) / "runtime" / "BlockHarborWindow.exe"
            self.helper.return_value = helper
            with (
                patch.object(window.sys, "platform", "win32"),
                patch.object(window, "browser_executables", return_value=browsers),
                patch.object(window, "NativeFrame"),
                patch.object(window.subprocess, "Popen", side_effect=OSError("cannot start host")) as spawn,
                patch.object(window.lifecycle, "own_process") as own,
                patch.object(window.webbrowser, "open") as default_browser,
            ):
                with self.assertRaisesRegex(RuntimeError, "окно BlockHarbor"):
                    host.show("http://127.0.0.1:7501/#test-token")
                self.assertEqual([call.args[0][0] for call in spawn.call_args_list],
                                 [str(path) for path in [*browsers, helper]])
                self.helper.assert_called_once()
                own.assert_not_called()
                default_browser.assert_not_called()
                self.assertIsNone(host.native)
                self.assertIsNone(host.host_process)
                self.assertEqual(host.marker, "")
                self.assertFalse(host.awaiting_registration)
                self.assertEqual(host.registration_state(), {"attached": False, "customChrome": False, "shellKind": None})

    def test_started_classic_host_failure_never_silently_switches_shells(self):
        with tempfile.TemporaryDirectory() as temp:
            host = window.DesktopWindow(temp)
            self.helper.return_value = Path(temp) / "runtime" / "BlockHarborWindow.exe"
            frame, process, release = Mock(), Mock(), Mock()
            frame.hwnd = None
            process.poll.return_value = None
            with (
                patch.object(window.sys, "platform", "win32"),
                patch.object(window, "browser_executables", return_value=[Path(temp) / "chrome.exe"]),
                patch.object(window, "NativeFrame", return_value=frame),
                patch.object(window.subprocess, "Popen", return_value=process) as spawn,
                patch.object(window.lifecycle, "own_process", return_value=release),
            ):
                host.show("http://127.0.0.1:7501/#test-token")
                process.poll.return_value = 3
                self.assertTrue(host.closed())
                self.assertTrue(host.closed())
                spawn.assert_called_once()
                self.helper.assert_not_called()
                host.close()
                release.assert_called_once()

    def test_firefox_dedicated_window_without_edge(self):
        with tempfile.TemporaryDirectory() as temp:
            host = window.DesktopWindow(temp)
            firefox = Path(temp) / "firefox.exe"
            with (
                patch.object(window.sys, "platform", "win32"),
                patch.object(window, "browser_executables", return_value=[firefox]),
                patch.object(window, "NativeFrame"),
                patch.object(window.subprocess, "Popen") as spawn,
                patch.object(window.lifecycle, "own_process", return_value=lambda: None),
            ):
                host.show("http://127.0.0.1:81/#token")
                args = spawn.call_args.args[0]
                self.assertIn("-no-remote", args)
                self.assertIn("-new-window", args)
                self.assertIn(str(host.profile.with_name("firefox-" + host.profile.name)), args)
                self.assertNotIn("--app", args)

    def test_windows_missing_app_host_does_not_open_a_default_browser_tab(self):
        with tempfile.TemporaryDirectory() as temp:
            host = window.DesktopWindow(temp)
            with (
                patch.object(window.sys, "platform", "win32"),
                patch.object(window, "browser_executables", return_value=[]),
                patch.object(window.webbrowser, "open", return_value=True) as browser,
            ):
                with self.assertRaisesRegex(RuntimeError, "окно BlockHarbor"):
                    host.show("http://127.0.0.1:90/#token")
            browser.assert_not_called()
            self.assertFalse(host.adjust(""))

    def test_failed_windows_native_host_reports_error_without_opening_browser_tabs(self):
        url = "http://127.0.0.1:9500/#session"
        for unavailable in ("api", "process"):
            with (
                self.subTest(unavailable=unavailable),
                tempfile.TemporaryDirectory() as temp,
            ):
                host = window.DesktopWindow(temp)
                with (
                    patch.object(window.sys, "platform", "win32"),
                    patch.object(
                        window,
                        "browser_executables",
                        return_value=[Path(temp) / "msedge.exe"],
                    ),
                    patch.object(
                        window,
                        "NativeFrame",
                        side_effect=AttributeError("missing entry point")
                        if unavailable == "api"
                        else None,
                    ),
                    patch.object(
                        window.subprocess,
                        "Popen",
                        side_effect=OSError("missing executable"),
                    ),
                    patch.object(
                        window.webbrowser, "open", return_value=True
                    ) as browser,
                ):
                    with self.assertRaisesRegex(RuntimeError, "окно BlockHarbor"):
                        host.show(url)
                browser.assert_not_called()
                self.assertIsNone(host.native)
                self.assertFalse(host.adjust(host.marker))


class NativeHostDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.executable = self.root / "runtime" / "BlockHarborWindow.exe"
        self.executable.parent.mkdir()
        self.executable.touch()
        self.enterContext(patch.object(window, "PROJECT", self.root))
        self.enterContext(patch.object(window.sys, "platform", "win32"))
        self.probe = self.enterContext(patch.object(window.subprocess, "run", return_value=Mock(returncode=0)))

    def test_runtime_probe_is_silent_bounded_and_uses_only_the_packaged_helper(self):
        self.assertEqual(window.native_host_executable(), self.executable)
        self.probe.assert_called_once_with(
            [str(self.executable), "--check-runtime"],
            stdin=window.subprocess.DEVNULL, stdout=window.subprocess.DEVNULL,
            stderr=window.subprocess.DEVNULL, timeout=5, check=False,
            creationflags=0x08000000,
        )
        self.assertEqual(list(self.root.iterdir()), [self.executable.parent])

    def test_missing_helper_and_non_windows_do_not_probe_or_install_runtime(self):
        with patch.object(window.sys, "platform", "linux"):
            self.assertIsNone(window.native_host_executable())
        self.executable.unlink()
        self.assertIsNone(window.native_host_executable())
        self.probe.assert_not_called()

    def test_unavailable_broken_or_hung_runtime_leaves_browser_fallback_available(self):
        for failure in (None, OSError("unavailable helper"), window.subprocess.TimeoutExpired("probe", 5)):
            with self.subTest(failure=failure):
                self.probe.return_value = Mock(returncode=1)
                self.probe.side_effect = failure
                self.assertIsNone(window.native_host_executable())


class HelperStartupRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.host = window.DesktopWindow(self.root)
        self.url = "http://127.0.0.1:7501/#session-token"
        self.helper = self.root / "BlockHarborWindow.exe"
        self.browser = self.root / "chrome.exe"
        self.frames = [Mock(), Mock()]
        self.processes = [Mock(pid=100), Mock(pid=200)]
        self.releases = [Mock(), Mock()]
        for frame, process in zip(self.frames, self.processes):
            frame.hwnd = None
            frame.register.side_effect = lambda _, frame=frame: setattr(frame, "hwnd", 20) or True
            process.poll.return_value = None
        self.frames[0].app_chrome.return_value = True
        self.frames[1].app_chrome.return_value = False
        self.enterContext(patch.object(window.sys, "platform", "win32"))
        self.probe = self.enterContext(patch.object(window, "native_host_executable", return_value=self.helper))
        self.browsers = self.enterContext(patch.object(window, "browser_executables", return_value=[]))
        self.enterContext(patch.object(window, "NativeFrame", side_effect=self.frames))
        self.spawn = self.enterContext(patch.object(window.subprocess, "Popen", side_effect=self.processes))
        self.enterContext(patch.object(window.lifecycle, "own_process", side_effect=self.releases))
        self.clock = self.enterContext(patch.object(window.time, "monotonic", return_value=100))
        self.default_browser = self.enterContext(patch.object(window.webbrowser, "open"))
        self.host.show(self.url)
        self.original_marker = self.host.marker
        # Fallback recovery re-discovers browsers once; model one becoming
        # available after the helper was chosen because discovery was empty.
        self.browsers.return_value = [self.browser]

    def test_async_initialization_failure_releases_helper_and_falls_back_exactly_once(self):
        self.processes[0].poll.return_value = 3
        self.clock.return_value = 110

        def start_replacement(*args, **kwargs):
            self.releases[0].assert_called_once()
            return self.processes[1]

        self.spawn.side_effect = start_replacement
        self.assertFalse(self.host.closed())
        self.assertEqual(self.spawn.call_count, 2)
        self.assertEqual(self.probe.call_count, 1)
        self.assertEqual(self.host.url, self.url)
        self.assertNotEqual(self.host.marker, self.original_marker)
        self.assertEqual(self.host.opened_at, 110)
        self.assertTrue(self.host.awaiting_registration)
        self.assertFalse(self.host.custom_chrome)
        command = self.spawn.call_args.args[0]
        self.assertEqual(command[0], str(self.browser))
        self.assertIn("--app=http://127.0.0.1:7501/?window=" + self.host.marker + "#session-token", command)
        self.assertIn("--user-data-dir=" + str(window.host_profile(self.host.profile, self.browser)), command)
        self.assertNotEqual(window.host_profile(self.host.profile, self.helper),
                            window.host_profile(self.host.profile, self.browser))
        self.assertFalse(self.host.adjust(self.original_marker))
        self.frames[1].register.assert_not_called()
        self.processes[0].kill.assert_not_called()  # It has already exited; release only its owned job.
        self.assertFalse(self.host.closed())
        self.processes[1].poll.return_value = 7
        self.assertTrue(self.host.closed())
        self.assertTrue(self.host.closed())
        self.assertEqual(self.spawn.call_count, 2)
        self.assertEqual(self.probe.call_count, 1)
        self.default_browser.assert_not_called()
        self.host.close()
        self.releases[0].assert_called_once()
        self.releases[1].assert_called_once()

    def test_destroyed_startup_window_waits_for_failure_code_before_replacement(self):
        self.frames[0].hwnd = 20  # Own-PID discovery can precede the HTML handshake.
        self.frames[0].alive.return_value = False
        self.assertFalse(self.host.closed())  # WM_DESTROY preceded process exit.
        self.assertEqual(self.spawn.call_count, 1)
        self.processes[0].poll.return_value = 3
        self.assertFalse(self.host.closed())
        self.assertEqual(self.spawn.call_count, 2)
        self.releases[0].assert_called_once()

    def test_manual_close_before_registration_never_opens_a_replacement(self):
        self.processes[0].poll.return_value = 0
        self.assertTrue(self.host.closed())
        self.assertTrue(self.host.closed())
        self.assertEqual(self.spawn.call_count, 1)
        self.releases[0].assert_not_called()
        self.host.close()
        self.releases[0].assert_called_once()

    def test_registered_helper_close_or_crash_never_reopens_the_window(self):
        self.assertTrue(self.host.adjust(self.original_marker))
        self.assertFalse(self.host.awaiting_registration)
        self.frames[0].alive.return_value = False
        for code in (0, 3, 4):
            with self.subTest(code=code):
                self.processes[0].poll.return_value = code
                self.assertTrue(self.host.closed())
        self.assertEqual(self.spawn.call_count, 1)
        self.releases[0].assert_not_called()

    def test_unavailable_browser_is_terminal_without_reprobing_or_releasing_twice(self):
        self.processes[0].poll.return_value = 2
        self.browsers.return_value = []
        self.assertTrue(self.host.closed())
        self.assertTrue(self.host.closed())
        self.assertEqual(self.spawn.call_count, 1)
        self.assertEqual(self.probe.call_count, 1)
        self.releases[0].assert_called_once()
        self.assertFalse(self.host.awaiting_registration)
        self.assertIsNone(self.host.native)
        self.host.close()
        self.releases[0].assert_called_once()
        self.default_browser.assert_not_called()

    def test_old_page_close_during_recovery_obeys_bounded_registration_grace(self):
        self.processes[0].poll.return_value = 3
        self.clock.return_value = 110
        self.host.game_started()
        self.assertTrue(self.host.parked)
        self.assertFalse(self.host.closed())
        self.assertTrue(self.host.parked)
        self.clock.return_value = 139.9
        self.assertFalse(self.host.page_closed())
        self.clock.return_value = 140.1
        self.assertTrue(self.host.page_closed())
        self.clock.return_value = 120
        self.assertTrue(self.host.adjust(self.host.marker))
        self.frames[1].hide.assert_called_once()
        self.frames[1].alive.return_value = False
        self.assertTrue(self.host.page_closed())  # Registration ends the startup grace.


class NativeFrameTests(unittest.TestCase):
    def create_frame(self, api):
        with (
            patch.object(window.ctypes, "WinDLL", return_value=api, create=True),
            patch.object(window.ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE, create=True),
        ):
            frame = window.NativeFrame()
        frame.hwnd, frame.pid = 17, 320
        frame.frame_property = "BlockHarbor.test-frame"
        frame.registration_marker = "marker"
        frame._identity = Mock(return_value=("Chrome_WidgetWin_1", "BlockHarbor", 320))
        api.GetPropW.return_value = 1
        return frame

    def test_helper_identity_is_recognized_and_unrelated_classes_are_not_adopted(self):
        api = Mock()
        frame = self.create_frame(api)
        for kind in (window.NATIVE_HOST_CLASS, "Chrome_WidgetWin_1", "MozillaWindowClass", "Notepad"):
            with self.subTest(kind=kind):
                api.GetClassNameW.side_effect = lambda handle, buffer, length: setattr(buffer, "value", kind)
                api.GetWindowTextW.side_effect = lambda handle, buffer, length: setattr(buffer, "value", "BlockHarbor")
                api.GetWindowThreadProcessId.side_effect = lambda handle, pid: setattr(pid._obj, "value", 320)
                expected = (kind, "BlockHarbor", 320) if kind != "Notepad" else (kind, "", 0)
                self.assertEqual(window.NativeFrame._identity(frame, 17), expected)

    def test_helper_registers_issued_title_then_keeps_pid_and_property_ownership(self):
        api = Mock()
        frame = self.create_frame(api)
        frame.hwnd = None
        frame.enum_callback = lambda callback: callback
        frame.set_icons = Mock()
        frame.set_identity = Mock()
        identities = {
            20: (window.NATIVE_HOST_CLASS, "BlockHarbor", 320),
            21: (window.NATIVE_HOST_CLASS, "BlockHarbor [unrelated]", 321),
            22: (window.NATIVE_HOST_CLASS, "BlockHarbor [issued]", 322),
        }
        frame._identity = identities.__getitem__

        def enumerate_windows(callback, _):
            for handle in identities:
                if not callback(handle, 0):
                    break

        api.EnumWindows.side_effect = enumerate_windows
        api.SetPropW.return_value = 1
        self.assertTrue(frame.register("issued"))
        self.assertEqual((frame.hwnd, frame.pid), (22, 322))
        api.SetPropW.assert_called_once_with(22, "BlockHarbor.frame.issued", 1)
        identities[22] = (window.NATIVE_HOST_CLASS, "BlockHarbor", 322)
        self.assertTrue(frame.current())
        self.assertTrue(frame.app_chrome())
        identities[22] = (window.NATIVE_HOST_CLASS, "BlockHarbor", 999)
        self.assertFalse(frame.current())
        self.assertFalse(frame.app_chrome())
        identities[22] = (window.NATIVE_HOST_CLASS, "BlockHarbor", 322)
        api.GetPropW.return_value = 0
        self.assertFalse(frame.current())
        api.SetWindowLongPtrW.assert_not_called()

    def test_helper_discovery_uses_only_the_owned_process(self):
        api = Mock()
        frame = self.create_frame(api)
        frame.hwnd = None
        frame.enum_callback = lambda callback: callback
        frame._identity.side_effect = lambda handle: (window.NATIVE_HOST_CLASS, "BlockHarbor", {20: 999, 21: 320}[handle])
        api.EnumWindows.side_effect = lambda callback, _: callback(20, 0) and callback(21, 0)
        api.SetPropW.return_value = 1
        self.assertTrue(frame.register_host(320, "issued"))
        self.assertEqual((frame.hwnd, frame.pid), (21, 320))
        api.SetPropW.assert_called_once_with(21, "BlockHarbor.frame.issued", 1)

    def test_native_controls_deliver_bounded_system_commands_including_zero_message_result(self):
        api = Mock()
        frame = self.create_frame(api)
        api.IsZoomed.return_value = api.IsIconic.return_value = False

        def deliver(handle, message, command, parameter, flags, timeout, result):
            result._obj.value = 0  # WM_SYSCOMMAND has no nonzero success result.
            api.IsZoomed.return_value = command == window.SC_MAXIMIZE
            api.IsIconic.return_value = command == window.SC_MINIMIZE
            return 1

        api.SendMessageTimeoutW.side_effect = deliver
        self.assertTrue(frame.control("maximize")["maximized"])
        self.assertFalse(frame.control("maximize")["maximized"])
        frame.control("minimize")
        self.assertTrue(frame.focus())
        commands = [item.args for item in api.SendMessageTimeoutW.call_args_list]
        self.assertEqual([item[2] for item in commands],
                         [window.SC_MAXIMIZE, window.SC_RESTORE, window.SC_MINIMIZE, window.SC_RESTORE])
        self.assertTrue(all(item[:2] == (17, window.WM_SYSCOMMAND)
                            and item[3:6] == (0, 3, 1000) for item in commands))
        api.ShowWindow.assert_not_called()
        api.SetForegroundWindow.assert_called_once_with(17)

    def test_hung_host_control_fails_and_focus_does_not_claim_recovery(self):
        api = Mock()
        frame = self.create_frame(api)
        api.IsIconic.return_value = True
        api.SendMessageTimeoutW.return_value = 0
        for command in ("minimize", "maximize"):
            with self.subTest(command=command), self.assertRaisesRegex(OSError, "состояние окна"):
                frame.control(command)
        self.assertFalse(frame.focus())
        api.ShowWindow.assert_not_called()
        api.SetForegroundWindow.assert_not_called()

    def test_initial_frame_is_fitted_once_and_later_geometry_is_preserved(self):
        api = Mock()
        frame = self.create_frame(api)
        api.IsIconic.return_value = api.IsZoomed.return_value = False
        api.GetDpiForWindow.return_value = 96

        def monitor_info(handle, info):
            info._obj.rcWork = window.wintypes.RECT(0, 0, 1920, 1040)
            return True

        def window_rect(handle, rect):
            rect._obj.left, rect._obj.top = 0, 0
            rect._obj.right, rect._obj.bottom = 1360, 840
            return True

        api.GetMonitorInfoW.side_effect = monitor_info
        api.GetWindowRect.side_effect = window_rect
        frame.constrain(opening=True)
        api.SetWindowPos.assert_called_once_with(17, None, 280, 100, 1360, 840, 0x0014)
        api.ShowWindow.assert_not_called()
        api.reset_mock()

        # Resize notifications or a reloaded page must never impose that size
        # again, whether the user resized, snapped or maximized the window.
        for maximized in (False, True):
            api.IsZoomed.return_value = maximized
            frame.constrain(opening=False)
        api.GetWindowRect.assert_not_called()
        api.SetWindowPos.assert_not_called()
        api.ShowWindow.assert_not_called()

    def test_first_registration_preserves_maximized_and_minimized_states(self):
        for minimized, maximized in ((False, True), (True, False)):
            with self.subTest(minimized=minimized, maximized=maximized):
                api = Mock()
                frame = self.create_frame(api)
                api.IsIconic.return_value = minimized
                api.IsZoomed.return_value = maximized
                frame.constrain(opening=True)
                api.SetWindowPos.assert_not_called()
                api.ShowWindow.assert_not_called()
                api.SetThreadDpiAwarenessContext.assert_not_called()

    def test_native_icon_keeps_64_bit_handles_and_scopes_the_registered_window(self):
        api = Mock()
        handles = [0x112233445566, 0x223344556677]
        api.LoadImageW.side_effect = handles
        api.SendMessageTimeoutW.return_value = 1
        with patch.dict(window._WINDOW_ICONS, {}, clear=True):
            frame = self.create_frame(api)
            self.assertTrue(frame.set_icons())
            self.assertEqual(api.LoadImageW.restype, window.wintypes.HANDLE)
            self.assertEqual(
                api.SendMessageTimeoutW.argtypes[2:4],
                [ctypes.c_size_t, ctypes.c_ssize_t],
            )
            calls = api.SendMessageTimeoutW.call_args_list
            self.assertEqual([c.args[3] for c in calls], handles)
            self.assertEqual([c.args[2] for c in calls], [1, 0])
            self.assertTrue(
                all(
                    c.args[0:2] == (17, 0x80) and c.args[4:6] == (3, 1000)
                    for c in calls
                )
            )
            self.assertTrue(frame.set_icons())
            self.assertEqual(api.LoadImageW.call_count, 2)
            frame._identity.return_value = ("Chrome_WidgetWin_1", "BlockHarbor", 999)
            self.assertFalse(frame.set_icons())
            self.assertEqual(api.SendMessageTimeoutW.call_count, 4)

    def test_missing_icon_does_not_send_invalid_handles(self):
        api = Mock()
        api.LoadImageW.return_value = 0
        with patch.dict(window._WINDOW_ICONS, {}, clear=True):
            frame = self.create_frame(api)
            self.assertFalse(frame.set_icons())
            api.SendMessageTimeoutW.assert_not_called()
            self.assertEqual(window._WINDOW_ICONS, {})
