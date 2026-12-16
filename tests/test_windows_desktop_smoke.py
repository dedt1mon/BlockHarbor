"""Native smoke ownership, Windows input ABI, capture and private launch URL."""

import ctypes
from ctypes import wintypes
import json
import struct
import subprocess
import tempfile
import traceback
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import zlib

from tools import smoke_windows_desktop as smoke
from launcher.sessions import SessionCoordinator
from launcher.window import DesktopWindow, host_profile


class NativeSmokeHelpersTests(unittest.TestCase):
    marker = "a" * 24
    token = "T" * 64

    @staticmethod
    def native(owned=True, kind="Chrome_WidgetWin_1"):
        class User:
            pid = 1234

            def GetWindowThreadProcessId(self, window, value):
                assert window == 55
                ctypes.cast(value, ctypes.POINTER(wintypes.DWORD)).contents.value = self.pid

        class Native:
            owned_pids = {1234} if owned else set()
            user = User()
            text = Mock(return_value=kind)
            marker = Mock(return_value=NativeSmokeHelpersTests.marker)

        return Native()

    def test_real_chromium_app_command_is_scoped_to_owned_window_and_marker(self):
        command = ('"C:\\Program Files\\Browser\\chrome.exe" --user-data-dir="C:\\Temporary profile" '
                   '--app=http://127.0.0.1:54321/?window=' + self.marker + '#' + self.token + ' --no-first-run')
        completed = subprocess.CompletedProcess([], 0, json.dumps({
            "ExecutablePath": r"C:\Program Files\Browser\chrome.exe", "CommandLine": command}), "")
        with patch.dict(smoke.os.environ, {"SystemRoot": "C:\\Windows"}), \
                patch.object(smoke.subprocess, "run", return_value=completed) as run:
            self.assertEqual(smoke.owned_app_address(self.native(), 55, self.marker),
                             ("http://127.0.0.1:54321/", self.token))
        args = run.call_args.args[0]
        self.assertIn("ProcessId = 1234", args[-1])
        self.assertNotIn(self.token, repr(args))
        self.assertTrue(run.call_args.kwargs["capture_output"])
        self.assertEqual(run.call_args.kwargs["timeout"], 60)
        self.assertIn("-Property ExecutablePath,CommandLine -OperationTimeoutSec 30", args[-1])

    def test_classic_gate_requires_a_known_browser_and_exact_private_profile(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            browser = root / "Program Files/Google/Chrome/Application/chrome.exe"
            browser.parent.mkdir(parents=True)
            browser.write_bytes(b"MZ")
            data = root / "owned data"
            data.mkdir()
            profiles = smoke.trusted_browser_profiles({"ProgramFiles": str(root / "Program Files")}, data)
            self.assertEqual(smoke.trusted_browser_profiles({"PROGRAMFILES": str(root / "Program Files")}, data), profiles)
            # Obtain the first real session slot instead of duplicating a
            # supposed default. Slot zero is only an unallocated sentinel.
            coordinator = SessionCoordinator(data)
            try:
                frame = DesktopWindow(data, namespace="window-" + str(coordinator.slot))
                profile = host_profile(frame.profile, browser)
            finally:
                coordinator.close()
            self.assertEqual(profiles, {browser: profile})
            profile.mkdir()
            wrong_slot = profile.with_name(profile.name.rsplit("-", 1)[0] + "-0")
            wrong_slot.mkdir()
            address = "http://127.0.0.1:54321/?window=" + self.marker + "#" + self.token
            for profile_argument in (f'"--user-data-dir={profile}"', f'--user-data-dir="{profile}"'):
                command = f'"{browser}" {profile_argument} --app={address}'
                result = subprocess.CompletedProcess([], 0, json.dumps({
                    "ExecutablePath": str(browser), "CommandLine": command}), "")
                with patch.dict(smoke.os.environ, {"SystemRoot": "C:\\Windows"}), \
                        patch.object(smoke.subprocess, "run", return_value=result):
                    self.assertEqual(smoke.owned_app_address(self.native(), 55, self.marker,
                        expected_profiles=profiles), ("http://127.0.0.1:54321/", self.token))
            valid = f'"{browser}" "--user-data-dir={profile}" --app={address}'
            for executable, command in (
                    (str(root / "untrusted/chrome.exe"), valid),
                    (str(browser), valid.replace(str(profile), str(root / "personal profile"))),
                    (str(browser), valid.replace(str(profile), str(wrong_slot))),
                    (str(browser), valid + f' "--user-data-dir={profile}"'),
                    (str(browser), valid + ' --user-data-dir'),
                    (str(browser), valid.replace("--app=", "--app-x="))):
                with self.subTest(executable=executable, profile_argument=command.replace(self.token, "TOKEN")), \
                        patch.dict(smoke.os.environ, {"SystemRoot": "C:\\Windows"}), \
                        patch.object(smoke.subprocess, "run", return_value=subprocess.CompletedProcess([], 0,
                            json.dumps({"ExecutablePath": executable, "CommandLine": command}), "")):
                    with self.assertRaises(RuntimeError) as caught:
                        smoke.owned_app_address(self.native(), 55, self.marker, expected_profiles=profiles)
                    self.assertNotIn(self.token, str(caught.exception))

    def test_wheel_input_is_real_signed_windows_input_and_rejects_zero(self):
        for delta in (-480, 480):
            events = smoke.mouse_wheel_inputs(300, 400, (0, 0, 1024, 768), delta)
            self.assertEqual([event.mi.dwFlags for event in events], [0xC001, 0x0800])
            self.assertEqual(ctypes.c_int32(events[1].mi.mouseData).value, delta)
        with self.assertRaises(ValueError):
            smoke.mouse_wheel_inputs(300, 400, (0, 0, 1024, 768), 0)

    def test_scroll_pixel_oracle_requires_main_change_stable_aside_and_a_true_return(self):
        width, height = 800, 600
        viewport = [8, 31, 792, 592]
        before = bytes.fromhex("16151000") * width * height
        down = bytearray(before)
        for y in range(180, 250):
            start = (y * width + 260) * 4
            down[start:start + 200 * 4] = bytes.fromhex("ecf3f100") * 200
        changed = smoke.scroll_pixel_change(width, height, before, down, viewport=viewport)
        self.assertGreater(changed["mainChanged"], 0.01)
        self.assertEqual(changed["asideChanged"], 0)
        self.assertEqual(smoke.scroll_pixel_change(width, height, before, before, viewport=viewport)["mainChanged"], 0)
        foreign = bytes.fromhex("ffffff00") * width * height
        self.assertGreater(smoke.scroll_pixel_change(width, height, before, foreign, viewport=viewport)["asideChanged"], 0.9)
        caption = bytearray(before)
        caption[:width * viewport[1] * 4] = bytes.fromhex("ffffff00") * width * viewport[1]
        self.assertEqual(smoke.scroll_pixel_change(width, height, before, caption, viewport=viewport),
                         {"mainChanged": 0, "asideChanged": 0})
        with self.assertRaises(ValueError):
            smoke.scroll_pixel_change(width, height, before, down[:-4], viewport=viewport)

    def classic_native(self):
        native = smoke.Native.__new__(smoke.Native)
        native.owned_pids, native.report = {1234}, {}
        native.marker = Mock(return_value=self.marker)
        native.text = Mock(return_value=smoke.CLASSIC_HOST_CLASS)
        native.descendants = Mock()

        def pid(_window, pointer):
            ctypes.cast(pointer, ctypes.POINTER(wintypes.DWORD)).contents.value = 1234
            return 10

        def rectangle(_window, pointer):
            rect = ctypes.cast(pointer, ctypes.POINTER(wintypes.RECT)).contents
            rect.left, rect.top, rect.right, rect.bottom = 0, 0, 1024, 720
            return True

        native.user = SimpleNamespace(GetWindowThreadProcessId=Mock(side_effect=pid),
            IsWindow=Mock(return_value=True), IsWindowVisible=Mock(return_value=True),
            SetForegroundWindow=Mock(return_value=True), GetForegroundWindow=Mock(return_value=55),
            WindowFromPoint=Mock(return_value=77), GetAncestor=Mock(return_value=55),
            GetSystemMetrics=lambda index: {76: 0, 77: 0, 78: 1024, 79: 768}[index],
            GetWindowRect=Mock(side_effect=rectangle), GetDpiForWindow=Mock(return_value=96),
            SendInput=Mock(return_value=2))
        return native

    def test_physical_wheel_rechecks_owned_foreground_target_before_injection(self):
        native = self.classic_native()
        native.host_input(55, (200, 400), wheel=-480)
        count, events, size = native.user.SendInput.call_args.args
        self.assertEqual((count, size), (2, ctypes.sizeof(smoke.Input)))
        self.assertEqual([event.mi.dwFlags for event in events], [0xC001, 0x0800])
        self.assertEqual(ctypes.c_int32(events[1].mi.mouseData).value, -480)
        for failure in ("unowned", "obscured", "reused-marker", "changed-class"):
            with self.subTest(failure=failure):
                native = self.classic_native()
                if failure == "unowned":
                    native.owned_pids.clear()
                elif failure == "obscured":
                    native.user.GetAncestor.return_value = 999
                elif failure == "reused-marker":
                    native.marker.side_effect = [self.marker, "b" * 24]
                else:
                    native.text.side_effect = [smoke.CLASSIC_HOST_CLASS, "Notepad"]
                with self.assertRaises(AssertionError):
                    native.host_input(55, (200, 400), wheel=-480)
                native.user.SendInput.assert_not_called()

    def test_renderer_viewport_uses_the_owned_visible_child_and_rejects_ambiguous_geometry(self):
        def fixture():
            native = self.classic_native()
            native.controls = Mock(return_value=[{"hwnd": 77, "class": "Chrome_RenderWidgetHostHWND"}])
            native.text.side_effect = lambda handle, kind=False: smoke.CLASSIC_HOST_CLASS if handle == 55 else "Chrome_RenderWidgetHostHWND"

            def rectangle(handle, pointer):
                rect = ctypes.cast(pointer, ctypes.POINTER(wintypes.RECT)).contents
                rect.left, rect.top, rect.right, rect.bottom = ((0, 0, 1024, 720) if handle == 55 else (8, 31, 1016, 712))
                return True

            native.user.GetWindowRect.side_effect = rectangle
            return native

        native = fixture()
        self.assertEqual(native.renderer_viewport(55), [8, 31, 1016, 712])
        native.descendants.assert_called_once_with(1234)
        for invalid in ("missing", "duplicate", "foreign-parent", "hidden", "changed-marker", "foreign-pid"):
            with self.subTest(invalid=invalid):
                native = fixture()
                if invalid == "missing":
                    native.controls.return_value = []
                elif invalid == "duplicate":
                    native.controls.return_value.append({"hwnd": 88, "class": "Chrome_RenderWidgetHostHWND"})
                elif invalid == "foreign-parent":
                    native.user.GetAncestor.return_value = 999
                elif invalid == "hidden":
                    native.user.IsWindowVisible.side_effect = lambda handle: handle == 55
                elif invalid == "changed-marker":
                    native.marker.side_effect = [self.marker, "b" * 24]
                else:
                    def pid(handle, pointer):
                        ctypes.cast(pointer, ctypes.POINTER(wintypes.DWORD)).contents.value = 1234 if handle == 55 else 999
                        return 10
                    native.user.GetWindowThreadProcessId.side_effect = pid
                with self.assertRaises(RuntimeError):
                    native.renderer_viewport(55)

    def test_process_query_timeout_is_sanitized_and_not_retried(self):
        failure = subprocess.TimeoutExpired(["private-command", self.token], 60,
                                            output=self.token, stderr=self.token)
        with patch.dict(smoke.os.environ, {"SystemRoot": "C:\\Windows"}), \
                patch.object(smoke.subprocess, "run", side_effect=failure) as run:
            with self.assertRaisesRegex(RuntimeError, "after 60 seconds") as caught:
                smoke.owned_app_address(self.native(), 55, self.marker)
        run.assert_called_once()
        self.assertEqual(run.call_args.kwargs["timeout"], 60)
        self.assertTrue(caught.exception.__suppress_context__)
        diagnostic = "".join(traceback.format_exception(caught.exception))
        self.assertNotIn(self.token, diagnostic)
        self.assertNotIn("private-command", diagnostic)

    def test_process_query_revalidates_the_same_owned_window_before_returning_token(self):
        helper = Path("packaged/runtime/BlockHarborWindow.exe").resolve()
        command = ('"' + str(helper) + '" --url http://127.0.0.1:54321/?window='
                   + self.marker + '#' + self.token)
        completed = subprocess.CompletedProcess([], 0, json.dumps({
            "ExecutablePath": str(helper), "CommandLine": command}), "")
        for changed in ("pid", "destroyed", "ownership", "class", "marker"):
            with self.subTest(changed=changed):
                native = self.native(kind=smoke.NATIVE_HOST_CLASS)

                def query(*_args, **_kwargs):
                    if changed == "pid":
                        native.user.pid = 4321
                        native.owned_pids.add(4321)
                    elif changed == "destroyed":
                        native.user.pid = 0
                    elif changed == "ownership":
                        native.owned_pids.clear()
                    elif changed == "class":
                        native.text.return_value = "Chrome_WidgetWin_1"
                    else:
                        native.marker.return_value = "b" * 24
                    return completed

                with patch.dict(smoke.os.environ, {"SystemRoot": "C:\\Windows"}), \
                        patch.object(smoke.subprocess, "run", side_effect=query) as run:
                    with self.assertRaisesRegex(RuntimeError, "window changed") as caught:
                        smoke.owned_app_address(native, 55, self.marker, expected_executable=helper)
                run.assert_called_once()
                self.assertNotIn(self.token, str(caught.exception))

    def test_native_host_url_requires_this_payload_executable_and_registered_marker(self):
        helper = Path("packaged/runtime/BlockHarborWindow.exe").resolve()
        command = ('"' + str(helper) + '" --url "http://127.0.0.1:54321/?window='
                   + self.marker + '#' + self.token + '" --profile "C:\\Isolated profile" --icon icon.ico')
        completed = subprocess.CompletedProcess([], 0, json.dumps({
            "ExecutablePath": str(helper), "CommandLine": command}), "")
        with patch.dict(smoke.os.environ, {"SystemRoot": "C:\\Windows"}), \
                patch.object(smoke.subprocess, "run", return_value=completed) as run:
            self.assertEqual(smoke.owned_app_address(self.native(kind=smoke.NATIVE_HOST_CLASS), 55,
                             self.marker, expected_executable=helper), ("http://127.0.0.1:54321/", self.token))
        self.assertNotIn(self.token, repr(run.call_args))
        self.assertIn("ExecutablePath", run.call_args.args[0][-1])

        for kind, executable, arguments in (
            ("Chrome_WidgetWin_1", str(helper), command),
            (smoke.NATIVE_HOST_CLASS, str(helper.parent / "another.exe"), command),
            (smoke.NATIVE_HOST_CLASS, str(helper), command.replace("--url", "--profile")),
            (smoke.NATIVE_HOST_CLASS, str(helper), command + ' --url http://127.0.0.1:54321/?window='
             + self.marker + '#' + self.token),
        ):
            with self.subTest(kind=kind, executable=executable), \
                    patch.dict(smoke.os.environ, {"SystemRoot": "C:\\Windows"}), \
                    patch.object(smoke.subprocess, "run", return_value=subprocess.CompletedProcess([], 0,
                        json.dumps({"ExecutablePath": executable, "CommandLine": arguments}), "")):
                with self.assertRaises(RuntimeError) as failure:
                    smoke.owned_app_address(self.native(kind=kind), 55, self.marker, expected_executable=helper)
                self.assertNotIn(self.token, str(failure.exception))

    def test_an_unowned_pid_or_mismatched_marker_cannot_supply_an_api_token(self):
        with patch.object(smoke.subprocess, "run") as run:
            with self.assertRaisesRegex(RuntimeError, "not owned"):
                smoke.owned_app_address(self.native(False), 55, self.marker)
            run.assert_not_called()
        for address in ("http://example.com:80/?window=" + self.marker,
                        "http://127.0.0.1:54321/?window=" + "b" * 24):
            completed = subprocess.CompletedProcess([], 0, json.dumps({
                "ExecutablePath": "chrome.exe", "CommandLine": "chrome.exe --app=" + address + "#" + self.token}), "")
            with patch.dict(smoke.os.environ, {"SystemRoot": "C:\\Windows"}), \
                    patch.object(smoke.subprocess, "run", return_value=completed):
                with self.assertRaises(RuntimeError) as failure:
                    smoke.owned_app_address(self.native(), 55, self.marker)
                self.assertNotIn(self.token, str(failure.exception))

    def test_native_helper_resolution_requires_the_current_payload_receipt(self):
        digest = bytes.fromhex("ab" * 32)
        with tempfile.TemporaryDirectory() as temporary, \
                patch.object(smoke, "read_payload", return_value=SimpleNamespace(digest=digest)):
            local = Path(temporary)
            cache = local / "BlockHarbor/app" / ("2.0-" + digest.hex()[:16])
            generation = cache / "files-current"
            helper = generation / "runtime/BlockHarborWindow.exe"
            helper.parent.mkdir(parents=True)
            helper.write_bytes(b"MZ")
            (cache / "current").write_text("files-current", encoding="utf-8")
            receipt = generation / ".installed.json"
            receipt.write_text(json.dumps({"Package": digest.hex()}), encoding="utf-8")
            self.assertEqual(smoke.packaged_native_host(Path("installed.exe"), local), helper.resolve())
            receipt.write_text(json.dumps({"Package": "cd" * 32}), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "receipt"):
                smoke.packaged_native_host(Path("installed.exe"), local)
            (cache / "current").write_text("../files-elsewhere", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "invalid name"):
                smoke.packaged_native_host(Path("installed.exe"), local)

    def test_native_bitmap_becomes_a_valid_png_with_correct_colour_order(self):
        data = smoke.png_bytes(2, 1, bytes.fromhex("1615100078f4c500"))
        self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
        position, chunks = 8, {}
        while position < len(data):
            size = struct.unpack_from(">I", data, position)[0]
            kind = data[position + 4:position + 8]
            payload = data[position + 8:position + 8 + size]
            crc = struct.unpack_from(">I", data, position + 8 + size)[0]
            self.assertEqual(crc, zlib.crc32(kind + payload))
            chunks[kind] = payload
            position += size + 12
        self.assertEqual(struct.unpack(">IIBBBBB", chunks[b"IHDR"]), (2, 1, 8, 2, 0, 0, 0))
        self.assertEqual(zlib.decompress(chunks[b"IDAT"]), bytes.fromhex("00101516c5f478"))

    def test_installer_accent_remains_present_while_primary_button_is_hovered_or_pressed(self):
        background = bytes.fromhex("16151000") * 100
        for state in ("78f4c500", "9fffd700", "61d8aa00"):
            with self.subTest(state=state):
                self.assertEqual(smoke.installer_palette_pixels(background + bytes.fromhex(state) * 32),
                                 {"background": 100, "accent": 32})
        self.assertEqual(smoke.installer_palette_pixels(background + bytes.fromhex("60b06000") * 32),
                         {"background": 100, "accent": 0})

    def test_expanded_language_list_probe_rejects_stock_surfaces_and_missing_rows(self):
        width, height = 180, 300
        panel, selected = bytes.fromhex("21201900"), bytes.fromhex("78f4c500")
        text = bytes.fromhex("ecf3f100")
        pixels = panel * (width * 270) + selected * (width * 30)
        pixels = text * 200 + pixels[200 * 4:]
        result = smoke.installer_dropdown_pixels(width, height, pixels)
        self.assertGreater(result["panelFraction"], 0.85)
        self.assertEqual(result["accentFraction"], 0.1)
        self.assertEqual(result["lightTextPixels"], 200)
        self.assertLess(result["paleFraction"], 0.01)
        stock = smoke.installer_dropdown_pixels(width, height, bytes.fromhex("ffffff00") * width * height)
        self.assertEqual(stock["paleFraction"], 1)
        self.assertEqual(stock["panelFraction"], 0)
        native_blue = pixels[:-width * 30 * 4] + bytes.fromhex("d7780000") * width * 30
        self.assertEqual(smoke.installer_dropdown_pixels(width, height, native_blue)["accentFraction"], 0)
        for bad_width, bad_height, raw in ((80, height, pixels), (width, 50, pixels), (width, height, pixels[:-4])):
            with self.subTest(size=(bad_width, bad_height)), self.assertRaises(ValueError):
                smoke.installer_dropdown_pixels(bad_width, bad_height, raw)

    def test_combo_box_info_matches_the_win32_pointer_sized_abi(self):
        pointer = ctypes.sizeof(ctypes.c_void_p)
        self.assertEqual(smoke.ComboBoxInfo.stateButton.offset, 36)
        self.assertEqual(smoke.ComboBoxInfo.hwndCombo.offset, 40)
        self.assertEqual(smoke.ComboBoxInfo.hwndItem.offset, 40 + pointer)
        self.assertEqual(smoke.ComboBoxInfo.hwndList.offset, 40 + pointer * 2)
        self.assertEqual(ctypes.sizeof(smoke.ComboBoxInfo), 40 + pointer * 3)

    @staticmethod
    def rtl_evidence():
        return {"windowExStyle": 0x7000,
                "label": {"class": "Static", "exStyle": 0x6000, "style": 2},
                "footer": {"cancel": {"bounds": [20, 400, 110, 430]},
                           "next": {"bounds": [120, 400, 210, 430]},
                           "back": {"bounds": [220, 400, 310, 430]}},
                "choices": []}

    def test_arabic_geometry_gate_recognizes_nsis_rtl_and_rejects_unmirrored_controls(self):
        evidence = self.rtl_evidence()
        self.assertFalse(evidence["windowExStyle"] & 0x400000)
        smoke.require_installer_rtl(evidence)
        for problem in ("window-reading", "label-reading", "label-alignment", "cancel-next", "back"):
            with self.subTest(problem=problem):
                broken = self.rtl_evidence()
                if problem == "window-reading": broken["windowExStyle"] = 0
                elif problem == "label-reading": broken["label"]["exStyle"] = 0
                elif problem == "label-alignment": broken["label"]["style"] = 0
                elif problem == "cancel-next":
                    broken["footer"]["cancel"], broken["footer"]["next"] = broken["footer"]["next"], broken["footer"]["cancel"]
                else: broken["footer"]["back"]["bounds"] = [0, 400, 90, 430]
                with self.assertRaises(AssertionError):
                    smoke.require_installer_rtl(broken)

    def test_installer_buttons_use_the_whole_footer_and_share_rounding_pixels(self):
        for dpi in (96, 120, 144, 192):
            margin, gap = (round(value * dpi / 96) for value in (16, 10))
            for ids in ((1,), (1, 2), (3, 1, 2), (2, 1, 3)):
                with self.subTest(dpi=dpi, controls=ids):
                    left = 103 + margin
                    buttons = []
                    for index, control_id in enumerate(ids):
                        right = left + 150 + (index == 0)
                        buttons.append({"id": control_id, "bounds": [left, 400, right, 430]})
                        left = right + gap
                    width = right + margin - 103
                    smoke.require_installer_footer(buttons, 103, width, dpi)
                    for extra_space in (-40, 40):
                        with self.assertRaises(AssertionError):
                            smoke.require_installer_footer(buttons, 103, width + extra_space, dpi)
                    if len(ids) > 1:
                        buttons[0]["bounds"][2] += gap
                        with self.assertRaises(AssertionError):
                            smoke.require_installer_footer(buttons, 103, width, dpi)

    def test_language_picker_uses_full_width_and_localized_buttons_at_every_dpi(self):
        for dpi in (96, 120, 144, 192):
            margin, gap = (round(value * dpi / 96) for value in (16, 10))
            left = 73 + margin
            right = left + 301 + gap
            for selected, ok, cancel in (("Русский", "ОК", "Отмена"), ("日本語", "OK", "キャンセル"),
                                         ("العربية", "موافق", "إلغاء")):
                with self.subTest(dpi=dpi, selected=selected):
                    first, last = ("cancel", "ok") if selected == "العربية" else ("ok", "cancel")
                    evidence = {"selected": selected, "clientLeft": 73, "clientWidth": right + margin - 73,
                                "dpi": dpi, "field": [left, 300, right, 400 - gap],
                                "ok": {"text": ok}, "cancel": {"text": cancel}}
                    evidence[first]["bounds"] = [left, 400, left + 150, 432]
                    evidence[last]["bounds"] = [right - 151, 400, right, 432]
                    smoke.require_language_layout(evidence)
                    for invalid in ([left + 30, 300, right, 380], [left, 300, right - 30, 380],
                                    [left, 300, right, 408]):
                        with self.assertRaises(AssertionError):
                            smoke.require_language_layout({**evidence, "field": invalid})
                    with self.assertRaises(AssertionError):
                        smoke.require_language_layout({**evidence, "clientWidth": evidence["clientWidth"] + 40})
                    evidence["cancel"]["text"] = "Cancel"
                    with self.assertRaises(AssertionError):
                        smoke.require_language_layout(evidence)

    def test_arabic_choice_gate_requires_the_visible_right_indicator_and_its_real_state(self):
        for dpi in (96, 144, 192):
            scale = dpi / 96
            width, height = round(240 * scale), round(50 * scale)
            bounds = [round(n * scale) for n in (10, 10, 230, 40)]
            size, inset = round(16 * scale), max(1, round(scale))
            for checked in (False, True):
                for side in ("left", "right"):
                    with self.subTest(dpi=dpi, checked=checked, side=side):
                        pixels = bytearray(bytes.fromhex("16151000") * width * height)
                        x0 = bounds[0] + inset if side == "left" else bounds[2] - inset - size
                        y0 = bounds[1] + (bounds[3] - bounds[1] - size) // 2
                        for y in range(size):
                            for x in range(size):
                                accent = checked and size // 4 <= x < size * 3 // 4 and size // 4 <= y < size * 3 // 4
                                offset = ((y0 + y) * width + x0 + x) * 4
                                pixels[offset:offset + 4] = bytes.fromhex("78f4c500" if accent else "21201900")
                        probe = smoke.installer_choice_pixels(width, height, pixels, bounds, dpi)
                        choice = {"class": "Button", "exStyle": 0x6000, "style": 0x23,
                                  "checked": checked, "pixels": probe}
                        evidence = self.rtl_evidence()
                        evidence["choices"] = [choice]
                        if side == "left":
                            with self.assertRaisesRegex(AssertionError, "wrong side"):
                                smoke.require_installer_rtl(evidence)
                            continue
                        smoke.require_installer_rtl(evidence)
                        choice["checked"] = not checked
                        with self.assertRaisesRegex(AssertionError, "indicator is not visible"):
                            smoke.require_installer_rtl(evidence)
                        choice["checked"] = checked
                        choice["style"] = 3
                        with self.assertRaisesRegex(AssertionError, "indicator on the right"):
                            smoke.require_installer_rtl(evidence)

    def test_arabic_radio_gate_uses_the_real_gdi_dot_and_empty_circle(self):
        # Actual 96-DPI Windows capture after the theme's supersampled draw:
        # the selected radio has only 16 solid accent pixels in its 16x16 area.
        observed = {
            True: {"panelFraction": 9 / 256, "accentFraction": 16 / 256, "centerAccentFraction": 1.0},
            False: {"panelFraction": 88 / 256, "accentFraction": 0.0, "centerAccentFraction": 0.0},
        }
        absent = {"panelFraction": 0.0, "accentFraction": 0.0, "centerAccentFraction": 0.0}
        for kind in (4, 9):
            for checked in (False, True):
                for problem in (None, "wrong-side", "missing", "both-sides", "wrong-state", "wrong-style", "checkbox"):
                    with self.subTest(kind=kind, checked=checked, problem=problem):
                        choice = {"class": "Button", "exStyle": 0x6000, "style": 0x20 | kind,
                                  "checked": checked, "pixels": {"right": observed[checked], "left": absent}}
                        if problem == "wrong-side":
                            choice["pixels"] = {"right": absent, "left": observed[checked]}
                        elif problem == "missing": choice["pixels"]["right"] = absent
                        elif problem == "both-sides": choice["pixels"]["left"] = observed[checked]
                        elif problem == "wrong-state": choice["checked"] = not checked
                        elif problem == "wrong-style": choice["style"] = kind
                        elif problem == "checkbox": choice["style"] = 0x23
                        evidence = self.rtl_evidence()
                        evidence["choices"] = [choice]
                        if problem is None:
                            smoke.require_installer_rtl(evidence)
                        else:
                            with self.assertRaises(AssertionError):
                                smoke.require_installer_rtl(evidence)

    def test_installer_control_probe_distinguishes_visible_text_from_groupbox_overpaint(self):
        width, height = 100, 40
        bounds = [10, 5, 90, 35]
        pixels = bytearray(bytes.fromhex("16151000") * width * height)
        blank = smoke.installer_control_pixels(width, height, pixels, bounds)
        self.assertEqual(blank["textPixels"], 0)
        self.assertEqual(blank["darkPixels"], blank["samplePixels"])
        # Bright borders outside the content cannot stand in for path/button text.
        for y in range(5, 35):
            for x in (10, 11, 88, 89):
                pixels[(y * width + x) * 4:(y * width + x) * 4 + 4] = bytes.fromhex("ffffff00")
        self.assertEqual(smoke.installer_control_pixels(width, height, pixels, bounds)["textPixels"], 0)
        for y in range(15, 18):
            for x in range(20, 40):
                pixels[(y * width + x) * 4:(y * width + x) * 4 + 4] = bytes.fromhex("ecf3f100")
        visible = smoke.installer_control_pixels(width, height, pixels, bounds)
        self.assertEqual(visible["textPixels"], 60)
        self.assertGreater(visible["darkPixels"], visible["samplePixels"] / 2)
        native_white = smoke.installer_control_pixels(width, height, bytes.fromhex("ffffff00") * width * height, bounds)
        self.assertEqual(native_white["darkPixels"], 0)
        self.assertIsNone(smoke.installer_control_pixels(width, height, pixels, [-1, 0, 90, 35]))
        self.assertIsNone(smoke.installer_control_pixels(width, height, pixels, [0, 0, 3, 3]))

    def test_path_corner_probe_rejects_square_or_erased_fields_at_multiple_dpi(self):
        for dpi in (96, 120, 144, 192):
            with self.subTest(dpi=dpi):
                scale = dpi / 96
                width, height = round(120 * scale), round(50 * scale)
                left, top, right, bottom = bounds = [round(n * scale) for n in (10, 10, 110, 33)]
                radius = round(7 * scale)
                background, panel = bytes.fromhex("16151000"), bytes.fromhex("21201900")
                pixels = bytearray(background * width * height)
                square = bytearray(pixels)
                for y in range(top, bottom):
                    for x in range(left, right):
                        offset = (y * width + x) * 4
                        square[offset:offset + 4] = panel
                        cx = max(left + radius, min(x + 0.5, right - radius))
                        cy = max(top + radius, min(y + 0.5, bottom - radius))
                        if (x + 0.5 - cx) ** 2 + (y + 0.5 - cy) ** 2 <= radius ** 2:
                            pixels[offset:offset + 4] = panel
                rounded = smoke.installer_field_corners(width, height, pixels, bounds, dpi)
                self.assertEqual(rounded["cornerBackgroundFractions"], [1] * 4)
                self.assertEqual(rounded["sidePanelFractions"], [1] * 2)
                # Real HALFTONE output shifts a solid corner by +/-1. Vary the
                # channels independently to exercise the per-channel bound.
                dithered = bytearray(pixels)
                excessive = bytearray(pixels)
                for offset in range(0, len(pixels), 4):
                    for channel in range(3):
                        dithered[offset + channel] += 1 if (offset // 4 + channel) % 2 else -1
                    excessive[offset] += 2
                self.assertEqual(smoke.installer_field_corners(width, height, dithered, bounds, dpi), rounded)
                outside_tolerance = smoke.installer_field_corners(width, height, excessive, bounds, dpi)
                self.assertEqual(outside_tolerance["cornerBackgroundFractions"], [0] * 4)
                self.assertEqual(outside_tolerance["sidePanelFractions"], [0] * 2)
                self.assertEqual(smoke.installer_field_corners(width, height, square, bounds, dpi)["cornerBackgroundFractions"], [0] * 4)
                erased = smoke.installer_field_corners(width, height, background * width * height, bounds, dpi)
                self.assertEqual(erased["sidePanelFractions"], [0] * 2)
                # A single rectangular corner is a regression, even if the
                # other three and the field's centre still look correct.
                for y in range(top, top + radius):
                    for x in range(left, left + radius):
                        offset = (y * width + x) * 4
                        pixels[offset:offset + 4] = panel
                self.assertEqual(smoke.installer_field_corners(width, height, pixels, bounds, dpi)["cornerBackgroundFractions"], [0, 1, 1, 1])
        self.assertIsNone(smoke.installer_field_corners(30, 30, bytes(30 * 30 * 4), [-1, 0, 20, 20]))

    def test_long_selected_path_accepts_native_highlight_but_keeps_collapsed_panel_gate(self):
        width, height = 120, 50
        left, top, right, bottom = bounds = [10, 10, 110, 33]
        radius = 7
        background, panel = bytes.fromhex("16151000"), bytes.fromhex("21201900")
        highlight = bytes.fromhex("d4780000")
        pixels = bytearray(background * width * height)
        for y in range(top, bottom):
            for x in range(left, right):
                cx = max(left + radius, min(x + 0.5, right - radius))
                cy = max(top + radius, min(y + 0.5, bottom - radius))
                if (x + 0.5 - cx) ** 2 + (y + 0.5 - cy) ** 2 <= radius ** 2:
                    offset = (y * width + x) * 4
                    pixels[offset:offset + 4] = panel
        normal = bytes(pixels)
        # The observed native long path reaches the right sample. Selected text
        # and a caret can occupy all of that tiny sample, not just solid blue.
        middle = (top + bottom) // 2
        for y in range(middle - 4, middle + 4):
            for x in range(left + 8, right - 2):
                offset = (y * width + x) * 4
                pixels[offset:offset + 4] = highlight
            for x, colour in ((right - 4, bytes.fromhex("d4909000")),
                              (right - 3, bytes.fromhex("2b87ff00"))):
                offset = (y * width + x) * 4
                pixels[offset:offset + 4] = colour
        for y in range(middle - 1, middle + 1):
            for x in range(left + 14, left + 20):
                offset = (y * width + x) * 4
                pixels[offset:offset + 4] = bytes.fromhex("ffffff00")
        selection = {"start": 0, "end": 57, "focused": True, "highlightBgr": list(highlight[:3])}

        def probe(data, state=selection, colour=highlight[:3]):
            return {"selection": state,
                    "pixels": smoke.installer_control_pixels(width, height, data, bounds, highlight_colour=colour),
                    "roundedCorners": smoke.installer_field_corners(width, height, data, bounds)}

        selected = probe(pixels)
        self.assertEqual(selected["roundedCorners"]["cornerBackgroundFractions"], [1] * 4)
        self.assertEqual(selected["roundedCorners"]["sidePanelFractions"], [1, 0])
        self.assertGreaterEqual(selected["pixels"]["textPixels"], 8)
        self.assertTrue(smoke.installer_field_background_visible(selected, selected=True))
        self.assertFalse(smoke.installer_field_background_visible(selected))
        for state in ({**selection, "focused": False}, {**selection, "end": 0}, None):
            self.assertFalse(smoke.installer_field_background_visible(probe(pixels, state), selected=True))
        self.assertFalse(smoke.installer_field_background_visible(probe(pixels, colour=b"\x00\xff\x00"), selected=True))
        for covered in (background, panel, bytes.fromhex("ffffff00")):
            self.assertFalse(smoke.installer_field_background_visible(probe(covered * width * height), selected=True))
        collapsed = probe(normal, {**selection, "start": 0, "end": 0})
        self.assertTrue(smoke.installer_field_background_visible(collapsed))
        self.assertFalse(smoke.installer_field_background_visible(collapsed, selected=True))

    def test_edit_selection_reads_native_range_focus_and_system_highlight(self):
        native = object.__new__(smoke.Native)

        def send(handle, message, start, end):
            self.assertEqual((handle, message), (57, 0x00B0))
            ctypes.cast(start, ctypes.POINTER(wintypes.DWORD)).contents.value = 0
            ctypes.cast(end, ctypes.POINTER(wintypes.DWORD)).contents.value = 57

        native.send = send
        native.user = SimpleNamespace(GetSysColor=Mock(return_value=0xD47800))
        native.input_state = Mock(return_value={"focusHwnd": 57})
        self.assertEqual(native.edit_selection(55, 57),
                         {"start": 0, "end": 57, "focused": True, "highlightBgr": [212, 120, 0]})
        native.user.GetSysColor.assert_called_once_with(13)
        native.input_state.assert_called_once_with(55)
        native.input_state.return_value = {"focusHwnd": 99}
        self.assertFalse(native.edit_selection(55, 57)["focused"])

    def test_message_footer_probe_rejects_a_white_panel_but_accepts_small_button_text(self):
        for scale in (1, 2):
            with self.subTest(scale=scale):
                width, height = 416 * scale, 149 * scale
                pixels = bytearray(bytes.fromhex("16151000") * width * height)
                # A few glyphs may be pale; the broad footer behind them may not.
                for y in range(height - 25 * scale, height - 20 * scale):
                    for x in range(width - 60 * scale, width - 40 * scale):
                        offset = (y * width + x) * 4
                        pixels[offset:offset + 4] = bytes.fromhex("ecf3f100")
                normal = smoke.message_footer_pixels(width, height, pixels, 96 * scale)
                self.assertGreater(normal["samplePixels"], 500)
                self.assertLess(normal["paleFraction"], 0.08)
                for y in range(height - 42 * scale, height - 3 * scale):
                    start, end = (y * width + 3 * scale) * 4, ((y + 1) * width - 3 * scale) * 4
                    pixels[start:end] = bytes.fromhex("f0f0f000") * ((end - start) // 4)
                white = smoke.message_footer_pixels(width, height, pixels, 96 * scale)
                self.assertGreater(white["paleFraction"], 0.9)

    def test_failure_capture_never_inspects_an_unregistered_browser(self):
        native = SimpleNamespace(output=Path("diagnostics"), report={}, failure_pids=set(),
            verified_browser_windows={200},
            windows=Mock(return_value=[100, 200]), marker=lambda window: self.marker if window == 200 else None,
            text=Mock(return_value="Chrome_WidgetWin_1"), controls=Mock(return_value=[]),
            window_state=Mock(return_value={"outer": [0, 0, 1024, 720], "iconic": False}),
            capture=Mock(return_value={"file": "registered-window.png"}))
        process = SimpleNamespace(pid=1234, poll=lambda: None)
        smoke.Native.failure(native, process, "Desktop", browser=True)
        self.assertEqual(native.controls.call_args_list[0].args, (200,))
        native.controls.assert_called_once()
        self.assertEqual(native.capture.call_args.args[0], 200)
        self.assertIs(native.capture.call_args.kwargs["focus"], False)
        self.assertEqual(len(native.report["failureDiagnostics"][0]["windows"]), 1)

    def test_failure_retains_geometry_when_the_owned_window_is_offscreen(self):
        native = SimpleNamespace(output=Path("diagnostics"), report={}, failure_pids=set(),
            verified_browser_windows={200},
            windows=Mock(return_value=[200]), marker=lambda _: self.marker,
            text=Mock(return_value="Chrome_WidgetWin_1"), controls=Mock(return_value=[]),
            window_state=Mock(return_value={"outer": [-32000, -32000, -31800, -31900], "iconic": True}),
            capture=Mock(side_effect=AssertionError("Window is outside the visible desktop")))
        smoke.Native.failure(native, SimpleNamespace(pid=1234, poll=lambda: None), "Desktop", browser=True)
        row = native.report["failureDiagnostics"][0]["windows"][0]
        self.assertEqual(row["outer"], [-32000, -32000, -31800, -31900])
        self.assertTrue(row["iconic"])
        self.assertEqual(row["captureError"], "AssertionError")
        self.assertEqual(row["captureMessage"], "Window is outside the visible desktop")

    def test_failure_saves_blank_owned_surface_for_diagnosis(self):
        native = smoke.Native.__new__(smoke.Native)
        native.report, native.failure_pids = {}, set()
        native.windows = Mock(return_value=[55])
        native.marker = lambda _: self.marker
        native.text = lambda *_, **__: smoke.NATIVE_HOST_CLASS
        native.controls = lambda _: []
        native.input_state = lambda _: {}
        native.window_state = lambda _: {"outer": [0, 0, 100, 100], "windowPlacement": {"showCmd": 1}}

        def rectangle(_, address):
            value = ctypes.cast(address, ctypes.POINTER(wintypes.RECT)).contents
            value.left, value.top, value.right, value.bottom = 0, 0, 100, 100
            return True

        def bitmap(_screen, _bitmap, _start, height, pixels, _info, _usage):
            pixels.raw = bytes.fromhex("16151000") * 100 * height
            return height

        native.user = SimpleNamespace(GetWindowRect=rectangle, GetSystemMetrics=lambda _: 100,
            GetDC=Mock(return_value=1), ReleaseDC=Mock(return_value=1), GetDlgItem=Mock(return_value=0),
            GetClientRect=rectangle, ClientToScreen=Mock(return_value=True), GetDpiForWindow=lambda _: 96,
            GetWindowLongPtrW=lambda *_: 0x160F0000)
        native.gdi = SimpleNamespace(CreateCompatibleDC=Mock(return_value=2),
            CreateCompatibleBitmap=Mock(return_value=3), SelectObject=Mock(return_value=4),
            BitBlt=Mock(return_value=True), GetDIBits=bitmap, DeleteObject=Mock(), DeleteDC=Mock())
        with tempfile.TemporaryDirectory() as temporary:
            native.output = Path(temporary)
            native.failure(SimpleNamespace(pid=1234, poll=lambda: None), "Desktop", browser=True)
            row = native.report["failureDiagnostics"][0]["windows"][0]
            self.assertEqual(row["blueChannelValues"], 1)
            self.assertNotIn("captureError", row)
            self.assertTrue((native.output / row["file"]).read_bytes().startswith(b"\x89PNG"))

    def test_window_placement_uses_desktop_abi_and_preserves_normal_bounds(self):
        self.assertEqual(ctypes.sizeof(smoke.WindowPlacement), 44)

        def rectangle(_, address):
            rect = ctypes.cast(address, ctypes.POINTER(wintypes.RECT)).contents
            rect.left, rect.top, rect.right, rect.bottom = -32000, -32000, -31800, -31900
            return True

        def placement(_, address):
            value = ctypes.cast(address, ctypes.POINTER(smoke.WindowPlacement)).contents
            self.assertEqual(value.length, 44)
            value.showCmd, value.flags = 2, 0
            value.ptMinPosition[:] = (-32000, -32000)
            value.ptMaxPosition[:] = (-1, -1)
            value.rcNormalPosition[:] = (10, 20, 1034, 740)
            return True

        native = SimpleNamespace(user=SimpleNamespace(
            GetWindowRect=rectangle, GetWindowPlacement=placement, IsIconic=lambda _: True,
            IsZoomed=lambda _: False, IsWindowVisible=lambda _: True, GetWindowLongPtrW=lambda *_: 0x160F0000),
            input_state=lambda _: {})
        state = smoke.Native.window_state(native, 55)
        self.assertEqual(state["windowPlacement"]["normalRect"], [10, 20, 1034, 740])
        self.assertEqual(state["windowPlacement"]["showCmd"], 2)
        self.assertEqual(state["outer"], [-32000, -32000, -31800, -31900])
        self.assertTrue(state["iconic"])
        self.assertTrue(state["visible"])
        native.user.GetWindowPlacement = lambda *_: False
        self.assertIsNone(smoke.Native.window_state(native, 55)["windowPlacement"])

    def test_restore_requires_normal_visible_and_usable_geometry(self):
        state = {"outer": [0, 0, 1024, 720], "visible": True, "iconic": False, "zoomed": False}
        self.assertTrue(smoke.usable_restored_window(state, (1024, 720)))
        for update in ({"iconic": True}, {"zoomed": True}, {"visible": False},
                       {"outer": [-32000, -32000, -31800, -31900]}, {"outer": None},
                       {"outer": [0, 0, 1024, 100]}, {"outer": [800, 0, 1824, 720]}):
            with self.subTest(update=update):
                self.assertFalse(smoke.usable_restored_window({**state, **update}, (1024, 720)))

    def test_frontend_readiness_requires_page_open_and_actual_classic_attachment(self):
        ready = {"pageOpened": True, "attached": True, "customChrome": False, "shellKind": "classic"}
        self.assertTrue(smoke.frontend_ready({"windowState": ready}))
        self.assertFalse(smoke.frontend_ready({}))
        self.assertFalse(smoke.frontend_ready({"windowState": None}))
        for field in ("pageOpened", "attached"):
            for incomplete in (False, None, 1, "true"):
                with self.subTest(field=field, incomplete=incomplete):
                    self.assertFalse(smoke.frontend_ready({"windowState": {**ready, field: incomplete}}))
        for field, invalid in (("customChrome", (True, None, 0, "false")), ("shellKind", (None, "native", "browser"))):
            for value in invalid:
                with self.subTest(field=field, value=value):
                    self.assertFalse(smoke.frontend_ready({"windowState": {**ready, field: value}}))

    def test_rendered_main_pixels_reject_blank_surface_and_static_shell(self):
        width, height = 1024, 720
        pixels = bytearray(bytes.fromhex("16151000") * width * height)
        self.assertFalse(smoke.rendered_main_content(smoke.native_content_pixels(width, height, pixels)))
        # A colourful native/static caption and sidebar do not prove #view rendered.
        for y in range(0, 100):
            for x in range(0, width):
                offset = (y * width + x) * 4
                pixels[offset:offset + 3] = bytes((x % 256, y % 256, (x + y) % 256))
        for y in range(100, height):
            for x in range(0, 184):
                offset = (y * width + x) * 4
                pixels[offset:offset + 3] = bytes((x % 256, y % 256, (x + y) % 256))
        self.assertGreater(len(set(pixels[::4])), 5)
        self.assertFalse(smoke.rendered_main_content(smoke.native_content_pixels(width, height, pixels)))
        # Home-view text and a small detailed hero region provide rendered content.
        for y in range(150, 160):
            start = (y * width + 260) * 4
            pixels[start:start + 40 * 4] = bytes.fromhex("ecf3f100") * 40
        for y in range(250, 280):
            for x in range(260, 520):
                offset = (y * width + x) * 4
                pixels[offset:offset + 3] = bytes((x % 256, y % 256, (x + y) % 256))
        content = smoke.native_content_pixels(width, height, pixels)
        self.assertTrue(smoke.rendered_main_content(content), content)
        self.assertFalse(smoke.rendered_main_content(smoke.native_content_pixels(
            width, height, bytes.fromhex("ffffff00") * width * height)))

    def test_dark_host_pixel_probe_rejects_browser_caption_and_translate_popup(self):
        for dpi in (96, 192):
            scale, width, height = dpi // 96, 1024 * (dpi // 96), 120 * (dpi // 96)
            dark = bytes.fromhex("19181200") * width * height
            native = smoke.native_header_pixels(width, height, dark, dpi)
            self.assertEqual(native["topDarkFraction"], 1)
            self.assertEqual(native["upperRightPaleFraction"], 0)
            caption = bytearray(dark)
            caption[:width * 30 * scale * 4] = bytes.fromhex("f0e0d000") * width * 30 * scale
            self.assertLess(smoke.native_header_pixels(width, height, caption, dpi)["topDarkFraction"], 0.9)
            popup = bytearray(dark)
            for y in range(30 * scale, 110 * scale):
                start = (y * width + width - 200 * scale) * 4
                popup[start:start + 180 * scale * 4] = bytes.fromhex("ffffff00") * 180 * scale
            self.assertGreater(smoke.native_header_pixels(width, height, popup, dpi)["upperRightPaleFraction"], 0.1)

    def test_classic_header_allows_its_real_caption_but_rejects_content_overlays(self):
        width, height = 1024, 180
        pixels = bytearray(bytes.fromhex("19181200") * width * height)
        # Actual classic frame: renderer starts at y=31; a normal notification
        # has bright text at y=56..72. The former fixed 48px inset sampled it.
        pixels[:width * 31 * 4] = bytes.fromhex("ffffff00") * width * 31
        for y in range(58, 68):
            for x in range(502, 650):
                if x % 4 < 2:
                    offset = (y * width + x) * 4
                    pixels[offset:offset + 4] = bytes.fromhex("ecf3f100")
        viewport = [8, 31, 1016, 180]
        header = smoke.native_header_pixels(width, height, pixels, viewport=viewport)
        self.assertGreaterEqual(header["topDarkFraction"], 0.9)
        self.assertEqual(header["upperRightPaleFraction"], 0)
        for y in range(60, 125):
            start = (y * width + width - 195) * 4
            pixels[start:start + 180 * 4] = bytes.fromhex("ffffff00") * 180
        self.assertGreater(smoke.native_header_pixels(width, height, pixels, viewport=viewport)["upperRightPaleFraction"], 0.5)

    def test_real_mouse_input_has_windows_abi_and_handles_negative_monitor_origin(self):
        pointer_size = ctypes.sizeof(ctypes.c_void_p)
        self.assertEqual(ctypes.sizeof(smoke.MouseInput), 32 if pointer_size == 8 else 24)
        self.assertEqual(ctypes.sizeof(smoke.Input), 40 if pointer_size == 8 else 28)
        self.assertEqual(smoke.Input.payload.offset, pointer_size)
        self.assertEqual(ctypes.sizeof(smoke.GuiThreadInfo), 72 if pointer_size == 8 else 48)
        bounds = (-1920, -200, 3840, 1280)
        events = smoke.mouse_click_inputs(-1500, -100, bounds)
        self.assertEqual([event.type for event in events], [0, 0, 0])
        self.assertEqual([event.mi.dwFlags for event in events], [0xC001, 2, 4])
        # Windows maps normalized input back to the same physical pixel.
        self.assertEqual(events[0].mi.dx * bounds[2] // 65536 + bounds[0], -1500)
        self.assertEqual(events[0].mi.dy * bounds[3] // 65536 + bounds[1], -100)
        with self.assertRaises(AssertionError):
            smoke.mouse_click_inputs(-1921, 0, bounds)

    @staticmethod
    def click_native(kind="Button", combo_style=3):
        native = smoke.Native.__new__(smoke.Native)
        native.owned_pids = {1234}
        native.report = {}
        native.text = lambda handle, **_kwargs: kind if handle == 55 else "#32770"
        native.input_state = Mock(return_value={"rootIsForeground": True})

        def process_id(_, address):
            ctypes.cast(address, ctypes.POINTER(wintypes.DWORD)).contents.value = 1234
            return 100

        def rectangle(_, address):
            rect = ctypes.cast(address, ctypes.POINTER(wintypes.RECT)).contents
            rect.left, rect.top, rect.right, rect.bottom = -1600, 50, -1400, 110
            return True

        def z_order(root, insert_after, *_):
            assert root == 10  # Never change an unrelated window.
            native.topmost = insert_after.value == ctypes.c_void_p(-1).value
            return True

        native.topmost = False
        native.user = SimpleNamespace(
            GetAncestor=Mock(return_value=10), GetWindowThreadProcessId=Mock(side_effect=process_id),
            GetDlgCtrlID=Mock(return_value=1), IsWindowVisible=Mock(return_value=True),
            IsWindowEnabled=Mock(return_value=True), SetForegroundWindow=Mock(return_value=True),
            GetForegroundWindow=Mock(return_value=10), GetWindowRect=Mock(side_effect=rectangle),
            GetWindowLongPtrW=Mock(side_effect=lambda window, index:
                combo_style if window == 55 and index == -16 else 0x8 if native.topmost else 0),
            SetWindowPos=Mock(side_effect=z_order),
            GetSystemMetrics=lambda index: {76: -1920, 77: 0, 78: 3840, 79: 1080}[index],
            WindowFromPoint=Mock(return_value=55), SendInput=Mock(return_value=3))
        return native

    def test_click_injects_one_mouse_pair_into_the_verified_owned_button(self):
        native = self.click_native()
        native.click(55)
        native.user.SendInput.assert_called_once()
        count, events, size = native.user.SendInput.call_args.args
        self.assertEqual(count, 3)
        self.assertEqual(size, ctypes.sizeof(smoke.Input))
        self.assertEqual([event.mi.dwFlags for event in events], [0xC001, 2, 4])
        self.assertEqual(native.report["nativeClicks"][0]["eventsInserted"], 3)
        self.assertTrue(native.report["nativeClicks"][0]["topmostPinned"])

    def test_click_opens_only_a_real_owned_read_only_language_combo(self):
        native = self.click_native("ComboBox")
        native.click(55)
        native.user.SendInput.assert_called_once()
        self.assertEqual(native.report["nativeClicks"][0]["controlClass"], "ComboBox")
        self.assertEqual([event.mi.dwFlags for event in native.user.SendInput.call_args.args[1]], [0xC001, 2, 4])
        for kind, style in (("ComboBox", 1), ("ComboBox", 2), ("Edit", 3), ("ComboLBox", 3), ("ListBox", 3)):
            with self.subTest(kind=kind, style=style):
                native = self.click_native(kind, style)
                with self.assertRaisesRegex(AssertionError, "owned visible enabled"):
                    native.click(55)
                native.user.SendInput.assert_not_called()
                native.user.SetWindowPos.assert_not_called()

    def test_language_combo_rechecks_class_style_and_process_before_physical_input(self):
        for change in ("class", "style", "process", "obscured"):
            with self.subTest(change=change):
                native = self.click_native("ComboBox")

                def activated(_root):
                    if change == "class":
                        native.text = lambda handle, **_kwargs: "Edit" if handle == 55 else "#32770"
                    elif change == "style":
                        native.user.GetWindowLongPtrW.side_effect = lambda window, index: 2 if window == 55 and index == -16 else 8
                    elif change == "process":
                        def replaced(window, pointer):
                            ctypes.cast(pointer, ctypes.POINTER(wintypes.DWORD)).contents.value = 4321 if window == 55 else 1234
                            return 100
                        native.user.GetWindowThreadProcessId.side_effect = replaced
                    else:
                        native.user.WindowFromPoint.return_value = 99
                    return True

                native.user.SetForegroundWindow.side_effect = activated
                with self.assertRaisesRegex(AssertionError, "unobscured foreground hit target"):
                    native.click(55)
                native.user.SendInput.assert_not_called()

    def test_click_rejects_unowned_hidden_and_obscured_targets_without_input(self):
        for condition in ("unowned", "hidden", "disabled-owner", "changed-pid", "obscured"):
            with self.subTest(condition=condition):
                native = self.click_native()
                if condition == "unowned":
                    native.owned_pids.clear()
                elif condition == "hidden":
                    native.user.IsWindowVisible.return_value = False
                elif condition == "disabled-owner":
                    native.user.IsWindowEnabled.side_effect = lambda window: window != 10
                elif condition == "changed-pid":
                    identities = iter([1234, 4321])
                    def changed(_window, pointer):
                        ctypes.cast(pointer, ctypes.POINTER(wintypes.DWORD)).contents.value = next(identities)
                        return 100
                    native.user.GetWindowThreadProcessId.side_effect = changed
                else:
                    native.user.WindowFromPoint.return_value = 99
                with self.assertRaises(AssertionError):
                    native.click(55)
                native.user.SendInput.assert_not_called()
                if condition != "obscured":
                    native.user.SetWindowPos.assert_not_called()
                else:
                    self.assertTrue(all(call.args[0] == 10 for call in native.user.SetWindowPos.call_args_list))

    def test_click_retains_owned_pin_after_async_foreground_change_without_replay(self):
        native = self.click_native()
        def input_queued(*_):
            native.user.GetForegroundWindow.return_value = 99  # Runner console activates asynchronously.
            return 3
        native.user.SendInput.side_effect = input_queued
        native.input_state.side_effect = lambda _: {"rootIsForeground": native.user.GetForegroundWindow() == 10}
        native.click(55)
        self.assertTrue(native.topmost)
        self.assertFalse(native.report["nativeClicks"][0]["after"]["rootIsForeground"])
        native.user.SendInput.assert_called_once()
        self.assertEqual([call.args[1].value for call in native.user.SetWindowPos.call_args_list],
                         [ctypes.c_void_p(-1).value])

    def test_denied_or_ineffective_pin_cannot_inject_mouse_input(self):
        for result in (False, True):
            with self.subTest(api_result=result):
                native = self.click_native()
                native.user.SetWindowPos.side_effect = None
                native.user.SetWindowPos.return_value = result
                with self.assertRaisesRegex(RuntimeError, "input z-order"):
                    native.click(55)
                native.user.SendInput.assert_not_called()

    def test_capture_preserves_pinned_dialog_and_restores_only_its_temporary_lift(self):
        for pinned in (False, True):
            for focus in (False, True):
                for fails in (False, True):
                    with self.subTest(pinned=pinned, focus=focus, fails=fails):
                        native = self.click_native()
                        native.topmost = pinned
                        def pixels(*_args, **_kwargs):
                            self.assertEqual(native.topmost, pinned or focus)
                            if fails:
                                raise AssertionError("Native window bounds are unavailable")
                            return {"file": "owned-dialog.png"}
                        native._capture_pixels = Mock(side_effect=pixels)
                        with patch.object(smoke.time, "sleep"):
                            if fails:
                                with self.assertRaisesRegex(AssertionError, "bounds"):
                                    native.capture(10, Path("owned-dialog.png"), focus=focus)
                            else:
                                native.capture(10, Path("owned-dialog.png"), focus=focus)
                        self.assertEqual(native.topmost, pinned)
                        expected = [ctypes.c_void_p(-1).value, ctypes.c_void_p(-2).value] if focus and not pinned else []
                        self.assertEqual([call.args[1].value for call in native.user.SetWindowPos.call_args_list], expected)
                        if not focus:
                            native.user.SetForegroundWindow.assert_not_called()

    def test_unavailable_foreground_stops_without_injecting_input(self):
        native = self.click_native()
        with patch.object(smoke.Deadline, "wait", side_effect=TimeoutError("cannot activate")):
            with self.assertRaisesRegex(TimeoutError, "cannot activate"):
                native.click(55)
        native.user.SendInput.assert_not_called()
        self.assertIn("after", native.report["nativeClicks"][0])

    def test_partial_mouse_input_releases_pressed_button_without_replaying_click(self):
        native = self.click_native()
        native.user.SendInput.side_effect = [2, 1]
        with self.assertRaisesRegex(RuntimeError, "2 of 3"):
            native.click(55)
        self.assertEqual([call.args[0] for call in native.user.SendInput.call_args_list], [3, 1])
        release = ctypes.cast(native.user.SendInput.call_args.args[1], ctypes.POINTER(smoke.Input)).contents
        self.assertEqual(release.mi.dwFlags, 4)

    def test_checkbox_waits_for_asynchronous_state_without_second_click(self):
        native = SimpleNamespace(send=Mock(side_effect=[0, 0, 1]), click=Mock())
        with patch.object(smoke.time, "sleep"):
            smoke.Native.check(native, 55, True)
        native.click.assert_called_once_with(55)
        self.assertEqual(native.send.call_count, 3)

    def test_keyboard_waits_for_the_clicked_radio_to_receive_focus_without_reclicking(self):
        for virtual_key, expected_flags in ((0x25, [1, 3]), (0x26, [1, 3]),
                                          (0x27, [1, 3]), (0x28, [1, 3]), (0x20, [0, 2])):
            with self.subTest(virtual_key=virtual_key):
                native = self.click_native()
                ready = {"guiThreadAvailable": True, "rootIsForeground": True, "focusHwnd": 55}
                native.input_state.side_effect = [{**ready, "focusHwnd": 99}, ready, ready]
                native.user.SendInput.return_value = 2
                with patch.object(smoke.time, "sleep"):
                    native.key(10, 55, virtual_key)
                native.user.SendInput.assert_called_once()
                count, events, size = native.user.SendInput.call_args.args
                self.assertEqual(count, 2)
                self.assertEqual(size, ctypes.sizeof(smoke.Input))
                self.assertEqual([event.type for event in events], [1, 1])
                self.assertEqual([event.ki.wVk for event in events], [virtual_key, virtual_key])
                self.assertEqual([event.ki.dwFlags for event in events], expected_flags)
                native.user.SetForegroundWindow.assert_not_called()
                self.assertEqual(native.report["installerKeys"][0]["controlHwnd"], 55)

    def test_keyboard_rechecks_ownership_after_focus_arrives_and_never_types_on_timeout(self):
        native = self.click_native()

        def changed(_window):
            native.owned_pids.clear()
            return {"guiThreadAvailable": True, "rootIsForeground": True, "focusHwnd": 55}

        native.input_state.side_effect = changed
        with self.assertRaisesRegex(AssertionError, "owned visible"):
            native.key(10, 55, 0x20)
        native.user.SendInput.assert_not_called()
        native = self.click_native()
        with patch.object(smoke.Deadline, "wait", side_effect=TimeoutError("no focus")), self.assertRaises(TimeoutError):
            native.key(10, 55, 0x20)
        native.user.SendInput.assert_not_called()

    def test_keyboard_accepts_only_real_owned_buttons_and_combo_boxes(self):
        for kind in ("ComboBox", "Edit", "ComboLBox", "Chrome_WidgetWin_1"):
            with self.subTest(kind=kind):
                native = self.click_native()
                native.text = lambda handle, **_kwargs: "#32770" if handle == 10 else kind
                native.input_state.return_value = {"guiThreadAvailable": True, "rootIsForeground": True, "focusHwnd": 55}
                native.user.SendInput.return_value = 2
                if kind == "ComboBox":
                    native.key(10, 55, 0x24)
                    events = native.user.SendInput.call_args.args[1]
                    self.assertEqual([event.ki.dwFlags for event in events], [1, 3])
                else:
                    with self.assertRaisesRegex(AssertionError, "owned visible control"):
                        native.key(10, 55, 0x24)
                    native.user.SendInput.assert_not_called()

    def test_language_popup_resolves_only_the_live_owned_native_list(self):
        def fixture():
            native = object.__new__(smoke.Native)
            native.owned_pids = {1234}
            def pid(_handle, value):
                ctypes.cast(value, ctypes.POINTER(wintypes.DWORD)).contents.value = 1234
            def info(_combo, value):
                result = ctypes.cast(value, ctypes.POINTER(smoke.ComboBoxInfo)).contents
                result.hwndCombo, result.hwndList = 55, 77
                return True
            native.user = SimpleNamespace(GetWindowThreadProcessId=Mock(side_effect=pid),
                GetAncestor=Mock(return_value=10), IsWindowVisible=Mock(return_value=True),
                GetComboBoxInfo=Mock(side_effect=info))
            native.text = Mock(side_effect=lambda handle, **_kwargs: {10: "#32770", 55: "ComboBox", 77: "ComboLBox"}[handle])
            native.send = Mock(return_value=1)
            return native
        native = fixture()
        self.assertEqual(native.combo_popup(10, 55), 77)
        for changed in ("unowned", "closed", "wrong-dialog", "wrong-popup", "hidden"):
            native = fixture()
            if changed == "unowned": native.owned_pids.clear()
            elif changed == "closed": native.send.return_value = 0
            elif changed == "wrong-dialog": native.user.GetAncestor.return_value = 99
            elif changed == "wrong-popup": native.text.side_effect = lambda handle, **_kwargs: {10: "#32770", 55: "ComboBox", 77: "ListBox"}[handle]
            else: native.user.IsWindowVisible.side_effect = lambda handle: handle != 77
            with self.subTest(changed=changed), self.assertRaises(AssertionError):
                native.combo_popup(10, 55)
    def test_partial_keyboard_input_only_releases_the_inserted_key(self):
        for virtual_key, release_flags in ((0x28, 3), (0x20, 2)):
            with self.subTest(virtual_key=virtual_key):
                native = self.click_native()
                native.input_state.return_value = {"guiThreadAvailable": True, "rootIsForeground": True, "focusHwnd": 55}
                native.user.SendInput.side_effect = [1, 1]
                with self.assertRaisesRegex(RuntimeError, "not fully inserted"):
                    native.key(10, 55, virtual_key)
                self.assertEqual([call.args[0] for call in native.user.SendInput.call_args_list], [2, 1])
                release = ctypes.cast(native.user.SendInput.call_args.args[1], ctypes.POINTER(smoke.Input)).contents
                self.assertEqual((release.type, release.ki.wVk, release.ki.dwFlags), (1, virtual_key, release_flags))


class FullUninstallFixtureSafetyTests(unittest.TestCase):
    def test_credential_enumeration_is_scoped_and_frees_native_memory_on_rejection(self):
        from launcher.skin_identity import _Credential
        pointer = ctypes.POINTER(_Credential)
        record = _Credential()
        record.Type = 1
        record.TargetName = "BlockHarbor/SharedSkin/v1/" + "a" * 64 + "/bhfixture"
        records = (pointer * 1)(ctypes.pointer(record))

        def enumerate_credentials(pattern, flags, count, result):
            self.assertEqual((pattern, flags), ("BlockHarbor/SharedSkin/v1/*", 0))
            ctypes.cast(count, ctypes.POINTER(ctypes.c_uint32)).contents.value = 1
            ctypes.cast(result, ctypes.POINTER(ctypes.POINTER(pointer)))[0] = ctypes.cast(records, ctypes.POINTER(pointer))
            return 1

        api = SimpleNamespace(CredEnumerateW=Mock(side_effect=enumerate_credentials), CredFree=Mock())
        vault = SimpleNamespace(api=api)
        self.assertEqual(smoke.shared_skin_credential_targets(vault, _Credential), {record.TargetName})
        self.assertEqual(api.CredFree.call_count, 1)
        record.Type = 2
        with self.assertRaisesRegex(RuntimeError, "Unexpected credential"):
            smoke.shared_skin_credential_targets(vault, _Credential)
        self.assertEqual(api.CredFree.call_count, 2)
        self.assertEqual(api.CredEnumerateW.argtypes[-1], ctypes.POINTER(ctypes.POINTER(pointer)))
        api.CredEnumerateW.side_effect = None
        api.CredEnumerateW.return_value = 0
        with patch.object(ctypes, "get_last_error", return_value=1168, create=True):
            self.assertEqual(smoke.shared_skin_credential_targets(vault, _Credential), set())
        with patch.object(ctypes, "get_last_error", return_value=5, create=True), self.assertRaises(RuntimeError):
            smoke.shared_skin_credential_targets(vault, _Credential)
        self.assertEqual(api.CredFree.call_count, 2)

    def fixture(self, temporary):
        folder = Path(temporary) / "BlockHarbor"
        folder.mkdir()
        marker, content = "owned.fixture", b"fixture ownership"
        (folder / marker).write_bytes(content)
        return folder, marker, content, smoke.full_uninstall_root_stamp(folder)

    def test_exact_owned_root_is_read_only_and_accepted(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder, marker, content, stamp = self.fixture(temporary)
            smoke.require_owned_full_uninstall_root(folder, marker, content, stamp)
            self.assertEqual((folder / marker).read_bytes(), content)
            self.assertEqual(list(folder.iterdir()), [folder / marker])

    def test_extra_user_data_and_changed_marker_are_rejected_without_deletion(self):
        for change in ("extra-data", "marker-content", "marker-hardlink", "replaced-root"):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as temporary:
                folder, marker, content, stamp = self.fixture(temporary)
                if change == "extra-data":
                    (folder / "personal-world").write_bytes(b"keep")
                elif change == "marker-content":
                    (folder / marker).write_bytes(b"unexpected data")
                elif change == "marker-hardlink":
                    (Path(temporary) / "other-marker").hardlink_to(folder / marker)
                else:
                    folder.rename(Path(temporary) / "original")
                    folder.mkdir()
                    (folder / marker).write_bytes(content)
                with self.assertRaises(RuntimeError):
                    smoke.require_owned_full_uninstall_root(folder, marker, content, stamp)
                self.assertTrue((folder / marker).is_file())
                if change == "extra-data":
                    self.assertEqual((folder / "personal-world").read_bytes(), b"keep")

    def test_root_and_marker_symlinks_are_rejected_without_touching_the_target(self):
        for link_root in (True, False):
            with self.subTest(root=link_root), tempfile.TemporaryDirectory() as temporary:
                folder, marker, content, stamp = self.fixture(temporary)
                target = Path(temporary) / "original"
                try:
                    if link_root:
                        folder.rename(target)
                        folder.symlink_to(target, target_is_directory=True)
                    else:
                        (folder / marker).rename(target)
                        (folder / marker).symlink_to(target)
                except OSError as error:
                    self.skipTest("Creating symlinks is unavailable: " + type(error).__name__)
                with self.assertRaises(RuntimeError):
                    smoke.require_owned_full_uninstall_root(folder, marker, content, stamp)
                self.assertEqual((target / marker if link_root else target).read_bytes(), content)

    def test_native_text_measurement_uses_selected_font_and_releases_dc(self):
        native = smoke.Native.__new__(smoke.Native)
        native.text = Mock(side_effect=lambda _handle, kind=False: "Static" if kind else "Full removal\nAccounts preserved")
        native.send = Mock(return_value=77)

        def rectangle(_handle, pointer):
            bounds = ctypes.cast(pointer, ctypes.POINTER(wintypes.RECT)).contents
            bounds.left, bounds.top, bounds.right, bounds.bottom = 0, 0, 300, 90
            return True

        def measure(_dc, text, length, pointer, flags):
            self.assertEqual((length, flags), (-1, 0xC10))
            self.assertIn("Accounts preserved", text)
            bounds = ctypes.cast(pointer, ctypes.POINTER(wintypes.RECT)).contents
            self.assertEqual((bounds.right, bounds.bottom), (300, 0))
            bounds.bottom = 45
            return 45

        native.user = SimpleNamespace(IsWindowVisible=Mock(return_value=True),
            GetClientRect=Mock(side_effect=rectangle), GetWindowRect=Mock(side_effect=rectangle),
            GetDlgCtrlID=Mock(return_value=1006), GetDC=Mock(return_value=12),
            DrawTextW=Mock(side_effect=measure), ReleaseDC=Mock())
        native.gdi = SimpleNamespace(SelectObject=Mock(return_value=88))
        result = native.text_fit(55)
        self.assertEqual(result["required"], [300, 45])
        self.assertEqual(result["client"], [300, 90])
        self.assertEqual([call.args for call in native.gdi.SelectObject.call_args_list], [(12, 77), (12, 88)])
        native.user.ReleaseDC.assert_called_once_with(55, 12)
        native.gdi.SelectObject.reset_mock(return_value=True)
        native.gdi.SelectObject.return_value = 0
        native.user.DrawTextW.reset_mock()
        result = native.text_fit(55)
        self.assertIsNone(result["required"])
        self.assertIn("measurementUnavailable", result)
        native.user.DrawTextW.assert_not_called()
        self.assertEqual(native.user.ReleaseDC.call_count, 2)


class NativePreviewRecoveryTests(unittest.TestCase):
    welcome = "Welcome preview body"
    directory = "Directory preview body"

    def fixture(self):
        native = NativeSmokeHelpersTests.click_native()
        state = {"page": "welcome", "owner": 1234, "windows": [10], "body": 88,
                 "bodyText": self.welcome, "button": 55, "nextEnabled": True,
                 "ownerEnabled": True, "exit": None, "lostFocus": True,
                 "persistent": False, "activations": 0, "inputs": 0}
        native.windows = Mock(side_effect=lambda _process: list(state["windows"]))
        native.control = Mock(side_effect=lambda window, text:
            state["body"] if window == 10 and text == self.welcome and state["page"] == "welcome"
            else 89 if window == 10 and text == self.directory and state["page"] == "directory" else None)
        native.text = lambda handle, kind=False: (
            "#32770" if handle == 10 else "Button" if handle == 55 else "Static"
        ) if kind else state["bodyText"] if handle == 88 else "Next"
        native.user.GetDlgItem = Mock(side_effect=lambda window, control: state["button"])
        native.user.IsWindowEnabled.side_effect = lambda handle: state["nextEnabled"] if handle == 55 else state["ownerEnabled"]

        def process_id(_handle, pointer):
            ctypes.cast(pointer, ctypes.POINTER(wintypes.DWORD)).contents.value = state["owner"]
            return 100

        native.user.GetWindowThreadProcessId.side_effect = process_id
        native.input_state.side_effect = lambda _window: {
            "foregroundHwnd": native.user.GetForegroundWindow(),
            "rootIsForeground": native.user.GetForegroundWindow() == 10,
        }

        def activate(_root):
            state["activations"] += 1
            native.user.GetForegroundWindow.return_value = 10
            if state["activations"] > 1:
                if "pageOnReactivation" in state:
                    state["page"] = state["pageOnReactivation"]
                state.update(state.get("afterReactivation", {}))
            return True

        native.user.SetForegroundWindow.side_effect = activate

        def input_queued(*_args):
            state["inputs"] += 1
            if state["inputs"] == 1:
                native.user.GetForegroundWindow.return_value = 99 if state["lostFocus"] else 10
                state.update(state.get("afterFirstInput", {}))
            elif state["persistent"]:
                native.user.GetForegroundWindow.return_value = 99
            else:
                state["page"] = "directory"
                state.update(state.get("afterRetryInput", {}))
            return 3

        native.user.SendInput.side_effect = input_queued
        process = SimpleNamespace(pid=1234, poll=lambda: state["exit"])

        def failed(_process, stage):
            native.report.setdefault("failureDiagnostics", []).append({"stage": stage, "page": state["page"]})

        native.failure = Mock(side_effect=failed)
        waits = []

        def wait(predicate, description, seconds=20):
            waits.append(description)
            found = predicate()
            if found:
                return found
            if len(waits) == 1:
                state.update(state.get("afterFirstTimeout", {}))
                if "foregroundAfterTimeout" in state:
                    native.user.GetForegroundWindow.return_value = state["foregroundAfterTimeout"]
            raise TimeoutError(description)

        timer = SimpleNamespace(wait=Mock(side_effect=wait))
        return native, state, process, timer

    def advance(self, native, process, timer):
        return smoke.preview_welcome_next(native, process, timer, 10, self.welcome, self.directory, "fr")

    def test_lost_focus_retries_one_real_click_and_keeps_the_first_failure_evidence(self):
        native, _state, process, timer = self.fixture()
        self.assertEqual(self.advance(native, process, timer), 10)
        self.assertEqual(native.user.SendInput.call_count, 2)
        self.assertEqual(timer.wait.call_count, 2)
        for call in native.user.SendInput.call_args_list:
            count, events, size = call.args
            self.assertEqual((count, size), (3, ctypes.sizeof(smoke.Input)))
            self.assertEqual([event.mi.dwFlags for event in events], [0xC001, 2, 4])
        self.assertEqual(native.report["failureDiagnostics"], [
            {"stage": "Waiting for native page: " + self.directory, "page": "welcome"}])
        recovery = native.report["previewWelcomeRecoveries"][0]
        self.assertTrue(recovery["firstDestinationTimedOut"])
        self.assertTrue(recovery["retryInputSent"])
        self.assertEqual(recovery["outcome"], "destination-after-retry")
        self.assertEqual((recovery["sourcePage"], recovery["destinationPage"]), ("WelcomeBody", "DirectoryBody"))

    def test_an_observed_destination_never_gets_an_extra_click(self):
        for when in ("afterFirstInput", "afterFirstTimeout"):
            with self.subTest(when=when):
                native, state, process, timer = self.fixture()
                state[when] = {"page": "directory"}
                self.assertEqual(self.advance(native, process, timer), 10)
                native.user.SendInput.assert_called_once()
                self.assertEqual(timer.wait.call_count, 1)
                if when == "afterFirstTimeout":
                    recovery = native.report["previewWelcomeRecoveries"][0]
                    self.assertFalse(recovery["retryInputSent"])
                    self.assertEqual(recovery["outcome"], "destination-after-timeout")
                else:
                    self.assertNotIn("previewWelcomeRecoveries", native.report)

    def test_recovery_requires_the_same_owned_enabled_welcome_and_both_focus_observations(self):
        cases = {
            "process-ended": {"afterFirstInput": {"exit": 0}},
            "window-gone": {"afterFirstInput": {"windows": []}},
            "window-replaced": {"afterFirstInput": {"windows": [11]}},
            "owned-modal": {"afterFirstInput": {"windows": [10, 20]}},
            "owner-replaced": {"afterFirstInput": {"owner": 4321}},
            "owner-disabled": {"afterFirstInput": {"ownerEnabled": False}},
            "source-page-changed": {"afterFirstInput": {"page": "privacy"}},
            "source-control-replaced": {"afterFirstInput": {"body": 89}},
            "source-caption-changed": {"afterFirstInput": {"bodyText": "Different welcome text"}},
            "next-replaced": {"afterFirstInput": {"button": 66}},
            "next-disabled": {"afterFirstInput": {"nextEnabled": False}},
            "focused-timeout": {"lostFocus": False},
            "unrecorded-focus-loss": {"lostFocus": False, "foregroundAfterTimeout": 99},
            "focus-already-restored": {"foregroundAfterTimeout": 10},
        }
        for condition, values in cases.items():
            with self.subTest(condition=condition):
                native, state, process, timer = self.fixture()
                state.update(values)
                with self.assertRaises(TimeoutError):
                    self.advance(native, process, timer)
                native.user.SendInput.assert_called_once()
                self.assertEqual(timer.wait.call_count, 1)
                recovery = native.report["previewWelcomeRecoveries"][0]
                self.assertFalse(recovery["retryInputSent"])
                self.assertEqual(recovery["outcome"], "not-retried")

    def test_delayed_first_click_during_reactivation_does_not_double_advance(self):
        for reached in ("directory", "privacy"):
            with self.subTest(reached=reached):
                native, state, process, timer = self.fixture()
                state["pageOnReactivation"] = reached
                if reached == "directory":
                    self.assertEqual(self.advance(native, process, timer), 10)
                else:
                    with self.assertRaises(TimeoutError):
                        self.advance(native, process, timer)
                native.user.SendInput.assert_called_once()
                self.assertEqual(state["activations"], 2)
                self.assertEqual(len(native.report["nativeClicks"]), 2)
                self.assertNotIn("eventsInserted", native.report["nativeClicks"][1])
                recovery = native.report["previewWelcomeRecoveries"][0]
                self.assertFalse(recovery["retryInputSent"])
                self.assertEqual(recovery["outcome"], "destination-before-retry-input" if reached == "directory"
                                 else "source-changed-before-retry-input")

    def test_directory_text_does_not_validate_a_dead_replaced_or_modal_dialog(self):
        invalid = {
            "process-ended": {"exit": 0},
            "modal": {"windows": [10, 20], "ownerEnabled": False},
            "replaced-owner": {"owner": 4321},
            "replaced-window": {"windows": [11]},
        }
        for timing in ("afterFirstTimeout", "afterReactivation"):
            for condition, changed in invalid.items():
                with self.subTest(timing=timing, condition=condition):
                    native, state, process, timer = self.fixture()
                    state[timing] = {"page": "directory", **changed}
                    # A replaced PID can be rejected by Native.click's own
                    # ownership guard before the transition callback runs.
                    with self.assertRaises((TimeoutError, AssertionError)):
                        self.advance(native, process, timer)
                    native.user.SendInput.assert_called_once()
                    self.assertEqual(timer.wait.call_count, 1)
                    recovery = native.report["previewWelcomeRecoveries"][0]
                    self.assertFalse(recovery["retryInputSent"])
                    self.assertNotIn(recovery["outcome"], {"destination-after-timeout",
                                                         "destination-before-retry-input", "destination-after-retry"})

    def test_a_second_timeout_still_fails_without_a_third_click(self):
        native, state, process, timer = self.fixture()
        state["persistent"] = True
        with self.assertRaises(TimeoutError):
            self.advance(native, process, timer)
        self.assertEqual(native.user.SendInput.call_count, 2)
        self.assertEqual(timer.wait.call_count, 2)
        self.assertEqual(native.report["failureDiagnostics"][0]["page"], "welcome")
        recovery = native.report["previewWelcomeRecoveries"][0]
        self.assertTrue(recovery["retryInputSent"])
        self.assertEqual(recovery["outcome"], "retry-destination-failed")

    def test_retry_destination_is_revalidated_after_the_page_wait_succeeds(self):
        for condition, changed in {
            "process-ended": {"exit": 0},
            "modal": {"windows": [10, 20], "ownerEnabled": False},
            "replaced-owner": {"owner": 4321},
        }.items():
            with self.subTest(condition=condition):
                native, state, process, timer = self.fixture()
                state["afterRetryInput"] = changed
                with self.assertRaisesRegex(AssertionError, "original live dialog"):
                    self.advance(native, process, timer)
                self.assertEqual(native.user.SendInput.call_count, 2)
                self.assertEqual(timer.wait.call_count, 2)
                recovery = native.report["previewWelcomeRecoveries"][0]
                self.assertTrue(recovery["retryInputSent"])
                self.assertEqual(recovery["outcome"], "retry-destination-failed")


if __name__ == "__main__":
    unittest.main()
