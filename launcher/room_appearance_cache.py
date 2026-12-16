"""Private, bounded PNG storage for one owned game process and appearance run."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import secrets
import struct
import threading
import zlib

from . import execution_world_route as paths, run_manifest, skin_sync, skins
from .room_appearance_protocol import MAX_MEMBERS, MAX_PNG, identity, model, require
from .room_join_adapter import _read

MAX_BLOBS = MAX_MEMBERS * 2 + 4


def normalized(raw, skin_model):
    """Remove ancillary metadata and expand legacy Classic UVs before sharing."""
    model(skin_model)
    require(type(raw) is bytes and 0 < len(raw) <= 1024 * 1024)
    pixels = skin_sync._texture(raw, skin_model)
    require(0 < len(pixels) <= MAX_PNG and skins._load_skin(pixels).size == (64, 64))
    return pixels


def pixel_png(raw, skin_model):
    """Accept pixel-only RGBA PNG from either the Python or owned Java encoder.

    Encoding bytes need not equal Pillow's deflate stream. Retaining them keeps
    a game event's content ID stable through its acknowledgement and relay.
    """
    model(skin_model)
    require(type(raw) is bytes and 33 <= len(raw) <= MAX_PNG and raw[:8] == b"\x89PNG\r\n\x1a\n")
    position, seen_data, ended, compressed = 8, False, False, bytearray()
    while position < len(raw):
        require(position + 12 <= len(raw))
        length = struct.unpack("!I", raw[position:position + 4])[0]
        kind = raw[position + 4:position + 8]
        require(length <= MAX_PNG and position + 12 + length <= len(raw) and not ended)
        require(zlib.crc32(raw[position + 4:position + 8 + length]) & 0xffffffff
                == struct.unpack("!I", raw[position + 8 + length:position + 12 + length])[0])
        if position == 8:
            require(kind == b"IHDR" and length == 13
                    and raw[position + 8:position + 21] == struct.pack("!IIBBBBB", 64, 64, 8, 6, 0, 0, 0))
        elif kind == b"IDAT":
            seen_data = True
            compressed.extend(raw[position + 8:position + 8 + length])
        else:
            require(kind == b"IEND" and length == 0 and seen_data)
            ended = True
        position += length + 12
    require(ended and position == len(raw))
    try:
        decoder = zlib.decompressobj()
        scanlines = decoder.decompress(bytes(compressed), 64 * 257 + 1)
        require(decoder.eof and not decoder.unused_data and not decoder.unconsumed_tail
                and len(scanlines) == 64 * 257 and all(scanlines[offset] <= 4 for offset in range(0, len(scanlines), 257)))
    except zlib.error:
        raise ValueError("Некорректный PNG скина комнаты.") from None
    require(skins._load_skin(raw).size == (64, 64))
    return raw


def read_wardrobe(root, digest, skin_model):
    identity(digest, digest=True)
    source = Path(root).absolute() / "skins" / (digest + ".png")
    raw = _read(source, 1024 * 1024)
    require(hashlib.sha256(raw).hexdigest() == digest)
    return normalized(raw, skin_model)


class AppearanceCache:
    def __init__(self, directory):
        self.directory = Path(directory).absolute()
        require(self.directory.resolve() == self.directory)
        run_manifest._ordinary(self.directory, directory=True)
        self._parents = paths._parents(self.directory / "blobs")
        self._lock = threading.RLock()
        self._scope = None
        self._closed = False
        for name in ("blobs", "events", "received"):
            folder = self.directory / name
            if not folder.exists():
                folder.mkdir(mode=0o700)
            run_manifest._ordinary(folder, directory=True)
        self._folders = {name: paths._parents(self.directory / name / "placeholder")
                         for name in ("blobs", "events", "received")}

    def _check(self, name):
        require(not self._closed)
        paths._check_parents(self._parents)
        paths._check_parents(self._folders[name])

    def _path(self, name, digest):
        identity(digest, digest=True)
        self._check(name)
        return self.directory / name / (digest + ".png")

    def _read(self, name, digest):
        target = self._path(name, digest)
        raw = _read(target, MAX_PNG)
        require(hashlib.sha256(raw).hexdigest() == digest)
        self._check(name)
        return raw

    def _write(self, name, digest, raw):
        target = self._path(name, digest)
        require(type(raw) is bytes and 0 < len(raw) <= MAX_PNG and hashlib.sha256(raw).hexdigest() == digest)
        if os.path.lexists(target):
            require(self._read(name, digest) == raw)
            return target
        count = 0
        for path in target.parent.iterdir():
            require(path.name.endswith(".png"))
            identity(path.stem, digest=True)
            run_manifest._ordinary(path, private=True)
            count += 1
        require(count < MAX_BLOBS)
        temporary = target.parent / ("pending-" + secrets.token_hex(16) + ".tmp")
        owned = None
        try:
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                owned = os.fstat(stream.fileno())
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            self._check(name)
            require(not os.path.lexists(target))
            os.replace(temporary, target)
            self._check(name)
            return target
        finally:
            # A detected directory swap must not turn cleanup into deletion
            # of an unrelated same-named file in its replacement directory.
            try:
                self._check(name)
                current = run_manifest._ordinary(temporary, private=True, missing=True)
                if owned is not None and current is not None and os.path.samestat(owned, current):
                    temporary.unlink()
            except (OSError, ValueError):
                pass

    def put_local(self, raw, skin_model):
        pixels = normalized(raw, skin_model)
        return self.put_pixels(pixels, skin_model)

    def put_pixels(self, raw, skin_model):
        pixels = pixel_png(raw, skin_model)
        digest = hashlib.sha256(pixels).hexdigest()
        with self._lock:
            self._write("blobs", digest, pixels)
        return digest, pixels

    def read_local(self, digest):
        with self._lock:
            return self._read("blobs", digest)

    def read_event(self, event):
        with self._lock:
            raw = self._read("events", event["sha256"])
            require(len(raw) == event["size"])
            return pixel_png(raw, event["model"])

    def scope(self, scope):
        identity(scope, optional=True)
        with self._lock:
            if scope != self._scope:
                self._prune("received", set())
                self._scope = scope

    def has_received(self, scope, digest, size):
        with self._lock:
            if self._scope != scope:
                return False
            try:
                return len(self._read("received", digest)) == size
            except FileNotFoundError:
                return False

    def receive(self, scope, digest, raw, skin_model):
        with self._lock:
            require(self._scope == scope and scope is not None)
            identity(digest, digest=True)
            pixels = pixel_png(raw, skin_model)
            require(hashlib.sha256(pixels).hexdigest() == digest)
            self._write("received", digest, pixels)

    def received(self, scope, digest):
        with self._lock:
            require(self._scope == scope and scope is not None)
            return self._read("received", digest)

    def render_blob(self, scope, digest):
        with self._lock:
            raw = self.received(scope, digest)
            self._write("blobs", digest, raw)

    def _prune(self, name, keep):
        self._check(name)
        folder = self.directory / name
        for target in folder.iterdir():
            require(target.name.endswith(".png"))
            identity(target.stem, digest=True)
            run_manifest._ordinary(target, private=True)
            self._check(name)
            if target.stem not in keep:
                target.unlink()

    def retain(self, local_digest, remote_digests):
        keep = {digest for digest in [local_digest, *remote_digests] if digest is not None}
        with self._lock:
            self._prune("blobs", keep)
            self._prune("received", set(remote_digests))

    def clear_room(self, local_digest):
        with self._lock:
            self.scope(None)
            self.retain(local_digest, set())

    def close(self):
        with self._lock:
            if self._closed:
                return
            try:
                for name in ("blobs", "events", "received"):
                    self._prune(name, set())
            finally:
                self._closed = True
