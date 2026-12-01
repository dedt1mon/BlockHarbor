"""Read BlockHarbor's PE overlay before an optional Authenticode certificate.

This checks structure and the package digest, not publisher trust. Windows
Authenticode verification remains the signing/release gate's responsibility.
"""

from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass
from pathlib import Path

MAGIC = b"BlockHarborPKG18"
TRAILER_SIZE = 56
MAX_CERTIFICATE_TABLE = 16 * 1024 * 1024


@dataclass(frozen=True)
class Payload:
    start: int
    size: int
    digest: bytes
    footer: int
    certificate_offset: int = 0


def _package_boundary(data: bytes) -> tuple[int, int, bool]:
    """Return (end before certificates, end of PE headers/sections, signed)."""
    length = len(data)
    if length < 64 or data[:2] != b"MZ":
        raise ValueError("Expected the standalone BlockHarbor.exe built by build_windows.py")
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    if pe < 64 or pe > length - 24 or data[pe : pe + 6] != b"PE\0\0\x64\x86":
        raise ValueError("Expected an x64 Windows launcher")
    sections = struct.unpack_from("<H", data, pe + 6)[0]
    optional_size = struct.unpack_from("<H", data, pe + 20)[0]
    optional = pe + 24
    section_table = optional + optional_size
    headers_end = section_table + sections * 40
    if (optional_size < 112 or headers_end > length
            or struct.unpack_from("<H", data, optional)[0] != 0x20B):
        raise ValueError("Invalid Windows PE optional header")
    directory_count = struct.unpack_from("<I", data, optional + 108)[0]
    if directory_count > (optional_size - 112) // 8:
        raise ValueError("Invalid Windows PE data directories")
    image_end = max(headers_end, struct.unpack_from("<I", data, optional + 60)[0])
    for index in range(sections):
        size, start = struct.unpack_from("<II", data, section_table + index * 40 + 16)
        if size:
            if start < headers_end or start > length - size:
                raise ValueError("Invalid Windows PE section bounds")
            image_end = max(image_end, start + size)
    if image_end > length:
        raise ValueError("Invalid Windows PE image bounds")
    offset, size = (0, 0) if directory_count < 5 else struct.unpack_from("<II", data, optional + 144)
    if offset == 0 and size == 0:
        return length, image_end, False
    if (offset < image_end or offset % 8 or size < 8 or size > MAX_CERTIFICATE_TABLE
            or offset > length - size or offset + size != length):
        raise ValueError("Invalid Authenticode certificate table bounds")
    cursor, entries = offset, 0
    while cursor < length:
        if entries >= 1024 or cursor > length - 8:
            raise ValueError("Incomplete Authenticode certificate entry")
        entry_size, revision, kind = struct.unpack_from("<IHH", data, cursor)
        padded = (entry_size + 7) & ~7
        if (entry_size < 8 or padded > length - cursor
                or revision not in (0x100, 0x200) or kind != 2):
            raise ValueError("Invalid Authenticode certificate entry")
        if any(data[cursor + entry_size : cursor + padded]):
            raise ValueError("Invalid Authenticode certificate padding")
        cursor += padded
        entries += 1
    return offset, image_end, True


def inspect_payload(data: bytes, *, verify: bool = True) -> Payload:
    boundary, image_end, signed = _package_boundary(data)
    # Signing may insert only quadword-alignment padding before its certificate
    # table. Never scan the file or accept an undeclared trailing certificate.
    for padding in range(8 if signed else 1):
        end = boundary - padding
        footer = end - TRAILER_SIZE
        if footer < image_end or any(data[end:boundary]):
            continue
        size, digest, magic = struct.unpack_from("<Q32s16s", data, footer)
        if magic != MAGIC or size == 0 or size > footer - image_end:
            continue
        start = footer - size
        if verify and hashlib.sha256(memoryview(data)[start:footer]).digest() != digest:
            raise ValueError("The embedded launcher package failed SHA-256 verification")
        return Payload(start, size, digest, footer, boundary if signed else 0)
    raise ValueError("The launcher has no complete embedded package")


def read_payload(path: Path, *, verify: bool = True) -> Payload:
    return inspect_payload(Path(path).read_bytes(), verify=verify)
