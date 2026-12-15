"""Read bounded, fresh world observations without reading world data.

The execution lease is the sole process journal. A report does not identify
its own authority: the private revision, descriptor, pinned agent/producer,
run/slot/snapshot and live child birth must all agree first. Sequence progress
uses this service's monotonic clock; an old file is only a baseline on restart.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import base64
import copy
import hashlib
import itertools
import os
from pathlib import Path
import re
import stat
import threading
import time
from types import MappingProxyType

from . import execution_lifecycle as leases, execution_mods, execution_neoforge
from . import execution_revision as revisions, execution_world_route as route
from . import execution_datapack_route as datapacks, run_datapack_inputs as packs
from . import lifecycle, run_composition, run_current_comparison, run_effective_resources, run_manifest, sessions

FORMAT = "BlockHarborWorldObservations/5"
EFFECTIVE_POLICY = "neoforge-local-world-v5"
_SERVER_POLICIES = frozenset({route.SERVER_CONFIG_POLICY, EFFECTIVE_POLICY})
TTL_SECONDS = 5.0
MAX_RUNS = 128
MAX_SEQUENCE = 2**53 - 1
MAX_MANAGER_INPUTS = 128
# Includes cold immutable validation and small owner/report reads. Warm polling
# reads metadata and the <=4KiB report, never the client JAR again. A platform
# without USN retains the existing local same-user, non-attestation boundary.
# A first effective-resource receipt checks at most 256MiB of unique bytes;
# platforms without USN can require a second bounded read. Warm observations
# reuse the pinned producer's native guards and never reread the content.
MAX_POLL_BYTES = 768 * 1024**2
_ID = re.compile(r"[a-f0-9]{32}\Z")
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_HASH512 = re.compile(r"[a-f0-9]{128}\Z")
_SESSION = re.compile(r"[a-f0-9]{24}\Z")
_REPORT_FIELDS = {"format", "runId", "profileId", "slot", "snapshotId", "nonce", "pid",
                  "sequence", "state", "worldSessionId"}
_APPLIED_FIELDS = {"status", "generation"}
_APPLIED_STATUSES = {"unavailable", "pending", "applied", "failed"}
_SELECTED_FIELDS = {"status", "indices"}


def _unavailable_inputs():
    return {"status": "unavailable", "verifiedCount": None, "unverifiedPackCount": None, "digest": None}


def _unavailable_server():
    return {"status": "unavailable", "generation": None, "digest": None}


class _BudgetExceeded(ValueError):
    """Deferred bounded work, distinct from invalid producer evidence."""


_EFFECTIVE_DEFERRED = object()


class _Budget:
    def __init__(self):
        self.remaining = MAX_POLL_BYTES

    def take(self, count):
        if type(count) is not int or count < 0:
            raise route._error()
        if count > self.remaining:
            raise _BudgetExceeded("World observation poll byte budget exhausted.")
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
    result = {key: run[key] for key in ("runId", "profile", "slot", "session", "process")}
    result["execution"] = run.get("execution")
    return result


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
    selected_rows: dict
    datapack: object
    selected: object = None
    fml_row: object = None
    server: object = None
    revision: dict = field(default_factory=dict)
    effective: object = None
    config_reader: object = None
    script_reader: object = None
    snapshot: object = None
    snapshot_file: object = None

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
    if info["policy"] == EFFECTIVE_POLICY:
        selections += ((info["resourceSources"], "generated/resource-sources.conf",
                        "world-resource-sources", 1024 * 1024),)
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
            if info["policy"] == EFFECTIVE_POLICY and name == info["resourceSources"]:
                if row["sha256"] != info["resourceSourcesSha256"]:
                    raise route._error()
        checks.append((path, before))
        parents.update(route._parents(path))
    if contents[route.AGENT] != owned_agent:
        raise route._error()
    if info["policy"] == EFFECTIVE_POLICY and contents[info["resourceSources"]] != route._source_authority(list(rows.values())):
        raise route._error()
    nonce = route.decode_config(directory, contents[route.CONFIG], info)
    datapack = value.get("datapackInputs")
    referenced = {datapack.get(name) for name in ("producer", "dependency")
                  if isinstance(datapack, dict) and isinstance(datapack.get(name), str)}
    selected_rows = {name: row for name, row in rows.items()
                     if name in {datapacks.AGENT, datapacks.CONFIG, *referenced}
                     or row["kind"] in {"selected-paxi-zip", "selected-paxi-order-input"}
                     or row["sourcePath"] in {datapacks.SECURE, datapacks.MODLAUNCHER}}
    binding = _Binding(directory, dict(info), nonce, summary["revisionId"], tuple(checks),
                       tuple(parents.items()), selected_rows, datapack)
    binding.revision = value
    if info["policy"] in _SERVER_POLICIES:
        binding.fml_row = rows.get(info["fmlLoader"])
    binding.check()
    return binding


@dataclass
class _SelectedBinding:
    rows: tuple
    files: tuple
    parents: tuple

    def check(self):
        route._check_parents(self.parents)
        if any(_fingerprint(path) != stamp for path, stamp in self.files):
            raise route._error()


def _selected_binding(binding, budget):
    """Bind optional provenance without rehashing retained ZIPs during polls.

    The private descriptor and owned agent are read and hashed here. ZIP bytes
    were verified by preparation and are held/checked by the JVM supplier;
    ordinary-file fingerprints preserve the existing local same-user boundary.
    """
    info, selected, rows = binding.info, binding.datapack, binding.selected_rows
    if info["policy"] not in route.PROVENANCE_POLICIES or info["datapackAgentSha256"] is None:
        raise route._error()
    fields = {"policy", "agent", "configuration", "producer", "producerSha256", "dependency",
              "dependencySha256", "runId", "profileId", "slot", "snapshotId", "files",
              "runtimeConsumption", "discovery", "order"}
    ordered = isinstance(selected, dict) and selected.get("policy") == datapacks.ORDER_POLICY
    if (not isinstance(selected, dict) or set(selected) != fields | ({"orderInput"} if ordered else set())
            or selected["policy"] not in {datapacks.POLICY, datapacks.ORDER_POLICY}
            or selected["agent"] != datapacks.AGENT or selected["configuration"] != datapacks.CONFIG
            or any(selected[key] != info[key] for key in ("runId", "profileId", "slot", "snapshotId"))
            or type(selected["slot"]) is not int
            or selected["runtimeConsumption"] != "unconfirmed" or selected["discovery"] != "outside-revision"
            or selected["order"] != "outside-revision"
            or not isinstance(selected["files"], list) or not 1 <= len(selected["files"]) <= packs.MAX_SELECTED):
        raise route._error()
    names = [f"{datapacks.DIRECTORY}/{index:04d}.zip" for index in range(len(selected["files"]))]
    if selected["files"] != names or {name for name, row in rows.items() if row["kind"] == "selected-paxi-zip"} != set(names):
        raise route._error()
    entries = tuple(rows[name] for name in names)
    if (any(row["kind"] != "selected-paxi-zip" or not row["sourcePath"].startswith("config/paxi/datapacks/")
            or not 0 < row["size"] <= packs.MAX_FILE_BYTES for row in entries)
            or sum(row["size"] for row in entries) > packs.MAX_TOTAL_BYTES
            or packs.validate_paths([row["sourcePath"] for row in entries]) != tuple(row["sourcePath"] for row in entries)):
        raise route._error()
    inputs = binding.directory / revisions.INPUTS
    files, parents, content = [], {}, {}

    def remember(name, row, maximum=None):
        path = run_manifest._inside(inputs, name)
        before = _fingerprint(path)
        if run_manifest._ordinary(path, private=True).st_size != row["size"]:
            raise route._error()
        if maximum is not None:
            raw, actual = route._bytes(path, maximum, budget=budget)
            if not route._hash_matches(actual, row) or _fingerprint(path) != before:
                raise route._error()
            content[name] = raw
        files.append((path, before))
        parents.update(route._parents(path))

    for name, source, kind, maximum, expected in (
            (datapacks.AGENT, datapacks.AGENT_SOURCE, "datapack-adapter", datapacks.MAX_AGENT, info["datapackAgentSha256"]),
            (datapacks.CONFIG, "generated/datapack-route.conf", "datapack-route-config", datapacks.MAX_CONFIG, info["datapackConfigSha256"])):
        row = rows.get(name)
        if (row is None or row["sourcePath"] != source or row["kind"] != kind
                or not 0 < row["size"] <= maximum or row["sha256"] != expected):
            raise route._error()
        remember(name, row, row["size"])
    root = Path(datapacks.__file__).absolute().parent.parent
    owned_files = (root / "launcher/execution_datapack_agent.json", root / datapacks.AGENT_SOURCE)
    owned_before = tuple((path, _fingerprint(path)) for path in owned_files)
    budget.take((2 if run_manifest._WINDOWS else 1) * (64 * 1024 + datapacks.MAX_AGENT + 2))
    if content[datapacks.AGENT] != datapacks._owned_agent():
        raise route._error()
    files.extend(owned_before)
    for path in owned_files:
        parents.update(route._parents(path))
    for name, pin in (("producer", datapacks.PAXI), ("dependency", datapacks.YUNG)):
        row = rows.get(selected[name]) if isinstance(selected[name], str) else None
        if (row is None or row["kind"] != "mod" or not re.fullmatch(r"m/[^/]+\.jar", row["path"])
                or row["sourcePath"] != "mods/" + row["path"][2:]
                or any(row[key] != pin[key] for key in ("size", "sha256", "sha512"))
                or selected[name + "Sha256"] != pin["sha256"]):
            raise route._error()
        remember(row["path"], row)
    libraries = []
    for source, digest in ((datapacks.SECURE, datapacks.SECURE_SHA256),
                           (datapacks.MODLAUNCHER, datapacks.MODLAUNCHER_SHA256)):
        matches = [row for row in rows.values() if row["sourcePath"] == source]
        if (len(matches) != 1 or matches[0]["kind"] != "library" or matches[0]["sha256"] != digest
                or not re.fullmatch(r"j/[0-9]{4}/" + re.escape(source.rsplit("/", 1)[1]), matches[0]["path"])):
            raise route._error()
        libraries.append(matches[0]["path"])
        remember(matches[0]["path"], matches[0])
    raw = content[datapacks.CONFIG]
    lines = raw.decode("ascii").split("\n")
    if len(lines) != 12 + len(entries) + ordered or not lines[5].startswith("instance="):
        raise route._error()
    encoded = lines[5].removeprefix("instance=")
    instance = Path(base64.b64decode(encoded, validate=True).decode("utf-8"))
    if (route.mods._encode(instance) != encoded or instance == binding.directory
            or instance.is_relative_to(binding.directory) or binding.directory.is_relative_to(instance)):
        raise route._error()
    expected = [datapacks.ORDER_FORMAT if ordered else datapacks.FORMAT,
                "run=" + info["runId"], "profile=" + info["profileId"], "slot=" + str(info["slot"]),
                "snapshot=" + info["snapshotId"], lines[5], "producer=" + route.mods._encode(inputs / selected["producer"]),
                "producer-sha256=" + selected["producerSha256"], "secure=" + route.mods._encode(inputs / libraries[0]),
                "modlauncher=" + route.mods._encode(inputs / libraries[1]), "count=" + str(len(entries))]
    for row in entries:
        expected.append("pack=" + base64.b64encode(row["sourcePath"].encode("utf-8")).decode("ascii")
                        + "|" + str(row["size"]) + "|" + row["sha256"])
        remember(row["path"], row)
    if ordered:
        order = selected["orderInput"]
        row = rows.get(datapacks.ORDER_INPUT)
        if (not isinstance(order, dict) or set(order) != {"path", "sourcePath", "scope", "size", "sha256", "sha512"}
                or row is None or row["kind"] != "selected-paxi-order-input"
                or order["scope"] != "selected-input-only" or order["sourcePath"] != datapacks.ORDER_SOURCE
                or order["path"] != datapacks.ORDER_INPUT or not 0 < row["size"] <= datapacks.MAX_ORDER_BYTES
                or any(order[key] != row[key] for key in ("path", "sourcePath", "size", "sha256", "sha512"))):
            raise route._error()
        expected.append("order=" + str(row["size"]) + "|" + row["sha256"])
        remember(row["path"], row)
    if raw != ("\n".join(expected) + "\n").encode("ascii"):
        raise route._error()
    result = _SelectedBinding(tuple(MappingProxyType(dict(row)) for row in entries), tuple(files), tuple(parents.items()))
    result.check()
    return result


def _report(binding, process, budget):
    raw = _report_bytes(binding.directory / route.REPORT, budget)
    value = revisions._json(raw)
    info = binding.info
    legacy = info["policy"] == route.LEGACY_POLICY
    fields = _REPORT_FIELDS if legacy else _REPORT_FIELDS | {"appliedResources"}
    if info["policy"] in _SERVER_POLICIES:
        fields |= {"serverConfig"}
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
        applied_fields = _APPLIED_FIELDS | ({"selectedInputs"} if info["policy"] in route.PROVENANCE_POLICIES else set())
        if info["policy"] == EFFECTIVE_POLICY:
            applied_fields.add("effectiveResources")
        if (not isinstance(resource, dict) or set(resource) != applied_fields
                or not isinstance(resource["status"], str) or resource["status"] not in _APPLIED_STATUSES
                or (resource["generation"] is not None if resource["status"] == "unavailable"
                    else type(resource["generation"]) is not int
                    or not 1 <= resource["generation"] <= MAX_SEQUENCE)
                or value["state"] != "open" and resource["status"] != "unavailable"):
            raise route._error()
    return value


def _selected_signature(report):
    if report["format"] not in {route._REPORT_FORMATS[policy] for policy in route.PROVENANCE_POLICIES}:
        return "unavailable", None
    resource = report["appliedResources"]
    value = resource["selectedInputs"]
    if not isinstance(value, dict) or set(value) != _SELECTED_FIELDS:
        return "invalid", None
    if value["status"] == "unavailable" and value["indices"] is None:
        return "unavailable", None
    indices = value["indices"]
    if (value["status"] != "observed" or resource["status"] != "applied"
            or not isinstance(indices, list) or len(indices) > MAX_MANAGER_INPUTS
            or any(type(index) is not int or not -1 <= index < packs.MAX_SELECTED for index in indices)):
        return "invalid", None
    return "observed", tuple(indices)


def _qualify_selected(binding, report, budget):
    signature = _selected_signature(report)
    if signature[0] != "observed":
        return None
    try:
        selected = binding.selected
        if selected is None:
            selected = _selected_binding(binding, budget)
            binding.selected = selected
        # A changed fingerprint is never silently adopted as a new baseline.
        # Transient read failures may recover the same immutable identities.
        selected.check()
        indices = signature[1]
        if any(index >= len(selected.rows) for index in indices):
            return None
        values = [None if index == -1 else {"ordinal": index,
                  **{key: selected.rows[index][key] for key in ("size", "sha256", "sha512")}}
                  for index in indices]
        digest = hashlib.sha256(revisions._canonical({"format": "BlockHarborRetainedManagerInputs/1",
            "revisionId": binding.revision_id, "snapshotId": binding.info["snapshotId"], "inputs": values})).hexdigest()
        return {"status": "observed", "verifiedCount": len({index for index in indices if index >= 0}),
                "unverifiedPackCount": indices.count(-1), "digest": digest}
    except lifecycle.OperationCancelled:
        raise
    except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError):
        return None


def _resources(report, selected=None, effective=None):
    # A legacy producer proves only the world state. It cannot inherit a
    # resource claim from another report, process or retained revision.
    resource = report.get("appliedResources", {"status": "unavailable", "generation": None})
    return {"status": resource["status"], "generation": resource["generation"],
            "selectedInputs": dict(selected) if selected is not None else _unavailable_inputs(),
            "effectiveResources": dict(effective) if effective is not None else run_effective_resources.unavailable()}


def _server_signature(report):
    """The optional consumer never grants authority through a legacy report."""
    if report["format"] not in {route._REPORT_FORMATS.get(policy) for policy in _SERVER_POLICIES}:
        return "unavailable", None, None
    value = report.get("serverConfig")
    if not isinstance(value, dict) or set(value) != {"status", "generation", "digest"}:
        return "invalid", None, None
    if value == _unavailable_server():
        return "unavailable", None, None
    if (report["state"] != "open" or value["status"] != "observed"
            or type(value["generation"]) is not int or not 1 <= value["generation"] <= MAX_SEQUENCE
            or not isinstance(value["digest"], str) or not _HASH.fullmatch(value["digest"])):
        return "invalid", None, None
    return "observed", value["generation"], value["digest"]


@dataclass
class _ServerBinding:
    files: tuple
    parents: tuple

    def check(self):
        route._check_parents(self.parents)
        if any(_fingerprint(path) != stamp for path, stamp in self.files):
            raise route._error()


def _server_binding(binding, budget):
    """Authenticate the optional FML consumer independently of world/resource proof."""
    row, info = binding.fml_row, binding.info
    from . import execution_mod_route as mods
    if (info["policy"] not in _SERVER_POLICIES or not isinstance(row, dict)
            or row["path"] != info["fmlLoader"] or row["sourcePath"] != mods.LOADER
            or row["kind"] != "library" or not 0 < row["size"] <= route.MAX_FML
            or row["sha256"] != info["fmlLoaderSha256"] or row["sha256"] != mods.LOADER_SHA256):
        raise route._error()
    path = run_manifest._inside(binding.directory / revisions.INPUTS, row["path"])
    before = _fingerprint(path)
    _, hashes = route._bytes(path, row["size"], budget=budget)
    if not route._hash_matches(hashes, row) or _fingerprint(path) != before:
        raise route._error()
    result = _ServerBinding(((path, before),), route._parents(path))
    result.check()
    return result


def _qualify_server(binding, report, budget):
    status, generation, digest = _server_signature(report)
    if status != "observed":
        return None
    try:
        if binding.server is None:
            binding.server = _server_binding(binding, budget)
        binding.server.check()
        public = hashlib.sha256(revisions._canonical({"format": "BlockHarborAcceptedServerConfig/1",
            "revisionId": binding.revision_id, "snapshotId": binding.info["snapshotId"],
            "worldSessionId": report["worldSessionId"], "generation": generation,
            "valuesDigest": digest})).hexdigest()
        return {"status": "observed", "generation": generation, "digest": public}
    except lifecycle.OperationCancelled:
        raise
    except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError):
        return None


def _effective_signature(report):
    if report["format"] != route._REPORT_FORMATS.get(EFFECTIVE_POLICY):
        return "unavailable", None, None
    resource = report.get("appliedResources")
    if not isinstance(resource, dict) or resource.get("status") != "applied":
        return "unavailable", None, None
    value = resource.get("effectiveResources")
    signature = run_effective_resources.signature(value)
    if report["state"] != "open" or signature[0] == "invalid":
        return "invalid", None, None
    if signature[0] == "unavailable":
        return "unavailable", None, None
    # Include every count/state in generation history, not only the file hash.
    fingerprint = hashlib.sha256(revisions._canonical(value)).hexdigest()
    return "observed", resource["generation"], fingerprint


def _qualify_effective(binding, report, budget):
    if _effective_signature(report)[0] != "observed":
        return None
    try:
        value = report["appliedResources"]["effectiveResources"]
        binding.effective = run_effective_resources.read(binding.directory, value, budget, binding.effective)
        return run_effective_resources.project(value, revision_id=binding.revision_id,
            snapshot_id=binding.info["snapshotId"], world_session_id=report["worldSessionId"],
            generation=report["appliedResources"]["generation"])
    except lifecycle.OperationCancelled:
        raise
    except _BudgetExceeded:
        return _EFFECTIVE_DEFERRED
    except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError):
        # A later applied generation may publish the same content again. It
        # must revalidate fresh handles instead of reusing a broken cache.
        binding.effective = None
        return None


def _snapshot(binding, budget):
    if binding.snapshot is not None:
        path, stamp = binding.snapshot_file
        if _fingerprint(path) != stamp:
            raise route._error()
        return binding.snapshot
    root = binding.directory.parent.parent
    # read_manifest verifies the content-addressed identity and exact schema.
    path = run_manifest.storage_directory(root) / "manifests" / (binding.info["snapshotId"] + ".json")
    before = _fingerprint(path)
    budget.take(run_manifest.MAX_MANIFEST + 1)
    value = run_manifest.read_manifest(root, binding.info["snapshotId"])
    if value["runtime"] != binding.revision["runtime"] or _fingerprint(path) != before:
        raise route._error()
    binding.snapshot, binding.snapshot_file = value, (path, before)
    return value


def _execution_evidence(binding, run):
    from . import execution_mod_route
    value = run.get("execution")
    base = {"status", "scope", "revisionId", "fileCount", "byteCount"}
    rows = binding.revision["files"]
    if (not isinstance(value, dict) or set(value) not in (base, base | {"initialConfig"})
            or value.get("status") != "isolated" or value.get("scope") != "classpath-java-mods"
            or value.get("revisionId") != binding.revision_id
            or type(value.get("fileCount")) is not int or value["fileCount"] != len(rows)
            or type(value.get("byteCount")) is not int or value["byteCount"] != sum(row["size"] for row in rows)
            or "initialConfig" in value and value["initialConfig"] != "neoforge-common-v1"
            or not execution_mod_route.confirmed(binding.directory)):
        return run_composition.unavailable_evidence("execution")
    return run_composition.Evidence(run_composition.COMPONENT_POLICIES["execution"], "observed", None,
                                   binding.revision_id, len(rows), len(rows), 0)


def _script_policy_evidence(binding, budget, execution):
    """An absent stock engine needs an exact retained declaration inventory."""
    from . import execution_script_policy as policy
    value = binding.revision.get("selectedScriptPolicy")
    fields = {"format", "policy", "status", "complete", "selectedCount", "routableCount", "engineCount", "unknownCount",
              "inventoryPolicy", "checkedArchives", "sourceInventoryDigest", "reasons"}
    if (not isinstance(value, dict) or set(value) != fields or value["format"] != policy.FORMAT
            or value["policy"] != policy.POLICY or value["complete"] is not False
            or value["status"] not in {"not-required", "partial"}
            or value["inventoryPolicy"] != "retained-stock-engine-declarations-v1"
            or any(type(value[key]) is not int or not 0 <= value[key] <= 131072
                   for key in ("selectedCount", "routableCount", "engineCount", "unknownCount", "checkedArchives"))
            or not isinstance(value["sourceInventoryDigest"], str) or not _HASH.fullmatch(value["sourceInventoryDigest"])
            or not isinstance(value["reasons"], list) or len(value["reasons"]) > 8
            or any(reason not in {"unsupported-script-path", "unsupported-script-engine", "script-inventory-unavailable",
                                  "additional-script-plugin", "script-consumer-unconfirmed"} for reason in value["reasons"])):
        return run_composition.unavailable_evidence("scripts")
    rows = sorted(({key: row[key] for key in ("path", "kind", "size", "sha256", "sha512")}
                   for row in binding.revision["files"] if row["kind"] in {"mod", "library"}), key=lambda row: row["path"])
    if (hashlib.sha256(run_manifest._canonical(rows)).hexdigest() != value["sourceInventoryDigest"]
            or value["checkedArchives"] < len(rows)
            or value["selectedCount"] != sum(row["kind"] == "script" for row in _snapshot(binding, budget)["files"])):
        return run_composition.unavailable_evidence("scripts")
    digest = hashlib.sha256(revisions._canonical(value)).hexdigest()
    if value["status"] == "not-required":
        if (execution.status != "observed" or value["selectedCount"] or value["engineCount"]
                or value["unknownCount"] or value["routableCount"] or value["reasons"]
                or binding.revision.get("selectedScriptInputs") is not None):
            return run_composition.unavailable_evidence("scripts")
        return run_composition.Evidence(policy.POLICY, "not-required", 1, digest, 0, 0, 0)
    required = max(1, value["selectedCount"] + value["engineCount"] + value["unknownCount"])
    return run_composition.Evidence(policy.POLICY, "partial", 1, digest, required, 0, required)


def _auxiliary_receipts(binding, report, run):
    """Keep auxiliary failures local to their own completeness component."""
    result = {"configs": None, "scripts": None}
    if binding.info["policy"] != EFFECTIVE_POLICY or report["state"] != "open":
        return result
    if "selectedConfigurationInputs" in binding.revision:
        try:
            from .execution_selected_configs import SelectedConfigReader
            if binding.config_reader is None:
                binding.config_reader = SelectedConfigReader(binding.directory, binding.revision, pid=run["process"]["pid"])
            result["configs"] = binding.config_reader.read(report["worldSessionId"], now=time.monotonic())
        except lifecycle.OperationCancelled:
            raise
        except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError):
            pass
    if "selectedScriptInputs" in binding.revision:
        try:
            from . import execution_script_route
            if binding.script_reader is None:
                binding.script_reader = execution_script_route.bind(binding.directory, revision=binding.revision,
                    revision_id=binding.revision_id, pid=run["process"]["pid"])
            if binding.script_reader is not None:
                result["scripts"] = binding.script_reader.poll(now=time.monotonic())
        except lifecycle.OperationCancelled:
            raise
        except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError):
            pass
    return result


def _auxiliary_unchanged(binding, values):
    result = dict(values)
    config = values.get("configs")
    if config is not None and (config.token is None or binding.config_reader.reread_token() != config.token):
        result["configs"] = None
    scripts = values.get("scripts")
    if scripts is not None and not binding.script_reader.unchanged(scripts.get("readToken")):
        result["scripts"] = None
    return result


def _config_evidence(value):
    if value is None or value.status == "unavailable":
        return run_composition.unavailable_evidence("sharedConfigs")
    # The five safe COMMON values require their own current accepted receipt;
    # the old M1h initial-config marker is deliberately not substituted here.
    common = getattr(value, "builtin_common_evidence", None)
    common_ok = (isinstance(common, dict) and set(common) == {"policy", "status", "generation", "digest",
                     "required_count", "observed_count", "unknown_count"}
                 and common["policy"] == "neoforge-common-accepted-values-v1"
                 and common["status"] == "observed" and isinstance(common["digest"], str) and _HASH.fullmatch(common["digest"])
                 and type(common["generation"]) is int and 1 <= common["generation"] <= MAX_SEQUENCE
                 and all(type(common[key]) is int for key in ("required_count", "observed_count", "unknown_count"))
                 and (common["required_count"], common["observed_count"], common["unknown_count"]) == (1, 1, 0))
    required = value.required_count + 1
    observed = value.observed_count + bool(common_ok)
    digest = hashlib.sha256(revisions._canonical({"policy": run_composition.COMPONENT_POLICIES["sharedConfigs"],
        "selected": value.digest, "common": {"digest": common["digest"], "generation": common["generation"]} if common_ok else None})).hexdigest()
    return run_composition.Evidence(run_composition.COMPONENT_POLICIES["sharedConfigs"],
        "observed" if required == observed else "partial", value.generation, digest,
        required, observed, required - observed)


def _script_evidence(value, policy_evidence, report):
    if value is None:
        return policy_evidence
    scopes = value["scopes"]
    # Scope-manager boundaries are counted alongside selected files. An engine
    # can discover zero files and still require proof of its server-world
    # association. Such a missing association cannot be hidden behind count 0.
    required = len(scopes) + value["unsupportedCount"]
    observed = 0
    semantic = {}
    world = value["worldBinding"]
    resources = report["appliedResources"]
    bound = (world["status"] == "applied" and world["worldSessionId"] == report["worldSessionId"]
             and resources["status"] == "applied" and world["resourceGeneration"] == resources["generation"]
             and world["serverGeneration"] == scopes["server"]["generation"])
    for name, scope in scopes.items():
        required += scope["selectedCount"] + scope["unknownCount"]
        actual = scope["status"] in {"observed", "partial"}
        accepted = min(scope["selectedCount"], scope["evaluatedCount"] + scope["ignoredCount"]) if actual else 0
        observed += accepted
        # Server evaluation is current only when the exact manager belongs to
        # the applied resource object of this still-open world generation.
        if actual and scope["status"] == "observed" and (name != "server" or bound):
            observed += 1
        semantic[name] = {key: scope[key] for key in ("status", "generation", "digest")}
    digest = hashlib.sha256(revisions._canonical({"policy": run_composition.COMPONENT_POLICIES["scripts"],
        "scopes": semantic, "unsupportedCount": value["unsupportedCount"], "worldBinding": world})).hexdigest()
    return run_composition.Evidence(run_composition.COMPONENT_POLICIES["scripts"],
        "observed" if required == observed else "partial",
        value["generation"], digest, required, observed, required - observed)


def _current_projection(binding, report, evidence, auxiliary):
    """Normalize only the private values whose M1 authority was just checked.

    Neither the public composition digest nor the revision's run-specific
    descriptors are content identity. Unknown normalization recipes lose only
    their component; they cannot make an incomplete observation exact.
    """
    comparison = run_current_comparison
    components = {}
    for name in run_composition.COMPONENTS:
        value = evidence.get(name, run_composition.unavailable_evidence(name))
        fingerprint = None
        status = value.status
        if status in {"observed", "not-required"}:
            try:
                if name == "execution":
                    fingerprint = comparison.execution_fingerprint(binding.revision)
                elif name == "sharedConfigs":
                    configs = auxiliary["configs"]
                    fingerprint = comparison.configs_fingerprint(
                        configs.digest, configs.builtin_common_evidence["digest"])
                elif name == "scripts":
                    if status == "not-required":
                        fingerprint = comparison.no_scripts_fingerprint(binding.revision["selectedScriptPolicy"])
                    else:
                        fingerprint = comparison.scripts_fingerprint(auxiliary["scripts"]["scopes"],
                            engine_recipe=binding.revision["selectedScriptInputs"])
                elif name == "serverConfig":
                    fingerprint = comparison.server_fingerprint(report["serverConfig"]["digest"])
                else:
                    fingerprint = binding.effective.content_digest
                    if fingerprint is None:
                        raise ValueError("No fully observed logical resource content")
            except lifecycle.OperationCancelled:
                raise
            except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
                status, fingerprint = "partial", None
        components[name] = comparison.Component(status, fingerprint)
    return comparison.Projection(components)


def _composition(binding, report, run, budget, *, server, effective, auxiliary, current=None):
    if report["state"] != "open" or binding.info["policy"] != EFFECTIVE_POLICY:
        return run_composition.unavailable()
    context = run_composition.Binding(binding.info["runId"], binding.info["profileId"], binding.info["slot"],
        binding.info["snapshotId"], binding.revision_id, report["worldSessionId"], report["sequence"],
        run["process"]["pid"], run["process"]["birth"])
    evidence = {"execution": _execution_evidence(binding, run)}
    evidence["sharedConfigs"] = _config_evidence(auxiliary.get("configs"))
    evidence["scripts"] = _script_evidence(auxiliary.get("scripts"),
        _script_policy_evidence(binding, budget, evidence["execution"]), report)
    if server is not None:
        raw = report["serverConfig"]
        evidence["serverConfig"] = run_composition.Evidence(run_composition.COMPONENT_POLICIES["serverConfig"],
            "observed", raw["generation"], raw["digest"], 5, 5, 0)
    if effective is not None:
        evidence["worldResources"] = effective[1]
    result = run_composition.assemble(context, evidence)
    if current is not None:
        current["projection"] = _current_projection(binding, report, evidence, auxiliary)
    return result


@dataclass(frozen=True)
class _CurrentObservation:
    """Request-local comparison evidence; never a durable copy capability."""
    key: tuple
    binding: _Binding
    run: dict
    owner: dict
    report: dict
    auxiliary: dict
    projection: object


def _consistent_report(first, second):
    """A newer heartbeat may advance time, never silently change this vector."""
    return (second["sequence"] >= first["sequence"]
            and {key: value for key, value in first.items() if key != "sequence"}
            == {key: value for key, value in second.items() if key != "sequence"})


def _same_generation_effective_change(first, second):
    """Two authenticated /5 reads cannot replace one applied catalog's proof."""
    before, after = first["appliedResources"], second["appliedResources"]
    return (first["state"] == second["state"] == "open"
            and first["worldSessionId"] == second["worldSessionId"]
            and before["status"] == after["status"] == "applied"
            and before["generation"] == after["generation"]
            and before["effectiveResources"] != after["effectiveResources"])


def _payload(report):
    resource = _resources(report)
    return (report["state"], report["worldSessionId"], resource["status"], resource["generation"],
            _selected_signature(report))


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
class _ServerProgress:
    """Independent consumer generations; resource reloads confer no config authority."""
    world: str | None = None
    generation: int | None = None
    digest: str | None = None
    sequence: int | None = None
    signature: tuple | None = None
    tainted: bool = False
    confirmed: bool = False
    needs_baseline: bool = False
    baseline: int | None = None

    def invalidate_freshness(self):
        self.confirmed = False
        self.needs_baseline = True

    def _signature(self, report):
        return _server_signature(report)

    def accept(self, report, qualified, fresh):
        signature = self._signature(report)
        current = report["sequence"]
        if report["state"] != "open":
            # Closing the world cannot reset the old session's high-water mark.
            # Only a genuinely new world binding may start its own generations.
            if self.generation is not None:
                self.tainted = True
            self.confirmed = False
            self.sequence, self.signature = current, signature
            return None
        if report["worldSessionId"] != self.world:
            self.world = report["worldSessionId"]
            self.generation = self.digest = self.sequence = self.signature = None
            self.tainted = self.confirmed = self.needs_baseline = False
            self.baseline = None
        changed_sequence = (self.sequence is not None and (current < self.sequence
            or current == self.sequence and signature != self.signature))
        status, generation, digest = signature
        if status != "observed":
            if self.generation is not None:
                self.tainted = True
            self.confirmed = False
        elif self.generation is None or generation > self.generation:
            self.generation, self.digest = generation, digest
            self.tainted = False
            self.confirmed = False
            self.baseline = None
        elif generation < self.generation or digest != self.digest:
            self.tainted = True
        if changed_sequence:
            self.tainted = True
        self.sequence, self.signature = current, signature
        if status != "observed" or self.tainted:
            return None
        if qualified is None:
            self.invalidate_freshness()
            return None
        if self.needs_baseline:
            self.baseline = current
            self.confirmed = False
            self.needs_baseline = False
            return None
        if self.baseline is None:
            self.baseline, self.confirmed = current, fresh
        elif current > self.baseline:
            self.baseline, self.confirmed = current, True
        return qualified if fresh and self.confirmed else None


class _EffectiveProgress(_ServerProgress):
    """Catalog identity is terminal within its own applied resource generation."""

    def _signature(self, report):
        return _effective_signature(report)

    def accept(self, report, qualified, fresh):
        if qualified is _EFFECTIVE_DEFERRED:
            # A bounded cold read may be deferred to the next fair poll. Keep
            # real sequence/digest violations, but do not label a budget miss
            # as immutable-content corruption. Resumption needs fresh ticks.
            super().accept(report, None, fresh)
            return None
        result = super().accept(report, qualified, fresh)
        resource = report.get("appliedResources")
        if (report["state"] == "open" and isinstance(resource, dict)
                and resource.get("status") == "applied" and qualified is None):
            generation = resource.get("generation")
            if type(generation) is int and 1 <= generation <= MAX_SEQUENCE:
                if self.generation is None or generation > self.generation:
                    self.generation, self.digest = generation, None
                # Missing or inconsistent immutable catalog bytes cannot be
                # repaired into the already-applied generation's old proof.
                self.tainted, self.confirmed, self.needs_baseline = True, False, False
        return result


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
    selected_proof: tuple | None = None
    selected_invalid: bool = False
    selected_degraded: bool = False
    selected_sequence: int | None = None
    selected_confirmed: bool = False
    selected_needs_baseline: bool = False
    server_progress: _ServerProgress = field(default_factory=_ServerProgress)
    effective_progress: _EffectiveProgress = field(default_factory=_EffectiveProgress)

    def __post_init__(self):
        self._advance_resources(self.payload)

    def invalidate_freshness(self):
        # A failed read is not evidence that the process or immutable binding
        # changed. Keep sequence taint and terminal resource history while
        # requiring a new baseline plus later progress before another claim.
        self.confirmed = False
        self.needs_baseline = True
        self.selected_confirmed = False
        self.selected_needs_baseline = True
        self.server_progress.invalidate_freshness()
        self.effective_progress.invalidate_freshness()

    def _reset_selected(self):
        self.selected_proof = self.selected_sequence = None
        self.selected_invalid = self.selected_degraded = self.selected_confirmed = False
        self.selected_needs_baseline = False

    def _advance_selected(self, signature):
        if self.selected_proof is None:
            self.selected_proof = signature
        elif signature[0] == "unavailable":
            if self.selected_proof[0] == "observed":
                self.selected_degraded = True
        elif signature != self.selected_proof or self.selected_degraded:
            self.selected_invalid = True
        if signature[0] == "invalid":
            self.selected_invalid = True

    def _advance_resources(self, payload):
        state, world, status, generation, selected = payload
        if state != "open":
            return True
        if world != self.resource_world:
            self.resource_world = world
            self.resource_generation = self.resource_status = None
            self._reset_selected()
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
        if generation != self.resource_generation:
            self._reset_selected()
        self.resource_generation, self.resource_status = generation, status
        if status == "applied":
            self._advance_selected(selected)
        return True

    def accept(self, report, now):
        current = report["sequence"]
        payload = _payload(report)
        if current < self.sequence or current == self.sequence and payload[:4] != self.payload[:4]:
            self.invalid = True
        if current == self.sequence and payload[4] != self.payload[4]:
            self.selected_invalid = True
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
            self.selected_confirmed = False
            self.selected_needs_baseline = True
            self.server_progress.invalidate_freshness()
            self.effective_progress.invalidate_freshness()
            return False
        if current > self.sequence:
            self.sequence, self.payload, self.advanced, self.confirmed = current, payload, now, True
        return self.confirmed and 0 <= now - self.advanced <= TTL_SECONDS

    def selected(self, report, qualified, fresh):
        if (self.selected_invalid or self.selected_degraded
                or _selected_signature(report)[0] != "observed"):
            return None
        current = report["sequence"]
        if qualified is None:
            self.selected_confirmed = False
            self.selected_needs_baseline = True
            return None
        if self.selected_needs_baseline:
            self.selected_sequence = current
            self.selected_confirmed = False
            self.selected_needs_baseline = False
            return None
        if self.selected_sequence is None:
            self.selected_sequence, self.selected_confirmed = current, fresh
        elif current > self.selected_sequence:
            self.selected_sequence, self.selected_confirmed = current, True
        return qualified if fresh and self.selected_confirmed else None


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

    def source_for_room(self, active_runs, run_id, snapshot_id):
        """Return one fresh local row after rechecking the entire inventory.

        This is local authority for an explicit exchange grant, not a portable
        comparison or permission to read files. Keep every run in the ordinary
        poll so other worlds retain their freshness/revocation history. A row
        read early in that poll must still be fresh when this method returns.
        Private projections remain inside this service.
        """
        if (not isinstance(run_id, str) or not _ID.fullmatch(run_id)
                or not isinstance(snapshot_id, str) or not _HASH.fullmatch(snapshot_id)):
            raise route._error()
        with self._lock:
            lifecycle.check()
            selected = {run_id: None}
            state = self._state(active_runs, current=selected)
            if not isinstance(active_runs, (list, tuple)) or len(active_runs) > MAX_RUNS:
                raise route._error()
            matches = [run for run in active_runs if isinstance(run, dict) and run.get("runId") == run_id]
            rows = [row for row in state["items"] if row.get("runId") == run_id]
            observation = selected[run_id]
            if (len(matches) != 1 or len(rows) != 1 or observation is None
                    or rows[0].get("state") != "open" or rows[0].get("snapshotId") != snapshot_id
                    or self._recheck_current(observation, _Budget()) is None):
                raise route._error()
            progress = self._progress.get(observation.key)
            if (progress is None or not progress.confirmed or progress.needs_baseline
                    or not 0 <= time.monotonic() - progress.advanced <= TTL_SECONDS
                    or leases._probe(observation.run["process"]) != "alive"):
                self._invalidate_freshness(observation.key)
                raise route._error()
            lifecycle.check()
            return copy.deepcopy(rows[0])

    def compare(self, active_runs, required_run_id, candidate_run_id):
        """One read-only comparison of two current, locally owned game runs.

        Keep the whole coordinator inventory: a request for two runs must not
        prune another run's freshness or terminal-revocation history. Private
        projections exist for this request only and grant no file access.
        """
        if any(not isinstance(value, str) or not _ID.fullmatch(value)
               for value in (required_run_id, candidate_run_id)):
            raise ValueError("Для сравнения нужны идентификаторы двух игровых запусков.")
        unavailable = run_current_comparison.Projection({name: run_current_comparison.Component("unavailable")
                                                         for name in run_composition.COMPONENTS})
        with self._lock:
            selected = dict.fromkeys((required_run_id, candidate_run_id))
            self._state(active_runs, current=selected)
            if not isinstance(active_runs, (list, tuple)) or len(active_runs) > MAX_RUNS:
                return run_current_comparison.compare(unavailable, unavailable)
            budget = _Budget()
            projections = {}
            for run_id, observation in selected.items():
                # Ambiguous run IDs across profiles/slots cannot be resolved
                # by whichever row happened to be visited last.
                matches = [run for run in active_runs if isinstance(run, dict) and run.get("runId") == run_id]
                if len(matches) != 1:
                    projections[run_id] = unavailable
                    continue
                projections[run_id] = self._recheck_current(observation, budget) or unavailable
            # Checking the other row must not extend an expired first lease.
            now = time.monotonic()
            for run_id, observation in selected.items():
                if observation is None or projections.get(run_id) is unavailable:
                    continue
                progress = self._progress.get(observation.key)
                if (progress is None or not progress.confirmed or progress.needs_baseline
                        or not 0 <= now - progress.advanced <= TTL_SECONDS
                        or leases._probe(observation.run["process"]) != "alive"):
                    self._invalidate_freshness(observation.key)
                    projections[run_id] = unavailable
            return run_current_comparison.compare(projections[required_run_id], projections[candidate_run_id])

    def _recheck_current(self, observation, budget):
        if not isinstance(observation, _CurrentObservation):
            return None
        binding, key = observation.binding, observation.key
        try:
            progress = self._progress.get(key)
            if self._bindings.get(key) is not binding or progress is None:
                raise route._error()
            binding.check()
            latest = _report(binding, observation.run["process"], budget)
            if not _consistent_report(observation.report, latest):
                if _same_generation_effective_change(observation.report, latest):
                    progress.effective_progress.accept(latest, None, False)
                raise route._error()
            if not progress.accept(latest, time.monotonic()):
                raise route._error()
            auxiliary = _auxiliary_unchanged(binding, observation.auxiliary)
            if any(observation.auxiliary.get(name) is not None and auxiliary.get(name) is None
                   for name in ("configs", "scripts")):
                raise route._error()
            if binding.effective is not None:
                binding.effective.check()
            if binding.server is not None:
                binding.server.check()
            binding.check()
            if (_owner(binding.directory, budget) != observation.owner
                    or leases._probe(observation.run["process"]) != "alive"):
                raise route._error()
            return observation.projection
        except lifecycle.OperationCancelled:
            raise
        except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError):
            self._invalidate_freshness(key)
            return None

    def _state(self, active_runs, *, current=None):
        result = {"format": FORMAT, "items": []}
        if not isinstance(active_runs, (list, tuple)) or len(active_runs) > MAX_RUNS:
            self._bindings.clear()
            self._invalidate_freshness()
            return result
        runs, duplicate, uncertain = {}, set(), set()
        for value in active_runs:
            try:
                run = _run(value)
                key = _short_key(run)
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
                    and key[:3] in duplicate | uncertain]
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
                        "appliedResources": {"status": "unavailable", "generation": None,
                                             "selectedInputs": _unavailable_inputs(),
                                             "effectiveResources": run_effective_resources.unavailable()},
                        "serverConfig": _unavailable_server(), "composition": run_composition.unavailable()}
                result["items"].append(item)
                report = _report(binding, run["process"], budget)
                qualified = _qualify_selected(binding, report, budget)
                qualified_server = _qualify_server(binding, report, budget)
                auxiliary = _auxiliary_receipts(binding, report, run)
                qualified_effective = _qualify_effective(binding, report, budget)
                # Optional catalogs and independently ticking consumers can
                # take longer on first read. Do not mix their generations
                # with a world that changed while the bytes were checked.
                inconsistent = None
                if info["policy"] == EFFECTIVE_POLICY:
                    latest = _report(binding, run["process"], budget)
                    if not _consistent_report(report, latest):
                        inconsistent = latest
                    else:
                        report = latest
                        auxiliary = _auxiliary_unchanged(binding, auxiliary)
                binding.check()
                if _owner(directory, budget) != owner or leases._probe(run["process"]) != "alive":
                    raise route._error()
                now = time.monotonic()
                if inconsistent is not None:
                    if _same_generation_effective_change(report, inconsistent):
                        # The second read may be the first sight of a manager
                        # revocation. Keep that terminal history even though
                        # this inconsistent poll cannot publish any evidence.
                        # A newer applied generation/world remains a normal
                        # freshness fence, not immutable-content corruption.
                        progress = self._progress.get(key)
                        if progress is None or progress.revision_id != binding.revision_id:
                            progress = _Progress(report["sequence"], _payload(report), now, now,
                                                 revision_id=binding.revision_id)
                            self._progress[key] = progress
                        progress.effective_progress.accept(inconsistent, None, False)
                    raise route._error()
                progress = self._progress.get(key)
                fresh = False
                if progress is None or progress.revision_id != binding.revision_id:
                    progress = _Progress(report["sequence"], _payload(report), now, now, revision_id=binding.revision_id)
                    self._progress[key] = progress
                else:
                    fresh = progress.accept(report, now)
                selected = progress.selected(report, qualified, fresh)
                server = progress.server_progress.accept(report, qualified_server, fresh)
                effective = progress.effective_progress.accept(report, qualified_effective, fresh)
                if fresh:
                    item.update(state=report["state"], worldSessionId=report["worldSessionId"],
                                appliedResources=_resources(report, selected, effective[0] if effective is not None else None),
                                serverConfig=server if server is not None else _unavailable_server())
                    try:
                        captured = {} if current is not None and info["runId"] in current else None
                        options = {"current": captured} if captured is not None else {}
                        item["composition"] = _composition(binding, report, run, budget,
                            server=server, effective=effective, auxiliary=auxiliary, **options)
                        if captured is not None and "projection" in captured:
                            current[info["runId"]] = _CurrentObservation(key, binding, run, owner, report,
                                                                      auxiliary, captured["projection"])
                    except lifecycle.OperationCancelled:
                        raise
                    except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError):
                        item["composition"] = run_composition.unavailable()
            except lifecycle.OperationCancelled:
                raise
            except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError):
                # An unreadable/changed report must not leave a warm live claim.
                self._invalidate_freshness(key)
        result["items"].sort(key=lambda row: (row["profileId"], row["slot"], row["runId"]))
        return result
