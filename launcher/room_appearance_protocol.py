"""Finite M5 appearance values; only current M4 observations grant authority.

The browser and peer DTOs deliberately contain no paths, account credentials,
Steam identities or arbitrary URLs. PNG bytes travel in a bounded binary tail.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
import hashlib
import re
import struct
import uuid

from . import room_wire
from .room_join_protocol import ADAPTER, RECIPE

FORMAT = "BlockHarborRoomAppearance/1"
PACKET_FORMAT = "BlockHarborAppearancePacket/1"
MANIFEST_FORMAT = "BlockHarborAppearanceManifest/1"
STATUS_FORMAT = "BlockHarborRoomAppearanceStatus/1"
COMMAND_FORMAT = "BlockHarborRoomAppearanceCommands/1"
MAX_PNG = 32 * 1024
MAX_METADATA = 64 * 1024
MAX_PACKET = 4 + MAX_METADATA + MAX_PNG
MAX_MEMBERS = 65
MAX_RUNS = 128
MAX_WARDROBE = 80
MAX_REVISION = 2**53 - 1
SOURCES = frozenset({"main-at-start", "launcher", "game"})
SHARING = frozenset({"local", "room"})
PHASES = frozenset({"preparing", "waiting-game", "ready-local", "waiting-membership", "room-active", "unavailable", "ended"})
REASONS = frozenset({"ready", "waiting", "permission-required", "room-unavailable", "process-ended", "source-changed",
                     "world-changed", "identity-mismatch", "adapter-unavailable", "unsupported", "revision-conflict", "cache-unavailable"})
OPERATIONS = frozenset({"sync", "publish", "blob"})
ERROR = "Состояние внешности этого окна изменилось. Обнови список окон и повтори действие."
_ID = re.compile(r"[a-f0-9]{32}\Z")
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_NAME = re.compile(r"[A-Za-z0-9_]{1,16}\Z")


def require(condition):
    if not condition:
        raise ValueError(ERROR)


def keys(value, expected):
    require(type(value) is dict and set(value) == set(expected))


def identity(value, *, digest=False, optional=False):
    require(optional and value is None or type(value) is str and bool((_HASH if digest else _ID).fullmatch(value)))
    return value


def number(value, low=0, high=MAX_REVISION):
    require(type(value) is int and low <= value <= high)
    return value


def model(value):
    require(type(value) is str and value in {"classic", "slim"})
    return value


def game_profile(value, *, optional=False):
    if optional and value is None:
        return None
    keys(value, {"uuid", "name"})
    require(type(value["uuid"]) is str)
    try:
        require(str(uuid.UUID(value["uuid"])) == value["uuid"])
    except (ValueError, AttributeError):
        raise ValueError(ERROR) from None
    require(type(value["name"]) is str and bool(_NAME.fullmatch(value["name"])))
    return copy.deepcopy(value)


@dataclass(frozen=True)
class AppearanceLaunch:
    """A captured own PNG, never a path that a queued launch can reread."""
    run_id: str
    profile_id: str
    slot: int
    session_id: str
    main_revision: str
    sha256: str | None
    model: str
    png: bytes | None = field(repr=False)
    event_id: str

    def validate(self):
        for value in (self.run_id, self.profile_id, self.session_id, self.event_id):
            identity(value)
        identity(self.main_revision, digest=True)
        identity(self.sha256, digest=True, optional=True)
        number(self.slot, 0, 127)
        model(self.model)
        require(self.png is None if self.sha256 is None else
                type(self.png) is bytes and 0 < len(self.png) <= MAX_PNG and hashlib.sha256(self.png).hexdigest() == self.sha256)
        require(self.sha256 is not None or self.model == "classic")
        if self.png is not None:
            from . import skins
            require(skins._load_skin(self.png).size == (64, 64) and skins.normalized_skin(self.png) == self.png)
        return self


def pack(metadata, png=b""):
    require(type(metadata) is dict and type(png) is bytes and len(png) <= MAX_PNG)
    raw = room_wire.json_bytes(metadata)
    require(0 < len(raw) <= MAX_METADATA)
    return struct.pack("!I", len(raw)) + raw + png


def unpack(raw):
    require(type(raw) is bytes and 4 < len(raw) <= MAX_PACKET)
    size = struct.unpack("!I", raw[:4])[0]
    require(0 < size <= MAX_METADATA and size <= len(raw) - 4)
    metadata = room_wire.loads(raw[4:4 + size], maximum=MAX_METADATA)
    require(type(metadata) is dict and len(raw) - size - 4 <= MAX_PNG)
    return metadata, raw[4 + size:]


def validate_request(operation, metadata, png=b""):
    require(operation in OPERATIONS)
    fields = {"format", "operation"}
    if operation == "publish":
        fields |= {"sessionId", "eventId", "revision", "source", "sharing", "sha256", "model", "size"}
    elif operation == "blob":
        fields |= {"epoch", "revision", "memberId", "sha256"}
    keys(metadata, fields)
    require(metadata["format"] == PACKET_FORMAT and metadata["operation"] == operation)
    if operation == "publish":
        for name in ("sessionId", "eventId"):
            identity(metadata[name])
        number(metadata["revision"], 1)
        require(metadata["source"] in SOURCES and metadata["sharing"] in SHARING)
        identity(metadata["sha256"], digest=True, optional=True)
        model(metadata["model"])
        number(metadata["size"], 0, MAX_PNG)
        require(type(png) is bytes and metadata["size"] == len(png))
        require(not png if metadata["sha256"] is None else bool(png) and hashlib.sha256(png).hexdigest() == metadata["sha256"])
        require(metadata["sharing"] == "room" or metadata["sha256"] is None)
        # Local withdrawal carries no renderable choice; its previous model is
        # harmless. A published clear has one canonical Java representation.
        require(metadata["sha256"] is not None or metadata["sharing"] == "local" or metadata["model"] == "classic")
    elif operation == "blob":
        identity(metadata["epoch"])
        identity(metadata["memberId"])
        identity(metadata["sha256"], digest=True)
        number(metadata["revision"], 1)
        require(png == b"")
    else:
        require(png == b"")
    return copy.deepcopy(metadata)


def validate_manifest(value):
    keys(value, {"format", "epoch", "revision", "hostRunId", "hostSession", "worldSessionId", "members"})
    require(value["format"] == MANIFEST_FORMAT)
    identity(value["epoch"])
    identity(value["worldSessionId"])
    identity(value["hostRunId"])
    identity(value["hostSession"])
    number(value["revision"], 1)
    require(type(value["members"]) is list and len(value["members"]) <= MAX_MEMBERS)
    members, players = set(), set()
    for row in value["members"]:
        keys(row, {"id", "uuid", "name", "sessionId", "revision", "source", "sha256", "model", "size"})
        identity(row["id"])
        identity(row["sessionId"])
        game_profile({key: row[key] for key in ("uuid", "name")})
        require(row["id"] not in members and row["uuid"] not in players)
        members.add(row["id"])
        players.add(row["uuid"])
        number(row["revision"], 1)
        require(row["source"] in SOURCES)
        identity(row["sha256"], digest=True, optional=True)
        model(row["model"])
        number(row["size"], 0, MAX_PNG)
        require(row["size"] == 0 if row["sha256"] is None else row["size"] > 0)
        require(row["sha256"] is not None or row["model"] == "classic")
    return copy.deepcopy(value)


def response(*, manifest=None, png=b"", accepted_revision=None, reason="ready"):
    value = {"format": PACKET_FORMAT, "state": "ok" if reason == "ready" else "unavailable", "reason": reason,
             "manifest": manifest, "sha256": hashlib.sha256(png).hexdigest() if png else None,
             "size": len(png), "acceptedRevision": accepted_revision}
    return pack(validate_response(value, png), png)


def validate_response(value, png=b""):
    keys(value, {"format", "state", "reason", "manifest", "sha256", "size", "acceptedRevision"})
    require(value["format"] == PACKET_FORMAT and value["state"] in {"ok", "unavailable"} and value["reason"] in REASONS)
    require((value["state"] == "ok") == (value["reason"] == "ready"))
    if value["manifest"] is not None:
        validate_manifest(value["manifest"])
    identity(value["sha256"], digest=True, optional=True)
    number(value["size"], 0, MAX_PNG)
    require(type(png) is bytes and len(png) == value["size"])
    require(not png if value["sha256"] is None else bool(png) and hashlib.sha256(png).hexdigest() == value["sha256"])
    if value["acceptedRevision"] is not None:
        number(value["acceptedRevision"], 1)
    require(value["state"] == "ok" or value["manifest"] is None and not png and value["acceptedRevision"] is None)
    return copy.deepcopy(value)


def validate_public_state(value):
    keys(value, {"format", "capability", "main", "sessions", "wardrobe"})
    require(value["format"] == FORMAT)
    cap = value["capability"]
    keys(cap, {"supported", "reason", "recipe", "adapter", "liveGameAcceptance"})
    require(type(cap["supported"]) is bool and cap["reason"] in {"ready", "unsupported", "adapter-unavailable"}
            and cap["supported"] == (cap["reason"] == "ready") and cap["recipe"] == RECIPE and cap["adapter"] == ADAPTER
            and cap["liveGameAcceptance"] == "NOT_RUN")
    primary = value["main"]
    keys(primary, {"revision", "digest", "model", "publicSharingEnabled"})
    identity(primary["revision"], digest=True)
    identity(primary["digest"], digest=True, optional=True)
    model(primary["model"])
    require(type(primary["publicSharingEnabled"]) is bool)
    require(type(value["sessions"]) is list and len(value["sessions"]) <= MAX_RUNS)
    seen = set()
    for row in value["sessions"]:
        keys(row, {"runId", "profileId", "slot", "appearanceSessionId", "revision", "appliedRevision", "source", "skinId",
                   "digest", "model", "sharing", "phase", "reason", "roomJoined", "canSelect", "canMakeMain"})
        for key in ("runId", "profileId", "appearanceSessionId"):
            identity(row[key])
        require(row["runId"] not in seen)
        seen.add(row["runId"])
        number(row["slot"], 0, 127)
        number(row["revision"], 1)
        number(row["appliedRevision"], 0, row["revision"])
        require(row["source"] in SOURCES and row["sharing"] in SHARING and row["phase"] in PHASES and row["reason"] in REASONS)
        if row["skinId"] != "main":
            identity(row["skinId"], optional=True)
        identity(row["digest"], digest=True, optional=True)
        model(row["model"])
        require(all(type(row[key]) is bool for key in ("roomJoined", "canSelect", "canMakeMain")))
        require(cap["supported"] or not row["canSelect"] and not row["canMakeMain"])
        require(row["phase"] not in {"unavailable", "ended"} or not row["canSelect"] and not row["canMakeMain"])
        require(not row["canMakeMain"] or row["digest"] is not None)
        require(row["phase"] != "ended" or not row["canSelect"] and not row["canMakeMain"] and not row["roomJoined"])
    require(type(value["wardrobe"]) is list and len(value["wardrobe"]) <= MAX_WARDROBE)
    seen = set()
    for row in value["wardrobe"]:
        keys(row, {"id", "name", "digest", "model"})
        identity(row["id"])
        identity(row["digest"], digest=True)
        model(row["model"])
        require(row["id"] not in seen and type(row["name"]) is str and 0 < len(row["name"]) <= 60
                and not any(ord(character) < 32 for character in row["name"]))
        seen.add(row["id"])
    return copy.deepcopy(value)
