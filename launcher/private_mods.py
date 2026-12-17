"""Opt-in JAR exchange on an already authenticated and selected Steam session.

One exchange per peer/selection. Its owner supplies the live nonce envelope,
routes only that peer's ordered frames and revokes it on world or peer change.
No URL, remote path, command line, profile settings or archive extraction.
"""
from __future__ import annotations

from concurrent.futures import Future
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
import time

from . import friend_mods as fm, modrinth, product, store

MAX_FILES = 12
MAX_TOTAL = 64 * 1024**2
_CHUNK = 16000
_INVALID = "Не удалось проверить приватные моды. Сверь файлы с другом."
_DECLINED = "Обмен приватными модами отменён. Проверь согласие обоих игроков."
_TIMEOUT = "Время обмена истекло. Повтори подключение через приглашение Steam."
_LIMIT = "За один раз можно передать до 12 приватных JAR общим размером до 64 МБ."
_dialog = threading.Lock()


def validate(files, *, require_content=False):
    if not 1 <= len(files) <= MAX_FILES:
        raise ValueError(_LIMIT)
    names, hashes, total = set(), set(), 0
    for item in files:
        name = store.clean_filename(item.name)
        if (not name.lower().endswith(".jar") or not name.isprintable()
                or name != name.strip() or modrinth._NON_RUNTIME_JAR.search(name)
                or len(name.encode("utf8")) > 240 or name.casefold() in names or item.url
                or type(item.digest) is not bytes or len(item.digest) != 64 or item.digest in hashes
                or type(item.size) is not int or item.size <= 0):
            raise ValueError(_INVALID)
        total += item.size
        if total > MAX_TOTAL:
            raise ValueError(_LIMIT)
        if require_content and (type(item.content) is not bytes or len(item.content) != item.size
                                or hashlib.sha512(item.content).digest() != item.digest):
            raise ValueError(_INVALID)
        hashes.add(item.digest)
        names.add(name.casefold())


def confirm(peer, files, sending, language="ru", hwnd=None):
    """Default No. The game normally hides the launcher, so use a native dialog."""
    if os.name != "nt" or not _dialog.acquire(blocking=False):
        return False
    try:
        import ctypes
        from ctypes import wintypes
        ru = language == "ru"
        name = "".join(c if c.isalnum() or c in "._-" else " " for c in peer.display_name[:44]).strip()
        if not re.fullmatch(r"steam:[0-9]{1,20}", peer.peer_id):
            return False
        title = "BlockHarbor Development · " + ("Приватные моды" if ru else "Private mods")
        who = f"{name} ({peer.peer_id})"
        if sending:
            question = (f"Передать эти моды игроку {who}?\nДелись только файлами, которые вправе передавать."
                        if ru else f"Send these mods to {who}?\nOnly share files you may redistribute.")
        else:
            question = (f"Скачать и установить эти моды от {who}?\n"
                        "Моды выполняют код с твоими правами при запуске Minecraft. "
                        "Они могут повредить файлы или украсть данные. Доверяй только знакомому источнику."
                        if ru else f"Download and install these mods from {who}?\n"
                        "Mods run code with your permissions when Minecraft starts. They can damage files "
                        "or steal data. Only accept files from a trusted source.")
        rows = [f"{item.name}  ·  {item.size:,} B  ·  {item.digest.hex()[:12]}" for item in files]
        text = question + "\n\n" + "\n".join(rows) + "\n\n" + (
            "SHA-512 проверяет целостность, но не безопасность." if ru
            else "SHA-512 verifies integrity only. It cannot guarantee safety.")
        box = ctypes.WinDLL("user32").MessageBoxW
        box.argtypes = (wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT)
        box.restype = ctypes.c_int
        # YESNO | ICONWARNING | DEFBUTTON2 | SETFOREGROUND | TOPMOST
        return box(hwnd, text, title, 0x04 | 0x30 | 0x100 | 0x10000 | 0x40000) == 6
    finally:
        _dialog.release()


def _worker(fn):
    future = Future()

    def run():
        try:
            future.set_result(fn())
        except Exception as exc:
            future.set_exception(exc)

    threading.Thread(target=run, name="bh-private-consent", daemon=True).start()
    return future


class Exchange:
    """Bounded transfer with one consent on each side before the first byte."""
    def __init__(self, folder, version, loader, allowed, confirm, peer, manifest, missing, *, host=False):
        fm._require_supported(version, loader)
        fm._validate_manifest(manifest, loader)
        fm._validate_manifest(missing, loader)
        if not missing or len(missing) > MAX_FILES or not set(missing).issubset(manifest):
            raise ValueError(_LIMIT if len(missing) > MAX_FILES else _INVALID)
        self.folder, self.version, self.loader = Path(folder).absolute(), version, loader
        self.allowed, self.confirm, self.peer = allowed, confirm, peer
        self.host, self.manifest, self.missing = host, manifest, missing
        self.files, self.error, self.done = (), "", False
        self._stopped = threading.Event()
        self.phase = "asking" if host else "wait-list"
        self._until = time.monotonic() + 240
        self._next_check = 0
        self._index = self._offset = self.received = 0
        self._data = bytearray()
        self._work = _worker(self._offer) if host else None

    def _enabled(self):
        try:
            return (not self._stopped.is_set() and product.profile().development
                    and self.allowed() is True)
        except (ValueError, OSError, RuntimeError, sqlite3.Error):
            return False

    def _ask(self, items):
        if (not self._enabled() or self.confirm(self.peer, items, self.host) is not True
                or not self._enabled()):
            raise ValueError(_DECLINED)
        return items

    def _offer(self):
        if not self._enabled():
            raise ValueError(_DECLINED)
        snap = fm._scan(self.folder, self.version, self.loader, self._stopped.is_set)
        if set(snap.manifest) != set(self.manifest):
            raise ValueError(fm._CHANGED)
        paths = {digest: path for path, digest in snap.active.items()}
        items = tuple(fm._File(paths[d].name, d, paths[d].stat().st_size, "") for d in self.missing)
        validate(items)
        self._ask(items)
        result = []
        for item in items:
            if not self._enabled():
                raise ValueError(_DECLINED)
            path = paths[item.digest]
            identity = fm._identity(path)
            store.verify_pack(path, "mods", self.loader)
            with path.open("rb") as src:
                body = src.read(item.size + 1)
            if fm._identity(path) != identity:
                raise ValueError(fm._CHANGED)
            result.append(replace(item, content=body))
        validate(result, require_content=True)
        return tuple(result)

    def _fail(self, reason):
        self.error = reason
        self._stopped.set()
        self._data.clear()
        self.files, self._work = (), None
        self.phase = "deny"

    def close(self):
        self._stopped.set()
        self._data.clear()
        self.files, self._work = (), None
        self.done = True

    def receive(self, payload):
        if self.done or self.error:
            return
        try:
            if payload == b"N":
                self._fail(_DECLINED)
                self.done = True
            elif self.phase == "wait-list" and payload[:1] == b"L" and len(payload) <= 8192:
                rows = json.loads(payload[1:].decode("utf8"))
                if type(rows) is not list or len(rows) != len(self.missing):
                    raise ValueError(_INVALID)
                items = tuple(fm._File(name, digest, size, "") for digest, (name, size) in zip(self.missing, rows))
                validate(items)
                self.phase = "asking"
                self._work = _worker(lambda: self._ask(items))
            elif self.phase == "wait-ready" and payload == b"R":
                self.phase = "send"
            elif self.phase == "wait-end" and payload == b"E":
                self.done = True
                self.files = ()
            elif self.phase == "read" and payload[:1] == b"D":
                item = self.files[self._index]
                if len(payload) - 1 != min(item.size - len(self._data), _CHUNK):
                    raise ValueError(_INVALID)
                self._data.extend(payload[1:])
                self.received += len(payload) - 1
                if len(self._data) == item.size:
                    data = bytes(self._data)
                    self._data.clear()
                    if hashlib.sha512(data).digest() != item.digest:
                        raise ValueError(_INVALID)
                    self.files = tuple(replace(f, content=data) if f is item else f for f in self.files)
                    self._index += 1
                    if self._index == len(self.files):
                        self.phase = "end"
            else:
                raise ValueError(_INVALID)
        except (ValueError, TypeError, UnicodeError, RecursionError):
            self._fail(_INVALID)

    def step(self, send):
        if self.done:
            return
        now = time.monotonic()
        if now >= self._until:
            self._fail(_TIMEOUT)
        elif not self.error and (now >= self._next_check or self.phase in {"list", "ready", "end"}):
            self._next_check = now + 0.2
            if not self._enabled():
                self._fail(_DECLINED)
        if self.phase == "asking" and self._work.done():
            try:
                self.files = self._work.result()
                self._work = None
                if not self._enabled():
                    raise ValueError(_DECLINED)
                self.phase = "list" if self.host else "ready"
            except Exception as exc:
                self._fail(_DECLINED if str(exc) == _DECLINED else _INVALID)
        if self.phase == "deny":
            send(b"N")
            self.done = True
        elif self.phase == "list":
            raw = json.dumps([[f.name, f.size] for f in self.files], ensure_ascii=False).encode()
            if send(b"L" + raw):
                self.phase = "wait-ready"
        elif self.phase == "ready":
            if send(b"R"):
                self.phase = "read"
        elif self.phase == "end":
            self.done = bool(send(b"E"))
        elif self.phase == "send":
            # Leave capacity for gameplay, skins and lease renewals.
            for _ in range(4):
                item = self.files[self._index]
                chunk = item.content[self._offset:self._offset + _CHUNK]
                if not send(b"D" + chunk):
                    break
                self._offset += len(chunk)
                if self._offset == item.size:
                    self._index += 1
                    self._offset = 0
                    if self._index == len(self.files):
                        self.phase = "wait-end"
                        break
