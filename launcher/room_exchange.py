"""Explicit room grants over an independently authenticated transport.

No constructor, cached state or local preview starts networking. Development's
native provider starts only on explicit Refresh. Controlled providers exercise
this same protocol without being described as live Steam acceptance.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
import queue
import re
import secrets
import tempfile
import threading
import time

from . import friend_worlds, lifecycle, room_content, room_transport, room_wire, run_manifest, run_materialize


FORMAT = "BlockHarborRoomExchange/1"
OFFER_FORMAT = "BlockHarborRoomOffer/1"
MAX_ITEMS = 64
MAX_PENDING = 32
# Requests begin in order, but a chunked M5 request can complete after later
# empty M3/M4 controls. Retain a finite window of completed semantic IDs, scoped
# to the exact authenticated connection handle. The fixed width bounds
# tolerated completion reordering without retaining lifetime-sized history.
REQUEST_REPLAY_WINDOW = 256
_REQUEST_REPLAY_MASK = (1 << REQUEST_REPLAY_WINDOW) - 1
SOURCE_SECONDS = 1.0
ROOM_SECONDS = 5.0
REQUEST_SECONDS = 30.0
PREVIEW_SECONDS = 300.0
MAX_STREAMS = 8
MAX_STREAM_BYTES = 1024**3
STREAM_SECONDS = 30.0
INVALID = "Комната или разрешение изменились. Обнови список и выбери их снова."
UNAVAILABLE = "Обмен с участником сейчас недоступен. Сохранённые файлы оставлены на месте."
_ID = re.compile(r"[0-9a-f]{32}\Z")
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_PEER = re.compile(r"[A-Za-z0-9._:-]{1,128}\Z")
_COMPONENTS = ("execution", "sharedConfigs", "scripts", "serverConfig", "worldResources")


def _id(value):
    if type(value) is not str or not _ID.fullmatch(value):
        raise ValueError(INVALID)
    return value


def _revision(value):
    if type(value) is not int or not 1 <= value < 2**53:
        raise ValueError(INVALID)
    return value


def _peer_id(value):
    if type(value) is not str or not _PEER.fullmatch(value):
        raise ValueError(INVALID)
    return value


def _label(value):
    if (type(value) is not str or not 1 <= len(value) <= 80 or value != value.strip()
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise ValueError(INVALID)
    return value


def _number(value, maximum):
    if type(value) is not int or not 0 <= value <= maximum:
        raise ValueError(INVALID)


def _composition(value, *, unavailable=False):
    statuses = {"complete", "partial"} | ({"unavailable"} if unavailable else set())
    if (type(value) is not dict or set(value) != {"status", "components"}
            or value["status"] not in statuses or type(value["components"]) is not dict
            or set(value["components"]) != set(_COMPONENTS)):
        raise ValueError(INVALID)
    for name, state in value["components"].items():
        if state not in {"observed", "partial", "unavailable"} | ({"not-required"} if name == "scripts" else set()):
            raise ValueError(INVALID)
    if value["status"] == "complete" and any(state not in {"observed", "not-required"} for state in value["components"].values()):
        raise ValueError(INVALID)
    if value["status"] == "unavailable" and any(state != "unavailable" for state in value["components"].values()):
        raise ValueError(INVALID)
    return {"status": value["status"], "components": dict(value["components"])}


def _lost_composition():
    return {"status": "unavailable", "components": {name: "unavailable" for name in _COMPONENTS}}


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _decode(raw, maximum):
    if type(raw) is not bytes or len(raw) > maximum:
        raise ValueError(INVALID)
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError(INVALID)
            result[key] = value
        return result
    def invalid(_value):
        raise ValueError(INVALID)
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=invalid)
    except (UnicodeError, RecursionError, json.JSONDecodeError):
        raise ValueError(INVALID) from None


def _capability(value):
    return room_transport.validate_capability(value)


def validate_preview(value):
    keys = {"previewId", "revision", "label", "fileCount", "byteCount", "peerFileCount", "executableCount", "composition", "files"}
    if type(value) is not dict or set(value) != keys:
        raise ValueError(INVALID)
    _id(value["previewId"])
    _revision(value["revision"])
    _label(value["label"])
    for key in ("fileCount", "peerFileCount", "executableCount"):
        _number(value[key], run_manifest.MAX_FILES)
    _number(value["byteCount"], run_manifest.MAX_BYTES)
    _composition(value["composition"])
    files = value["files"]
    if type(files) is not list or len(files) != value["fileCount"]:
        raise ValueError(INVALID)
    for row in files:
        if type(row) is not dict or set(row) != {"contentId", "path", "kind", "size"}:
            raise ValueError(INVALID)
        if type(row["contentId"]) is not str or not _HASH.fullmatch(row["contentId"]):
            raise ValueError(INVALID)
        run_manifest._path(row["path"])
        if row["kind"] not in {"mod", "config", "script", "datapack"}:
            raise ValueError(INVALID)
        _number(row["size"], run_manifest.MAX_FILE)
    if (len({item["path"] for item in files}) != len(files)
            or sum(item["size"] for item in files) != value["byteCount"]
            or len({item["contentId"] for item in files}) != value["peerFileCount"]
            or value["executableCount"] > value["fileCount"]):
        raise ValueError(INVALID)
    return json.loads(_json(value))


def validate_public_state(value):
    if type(value) is not dict or set(value) != {"format", "capability", "peers", "rooms", "offers", "receives"} or value["format"] != FORMAT:
        raise ValueError(INVALID)
    _capability(value["capability"])
    keys = {
        "peers": {"id", "name", "available"},
        "rooms": {"id", "peerId", "revision", "label", "status", "owned", "fileCount", "byteCount", "composition"},
        "offers": {"id", "peerId", "roomId", "revision", "label", "status", "owned", "fileCount", "byteCount", "peerFileCount", "executableCount", "composition"},
        "receives": {"id", "peerId", "roomId", "offerId", "revision", "label", "phase", "fileCount", "byteCount", "receivedFiles", "receivedBytes", "allowExecutable", "allowCatalog", "roomAvailable", "canPrepare"},
    }
    for category, expected in keys.items():
        rows = value[category]
        if type(rows) is not list or len(rows) > MAX_ITEMS:
            raise ValueError(INVALID)
        seen = set()
        for row in rows:
            if type(row) is not dict or set(row) != expected:
                raise ValueError(INVALID)
            _id(row["id"])
            if row["id"] in seen:
                raise ValueError(INVALID)
            seen.add(row["id"])
            if category == "peers":
                _label(row["name"])
                if type(row["available"]) is not bool:
                    raise ValueError(INVALID)
                continue
            _id(row["peerId"])
            _revision(row["revision"])
            _label(row["label"])
            for name in ("roomId", "offerId"):
                if name in row:
                    _id(row[name])
            _number(row["fileCount"], run_manifest.MAX_FILES)
            _number(row["byteCount"], run_manifest.MAX_BYTES)
            if category == "receives":
                if row["phase"] not in room_content.PHASES:
                    raise ValueError(INVALID)
                for name in ("allowExecutable", "allowCatalog", "roomAvailable", "canPrepare"):
                    if type(row[name]) is not bool:
                        raise ValueError(INVALID)
                _number(row["receivedFiles"], row["fileCount"])
                _number(row["receivedBytes"], row["byteCount"])
                if row["canPrepare"] != (row["phase"] == "ready") or row["phase"] == "ready" and (row["receivedFiles"] != row["fileCount"] or row["receivedBytes"] != row["byteCount"]):
                    raise ValueError(INVALID)
            else:
                if type(row["owned"]) is not bool:
                    raise ValueError(INVALID)
                statuses = {"available", "unavailable", "closed"} if category == "rooms" else {"offered", "accepted", "revoked", "unavailable"}
                if row["status"] not in statuses:
                    raise ValueError(INVALID)
                _composition(row["composition"], unavailable=True)
                if category == "offers":
                    _number(row["peerFileCount"], row["fileCount"])
                    _number(row["executableCount"], row["fileCount"])
    if not value["capability"]["available"] and (any(row["available"] for row in value["peers"])
            or any(row["status"] == "available" for row in value["rooms"])
            or any(row["status"] in {"offered", "accepted"} for row in value["offers"])
            or any(row["roomAvailable"] for row in value["receives"])):
        raise ValueError(INVALID)
    return json.loads(_json(value))


def _descriptor(value, snapshot_id):
    if type(value) is not dict or set(value) != {"format", "label", "manifest", "peerContentIds", "composition"} or value["format"] != OFFER_FORMAT:
        raise ValueError(INVALID)
    manifest = run_manifest.validate_manifest(value["manifest"])
    if snapshot_id != run_manifest.manifest_id(manifest) or not run_materialize.capability(manifest)["supported"]:
        raise ValueError(INVALID)
    _label(value["label"])
    _composition(value["composition"])
    allowed = value["peerContentIds"]
    if (type(allowed) is not list or any(type(item) is not str or not _HASH.fullmatch(item) for item in allowed)
            or allowed != sorted(set(allowed)) or not set(allowed) <= {entry["sha256"] for entry in manifest["files"]}):
        raise ValueError(INVALID)
    return json.loads(_json(dict(value, manifest=manifest)))


@dataclass
class _Pending:
    peer: object
    header: dict
    created: float
    context: object = None
    event: threading.Event = field(default_factory=threading.Event)
    response: object = None
    error: bool = False


@dataclass(frozen=True, eq=False)
class JoinContext:
    """Private current authority, never reconstructed from a browser DTO."""
    service: object
    kind: str
    entry: dict
    peer: object
    snapshot_id: str
    manifest: dict
    target_id: str | None = None


class _PermittedOutput:
    def __init__(self, service, grant, output):
        self.service, self.grant, self.output = service, grant, output

    def write(self, block):
        lifecycle.check()
        with self.service._lock:
            if (self.service._closed or not self.grant["active"]
                    or not self.service.transport.is_current(self.grant["peer"])):
                raise ValueError(UNAVAILABLE)
        return self.output.write(block)


class RoomExchange:
    def __init__(self, store, transport, *, source_resolver, busy=lambda _profile_id: False, discovery=False):
        self.worlds = friend_worlds.FriendWorlds() if discovery else None
        self.store, self.transport, self.source_resolver = store, transport, source_resolver
        self.content = room_content.RoomContent(store, busy=busy)
        self._lock = threading.RLock()
        self._refresh_lock = threading.Lock()
        self._closed = False
        self._stop = threading.Event()
        self._scope = lifecycle.CancellationScope()
        self._thread = None
        self._workers = []
        self._control_queue = queue.Queue(maxsize=16)
        self._object_queue = queue.Queue(maxsize=8)
        self._join_queue = queue.Queue(maxsize=16)
        self._join_handler = None
        self._appearance_queue = queue.Queue(maxsize=16)
        self._appearance_handler = None
        self._tcp_handler = None
        self._stream_handler = None
        self._tcp_queue = queue.Queue(maxsize=16)
        self._source_pending = set()
        self._capability = _capability(transport.capability())
        self._peers, self._previews, self._grants, self._rooms, self._offers = {}, {}, {}, {}, {}
        self._pending, self._seen, self._streams, self._sent_requests = {}, {}, {}, {}
        self._seen_bits = {}
        self._preparing_streams = {}
        self._sources = {}
        self._blocked = set()
        self._receives = self.content.records()
        self._public_peers = {row["payload"]["authenticatedPeerId"]: row["payload"]["peerId"] for row in self._receives}

    def world_state(self):
        with self._lock:
            return self.worlds.state(self.current_peers()) if self.worlds else None

    def ask_for_invite(self, peer_id, token):
        with self._lock:
            if not self.worlds:
                raise ValueError(UNAVAILABLE)
            self.worlds.ask(self._peer(peer_id), token)

    def observe_worlds(self, reports):
        with self._lock:
            if not self.worlds or self._closed:
                return False
            self.worlds.observe(reports)
            return bool(self.worlds.sources and self._thread is None and self.transport.capability()["available"])

    def _peer(self, peer_id):
        _id(peer_id)
        with self._lock:
            peer = next((peer for key, peer in self._peers.items() if self._public_peers.get(key) == peer_id), None)
            if peer is None or peer in self._blocked or not self.transport.is_current(peer):
                raise ValueError(UNAVAILABLE)
            return peer

    def _receive_rows(self):
        rows = self.content.records()
        with self._lock:
            self._receives = rows

    def cached_state(self):
        # Deliberately only already captured metadata. No provider poll, source
        # callback, filesystem hash or SQL query while App builds its state.
        now = time.monotonic()
        capability = _capability(self.transport.capability())
        available = capability["available"]
        with self._lock:
            self._capability = capability
            peers = [{"id": self._public_peers[peer.peer_id], "name": peer.display_name,
                      "available": available and not self._closed and peer not in self._blocked and self.transport.is_current(peer)}
                     for peer in self._peers.values()]
            rooms, offers = [], []
            for grant in self._grants.values():
                live = available and grant["active"] and not self._closed and now - grant["checked"] <= SOURCE_SECONDS and self.transport.is_current(grant["peer"])
                descriptor = grant["descriptor"]
                manifest = descriptor["manifest"]
                common = {"peerId": self._public_peers[grant["peer"].peer_id], "revision": grant["revision"], "label": descriptor["label"],
                          "owned": True, "fileCount": len(manifest["files"]), "byteCount": sum(e["size"] for e in manifest["files"]),
                          "composition": descriptor["composition"] if live else _lost_composition()}
                rooms.append(dict(common, id=grant["roomId"], status="available" if live else "closed"))
                offers.append(dict(common, id=grant["id"], roomId=grant["roomId"], status="offered" if live else "revoked",
                                   peerFileCount=len(descriptor["peerContentIds"]), executableCount=sum(room_content.executable(e) for e in manifest["files"])))
            for room in self._rooms.values():
                live = available and room["active"] and not self._closed and now - room["seen"] <= ROOM_SECONDS and self.transport.is_current(room["peer"])
                rooms.append({"id": room["id"], "peerId": self._public_peers[room["peer"].peer_id], "revision": room["revision"],
                              "label": room["label"], "status": "available" if live else "unavailable", "owned": False,
                              "fileCount": room["fileCount"], "byteCount": room["byteCount"],
                              "composition": room["composition"] if live else _lost_composition()})
            for offer in self._offers.values():
                descriptor = offer["descriptor"]
                manifest = descriptor["manifest"]
                live = available and self._offer_current(offer, now)
                offers.append({"id": offer["id"], "peerId": self._public_peers[offer["peer"].peer_id], "roomId": offer["roomId"],
                               "revision": offer["revision"], "label": descriptor["label"], "status": ("accepted" if offer["accepted"] else "offered") if live else "unavailable",
                               "owned": False, "fileCount": len(manifest["files"]), "byteCount": sum(e["size"] for e in manifest["files"]),
                               "peerFileCount": len(descriptor["peerContentIds"]), "executableCount": sum(room_content.executable(e) for e in manifest["files"]),
                               "composition": descriptor["composition"] if live else _lost_composition()})
            receives = []
            for row in self._receives:
                value = row["payload"]
                manifest = value["manifest"]
                current = next((offer for offer in self._offers.values() if offer["peer"].peer_id == value["authenticatedPeerId"]
                                and offer["remoteRoomId"] == value["remoteRoomId"] and offer["remoteOfferId"] == value["remoteOfferId"]
                                and offer["revision"] == value["revision"] and self._offer_current(offer, now)), None)
                receives.append({"id": row["id"], "peerId": value["peerId"], "roomId": value["roomId"], "offerId": value["offerId"],
                                 "revision": value["revision"], "label": value["label"], "phase": row["phase"],
                                 "fileCount": len(manifest["files"]), "byteCount": sum(e["size"] for e in manifest["files"]),
                                 "receivedFiles": row["received_files"], "receivedBytes": row["received_bytes"],
                                 "allowExecutable": value["allowExecutable"], "allowCatalog": value["allowCatalog"],
                                 "roomAvailable": available and current is not None, "canPrepare": row["phase"] == "ready"})
            return validate_public_state({"format": FORMAT, "capability": capability,
                                          "peers": peers, "rooms": rooms, "offers": offers, "receives": receives})

    def _offer_current(self, offer, now):
        room = self._rooms.get((offer["peer"].peer_id, offer["remoteRoomId"]))
        return (not self._closed and offer["active"] and offer["peer"] not in self._blocked and room is not None
                and self.transport.is_current(offer["peer"])
                and room["peer"] is offer["peer"] and room["active"] and room["revision"] == offer["revision"]
                and now - room["seen"] <= ROOM_SECONDS)

    def preview_host(self, run_id, snapshot_id):
        _id(run_id)
        if type(snapshot_id) is not str or not _HASH.fullmatch(snapshot_id):
            raise ValueError(INVALID)
        source = self.source_resolver(run_id, snapshot_id)
        source.check()
        manifest = run_manifest.validate_manifest(source.manifest)
        if source.snapshot_id != snapshot_id or run_manifest.manifest_id(manifest) != snapshot_id or not run_materialize.capability(manifest)["supported"]:
            raise ValueError(INVALID)
        composition = _composition(source.composition)
        identifier = secrets.token_hex(16)
        label = "Minecraft " + manifest["runtime"]["minecraft"]
        value = validate_preview({"previewId": identifier, "revision": 1, "label": label,
                                  "fileCount": len(manifest["files"]), "byteCount": sum(e["size"] for e in manifest["files"]),
                                  "peerFileCount": len({e["sha256"] for e in manifest["files"]}),
                                  "executableCount": sum(room_content.executable(e) for e in manifest["files"]), "composition": composition,
                                  "files": [{"contentId": e["sha256"], "path": e["path"], "kind": e["kind"], "size": e["size"]} for e in manifest["files"]]})
        with self._lock:
            self._previews = {key: old for key, old in self._previews.items() if time.monotonic() - old["created"] <= PREVIEW_SECONDS}
            if self._closed or len(self._previews) >= MAX_ITEMS:
                raise ValueError(UNAVAILABLE)
            self._previews[identifier] = {"source": source, "manifest": manifest, "dto": value, "created": time.monotonic()}
        return value

    def grant(self, preview_id, revision, peer_id, *, content_ids):
        _id(preview_id)
        _revision(revision)
        peer = self._peer(peer_id)
        with self._lock:
            preview = self._previews.get(preview_id)
            if preview is None or revision != preview["dto"]["revision"] or time.monotonic() - preview["created"] > PREVIEW_SECONDS:
                raise ValueError(INVALID)
            known = {entry["sha256"] for entry in preview["manifest"]["files"]}
            if (type(content_ids) not in (list, tuple) or any(type(item) is not str for item in content_ids)
                    or len(content_ids) != len(set(content_ids)) or not set(content_ids) <= known):
                raise ValueError(INVALID)
            allowed = sorted(content_ids)
            old = next((g for g in self._grants.values() if g["previewId"] == preview_id and g["peer"] is peer), None)
            if old is not None:
                if not old["active"] or old["peer"] is not peer or old["descriptor"]["peerContentIds"] != allowed:
                    raise ValueError(INVALID)
        if old is not None:
            self._check_grant(old, force=True)
            return old["id"]
        preview["source"].check()
        if not self.transport.is_current(peer):
            raise ValueError(UNAVAILABLE)
        identifier, room_id = secrets.token_hex(16), secrets.token_hex(16)
        descriptor = _descriptor({"format": OFFER_FORMAT, "label": preview["dto"]["label"], "manifest": preview["manifest"],
                                  "peerContentIds": allowed, "composition": preview["dto"]["composition"]}, preview["source"].snapshot_id)
        with self._lock:
            if self._closed or len(self._grants) + len(self._offers) >= MAX_ITEMS or len(self._grants) + len(self._rooms) >= MAX_ITEMS or not self.transport.is_current(peer):
                raise ValueError(UNAVAILABLE)
            source_state = self._sources.setdefault(id(preview["source"]),
                {"source": preview["source"], "checked": time.monotonic(), "revoked": False, "lock": threading.Lock()})
            if source_state["revoked"]:
                raise ValueError(INVALID)
            source_state["checked"] = time.monotonic()
            self._grants[identifier] = {"id": identifier, "roomId": room_id, "revision": revision, "peer": peer,
                                        "source": preview["source"], "snapshotId": preview["source"].snapshot_id,
                                        "sourceState": source_state,
                                        "ioLock": threading.Lock(),
                                        "previewId": preview_id, "descriptor": descriptor, "active": True,
                                        "checked": time.monotonic(), "sent": 0}
        return identifier

    def _close_streams(self, offer_id):
        for key in [key for key in self._streams if key[0] == offer_id]:
            stream = self._streams.pop(key)
            stream["handle"].close()

    def revoke(self, offer_id, revision):
        _id(offer_id)
        _revision(revision)
        with self._lock:
            grant = self._grants.get(offer_id)
            if grant is None or grant["revision"] != revision:
                raise ValueError(INVALID)
        self._revoke(grant, "revoked")

    def _revoke(self, grant, reason):
        with self._lock:
            if not grant["active"]:
                return
            grant["active"] = False
            self._close_streams(grant["id"])
            try:
                self.transport.send(grant["peer"], {"type": "revoke", "requestId": self._next_request_id(grant["peer"]),
                                    "roomId": grant["roomId"], "revision": grant["revision"], "offerId": grant["id"], "reason": reason})
            except ValueError:
                pass

    def _check_grant(self, grant, *, force=False):
        with self._lock:
            if not grant["active"] or self._closed or not self.transport.is_current(grant["peer"]):
                raise ValueError(UNAVAILABLE)
            source_state = grant["sourceState"]
        # One current proof per exact source, shared by its recipient grants.
        # The separate lock never holds metadata or provider locks during IO.
        with source_state["lock"]:
            with self._lock:
                if source_state["revoked"] or not grant["active"] or self._closed:
                    raise ValueError(UNAVAILABLE)
                required = force or time.monotonic() - source_state["checked"] >= SOURCE_SECONDS
            if required:
                try:
                    source_state["source"].check()
                except lifecycle.OperationCancelled:
                    raise
                except (OSError, ValueError, RuntimeError):
                    with self._lock:
                        source_state["revoked"] = True
                        related = [item for item in self._grants.values() if item["sourceState"] is source_state]
                    for item in related:
                        self._revoke(item, "changed")
                    raise ValueError(UNAVAILABLE) from None
                with self._lock:
                    if self._closed or source_state["revoked"]:
                        raise ValueError(UNAVAILABLE)
                    source_state["checked"] = time.monotonic()
                    for item in self._grants.values():
                        if item["sourceState"] is source_state and item["active"] and self.transport.is_current(item["peer"]):
                            item["checked"] = source_state["checked"]
            with self._lock:
                if not grant["active"] or not self.transport.is_current(grant["peer"]):
                    raise ValueError(UNAVAILABLE)
                grant["checked"] = source_state["checked"]

    def refresh(self):
        # Only this explicit action may initialize or retry the Steam helper.
        # State reads and the pump use cached provider metadata exclusively.
        with self._refresh_lock:
            self._refresh()

    def _refresh(self):
        with self._lock:
            if self._closed:
                raise ValueError(UNAVAILABLE)
        started = self.transport.refresh()
        capability = _capability(self.transport.capability())
        with self._lock:
            self._capability = capability
        if not started:
            if capability["provider"] == "unavailable":
                raise ValueError("Самостоятельный транспорт комнат пока не подтверждён.")
            self._receive_rows()
            return
        if started:
            with self._lock:
                if self._thread is None:
                    for index, tasks in enumerate((self._control_queue, self._object_queue, self._object_queue, self._join_queue,
                                                   self._appearance_queue, self._appearance_queue, self._tcp_queue)):
                        worker = threading.Thread(target=self._worker, args=(tasks,),
                                                  name=f"bh-room-worker-{index}", daemon=True)
                        self._workers.append(worker)
                        worker.start()
                    self._thread = threading.Thread(target=self._pump, name="bh-room-exchange", daemon=True)
                    self._thread.start()
        with self._lock:
            peers = list(self._peers.values())
        for peer in peers:
            self._request(peer, {"type": "rooms-request", "requestId": secrets.token_hex(16)}, wait=False)
        self._receive_rows()

    def fetch_offer(self, peer_id, room_id, revision):
        peer = self._peer(peer_id)
        _id(room_id)
        _revision(revision)
        with self._lock:
            room = next((row for row in self._rooms.values() if row["id"] == room_id and row["peer"] is peer), None)
            if room is None or not room["active"] or room["revision"] != revision or time.monotonic() - room["seen"] > ROOM_SECONDS:
                raise ValueError(INVALID)
        self._request(peer, {"type": "offer-request", "requestId": secrets.token_hex(16), "roomId": room["remoteId"], "revision": revision}, context=room, wait=False)

    def accept(self, offer_id, revision, *, allow_executable, allow_catalog):
        _id(offer_id)
        _revision(revision)
        if type(allow_executable) is not bool or type(allow_catalog) is not bool:
            raise ValueError(INVALID)
        with self._lock:
            offer = self._offers.get(offer_id)
            if offer is None or offer["revision"] != revision or not self._offer_current(offer, time.monotonic()) or not self.transport.is_current(offer["peer"]):
                raise ValueError(INVALID)
            descriptor = offer["descriptor"]
            payload = {"peerId": self._public_peers[offer["peer"].peer_id], "authenticatedPeerId": offer["peer"].peer_id,
                       "roomId": offer["roomId"], "remoteRoomId": offer["remoteRoomId"],
                       "offerId": offer["id"], "remoteOfferId": offer["remoteOfferId"], "revision": revision,
                       "label": descriptor["label"], "snapshotId": offer["snapshotId"], "manifest": descriptor["manifest"],
                       "peerContentIds": descriptor["peerContentIds"], "allowExecutable": allow_executable, "allowCatalog": allow_catalog}
        identifier = self.content.accept(payload)
        with self._lock:
            offer["accepted"] = True
        self._receive_rows()
        return identifier

    def _request_object(self, value, entry, offset, length):
        with self._lock:
            offer = self._offers.get(value["offerId"])
            if (offer is None or not self._offer_current(offer, time.monotonic())
                    or offer["peer"].peer_id != value["authenticatedPeerId"] or offer["remoteRoomId"] != value["remoteRoomId"]
                    or offer["remoteOfferId"] != value["remoteOfferId"] or offer["revision"] != value["revision"]
                    or offer["snapshotId"] != value["snapshotId"] or entry["sha256"] not in value["peerContentIds"]):
                raise ValueError(UNAVAILABLE)
            peer = offer["peer"]
        return self._request(peer, {"type": "object-request", "requestId": secrets.token_hex(16),
                            "roomId": value["remoteRoomId"], "revision": value["revision"], "offerId": value["remoteOfferId"],
                            "objectId": entry["sha256"], "offset": offset, "length": length}, wait=True)

    def receive(self, target_id, *, status=lambda _message: None, external_hashes=None):
        try:
            return self.content.receive(target_id, request=self._request_object, status=status, external_hashes=external_hashes)
        finally:
            self._receive_rows()

    def resume(self, target_id, *, status=lambda _message: None):
        return self.receive(target_id, status=status)

    def cancel(self, target_id):
        self.content.cancel(target_id)
        self._receive_rows()

    def resolve_received_target(self, target_id, revision):
        return self.content.resolve(target_id, revision)

    def set_join_handler(self, handler):
        with self._lock:
            if self._join_handler is not None and self._join_handler is not handler:
                raise ValueError(INVALID)
            self._join_handler = handler

    def set_appearance_handler(self, handler):
        with self._lock:
            if self._appearance_handler is not None and self._appearance_handler is not handler:
                raise ValueError(INVALID)
            self._appearance_handler = handler

    def set_stream_handler(self, handler):
        with self._lock:
            if self._stream_handler is not None and self._stream_handler is not handler:
                raise ValueError("A game stream handler is already registered")
            self._stream_handler = handler

    def set_tcp_handler(self, handler):
        with self._lock:
            if self._tcp_handler is not None and self._tcp_handler is not handler:
                raise ValueError("A TCP room handler is already registered")
            self._tcp_handler = handler

    def current_peers(self):
        """Trusted local handles and UI aliases; no peer ID can create a handle."""
        with self._lock:
            return tuple((self._public_peers[peer.peer_id], peer) for peer in self._peers.values()
                         if peer not in self._blocked and self.transport.is_current(peer))

    def tcp_request(self, peer, operation, value, *, timeout=3):
        return self._request(peer, {"type": "tcp-request", "operation": operation},
                             payload=room_wire.json_bytes(value), wait=True, timeout=timeout)

    def _send_tcp(self, peer, header, payload):
        with self._lock:
            handler = self._tcp_handler
        value = room_wire.loads(payload, maximum=room_wire.MAX_TCP)
        result, final_check = ({"status": "unavailable"}, lambda: True) if handler is None else handler(peer, header["operation"], value)
        raw = room_wire.json_bytes(result)
        room_wire.message(dict(header, type="tcp-response"), raw)
        # The permission callback rechecks the exact world and connection at
        # the send boundary; a copied UI/remote identifier is never authority.
        if final_check() is not True:
            raw = room_wire.json_bytes({"status": "unavailable"})
        with self._lock:
            if not self._closed and peer not in self._blocked and self.transport.is_current(peer):
                self.transport.send(peer, dict(header, type="tcp-response"), raw)

    def appearance_request(self, membership, operation, metadata, png=b""):
        """Use an owned M4 guest capability, never a browser-provided peer."""
        from .room_appearance_protocol import pack, validate_request
        context = membership.context
        membership.check()
        self.check_join_context(context)
        if context.kind != "guest":
            raise ValueError(INVALID)
        entry = context.entry
        payload = pack(validate_request(operation, metadata, png), png)
        response = self._request(context.peer, {"type": "appearance-request", "requestId": "0" * 32,
            "roomId": entry["remoteRoomId"], "revision": entry["revision"], "offerId": entry["remoteOfferId"],
            "snapshotId": context.snapshot_id, "joinId": membership.join_id, "permissionId": membership.permission_id,
            "admissionId": membership.admission_id, "worldSessionId": membership.world_session_id,
            "operation": operation}, wait=True, timeout=5.0, payload=payload)
        membership.check()
        return response

    def _send_appearance(self, peer, header, payload):
        from .room_appearance_protocol import response
        result = response(reason="room-unavailable")
        final_check = None
        with self._lock:
            handler = self._appearance_handler
        try:
            grant = self._grant_for(peer, header)
            context = self.host_join_context(grant["id"], grant["revision"])
            if context.snapshot_id != header["snapshotId"]:
                raise ValueError(INVALID)
            if handler is not None:
                result, final_check = handler(context, header, payload)
            self.check_join_context(context)
            if final_check is not None:
                final_check()
        except (OSError, ValueError):
            result = response(reason="room-unavailable")
        self.transport.send(peer, dict(header, type="appearance-response"), result)

    def host_join_context(self, offer_id, revision):
        _id(offer_id)
        _revision(revision)
        with self._lock:
            grant = self._grants.get(offer_id)
            if grant is None or grant["revision"] != revision:
                raise ValueError(INVALID)
        self._check_grant(grant, force=True)
        return JoinContext(self, "host", grant, grant["peer"], grant["snapshotId"], grant["descriptor"]["manifest"])

    def guest_join_context(self, target_id, revision):
        value = self.content.join_binding(target_id, revision)
        with self._lock:
            offer = self._offers.get(value["offerId"])
            if (offer is None or not self._offer_current(offer, time.monotonic())
                    or offer["peer"].peer_id != value["authenticatedPeerId"]
                    or offer["remoteRoomId"] != value["remoteRoomId"] or offer["roomId"] != value["roomId"]
                    or offer["remoteOfferId"] != value["remoteOfferId"] or offer["revision"] != revision
                    or offer["snapshotId"] != value["snapshotId"] or offer["descriptor"]["manifest"] != value["manifest"]):
                raise ValueError(UNAVAILABLE)
            return JoinContext(self, "guest", offer, offer["peer"], value["snapshotId"], value["manifest"], target_id)

    def check_join_context(self, context, *, verify_content=False):
        if not isinstance(context, JoinContext) or context.service is not self:
            raise ValueError(INVALID)
        if not self.transport.capability()["available"] or not self.transport.is_current(context.peer):
            raise ValueError(UNAVAILABLE)
        with self._lock:
            entry = context.entry
            owned = self._grants if context.kind == "host" else self._offers
            if owned.get(entry["id"]) is not entry or entry["peer"] is not context.peer or context.peer in self._blocked:
                raise ValueError(UNAVAILABLE)
            if context.kind == "guest" and not self._offer_current(entry, time.monotonic()):
                raise ValueError(UNAVAILABLE)
        if context.kind == "host":
            self._check_grant(entry, force=True)
        elif verify_content:
            if self.content.resolve(context.target_id, entry["revision"]) != context.manifest:
                raise ValueError(UNAVAILABLE)

    def join_targets(self):
        """Cached accepted provenance only; callers still need current contexts."""
        with self._lock:
            return [{"targetId": row["id"], **{key: row["payload"][key] for key in
                     ("roomId", "offerId", "revision", "peerId", "label", "snapshotId")}, "phase": row["phase"]}
                    for row in self._receives]

    def join_request(self, context, join_id, operation, *, permission_id=None):
        self.check_join_context(context)
        if context.kind != "guest":
            raise ValueError(INVALID)
        entry = context.entry
        return self._request(context.peer, {"type": "join-request", "requestId": "0" * 32,
            "roomId": entry["remoteRoomId"], "revision": entry["revision"], "offerId": entry["remoteOfferId"],
            "snapshotId": context.snapshot_id, "joinId": _id(join_id), "operation": operation,
            "permissionId": "0" * 32 if operation == "inspect" else _id(permission_id)}, wait=True, timeout=5.0)

    def _send_join(self, peer, header):
        from .room_join_protocol import reply, validate_reply
        with self._lock:
            handler = self._join_handler
        result = reply("unavailable", "adapter-unavailable")
        try:
            grant = self._grant_for(peer, header)
            context = self.host_join_context(grant["id"], grant["revision"])
            if context.snapshot_id != header["snapshotId"]:
                raise ValueError(INVALID)
            if handler is not None:
                result = handler(context, header["joinId"], header["operation"], header["permissionId"])
        except (OSError, ValueError):
            result = reply("unavailable", "room-unavailable")
        self.transport.send(peer, dict(header, type="join-response"), room_wire.json_bytes(validate_reply(result)))

    def _next_request_id(self, peer):
        # Called under the service lock immediately before transport.enqueue.
        # Chunked request completion is allowed to overtake this enqueue order.
        # A scalar high-water plus fixed bitmap replaces a growing replay set.
        # Responses echo their request without consuming this direction's IDs.
        if not self.transport.is_current(peer):
            raise ValueError(UNAVAILABLE)
        value = self._sent_requests.get(peer, friend_worlds.BASE if self.worlds else 0) + 1
        if value >= 2**128:
            raise ValueError(UNAVAILABLE)
        self._sent_requests[peer] = value
        return f"{value:032x}"

    def _request(self, peer, header, *, context=None, wait, timeout=REQUEST_SECONDS, payload=b""):
        with self._lock:
            if self._closed or peer in self._blocked or not self.transport.is_current(peer) or len(self._pending) >= MAX_PENDING:
                raise ValueError(UNAVAILABLE)
            header = dict(header, requestId=self._next_request_id(peer))
            pending = _Pending(peer, header, time.monotonic(), context=context)
            key = peer, header["requestId"]
            self._pending[key] = pending
            try:
                self.transport.send(peer, header, payload)
            except BaseException:
                self._pending.pop(key, None)
                raise
        if not wait:
            return None
        try:
            while not pending.event.wait(.05):
                lifecycle.check()
                if self._stop.is_set() or time.monotonic() - pending.created > timeout:
                    raise ValueError(UNAVAILABLE)
            lifecycle.check()
            if pending.error or pending.response is None or not self.transport.is_current(peer):
                raise ValueError(UNAVAILABLE)
            return pending.response
        finally:
            with self._lock:
                self._pending.pop(key, None)

    def _invalidate_peer(self, peer):
        with self._lock:
            self._blocked.add(peer)
            if self.worlds:
                self.worlds.discard(peer)
            for grant in self._grants.values():
                if grant["peer"] is peer:
                    grant["active"] = False
                    self._close_streams(grant["id"])
            for row in (*self._rooms.values(), *self._offers.values()):
                if row["peer"] is peer:
                    row["active"] = False
            for key, pending in tuple(self._pending.items()):
                if pending.peer is peer:
                    pending.error = True
                    pending.event.set()
                    if not self.transport.is_current(peer):
                        self._pending.pop(key, None)
            # A current peer blocked for a malformed request stays blocked.
            # Retired handles cannot become current again and need no growing
            # replay/counter history across explicit Steam reconnect attempts.
            if not self.transport.is_current(peer):
                self._blocked.discard(peer)
                self._seen.pop(peer, None)
                self._seen_bits.pop(peer, None)
                self._sent_requests.pop(peer, None)
                if self._peers.get(peer.peer_id) is peer:
                    self._peers.pop(peer.peer_id, None)
            handler = self._stream_handler
        if handler is not None:
            from .room_transport import TransportEvent
            handler(TransportEvent("disconnected", peer))

    def _worker(self, tasks):
        with lifecycle.bind(self._scope):
            while not self._stop.is_set():
                try:
                    callback, arguments, peer, source_key = tasks.get(timeout=.05)
                except queue.Empty:
                    continue
                try:
                    lifecycle.check()
                    callback(*arguments)
                except lifecycle.OperationCancelled:
                    if self._stop.is_set():
                        return
                except (OSError, ValueError, KeyError, TypeError, RuntimeError):
                    if peer is not None:
                        self._invalidate_peer(peer)
                finally:
                    if source_key is not None:
                        with self._lock:
                            self._source_pending.discard(source_key)
                    tasks.task_done()

    def _submit(self, callback, arguments, *, peer=None, object_io=False, source_key=None):
        with self._lock:
            if self._closed:
                raise ValueError(UNAVAILABLE)
            if source_key is not None:
                if source_key in self._source_pending:
                    return
                self._source_pending.add(source_key)
            try:
                (self._object_queue if object_io else self._control_queue).put_nowait((callback, arguments, peer, source_key))
            except queue.Full:
                self._source_pending.discard(source_key)
                raise ValueError(UNAVAILABLE) from None

    def _pump(self):
        next_rooms = 0.0
        while not self._stop.wait(.025):
            try:
                capability = _capability(self.transport.capability())
                with self._lock:
                    self._capability = capability
                events = self.transport.poll(max_events=32)
                for event in events:
                    if event.kind == "connected":
                        public_id = self.content.peer_id(event.peer.peer_id)
                        with self._lock:
                            old = self._peers.get(event.peer.peer_id)
                            if old is not None and old is not event.peer:
                                self._invalidate_peer(old)
                            self._peers[event.peer.peer_id] = event.peer
                            self._public_peers[event.peer.peer_id] = public_id
                        self._request(event.peer, {"type": "rooms-request", "requestId": secrets.token_hex(16)}, wait=False)
                    elif event.kind == "disconnected":
                        self._invalidate_peer(event.peer)
                    elif event.kind == "stream":
                        with self._lock:
                            handler = self._stream_handler
                            accepted = event.peer not in self._blocked and self.transport.is_current(event.peer)
                        if handler is not None and accepted:
                            handler(event)
                        else:
                            self.transport.ack_stream(event)
                    elif event.kind == "frame" and self.transport.is_current(event.peer) and event.peer not in self._blocked:
                        try:
                            self._frame(event.peer, dict(event.header), event.payload)
                        except (OSError, ValueError, KeyError, TypeError, RecursionError):
                            self._invalidate_peer(event.peer)
                with self._lock:
                    for request_id, pending in list(self._pending.items()):
                        if time.monotonic() - pending.created > REQUEST_SECONDS:
                            pending.error = True
                            pending.event.set()
                            self._pending.pop(request_id, None)
                    for key, stream in list(self._streams.items()):
                        if time.monotonic() - stream["touched"] > STREAM_SECONDS:
                            self._streams.pop(key)["handle"].close()
                    grants = [grant for grant in self._grants.values() if grant["active"]]
                for grant in grants:
                    if time.monotonic() - grant["sourceState"]["checked"] >= SOURCE_SECONDS / 2:
                        try:
                            self._submit(self._check_grant, (grant,), source_key=id(grant["source"]))
                        except ValueError:
                            # No successful check is fabricated when the bounded
                            # worker queue is busy. Existing proof simply ages.
                            pass
                if time.monotonic() >= next_rooms:
                    next_rooms = time.monotonic() + 1
                    with self._lock:
                        peers = [peer for peer in self._peers.values() if peer not in self._blocked]
                    for peer in peers:
                        with self._lock:
                            outstanding = any(item.peer is peer and item.header["type"] == "rooms-request" for item in self._pending.values())
                        if not outstanding and self.transport.is_current(peer):
                            self._request(peer, {"type": "rooms-request", "requestId": secrets.token_hex(16)}, wait=False)
            except (OSError, ValueError, RuntimeError):
                # Provider loss cannot fabricate a fresh lease or remove a
                # retained ready target. Explicit Refresh may retry the helper;
                # old connection handles and grants remain revoked.
                with self._lock:
                    peers = list(self._peers.values())
                for peer in peers:
                    self._invalidate_peer(peer)

    def _frame(self, peer, header, payload):
        header = room_wire.message(header, payload)
        kind = header["type"]
        if kind in {"rooms", "offer", "object-data", "object-refused", "join-response", "appearance-response", "tcp-response"}:
            self._response(peer, header, payload)
            return
        with self._lock:
            if self._closed or peer in self._blocked or not self.transport.is_current(peer):
                raise ValueError(UNAVAILABLE)
            sequence = int(header["requestId"], 16)
            highest, bits = self._seen.get(peer, 0), self._seen_bits.get(peer, 0)
            if sequence == 0:
                raise ValueError(INVALID)
            if sequence > highest:
                distance = sequence - highest
                # Never shift by an untrusted 128-bit distance. A large jump
                # discards the entire old finite window in constant space.
                bits = 1 if distance >= REQUEST_REPLAY_WINDOW else ((bits << distance) | 1) & _REQUEST_REPLAY_MASK
                self._seen[peer] = sequence
            else:
                distance = highest - sequence
                if distance >= REQUEST_REPLAY_WINDOW or bits & (1 << distance):
                    raise ValueError(INVALID)
                bits |= 1 << distance
            self._seen_bits[peer] = bits
        if kind == "revoke":
            with self._lock:
                for offer in self._offers.values():
                    if (offer["peer"] is peer and offer["remoteRoomId"] == header["roomId"]
                            and offer["remoteOfferId"] == header["offerId"] and offer["revision"] == header["revision"]):
                        offer["active"] = False
                        room = self._rooms.get((peer.peer_id, header["roomId"]))
                        if room is not None:
                            room["active"] = False
            return
        if kind == "rooms-request":
            self._submit(self._send_rooms, (peer, header), peer=peer)
        elif kind == "offer-request":
            self._submit(self._send_offer, (peer, header), peer=peer)
        elif kind == "object-request":
            self._submit(self._send_object, (peer, header), peer=peer, object_io=True)
        elif kind == "join-request":
            try:
                self._join_queue.put_nowait((self._send_join, (peer, header), peer, None))
            except queue.Full:
                raise ValueError(UNAVAILABLE) from None
        elif kind == "appearance-request":
            try:
                self._appearance_queue.put_nowait((self._send_appearance, (peer, header, payload), peer, None))
            except queue.Full:
                raise ValueError(UNAVAILABLE) from None
        elif kind == "tcp-request":
            try:
                self._tcp_queue.put_nowait((self._send_tcp, (peer, header, payload), peer, None))
            except queue.Full:
                raise ValueError(UNAVAILABLE) from None

    def _send_rooms(self, peer, header):
        with self._lock:
            grants = [grant for grant in self._grants.values() if grant["peer"] is peer and grant["active"]]
        rows = []
        for grant in grants:
            try:
                self._check_grant(grant)
            except ValueError:
                continue
            descriptor = grant["descriptor"]
            rows.append((grant, {"roomId": grant["roomId"], "revision": grant["revision"], "label": descriptor["label"],
                         "fileCount": len(descriptor["manifest"]["files"]), "byteCount": sum(e["size"] for e in descriptor["manifest"]["files"]),
                         "composition": descriptor["composition"]}))
        with self._lock:
            if not self._closed and self.transport.is_current(peer):
                current = [row for grant, row in rows if grant["active"] and time.monotonic() - grant["checked"] <= SOURCE_SECONDS]
                if self.worlds and friend_worlds.supports(header["requestId"]) and peer.peer_id.startswith("steam:"):
                    current = self.worlds.encode(peer, current)
                self.transport.send(peer, {"type": "rooms", "requestId": header["requestId"]}, _json(current))

    def _grant_for(self, peer, header):
        with self._lock:
            grant = next((row for row in self._grants.values() if row["roomId"] == header["roomId"] and row["revision"] == header["revision"]
                          and row["peer"] is peer and row["active"]), None)
            if grant is None or "offerId" in header and grant["id"] != header["offerId"]:
                raise ValueError(INVALID)
        return grant

    def _send_offer(self, peer, header):
        try:
            grant = self._grant_for(peer, header)
            self._check_grant(grant, force=True)
        except (OSError, ValueError):
            # A queued request for a now-closed room is not loss of the other
            # rooms on this authenticated connection. Its list/revoke update
            # expires the old offer; no replacement description is returned.
            return
        with self._lock:
            if not grant["active"] or not self.transport.is_current(peer):
                raise ValueError(UNAVAILABLE)
            self.transport.send(peer, {"type": "offer", "requestId": header["requestId"], "roomId": grant["roomId"],
                                       "revision": grant["revision"], "offerId": grant["id"], "snapshotId": grant["snapshotId"]}, _json(grant["descriptor"]))

    def _send_object(self, peer, header):
        try:
            grant = self._grant_for(peer, header)
        except ValueError:
            self._refuse_object(peer, header)
            return
        with grant["ioLock"]:
            lifecycle.check()
            self._send_object_locked(peer, header)

    def _send_object_locked(self, peer, header):
        try:
            grant = self._grant_for(peer, header)
            entry = next((entry for entry in grant["descriptor"]["manifest"]["files"] if entry["sha256"] == header["objectId"]), None)
            if (entry is None or header["objectId"] not in grant["descriptor"]["peerContentIds"]
                    or header["offset"] + header["length"] > entry["size"]):
                raise ValueError(INVALID)
            key = grant["id"], header["objectId"]
            with self._lock:
                stream = self._streams.get(key)
            if stream is None:
                self._check_grant(grant, force=True)
                with self._lock:
                    if (len(self._streams) + len(self._preparing_streams) >= MAX_STREAMS
                            or sum(item["size"] for item in self._streams.values())
                            + sum(self._preparing_streams.values()) + entry["size"] > MAX_STREAM_BYTES):
                        raise ValueError(UNAVAILABLE)
                    self._preparing_streams[key] = entry["size"]
                handle = None
                try:
                    handle = tempfile.TemporaryFile(mode="w+b")
                    # Copy once from the exact permitted private CAS object.
                    # There is no generic public read-by-hash operation and no
                    # reopening a path returned by a prior content check.
                    objects = run_manifest._object_directory(run_manifest._root(self.store.root))
                    parents = run_manifest._ordinary(objects, directory=True)
                    actual = run_manifest._read_file(objects / entry["sha256"], output=_PermittedOutput(self, grant, handle),
                                                     maximum=entry["size"], private=True)
                    if any(actual[name] != entry[name] for name in ("size", "sha256", "sha512")) or not os.path.samestat(parents, run_manifest._ordinary(objects, directory=True)):
                        raise ValueError(INVALID)
                    self._check_grant(grant, force=True)
                    stream = {"handle": handle, "next": header["offset"], "size": entry["size"], "touched": time.monotonic()}
                    with self._lock:
                        if not grant["active"]:
                            raise ValueError(UNAVAILABLE)
                        self._streams[key] = stream
                except BaseException:
                    if handle is not None:
                        handle.close()
                    raise
                finally:
                    with self._lock:
                        self._preparing_streams.pop(key, None)
            # A fresh authenticated request may reread an already served range
            # after interruption before its local append intent. Permission is
            # the exact immutable object/range, not a remote durable cursor.
            self._check_grant(grant)
            stream["handle"].seek(header["offset"])
            block = stream["handle"].read(header["length"])
            if len(block) != header["length"]:
                raise ValueError(INVALID)
            last = header["offset"] + len(block) == entry["size"]
            self._check_grant(grant, force=last)
            with self._lock:
                if not grant["active"] or not self.transport.is_current(peer) or time.monotonic() - grant["checked"] > SOURCE_SECONDS:
                    raise ValueError(UNAVAILABLE)
                grant["sent"] += len(block)
                if grant["sent"] > 4 * run_manifest.MAX_BYTES:
                    raise ValueError(UNAVAILABLE)
                self.transport.send(peer, dict(header, type="object-data"), block)
                stream["next"] = max(stream["next"], header["offset"] + len(block))
                stream["touched"] = time.monotonic()
                if last:
                    self._streams.pop(key)["handle"].close()
        except lifecycle.OperationCancelled:
            raise
        except (OSError, ValueError):
            self._refuse_object(peer, header)

    def _refuse_object(self, peer, header):
        self.transport.send(peer, {name: header[name] for name in ("requestId", "roomId", "revision", "offerId", "objectId")} |
                            {"type": "object-refused", "reason": "unavailable"})

    def _response(self, peer, header, payload):
        with self._lock:
            key = peer, header["requestId"]
            pending = self._pending.get(key)
        if pending is None:
            return  # Late response/cancelled request grants no authority.
        expected = pending.header
        if pending.peer is not peer:
            raise ValueError(INVALID)
        if expected["type"] == "rooms-request":
            if header["type"] != "rooms":
                raise ValueError(INVALID)
            rows = _decode(payload, room_wire.MAX_ROOMS)
            if type(rows) is dict and self.worlds and friend_worlds.supports(header["requestId"]):
                with self._lock:
                    if self._closed or peer in self._blocked or not self.transport.is_current(peer):
                        return
                    self.worlds.receive(peer, int(header["requestId"], 16), rows)
                    rows = rows["rooms"]
            self._rooms_response(peer, rows)
        elif expected["type"] == "offer-request":
            if (header["type"] != "offer" or header["roomId"] != expected["roomId"] or header["revision"] != expected["revision"]):
                raise ValueError(INVALID)
            descriptor = _descriptor(_decode(payload, room_wire.MAX_OFFER), header["snapshotId"])
            room = pending.context
            if (descriptor["label"] != room["label"] or descriptor["composition"] != room["composition"]
                    or len(descriptor["manifest"]["files"]) != room["fileCount"]
                    or sum(e["size"] for e in descriptor["manifest"]["files"]) != room["byteCount"]):
                raise ValueError(INVALID)
            with self._lock:
                if not room["active"] or room["peer"] is not peer:
                    raise ValueError(INVALID)
                old = next((offer for offer in self._offers.values() if offer["peer"] is peer and offer["remoteRoomId"] == header["roomId"]
                            and offer["remoteOfferId"] == header["offerId"] and offer["revision"] == header["revision"]), None)
                if old is not None:
                    if old["descriptor"] != descriptor or not old["active"]:
                        raise ValueError(INVALID)
                else:
                    if len(self._offers) + len(self._grants) >= MAX_ITEMS:
                        raise ValueError(UNAVAILABLE)
                    identifier = secrets.token_hex(16)
                    self._offers[identifier] = {"id": identifier, "peer": peer, "roomId": room["id"], "remoteRoomId": header["roomId"],
                                               "remoteOfferId": header["offerId"], "revision": header["revision"], "snapshotId": header["snapshotId"],
                                               "descriptor": descriptor, "active": True, "accepted": False}
        elif expected["type"] == "join-request":
            from .room_join_protocol import validate_reply
            if header != dict(expected, type="join-response"):
                raise ValueError(INVALID)
            pending.response = validate_reply(room_wire.loads(payload, maximum=room_wire.MAX_JOIN))
        elif expected["type"] == "appearance-request":
            from .room_appearance_protocol import unpack, validate_response
            if header != dict(expected, type="appearance-response"):
                raise ValueError(INVALID)
            metadata, png = unpack(payload)
            pending.response = (validate_response(metadata, png), png)
        elif expected["type"] == "tcp-request":
            if header != dict(expected, type="tcp-response"):
                raise ValueError(INVALID)
            pending.response = room_wire.loads(payload, maximum=room_wire.MAX_TCP)
        else:
            common = ("roomId", "revision", "offerId", "objectId")
            if any(header.get(name) != expected[name] for name in common):
                raise ValueError(INVALID)
            if header["type"] == "object-refused":
                pending.error = True
            elif (header["type"] != "object-data" or header["offset"] != expected["offset"]
                  or header["length"] != expected["length"] or len(payload) != expected["length"]):
                raise ValueError(INVALID)
            else:
                pending.response = payload
        pending.event.set()
        with self._lock:
            self._pending.pop(key, None)

    def _rooms_response(self, peer, rows):
        if type(rows) is not list or len(rows) > MAX_ITEMS:
            raise ValueError(INVALID)
        current = set()
        for row in rows:
            if type(row) is not dict or set(row) != {"roomId", "revision", "label", "fileCount", "byteCount", "composition"}:
                raise ValueError(INVALID)
            _id(row["roomId"])
            _revision(row["revision"])
            _label(row["label"])
            _number(row["fileCount"], run_manifest.MAX_FILES)
            _number(row["byteCount"], run_manifest.MAX_BYTES)
            _composition(row["composition"])
            if row["roomId"] in current:
                raise ValueError(INVALID)
            current.add(row["roomId"])
        with self._lock:
            for row in rows:
                key = peer.peer_id, row["roomId"]
                old = self._rooms.get(key)
                if old is not None:
                    # Lost or changed lease is terminal for this room ID. A
                    # fresh source/grant must mint a fresh room, never revive it.
                    if (old["peer"] is not peer or not old["active"] or time.monotonic() - old["seen"] > ROOM_SECONDS
                            or old["revision"] != row["revision"]
                            or any(old[name] != row[name] for name in ("label", "fileCount", "byteCount", "composition"))):
                        raise ValueError(INVALID)
                    old["seen"] = time.monotonic()
                else:
                    if len(self._rooms) + len(self._grants) >= MAX_ITEMS:
                        raise ValueError(UNAVAILABLE)
                    self._rooms[key] = dict(row, id=secrets.token_hex(16), remoteId=row["roomId"], peer=peer,
                                            active=True, seen=time.monotonic())
            for key, row in self._rooms.items():
                if row["peer"] is peer and row["remoteId"] not in current:
                    row["active"] = False

    def close(self, timeout=2):
        deadline = time.monotonic() + max(0, min(float(timeout), 2))
        with self._lock:
            self._closed = True
            self._stop.set()
            peers = list(self._peers.values())
        self._scope.cancel()
        for peer in peers:
            self._invalidate_peer(peer)
        self.transport.close()
        for thread in [self._thread, *self._workers]:
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=max(0, deadline - time.monotonic()))
