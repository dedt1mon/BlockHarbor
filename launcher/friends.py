"""Open Steam friends, falling back to the installed client or Valve's installer page."""

import os
import subprocess
import sys
import webbrowser
from pathlib import Path

from . import lifecycle, product
from .steam_startup import startup_guard

STEAM_FRIENDS = "steam://open/friends"
STEAM_SETUP = "https://store.steampowered.com/about/"


def _windows_steam():
    try:
        import winreg
    except ImportError:
        return True, None
    exe = None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            path = Path(winreg.QueryValueEx(key, "SteamExe")[0])
            if (
                path.is_absolute()
                and path.name.lower() == "steam.exe"
                and path.is_file()
            ):
                exe = path
    except (OSError, TypeError, ValueError):
        pass
    if exe is None and product.game_features_enabled():
        # A newly installed client may not have written SteamExe for this
        # Windows user yet, even when installed on a non-default drive.
        for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"Software\Valve\Steam",
                                    0, winreg.KEY_READ | view) as key:
                    path = Path(winreg.QueryValueEx(key, "InstallPath")[0]) / "steam.exe"
                    if path.is_absolute() and path.is_file():
                        exe = path
                        break
            except (OSError, TypeError, ValueError):
                continue
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"steam\shell\open\command"):
            return True, exe
    except OSError:
        return False, exe


def start_background() -> bool:
    """Start an absent client quietly, leaving a running client's UI alone."""
    if sys.platform != "win32":
        return False
    lifecycle.check()
    _, exe = _windows_steam()
    if exe is None:
        for variable in ("ProgramFiles(x86)", "ProgramFiles"):
            base = os.environ.get(variable)
            candidate = Path(base) / "Steam" / "steam.exe" if base else None
            if candidate is not None and candidate.is_file():
                exe = candidate
                break
    if exe is None:
        return False
    lifecycle.check()
    with startup_guard(exe) as absent:
        lifecycle.check()
        if not absent:
            return False
        options = {}
        startup_type = getattr(subprocess, "STARTUPINFO", None)
        if startup_type is not None:
            startup = startup_type()
            startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startup.wShowWindow = 0  # SW_HIDE; -silent also keeps Steam in its tray.
            options["startupinfo"] = startup
        # The native mutex still covers check plus CreateProcess. Cancellation
        # is checked after potentially slow discovery, immediately at the spawn
        # boundary; Steam remains an external client, not an owned helper.
        with lifecycle.guard():
            subprocess.Popen([str(exe), "-silent"], cwd=exe.parent, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             close_fds=True, **options)
        return True


def open_steam() -> str:
    if sys.platform == "win32":
        registered, exe = _windows_steam()
        if registered:
            try:
                os.startfile(STEAM_FRIENDS)
                return "friends"
            except OSError:
                pass
        if exe:
            try:
                subprocess.Popen([str(exe), STEAM_FRIENDS], cwd=exe.parent)
                return "friends"
            except OSError:
                pass
        try:
            os.startfile(STEAM_SETUP)
            return "install"
        except OSError:
            pass
    else:
        try:
            if webbrowser.open(STEAM_FRIENDS):
                return "friends"
            if webbrowser.open(STEAM_SETUP):
                return "install"
        except OSError:
            pass
    raise RuntimeError(
        "Не удалось открыть Steam. Используй ссылку «Скачать Steam» или запусти клиент из меню приложений."
    )
