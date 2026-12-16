"""M4 coordinator: an explicit permission and one admission to one live world.

M2 preparation remains durable content. All M4 permissions, process bindings
and admissions are ephemeral; no reconnect, restart or new world revives them.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
import hashlib
import platform
import queue
import secrets
import sys
import threading
import time

from . import lifecycle, run_manifest
from .room_join_adapter import AdapterUnavailable, JoinAdapters, admission_id
from .room_join_protocol import (ADAPTER, FORMAT, MAX_ITEMS, PHASES, POLICY, REASONS, RECIPE, TERMINAL,
                                 identity, keys, number, peer_steam_id, reply, require, validate_public_state)


def capability():
    why = "unsupported"
    if sys.platform == "win32" and platform.machine().lower() in {"amd64", "x86_64"} and sys.maxsize > 2**32:
        try:
            from .execution_join_route import _owned_agent
            _owned_agent()
            why = "ready"
        except (OSError, ValueError):
            why = "adapter-unavailable"
    return {"supported": why == "ready", "recipe": RECIPE, "adapter": ADAPTER,
            "liveGameAcceptance": "NOT_RUN", "reason": why}


def supports_manifest(manifest):
    from . import execution_join_route as route
    runtime = manifest.get("runtime", {})
    return (runtime.get("minecraft") == "1.21.1" and runtime.get("loader") == "neoforge"
            and runtime.get("loaderVersion") == "21.1.267"
            and any(row.get("sha256") == route.E4_SHA256 and row.get("size") == route.E4_SIZE for row in manifest.get("files", [])))


def _reason(error, fallback="room-unavailable"):
    value = getattr(error, "reason", fallback)
    return value if value in REASONS else fallback


def _same_context(a, b):
    return a.entry is b.entry and a.peer is b.peer and a.snapshot_id == b.snapshot_id and a.kind == b.kind


@dataclass(frozen=True, eq=False)
class AppearanceMembership:
    """An ephemeral observed admission, never reconstructed from wire values."""
    service: object = field(repr=False)
    kind: str
    context: object = field(repr=False)
    bridge: object = field(repr=False)
    actor: object = field(repr=False)
    join_id: str
    permission_id: str
    admission_id: str
    host_run_id: str | None
    host_session: str
    world_session_id: str
    game_profile: dict
    local_player: dict

    @property
    def member_id(self):
        return hashlib.sha256(("BlockHarborM5Member/1\0" + self.permission_id + "\0" + self.join_id).encode()).hexdigest()[:32]

    def check(self):
        return self.service.check_appearance_membership(self)


class RoomJoins:
    def __init__(self, exchange, preparations, *, adapters=None, support=None):
        self.exchange, self.preparations = exchange, preparations
        self.adapters = adapters or JoinAdapters()
        self.capability = copy.deepcopy(capability() if support is None else support)
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._scope = lifecycle.CancellationScope()
        self._thread = None
        self._workers = []
        self._tasks = queue.Queue(maxsize=16)
        self._queued = set()
        self._cleanups = {}
        self._permissions, self._incoming, self._probes, self._joins = {}, {}, {}, {}
        self._hosts, self._rooms = [], []
        self._rows_at = 0.0
        self._handler = self._host_request
        exchange.set_join_handler(self._handler)

    def activate(self):
        with self._lock:
            if self._stop.is_set():
                raise ValueError("Вход в мир остановлен.")
            if self._thread is None:
                for index in range(2):
                    worker = threading.Thread(target=self._network_worker, name=f"bh-join-worker-{index}", daemon=True)
                    self._workers.append(worker)
                    worker.start()
                cleanup = threading.Thread(target=self._cleanup_worker, name="bh-join-cleanup", daemon=True)
                self._workers.append(cleanup)
                cleanup.start()
                self._thread = threading.Thread(target=self._monitor, name="bh-world-joins", daemon=True)
                self._thread.start()
            self._wake.set()

    def refresh(self):
        # Explicit M3 Refresh owns Steam startup. M4 refresh only inspects the
        # already authenticated carrier and this launcher's own processes.
        self.activate()

    def cached_state(self):
        with self._lock:
            joins = []
            for row in self._joins.values():
                public = ({key: row[key] for key in ("id", "targetId", "roomId", "revision", "operationId", "profileId", "label",
                    "runId", "slot", "phase", "reason", "transportConnected", "gameJoined")} |
                    {"canCancel": row["phase"] not in TERMINAL and row["phase"] != "joined"})
                if public["phase"] in {"connecting", "joined"} and time.monotonic() - row.get("observed", 0) > 5:
                    public.update(phase="connecting", reason="waiting", transportConnected=False, gameJoined=False, canCancel=True)
                joins.append(public)
            hosts, rooms = copy.deepcopy(self._hosts), copy.deepcopy(self._rooms)
            if time.monotonic() - self._rows_at > 5:
                for row in hosts:
                    row.update(phase="unavailable", reason="waiting", canGrant=False, canRevoke=False)
                for row in rooms:
                    row.update(phase="unavailable", reason="waiting", canJoin=False)
            value = {"format": FORMAT, "capability": self.capability, "hosts": hosts, "rooms": rooms, "joins": joins}
            return validate_public_state(value)

    def register(self, plan):
        result = self.adapters.register(plan)
        self.activate()
        return result

    def attach(self, run_id, process, process_identity):
        try:
            self.adapters.attach(run_id, process, process_identity)
        except (OSError, ValueError):
            with self._lock:
                affected = [row["id"] for row in self._joins.values() if row["runId"] == run_id]
            for join_id in affected:
                self.failed(join_id, "adapter-unavailable")
            self.adapters.discard(run_id)
            return
        with self._lock:
            for row in self._joins.values():
                if row["runId"] == run_id and row["phase"] not in TERMINAL:
                    row.update(phase="awaiting-game", reason="waiting", launched=time.monotonic())
        self._wake.set()

    def process_ended(self, run_id):
        with self._lock:
            affected = [row["id"] for row in self._joins.values() if row["runId"] == run_id]
        for join_id in affected:
            self._finish(join_id, "disconnected", "process-ended")
        self.adapters.discard(run_id)
        if getattr(self.exchange, "worlds", None):
            self.exchange.observe_worlds(self.adapters.presence_reports())

    def appearance_host(self, context, header):
        """The server-observed GameProfile is authoritative for this Steam peer."""
        from .room_appearance_protocol import game_profile
        selected = self._permission(context)
        if selected is None:
            raise AdapterUnavailable("permission-required")
        permission, report = selected
        if report.get("localPlayer") is None:
            raise AdapterUnavailable("permission-required")
        with self._lock:
            attempt = self._incoming.get((context.peer, header["joinId"]))
            require(attempt is not None and attempt["permission"] is permission and not attempt["revoked"]
                    and permission["active"] and header["permissionId"] == permission["generation"]
                    and header["worldSessionId"] == permission["worldSessionId"]
                    and header["admissionId"] == attempt["admissionId"])
        receipt = next((item for item in report["grants"] if item["id"] == attempt["id"]), None)
        require(receipt is not None and receipt["state"] == "joined"
                and receipt["admissionId"] == attempt["admissionId"]
                and receipt["worldSessionId"] == permission["worldSessionId"]
                and receipt["peerSteamId"] == attempt["peerSteamId"] == peer_steam_id(context.peer))
        observed = game_profile(receipt.get("gameProfile"))
        local = game_profile(report["localPlayer"])
        return AppearanceMembership(self, "host", context, permission["bridge"], attempt, attempt["id"],
            permission["generation"], attempt["admissionId"], permission["bridge"].info["runId"],
            permission["hostSession"], permission["worldSessionId"], observed, local)

    def appearance_hosts(self, run_id):
        """Fresh joined peers for one actual host JVM; M3 room IDs differ."""
        with self._lock:
            attempts = [row for row in self._incoming.values() if not row["revoked"]
                        and row["permission"]["bridge"].info["runId"] == run_id]
        result = []
        for attempt in attempts:
            permission = attempt["permission"]
            try:
                result.append(self.appearance_host(permission["context"], {"joinId": attempt["id"],
                    "permissionId": permission["generation"], "admissionId": attempt["admissionId"],
                    "worldSessionId": permission["worldSessionId"]}))
            except (OSError, ValueError):
                continue
        return result

    def appearance_guest(self, run_id):
        from .room_appearance_protocol import game_profile
        with self._lock:
            rows = [row for row in self._joins.values() if row["runId"] == run_id and row["phase"] == "joined" and row["gameJoined"]]
            require(len(rows) == 1)
            row = rows[0]
            now = time.monotonic()
            require(now - row["lastCheck"] <= 5 and now - row.get("observed", 0) <= 5
                    and row["hostReply"] is not None and row["hostReply"]["state"] == "joined"
                    and row["hostReply"]["admissionId"] == row["admissionId"])
        self.exchange.check_join_context(row["context"])
        require(self.exchange.transport.local_identity() == row["steamId"])
        bridge = self.adapters.get(run_id)
        report = bridge.read()
        guest = report["guest"]
        require(guest is not None and guest["state"] == "joined" and guest["id"] == row["id"]
                and guest["worldSessionId"] == row["worldSessionId"] and guest["admissionId"] == row["admissionId"]
                and guest["hostSteamId"] == peer_steam_id(row["context"].peer))
        local = game_profile(report.get("localPlayer"))
        return AppearanceMembership(self, "guest", row["context"], bridge, row, row["id"], row["permissionId"],
            row["admissionId"], None, row["hostSession"], row["worldSessionId"], local, local)

    def check_appearance_membership(self, membership):
        require(isinstance(membership, AppearanceMembership) and membership.service is self and not self._stop.is_set())
        if membership.kind == "host":
            current = self.appearance_host(membership.context, {"joinId": membership.join_id,
                "permissionId": membership.permission_id, "admissionId": membership.admission_id,
                "worldSessionId": membership.world_session_id})
        else:
            current = self.appearance_guest(membership.bridge.info["runId"])
        require(current.actor is membership.actor and current.bridge is membership.bridge
                and _same_context(current.context, membership.context)
                and current.permission_id == membership.permission_id and current.admission_id == membership.admission_id
                and current.host_session == membership.host_session and current.world_session_id == membership.world_session_id
                and current.game_profile == membership.game_profile and current.local_player == membership.local_player)
        return current

    def grant(self, offer_id, revision):
        require(self.capability["supported"])
        context = self.exchange.host_join_context(offer_id, revision)
        peer_steam_id(context.peer)
        bridge, report = self.adapters.host(context)
        self.exchange.check_join_context(context)
        with self._lock:
            old = self._permissions.get(offer_id)
            if old is not None and not old["active"] and any(key[0] == "revoke" and row["permission"] is old
                                                           for key, row in self._cleanups.items()):
                raise AdapterUnavailable("waiting")
            if old and old["active"]:
                require(_same_context(context, old["context"]) and report["hostSession"] == old["hostSession"]
                        and report["worldSessionId"] == old["worldSessionId"])
            else:
                self._permissions[offer_id] = {"context": context, "bridge": bridge, "hostSession": report["hostSession"],
                    "worldSessionId": report["worldSessionId"], "generation": secrets.token_hex(16), "active": True, "used": set()}
        self.activate()
        self._refresh_rows()
        return offer_id

    def revoke(self, offer_id, revision):
        identity(offer_id)
        number(revision, 1)
        with self._lock:
            permission = self._permissions.get(offer_id)
            require(permission is not None and permission["context"].entry["revision"] == revision)
            permission["active"] = False
            attempts = [row for row in self._incoming.values() if row["permission"] is permission]
        for attempt in attempts:
            self._revoke_admission(attempt)
        self._refresh_rows()
        return offer_id

    def _permission(self, context):
        with self._lock:
            value = self._permissions.get(context.entry["id"])
            if value is None or not value["active"] or not _same_context(value["context"], context):
                return None
        self.exchange.check_join_context(context)
        bridge, report = self.adapters.host(context)
        if (bridge is not value["bridge"] or report["hostSession"] != value["hostSession"]
                or report["worldSessionId"] != value["worldSessionId"]):
            with self._lock:
                value["active"] = False
            raise AdapterUnavailable("world-changed")
        return value, report

    def _host_request(self, context, join_id, operation, permission_id):
        identity(join_id)
        try:
            peer_id = peer_steam_id(context.peer)
            key = context.peer, join_id
            if operation == "cancel":
                with self._lock:
                    existing = self._incoming.get(key)
                if existing is not None:
                    permission = existing["permission"]
                    require(_same_context(permission["context"], context)
                            and permission_id == permission["generation"]
                            and existing["peerSteamId"] == peer_id)
                    self.exchange.check_join_context(context)
                    # Revoking this already-authorized admission needs no new
                    # ready report or new permission from the game adapter.
                    self._revoke_admission(existing)
                    return reply("revoked", "cancelled")
            selected = self._permission(context)
            if selected is None:
                return reply("permission-required", "permission-required")
            permission, report = selected
            common = {"worldSessionId": permission["worldSessionId"], "hostSession": permission["hostSession"],
                      "permissionId": permission["generation"]}
            if operation == "inspect":
                require(permission_id == "0" * 32)
                return reply("ready", "ready", **common)
            require(permission_id == permission["generation"])
            with self._lock:
                attempt = self._incoming.get(key)
                if attempt is not None:
                    require(attempt["permission"] is permission)
            if operation == "cancel":
                with self._lock:
                    require(permission["active"])
                    attempt = self._incoming.get(key)
                    if attempt is not None:
                        require(attempt["permission"] is permission and attempt["peerSteamId"] == peer_id)
                    if join_id not in permission["used"]:
                        require(len(permission["used"]) < 256)
                        permission["used"].add(join_id)
                    if attempt is not None:
                        self._revoke_admission(attempt)
                # The generation-bound tombstone also denies an admit that
                # was delayed before publication until after this ACK.
                return reply("revoked", "cancelled")
            if operation == "admit" and attempt is None:
                with self._lock:
                    require(len(self._incoming) < MAX_ITEMS and permission["active"]
                            and join_id not in permission["used"] and len(permission["used"]) < 256)
                    permission["used"].add(join_id)
                    alias = secrets.token_hex(16)
                    attempt = {"id": join_id, "permission": permission, "alias": alias, "peerSteamId": peer_id,
                               "expires": time.monotonic() + 90, "admissionId": admission_id(join_id, alias), "revoked": False}
                    self._incoming[key] = attempt
                report = permission["bridge"].command({"action": "allow", "id": join_id, "alias": alias,
                    "peerSteamId": peer_id, "worldSessionId": permission["worldSessionId"], "expiresAt": int(time.time() * 1000) + 90000})
                # Publishing an allow is not permission to publish its endpoint.
                # Both the current source and the actual adapter ACK are needed.
                self._permission(context)
            if attempt is None or attempt["revoked"]:
                return reply("revoked", "cancelled")
            grant = next((row for row in report["grants"] if row["id"] == join_id), None)
            require(grant is not None and grant["worldSessionId"] == permission["worldSessionId"] and grant["peerSteamId"] == peer_id)
            if grant["state"] in {"admitted", "joined"}:
                require(grant["admissionId"] == attempt["admissionId"])
                return reply(grant["state"], "joined" if grant["state"] == "joined" else "waiting",
                             admissionId=grant["admissionId"], **common)
            if grant["state"] != "ready" or time.monotonic() >= attempt["expires"]:
                self._revoke_admission(attempt)
                return reply("expired", "expired")
            if operation == "admit":
                return reply("ready", "ready", alias=attempt["alias"],
                             ttlSeconds=max(1, min(90, int(attempt["expires"] - time.monotonic()))), **common)
            return reply("ready", "waiting", **common)
        except (OSError, ValueError) as error:
            return reply("unavailable", _reason(error))

    def _revoke_admission(self, attempt):
        with self._lock:
            attempt["revoked"] = True
            self._cleanups[("revoke", attempt["permission"]["generation"], attempt["id"])] = attempt
        self._wake.set()

    def begin(self, target_id, revision, operation_id, profile_id):
        for value in (target_id, operation_id, profile_id):
            identity(value)
        number(revision, 1)
        require(self.capability["supported"])
        local_identity = self.exchange.transport.local_identity()
        if local_identity is None:
            raise AdapterUnavailable("steam-unavailable")
        context = self.exchange.guest_join_context(target_id, revision)
        require(supports_manifest(context.manifest))
        peer_steam_id(context.peer)
        prepared = self.preparations.for_launch(operation_id, profile_id)
        require(prepared["manifest"] == context.manifest)
        # This is a read of explicit permission, not an admission consumption.
        inspected = self.exchange.join_request(context, secrets.token_hex(16), "inspect")
        if inspected["state"] != "ready":
            raise AdapterUnavailable(inspected["reason"])
        identifier = secrets.token_hex(16)
        with self._lock:
            require(len(self._cleanups) < 128)
            if len(self._joins) >= MAX_ITEMS:
                expired = next((key for key, row in self._joins.items() if row["phase"] in TERMINAL), None)
                require(expired is not None)
                self._joins.pop(expired)
            require(not any(row["targetId"] == target_id and row["profileId"] == profile_id and row["phase"] not in TERMINAL
                            for row in self._joins.values()))
            self._joins[identifier] = {"id": identifier, "targetId": target_id, "roomId": context.entry["roomId"],
                "revision": revision, "operationId": operation_id, "profileId": profile_id,
                "label": context.entry["descriptor"]["label"], "runId": None, "slot": None,
                "phase": "requested", "reason": "waiting", "transportConnected": False, "gameJoined": False,
                "context": context, "steamId": local_identity, "worldSessionId": inspected["worldSessionId"],
                "hostSession": inspected["hostSession"], "admissionId": None, "created": time.monotonic(),
                "permissionId": inspected["permissionId"], "commandLock": threading.RLock(),
                "lastCheck": 0.0, "hostReply": None, "pending": False}
        self.activate()
        return identifier

    def guard(self, join_id, operation_id, profile_id):
        with self._lock:
            row = self._joins.get(identity(join_id))
            require(row is not None and row["phase"] not in TERMINAL and row["operationId"] == operation_id
                    and row["profileId"] == profile_id and not self._stop.is_set())
        if self.exchange.transport.local_identity() != row["steamId"]:
            raise AdapterUnavailable("identity-mismatch")
        self.exchange.check_join_context(row["context"], verify_content=True)
        require(self.preparations.for_launch(operation_id, profile_id)["manifest"] == row["context"].manifest)
        return row["steamId"]

    def claimed(self, join_id, run_id, slot):
        identity(run_id)
        number(slot, 0, 127)
        with self._lock:
            row = self._joins[join_id]
            require(row["runId"] is None and row["phase"] == "requested")
            row.update(runId=run_id, slot=slot, phase="launching", reason="waiting")

    def failed(self, join_id, reason="join-failed"):
        self._finish(join_id, "failed", reason)

    def cancel(self, join_id):
        identity(join_id)
        with self._lock:
            require(join_id in self._joins and self._joins[join_id]["phase"] != "joined")
        self._finish(join_id, "cancelled", "cancelled")
        return join_id

    def _finish(self, join_id, phase, why):
        with self._lock:
            row = self._joins.get(join_id)
        if row is None:
            return
        with row["commandLock"]:
            with self._lock:
                if row["phase"] in TERMINAL:
                    return
                row.update(phase=phase, reason=why, transportConnected=False, gameJoined=False, terminalAt=time.monotonic())
                self._cleanups[("cancel", join_id)] = row
        self._wake.set()

    def _cancel_remote(self, row):
        local_error = remote_error = None
        with row["commandLock"]:
            if row["runId"] is not None and not row.get("localCleanupDone"):
                try:
                    self.adapters.get(row["runId"]).command({"action": "cancel", "id": row["id"]})
                except AdapterUnavailable as error:
                    if error.reason not in {"process-ended", "restart-required", "adapter-unavailable", "join-failed", "session-changed", "identity-mismatch"}:
                        local_error = error
                except (OSError, ValueError) as error:
                    local_error = error
                row["localCleanupDone"] = local_error is None or time.monotonic() - row["terminalAt"] >= 120
        # A lost local report/command channel must never suppress revocation of
        # the independently authenticated host admission. Each side retains its
        # own completion flag and transient retry, within the admission lifetime.
        if not row.get("remoteCleanupDone"):
            try:
                response = self.exchange.join_request(row["context"], row["id"], "cancel", permission_id=row["permissionId"])
                if response["state"] != "revoked" or response["reason"] != "cancelled":
                    raise AdapterUnavailable("waiting")
            except (OSError, ValueError) as error:
                if self.exchange.transport.is_current(row["context"].peer) and time.monotonic() - row["terminalAt"] < 120:
                    remote_error = error
            row["remoteCleanupDone"] = remote_error is None
        if local_error is not None and not row.get("localCleanupDone"):
            raise local_error
        if remote_error is not None:
            raise remote_error

    def _cleanup_worker(self):
        """Critical cancellation cannot be dropped by the inspection queue."""
        with lifecycle.bind(self._scope):
            while not self._stop.is_set():
                with self._lock:
                    pending = list(self._cleanups.items())
                for key, row in pending:
                    try:
                        if key[0] == "cancel":
                            self._cancel_remote(row)
                        else:
                            try:
                                row["permission"]["bridge"].command({"action": "revoke", "id": row["id"]})
                            except AdapterUnavailable as error:
                                if error.reason not in {"process-ended", "restart-required"} and time.monotonic() < row["expires"]:
                                    raise
                        with self._lock:
                            self._cleanups.pop(key, None)
                            if key[0] == "revoke":
                                incoming_key = row["permission"]["context"].peer, row["id"]
                                if self._incoming.get(incoming_key) is row:
                                    self._incoming.pop(incoming_key)
                    except lifecycle.OperationCancelled:
                        return
                    except (OSError, ValueError):
                        continue
                self._stop.wait(.1)

    def _submit(self, key, callback, *arguments):
        with self._lock:
            if key in self._queued or self._stop.is_set():
                return
            try:
                self._tasks.put_nowait((key, callback, arguments))
                self._queued.add(key)
            except queue.Full:
                return

    def _network_worker(self):
        with lifecycle.bind(self._scope):
            while not self._stop.is_set():
                try:
                    key, callback, args = self._tasks.get(timeout=.1)
                except queue.Empty:
                    continue
                try:
                    callback(*args)
                except (OSError, ValueError, lifecycle.OperationCancelled):
                    pass
                finally:
                    with self._lock:
                        self._queued.discard(key)
                    self._tasks.task_done()

    def _probe(self, target_id, revision):
        try:
            context = self.exchange.guest_join_context(target_id, revision)
            response = self.exchange.join_request(context, secrets.token_hex(16), "inspect")
            self.exchange.check_join_context(context)
        except (OSError, ValueError) as error:
            context, response = None, reply("unavailable", _reason(error))
        with self._lock:
            self._probes[target_id] = (context, response, time.monotonic())
        self._wake.set()

    def _refresh_rows(self):
        exchange = self.exchange.cached_state()
        hosts, rooms = [], []
        for offer in exchange["offers"]:
            if not offer["owned"]:
                continue
            phase, why = "unavailable", "room-unavailable"
            try:
                if not self.capability["supported"]:
                    raise AdapterUnavailable(self.capability["reason"])
                context = self.exchange.host_join_context(offer["id"], offer["revision"])
                peer_steam_id(context.peer)
                _bridge, report = self.adapters.host(context)
                with self._lock:
                    permission = self._permissions.get(offer["id"])
                    revoking = permission is not None and not permission["active"] and any(
                        key[0] == "revoke" and pending["permission"] is permission for key, pending in self._cleanups.items())
                if revoking:
                    raise AdapterUnavailable("waiting")
                if permission and permission["active"]:
                    self._permission(context)
                    phase = "granted"
                else:
                    phase = "available"
                why = "ready"
            except (OSError, ValueError) as error:
                why = _reason(error)
                with self._lock:
                    permission = self._permissions.get(offer["id"])
                    if permission is not None:
                        permission["active"] = False
            hosts.append({"offerId": offer["id"], "revision": offer["revision"], "peerId": offer["peerId"], "label": offer["label"],
                          "phase": phase, "reason": why, "canGrant": phase == "available", "canRevoke": phase == "granted"})
        prepared_rows = self.preparations.state()["items"] if self.preparations is not None else []
        targets = self.exchange.join_targets()
        for target in targets:
            row = {key: target[key] for key in ("targetId", "roomId", "offerId", "revision", "peerId", "label", "snapshotId")}
            row.update(phase="unavailable", reason="room-unavailable", canJoin=False, preparations=[])
            try:
                if not self.capability["supported"]:
                    row["phase"] = "unsupported"
                    raise AdapterUnavailable(self.capability["reason"])
                if target["phase"] != "ready":
                    row["phase"] = "preparation-required"
                    raise AdapterUnavailable("preparation-required")
                context = self.exchange.guest_join_context(target["targetId"], target["revision"])
                if not supports_manifest(context.manifest):
                    row["phase"] = "unsupported"
                    raise AdapterUnavailable("unsupported")
                peer_steam_id(context.peer)
                for prepared in prepared_rows:
                    if prepared["canLaunch"] and prepared["sourceSnapshotId"] == target["snapshotId"]:
                        try:
                            selected = self.preparations.for_launch(prepared["operationId"], prepared["profileId"])
                            require(selected["manifest"] == context.manifest)
                            row["preparations"].append({"operationId": prepared["operationId"], "profileId": prepared["profileId"], "label": prepared["name"]})
                        except (OSError, ValueError):
                            continue
                with self._lock:
                    probe = self._probes.get(target["targetId"])
                now = time.monotonic()
                if probe is None or now - probe[2] > 2:
                    self._submit(("probe", target["targetId"]), self._probe, target["targetId"], target["revision"])
                if probe is None or probe[0] is None or now - probe[2] > 5 or not _same_context(probe[0], context):
                    raise AdapterUnavailable("waiting")
                response = probe[1]
                if response["state"] != "ready":
                    row["phase"] = "permission-required" if response["reason"] == "permission-required" else "unavailable"
                    raise AdapterUnavailable(response["reason"])
                row.update(phase="ready" if row["preparations"] else "preparation-required",
                           reason="ready" if row["preparations"] else "preparation-required", canJoin=bool(row["preparations"]))
            except (OSError, ValueError) as error:
                row["reason"] = _reason(error)
            rooms.append(row)
        with self._lock:
            self._hosts, self._rooms = hosts[:MAX_ITEMS], rooms[:MAX_ITEMS]
            self._rows_at = time.monotonic()

    def _advance(self, row):
        if row["phase"] in TERMINAL or row["phase"] in {"requested", "launching"}:
            return
        try:
            self.exchange.check_join_context(row["context"])
            if self.exchange.transport.local_identity() != row["steamId"]:
                raise AdapterUnavailable("identity-mismatch")
            bridge = self.adapters.get(row["runId"])
            report = bridge.read()
            row["observed"] = time.monotonic()
            if report["steamId"] is None:
                if time.monotonic() - row.get("launched", row["created"]) < 90:
                    return
                raise AdapterUnavailable("steam-unavailable")
            if row["phase"] == "awaiting-game":
                with self._lock:
                    row.update(phase="authorizing", reason="waiting")
                self._submit(("admit", row["id"]), self._admit_guest, row, bridge)
                return
            if row["phase"] == "authorizing":
                return
            guest = report["guest"]
            if guest is None:
                if time.monotonic() - row.get("connectAt", row["created"]) > 10:
                    raise AdapterUnavailable("join-failed")
                return
            require(guest["id"] == row["id"] and guest["worldSessionId"] == row["worldSessionId"]
                    and guest["hostSteamId"] == peer_steam_id(row["context"].peer))
            if guest["state"] in {"failed", "cancelled", "disconnected"}:
                self._finish(row["id"], "disconnected" if guest["state"] == "disconnected" else "failed", "join-failed")
                return
            if guest["admissionId"] is not None:
                require(guest["admissionId"] == row["admissionId"])
            now = time.monotonic()
            if now - row["lastCheck"] > .5:
                self._submit(("check", row["id"]), self._check_guest, row)
            host = row["hostReply"]
            transport = guest["state"] in {"transport-connected", "joined"}
            joined = (guest["state"] == "joined" and host is not None and host["state"] == "joined"
                      and now - row["lastCheck"] <= 5 and host["admissionId"] == guest["admissionId"] == row["admissionId"])
            with self._lock:
                if row["phase"] not in TERMINAL:
                    row.update(phase="joined" if joined else "connecting", reason="joined" if joined else "waiting",
                               transportConnected=transport, gameJoined=joined)
            if not joined and now - row.get("connectAt", now) > 90:
                raise AdapterUnavailable("expired")
        except AdapterUnavailable as error:
            if (error.reason == "waiting" and row["phase"] in {"awaiting-game", "authorizing"}
                    and time.monotonic() - row.get("launched", row["created"]) < 90):
                return
            self._finish(row["id"], "disconnected" if row["gameJoined"] else "failed", _reason(error))
        except (OSError, ValueError) as error:
            self._finish(row["id"], "revoked", _reason(error))

    def _admit_guest(self, row, bridge):
        try:
            self.guard(row["id"], row["operationId"], row["profileId"])
            response = self.exchange.join_request(row["context"], row["id"], "admit", permission_id=row["permissionId"])
            require(response["state"] == "ready" and response["alias"] is not None
                    and response["worldSessionId"] == row["worldSessionId"] and response["hostSession"] == row["hostSession"]
                    and response["permissionId"] == row["permissionId"])
            with row["commandLock"]:
                self.guard(row["id"], row["operationId"], row["profileId"])
                with self._lock:
                    require(row["phase"] not in TERMINAL)
                    row["admissionId"] = admission_id(row["id"], response["alias"])
                bridge.command({"action": "connect", "id": row["id"], "hostSteamId": peer_steam_id(row["context"].peer),
                                "alias": response["alias"], "worldSessionId": row["worldSessionId"],
                                "expiresAt": int(time.time() * 1000) + response["ttlSeconds"] * 1000})
            with self._lock:
                if row["phase"] not in TERMINAL:
                    row.update(phase="connecting", reason="waiting", connectAt=time.monotonic())
        except (OSError, ValueError) as error:
            self._finish(row["id"], "failed", _reason(error, "join-failed"))

    def _check_guest(self, row):
        try:
            response = self.exchange.join_request(row["context"], row["id"], "check", permission_id=row["permissionId"])
            if (response["state"] not in {"ready", "admitted", "joined"}
                    or response["worldSessionId"] != row["worldSessionId"] or response["hostSession"] != row["hostSession"]
                    or response["permissionId"] != row["permissionId"]
                    or response["state"] in {"admitted", "joined"} and response["admissionId"] != row["admissionId"]):
                raise AdapterUnavailable(response["reason"] if response["reason"] != "ready" else "world-changed")
            with self._lock:
                row.update(hostReply=response, lastCheck=time.monotonic())
        except (OSError, ValueError) as error:
            self._finish(row["id"], "revoked", _reason(error))

    def _monitor(self):
        with lifecycle.bind(self._scope):
            last_rows = 0.0
            while not self._stop.is_set():
                try:
                    if time.monotonic() - last_rows >= 1:
                        if self.capability["supported"] and getattr(self.exchange, "worlds", None):
                            reports = self.adapters.presence_reports()
                            if self.exchange.observe_worlds(reports):
                                # The game itself selected Steam Friends and the native
                                # client is already active. No grants or file sharing.
                                self._submit(("discover",), self.exchange.refresh)
                        self._refresh_rows()
                        last_rows = time.monotonic()
                    with self._lock:
                        rows = list(self._joins.values())
                        incoming = list(self._incoming.values())
                    for row in rows:
                        self._advance(row)
                    for attempt in incoming:
                        if not attempt["revoked"] and not attempt["permission"]["active"]:
                            self._submit(("revoke", attempt["id"]), self._revoke_admission, attempt)
                except lifecycle.OperationCancelled:
                    return
                except (OSError, ValueError, KeyError, TypeError):
                    # No previous ready view survives a failed authority refresh.
                    with self._lock:
                        self._hosts, self._rooms = [], []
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
        self.adapters.close()
