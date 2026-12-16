"""Validate fresh private FML registration/acceptance receipts.

No configuration values are exposed. The accepted-tree fingerprint is private
semantic evidence, and never an authorization to share a selected file.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
import stat
import time

from . import execution_selected_config_route as route, run_manifest, sessions

MAX_SAFE = 9007199254740991
MAX_AGE = 5.0
SCOPES = frozenset({"COMMON", "CLIENT", "STARTUP", "SERVER", "UNKNOWN"})
ROLES = frozenset({"selected", "builtin-common-accepted", "builtin-server-accepted", "unselected", "unsupported"})
STATES = frozenset({"pending", "observed", "unavailable", "unsupported"})
SOURCES = frozenset({"private-seed", "world-override", "builtin-common", "unavailable"})
_FIELDS = {"format", "policy", "config", "runId", "profileId", "slot", "snapshotId", "nonce", "pid",
           "sequence", "registryGeneration", "generation", "state", "registryReady", "worldSessionId",
           "registrations", "entries"}
_REGISTRATION = {"id", "identity", "entry", "scope", "origin", "role", "status", "generation", "valuesDigest",
                 "sourceMode", "worldSessionId"}
_ENTRY = {"index", "registration", "status", "generation", "valuesDigest", "scope", "sourceMode", "worldSessionId"}


def _integer(value, low=0, high=MAX_SAFE):
    return type(value) is int and low <= value <= high


def _hash(value):
    return isinstance(value, str) and route._HASH.fullmatch(value) is not None


def _world(value):
    return value is None or isinstance(value, str) and route._ID.fullmatch(value) is not None


def _unique(values):
    result = {}
    for key, value in values:
        if key in result:
            raise route._error()
        result[key] = value
    return result


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")


class _ReceiptChanged(OSError):
    """An unlinked snapshot has a different ordinary published replacement."""


def _replaced(path, observed, parents):
    from . import execution_world_route as world_route
    current = run_manifest._ordinary(path, private=True)
    world_route._check_parents(parents)
    if (observed.st_dev, observed.st_ino) == (current.st_dev, current.st_ino):
        raise route._error()
    raise _ReceiptChanged("Selected config snapshot was atomically replaced")


def _receipt_info(path, parents):
    info = run_manifest._ordinary(path)
    if info.st_nlink == 0:
        _replaced(path, info, parents)
    if info.st_nlink != 1:
        raise route._error()
    return info


def _bytes_once(path, parents):
    from . import execution_world_route as world_route
    world_route._check_parents(parents)
    before = _receipt_info(path, parents)
    if not 0 < before.st_size <= route.MAX_REPORT:
        raise route._error()
    if os.name == "nt":
        stream = sessions._record_reader(path)
    else:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        stream = os.fdopen(os.open(path, flags), "rb")
    with stream:
        opened = os.fstat(stream.fileno())
        if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink not in {0, 1}
                or getattr(opened, "st_file_attributes", 0) & 0x400):
            raise route._error()
        if opened.st_nlink == 0:
            _replaced(path, opened, parents)
        if run_manifest._stamp(opened, cross_api=True) != run_manifest._stamp(before, cross_api=True):
            raise OSError("Selected config heartbeat changed during opening")
        raw = stream.read(before.st_size + 1)
        after = os.fstat(stream.fileno())
    closed = _receipt_info(path, parents)
    world_route._check_parents(parents)
    if (len(raw) != before.st_size or run_manifest._stamp(opened) != run_manifest._stamp(after)
            or run_manifest._stamp(before) != run_manifest._stamp(closed)):
        raise OSError("Selected config heartbeat changed during reading")
    return raw


def _bytes(path):
    """Bounded whole reads of the mutable receipt, never stale cached bytes."""
    from . import execution_world_route as world_route
    parents = world_route._parents(path)
    for attempt in range(3):
        try:
            return _bytes_once(path, parents)
        except _ReceiptChanged:
            if attempt == 2:
                # The existing OSError path requires a new baseline and a
                # later heartbeat advance; terminal rejection is untouched.
                raise


def validate_receipt(value, info, pid):
    """Strict schema and descriptor/registration binding, without freshness."""
    if (not isinstance(value, dict) or set(value) != _FIELDS or value["format"] != route.RECEIPT_FORMAT
            or value["policy"] != route.POLICY or value["config"] != info["descriptorSha256"]
            or any(value[key] != info[key] for key in ("runId", "profileId", "slot", "snapshotId", "nonce"))
            or type(value["slot"]) is not int or not _integer(pid, 1) or value["pid"] != pid or type(value["pid"]) is not int
            or not _integer(value["sequence"], 1) or not _integer(value["generation"], 1)
            or not _integer(value["registryGeneration"], 0) or value["state"] not in {"ready", "unavailable"}
            or type(value["registryReady"]) is not bool or not _world(value["worldSessionId"])
            or not isinstance(value["registrations"], list) or len(value["registrations"]) > route.MAX_REGISTRY
            or not isinstance(value["entries"], list) or len(value["entries"]) != len(info["entries"])):
        raise route._error()
    used = set()
    for index, row in enumerate(value["registrations"]):
        if (not isinstance(row, dict) or set(row) != _REGISTRATION or type(row["id"]) is not int or row["id"] != index
                or not _hash(row["identity"]) or row["scope"] not in SCOPES or row["role"] not in ROLES
                or row["status"] not in STATES or row["sourceMode"] not in SOURCES or not _world(row["worldSessionId"])
                or row["origin"] is not None and not _integer(row["origin"], 0, len(info["origins"]) - 1)
                or row["generation"] is not None and not _integer(row["generation"], 1, value["generation"])
                or row["valuesDigest"] is not None and not _hash(row["valuesDigest"])):
            raise route._error()
        selected = row["entry"]
        if selected is not None:
            if not _integer(selected, 0, len(info["entries"]) - 1) or selected in used or row["role"] not in {"selected", "unsupported"}:
                raise route._error()
            used.add(selected)
        if row["role"] == "selected" and (selected is None or row["origin"] is None or row["scope"] == "UNKNOWN"):
            raise route._error()
        if row["role"] == "builtin-common-accepted" and (row["scope"] != "COMMON" or row["origin"] != 0 or selected is not None):
            raise route._error()
        if row["role"] == "builtin-server-accepted" and (row["scope"] != "SERVER" or row["origin"] != 0 or selected is not None):
            raise route._error()
        if row["status"] == "observed":
            if (row["role"] not in {"selected", "builtin-common-accepted"} or row["generation"] is None or row["valuesDigest"] is None
                    or row["sourceMode"] == "unavailable" or selected is not None and not info["entries"][selected]["supported"]
                    or row["scope"] == "SERVER" and (row["worldSessionId"] is None or row["worldSessionId"] != value["worldSessionId"])
                    or row["scope"] != "SERVER" and (row["worldSessionId"] is not None or row["sourceMode"] != ("builtin-common" if row["role"] == "builtin-common-accepted" else "private-seed"))):
                raise route._error()
        elif row["valuesDigest"] is not None or row["worldSessionId"] is not None:
            raise route._error()
    if len({r["identity"] for r in value["registrations"]}) != len(value["registrations"]):
        raise route._error()
    for index, entry in enumerate(value["entries"]):
        if (not isinstance(entry, dict) or set(entry) != _ENTRY or type(entry["index"]) is not int or entry["index"] != index
                or entry["status"] not in STATES or entry["scope"] not in SCOPES
                or entry["sourceMode"] not in SOURCES or not _world(entry["worldSessionId"])):
            raise route._error()
        registration = entry["registration"]
        if registration is None:
            if (entry["status"] not in {"pending", "unsupported", "unavailable"} or entry["generation"] is not None
                    or entry["valuesDigest"] is not None or entry["scope"] != "UNKNOWN"
                    or entry["sourceMode"] != "unavailable" or entry["worldSessionId"] is not None or index in used):
                raise route._error()
        else:
            if not _integer(registration, 0, len(value["registrations"]) - 1):
                raise route._error()
            row = value["registrations"][registration]
            if row["entry"] != index or any(entry[k] != row[k] for k in _ENTRY - {"index", "registration"}):
                raise route._error()
    return value


def _token(value):
    # Heartbeat sequence changes without changing this consistency token.
    payload = {key: item for key, item in value.items() if key != "sequence"}
    return hashlib.sha256(_canonical(payload)).hexdigest()


@dataclass(frozen=True)
class ConfigEvidence:
    policy: str
    status: str
    generation: int | None
    digest: str | None
    required_count: int
    observed_count: int
    unknown_count: int
    token: str | None
    builtin_common_count: int
    builtin_server_count: int
    registry_counts: dict
    selected_coverage: tuple
    builtin_common_evidence: dict


class SelectedConfigReader:
    """Per-run mutable-reader state; callers still verify process/world leases.

    Construct with the authenticated revision. read(world_session_id) returns
    private ConfigEvidence. Compare its token with reread_token() after reading
    the other composition components; a newer identical heartbeat is allowed.
    """

    def __init__(self, directory, revision, *, pid, instance=None):
        from pathlib import Path
        self.directory = Path(directory).absolute()
        self.info = route.verify_binding(self.directory, revision, instance=instance)
        if not _integer(pid, 1):
            raise route._error()
        self.pid = pid
        self.sequence = 0
        self.generation = 0
        self.registry_generation = 0
        self.payload = None
        self.last_advance = None
        self.live = False
        self.rejected = False
        self.progress = {}
        self.identities = ()
        self.needs_baseline = True

    def _read(self):
        raw = _bytes(self.directory / route.RECEIPT)
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        return validate_receipt(value, self.info, self.pid)

    def reread_token(self, *, now=None):
        now = time.monotonic() if now is None else now
        try:
            if self.rejected:
                return None
            if self.last_advance is None or not 0 <= now - self.last_advance <= MAX_AGE:
                self.live = False
                self.needs_baseline = True
                return None
            if not self.live:
                # The composition coordinator fences every initial read too.
                # A fresh cold baseline is not yet positive evidence, but
                # discarding it here would make each advancing heartbeat a
                # new first read forever. Expiry above still requires a new
                # baseline; only read() may confirm its subsequent advance.
                return None
            value = self._read()
            token = _token(value)
            if (value["sequence"] < self.sequence or value["sequence"] == self.sequence and token != self.payload
                    or value["generation"] < self.generation or value["registryGeneration"] < self.registry_generation):
                raise route._error()
            if token == self.payload and value["sequence"] > self.sequence:
                self.sequence = value["sequence"]
                self.last_advance = now
            return token
        except OSError:
            self.live = False
            self.needs_baseline = True
            return None
        except (ValueError, TypeError, KeyError, UnicodeError, RecursionError):
            self.rejected = True
            return None

    def read(self, world_session_id, *, now=None):
        now = time.monotonic() if now is None else now
        try:
            value = self._read()
            token = _token(value)
            if (self.rejected or value["sequence"] < self.sequence or value["generation"] < self.generation
                    or value["registryGeneration"] < self.registry_generation
                    or value["sequence"] == self.sequence and token != self.payload):
                raise route._error()
            identities = tuple(tuple(row[key] for key in ("identity", "entry", "scope", "origin", "role"))
                               for row in value["registrations"])
            if identities[:len(self.identities)] != self.identities:
                raise route._error()
            for entry in value["registrations"]:
                old = self.progress.get(entry["id"])
                generation = entry["generation"]
                if old is not None and generation is not None:
                    previous, previous_status, previous_digest, previous_world = old
                    if previous is not None and (generation < previous or generation == previous and entry["status"] == "observed"
                            and (previous_status in {"unavailable", "unsupported"}
                                 or previous_status == "observed" and (entry["valuesDigest"] != previous_digest or entry["worldSessionId"] != previous_world))):
                        raise route._error()
                retained_generation = generation if generation is not None else (old[0] if old else None)
                retained_status = entry["status"]
                if (old is not None and (generation is None or generation == old[0])
                        and old[1] in {"observed", "unavailable", "unsupported"} and entry["status"] == "pending"):
                    retained_status = "unavailable"
                self.progress[entry["id"]] = (retained_generation, retained_status, entry["valuesDigest"], entry["worldSessionId"])
            if self.needs_baseline or self.last_advance is not None and now - self.last_advance > MAX_AGE:
                self.live = False
                self.last_advance = now
                self.needs_baseline = False
            elif value["sequence"] > self.sequence:
                self.live = self.sequence > 0
                self.last_advance = now
            self.sequence, self.generation, self.registry_generation = value["sequence"], value["generation"], value["registryGeneration"]
            self.payload, self.identities = token, identities
            fresh = self.live and self.last_advance is not None and 0 <= now - self.last_advance <= MAX_AGE
            registrations = value["registrations"]
            builtin_common = sum(r["role"] == "builtin-common-accepted" for r in registrations)
            builtin_server = sum(r["role"] == "builtin-server-accepted" for r in registrations)
            if builtin_common > 1 or builtin_server > 1:
                raise route._error()
            counts = {scope: sum(r["scope"] == scope for r in registrations) for scope in sorted(SCOPES)}
            extra = sum(r["entry"] is None and r["role"] in {"unselected", "unsupported"} for r in registrations)
            required = len(value["entries"]) + extra
            observed = sum(e["status"] == "observed" and (e["scope"] != "SERVER" or e["worldSessionId"] == world_session_id)
                           for e in value["entries"])
            ready = fresh and value["state"] == "ready" and value["registryReady"]
            if not ready:
                status, observed = "unavailable", 0
            elif required == 0:
                status = "observed"
            else:
                status = "observed" if observed == required else "partial"
            semantic = [{k: r[k] for k in ("identity", "scope", "role", "valuesDigest", "sourceMode")}
                        for r in registrations if r["role"] not in {"builtin-common-accepted", "builtin-server-accepted"}]
            fingerprint = hashlib.sha256(_canonical({"policy": route.POLICY, "registrations": semantic})).hexdigest() if ready else None
            common = next((r for r in registrations if r["role"] == "builtin-common-accepted"), None)
            common_observed = ready and common is not None and common["status"] == "observed"
            common_evidence = {"policy": "neoforge-common-accepted-values-v1", "status": "observed" if common_observed else "unavailable",
                               "generation": common["generation"] if common_observed else None,
                               "digest": common["valuesDigest"] if common_observed else None,
                               "required_count": 1, "observed_count": int(common_observed), "unknown_count": int(not common_observed)}
            return ConfigEvidence(route.POLICY, status, value["generation"] if ready else None, fingerprint,
                                  required, observed, required - observed, token, builtin_common, builtin_server,
                                  counts, tuple(value["entries"]), common_evidence)
        except OSError:
            self.live = False
            self.needs_baseline = True
        except (ValueError, TypeError, KeyError, UnicodeError, RecursionError):
            self.rejected = True
        required = len(self.info["entries"])
        return ConfigEvidence(route.POLICY, "unavailable", None, None, required, 0, required,
                              None, 0, 0, {}, (), {"policy": "neoforge-common-accepted-values-v1", "status": "unavailable",
                                                  "generation": None, "digest": None, "required_count": 1, "observed_count": 0, "unknown_count": 1})
