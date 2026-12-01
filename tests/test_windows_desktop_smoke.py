"""The native smoke must read its own normal-start URL without exposing a token."""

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


if __name__ == "__main__":
    unittest.main()
