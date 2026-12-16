"""Freeze the optional M5 appearance channel into an already owned M4 JVM.

Only the descriptor is an execution input. PNGs remain in this process lease's
private channel, outside the instance, ordinary configuration and M3 inventory.
The coordinator publishes the initial command before spawn; neither a copied
image nor a prepared descriptor proves that Minecraft applied an appearance.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path
import re
import secrets

from . import execution_join_route as joins, execution_world_route as world, execution_neoforge
from . import lifecycle, modfiles, run_manifest

FORMAT = "BlockHarborRoomAppearance/1"
POLICY = "neoforge-quickskin-room-appearance-v1"
CONFIG = "a/room-appearance.json"
CONFIG_SOURCE = "generated/room-appearance.json"
DIRECTORY = "appearance"
DESCRIPTOR = "descriptor.json"
MAX_DESCRIPTOR = 32768
MAX_IPC = 64 * 1024
MAX_PNG = 32768
MAX_CACHE_FILES = 256
QUICKSKIN_SIZE = 6170718
QUICKSKIN_SHA256 = "382174dff844279538894db61b178595a0883a7630feaad0ecc8d3bd9580048b"
ARCHITECTURY_SIZE = 584731
ARCHITECTURY_SHA256 = "aa558d884c9d35399bf5471e042d6be30c32e4a1cf0a5d06a4480ad49dba3ac0"
CSL_SIZE = 192066
CSL_SHA256 = "046736973cb277e872119bf0a77a88eb4b6d5a39cf9e9c3a0e78540d8fdce22f"
# These selectors/renderers are outside the first reviewed 64x64 skin recipe.
# Their ordinary game launch remains available; no M5 private channel is made.
UNSUPPORTED_MOD_IDS = frozenset({"cpm", "custom_player_models", "customplayermodels", "skinss",
                               "skinrestorer", "skinshuffle", "essential", "figura", "ears"})
_ID = re.compile(r"[a-f0-9]{32}\Z")
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_IMAGE = re.compile(r"[a-f0-9]{64}\.png\Z")
_IDENTITY = frozenset({"runId", "profileId", "slot", "snapshotId", "nonce", "sessionId"})
_INFO = _IDENTITY | {"policy", "configuration", "descriptor", "descriptorSha256", "quickSkin", "quickSkinSha256"}


def _error():
    return ValueError("Не удалось подтвердить отдельную внешность этого игрового окна. Перезапусти Minecraft из лаунчера.")


def validate_context(value):
    from .room_appearance_protocol import AppearanceLaunch
    if not isinstance(value, AppearanceLaunch):
        raise _error()
    return value.validate()


def validate_info(value):
    if (not isinstance(value, dict) or set(value) != _INFO or value["policy"] != POLICY
            or value["configuration"] != CONFIG or value["descriptor"] != DIRECTORY + "/" + DESCRIPTOR
            or value["quickSkinSha256"] != QUICKSKIN_SHA256
            or type(value["slot"]) is not int or not 0 <= value["slot"] < 128
            or any(not isinstance(value[key], str) or not _ID.fullmatch(value[key])
                   for key in ("runId", "profileId", "sessionId"))
            or any(not isinstance(value[key], str) or not _HASH.fullmatch(value[key])
                   for key in ("snapshotId", "nonce", "descriptorSha256"))
            or not isinstance(value["quickSkin"], str) or not value["quickSkin"].startswith("m/")
            or len(value["quickSkin"].split("/")) != 2 or not value["quickSkin"].lower().endswith(".jar")):
        raise _error()
    run_manifest._path(value["quickSkin"])
    return dict(value)


def _selected(inputs, rows):
    selected = [row for row in rows if row["kind"] == "mod"]
    quick = [row for row in selected if row["sha256"] == QUICKSKIN_SHA256]
    dependency = [row for row in selected if row["sha256"] == ARCHITECTURY_SHA256]
    if len(quick) > 1 or len(dependency) > 1:
        raise _error()
    if not quick or not dependency:
        return None
    for row, expected_size in ((quick[0], QUICKSKIN_SIZE), (dependency[0], ARCHITECTURY_SIZE)):
        if (row["size"] != expected_size or not row["path"].startswith("m/")
                or len(row["path"].split("/")) != 2 or not row["path"].lower().endswith(".jar")):
            raise _error()
        _, hashes = world._bytes(inputs / row["path"], expected_size)
        if not world._hash_matches(hashes, row):
            raise _error()
    for row in selected:
        path = inputs / row["path"]
        before = run_manifest._ordinary(path, private=True)
        stamp = modfiles.file_stamp(path)
        identifiers = modfiles.mod_info(path, stamp)[0]
        after = run_manifest._ordinary(path, private=True)
        if run_manifest._stamp(before) != run_manifest._stamp(after):
            raise _error()
        if identifiers & UNSUPPORTED_MOD_IDS:
            return None
        # An additional selector or another copy cannot silently coexist with
        # the pinned producer, even if its filename is unrelated.
        if "quickskin" in identifiers and row is not quick[0]:
            return None
        if "architectury" in identifiers and row is not dependency[0]:
            return None
        if {"customskinloader", "custom_skin_loader"} & identifiers:
            if (row["sha256"], row["size"]) != (CSL_SHA256, CSL_SIZE):
                return None
    return quick[0]


@dataclass(frozen=True)
class AppearancePlan:
    inputs: Path = field(repr=False)
    capability: object = field(repr=False)
    context: object = field(repr=False)
    command: tuple = field(repr=False)
    config: bytes = field(repr=False)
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
        return 1

    @property
    def byte_count(self):
        return len(self.config) + len(self.context.png or b"")

    def copy(self):
        from .execution_revision import _path, _write
        self.capability.check_unchanged()
        world._check_parents(self._parents)
        if self._ownership or os.path.lexists(self.directory):
            raise _error()
        self.directory.mkdir(mode=0o700)
        current = run_manifest._ordinary(self.directory, directory=True)
        self._ownership["directory"] = (current.st_dev, current.st_ino)
        self._ownership[DESCRIPTOR] = _write(self.descriptor, self.config)
        for name in ("blobs", "events", "received"):
            target = self.directory / name
            target.mkdir(mode=0o700)
            self._ownership[name] = run_manifest._ordinary(target, directory=True)
        if self.context.png is not None:
            name = "blobs/" + self.context.sha256 + ".png"
            self._ownership[name] = _write(self.directory / name, self.context.png)
        _write(_path(self.inputs, CONFIG, create=True), self.config)
        self.capability.check_unchanged()
        return [{"path": CONFIG, "sourcePath": CONFIG_SOURCE, "kind": "room-appearance-config",
                 "size": len(self.config), "sha256": hashlib.sha256(self.config).hexdigest(),
                 "sha512": hashlib.sha512(self.config).hexdigest()}]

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
        names = {path.name for path in self.directory.iterdir()}
        if not {DESCRIPTOR, "blobs", "events", "received"} <= names <= {
                DESCRIPTOR, "blobs", "events", "received", "commands.json", "status.json"}:
            raise _error()
        for name in ("commands.json", "status.json"):
            if name in names:
                info = run_manifest._ordinary(self.directory / name, private=True)
                if info.st_size > MAX_IPC:
                    raise _error()
        for name in ("blobs", "events", "received"):
            path = self.directory / name
            current = run_manifest._ordinary(path, directory=True)
            if not os.path.samestat(current, self._ownership[name]):
                raise _error()
            count = 0
            for image in path.iterdir():
                lifecycle.check()
                count += 1
                if count > MAX_CACHE_FILES or not _IMAGE.fullmatch(image.name):
                    raise _error()
                info = run_manifest._ordinary(image, private=True)
                if not 0 < info.st_size <= MAX_PNG:
                    raise _error()
        if self.context.png is not None:
            path = self.directory / "blobs" / (self.context.sha256 + ".png")
            raw, _ = world._bytes(path, MAX_PNG)
            if raw != self.context.png:
                raise _error()

    def abort(self):
        """Remove only still-owned unspawned paths; never traverse replacements."""
        try:
            world._check_parents(self._parents)
            current = run_manifest._ordinary(self.directory, directory=True)
            if (current.st_dev, current.st_ino) != self._ownership.get("directory"):
                return
            for name in ("blobs", "events", "received"):
                if name in self._ownership and not os.path.samestat(
                        self._ownership[name], run_manifest._ordinary(self.directory / name, directory=True)):
                    return
            for name, expected in reversed(tuple(self._ownership.items())):
                if name == "directory":
                    continue
                path = self.directory / name
                directory = name in {"blobs", "events", "received"}
                info = run_manifest._ordinary(path, directory=directory, private=not directory)
                if os.path.samestat(expected, info):
                    path.rmdir() if directory else path.unlink()
            self.directory.rmdir()
        except (OSError, ValueError):
            pass


def plan(capability, inputs, command, rows, *, context, join_info):
    from . import execution_lifecycle, execution_mods
    from .execution_revision import _canonical, _windows_file, _windows_path
    context = validate_context(context)
    if (not isinstance(capability, execution_mods.SelectedMods)
            or not execution_neoforge.supports_runtime(capability.manifest["runtime"])):
        raise _error()
    join_info = joins.validate_info(join_info)
    inputs = Path(inputs).absolute()
    if inputs.name != "inputs" or inputs.parent.parent != capability._root / execution_lifecycle.DIRECTORY:
        raise _error()
    binding = (context.run_id, context.profile_id, context.slot)
    owner = execution_lifecycle._read(inputs.parent)
    if (binding != (capability.run_id, capability.profile_id, capability.slot)
            or (owner["runId"], owner["profile"], owner["slot"]) != binding or owner["state"] != "preparing"
            or tuple(join_info[key] for key in ("runId", "profileId", "slot")) != binding
            or join_info["snapshotId"] != capability.snapshot_id):
        raise _error()
    capability.check_unchanged()
    selected = _selected(inputs, rows)
    if selected is None:
        return None
    join_rows = [row for row in rows if row["path"] == joins.CONFIG and row["kind"] == "world-join-config"]
    if len(join_rows) != 1 or join_rows[0]["sha256"] != join_info["descriptorSha256"]:
        raise _error()
    raw, hashes = world._bytes(inputs / joins.CONFIG, joins.MAX_DESCRIPTOR)
    if not world._hash_matches(hashes, join_rows[0]):
        raise _error()
    parents = world._parents(inputs / CONFIG)
    directory = inputs.parent / DIRECTORY
    if os.path.lexists(directory):
        raise _error()
    for path in (directory, directory / "blobs", directory / "events", directory / "received"):
        _windows_path(path, directory=True)
    for path in (inputs / CONFIG, directory / DESCRIPTOR, directory / "commands.json", directory / "status.json",
                 *(directory / name / ("f" * 64 + ".png") for name in ("blobs", "events", "received"))):
        _windows_file(path)
    identity = {"runId": context.run_id, "profileId": context.profile_id, "slot": context.slot,
                "snapshotId": capability.snapshot_id, "nonce": secrets.token_hex(32), "sessionId": context.session_id}
    descriptor = {"format": FORMAT, **identity, "quickSkin": str(inputs / selected["path"]),
                  "quickSkinSha256": QUICKSKIN_SHA256}
    config = _canonical(descriptor)
    if len(config) > MAX_DESCRIPTOR:
        raise _error()
    info = {"policy": POLICY, "configuration": CONFIG, "descriptor": DIRECTORY + "/" + DESCRIPTOR,
            "descriptorSha256": hashlib.sha256(config).hexdigest(), **identity,
            "quickSkin": selected["path"], "quickSkinSha256": QUICKSKIN_SHA256}
    validate_info(info)
    return AppearancePlan(inputs, capability, context, tuple(command), config, info, parents)
