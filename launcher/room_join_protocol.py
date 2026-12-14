"""Finite M4 public and peer DTOs. None of these values grants local authority."""
from __future__ import annotations

import copy
import re

FORMAT = "BlockHarborRoomJoin/1"
REPLY_FORMAT = "BlockHarborJoinReply/1"
POLICY = "e4steam-0.3.8-minecraft-session-v1"
RECIPE = "minecraft-1.21.1-neoforge-21.1.267"
ADAPTER = "e4steam-0.3.8"
MAX_ITEMS = 64
REASONS = frozenset({"ready", "unsupported", "adapter-unavailable", "restart-required", "steam-unavailable",
    "steam-starting", "open-lan-required", "permission-required", "preparation-required", "room-unavailable",
    "source-changed", "session-changed", "world-changed", "expired", "cancelled", "process-ended", "join-failed",
    "identity-mismatch", "waiting", "joined"})
PHASES = frozenset({"requested", "launching", "awaiting-game", "authorizing", "connecting", "joined",
                   "cancelled", "failed", "revoked", "disconnected"})
TERMINAL = frozenset({"cancelled", "failed", "revoked", "disconnected"})
_ID = re.compile(r"[a-f0-9]{32}\Z")
_HASH = re.compile(r"[a-f0-9]{64}\Z")
INVALID = "Приглашение или выбранный мир изменились. Обнови список миров; оба лаунчера должны быть обновлены."


def require(condition):
    if not condition:
        raise ValueError(INVALID)


def identity(value, *, optional=False, digest=False):
    require(optional and value is None or type(value) is str and ( _HASH if digest else _ID).fullmatch(value) is not None)
    return value


def steam_id(value):
    require(type(value) is str and len(value) == 17 and value.isascii() and value.isdecimal())
    number = int(value)
    require(number >> 56 == 1 and (number >> 52) & 15 == 1 and (number >> 32) & 0xfffff == 1 and number & 0xffffffff)
    return value


def peer_steam_id(peer):
    value = getattr(peer, "peer_id", "")
    require(type(value) is str and value.startswith("steam:"))
    return steam_id(value[6:])


def number(value, low=0, high=2**53-1):
    require(type(value) is int and low <= value <= high)


def keys(value, expected):
    require(type(value) is dict and set(value) == set(expected))


def label(value):
    require(type(value) is str and 1 <= len(value) <= 80 and value == value.strip()
            and not any(ord(c) < 32 or ord(c) == 127 for c in value))


def reason(value):
    require(type(value) is str and value in REASONS)


def reply(state, why, **fields):
    return validate_reply({"format": REPLY_FORMAT, "state": state, "reason": why,
        "worldSessionId": None, "hostSession": None, "alias": None, "ttlSeconds": 0,
        "admissionId": None, "permissionId": None, "identityPolicy": POLICY, **fields})


def validate_reply(value):
    keys(value, {"format", "state", "reason", "worldSessionId", "hostSession", "alias", "ttlSeconds", "admissionId", "permissionId", "identityPolicy"})
    require(value["format"] == REPLY_FORMAT and value["identityPolicy"] == POLICY)
    require(value["state"] in {"unavailable", "permission-required", "ready", "admitted", "joined", "revoked", "expired"})
    reason(value["reason"])
    for key in ("worldSessionId", "hostSession", "alias", "admissionId", "permissionId"):
        identity(value[key], optional=True)
    number(value["ttlSeconds"], 0, 120)
    if value["state"] in {"ready", "admitted", "joined"}:
        require(value["worldSessionId"] is not None and value["hostSession"] is not None and value["permissionId"] is not None)
    if value["alias"] is not None:
        require(value["state"] == "ready" and value["ttlSeconds"] > 0)
    else:
        require(value["ttlSeconds"] == 0)
    if value["state"] in {"admitted", "joined"}:
        require(value["admissionId"] is not None)
    return copy.deepcopy(value)


def validate_public_state(value):
    keys(value, {"format", "capability", "hosts", "rooms", "joins"})
    require(value["format"] == FORMAT)
    cap = value["capability"]
    keys(cap, {"supported", "recipe", "adapter", "liveGameAcceptance", "reason"})
    require(type(cap["supported"]) is bool and cap["recipe"] == RECIPE and cap["adapter"] == ADAPTER
            and cap["liveGameAcceptance"] == "NOT_RUN")
    reason(cap["reason"])
    require(cap["supported"] == (cap["reason"] == "ready"))
    schemas = {
        "hosts": {"offerId", "revision", "peerId", "label", "phase", "reason", "canGrant", "canRevoke"},
        "rooms": {"targetId", "roomId", "offerId", "revision", "peerId", "label", "snapshotId", "phase", "reason", "canJoin", "preparations"},
        "joins": {"id", "targetId", "roomId", "revision", "operationId", "profileId", "label", "runId", "slot", "phase", "reason", "canCancel", "transportConnected", "gameJoined"},
    }
    for group, schema in schemas.items():
        require(type(value[group]) is list and len(value[group]) <= MAX_ITEMS)
        seen = set()
        for row in value[group]:
            keys(row, schema)
            row_id = row["offerId" if group == "hosts" else "targetId" if group == "rooms" else "id"]
            require(row_id not in seen)
            seen.add(row_id)
            for key in schema:
                if key == "id" or key.endswith("Id"):
                    identity(row[key], digest=key == "snapshotId", optional=key == "runId")
            number(row["revision"], 1)
            label(row["label"])
            reason(row["reason"])
            for key in ("canGrant", "canRevoke", "canJoin", "canCancel", "transportConnected", "gameJoined"):
                if key in row:
                    require(type(row[key]) is bool)
            if group == "hosts":
                require(row["phase"] in {"available", "granted", "unavailable"})
                require(not row["canGrant"] or row["phase"] == "available")
                require(not row["canRevoke"] or row["phase"] == "granted")
            elif group == "rooms":
                require(row["phase"] in {"ready", "permission-required", "preparation-required", "unavailable", "unsupported"})
                require(type(row["preparations"]) is list and len(row["preparations"]) <= MAX_ITEMS)
                operations = set()
                for prep in row["preparations"]:
                    keys(prep, {"operationId", "profileId", "label"})
                    identity(prep["operationId"])
                    identity(prep["profileId"])
                    label(prep["label"])
                    require(prep["operationId"] not in operations)
                    operations.add(prep["operationId"])
                require(row["canJoin"] == (row["phase"] == "ready" and bool(row["preparations"])))
            else:
                require(row["phase"] in PHASES)
                if row["slot"] is not None:
                    number(row["slot"], 0, 127)
                require((row["runId"] is None) == (row["slot"] is None))
                require(row["gameJoined"] == (row["phase"] == "joined"))
                if row["gameJoined"]:
                    require(row["transportConnected"] and row["runId"] is not None and not row["canCancel"])
                if row["phase"] in TERMINAL:
                    require(not row["transportConnected"] and not row["canCancel"])
    return copy.deepcopy(value)
