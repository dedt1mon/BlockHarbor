"""Check the first frame before any API state, UI registration or fit request."""
from html import unescape
import json
from pathlib import Path
import re
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.request import ProxyHandler, build_opener

import main
from launcher import product, sessions, window, windows_placement


class OpeningFrameTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(product, "_identity", product.make_identity("development", "a"*40)))

    def test_saved_or_pointer_monitor_chosen_before_show_at_mixed_dpi(self):
        frame = Mock()
        api = frame.user
        api.GetCursorPos.side_effect = lambda out: setattr(out._obj, "x", 2100) or True
        api.MonitorFromPoint.side_effect = lambda p, flags: 2 if p.x < 0 else 3 if p.x >= 1920 else 1
        def monitor(handle, out):
            bounds = {1: (0, 0, 1920, 1080), 2: (-2560, 0, 0, 1440), 3: (1920, 0, 4480, 1440)}[handle]
            out._obj.rcMonitor = window.wintypes.RECT(*bounds)
            out._obj.rcWork = window.wintypes.RECT(*bounds)
            return True
        api.GetMonitorInfoW.side_effect = monitor
        with patch.object(windows_placement, "_monitor_dpi", side_effect=lambda m: 96 if m == 1 else 144):
            placement = windows_placement.Placement(frame, self.root / "monitor.json")
            placement.saved = (-1280, 720)
            self.assertEqual(placement.launch_bounds(), ((-2300, 90, 2040, 1260), (-1533, 60, 1360, 840)))
            api.GetCursorPos.assert_not_called()
            placement.saved = (999, 0)
            api.MonitorFromPoint.side_effect = lambda p, flags: 0 if flags == 0 else 3 if p.x >= 1920 else 1
            self.assertEqual(placement.launch_bounds(), ((2180, 90, 2040, 1260), (2093, 60, 1360, 840)))
            api.GetCursorPos.assert_called_once()

    def test_chrome_and_fallback_use_bounded_geometry_before_registration(self):
        for helper in (False, True):
            exe = self.root / ("BlockHarborWindow.exe" if helper else "chrome.exe")
            host = window.DesktopWindow(self.root)
            target = (0, 40, 1280, 680)
            with (self.subTest(helper=helper),
                  patch.object(window.sys, "platform", "win32"),
                  patch.object(host, "_host_candidates", return_value=[(exe, helper)]),
                  patch.object(window, "NativeFrame", return_value=Mock(windows_api_ready=True)),
                  patch.object(windows_placement.Placement, "launch_bounds", return_value=(target, target)),
                  patch.object(window.subprocess, "Popen") as spawn,
                  patch.object(window.lifecycle, "own_process")):
                host.show("http://127.0.0.1:8210/#test")
                self.assertTrue(host.awaiting_registration)
                if helper:
                    self.assertEqual(spawn.call_args.kwargs["env"]["BLOCKHARBOR_WINDOW_BOUNDS"], "0,40,1280,680")
                else:
                    self.assertIn("--window-position=0,40", spawn.call_args.args[0])
                    self.assertIn("--window-size=1280,680", spawn.call_args.args[0])

    def test_only_the_opening_marker_receives_a_palette_and_no_additional_settings_read(self):
        store = sessions.WindowStore(self.root)
        store.set_many({"uiSeason": "winter", "uiDetail:activeTab": "#227799", "uiScale": "120",
                        "uiAccentColor": '"><script>alert(0)</script>', "nickname": "PrivateUser",
                        "uiFont": "PrivateFont", "uiDetail:untrusted": "PrivateData"})
        app = main.App(self.root)
        self.addCleanup(app.close)
        marker = app.window.marker = "d"*24
        server = self.enterContext(main.Server(("127.0.0.1", 0), main.Handler))
        server.app = app
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=.02), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        fetch = build_opener(ProxyHandler({})).open
        def page(suffix):
            with fetch(f"http://127.0.0.1:{server.server_port}/" + suffix, timeout=2) as response:
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                self.assertNotIn("'unsafe-inline'", response.headers["Content-Security-Policy"])
                return response.read().decode()
        with patch.object(app.store, "settings", side_effect=AssertionError("extra SQL read")):
            for suffix in ("", "?window=" + "e"*24, "?window=" + marker + "&extra"):
                self.assertNotIn("data-opening-palette", page(suffix))
            html = page("?window=" + marker)
        palette = json.loads(unescape(re.search(r'data-opening-palette="([^"]+)"', html)[1]))
        self.assertEqual(palette["season"], "winter")
        self.assertEqual(palette["scale"], 120)
        self.assertEqual(palette["detailColors"], {"activeTab": "#227799"})
        for key in ("PrivateUser", "PrivateData", "PrivateFont", "alert(0)"):
            self.assertNotIn(key, html)
        self.assertLess(html.index('/appearance.js'), html.index('/seasons.js'))
        self.assertLess(html.index('/seasons.js'), html.index('</head>'))
