"""Private route for explicitly selected ordinary FML/NightConfig inputs.

This is separate from the reviewed NeoForge COMMON projection. A selected
seed is immutable, each process receives a writable independent copy, and a
registration receipt is required before any consumer coverage is claimed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import base64
import hashlib
import io
import os
from pathlib import Path
import re
import secrets

from . import execution_config_route as common, execution_mod_route as mods
from . import lifecycle, run_manifest, run_shared_inputs, sessions

FORMAT = "BlockHarborSelectedConfigRoute/1"
POLICY = "fml-selected-ordinary-v1"
RECEIPT_FORMAT = "BlockHarborSelectedConfigReceipt/1"
CONFIG = "a/selected-configs.conf"
RECEIPT = "selected-configs.receipt"
WORK = "selected-config-work"
SEEDS = "qs"
PROPERTY = "-Dblockharbor.selectedConfigs64="
MAX_SELECTED = 128
MAX_ORIGINS = 512
MAX_REGISTRY = 512
MAX_FILE = run_shared_inputs.MAX_FILE_BYTES
MAX_TOTAL = run_shared_inputs.MAX_TOTAL_BYTES
MAX_CONFIG = 256 * 1024
MAX_REPORT = 256 * 1024
SECURE = "libraries/cpw/mods/securejarhandler/3.0.8/securejarhandler-3.0.8.jar"
SECURE_SHA = "945c63d6deafc821616b0380c23867d9b8c2852438f8a6df72732ab933fc587d"
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_ID = re.compile(r"[0-9a-f]{32}\Z")


def _error():
    return ValueError("Не удалось подтвердить отдельные выбранные настройки FML.")


def _encoded(value):
    return base64.b64encode(str(value).encode("utf-8")).decode("ascii")


def _row(rows, source, digest=None):
    found = [row for row in rows if row.get("sourcePath") == source]
    if len(found) != 1 or digest is not None and found[0]["sha256"] != digest:
        return None
    return found[0]


def _selection(manifest, rows=(), datapack_inputs=None):
    delegated = []
    if datapack_inputs is not None:
        from . import execution_datapack_route as packs
        if (datapack_inputs.get("policy") not in {packs.POLICY, packs.ORDER_POLICY}
                or datapack_inputs.get("snapshotId") != hashlib.sha256(run_manifest._canonical(manifest)).hexdigest()):
            raise _error()
        retained = set(datapack_inputs["files"])
        if "orderInput" in datapack_inputs:
            retained.add(datapack_inputs["orderInput"]["path"])
        for entry in manifest["files"]:
            matches = [r for r in rows if r["path"] in retained and r["sourcePath"] == entry["path"]
                       and r["kind"] in {"selected-paxi-zip", "selected-paxi-order-input"}
                       and all(r[k] == entry[k] for k in ("size", "sha256", "sha512"))]
            if len(matches) > 1:
                raise _error()
            if matches:
                delegated.append({"path": entry["path"], "retained": matches[0]["path"],
                                  "kind": matches[0]["kind"], "size": entry["size"], "sha256": entry["sha256"]})
    excluded = {row["path"] for row in delegated}
    rows = [row for row in manifest["files"] if row["kind"] == "config"
            and row["path"] != "config/neoforge-common.toml" and row["path"] not in excluded]
    if len(rows) > MAX_SELECTED or sum(row["size"] for row in rows) > MAX_TOTAL:
        raise _error()
    for row in rows:
        if run_shared_inputs.allowed_path(row["path"]) != "config" or not 0 <= row["size"] <= MAX_FILE:
            raise _error()
    return rows, delegated


def descriptor(directory, info, instance):
    """Encode a fixed bounded protocol; all paths remain private."""
    directory = Path(directory).absolute()
    inputs = directory / "inputs"
    lines = [FORMAT, "run=" + info["runId"], "profile=" + info["profileId"],
             "slot=" + str(info["slot"]), "snapshot=" + info["snapshotId"], "nonce=" + info["nonce"],
             "instance=" + _encoded(instance), "loader=" + _encoded(inputs / info["loader"]),
             "loaderSHA=" + mods.LOADER_SHA256, "consumer=" + _encoded(inputs / info["consumer"]),
             "consumerSHA=" + info["consumerSha256"], "secure=" + _encoded(inputs / info["secure"]),
             "secureSHA=" + SECURE_SHA,
             "worldAgent=" + (_encoded(inputs / info["worldAgent"]) if info["worldAgent"] else "-"),
             "worldSHA=" + (info["worldAgentSha256"] or "-"),
             "receipt=" + _encoded(directory / RECEIPT), "origins=" + str(len(info["origins"]))]
    for row in info["origins"]:
        lines.append("origin=" + _encoded(inputs / row["path"]) + "\t" + row["sha256"])
    lines.append("entries=" + str(len(info["entries"])))
    for row in info["entries"]:
        lines.append("entry=" + str(row["index"]) + "\t" + _encoded(row["path"]) + "\t"
                     + str(row["size"]) + "\t" + row["sha256"] + "\t" + ("toml" if row["supported"] else "unsupported")
                     + "\t" + _encoded(inputs / row["seed"]) + "\t" + _encoded(directory / row["working"]))
    raw = ("\n".join(lines) + "\n").encode("ascii")
    if len(raw) > MAX_CONFIG:
        raise _error()
    return raw


@dataclass(frozen=True)
class SelectedConfigPlan:
    inputs: Path = field(repr=False)
    capability: object = field(repr=False)
    command: tuple = field(repr=False)
    info: dict = field(repr=False)
    config: bytes = field(repr=False)
    selected: tuple = field(repr=False)
    agent: bytes | None = field(repr=False)
    agent_source: str = field(repr=False)

    @property
    def manifest(self):
        return {**self.info, "descriptorSha256": hashlib.sha256(self.config).hexdigest()}

    @property
    def byte_count(self):
        return len(self.config) + len(self.agent or b"") + 2 * sum(row["size"] for row in self.selected)

    @property
    def file_count(self):
        return len(self.selected) + 1 + (self.agent is not None)

    def copy(self):
        from .execution_revision import _path, _write
        self.capability.check_unchanged()
        work = self.inputs.parent / WORK
        work.mkdir()
        run_manifest._ordinary(work, directory=True)
        rows = []
        if self.agent is not None:
            _write(_path(self.inputs, common.AGENT, create=True), self.agent)
            rows.append(_inventory(common.AGENT, self.agent_source, "config-adapter", self.agent))
        _write(_path(self.inputs, CONFIG, create=True), self.config)
        rows.append(_inventory(CONFIG, "generated/selected-configs.conf", "selected-config-route-config", self.config))
        for selected, entry in zip(self.selected, self.info["entries"]):
            lifecycle.check()
            seed = _path(self.inputs, entry["seed"], create=True)
            run_manifest.copy_verified_object(self.capability._root, selected, seed)
            output = io.BytesIO()
            hashes = run_manifest._read_file(seed, maximum=MAX_FILE, output=output, private=True)
            if any(hashes[key] != selected[key] for key in ("size", "sha256", "sha512")):
                raise _error()
            _write(self.inputs.parent / entry["working"], output.getvalue())
            if os.path.samefile(seed, self.inputs.parent / entry["working"]):
                raise _error()
            rows.append({"path": entry["seed"], "sourcePath": selected["path"], "kind": "selected-config-seed",
                         **{key: selected[key] for key in ("size", "sha256", "sha512")}})
        self.capability.check_unchanged()
        return rows

    def verify(self):
        """The seed and mutable file must still be independent at handoff."""
        self.capability.check_unchanged()
        for entry in self.info["entries"]:
            seed, working = self.inputs / entry["seed"], self.inputs.parent / entry["working"]
            for path in (seed, working):
                hashes = run_manifest._read_file(path, maximum=MAX_FILE, private=True)
                if hashes["size"] != entry["size"] or hashes["sha256"] != entry["sha256"]:
                    raise _error()
            if os.path.samefile(seed, working):
                raise _error()


def _inventory(path, source, kind, data):
    return {"path": path, "sourcePath": source, "kind": kind, "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(), "sha512": hashlib.sha512(data).hexdigest()}


def plan(capability, inputs, command, rows, *, common_active=False, datapack_inputs=None):
    """Plan after retained mods and optional world observer have been copied.

    An empty selected list still installs the bounded registration inventory.
    Unsupported registrations are counted, without reading their values.
    """
    from . import execution_neoforge
    from .execution_revision import _windows_file, _windows_path
    if not execution_neoforge.supports_runtime(capability.manifest["runtime"]):
        return None
    inputs = Path(inputs).absolute()
    selected, delegated = _selection(capability.manifest, rows, datapack_inputs)
    consumer = common._consumer(rows, inputs)
    loader = _row(rows, mods.LOADER, mods.LOADER_SHA256)
    secure = _row(rows, SECURE, SECURE_SHA)
    if consumer is None or loader is None or secure is None:
        return None
    origins = [consumer, *[row for row in rows if row["kind"] == "mod"]]
    if len(origins) > MAX_ORIGINS or len({row["path"] for row in origins}) != len(origins):
        return None
    if any(str(arg).startswith(PROPERTY) for arg in command):
        raise _error()
    world = [row for row in rows if row["path"] == "a/world-observer.jar"]
    if len(world) > 1:
        raise _error()
    instance_info = run_manifest._ordinary(capability.instance, directory=True)
    info = {"format": FORMAT, "policy": POLICY, "runId": capability.run_id,
            "profileId": capability.profile_id, "slot": capability.slot, "snapshotId": capability.snapshot_id,
            "instanceIdentity": [instance_info.st_dev, instance_info.st_ino],
            "nonce": secrets.token_hex(32), "agent": common.AGENT, "configuration": CONFIG, "receipt": RECEIPT,
            "loader": loader["path"], "consumer": consumer["path"], "consumerSha256": consumer["sha256"],
            "secure": secure["path"], "worldAgent": world[0]["path"] if world else None,
            "worldAgentSha256": world[0]["sha256"] if world else None,
            "origins": [{"path": row["path"], "sha256": row["sha256"]} for row in origins],
            "entries": [{"index": i, "path": row["path"], "size": row["size"], "sha256": row["sha256"],
                         "seed": f"{SEEDS}/{i:04d}.toml", "working": f"{WORK}/{i:04d}.toml",
                         "supported": row["path"].endswith(".toml")}
                        for i, row in enumerate(selected)], "registryLimit": MAX_REGISTRY, "delegated": delegated}
    raw = descriptor(inputs.parent, info, capability.instance)
    for folder in (inputs / SEEDS, inputs.parent / WORK):
        _windows_path(folder, directory=True)
    for path in (inputs / CONFIG, inputs / common.AGENT, inputs.parent / RECEIPT,
                 *[inputs / row["seed"] for row in info["entries"]],
                 *[inputs.parent / row["working"] for row in info["entries"]]):
        _windows_file(path)
        _windows_file(path.with_name(path.name + "." + "a" * 16 + ".tmp"))
    agent = None
    agent_source = "bundled/execution/blockharbor-config-route.jar"
    if common_active:
        if not any(row["path"] == common.AGENT for row in rows):
            raise _error()
        native = mods.native_root(inputs)
        expected = "-javaagent:" + str(native / common.AGENT) + "=" + mods.OPTIONS_PREFIX + _encoded(inputs / common.CONFIG) if native else None
        if expected is None or list(command).count(expected) != 1:
            raise _error()
        # One ConfigTracker transformer must see the world bootstrap helper's
        # first definition. Move the same already-authorized COMMON agent;
        # loading a second config agent would violate both startup contracts.
        changed = (command[0], expected, PROPERTY + _encoded(inputs / CONFIG),
                   *[argument for argument in command[1:] if argument != expected])
    else:
        agent, agent_source = common._owned_agent()
        native = mods.native_root(inputs)
        if native is None or "=" in str(native / common.AGENT):
            return None
        option = "-javaagent:" + str(native / common.AGENT) + "=selected64/1:" + _encoded(inputs / CONFIG)
        changed = (command[0], option, *command[1:])
    capability.check_unchanged()
    return SelectedConfigPlan(inputs, capability, tuple(changed), info, raw, tuple(selected), agent, agent_source)


def validate_info(info):
    fields = {"format", "policy", "runId", "profileId", "slot", "snapshotId", "nonce", "agent", "configuration", "receipt",
              "loader", "consumer", "consumerSha256", "secure", "worldAgent", "worldAgentSha256", "origins", "entries",
              "registryLimit", "descriptorSha256", "delegated", "instanceIdentity"}
    if (not isinstance(info, dict) or set(info) != fields or info["format"] != FORMAT or info["policy"] != POLICY
            or info["agent"] != common.AGENT or info["configuration"] != CONFIG or info["receipt"] != RECEIPT
            or type(info["slot"]) is not int or not 0 <= info["slot"] < sessions.MAX_RUNS or info["registryLimit"] != MAX_REGISTRY
            or any(not isinstance(info[key], str) or not _ID.fullmatch(info[key]) for key in ("runId", "profileId"))
            or any(not isinstance(info[key], str) or not _HASH.fullmatch(info[key])
                   for key in ("snapshotId", "nonce", "consumerSha256", "descriptorSha256"))
            or (info["worldAgent"] is None) != (info["worldAgentSha256"] is None)
            or info["worldAgent"] not in {None, "a/world-observer.jar"}
            or info["worldAgentSha256"] is not None and not _HASH.fullmatch(info["worldAgentSha256"])
            or not isinstance(info["entries"], list) or len(info["entries"]) > MAX_SELECTED
            or not isinstance(info["origins"], list) or not 1 <= len(info["origins"]) <= MAX_ORIGINS
            or not isinstance(info["delegated"], list) or len(info["delegated"]) > MAX_SELECTED):
        raise _error()
    if (not isinstance(info["instanceIdentity"], list) or len(info["instanceIdentity"]) != 2
            or any(type(value) is not int or value < 0 for value in info["instanceIdentity"])):
        raise _error()
    for key in ("loader", "consumer", "secure"):
        run_manifest._path(info[key])
    for row in info["origins"]:
        if set(row) != {"path", "sha256"} or not _HASH.fullmatch(row["sha256"]):
            raise _error()
        run_manifest._path(row["path"])
    if len({r["path"] for r in info["origins"]}) != len(info["origins"]):
        raise _error()
    for index, row in enumerate(info["entries"]):
        if (set(row) != {"index", "path", "size", "sha256", "seed", "working", "supported"}
                or type(row["index"]) is not int or row["index"] != index
                or type(row["size"]) is not int or not 0 <= row["size"] <= MAX_FILE
                or not _HASH.fullmatch(row["sha256"]) or run_shared_inputs.allowed_path(row["path"]) != "config"
                or row["seed"] != f"{SEEDS}/{index:04d}.toml" or row["working"] != f"{WORK}/{index:04d}.toml"
                or type(row["supported"]) is not bool or row["supported"] != row["path"].endswith(".toml")):
            raise _error()
    if len({r["path"] for r in info["entries"]}) != len(info["entries"]) or sum(r["size"] for r in info["entries"]) > MAX_TOTAL:
        raise _error()
    for row in info["delegated"]:
        if (set(row) != {"path", "retained", "kind", "size", "sha256"}
                or row["kind"] not in {"selected-paxi-zip", "selected-paxi-order-input"}
                or not _HASH.fullmatch(row["sha256"]) or type(row["size"]) is not int or row["size"] < 0):
            raise _error()
        run_manifest._path(row["path"])
        run_manifest._path(row["retained"])
    if len({r["path"] for r in info["delegated"]}) != len(info["delegated"]):
        raise _error()
    return info


def verify_binding(directory, revision, *, instance=None):
    """Validate the companion against an already authenticated revision."""
    directory = Path(directory).absolute()
    info = validate_info(revision["selectedConfigurationInputs"])
    inventory = {row["path"]: row for row in revision["files"]}
    raw, hashes = mods._bytes(directory / "inputs" / CONFIG, MAX_CONFIG)
    if (hashes["sha256"] != info["descriptorSha256"] or CONFIG not in inventory
            or any(inventory[CONFIG][k] != hashes[k] for k in ("size", "sha256", "sha512"))):
        raise _error()
    lines = raw.decode("ascii").splitlines()
    if len(lines) < 18 or not lines[6].startswith("instance="):
        raise _error()
    encoded = lines[6].removeprefix("instance=")
    decoded = base64.b64decode(encoded, validate=True).decode("utf-8")
    if _encoded(decoded) != encoded or not Path(decoded).is_absolute() or instance is not None and Path(decoded) != Path(instance).absolute():
        raise _error()
    if descriptor(directory, info, decoded) != raw:
        raise _error()
    owner = run_manifest._ordinary(Path(decoded), directory=True)
    if [owner.st_dev, owner.st_ino] != info["instanceIdentity"]:
        raise _error()
    for row in info["entries"]:
        selected = inventory.get(row["seed"])
        if selected is None or selected["kind"] != "selected-config-seed" or selected["sourcePath"] != row["path"] or any(selected[k] != row[k] for k in ("size", "sha256")):
            raise _error()
    for row in info["origins"]:
        if inventory.get(row["path"], {}).get("sha256") != row["sha256"]:
            raise _error()
    for key, source, digest in (("loader", mods.LOADER, mods.LOADER_SHA256),
                                ("secure", SECURE, SECURE_SHA), ("consumer", common.CONSUMER, info["consumerSha256"])):
        row = inventory.get(info[key], {})
        if row.get("sourcePath") != source or row.get("sha256") != digest:
            raise _error()
    agent, _ = common._owned_agent()
    if inventory.get(common.AGENT, {}).get("sha256") != hashlib.sha256(agent).hexdigest():
        raise _error()
    if info["worldAgent"] is not None and inventory.get(info["worldAgent"], {}).get("sha256") != info["worldAgentSha256"]:
        raise _error()
    for delegated in info["delegated"]:
        datapacks = revision.get("datapackInputs", {})
        row = inventory.get(delegated["retained"], {})
        paths = [*datapacks.get("files", []), datapacks.get("orderInput", {}).get("path")]
        if (datapacks.get("snapshotId") != info["snapshotId"] or delegated["retained"] not in paths
                or row.get("sourcePath") != delegated["path"] or row.get("kind") != delegated["kind"]
                or any(row.get(k) != delegated[k] for k in ("size", "sha256"))):
            raise _error()
    return info
