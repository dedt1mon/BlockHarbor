"""Retain the selected bytes observed before one direct Minecraft launch.

These snapshots are local evidence, not an immutable JVM input tree or a room
sharing permission. A writable instance, world inputs and the Java/library
closure remain outside this first capture policy. The legacy .bhshare format
continues to have its own, separate meaning.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import stat
import tempfile
import time
import unicodedata
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from . import lifecycle, modfiles, staging, version_ids
from .modfiles import DESCRIPTORS, metadata_zip, read_descriptor
from .sessions import FileMutex
from .store import LOADERS, clean_filename

FORMAT = "BlockHarborRunManifest/1"
POLICY = "explicit-inputs-v1"
CAPTURE = "captured-before-start"
MAX_FILES = 4000
MAX_FILE = 512 * 1024**2
MAX_BYTES = 8 * 1024**3
MAX_MANIFEST = 4 * 1024**2
MAX_ISSUES = 64
MAX_STORED_BYTES = 16 * 1024**3
MAX_OBJECTS = 64_000
MAX_SNAPSHOTS = 2048
_WINDOWS = os.name == "nt"
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_SHA512 = re.compile(r"[a-f0-9]{128}\Z")
_CODE = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*\Z")
_SHARED = {"config": "config", "defaultconfigs": "config", "scripts": "script", "kubejs": "script"}
_PRIVATE = re.compile(r"(?:accounts?|credentials?|tokens?|sessions?|secrets?|auth|authentication|"
                      r"launcher_accounts|client_secret|api_key|apikey)(?:[._-].*)?\Z", re.I)
_COVERAGE = {"mods": "top-level-archives", "configs": "explicit", "scripts": "explicit",
             "runtime": "identity-only", "world": "not-captured", "complete": False}
_FILE_KEYS = {"path", "kind", "role", "size", "sha256", "sha512"}


def _error(message):
    return ValueError("Снимок состава запуска: " + message)


def _keys(value, expected):
    if not isinstance(value, dict) or set(value) != expected:
        raise _error("неизвестная или повреждённая структура описания.")


def _code(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 64 or not _CODE.fullmatch(value):
        raise _error("недопустимая политика или область проверки.")
    return value


def _path(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 512 or "\\" in value:
        raise _error("недопустимый относительный путь.")
    try:
        value.encode("utf-8")
        parts = tuple(clean_filename(part) for part in value.split("/"))
    except (UnicodeError, ValueError) as error:
        raise _error("недопустимый относительный путь.") from error
    if len(parts) > 24:
        raise _error("слишком много вложенных папок.")
    return parts


def _canonical_path(value):
    return unicodedata.normalize("NFC", value).casefold()


def _validate_paths(paths):
    seen, spellings = set(), {}
    for value in paths:
        parts = _path(value)
        folded = _canonical_path(value)
        if folded in seen:
            raise _error("имена файлов совпадают по регистру или Unicode.")
        seen.add(folded)
        for count in range(1, len(parts) + 1):
            prefix = "/".join(parts[:count])
            key = _canonical_path(prefix)
            if key in spellings and spellings[key] != prefix:
                raise _error("имена папок совпадают по регистру или Unicode.")
            spellings[key] = prefix
    for value in seen:
        parts = value.split("/")
        if any("/".join(parts[:count]) in seen for count in range(1, len(parts))):
            raise _error("файл одновременно указан как папка.")


def _kind(value):
    parts = _path(value)
    if len(parts) == 2 and parts[0] == "mods" and parts[1].lower().endswith((".jar", ".zip")):
        return "mod"
    if len(parts) == 2 and parts[0] == "datapacks":
        from . import run_datapack_inputs
        if run_datapack_inputs.is_path(value):
            return "datapack"
    if len(parts) < 2 or parts[0] not in _SHARED or any(_PRIVATE.fullmatch(part) for part in parts[1:]):
        raise _error("этот путь не разрешён для общих файлов сборки.")
    return _SHARED[parts[0]]


def _runtime(value):
    _keys(value, {"minecraft", "loader", "loaderVersion", "installedId"})
    if value["loader"] not in LOADERS:
        raise _error("неизвестный загрузчик.")
    version, installed = value["minecraft"], value["installedId"]
    pin = value["loaderVersion"]
    if not version_ids.valid(version) or not version_ids.valid(installed) or pin is not None and not version_ids.valid(pin):
        raise _error("недопустимая установленная версия игры или загрузчика.")
    if value["loader"] == "vanilla" and pin is not None:
        raise _error("обычная версия Minecraft не должна иметь версию загрузчика.")
    return {"minecraft": version, "loader": value["loader"], "loaderVersion": pin, "installedId": installed}


def _file(value):
    _keys(value, _FILE_KEYS)
    kind = _kind(value["path"])
    if (value["kind"] != kind or not isinstance(value["role"], str) or value["role"] not in {"unknown", "client"}
            or kind != "mod" and value["role"] != "unknown"):
        raise _error("недопустимая роль файла.")
    size = value["size"]
    if type(size) is not int or not 0 <= size <= MAX_FILE:
        raise _error("недопустимый размер файла.")
    if (not isinstance(value["sha256"], str) or not _HASH.fullmatch(value["sha256"])
            or not isinstance(value["sha512"], str) or not _SHA512.fullmatch(value["sha512"])):
        raise _error("недопустимая контрольная сумма файла.")
    return {key: value[key] for key in ("path", "kind", "role", "size", "sha256", "sha512")}


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def validate_manifest(value):
    """Validate the independent v1 schema and return its canonical content.

    Unknown bounded policy/scope codes remain readable, so a comparator can
    report unknown coverage. This does not grant those policies file access:
    the same strict path and size limits always apply.
    """
    _keys(value, {"format", "capture", "shareable", "policy", "runtime", "coverage", "files"})
    if value["format"] != FORMAT or value["capture"] != CAPTURE or value["shareable"] is not False:
        raise _error("неизвестный формат или неподдерживаемая гарантия снимка.")
    _keys(value["coverage"], {*_COVERAGE, "issues"})
    coverage = {key: _code(value["coverage"][key]) for key in _COVERAGE if key != "complete"}
    if value["coverage"]["complete"] is not False:
        raise _error("эта схема не подтверждает полный состав работающего мира.")
    issues = value["coverage"]["issues"]
    if not isinstance(issues, list) or len(issues) > MAX_ISSUES:
        raise _error("слишком много замечаний к составу.")
    issues = [_code(item) for item in issues]
    if len(set(issues)) != len(issues):
        raise _error("замечания к составу повторяются.")
    coverage.update(complete=False, issues=sorted(issues))
    rows = value["files"]
    if not isinstance(rows, list) or len(rows) > MAX_FILES:
        raise _error("слишком много файлов.")
    rows = [_file(row) for row in rows]
    if any(row["kind"] == "datapack" for row in rows):
        from . import run_datapack_inputs
        if value["policy"] not in {run_datapack_inputs.POLICY, run_datapack_inputs.PROJECTED_POLICY}:
            raise _error("корневые датапаки требуют отдельной политики выбранных ZIP.")
    if sum(row["size"] for row in rows) > MAX_BYTES:
        raise _error("общий размер файлов превышает лимит.")
    objects = {}
    for row in rows:
        identity = (row["size"], row["sha512"])
        if row["sha256"] in objects and objects[row["sha256"]] != identity:
            raise _error("одному объекту приписано разное содержимое.")
        objects[row["sha256"]] = identity
    _validate_paths(row["path"] for row in rows)
    result = {"format": FORMAT, "capture": CAPTURE, "shareable": False, "policy": _code(value["policy"]),
              "runtime": _runtime(value["runtime"]), "coverage": coverage,
              "files": sorted(rows, key=lambda row: row["path"])}
    if len(_canonical(result)) > MAX_MANIFEST:
        raise _error("описание превышает допустимый размер.")
    return result


def manifest_id(value):
    return hashlib.sha256(_canonical(validate_manifest(value))).hexdigest()


def _ordinary(path, *, directory=False, missing=False, private=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        if missing:
            return None
        raise
    if (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400
            or (not stat.S_ISDIR(info.st_mode) if directory else not stat.S_ISREG(info.st_mode))
            or path.resolve() != path or private and info.st_nlink != 1):
        raise _error("файл или папка перенаправлены либо имеют недопустимый тип.")
    return info


def _root(path):
    path = Path(path).absolute()
    _ordinary(path, directory=True)
    return path


def _directory(parent, name, *, create=False):
    _ordinary(parent, directory=True)
    path = parent / name
    if _ordinary(path, directory=True, missing=create) is None:
        with lifecycle.guard():
            _ordinary(parent, directory=True)
            path.mkdir(exist_ok=True)
    _ordinary(path, directory=True)
    return path


def storage_directory(root, *, create=False):
    """Return the product-local namespace after checking its directory boundary."""
    return _directory(_root(root), "run-snapshots", create=create)


def run_directory(root, *, create=False):
    """The launch lifecycle owns compact records in this checked directory."""
    return _directory(storage_directory(root, create=create), "runs", create=create)


def _object_directory(root, *, create=False):
    storage = storage_directory(root, create=create)
    return _directory(_directory(storage, "objects", create=create), "sha256", create=create)


def _inside(root, value):
    parts = _path(value)
    _ordinary(root, directory=True)
    current = root
    for part in parts[:-1]:
        current = current / part
        _ordinary(current, directory=True)
    path = current / parts[-1]
    _ordinary(path)
    return path


def _stamp(info, *, cross_api=False):
    stamp = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
             getattr(info, "st_birthtime_ns", None))
    # CPython's Windows lstat uses birth time for deprecated ctime, while
    # fstat can return ChangeTime (python/cpython#157671). Compare explicit
    # birth time across those APIs, but retain ctime within each API below.
    return stamp if cross_api and _WINDOWS else (*stamp, info.st_ctime_ns)


def _change_token(stream):
    """Query the opened Windows file without the path helper's unbounded fallback."""
    if not _WINDOWS:
        return None
    try:
        ctypes, msvcrt, query = modfiles._windows_file_api()
        import struct
        request = ctypes.create_string_buffer(struct.pack("<HH", 2, 3))
        response, returned = ctypes.create_string_buffer(4096), ctypes.c_uint32()
        if query(msvcrt.get_osfhandle(stream.fileno()), 0x000900EB,
                 request, 4, response, len(response), ctypes.byref(returned), None):
            return modfiles._usn_stamp(response.raw[:returned.value])
    except (OSError, ImportError, AttributeError):
        pass
    return None


def _hash_stream(stream, size, maximum, output=None):
    sha256, sha512, count = hashlib.sha256(), hashlib.sha512(), 0
    while True:
        lifecycle.check()
        block = stream.read(min(1024 * 1024, maximum - count + 1))
        if not block:
            break
        count += len(block)
        if count > maximum or count > size:
            raise _error("файл изменился или превышает допустимый размер.")
        sha256.update(block)
        sha512.update(block)
        if output is not None:
            output.write(block)
    return {"size": count, "sha256": sha256.hexdigest(), "sha512": sha512.hexdigest()}


def _read_file(path, *, output=None, maximum=None, private=False):
    """Hash and optionally retain the same opened bytes; never follow a link."""
    lifecycle.check()
    maximum = MAX_FILE if maximum is None else maximum
    before = _ordinary(path, private=private)
    if before.st_size > maximum:
        raise _error("файл превышает допустимый размер.")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(path, flags)
    with os.fdopen(descriptor, "rb") as stream:
        opened = os.fstat(stream.fileno())
        if (not stat.S_ISREG(opened.st_mode)
                or _stamp(opened, cross_api=True) != _stamp(before, cross_api=True)
                or private and opened.st_nlink != 1):
            raise _error("файл изменился во время чтения.")
        token = _change_token(stream)
        hashes = _hash_stream(stream, before.st_size, maximum, output)
        if _WINDOWS:
            if token is None:
                # Neither ctime nor ChangeTime reliably detects a rapid write
                # with a restored mtime. Repeat a bounded hash on this same
                # handle when no volume change token is available.
                stream.seek(0)
                if _hash_stream(stream, before.st_size, maximum) != hashes:
                    raise _error("файл изменился во время чтения.")
            elif _change_token(stream) != token:
                raise _error("файл изменился во время чтения.")
        closed = os.fstat(stream.fileno())
    after = _ordinary(path, private=private)
    if (_stamp(opened) != _stamp(closed) or _stamp(before) != _stamp(after)
            or hashes["size"] != before.st_size):
        raise _error("файл изменился во время чтения.")
    lifecycle.check()
    return hashes


def _selection(shared_paths):
    from . import run_shared_inputs
    return run_shared_inputs.validate_paths(shared_paths)


def _collect(instance, shared_paths, *, datapack_paths=()):
    _ordinary(instance, directory=True)
    rows, issues, seen = [], set(), set()
    mods = instance / "mods"
    if _ordinary(mods, directory=True, missing=True) is not None:
        count = 0
        # scandir bounds enumeration before allocating a list of arbitrary size.
        with os.scandir(mods) as entries:
            for entry in entries:
                lifecycle.check()
                count += 1
                if count + len(shared_paths) > MAX_FILES:
                    raise _error("слишком много файлов в папке модов.")
                name, path = "mods/" + entry.name, mods / entry.name
                key = _canonical_path(name)
                if key in seen:
                    raise _error("имена файлов совпадают по регистру или Unicode.")
                seen.add(key)
                info = path.lstat()
                if stat.S_ISDIR(info.st_mode):
                    _ordinary(path, directory=True)
                    issues.add("nested-mod-inputs")
                else:
                    _ordinary(path)
                    if path.suffix.lower() in {".jar", ".zip"}:
                        _kind(name)
                        rows.append((name, path, info))
                    else:
                        issues.add("unrecognized-mod-inputs")
    for name in shared_paths:
        lifecycle.check()
        path = _inside(instance, name)
        from . import run_shared_inputs
        info = _ordinary(path, private=True)
        if info.st_size > run_shared_inputs.file_limit(name, datapacks=datapack_paths):
            raise ValueError(run_shared_inputs.LIMIT)
        rows.append((name, path, info))
    if shared_paths:
        selected = set(shared_paths)
        run_shared_inputs.validate_sizes([{"path": name, "size": info.st_size}
                                          for name, _, info in rows if name in selected],
                                         datapacks=datapack_paths)
    if len(rows) > MAX_FILES or sum(info.st_size for _, _, info in rows) > MAX_BYTES:
        raise _error("общий состав превышает допустимый размер.")
    _validate_paths(name for name, _, _ in rows)
    return sorted(rows), sorted(issues)


def _role(path, loader):
    """Read bounded declarative metadata from the already retained bytes only."""
    label = {"fabric": "fabric.mod.json", "quilt": "quilt.mod.json"}.get(loader)
    if label is None:
        return "unknown"
    lifecycle.check()
    try:
        with metadata_zip(path) as archive:
            names = archive.namelist()
            if names.count(label) != 1 or any(other in names for other in DESCRIPTORS if other != label):
                return "unknown"
            data = read_descriptor(archive, label)
            if loader == "fabric" and type(data.get("schemaVersion")) is int and data["schemaVersion"] == 1:
                return "client" if data.get("environment") == "client" else "unknown"
            if loader == "quilt" and type(data.get("schema_version")) is int and data["schema_version"] == 1:
                minecraft = data.get("minecraft")
                if isinstance(data.get("quilt_loader"), dict) and isinstance(minecraft, dict):
                    return "client" if minecraft.get("environment") == "client" else "unknown"
    except lifecycle.OperationCancelled:
        raise
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile):
        pass
    return "unknown"


def _verify(path, entry, *, private=False):
    # Bind this read to the declared bytes, including when a caller has already
    # reserved a finite source/output verification budget for the entry.
    actual = _read_file(path, maximum=entry["size"], private=private)
    if any(actual[key] != entry[key] for key in ("size", "sha256", "sha512")):
        raise _error("содержимое файла не совпадает с контрольными суммами.")


def verified_object(root, file_entry):
    """Return an ordinary CAS file only after checking its actual contents."""
    entry = _file(file_entry)
    path = _object_directory(root) / entry["sha256"]
    _verify(path, entry, private=True)
    return path


def copy_verified_object(root, file_entry, destination, *, on_open=None, preserve_on_error=False):
    """Copy and hash the same open CAS bytes into a new independent file.

    A verified Path followed by a second open would admit a cache replacement
    between verification and copying. This operation binds both to _read_file's
    checked handle, and never overwrites a destination or creates a hard link.
    The caller owns the new directory and must not publish it until all files
    have been copied and the preparation has completed.
    """
    lifecycle.check()
    entry = _file(file_entry)
    source = _object_directory(root) / entry["sha256"]
    return _copy_verified_entry(entry, destination,
        lambda output: _read_file(source, output=output, maximum=entry["size"], private=True),
        on_open=on_open, preserve_on_error=preserve_on_error)


def _copy_verified_entry(file_entry, destination, read, *, on_open=None, preserve_on_error=False):
    """Write only checked reader bytes into a new, independently owned file.

    The reader binds its allowed source and returns the hashes of exactly the
    bytes it wrote. Destination ownership/error rules remain identical for CAS
    and explicit local reuse; this function never chooses a source itself.
    """
    lifecycle.check()
    entry = _file(file_entry)
    destination = Path(destination).absolute()
    parent = _ordinary(destination.parent, directory=True)
    opened = None
    try:
        with destination.open("xb") as output:
            opened = os.fstat(output.fileno())
            current = _ordinary(destination, private=True)
            if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                    or not os.path.samestat(current, opened)
                    or not os.path.samestat(parent, _ordinary(destination.parent, directory=True))):
                raise _error("папка копии изменилась во время подготовки.")
            if on_open is not None:
                # A recoverable writer commits ownership before the first byte.
                on_open(destination, opened)
                lifecycle.check()
                if (not os.path.samestat(opened, _ordinary(destination, private=True))
                        or not os.path.samestat(parent, _ordinary(destination.parent, directory=True))):
                    raise _error("папка копии изменилась во время подготовки.")
            actual = read(output)
            if any(actual[key] != entry[key] for key in ("size", "sha256", "sha512")):
                raise _error("содержимое файла не совпадает с контрольными суммами.")
            output.flush()
            os.fsync(output.fileno())
            written = os.fstat(output.fileno())
            if (not os.path.samestat(opened, written) or written.st_nlink != 1
                    or written.st_size != entry["size"]):
                raise _error("копия файла изменилась во время записи.")
        current = _ordinary(destination, private=True)
        if (not os.path.samestat(opened, current) or current.st_size != entry["size"]
                or not os.path.samestat(parent, _ordinary(destination.parent, directory=True))):
            raise _error("папка копии изменилась во время подготовки.")
        lifecycle.check()
        return destination
    except BaseException:
        # An existing destination was never ours. Also avoid unlinking a file
        # that another writer has put in place of our incomplete copy.
        if opened is not None and not preserve_on_error:
            try:
                if os.path.samestat(opened, destination.lstat()):
                    destination.unlink()
            except OSError:
                pass
        raise


def _read_manifest(root, snapshot_id):
    if not isinstance(snapshot_id, str) or not _HASH.fullmatch(snapshot_id):
        raise _error("недопустимый идентификатор снимка.")
    directory = _directory(storage_directory(root), "manifests")
    path = directory / (snapshot_id + ".json")
    output = io.BytesIO()
    _read_file(path, output=output, maximum=MAX_MANIFEST, private=True)
    raw = output.getvalue()
    try:
        def unique_pairs(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise _error("в описании повторяется поле.")
                result[key] = value
            return result
        value = json.loads(raw, object_pairs_hook=unique_pairs)
        manifest = validate_manifest(value)
    except (ValueError, RecursionError, UnicodeError) as error:
        raise _error("сохранённое описание повреждено.") from error
    if _canonical(manifest) != raw or hashlib.sha256(raw).hexdigest() != snapshot_id:
        raise _error("сохранённое описание не соответствует идентификатору.")
    return manifest


def read_manifest(root, snapshot_id):
    """Read a bounded canonical manifest; this does not verify its CAS objects."""
    lifecycle.check()
    return _read_manifest(root, snapshot_id)


@contextmanager
def _publication_lock(storage):
    """Serialize quota accounting across launcher processes, without blocking X."""
    path = storage / ".publication.lock"
    _ordinary(path, missing=True, private=True)
    mutex = FileMutex(path)
    deadline = time.monotonic() + 30
    try:
        while True:
            lifecycle.check()
            _ordinary(storage, directory=True)
            _ordinary(path, missing=True, private=True)
            if mutex.acquire():
                break
            if time.monotonic() >= deadline:
                raise _error("другое окно ещё сохраняет состав запуска. Повтори позже.")
            lifecycle.wait(0.05)
        info = _ordinary(path, private=True)
        opened = os.fstat(mutex.handle.fileno())
        if not os.path.samestat(info, opened) or not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
            raise _error("файл блокировки был заменён.")
        yield
    finally:
        mutex.close()


def _retained(directory, *, manifests=False):
    _ordinary(directory, directory=True)
    result = {}
    maximum = MAX_SNAPSHOTS if manifests else MAX_OBJECTS
    with os.scandir(directory) as entries:
        for entry in entries:
            lifecycle.check()
            identifier = entry.name[:-5] if manifests and entry.name.endswith(".json") else entry.name
            if (not _HASH.fullmatch(identifier) or manifests and entry.name != identifier + ".json"
                    or len(result) >= maximum):
                raise _error("хранилище снимков содержит слишком много или неизвестные файлы.")
            info = _ordinary(directory / entry.name, private=True)
            if info.st_size > (MAX_MANIFEST if manifests else MAX_FILE):
                raise _error("сохранённый файл превышает лимит хранилища.")
            result[identifier] = info.st_size
    return result


def _publish(root, storage, objects, manifests, staged, snapshot, temporary):
    with _publication_lock(storage):
        retained = _retained(objects)
        documents = _retained(manifests, manifests=True)
        unique = {entry["sha256"]: (source, entry) for source, entry in staged}
        new = {digest: entry["size"] for digest, (_, entry) in unique.items() if digest not in retained}
        document_bytes = 0 if snapshot.snapshot_id in documents else len(snapshot._raw)
        if (len(retained) + len(new) > MAX_OBJECTS or len(documents) + bool(document_bytes) > MAX_SNAPSHOTS
                or sum(retained.values()) + sum(documents.values()) + sum(new.values()) + document_bytes > MAX_STORED_BYTES):
            raise _error("достигнут лимит хранения снимков. Предыдущие снимки сохранены.")
        for source, entry in unique.values():
            lifecycle.check()
            _ordinary(objects, directory=True)
            destination = objects / entry["sha256"]
            if _ordinary(destination, missing=True, private=True) is not None:
                _verify(destination, entry, private=True)
                continue
            with lifecycle.guard():
                _ordinary(objects, directory=True)
                _ordinary(destination, missing=True, private=True)
                os.replace(source, destination)
        lifecycle.check()
        destination = manifests / (snapshot.snapshot_id + ".json")
        if _ordinary(destination, missing=True, private=True) is not None:
            read_manifest(root, snapshot.snapshot_id)
            return
        prepared = temporary / "manifest.json"
        with prepared.open("xb") as output:
            output.write(snapshot._raw)
            output.flush()
            os.fsync(output.fileno())
        with lifecycle.guard():
            _ordinary(manifests, directory=True)
            _ordinary(destination, missing=True, private=True)
            os.replace(prepared, destination)


def import_verified_object(root, manifest, entry, *, read_object, check=lambda: None):
    """Retain one complete authorized object without publishing its recipe.

    A cancelled or disconnected receive can reuse these verified bytes later.
    The manifest must itself be supported and the entry an exact member. This
    does not create a run, a profile, a ready target or a manifest document.
    """
    from . import run_materialize

    value = validate_manifest(manifest)
    entry = _file(entry)
    if not run_materialize.capability(value)["supported"] or entry not in value["files"]:
        raise _error("файл не входит в подтверждённый рецепт получения.")
    if not callable(read_object) or not callable(check):
        raise _error("не подтверждён источник полученного файла.")
    root = _root(root)
    root_info = _ordinary(root, directory=True)
    storage = storage_directory(root, create=True)
    storage_info = _ordinary(storage, directory=True)
    objects = _object_directory(root, create=True)
    object_info = _ordinary(objects, directory=True)
    manifests = _directory(storage, "manifests", create=True)
    manifest_info = _ordinary(manifests, directory=True)

    def bound():
        lifecycle.check()
        check()
        for path, before in ((root, root_info), (storage, storage_info), (objects, object_info), (manifests, manifest_info)):
            if not os.path.samestat(before, _ordinary(path, directory=True)):
                raise _error("папка кэша получения изменилась.")

    bound()
    destination = objects / entry["sha256"]
    if _ordinary(destination, missing=True, private=True) is not None:
        _verify(destination, entry, private=True)
        bound()
        return
    temporary = Path(tempfile.mkdtemp(prefix="room-object-", dir=storage))
    temporary_info = _ordinary(temporary, directory=True)
    copied = temporary / entry["sha256"]
    owned = None
    published = False
    try:
        _copy_verified_entry(entry, copied, lambda output: read_object(entry, output), preserve_on_error=True)
        owned = _ordinary(copied, private=True)
        _verify(copied, entry, private=True)
        bound()
        with _publication_lock(storage):
            bound()
            if not os.path.samestat(temporary_info, _ordinary(temporary, directory=True)):
                raise _error("папка полученного файла изменилась.")
            retained = _retained(objects)
            documents = _retained(manifests, manifests=True)
            if entry["sha256"] in retained:
                _verify(destination, entry, private=True)
                return
            if (len(retained) >= MAX_OBJECTS
                    or sum(retained.values()) + sum(documents.values()) + entry["size"] > MAX_STORED_BYTES):
                raise _error("достигнут лимит хранения снимков. Предыдущие снимки сохранены.")
            if not os.path.samestat(owned, _ordinary(copied, private=True)):
                raise _error("полученный файл был заменён.")
            with lifecycle.guard():
                bound()
                if _ordinary(destination, missing=True, private=True) is not None:
                    _verify(destination, entry, private=True)
                else:
                    os.replace(copied, destination)
                    published = True
    finally:
        try:
            if (published and os.path.samestat(storage_info, _ordinary(storage, directory=True))
                    and os.path.samestat(temporary_info, _ordinary(temporary, directory=True))):
                # Successful rename consumed our candidate. Any remaining
                # file is ambiguous; even a same-inode Windows path stamp
                # cannot rule out a write with restored mtime. Preserve it.
                temporary.rmdir()
        except (OSError, ValueError):
            pass


def import_verified(root, manifest, *, read_object, check=lambda: None):
    """Store a permitted recipe and verified objects, never a local-run record.

    The room service owns peer/offer permission and durable receive intent. This
    narrow storage boundary grants none of those permissions: it accepts only a
    supported canonical input recipe, calls the supplied reader for its exact
    entries, independently rehashes new files and uses the existing bounded CAS
    publication lock. Existing corrupt objects are errors, never overwritten.
    ``check`` can revoke the containing operation before publication. A later
    cancellation may retain verified cache bytes, but cannot create a profile.
    """
    from types import SimpleNamespace
    from . import run_materialize

    lifecycle.check()
    value = validate_manifest(manifest)
    if not run_materialize.capability(value)["supported"]:
        raise _error("этот рецепт нельзя сохранить для подготовки сборки.")
    if not callable(read_object) or not callable(check):
        raise _error("не подтверждён источник полученных файлов.")
    root = _root(root)
    storage = storage_directory(root, create=True)
    objects = _object_directory(root, create=True)
    manifests = _directory(storage, "manifests", create=True)
    parent = _ordinary(storage, directory=True)
    namespace_info = [(path, _ordinary(path, directory=True)) for path in (root, objects, manifests)]
    temporary = Path(tempfile.mkdtemp(prefix="room-import-", dir=storage))
    owned_directory = _ordinary(temporary, directory=True)
    owned = {}
    staged = []
    raw = _canonical(value)
    snapshot = SimpleNamespace(snapshot_id=hashlib.sha256(raw).hexdigest(), _raw=raw)
    published = False
    try:
        check()
        unique = {entry["sha256"]: entry for entry in value["files"]}
        for digest, entry in unique.items():
            lifecycle.check()
            check()
            if (not os.path.samestat(parent, _ordinary(storage, directory=True))
                    or not os.path.samestat(owned_directory, _ordinary(temporary, directory=True))):
                raise _error("папка получаемого рецепта изменилась.")
            destination = objects / digest
            if _ordinary(destination, missing=True, private=True) is not None:
                _verify(destination, entry, private=True)
                continue
            copied = temporary / digest
            _copy_verified_entry(entry, copied, lambda output, selected=entry: read_object(selected, output), preserve_on_error=True)
            owned[copied] = _ordinary(copied, private=True)
            # Do not let a caller's claimed return hashes certify other bytes.
            _verify(copied, entry, private=True)
            staged.append((copied, entry))
        check()
        if (not os.path.samestat(parent, _ordinary(storage, directory=True))
                or not os.path.samestat(owned_directory, _ordinary(temporary, directory=True))):
            raise _error("папка получаемого рецепта изменилась.")
        if any(not os.path.samestat(before, _ordinary(path, directory=True)) for path, before in namespace_info):
            raise _error("папка кэша получения изменилась.")
        _publish(root, storage, objects, manifests, staged, snapshot, temporary)
        published = True
        # A canonical manifest without a local process association is only a
        # retained recipe. RunSnapshots still requires its separate authority.
        return snapshot.snapshot_id
    finally:
        # Never recursively remove a substituted directory or an unknown file.
        try:
            if (published and os.path.samestat(parent, _ordinary(storage, directory=True))
                    and os.path.samestat(owned_directory, _ordinary(temporary, directory=True))):
                # All ordinary new candidates were consumed by publication.
                # A raced existing CAS object or foreign replacement can leave
                # a nonempty directory. Keep those bytes rather than unlinking
                # on the basis of Windows path timestamps alone.
                temporary.rmdir()
        except (OSError, ValueError):
            pass


@dataclass(frozen=True)
class CapturedManifest:
    snapshot_id: str
    _raw: bytes
    _instance: Path
    _instance_identity: tuple
    _shared_paths: tuple
    _input_issues: tuple
    _configuration: object = None
    _shared_parents: tuple = ()
    _datapack_paths: tuple = ()

    @property
    def manifest(self):
        return json.loads(self._raw)

    def recheck(self):
        """Rehash current inputs, outside the short cancellation/spawn guard.

        This catches same-size edits with a restored mtime. It still cannot
        prevent an external writer changing the instance after this check.
        """
        lifecycle.check()
        info = _ordinary(self._instance, directory=True)
        if (info.st_dev, info.st_ino) != self._instance_identity:
            raise _error("папка запуска была заменена.")
        from . import run_shared_inputs
        run_shared_inputs.check_parents(self._shared_parents)
        current, issues = _collect(self._instance, self._shared_paths, datapack_paths=self._datapack_paths)
        wanted = self.manifest["files"]
        if self._configuration is not None:
            from . import execution_configs
            if (not isinstance(self._configuration, execution_configs.SelectedConfig)
                    or not execution_configs.projected_manifest(self.manifest)
                    or self._configuration.entry not in wanted):
                raise _error("не подтверждена политика выбранных общих настроек.")
            self._configuration.require_binding(self._instance, self.manifest["runtime"])
            self._configuration.recheck()
            wanted = [row for row in wanted if row["path"] != execution_configs.CONFIG_PATH]
        if [name for name, _, _ in current] != [row["path"] for row in wanted] or tuple(issues) != self._input_issues:
            raise _error("состав файлов изменился после фиксации.")
        for (_, path, _), entry in zip(current, wanted):
            lifecycle.check()
            _verify(path, entry, private=entry["kind"] != "mod")
        # An added/removed input must not be missed while another file is read.
        final, final_issues = _collect(self._instance, self._shared_paths, datapack_paths=self._datapack_paths)
        if [name for name, _, _ in final] != [name for name, _, _ in current] or final_issues != issues:
            raise _error("состав файлов изменился во время проверки.")
        for (_, _, before), (_, _, after) in zip(current, final):
            if _stamp(before) != _stamp(after):
                raise _error("файл изменился во время проверки состава.")
        if self._configuration is not None:
            self._configuration.recheck()
        run_shared_inputs.check_parents(self._shared_parents)
        lifecycle.check()


def capture(root, instance, runtime, *, shared_paths=(), datapack_paths=(), configuration=None,
            status=lambda _message: None):
    """Capture top-level mod archives and explicitly reviewed config/script files.

    Selection is a local caller policy, never a network-supplied file request.
    All retained content is bounded and independent from the mutable instance.
    An interrupted capture may leave verified, unreferenced CAS objects; it
    never publishes a partially populated manifest or deletes earlier data.
    """
    lifecycle.check()
    runtime, raw_selected = _runtime(runtime), _selection(shared_paths)
    from . import run_shared_inputs, run_datapack_inputs
    datapack_paths = run_datapack_inputs.validate_paths(datapack_paths)
    # A new archive policy must not reinterpret a legacy raw Paxi ZIP within
    # the same capture; the explicit v2 selection classifies all such ZIPs.
    if datapack_paths and any(run_datapack_inputs.is_path(path) for path in raw_selected):
        raise ValueError(run_shared_inputs.INVALID)
    selected = run_shared_inputs.validate_paths([*raw_selected, *datapack_paths], datapacks=datapack_paths)
    instance = _root(instance)
    if configuration is not None:
        from . import execution_configs
        if not isinstance(configuration, execution_configs.SelectedConfig):
            raise _error("неподдерживаемое сочетание выбранных общих файлов.")
        configuration.require_binding(instance, runtime)
        configuration.recheck()
    identity = _ordinary(instance, directory=True)
    shared_parents = run_shared_inputs.parent_bindings(instance, selected, datapacks=datapack_paths)
    inputs, input_issues = _collect(instance, selected, datapack_paths=datapack_paths)
    issues = set(input_issues)
    if runtime["loader"] != "vanilla" and runtime["loaderVersion"] is None:
        issues.add("missing-loader-version")
    if runtime["loader"] in {"bta", "cleanroom"}:
        issues.add("unsupported-runtime-inputs")
    storage = storage_directory(root, create=True)
    objects = _object_directory(root, create=True)
    manifests = _directory(storage, "manifests", create=True)
    staging.prune_abandoned(storage, "run-snapshot-")
    status("Фиксируется состав запуска Minecraft…")
    with staging.owned_directory(storage, "run-snapshot-") as temporary:
        files, staged = [], []
        total = 0
        for index, (name, path, source_info) in enumerate(inputs):
            lifecycle.check()
            target = temporary / (str(index) + ".part")
            kind = _kind(name)
            with target.open("xb") as output:
                hashes = _read_file(path, output=output,
                                    maximum=source_info.st_size if kind != "mod" else MAX_FILE,
                                    private=kind != "mod")
                output.flush()
                os.fsync(output.fileno())
            if name in datapack_paths:
                # The seek-heavy ZIP parser must see exactly the hashed bytes,
                # including when a writer can restore a file between reads.
                # Retain at most one bounded archive in memory, then release it
                # before the next input; all comparison reads remain streaming.
                with io.BytesIO() as retained:
                    checked = _read_file(target, output=retained, maximum=hashes["size"], private=True)
                    if checked != hashes:
                        raise _error("сохранённый ZIP изменился перед проверкой.")
                    retained.seek(0)
                    run_datapack_inputs.validate_archive(retained)
                _verify(target, {"path": name, "kind": kind, "role": "unknown", **hashes}, private=True)
            total += hashes["size"]
            if total > MAX_BYTES:
                raise _error("общий размер файлов превышает лимит.")
            row = {"path": name, "kind": kind, "role": _role(target, runtime["loader"]) if kind == "mod" else "unknown", **hashes}
            files.append(row)
            staged.append((target, row))
        policy, coverage = POLICY, {**_COVERAGE, "issues": sorted(issues)}
        if selected:
            policy = run_shared_inputs.POLICY
        if datapack_paths:
            policy, coverage["configs"] = run_datapack_inputs.POLICY, run_datapack_inputs.SCOPE
        if configuration is not None:
            # Retain the reviewed projection, never source comments or raw
            # configuration bytes. The source is rechecked before publication.
            target = temporary / "configuration.part"
            with target.open("xb") as output:
                output.write(configuration.data)
                output.flush()
                os.fsync(output.fileno())
            files.append(configuration.entry)
            staged.append((target, configuration.entry))
            policy, coverage["configs"] = execution_configs.SNAPSHOT_POLICY, execution_configs.CONFIG_SCOPE
            if selected:
                policy, coverage["configs"] = run_shared_inputs.PROJECTED_POLICY, run_shared_inputs.PROJECTED_SCOPE
            if datapack_paths:
                policy, coverage["configs"] = run_datapack_inputs.PROJECTED_POLICY, run_datapack_inputs.PROJECTED_SCOPE
            # Unknown mod layouts do not turn a projection into a supported
            # mixed execution contract; the ordinary snapshot still records it.
        manifest = validate_manifest({"format": FORMAT, "capture": CAPTURE, "shareable": False, "policy": policy,
                                      "runtime": runtime, "coverage": coverage, "files": files})
        raw = _canonical(manifest)
        snapshot = CapturedManifest(hashlib.sha256(raw).hexdigest(), raw, instance,
                                    (identity.st_dev, identity.st_ino), selected, tuple(input_issues), configuration,
                                    shared_parents, datapack_paths)
        snapshot.recheck()
        _publish(root, storage, objects, manifests, staged, snapshot, temporary)
        lifecycle.check()
        return snapshot
