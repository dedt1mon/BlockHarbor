"""Desktop packaging identity and writable paths, independent of the UI."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from . import product

APP_ID = "io.github.dedt1mon.BlockHarbor"


def flatpak():
    return sys.platform.startswith("linux") and os.environ.get("FLATPAK_ID") == APP_ID


def _data_root(data_directory):
    if sys.platform == "win32":
        return Path(os.getenv("LOCALAPPDATA") or Path.home() / ".local" / "share") / data_directory
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / data_directory
    base = os.environ.get("XDG_DATA_HOME", "")
    # The XDG specification only accepts absolute paths. Never make persistent
    # data depend on the current checkout or on the read-only Flatpak /app tree.
    directory = Path(base) if base and Path(base).is_absolute() else Path.home() / ".local" / "share"
    return directory / data_directory


def data_root():
    return _data_root(product.profile().data_directory)


def validate_data_root(root):
    """Reject intersecting stable/development roots before creating any files."""
    root = Path(root).resolve()
    if product.profile().development:
        stable = _data_root(product.get_profile("stable").data_directory).resolve()
        if root == stable or stable in root.parents or root in stable.parents:
            raise ValueError("BlockHarbor Development не открывает данные стабильного BlockHarbor. "
                             "Выбери отдельную папку для --data.")
    return root


def external_updates():
    if product.profile().development:
        return {"kind": "development", "title": "Обновления BlockHarbor Development",
                "message": "Эта development-сборка обновляется отдельным тестовым установщиком. "
                           "Встроенная загрузка, установка обновлений и откат здесь отключены. "
                           "Установки и данные стабильного BlockHarbor используются отдельно.",
                "command": ""}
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
