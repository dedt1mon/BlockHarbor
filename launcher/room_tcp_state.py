"""The finite public TCP DTO; private permits and socket targets never cross it."""
from __future__ import annotations

import copy
import re

from .room_tcp_service import FORMAT, POLICY, RECIPE


ERROR = "Не удалось подтвердить состояние комнаты."
_ID = re.compile(r"[0-9a-f]{32}\Z")
_ADDRESS = re.compile(r"127\.0\.0\.1:([1-9][0-9]{0,4})\Z")


def _require(condition):
    if not condition:
        raise ValueError(ERROR)


def _keys(value, expected):
    _require(type(value) is dict and set(value) == set(expected))


def _id(value):
    _require(type(value) is str and _ID.fullmatch(value) is not None)


def _label(value):
    _require(type(value) is str and 0 < len(value) <= 80 and value.strip() == value
             and not any(ord(char) < 32 or ord(char) == 127 for char in value))


def _name(value):
    # Steam's authenticated carrier accepts 128 Unicode code points and keeps
    # surrounding spaces; a valid friend must not invalidate the entire panel.
    _require(type(value) is str and 0 < len(value) <= 128
             and not any(ord(char) < 32 or ord(char) == 127 for char in value))


def _rows(value, maximum, identity):
    _require(type(value) is list and len(value) <= maximum)
    seen = set()
    for row in value:
        _require(type(row) is dict and identity in row)
        _id(row[identity])
        _require(row[identity] not in seen)
        seen.add(row[identity])
    return value


def validate_state(value):
    """Validate and detach only the DTO accepted by ``ui/room-tcp.js``.

    This is a display boundary, never permission to open a port. Actions still
    resolve their opaque IDs against the service's current owned objects.
    """
    _keys(value, {"format", "supported", "recipe", "identityPolicy", "liveGameAcceptance",
                  "runs", "hosts", "rooms", "connections"})
    _require(value["format"] == FORMAT and type(value["supported"]) is bool and value["recipe"] == RECIPE
             and value["identityPolicy"] == POLICY and value["liveGameAcceptance"] == "NOT_RUN")
    for row in _rows(value["runs"], 128, "runId"):
        _keys(row, {"runId", "profileId", "slot", "label", "state", "worldSessionId", "canHost", "canJoin"})
        _id(row["profileId"])
        _label(row["label"])
        _require(type(row["slot"]) is int and 0 <= row["slot"] < 128 and type(row["state"]) is str
                 and row["state"] in {"waiting", "menu", "open", "remote", "unavailable", "closed"})
        if row["worldSessionId"] is not None:
            _id(row["worldSessionId"])
        _require(type(row["canHost"]) is bool and type(row["canJoin"]) is bool
                 and (not row["canHost"] or row["state"] == "open" and row["worldSessionId"] is not None)
                 and row["canJoin"] == (row["state"] == "menu"))
    for row in _rows(value["hosts"], 8, "id"):
        _keys(row, {"id", "runId", "worldSessionId", "label", "peers"})
        _id(row["runId"])
        _id(row["worldSessionId"])
        _label(row["label"])
        for peer in _rows(row["peers"], 8, "id"):
            _keys(peer, {"id", "name"})
            _name(peer["name"])
    for row in _rows(value["rooms"], 64, "id"):
        _keys(row, {"id", "peerId", "peerName", "label"})
        _id(row["peerId"])
        _name(row["peerName"])
        _label(row["label"])
    for row in _rows(value["connections"], 32, "id"):
        _keys(row, {"id", "roomId", "runId", "label", "address", "phase"})
        _id(row["roomId"])
        _id(row["runId"])
        _label(row["label"])
        _require(type(row["phase"]) is str and row["phase"] in {"waiting-game", "tcp-connected", "closed"})
        if row["address"] is not None:
            match = _ADDRESS.fullmatch(row["address"]) if type(row["address"]) is str else None
            _require(match is not None and int(match[1]) <= 65535 and row["phase"] != "closed")
    return copy.deepcopy(value)
