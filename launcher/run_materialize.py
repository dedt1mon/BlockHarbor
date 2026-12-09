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
    from . import execution_configs
    projected = execution_configs.known_manifest(value)
    if value["policy"] != run_manifest.POLICY and not projected:
        reason = "unsupported-policy"
    elif not projected and any(value["coverage"][key] != expected for key, expected in _COVERAGE.items()):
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


def _write_record(path, value):
    lifecycle.check()
    _directory(path.parent)
    with path.open("xb") as output:
        output.write(_record_bytes(value))
        output.flush()
        os.fsync(output.fileno())


def _inventory(folder, wanted):
    """Reject unexpected, redirected or linked files before profile publication."""
    allowed_directories = {""}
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


def _verify_copy(folder, manifest, records):
    wanted = {row["path"] for row in manifest["files"]} | set(records)
    before = _inventory(folder, wanted)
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
    if _inventory(folder, wanted) != before:
        raise ValueError("Состав копии изменился во время проверки.")
    lifecycle.check()


def create_profile(store, snapshot_id, *, name, status=lambda _message: None):
    """Publish a new profile only after every selected saved byte is verified.

    The caller authorizes the local run selection. This operation deliberately
    does not revisit the mutable source instance and can finish from retained
    bytes even when that original game closes after selection.
    """
    # Capability/state reads and stable startup must not import the launch engine.
    from . import game

    lifecycle.check()
    manifest = run_manifest.read_manifest(store.root, snapshot_id)
    support = capability(manifest)
    from . import execution_configs
    if support["supported"] and execution_configs.known_manifest(manifest):
        for entry in manifest["files"]:
            if entry["kind"] == "config":
                execution_configs.verify_object(store.root, entry)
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
    if byte_count + 64 * 1024 > shutil.disk_usage(instances).free:
        raise ValueError("Недостаточно места на диске для отдельной копии снимка.")
    records = {
        game.STAMP: {"version": version, "loader": loader, "loader_version": runtime["loaderVersion"]},
        RECEIPT: {"format": FORMAT, "snapshotId": snapshot_id, "scope": "selected-inputs",
                  "compatibility": "unconfirmed", "shareable": False},
    }

    def prepare(folder):
        folder = Path(folder).absolute()
        _directory(folder)
        if folder.parent != instances or any(folder.iterdir()):
            raise ValueError("Для копии нужна новая пустая папка сборки.")
        identity = _directory(folder)
        status("Создаём отдельную сборку из сохранённых файлов…")
        for row in manifest["files"]:
            lifecycle.check()
            target = _destination(folder, row["path"])
            run_manifest.copy_verified_object(root, row, target)
        for filename, value in records.items():
            _write_record(folder / filename, value)
        status("Проверяем файлы новой сборки…")
        _verify_copy(folder, manifest, records)
        if not os.path.samestat(identity, _directory(folder)):
            raise ValueError("Папка новой сборки изменилась во время подготовки.")

    pid = store.create(name, version, loader, prepare=prepare)
    return {"id": pid, "name": name, "snapshotId": snapshot_id,
            "fileCount": len(manifest["files"]), "byteCount": byte_count}
