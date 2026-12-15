"""Route explicitly selected stock KubeJS source reads to independent bytes.

Receipts describe successful stock discovery/evaluation generations. They do
not assert arbitrary script I/O, generated resource completeness or world
association. A world composition must qualify those independently.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
import hashlib
import math
import os
from pathlib import Path
import re
import secrets
import time

from . import execution_datapack_route as origins, execution_mod_route as mods
from . import execution_script_policy as policy, lifecycle, run_manifest

FORMAT = "BlockHarborSelectedScriptRoute/1"
RECEIPT_FORMAT = "BlockHarborSelectedScriptReceipt/1"
AGENT_FORMAT = "BlockHarborExecutionScriptAgent/1"
AGENT = "a/script-route.jar"
CONFIG = "a/script-route.conf"
RECEIPT = "script-route.receipt.json"
AGENT_SOURCE = "bundled/execution/blockharbor-script-route.jar"
MAX_AGENT = 512 * 1024
MAX_DESCRIPTOR = 65536
MAX_RECEIPT = 16384
TTL_SECONDS = 5.0


def _unsupported(assessment):
    return (assessment.unsupported_count + assessment.inventory["metadataFailures"]
            + assessment.inventory["additionalPlugins"]
            + sum(row["id"] != "kubejs" or row["sha256"] != policy.KUBEJS["sha256"] or row["nested"]
                  for row in assessment.inventory["engines"]))


def _error(text):
    return ValueError("Выбранные скрипты KubeJS: " + text)


def _owned_agent():
    from .execution_revision import _json
    root = Path(__file__).absolute().parent.parent
    raw, _ = mods._bytes(root / "launcher/execution_script_agent.json", 65536)
    value = _json(raw)
    if (not isinstance(value, dict)
            or set(value) != {"format", "javaRelease", "file", "size", "sha256", "sha512", "sourceSha256"}
            or value["format"] != AGENT_FORMAT or value["javaRelease"] != 21
            or type(value["javaRelease"]) is not int or value["file"] != AGENT_SOURCE
            or type(value["size"]) is not int or not 0 < value["size"] <= MAX_AGENT
            or not isinstance(value["sourceSha256"], dict) or not 0 < len(value["sourceSha256"]) <= 32
            or any(not isinstance(key, str) or len(key) > 240 or not isinstance(digest, str)
                   or not re.fullmatch(r"[a-f0-9]{64}", digest)
                   for key, digest in value["sourceSha256"].items())):
        raise _error("описание собственного адаптера повреждено.")
    data, hashes = mods._bytes(root / value["file"], MAX_AGENT)
    if any(hashes[key] != value[key] for key in ("size", "sha256", "sha512")):
        raise _error("собственный адаптер повреждён.")
    return data


@dataclass(frozen=True)
class ScriptPlan:
    inputs: Path = field(repr=False)
    capability: object = field(repr=False)
    assessment: policy.Assessment = field(repr=False)
    command: tuple = field(repr=False)
    config: bytes = field(repr=False)
    agent: bytes = field(repr=False)
    nonce: str
    world: dict | None = field(default=None, repr=False)

    @property
    def paths(self):
        return tuple(f"s/{index:04d}.script" for index in range(len(self.assessment.entries)))

    @property
    def file_count(self):
        return len(self.paths) + 2

    @property
    def byte_count(self):
        return sum(row["size"] for row in self.assessment.entries) + len(self.config) + len(self.agent)

    @property
    def manifest(self):
        return {"policy": policy.POLICY, "agent": AGENT, "configuration": CONFIG, "receipt": RECEIPT,
                "descriptorSha256": hashlib.sha256(self.config).hexdigest(), "nonce": self.nonce,
                "producer": self.assessment.producer["path"], "producerSha256": policy.KUBEJS["sha256"],
                "dependency": self.assessment.dependency["path"], "dependencySha256": policy.RHINO["sha256"],
                "runId": self.capability.run_id, "profileId": self.capability.profile_id,
                "slot": self.capability.slot, "snapshotId": self.capability.snapshot_id,
                "files": list(self.paths), "selectedCount": len(self.paths),
                "unsupportedCount": _unsupported(self.assessment),
                "worldAgent": self.world["path"] if self.world else None,
                "worldAgentSha256": self.world["sha256"] if self.world else None,
                "runtimeConsumption": "unconfirmed", "worldAssociation": "unconfirmed"}

    def copy(self):
        from .execution_revision import _path, _write
        self.capability.check_unchanged()
        rows = []
        for entry, name in zip(self.assessment.entries, self.paths):
            lifecycle.check()
            run_manifest.copy_verified_object(self.capability._root, entry, _path(self.inputs, name, create=True))
            rows.append({"path": name, "sourcePath": entry["path"], "kind": "selected-kubejs-script",
                         **{key: entry[key] for key in ("size", "sha256", "sha512")}})
        for name, source, kind, data in ((AGENT, AGENT_SOURCE, "script-adapter", self.agent),
                                       (CONFIG, "generated/script-route.conf", "script-route-config", self.config)):
            _write(_path(self.inputs, name, create=True), data)
            rows.append({"path": name, "sourcePath": source, "kind": kind, "size": len(data),
                         "sha256": hashlib.sha256(data).hexdigest(), "sha512": hashlib.sha512(data).hexdigest()})
        self.capability.check_unchanged()
        return rows


def plan(capability, inputs, command, rows, *, assessment=None):
    from . import execution_lifecycle
    from .execution_revision import UnsupportedExecutionRevision, _windows_file
    inputs = Path(inputs).absolute()
    assessment = policy.assess(capability, inputs, rows) if assessment is None else assessment
    if not isinstance(assessment, policy.Assessment):
        raise _error("не подтверждена проверка выбранных скриптов.")
    if (any(entry not in capability.manifest["files"] for entry in assessment.entries)
            or assessment.selected_count != sum(entry["kind"] == "script" for entry in capability.manifest["files"])
            or assessment.inventory["sourceInventoryDigest"] != policy.inventory_digest(rows)):
        raise _error("выбранный скрипт относится к другому снимку.")
    if not assessment.supported:
        return None
    # Even zero selected entries installs discovery observation for the exact
    # known engine; unselected real scripts cannot disappear behind a count 0.
    if (inputs.name != "inputs" or inputs.parent.parent != capability._root / execution_lifecycle.DIRECTORY):
        raise _error("папка ревизии относится к другому владельцу.")
    owner = execution_lifecycle._read(inputs.parent)
    if (owner["runId"], owner["profile"], owner["slot"]) != (capability.run_id, capability.profile_id, capability.slot):
        raise _error("описание относится к другому запуску.")
    libraries = []
    for source, digest in ((origins.SECURE, origins.SECURE_SHA256), (origins.MODLAUNCHER, origins.MODLAUNCHER_SHA256)):
        matches = [row for row in rows if row["sourcePath"] == source]
        if (len(matches) != 1 or matches[0]["sha256"] != digest
                or not re.fullmatch(r"j/[0-9]{4}/" + re.escape(source.rsplit("/", 1)[1]), matches[0]["path"])):
            return None
        libraries.append(matches[0]["path"])
    if os.path.lexists(inputs.parent / RECEIPT):
        raise _error("подтверждение уже существует.")
    worlds = [row for row in rows if row["path"] == "a/world-observer.jar"]
    if len(worlds) > 1:
        raise _error("наблюдатель мира неоднозначен.")
    world = worlds[0] if worlds else None
    names = (AGENT, CONFIG, *(f"s/{index:04d}.script" for index in range(len(assessment.entries))))
    try:
        for name in names:
            _windows_file(inputs / name)
        for row in assessment.entries:
            _windows_file(capability.instance / row["path"])
        _windows_file(inputs.parent / RECEIPT)
        _windows_file(inputs.parent / (RECEIPT + "." + "a" * 16 + ".tmp"))
    except UnsupportedExecutionRevision:
        return None
    nonce = secrets.token_hex(16)
    lines = [FORMAT, "run=" + capability.run_id, "profile=" + capability.profile_id,
             "slot=" + str(capability.slot), "snapshot=" + capability.snapshot_id, "nonce=" + nonce,
             "instance=" + mods._encode(capability.instance),
             "producer=" + mods._encode(inputs / assessment.producer["path"]),
             "dependency=" + mods._encode(inputs / assessment.dependency["path"]),
             "secure=" + mods._encode(inputs / libraries[0]), "modlauncher=" + mods._encode(inputs / libraries[1]),
             "world=" + (mods._encode(inputs / world["path"]) if world else "-"),
             "world-sha256=" + (world["sha256"] if world else "-"),
             "unsupported=" + str(_unsupported(assessment)),
             "count=" + str(len(assessment.entries))]
    lines.extend("script=" + base64.b64encode(row["path"].encode()).decode("ascii")
                 + "|" + str(row["size"]) + "|" + row["sha256"] for row in assessment.entries)
    config = ("\n".join(lines) + "\n").encode("ascii")
    if len(config) > MAX_DESCRIPTOR:
        raise _error("описание превышает допустимый размер.")
    native = mods.native_root(inputs)
    if native is None or "=" in str(native / AGENT):
        raise _error("путь адаптера не поддерживается.")
    agent = _owned_agent()
    routed = (command[0], "-javaagent:" + str(native / AGENT) + "=v1:" + mods._encode(inputs / CONFIG), *command[1:])
    return ScriptPlan(inputs, capability, assessment, routed, config, agent, nonce, world)


def receipt(directory, *, revision, pid):
    """Strict private event receipt; callers must retain their live process lease.

    The returned fingerprint is content-only for the declared stock script
    policy. It is not exposed publicly and is not world association authority.
    """
    from .execution_revision import _json
    directory = Path(directory)
    info = revision.get("selectedScriptInputs") if isinstance(revision, dict) else None
    if not isinstance(info, dict) or info.get("policy") != policy.POLICY:
        return None
    try:
        if (info.get("agent") != AGENT or info.get("configuration") != CONFIG or info.get("receipt") != RECEIPT
                or info.get("runtimeConsumption") != "unconfirmed" or info.get("worldAssociation") != "unconfirmed"):
            return None
        raw, hashes = mods._bytes(directory / "inputs" / CONFIG, MAX_DESCRIPTOR)
        if hashes["sha256"] != info.get("descriptorSha256"):
            return None
        rows = [row for row in revision.get("files", []) if row.get("path") == CONFIG]
        if len(rows) != 1 or any(rows[0].get(key) != hashes[key] for key in ("size", "sha256", "sha512")):
            return None
        data, _ = _atomic_receipt(directory / RECEIPT)
        value = _json(data)
        expected = {"format", "policy", "descriptorSha256", "runId", "profileId", "slot", "snapshotId", "nonce",
                    "pid", "sequence", "generation", "unsupportedCount", "scopes", "worldBinding"}
        if not isinstance(value, dict) or set(value) != expected or value["format"] != RECEIPT_FORMAT or value["policy"] != policy.POLICY:
            return None
        if any(value[key] != info.get(key) for key in ("descriptorSha256", "runId", "profileId", "slot", "snapshotId", "nonce")):
            return None
        if type(pid) is not int or value["pid"] != pid or type(value["pid"]) is not int or pid <= 0:
            return None
        if type(value["sequence"]) is not int or not 1 <= value["sequence"] <= 2**53 - 1:
            return None
        if type(value["generation"]) is not int or not 0 <= value["generation"] <= 2**53 - 1:
            return None
        if type(value["unsupportedCount"]) is not int or not 0 <= value["unsupportedCount"] <= 4096:
            return None
        if value["unsupportedCount"] != info.get("unsupportedCount"):
            return None
        if not isinstance(value["scopes"], dict) or set(value["scopes"]) != set(policy.SCOPES):
            return None
        total = 0
        for name in policy.SCOPES:
            scope = value["scopes"][name]
            if not isinstance(scope, dict) or set(scope) != {"status", "generation", "selectedCount", "readCount", "evaluatedCount", "ignoredCount", "unknownCount", "failedCount", "digest"}:
                return None
            if scope["status"] not in {"pending", "observed", "partial", "unavailable"}:
                return None
            for key in ("generation", "selectedCount", "readCount", "evaluatedCount", "ignoredCount", "unknownCount", "failedCount"):
                if type(scope[key]) is not int or not 0 <= scope[key] <= (2**53 - 1 if key == "generation" else 4096):
                    return None
            total += scope["selectedCount"]
            if scope["status"] in {"observed", "partial"}:
                if (scope["generation"] < 1 or not isinstance(scope["digest"], str)
                        or not re.fullmatch(r"[a-f0-9]{64}", scope["digest"])):
                    return None
            elif scope["digest"] is not None:
                return None
            if scope["status"] == "observed" and (scope["unknownCount"] or scope["failedCount"]
                    or scope["readCount"] != scope["selectedCount"]
                    or scope["evaluatedCount"] + scope["ignoredCount"] != scope["readCount"]):
                return None
        if total != info.get("selectedCount"):
            return None
        world = value["worldBinding"]
        if (not isinstance(world, dict) or set(world) != {"status", "worldSessionId", "resourceGeneration", "serverGeneration"}
                or world["status"] not in {"unavailable", "applied"}):
            return None
        if world["status"] == "unavailable":
            if any(world[key] is not None for key in ("worldSessionId", "resourceGeneration", "serverGeneration")):
                return None
        elif (info.get("worldAgent") != "a/world-observer.jar"
              or not isinstance(world["worldSessionId"], str) or not re.fullmatch(r"[a-f0-9]{32}", world["worldSessionId"])
              or any(type(world[key]) is not int or not 1 <= world[key] <= 2**53 - 1 for key in ("resourceGeneration", "serverGeneration"))
              or value["scopes"]["server"]["status"] != "observed"
              or value["scopes"]["server"]["generation"] != world["serverGeneration"]):
            return None
        return value
    except (OSError, ValueError, UnicodeError, KeyError, TypeError):
        return None


def _atomic_receipt(path):
    from . import sessions
    before = run_manifest._ordinary(path, private=True)
    if not 0 < before.st_size <= MAX_RECEIPT:
        raise _error("подтверждение скриптов превышает лимит.")
    with sessions._record_reader(path) as stream:
        opened = os.fstat(stream.fileno())
        if (run_manifest._stamp(opened, cross_api=True) != run_manifest._stamp(before, cross_api=True)
                or not 0 < opened.st_size <= MAX_RECEIPT):
            raise _error("подтверждение скриптов изменилось при открытии.")
        data = stream.read(MAX_RECEIPT + 1)
        after = os.fstat(stream.fileno())
    if (len(data) != opened.st_size or run_manifest._stamp(opened, cross_api=True)
            != run_manifest._stamp(after, cross_api=True)):
        raise _error("подтверждение скриптов изменилось при чтении.")
    return data, (hashlib.sha256(data).hexdigest(), run_manifest._stamp(after, cross_api=True))


def _fingerprint(path):
    from . import execution_mods
    return execution_mods._source_stamp(path, run_manifest._ordinary(path, private=True))


@dataclass
class ScriptBinding:
    directory: Path
    revision: dict = field(repr=False)
    revision_id: str
    pid: int
    immutable: tuple = field(repr=False)
    _previous: dict | None = field(default=None, repr=False)
    _last_advance: float | None = field(default=None, repr=False)
    _baseline: bool = field(default=True, repr=False)
    _tainted_generation: int = field(default=-1, repr=False)
    _broken: bool = field(default=False, repr=False)
    _scope_max: dict = field(default_factory=dict, repr=False)
    _scope_taint: dict = field(default_factory=dict, repr=False)
    _scope_values: dict = field(default_factory=dict, repr=False)

    def _static(self):
        if self._broken:
            return False
        try:
            if any(_fingerprint(path) != stamp for path, stamp in self.immutable):
                self._broken = True
                return False
            return True
        except (OSError, ValueError):
            return False

    def poll(self, *, now=None):
        now = time.monotonic() if now is None else now
        if type(now) not in {int, float} or not math.isfinite(now) or not self._static():
            return None
        if self._last_advance is not None and now < self._last_advance:
            self._baseline = True
            return None
        try:
            before, token = _atomic_receipt(self.directory / RECEIPT)
            value = receipt(self.directory, revision=self.revision, pid=self.pid)
            after, after_token = _atomic_receipt(self.directory / RECEIPT)
            if value is None or before != after or token != after_token:
                self._baseline = True
                return None
        except (OSError, ValueError):
            self._baseline = True
            return None
        previous = self._previous
        signature = {key: value[key] for key in ("generation", "unsupportedCount", "scopes", "worldBinding")}
        for name, scope in value["scopes"].items():
            high = self._scope_max.get(name, -1)
            saved = self._scope_values.get(name)
            generation = scope["generation"]
            if generation < high or generation == high and saved is not None and saved != scope and saved["status"] != "pending":
                self._scope_taint[name] = max(high, self._scope_taint.get(name, -1))
            if generation >= high:
                self._scope_max[name] = generation
                self._scope_values[name] = scope
        if previous is not None:
            old_signature = {key: previous[key] for key in signature}
            if value["sequence"] < previous["sequence"] or value["generation"] < previous["generation"]:
                self._broken = True
                return None
            changed_without_generation = value["generation"] == previous["generation"] and signature != old_signature
            changed_without_sequence = value["sequence"] == previous["sequence"] and value != previous
            per_scope_regression = any(value["scopes"][name]["generation"] < previous["scopes"][name]["generation"]
                                       for name in policy.SCOPES)
            stale_scope_rewrite = any(value["scopes"][name]["generation"] == previous["scopes"][name]["generation"]
                                     and value["scopes"][name] != previous["scopes"][name]
                                     and previous["scopes"][name]["status"] in {"observed", "partial", "unavailable"}
                                     for name in policy.SCOPES)
            if changed_without_generation or changed_without_sequence or per_scope_regression or stale_scope_rewrite:
                self._tainted_generation = max(self._tainted_generation, value["generation"])
            if value["sequence"] > previous["sequence"]:
                self._last_advance = float(now)
                if self._baseline:
                    self._baseline = False
            elif self._last_advance is None or now - self._last_advance > TTL_SECONDS:
                self._baseline = True
        self._previous = value
        if previous is None:
            self._baseline = True
            self._last_advance = float(now)
            return None
        if (self._baseline or value["generation"] <= self._tainted_generation or not self._static()
                or any(value["scopes"][name]["generation"] <= generation for name, generation in self._scope_taint.items())):
            return None
        result = dict(value)
        result["readToken"] = token
        return result

    def unchanged(self, token):
        # A long sibling catalog read may outlive this heartbeat even when its
        # file bytes did not change. Reapply freshness at the final vector join.
        value = self.poll(now=time.monotonic())
        return value is not None and value["readToken"] == token


def bind(directory, *, revision, revision_id, pid):
    """Authenticate immutable source authority once for one existing child lease."""
    from .execution_revision import _canonical
    directory = Path(directory).absolute()
    if (not isinstance(revision, dict) or type(pid) is not int or pid <= 0
            or hashlib.sha256(_canonical(revision)).hexdigest() != revision_id):
        return None
    info = revision.get("selectedScriptInputs")
    if not isinstance(info, dict) or info.get("policy") != policy.POLICY:
        return None
    try:
        expected = {"policy", "agent", "configuration", "receipt", "descriptorSha256", "nonce", "producer",
                    "producerSha256", "dependency", "dependencySha256", "runId", "profileId", "slot", "snapshotId",
                    "files", "selectedCount", "unsupportedCount", "runtimeConsumption", "worldAssociation", "worldAgent", "worldAgentSha256"}
        if (set(info) != expected or info["agent"] != AGENT or info["configuration"] != CONFIG or info["receipt"] != RECEIPT
                or info["producerSha256"] != policy.KUBEJS["sha256"] or info["dependencySha256"] != policy.RHINO["sha256"]
                or type(info["selectedCount"]) is not int or not 0 <= info["selectedCount"] <= policy.MAX_FILES
                or info["files"] != [f"s/{i:04d}.script" for i in range(info["selectedCount"])]
                or info["worldAgent"] not in {None, "a/world-observer.jar"}
                or (info["worldAgent"] is None) != (info["worldAgentSha256"] is None)
                or info["worldAgentSha256"] is not None and not re.fullmatch(r"[a-f0-9]{64}", info["worldAgentSha256"])
                or not re.fullmatch(r"[a-f0-9]{32}", info["nonce"])):
            return None
        files = revision["files"]
        by_path = {row["path"]: row for row in files}
        if len(by_path) != len(files):
            return None
        names = [AGENT, CONFIG, info["producer"], info["dependency"], *info["files"]]
        libraries = []
        for source, digest in ((origins.SECURE, origins.SECURE_SHA256), (origins.MODLAUNCHER, origins.MODLAUNCHER_SHA256)):
            matches = [row for row in files if row["sourcePath"] == source]
            if len(matches) != 1 or matches[0]["sha256"] != digest:
                return None
            libraries.append(matches[0]["path"])
        names += libraries
        if info["worldAgent"] is not None:
            if by_path[info["worldAgent"]]["sha256"] != info["worldAgentSha256"]:
                return None
            names.append(info["worldAgent"])
        immutable = []
        for name in names:
            row = by_path[name]
            path = run_manifest._inside(directory / "inputs", name)
            before = _fingerprint(path)
            actual = run_manifest._read_file(path, maximum=row["size"], private=True)
            if any(actual[key] != row[key] for key in ("size", "sha256", "sha512")) or before != _fingerprint(path):
                return None
            immutable.append((path, before))
        if mods._bytes(directory / "inputs" / AGENT, MAX_AGENT)[0] != _owned_agent():
            return None
        for name, pin in ((info["producer"], policy.KUBEJS), (info["dependency"], policy.RHINO)):
            if any(by_path[name][key] != pin[key] for key in ("size", "sha256", "sha512")):
                return None
            if not name.startswith("m/") or len(name.split("/")) != 2 or by_path[name]["kind"] != "mod":
                return None
        raw, hashes = mods._bytes(directory / "inputs" / CONFIG, MAX_DESCRIPTOR)
        if hashes["sha256"] != info["descriptorSha256"]:
            return None
        lines = raw.decode("ascii").split("\n")
        if len(lines) != 16 + info["selectedCount"] or not lines[6].startswith("instance=") or lines[-1]:
            return None
        instance = Path(base64.b64decode(lines[6][9:], validate=True).decode("utf-8"))
        if not instance.is_absolute() or mods._encode(instance) != lines[6][9:]:
            return None
        expected_lines = [FORMAT, "run=" + info["runId"], "profile=" + info["profileId"], "slot=" + str(info["slot"]),
                          "snapshot=" + info["snapshotId"], "nonce=" + info["nonce"], "instance=" + mods._encode(instance),
                          "producer=" + mods._encode(directory / "inputs" / info["producer"]),
                          "dependency=" + mods._encode(directory / "inputs" / info["dependency"]),
                          "secure=" + mods._encode(directory / "inputs" / libraries[0]),
                          "modlauncher=" + mods._encode(directory / "inputs" / libraries[1]),
                          "world=" + (mods._encode(directory / "inputs" / info["worldAgent"]) if info["worldAgent"] else "-"),
                          "world-sha256=" + (info["worldAgentSha256"] or "-"),
                          "unsupported=" + str(info["unsupportedCount"]), "count=" + str(info["selectedCount"])]
        for name in info["files"]:
            row = by_path[name]
            if row["kind"] != "selected-kubejs-script" or policy.scope(row["sourcePath"]) is None or row["size"] > policy.MAX_FILE:
                return None
            expected_lines.append("script=" + base64.b64encode(row["sourcePath"].encode()).decode("ascii")
                                  + "|" + str(row["size"]) + "|" + row["sha256"])
        if raw != ("\n".join(expected_lines) + "\n").encode("ascii"):
            return None
        return ScriptBinding(directory, revision, revision_id, pid, tuple(immutable))
    except (OSError, ValueError, UnicodeError, KeyError, TypeError):
        return None
