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
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import time

from . import friend_mods as fm, modrinth, product, store

MAX_FILES = 20
MAX_TOTAL = 200 * 1024**2
_CHUNK = 16000
_INVALID = "Не удалось проверить приватные моды. Сверь файлы с другом."
_DECLINED = "Обмен приватными модами отменён. Проверь согласие обоих игроков."
_TIMEOUT = "Время обмена истекло. Повтори подключение через приглашение Steam."
_LIMIT = "За один раз можно передать до 20 приватных JAR общим размером до 200 МБ."
_IDLE = 90
TRANSFER_SECONDS = 20 * 60


class Payload:
    """Anonymous temporary handle. No peer filename enters the temp directory."""
    def __init__(self):
        self._stream = tempfile.TemporaryFile(mode="w+b")
        self.size = 0
        self._hash = hashlib.sha512()

    def append(self, block):
        self._stream.write(block)
        self._hash.update(block)
        self.size += len(block)

    def verify(self, item):
        if self._stream.closed or self.size != item.size or self._hash.digest() != item.digest:
            raise ValueError(_INVALID)

    def chunk(self, offset, length):
        if self._stream.tell() != offset:
            self._stream.seek(offset)
        block = self._stream.read(length)
        if len(block) != length:
            raise ValueError(_INVALID)
        return block

    def copy_verified(self, item, output, stopped, report):
        self.verify(item)
        digest = hashlib.sha512()
        offset = 0
        while offset < item.size:
            fm._check(stopped)
            block = self.chunk(offset, min(item.size - offset, 256 * 1024))
            output.write(block)
            digest.update(block)
            offset += len(block)
            report(offset)
        if digest.digest() != item.digest:
            raise ValueError(_INVALID)

    def close(self):
        self._stream.close()


def release(files):
    for item in files:
        if isinstance(item.content, Payload):
            item.content.close()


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
        if require_content:
            if not isinstance(item.content, Payload):
                raise ValueError(_INVALID)
            item.content.verify(item)
        hashes.add(item.digest)
        names.add(name.casefold())


def _worker(fn):
    future = Future()

    def run():
        try:
            future.set_result(fn())
        except Exception as exc:
            future.set_exception(exc)

    threading.Thread(target=run, name="bh-private-stage", daemon=True).start()
    return future


class Exchange:
    """Bounded transfer with one consent on each side before the first byte."""
    def __init__(self, folder, version, loader, allowed, peer, manifest, missing, *, host=False):
        fm._require_supported(version, loader)
        fm._validate_manifest(manifest, loader)
        fm._validate_manifest(missing, loader)
        if not missing or len(missing) > MAX_FILES or not set(missing).issubset(manifest):
            raise ValueError(_LIMIT if len(missing) > MAX_FILES else _INVALID)
        self.folder, self.version, self.loader = Path(folder).absolute(), version, loader
        if not re.fullmatch(r"steam:[0-9]{17}", getattr(peer, "peer_id", "")):
            raise ValueError(_INVALID)
        self.allowed, self.peer = allowed, peer
        self.host, self.manifest, self.missing = host, manifest, missing
        self.files, self.error, self.done = (), "", False
        self._stopped = threading.Event()
        self.phase = "staging" if host else "wait-list"
        self._until = time.monotonic() + TRANSFER_SECONDS
        self._idle = time.monotonic() + _IDLE
        self._next_check = 0
        self._index = self._offset = self.received = 0
        self._work = _worker(self._offer) if host else None

    def _enabled(self):
        try:
            return (not self._stopped.is_set() and product.profile().development
                    and self.allowed() is True)
        except (ValueError, OSError, RuntimeError, sqlite3.Error):
            return False

    def _offer(self):
        if not self._enabled():
            raise ValueError(_DECLINED)
        snap = fm._scan(self.folder, self.version, self.loader, self._stopped.is_set)
        if set(snap.manifest) != set(self.manifest):
            raise ValueError(fm._CHANGED)
        paths = {digest: path for path, digest in snap.active.items()}
        items = tuple(fm._File(paths[d].name, d, paths[d].stat().st_size, "") for d in self.missing)
        validate(items)
        # A guest cannot use the private path to mirror catalog releases.
        # Independently check the requested subset before disclosing names.
        unknown = []
        fm.resolve(self.missing, self.version, self.loader, self._stopped.is_set, unknown=unknown)
        if tuple(unknown) != self.missing:
            raise ValueError(_INVALID)
        # Snapshot only the agreed active JARs. No bytes leave the host until
        # the whole snapshot matches its advertised SHA-512 hashes.
        result = []
        try:
            for item in items:
                if not self._enabled():
                    raise ValueError(_DECLINED)
                path = paths[item.digest]
                identity = fm._identity(path)
                store.verify_pack(path, "mods", self.loader)
                body = Payload()
                result.append(replace(item, content=body))
                with path.open("rb") as src:
                    while body.size < item.size:
                        if self._stopped.is_set():
                            raise ValueError(_DECLINED)
                        block = src.read(min(256 * 1024, item.size - body.size))
                        if not block:
                            raise ValueError(fm._CHANGED)
                        body.append(block)
                    if src.read(1) or fm._identity(path) != identity:
                        raise ValueError(fm._CHANGED)
                body.verify(item)
            return tuple(result)
        except BaseException:
            release(result)
            raise

    def _cleanup(self):
        self._stopped.set()
        release(self.files)
        if self._work is not None:
            def discard(future):
                if not future.exception():
                    release(future.result())
            self._work.add_done_callback(discard)
        self.files, self._work = (), None

    def _fail(self, reason):
        self.error = reason
        self._cleanup()
        self.phase = "deny"

    def close(self):
        self._cleanup()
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
                if any(type(row) is not list or len(row) != 2 for row in rows):
                    raise ValueError(_INVALID)
                items = tuple(fm._File(name, digest, size, "") for digest, (name, size) in zip(self.missing, rows))
                validate(items)
                if not self._enabled():
                    return self._fail(_DECLINED)
                self.files = items
                self.phase = "ready"
            elif self.phase == "wait-ready" and payload == b"R":
                self.phase = "send"
                self._next_check = 0
            elif self.phase == "wait-end" and payload == b"E":
                self.close()
            elif self.phase == "read" and payload[:1] == b"D":
                item = self.files[self._index]
                if item.content is None:
                    item = replace(item, content=Payload())
                    self.files = self.files[:self._index] + (item,) + self.files[self._index + 1:]
                if len(payload) - 1 != min(item.size - item.content.size, _CHUNK):
                    raise ValueError(_INVALID)
                item.content.append(payload[1:])
                self.received += len(payload) - 1
                if item.content.size == item.size:
                    item.content.verify(item)
                    self._index += 1
                    if self._index == len(self.files):
                        self.phase = "end"
            else:
                raise ValueError(_INVALID)
            self._idle = time.monotonic() + _IDLE
        except (ValueError, TypeError, UnicodeError, RecursionError, OSError):
            self._fail(_INVALID)

    def step(self, send):
        if self.done:
            return
        now = time.monotonic()
        if now >= min(self._until, self._idle):
            self._fail(_TIMEOUT)
        elif not self.error and (now >= self._next_check or self.phase in {"list", "ready", "end"}):
            self._next_check = now + 0.2
            if not self._enabled():
                self._fail(_DECLINED)
        if self.phase == "staging" and self._work.done():
            try:
                self.files = self._work.result()
                self._work = None
                if not self._enabled():
                    raise ValueError(_DECLINED)
                self.phase = "list"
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
                try:
                    chunk = item.content.chunk(self._offset, min(item.size - self._offset, _CHUNK))
                except (ValueError, OSError):
                    return self._fail(_INVALID)
                if not send(b"D" + chunk):
                    break
                self._idle = now + _IDLE
                self._offset += len(chunk)
                if self._offset == item.size:
                    self._index += 1
                    self._offset = 0
                    if self._index == len(self.files):
                        self.phase = "wait-end"
                        break
