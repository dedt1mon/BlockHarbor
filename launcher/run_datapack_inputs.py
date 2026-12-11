"""Bounded selected global ZIP inputs, without world or consumer attestation.

This module never opens a user-supplied path or extracts an archive. The caller
owns the retained binary stream and its filesystem/hash binding. Validation
recognizes ordinary ZIP structure and a datapack metadata declaration; it does
not establish Minecraft compatibility, Paxi selection, or a running world.
"""

from __future__ import annotations

import os
from pathlib import PurePosixPath
import re
import stat
import struct
import unicodedata
import zipfile
import zlib

from . import lifecycle, modfiles


POLICY = "explicit-shared-datapack-zips-v1"
PROJECTED_POLICY = "explicit-shared-neoforge-datapack-zips-v1"
SCOPE = "explicit-with-datapack-zips-v1"
PROJECTED_SCOPE = "explicit-neoforge-with-datapack-zips-v1"
MAX_SELECTED = 32
MAX_FILE_BYTES = 64 * 1024**2
MAX_TOTAL_BYTES = 256 * 1024**2
MAX_EXPANDED_BYTES = 256 * 1024**2
MAX_ARCHIVE_ENTRIES = 4096
MAX_METADATA_BYTES = 64 * 1024
MAX_DIRECTORY_BYTES = 2 * 1024**2
MAX_COMPRESSION_RATIO = 200
_SMALL_MEMBER_ALLOWANCE = 1024**2
_CHUNK = 64 * 1024
_LOCAL_HEADER = struct.Struct("<4s5H3I2H")
_BAD_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_DEVICE_NAME = re.compile(r"^(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)", re.I)

PATH_ERROR = "Выбран недопустимый путь общего ZIP-датапака."
LIMIT_ERROR = "Выбор общих ZIP-датапаков превышает допустимый размер."
ARCHIVE_ERROR = "Выбранный ZIP-датапак повреждён или превышает допустимые ограничения."


def is_path(value):
    """Recognize only an immediate, lowercase .zip in either reviewed root."""
    if not isinstance(value, str) or not 1 <= len(value) <= 512:
        return False
    try:
        value.encode("utf-8")
    except UnicodeError:
        return False
    parts = tuple(value.split("/"))
    name = parts[-1]
    # Keep the selected basename portable under the same filename constraints
    # as store.clean_filename, without importing a catalogue-owning service.
    return (parts[:-1] in (("datapacks",), ("config", "paxi", "datapacks"))
            and 1 <= len(name) <= 180 and not name.startswith(".")
            and not name.endswith((".", " ")) and not _BAD_NAME.search(name)
            and not _DEVICE_NAME.search(name) and name.endswith(".zip"))


def validate_paths(paths):
    """Validate selected relative names without inspecting the filesystem."""
    if not isinstance(paths, (list, tuple)) or len(paths) > MAX_SELECTED:
        raise ValueError(LIMIT_ERROR)
    if any(not is_path(value) for value in paths):
        raise ValueError(PATH_ERROR)
    canonical = {unicodedata.normalize("NFC", value).casefold() for value in paths}
    if len(canonical) != len(paths):
        raise ValueError(PATH_ERROR)
    return tuple(sorted(paths))


def _register(entry, seen, spellings, kinds):
    original = entry.filename
    directory = entry.is_dir()
    name = original[:-1] if directory else original
    path = PurePosixPath(name)
    if (not name or len(name) > 512 or len(path.parts) > 32
            or "\\" in name or path.is_absolute() or str(path) != name
            or original != entry.orig_filename
            or any(part in {".", ".."} or ":" in part
                   or any(ord(char) < 32 or ord(char) == 127 for char in part)
                   for part in path.parts)):
        raise ValueError(ARCHIVE_ERROR)
    key = unicodedata.normalize("NFC", name).casefold()
    if key in seen:
        raise ValueError(ARCHIVE_ERROR)
    seen.add(key)
    # Bind implicit parents too: Data/a and data/b are ambiguous even though
    # their complete paths differ. An explicit directory may follow its child.
    for count in range(1, len(path.parts) + 1):
        prefix = "/".join(path.parts[:count])
        folded = unicodedata.normalize("NFC", prefix).casefold()
        is_directory = count < len(path.parts) or directory
        if ((folded in spellings and spellings[folded] != prefix)
                or (folded in kinds and kinds[folded] != is_directory)):
            raise ValueError(ARCHIVE_ERROR)
        spellings[folded], kinds[folded] = prefix, is_directory
    mode = stat.S_IFMT(entry.external_attr >> 16)
    if (mode not in ({0, stat.S_IFDIR} if directory else {0, stat.S_IFREG})
            or not directory and entry.external_attr & 0x10
            or directory and entry.file_size):
        raise ValueError(ARCHIVE_ERROR)


def _descriptor(stream, entry, offset, boundary):
    """Require a complete ordinary descriptor inside this member's extent."""
    available = boundary - offset
    if available < 12:
        raise ValueError(ARCHIVE_ERROR)
    stream.seek(offset)
    raw = stream.read(min(16, available))
    if len(raw) != min(16, available):
        raise ValueError(ARCHIVE_ERROR)
    expected = (entry.CRC, entry.compress_size, entry.file_size)
    # A CRC may itself equal the optional signature. Compare both complete
    # 32-bit forms instead of unconditionally treating those bytes as a marker.
    plain = struct.unpack("<3I", raw[:12]) == expected
    signed = len(raw) == 16 and raw[:4] == b"PK\x07\x08" and struct.unpack("<3I", raw[4:]) == expected
    if not (plain or signed):
        raise ValueError(ARCHIVE_ERROR)


def _member(archive, stream, entry, archive_size, *, boundary, retain=False):
    # ZipFile.open validates the matching local name, supported header flags
    # and overlapping records. Do not use ZipExtFile.read for the body: it can
    # stop at a forged smaller uncompressed size while a deflate stream remains.
    with archive.open(entry):
        pass
    stream.seek(entry.header_offset)
    raw = stream.read(_LOCAL_HEADER.size)
    if len(raw) != _LOCAL_HEADER.size:
        raise ValueError(ARCHIVE_ERROR)
    signature, _version, flags, method, _time, _date, crc, compressed, expanded, name_size, extra_size = _LOCAL_HEADER.unpack(raw)
    if (signature != b"PK\x03\x04" or flags != entry.flag_bits or method != entry.compress_type
            or _version > 20 or entry.extract_version > 20):
        raise ValueError(ARCHIVE_ERROR)
    # These bounded archives never need ZIP64. A streaming data descriptor may
    # leave zero placeholders, but contradictory nonzero header values fail.
    expected = (entry.CRC, entry.compress_size, entry.file_size)
    if flags & 8:
        if any(actual not in (0, wanted) for actual, wanted in zip((crc, compressed, expanded), expected)):
            raise ValueError(ARCHIVE_ERROR)
    elif (crc, compressed, expanded) != expected:
        raise ValueError(ARCHIVE_ERROR)
    start = entry.header_offset + _LOCAL_HEADER.size + name_size + extra_size
    end = start + entry.compress_size
    if start < _LOCAL_HEADER.size or end > boundary or boundary > archive_size:
        raise ValueError(ARCHIVE_ERROR)
    if flags & 8:
        _descriptor(stream, entry, end, boundary)
    stream.seek(start)
    remaining, actual, checksum = entry.compress_size, 0, 0
    retained = []
    inflater = zlib.decompressobj(-15) if method == zipfile.ZIP_DEFLATED else None

    def accept(block):
        nonlocal actual, checksum
        actual += len(block)
        if actual > entry.file_size or actual > MAX_EXPANDED_BYTES:
            raise ValueError(ARCHIVE_ERROR)
        checksum = zlib.crc32(block, checksum)
        if retain:
            if actual > MAX_METADATA_BYTES:
                raise ValueError(ARCHIVE_ERROR)
            retained.append(block)

    while remaining:
        lifecycle.check()
        amount = min(_CHUNK, remaining)
        block = stream.read(amount)
        if not isinstance(block, bytes) or len(block) != amount:
            raise ValueError(ARCHIVE_ERROR)
        remaining -= amount
        if inflater is None:
            accept(block)
            continue
        while True:
            lifecycle.check()
            limit = min(_CHUNK, max(1, entry.file_size - actual + 1))
            output = inflater.decompress(block, limit)
            accept(output)
            if inflater.unused_data or inflater.eof and remaining:
                raise ValueError(ARCHIVE_ERROR)
            block = inflater.unconsumed_tail
            if not block and (len(output) < limit or inflater.eof):
                break
    if (actual != entry.file_size or checksum & 0xFFFFFFFF != entry.CRC
            or inflater is not None and (not inflater.eof or inflater.unused_data or inflater.unconsumed_tail)):
        raise ValueError(ARCHIVE_ERROR)
    return b"".join(retained) if retain else None


def validate_archive(stream):
    """Validate an already retained seekable binary stream; return None.

    The caller's stream stays open and its original position is restored.
    Invalid structure, unsupported compression, and bounded-size failures all
    raise ValueError. Lifecycle cancellation propagates unchanged.
    """
    position, succeeded = None, False
    try:
        if isinstance(stream, (str, bytes, bytearray, memoryview, os.PathLike)) or any(
                not callable(getattr(stream, name, None)) for name in ("read", "seek", "tell")):
            raise ValueError(ARCHIVE_ERROR)
        position = stream.tell()
        if type(position) is not int or position < 0 or not isinstance(stream.read(0), bytes):
            raise ValueError(ARCHIVE_ERROR)
        stream.seek(0, os.SEEK_END)
        size = stream.tell()
        if type(size) is not int or not 0 < size <= MAX_FILE_BYTES:
            raise ValueError(ARCHIVE_ERROR)
        stream.seek(0)
        with modfiles.metadata_zip(stream, max_entries=MAX_ARCHIVE_ENTRIES,
                                   max_directory_size=MAX_DIRECTORY_BYTES) as archive:
            entries = archive.infolist()
            seen, spellings, kinds = set(), {}, {}
            total, metadata = 0, None
            for entry in entries:
                lifecycle.check()
                _register(entry, seen, spellings, kinds)
                if (entry.flag_bits & ~0x080E
                        or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                        or entry.compress_type == zipfile.ZIP_STORED and entry.flag_bits & 6
                        or entry.file_size > MAX_EXPANDED_BYTES or entry.compress_size > size):
                    raise ValueError(ARCHIVE_ERROR)
                # 200:1 caps large expansions; the one-MiB small-member floor
                # permits tiny repetitive JSON/functions. The 256-MiB aggregate
                # bound still covers every member, including this allowance.
                if entry.file_size > max(_SMALL_MEMBER_ALLOWANCE, entry.compress_size * MAX_COMPRESSION_RATIO):
                    raise ValueError(ARCHIVE_ERROR)
                total += entry.file_size
                if total > MAX_EXPANDED_BYTES:
                    raise ValueError(ARCHIVE_ERROR)
                if entry.filename == "pack.mcmeta":
                    metadata = entry
            if metadata is None or not 0 < metadata.file_size <= MAX_METADATA_BYTES:
                raise ValueError(ARCHIVE_ERROR)
            # metadata_zip already validated the exact central-directory layout.
            # Bind descriptor reads to ZipFile's parsed record extents, including
            # the last member, whose successor is the central directory itself.
            central = archive.start_dir
            offsets = sorted(entry.header_offset for entry in entries)
            if (type(central) is not int or not 0 < central <= size
                    or len(set(offsets)) != len(offsets)
                    or any(type(offset) is not int or not 0 <= offset < central for offset in offsets)):
                raise ValueError(ARCHIVE_ERROR)
            boundaries = dict(zip(offsets, (*offsets[1:], central)))
            raw = _member(archive, stream, metadata, size,
                          boundary=boundaries[metadata.header_offset], retain=True)
            from . import datapacks
            # An unknown target validates the existing metadata grammar without
            # turning its declaration into a supported Minecraft-version claim.
            datapacks.declared_compatibility(datapacks._json(raw), "")
            for entry in entries:
                if entry is not metadata:
                    _member(archive, stream, entry, size, boundary=boundaries[entry.header_offset])
        stream.seek(0, os.SEEK_END)
        if stream.tell() != size:
            raise ValueError(ARCHIVE_ERROR)
        succeeded = True
    except lifecycle.OperationCancelled:
        raise
    except (OSError, ValueError, TypeError, AttributeError, OverflowError, EOFError,
            RuntimeError, zipfile.BadZipFile, struct.error, zlib.error) as error:
        raise ValueError(ARCHIVE_ERROR) from error
    finally:
        if position is not None:
            try:
                stream.seek(position)
            except (OSError, ValueError, TypeError, AttributeError):
                if succeeded:
                    raise ValueError(ARCHIVE_ERROR) from None
