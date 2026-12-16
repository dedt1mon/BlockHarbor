"""Random-access Development cache of immutable publisher JARs.

A range recipe is only a storage optimization. The expected size and digest
always come from the application's existing, independent release catalogs.
Never load code from a cache index or use it to choose a URL or path.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import struct

from . import lifecycle, product

FILE = "builtins-v1.bin"
PACK = Path(__file__).resolve().parents[1] / "bundled" / "e4steam" / FILE
HEADER = struct.Struct("<8sI")
MAGIC = b"BHPINS1\0"
ENTRY = struct.Struct("<32sII")
SPAN = struct.Struct("<II")
MAX_BYTES = 64 * 1024**2
MAX_PARTS = 8192
MAX_FILES = 128


def read(path, size, digest, algorithm):
    if algorithm not in ("sha256", "sha512") or not 0 < size <= 24 * 1024**2:
        return None
    key = bytes.fromhex(digest)[:32]
    length = path.stat().st_size
    if length > MAX_BYTES or path.resolve() != path or not path.is_file():
        return None
    with path.open("rb") as stream:
        magic, count = HEADER.unpack(stream.read(HEADER.size))
        if magic != MAGIC or not 0 < count <= MAX_FILES:
            return None
        index = stream.read(count * ENTRY.size)
        if len(index) != count * ENTRY.size:
            return None
        for saved, start, parts in ENTRY.iter_unpack(index):
            if saved != key:
                continue
            if not 0 < parts <= MAX_PARTS or start + parts * SPAN.size > length:
                return None
            stream.seek(start)
            ranges = stream.read(parts * SPAN.size)
            if len(ranges) != parts * SPAN.size:
                return None
            result = bytearray()
            for i, (offset, n) in enumerate(SPAN.iter_unpack(ranges)):
                if not i % 256:
                    lifecycle.check()
                if not 0 < n <= size - len(result) or offset + n > length:
                    return None
                stream.seek(offset)
                result.extend(stream.read(n))
            if len(result) == size and hashlib.new(algorithm, result).hexdigest() == digest:
                return bytes(result)
            return None
    return None


def lookup(size, digest, algorithm):
    if not product.game_features_enabled():
        return None
    try:
        return read(PACK, size, digest, algorithm)
    except lifecycle.OperationCancelled:
        raise
    except (OSError, ValueError, RuntimeError, struct.error):
        return None  # fall back to normal pinned publisher downloads
