"""Launch the desktop UI and fit the registered Windows app window on first opening."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import secrets
import subprocess
import sys
import threading
import time
import webbrowser
from contextlib import suppress
from ctypes import wintypes
from pathlib import Path

from . import lifecycle, product, window_theme

WIDTH, HEIGHT = 1360, 840
HOST_REGISTRATION_GRACE = 30
RUNTIME_ERROR = ("Не удалось открыть окно BlockHarbor Development. "
                 "Установи или обнови Microsoft WebView2 Runtime (Evergreen) и повтори запуск. "
                 "Переустанавливать браузер не требуется.")
PROJECT = Path(__file__).resolve().parents[1]
WM_SYSCOMMAND = 0x0112
SC_MINIMIZE, SC_MAXIMIZE, SC_RESTORE = 0xF020, 0xF030, 0xF120
# Host windows retain their HICONs. Reuse two handles per season for this process
# lifetime; Windows releases them when the launcher exits.
_WINDOW_ICONS = {}


def host_classes():
    return (product.profile().window_class, "Chrome_WidgetWin_1", "MozillaWindowClass")


class MonitorInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


def window_bounds(rect, work, dpi, *, opening=False, maximized=False):
    """Choose the initial normal frame; leave later and maximized sizing to Windows."""
    if not opening or maximized:
        return None
    left, top, right, bottom = work
    if dpi <= 0 or right <= left or bottom <= top:
        return None
    width = min(right - left, round(WIDTH * dpi / 96))
    height = min(bottom - top, round(HEIGHT * dpi / 96))
    return (
        left + (right - left - width) // 2,
        top + (bottom - top - height) // 2,
        width,
        height,
    )


# Separate browser profiles keep BlockHarbor windows away from a user's
# ordinary tabs, account cookies and sessions. Edge is a last resort only.
BROWSER_PATHS = (
    "Google/Chrome/Application/chrome.exe",
    "BraveSoftware/Brave-Browser/Application/brave.exe",
    "Chromium/Application/chrome.exe",
    "Vivaldi/Application/vivaldi.exe",
    "Microsoft/Edge/Application/msedge.exe",
)


def browser_executables():
    directories = [
        os.getenv(key)
        for key in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")
    ]
    seen = set()
    for name in BROWSER_PATHS:
        for folder in directories:
            if not folder:
                continue
            exe = Path(folder) / name
            try:
                if not exe.is_file():
                    continue
                canonical = str(exe.resolve()).casefold()
            except (OSError, RuntimeError):
                continue
            if canonical not in seen:
                seen.add(canonical)
                yield exe


def browser_executable():
    """Retain a simple preferred-host query for integrations and diagnostics."""
    return next(browser_executables(), None)


def native_host_executable():
    """Use the packaged host only when its installed WebView2 runtime is available."""
    if sys.platform != "win32":
        return None
    executable = PROJECT / "runtime" / "BlockHarborWindow.exe"
    try:
        if not executable.is_file():
            return None
        result = subprocess.run(
            [str(executable), "--check-runtime"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
        )
        return executable if result.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def host_profile(base, executable):
    """Keep the WebView2 host and every browser product in separate profiles."""
    name = executable.name.lower()
    if name == "blockharborwindow.exe":
        return base.with_name("webview2-" + base.name)
    if name == "msedge.exe":
        return base  # Preserve existing isolated Edge installations.
    if name == "firefox.exe":
        return base.with_name("firefox-" + base.name)
    fingerprint = hashlib.sha256(
        str(executable.resolve()).casefold().encode("utf-8")
    ).hexdigest()[:12]
    return base.with_name(executable.stem.lower() + "-" + fingerprint + "-" + base.name)


def _private_profile(path):
    if path.is_symlink() or path.resolve().parent != path.parent:
        raise OSError("Browser profile is redirected")
    path.mkdir(parents=True, exist_ok=True)
    if not path.is_dir() or bool(getattr(path.lstat(), "st_file_attributes", 0) & 0x400):
        raise OSError("Browser profile is redirected")
    return path


class NativeFrame:
    """Win32 calls with pointer-sized handles. Created only for the Windows app host."""

    def __init__(self):
        user = ctypes.WinDLL("user32", use_last_error=True)
        hwnd = wintypes.HWND
        self.enum_callback = ctypes.WINFUNCTYPE(wintypes.BOOL, hwnd, wintypes.LPARAM)
        signatures = {
            "EnumWindows": (wintypes.BOOL, [self.enum_callback, wintypes.LPARAM]),
            "GetWindowTextW": (ctypes.c_int, [hwnd, wintypes.LPWSTR, ctypes.c_int]),
            "GetClassNameW": (ctypes.c_int, [hwnd, wintypes.LPWSTR, ctypes.c_int]),
            "GetWindowThreadProcessId": (
                wintypes.DWORD,
                [hwnd, ctypes.POINTER(wintypes.DWORD)],
            ),
            "GetWindowRect": (wintypes.BOOL, [hwnd, ctypes.POINTER(wintypes.RECT)]),
            "MonitorFromWindow": (wintypes.HANDLE, [hwnd, wintypes.DWORD]),
            "GetMonitorInfoW": (
                wintypes.BOOL,
                [wintypes.HANDLE, ctypes.POINTER(MonitorInfo)],
            ),
            "GetDpiForWindow": (wintypes.UINT, [hwnd]),
            "SetThreadDpiAwarenessContext": (ctypes.c_void_p, [ctypes.c_void_p]),
            "ShowWindow": (wintypes.BOOL, [hwnd, ctypes.c_int]),
            "SetWindowPos": (
                wintypes.BOOL,
                [
                    hwnd,
                    hwnd,
                    ctypes.c_int,
                    ctypes.c_int,
                    ctypes.c_int,
                    ctypes.c_int,
                    wintypes.UINT,
                ],
            ),
            "SetPropW": (wintypes.BOOL, [hwnd, wintypes.LPCWSTR, wintypes.HANDLE]),
            "GetPropW": (wintypes.HANDLE, [hwnd, wintypes.LPCWSTR]),
            "IsIconic": (wintypes.BOOL, [hwnd]),
            "IsZoomed": (wintypes.BOOL, [hwnd]),
            "SetForegroundWindow": (wintypes.BOOL, [hwnd]),
            "GetWindowLongPtrW": (ctypes.c_ssize_t, [hwnd, ctypes.c_int]),
            "SetWindowLongPtrW": (ctypes.c_ssize_t, [hwnd, ctypes.c_int, ctypes.c_ssize_t]),
            "ReleaseCapture": (wintypes.BOOL, []),
            "PostMessageW": (wintypes.BOOL, [hwnd, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]),
            "LoadImageW": (
                wintypes.HANDLE,
                [
                    wintypes.HANDLE,
                    wintypes.LPCWSTR,
                    wintypes.UINT,
                    ctypes.c_int,
                    ctypes.c_int,
                    wintypes.UINT,
                ],
            ),
            "SendMessageTimeoutW": (
                ctypes.c_ssize_t,
                [
                    hwnd,
                    wintypes.UINT,
                    ctypes.c_size_t,
                    ctypes.c_ssize_t,
                    wintypes.UINT,
                    wintypes.UINT,
                    ctypes.POINTER(ctypes.c_size_t),
                ],
            ),
        }
        for name, (result, arguments) in signatures.items():
            proc = getattr(user, name)
            proc.restype, proc.argtypes = result, arguments
        self.user = user
        self.windows_api_ready = True
        self.hwnd = None
        self.pid = 0
        self.frame_property = ""
        self.registration_marker = ""
        self.owned_host = False
        self.season = None

    def _identity(self, handle):
        kind = ctypes.create_unicode_buffer(128)
        title = ctypes.create_unicode_buffer(512)
        pid = wintypes.DWORD()
        self.user.GetClassNameW(handle, kind, len(kind))
        if kind.value not in host_classes():
            return kind.value, "", 0
        self.user.GetWindowTextW(handle, title, len(title))
        self.user.GetWindowThreadProcessId(handle, ctypes.byref(pid))
        return kind.value, title.value, pid.value

    @staticmethod
    def _caption(title, caption):
        if title == caption:
            return True
        # Edge can append a localized profile and a zero-width space in its brand
        # (e.g. " — Личный: Microsoft​ Edge"). A tab name must start with our caption.
        if not title.startswith(caption):
            return False
        suffix = title[len(caption) :].replace("\u200b", "").replace("\xa0", " ")
        return suffix.startswith((" - ", " — ", " – ")) and suffix.rstrip().endswith(
            ("Google Chrome", "Microsoft Edge", "Chromium", "Brave", "Vivaldi", "Mozilla Firefox")
        )

    def register(self, marker):
        caption = f"{product.profile().display_name} [{marker}]"
        prop = f"BlockHarbor.frame.{marker}"

        @self.enum_callback
        def match(handle, _):
            _, title, pid = self._identity(handle)
            if (
                pid
                and self._caption(title, caption)
                and self.user.SetPropW(handle, prop, 1)
            ):
                self.hwnd, self.pid = handle, pid
                self.frame_property, self.registration_marker = prop, marker
                self.owned_host = True
                return False
            return True

        self.user.EnumWindows(match, 0)
        if self.hwnd:
            self.set_icons()
            self.set_identity()
        return bool(self.hwnd)

    def register_host(self, pid, marker):
        """Find only our still-running Popen host before HTML can register itself."""
        if type(pid) is not int or pid <= 0:
            return False
        prop = f"BlockHarbor.frame.{marker}"

        @self.enum_callback
        def match(handle, _):
            kind, _, owner = self._identity(handle)
            if (owner == pid and kind in host_classes()
                    and self.user.SetPropW(handle, prop, 1)):
                self.hwnd, self.pid = handle, owner
                self.frame_property, self.registration_marker = prop, marker
                self.owned_host = True
                return False
            return True

        self.user.EnumWindows(match, 0)
        return bool(self.hwnd)

    def set_identity(self):
        if not self.current():
            return False
        from .windows_identity import mark_default_shortcuts, set_window_identity

        target = os.environ.get("BLOCKHARBOR_LAUNCHER_EXE", "")
        if not target:
            return False
        index = window_theme.ICON_INDEX.get(getattr(self, "season", None), 0)
        result = set_window_identity(self.hwnd, target, icon_index=index)
        # The window property store and .lnk files have independent ACLs.
        # A rejected taskbar property must not freeze the desktop season.
        if result or (index and product.profile().development):
            threading.Thread(target=mark_default_shortcuts, args=(target, index), daemon=True).start()
        return result

    def clear_identity(self):
        if not self.current():
            return False
        from .windows_identity import set_window_identity

        return set_window_identity(self.hwnd, clear=True)

    def close(self):
        if not self.alive():
            return False
        self.clear_identity()
        result = ctypes.c_size_t()
        # WM_CLOSE only to the registered launcher window, with a bounded wait.
        return bool(self.user.SendMessageTimeoutW(self.hwnd, 0x10, 0, 0, 3, 1500, ctypes.byref(result)))

    def set_icons(self):
        if not self.current():
            return False
        icon_file = str(window_theme.icon_path(PROJECT, getattr(self, "season", None)))
        sent = 0
        for kind, size in ((1, 256), (0, 32)):
            handle = _WINDOW_ICONS.get((icon_file, size))
            if not handle:
                handle = self.user.LoadImageW(None, icon_file, 1, size, size, 0x10)
                if not handle:
                    continue
                _WINDOW_ICONS[icon_file, size] = handle
            previous = ctypes.c_size_t()
            # WM_SETICON, ICON_BIG/ICON_SMALL. A hung browser must not block the UI.
            sent += bool(
                self.user.SendMessageTimeoutW(
                    self.hwnd, 0x80, kind, handle, 3, 1000, ctypes.byref(previous)
                )
            )
        return sent == 2

    def alive(self):
        if not self.hwnd:
            return False
        kind, _, pid = self._identity(self.hwnd)
        return (
            kind in host_classes()
            and pid == self.pid
            and self.frame_property
            and self.user.GetPropW(self.hwnd, self.frame_property) == 1
        )

    def current(self):
        if not self.alive():
            return False
        _, title, _ = self._identity(self.hwnd)
        return bool(getattr(self, "owned_host", False) or (
                self._caption(title, product.profile().display_name)
                or self._caption(title, f"{product.profile().display_name} [{self.registration_marker}]")
            ))

    def hide(self):
        if not self.current():
            return False
        self.user.ShowWindow(
            self.hwnd, 0
        )  # SW_HIDE removes this window from the taskbar.
        return True

    def app_chrome(self):
        # The packaged host owns its non-client rendering. Browser app windows
        # can paint their own title bar even without WS_CAPTION, so retain their
        # original frame and let the page hide its HTML caption on fallback.
        return bool(self.current() and self._identity(self.hwnd)[0] == product.profile().window_class)

    def _system_command(self, command):
        result = ctypes.c_size_t()
        # Follow the host's native caption path, including its frame bookkeeping.
        # A different process's hung UI must never block the local API forever.
        if not self.user.SendMessageTimeoutW(
            self.hwnd, WM_SYSCOMMAND, command, 0, 3, 1000, ctypes.byref(result)
        ):
            raise OSError("Не удалось изменить состояние окна лаунчера.")

    def control(self, command):
        if not self.current():
            raise ValueError("Окно лаунчера ещё не готово.")
        if command == "minimize":
            self._system_command(SC_MINIMIZE)
        elif command == "maximize":
            restore = self.user.IsZoomed(self.hwnd) or self.user.IsIconic(self.hwnd)
            self._system_command(SC_RESTORE if restore else SC_MAXIMIZE)
        elif command == "move":
            self.user.ReleaseCapture()
            if not self.user.PostMessageW(self.hwnd, 0x00A1, 2, 0):  # WM_NCLBUTTONDOWN / HTCAPTION
                raise OSError("Не удалось переместить окно лаунчера.")
        elif command == "close":
            if not self.user.PostMessageW(self.hwnd, 0x0010, 0, 0):
                raise OSError("Не удалось закрыть окно лаунчера.")
        elif command != "state":
            raise ValueError("Неизвестное действие окна.")
        return {"ok": True, "maximized": bool(self.user.IsZoomed(self.hwnd))}

    def focus(self):
        if not self.current():
            return False
        if self.user.IsIconic(self.hwnd):
            try:
                self._system_command(SC_RESTORE)
            except OSError:
                return False
        else:
            self.user.ShowWindow(self.hwnd, 5)  # SW_SHOW also restores a hidden frame.
        self.user.SetForegroundWindow(self.hwnd)
        return True

    def constrain(self, *, opening=False):
        # The default size is only an opening preference. Resizing, snapping and
        # maximizing afterwards must preserve the geometry selected by the user.
        if (
            not opening
            or not self.current()
            or self.user.IsIconic(self.hwnd)
            or self.user.IsZoomed(self.hwnd)
        ):
            return
        # Get physical rectangles regardless of the embedded Python executable's manifest.
        previous = self.user.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        try:
            work = MonitorInfo()
            work.cbSize = ctypes.sizeof(work)
            monitor = self.user.MonitorFromWindow(self.hwnd, 2)
            rect = wintypes.RECT()
            if (
                not monitor
                or not self.user.GetMonitorInfoW(monitor, ctypes.byref(work))
                or not self.user.GetWindowRect(self.hwnd, ctypes.byref(rect))
            ):
                return

            def coords(r):
                return r.left, r.top, r.right, r.bottom

            zoomed = bool(self.user.IsZoomed(self.hwnd))
            bounds = window_bounds(
                coords(rect),
                coords(work.rcWork),
                self.user.GetDpiForWindow(self.hwnd),
                opening=opening,
                maximized=zoomed,
            )
            if bounds and bounds != (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top):
                self.user.SetWindowPos(
                    self.hwnd, None, *bounds, 0x0014
                )  # NOZORDER | NOACTIVATE
        finally:
            if previous:
                self.user.SetThreadDpiAwarenessContext(previous)


class DesktopWindow:
    def __init__(self, root, *, namespace=""):
        self.profile = Path(root).resolve() / ("window-profile-" + namespace if namespace else "window-profile")
        self.lock = threading.RLock()
        self.url = ""
        self.parked = False
        self.restore_after_game = False
        self.awaiting_registration = False
        self.native = None
        self.marker = ""
        self.host_process = None
        self.release_host = None
        self.opened_at = 0.0
        self.stopped = False
        self.custom_chrome = False
        self._native_helper = False
        self._helper_fallback_used = False
        self.placement = None
        self._opening_placement = None
        self.appearance_source = None
        self.startup_error = None
        self._last_appearance = self._theme = None
        self._next_date_check = 0.0

    def _refresh_theme(self, *, opening=False):
        if not self.appearance_source or not product.profile().development:
            return
        prefs = self.appearance_source()
        now = time.monotonic()
        if not opening and prefs is self._last_appearance and now < self._next_date_check:
            return
        self._last_appearance = prefs
        self._next_date_check = now + 1
        previous = self._theme
        self._theme = season, color = window_theme.frame_theme(prefs)
        if opening or previous == self._theme or not self.custom_chrome:
            return
        frame = self.native
        if not frame or not frame.current() or not frame.app_chrome():
            return
        if not previous or previous[1] != color:
            frame.user.PostMessageW(frame.hwnd, 0x8003, int(color[1:], 16), 0)
        if frame.season != season:
            frame.season = season
            frame.set_icons()
            frame.set_identity()

    def track_game(self, process):
        with self.lock:
            if self.placement and not self.stopped:
                with suppress(OSError, ValueError):
                    self.placement.track(process)

    def close_game_for_mods(self, process, identity, still_selected):
        """Request a normal game-window close, never terminate Java or target another run."""
        from . import sessions
        with self.lock:
            placement = self.placement
            if self.stopped or not placement or not identity or identity.get("pid") != process.pid:
                return False
            game = placement.games.get(process.pid)
            if not game or game.process is not process or process.poll() is not None:
                return False
            hwnd = placement.game_handle(process.pid, game)
            if (not hwnd or not still_selected() or sessions.process_identity(process.pid) != identity
                    or process.poll() is not None or placement.owner(hwnd) != process.pid):
                return False
            return bool(placement.user.PostMessageW(hwnd, 0x0010, 0, 0))  # WM_CLOSE

    def open_windows_folder(self, folder):
        placement = self.placement
        if placement and not self.stopped:
            with suppress(OSError, AttributeError):
                if placement.open_folder(folder):
                    return
        os.startfile(str(folder))

    def registration_state(self):
        """Observe the frontend handshake without adopting or adjusting an HWND."""
        with self.lock:
            attached = bool(not self.stopped and not self.awaiting_registration
                            and self.native and self.native.hwnd)
            return {"attached": attached, "customChrome": bool(attached and self.custom_chrome),
                    "shellKind": ("native" if self.custom_chrome else "classic") if attached else None}

    def _discover(self):
        if not self.native or self.native.hwnd or not self.marker:
            return
        process = self.host_process
        # No title, PID enumeration or OS handle from the default browser is
        # ever adopted here. The Popen is our helper or dedicated browser profile.
        if process is not None and process.poll() is None:
            self.native.register_host(process.pid, self.marker)
        if self.native.hwnd and self.parked:
            self.native.hide()

    def game_started(self):
        with self.lock:
            if self.stopped or self.restore_after_game:
                return
            if self.native and self.url:
                # Keep the registered frame alive but out of the desktop, Alt+Tab
                # and the taskbar until the last game started by this window exits.
                self.restore_after_game = True
                self.parked = True
                self.native.hide()

    def close(self, timeout=1):
        with self.lock:
            if self.stopped:
                return False
            self.stopped = True
            self.restore_after_game = self.parked = False
            self._discover()
            closed = bool(self.native and self.native.close())
            process, release = self.host_process, self.release_host
            self.host_process = self.release_host = None
        if process is not None:
            try:
                process.wait(timeout=max(0, timeout))
            except subprocess.TimeoutExpired:
                # Popen belongs to the dedicated app profile, not a user's
                # default/shared browser. Its JobObject owns its renderers too.
                try:
                    process.kill()
                    process.wait(timeout=0.5)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            except OSError:
                pass
            finally:
                if release:
                    release()
                for pipe in (getattr(process, "stdin", None), getattr(process, "stdout", None)):
                    if pipe is not None:
                        try:
                            pipe.close()
                        except OSError:
                            pass
        return closed

    def closed(self):
        """A hidden registered window is alive; an explicitly closed one is not."""
        with self.lock:
            if self.stopped:
                return True
            self._discover()
            if isinstance(self.native, UnixFrame):
                return not self.native.alive()  # Owned GTK/Cocoa has no browser handoff.
            if self._native_helper and self.awaiting_registration and self.host_process is not None:
                code = self.host_process.poll()
                if code is not None:
                    # A successful probe does not guarantee asynchronous WebView2
                    # environment/controller creation. Only an initialization
                    # failure may replace this host; exit 0 remains a manual close.
                    if code != 0:
                        if not self._helper_fallback_used and self._recover_helper_startup():
                            return False
                        if product.profile().development:
                            self.startup_error = RUNTIME_ERROR
                    return True
                if self.native and self.native.hwnd and not self.native.alive():
                    # WM_DESTROY can precede process exit by one monitor tick.
                    # Keep the server alive long enough to observe its exit code.
                    return time.monotonic() - self.opened_at > HOST_REGISTRATION_GRACE
            if self.native and self.native.hwnd:
                alive = self.native.alive()
                if alive and self.custom_chrome and self.appearance_source:
                    with suppress(OSError, ValueError):
                        self._refresh_theme()
                if alive and self.placement:
                    with suppress(OSError, ValueError):
                        self.placement.sample(self.parked)
                return not alive
            if self.host_process is not None:
                code = self.host_process.poll()
                # Allow cold browser startup and a dedicated-profile handoff to
                # finish the authenticated page handshake before declaring X.
                return code is not None and (code != 0 or time.monotonic() - self.opened_at > HOST_REGISTRATION_GRACE)
            return False

    def _recover_helper_startup(self):
        """Retry only before registration. Development never opens a browser."""
        self._helper_fallback_used = True
        self._native_helper = False
        self.awaiting_registration = self.custom_chrome = False
        self.native, self.marker = None, ""
        release, self.release_host = self.release_host, None
        if release:
            release()  # Close its JobObject before starting the replacement host.
        parked = self.parked
        try:
            self.show(self.url)
        except (OSError, RuntimeError):
            # The failed process remains recorded if every browser launch failed;
            # subsequent monitor ticks also report a terminal startup failure.
            return False
        finally:
            self.parked = parked
        return True

    def page_closed(self):
        """A fallback page owns no HWND. A native reload keeps its own frame."""
        with self.lock:
            self._discover()
            if (self._helper_fallback_used and self.awaiting_registration
                    and time.monotonic() - self.opened_at <= HOST_REGISTRATION_GRACE):
                return False  # An old helper's close beacon must not kill the replacement.
            return not self.native or not self.native.hwnd or not self.native.alive()

    def game_ended(self):
        with self.lock:
            if self.stopped or not self.restore_after_game:
                return
            self.restore_after_game = False
            if self.closed():
                return  # Manual X never becomes a fresh window after game exit.
            # A PID-owned HWND can already be hidden before the page handshake.
            # Wait only when there is no Windows frame to restore yet.
            if (self.parked and self.awaiting_registration
                    and not isinstance(self.native, UnixFrame) and not self.native.hwnd):
                self.parked = False
                return
            if self.placement:
                with suppress(OSError, ValueError):
                    self.placement.restore(self.parked)
            self.show(self.url)

    def _host_candidates(self):
        if sys.platform != "win32":
            return
        if product.profile().development:
            helper = native_host_executable()
            if helper:
                yield helper, True
            return
        # Keep the classic framed app window from 2.6.23 as the normal host.
        # Only probe WebView2 after every installed browser failed to start;
        # a normal browser launch must not wait for or silently use the helper.
        for executable in browser_executables():
            yield executable, False
        if not self._helper_fallback_used:
            helper = native_host_executable()
            if helper:
                yield helper, True

    def show(self, url):
        with self.lock:
            if self.stopped:
                return
            self.url = url
            self.parked = False
            if self.native and self.native.focus():
                return
            if self.native and self.native.hwnd and self.native.alive():
                return  # A title/navigation transition is not a second app host.
            self.custom_chrome = False
            if sys.platform == "darwin" or sys.platform.startswith("linux"):
                self._show_unix(url)
                return
            for exe, native_helper in self._host_candidates():
                try:
                    native = NativeFrame()
                    marker = secrets.token_hex(12)
                    base, fragment = url.split("#", 1)
                    address = base + "?window=" + marker + "#" + fragment
                    profile = host_profile(self.profile, exe)
                    if native_helper and product.profile().development and self._helper_fallback_used:
                        # An interrupted runtime upgrade may leave a locked profile.
                        # Retry once in an isolated, bounded recovery directory.
                        profile = profile.with_name(profile.name + "-recovery")
                    profile = _private_profile(profile)
                    self._opening_placement = None
                    geometry, options = None, {}
                    if product.profile().development and getattr(native, "windows_api_ready", False) is True:
                        from .windows_placement import Placement
                        with suppress(OSError, AttributeError, ValueError):
                            self._opening_placement = Placement(native, self.profile.with_suffix(".monitor.json"))
                            geometry = self._opening_placement.launch_bounds()
                    if native_helper:
                        self._refresh_theme(opening=True)
                        if self._theme:
                            native.season, color = self._theme
                            options["env"] = dict(os.environ, BLOCKHARBOR_WINDOW_COLOR=color)
                        if geometry:
                            x, y, w, h = geometry[0]
                            options.setdefault("env", dict(os.environ))["BLOCKHARBOR_WINDOW_BOUNDS"] = f"{x},{y},{w},{h}"
                        command = [
                            str(exe),
                            "--url", address,
                            "--profile", str(profile),
                            "--icon", str(window_theme.icon_path(PROJECT, self._theme[0] if self._theme else None)),
                        ]
                    elif exe.name.lower() == "firefox.exe":
                        command = [
                            str(exe),
                            "-no-remote",
                            "-profile",
                            str(profile),
                            "-new-window",
                            address,
                        ]
                    else:
                        x, y, width, height = geometry[1] if geometry else (0, 0, WIDTH, HEIGHT)
                        command = [
                            str(exe),
                            "--user-data-dir=" + str(profile),
                            "--app=" + address,
                            f"--window-size={width},{height}",
                            *([f"--window-position={x},{y}"] if geometry else []),
                            "--no-first-run",
                            "--no-default-browser-check",
                            "--disable-background-mode",
                            "--disable-extensions",
                            "--noerrdialogs",
                        ]
                    process = subprocess.Popen(
                        command,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                        **options,
                    )
                except (OSError, AttributeError):
                    # A failed candidate must not retain a registration marker;
                    # the next dedicated host receives its own one-use marker.
                    self.awaiting_registration = False
                    self.native, self.marker = None, ""
                else:
                    self.host_process = process
                    self.release_host = lifecycle.own_process(process)
                    self.opened_at = time.monotonic()
                    self.awaiting_registration = True
                    self.native, self.marker = native, marker
                    self._native_helper = native_helper
                    return
        if sys.platform == "win32":
            if product.profile().development:
                raise RuntimeError(RUNTIME_ERROR)
            raise RuntimeError("Не удалось открыть окно BlockHarbor. Установи или восстанови Microsoft Edge, Chrome, Brave или Chromium.")
        if not webbrowser.open(url):
            raise RuntimeError(
                "Не удалось открыть окно. Выбери рабочий браузер по умолчанию или установи Chrome, Brave, Chromium, Vivaldi или Firefox."
            )

    def _show_unix(self, url):
        """Give an owned GTK/Cocoa child only its private authenticated origin."""
        profile = _private_profile(self.profile)
        marker = secrets.token_hex(12)
        base, fragment = url.split("#", 1)
        address = base + "?window=" + marker + "#" + fragment
        command = ([sys.executable, "--desktop-host"] if getattr(sys, "frozen", False)
                   else [sys.executable, "-m", "launcher.desktop_host"])
        process = subprocess.Popen(command, cwd=PROJECT, stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   text=True, encoding="utf-8", bufsize=1)
        response = []
        received = threading.Event()

        def read_ready():
            try:
                response.append(process.stdout.readline(16385))
            finally:
                received.set()

        threading.Thread(target=read_ready, daemon=True, name="desktop-host-ready").start()
        try:
            process.stdin.write(json.dumps({"url": address, "profile": str(profile),
                                            "title": product.profile().display_name, "width": WIDTH, "height": HEIGHT}) + "\n")
            process.stdin.flush()
            if not received.wait(15) or not response or json.loads(response[0]).get("ready") is not True:
                raise RuntimeError("Не удалось запустить системное окно BlockHarbor. Проверь установку приложения и графическую сессию.")
        except (OSError, ValueError, RuntimeError, AttributeError):
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=1)
            process.stdin.close()
            process.stdout.close()
            raise RuntimeError("Не удалось запустить системное окно BlockHarbor. Проверь установку приложения и графическую сессию.") from None
        self.host_process = process
        self.release_host = lifecycle.own_process(process)
        self.opened_at = time.monotonic()
        self.awaiting_registration = True
        self.native, self.marker = UnixFrame(process, marker), marker
        self._native_helper = False

    def adjust(self, marker):
        # Only a dedicated host receives a marker. An unrelated browser's HWND
        # cannot be supplied to this endpoint; register() resolves the one-use caption.
        with self.lock:
            if self.stopped or not self.native or not self.marker or marker != self.marker:
                return False
            first = self.native.hwnd is None or self.awaiting_registration
            if self.native.hwnd is None:
                if self._native_helper and product.profile().development:
                    # Only our live child PID may receive the window marker.
                    self._discover()
                    if not self.native.hwnd:
                        return False
                elif not self.native.register(marker):
                    return False
            if not self.native.alive():
                return False
            self.awaiting_registration = False
            if first:
                self.native.set_icons()
                self.native.set_identity()
                chrome = getattr(self.native, "app_chrome", None)
                self.custom_chrome = bool(chrome and chrome())
            if self.parked:
                self.native.hide()
            else:
                self.native.constrain(opening=first)
            if first and getattr(self.native, "windows_api_ready", False) is True:
                from .windows_placement import Placement, dismiss_splash
                with suppress(OSError, AttributeError):
                    dismiss_splash()
                with suppress(OSError, AttributeError, ValueError):
                    self.placement = self._opening_placement or Placement(self.native, self.profile.with_suffix(".monitor.json"))
                    self._opening_placement = None
                    self.placement.opening()
            return True

    def control(self, command, marker):
        with self.lock:
            if self.stopped or not self.native or not self.marker or marker != self.marker:
                raise ValueError("Действие относится к другому окну лаунчера.")
            self._discover()
            return self.native.control(command)


class UnixFrame:
    """Control only our pipe-owned GTK/Cocoa process; never another app's window."""

    def __init__(self, process, marker):
        self.process, self.marker = process, marker
        self.pid, self.hwnd = process.pid, None
        self.owned_host = True
        self.lock = threading.Lock()

    def alive(self):
        return self.process.poll() is None

    def register(self, marker):
        if marker != self.marker or not self.alive():
            return False
        self.hwnd = self.pid  # A logical attachment, never passed to an OS API.
        return True

    def register_host(self, pid, marker):
        return pid == self.pid and self.register(marker)

    def _send(self, command):
        with self.lock:
            if not self.alive():
                return False
            try:
                self.process.stdin.write(json.dumps({"command": command}) + "\n")
                self.process.stdin.flush()
                return True
            except (OSError, ValueError):
                return False

    def focus(self):
        return self._send("focus")

    def hide(self):
        return self._send("hide")

    def close(self):
        return self._send("close")

    def control(self, command):
        if command == "state":
            return {"ok": self.alive(), "native": False}
        if command not in {"minimize", "maximize", "close"}:
            raise ValueError("Неизвестное действие окна.")
        return {"ok": self._send(command)}

    def set_icons(self):
        pass  # The application bundle / desktop entry owns its native icon.

    def set_identity(self):
        pass

    def constrain(self, **_kwargs):
        pass  # GTK and Cocoa own sizing and native decorations.

    def app_chrome(self):
        return False
