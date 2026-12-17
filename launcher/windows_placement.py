"""Monitor affinity for the registered launcher, its JVMs and Explorer.

Only the monitor centre is persisted, per desktop slot. Never persist an HWND,
accept window identifiers from the browser, or move a game's window twice.
"""

from __future__ import annotations

import ctypes
import os
import threading
import time
from contextlib import contextmanager, suppress
from ctypes import wintypes
from dataclasses import dataclass

from . import sessions
from .window import MonitorInfo, window_bounds


def dismiss_splash():
    """Only notify our own bootstrap. Command-line launches have no overlay."""
    parent = os.getppid()
    if not parent or os.environ.get("BLOCKHARBOR_BOOTSTRAP_PID") != str(parent):
        return
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.OpenEventW.restype = wintypes.HANDLE
    kernel.SetEvent.argtypes = kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    event = kernel.OpenEventW(2, False, fr"Local\BlockHarbor.BootstrapReady.{parent}")
    if event:
        try:
            kernel.SetEvent(event)
        finally:
            kernel.CloseHandle(event)


def centered_bounds(rect, work):
    """Preserve normal window size unless it would exceed the new work area."""
    left, top, right, bottom = work
    width, height = min(right - left, rect[2] - rect[0]), min(bottom - top, rect[3] - rect[1])
    if width <= 0 or height <= 0:
        return None
    return left + (right-left-width)//2, top + (bottom-top-height)//2, width, height


def _coords(rect):
    return rect.left, rect.top, rect.right, rect.bottom


def _monitor_dpi(monitor):
    # The launcher is per-monitor aware inside physical_pixels(). Request the
    # effective scaling of the intended screen, not the Python process default.
    try:
        get_dpi = ctypes.WinDLL("shcore").GetDpiForMonitor
        get_dpi.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.POINTER(wintypes.UINT), ctypes.POINTER(wintypes.UINT)]
        get_dpi.restype = ctypes.c_long
        x, y = wintypes.UINT(), wintypes.UINT()
        if get_dpi(monitor, 0, ctypes.byref(x), ctypes.byref(y)) == 0 and 48 <= x.value <= 768:
            return x.value
    except (AttributeError, OSError):
        pass
    return 96


def _browser_bounds(rect, bounds, dpi, primary_dpi):
    # Chromium's launch switches use DIP. In mixed-DPI desktops keep the edge
    # facing the primary display anchored and scale only the local offset.
    def position(start, end, value):
        edge = end if end <= 0 else start if start >= 0 else 0
        return round(edge * 96 / primary_dpi + (value - edge) * 96 / dpi)

    x, y, w, h = bounds
    return (position(rect[0], rect[2], x), position(rect[1], rect[3], y),
            max(1, round(w * 96 / dpi)), max(1, round(h * 96 / dpi)))


def _point(value):
    centre = value.get("centre")
    if (isinstance(centre, list) and len(centre) == 2
            and all(type(n) is int and -2**31 <= n < 2**31 for n in centre)):
        return tuple(centre)
    return None


@dataclass
class _Game:
    process: object
    destination: int
    hwnd: int = 0
    moved: bool = False


class Placement:
    def __init__(self, frame, path):
        self.frame, self.path = frame, path
        user = self.user = frame.user
        hwnd = wintypes.HWND
        signatures = {
            "GetCursorPos": (wintypes.BOOL, [ctypes.POINTER(wintypes.POINT)]),
            "MonitorFromPoint": (wintypes.HANDLE, [wintypes.POINT, wintypes.DWORD]),
            "IsWindowVisible": (wintypes.BOOL, [hwnd]),
            "GetForegroundWindow": (hwnd, []),
            "GetShellWindow": (hwnd, []),
            "AllowSetForegroundWindow": (wintypes.BOOL, [wintypes.DWORD]),
            "ShowWindowAsync": (wintypes.BOOL, [hwnd, ctypes.c_int]),
        }
        for name, (result, args) in signatures.items():
            proc = getattr(user, name)
            proc.restype, proc.argtypes = result, args
        self.saved = _point(sessions.read_record(path))
        self.games = {}
        self.last_game_monitor = None
        self.next_sample = 0

    @contextmanager
    def physical_pixels(self):
        previous = self.user.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        try:
            yield
        finally:
            if previous:
                self.user.SetThreadDpiAwarenessContext(previous)

    def work_area(self, monitor):
        info = MonitorInfo()
        info.cbSize = ctypes.sizeof(info)
        if monitor and self.user.GetMonitorInfoW(monitor, ctypes.byref(info)):
            return _coords(info.rcWork)
        return None

    def launch_bounds(self):
        """Choose a window before the browser process owns any visible HWND."""
        with self.physical_pixels():
            primary = self.user.MonitorFromPoint(wintypes.POINT(0, 0), 1)
            screen = self.user.MonitorFromPoint(wintypes.POINT(*self.saved), 0) if self.saved else None
            if not screen:
                cursor = wintypes.POINT()
                if self.user.GetCursorPos(ctypes.byref(cursor)):
                    screen = self.user.MonitorFromPoint(cursor, 2)
                screen = screen or primary
            info = MonitorInfo()
            info.cbSize = ctypes.sizeof(info)
            if not screen or not self.user.GetMonitorInfoW(screen, ctypes.byref(info)):
                return None
            dpi = _monitor_dpi(screen)
            rect = _coords(info.rcMonitor)
            physical = window_bounds(rect, _coords(info.rcWork), dpi, opening=True)
            if not physical:
                return None
            primary_dpi = dpi if screen == primary else _monitor_dpi(primary)
            return physical, _browser_bounds(rect, physical, dpi, primary_dpi)

    def remember(self, monitor):
        work = self.work_area(monitor)
        if work:
            point = ((work[0]+work[2])//2, (work[1]+work[3])//2)
            if point != self.saved:
                self.saved = point
                with suppress(OSError, ValueError):
                    sessions.atomic_json(self.path, {"centre": point})

    def move(self, hwnd, destination):
        if not destination or self.user.MonitorFromWindow(hwnd, 2) == destination or self.user.IsIconic(hwnd):
            return
        work, rect = self.work_area(destination), wintypes.RECT()
        if not work or not self.user.GetWindowRect(hwnd, ctypes.byref(rect)):
            return
        bounds = centered_bounds(work if self.user.IsZoomed(hwnd) else _coords(rect), work)
        if bounds:
            # Do not activate the game, change its Z order or block on its UI.
            self.user.SetWindowPos(hwnd, None, *bounds, 0x4014)

    def opening(self):
        if self.saved and self.frame.current():
            with self.physical_pixels():
                # No primary-screen fallback for a disconnected monitor.
                self.move(self.frame.hwnd, self.user.MonitorFromPoint(wintypes.POINT(*self.saved), 0))

    def track(self, process):
        pid = getattr(process, "pid", None)
        if type(pid) is not int or pid <= 0 or not self.frame.current():
            return
        with self.physical_pixels():
            target = self.user.MonitorFromWindow(self.frame.hwnd, 2)
            self.remember(target)
            self.games[pid] = _Game(process, target)

    def owner(self, hwnd):
        pid = wintypes.DWORD()
        self.user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value

    def kind(self, hwnd):
        buf = ctypes.create_unicode_buffer(128)
        self.user.GetClassNameW(hwnd, buf, len(buf))
        return buf.value

    def game_handle(self, pid, game):
        def match(hwnd):
            return (self.user.IsWindowVisible(hwnd) and self.owner(hwnd) == pid
                    and self.kind(hwnd) in ("GLFW30", "LWJGL", "LWJGL_Window"))

        if game.hwnd and match(game.hwnd):
            return game.hwnd
        game.hwnd = 0

        @self.frame.enum_callback
        def find(hwnd, _):
            if match(hwnd):
                game.hwnd = hwnd
                return False
            return True

        self.user.EnumWindows(find, 0)
        return game.hwnd

    def sample(self, parked):
        # Called from the existing 200ms window watcher. Once found, inspect
        # only the known HWND. Revalidate PID and liveness before any move.
        now = time.monotonic()
        if now < self.next_sample:
            return
        self.next_sample = now + (0.25 if self.games else 0.6)
        with self.physical_pixels():
            if not parked and self.frame.current() and not self.user.IsIconic(self.frame.hwnd):
                self.remember(self.user.MonitorFromWindow(self.frame.hwnd, 2))
            for pid, game in list(self.games.items()):
                if game.process.poll() is not None:
                    self.games.pop(pid)
                    continue
                handle = self.game_handle(pid, game)
                if not handle or self.user.IsIconic(handle):
                    continue
                if not game.moved:
                    if game.process.poll() is None and self.owner(handle) == pid:
                        self.move(handle, game.destination)
                        game.moved = True
                    continue
                if len(self.games) == 1 or self.user.GetForegroundWindow() == handle:
                    self.last_game_monitor = self.user.MonitorFromWindow(handle, 2)

    def restore(self, parked):
        target, self.last_game_monitor = self.last_game_monitor, None
        self.games.clear()
        if parked and target and self.frame.current():
            with self.physical_pixels():
                self.move(self.frame.hwnd, target)
                self.remember(target)

    def open_folder(self, folder):
        # Supply both owner and monitor to Explorer. Some Explorer versions
        # reuse an existing window and ignore the requested monitor.
        if not self.frame.current():
            return False
        shell_pid = self.owner(self.user.GetShellWindow())
        if shell_pid:
            self.user.AllowSetForegroundWindow(shell_pid)
        monitor = self.user.MonitorFromWindow(self.frame.hwnd, 2)
        if not _shell_open(self.frame.hwnd, monitor, folder):
            return False
        if shell_pid:
            threading.Thread(target=self._raise_folder, args=(folder, monitor, shell_pid),
                             name="folder-foreground", daemon=True).start()
        return True

    def _raise_folder(self, folder, monitor, shell_pid):
        # Only a single matching Explorer frame is eligible. If ambiguous,
        # or if the user has switched to another app, leave placement to Shell.
        titles = {folder.name.casefold(), str(folder).casefold()}
        title = ctypes.create_unicode_buffer(1024)

        def matching(hwnd):
            return (self.owner(hwnd) == shell_pid and self.kind(hwnd) in ("CabinetWClass", "ExploreWClass")
                    and self.user.GetWindowTextW(hwnd, title, len(title)) and title.value.casefold() in titles)

        handles = []

        @self.frame.enum_callback
        def add(hwnd, _):
            if self.user.IsWindowVisible(hwnd) and matching(hwnd):
                handles.append(hwnd)
            return True

        for _ in range(20):
            time.sleep(.075)
            if not self.frame.current():
                return
            handles.clear()
            self.user.EnumWindows(add, 0)
            if len(handles) == 1:
                hwnd = handles[0]
                if not matching(hwnd) or self.user.GetForegroundWindow() not in (hwnd, self.frame.hwnd):
                    return
                if self.user.IsIconic(hwnd):
                    self.user.ShowWindowAsync(hwnd, 9)
                    continue
                with self.physical_pixels():
                    self.move(hwnd, monitor)
                self.user.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x4003)  # HWND_TOP, async, no resize/move
                self.user.SetForegroundWindow(hwnd)
                return


def _shell_open(owner, monitor, folder):
    class ShellExecuteInfo(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD), ("mask", wintypes.ULONG), ("hwnd", wintypes.HWND),
            ("verb", wintypes.LPCWSTR), ("file", wintypes.LPCWSTR), ("args", wintypes.LPCWSTR),
            ("directory", wintypes.LPCWSTR), ("show", ctypes.c_int), ("instance", wintypes.HINSTANCE),
            ("item", ctypes.c_void_p), ("className", wintypes.LPCWSTR), ("classKey", wintypes.HANDLE),
            ("hotKey", wintypes.DWORD), ("monitor", wintypes.HANDLE), ("process", wintypes.HANDLE),
        ]

    shell = ctypes.WinDLL("shell32", use_last_error=True)
    shell.ShellExecuteExW.argtypes = [ctypes.POINTER(ShellExecuteInfo)]
    shell.ShellExecuteExW.restype = wintypes.BOOL
    request = ShellExecuteInfo()
    request.size = ctypes.sizeof(request)
    request.mask = 0x00200000 | 0x00000400 | 0x00000100  # HMONITOR | NO_UI | NOASYNC
    request.hwnd, request.monitor = owner, monitor
    request.verb, request.file, request.show = "open", str(folder), 1
    return bool(shell.ShellExecuteExW(ctypes.byref(request)))
