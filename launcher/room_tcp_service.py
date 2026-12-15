"""Explicit Vanilla LAN rooms over the existing authenticated Steam carrier.

The UI selects owned run IDs and opaque peer aliases. Only the pinned observer
and OS listener ownership can supply a destination. A new admission gets a new
tunnel nonce; neither a reconnect nor a new world revives an earlier tunnel.
"""
from __future__ import annotations

import copy
import platform
import queue
import re
import secrets
import sys
import threading
import time

from . import lifecycle
from .room_tcp import RoomTcp
from .steam_bridge_endpoint import GameEndpoint

FORMAT = "BlockHarborTcpRooms/1"
RECIPE = "minecraft-1.21.1-vanilla-tcp-v1"
POLICY = "minecraft-authentication-unchanged-v1"
MAX_ROOMS = 8
MAX_RUNS = 128
MAX_CONNECTIONS = 32
MAX_TARGETS = MAX_ROOMS * 8 + MAX_CONNECTIONS
FRESH_SECONDS = 5.0
_ID = re.compile(r"[0-9a-f]{32}\Z")
_HASH = re.compile(r"[0-9a-f]{64}\Z")
ERROR = "Состояние мира или разрешение изменилось. Обнови список и выбери подключение заново."


def _require(value):
    if not value:
        raise ValueError(ERROR)


def _id(value):
    _require(type(value) is str and _ID.fullmatch(value) is not None)
    return value


def _keys(value, expected):
    _require(type(value) is dict and set(value) == set(expected))


def _label(value):
    _require(type(value) is str and 0 < len(value) <= 80 and value.strip() == value
             and not any(ord(char) < 32 or ord(char) == 127 for char in value))
    return value


def supported():
    return sys.platform == "win32" and platform.machine().lower() in {"amd64", "x86_64"} and sys.maxsize > 2**32


def _descriptor(value):
    _keys(value, {"roomId", "worldSessionId", "permissionId", "label", "recipe", "identityPolicy"})
    for name in ("roomId", "worldSessionId", "permissionId"):
        _id(value[name])
    _label(value["label"])
    _require(value["recipe"] == RECIPE and value["identityPolicy"] == POLICY)
    return dict(value)


class _WorldEndpoint:
    def __init__(self, port, valid):
        self.port, self.valid = port, valid


class TcpRooms:
    def __init__(self, exchange, coordinator, *, bridge_factory=None, endpoint_factory=GameEndpoint,
                 tunnels=None, support=None):
        self.exchange, self.coordinator = exchange, coordinator
        self._bridge_factory = bridge_factory
        self._endpoint_factory = endpoint_factory
        self._supported = supported() if support is None else support is True
        self.tunnels = tunnels or RoomTcp(exchange.transport)
        self._lock = threading.RLock()
        self._actions = threading.Lock()
        self._guest_actions = threading.Lock()
        self._stop = threading.Event()
        self._scope = lifecycle.CancellationScope()
        self._thread = None
        self._workers = []
        self._tasks = queue.Queue(maxsize=16)
        self._pending_peers = set()
        self._network_active = False
        self._runs, self._hosts, self._targets, self._connections = {}, {}, {}, {}
        self._handler = self._control
        self._stream_handler = self.tunnels.handle_event
        exchange.set_tcp_handler(self._handler)
        exchange.set_stream_handler(self._stream_handler)

    def _activate(self):
        with self._lock:
            _require(not self._stop.is_set())
            if self._thread is None:
                self._thread = threading.Thread(target=self._monitor, name="bh-tcp-worlds", daemon=True)
                self._thread.start()

    def refresh(self):
        _require(self._supported)
        # This explicit action is the same Steam initialization used by M3.
        # Reads and observation of a local Minecraft process never initialize it.
        self.exchange.refresh()
        self._activate()
        with self._lock:
            self._network_active = True
            if not self._workers:
                for index in range(4):
                    worker = threading.Thread(target=self._worker, name=f"bh-tcp-control-{index}", daemon=True)
                    self._workers.append(worker)
                    worker.start()

    def register(self, plan, label="Minecraft 1.21.1"):
        if self._bridge_factory is None:
            from .tcp_world_adapter import TcpWorldBridge
            factory = TcpWorldBridge
        else:
            factory = self._bridge_factory
        bridge = factory(plan)
        info, row = bridge.info, None
        try:
            _id(info["runId"])
            _id(info["profileId"])
            _require(type(info["slot"]) is int and 0 <= info["slot"] < 128)
            row = {"bridge": bridge, "label": _label(label), "info": dict(info),
                   "report": None, "observed": 0.0, "attached": False}
            with self._lock:
                _require(not self._stop.is_set() and len(self._runs) < MAX_RUNS and info["runId"] not in self._runs)
                self._runs[info["runId"]] = row
            self._activate()
        except BaseException:
            with self._lock:
                if row is not None and self._runs.get(info.get("runId")) is row:
                    self._runs.pop(info["runId"])
            bridge.close()
            raise
        return bridge

    def attach(self, run_id, process, identity):
        with self._lock:
            row = self._runs.get(run_id)
        if row is None:
            return
        try:
            row["bridge"].attach(process, identity)
            with self._lock:
                if self._runs.get(run_id) is row:
                    row["attached"] = True
        except (OSError, ValueError):
            self.discard(run_id)

    def discard(self, run_id):
        with self._lock:
            row = self._runs.pop(run_id, None)
            hosts = [host["id"] for host in self._hosts.values() if host["runId"] == run_id]
            connections = [item["id"] for item in self._connections.values() if item["runId"] == run_id]
        for identifier in hosts:
            self.close_host(identifier)
        for identifier in connections:
            self.disconnect(identifier)
        if row is not None:
            row["bridge"].close()

    process_ended = discard

    def _read_run(self, run_id):
        with self._lock:
            row = self._runs.get(run_id)
            _require(row is not None and row["attached"] and not self._stop.is_set())
        report = row["bridge"].read()
        _require(report["runId"] == run_id)
        report = dict(report)
        report["state"] = {"ready": "open", "open-lan-required": "open", "waiting-game": "waiting",
                           "adapter-unavailable": "unavailable"}.get(report["state"], report["state"])
        with self._lock:
            _require(self._runs.get(run_id) is row)
            row["report"], row["observed"] = dict(report), time.monotonic()
        return row, report

    def _host_alive(self, host, *, refresh=False):
        try:
            with self._lock:
                if self._hosts.get(host["id"]) is not host or not host["active"]:
                    return False
            if refresh:
                _, report = self._read_run(host["runId"])
            else:
                with self._lock:
                    row = self._runs.get(host["runId"])
                    if row is None or time.monotonic() - row["observed"] > FRESH_SECONDS:
                        return False
                    report = row["report"]
                    if report is None:
                        return False
            return (report["state"] == "open" and report["worldSessionId"] == host["worldSessionId"]
                    and report["port"] == host["port"] and (not refresh or host["socketEndpoint"].valid()))
        except (OSError, ValueError, KeyError, RuntimeError):
            return False

    def _permit_alive(self, host, permit):
        with self._lock:
            valid = (host["permits"].get(permit["peer"]) is permit and permit["active"]
                     and self.exchange.transport.is_current(permit["peer"]))
        return valid and self._host_alive(host)

    def _admission_alive(self, host, permit, admission):
        with self._lock:
            valid = (admission is not None and permit.get("admission") is admission and admission["active"]
                     and time.monotonic() - admission["checked"] <= FRESH_SECONDS)
            handle = admission.get("handle") if valid else None
        return (valid and (handle is None or not handle.snapshot()["closed"])
                and self._permit_alive(host, permit))

    def grant(self, run_id, world_session_id, peer_id):
        _id(run_id); _id(world_session_id); _id(peer_id)
        _require(self._supported)
        peer = self.exchange._peer(peer_id)
        with self._actions:
            row, report = self._read_run(run_id)
            _require(report["state"] == "open" and report["worldSessionId"] == world_session_id
                     and type(report["port"]) is int and 1 <= report["port"] <= 65535)
            endpoint = self._endpoint_factory(self.coordinator, run_id, report["port"])
            with self._lock:
                host = next((value for value in self._hosts.values() if value["runId"] == run_id), None)
            if host is not None and not self._host_alive(host):
                self.close_host(host["id"])
                host = None
            with self._lock:
                if host is None:
                    _require(len(self._hosts) < MAX_ROOMS)
                    host = {"id": secrets.token_hex(16), "runId": run_id, "worldSessionId": world_session_id,
                            "port": report["port"], "socketEndpoint": endpoint, "label": row["label"],
                            "active": True, "permits": {}}
                    host["endpoint"] = _WorldEndpoint(report["port"], lambda current=host: self._host_alive(current, refresh=True))
                    self._hosts[host["id"]] = host
                _require(host["worldSessionId"] == world_session_id and (len(host["permits"]) < 8 or peer in host["permits"]))
                permit = host["permits"].get(peer)
                if permit is None or not permit["active"]:
                    permit = {"id": secrets.token_hex(16), "peer": peer, "peerId": peer_id,
                              "active": True, "admission": None, "attempts": []}
                    host["permits"][peer] = permit
                result = host["id"]
            _require(self._permit_alive(host, permit))
        return result

    def _retire_admission(self, permit, *, expected=None):
        with self._lock:
            admission = permit.get("admission")
            if expected is not None and admission is not expected:
                return
            permit["admission"] = None
            if admission is not None:
                admission["active"] = False
                handle = admission.get("handle")
            else:
                handle = None
        if handle is not None:
            self.tunnels.unregister(handle)

    def revoke(self, host_id, peer_id, *, expected=None):
        _id(host_id); _id(peer_id)
        with self._lock:
            host = self._hosts.get(host_id)
            if host is None:
                return
            permits = [item for item in host["permits"].values()
                       if item["peerId"] == peer_id and (expected is None or item is expected)]
            for permit in permits:
                permit["active"] = False
                host["permits"].pop(permit["peer"], None)
        for permit in permits:
            self._retire_admission(permit)

    def close_host(self, host_id):
        _id(host_id)
        with self._lock:
            host = self._hosts.pop(host_id, None)
            if host is None:
                return
            host["active"] = False
            permits = list(host["permits"].values())
            for permit in permits:
                permit["active"] = False
        for permit in permits:
            self._retire_admission(permit)

    def _description(self, host, permit):
        return {"roomId": host["id"], "worldSessionId": host["worldSessionId"], "permissionId": permit["id"],
                "label": host["label"], "recipe": RECIPE, "identityPolicy": POLICY}

    def _control(self, peer, operation, value):
        # Malformed protocol stays an error. An expired world, busy tunnel
        # budget or ordinary I/O refusal is scoped to this optional service,
        # so it cannot block the friend's working M3/M4/M5 connection.
        _require(operation in {"list", "open", "check", "close"})
        if operation == "list":
            _keys(value, {"recipe"})
            _require(value["recipe"] == RECIPE)
        else:
            _keys(value, {"roomId", "worldSessionId", "permissionId", "attemptId" if operation == "open" else "admissionId"})
            for item in value.values():
                _id(item)
        try:
            return self._control_validated(peer, operation, value)
        except (OSError, ValueError, RuntimeError):
            return {"status": "unavailable"}, lambda: True

    def _control_validated(self, peer, operation, value):
        _require(self.exchange.transport.is_current(peer) and not self._stop.is_set())
        if operation == "list":
            _keys(value, {"recipe"}); _require(value["recipe"] == RECIPE)
            with self._lock:
                selected = [(host, host["permits"].get(peer)) for host in self._hosts.values()]
            selected = [(host, permit) for host, permit in selected if permit is not None and self._permit_alive(host, permit)]
            return {"status": "ready", "rooms": [self._description(*item) for item in selected]}, lambda: all(
                self._permit_alive(*item) and self._host_alive(item[0], refresh=True) for item in selected)
        fields = {"roomId", "worldSessionId", "permissionId", "attemptId" if operation == "open" else "admissionId"}
        _require(operation in {"open", "check", "close"})
        _keys(value, fields)
        for item in value.values():
            _id(item)
        with self._lock:
            host = self._hosts.get(value["roomId"])
            permit = host["permits"].get(peer) if host is not None else None
        if (host is None or permit is None or value["worldSessionId"] != host["worldSessionId"]
                or value["permissionId"] != permit["id"] or not self._permit_alive(host, permit)):
            return {"status": "unavailable"}, lambda: True
        with self._actions:
            if operation == "open":
                with self._lock:
                    admission = permit["admission"]
                if admission is None or admission["attemptId"] != value["attemptId"]:
                    now = time.monotonic()
                    with self._lock:
                        attempts = [(item, when) for item, when in permit["attempts"] if now - when < 60]
                        _require(len(attempts) < 16 and value["attemptId"] not in {item for item, _ in attempts})
                        permit["attempts"] = attempts + [(value["attemptId"], now)]
                    self._retire_admission(permit)
                    admission = {"id": secrets.token_hex(16), "attemptId": value["attemptId"],
                                 "checked": now, "active": True, "handle": None}
                    with self._lock:
                        permit["admission"] = admission
                    try:
                        handle = self.tunnels.register_host(host["endpoint"], alive=lambda: self._admission_alive(host, permit, admission))
                        admission["handle"] = handle
                        self.tunnels.allow_peer(handle, peer, alive=lambda: self._admission_alive(host, permit, admission))
                    except BaseException:
                        self._retire_admission(permit)
                        raise
                if not self._admission_alive(host, permit, admission):
                    return {"status": "unavailable"}, lambda: True
                result = {"status": "ready", **self._description(host, permit), "admissionId": admission["id"],
                          "nonce": admission["handle"].nonce.hex()}
            else:
                with self._lock:
                    admission = permit["admission"]
                    valid = admission is not None and admission["active"] and admission["id"] == value["admissionId"]
                if not valid or not self._admission_alive(host, permit, admission):
                    return {"status": "unavailable"}, lambda: True
                if operation == "close":
                    self._retire_admission(permit)
                    return {"status": "closed"}, lambda: True
                with self._lock:
                    admission["checked"] = time.monotonic()
                result = {"status": "ready", "admissionId": admission["id"]}
            return result, lambda: self._admission_alive(host, permit, admission) and self._host_alive(host, refresh=True)

    def _guest_alive(self, connection):
        try:
            with self._lock:
                valid = (self._connections.get(connection["id"]) is connection and connection["active"]
                         and time.monotonic() - connection["checked"] <= FRESH_SECONDS
                         and connection["target"]["active"] and self.exchange.transport.is_current(connection["peer"]))
            if not valid:
                return False
            with self._lock:
                row = self._runs.get(connection["runId"])
                return (row is not None and row["report"] is not None and row["attached"]
                        and time.monotonic() - row["observed"] <= FRESH_SECONDS and row["report"]["state"] != "open")
        except (OSError, ValueError, KeyError, RuntimeError):
            return False

    def connect(self, target_id, run_id):
        _id(target_id); _id(run_id)
        _require(self._supported)
        # A remote open must not hold the host-control lock: two friends can
        # open each other's rooms concurrently on the same carrier.
        with self._guest_actions:
            _, report = self._read_run(run_id)
            _require(report["state"] == "menu")
            with self._lock:
                target = self._targets.get(target_id)
                _require(target is not None and target["active"] and time.monotonic() - target["observed"] <= FRESH_SECONDS)
                _require(not any(item["active"] and (item["runId"] == run_id or item["target"] is target)
                                 for item in self._connections.values()))
                old = [key for key, item in self._connections.items() if not item["active"]]
                for key in old:
                    self._connections.pop(key)
                _require(len(self._connections) < MAX_CONNECTIONS)
                description = dict(target["description"])
            binding = {key: description[key] for key in ("roomId", "worldSessionId", "permissionId")}
            result = self.exchange.tcp_request(target["peer"], "open", {**binding, "attemptId": secrets.token_hex(16)})
            _keys(result, {"status", "roomId", "worldSessionId", "permissionId", "label", "recipe", "identityPolicy", "admissionId", "nonce"})
            _require(result["status"] == "ready" and all(result[key] == val for key, val in description.items()))
            _id(result["admissionId"])
            _require(type(result["nonce"]) is str and _HASH.fullmatch(result["nonce"]) is not None)
            connection = {"id": secrets.token_hex(16), "runId": run_id, "target": target, "peer": target["peer"],
                          "binding": {**binding, "admissionId": result["admissionId"]}, "checked": time.monotonic(),
                          "active": True, "handle": None, "phase": "waiting-game"}
            with self._lock:
                _require(target["active"] and self._targets.get(target_id) is target)
                self._connections[connection["id"]] = connection
            try:
                self._read_run(run_id)
                _require(self._guest_alive(connection))
                connection["handle"] = self.tunnels.register_guest(target["peer"], bytes.fromhex(result["nonce"]),
                                                                  alive=lambda: self._guest_alive(connection))
            except BaseException:
                self.disconnect(connection["id"])
                raise
            return connection["id"]

    def disconnect(self, connection_id):
        _id(connection_id)
        with self._lock:
            connection = self._connections.get(connection_id)
            if connection is None:
                return
            connection["active"], connection["phase"] = False, "closed"
            handle = connection["handle"]
        if handle is not None:
            self.tunnels.unregister(handle)
        # The bounded lease also expires if the close request cannot be sent.
        try:
            self._tasks.put_nowait(("close", connection))
        except queue.Full:
            pass

    def _refresh_peer(self, peer_id, peer):
        result = self.exchange.tcp_request(peer, "list", {"recipe": RECIPE}, timeout=2)
        if result == {"status": "unavailable"}:
            rows = []
        else:
            _keys(result, {"status", "rooms"})
            _require(result["status"] == "ready" and type(result["rooms"]) is list and len(result["rooms"]) <= MAX_ROOMS)
            rows = [_descriptor(row) for row in result["rooms"]]
            _require(len({row["roomId"] for row in rows}) == len(rows))
        now = time.monotonic()
        with self._lock:
            _require(not self._stop.is_set() and self.exchange.transport.is_current(peer))
            previous = [value for value in self._targets.values() if value["peer"] is peer]
            for item in previous:
                if item["description"] not in rows:
                    item["active"] = False
            protected = {item["target"]["id"] for item in self._connections.values() if item["active"]}
            for key, item in tuple(self._targets.items()):
                if not self.exchange.transport.is_current(item["peer"]):
                    item["active"] = False
                if not item["active"] and key not in protected:
                    self._targets.pop(key)
            found = set()
            for row in rows:
                target = next((item for item in previous if item["description"] == row and item["active"]), None)
                if target is None:
                    # Retired permissions never regain their UI identity.
                    _require(len(self._targets) < MAX_TARGETS)
                    target = {"id": secrets.token_hex(16), "peer": peer, "peerId": peer_id,
                              "description": row, "observed": now, "active": True}
                    self._targets[target["id"]] = target
                target["observed"] = now
                found.add(target["id"])
            for item in previous:
                if item["id"] not in found:
                    item["active"] = False
            connections = [item for item in self._connections.values() if item["peer"] is peer and item["active"]]
        for connection in connections:
            if not connection["target"]["active"]:
                self.disconnect(connection["id"])
                continue
            checked = self.exchange.tcp_request(peer, "check", connection["binding"], timeout=2)
            if checked != {"status": "ready", "admissionId": connection["binding"]["admissionId"]}:
                self.disconnect(connection["id"])
            else:
                with self._lock:
                    if connection["active"]:
                        connection["checked"] = time.monotonic()

    def _worker(self):
        with lifecycle.bind(self._scope):
            while not self._stop.is_set():
                try:
                    kind, item = self._tasks.get(timeout=.2)
                except queue.Empty:
                    continue
                try:
                    if kind == "refresh":
                        self._refresh_peer(*item)
                    elif self.exchange.transport.is_current(item["peer"]):
                        self.exchange.tcp_request(item["peer"], "close", item["binding"], timeout=1)
                except (OSError, ValueError, RuntimeError, KeyError, TypeError):
                    if kind == "refresh":
                        with self._lock:
                            for target in self._targets.values():
                                if target["peer"] is item[1]:
                                    target["active"] = False
                finally:
                    if kind == "refresh":
                        with self._lock:
                            self._pending_peers.discard(item[1])
                    self._tasks.task_done()

    def _monitor(self):
        next_network = 0.0
        while not self._stop.wait(.25):
            with self._lock:
                runs = tuple(self._runs.items())
            for run_id, row in runs:
                if not row["attached"]:
                    continue
                try:
                    self._read_run(run_id)
                except (OSError, ValueError, RuntimeError, KeyError):
                    with self._lock:
                        row["report"] = None
            with self._lock:
                hosts, connections = tuple(self._hosts.values()), tuple(self._connections.values())
            for host in hosts:
                if not self._host_alive(host):
                    self.close_host(host["id"])
                    continue
                with self._lock:
                    permits = [(permit, permit.get("admission")) for permit in host["permits"].values()]
                for permit, admission in permits:
                    if not self._permit_alive(host, permit):
                        self.revoke(host["id"], permit["peerId"], expected=permit)
                    elif admission is not None and not self._admission_alive(host, permit, admission):
                        self._retire_admission(permit, expected=admission)
            for connection in connections:
                if connection["active"]:
                    if not self._guest_alive(connection):
                        self.disconnect(connection["id"])
                    elif connection["handle"] is not None:
                        status = connection["handle"].snapshot()
                        if status["closed"]:
                            self.disconnect(connection["id"])
                        else:
                            with self._lock:
                                connection["phase"] = "tcp-connected" if status["streams"] else "waiting-game"
            now = time.monotonic()
            with self._lock:
                for key, target in tuple(self._targets.items()):
                    if now - target["observed"] > FRESH_SECONDS or not self.exchange.transport.is_current(target["peer"]):
                        target["active"] = False
                    if not target["active"] and not any(item["active"] and item["target"] is target for item in self._connections.values()):
                        self._targets.pop(key, None)
                active = self._network_active
            if active and now >= next_network:
                next_network = now + 1
                for peer_id, peer in self.exchange.current_peers():
                    with self._lock:
                        if peer in self._pending_peers:
                            continue
                        try:
                            self._tasks.put_nowait(("refresh", (peer_id, peer)))
                        except queue.Full:
                            break
                        self._pending_peers.add(peer)

    def cached_state(self):
        now = time.monotonic()
        with self._lock:
            runs = []
            for run_id, row in self._runs.items():
                report = row["report"] if now - row["observed"] <= FRESH_SECONDS else None
                state = report["state"] if report is not None else "waiting"
                world = report.get("worldSessionId") if report is not None else None
                port = report.get("port") if report is not None else None
                runs.append({"runId": run_id, "profileId": row["info"]["profileId"], "slot": row["info"]["slot"],
                             "label": row["label"], "state": state, "worldSessionId": world,
                             "canHost": state == "open" and type(port) is int and 1 <= port <= 65535,
                             "canJoin": state == "menu"})
            hosts = [{"id": host["id"], "runId": host["runId"], "worldSessionId": host["worldSessionId"],
                      "label": host["label"], "peers": [{"id": permit["peerId"], "name": permit["peer"].display_name}
                                                       for permit in host["permits"].values() if permit["active"]]}
                     for host in self._hosts.values() if host["active"]]
            rooms = [{"id": target["id"], "peerId": target["peerId"], "peerName": target["peer"].display_name,
                      "label": target["description"]["label"]} for target in self._targets.values()
                     if target["active"] and now - target["observed"] <= FRESH_SECONDS
                     and self.exchange.transport.is_current(target["peer"])]
            connections = []
            for item in self._connections.values():
                address = item["handle"].address if item["active"] and item["handle"] is not None else None
                connections.append({"id": item["id"], "roomId": item["target"]["id"], "runId": item["runId"],
                                    "label": item["target"]["description"]["label"],
                                    "address": f"127.0.0.1:{address[1]}" if address is not None else None,
                                    "phase": item["phase"] if item["active"] else "closed"})
            return copy.deepcopy({"format": FORMAT, "supported": self._supported,
                                  "recipe": RECIPE, "identityPolicy": POLICY, "liveGameAcceptance": "NOT_RUN",
                                  "runs": runs, "hosts": hosts, "rooms": rooms, "connections": connections})

    def close(self, timeout=1):
        self._stop.set()
        self._scope.cancel()
        with self._lock:
            hosts = tuple(self._hosts)
            connections = tuple(self._connections)
            runs = tuple(self._runs.values())
        for item in hosts:
            self.close_host(item)
        for item in connections:
            self.disconnect(item)
        self.tunnels.close()
        for row in runs:
            row["bridge"].close()
        deadline = time.monotonic() + max(0, min(timeout, 2))
        for worker in [self._thread, *self._workers]:
            if worker is not None and worker is not threading.current_thread():
                worker.join(max(0, deadline - time.monotonic()))
