"""One optional Vanilla 1.21.1 observer, retained by the ordinary execution lease.

The private copies bind the JVM to exact published client bytes. This does not
claim immutable worlds, assets, a complete M1 composition, a TCP permission or
successful game/Steam acceptance. A refusal preserves ordinary Play.
"""
from __future__ import annotations

import base64
from collections.abc import Mapping
from dataclasses import dataclass, field
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import zipfile

from . import execution_lifecycle, execution_revision as revisions, execution_world_route as paths
from . import lifecycle, run_manifest
from .execution_neoforge_indexes import MOJANG_INDEXES

RECIPE = "minecraft-1.21.1-vanilla-tcp-v1"
RUNTIME = {"minecraft": "1.21.1", "loader": "vanilla", "loaderVersion": None, "installedId": "1.21.1"}
MAIN = "net.minecraft.client.main.Main"
CLIENT = "versions/1.21.1/1.21.1.jar"
METADATA = "versions/1.21.1/1.21.1.json"
CLIENT_SIZE = 26836906
CLIENT_SHA256 = "499f6897d1837516680f3114072d8106e11c9adcd933fe5cf051b551089b0c99"
CLIENT_SHA1 = "30c73b1c5da787909b2f73340419fdf13b9def88"
METADATA_FIELDS = ("id", "type", "mainClass", "arguments", "libraries", "javaVersion", "logging", "downloads")
METADATA_PROJECTION_SHA256 = "7b55c9db7196d82dcf096cd269cf287ccacdb8903ad1777a86fa5f24d0a0238c"
CLASS_HASHES = {
    "fgo": "81b000661c1cc805209d409115897067cfe44987cc452c43767a26f8468748eb",
    "guo": "753c4a56caee657197105279745b8645c19603241d22031c4f7882a75079e818",
    "net/minecraft/server/MinecraftServer": "8ce674270a27e02aae69bd6c5a3cd2fad8f2181fbb92349d882251e9db65faef",
    "bph": "0e38c5521049726bae547792b258e053402159238630020a908ebb54d424201e",
    "bpl": "6269151115ea1179fefa4d519b83aa8148dac313ad8e42c2e3a0c09ded8ed238",
    "net/minecraft/client/main/Main": "2cc64e1c3deee791bbc2a0b87b07db32d594bbc0f2b42b57474abfaa320771a0",
    "fod": "058b78574f521202860a40fbdc85fe7f4d9d8aed8120a38ffda6db0c8d7d6871",
    "fof": "6aaa6e7d395262d5b025c7737f9a33faa1c07e2f73a9f3603f9e9838837b7c3a",
    "fzf": "3b6964ae9235ed6f2145746820e887ac070b152da6aa04baf8419b5619a8b2a4",
}
AGENT = "a/tcp-world.jar"
CONFIG = "a/tcp-world.txt"
STATUS_DIRECTORY = "tcp-world"
STATUS = "status.json"
AGENT_SOURCE = "bundled/execution/blockharbor-tcp-world.jar"
AGENT_METADATA = "launcher/tcp_world_agent.json"
AGENT_FORMAT = "BlockHarborTcpWorldAgent/1"
DESCRIPTOR_FORMAT = "BlockHarborTcpWorld/1"
MAX_AGENT = 512 * 1024
MAX_DESCRIPTOR = 64 * 1024
MAX_CLASSPATH = 128
_ID = re.compile(r"[a-f0-9]{32}\Z")
_HASH = re.compile(r"[a-f0-9]{64}\Z")


def supported(runtime):
    return isinstance(runtime, Mapping) and dict(runtime) == RUNTIME


def producer():
    return {"recipe": RECIPE, "minecraft": "1.21.1", "loader": "vanilla", "javaRelease": 21,
            "clientSize": CLIENT_SIZE, "clientSha256": CLIENT_SHA256,
            "metadataProjectionSha256": METADATA_PROJECTION_SHA256, "classes": dict(CLASS_HASHES),
            "identityPolicy": "minecraft-authentication-unchanged", "automaticJoin": False,
            "roomAppearance": False, "voice": False}


def _unavailable(reason="unsupported-vanilla-observer"):
    raise revisions.UnsupportedExecutionRevision(reason)


def _encode(path):
    return base64.urlsafe_b64encode(str(path).encode("utf-8")).decode("ascii").rstrip("=")


def _agent():
    root = Path(__file__).resolve().parents[1]
    raw, _ = revisions._read(root / AGENT_METADATA, MAX_DESCRIPTOR)
    metadata = revisions._json(raw)
    if (set(metadata) != {"format", "javaRelease", "file", "size", "sha256", "sha512", "sourceSha256", "entriesSha256", "producer"}
            or metadata["format"] != AGENT_FORMAT or metadata["javaRelease"] != 21
            or metadata["file"] != AGENT_SOURCE or metadata["producer"] != producer()
            or type(metadata["size"]) is not int or not 0 < metadata["size"] <= MAX_AGENT
            or not isinstance(metadata["entriesSha256"], dict) or not 1 <= len(metadata["entriesSha256"]) <= 64):
        _unavailable("vanilla-observer-integrity")
    data, hashes = revisions._read(root / AGENT_SOURCE, MAX_AGENT)
    if any(metadata.get(key) != hashes[key] for key in ("size", "sha256", "sha512")):
        _unavailable("vanilla-observer-integrity")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)) or set(names) != set(metadata["entriesSha256"]):
            _unavailable("vanilla-observer-integrity")
        if sum(row.file_size for row in archive.infolist()) > MAX_AGENT:
            _unavailable("vanilla-observer-integrity")
        for row in archive.infolist():
            if (row.is_dir() or row.flag_bits & 1 or row.file_size > MAX_AGENT
                    or hashlib.sha256(archive.read(row)).hexdigest() != metadata["entriesSha256"][row.filename]):
                _unavailable("vanilla-observer-integrity")
    return data


def _metadata(cache, inputs):
    raw, hashes = revisions._read(revisions._path(cache, METADATA), revisions.MAX_METADATA)
    value = revisions._json(raw)
    try:
        projection = {key: value[key] for key in METADATA_FIELDS}
        digest = hashlib.sha256(revisions._canonical(projection)).hexdigest()
    except (KeyError, TypeError, ValueError):
        _unavailable("unsupported-vanilla-metadata")
    if (digest != METADATA_PROJECTION_SHA256 or "inheritsFrom" in value or "jar" in value
            or set(value) - set(METADATA_FIELDS) - {"assetIndex", "assets", "complianceLevel", "minimumLauncherVersion", "releaseTime", "time"}
            or value.get("assets") != "17" or not isinstance(value.get("assetIndex"), dict)
            or value["assetIndex"].get("id") != "17"):
        _unavailable("unsupported-vanilla-metadata")
    revisions._write(revisions._path(inputs, METADATA, create=True), raw)
    return value, {"path": METADATA, "sourcePath": METADATA, "kind": "version-metadata", **hashes}


def _publisher_rows(metadata):
    result = {CLIENT: metadata["downloads"]["client"]}
    for library in metadata["libraries"]:
        artifact = library.get("downloads", {}).get("artifact")
        if artifact is not None:
            path = "libraries/" + artifact["path"]
            if path in result and result[path] != artifact:
                _unavailable("ambiguous-vanilla-library")
            result[path] = artifact
    item = metadata["logging"]["client"]["file"]
    result["assets/log_configs/" + item["id"]] = item
    return result


def _published(path, row, expected):
    if row["size"] != expected["size"]:
        _unavailable("vanilla-input-integrity")
    with path.open("rb") as source:
        digest = hashlib.file_digest(source, "sha1").hexdigest()
    if digest != expected["sha1"]:
        _unavailable("vanilla-input-integrity")
    if row["kind"] == "client":
        if (row["size"], row["sha256"]) != (CLIENT_SIZE, CLIENT_SHA256):
            _unavailable("vanilla-input-integrity")
        with zipfile.ZipFile(path) as archive:
            for name, wanted in CLASS_HASHES.items():
                member = name + ".class"
                if archive.namelist().count(member) != 1 or hashlib.sha256(archive.read(member)).hexdigest() != wanted:
                    _unavailable("vanilla-input-integrity")


@dataclass(frozen=True)
class TcpWorldPlan:
    directory: Path = field(repr=False)
    descriptor: Path = field(repr=False)
    descriptor_sha256: str
    _info: dict = field(repr=False)
    _raw: bytes = field(repr=False)
    _parents: tuple = field(repr=False)

    @property
    def info(self):
        return dict(self._info)

    def verify(self):
        paths._check_parents(self._parents)
        raw, _ = revisions._read(self.descriptor, MAX_DESCRIPTOR)
        run_manifest._ordinary(self.descriptor, private=True)
        if raw != self._raw or hashlib.sha256(raw).hexdigest() != self.descriptor_sha256:
            _unavailable("vanilla-observer-descriptor-changed")
        paths._check_parents(self._parents)


@dataclass(frozen=True)
class TcpPreparedRevision(revisions.PreparedRevision):
    _tcp_world_plan: TcpWorldPlan | None = field(default=None, repr=False, compare=False)

    @property
    def tcp_world_plan(self):
        return self._tcp_world_plan

    def verify(self):
        super().verify()
        self._tcp_world_plan.verify()


def prepare(directory, cache, command_builder, *, runtime, environment=None, classpath_separator=None):
    """Retain exact official Vanilla inputs using the existing lease/spawn API.

    Call only for an explicitly selected optional adapter. All unsupported or
    failed preparations clean their own new files and raise the existing
    UnsupportedExecutionRevision, so ordinary Play remains available.
    """
    lifecycle.check()
    if not supported(runtime):
        _unavailable()
    environment = os.environ if environment is None else environment
    if (not isinstance(environment, Mapping) or any(str(k).upper() in revisions._ENVIRONMENT and value
                                                   for k, value in environment.items())):
        _unavailable("java-environment")
    separator = os.pathsep if classpath_separator is None else classpath_separator
    if separator not in {":", ";"} or not callable(command_builder):
        _unavailable()
    directory, cache = Path(directory).absolute(), Path(cache).absolute()
    root_info = revisions._ordinary(directory, directory=True)
    revisions._ordinary(cache, directory=True)
    owner = execution_lifecycle._read(directory)
    if (owner["state"] != "preparing" or directory == cache or directory.is_relative_to(cache)
            or cache.is_relative_to(directory)):
        _unavailable()
    inputs, record, channel = directory / revisions.INPUTS, directory / revisions.MANIFEST, directory / STATUS_DIRECTORY
    if any(os.path.lexists(path) for path in (inputs, record, channel)):
        _unavailable()
    created, record_identity = [], None
    try:
        inputs.mkdir(mode=0o700)
        inner = revisions._ordinary(inputs, directory=True)
        created.append((inputs, inner))
        metadata, meta_row = _metadata(cache, inputs)
        before = revisions._inventory(inputs, [meta_row])
        command = command_builder(inputs)
        if revisions._inventory(inputs, [meta_row]) != before:
            _unavailable("vanilla-metadata-changed")
        command, sources, logging, slots = revisions._command(command, inputs, cache, MAIN, CLIENT, separator)
        if not 1 <= len(sources) <= MAX_CLASSPATH:
            _unavailable("unsupported-classpath")
        # Close alternative JVM loading paths beyond those already checked by
        # the shared parser. This observer never composes with another agent.
        jvm = command[1:command.index(MAIN)]
        if any(arg.startswith(("-Xrun", "-Djava.", "-Djdk.module.", "--limit-modules", "--add-modules=",
                               "-Dsun.boot.", "-Dlog4j2.configuration", "-Dlog4j.configurationFactory"))
               and not arg.startswith("-Djava.library.path=") for arg in jvm):
            _unavailable("unsupported-command")
        publisher = _publisher_rows(metadata)
        selected = [(source, f"c/{index:04d}.jar", "client" if source == CLIENT else "library")
                    for index, source in enumerate(sources)]
        if logging is not None:
            selected.append((logging, "log.xml", "logging-config"))
        if any(source not in publisher for source, _, _ in selected):
            _unavailable("unpublished-vanilla-input")
        total = sum(publisher[source]["size"] for source, _, _ in selected)
        if total > 512 * 1024**2 or total + 1024 * 1024 > shutil.disk_usage(directory).free:
            _unavailable("vanilla-input-storage")
        rows = [meta_row]
        for source, name, kind in selected:
            revisions._windows_file(inputs / name)
            # These are shared official 1.21.1 Netty/LWJGL artifacts, not a
            # loader exception. Java 21 ignores JAR Index; retain only the
            # already reviewed whole-byte pins, selected by exact source and
            # the same Mojang metadata SHA-1/size. Class-Path stays forbidden.
            reviewed = MOJANG_INDEXES.get(source)
            index_exception = (reviewed[2] if reviewed is not None
                               and (publisher[source]["sha1"], publisher[source]["size"]) == reviewed[:2] else None)
            row = revisions._copy(cache, inputs, source, name, kind, publisher[source]["size"], index_exception=index_exception)
            _published(inputs / name, row, publisher[source])
            rows.append(row)
        agent = _agent()
        revisions._write(revisions._path(inputs, AGENT, create=True), agent)
        rows.append({"path": AGENT, "sourcePath": AGENT_SOURCE, "kind": "tcp-world-agent", "size": len(agent),
                     "sha256": hashlib.sha256(agent).hexdigest(), "sha512": hashlib.sha512(agent).hexdigest()})
        channel.mkdir(mode=0o700)
        created.append((channel, revisions._ordinary(channel, directory=True)))
        info = {"recipe": RECIPE, "runId": owner["runId"], "profileId": owner["profile"], "slot": owner["slot"],
                "nonce": secrets.token_hex(32), "inputDigest": hashlib.sha256(revisions._canonical(rows)).hexdigest()}
        client = next(row for row in rows if row["kind"] == "client")
        lines = [DESCRIPTOR_FORMAT, "run=" + info["runId"], "profile=" + info["profileId"], "slot=" + str(info["slot"]),
                 "nonce=" + info["nonce"], "inputDigest=" + info["inputDigest"], "client=" + _encode(inputs / client["path"]),
                 "report=" + _encode(channel / STATUS), "agent=" + _encode(inputs / AGENT), "files=" + str(len(rows))]
        for index, row in enumerate(rows):
            lines.append(f"file{index}=" + "|".join((_encode(inputs / row["path"]), str(row["size"]), row["sha256"], row["kind"])))
        config = ("\n".join(lines) + "\n").encode("ascii")
        if len(config) > MAX_DESCRIPTOR:
            _unavailable("vanilla-descriptor-size")
        revisions._write(revisions._path(inputs, CONFIG, create=True), config)
        rows.append({"path": CONFIG, "sourcePath": "generated/tcp-world.txt", "kind": "tcp-world-descriptor", "size": len(config),
                     "sha256": hashlib.sha256(config).hexdigest(), "sha512": hashlib.sha512(config).hexdigest()})
        command = list(command)
        cp, legacy, log = slots
        command[cp] = separator.join(str(inputs / row["path"]) for row in rows if row["kind"] in {"client", "library"})
        if legacy is not None:
            _unavailable("unsupported-classpath")
        if log is not None:
            command[log] = revisions._LOGGING + str(inputs / "log.xml")
        command[1:1] = ["-XX:+DisableAttachMechanism", "-javaagent:" + str(inputs / AGENT) + "=" + _encode(inputs / CONFIG)]
        revisions._windows_command(command)
        for path in (inputs / AGENT, inputs / CONFIG, channel / STATUS):
            revisions._windows_file(path)
        plan = TcpWorldPlan(channel, inputs / CONFIG, hashlib.sha256(config).hexdigest(), info, config,
                            paths._parents(inputs / CONFIG) + paths._parents(channel / STATUS))
        manifest = {"format": revisions.FORMAT, "scope": "independent-classpath", "runtime": dict(RUNTIME),
                    "shareable": False, "compatibility": "unconfirmed", "coverage": dict(revisions._COVERAGE),
                    "mainClass": MAIN, "classpath": [row["path"] for row in rows if row["kind"] in {"client", "library"}],
                    "logging": "log.xml" if logging is not None else None,
                    "files": sorted(rows, key=lambda row: row["path"]),
                    "tcpWorldInputs": {**info, "descriptorSha256": plan.descriptor_sha256}}
        raw = revisions._canonical(manifest)
        record_identity = revisions._write(record, raw)
        revision = TcpPreparedRevision(directory, tuple(command), hashlib.sha256(raw).hexdigest(), raw,
                                       (root_info.st_dev, root_info.st_ino), (inner.st_dev, inner.st_ino),
                                       _tcp_world_plan=plan)
        revision.verify()
        lifecycle.check()
        return revision
    except BaseException as error:
        # Remove only the new paths we still own; never follow a replaced
        # directory into user data while falling back to ordinary Play.
        if record_identity is not None:
            try:
                if os.path.samestat(record_identity, record.lstat()):
                    record.unlink()
            except OSError:
                pass
        for path, identity in reversed(created):
            try:
                if os.path.samestat(identity, path.lstat()) and path.resolve() == path:
                    shutil.rmtree(path)
            except OSError:
                pass
        if isinstance(error, (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile)):
            _unavailable(getattr(error, "reason", "vanilla-observer-unavailable"))
        raise
