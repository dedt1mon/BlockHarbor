"""Create a local managed profile from selected, retained launch inputs.

The result is an independent editable profile, not a frozen JVM environment or
a compatible world. Only files explicitly recorded in the selected manifest
are copied. Runtime installation and built-in preparation still happen through
the ordinary launcher when the user later chooses to play this profile.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import stat
from pathlib import Path

from . import lifecycle, run_manifest
from .store import input_profile

RECEIPT = ".blockharbor-snapshot-copy.json"
FORMAT = "BlockHarborSnapshotCopy/1"
_COVERAGE = {"mods": "top-level-archives", "configs": "explicit", "scripts": "explicit",
             "runtime": "identity-only", "world": "not-captured", "complete": False}
_REASONS = {
    "invalid-snapshot": "Сохранённое описание состава повреждено.",
    "unsupported-policy": "Политика этого снимка пока не поддерживает создание копии.",
    "unsupported-coverage": "Области этого снимка пока не поддерживают создание копии.",
    "unsupported-runtime": "Для этого загрузчика снимок ещё не содержит необходимый рецепт подготовки.",
    "missing-loader-version": "В снимке не закреплена точная версия загрузчика.",
    "incomplete-inputs": "В снимке есть неописанные входные файлы. Создание копии пока недоступно.",
}


def capability(manifest):
    """Return safe local-copy availability; never assert game compatibility."""
    try:
        value = run_manifest.validate_manifest(manifest)
    except lifecycle.OperationCancelled:
        raise
    except (ValueError, TypeError, RecursionError):
        return {"supported": False, "reason": "invalid-snapshot"}
    reason = None
    from . import execution_configs, run_shared_inputs
    projected = execution_configs.projected_manifest(value)
    shared = run_shared_inputs.known_manifest(value)
    if value["policy"] != run_manifest.POLICY and not projected and not shared:
        reason = "unsupported-policy"
    elif not projected and not shared and any(value["coverage"][key] != expected for key, expected in _COVERAGE.items()):
        reason = "unsupported-coverage"
    elif value["runtime"]["loader"] in {"bta", "cleanroom"}:
        reason = "unsupported-runtime"
    elif value["runtime"]["loader"] != "vanilla" and value["runtime"]["loaderVersion"] is None:
        reason = "missing-loader-version"
    elif value["coverage"]["issues"]:
        reason = "incomplete-inputs"
    return {"supported": reason is None, "reason": reason}


def _directory(path):
    # Keep the same Windows reparse and canonical-path rules as snapshot reads.
    return run_manifest._ordinary(path, directory=True)


def _destination(folder, relative):
    parts = run_manifest._path(relative)
    current = folder
    _directory(current)
    for part in parts[:-1]:
        lifecycle.check()
        current = current / part
        try:
            current.mkdir()
        except FileExistsError:
            pass
        _directory(current)
    return current / parts[-1]


def _record_bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _write_record(path, value, *, on_open=None):
    lifecycle.check()
    _directory(path.parent)
    with path.open("xb") as output:
        if on_open is not None:
            on_open(path, os.fstat(output.fileno()))
            lifecycle.check()
            if not os.path.samestat(os.fstat(output.fileno()), run_manifest._ordinary(path, private=True)):
                raise ValueError("Запись о подготовленной копии изменилась.")
        output.write(_record_bytes(value))
        output.flush()
        os.fsync(output.fileno())


def _inventory(folder, wanted, *, empty_directories=()):
    """Reject unexpected, redirected or linked files before profile publication."""
    allowed_directories = {"", *empty_directories}
    for relative in wanted:
        parts = relative.split("/")
        allowed_directories.update("/".join(parts[:i]) for i in range(1, len(parts)))
    pending, result = [folder], {}
    while pending:
        lifecycle.check()
        directory = pending.pop()
        _directory(directory)
        with os.scandir(directory) as entries:
            for entry in entries:
                lifecycle.check()
                path = directory / entry.name
                relative = path.relative_to(folder).as_posix()
                info = path.lstat()
                if stat.S_ISDIR(info.st_mode):
                    if relative not in allowed_directories:
                        raise ValueError("В папке копии появились посторонние данные.")
                    _directory(path)
                    pending.append(path)
                else:
                    if relative not in wanted:
                        raise ValueError("В папке копии появились посторонние данные.")
                    info = run_manifest._ordinary(path, private=True)
                    result[relative] = run_manifest._stamp(info)
    if set(result) != set(wanted):
        raise ValueError("Состав копии изменился во время подготовки.")
    return result


def _verify_copy(folder, manifest, records, *, empty_directories=()):
    wanted = {row["path"] for row in manifest["files"]} | set(records)
    before = _inventory(folder, wanted, empty_directories=empty_directories)
    for row in manifest["files"]:
        lifecycle.check()
        run_manifest._verify(folder.joinpath(*row["path"].split("/")), row, private=True)
    for name, expected in records.items():
        # Metadata is generated here, never inherited from the source profile.
        path = folder / name
        output = io.BytesIO()
        run_manifest._read_file(path, output=output, maximum=4096, private=True)
        if output.getvalue() != _record_bytes(expected):
            raise ValueError("Запись о подготовленной копии изменилась.")
    if _inventory(folder, wanted, empty_directories=empty_directories) != before:
        raise ValueError("Состав копии изменился во время проверки.")
    lifecycle.check()


def _records(manifest, snapshot_id):
    from . import game

    runtime = manifest["runtime"]
    return {
        game.STAMP: {"version": runtime["minecraft"], "loader": runtime["loader"],
                     "loader_version": runtime["loaderVersion"]},
        RECEIPT: {"format": FORMAT, "snapshotId": snapshot_id, "scope": "selected-inputs",
                  "compatibility": "unconfirmed", "shareable": False},
    }


def _recipe(store, snapshot_id, name, *, check_space=True, input_sources=None, verify_config=True):
    """Validate the selected snapshot and generate the two local records."""

    lifecycle.check()
    manifest = run_manifest.read_manifest(store.root, snapshot_id)
    support = capability(manifest)
    from . import execution_configs
    if input_sources is not None:
        input_sources.bind(manifest)
    if verify_config and support["supported"] and execution_configs.projected_manifest(manifest):
        for entry in manifest["files"]:
            if entry["path"] == execution_configs.CONFIG_PATH:
                if input_sources is None:
                    execution_configs.verify_object(store.root, entry)
                else:
                    input_sources.verify_config(entry)
    if not support["supported"]:
        raise ValueError(_REASONS[support["reason"]])
    runtime = manifest["runtime"]
    name, version, loader = input_profile(name, runtime["minecraft"], runtime["loader"])
    root, instances = Path(store.root).absolute(), Path(store.instances).absolute()
    _directory(root)
    _directory(instances)
    if instances != root / "instances":
        raise ValueError("Папка новых сборок не принадлежит данным лаунчера.")
    byte_count = sum(row["size"] for row in manifest["files"])
    if check_space and byte_count + 64 * 1024 > shutil.disk_usage(instances).free:
        raise ValueError("Недостаточно места на диске для отдельной копии снимка.")
    return manifest, name, _records(manifest, snapshot_id)


def create_profile(store, snapshot_id, *, name, status=lambda _message: None, copy_id=None,
                   select_on_commit=True, busy=lambda _profile_id: False, allow_catalog=False):
    """Copy retained inputs after the caller authorizes a run or bound search."""
    from .run_copy_recovery import SnapshotCopies

    return SnapshotCopies(store, busy=busy).create(snapshot_id, name=name, status=status, copy_id=copy_id,
                                                  select_on_commit=select_on_commit, allow_catalog=allow_catalog)
