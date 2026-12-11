"""Bind explicitly selected Paxi ZIP suppliers to one run's retained bytes.

This is a supplier route, not a discovery list, pack order or world snapshot.
Only the already selected pinned Paxi/YUNG provider pair can opt in. The
current-run capture supplies authority; a frontend path or snapshot ID cannot.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
import hashlib
from pathlib import Path
import re

from . import execution_mod_route as mods, execution_mods, execution_neoforge
from . import lifecycle, run_datapack_inputs as packs, run_manifest, run_shared_inputs

FORMAT = "BlockHarborExecutionDatapacks/1"
POLICY = "selected-paxi-zip-supplier-v1"
AGENT = "a/datapack-route.jar"
CONFIG = "a/datapack-route.conf"
AGENT_SOURCE = "bundled/execution/blockharbor-datapack-route.jar"
DIRECTORY = "p"
MAX_AGENT = 512 * 1024
MAX_CONFIG = 65536
PAXI = {"size": 102980,
        "sha256": "4b60f8eb3b8b8880eff7c3ac825cde84394848eac3915ed61ade607cdd331ce7",
        "sha512": "ed6a33eb9a4ac6ce4dd0cd03a45aba6068536121ab89cd4040d8c53964d59a7a8ceaee2f3bae13a3df3813eaf8d4fc4f82883e28ac4577b53aa26b750a181699"}
YUNG = {"size": 413763,
        "sha256": "375e0b2f988ab4f5bde182166c0f0b102377adc8f823660c24ade08b0b3cde56",
        "sha512": "7e3cf0b429e8a1c51dca094c2d8eabf12245bb42cbcd8b6e3e54959f931bef93201b81a08d200b417059aaa438e8eb445c3978a09568597bfb588199b7775967"}
SECURE = "libraries/cpw/mods/securejarhandler/3.0.8/securejarhandler-3.0.8.jar"
SECURE_SHA256 = "945c63d6deafc821616b0380c23867d9b8c2852438f8a6df72732ab933fc587d"
MODLAUNCHER = "libraries/cpw/mods/modlauncher/11.0.5/modlauncher-11.0.5.jar"
MODLAUNCHER_SHA256 = "fd9b9fc7cf043d2264ea0113eac6b258f0a71fece5b00e831bfbdf9726c78a24"
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_HASH512 = re.compile(r"[a-f0-9]{128}\Z")


def _error(message):
    return ValueError("Закрепление выбранных ZIP Paxi: " + message)


def _owned_agent():
    from .execution_revision import _json
    root = Path(__file__).absolute().parent.parent
    raw, _ = mods._bytes(root / "launcher/execution_datapack_agent.json", 64 * 1024)
    value = _json(raw)
    if (not isinstance(value, dict)
            or set(value) != {"format", "javaRelease", "file", "size", "sha256", "sha512", "sourceSha256"}
            or value["format"] != "BlockHarborExecutionDatapackAgent/1"
            or type(value["javaRelease"]) is not int or value["javaRelease"] != 21
            or value["file"] != AGENT_SOURCE
            or type(value["size"]) is not int or not 0 < value["size"] <= MAX_AGENT
            or not isinstance(value["sha256"], str) or not _HASH.fullmatch(value["sha256"])
            or not isinstance(value["sha512"], str) or not _HASH512.fullmatch(value["sha512"])
            or not isinstance(value["sourceSha256"], dict) or not 0 < len(value["sourceSha256"]) <= 32
            or any(not isinstance(name, str) or len(name) > 240
                   or not isinstance(digest, str) or not _HASH.fullmatch(digest)
                   for name, digest in value["sourceSha256"].items())):
        raise _error("описание собственного адаптера повреждено.")
    data, hashes = mods._bytes(root / value["file"], MAX_AGENT)
    if any(hashes[key] != value[key] for key in ("size", "sha256", "sha512")):
        raise _error("собственный адаптер повреждён.")
    return data


def _provider(rows, inputs, pin):
    matches = [row for row in rows if row["kind"] == "mod"
               and all(row[key] == pin[key] for key in ("size", "sha256", "sha512"))]
    if len(matches) != 1:
        return None
    row = matches[0]
    if (len(row["path"].split("/")) != 2 or not row["path"].startswith("m/")
            or row["sourcePath"] != "mods/" + row["path"][2:]):
        return None
    actual = run_manifest._read_file(run_manifest._inside(inputs, row["path"]),
                                     maximum=pin["size"], private=True)
    if any(actual[key] != pin[key] for key in ("size", "sha256", "sha512")):
        raise _error("сохранённый поставщик изменился.")
    return row


@dataclass(frozen=True)
class DatapackPlan:
    inputs: Path = field(repr=False)
    capability: execution_mods.SelectedMods = field(repr=False)
    entries: tuple = field(repr=False)
    producer: dict = field(repr=False)
    dependency: dict = field(repr=False)
    command: tuple = field(repr=False)
    agent: bytes = field(repr=False)
    config: bytes = field(repr=False)

    @property
    def paths(self):
        return tuple(f"{DIRECTORY}/{index:04d}.zip" for index in range(len(self.entries)))

    @property
    def file_count(self):
        return len(self.entries) + 2

    @property
    def byte_count(self):
        return sum(row["size"] for row in self.entries) + len(self.agent) + len(self.config)

    @property
    def manifest(self):
        return {"policy": POLICY, "agent": AGENT, "configuration": CONFIG,
                "producer": self.producer["path"], "producerSha256": self.producer["sha256"],
                "dependency": self.dependency["path"], "dependencySha256": self.dependency["sha256"],
                "runId": self.capability.run_id, "profileId": self.capability.profile_id,
                "slot": self.capability.slot, "snapshotId": self.capability.snapshot_id,
                "files": list(self.paths), "runtimeConsumption": "unconfirmed",
                "discovery": "outside-revision", "order": "outside-revision"}

    def copy(self):
        from .execution_revision import _path, _write
        self.capability.check_unchanged()
        rows = []
        for entry, name in zip(self.entries, self.paths):
            lifecycle.check()
            run_manifest.copy_verified_object(self.capability._root, entry,
                                              _path(self.inputs, name, create=True))
            rows.append({"path": name, "sourcePath": entry["path"], "kind": "selected-paxi-zip",
                         **{key: entry[key] for key in ("size", "sha256", "sha512")}})
        for name, source, kind, raw in (
                (AGENT, AGENT_SOURCE, "datapack-adapter", self.agent),
                (CONFIG, "generated/datapack-route.conf", "datapack-route-config", self.config)):
            lifecycle.check()
            _write(_path(self.inputs, name, create=True), raw)
            rows.append({"path": name, "sourcePath": source, "kind": kind, "size": len(raw),
                         "sha256": hashlib.sha256(raw).hexdigest(), "sha512": hashlib.sha512(raw).hexdigest()})
        self.capability.check_unchanged()
        return rows


def plan(capability, inputs, command, rows):
    """Qualify the current selected capture and exact already retained providers."""
    if not isinstance(capability, execution_mods.SelectedMods):
        raise _error("не подтверждён снимок этого запуска.")
    manifest = capability.manifest
    if not execution_neoforge.supports_runtime(manifest["runtime"]):
        return None
    selected = tuple(path for path in run_shared_inputs.manifest_datapack_paths(manifest)
                     if path.startswith("config/paxi/datapacks/"))
    if not selected:
        return None
    # This policy check is essential: a legacy raw config ZIP grants no new
    # supplier authority. Paxi ZIP rows themselves remain kind=config.
    packs.validate_paths(selected)
    inputs = Path(inputs).absolute()
    from . import execution_lifecycle
    from .execution_revision import UnsupportedExecutionRevision, _windows_file
    if (inputs.name != "inputs"
            or inputs.parent.parent != capability._root / execution_lifecycle.DIRECTORY):
        raise _error("папка ревизии относится к другому владельцу.")
    owner = execution_lifecycle._read(inputs.parent)
    if (owner["runId"], owner["profile"], owner["slot"]) != (
            capability.run_id, capability.profile_id, capability.slot):
        raise _error("описание относится к другому игровому запуску.")
    capability.require_binding(run_id=owner["runId"], profile_id=owner["profile"], slot=owner["slot"],
                               instance=capability.instance, runtime=manifest["runtime"])
    capability.check_unchanged()
    producer, dependency = _provider(rows, inputs, PAXI), _provider(rows, inputs, YUNG)
    if producer is None or dependency is None:
        return None
    origins = []
    for source, digest in ((SECURE, SECURE_SHA256), (MODLAUNCHER, MODLAUNCHER_SHA256)):
        provider = [row for row in rows if row["sourcePath"] == source]
        if (len(provider) != 1 or not re.fullmatch(r"j/[0-9]{4}/" + re.escape(source.rsplit("/", 1)[1]), provider[0]["path"])
                or provider[0]["sha256"] != digest):
            return None
        origins.append(provider[0]["path"])
    by_path = {row["path"]: row for row in manifest["files"]}
    entries = tuple(by_path[name] for name in selected)
    if (any(not 0 < row["size"] <= packs.MAX_FILE_BYTES for row in entries)
            or sum(row["size"] for row in entries) > packs.MAX_TOTAL_BYTES):
        raise _error("выбранные ZIP превышают допустимый размер.")
    try:
        for name in (AGENT, CONFIG, *(f"{DIRECTORY}/{index:04d}.zip" for index in range(len(entries)))):
            _windows_file(inputs / name)
        for name in selected:
            _windows_file(capability.instance / name)
    except UnsupportedExecutionRevision:
        return None
    native = mods.native_root(inputs)
    if native is None or "=" in str(native / AGENT):
        raise _error("путь выбранного адаптера больше не поддерживается.")
    lines = [FORMAT, "run=" + capability.run_id, "profile=" + capability.profile_id,
             "slot=" + str(capability.slot), "snapshot=" + capability.snapshot_id,
             "instance=" + mods._encode(capability.instance),
             "producer=" + mods._encode(inputs / producer["path"]),
             "producer-sha256=" + producer["sha256"],
             "secure=" + mods._encode(inputs / origins[0]),
             "modlauncher=" + mods._encode(inputs / origins[1]), "count=" + str(len(entries))]
    lines.extend("pack=" + base64.b64encode(row["path"].encode("utf-8")).decode("ascii")
                 + "|" + str(row["size"]) + "|" + row["sha256"] for row in entries)
    config = ("\n".join(lines) + "\n").encode("ascii")
    if len(config) > MAX_CONFIG:
        raise _error("описание превышает допустимый размер.")
    agent = _owned_agent()
    routed = (command[0], "-javaagent:" + str(native / AGENT) + "=v1:" + mods._encode(inputs / CONFIG),
              *command[1:])
    return DatapackPlan(inputs, capability, entries, producer, dependency, routed, agent, config)
