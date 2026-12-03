"""Desktop packaging identity and writable paths, independent of the UI."""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_ID = "io.github.dedt1mon.BlockHarbor"


def flatpak():
    return sys.platform.startswith("linux") and os.environ.get("FLATPAK_ID") == APP_ID


def data_root():
    if sys.platform == "win32":
        return Path(os.getenv("LOCALAPPDATA") or Path.home() / ".local" / "share") / "BlockHarbor"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "BlockHarbor"
    base = os.environ.get("XDG_DATA_HOME", "")
    # The XDG specification only accepts absolute paths. Never make persistent
    # data depend on the current checkout or on the read-only Flatpak /app tree.
    directory = Path(base) if base and Path(base).is_absolute() else Path.home() / ".local" / "share"
    return directory / "BlockHarbor"


def external_updates():
    if flatpak():
        return {"kind": "flatpak", "title": "Обновления Flatpak",
                "message": "Если BlockHarbor установлен из репозитория, обновляй его через центр приложений (Discover) или flatpak update. Отдельный файл .flatpak не подключает канал обновлений: новую версию нужно установить из того же источника. Сборки и миры хранятся отдельно от пакета приложения.",
                "command": "flatpak update " + APP_ID}
    if sys.platform == "darwin":
        return {"kind": "macos", "title": "Обновления macOS",
                "message": "Обновление устанавливается из нового подписанного DMG: закрой BlockHarbor и замени приложение в Applications. Сборки и миры остаются в Application Support.",
                "command": ""}
    if sys.platform != "win32":
        return {"kind": "source", "title": "Обновления этой установки",
                "message": "Обновляй эту установку тем же способом, которым она установлена. Данные сборок хранятся отдельно от файлов приложения.",
                "command": ""}
    return None
