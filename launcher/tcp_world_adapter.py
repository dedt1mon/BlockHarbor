"""Private, fresh Vanilla-world observations from a launcher-owned JVM.

No UI/peer path or PID is adopted. A status proves only the exact observer's
current world/port; the TCP service separately verifies OS socket ownership
and current authenticated peer permissions before exposing that port.
"""
from __future__ import annotations

import copy
from pathlib import Path
import re
import threading
import time

from . import room_wire, sessions
from .room_join_adapter import AdapterUnavailable, _read, _ReportChanged
from . import tcp_world_launch as launch

FORMAT = "BlockHarborTcpWorldStatus/1"
MAX_STATUS = 8192
FRESH_SECONDS = 5.0
STATES = frozenset({"waiting-game", "menu", "remote", "open-lan-required", "ready", "closed", "adapter-unavailable"})
_ID = re.compile(r"[a-f0-9]{32}\Z")
_HASH = re.compile(r"[a-f0-9]{64}\Z")


def validate_status(value):
    fields = {"format", "recipe", "runId", "profileId", "slot", "nonce", "inputDigest", "pid", "sequence",
              "state", "ready", "worldSessionId", "port"}
    if (type(value) is not dict or set(value) != fields or value["format"] != FORMAT or value["recipe"] != launch.RECIPE
            or any(type(value[k]) is not str or not _ID.fullmatch(value[k]) for k in ("runId", "profileId"))
            or any(type(value[k]) is not str or not _HASH.fullmatch(value[k]) for k in ("nonce", "inputDigest"))
            or type(value["slot"]) is not int or not 0 <= value["slot"] < 128
            or type(value["pid"]) is not int or not 0 < value["pid"] < 2**32
            or type(value["sequence"]) is not int or not 1 <= value["sequence"] <= 9_007_199_254_740_991
            or type(value["state"]) is not str or value["state"] not in STATES
            or type(value["ready"]) is not bool or value["ready"] != (value["state"] == "ready")):
        raise ValueError("Invalid Vanilla world observation")
    if value["ready"]:
        if (type(value["worldSessionId"]) is not str or not _ID.fullmatch(value["worldSessionId"])
                or type(value["port"]) is not int or not 1 <= value["port"] <= 65535):
            raise ValueError("Invalid published world observation")
    elif value["worldSessionId"] is not None or value["port"] is not None:
        raise ValueError("Inactive world retained a TCP endpoint")
    return copy.deepcopy(value)


class TcpWorldBridge:
    def __init__(self, plan):
        if not isinstance(plan, launch.TcpWorldPlan):
            raise ValueError("An owned Vanilla launch plan is required")
        plan.verify()
        self.plan, self.info = plan, plan.info
        self.directory = Path(plan.directory)
        self.process = self.process_identity = None
        self._lock = threading.RLock()
        self._sequence = None
        self._snapshot = None
        self._advanced = 0.0
        self._progress = False
        self._closed = False
        self._failed = None
        self._retired = set()
        self._world = self._port = None

    def attach(self, process, identity):
        if (type(identity) is not dict or set(identity) != {"pid", "birth"}
                or type(identity["birth"]) is not str or identity["birth"] in {"", "unknown"}
                or identity["pid"] != getattr(process, "pid", None)
                or sessions.process_identity(process.pid) != identity):
            raise ValueError("The selected JVM identity is not current")
        with self._lock:
            if self.process is not None or self._closed:
                raise ValueError("Vanilla observation is already attached or closed")
            self.process, self.process_identity = process, dict(identity)

    def _current(self):
        if self._closed:
            raise AdapterUnavailable("process-ended")
        if self._failed:
            raise AdapterUnavailable(self._failed)
        if self.process is None:
            raise AdapterUnavailable("waiting")
        if self.process.poll() is not None or sessions.process_identity(self.process.pid) != self.process_identity:
            self._closed = True
            raise AdapterUnavailable("process-ended")

    def read(self):
        with self._lock:
            self._current()
            try:
                if self._sequence is not None and time.monotonic() - self._advanced > FRESH_SECONDS:
                    self._failed = "adapter-unavailable"
                    raise AdapterUnavailable("adapter-unavailable")
                self.plan.verify()
                # A terminal marker is independent of the last status bytes.
                # Check on both sides so replacing READY with CLOSED/revoked
                # cannot fall back to an older permissive snapshot.
                self._not_revoked()
                for attempt in range(2):
                    try:
                        raw = _read(self.directory / launch.STATUS, MAX_STATUS, mutable=True)
                        break
                    except _ReportChanged:
                        if attempt == 1:
                            raise AdapterUnavailable("waiting") from None
                value = validate_status(room_wire.loads(raw, maximum=MAX_STATUS))
                self._not_revoked()
                self._current()
                if value["pid"] != self.process.pid or any(value[key] != selected for key, selected in self.info.items()):
                    raise ValueError("Vanilla observation identity changed")
                now = time.monotonic()
                if self._sequence is None:
                    self._sequence, self._advanced = value["sequence"], now
                elif value["sequence"] < self._sequence or value["sequence"] == self._sequence and value != self._snapshot:
                    raise ValueError("Vanilla observation was replayed or mutated")
                elif value["sequence"] > self._sequence:
                    self._sequence, self._advanced, self._progress = value["sequence"], now, True
                world = value["worldSessionId"]
                if world != self._world:
                    if world in self._retired:
                        raise ValueError("A retired Vanilla world was revived")
                    if self._world is not None:
                        self._retired.add(self._world)
                        if len(self._retired) > 256:
                            raise ValueError("Vanilla world epoch limit reached")
                    self._world, self._port = world, value["port"]
                elif value["port"] != self._port:
                    raise ValueError("A Vanilla world endpoint changed without a new epoch")
                self._snapshot = copy.deepcopy(value)
                if now - self._advanced > FRESH_SECONDS:
                    self._failed = "adapter-unavailable"
                    raise AdapterUnavailable("adapter-unavailable")
                if not self._progress:
                    raise AdapterUnavailable("waiting")
                return copy.deepcopy(value)
            except FileNotFoundError:
                raise AdapterUnavailable("waiting") from None
            except AdapterUnavailable:
                raise
            except (OSError, ValueError, KeyError, TypeError, RecursionError):
                self._failed = "adapter-unavailable"
                raise AdapterUnavailable("adapter-unavailable") from None

    def _not_revoked(self):
        try:
            (self.directory / "revoked").lstat()
        except FileNotFoundError:
            return
        self._failed = "adapter-unavailable"
        raise AdapterUnavailable("adapter-unavailable")

    def close(self):
        with self._lock:
            self._closed = True
            self._snapshot = None


class TcpWorldAdapters:
    def __init__(self):
        self._lock, self._bridges = threading.RLock(), {}
        self._closed = False

    def register(self, plan):
        bridge = TcpWorldBridge(plan)
        with self._lock:
            run = bridge.info["runId"]
            if self._closed or run in self._bridges or len(self._bridges) >= 128:
                bridge.close()
                raise ValueError("Vanilla observer cannot be registered")
            self._bridges[run] = bridge
        return bridge

    def get(self, run_id):
        with self._lock:
            return self._bridges.get(run_id)

    def attach(self, run_id, process, identity):
        bridge = self.get(run_id)
        if bridge is not None:
            bridge.attach(process, identity)

    def discard(self, run_id):
        with self._lock:
            bridge = self._bridges.pop(run_id, None)
        if bridge is not None:
            bridge.close()

    def close(self):
        with self._lock:
            self._closed = True
            bridges, self._bridges = list(self._bridges.values()), {}
        for bridge in bridges:
            bridge.close()
