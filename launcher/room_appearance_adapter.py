"""M5 declarative IPC, bound to the exact owned M4 JVM and immutable lease."""
from __future__ import annotations

import copy
import hashlib
import os
from pathlib import Path
import secrets
import threading
import time

from . import execution_world_route as paths, lifecycle, room_wire, run_manifest
from .room_appearance_cache import AppearanceCache
from .room_appearance_protocol import (COMMAND_FORMAT, STATUS_FORMAT, MAX_MEMBERS, MAX_METADATA, MAX_PNG, SOURCES,
                                        game_profile, identity, keys, model, number, require)
from .room_join_adapter import AdapterUnavailable, FRESH_SECONDS, _read, _ReportChanged

IDENTITY = frozenset({"runId", "profileId", "slot", "snapshotId", "nonce", "sessionId"})
STATUS_REASONS = frozenset({"ready", "waiting-game", "adapter-unavailable", "unsupported-selection", "launcher-unavailable"})


def validate_identity(value):
    for key in ("runId", "profileId", "snapshotId", "nonce", "sessionId"):
        identity(value[key], digest=key in {"snapshotId", "nonce"})
    number(value["slot"], 0, 127)


def _texture(value):
    identity(value["sha256"], digest=True, optional=True)
    model(value["model"])
    number(value["size"], 0, MAX_PNG)
    require(value["size"] == 0 if value["sha256"] is None else value["size"] > 0)
    require(value["sha256"] is not None or value["model"] == "classic")


def validate_status(value):
    keys(value, IDENTITY | {"format", "pid", "sequence", "commandSequence", "ready", "reason", "appliedRevision",
                            "appliedRosterRevision", "localPlayer", "localEvent"})
    require(value["format"] == STATUS_FORMAT)
    validate_identity(value)
    number(value["pid"], 1, 2**31-1)
    number(value["sequence"], 1)
    for name in ("commandSequence", "appliedRevision", "appliedRosterRevision"):
        number(value[name])
    require(type(value["ready"]) is bool and value["reason"] in STATUS_REASONS
            and value["ready"] == (value["reason"] == "ready"))
    game_profile(value["localPlayer"], optional=True)
    event = value["localEvent"]
    if event is not None:
        keys(event, {"eventId", "sequence", "baseRevision", "origin", "sha256", "size", "model"})
        identity(event["eventId"])
        number(event["sequence"], 1)
        number(event["baseRevision"], 1)
        require(event["origin"] == "game")
        _texture(event)
    return copy.deepcopy(value)


def validate_command(value):
    keys(value, IDENTITY | {"format", "sequence", "local", "roster"})
    require(value["format"] == COMMAND_FORMAT)
    validate_identity(value)
    number(value["sequence"], 1)
    local = value["local"]
    if local is not None:
        keys(local, {"revision", "eventId", "origin", "sha256", "size", "model"})
        number(local["revision"], 1)
        identity(local["eventId"])
        require(local["origin"] in SOURCES)
        _texture(local)
    roster = value["roster"]
    if roster is not None:
        keys(roster, {"revision", "scope", "players"})
        number(roster["revision"], 1)
        require(type(roster["players"]) is list and len(roster["players"]) <= MAX_MEMBERS)
        if roster["scope"] is None:
            require(not roster["players"])
        else:
            keys(roster["scope"], {"hostRunId", "hostSession", "worldSessionId"})
            for item in roster["scope"].values():
                identity(item)
        seen = set()
        for player in roster["players"]:
            keys(player, {"uuid", "sha256", "size", "model", "revision"})
            game_profile({"uuid": player["uuid"], "name": "Player"})
            require(player["uuid"] not in seen)
            seen.add(player["uuid"])
            number(player["revision"], 1)
            _texture(player)
    return copy.deepcopy(value)


class AppearanceBridge:
    def __init__(self, plan, join_bridge):
        plan.verify()
        self.plan, self.join = plan, join_bridge
        self.info = copy.deepcopy(plan.info)
        self.identity = {key: self.info[key] for key in IDENTITY}
        validate_identity(self.identity)
        for key in IDENTITY - {"sessionId", "nonce"}:
            require(self.identity[key] == join_bridge.info[key])
        self.directory = Path(plan.directory).absolute()
        self.descriptor = Path(plan.descriptor).absolute()
        require(self.directory.resolve() == self.directory and self.descriptor == self.directory / "descriptor.json")
        self._parents = paths._parents(self.descriptor)
        require(hashlib.sha256(_read(self.descriptor, MAX_METADATA)).hexdigest() == plan.descriptor_sha256)
        self.cache = AppearanceCache(self.directory)
        self._lock = threading.RLock()
        self._submitted = self._local_revision = self._roster_revision = 0
        self._sequence, self._advanced, self._snapshot = None, 0.0, None
        self._progress = False
        self._closed = False
        self._failed = None

    def _check(self):
        require(not self._closed)
        if self._failed is not None:
            raise AdapterUnavailable(self._failed)
        paths._check_parents(self._parents)
        require(hashlib.sha256(_read(self.descriptor, MAX_METADATA)).hexdigest() == self.plan.descriptor_sha256)

    def read(self):
        try:
            return self._read_status()
        except AdapterUnavailable as error:
            if error.reason in {"identity-mismatch", "session-changed", "adapter-unavailable", "join-failed", "process-ended"}:
                self._failed = error.reason
            raise
        except (OSError, ValueError, KeyError, TypeError):
            self._failed = "adapter-unavailable"
            raise AdapterUnavailable("adapter-unavailable") from None

    def _read_status(self):
        with self._lock:
            self._check()
            joined = self.join.read()
            try:
                report = validate_status(room_wire.loads(_read(self.directory / "status.json", MAX_METADATA, mutable=True),
                                                        maximum=MAX_METADATA))
                self._check()
                require(all(report[key] == value for key, value in self.identity.items())
                        and report["pid"] == self.join.process.pid and report["commandSequence"] <= self._submitted
                        and report["appliedRevision"] <= self._local_revision
                        and report["appliedRosterRevision"] <= self._roster_revision)
                if report["localPlayer"] is not None and joined.get("localPlayer") is not None:
                    require(report["localPlayer"] == joined["localPlayer"])
                now = time.monotonic()
                if self._sequence is None:
                    self._sequence, self._advanced = report["sequence"], now
                elif report["sequence"] < self._sequence:
                    raise AdapterUnavailable("session-changed")
                elif report["sequence"] == self._sequence:
                    require(report == self._snapshot)
                else:
                    self._sequence, self._advanced, self._progress = report["sequence"], now, True
                self._snapshot = copy.deepcopy(report)
                if not self._progress or now - self._advanced > FRESH_SECONDS:
                    raise AdapterUnavailable("waiting")
                return report
            except FileNotFoundError:
                raise AdapterUnavailable("waiting") from None
            except _ReportChanged:
                self._check()
                if self._snapshot is not None and self._progress and time.monotonic() - self._advanced <= FRESH_SECONDS:
                    return copy.deepcopy(self._snapshot)
                raise AdapterUnavailable("waiting") from None

    def command(self, local=None, roster=None, *, before_spawn=False):
        """A complete desired state supersedes older unacknowledged commands."""
        with self._lock:
            self._check()
            if not before_spawn:
                self.join.read()
            value = validate_command({"format": COMMAND_FORMAT, **self.identity, "sequence": self._submitted + 1,
                                      "local": local, "roster": roster})
            if local is not None:
                require(local["revision"] >= self._local_revision)
            if roster is not None:
                require(roster["revision"] >= self._roster_revision)
            target = self.directory / "commands.json"
            run_manifest._ordinary(target, private=True, missing=True)
            temporary = self.directory / ("command-" + secrets.token_hex(16) + ".tmp")
            owned = None
            try:
                descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(descriptor, "wb") as stream:
                    owned = os.fstat(stream.fileno())
                    stream.write(room_wire.json_bytes(value))
                    stream.flush()
                    os.fsync(stream.fileno())
                deadline = time.monotonic() + .5
                while True:
                    lifecycle.check()
                    self._check()
                    run_manifest._ordinary(target, private=True, missing=True)
                    try:
                        os.replace(temporary, target)
                        break
                    except PermissionError:
                        if time.monotonic() >= deadline:
                            raise
                        time.sleep(.01)
                self._submitted = value["sequence"]
                if local is not None:
                    self._local_revision = local["revision"]
                if roster is not None:
                    self._roster_revision = roster["revision"]
                return value["sequence"]
            finally:
                try:
                    self._check()
                    current = run_manifest._ordinary(temporary, private=True, missing=True)
                    if owned is not None and current is not None and os.path.samestat(owned, current):
                        temporary.unlink()
                except (OSError, ValueError):
                    pass

    def close(self):
        with self._lock:
            if self._closed:
                return
            try:
                self.cache.close()
            finally:
                self._closed = True
