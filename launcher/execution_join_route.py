"""Freeze the optional, exact e4steam join adapter into an owned launch.

This module grants no network admission. The immutable descriptor binds the
adapter to the selected mod bytes, world observer, process lease and Steam
identity. The coordinator owns the bounded mutable command/status siblings.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import io
import os
from pathlib import Path
import re
import secrets
import zipfile

from . import execution_mod_route as mods, execution_neoforge, execution_world_route as world
from . import lifecycle, run_manifest

FORMAT = "BlockHarborWorldJoin/1"
AGENT_FORMAT = "BlockHarborWorldJoinAgent/1"
POLICY = "neoforge-e4steam-world-join-v1"
IDENTITY_POLICY = "e4steam-0.3.8-minecraft-session-v1"
AGENT = "a/world-join.jar"
CONFIG = "a/world-join.json"
CONFIG_SOURCE = "generated/world-join.json"
AGENT_SOURCE = "bundled/execution/blockharbor-world-join.jar"
METADATA_SOURCE = "launcher/world_join_agent.json"
DIRECTORY = "join"
DESCRIPTOR = "descriptor.json"
MAX_AGENT = 1024 * 1024
MAX_DESCRIPTOR = 32768
MAX_IPC = 256 * 1024
E4_SIZE = 16349868
E4_SHA256 = "74d22467d6dfa34fc78835563c2517b2447bba591fb13fa993a384fe74299580"
E4_SOURCE = "43bb138fe4deca291ac06e4cbf952ec010717768"
E4_RUNTIME_CLASS = "link/e4steam/steam/SteamRuntime.class"
E4_RUNTIME_SHA256 = "f023f95d887e041592f51453d31e24648b152041a3e88a14b3cd51520272edaf"
_ID = re.compile(r"[a-f0-9]{32}\Z")
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_HASH512 = re.compile(r"[a-f0-9]{128}\Z")
_IDENTITY = frozenset({"runId", "profileId", "slot", "snapshotId"})
_INFO = _IDENTITY | {"policy", "identityPolicy", "agent", "configuration", "descriptor", "descriptorSha256",
                     "nonce", "expectedSteamId", "worldAgent", "worldAgentSha256", "e4steam", "e4steamSha256",
                     "runtimeClassSha256", "e4steamSourceCommit"}


def _error():
    return ValueError("Не удалось подтвердить адаптер входа в выбранный мир. Перезапусти Minecraft из лаунчера.")


def steam_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]{16,19}", value):
        raise _error()
    number = int(value)
    if (number >= 2**64 or number >> 56 != 1 or number >> 52 & 15 != 1
            or number >> 32 & 0xfffff != 1 or not number & 0xffffffff):
        raise _error()
    return value


def validate_context(value):
    if (not isinstance(value, dict) or set(value) != {"runId", "profileId", "slot", "expectedSteamId"}
            or any(not isinstance(value[key], str) or not _ID.fullmatch(value[key]) for key in ("runId", "profileId"))
            or type(value["slot"]) is not int or not 0 <= value["slot"] < 128):
        raise _error()
    steam_id(value["expectedSteamId"])
    return dict(value)


def validate_info(value):
    if (not isinstance(value, dict) or set(value) != _INFO
            or value["policy"] != POLICY or value["identityPolicy"] != IDENTITY_POLICY
            or value["agent"] != AGENT or value["configuration"] != CONFIG
            or value["descriptor"] != DIRECTORY + "/" + DESCRIPTOR
            or value["worldAgent"] != world.AGENT or value["e4steamSha256"] != E4_SHA256
            or value["e4steamSourceCommit"] != E4_SOURCE or value["runtimeClassSha256"] != E4_RUNTIME_SHA256
            or not isinstance(value["e4steam"], str) or not value["e4steam"].startswith("m/")
            or len(value["e4steam"].split("/")) != 2 or not value["e4steam"].lower().endswith(".jar")
            or any(not isinstance(value[key], str) or not _HASH.fullmatch(value[key])
                   for key in ("snapshotId", "nonce", "descriptorSha256", "worldAgentSha256"))):
        raise _error()
    validate_context({key: value[key] for key in ("runId", "profileId", "slot", "expectedSteamId")})
    run_manifest._path(value["e4steam"])
    return dict(value)


def _producer():
    return {"minecraft": "1.21.1", "loader": "neoforge", "loaderVersion": "21.1.267", "e4steamVersion": "0.3.8",
            "e4steamSha256": E4_SHA256, "e4steamSourceCommit": E4_SOURCE,
            "runtimeClassSha256": E4_RUNTIME_SHA256, "identityPolicy": IDENTITY_POLICY}


def _owned_agent():
    from .execution_revision import _json
    root = Path(__file__).absolute().parent.parent
    raw, _ = world._bytes(root / METADATA_SOURCE, 65536)
    value = _json(raw)
    if (not isinstance(value, dict)
            or set(value) != {"format", "javaRelease", "file", "size", "sha256", "sha512", "sourceSha256", "entriesSha256", "producer"}
            or value["format"] != AGENT_FORMAT or type(value["javaRelease"]) is not int or value["javaRelease"] != 21
            or value["file"] != AGENT_SOURCE or type(value["size"]) is not int or not 0 < value["size"] <= MAX_AGENT
            or not isinstance(value["sha256"], str) or not _HASH.fullmatch(value["sha256"])
            or not isinstance(value["sha512"], str) or not _HASH512.fullmatch(value["sha512"])
            or value["producer"] != _producer()):
        raise _error()
    for field_name in ("sourceSha256", "entriesSha256"):
        values = value[field_name]
        if (not isinstance(values, dict) or not 0 < len(values) <= 128
                or any(not isinstance(key, str) or len(key) > 240 or not isinstance(digest, str)
                       or not _HASH.fullmatch(digest) for key, digest in values.items())):
            raise _error()
        run_manifest._validate_paths(values)
    data, hashes = world._bytes(root / AGENT_SOURCE, MAX_AGENT)
    if not world._hash_matches(hashes, value):
        raise _error()
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)) or set(names) != set(value["entriesSha256"]):
            raise _error()
        if sum(item.file_size for item in archive.infolist()) > MAX_AGENT:
            raise _error()
        for item in archive.infolist():
            if (item.flag_bits & 1 or item.is_dir() or item.file_size > MAX_AGENT
                    or hashlib.sha256(archive.read(item)).hexdigest() != value["entriesSha256"][item.filename]):
                raise _error()
    return data


def _e4_matches(data):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if archive.namelist().count(E4_RUNTIME_CLASS) != 1:
                return False
            item = archive.getinfo(E4_RUNTIME_CLASS)
            return (not item.flag_bits & 1 and 0 < item.file_size <= 512 * 1024
                    and hashlib.sha256(archive.read(item)).hexdigest() == E4_RUNTIME_SHA256)
    except (OSError, ValueError, zipfile.BadZipFile, KeyError, RuntimeError):
        return False


@dataclass(frozen=True)
class JoinPlan:
    inputs: Path = field(repr=False)
    capability: object = field(repr=False)
    command: tuple = field(repr=False)
    config: bytes = field(repr=False)
    agent: bytes = field(repr=False)
    _info: dict = field(repr=False)
    _parents: tuple = field(repr=False)
    _ownership: dict = field(default_factory=dict, repr=False, compare=False)

    @property
    def directory(self):
        return self.inputs.parent / DIRECTORY

    @property
    def descriptor(self):
        return self.directory / DESCRIPTOR

    @property
    def descriptor_sha256(self):
        return self._info["descriptorSha256"]

    @property
    def info(self):
        return dict(self._info)

    @property
    def manifest(self):
        return self.info

    @property
    def file_count(self):
        return 2

    @property
    def byte_count(self):
        return len(self.agent) + len(self.config)

    def copy(self):
        from .execution_revision import _path, _write
        self.capability.check_unchanged()
        world._check_parents(self._parents)
        if self._ownership or os.path.lexists(self.directory):
            raise _error()
        self.directory.mkdir(mode=0o700)
        current = run_manifest._ordinary(self.directory, directory=True)
        self._ownership["directory"] = (current.st_dev, current.st_ino)
        self._ownership["descriptor"] = _write(self.descriptor, self.config)
        result = []
        for path, source, kind, raw in ((AGENT, AGENT_SOURCE, "world-join-agent", self.agent),
                                       (CONFIG, CONFIG_SOURCE, "world-join-config", self.config)):
            lifecycle.check()
            _write(_path(self.inputs, path, create=True), raw)
            result.append({"path": path, "sourcePath": source, "kind": kind, "size": len(raw),
                           "sha256": hashlib.sha256(raw).hexdigest(), "sha512": hashlib.sha512(raw).hexdigest()})
        self.capability.check_unchanged()
        return result

    def verify(self):
        from . import execution_lifecycle
        world._check_parents(self._parents)
        current = run_manifest._ordinary(self.directory, directory=True)
        if (current.st_dev, current.st_ino) != self._ownership.get("directory"):
            raise _error()
        owner = execution_lifecycle._read(self.inputs.parent)
        if ((owner["runId"], owner["profile"], owner["slot"], owner["state"])
                != (self._info["runId"], self._info["profileId"], self._info["slot"], "preparing")):
            raise _error()
        for path in (self.descriptor, self.inputs / CONFIG):
            raw, _ = world._bytes(path, MAX_DESCRIPTOR)
            if raw != self.config:
                raise _error()
        # A coordinator may already have published commands before spawn. Its
        # protocol reader validates semantics; no mutable file becomes a frozen
        # content input or proof that a player has joined.
        for path in self.directory.iterdir():
            if path.name not in {DESCRIPTOR, "commands.json", "status.json"}:
                raise _error()
            if path.name != DESCRIPTOR:
                info = run_manifest._ordinary(path, private=True)
                if info.st_size > MAX_IPC:
                    raise _error()

    def abort(self):
        """Remove only our unspawned descriptor, never a replaced directory."""
        try:
            world._check_parents(self._parents)
            current = run_manifest._ordinary(self.directory, directory=True)
            if (current.st_dev, current.st_ino) != self._ownership.get("directory"):
                return
            owned = self._ownership.get("descriptor")
            if owned is not None and os.path.samestat(owned, run_manifest._ordinary(self.descriptor, private=True)):
                self.descriptor.unlink()
            self.directory.rmdir()
        except (OSError, ValueError):
            pass


def plan(capability, inputs, command, rows, *, context, world_info):
    from . import execution_lifecycle, execution_mods
    from .execution_revision import _canonical, _windows_file
    context = validate_context(context)
    if (not isinstance(capability, execution_mods.SelectedMods)
            or not execution_neoforge.supports_runtime(capability.manifest["runtime"])):
        raise _error()
    inputs = Path(inputs).absolute()
    if (inputs.name != "inputs" or inputs.parent.parent != capability._root / execution_lifecycle.DIRECTORY):
        raise _error()
    world_info = world._info(world_info)
    owner = execution_lifecycle._read(inputs.parent)
    binding = (capability.run_id, capability.profile_id, capability.slot)
    if ((context["runId"], context["profileId"], context["slot"]) != binding
            or (owner["runId"], owner["profile"], owner["slot"]) != binding or owner["state"] != "preparing"
            or any(world_info[key] != value for key, value in zip(("runId", "profileId", "slot"), binding))
            or world_info["snapshotId"] != capability.snapshot_id):
        raise _error()
    capability.check_unchanged()
    matches = [row for row in rows if row["kind"] == "mod" and row["sha256"] == E4_SHA256]
    worlds = [row for row in rows if row["path"] == world.AGENT and row["kind"] == "world-observer-agent"]
    if (len(matches) != 1 or matches[0]["size"] != E4_SIZE or len(worlds) != 1
            or not matches[0]["path"].startswith("m/") or len(matches[0]["path"].split("/")) != 2
            or not matches[0]["path"].lower().endswith(".jar")):
        raise _error()
    selected, observer = matches[0], worlds[0]
    for row in (selected, observer):
        raw, hashes = world._bytes(inputs / row["path"], row["size"])
        if not world._hash_matches(hashes, row) or row is selected and not _e4_matches(raw):
            raise _error()
    parents = world._parents(inputs / CONFIG)
    if os.path.lexists(inputs.parent / DIRECTORY):
        raise _error()
    for path in (inputs / AGENT, inputs / CONFIG, inputs.parent / DIRECTORY / DESCRIPTOR,
                 inputs.parent / DIRECTORY / "commands.json", inputs.parent / DIRECTORY / "status.json"):
        _windows_file(path)
    native = mods.native_root(inputs)
    lease_native = mods.native_root(inputs.parent)
    if native is None or lease_native is None or "=" in str(native / AGENT):
        raise _error()
    world_arguments = [index for index, value in enumerate(command)
                       if value.startswith("-javaagent:") and str(native / world.AGENT) in value]
    if len(world_arguments) != 1:
        raise _error()
    nonce = secrets.token_hex(32)
    descriptor = {"format": FORMAT, **context, "snapshotId": capability.snapshot_id, "nonce": nonce,
                  "worldAgent": str(inputs / world.AGENT), "worldAgentSha256": observer["sha256"],
                  "e4steam": str(inputs / selected["path"]), "e4steamSha256": E4_SHA256}
    raw = _canonical(descriptor)
    if len(raw) > MAX_DESCRIPTOR:
        raise _error()
    info = {"policy": POLICY, "identityPolicy": IDENTITY_POLICY, "agent": AGENT, "configuration": CONFIG,
            "descriptor": DIRECTORY + "/" + DESCRIPTOR, "descriptorSha256": hashlib.sha256(raw).hexdigest(),
            **context, "snapshotId": capability.snapshot_id, "nonce": nonce,
            "worldAgent": world.AGENT, "worldAgentSha256": observer["sha256"], "e4steam": selected["path"],
            "e4steamSha256": E4_SHA256, "runtimeClassSha256": E4_RUNTIME_SHA256, "e4steamSourceCommit": E4_SOURCE}
    validate_info(info)
    routed = list(command)
    routed.insert(world_arguments[0] + 1, "-javaagent:" + str(native / AGENT) + "="
                  + str(lease_native / DIRECTORY / DESCRIPTOR))
    return JoinPlan(inputs, capability, tuple(routed), raw, _owned_agent(), info, parents)
