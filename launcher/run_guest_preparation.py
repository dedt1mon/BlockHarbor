"""One explicitly chosen guest profile, recovered from a bounded durable intent.

The caller authorizes a completed window-owned search and holds the coordinator
operation while executing run/cancel/for_launch. Startup only lists metadata.
Existing candidates are read-only. A new copy owns a single V4 child operation;
neither shutdown nor an ordinary preparation error silently cancels that child.
"""

from __future__ import annotations

from contextlib import contextmanager
from functools import wraps
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time

from . import lifecycle, run_candidates, run_copy_recovery, run_manifest, run_materialize
from . import run_preparation, run_shared_inputs
from .sessions import FileMutex
from .store import input_profile

FORMAT = "BlockHarborGuestPreparation/1"
STATE_FORMAT = "BlockHarborGuestPreparations/1"
MAX_PENDING = 32
MAX_RECORDS = 512
MAX_ITEMS = 32
MAX_BINDING = 4096
_ID = re.compile(r"[a-f0-9]{32}\Z")
_SEARCH = re.compile(r"[a-f0-9]{10}\Z")
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_PHASES = {"reserved", "copying", "preparing", "verifying", "ready", "cancelled"}
_TERMINAL = {"ready", "cancelled"}
INVALID = "Выбери актуальный результат поиска для подготовки сборки."
CONFLICT = "Сохранённая подготовка изменилась или недоступна. Данные сохранены."
BUSY = "В другом окне выполняется подготовка гостевой сборки."
CANCELLED = "Подготовка гостевой сборки отменена. Сохранённые сборки не удалены."
PENDING = "Подготовку можно продолжить с сохранённого этапа."
READY = "Выбранный состав проверен. Сборку можно запустить с повторной проверкой."
UNAVAILABLE = "Подготовка не завершена. Сборка и проверенный кэш сохранены; можно повторить."


def _checkpoint(_name, _operation_id):
    """Deterministic interruption boundary for real-process regression cases."""


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _identifier(value):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError(INVALID)
    return value


def _safe_errors(method):
    @wraps(method)
    def call(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        except lifecycle.OperationCancelled:
            raise
        except (OSError, sqlite3.Error, KeyError, TypeError, RecursionError, RuntimeError):
            raise ValueError(UNAVAILABLE) from None
    return call


def capability(manifest, *, mode="local"):
    try:
        value = run_manifest.validate_manifest(manifest)
        if not run_materialize.capability(value)["supported"]:
            return {"available": False, "message": "Этот состав пока не поддерживает подготовку гостевой сборки."}
        if value["runtime"] != run_preparation.RUNTIME:
            return {"available": False, "message": run_preparation.UNSUPPORTED}
        if not run_preparation._windows_x64():
            return {"available": False, "message": run_preparation.PLATFORM}
        if mode not in {"local", "direct"}:
            return {"available": False, "message": run_preparation.ENGINE}
        return {"available": True, "message": "Можно подготовить выбранную сборку и проверить её перед запуском."}
    except lifecycle.OperationCancelled:
        raise
    except (ValueError, TypeError, KeyError, RecursionError):
        return {"available": False, "message": INVALID}


class _CleanupScope(lifecycle.CancellationScope):
    def __init__(self):
        super().__init__()
        self.deadline = time.monotonic() + 2

    def check(self):
        super().check()
        if time.monotonic() >= self.deadline:
            raise lifecycle.OperationCancelled(CANCELLED)


class _OperationScope(lifecycle.CancellationScope):
    """Bridge another window's durable cancel to owned network/process resources."""
    def __init__(self, service, operation_id):
        super().__init__()
        self.service, self.operation_id = service, operation_id
        self.parent = lifecycle.current_scope()
        self.remove_parent = self.parent.on_cancel(self.cancel) if self.parent else lambda: None
        self.stopped = threading.Event()
        self.observer = threading.Thread(target=self._observe, daemon=True, name="bh-guest-cancel")
        self.observer.start()

    def _observe(self):
        while not self.stopped.wait(.1):
            try:
                if self.service._cancel_requested(self.operation_id):
                    self.cancel()
                    return
            except (OSError, ValueError, sqlite3.Error):
                self.cancel()
                return

    def check(self):
        super().check()
        if self.parent:
            self.parent.check()
        if self.service._cancel_requested(self.operation_id):
            self.cancel()
            raise lifecycle.OperationCancelled(CANCELLED)

    def close(self):
        self.stopped.set()
        self.remove_parent()
        self.observer.join(timeout=.2)


class GuestPreparations:
    def __init__(self, store):
        self.store = store
        self.root = Path(store.root).absolute()
        self.instances = self.root / "instances"
        self.lock_path = self.root / ".guest-preparation.lock"

    def _schema(self):
        with self.store.connection() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS snapshot_guest_preparations(
                id TEXT PRIMARY KEY,search_job TEXT NOT NULL UNIQUE,snapshot_id TEXT NOT NULL,
                mode TEXT NOT NULL,profile_id TEXT NOT NULL,name TEXT NOT NULL,allow_catalog INTEGER NOT NULL,
                payload TEXT NOT NULL,phase TEXT NOT NULL,lock_identity TEXT NOT NULL,
                binding TEXT,cancel_requested INTEGER NOT NULL DEFAULT 0,retained INTEGER NOT NULL DEFAULT 0,
                created REAL NOT NULL)""")

    @staticmethod
    def _has_schema(db):
        return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='snapshot_guest_preparations'").fetchone() is not None

    def _paths(self):
        run_manifest._ordinary(self.root, directory=True)
        run_manifest._ordinary(self.instances, directory=True)
        if Path(self.store.instances).absolute() != self.instances:
            raise ValueError(CONFLICT)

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
                    raise ValueError(BUSY)
                lifecycle.wait(.05)
            self._lock_identity(mutex)
            yield mutex
        finally:
            mutex.close()

    def _lock_identity(self, mutex):
        current = run_manifest._ordinary(self.lock_path, private=True)
        opened = os.fstat(mutex.handle.fileno())
        if not os.path.samestat(current, opened):
            raise ValueError(CONFLICT)
        return _json(run_copy_recovery._identity(current))

    @staticmethod
    def _summary(row):
        for field in ("id", "profile_id"):
            _identifier(row[field])
        if (not isinstance(row["search_job"], str) or not _SEARCH.fullmatch(row["search_job"])
                or not isinstance(row["snapshot_id"], str) or not _HASH.fullmatch(row["snapshot_id"])
                or row["mode"] not in {"existing", "copy"} or row["phase"] not in _PHASES
                or not isinstance(row["name"], str) or not 1 <= len(row["name"]) <= 48
                or row["name"] != row["name"].strip()
                or any(ord(c) < 32 or ord(c) == 127 for c in row["name"])
                or row["allow_catalog"] not in (0, 1) or row["cancel_requested"] not in (0, 1)
                or row["retained"] not in (0, 1) or row["mode"] == "existing" and row["allow_catalog"]):
            raise ValueError(CONFLICT)
        run_copy_recovery._decode_identity(row["lock_identity"])

    def _row(self, operation_id):
        _identifier(operation_id)
        with self.store.connection() as db:
            if not self._has_schema(db):
                raise ValueError(CONFLICT)
            row = db.execute("""SELECT substr(id,1,33) AS id,substr(search_job,1,11) AS search_job,
                substr(snapshot_id,1,65) AS snapshot_id,substr(mode,1,17) AS mode,
                substr(profile_id,1,33) AS profile_id,substr(name,1,49) AS name,allow_catalog,
                substr(phase,1,17) AS phase,substr(lock_identity,1,257) AS lock_identity,
                CASE WHEN length(CAST(payload AS BLOB))<=? THEN payload ELSE NULL END AS payload,
                CASE WHEN length(CAST(binding AS BLOB))<=? THEN binding ELSE NULL END AS binding,
                cancel_requested,retained FROM snapshot_guest_preparations WHERE id=?""",
                (run_manifest.MAX_MANIFEST + 4096, MAX_BINDING, operation_id)).fetchone()
        if row is None:
            raise ValueError(CONFLICT)
        row = dict(row)
        try:
            self._summary(row)
            value = json.loads(row["payload"], object_pairs_hook=run_candidates._pairs)
            fields = {"format", "searchJob", "snapshotId", "manifest", "mode", "profileId", "name", "allowCatalog"}
            if (not isinstance(value, dict) or set(value) != fields or value["format"] != FORMAT
                    or type(value["allowCatalog"]) is not bool):
                raise ValueError(CONFLICT)
            for key, field in (("searchJob", "search_job"), ("snapshotId", "snapshot_id"), ("mode", "mode"),
                               ("profileId", "profile_id"), ("name", "name"), ("allowCatalog", "allow_catalog")):
                if value[key] != row[field]:
                    raise ValueError(CONFLICT)
            manifest = run_manifest.validate_manifest(value["manifest"])
            if (run_manifest.manifest_id(manifest) != row["snapshot_id"]
                    or manifest["runtime"] != run_preparation.RUNTIME
                    or not run_materialize.capability(manifest)["supported"]):
                raise ValueError(CONFLICT)
            if row["binding"] is not None:
                bound = json.loads(row["binding"], object_pairs_hook=run_candidates._pairs)
                if not isinstance(bound, dict) or set(bound) != {"profile", "identities", "selection"}:
                    raise ValueError(CONFLICT)
                if bound["profile"] != {"id": row["profile_id"], "name": row["name"],
                                        "version": run_preparation.RUNTIME["minecraft"], "loader": run_preparation.RUNTIME["loader"]}:
                    raise ValueError(CONFLICT)
                if not isinstance(bound["identities"], list) or len(bound["identities"]) != 3:
                    raise ValueError(CONFLICT)
                for identity in bound["identities"]:
                    run_copy_recovery._decode_identity(_json(identity))
                if not isinstance(bound["selection"], str) or not _HASH.fullmatch(bound["selection"]):
                    raise ValueError(CONFLICT)
            elif row["mode"] == "existing" or row["phase"] in {"preparing", "verifying", "ready"}:
                raise ValueError(CONFLICT)
            row["manifest"] = manifest
            return row
        except lifecycle.OperationCancelled:
            raise
        except (ValueError, TypeError, KeyError, RecursionError):
            raise ValueError(CONFLICT) from None

    def _binding(self, profile_id, *, db=None):
        if db is None:
            with self.store.connection() as connection:
                return self._binding(profile_id, db=connection)
        self._paths()
        current = db.execute("SELECT id,name,version,loader FROM profiles WHERE id=?", (profile_id,)).fetchone()
        if current is None:
            raise ValueError(CONFLICT)
        profile = run_candidates._profile(dict(current))
        if profile["id"] != profile_id:
            raise ValueError(CONFLICT)
        identities = [run_copy_recovery._identity(run_manifest._ordinary(path, directory=True))
                      for path in (self.root, self.instances, self.instances / profile_id)]
        raw_selection = run_shared_inputs._raw(db, profile_id)
        selection = (raw_selection, run_shared_inputs._decode(raw_selection))
        return _json({"profile": profile, "identities": identities,
                      "selection": hashlib.sha256(_json(selection).encode()).hexdigest()})

    def _bound(self, row, mutex):
        if row["lock_identity"] != self._lock_identity(mutex):
            raise ValueError(CONFLICT)
        if row["binding"] is not None and self._binding(row["profile_id"]) != row["binding"]:
            raise ValueError(CONFLICT)

    def _replay(self, search_job, snapshot_id, manifest, mode, profile_id, name, allow_catalog):
        # An uncertain ACK may be retried while the first worker holds its
        # filesystem mutex for downloads. Replaying an immutable accepted
        # intent performs metadata reads only; it never schedules more work.
        with self.store.connection() as db:
            if not self._has_schema(db):
                return None
            found = db.execute("SELECT substr(id,1,33) AS id FROM snapshot_guest_preparations WHERE search_job=?", (search_job,)).fetchone()
        if found is None:
            return None
        row = self._row(found["id"])
        if (row["snapshot_id"] != snapshot_id or row["manifest"] != manifest or row["mode"] != mode
                or bool(row["allow_catalog"]) is not allow_catalog
                or mode == "copy" and row["name"] != name
                or mode == "existing" and row["profile_id"] != profile_id):
            raise ValueError(CONFLICT)
        return {"operationId": row["id"], "replayed": True}

    @_safe_errors
    def reserve(self, search_job, snapshot_id, manifest, *, mode, profile_id=None, name=None, allow_catalog=False):
        """Commit the exact accepted intent before the caller sends an ACK."""
        lifecycle.check()
        try:
            if (not isinstance(search_job, str) or not _SEARCH.fullmatch(search_job)
                    or not isinstance(snapshot_id, str) or not _HASH.fullmatch(snapshot_id)
                    or mode not in {"existing", "copy"} or type(allow_catalog) is not bool):
                raise ValueError(INVALID)
            value = run_manifest.validate_manifest(manifest)
            if run_manifest.manifest_id(value) != snapshot_id:
                raise ValueError(INVALID)
            support = capability(value, mode=self.store.get("mode", "local"))
            if not support["available"]:
                raise ValueError(support["message"])
            if mode == "existing":
                _identifier(profile_id)
                if name is not None or allow_catalog:
                    raise ValueError(INVALID)
            else:
                if profile_id is not None:
                    raise ValueError(INVALID)
                name = input_profile(name, value["runtime"]["minecraft"], value["runtime"]["loader"])[0]
                if any(ord(c) == 127 for c in name):
                    raise ValueError(INVALID)
            replay = self._replay(search_job, snapshot_id, value, mode, profile_id, name, allow_catalog)
            if replay is not None:
                return replay
            self._schema()
            with self._locked(create=True) as mutex:
                replay = self._replay(search_job, snapshot_id, value, mode, profile_id, name, allow_catalog)
                if replay is not None:
                    return replay
                operation_id = secrets.token_hex(16)
                profile_id = profile_id if mode == "existing" else secrets.token_hex(16)
                binding = self._binding(profile_id) if mode == "existing" else None
                if binding is not None:
                    profile = json.loads(binding)["profile"]
                    if (profile["version"] != value["runtime"]["minecraft"]
                            or profile["loader"] != value["runtime"]["loader"]):
                        raise ValueError(CONFLICT)
                    name = profile["name"]
                payload = _json({"format": FORMAT, "searchJob": search_job, "snapshotId": snapshot_id,
                    "manifest": value, "mode": mode, "profileId": profile_id, "name": name, "allowCatalog": allow_catalog})
                with lifecycle.guard(), self.store.connection() as db:
                    db.execute("BEGIN IMMEDIATE")
                    if db.execute("SELECT COUNT(*) FROM snapshot_guest_preparations").fetchone()[0] >= MAX_RECORDS:
                        raise ValueError("Слишком много сохранённых операций подготовки.")
                    if db.execute("SELECT COUNT(*) FROM snapshot_guest_preparations WHERE phase NOT IN ('ready','cancelled')").fetchone()[0] >= MAX_PENDING:
                        raise ValueError("Сначала заверши или отмени предыдущие подготовки сборок.")
                    db.execute("""INSERT INTO snapshot_guest_preparations
                        (id,search_job,snapshot_id,mode,profile_id,name,allow_catalog,payload,phase,lock_identity,binding,created)
                        VALUES(?,?,?,?,?,?,?,?,'reserved',?,?,?)""",
                        (operation_id, search_job, snapshot_id, mode, profile_id, name, int(allow_catalog), payload,
                         self._lock_identity(mutex), binding, time.time()))
                _checkpoint("reserved", operation_id)
                return {"operationId": operation_id, "replayed": False}
        except lifecycle.OperationCancelled:
            raise
        except (OSError, sqlite3.Error, KeyError, TypeError, RecursionError):
            raise ValueError(CONFLICT) from None

    def _cancel_requested(self, operation_id):
        with self.store.connection() as db:
            row = db.execute("SELECT cancel_requested,substr(phase,1,17) AS phase FROM snapshot_guest_preparations WHERE id=?", (operation_id,)).fetchone()
        if row is None or row["cancel_requested"] not in (0, 1) or row["phase"] not in _PHASES:
            raise ValueError(CONFLICT)
        return bool(row["cancel_requested"]) or row["phase"] == "cancelled"

    def _transition(self, row, phase, *, binding=None):
        with lifecycle.guard(), self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("""SELECT substr(phase,1,17) AS phase,cancel_requested,
                CASE WHEN length(CAST(payload AS BLOB))<=? THEN payload ELSE NULL END AS payload
                FROM snapshot_guest_preparations WHERE id=?""", (run_manifest.MAX_MANIFEST + 4096, row["id"])).fetchone()
            if current is None or current["payload"] != row["payload"] or current["phase"] not in _PHASES:
                raise ValueError(CONFLICT)
            if current["cancel_requested"] or current["phase"] == "cancelled":
                raise lifecycle.OperationCancelled(CANCELLED)
            if current["phase"] == "ready" and phase != "ready":
                raise ValueError(CONFLICT)
            db.execute("UPDATE snapshot_guest_preparations SET phase=?,binding=COALESCE(?,binding) WHERE id=?",
                       (phase, binding, row["id"]))
        row["phase"] = phase
        if binding is not None:
            row["binding"] = binding
        _checkpoint(phase, row["id"])

    def _result(self, row):
        return {"operationId": row["id"], "profileId": row["profile_id"], "sourceSnapshotId": row["snapshot_id"],
                "runtime": dict(run_preparation.RUNTIME), "compositionMatch": "exact", "scope": "selected-inputs",
                "compatibility": "unconfirmed", "shareable": False, "complete": False}

    @_safe_errors
    def run(self, operation_id, *, status=lambda _message: None, busy=lambda _profile_id: False,
            require_idle=lambda _profile_id: None):
        _identifier(operation_id)
        row = self._row(operation_id)
        support = capability(row["manifest"], mode=self.store.get("mode", "local"))
        if not support["available"]:
            raise ValueError(support["message"])
        with self._locked() as mutex:
            row = self._row(operation_id)
            self._bound(row, mutex)
            if row["phase"] == "cancelled" or row["cancel_requested"]:
                raise lifecycle.OperationCancelled(CANCELLED)
            scope = _OperationScope(self, operation_id)
            try:
                with lifecycle.bind(scope):
                    if run_manifest.read_manifest(self.root, row["snapshot_id"]) != row["manifest"]:
                        raise ValueError(CONFLICT)
                    if row["mode"] == "copy" and row["phase"] != "ready":
                        # The reserved ID is not a profile until the child
                        # commits. App.require_profile_idle also reads that DB
                        # row, so use the lightweight busy probe beforehand.
                        with self.store.connection() as db:
                            published = db.execute("SELECT 1 FROM profiles WHERE id=?", (row["profile_id"],)).fetchone()
                        if published:
                            require_idle(row["profile_id"])
                        elif busy(row["profile_id"]):
                            raise ValueError(run_preparation.BUSY)
                        self._transition(row, "copying")
                        child = run_copy_recovery.SnapshotCopies(self.store, busy=busy)
                        child.ensure_workflow(operation_id, row["snapshot_id"], copy_id=row["profile_id"],
                                              name=row["name"], allow_catalog=bool(row["allow_catalog"]), status=status)
                        _checkpoint("copy-committed", operation_id)
                        binding = self._binding(row["profile_id"])
                        owner = child._workflow(row["profile_id"])
                        if (owner["operation_id"] != operation_id or owner["phase"] != "committed"
                                or json.loads(binding)["identities"][-1] != json.loads(owner["directory_identity"])):
                            raise ValueError(CONFLICT)
                        if row["binding"] is not None and row["binding"] != binding:
                            raise ValueError(CONFLICT)
                        self._transition(row, "preparing", binding=binding)
                        require_idle(row["profile_id"])
                        def publication_check(db):
                            current = db.execute("""SELECT cancel_requested,substr(phase,1,17) AS phase,
                                CASE WHEN length(CAST(payload AS BLOB))<=? THEN payload ELSE NULL END AS payload
                                FROM snapshot_guest_preparations WHERE id=?""", (run_manifest.MAX_MANIFEST + 4096, operation_id)).fetchone()
                            if current is None or current["payload"] != row["payload"] or current["phase"] != "preparing":
                                raise ValueError(CONFLICT)
                            if current["cancel_requested"]:
                                raise lifecycle.OperationCancelled(CANCELLED)
                            if self._binding(row["profile_id"], db=db) != row["binding"]:
                                raise ValueError(CONFLICT)
                        run_preparation.SnapshotPreparation(self.store).prepare(row["profile_id"], row["snapshot_id"],
                            status=status, busy=busy, operation_id=operation_id, publication_check=publication_check)
                        _checkpoint("prepared", operation_id)
                    if row["phase"] != "ready":
                        self._transition(row, "verifying")
                    status("Повторно проверяем состав подготовленной сборки…")
                    self._bound(row, mutex)
                    checked = run_candidates.recheck(self.store, row["manifest"], row["profile_id"], busy=busy, status=status)
                    if checked["sourceSnapshotId"] != row["snapshot_id"] or checked["profileId"] != row["profile_id"]:
                        raise ValueError(CONFLICT)
                    self._bound(row, mutex)
                    lifecycle.check()
                    _checkpoint("verified", operation_id)
                    self._transition(row, "ready")
                    return self._result(row)
            except BaseException as error:
                with lifecycle.bind(None):
                    if self._cancel_requested(operation_id):
                        try:
                            with lifecycle.bind(_CleanupScope()):
                                self._cancel_locked(self._row(operation_id), mutex)
                        except (OSError, ValueError, sqlite3.Error):
                            pass
                if isinstance(error, (OSError, sqlite3.Error, KeyError, TypeError, RecursionError, RuntimeError)):
                    raise ValueError(UNAVAILABLE) from None
                raise
            finally:
                scope.close()

    @_safe_errors
    def request_cancel(self, operation_id):
        row = self._row(operation_id)
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("""SELECT substr(phase,1,17) AS phase,
                CASE WHEN length(CAST(payload AS BLOB))<=? THEN payload ELSE NULL END AS payload
                FROM snapshot_guest_preparations WHERE id=?""", (run_manifest.MAX_MANIFEST + 4096, operation_id)).fetchone()
            if current is None or current["payload"] != row["payload"] or current["phase"] not in _PHASES:
                raise ValueError(CONFLICT)
            terminal = current["phase"] in _TERMINAL
            if not terminal:
                db.execute("UPDATE snapshot_guest_preparations SET cancel_requested=1 WHERE id=?", (operation_id,))
                if row["mode"] == "copy" and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='snapshot_copy_workflows'").fetchone():
                    owner = db.execute("SELECT operation_id FROM snapshot_copy_workflows WHERE copy_id=?", (row["profile_id"],)).fetchone()
                    if owner is not None and owner["operation_id"] == operation_id:
                        db.execute("UPDATE snapshot_copy_operations SET cancel_requested=1 WHERE id=? AND phase!='committed'", (row["profile_id"],))
        _checkpoint("cancel-requested", operation_id)
        return {"operationId": operation_id, "accepted": not terminal, "cancelRequested": not terminal,
                "terminal": terminal, "stage": current["phase"]}

    def _cancel_locked(self, row, mutex):
        if row["lock_identity"] != self._lock_identity(mutex):
            raise ValueError(CONFLICT)
        if row["phase"] == "ready":
            return {**self._result(row), "cancelled": False, "retained": False}
        if row["phase"] == "cancelled":
            return {"operationId": row["id"], "profileId": row["profile_id"], "cancelled": True,
                    "retained": bool(row["retained"]), "sourceSnapshotId": row["snapshot_id"]}
        if not row["cancel_requested"]:
            raise ValueError(CONFLICT)
        retained = False
        if row["mode"] == "copy":
            child = run_copy_recovery.SnapshotCopies(self.store)
            owner = child._workflow(row["profile_id"], missing=True)
            if owner is not None:
                if (owner["operation_id"] != row["id"] or owner["snapshot_id"] != row["snapshot_id"]
                        or owner["name"] != row["name"] or bool(owner["allow_catalog"]) != bool(row["allow_catalog"])):
                    raise ValueError(CONFLICT)
                if owner["phase"] == "reserved":
                    result = child.discard(row["profile_id"])
                    retained = bool(result["retained"])
                elif owner["phase"] == "cancelled":
                    retained = bool(owner["retained"])
            result = run_preparation.SnapshotPreparation(self.store).discard_attempt(row["id"])
            retained = retained or result["retained"]
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            changed = db.execute("UPDATE snapshot_guest_preparations SET phase='cancelled',retained=? WHERE id=? AND cancel_requested=1 AND phase!='ready'",
                                 (int(retained), row["id"]))
            if changed.rowcount != 1:
                raise ValueError(CONFLICT)
        _checkpoint("cancelled", row["id"])
        return {"operationId": row["id"], "profileId": row["profile_id"], "sourceSnapshotId": row["snapshot_id"],
                "cancelled": True, "retained": retained}

    @_safe_errors
    def cancel(self, operation_id):
        self.request_cancel(operation_id)
        with self._locked() as mutex:
            return self._cancel_locked(self._row(operation_id), mutex)

    def owns_copy(self, copy_id):
        _identifier(copy_id)
        with self.store.connection() as db:
            if not self._has_schema(db):
                return False
            return db.execute("SELECT 1 FROM snapshot_guest_preparations WHERE mode='copy' AND profile_id=? LIMIT 1", (copy_id,)).fetchone() is not None

    def _public(self, row, *, busy=False, blocked=False):
        terminal = row["phase"] in _TERMINAL
        status = ("cancelled" if row["phase"] == "cancelled" else "cancelling" if row["cancel_requested"] else
                  "blocked" if blocked else "ready" if row["phase"] == "ready" else "busy" if busy else "pending")
        return {"operationId": row["id"], "profileId": row["profile_id"], "name": row["name"],
                "sourceSnapshotId": row["snapshot_id"], "runtime": dict(run_preparation.RUNTIME),
                "mode": row["mode"], "allowCatalog": bool(row["allow_catalog"]), "stage": row["phase"], "status": status,
                "canResume": not (terminal or busy or blocked or row["cancel_requested"]), "canCancel": not terminal,
                "canLaunch": row["phase"] == "ready" and not (blocked or busy or row["cancel_requested"]),
                "message": CANCELLED if status == "cancelled" else CONFLICT if blocked else READY if status == "ready" else
                           "Отмена сохранена. Можно завершить уборку незавершённой подготовки." if status == "cancelling" else BUSY if busy else PENDING}

    def state(self):
        result = {"format": STATE_FORMAT, "busy": False, "items": []}
        try:
            with self.store.connection() as db:
                if not self._has_schema(db):
                    return result
                rows = [dict(row) for row in db.execute("""SELECT substr(id,1,33) AS id,
                    substr(search_job,1,11) AS search_job,substr(snapshot_id,1,65) AS snapshot_id,
                    substr(mode,1,17) AS mode,substr(profile_id,1,33) AS profile_id,substr(name,1,49) AS name,
                    allow_catalog,substr(phase,1,17) AS phase,substr(lock_identity,1,257) AS lock_identity,
                    cancel_requested,retained FROM snapshot_guest_preparations
                    ORDER BY CASE WHEN phase IN ('ready','cancelled') THEN 1 ELSE 0 END,created DESC,id LIMIT ?""", (MAX_ITEMS,))]
            if not rows:
                return result
            lock_identity = None
            try:
                with self._locked(wait=False) as mutex:
                    lock_identity = self._lock_identity(mutex)
            except ValueError as error:
                result["busy"] = str(error) == BUSY
            except OSError:
                pass
            for row in rows:
                try:
                    self._summary(row)
                except (ValueError, TypeError):
                    continue
                blocked = not result["busy"] and row["lock_identity"] != lock_identity
                result["items"].append(self._public(row, busy=result["busy"], blocked=blocked))
        except (OSError, ValueError, sqlite3.Error, TypeError):
            pass
        return result

    @_safe_errors
    def for_launch(self, operation_id, profile_id):
        _identifier(profile_id)
        with self._locked() as mutex:
            row = self._row(operation_id)
            if row["phase"] != "ready" or row["cancel_requested"] or row["profile_id"] != profile_id:
                raise ValueError(CONFLICT)
            support = capability(row["manifest"], mode=self.store.get("mode", "local"))
            if not support["available"]:
                raise ValueError(support["message"])
            self._bound(row, mutex)
            return {"manifest": row["manifest"], "operation": self._public(row)}
