"""Durable local-copy intent; only a verified complete profile is published.

Every filesystem writer holds the same persistent OS mutex. Its identity is
part of each intent, so replacing a lock cannot grant ownership of older work.
Startup only lists bounded metadata. Resume and discard are explicit jobs.
The journal covers process interruption, not a transactional power-loss model.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from . import lifecycle, run_input_sources, run_manifest, run_materialize
from .sessions import FileMutex
from .store import KINDS, input_profile

FORMAT = "BlockHarborCopyOperation/1"
DEFERRED_SELECTION_FORMAT = "BlockHarborCopyOperation/2"
CATALOG_FORMAT = "BlockHarborCopyOperation/3"
WORKFLOW_FORMAT = "BlockHarborCopyOperation/4"
MAX_PENDING = 32
MAX_RECEIPTS = 512
MAX_ENTRIES = run_manifest.MAX_FILES * 24 + 8
_ID = re.compile(r"[a-f0-9]{32}\Z")
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_TERMINAL = {"committed", "cancelled"}
_PHASES = {"reserved", "copying", "ready", *_TERMINAL}
_UNKNOWN = "Незавершённая копия недоступна. Обнови список."
_CONFLICT = "Файлы незавершённой копии изменились или недоступны. Они сохранены."
_BUSY = "В другом окне BlockHarbor выполняется работа с копией сборки."
_PENDING = "Создание сборки прервалось. Можно продолжить из сохранённых файлов."
_CANCELLING = "Создание отменено. Осталось завершить уборку незавершённой копии."


class CopyConflict(ValueError):
    def __init__(self):
        super().__init__(_CONFLICT)


def _checkpoint(_name, _copy_id):
    """A no-op boundary used by real-process crash acceptance tests."""


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _identity(info):
    return [info.st_dev, info.st_ino, getattr(info, "st_birthtime_ns", None)]


def _decode_identity(value):
    if not isinstance(value, str) or len(value) > 256:
        raise CopyConflict()
    try:
        value = json.loads(value)
    except (ValueError, RecursionError):
        raise CopyConflict() from None
    if (not isinstance(value, list) or len(value) != 3
            or any(type(x) is not int or x < 0 for x in value[:2]) or value[1] == 0
            or value[2] is not None and (type(value[2]) is not int or value[2] < 0)):
        raise CopyConflict()
    return value


def _identifier(value):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError(_UNKNOWN)
    return value


class _CleanupScope(lifecycle.CancellationScope):
    def __init__(self):
        super().__init__()
        self.deadline = time.monotonic() + 1.0

    def check(self):
        super().check()
        if time.monotonic() > self.deadline:
            raise lifecycle.OperationCancelled(_CANCELLING)


class _Prefix:
    def __init__(self, length):
        self.remaining = length
        self.sha256, self.sha512 = hashlib.sha256(), hashlib.sha512()

    def write(self, block):
        part = block[:self.remaining]
        self.sha256.update(part)
        self.sha512.update(part)
        self.remaining -= len(part)
        return len(block)


class SnapshotCopies:
    def __init__(self, store, *, busy=lambda _profile_id: False):
        self.store = store
        self.busy = busy
        self.root = Path(store.root).absolute()
        self.instances = Path(store.instances).absolute()
        self.lock_path = self.root / ".snapshot-copy.lock"

    def _schema(self):
        # Development-only, lazy metadata. Never hold this write lock while
        # hashing, copying, waiting for an OS mutex or reporting UI progress.
        with self.store.connection() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS snapshot_copy_operations(
                id TEXT PRIMARY KEY, name TEXT NOT NULL, snapshot_id TEXT NOT NULL,
                file_count INTEGER NOT NULL, byte_count INTEGER NOT NULL,
                payload TEXT, phase TEXT NOT NULL, lock_identity TEXT NOT NULL,
                directory_identity TEXT, cancel_requested INTEGER NOT NULL DEFAULT 0,
                retained INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS snapshot_copy_entries(
                copy_id TEXT NOT NULL, path TEXT NOT NULL, kind TEXT NOT NULL,
                identity TEXT NOT NULL, PRIMARY KEY(copy_id,path));
            CREATE TABLE IF NOT EXISTS snapshot_copy_cancellations(
                id TEXT PRIMARY KEY, created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS snapshot_copy_workflows(
                copy_id TEXT PRIMARY KEY, operation_id TEXT NOT NULL UNIQUE,
                snapshot_id TEXT NOT NULL, name TEXT NOT NULL, allow_catalog INTEGER NOT NULL,
                phase TEXT NOT NULL, directory_identity TEXT, lock_identity TEXT NOT NULL,
                retained INTEGER NOT NULL DEFAULT 0);
            """)
            if "retained" not in {row[1] for row in db.execute("PRAGMA table_info(snapshot_copy_workflows)")}:
                # A development attempt made by an earlier local build cannot
                # prove complete cleanup; preserve that uncertainty on upgrade.
                db.execute("ALTER TABLE snapshot_copy_workflows ADD COLUMN retained INTEGER NOT NULL DEFAULT 1")

    @staticmethod
    def _has_schema(db):
        return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='snapshot_copy_operations'").fetchone() is not None

    def _row(self, copy_id):
        _identifier(copy_id)
        with self.store.connection() as db:
            if not self._has_schema(db):
                raise ValueError(_UNKNOWN)
            row = db.execute("""SELECT id,substr(name,1,49) AS name,
                substr(snapshot_id,1,65) AS snapshot_id,file_count,byte_count,substr(phase,1,33) AS phase,
                substr(lock_identity,1,257) AS lock_identity,
                substr(directory_identity,1,257) AS directory_identity,
                cancel_requested,retained,
                CASE WHEN length(CAST(payload AS BLOB))<=? THEN payload ELSE NULL END AS payload
                FROM snapshot_copy_operations WHERE id=?""",
                (run_manifest.MAX_MANIFEST + 4096, copy_id)).fetchone()
        if row is None:
            raise ValueError(_UNKNOWN)
        row = dict(row)
        self._summary(row)
        return row

    @staticmethod
    def _summary(row):
        if (not isinstance(row["id"], str) or not _ID.fullmatch(row["id"])
                or not isinstance(row["name"], str) or not 1 <= len(row["name"]) <= 48
                or not row["name"].strip() or any(ord(c) < 32 or ord(c) == 127 for c in row["name"])
                or not isinstance(row["snapshot_id"], str) or not _HASH.fullmatch(row["snapshot_id"])
                or row["phase"] not in _PHASES
                or type(row["file_count"]) is not int or not 0 <= row["file_count"] <= run_manifest.MAX_FILES
                or type(row["byte_count"]) is not int or not 0 <= row["byte_count"] <= run_manifest.MAX_BYTES
                or row["cancel_requested"] not in (0, 1) or row["retained"] not in (0, 1)):
            raise CopyConflict()

    @staticmethod
    def _result(row):
        return {"id": row["id"], "name": row["name"], "snapshotId": row["snapshot_id"],
                "fileCount": row["file_count"], "byteCount": row["byte_count"]}

    def _paths(self):
        run_manifest._ordinary(self.root, directory=True)
        run_manifest._ordinary(self.instances, directory=True)
        if self.instances != self.root / "instances":
            raise CopyConflict()

    @contextmanager
    def _locked(self, *, create=False, wait=True):
        self._paths()
        run_manifest._ordinary(self.lock_path, missing=create, private=True)
        mutex = FileMutex(self.lock_path, create=create)
        deadline = time.monotonic() + 30
        try:
            while not mutex.acquire():
                lifecycle.check()
                if not wait or time.monotonic() >= deadline:
                    raise ValueError(_BUSY)
                lifecycle.wait(.05)
            self._lock_info(mutex)
            yield mutex
        finally:
            mutex.close()

    def _lock_info(self, mutex):
        current = run_manifest._ordinary(self.lock_path, private=True)
        opened = os.fstat(mutex.handle.fileno())
        if not os.path.samestat(current, opened) or _identity(current) != _identity(opened):
            raise CopyConflict()
        return current

    def _owned_lock(self, row, mutex):
        if _decode_identity(row["lock_identity"]) != _identity(self._lock_info(mutex)):
            raise CopyConflict()

    def state(self):
        result = {"format": "BlockHarborPendingCopies/1", "busy": False, "items": []}
        try:
            with self.store.connection() as db:
                if not self._has_schema(db):
                    return result
                rows = [dict(r) for r in db.execute("""SELECT substr(id,1,33) AS id,substr(name,1,49) AS name,
                    substr(snapshot_id,1,65) AS snapshot_id,file_count,byte_count,substr(phase,1,33) AS phase,
                    substr(lock_identity,1,257) AS lock_identity,
                    substr(directory_identity,1,257) AS directory_identity,cancel_requested,retained
                    FROM snapshot_copy_operations WHERE phase NOT IN ('committed','cancelled')
                    ORDER BY created,id LIMIT ?""", (MAX_PENDING + 1,))]
            if not rows:
                return result
            lock_identity = None
            try:
                with self._locked(wait=False) as mutex:
                    lock_identity = _identity(self._lock_info(mutex))
            except ValueError as error:
                result["busy"] = str(error) == _BUSY
            except OSError:
                pass
            for row in rows[:MAX_PENDING]:
                try:
                    self._summary(row)
                except (ValueError, TypeError):
                    result["message"] = _CONFLICT
                    continue
                blocked = False
                if not result["busy"]:
                    try:
                        if lock_identity != _decode_identity(row["lock_identity"]):
                            raise CopyConflict()
                        folder = self.instances / row["id"]
                        info = run_manifest._ordinary(folder, directory=True, missing=True)
                        if (row["directory_identity"] is None and info is not None
                                or row["directory_identity"] is not None and
                                (info is None or _identity(info) != _decode_identity(row["directory_identity"]))):
                            raise CopyConflict()
                    except (OSError, ValueError, TypeError):
                        blocked = True
                state = "cancelling" if row["cancel_requested"] else "blocked" if blocked else "interrupted"
                result["items"].append({"id": row["id"], "name": row["name"],
                    "snapshotId": row["snapshot_id"], "fileCount": row["file_count"], "byteCount": row["byte_count"],
                    "state": state, "canResume": not (blocked or result["busy"] or row["cancel_requested"]),
                    "canCancel": not result["busy"], "message": _CANCELLING if row["cancel_requested"] else _CONFLICT if blocked else _PENDING})
            if len(rows) > MAX_PENDING:
                result["message"] = "Слишком много незавершённых копий. Сначала заверши или отмени предыдущие."
        except (OSError, sqlite3.Error, ValueError, TypeError):
            result["message"] = _CONFLICT
        return result

    def recover_pending(self):
        """Read metadata only, including when called under coordinator.operation."""
        return self.state()

    def _decode(self, row):
        try:
            if not isinstance(row["payload"], str):
                raise CopyConflict()
            value = json.loads(row["payload"])
            fields = {"format", "manifest", "snapshotId", "name"}
            legacy = isinstance(value, dict) and value.get("format") == FORMAT and set(value) == fields
            deferred = (isinstance(value, dict) and value.get("format") == DEFERRED_SELECTION_FORMAT
                        and set(value) == fields | {"selectOnCommit"} and value.get("selectOnCommit") is False)
            catalog = (isinstance(value, dict) and value.get("format") == CATALOG_FORMAT
                       and set(value) == fields | {"selectOnCommit", "allowCatalog"}
                       and type(value.get("selectOnCommit")) is bool and value.get("allowCatalog") is True)
            workflow = (isinstance(value, dict) and value.get("format") == WORKFLOW_FORMAT
                        and set(value) == fields | {"selectOnCommit", "allowCatalog", "ownerId"}
                        and value.get("selectOnCommit") is False and type(value.get("allowCatalog")) is bool
                        and isinstance(value.get("ownerId"), str) and _ID.fullmatch(value["ownerId"]))
            if (not (legacy or deferred or catalog or workflow) or value["name"] != row["name"]
                    or value["snapshotId"] != row["snapshot_id"]):
                raise CopyConflict()
            manifest = run_manifest.validate_manifest(value["manifest"])
            if (run_manifest.manifest_id(manifest) != row["snapshot_id"]
                    or len(manifest["files"]) != row["file_count"]
                    or sum(x["size"] for x in manifest["files"]) != row["byte_count"]
                    or not run_materialize.capability(manifest)["supported"]):
                raise CopyConflict()
            input_profile(row["name"], manifest["runtime"]["minecraft"], manifest["runtime"]["loader"])
            _decode_identity(row["lock_identity"])
            if row["directory_identity"] is not None:
                _decode_identity(row["directory_identity"])
        except (ValueError, TypeError, KeyError, RecursionError):
            raise CopyConflict() from None
        row["manifest"] = manifest
        # V2/V3 intentionally fail closed in older readers. Selection and V3's
        # explicit catalogue permission survive recovery in a different window.
        row["select_on_commit"] = value["selectOnCommit"] if catalog or workflow else legacy
        row["allow_catalog"] = value["allowCatalog"] if workflow else catalog
        row["workflow_owner"] = value["ownerId"] if workflow else None
        if workflow:
            owner = self._workflow(row["id"])
            if (owner["operation_id"] != row["workflow_owner"] or owner["snapshot_id"] != row["snapshot_id"]
                    or owner["name"] != row["name"] or bool(owner["allow_catalog"]) != row["allow_catalog"]
                    or owner["phase"] != "reserved" or owner["lock_identity"] != row["lock_identity"]):
                raise CopyConflict()
        row["records"] = run_materialize._records(manifest, row["snapshot_id"])
        row["expected"] = {x["path"]: x for x in manifest["files"]}
        for name, value in row["records"].items():
            data = run_materialize._record_bytes(value)
            row["expected"][name] = {"path": name, "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(), "sha512": hashlib.sha512(data).hexdigest()}
        directories = set(KINDS)
        for path in row["expected"]:
            parts = path.split("/")
            directories.update("/".join(parts[:i]) for i in range(1, len(parts)))
        row["directories"] = directories
        return row

    def _entries(self, row):
        with self.store.connection() as db:
            values = list(db.execute("""SELECT substr(path,1,513) AS path,substr(kind,1,33) AS kind,
                substr(identity,1,257) AS identity FROM snapshot_copy_entries
                WHERE copy_id=? LIMIT ?""", (row["id"], MAX_ENTRIES + 1)))
        if len(values) > MAX_ENTRIES:
            raise CopyConflict()
        result = {}
        for entry in values:
            path, kind = entry["path"], entry["kind"]
            if ((kind == "file" and path not in row["expected"])
                    or (kind == "directory" and path not in row["directories"])
                    or kind not in {"file", "directory"} or path in result):
                raise CopyConflict()
            result[path] = (kind, _decode_identity(entry["identity"]))
        row["_proofs"] = result
        return result

    def _folder(self, row, mutex):
        self._paths()
        self._owned_lock(row, mutex)
        folder = self.instances / row["id"]
        info = run_manifest._ordinary(folder, directory=True)
        if row["directory_identity"] is None or _identity(info) != _decode_identity(row["directory_identity"]):
            raise CopyConflict()
        return folder

    def _check(self, copy_id):
        lifecycle.check()
        # Called between files/directories: never reread the multi-MiB intent.
        with self.store.connection() as db:
            row = db.execute("SELECT substr(phase,1,33) AS phase,cancel_requested FROM snapshot_copy_operations WHERE id=?", (copy_id,)).fetchone()
        if row is None or row["phase"] not in _PHASES or row["cancel_requested"] not in (0, 1):
            raise CopyConflict()
        if row["phase"] in _TERMINAL or row["cancel_requested"]:
            raise lifecycle.OperationCancelled(_CANCELLING)

    def _parent_chain(self, row, mutex, relative):
        folder = self._folder(row, mutex)
        proofs = row.get("_proofs")
        if proofs is None:
            proofs = self._entries(row)
        parts = relative.split("/")
        current = folder
        for index, part in enumerate(parts[:-1], 1):
            current = current / part
            info = run_manifest._ordinary(current, directory=True)
            if proofs.get("/".join(parts[:index])) != ("directory", _identity(info)):
                raise CopyConflict()
        return current / parts[-1]

    def _remember_entry(self, row, path, kind, info):
        identity = _json(_identity(info))
        _decode_identity(identity)
        # Ownership is recorded even if cancellation arrived after mkdir/open.
        # No payload is written until this small transaction has committed.
        with self.store.connection() as db:
            db.execute("INSERT OR REPLACE INTO snapshot_copy_entries VALUES(?,?,?,?)",
                       (row["id"], path, kind, identity))
        if "_proofs" in row:
            row["_proofs"][path] = (kind, _identity(info))

    def _scan(self, row, mutex):
        folder = self._folder(row, mutex)
        proofs = self._entries(row)
        pending, seen = [folder], {}
        while pending:
            lifecycle.check()
            directory = pending.pop()
            info = run_manifest._ordinary(directory, directory=True)
            if directory != folder:
                relative = directory.relative_to(folder).as_posix()
                self._parent_chain(row, mutex, relative)
                if proofs.get(relative) != ("directory", _identity(info)):
                    raise CopyConflict()
            with os.scandir(directory) as items:
                for item in items:
                    lifecycle.check()
                    path = directory / item.name
                    relative = path.relative_to(folder).as_posix()
                    if relative not in proofs or len(seen) >= MAX_ENTRIES:
                        raise CopyConflict()
                    kind, identity = proofs[relative]
                    info = run_manifest._ordinary(path, directory=kind == "directory", private=kind == "file")
                    if _identity(info) != identity:
                        raise CopyConflict()
                    seen[relative] = info
                    if kind == "directory":
                        pending.append(path)
        self._folder(row, mutex)
        return seen, proofs

    def _prepare_directories(self, row, mutex):
        folder = self.instances / row["id"]
        if row["directory_identity"] is None:
            self._check(row["id"])
            self._owned_lock(row, mutex)
            folder.mkdir()  # Never adopt an unbound directory, even an empty one.
            _checkpoint("directory-created", row["id"])
            info = run_manifest._ordinary(folder, directory=True)
            identity = _json(_identity(info))
            _decode_identity(identity)
            with self.store.connection() as db:
                db.execute("UPDATE snapshot_copy_operations SET directory_identity=?,phase='copying' WHERE id=?",
                           (identity, row["id"]))
            row["directory_identity"] = identity
            row["phase"] = "copying"
            _checkpoint("directory-bound", row["id"])
        self._scan(row, mutex)
        proofs = self._entries(row)
        for relative in sorted(row["directories"], key=lambda p: (p.count("/"), p)):
            self._check(row["id"])
            path = self._parent_chain(row, mutex, relative)
            info = run_manifest._ordinary(path, directory=True, missing=True)
            if info is None:
                run_manifest._ordinary(path.parent, directory=True)
                path.mkdir()
                info = run_manifest._ordinary(path, directory=True)
                self._remember_entry(row, relative, "directory", info)
                proofs[relative] = ("directory", _identity(info))
            elif proofs.get(relative) != ("directory", _identity(info)):
                raise CopyConflict()

    def _recoverable_file(self, row, mutex, relative, info, *, budget=None, sources=None):
        """Verify an owned full file or an exact prefix of its checked source."""
        expected = row["expected"][relative]
        if info.st_size > expected["size"]:
            raise CopyConflict()
        cost = info.st_size + (expected["size"] if info.st_size not in (0, expected["size"]) else 0)
        if budget is not None:
            budget[0] -= cost * (2 if os.name == "nt" else 1)
            if budget[0] < 0:
                raise lifecycle.OperationCancelled(_CANCELLING)
        path = self._parent_chain(row, mutex, relative)
        before = run_manifest._stamp(info)
        retained = io.BytesIO() if sources is not None and sources.is_config(expected) else None
        if sources is not None and relative not in row["records"]:
            sources.reserve_read(info.st_size)
        actual = run_manifest._read_file(path, maximum=info.st_size, private=True, output=retained)
        self._parent_chain(row, mutex, relative)
        if actual["size"] != info.st_size or run_manifest._stamp(run_manifest._ordinary(path, private=True)) != before:
            raise CopyConflict()
        if info.st_size == expected["size"]:
            if any(actual[key] != expected[key] for key in ("size", "sha256", "sha512")):
                raise CopyConflict()
            if retained is not None:
                sources.check_canonical(expected, retained.getvalue())
            return True
        prefix = _Prefix(info.st_size)
        if relative in row["records"]:
            prefix.write(run_materialize._record_bytes(row["records"][relative]))
        elif info.st_size:
            if sources is not None:
                # Explicit resume may recover a missing CAS object from a
                # bounded donor or an explicitly allowed full catalogue read.
                # Cleanup never receives this resolver or network permission.
                sources.read(expected, output=prefix)
            else:
                source = run_manifest._object_directory(self.root) / expected["sha256"]
                complete = run_manifest._read_file(source, output=prefix, maximum=expected["size"], private=True)
                if any(complete[key] != expected[key] for key in ("size", "sha256", "sha512")):
                    raise CopyConflict()
        if (prefix.remaining or prefix.sha256.hexdigest() != actual["sha256"]
                or prefix.sha512.hexdigest() != actual["sha512"]):
            raise CopyConflict()
        return False

    def _remove_file(self, row, mutex, relative, info):
        path = self._parent_chain(row, mutex, relative)
        current = run_manifest._ordinary(path, private=True)
        if run_manifest._stamp(current) != run_manifest._stamp(info):
            raise CopyConflict()
        path.unlink()
        _checkpoint("file-removed", row["id"])
        with self.store.connection() as db:
            db.execute("DELETE FROM snapshot_copy_entries WHERE copy_id=? AND path=?", (row["id"], relative))
        row.get("_proofs", {}).pop(relative, None)

    def _write_file(self, row, mutex, relative, *, sources):
        path = self._parent_chain(row, mutex, relative)
        parent = run_manifest._ordinary(path.parent, directory=True)

        def opened(target, info):
            self._parent_chain(row, mutex, relative)
            if (target != path or not os.path.samestat(info, run_manifest._ordinary(path, private=True))
                    or not os.path.samestat(parent, run_manifest._ordinary(path.parent, directory=True))):
                raise CopyConflict()
            self._remember_entry(row, relative, "file", info)
            _checkpoint("file-opened", row["id"])

        if relative in row["records"]:
            run_materialize._write_record(path, row["records"][relative], on_open=opened)
        else:
            sources.copy(row["expected"][relative], path, on_open=opened, preserve_on_error=True)
        _checkpoint("file-copied", row["id"])

    @staticmethod
    def _taken(db, copy_id):
        return any(db.execute("SELECT 1 FROM " + table + " WHERE id=?", (copy_id,)).fetchone()
                   for table in ("profiles", "deleted_profiles", "build_purges"))

    def request_cancel(self, copy_id):
        """Persist cancellation even before the waiting worker reserves its ID."""
        _identifier(copy_id)
        self._schema()
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT phase FROM snapshot_copy_operations WHERE id=?", (copy_id,)).fetchone()
            if row and row["phase"] == "committed":
                return {"committed": True, "cancelRequested": False}
            if row:
                # A reserved intent already provides durable identity; it never
                # needs a tombstone slot to remain cancellable.
                if row["phase"] not in _PHASES:
                    raise CopyConflict()
                db.execute("UPDATE snapshot_copy_operations SET cancel_requested=1 WHERE id=?", (copy_id,))
            else:
                # IDs only enter this path from a validated current job.
                # Never evict a recent cancellation of a waiting worker.
                db.execute("DELETE FROM snapshot_copy_cancellations WHERE created<?", (time.time() - 3600,))
                if db.execute("SELECT COUNT(*) FROM snapshot_copy_cancellations").fetchone()[0] >= 4096:
                    if not db.execute("SELECT 1 FROM snapshot_copy_cancellations WHERE id=?", (copy_id,)).fetchone():
                        raise ValueError(_BUSY)
                db.execute("INSERT OR IGNORE INTO snapshot_copy_cancellations VALUES(?,?)", (copy_id, time.time()))
        _checkpoint("cancel-requested", copy_id)
        return {"committed": False, "cancelRequested": True}

    def _reserve(self, snapshot_id, name, copy_id, mutex, *, select_on_commit=True, allow_catalog=False, sources,
                 workflow_owner=None):
        manifest, name, _records = run_materialize._recipe(self.store, snapshot_id, name, input_sources=sources)
        if any(ord(c) == 127 for c in name):
            raise ValueError("Название сборки должно содержать от 1 до 48 символов.")
        payload = _json({"format": WORKFLOW_FORMAT if workflow_owner else CATALOG_FORMAT if allow_catalog else FORMAT if select_on_commit else DEFERRED_SELECTION_FORMAT,
                         "snapshotId": snapshot_id, "name": name, "manifest": manifest,
                         **({"selectOnCommit": False, "allowCatalog": allow_catalog, "ownerId": workflow_owner} if workflow_owner else
                            {"selectOnCommit": select_on_commit, "allowCatalog": True} if allow_catalog else
                            {} if select_on_commit else {"selectOnCommit": False})})
        lock_identity = _json(_identity(self._lock_info(mutex)))
        _decode_identity(lock_identity)
        with lifecycle.guard(), self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if workflow_owner:
                self._workflow_parent(db, workflow_owner, copy_id, snapshot_id, name, allow_catalog)
            if db.execute("SELECT 1 FROM snapshot_copy_cancellations WHERE id=?", (copy_id,)).fetchone():
                raise lifecycle.OperationCancelled(_CANCELLING)
            if (self._taken(db, copy_id) or (self.instances / copy_id).exists()
                    or (self.instances / copy_id).is_symlink()):
                raise FileExistsError("Для копии нужна новая пустая папка сборки.")
            if db.execute("SELECT COUNT(*) FROM snapshot_copy_operations WHERE phase NOT IN ('committed','cancelled')").fetchone()[0] >= MAX_PENDING:
                raise ValueError("Слишком много незавершённых копий. Сначала заверши или отмени предыдущие.")
            if workflow_owner:
                if db.execute("SELECT COUNT(*) FROM snapshot_copy_workflows").fetchone()[0] >= MAX_RECEIPTS:
                    raise ValueError("Слишком много сохранённых операций подготовки.")
                db.execute("""INSERT INTO snapshot_copy_workflows
                    (copy_id,operation_id,snapshot_id,name,allow_catalog,phase,directory_identity,lock_identity)
                    VALUES(?,?,?,?,?,'reserved',NULL,?)""",
                           (copy_id, workflow_owner, snapshot_id, name, int(allow_catalog), lock_identity))
            db.execute("""INSERT INTO snapshot_copy_operations
                (id,name,snapshot_id,file_count,byte_count,payload,phase,lock_identity,created)
                VALUES(?,?,?,?,?,?,'reserved',?,?)""", (copy_id, name, snapshot_id, len(manifest["files"]),
                sum(x["size"] for x in manifest["files"]), payload, lock_identity, time.time()))
            db.execute("""DELETE FROM snapshot_copy_operations WHERE phase IN ('committed','cancelled')
                AND id NOT IN (SELECT id FROM snapshot_copy_operations WHERE phase IN ('committed','cancelled')
                ORDER BY created DESC,id DESC LIMIT ?)""", (MAX_RECEIPTS,))
        _checkpoint("reserved", copy_id)
        return self._decode(self._row(copy_id))

    def _publish(self, row, mutex):
        seen, _proofs = self._scan(row, mutex)
        if {p: run_manifest._stamp(v) for p, v in seen.items()} != row["_verified"]:
            raise CopyConflict()
        runtime = row["manifest"]["runtime"]
        try:
            with lifecycle.guard(), self.store.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                current = db.execute("SELECT phase,cancel_requested FROM snapshot_copy_operations WHERE id=?", (row["id"],)).fetchone()
                if not current or current["phase"] in _TERMINAL or current["cancel_requested"]:
                    raise lifecycle.OperationCancelled(_CANCELLING)
                if self._taken(db, row["id"]):
                    raise CopyConflict()
                db.execute("INSERT INTO profiles VALUES(?,?,?,?)", (row["id"], row["name"], runtime["minecraft"], runtime["loader"]))
                from . import run_shared_inputs
                run_shared_inputs.inherit(db, row["id"], row["manifest"])
                if row["select_on_commit"]:
                    db.execute("REPLACE INTO settings VALUES('active',?)", (row["id"],))
                db.execute("UPDATE snapshot_copy_operations SET phase='committed',payload=NULL,directory_identity=NULL WHERE id=?", (row["id"],))
                if row.get("workflow_owner"):
                    changed = db.execute("""UPDATE snapshot_copy_workflows SET phase='committed',directory_identity=?
                        WHERE copy_id=? AND operation_id=? AND phase='reserved'""",
                        (row["directory_identity"], row["id"], row["workflow_owner"]))
                    if changed.rowcount != 1:
                        raise CopyConflict()
                db.execute("DELETE FROM snapshot_copy_entries WHERE copy_id=?", (row["id"],))
                db.execute("DELETE FROM snapshot_copy_cancellations WHERE id=?", (row["id"],))
                _checkpoint("before-commit", row["id"])
        except Exception:
            # A COMMIT acknowledgement can be lost after the durable commit.
            # If even this fresh read fails, retain everything; never rmtree.
            if self._row(row["id"])["phase"] != "committed":
                raise
        _checkpoint("committed", row["id"])
        if row["select_on_commit"] and hasattr(self.store, "remember"):
            self.store.remember({"active": row["id"]})
        return self._result(row)

    def _execute(self, row, mutex, status, *, sources):
        self._owned_lock(row, mutex)
        self._check(row["id"])
        with self.store.connection() as db:
            if self._taken(db, row["id"]):
                raise CopyConflict()
        # The durable intent was authorized once. A live source game is no
        # longer needed, but its canonical retained description must still agree.
        manifest, _name, _records = run_materialize._recipe(
            self.store, row["snapshot_id"], row["name"], check_space=False,
            input_sources=sources, verify_config=False)
        if manifest != row["manifest"]:
            raise CopyConflict()
        status("Продолжаем создание сборки из сохранённых файлов…" if row["directory_identity"] else "Создаём отдельную сборку из сохранённых файлов…")
        progress = getattr(status, "progress", None)
        if progress:
            progress({"copyId": row["id"]})
        self._prepare_directories(row, mutex)
        seen, _proofs = self._scan(row, mutex)
        for relative, expected in row["expected"].items():
            self._check(row["id"])
            if relative in seen:
                complete = self._recoverable_file(row, mutex, relative, seen[relative], sources=sources)
                if complete:
                    if relative not in row["records"]:
                        sources.count_existing(expected)
                    continue
                self._remove_file(row, mutex, relative, seen[relative])
            if expected["size"] + 64 * 1024 > shutil.disk_usage(self.instances).free:
                raise ValueError("Недостаточно места на диске для отдельной копии снимка.")
            self._write_file(row, mutex, relative, sources=sources)
            if progress:
                progress({"inputSources": sources.summary()})
        self._check(row["id"])
        status("Проверяем файлы новой сборки…")
        folder = self._folder(row, mutex)
        before, _proofs = self._scan(row, mutex)
        for entry in row["manifest"]["files"]:
            sources.reserve_read(entry["size"])
        run_materialize._verify_copy(folder, row["manifest"], row["records"], empty_directories=KINDS)
        after, _proofs = self._scan(row, mutex)
        if {p: run_manifest._stamp(v) for p, v in before.items()} != {p: run_manifest._stamp(v) for p, v in after.items()}:
            raise CopyConflict()
        row["_verified"] = {p: run_manifest._stamp(v) for p, v in after.items()}
        self._check(row["id"])
        with self.store.connection() as db:
            db.execute("UPDATE snapshot_copy_operations SET phase='ready' WHERE id=? AND phase NOT IN ('committed','cancelled')", (row["id"],))
        _checkpoint("verified", row["id"])
        result = self._publish(row, mutex)
        return {**result, "inputSources": sources.summary()}

    def _cancel_result(self, row):
        result = {"cancelled": row["phase"] != "committed", "retained": bool(row["retained"]),
                  "id": row["id"], "name": row["name"], "snapshotId": row["snapshot_id"]}
        if row["phase"] == "committed":
            result["createdProfile"] = row["id"]
        return result

    def _finish_cancel(self, copy_id, retained):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""UPDATE snapshot_copy_operations SET phase='cancelled',cancel_requested=1,
                retained=?,payload=NULL,directory_identity=NULL WHERE id=? AND phase!='committed'""", (int(retained), copy_id))
            db.execute("DELETE FROM snapshot_copy_entries WHERE copy_id=?", (copy_id,))
            db.execute("DELETE FROM snapshot_copy_cancellations WHERE id=?", (copy_id,))
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='snapshot_copy_workflows'").fetchone():
                db.execute("UPDATE snapshot_copy_workflows SET phase='cancelled',retained=? WHERE copy_id=? AND phase!='committed'", (int(retained), copy_id))
        _checkpoint("cancelled", copy_id)
        return self._cancel_result(self._row(copy_id))

    def _cleanup(self, row, mutex, *, budget=None):
        self._owned_lock(row, mutex)
        with self.store.connection() as db:
            if self._taken(db, row["id"]):
                raise CopyConflict()
        folder = self.instances / row["id"]
        info = run_manifest._ordinary(folder, directory=True, missing=True)
        if info is None:
            return False
        seen, proofs = self._scan(row, mutex)
        files = {p: info for p, info in seen.items() if proofs[p][0] == "file"}
        directories = {p: proofs[p][1] for p in seen if proofs[p][0] == "directory"}
        # Validate every known file before starting cleanup. Unexpected files,
        # replacement identities or nonmatching bytes preserve the whole tree.
        for relative, info in files.items():
            lifecycle.check()
            self._recoverable_file(row, mutex, relative, info, budget=budget)
        for relative, info in files.items():
            lifecycle.check()
            self._remove_file(row, mutex, relative, info)
        for relative in sorted(directories, key=lambda p: (p.count("/"), p), reverse=True):
            lifecycle.check()
            path = self._parent_chain(row, mutex, relative)
            current = run_manifest._ordinary(path, directory=True)
            if _identity(current) != directories[relative]:
                raise CopyConflict()
            path.rmdir()  # Refuses any new/unknown content, never recursive.
            with self.store.connection() as db:
                db.execute("DELETE FROM snapshot_copy_entries WHERE copy_id=? AND path=?", (row["id"], relative))
            row.get("_proofs", {}).pop(relative, None)
        self._folder(row, mutex).rmdir()
        return False

    def _discard_locked(self, row, mutex, *, budget=None):
        if row["phase"] in _TERMINAL:
            return self._cancel_result(row)
        try:
            row = self._decode(row)
            retained = self._cleanup(row, mutex, budget=budget)
        except lifecycle.OperationCancelled:
            raise  # Durable cancellation remains available for a later cleanup.
        except (OSError, ValueError, TypeError):
            retained = True
        return self._finish_cancel(row["id"], retained)

    def _attempt(self, row, mutex, status, *, initial=False, sources=None):
        sources = sources or run_input_sources.InputSources(self.store, busy=self.busy, status=status,
                                                           allow_catalog=row["allow_catalog"])
        try:
            return self._execute(row, mutex, status, sources=sources)
        except Exception as error:
            # Do not clean up if the commit outcome cannot be read. Receipt has
            # priority over cancellation, old names, moved/purged profiles, etc.
            with lifecycle.bind(None):
                current = self._row(row["id"])
                if current["phase"] == "committed":
                    return self._result(current)
                # A catalogue operation can fail temporarily after receiving a
                # prefix. Its durable permission remains available for explicit
                # resume; cancellation still takes the offline cleanup path.
                if (not row.get("workflow_owner") and
                        ((initial and not row["allow_catalog"]) or isinstance(error, lifecycle.OperationCancelled))):
                    self.request_cancel(row["id"])
                    try:
                        with lifecycle.bind(_CleanupScope()):
                            self._discard_locked(self._row(row["id"]), mutex, budget=[32 * 1024**2])
                    except (OSError, ValueError, sqlite3.Error):
                        pass  # No slow cleanup on X; the durable intent remains.
            raise

    def create(self, snapshot_id, *, name, status=lambda _message: None, copy_id=None, select_on_commit=True,
               allow_catalog=False):
        lifecycle.check()
        if type(select_on_commit) is not bool or type(allow_catalog) is not bool:
            raise ValueError("Некорректный запрос.")
        copy_id = _identifier(copy_id if copy_id is not None else uuid.uuid4().hex)
        self._schema()
        with self._locked(create=True) as mutex:
            sources = run_input_sources.InputSources(self.store, busy=self.busy, status=status, allow_catalog=allow_catalog)
            row = self._reserve(snapshot_id, name, copy_id, mutex, select_on_commit=select_on_commit,
                                allow_catalog=allow_catalog, sources=sources)
            return self._attempt(row, mutex, status, initial=True, sources=sources)

    def _workflow(self, copy_id, *, missing=False):
        """A separate receipt survives pruning of the ordinary copy journal."""
        _identifier(copy_id)
        with self.store.connection() as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='snapshot_copy_workflows'").fetchone() is None:
                value = None
            else:
                value = db.execute("""SELECT substr(copy_id,1,33) AS copy_id,
                    substr(operation_id,1,33) AS operation_id,substr(snapshot_id,1,65) AS snapshot_id,
                    substr(name,1,49) AS name,allow_catalog,substr(phase,1,17) AS phase,
                    substr(directory_identity,1,257) AS directory_identity,
                    substr(lock_identity,1,257) AS lock_identity,retained
                    FROM snapshot_copy_workflows WHERE copy_id=?""", (copy_id,)).fetchone()
        if value is None:
            if missing:
                return None
            raise CopyConflict()
        value = dict(value)
        if (value["copy_id"] != copy_id or not isinstance(value["operation_id"], str)
                or not _ID.fullmatch(value["operation_id"]) or not isinstance(value["snapshot_id"], str)
                or not _HASH.fullmatch(value["snapshot_id"]) or not isinstance(value["name"], str)
                or not 1 <= len(value["name"]) <= 48 or value["name"] != value["name"].strip()
                or any(ord(c) < 32 or ord(c) == 127 for c in value["name"])
                or value["allow_catalog"] not in (0, 1) or value["retained"] not in (0, 1)
                or value["phase"] not in {"reserved", "committed", "cancelled"}):
            raise CopyConflict()
        _decode_identity(value["lock_identity"])
        if value["directory_identity"] is not None:
            _decode_identity(value["directory_identity"])
        if value["phase"] == "committed" and value["directory_identity"] is None:
            raise CopyConflict()
        return value

    def _workflow_result(self, owner, mutex):
        """Reconcile a committed child without allocating or adopting a folder."""
        if owner["lock_identity"] != _json(_identity(self._lock_info(mutex))):
            raise CopyConflict()
        folder = self.instances / owner["copy_id"]
        info = run_manifest._ordinary(folder, directory=True)
        if _identity(info) != _decode_identity(owner["directory_identity"]):
            raise CopyConflict()
        manifest = run_manifest.read_manifest(self.root, owner["snapshot_id"])
        profile = self.store.profile(owner["copy_id"])
        if profile != {"id": owner["copy_id"], "name": owner["name"],
                       "version": manifest["runtime"]["minecraft"], "loader": manifest["runtime"]["loader"]}:
            raise CopyConflict()
        expected = run_materialize._records(manifest, owner["snapshot_id"])[run_materialize.RECEIPT]
        output = io.BytesIO()
        run_manifest._read_file(folder / run_materialize.RECEIPT, output=output, maximum=4096, private=True)
        if output.getvalue() != run_materialize._record_bytes(expected):
            raise CopyConflict()
        return {"id": owner["copy_id"], "name": owner["name"], "snapshotId": owner["snapshot_id"],
                "fileCount": len(manifest["files"]), "byteCount": sum(x["size"] for x in manifest["files"])}

    def ensure_workflow(self, owner_id, snapshot_id, *, copy_id, name, allow_catalog=False,
                        status=lambda _message: None):
        """One durable parent owns one child, including its terminal receipt.

        V4 interruption is never implicit cancellation. A missing journal after
        ownership was recorded fails closed; it cannot create a second copy.
        """
        _identifier(owner_id)
        _identifier(copy_id)
        if owner_id == copy_id or type(allow_catalog) is not bool:
            raise CopyConflict()
        self._schema()
        with self._locked(create=True) as mutex:
            with self.store.connection() as db:
                self._workflow_parent(db, owner_id, copy_id, snapshot_id, name, allow_catalog)
            owner = self._workflow(copy_id, missing=True)
            if owner is not None:
                if (owner["operation_id"] != owner_id or owner["snapshot_id"] != snapshot_id
                        or owner["name"] != name or bool(owner["allow_catalog"]) is not allow_catalog):
                    raise CopyConflict()
                if owner["phase"] == "committed":
                    return self._workflow_result(owner, mutex)
                if owner["phase"] == "cancelled":
                    raise lifecycle.OperationCancelled(_CANCELLING)
                row = self._decode(self._row(copy_id))
                return self._attempt(row, mutex, status)
            with self.store.connection() as db:
                if db.execute("SELECT 1 FROM snapshot_copy_operations WHERE id=?", (copy_id,)).fetchone():
                    raise CopyConflict()
            sources = run_input_sources.InputSources(self.store, busy=self.busy, status=status,
                                                     allow_catalog=allow_catalog)
            row = self._reserve(snapshot_id, name, copy_id, mutex, select_on_commit=False,
                                allow_catalog=allow_catalog, sources=sources, workflow_owner=owner_id)
            return self._attempt(row, mutex, status, initial=True, sources=sources)

    @staticmethod
    def _workflow_parent(db, owner_id, copy_id, snapshot_id, name, allow_catalog):
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='snapshot_guest_preparations'").fetchone() is None:
            raise CopyConflict()
        parent = db.execute("""SELECT substr(mode,1,17) AS mode,substr(profile_id,1,33) AS profile_id,
            substr(snapshot_id,1,65) AS snapshot_id,substr(name,1,49) AS name,allow_catalog,
            substr(phase,1,17) AS phase,cancel_requested
            FROM snapshot_guest_preparations WHERE id=?""", (owner_id,)).fetchone()
        if (parent is None or parent["mode"] != "copy" or parent["profile_id"] != copy_id
                or parent["snapshot_id"] != snapshot_id or parent["name"] != name
                or parent["allow_catalog"] not in (0, 1) or bool(parent["allow_catalog"]) is not allow_catalog
                or parent["phase"] not in {"copying", "preparing", "verifying"}):
            raise CopyConflict()
        if parent["cancel_requested"] not in (0, 1):
            raise CopyConflict()
        if parent["cancel_requested"]:
            raise lifecycle.OperationCancelled(_CANCELLING)

    def resume(self, copy_id, *, status=lambda _message: None):
        row = self._row(copy_id)
        if row["phase"] == "committed":
            return self._result(row)
        if row["phase"] == "cancelled" or row["cancel_requested"]:
            raise lifecycle.OperationCancelled(_CANCELLING)
        with self._locked() as mutex:
            row = self._row(copy_id)
            if row["phase"] == "committed":
                return self._result(row)
            return self._attempt(self._decode(row), mutex, status)

    def discard(self, copy_id, *, status=lambda _message: None):
        row = self._row(copy_id)
        if row["phase"] in _TERMINAL:
            return self._cancel_result(row)
        self.request_cancel(copy_id)
        status("Убираем незавершённую копию сборки…")
        try:
            with self._locked() as mutex:
                return self._discard_locked(self._row(copy_id), mutex)
        except lifecycle.OperationCancelled:
            raise
        except OSError:
            # An absent/replaced/unreadable lock cannot authorize deletion.
            return self._finish_cancel(copy_id, True)
