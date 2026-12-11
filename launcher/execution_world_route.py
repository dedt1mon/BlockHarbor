"""Owned, narrowly pinned observer for one NeoForge client recipe.

The descriptor and startup agent are immutable revision inputs. The small
mutable report is a sibling of those inputs, owned by the existing process
lease. No world directory, account value or network endpoint enters this
protocol. Observation never changes snapshot coverage or launch authority.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import base64
import io
import os
from pathlib import Path
import re
import secrets
import zipfile

from . import execution_mod_route as mods, execution_neoforge, lifecycle, run_manifest

LEGACY_FORMAT = "BlockHarborExecutionWorld/1"
LEGACY_REPORT_FORMAT = "BlockHarborWorldObservation/1"
LEGACY_POLICY = "neoforge-local-world-v1"
RESOURCE_FORMAT = "BlockHarborExecutionWorld/2"
RESOURCE_REPORT_FORMAT = "BlockHarborWorldObservation/2"
RESOURCE_POLICY = "neoforge-local-world-v2"
PROVENANCE_FORMAT = "BlockHarborExecutionWorld/3"
PROVENANCE_REPORT_FORMAT = "BlockHarborWorldObservation/3"
PROVENANCE_POLICY = "neoforge-local-world-v3"
FORMAT = "BlockHarborExecutionWorld/4"
REPORT_FORMAT = "BlockHarborWorldObservation/4"
SERVER_CONFIG_POLICY = "neoforge-local-world-v4"
EFFECTIVE_FORMAT = "BlockHarborExecutionWorld/5"
EFFECTIVE_REPORT_FORMAT = "BlockHarborWorldObservation/5"
EFFECTIVE_POLICY = "neoforge-local-world-v5"
POLICY = EFFECTIVE_POLICY
SERVER_CONFIG_POLICIES = frozenset({SERVER_CONFIG_POLICY, EFFECTIVE_POLICY})
PROVENANCE_POLICIES = frozenset({PROVENANCE_POLICY, *SERVER_CONFIG_POLICIES})
_DESCRIPTOR_FORMATS = {LEGACY_POLICY: LEGACY_FORMAT, RESOURCE_POLICY: RESOURCE_FORMAT,
                       PROVENANCE_POLICY: PROVENANCE_FORMAT, SERVER_CONFIG_POLICY: FORMAT, EFFECTIVE_POLICY: EFFECTIVE_FORMAT}
_REPORT_FORMATS = {LEGACY_POLICY: LEGACY_REPORT_FORMAT, RESOURCE_POLICY: RESOURCE_REPORT_FORMAT,
                   PROVENANCE_POLICY: PROVENANCE_REPORT_FORMAT, SERVER_CONFIG_POLICY: REPORT_FORMAT, EFFECTIVE_POLICY: EFFECTIVE_REPORT_FORMAT}
AGENT = "a/world-observer.jar"
CONFIG = "a/world-observer.conf"
REPORT = "world-observation.json"
SOURCES = "a/resource-sources.conf"
SOURCES_SOURCE = "generated/resource-sources.conf"
MAX_SOURCES = 1024 * 1024
MAX_SOURCE_COUNT = 4096
MAX_SOURCE_ARCHIVE = 256 * 1024**2
AGENT_SOURCE = "bundled/execution/blockharbor-world-observer.jar"
CONFIG_SOURCE = "generated/world-observer.conf"
PRODUCER = "libraries/net/neoforged/neoforge/21.1.267/neoforge-21.1.267-universal.jar"
PRODUCER_SHA256 = "db3e0033ba1375f15f322b7a386a41f414441567e593d03e917080a427410121"
PRODUCER_SIZE = 3565541
PRODUCER_CLASS = "net/neoforged/neoforge/client/ClientHooks.class"
PRODUCER_CLASS_SHA256 = "a4f8d6145b6e98628a7ccccde23d9e09deb8ad785b627e4c68aa5f05e2bfab46"
CLIENT = "libraries/net/neoforged/neoforge/21.1.267/neoforge-21.1.267-client.jar"
CLIENT_SRG = "libraries/net/minecraft/client/1.21.1-20240808.144430/client-1.21.1-20240808.144430-srg.jar"
CLIENT_EXTRA = "libraries/net/minecraft/client/1.21.1-20240808.144430/client-1.21.1-20240808.144430-extra.jar"
MAX_AGENT = 512 * 1024
MAX_CONFIG = 32768
MAX_REPORT = 4096
MAX_CLIENT = 128 * 1024**2
MAX_CLASS = 512 * 1024
MAX_FML = 4 * 1024**2
_ID = re.compile(r"[a-f0-9]{32}\Z")
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_HASH512 = re.compile(r"[a-f0-9]{128}\Z")
_INFO_FIELDS = {"policy", "agent", "configuration", "report", "producer", "producerSha256",
                "producerClassSha256", "client", "clientSha256", "clientSrg", "clientSrgSha256",
                "clientExtra", "clientExtraSha256", "runId", "profileId",
                "slot", "snapshotId"}
_DATAPACK_FIELDS = {"datapackAgentSha256", "datapackConfigSha256"}
_SERVER_CONFIG_FIELDS = {"fmlLoader", "fmlLoaderSha256"}
_EFFECTIVE_FIELDS = {"resourceSources", "resourceSourcesSha256"}
_CLIENTS = (("client", "clientSha256", CLIENT), ("clientSrg", "clientSrgSha256", CLIENT_SRG),
            ("clientExtra", "clientExtraSha256", CLIENT_EXTRA))
_ROW_FIELDS = {"path", "sourcePath", "kind", "size", "sha256", "sha512"}
ERROR = "Не удалось подтвердить наблюдатель мира этого запуска."


def _error():
    return ValueError(ERROR)


def _parents(path):
    result = []
    for parent in reversed(Path(path).parents):
        info = run_manifest._ordinary(parent, directory=True)
        result.append((parent, (info.st_dev, info.st_ino)))
    return tuple(result)


def _check_parents(parents):
    for path, expected in parents:
        info = run_manifest._ordinary(path, directory=True)
        if (info.st_dev, info.st_ino) != expected:
            raise _error()


def _bytes(path, maximum, *, budget=None):
    path = Path(path)
    parents = _parents(path)
    info = run_manifest._ordinary(path, private=True)
    if info.st_size > maximum:
        raise _error()
    if budget is not None:
        # _read_file may repeat the same bounded read on Windows without USN.
        budget.take((2 if run_manifest._WINDOWS else 1) * (info.st_size + 1))
    # The size used for the budget reservation also bounds the actual open.
    # A growth between these two lstat calls must fail before reading it.
    raw, hashes = mods._bytes(path, info.st_size)
    _check_parents(parents)
    return raw, hashes


def _hash_matches(hashes, row):
    return all(hashes[key] == row[key] for key in ("size", "sha256", "sha512"))


def _owned_agent():
    from .execution_revision import _json
    root = Path(__file__).absolute().parent.parent
    raw, _ = _bytes(root / "launcher/execution_world_agent.json", 64 * 1024)
    value = _json(raw)
    if (set(value) != {"format", "javaRelease", "file", "size", "sha256", "sha512", "sourceSha256"}
            or value["format"] != "BlockHarborExecutionWorldAgent/1"
            or type(value["javaRelease"]) is not int or value["javaRelease"] != 21
            or value["file"] != AGENT_SOURCE
            or type(value["size"]) is not int or not 0 < value["size"] <= MAX_AGENT
            or not isinstance(value["sha256"], str) or not _HASH.fullmatch(value["sha256"])
            or not isinstance(value["sha512"], str) or not _HASH512.fullmatch(value["sha512"])
            or not isinstance(value["sourceSha256"], dict) or not value["sourceSha256"]
            or len(value["sourceSha256"]) > 32
            or any(not isinstance(name, str) or len(name) > 240
                   or not isinstance(digest, str) or not _HASH.fullmatch(digest)
                   for name, digest in value["sourceSha256"].items())):
        raise _error()
    data, hashes = _bytes(root / AGENT_SOURCE, MAX_AGENT)
    if not _hash_matches(hashes, value):
        raise _error()
    return data, AGENT_SOURCE


def _class(data):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = archive.namelist()
            if len(names) > 32768 or names.count(PRODUCER_CLASS) != 1:
                return False
            entry = archive.getinfo(PRODUCER_CLASS)
            if entry.flag_bits & 1 or not 0 < entry.file_size <= MAX_CLASS:
                return False
            return hashlib.sha256(archive.read(entry)).hexdigest() == PRODUCER_CLASS_SHA256
    except (OSError, ValueError, zipfile.BadZipFile, KeyError, RuntimeError):
        return False


def _selected(rows, source):
    matches = [row for row in rows if row.get("sourcePath") == source]
    return matches[0] if len(matches) == 1 else None


def _config(directory, info, nonce):
    inputs = directory / "inputs"
    value = (_DESCRIPTOR_FORMATS[info["policy"]] + "\nrun=" + info["runId"] + "\nprofile=" + info["profileId"]
            + "\nslot=" + str(info["slot"]) + "\nsnapshot=" + info["snapshotId"]
            + "\nnonce=" + nonce + "\nproducer=" + mods._encode(inputs / info["producer"])
            + "\nproducerSHA=" + info["producerSha256"]
            + "\nclient=" + mods._encode(inputs / info["client"])
            + "\nclientSHA=" + info["clientSha256"]
            + "\nclientSrg=" + mods._encode(inputs / info["clientSrg"])
            + "\nclientSrgSHA=" + info["clientSrgSha256"]
            + "\nclientExtra=" + mods._encode(inputs / info["clientExtra"])
            + "\nclientExtraSHA=" + info["clientExtraSha256"]
            + "\nreport=" + mods._encode(directory / REPORT))
    if info["policy"] in PROVENANCE_POLICIES:
        value += ("\ndatapackAgentSHA=" + (info["datapackAgentSha256"] or "none")
                  + "\ndatapackConfigSHA=" + (info["datapackConfigSha256"] or "none"))
    if info["policy"] in SERVER_CONFIG_POLICIES:
        value += ("\nfml=" + mods._encode(inputs / info["fmlLoader"])
                  + "\nfmlSHA=" + info["fmlLoaderSha256"])
    if info["policy"] == EFFECTIVE_POLICY:
        value += ("\nresourceSources=" + mods._encode(inputs / info["resourceSources"])
                  + "\nresourceSourcesSHA=" + info["resourceSourcesSha256"])
    return (value + "\n").encode("ascii")


def _info(info):
    provenance = isinstance(info, dict) and isinstance(info.get("policy"), str) and info["policy"] in PROVENANCE_POLICIES
    server = isinstance(info, dict) and isinstance(info.get("policy"), str) and info.get("policy") in SERVER_CONFIG_POLICIES
    effective = isinstance(info, dict) and info.get("policy") == EFFECTIVE_POLICY
    if (not isinstance(info, dict) or set(info) != _INFO_FIELDS | (_DATAPACK_FIELDS if provenance else set())
            | (_SERVER_CONFIG_FIELDS if server else set()) | (_EFFECTIVE_FIELDS if effective else set())
            or not isinstance(info["policy"], str) or info["policy"] not in _DESCRIPTOR_FORMATS
            or info["agent"] != AGENT or info["configuration"] != CONFIG
            or info["report"] != REPORT or info["producerSha256"] != PRODUCER_SHA256
            or info["producerClassSha256"] != PRODUCER_CLASS_SHA256
            or any(not isinstance(info[key], str) or not _ID.fullmatch(info[key]) for key in ("runId", "profileId"))
            or type(info["slot"]) is not int or not 0 <= info["slot"] < 128
            or not isinstance(info["snapshotId"], str) or not _HASH.fullmatch(info["snapshotId"])
            or info["producer"] != "l/" + PRODUCER.removeprefix("libraries/")
            or any(not isinstance(info[digest], str) or not _HASH.fullmatch(info[digest])
                   or info[path] != "l/" + source.removeprefix("libraries/")
                   for path, digest, source in _CLIENTS)):
        raise _error()
    if provenance and not (all(info[key] is None for key in _DATAPACK_FIELDS)
            or all(isinstance(info[key], str) and _HASH.fullmatch(info[key]) for key in _DATAPACK_FIELDS)):
        raise _error()
    if server and (not isinstance(info["fmlLoader"], str)
            or not re.fullmatch(r"j/[0-9]{4}/loader-4\.0\.45\.jar", info["fmlLoader"])
            or info["fmlLoaderSha256"] != mods.LOADER_SHA256):
        raise _error()
    if effective and (info["resourceSources"] != SOURCES or not isinstance(info["resourceSourcesSha256"], str)
            or not _HASH.fullmatch(info["resourceSourcesSha256"])):
        raise _error()
    return info


def decode_config(directory, raw, info):
    _info(info)
    try:
        lines = raw.decode("ascii").split("\n")
        length = 22 if info["policy"] == EFFECTIVE_POLICY else 20 if info["policy"] in SERVER_CONFIG_POLICIES else 18 if info["policy"] in PROVENANCE_POLICIES else 16
        if len(lines) != length or not lines[5].startswith("nonce="):
            raise _error()
        nonce = lines[5][len("nonce="):]
        if not _HASH.fullmatch(nonce) or raw != _config(directory, info, nonce):
            raise _error()
    except (UnicodeError, TypeError, KeyError):
        raise _error() from None
    return nonce


@dataclass(frozen=True)
class WorldPlan:
    inputs: Path = field(repr=False)
    capability: object = field(repr=False)
    command: tuple = field(repr=False)
    _manifest: dict = field(repr=False)
    agent: bytes = field(repr=False)
    config: bytes = field(repr=False)
    _parents: tuple = field(repr=False)
    sources: bytes = field(default=b"", repr=False)

    @property
    def byte_count(self):
        return len(self.agent) + len(self.config) + len(self.sources)

    @property
    def file_count(self):
        return 3 if self.sources else 2

    @property
    def manifest(self):
        return dict(self._manifest)

    def copy(self):
        from .execution_revision import _path, _write
        self.capability.check_unchanged()
        _check_parents(self._parents)
        rows = []
        for name, source, kind, raw in (
                (AGENT, AGENT_SOURCE, "world-observer-agent", self.agent),
                (CONFIG, CONFIG_SOURCE, "world-observer-config", self.config),
                *(((SOURCES, SOURCES_SOURCE, "world-resource-sources", self.sources),) if self.sources else ())):

            lifecycle.check()
            _write(_path(self.inputs, name, create=True), raw)
            rows.append({"path": name, "sourcePath": source, "kind": kind, "size": len(raw),
                         "sha256": hashlib.sha256(raw).hexdigest(), "sha512": hashlib.sha512(raw).hexdigest()})
        return rows

    def verify(self):
        from . import execution_lifecycle
        _check_parents(self._parents)
        owner = execution_lifecycle._read(self.inputs.parent)
        if (owner["runId"] != self._manifest["runId"] or owner["profile"] != self._manifest["profileId"]
                or owner["slot"] != self._manifest["slot"] or owner["state"] != "preparing"
                or os.path.lexists(self.inputs.parent / REPORT)
                or os.path.lexists(self.inputs.parent / (REPORT + ".tmp"))):
            raise _error()
        config, _ = _bytes(self.inputs / CONFIG, MAX_CONFIG)
        if config != self.config:
            raise _error()
        decode_config(self.inputs.parent, config, self._manifest)
        if self.sources:
            raw, _ = _bytes(self.inputs / SOURCES, MAX_SOURCES)
            if raw != self.sources:
                raise _error()


class _SourceInventoryLimit(ValueError):
    """Ordinary optional-source capacity, distinct from malformed authority."""


def _source_authority(rows):
    selected = sorted((row for row in rows if isinstance(row.get("path"), str)
                       and row["path"].startswith(("m/", "j/", "l/")) and row["path"].endswith(".jar")),
                      key=lambda row: row["path"])
    if not selected:
        raise _error()
    exceeds = len(selected) > MAX_SOURCE_COUNT
    lines = ["BlockHarborResourceSources/1"]
    seen = set()
    for row in selected:
        name = row["path"]
        if (name in seen or len(name) > 512 or type(row.get("size")) is not int
                or not 0 < row["size"]
                or not isinstance(row.get("sha256"), str) or not _HASH.fullmatch(row["sha256"])):
            raise _error()
        run_manifest._path(name)
        exceeds |= row["size"] > MAX_SOURCE_ARCHIVE
        seen.add(name)
        lines.append(base64.b64encode(name.encode("utf-8")).decode("ascii") + "|" + str(row["size"]) + "|" + row["sha256"])
    result = ("\n".join(lines) + "\n").encode("ascii")
    if exceeds or len(result) > MAX_SOURCES:
        raise _SourceInventoryLimit("Effective resource source inventory exceeds its optional bounds")
    return result


def plan(capability, inputs, command, rows):
    """Select only the exact private recipe after its required mod capability."""
    from . import execution_lifecycle, execution_mods
    from .execution_revision import UnsupportedExecutionRevision, _windows_file
    if (not isinstance(capability, execution_mods.SelectedMods)
            or not execution_neoforge.supports_runtime(capability.manifest["runtime"])):
        return None
    inputs = Path(inputs).absolute()
    producer = _selected(rows, PRODUCER)
    clients = [(name, digest, _selected(rows, source)) for name, digest, source in _CLIENTS]
    fml = _selected(rows, mods.LOADER) if POLICY in SERVER_CONFIG_POLICIES else None
    if (producer is None or producer["sha256"] != PRODUCER_SHA256 or producer["size"] != PRODUCER_SIZE
            or any(row is None or not 0 < row["size"] <= MAX_CLIENT for _, _, row in clients)
            or sum(row["size"] for _, _, row in clients) > MAX_CLIENT):
        return None
    if POLICY in SERVER_CONFIG_POLICIES and (fml is None or fml["sha256"] != mods.LOADER_SHA256
            or not 0 < fml["size"] <= MAX_FML):
        return None
    for row, maximum in ((producer, PRODUCER_SIZE), *((row, MAX_CLIENT) for _, _, row in clients)):
        raw, hashes = _bytes(run_manifest._inside(inputs, row["path"]), min(maximum, row["size"]))
        if not _hash_matches(hashes, row):
            raise _error()
        if row is producer and not _class(raw):
            return None
    owner = execution_lifecycle._read(inputs.parent)
    capability.require_binding(run_id=owner["runId"], profile_id=owner["profile"], slot=owner["slot"],
                               instance=capability.instance, runtime=capability.manifest["runtime"])
    capability.check_unchanged()
    if owner["state"] != "preparing":
        raise _error()
    native = mods.native_root(inputs)
    if native is None or "=" in str(native / AGENT):
        return None
    try:
        for path in (inputs / AGENT, inputs / CONFIG, inputs.parent / REPORT,
                     inputs.parent / (REPORT + ".tmp")):
            _windows_file(path)
    except UnsupportedExecutionRevision:
        return None
    if os.path.lexists(inputs.parent / REPORT) or os.path.lexists(inputs.parent / (REPORT + ".tmp")):
        raise _error()
    policy, sources = POLICY, b""
    if policy == EFFECTIVE_POLICY:
        try:
            sources = _source_authority(rows)
            _windows_file(inputs / SOURCES)
        except (_SourceInventoryLimit, UnsupportedExecutionRevision):
            policy, sources = SERVER_CONFIG_POLICY, b""
    info = {"policy": policy, "agent": AGENT, "configuration": CONFIG, "report": REPORT,
            "producer": producer["path"], "producerSha256": PRODUCER_SHA256,
            "producerClassSha256": PRODUCER_CLASS_SHA256,
            "runId": capability.run_id, "profileId": capability.profile_id,
            "slot": capability.slot, "snapshotId": capability.snapshot_id}
    if info["policy"] in PROVENANCE_POLICIES:
        from . import execution_datapack_route as datapacks
        pair = []
        for name, source, kind, maximum in (
                (datapacks.AGENT, datapacks.AGENT_SOURCE, "datapack-adapter", datapacks.MAX_AGENT),
                (datapacks.CONFIG, "generated/datapack-route.conf", "datapack-route-config", datapacks.MAX_CONFIG)):
            matches = [row for row in rows if row.get("path") == name]
            row = matches[0] if len(matches) == 1 else None
            pair.append(row if row is not None and row.get("sourcePath") == source and row.get("kind") == kind
                        and type(row.get("size")) is int and 0 < row["size"] <= maximum
                        and isinstance(row.get("sha256"), str) and _HASH.fullmatch(row["sha256"]) else None)
        present = all(row is not None for row in pair)
        info.update(datapackAgentSha256=pair[0]["sha256"] if present else None,
                    datapackConfigSha256=pair[1]["sha256"] if present else None)
    if info["policy"] in SERVER_CONFIG_POLICIES:
        info.update(fmlLoader=fml["path"], fmlLoaderSha256=fml["sha256"])
    for name, digest, row in clients:
        info.update({name: row["path"], digest: row["sha256"]})
    if sources:
        info.update(resourceSources=SOURCES, resourceSourcesSha256=hashlib.sha256(sources).hexdigest())
    _info(info)
    config = _config(inputs.parent, info, secrets.token_hex(32))
    if len(config) > MAX_CONFIG:
        raise _error()
    agent, _ = _owned_agent()
    selected = (command[0], "-javaagent:" + str(native / AGENT) + "="
                + mods.OPTIONS_PREFIX + mods._encode(inputs / CONFIG), *command[1:])
    return WorldPlan(inputs, capability, selected, info, agent, config, _parents(inputs / CONFIG), sources)
