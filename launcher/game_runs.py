"""Persistent, isolated game directories for additional windows of one build.

The session coordinator reserves a slot before this module is called. Slot zero
is the original build. Extra windows keep their own logs, screenshots and
player settings. Shared saves are bound to one exact build path, never copied
or merged. Minecraft continues to own each world's session.lock.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import uuid
from pathlib import Path, PurePosixPath

from . import lifecycle, staging
from .sessions import atomic_json, process_alive, read_record
from .store import require_idle_files

MARKER = ".blockharbor-run.json"
FORMAT = "BlockHarborGameRun/1"
BACKUPS = ".blockharbor-config-backups"
MAX_FILES = 60000
MAX_BYTES = 16 * 1024**3
MAX_MANIFEST = 16 * 1024**2
MAX_SLOT = 127
_ID = re.compile(r"[a-fA-F0-9]{32}\Z")
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_STATIC = frozenset({"mods", "resourcepacks", "shaderpacks", "defaultconfigs",
                     "kubejs", "scripts", "datapacks", "resources", "patchouli_books",
                     "openloader", "global_packs"})
_OMIT = frozenset({"saves", "screenshots", "logs", "crash-reports", "backups",
                   "cache", "caches", ".cache", ".fabric", ".quilt", ".forge",
                   ".neoforge", ".mixin.out", "downloads", "server-resource-packs",
                   "usercache.json", "usernamecache.json", "session.lock", BACKUPS, MARKER})


def _valid_id(pid):
    if not isinstance(pid, str) or not _ID.fullmatch(pid):
        raise ValueError("Неверный идентификатор сборки.")


def _valid_slot(slot):
    if type(slot) is not int or not 0 <= slot <= MAX_SLOT:
        raise ValueError("Неверный номер окна Minecraft.")


def _ordinary(path, *, directory=False, missing=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        if missing:
            return None
        raise ValueError("Папка дополнительного окна Minecraft отсутствует.") from None
    if (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400
            or (not stat.S_ISDIR(info.st_mode) if directory else not stat.S_ISREG(info.st_mode))
            or path.resolve() != path):
        raise ValueError("Файлы дополнительного окна Minecraft перенаправлены или недоступны.")
    return info


def _relative(value):
    if not isinstance(value, str) or not 0 < len(value) <= 4096:
        raise ValueError("Недопустимый путь файла сборки.")
    parts = PurePosixPath(value).parts
    if (not parts or PurePosixPath(value).is_absolute() or value != "/".join(parts) or len(parts) > 128
            or any(part in {".", ".."} or any(c in part for c in '\\:\x00') for part in parts)):
        raise ValueError("Недопустимый путь файла сборки.")
    return parts


def _inside(root, relative, *, missing=True):
    parts = _relative(relative)
    current = root
    _ordinary(current, directory=True)
    for part in parts[:-1]:
        current = current / part
        _ordinary(current, directory=True, missing=missing)
    result = current / parts[-1]
    _ordinary(result, missing=missing)
    return result


def _parent(root, pid):
    _valid_id(pid)
    root = Path(root).resolve()
    _ordinary(root, directory=True)
    for directory in (root / "game-runs", root / "game-runs" / pid):
        _ordinary(directory, directory=True, missing=True)
    return root / "game-runs" / pid


def vanilla_189_guest(root, pid):
    """One isolated LAN directory per 1.8 build, reserved by the primary slot.

    Keep the user's saves, options and install metadata out of the newer
    patch client. Preserve any files created in the guest window as well.
    """
    parent = _parent(root, pid)
    guest = parent / "lan-1.8.9"
    for directory in (parent.parent, parent, guest, guest / "saves"):
        if _ordinary(directory, directory=True, missing=True) is None:
            directory.mkdir(mode=0o700)
        _ordinary(directory, directory=True)
    require_idle_files(guest)
    return guest


def profile_directory(root, pid):
    """Return the existing, validated parent shown by the additional-windows UI."""
    directory = _parent(root, pid)
    _ordinary(directory, directory=True)
    return directory


def has_folders(root, pid):
    """Cheap UI hint, including interrupted slots whose user data remains.

    This is only permission to show the folder button. Mutation and wardrobe
    callers must still use the full ownership validation in folder()/folders().
    """
    return _has_folders(_parent(root, pid))


def profiles_with_folders(root, profile_ids):
    """Read-only UI hints for one response, without repeated shared-path scans.

    Most installations have no additional-window directory at all. Validate
    that shared parent once and return immediately when it is absent; existing
    profile/slot paths still receive the same ordinary-file checks as the
    single-profile hint. No result is cached across requests or used to allow
    a launch, file mutation, or access to another profile's data.
    """
    root = Path(root).resolve()
    _ordinary(root, directory=True)
    parent = root / "game-runs"
    if _ordinary(parent, directory=True, missing=True) is None:
        return set()
    result = set()
    for pid in profile_ids:
        try:
            _valid_id(pid)
            directory = parent / pid
            if _ordinary(directory, directory=True, missing=True) is not None and _has_folders(directory):
                result.add(pid)
        except (OSError, ValueError):
            continue  # One unavailable profile must not hide the other hints.
    return result


def _has_folders(parent):
    if not parent.exists():
        return False
    for directory in parent.iterdir():
        match = re.fullmatch(r"slot-([1-9][0-9]{0,2})", directory.name)
        if not match or int(match[1]) > MAX_SLOT:
            continue
        try:
            _ordinary(directory, directory=True)
            marker = _ordinary(directory / MARKER, missing=True)
        except (OSError, ValueError):
            continue
        if marker is not None:
            return True
    return False


def _stamp(info):
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def _omitted(parts):
    first = parts[0].casefold()
    return (first in _OMIT or first.startswith(".blockharbor-") and first not in {
                ".blockharbor-install.json", ".blockharbor-bta.json", ".blockharbor-cleanroom.json",
                ".blockharbor-loader-plan.json", ".blockharbor-builtins.json"}
            or first == "customskinloader" and len(parts) > 1 and parts[1].casefold() in {"cache", "caches"})


def _read_marker(directory, pid, slot):
    path = _inside(directory, MARKER)
    info = _ordinary(path, missing=True)
    if info is None or not 0 < info.st_size <= MAX_MANIFEST:
        raise ValueError("Не удалось подтвердить папку дополнительного окна Minecraft.")
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_MANIFEST + 1)
        if len(raw) > MAX_MANIFEST:
            raise ValueError()
        record = json.loads(raw)
    except (ValueError, OSError, RecursionError) as error:
        raise ValueError("Повреждён список файлов дополнительного окна Minecraft.") from error
    if (not isinstance(record, dict) or record.get("format") != FORMAT
            or record.get("profile") != pid or type(record.get("slot")) is not int or record.get("slot") != slot
            or type(record.get("complete")) is not bool or not isinstance(record.get("files"), dict)
            or len(record["files"]) > MAX_FILES * (1 if record.get("complete") else 2)):
        raise ValueError("Папка дополнительного окна относится к другой сборке.")
    seen, total = set(), 0
    for name, entry in record["files"].items():
        parts = _relative(name)
        if (_omitted(parts) or name.casefold() in seen or not isinstance(entry, dict)
                or not isinstance(entry.get("sha256"), str) or not _HASH.fullmatch(entry["sha256"])
                or not isinstance(entry.get("targetHash", entry.get("sha256")), str)
                or not _HASH.fullmatch(entry.get("targetHash", entry.get("sha256")))
                or type(entry.get("size")) is not int or not 0 <= entry["size"] <= MAX_BYTES
                or any(not isinstance(entry.get(key), list) or len(entry[key]) != 5
                       or any(type(value) is not int or value < 0 for value in entry[key])
                       for key in ("sourceStamp", "targetStamp"))):
            raise ValueError("Повреждён список файлов дополнительного окна Minecraft.")
        seen.add(name.casefold())
        total += entry["size"]
        if total > MAX_BYTES * (1 if record["complete"] else 2):
            raise ValueError("Файлы сборки слишком велики для дополнительного окна Minecraft.")
    return record


def _write_marker(directory, pid, slot, files, *, complete):
    record = {"format": FORMAT, "profile": pid, "slot": slot, "complete": complete, "files": files}
    if len(json.dumps(record, ensure_ascii=False).encode("utf-8")) > MAX_MANIFEST:
        raise ValueError("Слишком много файлов для дополнительного окна Minecraft.")
    with lifecycle.guard():
        atomic_json(directory / MARKER, record)


def folder(root, pid, slot=0):
    """Resolve a caller-selected slot; arbitrary filesystem paths are not accepted."""
    _valid_id(pid)
    _valid_slot(slot)
    root = Path(root).resolve()
    if slot == 0:
        instances = root / "instances"
        _ordinary(instances, directory=True)
        result = instances / pid
        _ordinary(result, directory=True)
        return result
    result = _parent(root, pid) / ("slot-" + str(slot))
    _ordinary(result, directory=True)
    _read_marker(result, pid, slot)
    return result


def folders(root, pid):
    """List only this launcher's valid completed additional directories."""
    parent = _parent(root, pid)
    if not parent.exists():
        return []
    result = []
    for child in parent.iterdir():
        match = re.fullmatch(r"slot-([1-9][0-9]{0,2})", child.name)
        if not match or int(match[1]) > MAX_SLOT:
            continue
        slot = int(match[1])
        try:
            _ordinary(child, directory=True)
            complete = _read_marker(child, pid, slot)["complete"]
        except (OSError, ValueError):
            continue
        if complete:
            result.append({"slot": slot, "path": child})
    return sorted(result, key=lambda row: row["slot"])


def _junction_name(target):
    """Convert a DOS substitution path without opening a dangling junction."""
    for prefix in ("\\\\?\\", "\\??\\"):
        if target.startswith(prefix):
            target = target[len(prefix):]
            if target[:4].casefold() == "unc\\":
                target = "\\\\" + target[4:]
            break
    return target


def _shared_saves(link, expected):
    """Recognize only a direct link to this profile, including when archived."""
    try:
        info = link.lstat()
    except FileNotFoundError:
        return False
    if not (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400):
        return False
    target = os.readlink(link)
    if os.name == "nt":
        target = _junction_name(target)
    if Path(target) != expected or not Path(target).is_absolute():
        raise ValueError("Папка миров перенаправлена за пределы этой сборки.")
    return True


def _bind_worlds(source, destination, status):
    shared, link = source / "saves", destination / "saves"
    shared.mkdir(exist_ok=True)
    _ordinary(shared, directory=True)
    if _shared_saves(link, shared):
        if link.resolve(strict=True) != shared:
            raise ValueError("Невозможно подтвердить папку миров сборки.")
        return
    # Keep any private saves from previous versions intact, without merging
    # worlds by display name, replacing folders or modifying a running world.
    previous = None
    if _ordinary(link, directory=True, missing=True):
        previous = destination / ("saves-before-sharing-" + uuid.uuid4().hex)
        link.rename(previous)
    try:
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(shared), str(link))
        else:
            link.symlink_to(shared, target_is_directory=True)
        if not _shared_saves(link, shared) or link.resolve(strict=True) != shared:
            raise ValueError("Невозможно подтвердить общую папку миров сборки.")
    except BaseException:
        if previous is not None and not os.path.lexists(link):
            previous.rename(link)
        raise
    if previous is not None:
        status("Прежние миры дополнительного окна сохранены в " + previous.name)


def purge_owned(root, pid):
    """Remove additional data only for an explicitly purged, inactive profile.

    The caller owns the durable profile-purge intent and the no-active-run gate.
    Validate every directory and every fallback file lock before deleting any
    slot. Keep ownership markers until the payload is gone so retries remain
    possible after a disk error or interrupted permanent deletion.
    """
    parent = _parent(root, pid)
    if not parent.exists():
        return
    _ordinary(parent, directory=True)
    targets = []
    shared = Path(root).resolve() / "instances" / pid / "saves"
    links = set()
    for directory in sorted(parent.iterdir()):
        lifecycle.check()
        _ordinary(directory, directory=True)
        match = re.fullmatch(r"slot-([1-9][0-9]{0,2})", directory.name)
        if match and int(match[1]) <= MAX_SLOT:
            marker = MARKER
            if any(directory.iterdir()):
                _read_marker(directory, pid, int(match[1]))
            if _shared_saves(directory / "saves", shared):
                links.add(directory / "saves")
            require_idle_files(directory)
        elif re.fullmatch(r"game-run-[a-z0-9_]{8}", directory.name):
            marker = "owner.json"
            if any(directory.iterdir()):
                record = read_record(_inside(directory, marker, missing=False))
                owner = record.get("owner")
                if (record.get("format") != staging.FORMAT or record.get("prefix") != "game-run-"
                        or not isinstance(owner, dict) or type(owner.get("pid")) is not int
                        or not isinstance(owner.get("birth"), str) or process_alive(owner)):
                    raise ValueError("Подготовка дополнительного окна ещё работает или её владелец неизвестен.")
        else:
            raise ValueError("В папке дополнительных окон есть неизвестные данные; они сохранены.")
        targets.append((directory, marker))

    # Worlds and screenshots are included in this validation, unlike the
    # deliberately narrower input scan used during a normal launch.
    pending = [directory for directory, _ in targets]
    while pending:
        directory = pending.pop()
        _ordinary(directory, directory=True)
        for path in directory.iterdir():
            lifecycle.check()
            if path in links:
                continue
            info = path.lstat()
            is_directory = stat.S_ISDIR(info.st_mode)
            _ordinary(path, directory=is_directory)
            if is_directory:
                pending.append(path)
    for directory, marker in targets:
        if marker == MARKER:
            require_idle_files(directory)
    for directory, marker in targets:
        for path in directory.iterdir():
            lifecycle.check()
            if path.name == marker:
                continue
            if path in links:
                # Never pass a junction or symlink to a recursive remover.
                if not _shared_saves(path, shared):
                    raise ValueError("Папка миров изменилась во время удаления.")
                if os.name == "nt" and not path.is_symlink():
                    path.rmdir()
                else:
                    path.unlink()
            elif path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
        lifecycle.check()
        # If interruption happens between unlink and rmdir, an empty slot is
        # also accepted on retry; there is then no unowned payload to remove.
        with lifecycle.guard():
            (directory / marker).unlink(missing_ok=True)
            directory.rmdir()
    with lifecycle.guard():
        parent.rmdir()


def _walk(root):
    pending, seen, count, total = [root], set(), 0, 0
    while pending:
        directory = pending.pop()
        _ordinary(directory, directory=True)
        for path in sorted(directory.iterdir()):
            lifecycle.check()
            relative = path.relative_to(root).as_posix()
            parts = _relative(relative)
            if _omitted(parts):
                continue
            if relative.casefold() in seen:
                raise ValueError("Имена файлов сборки совпадают без учёта регистра.")
            seen.add(relative.casefold())
            count += 1
            if count > MAX_FILES:
                raise ValueError("Файлы сборки слишком велики для дополнительного окна Minecraft.")
            info = path.lstat()
            if stat.S_ISDIR(info.st_mode):
                _ordinary(path, directory=True)
                pending.append(path)
                continue
            _ordinary(path)
            total += info.st_size
            if total > MAX_BYTES:
                raise ValueError("Файлы сборки слишком велики для дополнительного окна Minecraft.")
            yield relative, path, info


def _snapshot(source, target=None):
    """Read ordinary stable bytes, optionally staging a separate physical copy."""
    for attempt in range(3):
        lifecycle.check()
        before = _ordinary(source)
        if before.st_size > MAX_BYTES:
            raise ValueError("Файл сборки слишком велик для дополнительного окна.")
        digest, size = hashlib.sha256(), 0
        if target is not None:
            target.parent.mkdir(parents=True, exist_ok=True)
        output = target.open("wb") if target is not None else None
        try:
            with source.open("rb") as stream:
                opened = os.fstat(stream.fileno())
                if not os.path.samestat(before, opened) or not stat.S_ISREG(opened.st_mode):
                    raise ValueError("Файл сборки изменился при подготовке дополнительного окна.")
                while block := stream.read(1024 * 1024):
                    lifecycle.check()
                    size += len(block)
                    if size > MAX_BYTES:
                        raise ValueError("Файл сборки слишком велик для дополнительного окна.")
                    digest.update(block)
                    if output is not None:
                        output.write(block)
            after = _ordinary(source)
            if _stamp(before) == _stamp(after) and size == after.st_size:
                return {"sha256": digest.hexdigest(), "size": size, "sourceStamp": _stamp(after)}
        finally:
            if output is not None:
                output.close()
    raise ValueError("Файл сборки меняется во время подготовки. Повтори запуск дополнительного окна.")


def _ensure_parent(root, name):
    path = _inside(root, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    return _inside(root, name)


def prepare(root, pid, source, slot, status=lambda *_: None, *, share_worlds=False):
    """Refresh an already reserved idle slot, then return its game directory.

    A failed refresh never launches Java. Every published file is complete; an
    interrupted refresh retains a pending input inventory and is reconciled on
    the next attempt. Worlds/screenshots/logs are outside this managed set.
    """
    _valid_id(pid)
    _valid_slot(slot)
    root, source = Path(root).resolve(), Path(source).absolute()
    if source != folder(root, pid, 0):
        raise ValueError("Папка исходной сборки перенаправлена.")
    if slot == 0:
        require_idle_files(source)
        return source
    lifecycle.check()
    parent = _parent(root, pid)
    parent.mkdir(parents=True, exist_ok=True)
    _ordinary(parent, directory=True)
    destination = parent / ("slot-" + str(slot))
    if destination.exists() or destination.is_symlink():
        _ordinary(destination, directory=True)
        previous = _read_marker(destination, pid, slot)
        if share_worlds:
            _shared_saves(destination / "saves", source / "saves")
        # The registry covers launches made by BlockHarbor. Minecraft's own
        # locks also protect manual/Prism launches whose watcher was lost.
        require_idle_files(destination)
    else:
        with lifecycle.guard():
            destination.mkdir()
            previous = {"format": FORMAT, "profile": pid, "slot": slot, "complete": False, "files": {}}
            try:
                atomic_json(destination / MARKER, previous)
            except BaseException:
                # Only our just-created empty directory can be removed here.
                # A non-empty directory is deliberately retained for recovery.
                try:
                    destination.rmdir()
                except OSError:
                    pass
                raise
    staging.prune_abandoned(parent, "game-run-")
    status(f"Подготовка дополнительного окна Minecraft · {slot + 1}")
    with staging.owned_directory(parent, "game-run-") as temporary:
        snapshots, updates, removals, backups = {}, {}, [], {}
        backup_id = uuid.uuid4().hex
        old = previous["files"]
        previous_names = {name.casefold(): name for name in old}
        for name, path, info in _walk(source):
            previous_name = previous_names.get(name.casefold())
            if previous_name is not None and previous_name != name:
                # On Windows these names address the same file. Publishing a
                # replacement followed by removal of the old spelling would
                # delete it; fail before the pending manifest or slot changes.
                raise ValueError(
                    "В имени файла «" + name + "» изменён только регистр букв. "
                    "Файлы дополнительного окна сохранены. Верни прежнее имя «"
                    + previous_name + "» или задай имя, отличающееся не только заглавными буквами, и повтори запуск."
                )
            prior = old.get(name)
            staged = temporary / "inputs" / name
            if prior and prior["sourceStamp"] == _stamp(info):
                record = {key: prior[key] for key in ("sha256", "size", "sourceStamp")}
            else:
                record = _snapshot(path, staged)
            target = _inside(destination, name)
            target_info = _ordinary(target, missing=True)
            if target_info is not None and target_info.st_nlink != 1:
                raise ValueError("Файл дополнительного окна связан с другой папкой.")
            static = PurePosixPath(name).parts[0].casefold() in _STATIC
            must_sync = (target_info is None or not previous["complete"] or static
                         or not prior or record["sha256"] != prior["sha256"])
            target_hash = None
            if target_info is not None:
                if prior and prior["targetStamp"] == _stamp(target_info):
                    target_hash = prior.get("targetHash", prior["sha256"])
                else:
                    target_hash = _snapshot(target)["sha256"]
            record["targetStamp"] = _stamp(target_info) if target_info is not None else [0] * 5
            if target_hash is not None:
                record["targetHash"] = target_hash
            if must_sync:
                if target_hash != record["sha256"]:
                    if not staged.exists():
                        record.update(_snapshot(path, staged))
                    if target_info is not None and (not prior or target_hash != prior["sha256"]):
                        saved = temporary / "backups" / name
                        _snapshot(target, saved)
                        backups[name] = saved
                    updates[name] = staged
            snapshots[name] = record

        for name, prior in old.items():
            lifecycle.check()
            if name in snapshots:
                continue
            target = _inside(destination, name)
            info = _ordinary(target, missing=True)
            if info is None:
                continue
            actual = _snapshot(target)["sha256"]
            if PurePosixPath(name).parts[0].casefold() in _STATIC or actual == prior["sha256"]:
                if actual != prior["sha256"]:
                    saved = temporary / "backups" / name
                    _snapshot(target, saved)
                    backups[name] = saved
                removals.append(name)

        lifecycle.check()
        # Cancelled snapshots never touch a previously complete slot. Record
        # the entire planned input set before publishing: if the process dies
        # halfway through, even newly added/deleted inputs can be reconciled on
        # the next attempt. An incomplete slot is never offered as ready.
        pending = {**old, **snapshots}
        _write_marker(destination, pid, slot, pending, complete=False)
        for name, saved in backups.items():
            target = _ensure_parent(destination, BACKUPS + "/" + backup_id + "/" + name)
            with lifecycle.guard():
                os.replace(saved, target)
        for name, staged in updates.items():
            target = _ensure_parent(destination, name)
            with lifecycle.guard():
                os.replace(staged, target)
        for name in removals:
            target = _inside(destination, name)
            with lifecycle.guard():
                target.unlink(missing_ok=True)
        for name, record in snapshots.items():
            target = _inside(destination, name, missing=False)
            target_info = _ordinary(target)
            record["targetStamp"] = _stamp(target_info)
            # A runtime-edited mutable setting is deliberately retained when
            # its canonical source did not change since the previous launch.
            if name in updates:
                record.pop("targetHash", None)
        if share_worlds:
            with lifecycle.guard():
                _bind_worlds(source, destination, status)
        _write_marker(destination, pid, slot, snapshots, complete=True)
    return destination
