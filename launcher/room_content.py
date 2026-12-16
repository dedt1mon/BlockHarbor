"""Durable, permission-bound room recipes and their verified local objects.

This module has no network provider and no hash-addressed public read API.
Only an authenticated, explicitly accepted offer can create a receive intent.
The caller supplies the bounded object request for that exact offer. Imported
recipes are independent of local run records and confer no launch authority.
"""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time

from . import lifecycle, room_wire, run_catalog_sources, run_input_sources, run_manifest, run_materialize
from .sessions import FileMutex


MAX_TARGETS = 64
MAX_CHUNK = 128 * 1024
MAX_PAYLOAD = room_wire.MAX_OFFER
PHASES = frozenset({"accepted", "receiving", "ready", "interrupted", "cancelled", "blocked"})
INVALID = "Описание получаемой сборки не подтверждено."
CHANGED = "Сохранённые данные получения изменились. Они оставлены без удаления."
UNAVAILABLE = "Получение прервано. Проверенные файлы сохранены; его можно продолжить."
CANCELLED = "Получение отменено. Проверенные файлы и личные сборки сохранены."
_ID = re.compile(r"[0-9a-f]{32}\Z")
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_PEER = re.compile(r"[A-Za-z0-9._:-]{1,128}\Z")
_EMPTY = hashlib.sha256(b"").hexdigest()


class ContentChanged(ValueError):
    def __init__(self):
        super().__init__(CHANGED)


def _checkpoint(_name, _target_id):
    """Tests interrupt real durable boundaries, never substitute validation."""


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _identifier(value):
    if type(value) is not str or not _ID.fullmatch(value):
        raise ValueError(INVALID)
    return value


def _identity(info):
    return [info.st_dev, info.st_ino, getattr(info, "st_birthtime_ns", None)]


def _same(info, value):
    return type(value) is list and value == _identity(info)


def executable(entry):
    # Scripts/config packages can influence code as well as a .jar mod. The
    # single explicit executable consent covers every selected external input.
    return entry["kind"] in {"mod", "script"} or entry["path"].lower().endswith((".jar", ".zip"))


def _payload(value):
    keys = {"peerId", "authenticatedPeerId", "roomId", "remoteRoomId", "offerId", "remoteOfferId", "revision", "label",
            "snapshotId", "manifest", "peerContentIds", "allowExecutable", "allowCatalog"}
    if type(value) is not dict or set(value) != keys:
        raise ValueError(INVALID)
    for key in ("peerId", "roomId", "remoteRoomId", "offerId", "remoteOfferId"):
        _identifier(value[key])
    if (type(value["authenticatedPeerId"]) is not str or not _PEER.fullmatch(value["authenticatedPeerId"])
            or type(value["revision"]) is not int or not 1 <= value["revision"] < 2**53
            or type(value["label"]) is not str or not 1 <= len(value["label"]) <= 80
            or value["label"] != value["label"].strip()
            or any(ord(char) < 32 or ord(char) == 127 for char in value["label"])
            or type(value["allowExecutable"]) is not bool or type(value["allowCatalog"]) is not bool):
        raise ValueError(INVALID)
    manifest = run_manifest.validate_manifest(value["manifest"])
    if (not run_materialize.capability(manifest)["supported"]
            or value["snapshotId"] != run_manifest.manifest_id(manifest)):
        raise ValueError(INVALID)
    allowed = value["peerContentIds"]
    known = {entry["sha256"] for entry in manifest["files"]}
    if (type(allowed) is not list or any(type(item) is not str or not _HASH.fullmatch(item) for item in allowed)
            or allowed != sorted(set(allowed)) or not set(allowed) <= known
            or any(executable(entry) for entry in manifest["files"]) and not value["allowExecutable"]):
        raise ValueError(INVALID)
    result = dict(value, manifest=manifest, peerContentIds=list(allowed))
    if len(_json(result).encode("utf-8")) > MAX_PAYLOAD:
        raise ValueError(INVALID)
    return result


class RoomContent:
    def __init__(self, store, *, busy=lambda _profile_id: False):
        self.store, self.busy = store, busy
        self.root = Path(store.root).absolute()
        self.directory = self.root / "room-receives"
        self.lock_path = self.root / ".room-receives.lock"

    def _schema(self):
        with self.store.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS room_receives(
                  id TEXT PRIMARY KEY, offer_key TEXT NOT NULL UNIQUE,
                  payload TEXT NOT NULL, phase TEXT NOT NULL,
                  root_identity TEXT NOT NULL, lock_identity TEXT NOT NULL,
                  namespace_identity TEXT, directory_identity TEXT,
                  received_files INTEGER NOT NULL DEFAULT 0,
                  received_bytes INTEGER NOT NULL DEFAULT 0,
                  created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS room_receive_objects(
                  target_id TEXT NOT NULL, object_id TEXT NOT NULL,
                  identity TEXT NOT NULL, source_kind TEXT NOT NULL,
                  received INTEGER NOT NULL, prefix_hash TEXT NOT NULL,
                  pending BLOB, complete INTEGER NOT NULL DEFAULT 0,
                  PRIMARY KEY(target_id,object_id));
                CREATE TABLE IF NOT EXISTS room_peer_identities(
                  authenticated_id TEXT PRIMARY KEY, public_id TEXT NOT NULL UNIQUE);
            """)

    @staticmethod
    def _exists(db):
        return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='room_receives'").fetchone() is not None

    @contextmanager
    def _locked(self, *, create=False):
        root = run_manifest._ordinary(self.root, directory=True)
        run_manifest._ordinary(self.lock_path, private=True, missing=create)
        mutex = FileMutex(self.lock_path, create=create)
        deadline = time.monotonic() + 30
        try:
            while not mutex.acquire():
                lifecycle.check()
                if time.monotonic() >= deadline:
                    raise ValueError(UNAVAILABLE)
                lifecycle.wait(.05)
            current = run_manifest._ordinary(self.lock_path, private=True)
            if (not os.path.samestat(current, os.fstat(mutex.handle.fileno()))
                    or not os.path.samestat(root, run_manifest._ordinary(self.root, directory=True))):
                raise ContentChanged()
            yield _identity(current)
        finally:
            mutex.close()

    def _row(self, target_id):
        _identifier(target_id)
        with self.store.connection() as db:
            if not self._exists(db):
                raise ValueError(INVALID)
            row = db.execute("""SELECT id,phase,root_identity,lock_identity,namespace_identity,directory_identity,
                received_files,received_bytes,CASE WHEN length(CAST(payload AS BLOB))<=? THEN payload END AS payload
                FROM room_receives WHERE id=?""", (MAX_PAYLOAD, target_id)).fetchone()
        if row is None:
            raise ValueError(INVALID)
        try:
            row = dict(row)
            row["payload"] = _payload(json.loads(row["payload"]))
            for key in ("root_identity", "lock_identity", "namespace_identity", "directory_identity"):
                row[key] = None if row[key] is None else json.loads(row[key])
            if (row["phase"] not in PHASES or type(row["received_files"]) is not int
                    or not 0 <= row["received_files"] <= len(row["payload"]["manifest"]["files"])
                    or type(row["received_bytes"]) is not int
                    or not 0 <= row["received_bytes"] <= sum(item["size"] for item in row["payload"]["manifest"]["files"])):
                raise ContentChanged()
            return row
        except (TypeError, KeyError, json.JSONDecodeError, RecursionError):
            raise ContentChanged() from None

    def records(self):
        """Metadata only. No provider, filesystem hash or process observation."""
        with self.store.connection() as db:
            if not self._exists(db):
                return []
            ids = [row[0] for row in db.execute("SELECT id FROM room_receives ORDER BY created,id LIMIT ?", (MAX_TARGETS + 1,))]
        if len(ids) > MAX_TARGETS:
            raise ContentChanged()
        return [self._row(identifier) for identifier in ids]

    def peer_id(self, authenticated_id):
        """Opaque durable UI identity; called only after provider authentication."""
        if type(authenticated_id) is not str or not _PEER.fullmatch(authenticated_id):
            raise ValueError(INVALID)
        run_manifest._ordinary(self.root, directory=True)
        self._schema()
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT public_id FROM room_peer_identities WHERE authenticated_id=?", (authenticated_id,)).fetchone()
            if row is not None:
                return _identifier(row[0])
            if db.execute("SELECT count(*) FROM room_peer_identities").fetchone()[0] >= 256:
                raise ValueError("Достигнут лимит сохранённых участников обмена.")
            identifier = secrets.token_hex(16)
            db.execute("INSERT INTO room_peer_identities VALUES(?,?)", (authenticated_id, identifier))
            return identifier

    def accept(self, value):
        value = _payload(value)
        raw = _json(value)
        key = _json([value[name] for name in ("authenticatedPeerId", "remoteRoomId", "remoteOfferId", "revision")])
        with self._locked(create=True) as lock_identity:
            self._schema()
            with lifecycle.guard(), self.store.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                old = db.execute("SELECT id,payload FROM room_receives WHERE offer_key=?", (key,)).fetchone()
                if old is not None:
                    # The local UI ID may be freshly reconstructed after restart;
                    # the authenticated remote offer and original consent cannot.
                    previous = _payload(json.loads(old["payload"]))
                    if {k: v for k, v in previous.items() if k not in {"offerId", "roomId"}} != {k: v for k, v in value.items() if k not in {"offerId", "roomId"}}:
                        raise ValueError(INVALID)
                    return old["id"]
                if db.execute("SELECT count(*) FROM room_receives").fetchone()[0] >= MAX_TARGETS:
                    raise ValueError("Достигнут лимит сохранённых получений.")
                retained_bytes = 0
                for stored in db.execute("SELECT CASE WHEN length(CAST(payload AS BLOB))<=? THEN payload END FROM room_receives", (MAX_PAYLOAD,)):
                    retained = _payload(json.loads(stored[0]))
                    retained_bytes += sum(entry["size"] for entry in retained["manifest"]["files"])
                if retained_bytes + sum(entry["size"] for entry in value["manifest"]["files"]) > run_manifest.MAX_STORED_BYTES:
                    raise ValueError("Достигнут лимит объёма сохранённых получений.")
                identifier = secrets.token_hex(16)
                db.execute("""INSERT INTO room_receives(id,offer_key,payload,phase,root_identity,lock_identity,created)
                    VALUES(?,?,?,'accepted',?,?,?)""", (identifier, key, raw,
                    _json(_identity(run_manifest._ordinary(self.root, directory=True))), _json(lock_identity), time.time()))
            _checkpoint("accepted", identifier)
            return identifier

    def cancel(self, target_id):
        self._row(target_id)
        # A separate window can cancel while the worker holds its OS mutex.
        with self.store.connection() as db:
            db.execute("UPDATE room_receives SET phase='cancelled' WHERE id=? AND phase!='ready'", (target_id,))

    def _check(self, target_id, lock_identity=None):
        lifecycle.check()
        row = self._row(target_id)
        if row["phase"] == "cancelled":
            raise lifecycle.OperationCancelled(CANCELLED)
        if row["phase"] == "blocked":
            raise ContentChanged()
        if (not _same(run_manifest._ordinary(self.root, directory=True), row["root_identity"])
                or not _same(run_manifest._ordinary(self.lock_path, private=True), row["lock_identity"])
                or lock_identity is not None and row["lock_identity"] != lock_identity):
            raise ContentChanged()
        if row["namespace_identity"] is not None:
            if not _same(run_manifest._ordinary(self.directory, directory=True), row["namespace_identity"]):
                raise ContentChanged()
        if row["directory_identity"] is not None:
            if not _same(run_manifest._ordinary(self.directory / target_id, directory=True), row["directory_identity"]):
                raise ContentChanged()
        return row

    def _stage(self, target_id):
        row = self._check(target_id)
        namespace = run_manifest._directory(self.root, self.directory.name, create=True)
        namespace_identity = _identity(run_manifest._ordinary(namespace, directory=True))
        if row["namespace_identity"] is not None and row["namespace_identity"] != namespace_identity:
            raise ContentChanged()
        path = namespace / target_id
        if row["directory_identity"] is None:
            # An existing unrecorded child is not ours, including a crash before
            # committing ownership. Never adopt or remove it by its name.
            with lifecycle.guard():
                path.mkdir()
                identity = _identity(run_manifest._ordinary(path, directory=True))
                with self.store.connection() as db:
                    db.execute("UPDATE room_receives SET namespace_identity=?,directory_identity=? WHERE id=?",
                               (_json(namespace_identity), _json(identity), target_id))
        self._check(target_id)
        return path

    def _object(self, target_id, entry, kind):
        path = self._stage(target_id) / (entry["sha256"] + ".part")
        with self.store.connection() as db:
            row = db.execute("""SELECT identity,source_kind,received,prefix_hash,
                CASE WHEN length(pending)<=? THEN pending END AS pending,complete
                ,CASE WHEN pending IS NOT NULL AND (typeof(pending)!='blob' OR length(pending) NOT BETWEEN 1 AND ?)
                 THEN 1 ELSE 0 END AS invalid_pending
                FROM room_receive_objects WHERE target_id=? AND object_id=?""",
                (MAX_CHUNK, MAX_CHUNK, target_id, entry["sha256"])).fetchone()
        if row is None:
            with path.open("xb") as output:
                output.flush()
                os.fsync(output.fileno())
                identity = _identity(os.fstat(output.fileno()))
                if not _same(run_manifest._ordinary(path, private=True), identity):
                    raise ContentChanged()
                with self.store.connection() as db:
                    db.execute("""INSERT INTO room_receive_objects(target_id,object_id,identity,source_kind,received,prefix_hash)
                        VALUES(?,?,?,?,0,?)""", (target_id, entry["sha256"], _json(identity), kind, _EMPTY))
            row = {"identity": _json(identity), "source_kind": kind, "received": 0,
                   "prefix_hash": _EMPTY, "pending": None, "complete": 0, "invalid_pending": 0}
        row = dict(row)
        try:
            row["identity"] = json.loads(row["identity"])
            if (row["source_kind"] != kind or kind not in {"peer", "local", "catalog"}
                    or type(row["received"]) is not int or not 0 <= row["received"] <= entry["size"]
                    or type(row["prefix_hash"]) is not str or not _HASH.fullmatch(row["prefix_hash"])
                    or row["pending"] is not None and (type(row["pending"]) is not bytes or not 1 <= len(row["pending"]) <= MAX_CHUNK)
                    or row["complete"] not in (0, 1) or row["invalid_pending"] != 0):
                raise ContentChanged()
        except (TypeError, KeyError, json.JSONDecodeError):
            raise ContentChanged() from None
        return path, row

    def _known_kind(self, target_id, digest):
        with self.store.connection() as db:
            row = db.execute("SELECT source_kind FROM room_receive_objects WHERE target_id=? AND object_id=?", (target_id, digest)).fetchone()
        return None if row is None else row[0]

    def _progress(self, target_id, completed):
        row = self._check(target_id)
        entries = row["payload"]["manifest"]["files"]
        count = sum(item["sha256"] in completed for item in entries)
        size = sum(item["size"] for item in entries if item["sha256"] in completed)
        with self.store.connection() as db:
            db.execute("UPDATE room_receives SET received_files=?,received_bytes=? WHERE id=? AND phase='receiving'",
                       (count, size, target_id))

    def receive(self, target_id, *, request, status=lambda _message: None, external_hashes=None):
        """Finish one accepted recipe; network authority stays in ``request``.

        CAS/local selection is the existing strict M2 selection. Explicit peer
        permission selects that branch before a catalog lookup. Once any source
        is selected, its error never causes a fallback to another source.
        """
        with self._locked() as lock_identity:
            row = self._check(target_id, lock_identity)
            if row["phase"] == "ready":
                self.resolve(target_id, row["payload"]["revision"])
                return target_id
            value = row["payload"]
            manifest = value["manifest"]
            sources = run_input_sources.InputSources(self.store, manifest, busy=self.busy,
                                                      status=status, allow_catalog=value["allowCatalog"])
            with self.store.connection() as db:
                db.execute("UPDATE room_receives SET phase='receiving' WHERE id=? AND phase IN ('accepted','interrupted','receiving')", (target_id,))
            completed, staged = set(), {}
            try:
                for entry in {item["sha256"]: item for item in manifest["files"]}.values():
                    self._check(target_id, lock_identity)
                    cached = sources._cas(entry)
                    if cached is not None:
                        sources._read_cache(entry, cached, None)
                        completed.add(entry["sha256"])
                        self._progress(target_id, completed)
                        continue
                    kind = self._known_kind(target_id, entry["sha256"])
                    donor = None
                    if kind in (None, "local") and sources._can_reuse(entry):
                        donor = sources._select(entry)
                    if kind is None:
                        if donor is not None:
                            kind = "local"
                        elif entry["sha256"] in value["peerContentIds"]:
                            kind = "peer"
                        elif value["allowCatalog"] and run_catalog_sources.supported(entry):
                            kind = "catalog"
                        else:
                            raise ValueError(run_input_sources.UNAVAILABLE)
                    if kind in {"peer", "catalog"} and external_hashes is not None and entry["sha256"] not in external_hashes:
                        raise ValueError(run_input_sources.CHANGED)
                    if kind == "local" and donor is None:
                        raise ValueError(run_input_sources.CHANGED)
                    if kind == "peer" and entry["sha256"] not in value["peerContentIds"]:
                        raise ContentChanged()
                    path, saved = self._object(target_id, entry, kind)
                    with _Sink(self, target_id, entry, path, saved) as sink:
                        if kind == "peer":
                            while sink.received < entry["size"]:
                                self._check(target_id, lock_identity)
                                length = min(MAX_CHUNK, entry["size"] - sink.received)
                                block = request(value, entry, sink.received, length)
                                if type(block) is not bytes or len(block) != length:
                                    raise ValueError(INVALID)
                                sink.append(block)
                        elif kind == "local":
                            sources._read_local(entry, donor, sink)
                            sink.finish_replay()
                        else:
                            if not value["allowCatalog"]:
                                raise ContentChanged()
                            if sources._catalog is None:
                                sources._catalog = run_catalog_sources.CatalogSources(reserve_read=sources.reserve_read, status=status)
                            selected = sources._catalog.select(entry)
                            sources._catalog.read(entry, selected, output=sink)
                            sink.finish_replay()
                        sink.finish()
                    staged[entry["sha256"]] = path
                    # Publish only this independently verified complete object.
                    # The whole recipe/ready target still waits for every row.
                    run_manifest.import_verified_object(self.root, manifest, entry,
                        read_object=lambda selected, output, source=path: run_manifest._read_file(
                            source, output=output, maximum=selected["size"], private=True),
                        check=lambda: self._check(target_id, lock_identity))
                    completed.add(entry["sha256"])
                    self._progress(target_id, completed)
                    _checkpoint("object-verified", target_id)
                self._check(target_id, lock_identity)

                def read_object(entry, output):
                    self._check(target_id, lock_identity)
                    path = staged.get(entry["sha256"])
                    if path is None:
                        raise ContentChanged()
                    return run_manifest._read_file(path, output=output, maximum=entry["size"], private=True)

                result = run_manifest.import_verified(self.root, manifest, read_object=read_object,
                                                       check=lambda: self._check(target_id, lock_identity))
                if result != value["snapshotId"]:
                    raise ContentChanged()
                _checkpoint("imported", target_id)
                self._check(target_id, lock_identity)
                with lifecycle.guard(), self.store.connection() as db:
                    db.execute("BEGIN IMMEDIATE")
                    # Durable cancel wins even if verified cache publication
                    # completed just before the cancellation was committed.
                    current = db.execute("SELECT phase FROM room_receives WHERE id=?", (target_id,)).fetchone()[0]
                    if current != "receiving":
                        raise lifecycle.OperationCancelled(CANCELLED)
                    db.execute("UPDATE room_receives SET phase='ready',received_files=?,received_bytes=? WHERE id=?",
                               (len(manifest["files"]), sum(item["size"] for item in manifest["files"]), target_id))
                _checkpoint("ready", target_id)
                return target_id
            except BaseException as error:
                phase = "blocked" if isinstance(error, ContentChanged) else "interrupted"
                with self.store.connection() as db:
                    db.execute("UPDATE room_receives SET phase=? WHERE id=? AND phase='receiving'", (phase, target_id))
                raise

    def resolve(self, target_id, revision):
        row = self._check(target_id)
        value = row["payload"]
        if type(revision) is not int or revision != value["revision"] or row["phase"] != "ready":
            raise ValueError(INVALID)
        if run_manifest.read_manifest(self.root, value["snapshotId"]) != value["manifest"]:
            raise ContentChanged()
        # M2 repeats object verification during search/copy/recheck. This
        # authority is an accepted immutable recipe, not a local live run.
        return run_manifest.validate_manifest(value["manifest"])

    def join_binding(self, target_id, revision):
        """Accepted content provenance, without pretending it is live authority."""
        manifest = self.resolve(target_id, revision)
        row = self._check(target_id)
        value = row["payload"]
        if row["phase"] != "ready" or value["revision"] != revision or value["manifest"] != manifest:
            raise ContentChanged()
        return dict(value, manifest=manifest)


class _Sink:
    """One owned partial object with a bounded durable pending append.

    A restart rehashes the committed prefix once. Pending bytes are stored
    before the write, so an interrupted append can only be completed when its
    actual tail equals that exact intent. Unknown/tampered bytes are untouched.
    Normal chunk progression is linear, with final whole-object verification.
    """
    def __init__(self, service, target_id, entry, path, saved):
        self.service, self.target_id, self.entry, self.path = service, target_id, entry, path
        self.saved, self.handle = saved, None
        self.received, self.position = saved["received"], 0
        self.digest = hashlib.sha256()

    def __enter__(self):
        try:
            self.service._check(self.target_id)
            info = run_manifest._ordinary(self.path, private=True)
            if not _same(info, self.saved["identity"]):
                raise ContentChanged()
            flags = os.O_RDWR | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
            self.handle = os.fdopen(os.open(self.path, flags), "r+b", buffering=0)
            opened = os.fstat(self.handle.fileno())
            if not os.path.samestat(info, opened) or opened.st_nlink != 1:
                raise ContentChanged()
            pending = self.saved["pending"] or b""
            if not self.received <= opened.st_size <= self.received + len(pending) <= self.entry["size"]:
                raise ContentChanged()
            remaining = self.received
            while remaining:
                lifecycle.check()
                block = self.handle.read(min(MAX_CHUNK, remaining))
                if not block:
                    raise ContentChanged()
                self.digest.update(block)
                remaining -= len(block)
            if self.digest.hexdigest() != self.saved["prefix_hash"]:
                raise ContentChanged()
            tail = self.handle.read(MAX_CHUNK + 1)
            if tail != pending[:len(tail)]:
                raise ContentChanged()
            self.stamp = run_manifest._stamp(opened)
            self.path_stamp = run_manifest._stamp(info)
            if run_manifest._stamp(opened, cross_api=True) != run_manifest._stamp(info, cross_api=True):
                raise ContentChanged()
            self._bound()
            if pending:
                self._append_pending(pending, len(tail))
            self.handle.seek(0)
            return self
        except BaseException:
            if self.handle is not None:
                self.handle.close()
            raise

    def __exit__(self, _kind, _value, _trace):
        if self.handle is not None:
            self.handle.close()

    def _bound(self):
        self.service._check(self.target_id)
        info = run_manifest._ordinary(self.path, private=True)
        opened = os.fstat(self.handle.fileno())
        if (not _same(info, self.saved["identity"]) or not os.path.samestat(info, opened)
                or opened.st_nlink != 1 or run_manifest._stamp(opened) != self.stamp
                or run_manifest._stamp(info) != self.path_stamp
                or run_manifest._stamp(opened, cross_api=True) != run_manifest._stamp(info, cross_api=True)):
            raise ContentChanged()

    def _append_pending(self, block, existing=0):
        self._bound()
        self.handle.seek(self.received + existing)
        remaining = memoryview(block)[existing:]
        while remaining:
            written = self.handle.write(remaining)
            if not written:
                raise OSError("Incomplete owned append")
            remaining = remaining[written:]
        self.handle.flush()
        os.fsync(self.handle.fileno())
        self.digest.update(block)
        self.received += len(block)
        self.stamp = run_manifest._stamp(os.fstat(self.handle.fileno()))
        self.path_stamp = run_manifest._stamp(run_manifest._ordinary(self.path, private=True))
        self._bound()
        _checkpoint("append-written", self.target_id)
        with self.service.store.connection() as db:
            db.execute("""UPDATE room_receive_objects SET received=?,prefix_hash=?,pending=NULL
                WHERE target_id=? AND object_id=?""", (self.received, self.digest.hexdigest(), self.target_id, self.entry["sha256"]))
        _checkpoint("append-committed", self.target_id)

    def append(self, block):
        if type(block) is not bytes or not 1 <= len(block) <= MAX_CHUNK or self.received + len(block) > self.entry["size"]:
            raise ValueError(INVALID)
        self._bound()
        with self.service.store.connection() as db:
            db.execute("UPDATE room_receive_objects SET pending=? WHERE target_id=? AND object_id=?",
                       (sqlite3.Binary(block), self.target_id, self.entry["sha256"]))
        _checkpoint("append-intent", self.target_id)
        self._append_pending(block)

    def write(self, block):
        if not isinstance(block, (bytes, bytearray, memoryview)):
            raise ValueError(INVALID)
        size = len(block)
        if self.position + size > self.entry["size"]:
            raise ValueError(INVALID)
        raw = bytes(block)
        while raw:
            piece, raw = raw[:MAX_CHUNK], raw[MAX_CHUNK:]
            self._bound()
            existing = min(len(piece), max(0, self.received - self.position))
            if existing:
                self.handle.seek(self.position)
                if self.handle.read(existing) != piece[:existing]:
                    raise ContentChanged()
            if existing < len(piece):
                self.append(piece[existing:])
            self.position += len(piece)
        return size

    def finish_replay(self):
        if self.position != self.entry["size"]:
            raise ValueError(INVALID)

    def finish(self):
        self._bound()
        if self.received != self.entry["size"] or self.digest.hexdigest() != self.entry["sha256"]:
            raise ContentChanged()
        # Independent whole-file verification checks SHA512 as well and the
        # Windows same-handle change token. No claimed peer hash is trusted.
        self.handle.close()
        self.handle = None
        run_manifest._verify(self.path, self.entry, private=True)
        self.service._check(self.target_id)
        with self.service.store.connection() as db:
            db.execute("UPDATE room_receive_objects SET complete=1 WHERE target_id=? AND object_id=?",
                       (self.target_id, self.entry["sha256"]))
