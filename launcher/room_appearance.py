"""M5 per-window choices and current-room relay over authenticated M4 admissions.

Primary appearance is a future-launch preference. A session selection remains
in its owned process lease; only an explicit compare-and-swap promotes it.
"""
from __future__ import annotations

import copy
from contextlib import nullcontext
import hashlib
import os
import queue
import secrets
import threading
import time

from . import lifecycle, room_wire, skins
from .room_appearance_adapter import AppearanceBridge
from .room_appearance_cache import read_wardrobe, pixel_png, normalized
from .room_appearance_protocol import (AppearanceLaunch, FORMAT, MANIFEST_FORMAT, MAX_RUNS, MAX_WARDROBE,
    PACKET_FORMAT, REASONS, identity, model, number, require, response, unpack,
    validate_manifest, validate_public_state, validate_request)
from .room_join_adapter import _read


def _primary(values):
    digest = values.get("skinDigest") or None
    identity(digest, digest=True, optional=True)
    skin_model = model(values.get("model", "classic"))
    # The promotion dialog describes publication as well as pixels. Bind its
    # reviewed privacy choice so another settings window cannot change it
    # between review and this explicit compare-and-swap.
    revision = hashlib.sha256(room_wire.json_bytes({"digest": digest, "model": skin_model,
        "publicSharingEnabled": values.get("skinSharingEnabled", "1") == "1"})).hexdigest()
    return {"revision": revision, "digest": digest, "model": skin_model}


def _reason(error, fallback="room-unavailable"):
    value = getattr(error, "reason", fallback)
    return value if value in REASONS else "waiting" if value in {"steam-starting", "steam-unavailable", "open-lan-required"} else fallback


class RoomAppearance:
    def __init__(self, store, joins, *, support=None, bridge_factory=AppearanceBridge):
        self.store, self.joins, self.exchange = store, joins, joins.exchange
        self.capability = copy.deepcopy(joins.capability if support is None else support)
        self.bridge_factory = bridge_factory
        self._lock = threading.RLock()
        self._stop, self._wake = threading.Event(), threading.Event()
        self._scope = lifecycle.CancellationScope()
        self._runs, self._rooms = {}, {}
        self._thread, self._workers = None, []
        self._tasks, self._queued = queue.Queue(maxsize=16), set()
        self._handler = self._host_request
        self.exchange.set_appearance_handler(self._handler)

    def _main(self):
        with self.store.connection() as db:
            values = self.store.appearance_values(db)
        return {**_primary(values), "publicSharingEnabled": values.get("skinSharingEnabled", "1") == "1"}

    def capture_primary(self):
        self._migrate_legacy()
        primary = self._main()
        # Concurrent edits may defeat migration while the old fallback stays
        # active. Optional M5 must not silently turn that existing PNG into a
        # default-skin clear for this launch.
        require(primary["digest"] is not None or not os.path.lexists(self.store.root / "skin.png"))
        png = read_wardrobe(self.store.root, primary["digest"], primary["model"]) if primary["digest"] else None
        return {"mainRevision": primary["revision"], "sha256": hashlib.sha256(png).hexdigest() if png else None,
                "model": primary["model"] if png is not None else "classic", "png": png}

    def _migrate_legacy(self):
        """Preserve the existing skin.png fallback without overwriting a newer main."""
        for _attempt in range(2):
            with self.store.connection() as db:
                previous = self.store.appearance_values(db)
            if previous.get("skinDigest"):
                return
            legacy = self.store.root / "skin.png"
            if not os.path.lexists(legacy):
                return
            pixels = normalized(_read(legacy, 1024 * 1024), previous.get("model", "classic"))
            digest = skins.save_texture(self.store.root, pixels)
            with getattr(self.store, "local_lock", nullcontext()):
                committed = False
                with self.store.connection() as db:
                    db.execute("BEGIN IMMEDIATE")
                    current = self.store.appearance_values(db)
                    if current == previous and not current.get("skinDigest"):
                        db.execute("REPLACE INTO settings VALUES (?, ?)", (self.store.player_key("skinDigest"), digest))
                        committed = True
                if committed:
                    remember = getattr(self.store, "remember", None)
                    if callable(remember):
                        remember({"skinDigest": digest})
                    return

    def prepare_run(self, run_id, profile_id, slot, primary, *, player_name=None):
        context = AppearanceLaunch(run_id, profile_id, slot, secrets.token_hex(16), primary["mainRevision"],
                                   primary["sha256"], primary["model"], primary["png"], secrets.token_hex(16)).validate()
        with self._lock:
            require(run_id not in self._runs and not self._stop.is_set())
            if len(self._runs) >= MAX_RUNS:
                previous = next((key for key, row in self._runs.items() if row["phase"] == "ended"), None)
                require(previous is not None)
                self._runs.pop(previous)
            self._runs[run_id] = {"runId": run_id, "profileId": profile_id, "slot": slot,
                "appearanceSessionId": context.session_id, "revision": 1, "appliedRevision": 0,
                "source": "main-at-start", "skinId": "main", "digest": context.sha256, "model": context.model,
                "sharing": "local", "phase": "preparing", "reason": "waiting", "roomJoined": False,
                "playerName": player_name,
                "capture": context, "png": context.png, "eventId": context.event_id, "bridge": None,
                "commandLock": threading.RLock(), "attached": False, "dirty": True, "lastCommand": 0.0,
                "lastEvent": 0, "lastEventId": None, "localPlayer": None, "observed": 0.0,
                "roster": {"revision": 1, "scope": None, "players": []}, "roomEpoch": None,
                "manifestRevision": 0, "manifestStamp": None,
                "membership": None, "published": None, "lastNetwork": 0.0}
        return context

    def register(self, plan):
        context = plan.context.validate()
        with self._lock:
            row = self._runs.get(context.run_id)
            require(row is not None and row["capture"] is context and row["bridge"] is None)
        bridge = self.bridge_factory(plan, self.joins.adapters.get(context.run_id))
        with row["commandLock"]:
            with self._lock:
                require(row["phase"] == "preparing" and not self._stop.is_set())
                row.update(bridge=bridge, phase="waiting-game")
            self._command(row, before_spawn=True)
        self.activate()
        return bridge

    def launch_context(self, run_id):
        with self._lock:
            row = self._runs.get(run_id)
            require(row is not None and row["phase"] == "preparing" and not self._stop.is_set())
            return row["capture"]

    def attach(self, run_id):
        with self._lock:
            row = self._runs.get(run_id)
            if row is None:
                return
            row["attached"] = True
            if row["bridge"] is None:
                row.update(phase="unavailable", reason="adapter-unavailable")
        self._wake.set()

    def process_ended(self, run_id):
        with self._lock:
            row = self._runs.get(run_id)
        if row is None:
            return
        with row["commandLock"]:
            with self._lock:
                row.update(phase="ended", reason="process-ended", roomJoined=False, membership=None, png=None,
                           published=None, localPlayer=None)
                self._rooms = {key: value for key, value in self._rooms.items() if key[0] != run_id}
            if row["bridge"] is not None:
                try:
                    row["bridge"].close()
                except (OSError, ValueError):
                    pass

    def activate(self):
        with self._lock:
            if self._thread is not None or self._stop.is_set():
                return
            for index in range(2):
                worker = threading.Thread(target=self._network_worker, name=f"bh-appearance-network-{index}", daemon=True)
                self._workers.append(worker)
                worker.start()
            self._thread = threading.Thread(target=self._monitor, name="bh-room-appearance", daemon=True)
            self._thread.start()

    def refresh(self):
        # A cosmetic view never starts/restarts the independent Steam helper.
        self.activate()
        self._wake.set()

    def cached_state(self):
        primary = self._main()
        with self.store.connection() as db:
            wardrobe = [{key: row[key] for key in ("id", "name", "digest", "model")}
                        for row in self.store.wardrobe_rows(db, limit=MAX_WARDROBE)]
        now = time.monotonic()
        with self._lock:
            rows = []
            for row in self._runs.values():
                public = {key: row[key] for key in ("runId", "profileId", "slot", "appearanceSessionId", "revision", "appliedRevision",
                    "source", "skinId", "digest", "model", "sharing", "phase", "reason", "roomJoined")}
                fresh = row["observed"] > 0 and now - row["observed"] <= 5
                if not fresh and public["phase"] in {"ready-local", "room-active", "waiting-membership"}:
                    public.update(phase="waiting-game", reason="waiting", roomJoined=False)
                ready = self.capability["supported"] and fresh and public["phase"] in {"ready-local", "room-active", "waiting-membership"}
                public.update(canSelect=ready, canMakeMain=ready and row["digest"] is not None)
                rows.append(public)
        return validate_public_state({"format": FORMAT, "capability": self.capability, "main": primary, "sessions": rows, "wardrobe": wardrobe})

    def _selected(self, run_id, session_id, expected_revision):
        identity(run_id)
        identity(session_id)
        number(expected_revision, 1)
        with self._lock:
            row = self._runs.get(run_id)
            require(self.capability["supported"] and row is not None and row["appearanceSessionId"] == session_id
                    and row["revision"] == expected_revision and row["phase"] in {"ready-local", "room-active", "waiting-membership"}
                    and time.monotonic() - row["observed"] <= 5 and row["bridge"] is not None)
        row["bridge"].read()
        return row

    def select(self, run_id, session_id, expected_revision, skin_id, expected_main_revision):
        identity(expected_main_revision, digest=True)
        row = self._selected(run_id, session_id, expected_revision)
        with row["commandLock"]:
            self._selected(run_id, session_id, expected_revision)
            if skin_id == "main":
                primary = self.capture_primary()
                require(primary["mainRevision"] == expected_main_revision)
                png, skin_model = primary["png"], primary["model"]
            else:
                identity(skin_id)
                with self.store.connection() as db:
                    saved = self.store.wardrobe_rows(db, skin_id=skin_id).fetchone()
                require(saved is not None)
                png, skin_model = read_wardrobe(self.store.root, saved["digest"], saved["model"]), saved["model"]
            digest = row["bridge"].cache.put_pixels(png, skin_model)[0] if png is not None else None
            with self._lock:
                row.update(revision=row["revision"] + 1, source="launcher", skinId=skin_id, digest=digest,
                           model=skin_model, png=png, eventId=secrets.token_hex(16), dirty=True)
            self._command(row)
        self._wake.set()

    def apply_player_skin(self, player_name):
        """Follow an explicit change in this launcher's own profile only.

        A new nickname, a peer launcher, or a stale session may not update
        someone else's character. Existing per-room consent stays unchanged.
        """
        if not player_name or not self.capability["supported"]:
            return
        with self._lock:
            targets = [(row["runId"], row["appearanceSessionId"], row["revision"])
                       for row in self._runs.values() if row["playerName"] == player_name
                       and row["phase"] in {"ready-local", "room-active", "waiting-membership"}]
        if not targets:
            return
        revision = self._main()["revision"]
        for binding in targets:
            try:
                self.select(*binding, "main", revision)
            except (OSError, ValueError):
                # Another in-game choice or a closing instance wins a race.
                continue

    def sharing(self, run_id, session_id, expected_revision, sharing):
        require(sharing in {"local", "room"})
        row = self._selected(run_id, session_id, expected_revision)
        with row["commandLock"]:
            self._selected(run_id, session_id, expected_revision)
            if row["sharing"] == sharing:
                return
            with self._lock:
                row.update(sharing=sharing, revision=row["revision"] + 1, source="launcher",
                           eventId=secrets.token_hex(16), dirty=True)
            self._command(row)
            self._update_host_self(row)
        self._wake.set()

    def make_main(self, run_id, session_id, expected_revision, expected_main_revision):
        identity(expected_main_revision, digest=True)
        row = self._selected(run_id, session_id, expected_revision)
        with row["commandLock"]:
            self._selected(run_id, session_id, expected_revision)
            require(row["png"] is not None)
            png = pixel_png(row["png"], row["model"])
            # Store only this window's own selected pixels. A remote roster or
            # content ID cannot nominate a path or become the primary choice.
            digest = skins.save_texture(self.store.root, png)
            with getattr(self.store, "local_lock", nullcontext()):
                with self.store.connection() as db:
                    db.execute("BEGIN IMMEDIATE")
                    current = self.store.appearance_values(db)
                    require(_primary(current)["revision"] == expected_main_revision)
                    db.executemany("REPLACE INTO settings VALUES (?, ?)",
                                   self.store.player_items({"skinDigest": digest, "model": row["model"]}))
                remember = getattr(self.store, "remember", None)
                if callable(remember):
                    remember({"skinDigest": digest, "model": row["model"]})
        return digest

    @staticmethod
    def _local(row):
        return {"revision": row["revision"], "eventId": row["eventId"], "origin": row["source"],
                "sha256": row["digest"], "size": len(row["png"] or b""), "model": row["model"] if row["digest"] else "classic"}

    def _command(self, row, *, before_spawn=False):
        with self._lock:
            local, roster = self._local(row), copy.deepcopy(row["roster"])
        row["bridge"].command(local, roster, before_spawn=before_spawn)
        with self._lock:
            row["dirty"] = False
            row["lastCommand"] = time.monotonic()

    def _event(self, row, event):
        if event is None or event["sequence"] <= row["lastEvent"]:
            return
        if event["eventId"] == row["eventId"]:
            with self._lock:
                row["lastEvent"], row["lastEventId"] = event["sequence"], event["eventId"]
            return
        if event["baseRevision"] != row["revision"]:
            # Reassert the current launcher choice. A late game callback may
            # not overwrite a newer choice or be interpreted as a fresh edit.
            row["dirty"] = True
            with self._lock:
                row["lastEvent"], row["lastEventId"] = event["sequence"], event["eventId"]
            return
        png = row["bridge"].cache.read_event(event) if event["sha256"] is not None else None
        digest = row["bridge"].cache.put_pixels(png, event["model"])[0] if png is not None else None
        with self._lock:
            row.update(revision=row["revision"] + 1, source="game", skinId=None, digest=digest, model=event["model"],
                       png=png, eventId=event["eventId"], dirty=True, lastEvent=event["sequence"], lastEventId=event["eventId"])

    def _set_roster(self, row, scope, players, epoch):
        current = row["roster"]
        desired = {"scope": scope, "players": players}
        if {"scope": current["scope"], "players": current["players"]} != desired:
            row["roster"] = {"revision": current["revision"] + 1, **copy.deepcopy(desired)}
            row["dirty"] = True
        row["roomEpoch"] = epoch

    def _clear_room(self, row):
        self._set_roster(row, None, [], None)
        row["membership"], row["roomJoined"], row["published"] = None, False, None
        row["manifestRevision"], row["manifestStamp"] = 0, None
        row["bridge"].cache.clear_room(row["digest"])

    def _host_room(self, membership):
        membership.check()
        run_id = membership.host_run_id
        with self._lock:
            row = self._runs.get(run_id)
        require(row is not None and row["bridge"] is not None and row["bridge"].join is membership.bridge
                and row["phase"] != "ended")
        report = row["bridge"].read()
        require(report["ready"] and report["localPlayer"] == membership.local_player)
        memberships = self.joins.appearance_hosts(run_id)
        valid = {item.member_id: item for item in memberships
                 if item.host_session == membership.host_session and item.world_session_id == membership.world_session_id}
        require(membership.member_id in valid and len({item.game_profile["uuid"] for item in valid.values()}) == len(valid)
                and all(item.game_profile["uuid"] != membership.local_player["uuid"] for item in valid.values()))
        key = run_id, membership.host_session, membership.world_session_id
        with self._lock:
            self._rooms = {old: room for old, room in self._rooms.items() if old[0] != run_id or old == key}
            room = self._rooms.get(key)
            if room is None:
                room = self._rooms[key] = {"key": key, "epoch": secrets.token_hex(16), "revision": 1,
                    "published": {}, "members": [], "valid": {}, "localPlayer": membership.local_player}
            room["valid"], room["localPlayer"] = valid, membership.local_player
            room["published"] = {identifier: choice for identifier, choice in room["published"].items()
                if identifier in valid and choice["membership"].actor is valid[identifier].actor
                and choice["membership"].permission_id == valid[identifier].permission_id}
        row["bridge"].cache.scope(room["epoch"])
        membership.check()
        return row, room

    def _manifest(self, row, room):
        members = []
        if row["sharing"] == "room":
            members.append({"id": row["appearanceSessionId"], **room["localPlayer"], "sessionId": row["appearanceSessionId"],
                "revision": row["revision"], "source": row["source"], "sha256": row["digest"],
                "model": row["model"], "size": len(row["png"] or b"")})
        for member_id, choice in room["published"].items():
            metadata = choice["metadata"]
            if metadata["sharing"] != "room":
                continue
            membership = room["valid"][member_id]
            members.append({"id": member_id, **membership.game_profile, **{name: metadata[name] for name in
                            ("sessionId", "revision", "source", "sha256", "model", "size")}})
        members.sort(key=lambda item: item["id"])
        if members != room["members"]:
            room["members"], room["revision"] = members, room["revision"] + 1
        return validate_manifest({"format": MANIFEST_FORMAT, "epoch": room["epoch"], "revision": room["revision"],
            "hostRunId": room["key"][0], "hostSession": room["key"][1], "worldSessionId": room["key"][2], "members": members})

    def _render_manifest(self, row, manifest, local_player):
        require(local_player is not None)
        stamp = hashlib.sha256(room_wire.json_bytes(manifest)).hexdigest()
        if row["roomEpoch"] == manifest["epoch"]:
            require(manifest["revision"] >= row["manifestRevision"]
                    and (manifest["revision"] != row["manifestRevision"] or row["manifestStamp"] == stamp))
        players = [{key: member[key] for key in ("uuid", "sha256", "size", "model", "revision")}
                   for member in manifest["members"] if member["uuid"] != local_player["uuid"]]
        remote = {member["sha256"] for member in players if member["sha256"] is not None}
        for digest in remote:
            row["bridge"].cache.render_blob(manifest["epoch"], digest)
        scope = {key: manifest[key] for key in ("hostRunId", "hostSession", "worldSessionId")}
        self._set_roster(row, scope, players, manifest["epoch"])
        row["manifestRevision"], row["manifestStamp"] = manifest["revision"], stamp
        row["bridge"].cache.retain(row["digest"], remote)

    def _update_host_self(self, row):
        with self._lock:
            rooms = [room for key, room in self._rooms.items() if key[0] == row["runId"]]
            for room in rooms:
                self._manifest(row, room)

    def _host_request(self, context, header, payload):
        membership = self.joins.appearance_host(context, header)
        metadata, png = unpack(payload)
        metadata = validate_request(header["operation"], metadata, png)
        with self._lock:
            row = self._runs.get(membership.host_run_id)
        require(row is not None)
        with row["commandLock"]:
            row, room = self._host_room(membership)
            membership.check()
            accepted = None
            if header["operation"] == "publish":
                with self._lock:
                    previous = room["published"].get(membership.member_id)
                    if previous is not None:
                        old = previous["metadata"]
                        require(old["sessionId"] == metadata["sessionId"] and metadata["revision"] >= old["revision"])
                        if metadata["revision"] == old["revision"]:
                            require(metadata == old)
                if png:
                    row["bridge"].cache.receive(room["epoch"], metadata["sha256"], png, metadata["model"])
                membership.check()
                with self._lock:
                    room["published"][membership.member_id] = {"membership": membership, "metadata": metadata}
                accepted = metadata["revision"]
            with self._lock:
                manifest = self._manifest(row, room)
            if header["operation"] == "blob":
                require(metadata["epoch"] == manifest["epoch"] and metadata["revision"] == manifest["revision"])
                entry = next((item for item in manifest["members"] if item["id"] == metadata["memberId"]
                              and item["sha256"] == metadata["sha256"]), None)
                require(entry is not None)
                pixels = (row["bridge"].cache.read_local(entry["sha256"]) if entry["id"] == row["appearanceSessionId"]
                          else row["bridge"].cache.received(room["epoch"], entry["sha256"]))
                require(len(pixels) == entry["size"])
                membership.check()
                return response(png=pixels), membership.check
            self._render_manifest(row, manifest, membership.local_player)
            with self._lock:
                row["roomJoined"] = bool(room["valid"])
            if row["dirty"]:
                self._command(row)
            membership.check()
            return response(manifest=manifest, accepted_revision=accepted), membership.check

    def _submit(self, row, membership):
        with self._lock:
            if row["runId"] in self._queued or self._stop.is_set():
                return
            try:
                self._tasks.put_nowait((row, membership))
                self._queued.add(row["runId"])
            except queue.Full:
                return

    def _guest_sync(self, row, membership):
        membership.check()
        with row["commandLock"]:
            require(row["phase"] != "ended")
            selected = self._local(row)
            sharing = row["sharing"]
            png = row["png"] if sharing == "room" else None
            metadata = {"format": PACKET_FORMAT, "operation": "publish", "sessionId": row["appearanceSessionId"],
                "eventId": selected["eventId"], "revision": selected["revision"], "source": selected["origin"], "sharing": sharing,
                "sha256": selected["sha256"] if sharing == "room" else None,
                "model": selected["model"] if png is not None else "classic", "size": len(png or b"")}
            signature = (membership.actor, membership.permission_id, selected["revision"], sharing)
            publish = row["published"] != signature
        if publish:
            answer, _ = self.exchange.appearance_request(membership, "publish", metadata, png or b"")
            require(answer["state"] == "ok" and answer["acceptedRevision"] == metadata["revision"])
        else:
            answer, _ = self.exchange.appearance_request(membership, "sync", {"format": PACKET_FORMAT, "operation": "sync"})
            require(answer["state"] == "ok")
        manifest = validate_manifest(answer["manifest"])
        require(manifest["worldSessionId"] == membership.world_session_id and manifest["hostSession"] == membership.host_session)
        with row["commandLock"]:
            membership.check()
            require(row["phase"] != "ended")
            if row["roomEpoch"] is not None and row["roomEpoch"] != manifest["epoch"]:
                self._clear_room(row)
                self._command(row)
            row["bridge"].cache.scope(manifest["epoch"])
        for member in manifest["members"]:
            if member["sha256"] is None or member["uuid"] == membership.local_player["uuid"]:
                continue
            if row["bridge"].cache.has_received(manifest["epoch"], member["sha256"], member["size"]):
                continue
            answer, pixels = self.exchange.appearance_request(membership, "blob", {"format": PACKET_FORMAT,
                "operation": "blob", "epoch": manifest["epoch"], "revision": manifest["revision"],
                "memberId": member["id"], "sha256": member["sha256"]})
            require(answer["state"] == "ok" and answer["sha256"] == member["sha256"] and len(pixels) == member["size"])
            membership.check()
            with row["commandLock"]:
                require(row["phase"] != "ended")
                row["bridge"].cache.receive(manifest["epoch"], member["sha256"], pixels, member["model"])
        membership.check()
        with row["commandLock"]:
            require(row["phase"] != "ended")
            self._render_manifest(row, manifest, membership.local_player)
            with self._lock:
                row.update(roomJoined=True, membership=membership, published=signature, lastNetwork=time.monotonic())
            if row["dirty"]:
                self._command(row)

    def _network_worker(self):
        with lifecycle.bind(self._scope):
            while not self._stop.is_set():
                try:
                    row, membership = self._tasks.get(timeout=.1)
                except queue.Empty:
                    continue
                try:
                    self._guest_sync(row, membership)
                except lifecycle.OperationCancelled:
                    return
                except (OSError, ValueError, KeyError, TypeError):
                    with row["commandLock"]:
                        if row["phase"] != "ended" and row["membership"] is not None and row["membership"].actor is membership.actor:
                            try:
                                self._clear_room(row)
                                self._command(row)
                            except (OSError, ValueError):
                                pass
                finally:
                    with self._lock:
                        self._queued.discard(row["runId"])
                    self._tasks.task_done()

    def _advance(self, row):
        if not row["attached"] or row["bridge"] is None or row["phase"] == "ended":
            return
        with row["commandLock"]:
            report = row["bridge"].read()
            if not report["ready"]:
                self._clear_room(row)
                waiting = report["reason"] in {"waiting-game", "launcher-unavailable"}
                with self._lock:
                    row.update(phase="waiting-game" if waiting else "unavailable", reason="waiting" if waiting else "adapter-unavailable")
                if row["dirty"] or report["reason"] == "launcher-unavailable":
                    self._command(row)
                return
            self._event(row, report["localEvent"])
            with self._lock:
                row.update(observed=time.monotonic(), appliedRevision=report["appliedRevision"], localPlayer=report["localPlayer"])
            try:
                membership = self.joins.appearance_guest(row["runId"])
            except (OSError, ValueError):
                membership = None
            if membership is not None:
                old = row["membership"]
                if old is not None and (old.actor is not membership.actor or old.permission_id != membership.permission_id):
                    self._clear_room(row)
                row["membership"] = membership
                if time.monotonic() - row["lastNetwork"] >= .5:
                    self._submit(row, membership)
            else:
                hosts = self.joins.appearance_hosts(row["runId"])
                if hosts:
                    _host, room = self._host_room(hosts[0])
                    with self._lock:
                        manifest = self._manifest(row, room)
                    self._render_manifest(row, manifest, hosts[0].local_player)
                    row["roomJoined"] = True
                else:
                    self._clear_room(row)
                    with self._lock:
                        self._rooms = {key: value for key, value in self._rooms.items() if key[0] != row["runId"]}
            with self._lock:
                row["phase"] = "ready-local" if row["sharing"] == "local" else "room-active" if row["roomJoined"] else "waiting-membership"
                row["reason"] = "ready" if row["sharing"] == "local" or row["roomJoined"] else "permission-required"
            # A fresh monotonically sequenced whole command is also the M5
            # lease heartbeat. If the launcher stops, Java removes all remote
            # overrides after five seconds without replacing the local choice.
            if row["dirty"] or time.monotonic() - row["lastCommand"] > 1:
                self._command(row)

    def _monitor(self):
        with lifecycle.bind(self._scope):
            while not self._stop.is_set():
                with self._lock:
                    rows = list(self._runs.values())
                for row in rows:
                    try:
                        self._advance(row)
                    except lifecycle.OperationCancelled:
                        return
                    except (OSError, ValueError, KeyError, TypeError) as error:
                        with row["commandLock"]:
                            if row["phase"] != "ended":
                                with self._lock:
                                    row.update(phase="waiting-game" if _reason(error) == "waiting" else "unavailable",
                                               reason=_reason(error), roomJoined=False, observed=0.0)
                                try:
                                    self._clear_room(row)
                                    if row["dirty"]:
                                        self._command(row)
                                except (OSError, ValueError):
                                    pass
                self._wake.wait(.1)
                self._wake.clear()

    def close(self, timeout=1):
        self._stop.set()
        self._wake.set()
        self._scope.cancel()
        deadline = time.monotonic() + max(0, min(2, timeout))
        for thread in [self._thread, *self._workers]:
            if thread is not None and thread is not threading.current_thread():
                thread.join(max(0, deadline - time.monotonic()))
        with self._lock:
            runs = list(self._runs)
        for run_id in runs:
            self.process_ended(run_id)
