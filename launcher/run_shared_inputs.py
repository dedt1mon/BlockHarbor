"""Explicit local config/script choices for a future captured game run.

The settings record grants only bounded relative-path reads. It is not a
sharing consent, a private execution consumer, or permission to modify files.
Inventory is requested explicitly; startup and state polls never walk it.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat

from . import lifecycle, run_manifest
from .build_archive import _PRIVATE as _PRIVATE_NAME
from .store import input_profile


FORMAT = "BlockHarborSharedInputs/1"
SELECTION_FORMAT = "BlockHarborSharedInputSelection/1"
SETTINGS_PREFIX = "runSharedInputs:"
POLICY = "explicit-shared-inputs-v1"
PROJECTED_POLICY = "explicit-shared-neoforge-common-v1"
PROJECTED_SCOPE = "explicit-and-neoforge-common-v1"
MAX_SELECTED = 128
MAX_FILE_BYTES = 4 * 1024**2
MAX_TOTAL_BYTES = 32 * 1024**2
MAX_ENTRIES = 4096
MAX_FILES = 512
MAX_SELECTION_BYTES = 257 * 1024
ROOTS = ("config", "defaultconfigs", "scripts", "kubejs")
_ID = re.compile(r"[a-f0-9]{32}\Z")
_HASH = re.compile(r"[a-f0-9]{64}\Z")

INVALID = "Не удалось прочитать выбор общих файлов сборки."
CHANGED = "Список общих файлов изменился. Обнови его и повтори выбор."
UNAVAILABLE = "Выбранный общий файл недоступен или не разрешён. Обнови список и сними его выбор."
LIMIT = "Выбор общих файлов превышает допустимый размер."
CAPTURE = "Не удалось зафиксировать выбранные общие файлы. Проверь их выбор перед запуском."


def _checkpoint(_name, _context):
    """Deterministic isolated-fixture boundary, with no production callback."""


def _identifier(profile_id):
    if not isinstance(profile_id, str) or not _ID.fullmatch(profile_id):
        raise ValueError(INVALID)
    return profile_id


def _identity(info):
    return info.st_dev, info.st_ino, getattr(info, "st_birthtime_ns", None)


def allowed_path(value):
    """Validate a raw selected path, excluding the separately reviewed seed."""
    from . import execution_configs
    kind = run_manifest._kind(value)
    if (kind == "mod" or run_manifest._canonical_path(value) ==
            run_manifest._canonical_path(execution_configs.CONFIG_PATH)
            or any(_PRIVATE_NAME.search(part) for part in run_manifest._path(value)[1:])):
        raise ValueError(UNAVAILABLE)
    return kind


def validate_paths(paths):
    if not isinstance(paths, (list, tuple)) or len(paths) > MAX_SELECTED:
        raise ValueError(LIMIT)
    for path in paths:
        allowed_path(path)
    run_manifest._validate_paths(paths)
    return tuple(sorted(paths))


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(INVALID)
        result[key] = value
    return result


def _raw(db, profile_id):
    row = db.execute("SELECT length(value),substr(value,1,?) FROM settings WHERE key=?",
                     (MAX_SELECTION_BYTES + 1, SETTINGS_PREFIX + profile_id)).fetchone()
    if row is None:
        return None
    raw = row[1]
    if (row[0] > MAX_SELECTION_BYTES or not isinstance(raw, str)
            or len(raw.encode("utf-8")) > MAX_SELECTION_BYTES):
        raise ValueError(INVALID)
    return raw


def _decode(raw):
    if raw is None:
        return ()
    try:
        value = json.loads(raw, object_pairs_hook=_pairs)
        if (not isinstance(value, dict) or set(value) != {"format", "paths"}
                or value["format"] != SELECTION_FORMAT or not isinstance(value["paths"], list)):
            raise ValueError(INVALID)
        return validate_paths(value["paths"])
    except (UnicodeError, ValueError, RecursionError, TypeError) as error:
        raise ValueError(INVALID) from error


def _encode(paths):
    return run_manifest._canonical({"format": SELECTION_FORMAT, "paths": list(paths)}).decode("utf-8")


def _profile(db, profile_id):
    row = db.execute("SELECT id,name,version,loader FROM profiles WHERE id=?", (profile_id,)).fetchone()
    if row is None:
        raise ValueError(INVALID)
    value = dict(row)
    name, _, _ = input_profile(value["name"], value["version"], value["loader"])
    if name != value["name"] or any(ord(c) == 127 for c in name):
        raise ValueError(INVALID)
    return value


def selection_binding(store, profile_id):
    """Read a bounded settings row, without inspecting any profile files."""
    _identifier(profile_id)
    with store.connection() as db:
        _profile(db, profile_id)
        raw = _raw(db, profile_id)
    return raw, _decode(raw)


def selected(store, profile_id):
    return selection_binding(store, profile_id)[1]


def parent_bindings(instance, paths):
    """Bind every parent of authorized raw inputs in the actual launch slot."""
    instance = Path(instance).absolute()
    result = {}
    for relative in validate_paths(paths):
        current = instance
        for part in (None, *run_manifest._path(relative)[:-1]):
            if part is not None:
                current = current / part
            result[current] = _identity(run_manifest._ordinary(current, directory=True))
    return tuple(sorted(result.items(), key=lambda row: str(row[0])))


def check_parents(bindings):
    for path, identity in bindings:
        lifecycle.check()
        if _identity(run_manifest._ordinary(path, directory=True)) != identity:
            raise ValueError(CHANGED)


def _inventory(store, profile_id):
    root = Path(store.root).absolute()
    instances = root / "instances"
    if Path(store.instances).absolute() != instances:
        raise ValueError(INVALID)
    folder = instances / profile_id
    parents = tuple((p, _identity(run_manifest._ordinary(p, directory=True))) for p in (root, instances, folder))
    evidence, directories, files = [], [], []
    entries_seen = files_seen = 0
    truncated = exhausted = False
    pending = []
    for name in ROOTS:
        path = folder / name
        try:
            info = run_manifest._ordinary(path, directory=True, missing=True)
        except (OSError, ValueError):
            evidence.append((name, "unavailable"))
            truncated = True
            continue
        evidence.append((name, None if info is None else run_manifest._stamp(info)))
        if info is not None:
            pending.append(path)
    while pending and not exhausted:
        directory = pending.pop()
        lifecycle.check()
        before = run_manifest._ordinary(directory, directory=True)
        directories.append((directory, run_manifest._stamp(before)))
        try:
            with os.scandir(directory) as rows:
                for entry in rows:
                    lifecycle.check()
                    entries_seen += 1
                    if entries_seen > MAX_ENTRIES:
                        truncated = exhausted = True
                        break
                    path = directory / entry.name
                    relative = path.relative_to(folder).as_posix()
                    try:
                        info = path.lstat()
                    except OSError:
                        evidence.append((relative, "unavailable"))
                        truncated = True
                        continue
                    evidence.append((relative, run_manifest._stamp(info), info.st_mode, info.st_nlink,
                                     getattr(info, "st_file_attributes", 0)))
                    is_directory = stat.S_ISDIR(info.st_mode)
                    if not is_directory:
                        files_seen += 1
                        if files_seen > MAX_FILES:
                            truncated = exhausted = True
                            break
                    try:
                        parts = run_manifest._path(relative)
                        if any(_PRIVATE_NAME.search(part) for part in parts[1:]):
                            continue
                        if is_directory:
                            run_manifest._ordinary(path, directory=True)
                            pending.append(path)
                        else:
                            kind = allowed_path(relative)
                            checked = run_manifest._ordinary(path, private=True)
                            if checked.st_size <= MAX_FILE_BYTES:
                                files.append({"path": relative, "kind": kind, "size": checked.st_size})
                    except (OSError, ValueError):
                        continue  # Shown choices never authorize links or private names.
        except OSError:
            truncated = True
    _checkpoint("inventory-scanned", {"profileId": profile_id})
    check_parents(parents)
    for path, before in directories:
        if run_manifest._stamp(run_manifest._ordinary(path, directory=True)) != before:
            raise ValueError(CHANGED)
    files.sort(key=lambda row: row["path"])
    run_manifest._validate_paths(row["path"] for row in files)
    return files, truncated, (tuple((str(p), identity) for p, identity in parents), sorted(evidence, key=lambda row: row[0]))


def _describe(store, profile_id, db):
    profile, raw = _profile(db, profile_id), _raw(db, profile_id)
    paths = _decode(raw)
    files, truncated, inventory = _inventory(store, profile_id)
    if _profile(db, profile_id) != profile or _raw(db, profile_id) != raw:
        raise ValueError(CHANGED)
    revision = hashlib.sha256(run_manifest._canonical({"profile": profile, "selection": raw,
                                                     "inventory": inventory, "truncated": truncated})).hexdigest()
    return {"format": FORMAT, "profileId": profile_id, "name": profile["name"], "revision": revision,
            "selected": list(paths), "files": files, "truncated": truncated}


def describe(store, profile_id):
    _identifier(profile_id)
    lifecycle.check()
    try:
        with store.connection() as db:
            return _describe(store, profile_id, db)
    except (OSError, sqlite3.Error, UnicodeError) as error:
        raise ValueError(INVALID) from error


def save(store, profile_id, paths, expected_revision):
    """Compare-and-swap choices; the caller holds operation/profile guards."""
    _identifier(profile_id)
    paths = validate_paths(paths)
    if not isinstance(expected_revision, str) or not _HASH.fullmatch(expected_revision):
        raise ValueError(CHANGED)
    lifecycle.check()
    try:
        _checkpoint("before-save", {"profileId": profile_id})
        with store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            current = _describe(store, profile_id, db)
            if current["revision"] != expected_revision:
                raise ValueError(CHANGED)
            available = {row["path"]: row for row in current["files"]}
            if any(path not in available for path in paths):
                raise ValueError(UNAVAILABLE)
            if sum(available[path]["size"] for path in paths) > MAX_TOTAL_BYTES:
                raise ValueError(LIMIT)
            lifecycle.check()
            db.execute("REPLACE INTO settings VALUES(?,?)", (SETTINGS_PREFIX + profile_id, _encode(paths)))
    except (OSError, sqlite3.Error, UnicodeError) as error:
        raise ValueError(CHANGED) from error
    return describe(store, profile_id)


def known_manifest(value):
    """Recognize the whole shared policy before any subset gets consumers."""
    from . import execution_configs, execution_neoforge
    if not isinstance(value, dict) or value.get("policy") not in {POLICY, PROJECTED_POLICY}:
        return False
    try:
        value = run_manifest.validate_manifest(value)
        projected = value["policy"] == PROJECTED_POLICY
        expected = {**run_manifest._COVERAGE, "issues": value["coverage"]["issues"]}
        if projected:
            expected["configs"] = PROJECTED_SCOPE
        if value["coverage"] != expected:
            return False
        extras = [row for row in value["files"] if row["kind"] != "mod"]
        if projected:
            canonical = [row for row in extras if row["path"] == execution_configs.CONFIG_PATH]
            if (len(canonical) != 1 or canonical[0]["kind"] != "config"
                    or not 0 < canonical[0]["size"] <= execution_configs.MAX_PROJECTED_BYTES
                    or not execution_neoforge.supports_runtime(value["runtime"])):
                return False
            extras = [row for row in extras if row is not canonical[0]]
        if not extras:
            return False
        validate_paths([row["path"] for row in extras])
        if any(row["size"] > MAX_FILE_BYTES for row in extras) or sum(row["size"] for row in extras) > MAX_TOTAL_BYTES:
            return False
        return True
    except (ValueError, TypeError, KeyError, RecursionError):
        return False


def manifest_paths(manifest):
    if not isinstance(manifest, dict):
        raise ValueError(INVALID)
    if manifest.get("policy") not in {POLICY, PROJECTED_POLICY}:
        return ()
    if not known_manifest(manifest):
        raise ValueError(INVALID)
    from . import execution_configs
    return tuple(sorted(row["path"] for row in manifest["files"] if row["kind"] != "mod"
                        and row["path"] != execution_configs.CONFIG_PATH))


def inherit(db, profile_id, manifest):
    """Inherit choices in the same transaction that publishes a new profile."""
    _identifier(profile_id)
    paths = manifest_paths(manifest)
    if not paths:
        return
    if db.execute("SELECT 1 FROM settings WHERE key=?", (SETTINGS_PREFIX + profile_id,)).fetchone():
        raise ValueError(CHANGED)
    _profile(db, profile_id)
    db.execute("INSERT INTO settings VALUES(?,?)", (SETTINGS_PREFIX + profile_id, _encode(paths)))
