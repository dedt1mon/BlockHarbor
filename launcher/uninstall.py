"""Open the registered native wizard after the current launcher has closed.

Only the installer's own registration is accepted. No path, command line or
data-removal choice is accepted from a browser request. The wizard independently
checks live launchers/games and asks whether game data should be preserved.
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

APP_KEY = r"Software\BlockHarbor"
UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\BlockHarbor"


def _registration():
    import winreg

    access = winreg.KEY_READ | winreg.KEY_WOW64_64KEY
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APP_KEY, 0, access) as key:
        location, kind = winreg.QueryValueEx(key, "InstallLocation")
        protocol, protocol_kind = winreg.QueryValueEx(key, "UninstallWaitProtocol")
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY, 0, access) as key:
        registered, registered_kind = winreg.QueryValueEx(key, "InstallLocation")
    if kind != winreg.REG_SZ or registered_kind != winreg.REG_SZ:
        raise ValueError("Не удалось подтвердить папку установленного BlockHarbor.")
    if protocol_kind != winreg.REG_DWORD or protocol != 1:
        raise ValueError("Обнови BlockHarbor через установщик, чтобы открывать мастер удаления из настроек.")
    return location, registered


def executable():
    if sys.platform != "win32":
        raise ValueError("Мастер удаления доступен в установленной версии BlockHarbor для Windows.")
    supplied = os.environ.get("BLOCKHARBOR_LAUNCHER_EXE", "")
    current = Path(supplied)
    if not supplied or not current.is_absolute() or current.name.casefold() != "blockharbor.exe":
        raise ValueError("Для удаления через настройки открой установленный BlockHarbor через его ярлык.")
    try:
        location, registered = _registration()
    except (ImportError, OSError):
        raise ValueError("Для удаления через настройки установи или обнови BlockHarbor с помощью установщика.") from None
    if not isinstance(location, str) or not isinstance(registered, str):
        raise ValueError("Не удалось подтвердить установленный BlockHarbor.")
    folder, registered_folder = Path(location), Path(registered)
    target = folder / "Uninstall.exe"
    if (not folder.is_absolute() or not registered_folder.is_absolute()
            or not folder.is_dir() or not registered_folder.is_dir()
            or not folder.samefile(registered_folder)
            or current.is_symlink() or not current.is_file()
            or not current.samefile(folder / "BlockHarbor.exe")
            or target.is_symlink() or not target.is_file()):
        raise ValueError("Эта копия BlockHarbor не относится к зарегистрированной установке. Открой установленный лаунчер через его ярлык.")
    return target


def availability():
    try:
        executable()
    except (ValueError, OSError) as exc:
        return {"available": False, "reason": str(exc)}
    return {"available": True, "reason": ""}


def launch():
    target = executable()  # Recheck on click, not just when settings were rendered.
    arguments = [str(target), "/WAITPID=" + str(os.getpid())]
    bootstrap = os.environ.get("BLOCKHARBOR_BOOTSTRAP_PID", "")
    if bootstrap.isdecimal() and 0 < int(bootstrap) < 2 ** 32 and int(bootstrap) != os.getpid():
        arguments.append("/WAITBOOTSTRAP=" + str(int(bootstrap)))
    return subprocess.Popen(arguments, cwd=target.parent, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            close_fds=True, creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
