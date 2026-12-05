"""Inspect game archives and publish verified files without replacing user content."""

import hashlib
import json
import os
import struct
import tomllib
import zipfile
import zlib
from contextlib import contextmanager
from functools import lru_cache

from . import lifecycle


@lru_cache(maxsize=1)
def _windows_file_api():
    import ctypes
    import msvcrt

    query = ctypes.WinDLL("kernel32", use_last_error=True).DeviceIoControl
    query.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
                     ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
                     ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
    query.restype = ctypes.c_int
    return ctypes, msvcrt, query


def _usn_stamp(raw):
    if len(raw) < 8:
        return None
    length, major, _minor = struct.unpack_from("<IHH", raw)
    if major not in (2, 3) or length > len(raw) or length < (60 if major == 2 else 76):
        return None
    reference_bytes = 8 if major == 2 else 16
    number = struct.unpack_from("<q", raw, 8 + 2 * reference_bytes)[0]
    if number <= 0:
        return None
    return f"usn:{major}:{raw[8:8 + reference_bytes].hex()}:{number}"


def _content_stamp(file):
    """Safe slower fallback for filesystems without a change-time query."""
    digest = hashlib.sha256()
    with file.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            lifecycle.check()
            digest.update(block)
    return "sha256:" + digest.hexdigest()


def _windows_change_token(file):
    # Windows creation time is not a change counter, and even FILE_BASIC_INFO
    # ChangeTime collided for rapid same-size writes in native Windows CI.
    # Read a per-file journal sequence and file reference where supported;
    # never create/modify a volume journal or require elevated permissions.
    try:
        ctypes, msvcrt, query = _windows_file_api()
        with file.open("rb") as stream:
            request = ctypes.create_string_buffer(struct.pack("<HH", 2, 3))
            response = ctypes.create_string_buffer(4096)
            returned = ctypes.c_uint32()
            if query(msvcrt.get_osfhandle(stream.fileno()), 0x000900EB,
                     request, 4, response, len(response), ctypes.byref(returned), None):
                token = _usn_stamp(response.raw[:returned.value])
                if token is not None:
                    return token
    except (OSError, ImportError, AttributeError):
        pass
    # A content fingerprint is real evidence, not a guessed replacement time.
    # Keeping it stable also preserves before/after file-change guards.
    return _content_stamp(file)


def file_stamp(file):
    st = file.stat()
    change = _windows_change_token(file) if os.name == "nt" else st.st_ctime_ns
    return st.st_size, st.st_mtime_ns, change


@lru_cache(maxsize=1024)
def file_hash(file, stamp, algorithm):
    with file.open("rb") as stream:
        if lifecycle.current_scope() is None:
            return hashlib.file_digest(stream, algorithm).hexdigest()
        digest = hashlib.new(algorithm)
        while True:
            lifecycle.check()
            chunk = stream.read(1024 * 1024)
            if not chunk:
                return digest.hexdigest()
            digest.update(chunk)


DESCRIPTORS = (
    "fabric.mod.json",
    "quilt.mod.json",
    "META-INF/mods.toml",
    "META-INF/neoforge.mods.toml",
    "mcmod.info",
)


def zip_directory(stream, *, max_entries, max_directory_size, allow_zip64=False):
    """Validate the actual central directory before ZipFile allocates ZipInfo.

    Only an exact directory/EOCD layout is accepted. In particular, do not let
    ZipFile's concatenated-archive fallback reinterpret a checked offset, and
    do not trust the EOCD entry count without walking the bounded directory.
    This inspects metadata only; callers still validate paths and payloads.
    """
    def invalid(message):
        raise zipfile.BadZipFile(message)

    length = stream.seek(0, os.SEEK_END)
    stream.seek(max(0, length - 65557))
    tail = stream.read(65557)
    # Match ZipFile's no-comment fast path before its last-signature search.
    offset = (len(tail) - 22 if len(tail) >= 22 and tail[-22:-18] == b"PK\x05\x06"
              and tail[-2:] == b"\0\0" else tail.rfind(b"PK\x05\x06"))
    if offset < 0 or len(tail) - offset < 22:
        invalid("Не найден полный конец каталога ZIP.")
    end = length - len(tail) + offset
    _, disk, central_disk, here, count, size, location, comment = struct.unpack_from("<4s4H2IH", tail, offset)
    if disk or central_disk or here != count or offset + 22 + comment != len(tail):
        invalid("Каталог ZIP повреждён или разделён на несколько томов.")

    directory_end = end
    locator = b""
    if end >= 20:
        stream.seek(end - 20)
        locator = stream.read(20)
    if locator.startswith(b"PK\x06\x07"):
        if not allow_zip64 or len(locator) != 20 or end < 76:
            invalid("ZIP64 недоступен для этого вида проверки архива.")
        _, record_disk, record_offset, disks = struct.unpack("<4sIQI", locator)
        directory_end = end - 76
        if record_disk or disks != 1 or record_offset != directory_end:
            invalid("Неподдерживаемое смещение каталога ZIP64.")
        stream.seek(record_offset)
        record = stream.read(56)
        if len(record) != 56 or record[:4] != b"PK\x06\x06":
            invalid("Не найдена полная запись каталога ZIP64.")
        _, record_size, _made, _needed, disk, central_disk, here64, count64, size64, location64 = struct.unpack("<4sQ2H2I4Q", record)
        if (record_size != 44 or disk or central_disk or here64 != count64
                or count not in (count64, 0xFFFF) or here not in (here64, 0xFFFF)
                or size not in (size64, 0xFFFFFFFF) or location not in (location64, 0xFFFFFFFF)):
            invalid("Записи каталога ZIP и ZIP64 противоречат друг другу.")
        count, size, location = count64, size64, location64
    elif size == 0xFFFFFFFF or location == 0xFFFFFFFF:
        invalid("Отсутствует обязательный каталог ZIP64.")

    if not 0 < count <= max_entries or not 46 * count <= size <= max_directory_size:
        invalid("Каталог ZIP превышает допустимое число записей или размер.")
    if location + size != directory_end:
        invalid("Неподдерживаемое смещение каталога ZIP; выбери обычный ZIP/JAR без склеенных архивов.")

    stream.seek(location)
    remaining, actual, names = size, 0, set()
    while remaining:
        lifecycle.check()
        if actual >= count or remaining < 46:
            invalid("Число записей ZIP не совпадает с каталогом.")
        header = stream.read(46)
        if len(header) != 46 or header[:4] != b"PK\x01\x02":
            invalid("Повреждена запись каталога ZIP.")
        if struct.unpack_from("<H", header, 34)[0]:
            invalid("Многотомные записи ZIP не поддерживаются.")
        name_size, extra_size, comment_size = struct.unpack_from("<3H", header, 28)
        entry_size = 46 + name_size + extra_size + comment_size
        if not name_size or entry_size > remaining:
            invalid("Запись выходит за пределы каталога ZIP.")
        raw_name = stream.read(name_size)
        if len(raw_name) != name_size:
            invalid("Имя файла в каталоге ZIP передано не полностью.")
        try:
            flags = struct.unpack_from("<H", header, 8)[0]
            name = raw_name.decode("utf-8" if flags & 0x800 else "cp437")
        except UnicodeDecodeError:
            invalid("Некорректная кодировка имени файла в ZIP.")
        if "\0" in name or name in names:
            invalid("В ZIP повторяется имя файла или используется неоднозначное имя.")
        names.add(name)
        stream.seek(extra_size + comment_size, os.SEEK_CUR)
        remaining -= entry_size
        actual += 1
    if actual != count:
        invalid("Число записей ZIP не совпадает с каталогом.")
    stream.seek(0)
    return actual


@contextmanager
def metadata_zip(source, *, max_entries=32768, max_directory_size=16 * 1024**2, allow_zip64=False):
    owned = not hasattr(source, "read")
    stream = open(source, "rb") if owned else source
    try:
        count = zip_directory(stream, max_entries=max_entries,
                              max_directory_size=max_directory_size, allow_zip64=allow_zip64)
        with zipfile.ZipFile(stream) as archive:
            if len(archive.infolist()) != count:
                raise zipfile.BadZipFile("Каталог ZIP изменился во время проверки.")
            yield archive
    finally:
        if owned:
            stream.close()


def read_archive_entry(jar, label, limit):
    """Read a bounded entry, including its compressed input, without extraction."""
    try:
        entry = jar.getinfo(label)
        if (entry.file_size > limit or entry.compress_size > limit + 65536 or entry.flag_bits & 1
                or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
            return None
        with jar.open(entry) as source:
            data = source.read(limit + 1)
        return data if len(data) <= limit else None
    except (KeyError, OSError, ValueError, RuntimeError, zipfile.BadZipFile, zlib.error):
        return None


def legacy_mods(data):
    """Forge writers use either a raw array or the versioned modList envelope."""
    rows = data.get("modList") if isinstance(data, dict) else data
    return [row for row in rows[:512] if isinstance(row, dict)] if isinstance(rows, list) else []


def read_descriptor(jar, label):
    """Read at most one MiB of declarative metadata without extracting the archive."""
    try:
        raw = read_archive_entry(jar, label, 1024 * 1024)
        if raw is None:
            return {}
        text = raw.decode("utf-8-sig")
        data = tomllib.loads(text) if label.endswith(".toml") else json.loads(text)
        if label == "mcmod.info":
            return {"modList": legacy_mods(data)}
        return data if isinstance(data, dict) else {}
    except (KeyError, OSError, ValueError, RuntimeError, RecursionError, zipfile.BadZipFile, zlib.error):
        return {}


@lru_cache(maxsize=2048)
def mod_info(file, stamp):
    """Identify all declared mod IDs for duplicate detection across loaders."""
    ids = set()
    version = ""
    try:
        with metadata_zip(file) as jar:
            for label in DESCRIPTORS:
                data = read_descriptor(jar, label)
                if not data:
                    continue
                if label == "mcmod.info":
                    for mod in data["modList"]:
                        key = mod.get("modid")
                        if isinstance(key, str) and key:
                            ids.add(key.lower())
                            if isinstance(mod.get("version"), str):
                                version = mod["version"]
                elif label.endswith(".toml"):
                    for m in data.get("mods", []):
                        if isinstance(m, dict) and isinstance(m.get("modId"), str):
                            ids.add(m["modId"].lower())
                else:
                    if label == "quilt.mod.json":
                        data = data.get("quilt_loader", {})
                    if not isinstance(data, dict):
                        continue
                    ids.add(str(data.get("id", "")).lower())
                    version = str(data.get("version", ""))
                    for provided in data.get("provides", []):
                        key = (
                            provided.get("id")
                            if isinstance(provided, dict)
                            else provided
                        )
                        if isinstance(key, str):
                            ids.add(key.lower())
    except (OSError, TypeError, ValueError, zipfile.BadZipFile, RuntimeError, zlib.error):
        pass
    return frozenset(ids), version


def publish_new(source, target):
    if os.name == "nt":
        os.rename(
            source, target
        )  # On Windows rename does not overwrite an existing file.
    else:
        os.link(source, target)
