"""Exercise the real Windows game re-entry close request with owned child windows."""
import ctypes
from ctypes import wintypes as wt
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from launcher import product, sessions, window, windows_placement

_CLOSE = 0x0010  # WM_CLOSE
_FINISH = 0x8001  # WM_APP + 1, test fixture exit only


def _child(marker, kind):
    """Visible top-level class, no activation, no need for Java or the game's renderer."""
    user = ctypes.WinDLL("user32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetModuleHandleW.argtypes = [wt.LPCWSTR]
    kernel.GetModuleHandleW.restype = wt.HMODULE
    module = kernel.GetModuleHandleW(None)

    class WindowClass(ctypes.Structure):
        _fields_ = [
            ("style", wt.UINT), ("proc", ctypes.c_void_p),
            ("extra", ctypes.c_int), ("window_extra", ctypes.c_int),
            ("instance", wt.HINSTANCE), ("icon", wt.HANDLE),
            ("cursor", wt.HANDLE), ("brush", wt.HANDLE),
            ("menu", wt.LPCWSTR), ("name", wt.LPCWSTR),
        ]

    user.RegisterClassW.argtypes = [ctypes.POINTER(WindowClass)]
    user.RegisterClassW.restype = wt.WORD
    user.CreateWindowExW.argtypes = [
        wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, *([ctypes.c_int] * 4),
        wt.HWND, wt.HANDLE, wt.HINSTANCE, ctypes.c_void_p,
    ]
    user.CreateWindowExW.restype = wt.HWND
    user.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
    user.GetMessageW.restype = ctypes.c_int
    user.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
    user.DispatchMessageW.restype = ctypes.c_ssize_t
    user.DestroyWindow.argtypes = [wt.HWND]
    cls = WindowClass(proc=ctypes.cast(user.DefWindowProcW, ctypes.c_void_p),
                      instance=module, name=kind)
    if not user.RegisterClassW(ctypes.byref(cls)):
        raise ctypes.WinError(ctypes.get_last_error())
    hwnd = user.CreateWindowExW(0x08000080, kind, "BlockHarbor test", 0x90000000,
                                0, 0, 16, 16, None, None, module, None)
    if not hwnd:
        raise ctypes.WinError(ctypes.get_last_error())
    tmp = marker.with_suffix(".tmp")
    tmp.write_text(str(hwnd), encoding="ascii")
    tmp.replace(marker)
    message = wt.MSG()
    while user.GetMessageW(ctypes.byref(message), hwnd, 0, 0) > 0:
        if message.message == _FINISH:
            user.DestroyWindow(hwnd)
            return
        user.DispatchMessageW(ctypes.byref(message))
        if message.message == _CLOSE and message.hWnd == hwnd:
            print("WM_CLOSE", flush=True)
            return
    raise RuntimeError("No close message delivered")


@unittest.skipUnless(sys.platform == "win32", "Real Win32 window and message queue required")
class FriendWindowTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(product, "_identity", product.make_identity("development", "a" * 40)))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.desktop = window.DesktopWindow(self.root)
        self.placement = windows_placement.Placement(window.NativeFrame(), self.root / "monitor.json")
        self.desktop.placement = self.placement

    def child(self, kind="GLFW30"):
        marker = self.root / (kind + ".ready")
        process = subprocess.Popen([sys.executable, "-m", "tests.test_friend_window", "--window", str(marker), kind],
                                   cwd=Path(__file__).resolve().parents[1], text=True,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.addCleanup(self.finish, process, marker)
        deadline = time.monotonic() + 12
        while not marker.exists():
            if process.poll() is not None:
                self.fail(process.communicate()[0])
            if time.monotonic() > deadline:
                self.fail("Timed out creating the controlled Win32 child window")
            time.sleep(.02)
        self.placement.games[process.pid] = windows_placement._Game(process, 0)
        return process, sessions.process_identity(process.pid), int(marker.read_text(encoding="ascii"))

    def finish(self, process, marker):
        if process.poll() is None and marker.exists():
            hwnd = int(marker.read_text(encoding="ascii"))
            if self.placement.owner(hwnd) == process.pid:
                self.placement.user.PostMessageW(hwnd, _FINISH, 0, 0)
        try:
            process.communicate(timeout=3)
        except subprocess.TimeoutExpired:
            process.terminate()  # Only the test's own Python child on a broken fixture.
            process.communicate(timeout=3)
            self.fail("The controlled test window failed to exit")

    def test_revalidated_target_only_receives_normal_close(self):
        other, _, other_window = self.child("LWJGL")
        game, identity, _ = self.child()
        self.placement.games[game.pid].hwnd = other_window  # a stale handle
        close = self.desktop.close_game_for_mods
        self.assertFalse(close(game, dict(identity, pid=other.pid), lambda: True))
        self.assertFalse(close(game, dict(identity, birth=identity["birth"] + "0"), lambda: True))
        self.assertFalse(close(game, identity, lambda: False))
        self.assertIsNone(game.poll())
        self.assertTrue(close(game, identity, lambda: True))
        result = game.communicate(timeout=5)[0].strip()
        self.assertEqual(result, "WM_CLOSE")
        self.assertEqual(game.returncode, 0)
        self.assertFalse(close(game, identity, lambda: True))
        self.assertIsNone(other.poll())

    def test_unrecognized_or_untracked_window_does_not_receive_close(self):
        other, other_id, _ = self.child("BlockHarborTestOther")
        game, identity, _ = self.child("LWJGL_Window")
        self.placement.games.pop(game.pid)
        close = self.desktop.close_game_for_mods
        self.assertFalse(close(other, other_id, lambda: True))
        self.assertFalse(close(game, identity, lambda: True))
        self.assertIsNone(other.poll())
        self.assertIsNone(game.poll())


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--window":
        _child(Path(sys.argv[2]), sys.argv[3])
    else:
        unittest.main()
