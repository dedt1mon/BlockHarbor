from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from launcher import product, window, windows_identity, window_theme, sessions
from tools import installer_artwork, render_windows_icon


class NativeDevelopmentTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(product, "_identity", product.make_identity("development", "b"*40)))
        self.enterContext(patch.object(window.sys, "platform", "win32"))
        self.helper = self.root / "runtime" / "BlockHarborWindow.exe"
        self.probe = self.enterContext(patch.object(window, "native_host_executable", return_value=self.helper))
        self.enterContext(patch.object(window, "browser_executables", side_effect=AssertionError("Browser probe")))
        self.enterContext(patch.object(window.webbrowser, "open", side_effect=AssertionError("Browser tab")))
        self.spawn = self.enterContext(patch.object(window.subprocess, "Popen"))
        self.process = self.spawn.return_value
        self.process.poll.return_value = None
        self.process.pid = 1234
        self.frame = self.enterContext(patch.object(window, "NativeFrame")).return_value
        self.frame.hwnd = None
        self.enterContext(patch.object(window.lifecycle, "own_process"))
        self.host = window.DesktopWindow(self.root)
        self.url = "http://127.0.0.1:9051/#" + "0"*40
        self.appearance = {"uiSeason": "winter"}
        self.host.appearance_source = lambda: self.appearance

    def test_evergreen_only_even_after_async_failure(self):
        self.host.show(self.url)
        first = self.host.marker
        self.process.poll.return_value = 3
        self.assertFalse(self.host.closed())
        self.assertTrue(self.host.closed())
        self.assertEqual(self.spawn.call_count, 2)
        self.assertIn("WebView2", self.host.startup_error)
        self.assertNotEqual(first, self.host.marker)
        for call in self.spawn.call_args_list:
            command = call.args[0]
            self.assertEqual(command[0], str(self.helper))
            self.assertNotIn("--app", " ".join(command))
            self.assertEqual(call.kwargs["env"]["BLOCKHARBOR_WINDOW_COLOR"], "#0d1520")
        profiles = [c.args[0][4] for c in self.spawn.call_args_list]
        self.assertNotEqual(*profiles)
        self.assertTrue(all(Path(p).parent == self.root and Path(p).name.startswith("webview2-") for p in profiles))

    def test_missing_runtime_never_opens_personal_browser(self):
        self.probe.return_value = None
        with self.assertRaisesRegex(RuntimeError, "WebView2"):
            self.host.show(self.url)
        self.spawn.assert_not_called()

    def test_only_owned_window_updates_after_new_appearance(self):
        self.host.show(self.url)
        self.assertFalse(self.host.adjust(self.host.marker))
        self.frame.register.assert_not_called()
        self.frame.register_host.assert_called_with(1234, self.host.marker)
        self.frame.hwnd = 33
        self.assertTrue(self.host.adjust(self.host.marker))
        self.assertTrue(self.host.custom_chrome)
        self.frame.reset_mock()
        self.appearance = {"uiSeason": "spring"}
        self.host.closed()
        self.assertEqual(self.frame.season, "spring")
        self.frame.user.PostMessageW.assert_called_once_with(33, 0x8003, 0x18151e, 0)
        self.host.closed()
        self.frame.set_icons.assert_called_once()
        self.frame.set_identity.assert_called_once()
        self.appearance = {"uiSeason": "spring", "uiDetail:mainBackground": "#abcdef"}
        self.host.closed()
        self.frame.user.PostMessageW.assert_called_with(33, 0x8003, 0xabcdef, 0)
        self.frame.set_icons.assert_called_once()
        self.frame.current.return_value = False
        self.appearance = {"uiSeason": "autumn"}
        self.host.closed()
        self.frame.set_icons.assert_called_once()

    def test_auto_by_local_month_and_matching_shell_groups(self):
        for month, name in enumerate(("winter", "winter", "spring", "spring", "spring", "summer",
                                      "summer", "summer", "autumn", "autumn", "autumn", "winter"), 1):
            day = date(2026, month, 1)
            theme = window_theme.frame_theme({"uiSeason": "auto"}, day)
            self.assertEqual(theme, (name, "#" + installer_artwork.SEASONS[name]["background"].lower()))
            self.assertEqual(window_theme.frame_theme({"uiSeason": "winter"}, day)[0], "winter")
        for i, season in enumerate(render_windows_icon.SHORTCUT_SEASONS, 1):
            self.assertEqual(window_theme.ICON_INDEX[season], i)
            self.assertTrue(windows_identity.property_values(self.root / "BlockHarbor.exe", i)[2][1].endswith("," + str(i)))
        for index in (-1, 5, "1", True):
            with self.assertRaises(ValueError):
                windows_identity.property_values(self.root / "BlockHarbor.exe", index)

    def test_no_uncommitted_or_unrelated_settings_in_window_cache(self):
        store = sessions.WindowStore(self.root)
        before = store.opening_appearance
        store.set_many({"nickname": "secret"})
        self.assertIs(before, store.opening_appearance)
        store.set_many({"uiSeason": "autumn", "nickname": "secret"})
        self.assertEqual(store.opening_appearance["uiSeason"], "autumn")
        self.assertNotIn("nickname", store.opening_appearance)
        with patch.object(store, "connection", side_effect=OSError), self.assertRaises(OSError):
            store.set_many({"uiSeason": "spring"})
        self.assertEqual(store.opening_appearance["uiSeason"], "autumn")
