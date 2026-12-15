"""Bind the reviewed NeoForge COMMON seed to its actual FML consumer."""

from __future__ import annotations

from dataclasses import dataclass, field
import base64
import hashlib
import os
from pathlib import Path
import zipfile

from . import execution_configs as policy, execution_mod_route as mods, lifecycle, run_manifest

FORMAT = "BlockHarborExecutionConfigs/1"
RECEIPT_FORMAT = "BlockHarborExecutionConfigReceipt/1"
AGENT = "a/config-route.jar"
CONFIG = "a/config-route.conf"
RECEIPT = "config-route.receipt"
WORK = "config-work/neoforge-common.toml"
MAX_AGENT = 512 * 1024
CONSUMERS = frozenset({
    "libraries/net/neoforged/neoforge/21.1.267/neoforge-21.1.267-client.jar",
    "libraries/net/neoforged/neoforge/21.1.267/neoforge-21.1.267-universal.jar",
})
CONSUMER = "libraries/net/neoforged/neoforge/21.1.267/neoforge-21.1.267-universal.jar"
CLASSES = {
    "net/neoforged/neoforge/common/NeoForgeMod.class":
        "98dc057e7bc44f959c9b8587e4f978230385a31ac20e8aa73a6991b279f874c4",
    "net/neoforged/neoforge/common/NeoForgeConfig$Common.class":
        "272b6222ac121285f90272374ff4d9a3f83eac145808f6085d3d1abf3c314c27",
    "net/neoforged/neoforge/common/NeoForgeConfig.class":
        "dc6eb1c536846294d6ee8e986a85491f93d4d241b6166ff014f54c6ba259e23c",
    "net/neoforged/neoforge/common/TagConventionLogWarning$LogWarningMode.class":
        "9a91688c33d8996c9adeaa2e1c25ad8a994a5dec52329bfbc82d2e10d0717b42",
}


def _error(message):
    return ValueError("Начальные общие настройки NeoForge: " + message)


def _consumer(rows, inputs):
    candidates = [row for row in rows if row["sourcePath"] in CONSUMERS]
    if not candidates or len(candidates) > len(CONSUMERS):
        return None
    selected = []
    try:
        for row in candidates:
            path = run_manifest._inside(inputs, row["path"])
            with zipfile.ZipFile(path) as archive:
                names = archive.namelist()
                # The actual recipe retains both the patched Minecraft client
                # and NeoForge universal JAR. Only the latter supplies these
                # consumers; presence in the input inventory alone is not a
                # claim that either JAR contains them.
                if not any(name in names for name in CLASSES):
                    continue
                for name, expected in CLASSES.items():
                    if names.count(name) != 1:
                        return None
                    member = archive.getinfo(name)
                    if member.flag_bits & 1 or not 0 < member.file_size <= 512 * 1024:
                        return None
                    if hashlib.sha256(archive.read(member)).hexdigest() != expected:
                        return None
                selected.append(row)
    except (OSError, ValueError, zipfile.BadZipFile, KeyError):
        return None
    # The pinned NeoForgeClientLaunchHandler supplies universal as the single
    # path of the neoforge module. Its client JAR belongs to the Minecraft union.
    return selected[0] if len(selected) == 1 and selected[0]["sourcePath"] == CONSUMER else None


def _owned_agent():
    root = Path(__file__).absolute().parent.parent
    raw, _ = mods._bytes(root / "launcher/execution_config_agent.json", 64 * 1024)
    from .execution_revision import _json
    value = _json(raw)
    if (not isinstance(value, dict)
            or set(value) != {"format", "javaRelease", "file", "size", "sha256", "sha512", "sourceSha256"}
            or value["format"] != "BlockHarborExecutionConfigAgent/1"
            or type(value["javaRelease"]) is not int or value["javaRelease"] != 21
            or value["file"] != "bundled/execution/blockharbor-config-route.jar"
            or type(value["size"]) is not int or not 0 < value["size"] <= MAX_AGENT
            or not isinstance(value["sourceSha256"], dict) or not value["sourceSha256"]):
        raise _error("описание собственного адаптера повреждено.")
    data, hashes = mods._bytes(root / value["file"], MAX_AGENT)
    if any(hashes[key] != value[key] for key in ("size", "sha256", "sha512")):
        raise _error("собственный адаптер повреждён.")
    return data, value["file"]


@dataclass(frozen=True)
class ConfigPlan:
    inputs: Path = field(repr=False)
    selection: policy.SelectedConfig = field(repr=False)
    capability: object = field(repr=False)
    command: tuple = field(repr=False)
    consumer: dict = field(repr=False)
    loader: str
    agent_source: str
    agent: bytes = field(repr=False)
    config: bytes = field(repr=False)

    @property
    def byte_count(self):
        return len(self.agent) + len(self.config) + len(self.selection.data)

    @property
    def manifest(self):
        return {"policy": policy.POLICY, "seed": policy.SEED_PATH,
                "snapshotId": self.capability.snapshot_id,
                "agent": AGENT, "configuration": CONFIG, "receipt": RECEIPT,
                "working": WORK, "consumer": self.consumer["path"],
                "consumerSha256": self.consumer["sha256"], "loader": self.loader,
                "initialValuesOnly": True}

    def copy(self):
        from .execution_revision import _path, _write
        from . import execution_config_output
        self.capability.check_unchanged()
        policy.verify_object(self.capability._root, self.selection.entry)
        rows = []
        for name, source, kind, raw in (
                (policy.SEED_PATH, policy.CONFIG_PATH, "initial-config-seed", self.selection.data),
                (AGENT, self.agent_source, "config-adapter", self.agent),
                (CONFIG, "generated/config-route.conf", "config-route-config", self.config)):
            lifecycle.check()
            _write(_path(self.inputs, name, create=True), raw)
            rows.append({"path": name, "sourcePath": source, "kind": kind, "size": len(raw),
                         "sha256": hashlib.sha256(raw).hexdigest(), "sha512": hashlib.sha512(raw).hexdigest()})
        working = execution_config_output.prepare(
            self.inputs.parent, instance=self.selection.instance,
            source_bytes=self.selection.source_bytes, source_info=self.selection.source_info)
        if working != self.inputs.parent / WORK:
            raise _error("неподдерживаемый владелец рабочего файла.")
        descriptor_hash = execution_config_output.verify_prepared(self.inputs.parent)
        return rows, descriptor_hash


def plan(capability, inputs, command, rows):
    """Qualify one exact consumer before selecting its mandatory adapter."""
    selection = capability._captured._configuration
    if selection is None:
        return None
    if not isinstance(selection, policy.SelectedConfig) or not policy.projected_manifest(capability.manifest):
        raise _error("не подтверждена политика снимка.")
    inputs = Path(inputs).absolute()
    consumer = _consumer(rows, inputs)
    if consumer is None:
        return None
    # Qualify all later native-writeback names before selecting this route.
    # A too-long backup path must not become a post-game persistence surprise.
    from . import execution_config_output, execution_lifecycle
    from .execution_revision import UnsupportedExecutionRevision, _windows_file, _windows_path
    owner = execution_lifecycle._read(inputs.parent)
    backup = execution_config_output._backup_path(selection.instance, owner)
    try:
        for folder in (inputs / "q", inputs.parent / "config-work", backup.parent, backup):
            _windows_path(folder, directory=True)
        for path in (selection.instance / policy.CONFIG_PATH, inputs / policy.SEED_PATH,
                     inputs / AGENT, inputs / CONFIG, inputs.parent / WORK,
                     inputs.parent / RECEIPT, inputs.parent / "config-output.json",
                     inputs.parent / execution_config_output.CANDIDATE,
                     backup / execution_config_output.PROJECTION,
                     backup / execution_config_output.ORIGINAL, backup / execution_config_output.RESULT):
            _windows_file(path)
            # Bounded atomic record publication uses a 16-hex temporary suffix.
            _windows_file(path.with_name(path.name + "." + "a" * 16 + ".tmp"))
    except UnsupportedExecutionRevision:
        return None
    selection.require_binding(capability.instance, capability.manifest["runtime"])
    capability.check_unchanged()
    data = policy.verify_object(capability._root, selection.entry)
    if data != selection.data:
        raise _error("изменились выбранные значения.")
    loaders = [row for row in rows if row["sourcePath"] == mods.LOADER]
    if len(loaders) != 1 or loaders[0]["sha256"] != mods.LOADER_SHA256:
        raise _error("изменился закреплённый загрузчик.")
    loader = loaders[0]["path"]
    native = mods.native_root(inputs)
    if native is None or "=" in str(native / AGENT):
        raise _error("путь адаптера больше не поддерживается.")
    if os.path.lexists(inputs.parent / RECEIPT):
        raise _error("подтверждение уже существует.")
    seed_hash = hashlib.sha256(data).hexdigest()
    config = (FORMAT + "\nloader=" + mods._encode(inputs / loader)
              + "\nconsumerJar=" + mods._encode(inputs / consumer["path"])
              + "\nconsumerSHA=" + consumer["sha256"]
              + "\ninstance=" + mods._encode(selection.instance)
              + "\nseed=" + mods._encode(inputs / policy.SEED_PATH)
              + "\nseedSHA=" + seed_hash
              + "\nworking=" + mods._encode(inputs.parent / WORK)
              + "\nreceipt=" + mods._encode(inputs.parent / RECEIPT) + "\n").encode("ascii")
    if len(config) > mods.MAX_CONFIG:
        raise _error("описание превышает допустимый размер.")
    agent, source = _owned_agent()
    selected = (command[0], "-javaagent:" + str(native / AGENT) + "="
                + mods.OPTIONS_PREFIX + mods._encode(inputs / CONFIG), *command[1:])
    return ConfigPlan(inputs, selection, capability, selected, consumer, loader, source, agent, config)


def confirmed(directory):
    """A run-bound proof of initial values, never a claim about later reloads."""
    from .execution_revision import _json, MAX_MANIFEST
    directory = Path(directory)
    try:
        raw, _ = mods._bytes(directory / "revision.json", MAX_MANIFEST)
        value = _json(raw)
        info = value.get("configurationInputs")
        if (not isinstance(info, dict) or info.get("policy") != policy.POLICY
                or info.get("initialValuesOnly") is not True
                or info.get("seed") != policy.SEED_PATH or info.get("configuration") != CONFIG
                or info.get("receipt") != RECEIPT or info.get("agent") != AGENT):
            return False
        config, _ = mods._bytes(directory / "inputs" / CONFIG, mods.MAX_CONFIG)
        seed, seed_hashes = mods._bytes(directory / "inputs" / policy.SEED_PATH, policy.MAX_PROJECTED_BYTES)
        if policy.project(seed) != seed:
            return False
        seeds = [row for row in value["files"] if row["path"] == policy.SEED_PATH]
        configs = [row for row in value["files"] if row["path"] == CONFIG]
        if (len(seeds) != 1 or any(seeds[0][key] != seed_hashes[key] for key in ("size", "sha256", "sha512"))
                or len(configs) != 1 or configs[0]["sha256"] != hashlib.sha256(config).hexdigest()):
            return False
        # Instance is private descriptor data. Decode the full fixed protocol,
        # and only return a constant marker to the public API.
        lines = config.decode("ascii").split("\n")
        if len(lines) != 10 or not lines[4].startswith("instance=") or lines[9] != "":
            return False
        encoded_instance = lines[4][len("instance="):]
        instance = Path(base64.b64decode(encoded_instance, validate=True).decode("utf-8"))
        if mods._encode(instance) != encoded_instance:
            return False
        wanted = (FORMAT + "\nloader=" + mods._encode(directory / "inputs" / info["loader"])
                  + "\nconsumerJar=" + mods._encode(directory / "inputs" / info["consumer"])
                  + "\nconsumerSHA=" + info["consumerSha256"]
                  + "\ninstance=" + encoded_instance
                  + "\nseed=" + mods._encode(directory / "inputs" / policy.SEED_PATH)
                  + "\nseedSHA=" + seed_hashes["sha256"]
                  + "\nworking=" + mods._encode(directory / WORK)
                  + "\nreceipt=" + mods._encode(directory / RECEIPT) + "\n").encode("ascii")
        output_descriptor, _ = mods._bytes(directory / "config-output.json", 8192)
        if (config != wanted
                or hashlib.sha256(output_descriptor).hexdigest() != info.get("outputDescriptorSha256")):
            return False
        expected = (RECEIPT_FORMAT + "\npolicy=" + policy.POLICY
                    + "\nconfig=" + hashlib.sha256(config).hexdigest()
                    + "\nseed=" + seed_hashes["sha256"] + "\nconsumer=" + info["consumerSha256"] + "\n").encode("ascii")
        receipt, _ = mods._bytes(directory / RECEIPT, 4096)
        return receipt == expected
    except (OSError, ValueError, KeyError, TypeError, UnicodeError):
        return False
