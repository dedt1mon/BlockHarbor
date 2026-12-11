"""Read bounded, fresh world observations without reading world data.

The execution lease is the sole process journal. A report does not identify
its own authority: the private revision, descriptor, pinned agent/producer,
run/slot/snapshot and live child birth must all agree first. Sequence progress
uses this service's monotonic clock; an old file is only a baseline on restart.
"""

from __future__ import annotations

from dataclasses import dataclass
import itertools
import os
from pathlib import Path
import re
import stat
import threading
import time

from . import execution_lifecycle as leases, execution_mods, execution_neoforge
from . import execution_revision as revisions, execution_world_route as route
from . import lifecycle, run_manifest, sessions

FORMAT = "BlockHarborWorldObservations/2"
TTL_SECONDS = 5.0
MAX_RUNS = 128
MAX_SEQUENCE = 2**53 - 1
# Includes cold immutable validation and small owner/report reads. Warm polling
# reads metadata and the <=4KiB report, never the client JAR again. A platform
# without USN retains the existing local same-user, non-attestation boundary.
MAX_POLL_BYTES = 384 * 1024**2
_ID = re.compile(r"[a-f0-9]{32}\Z")
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_HASH512 = re.compile(r"[a-f0-9]{128}\Z")
_SESSION = re.compile(r"[a-f0-9]{24}\Z")
_REPORT_FIELDS = {"format", "runId", "profileId", "slot", "snapshotId", "nonce", "pid",
                  "sequence", "state", "worldSessionId"}
_APPLIED_FIELDS = {"status", "generation"}
_APPLIED_STATUSES = {"unavailable", "pending", "applied", "failed"}


class _Budget:
    def __init__(self):
        self.remaining = MAX_POLL_BYTES

    def take(self, count):
        if type(count) is not int or count < 0 or count > self.remaining:
            raise route._error()
        self.remaining -= count


def _fingerprint(path):
    before = run_manifest._ordinary(path, private=True)
    stamp = execution_mods._source_stamp(path, before)
    after = run_manifest._ordinary(path, private=True)
    if run_manifest._stamp(before) != run_manifest._stamp(after):
        raise route._error()
    return stamp


def _owner(directory, budget):
    path = directory / leases.MARKER
    before = _fingerprint(path)
    parents = route._parents(path)
    info = run_manifest._ordinary(path, private=True)
    if info.st_size > leases.MAX_RECORD:
        raise route._error()
    budget.take(leases.MAX_RECORD + 1)
    row = leases._read(directory)
    route._check_parents(parents)
    if _fingerprint(path) != before:
        raise route._error()
    return row


def _short_key(run):
    if (not isinstance(run, dict)
            or any(not isinstance(run.get(key), str) or not _ID.fullmatch(run[key])
                   for key in ("runId", "profile"))
            or type(run.get("slot")) is not int or not 0 <= run["slot"] < MAX_RUNS):
        return None
    return run["runId"], run["profile"], run["slot"]


def _run(run):
    if (_short_key(run) is None
            or run.get("stage") != "game" or run.get("processAlive") is not True
            or not leases._windows_identity(run.get("process"))
            or not isinstance(run.get("session"), str) or not _SESSION.fullmatch(run["session"])):
        raise route._error()
    return {key: run[key] for key in ("runId", "profile", "slot", "session", "process")}


def _key(run):
    return (run["runId"], run["profile"], run["slot"], run["session"],
            run["process"]["pid"], run["process"]["birth"])


def _matches(owner, run):
    return (owner["format"] == leases.SUSPENDED_FORMAT
            and owner["handoff"] in {leases.MODS_RUNTIME_SUSPENDED_HANDOFF,
                                     leases.CONFIGS_RUNTIME_SUSPENDED_HANDOFF}
            and owner["state"] in {"bound", "running"}
            and owner["revision"] is not None
            and all(owner[key] == run[key] for key in ("runId", "profile", "slot", "session", "process")))


def _inventory(value, summary):
    rows = value.get("files")
    if (not isinstance(rows, list) or not 1 <= len(rows) <= revisions.MAX_FILES
            or len(rows) != summary["fileCount"]):
        raise route._error()
    total, selected = 0, {}
    for row in rows:
        if (not isinstance(row, dict) or set(row) != route._ROW_FIELDS
                or any(not isinstance(row.get(key), str) for key in ("path", "sourcePath", "kind"))
                or len(row["path"]) > 2048 or len(row["sourcePath"]) > 2048 or len(row["kind"]) > 64
                or type(row.get("size")) is not int or not 0 <= row["size"] <= revisions.MAX_FILE
                or not isinstance(row.get("sha256"), str) or not _HASH.fullmatch(row["sha256"])
                or not isinstance(row.get("sha512"), str) or not _HASH512.fullmatch(row["sha512"])
                or row["path"] in selected):
            raise route._error()
        run_manifest._path(row["path"])
        total += row["size"]
        if total > revisions.MAX_TOTAL:
            raise route._error()
        selected[row["path"]] = row
    run_manifest._validate_paths(list(selected))
    if total != summary["byteCount"]:
        raise route._error()
    return selected


@dataclass
class _Binding:
    directory: Path
    info: dict
    nonce: str
    revision_id: str
    files: tuple
    parents: tuple

    def check(self):
        route._check_parents(self.parents)
        if any(_fingerprint(path) != stamp for path, stamp in self.files):
            raise route._error()


def _binding(directory, owner, budget, owned_agent):
    summary = owner["revision"]
    manifest_path = directory / revisions.MANIFEST
    manifest_before = _fingerprint(manifest_path)
    raw, hashes = route._bytes(manifest_path, revisions.MAX_MANIFEST, budget=budget)
    if hashes["sha256"] != summary["revisionId"]:
        raise route._error()
    value = revisions._json(raw)
    if (revisions._canonical(value) != raw or value.get("format") != revisions.FORMAT
            or value.get("scope") != "independent-classpath-java-and-mods"
            or not execution_neoforge.supports_runtime(value.get("runtime"))
            or value.get("shareable") is not False or value.get("compatibility") != "unconfirmed"
            or not isinstance(value.get("coverage"), dict)
            or value["coverage"].get("mods") != "independent-neoforge-folder"
            or value["coverage"].get("java") != "independent-managed-image"
            or value["coverage"].get("complete") is not False):
        raise route._error()
    info = route._info(value.get("worldObservation"))
    if (info["runId"] != owner["runId"] or info["profileId"] != owner["profile"]
            or info["slot"] != owner["slot"]
            or not isinstance(value.get("modInputs"), dict)
            or value["modInputs"].get("snapshotId") != info["snapshotId"]):
        raise route._error()
    rows = _inventory(value, summary)
    inputs = directory / revisions.INPUTS
    checks = [(manifest_path, manifest_before)]
    parents = dict(route._parents(manifest_path))
    contents = {}
    selections = (
        (route.AGENT, route.AGENT_SOURCE, "world-observer-agent", route.MAX_AGENT),
        (route.CONFIG, route.CONFIG_SOURCE, "world-observer-config", route.MAX_CONFIG),
        (info["producer"], route.PRODUCER, "library", route.PRODUCER_SIZE),
        *((info[name], source, "library", route.MAX_CLIENT) for name, _, source in route._CLIENTS),
    )
    if sum(rows.get(info[name], {}).get("size", route.MAX_CLIENT + 1)
           for name, _, _ in route._CLIENTS) > route.MAX_CLIENT:
        raise route._error()
    client_hashes = {info[name]: info[digest] for name, digest, _ in route._CLIENTS}
    for name, source, kind, maximum in selections:
        row = rows.get(name)
        if (row is None or row["sourcePath"] != source or row["kind"] != kind
                or row["size"] <= 0 or row["size"] > maximum):
            raise route._error()
        path = run_manifest._inside(inputs, name)
        before = _fingerprint(path)
        data, actual = route._bytes(path, row["size"], budget=budget)
        if not route._hash_matches(actual, row) or _fingerprint(path) != before:
            raise route._error()
        if name == info["producer"]:
            if (row["sha256"] != route.PRODUCER_SHA256 or row["size"] != route.PRODUCER_SIZE
                    or not route._class(data)):
                raise route._error()
        elif name in client_hashes:
            if row["sha256"] != client_hashes[name]:
                raise route._error()
        else:
            contents[name] = data
        checks.append((path, before))
        parents.update(route._parents(path))
    if contents[route.AGENT] != owned_agent:
        raise route._error()
    nonce = route.decode_config(directory, contents[route.CONFIG], info)
    binding = _Binding(directory, dict(info), nonce, summary["revisionId"], tuple(checks), tuple(parents.items()))
    binding.check()
    return binding


def _report(binding, process, budget):
    raw = _report_bytes(binding.directory / route.REPORT, budget)
    value = revisions._json(raw)
    info = binding.info
    legacy = info["policy"] == route.LEGACY_POLICY
    fields = _REPORT_FIELDS if legacy else _REPORT_FIELDS | {"appliedResources"}
    if (set(value) != fields or value["format"] != route._REPORT_FORMATS[info["policy"]]
            or any(value[key] != info[key] for key in ("runId", "profileId", "slot", "snapshotId"))
            or type(value["slot"]) is not int
            or value["nonce"] != binding.nonce
            or type(value["pid"]) is not int or value["pid"] != process["pid"]
            or type(value["sequence"]) is not int or not 1 <= value["sequence"] <= MAX_SEQUENCE
            or not isinstance(value["state"], str) or value["state"] not in {"menu", "open", "closed", "unavailable"}
            or ((not isinstance(value["worldSessionId"], str) or not _ID.fullmatch(value["worldSessionId"]))
                if value.get("state") == "open" else value.get("worldSessionId") is not None)):
        raise route._error()
    if not legacy:
        resource = value["appliedResources"]
        if (not isinstance(resource, dict) or set(resource) != _APPLIED_FIELDS
                or not isinstance(resource["status"], str) or resource["status"] not in _APPLIED_STATUSES
                or (resource["generation"] is not None if resource["status"] == "unavailable"
                    else type(resource["generation"]) is not int
                    or not 1 <= resource["generation"] <= MAX_SEQUENCE)
                or value["state"] != "open" and resource["status"] != "unavailable"):
            raise route._error()
    return value


def _resources(report):
    # A legacy producer proves only the world state. It cannot inherit a
    # resource claim from another report, process or retained revision.
    return report.get("appliedResources", {"status": "unavailable", "generation": None})


def _payload(report):
    resource = _resources(report)
    return report["state"], report["worldSessionId"], resource["status"], resource["generation"]


def _report_reader(path):
    """Snapshot handle for a mutable report, sharing atomic replacement on NT."""
    if os.name == "nt":
        # Unlike the immutable input reader, this native handle grants DELETE
        # sharing. In-place writes remain denied; Java publishes by atomic move.
        return sessions._record_reader(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    return os.fdopen(os.open(path, flags), "rb")


def _report_bytes(path, budget):
    parents = route._parents(path)
    before = run_manifest._ordinary(path, private=True)
    if before.st_size > route.MAX_REPORT:
        raise route._error()
    budget.take(before.st_size + 1)
    with _report_reader(path) as stream:
        opened = os.fstat(stream.fileno())
        if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                or getattr(opened, "st_file_attributes", 0) & 0x400
                or run_manifest._stamp(opened, cross_api=True) != run_manifest._stamp(before, cross_api=True)):
            raise route._error()
        raw = stream.read(before.st_size + 1)
        closed = os.fstat(stream.fileno())
    after = run_manifest._ordinary(path, private=True)
    route._check_parents(parents)
    if (len(raw) != before.st_size or run_manifest._stamp(opened) != run_manifest._stamp(closed)
            or run_manifest._stamp(before) != run_manifest._stamp(after)):
        raise route._error()
    return raw


@dataclass
class _Progress:
    sequence: int
    payload: tuple
    advanced: float
    observed: float
    confirmed: bool = False
    invalid: bool = False
    revision_id: str = ""
    needs_baseline: bool = False
    resource_world: str | None = None
    resource_generation: int | None = None
    resource_status: str | None = None

    def __post_init__(self):
        self._advance_resources(self.payload)

    def invalidate_freshness(self):
        # A failed read is not evidence that the process or immutable binding
        # changed. Keep sequence taint and terminal resource history while
        # requiring a new baseline plus later progress before another claim.
        self.confirmed = False
        self.needs_baseline = True

    def _advance_resources(self, payload):
        state, world, status, generation = payload
        if state != "open":
            return True
        if world != self.resource_world:
            self.resource_world = world
            self.resource_generation = self.resource_status = None
        if generation is None:
            return True
        # A temporary unavailable observation hides the claim, not the latest
        # accepted generation. Failed/superseded work cannot become applied
        # later merely by publishing a higher heartbeat sequence.
        if self.resource_generation is not None and (
                generation < self.resource_generation
                or generation == self.resource_generation
                and self.resource_status in {"applied", "failed"} and status != self.resource_status):
            return False
        self.resource_generation, self.resource_status = generation, status
        return True

    def accept(self, report, now):
        current = report["sequence"]
        payload = _payload(report)
        if current < self.sequence or current == self.sequence and payload != self.payload:
            self.invalid = True
        if not self.invalid and not self._advance_resources(payload):
            self.invalid = True
        if self.invalid:
            return False
        gap = now - self.observed
        self.observed = now
        if self.needs_baseline or not 0 <= gap <= TTL_SECONDS:
            # An unread report may have been written at any point while this
            # service was not observing. Even a higher sequence is only a new
            # baseline after a long gap, never evidence of a currently ticking
            # client. Rollback taint above deliberately survives this reset.
            self.sequence, self.payload, self.advanced = current, payload, now
            self.confirmed = False
            self.needs_baseline = False
            return False
        if current > self.sequence:
            self.sequence, self.payload, self.advanced, self.confirmed = current, payload, now, True
        return self.confirmed and 0 <= now - self.advanced <= TTL_SECONDS


class WorldObservations:
    def __init__(self, root):
        self.root = Path(root).absolute()
        self._bindings = {}
        self._progress = {}
        self._agent = None
        self._agent_files = ()
        self._lock = threading.RLock()
        self._cursor = 0

    def _invalidate_freshness(self, key=None):
        values = self._progress.values() if key is None else (self._progress.get(key),)
        for value in values:
            if value is not None:
                value.invalidate_freshness()

    def _owned_agent(self, budget):
        root = Path(route.__file__).absolute().parent.parent
        files = (root / "launcher/execution_world_agent.json", root / route.AGENT_SOURCE)
        if self._agent is not None and self._agent_files:
            if all(_fingerprint(path) == stamp for path, stamp in self._agent_files):
                return self._agent
            self._agent = None
            self._agent_files = ()
            self._bindings.clear()
            self._invalidate_freshness()
        before = tuple((path, _fingerprint(path)) for path in files)
        # _owned_agent performs its own opens after this boundary. Reserve its
        # fixed maximums, not an earlier mutable stat size.
        budget.take((2 if run_manifest._WINDOWS else 1) * (64 * 1024 + route.MAX_AGENT + 2))
        data, _ = route._owned_agent()
        if any(_fingerprint(path) != stamp for path, stamp in before):
            raise route._error()
        self._agent, self._agent_files = data, before
        return data

    def _directories(self, wanted):
        parent = leases._parent(self.root)
        if parent is None:
            return {}
        before = run_manifest._ordinary(parent, directory=True)
        with os.scandir(parent) as entries:
            names = [entry.name for entry in itertools.islice(entries, leases.MAX_REVISIONS + 1)]
        if len(names) > leases.MAX_REVISIONS:
            raise route._error()
        selected = {}
        for name in names:
            binding = leases._binding(name)
            if binding is None:
                continue
            key = binding["runId"], binding["profile"], binding["slot"]
            if key in wanted:
                selected.setdefault(key, []).append(parent / name)
        if not os.path.samestat(before, run_manifest._ordinary(parent, directory=True)):
            raise route._error()
        return {key: paths[0] for key, paths in selected.items() if len(paths) == 1}

    def state(self, active_runs):
        with self._lock:
            return self._state(active_runs)

    def _state(self, active_runs):
        result = {"format": FORMAT, "items": []}
        if not isinstance(active_runs, (list, tuple)):
            self._bindings.clear()
            self._invalidate_freshness()
            return result
        runs, duplicate, seen, uncertain = {}, set(), set(), set()
        for value in active_runs[:MAX_RUNS]:
            try:
                run = _run(value)
                key = _short_key(run)
                seen.add(_key(run))
                if key in runs:
                    duplicate.add(key)
                runs[key] = run
            except (ValueError, TypeError, KeyError):
                key = _short_key(value)
                if key is not None:
                    uncertain.add(key)
                continue
        for key in duplicate | uncertain:
            runs.pop(key, None)
        wanted = {_key(run) for run in runs.values()}
        # Ambiguity is not proof that the old child exited. Retain only already
        # known history, without publishing or creating authority for these
        # rows. A valid absent/replaced identity is still pruned normally.
        retained = [key for key in self._progress if key not in wanted
                    and (key[:3] in uncertain or key[:3] in duplicate and key in seen)]
        retained = retained[:MAX_RUNS - len(wanted)]
        history = wanted | set(retained)
        self._bindings = {key: value for key, value in self._bindings.items() if key in wanted}
        self._progress = {key: value for key, value in self._progress.items() if key in history}
        for key in retained:
            self._invalidate_freshness(key)
        if not runs:
            return result
        try:
            directories = self._directories(set(runs))
        except (OSError, ValueError):
            self._bindings.clear()
            self._invalidate_freshness()
            return result
        if not directories:
            self._bindings.clear()
            self._invalidate_freshness()
            return result
        budget = _Budget()
        try:
            owned_agent = self._owned_agent(budget)
        except (OSError, ValueError, TypeError, KeyError, UnicodeError):
            self._bindings.clear()
            self._invalidate_freshness()
            return result
        ordered = list(runs.items())
        offset = self._cursor % len(ordered)
        ordered = ordered[offset:] + ordered[:offset]
        self._cursor += 1
        for short, run in ordered:
            key, binding = _key(run), None
            try:
                directory = directories.get(short)
                if directory is None:
                    raise route._error()
                owner = _owner(directory, budget)
                if not _matches(owner, run) or leases._probe(run["process"]) != "alive":
                    raise route._error()
                binding = self._bindings.get(key)
                if binding is not None:
                    if binding.directory != directory or binding.revision_id != owner["revision"]["revisionId"]:
                        self._bindings.pop(key, None)
                        self._invalidate_freshness(key)
                        binding = None
                    else:
                        try:
                            binding.check()
                        except (OSError, ValueError):
                            self._bindings.pop(key, None)
                            self._invalidate_freshness(key)
                            binding = None
                if binding is None:
                    binding = _binding(directory, owner, budget, owned_agent)
                    self._bindings[key] = binding
                info = binding.info
                item = {"runId": info["runId"], "profileId": info["profileId"], "slot": info["slot"],
                        "snapshotId": info["snapshotId"], "state": "unavailable", "worldSessionId": None,
                        "appliedResources": {"status": "unavailable", "generation": None}}
                result["items"].append(item)
                report = _report(binding, run["process"], budget)
                binding.check()
                if _owner(directory, budget) != owner or leases._probe(run["process"]) != "alive":
                    raise route._error()
                now = time.monotonic()
                progress = self._progress.get(key)
                if progress is None or progress.revision_id != binding.revision_id:
                    self._progress[key] = _Progress(report["sequence"],
                                                   _payload(report), now, now, revision_id=binding.revision_id)
                elif progress.accept(report, now):
                    item.update(state=report["state"], worldSessionId=report["worldSessionId"],
                                appliedResources=dict(_resources(report)))
            except lifecycle.OperationCancelled:
                raise
            except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError):
                # An unreadable/changed report must not leave a warm live claim.
                self._invalidate_freshness(key)
        result["items"].sort(key=lambda row: (row["profileId"], row["slot"], row["runId"]))
        return result
