"""Private M4 IPC for JVMs this launcher prepared and attached itself.

This reader never adopts a directory, PID or Steam ID supplied by the UI/peer.
Fresh reports prove only the pinned adapter's observations, not live acceptance.
"""
from __future__ import annotations

import copy
import hashlib
import os
from pathlib import Path
import secrets
import stat
import threading
import time

from . import lifecycle, room_wire, run_manifest, sessions
from . import execution_world_route as paths
from .run_world_observation import _report_reader
from .room_join_protocol import POLICY, identity, keys, number, require, steam_id

LEGACY_STATUS_FORMAT = "BlockHarborWorldJoinStatus/1"
STATUS_FORMAT = "BlockHarborWorldJoinStatus/2"
COMMAND_FORMAT = "BlockHarborWorldJoinCommands/1"
MAX_REPORT = 64 * 1024
FRESH_SECONDS = 5.0
IPC_SECONDS = 4.0
STATUS_REASONS = frozenset({"ready", "open-lan-required", "steam-starting", "steam-unavailable",
                          "identity-mismatch", "adapter-unavailable", "join-failed"})


class AdapterUnavailable(ValueError):
    def __init__(self, reason):
        self.reason = reason
        super().__init__("Игровой адаптер пока не подтвердил выбранный запуск: " + reason)


class _ReportChanged(ValueError):
    """An ordinary report was atomically replaced during a bounded read."""


def admission_id(attempt, alias):
    identity(attempt)
    identity(alias)
    return hashlib.sha256(("BlockHarborM4Admission/1\0" + attempt + "\0" + alias).encode()).hexdigest()[:32]


def _replaced(path, observed, parents):
    # A second atomic publish can unlink even the replacement while lstat
    # is in flight. Retry only zero-link receipts, never a hard link or a
    # changed parent. No bytes are read until a fresh full read succeeds.
    discarded = {(observed.st_dev, observed.st_ino)}
    for _ in range(3):
        current = run_manifest._ordinary(path)
        paths._check_parents(parents)
        key = (current.st_dev, current.st_ino)
        if current.st_nlink == 0:
            discarded.add(key)
            continue
        require(current.st_nlink == 1 and key not in discarded)
        raise _ReportChanged()
    raise ValueError("Cannot verify atomic report replacement")


def _path_info(path, parents):
    # lstat can finish on the old, just-unlinked inode during publication.
    # No bytes from it are accepted: a different ordinary target is required.
    info = run_manifest._ordinary(path)
    if info.st_nlink == 0:
        _replaced(path, info, parents)
    require(info.st_nlink == 1)
    return info


def _read_once(path, maximum):
    parents = paths._parents(path)
    before = _path_info(path, parents)
    require(before.st_size <= maximum)
    with _report_reader(path) as stream:
        opened = os.fstat(stream.fileno())
        require(stat.S_ISREG(opened.st_mode) and opened.st_nlink in {0, 1}
                and not getattr(opened, "st_file_attributes", 0) & 0x400)
        if opened.st_nlink == 0:
            _replaced(path, opened, parents)
        if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
            paths._check_parents(parents)
            raise _ReportChanged()
        if run_manifest._stamp(opened, cross_api=True) != run_manifest._stamp(before, cross_api=True):
            # Atomic publication can reuse an inode between lstat and open.
            # Same-inode mutation still fails unless the current path proves
            # another complete replacement; the old read is always discarded.
            _replaced(path, opened, parents)
        raw = stream.read(before.st_size + 1)
        closed = os.fstat(stream.fileno())
        # Retain this snapshot through the final path check: closing it first
        # would let an atomic publisher reuse its inode before that check.
        after = _path_info(path, parents)
        paths._check_parents(parents)
        # Atomic replacement unlinks the still-open old inode on POSIX,
        # changing its ctime/link count. Discard that complete read before
        # treating an immutable handle-stamp change as an in-place mutation.
        if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino):
            raise _ReportChanged()
        require(len(raw) == before.st_size and run_manifest._stamp(opened) == run_manifest._stamp(closed))
        require(run_manifest._stamp(before) == run_manifest._stamp(after))
        return raw


def _read(path, maximum, *, mutable=False):
    for attempt in range(3 if mutable else 1):
        try:
            return _read_once(path, maximum)
        except _ReportChanged:
            if not mutable:
                raise ValueError("Immutable join descriptor changed") from None
            if attempt == 2:
                raise


def validate_status(value):
    current = type(value) is dict and value.get("format") == STATUS_FORMAT
    fields = {"format", "runId", "profileId", "slot", "snapshotId", "nonce", "pid", "sequence", "commandSequence",
              "steamId", "identityPolicy", "ready", "reason", "hostSession", "worldSessionId", "grants", "guest"}
    keys(value, fields | ({"localPlayer"} if current else set()))
    require(value["format"] in {STATUS_FORMAT, LEGACY_STATUS_FORMAT} and value["identityPolicy"] == POLICY)
    if current:
        from .room_appearance_protocol import game_profile
        game_profile(value["localPlayer"], optional=True)
    for key in ("runId", "profileId", "snapshotId", "nonce"):
        identity(value[key], digest=key in {"snapshotId", "nonce"})
    for key in ("hostSession", "worldSessionId"):
        identity(value[key], optional=True)
    number(value["slot"], 0, 127)
    number(value["pid"], 1, 2**31-1)
    number(value["sequence"], 1)
    number(value["commandSequence"])
    if value["steamId"] is not None:
        steam_id(value["steamId"])
    require(type(value["ready"]) is bool and value["reason"] in STATUS_REASONS)
    if value["ready"]:
        require(value["reason"] == "ready" and value["steamId"] is not None
                and value["hostSession"] is not None and value["worldSessionId"] is not None)
    require(type(value["grants"]) is list and len(value["grants"]) <= 64)
    seen = set()
    for row in value["grants"]:
        keys(row, {"id", "state", "worldSessionId", "peerSteamId", "admissionId"} | ({"gameProfile"} if current else set()))
        identity(row["id"])
        identity(row["worldSessionId"])
        identity(row["admissionId"], optional=True)
        steam_id(row["peerSteamId"])
        require(row["id"] not in seen and row["state"] in {"ready", "admitted", "joined", "revoked", "expired", "failed"})
        seen.add(row["id"])
        require(row["state"] not in {"admitted", "joined"} or row["admissionId"] is not None)
        if current:
            game_profile(row["gameProfile"], optional=row["state"] != "joined")
            require(row["state"] == "joined" or row["gameProfile"] is None)
    row = value["guest"]
    if row is not None:
        keys(row, {"id", "state", "worldSessionId", "hostSteamId", "admissionId"})
        identity(row["id"])
        identity(row["worldSessionId"])
        identity(row["admissionId"], optional=True)
        steam_id(row["hostSteamId"])
        require(row["state"] in {"waiting", "connecting", "transport-connected", "joined", "disconnected", "cancelled", "failed"})
        require(row["state"] not in {"transport-connected", "joined"} or row["admissionId"] is not None)
    return copy.deepcopy(value)


class RunBridge:
    def __init__(self, plan):
        plan.verify()
        self.plan = plan
        self.info = copy.deepcopy(plan.info)
        self.directory = Path(plan.directory)
        self.descriptor = Path(plan.descriptor)
        require(self.directory.is_absolute() and self.directory.resolve() == self.directory
                and self.descriptor == self.directory / "descriptor.json")
        require(hashlib.sha256(_read(self.descriptor, MAX_REPORT)).hexdigest() == plan.descriptor_sha256)
        self._parents = paths._parents(self.descriptor)
        self._lock = threading.RLock()
        self._command_lock = threading.Lock()
        self.process = None
        self.process_identity = None
        self._sequence = None
        self._last_value = None
        self._advanced = 0.0
        self._ready_progress = False
        self._submitted = 0
        self._snapshot = None
        self._closed = False
        self._closed_reason = None

    def attach(self, process, process_identity):
        require(type(process_identity) is dict and set(process_identity) == {"pid", "birth"}
                and type(process_identity["birth"]) is str and process_identity["birth"] != "unknown"
                and process_identity["pid"] == getattr(process, "pid", None)
                and sessions.process_identity(process.pid) == process_identity)
        with self._lock:
            require(self.process is None and not self._closed)
            self.process, self.process_identity = process, dict(process_identity)

    def read(self):
        with self._lock:
            if self._closed:
                raise AdapterUnavailable(self._closed_reason or "adapter-unavailable")
            if self.process is None:
                raise AdapterUnavailable("waiting")
            if self.process.poll() is not None or sessions.process_identity(self.process.pid) != self.process_identity:
                self._closed = True
                self._closed_reason = "process-ended"
                raise AdapterUnavailable("process-ended")
            try:
                paths._check_parents(self._parents)
                require(hashlib.sha256(_read(self.descriptor, MAX_REPORT)).hexdigest() == self.plan.descriptor_sha256)
                value = validate_status(room_wire.loads(_read(self.directory / "status.json", MAX_REPORT, mutable=True), maximum=MAX_REPORT))
                paths._check_parents(self._parents)
                for name in ("runId", "profileId", "slot", "snapshotId", "nonce"):
                    require(value[name] == self.info[name])
                require(value["pid"] == self.process.pid and value["commandSequence"] <= self._submitted)
                if value["steamId"] is not None and value["steamId"] != self.info["expectedSteamId"]:
                    raise AdapterUnavailable("identity-mismatch")
                now = time.monotonic()
                if self._sequence is None:
                    self._sequence, self._advanced = value["sequence"], now
                elif value["sequence"] < self._sequence:
                    raise AdapterUnavailable("session-changed")
                elif value["sequence"] == self._sequence:
                    require(value == self._last_value)
                elif value["sequence"] > self._sequence:
                    self._sequence, self._advanced, self._ready_progress = value["sequence"], now, True
                self._last_value = copy.deepcopy(value)
                if not self._ready_progress or now - self._advanced > FRESH_SECONDS:
                    raise AdapterUnavailable("waiting")
                if not value["ready"] and value["reason"] in {"adapter-unavailable", "join-failed"}:
                    raise AdapterUnavailable(value["reason"])
                self._snapshot = copy.deepcopy(value)
                return value
            except FileNotFoundError:
                raise AdapterUnavailable("waiting") from None
            except _ReportChanged:
                paths._check_parents(self._parents)
                if self._snapshot is not None and time.monotonic() - self._advanced <= FRESH_SECONDS:
                    return copy.deepcopy(self._snapshot)
                raise AdapterUnavailable("waiting") from None
            except AdapterUnavailable as error:
                if error.reason in {"identity-mismatch", "session-changed", "adapter-unavailable", "join-failed"}:
                    self._closed = True
                    self._closed_reason = error.reason
                raise
            except (OSError, ValueError, TypeError, KeyError):
                self._closed = True
                self._closed_reason = "adapter-unavailable"
                raise AdapterUnavailable("adapter-unavailable") from None

    def command(self, command, *, timeout=IPC_SECONDS):
        """One atomic batch at a time; never overwrite an unacknowledged one."""
        with self._command_lock:
            deadline = time.monotonic() + timeout
            while True:
                lifecycle.check()
                status = self.read()
                if status["commandSequence"] == self._submitted:
                    break
                if time.monotonic() >= deadline:
                    raise AdapterUnavailable("waiting")
                time.sleep(.025)
            action = command.get("action")
            fields = {"action", "id"}
            if action in {"allow", "connect"}:
                fields |= {"peerSteamId" if action == "allow" else "hostSteamId", "alias", "worldSessionId", "expiresAt"}
            keys(command, fields)
            require(action in {"allow", "connect", "revoke", "cancel"})
            identity(command["id"])
            if action in {"allow", "connect"}:
                identity(command["alias"])
                identity(command["worldSessionId"])
                steam_id(command["peerSteamId" if action == "allow" else "hostSteamId"])
                number(command["expiresAt"], int(time.time() * 1000) + 1, int(time.time() * 1000) + 120000)
            with self._lock:
                require(not self._closed)
                paths._check_parents(self._parents)
                next_sequence = self._submitted + 1
                payload = room_wire.json_bytes({"format": COMMAND_FORMAT, "nonce": self.info["nonce"],
                                               "sequence": next_sequence, "commands": [command]})
                target = self.directory / "commands.json"
                parents = paths._parents(target)
                run_manifest._ordinary(target, private=True, missing=True)
                temporary = self.directory / ("command-" + secrets.token_hex(16) + ".tmp")
                try:
                    with temporary.open("xb") as stream:
                        stream.write(payload)
                        stream.flush()
                        os.fsync(stream.fileno())
                    while True:
                        lifecycle.check()
                        paths._check_parents(parents)
                        paths._check_parents(self._parents)
                        run_manifest._ordinary(target, private=True, missing=True)
                        try:
                            os.replace(temporary, target)
                            break
                        except PermissionError:
                            # The Java reader briefly denies DELETE sharing on
                            # NT. Only that bounded publication failure retries;
                            # path/identity/schema failures never do.
                            if time.monotonic() >= deadline:
                                raise
                            time.sleep(.025)
                    paths._check_parents(self._parents)
                    self._submitted = next_sequence
                finally:
                    temporary.unlink(missing_ok=True)
            while True:
                lifecycle.check()
                status = self.read()
                if status["commandSequence"] == next_sequence:
                    return status
                if time.monotonic() >= deadline:
                    raise AdapterUnavailable("waiting")
                time.sleep(.025)


class JoinAdapters:
    """Ephemeral registry of this App's own prepared and attached children."""
    def __init__(self):
        self._lock = threading.RLock()
        self._runs = {}

    def register(self, plan):
        bridge = RunBridge(plan)
        run_id = bridge.info["runId"]
        with self._lock:
            require(run_id not in self._runs and len(self._runs) < 128)
            self._runs[run_id] = bridge
        return bridge

    def attach(self, run_id, process, process_identity):
        with self._lock:
            bridge = self._runs.get(run_id)
        if bridge is not None:
            bridge.attach(process, process_identity)

    def get(self, run_id):
        with self._lock:
            bridge = self._runs.get(run_id)
        if bridge is None:
            raise AdapterUnavailable("restart-required")
        return bridge

    def presence_reports(self):
        # read() binds each report to a live, owned process, fresh sequence,
        # pinned adapter and local Steam identity. An open LAN alone is insufficient.
        with self._lock:
            runs = list(self._runs.items())
        rows = []
        for run_id, bridge in runs:
            try:
                report = bridge.read()
                rows.append((run_id, report["reason"], report["worldSessionId"] if report["ready"] else None))
            except AdapterUnavailable as error:
                rows.append((run_id, error.reason, None))
            except (OSError, ValueError):
                rows.append((run_id, "adapter-unavailable", None))
        return rows

    def host(self, context):
        binding = context.entry["source"].binding
        require(type(binding) is tuple and len(binding) == 10)
        bridge = self.get(binding[0])
        value = bridge.read()
        require(bridge.info["profileId"] == binding[1] and bridge.info["slot"] == binding[2]
                and bridge.process_identity == {"pid": binding[4], "birth": binding[5]}
                and bridge.info["snapshotId"] == binding[6] == context.snapshot_id)
        if not value["ready"]:
            raise AdapterUnavailable(value["reason"])
        if value["worldSessionId"] != binding[7]:
            raise AdapterUnavailable("world-changed")
        return bridge, value

    def discard(self, run_id):
        with self._lock:
            bridge = self._runs.pop(run_id, None)
            if bridge is not None:
                with bridge._lock:
                    bridge._closed = True
                    bridge._closed_reason = "process-ended"

    def close(self):
        with self._lock:
            for bridge in self._runs.values():
                bridge._closed = True
                bridge._closed_reason = "process-ended"
            self._runs.clear()
