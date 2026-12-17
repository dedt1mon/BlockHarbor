"""Exact, additive Development mod sync for an explicitly accepted Steam join.

Only exact hashes absent from a successful Modrinth lookup may be requested
separately, via the opt-in, two-sided private exchange. A rejected catalog
record or an unreachable service must never silently downgrade to peer code.
The caller owns the profile lock and must wait for the game before commit.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time
from typing import TYPE_CHECKING
from urllib.parse import unquote, urlencode, urlsplit

from . import builtin_mods, compatibility, lifecycle, modfiles, modrinth, product, store, transfers

if TYPE_CHECKING:
    from .private_mods import Payload

MAX_HASHES = 280
MAX_MISSING = 40
MAX_DOWNLOAD = 512 * 1024**2
_MAX_LOCAL = 4 * 1024**3
_CHANGED = "Файлы сборки изменились. Подключись к миру ещё раз."
_UNAVAILABLE = "Не удалось подтвердить все моды в Modrinth. Попроси друга поделиться сборкой."
_BAD_FILE = "Проверка мода не пройдена. Установка остановлена."
_CONFLICT = "В сборке уже есть другая версия мода или мод отключён. Сверь сборку с другом."
_LIMIT = "Для автоподключения слишком много модов. Попроси друга поделиться сборкой."
_NETWORK = "Не удалось загрузить моды из Modrinth. Проверь подключение и повтори попытку."
_LOADERS = {"forge", "fabric", "quilt", "neoforge", "vanilla"}


def _check(cancelled):
    lifecycle.check()
    if cancelled():
        raise lifecycle.OperationCancelled("Подключение к миру отменено.")


def _identity(path, *, directory=False):
    info = path.lstat()
    if (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or path.resolve() != path
            or not (stat.S_ISDIR(info.st_mode) if directory else
                    stat.S_ISREG(info.st_mode) and info.st_nlink == 1)):
        raise ValueError("В папке сборки обнаружена ссылка. Установка остановлена.")
    return info.st_dev, info.st_ino


@dataclass
class _Snapshot:
    folders: dict
    active: dict
    disabled: dict
    manifest: tuple


def _require_supported(version, loader):
    if (not product.profile().development or type(loader) is not str or loader not in _LOADERS
            or type(version) is not str
            or not re.fullmatch(r"[1-9][0-9]{0,2}(?:\.[0-9]{1,3}){1,2}", version)):
        raise ValueError("Для этой сборки синхронизация модов недоступна.")


def _scan(instance, version, loader, cancelled, *, publishing=False):
    _require_supported(version, loader)
    _check(cancelled)
    folders = {instance: _identity(instance, directory=True)}
    active, disabled, hashes = {}, {}, set()
    if loader == "vanilla":
        return _Snapshot(folders, active, disabled, ())
    legacy = loader == "forge" and tuple(map(int, version.split("."))) < (1, 13)
    mods = instance / "mods"
    extensions = (".jar", ".zip") if legacy else (".jar",)
    local_only = {name for name, key, _, _ in builtin_mods._choices(version, loader)
                  if key in {"steam:core", "steam:addon", "bridge", "skin:quickskin", "skin:skinss"}
                  or key.startswith("skin:customskinloader")}
    total = 0
    for folder in ((mods, mods / version) if legacy else (mods,)):
        if not os.path.lexists(folder):
            break
        folders[folder] = _identity(folder, directory=True)
        with os.scandir(folder) as entries:
            for index, entry in enumerate(entries):
                _check(cancelled)
                if index >= 4096:
                    raise ValueError(_LIMIT)
                name = entry.name.casefold()
                if name.startswith(".") or not name.removesuffix(".disabled").endswith(extensions):
                    continue
                if not publishing and name.endswith(".disabled"):
                    continue
                path = folder / entry.name
                identity = _identity(path)
                size = path.stat().st_size
                total += size
                if (len(active) + len(disabled) >= 2 * MAX_HASHES
                        or total > _MAX_LOCAL or size > store.MAX_ADDON):
                    raise ValueError(_LIMIT)
                stamp = modfiles.file_stamp(path)
                digest = bytes.fromhex(modfiles.file_hash(path, stamp, "sha512"))
                if identity != _identity(path) or stamp != modfiles.file_stamp(path):
                    raise ValueError(_CHANGED)
                if name.endswith(".disabled"):
                    disabled[path] = digest
                    continue
                active[path] = digest
                # Keep ordinary dependencies such as Architectury and Fabric API.
                if entry.name in local_only and builtin_mods.verified_component(path, version, loader):
                    continue
                hashes.add(digest)
                if len(hashes) > MAX_HASHES:
                    raise ValueError(_LIMIT)
    return _Snapshot(folders, active, disabled, tuple(sorted(hashes)))


def inventory(instance, version, loader):
    """A deterministic inventory, without private names or disabled files."""
    return _scan(Path(instance).absolute(), version, loader, lambda: False).manifest


@dataclass(frozen=True)
class _File:
    name: str
    digest: bytes
    size: int
    url: str
    content: Payload | None = field(default=None, repr=False)


def _metadata(path, body=None):
    with lifecycle.response(modrinth._open(modrinth._API + path, modrinth._API_HOSTS,
                                           body, timeout=12)) as response:
        return modrinth._read_response(response)


def _catalog(missing, version, loader, cancelled, unknown):
    # Two bounded lookups irrespective of the number of missing files. Don't
    # expand remote dependencies beyond hashes present in this exact world.
    body = json.dumps({"algorithm": "sha512", "hashes": [d.hex() for d in missing]}).encode()
    releases = _metadata("/version_files", body)
    if not isinstance(releases, dict) or set(releases) - {d.hex() for d in missing}:
        raise ValueError(_UNAVAILABLE)
    absent = [d for d in missing if d.hex() not in releases]
    if absent:
        if unknown is None:
            raise ValueError(_UNAVAILABLE)
        unknown.extend(absent)
        missing = tuple(d for d in missing if d not in absent)
        if not missing:
            return []
    ids = [modrinth._id(row["project_id"]) for row in releases.values()]
    if len(set(ids)) != len(ids):
        raise ValueError(_CONFLICT)
    _check(cancelled)
    rows = _metadata("/projects?" + urlencode({"ids": json.dumps(ids)}))
    projects = {p["id"]: p for p in rows}
    if not isinstance(rows, list) or len(rows) != len(ids) or set(projects) != set(ids):
        raise ValueError(_UNAVAILABLE)
    files = []
    for digest in missing:
        record = releases[digest.hex()]
        pid, vid = record["project_id"], modrinth._id(record["id"])
        project = projects[pid]
        if (project.get("status") != "approved" or project.get("project_type") != "mod"
                or not isinstance(project.get("versions"), list) or vid not in project["versions"]
                or record.get("status") != "listed"
                or not isinstance(record.get("game_versions"), list) or version not in record["game_versions"]
                or not isinstance(record.get("loaders"), list) or loader not in record["loaders"]):
            raise ValueError(_UNAVAILABLE)
        if (project.get("client_side") == "unsupported"
                or record.get("environment") in {"server_only", "server_only_client_optional",
                                                 "dedicated_server_only", "singleplayer_only"}):
            continue
        if not isinstance(record["files"], list) or not 1 <= len(record["files"]) <= 128:
            raise ValueError(_UNAVAILABLE)
        matches = [f for f in record["files"] if f["hashes"].get("sha512") == digest.hex()]
        if len(matches) != 1:
            raise ValueError(_UNAVAILABLE)
        item = matches[0]
        # Historical records can encode a plus sign in either the metadata
        # or the CDN path. Validate the decoded name before any filesystem use.
        name = store.clean_filename(unquote(store.clean_filename(item["filename"]), errors="strict"))
        size = item["size"]
        url = transfers.allowed_url(item["url"], modrinth._CDN_HOSTS)
        parts = unquote(urlsplit(url).path, errors="strict").lstrip("/").split("/")
        if (not name.lower().endswith(".jar") or modrinth._NON_RUNTIME_JAR.search(name)
                or item.get("file_type") not in (None, "unknown")
                or not name.isprintable() or type(size) is not int or not 0 < size <= store.MAX_ADDON
                or len(parts) != 5 or parts[:3] != ["data", pid, "versions"]
                or parts[3] in ("", ".", "..") or parts[-1] != name):
            raise ValueError(_UNAVAILABLE)
        files.append(_File(name, digest, size, url))
    if sum(f.size for f in files) > MAX_DOWNLOAD:
        raise ValueError(_LIMIT)
    return files


def _validate_manifest(remote, loader):
    if (type(remote) is not tuple or len(remote) > MAX_HASHES
            or any(type(d) is not bytes or len(d) != 64 for d in remote)
            or len(set(remote)) != len(remote) or loader == "vanilla" and remote):
        raise ValueError("Некорректный список модов мира.")


def resolve(missing, version, loader, cancelled, *, unknown=None):
    """Preflight only. No mod download, staging file or overlay on failure."""
    _require_supported(version, loader)
    _validate_manifest(missing, loader)
    _check(cancelled)
    if not missing:
        return ()
    if len(missing) > MAX_MISSING:
        raise ValueError(_LIMIT)
    try:
        absent = [] if unknown is not None else None
        selected = _catalog(missing, version, loader, cancelled, absent)
    except (AttributeError, TypeError, KeyError, RecursionError, UnicodeError):
        raise ValueError(_UNAVAILABLE) from None
    except (OSError, HTTPException, modrinth.CatalogUnavailable):
        raise ValueError(_NETWORK) from None
    _check(cancelled)
    if len({item.name.casefold() for item in selected}) != len(selected):
        raise ValueError(_CONFLICT)
    if unknown is not None:
        unknown.extend(absent)
    return tuple(selected)


def _download(item, path, cancelled, report):
    digest = hashlib.sha512()
    remaining = item.size
    with lifecycle.response(transfers.open_https(item.url, modrinth._CDN_HOSTS, timeout=15)) as src:
        if src.getcode() != 200 or src.headers.get("Content-Encoding", "identity") != "identity":
            raise ValueError(_BAD_FILE)
        with path.open("xb") as out:
            read = getattr(src, "read1", src.read)
            while remaining:
                _check(cancelled)
                data = read(min(256 * 1024, remaining))
                if not data or len(data) > remaining:
                    raise ValueError(_BAD_FILE)
                digest.update(data)
                out.write(data)
                remaining -= len(data)
                report(item.size - remaining)
            if src.read(1) or digest.digest() != item.digest:
                raise ValueError(_BAD_FILE)


def _validate(snapshot, files, version, loader):
    existing = {p.parent.name + "/" + p.name: p for p in snapshot.active}
    additions = {item.name: temp for temp, item in files.items()}
    disabled_ids = {key for p in snapshot.disabled for key in modfiles.mod_info(p, modfiles.file_stamp(p))[0]}
    for path in files:
        store.verify_pack(path, "mods", loader)
        info = compatibility._metadata(path, modfiles.file_stamp(path), loader, version)
        if not info.direct or info.server_only:
            raise ValueError(_BAD_FILE)
        if info.direct & disabled_ids:
            raise ValueError(_CONFLICT)
    report = compatibility.local_report({"loader": loader, "version": version},
                                        existing, additions, strict_versions=True)
    if report["blocked"]:
        raise ValueError(_CONFLICT)
    if any(not dep["installed"] for dep in report["required"]):
        raise ValueError("У мода нет обязательной зависимости. Сверь список модов с другом.")


class _Plan:
    def __init__(self, instance, version, loader, snapshot):
        self.instance, self.version, self.loader = instance, version, loader
        self.snapshot = snapshot
        self.files = {}
        self.stage = self.stage_id = None
        self.written = {}
        self.new_folder = None
        self.finished = False

    @property
    def count(self):
        return len(self.files)

    def _ours(self):
        return (_identity(self.instance, directory=True) == self.snapshot.folders[self.instance]
                and self.stage is not None and _identity(self.stage, directory=True) == self.stage_id)

    def commit(self):
        """Only after game exit, under the launcher's build mutation lock."""
        if self.finished:
            raise ValueError(_CHANGED)
        self.finished = True
        if not self.files:
            return 0
        folder = self.instance / "mods"
        if not self._ours() or self.snapshot != _scan(
                self.instance, self.version, self.loader, lambda: False, publishing=True):
            raise ValueError(_CHANGED)
        store.require_idle_files(self.instance)
        for path, item in self.files.items():
            _identity(path)
            if path.stat().st_size != item.size or bytes.fromhex(
                    modfiles.file_hash(path, modfiles.file_stamp(path), "sha512")) != item.digest:
                raise ValueError(_BAD_FILE)
        with lifecycle.guard():
            try:
                if folder not in self.snapshot.folders:
                    folder.mkdir()
                    self.new_folder = _identity(folder, directory=True)
                for path, item in self.files.items():
                    if (not self._ours() or _identity(folder, directory=True)
                            != self.snapshot.folders.get(folder, self.new_folder)):
                        raise ValueError(_CHANGED)
                    dest = folder / item.name
                    identity = _identity(path)
                    modfiles.publish_new(path, dest)
                    self.written[dest] = (identity, item)
                    # On POSIX publish_new creates a hard link.
                    if os.name != "nt":
                        path.unlink()
            except BaseException:
                self.rollback()
                raise
        return self.count

    def rollback(self):
        """Undo only unchanged files created by this attempt."""
        folder = self.instance / "mods"
        try:
            if (not self._ours() or _identity(folder, directory=True)
                    != self.snapshot.folders.get(folder, self.new_folder)):
                return
        except (ValueError, OSError):
            return
        for dest, (identity, item) in reversed(tuple(self.written.items())):
            try:
                if _identity(dest) != identity or dest.stat().st_size != item.size:
                    continue
                # A cancelled launcher scope must still be able to clean up.
                # Hash fresh bytes outside the cancellable mod metadata cache.
                with dest.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha512").digest()
                if digest == item.digest and _identity(dest) == identity:
                    dest.unlink()
            except (OSError, ValueError):
                pass
        self.written.clear()
        if self.new_folder is not None:
            try:
                folder.rmdir()
            except OSError:
                pass  # another writer added content

    def close(self):
        """Release private staging only. A successful install is retained."""
        self.finished = True
        try:
            if self._ours():
                for path in self.files:
                    path.unlink(missing_ok=True)
                self.stage.rmdir()
        except (OSError, ValueError):
            pass
        self.stage = None


def prepare(instance, version, loader, remote, progress, cancelled, *, private=()):
    """Resolve, download and check an entire difference without changing mods/."""
    _validate_manifest(remote, loader)
    instance = Path(instance).absolute()
    snapshot = _scan(instance, version, loader, cancelled, publishing=True)
    plan = _Plan(instance, version, loader, snapshot)
    missing = tuple(sorted(set(remote) - set(snapshot.active.values())))
    if not missing:
        return plan
    deadline = time.monotonic() + 5 * 60

    def stopped():
        if time.monotonic() > deadline:
            raise ValueError("Загрузка модов заняла слишком много времени. Подключись ещё раз.")
        return cancelled()

    progress("Сверяем моды с каталогом Modrinth…")
    if private:
        from .private_mods import validate
        validate(private, require_content=True)
        provided = {f.digest for f in private}
        if not provided.issubset(missing) or len(missing) > MAX_MISSING:
            raise ValueError(_CHANGED)
        public = tuple(d for d in missing if d not in provided)
        selected = resolve(public, version, loader, stopped) + tuple(private)
        if (sum(f.size for f in selected) > MAX_DOWNLOAD
                or len({f.name.casefold() for f in selected}) != len(selected)):
            raise ValueError(_CONFLICT)
    else:
        selected = resolve(missing, version, loader, stopped)
    if not selected:
        return plan
    if len(selected) + len(snapshot.manifest) > MAX_HASHES:
        raise ValueError(_LIMIT)
    names = {p.name.casefold().removesuffix(".disabled") for p in (*snapshot.active, *snapshot.disabled)}
    for item in selected:
        if item.name.casefold() in names or item.digest in snapshot.disabled.values():
            raise ValueError(_CONFLICT)
    _check(stopped)
    plan.stage = Path(tempfile.mkdtemp(dir=instance, prefix=".bh-join-"))
    try:
        plan.stage_id = _identity(plan.stage, directory=True)
        total, completed = sum(f.size for f in selected), 0
        update = getattr(progress, "progress", None)
        for index, item in enumerate(selected, 1):
            progress(f"{index}/{len(selected)} · {item.name}")
            def report(received):
                if callable(update):
                    update({"friendDownload": {"done": completed + received, "total": total}})
            report(0)
            _check(stopped)
            path = plan.stage / f"{index}.part"
            plan.files[path] = item
            if item.content is None:
                _download(item, path, stopped, report)
            else:
                with path.open("xb") as output:
                    item.content.copy_verified(item, output, stopped, report)
            completed += item.size
        if callable(update):
            update({"friendDownload": None})
        progress(f"{len(selected)}/{len(selected)} · Проверяем моды…")
        _check(stopped)
        _validate(snapshot, plan.files, version, loader)
        _check(stopped)
        return plan
    except BaseException as error:
        plan.close()
        if isinstance(error, (OSError, HTTPException)):
            raise ValueError(_NETWORK) from None
        raise
