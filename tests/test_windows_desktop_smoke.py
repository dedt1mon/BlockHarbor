"""Native smoke ownership, Windows input ABI, capture and private launch URL."""

import ctypes
from ctypes import wintypes
import json
import struct
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import zlib

from tools import smoke_windows_desktop as smoke


class NativeSmokeHelpersTests(unittest.TestCase):
    marker = "a" * 24
    token = "T" * 64

    @staticmethod
    def native(owned=True):
        class User:
            def GetWindowThreadProcessId(self, window, value):
                assert window == 55
                ctypes.cast(value, ctypes.POINTER(wintypes.DWORD)).contents.value = 1234

        class Native:
            owned_pids = {1234} if owned else set()
            user = User()

        return Native()

    def test_real_chromium_app_command_is_scoped_to_owned_window_and_marker(self):
        command = ('"C:\\Program Files\\Browser\\chrome.exe" --user-data-dir="C:\\Temporary profile" '
                   '--app=http://127.0.0.1:54321/?window=' + self.marker + '#' + self.token + ' --no-first-run')
        completed = subprocess.CompletedProcess([], 0, json.dumps(command), "")
        with patch.dict(smoke.os.environ, {"SystemRoot": "C:\\Windows"}), \
                patch.object(smoke.subprocess, "run", return_value=completed) as run:
            self.assertEqual(smoke.owned_app_address(self.native(), 55, self.marker),
                             ("http://127.0.0.1:54321/", self.token))
        args = run.call_args.args[0]
        self.assertIn("ProcessId = 1234", args[-1])
        self.assertNotIn(self.token, repr(args))
        self.assertTrue(run.call_args.kwargs["capture_output"])

    def test_an_unowned_pid_or_mismatched_marker_cannot_supply_an_api_token(self):
        with patch.object(smoke.subprocess, "run") as run:
            with self.assertRaisesRegex(RuntimeError, "not owned"):
                smoke.owned_app_address(self.native(False), 55, self.marker)
            run.assert_not_called()
        for address in ("http://example.com:80/?window=" + self.marker,
                        "http://127.0.0.1:54321/?window=" + "b" * 24):
            completed = subprocess.CompletedProcess([], 0, json.dumps("chrome.exe --app=" + address + "#" + self.token), "")
            with patch.dict(smoke.os.environ, {"SystemRoot": "C:\\Windows"}), \
                    patch.object(smoke.subprocess, "run", return_value=completed):
                with self.assertRaises(RuntimeError) as failure:
                    smoke.owned_app_address(self.native(), 55, self.marker)
                self.assertNotIn(self.token, str(failure.exception))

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

    def test_failure_capture_never_inspects_an_unregistered_browser(self):
        native = SimpleNamespace(output=Path("diagnostics"), report={}, failure_pids=set(),
            windows=Mock(return_value=[100, 200]), marker=lambda window: self.marker if window == 200 else None,
            text=Mock(return_value="Chrome_WidgetWin_1"), controls=Mock(return_value=[]),
            capture=Mock(return_value={"file": "registered-window.png"}))
        process = SimpleNamespace(pid=1234, poll=lambda: None)
        smoke.Native.failure(native, process, "Desktop", browser=True)
        self.assertEqual(native.controls.call_args_list[0].args, (200,))
        native.controls.assert_called_once()
        self.assertEqual(native.capture.call_args.args[0], 200)
        self.assertIs(native.capture.call_args.kwargs["focus"], False)
        self.assertEqual(len(native.report["failureDiagnostics"][0]["windows"]), 1)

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
    def click_native():
        native = smoke.Native.__new__(smoke.Native)
        native.owned_pids = {1234}
        native.report = {}
        native.text = lambda handle, kind=False: "Button" if handle == 55 else "#32770"
        native.input_state = Mock(return_value={"rootIsForeground": True})

        def process_id(_, address):
            ctypes.cast(address, ctypes.POINTER(wintypes.DWORD)).contents.value = 1234
            return 100

        def rectangle(_, address):
            rect = ctypes.cast(address, ctypes.POINTER(wintypes.RECT)).contents
            rect.left, rect.top, rect.right, rect.bottom = -1600, 50, -1400, 110
            return True

        native.user = SimpleNamespace(
            GetAncestor=Mock(return_value=10), GetWindowThreadProcessId=Mock(side_effect=process_id),
            GetDlgCtrlID=Mock(return_value=1), IsWindowVisible=Mock(return_value=True),
            IsWindowEnabled=Mock(return_value=True), SetForegroundWindow=Mock(return_value=True),
            GetForegroundWindow=Mock(return_value=10), GetWindowRect=Mock(side_effect=rectangle),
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

    def test_click_rejects_unowned_hidden_and_obscured_targets_without_input(self):
        for condition in ("unowned", "hidden", "obscured"):
            with self.subTest(condition=condition):
                native = self.click_native()
                if condition == "unowned":
                    native.owned_pids.clear()
                elif condition == "hidden":
                    native.user.IsWindowVisible.return_value = False
                else:
                    native.user.WindowFromPoint.return_value = 99
                with self.assertRaises(AssertionError):
                    native.click(55)
                native.user.SendInput.assert_not_called()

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


if __name__ == "__main__":
    unittest.main()
