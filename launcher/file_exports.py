"""Save launcher exports in the user's real Downloads folder without browser tabs."""

from __future__ import annotations

import ctypes
import io
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

from .store import clean_filename
from . import platforms


def _windows_downloads():
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    ole = ctypes.WinDLL("ole32", use_last_error=True)
    query = shell.SHGetKnownFolderPath
    query.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    query.restype = ctypes.c_long
    ole.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    ole.CoTaskMemFree.restype = None
    # FOLDERID_Downloads honors Windows folder relocation and localized names.
    identifier = ctypes.create_string_buffer(uuid.UUID("374de290-123f-4565-9164-39c4925e467b").bytes_le)
    address = ctypes.c_void_p()
    if query(identifier, 0, None, ctypes.byref(address)) != 0 or not address.value:
        raise OSError("Не удалось найти системную папку «Загрузки».")
    try:
        return Path(ctypes.wstring_at(address))
    finally:
        ole.CoTaskMemFree(address)


def downloads_directory():
    folder = _windows_downloads() if sys.platform == "win32" else Path.home() / "Downloads"
    if not folder.is_absolute():
        raise OSError("Системная папка «Загрузки» имеет некорректный путь.")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _save_stream(filename, source):
    clean_filename(filename)
    if platforms.flatpak():
        from . import portals
        candidate = portals.save_file(filename)
        # Only the destination explicitly granted by SaveFile is writable.
        # The native dialog handles the user's overwrite confirmation.
        descriptor = os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "wb") as target:
            shutil.copyfileobj(source, target, 1024 * 1024)
            target.flush()
            os.fsync(target.fileno())
        return candidate
    folder = downloads_directory()
    stem, suffix = Path(filename).stem, Path(filename).suffix
    for number in range(10000):
        tail = (f" ({number})" if number else "") + suffix
        candidate = folder / (stem[:180 - len(tail)] + tail)
        try:
            target = candidate.open("xb")
        except FileExistsError:
            continue
        try:
            with target:
                shutil.copyfileobj(source, target, 1024 * 1024)
                target.flush()
                os.fsync(target.fileno())
            return candidate
        except BaseException:
            candidate.unlink(missing_ok=True)
            raise
    raise OSError("В папке «Загрузки» слишком много файлов с таким именем.")


def save_to_downloads(filename: str, payload: bytes) -> Path:
    if not isinstance(payload, bytes):
        raise TypeError("Для сохранения нужны байты файла.")
    return _save_stream(filename, io.BytesIO(payload))


def save_file_to_downloads(filename: str, source: Path) -> Path:
    with Path(source).open("rb") as stream:
        return _save_stream(filename, stream)


def save_stream_to_downloads(filename: str, source) -> Path:
    """Save from the stream's current position, without closing its owner."""
    return _save_stream(filename, source)


def open_downloads():
    if platforms.flatpak():
        from . import portals
        return portals.open_directory()
    folder = downloads_directory()
    if sys.platform == "win32":
        os.startfile(str(folder))
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(folder)],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return folder
