"""Closed M3 message framing, independent of any Steam or socket provider.

Peer identity is deliberately absent. A provider supplies it outside these
bytes. Large descriptions are logical messages split into bounded binary
chunks by :mod:`room_transport`; the codec never opens paths or URLs.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
import struct
from types import MappingProxyType


VERSION = 4
MAGIC = b"BHMR"
PREFIX = struct.Struct("!4sBHI")
MAX_FRAME = 64 * 1024
MAX_HEADER = 4 * 1024
MAX_CHUNK = 48 * 1024
MAX_ROOMS = 256 * 1024
MAX_JOIN = 16 * 1024
MAX_APPEARANCE = 4 + 96 * 1024
MAX_TCP = 16 * 1024
# One bounded TCP segment with the owned bridge's fixed 48-byte envelope.
# The separate physical lane does not wait for file-message chunk handshakes.
MAX_STREAM = 16 * 1024 + 48
# Existing 4 MiB manifest plus up to 4000 exact content IDs and bounded grant
# metadata. Keep this shared by the semantic decoder and the physical sender.
MAX_OFFER = 4 * 1024 * 1024 + 4000 * 70 + 8192
MAX_OBJECT = 512 * 1024 * 1024
MAX_OBJECT_CHUNK = 128 * 1024
MAX_REVISION = 2**53 - 1
MAX_SEQUENCE = (MAX_OFFER + MAX_CHUNK - 1) // MAX_CHUNK
MAX_JSON_DEPTH = 32
MAX_JSON_SEPARATORS = 128 * 1024
REASONS = frozenset({"closed", "changed", "revoked", "unavailable", "forbidden", "invalid"})
_ID = re.compile(r"[0-9a-f]{32}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_COMMON = {"type", "requestId"}
_ROOM = _COMMON | {"roomId", "revision"}
_OBJECT = _ROOM | {"offerId", "objectId"}
_JOIN = _ROOM | {"offerId", "snapshotId", "joinId", "permissionId", "operation"}
_APPEARANCE = _JOIN | {"admissionId", "worldSessionId"}
_SEMANTIC = {
    "rooms-request": _COMMON,
    "rooms": _COMMON,
    "offer-request": _ROOM,
    "offer": _ROOM | {"offerId", "snapshotId"},
    "revoke": _ROOM | {"offerId", "reason"},
    "object-request": _OBJECT | {"offset", "length"},
    "object-data": _OBJECT | {"offset", "length"},
    "object-refused": _OBJECT | {"reason"},
    "join-request": _JOIN,
    "join-response": _JOIN,
    "appearance-request": _APPEARANCE,
    "appearance-response": _APPEARANCE,
    "tcp-request": _COMMON | {"operation"},
    "tcp-response": _COMMON | {"operation"},
}
_SESSION = {"type", "epoch", "peerEpoch"}
_TRANSFER = _SESSION | {"messageId"}
_PHYSICAL = {
    "hello": {"type", "epoch"},
    "ready": _SESSION,
    "begin": _TRANSFER | {"size", "sha256", "header"},
    "chunk": _TRANSFER | {"sequence", "offset"},
    "ack": _TRANSFER | {"sequence", "offset", "frameSha256"},
    "cancel": _TRANSFER | {"reason"},
    "stream": _SESSION | {"sequence"},
    "stream-ack": _SESSION | {"sequence", "frameSha256"},
}


class WireError(ValueError):
    """An untrusted frame violates the finite protocol."""


def _integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise WireError("Integer outside the room protocol bound")


def _text(value, pattern):
    if type(value) is not str or pattern.fullmatch(value) is None:
        raise WireError("Invalid room protocol identifier")


def _object(value):
    if type(value) not in (dict, MappingProxyType):
        raise WireError("A room protocol header must be an object")
    return dict(value)


def _keys(value, schemas):
    value = _object(value)
    kind = value.get("type")
    if type(kind) is not str or kind not in schemas or set(value) != schemas[kind]:
        raise WireError("Unknown room message or unexpected header fields")
    return value, kind


def json_bytes(value):
    """Canonical JSON for already validated protocol values."""
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError) as error:
        raise WireError("Invalid room JSON value") from error


def loads(raw, *, maximum=MAX_HEADER):
    """Bounded UTF-8 JSON with duplicate keys and non-integer numbers refused."""
    if type(raw) is not bytes or not 0 < len(raw) <= maximum:
        raise WireError("Room JSON exceeds its bound")
    # Refuse excessive nesting before the JSON decoder allocates containers.
    # Structural bytes inside escaped strings are data, not nesting controls.
    depth = separators = 0
    quoted = escaped = False
    for char in raw:
        if quoted:
            if escaped:
                escaped = False
            elif char == 92:
                escaped = True
            elif char == 34:
                quoted = False
        elif char == 34:
            quoted = True
        elif char in (91, 123):
            depth += 1
            if depth > MAX_JSON_DEPTH:
                raise WireError("Room JSON nesting exceeds its bound")
        elif char in (93, 125):
            depth -= 1
            if depth < 0:
                raise WireError("Invalid room JSON nesting")
        elif char in (44, 58):
            separators += 1
            if separators > MAX_JSON_SEPARATORS:
                raise WireError("Room JSON item count exceeds its bound")

    def pairs(rows):
        result = {}
        for key, value in rows:
            if key in result:
                raise WireError("Duplicate room JSON field")
            result[key] = value
        return result

    def non_integer(_):
        raise WireError("Room JSON does not accept floating point values")

    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=pairs,
                          parse_float=non_integer, parse_constant=non_integer)
    except (ValueError, UnicodeError, RecursionError) as error:
        raise WireError("Invalid strict room JSON") from error


def message_header(value, size):
    """Validate the complete finite semantic header before allocating a body."""
    _integer(size, 0, MAX_OFFER)
    header, kind = _keys(value, _SEMANTIC)
    for key in ("requestId", "roomId", "offerId", "joinId", "permissionId", "admissionId", "worldSessionId"):
        if key in header:
            _text(header[key], _ID)
    for key in ("snapshotId", "objectId"):
        if key in header:
            _text(header[key], _DIGEST)
    if "revision" in header:
        _integer(header["revision"], 1, MAX_REVISION)
    operations = ({"list", "open", "check", "close"} if kind.startswith("tcp-") else
                  {"sync", "publish", "blob"} if kind.startswith("appearance-") else {"inspect", "admit", "check", "cancel"})
    if "operation" in header and (type(header["operation"]) is not str or header["operation"] not in operations):
        raise WireError("Unknown world join operation")
    if "reason" in header and (type(header["reason"]) is not str or header["reason"] not in REASONS):
        raise WireError("Unknown room refusal reason")
    if "offset" in header:
        _integer(header["offset"], 0, MAX_OBJECT)
        _integer(header["length"], 1, MAX_OBJECT_CHUNK)
        if header["offset"] + header["length"] > MAX_OBJECT:
            raise WireError("Object range exceeds the finite recipe")
    if kind == "rooms":
        if not 0 < size <= MAX_ROOMS:
            raise WireError("Room list exceeds its bound")
    elif kind == "offer":
        if not 0 < size <= MAX_OFFER:
            raise WireError("Room offer exceeds its bound")
    elif kind == "object-data":
        if size != header["length"]:
            raise WireError("Object body does not match the requested range")
    elif kind == "join-response":
        if not 0 < size <= MAX_JOIN:
            raise WireError("World join response exceeds its bound")
    elif kind in {"appearance-request", "appearance-response"}:
        if not 4 < size <= MAX_APPEARANCE:
            raise WireError("Room appearance packet exceeds its bound")
    elif kind in {"tcp-request", "tcp-response"}:
        if not 0 < size <= MAX_TCP:
            raise WireError("TCP control packet exceeds its bound")
    elif size:
        raise WireError("This room message cannot contain a body")
    return header


def message(value, payload=b""):
    if type(payload) is not bytes:
        raise WireError("A room message body must be immutable bytes")
    return message_header(value, len(payload))


def _physical(value, size):
    header, kind = _keys(value, _PHYSICAL)
    for key in ("epoch", "peerEpoch", "messageId"):
        if key in header:
            _text(header[key], _ID)
    if kind == "begin":
        _integer(header["size"], 0, MAX_OFFER)
        _text(header["sha256"], _DIGEST)
        header["header"] = message_header(header["header"], header["size"])
    elif kind in {"chunk", "ack"}:
        _integer(header["sequence"], 1 if kind == "chunk" else 0, MAX_SEQUENCE)
        _integer(header["offset"], 0, MAX_OFFER)
        if kind == "ack":
            _text(header["frameSha256"], _DIGEST)
    elif kind == "cancel":
        if type(header["reason"]) is not str or header["reason"] not in REASONS:
            raise WireError("Unknown transport cancellation reason")
    elif kind in {"stream", "stream-ack"}:
        _integer(header["sequence"], 1, 2**64 - 1)
        if kind == "stream-ack":
            _text(header["frameSha256"], _DIGEST)
    if kind == "chunk":
        if not 0 < size <= MAX_CHUNK or header["offset"] + size > MAX_OFFER:
            raise WireError("Transport chunk exceeds its bound")
    elif kind == "stream":
        if not 0 < size <= MAX_STREAM:
            raise WireError("TCP stream frame exceeds its bound")
    elif size:
        raise WireError("This transport frame cannot contain a body")
    return header


def _freeze(header):
    header = dict(header)
    if "header" in header:
        header["header"] = MappingProxyType(dict(header["header"]))
    return MappingProxyType(header)


@dataclass(frozen=True)
class Frame:
    header: MappingProxyType
    payload: bytes


def encode(header, payload=b""):
    if type(payload) is not bytes:
        raise WireError("A transport body must be immutable bytes")
    header = _physical(header, len(payload))
    raw_header = json_bytes(header)
    if len(raw_header) > MAX_HEADER or PREFIX.size + len(raw_header) + len(payload) > MAX_FRAME:
        raise WireError("Room transport frame exceeds its bound")
    return PREFIX.pack(MAGIC, VERSION, len(raw_header), len(payload)) + raw_header + payload


def decode(raw):
    if type(raw) is not bytes or not PREFIX.size < len(raw) <= MAX_FRAME:
        raise WireError("Invalid room transport frame size")
    magic, version, header_size, body_size = PREFIX.unpack_from(raw)
    if (magic != MAGIC or version != VERSION or not 0 < header_size <= MAX_HEADER
            or body_size > MAX_CHUNK or len(raw) != PREFIX.size + header_size + body_size):
        raise WireError("Invalid room transport envelope")
    header = loads(raw[PREFIX.size:PREFIX.size + header_size])
    header = _physical(header, body_size)
    return Frame(_freeze(header), raw[PREFIX.size + header_size:])
