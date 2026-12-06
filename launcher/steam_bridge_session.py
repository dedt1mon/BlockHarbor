"""One SDK helper, private pipes and one room per owning launcher service.

Development opt-in and fixed-bundle production sessions have separate startup
contracts. Ordinary launcher capability remains disabled until release review.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
import queue
import secrets
import struct
import subprocess
import sys
import threading
import time

from .steam_bridge import GuestBridge, HostBridge, MAX_FRAME, ProtocolError, decode, steam_id
from .steam_bridge_endpoint import GameEndpoint
from . import lifecycle, steam_component

MAX_IPC = 65536
MAX_PEER_IN_FLIGHT = 64 * 1024
LENGTH = struct.Struct("!I")
MESSAGE = struct.Struct("!BI")
ID = struct.Struct("!Q")
PRODUCTION_READY = struct.Struct("!HIIQ")


def capability():
    """No environment variable, test App ID or untrusted manifest opens this gate."""
    return {"available": False, "mode": "development-only", "appId": None,
            "reason": "steamworks-component-not-released", "twoClientAcceptance": "NOT_RUN",
            "message": "Steam-компонент ещё не включён в публичный выпуск; нужны согласованный собственный App ID и подтверждённый способ запуска. Проверка двух ПК ещё не проведена."}


def packet(kind, request, payload=b""):
    if type(kind) is not int or not 0 <= kind <= 255 or type(request) is not int or not 0 <= request < 2**32:
        raise ValueError("Invalid private IPC message")
    if type(payload) is not bytes or len(payload) > MAX_IPC - MESSAGE.size:
        raise ValueError("Private IPC payload exceeds its bound")
    return LENGTH.pack(MESSAGE.size + len(payload)) + MESSAGE.pack(kind, request) + payload


def read_packet(stream):
    def exact(size):
        data = bytearray()
        while len(data) < size:
            block = stream.read(size - len(data))
            if not block:
                raise EOFError("Steam helper closed its private pipe")
            data.extend(block)
        return bytes(data)
    size = LENGTH.unpack(exact(4))[0]
    if not MESSAGE.size <= size <= MAX_IPC:
        raise ProtocolError("Invalid private IPC message length")
    body = exact(size)
    kind, request = MESSAGE.unpack_from(body)
    return kind, request, body[MESSAGE.size:]


def inspect_build(directory):
    root = Path(directory).absolute()
    if root.is_symlink() or root.resolve() != root or not root.is_dir():
        raise ValueError("Select a real local development build directory")
    metadata = root / "steam-bridge-build.json"
    if metadata.is_symlink() or not metadata.is_file() or metadata.stat().st_size > 16384:
        raise ValueError("Missing bounded development build receipt")
    def pairs(rows):
        out = {}
        for key, value in rows:
            if key in out:
                raise ValueError("Duplicate build receipt key")
            out[key] = value
        return out
    receipt = json.loads(metadata.read_text(encoding="utf-8"), object_pairs_hook=pairs)
    if (not isinstance(receipt, dict) or type(receipt.get("schema")) is not int or receipt.get("schema") != 1 or receipt.get("mode") != "development-480"
            or receipt.get("appId") != 480 or receipt.get("productionReady") is not False
            or receipt.get("steamTwoClientAcceptance") != "NOT_RUN"):
        raise ValueError("This coordinator only accepts explicit development-480 builds")
    executable = "blockharbor-steam-dev.exe" if sys.platform == "win32" else "blockharbor-steam-dev"
    library = "steam_api64.dll" if sys.platform == "win32" else "libsteam_api.so"
    expected = {executable, library, "steam_appid.txt"}
    files = receipt.get("files")
    if not isinstance(files, dict) or set(files) != expected:
        raise ValueError("Unexpected development build file set")
    for name, record in files.items():
        path = root / name
        if path.is_symlink() or path.resolve() != path or not path.is_file():
            raise ValueError("A development runtime file was redirected or removed")
        size = record.get("size") if isinstance(record, dict) else None
        digest = record.get("sha256") if isinstance(record, dict) else None
        if type(size) is not int or not 0 < size <= 128 * 1024 * 1024 or path.stat().st_size != size:
            raise ValueError("Development file size mismatch")
        with path.open("rb") as source:
            actual = hashlib.file_digest(source, "sha256").hexdigest()
        if type(digest) is not str or not hmac.compare_digest(actual, digest):
            raise ValueError("Development file digest mismatch")
    if (root / "steam_appid.txt").read_bytes() != b"480\n":
        raise ValueError("Development App ID does not match the supplied build")
    return root, root / executable


class DevelopmentSession:
    """Not reachable through production HTTP routes; invoked explicitly by tools.

    endpoint_valid must check ownership/birth of the selected game process and
    its listening port. The developer smoke tool instead owns its own test TCP
    service; it never claims to have checked a real Minecraft process.
    """
    def __init__(self, directory, *, development=False):
        if development is not True:
            raise ValueError("Steam test App ID requires an explicit development session")
        root, executable = inspect_build(directory)
        self._start(root, executable, "--development-480")

    def _start(self, root, executable, argument, *, process_options=None):
        self._lock = threading.RLock()
        self._credit = threading.Condition(self._lock)
        self._in_flight = {}
        self._pending_frames = {}
        self._outgoing = queue.Queue(maxsize=64)
        self._events = queue.Queue(maxsize=64)
        self._closed = threading.Event()
        self._ready = threading.Event()
        self._bridge = None
        self._state = "starting"
        self._counter = 1
        self._pending = {}
        self._invitations = {}
        self._friends = []
        self._self_id = None
        self._lobby = None
        # Shell is never involved. SDK files are resolved from this explicit cwd.
        with lifecycle.guard():
            self._process = subprocess.Popen([str(executable), argument], cwd=root,
                                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                             close_fds=True, **(process_options or {}))
        self._writer = threading.Thread(target=self._write, daemon=True, name="steam-helper-write")
        self._reader = threading.Thread(target=self._read, daemon=True, name="steam-helper-read")
        self._timer = threading.Thread(target=self._watch, daemon=True, name="steam-helper-watch")
        try:
            for thread in (self._writer, self._reader, self._timer):
                thread.start()
            deadline = time.monotonic() + 10
            while not self._ready.wait(0.05) and time.monotonic() < deadline:
                lifecycle.check()
            lifecycle.check()
            if not self._ready.is_set() or self._state != "idle":
                raise RuntimeError("Steamworks helper did not initialize in a valid Steam context")
        except BaseException:
            self.close()
            raise

    def _event(self, kind, **fields):
        row = {"kind": kind, **fields}
        with self._lock:
            try:
                self._events.put_nowait(row)
            except queue.Full:
                try:
                    self._events.get_nowait()
                except queue.Empty:
                    pass
                self._events.put_nowait(row)

    def _enqueue(self, kind, request, payload=b""):
        if self._closed.is_set():
            raise RuntimeError("Steam development session is closed")
        try:
            self._outgoing.put(packet(kind, request, payload), timeout=3)
        except queue.Full as error:
            raise BufferError("Steam transport backpressure limit") from error

    def _command(self, kind, payload=b""):
        with self._lock:
            if len(self._pending) >= 16 or self._counter >= 2**32:
                raise RuntimeError("Too many pending Steam commands")
            request = self._counter
            self._counter += 1
            self._pending[request] = (kind, time.monotonic() + 15)
        try:
            self._enqueue(kind, request, payload)
        except Exception:
            with self._lock:
                self._pending.pop(request, None)
            raise
        return request

    def _send(self, peer, raw):
        steam_id(peer)
        _, nonce, number, sequence, _ = decode(raw)
        key = (peer, nonce)
        frame_key = (peer, nonce, number, sequence)
        deadline = time.monotonic() + 30
        with self._credit:
            while True:
                if (self._closed.is_set() or self._bridge is None or self._bridge.nonce != nonce
                        or not self._bridge.has_stream(peer, number)):
                    raise RuntimeError("Steam room is closed")
                queued = self._in_flight.get(key, 0)
                if queued + len(raw) <= MAX_PEER_IN_FLIGHT:
                    if frame_key in self._pending_frames:
                        raise ProtocolError("Duplicate outgoing frame identity")
                    self._in_flight[key] = queued + len(raw)
                    self._pending_frames[frame_key] = len(raw)
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise BufferError("Steam peer remained congested")
                self._credit.wait(remaining)
        try:
            self._enqueue(5, 0, ID.pack(peer) + raw)
        except Exception:
            with self._credit:
                if self._pending_frames.pop(frame_key, None) is not None:
                    self._in_flight[key] = max(0, self._in_flight.get(key, 0) - len(raw))
                self._credit.notify_all()
            raise

    def friends(self):
        return self._command(1)

    def _forget_peer_credit(self, peer):
        with self._credit:
            self._in_flight = {key: value for key, value in self._in_flight.items() if key[0] != peer}
            self._pending_frames = {key: value for key, value in self._pending_frames.items() if key[0] != peer}
            self._credit.notify_all()

    def host(self, port, endpoint_valid):
        with self._lock:
            if self._state != "idle":
                raise ValueError("Close the current Steam room first")
            bridge = HostBridge(port, endpoint_valid, self._send)
            self._bridge, self._state = bridge, "creating"
        try:
            return self._command(2, bridge.nonce)
        except Exception:
            self.close_room()
            raise

    def host_game(self, coordinator, run_id, port):
        endpoint = GameEndpoint(coordinator, run_id, port)
        return self.host(endpoint.port, endpoint.valid)

    def invite(self, peer):
        steam_id(peer)
        with self._lock:
            if self._state != "hosting":
                raise ValueError("Create a Steam room before inviting a friend")
        return self._command(3, ID.pack(peer))

    def join(self, lobby):
        steam_id(lobby)
        with self._lock:
            if self._state != "idle" or self._invitations.get(lobby, 0) <= time.monotonic():
                raise ValueError("No current accepted invitation for this room")
            self._state = "joining"
        try:
            return self._command(4, ID.pack(lobby))
        except Exception:
            with self._lock:
                self._state = "idle"
            raise

    def revoke(self, peer):
        steam_id(peer)
        with self._lock:
            if self._state != "hosting" or not isinstance(self._bridge, HostBridge):
                raise ValueError("No hosted room")
            bridge = self._bridge
        bridge.revoke_peer(peer)
        self._forget_peer_credit(peer)
        return self._command(8, ID.pack(peer))

    def close_room(self):
        with self._lock:
            if self._closed.is_set() or self._state == "closing":
                return
            bridge, self._bridge = self._bridge, None
            self._lobby = None
            self._state = "closing"
            self._pending.clear()
            self._in_flight.clear()
            self._pending_frames.clear()
            self._credit.notify_all()
        if bridge is not None:
            bridge.close()
        if not self._closed.is_set():
            self._command(6)

    def snapshot(self):
        with self._lock:
            bridge = self._bridge
            return {"mode": "development-480", "productionReady": False, "state": self._state,
                    "selfId": str(self._self_id) if self._self_id else None,
                    "lobbyId": str(self._lobby) if self._lobby else None,
                    "friends": list(self._friends),
                    "address": ("127.0.0.1:" + str(bridge.address[1])) if isinstance(bridge, GuestBridge) else None,
                    "bridge": bridge.snapshot() if bridge else None}

    def events(self):
        rows = []
        while len(rows) < 64:
            try:
                rows.append(self._events.get_nowait())
            except queue.Empty:
                break
        return rows

    def _write(self):
        try:
            while True:
                try:
                    row = self._outgoing.get(timeout=0.2)
                except queue.Empty:
                    if self._process.poll() is not None:
                        return
                    continue
                self._process.stdin.write(row)
                self._process.stdin.flush()
                if row[4] == 7:
                    return
        except (OSError, ValueError):
            self._fail()

    def _read(self):
        try:
            while not self._closed.is_set():
                self._dispatch(*read_packet(self._process.stdout))
        except (OSError, EOFError, ValueError, RuntimeError):
            self._fail()

    def _dispatch(self, kind, request, payload):
        if kind == 137 and request == 0 and len(payload) == 52:
            peer = steam_id(ID.unpack_from(payload)[0])
            nonce = payload[8:40]
            number, sequence, size = struct.unpack_from("!III", payload, 40)
            with self._credit:
                key = (peer, nonce)
                frame_key = (peer, nonce, number, sequence)
                expected = self._pending_frames.get(frame_key)
                if self._bridge is None or nonce != self._bridge.nonce or expected is None:
                    return  # Cancelled room/peer credit cannot affect another room.
                queued = self._in_flight.get(key, 0)
                if not 48 <= size <= MAX_FRAME or size != expected or size > queued:
                    raise ProtocolError("Invalid helper send credit")
                del self._pending_frames[frame_key]
                self._in_flight[key] = queued - size
                self._credit.notify_all()
            return
        if kind == 128 and request == 0 and len(payload) == 8:
            with self._lock:
                if self._state != "starting":
                    raise ProtocolError("Unexpected helper initialization")
                self._self_id = steam_id(ID.unpack(payload)[0])
                self._state = "idle"
            self._ready.set()
            return
        if kind == 133 and request == 0 and 8 + 48 <= len(payload) <= 8 + MAX_FRAME:
            peer, raw = ID.unpack_from(payload)[0], payload[8:]
            with self._lock:
                bridge = self._bridge
            if bridge is None:
                return
            try:
                _, nonce, _, _, _ = decode(raw)
                if not hmac.compare_digest(nonce, bridge.nonce):
                    return  # Late traffic from an old room cannot revoke a current peer.
                bridge.receive(peer, raw)
            except ProtocolError:
                if isinstance(bridge, HostBridge):
                    bridge.revoke_peer(peer)
                    self._forget_peer_credit(peer)
                    self._command(8, ID.pack(peer))
                else:
                    self.close_room()
            return
        if kind == 131 and request == 0 and len(payload) == 16:
            sender, lobby = struct.unpack("!QQ", payload)
            steam_id(sender); steam_id(lobby)
            with self._lock:
                if len(self._invitations) >= 8:
                    self._invitations.pop(next(iter(self._invitations)))
                self._invitations[lobby] = time.monotonic() + 600
            self._event("invitation", senderId=str(sender), lobbyId=str(lobby))
            return
        if kind == 136 and len(payload) == 8:
            peer = steam_id(ID.unpack(payload)[0])
            with self._lock:
                bridge = self._bridge
                if request:
                    pending = self._pending.pop(request, None)
                    if pending is None:
                        return
                    if pending[0] != 8:
                        raise ProtocolError("Peer closure does not match the pending command")
                if isinstance(bridge, GuestBridge) and peer != bridge.host:
                    return
            if bridge is not None:
                bridge.revoke_peer(peer)
                self._forget_peer_credit(peer)
                if isinstance(bridge, GuestBridge):
                    self.close_room()
            self._event("peer-closed", peerId=str(peer))
            return
        with self._lock:
            pending = self._pending.pop(request, None)
        if pending is None:
            return  # A late result after explicit cancellation cannot revive a room.
        command = pending[0]
        if kind == 255:
            code = payload.decode("ascii", errors="replace")[:80]
            self._event("error", code=code)
            if command in (2, 4, 6):
                self.close_room()
            return
        if kind == 129 and command == 1:
            if len(payload) < 2:
                raise ProtocolError("Invalid friend list")
            count = struct.unpack_from("!H", payload)[0]
            if count > 256:
                raise ProtocolError("Friend list limit")
            at, friends = 2, []
            for _ in range(count):
                if len(payload) - at < 10:
                    raise ProtocolError("Truncated friend list")
                peer, length = struct.unpack_from("!QH", payload, at); at += 10
                steam_id(peer)
                if length > 128 or length > len(payload) - at:
                    raise ProtocolError("Invalid friend display name")
                name = payload[at:at + length].decode("utf-8", errors="replace"); at += length
                friends.append({"id": str(peer), "name": "".join(c for c in name if c >= " " and c != "\x7f")})
            if at != len(payload):
                raise ProtocolError("Trailing friend list data")
            with self._lock:
                self._friends = friends
            self._event("friends-updated")
        elif kind == 130 and command == 2 and len(payload) == 8:
            with self._lock:
                if self._state != "creating":
                    return
                self._lobby = ID.unpack(payload)[0]
                self._state = "hosting"
            self._event("room-created")
        elif kind == 134 and command == 3 and len(payload) == 8:
            with self._lock:
                if self._state != "hosting" or not isinstance(self._bridge, HostBridge):
                    return
                self._bridge.allow_peer(ID.unpack(payload)[0])
            self._event("invitation-sent", peerId=str(ID.unpack(payload)[0]))
        elif kind == 132 and command == 4 and len(payload) == 48:
            owner, lobby = struct.unpack_from("!QQ", payload)
            with self._lock:
                if self._state != "joining":
                    return
                self._bridge = GuestBridge(owner, payload[16:], self._send)
                self._lobby, self._state = lobby, "joined"
            self._event("local-listener-ready")
        elif kind == 135 and command == 6 and not payload:
            with self._lock:
                if self._state == "closing":
                    self._state = "idle"
            self._event("room-closed")
        else:
            raise ProtocolError("Helper response does not match the pending command")

    def _watch(self):
        while not self._closed.wait(0.25):
            with self._lock:
                expired = any(deadline < time.monotonic() for _, deadline in self._pending.values())
                bridge = self._bridge
            if expired or self._process.poll() is not None:
                self._fail()
                return
            if bridge is not None and bridge.snapshot()["closed"]:
                self.close_room()

    def _fail(self):
        try:
            self._event("transport-closed")
        finally:
            self.close()

    def close(self):
        with self._lock:
            if self._closed.is_set():
                return
            self._closed.set()
            self._ready.set()
            bridge, self._bridge = self._bridge, None
            self._pending.clear()
            self._in_flight.clear()
            self._pending_frames.clear()
            self._credit.notify_all()
            self._state = "closed"
        if bridge is not None:
            bridge.close("transport-closed")
        # Discard queued game data, then give the helper a short chance to leave
        # its lobby and shut Steamworks down. A blocked writer cannot delay exit.
        while True:
            try:
                self._outgoing.get_nowait()
            except queue.Empty:
                break
        try:
            self._outgoing.put_nowait(packet(7, 1))
        except queue.Full:
            pass
        if self._process.poll() is None:
            try:
                self._process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self._process.terminate()
                try:
                    self._process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self._process.kill(); self._process.wait(timeout=2)
        for stream in (self._process.stdin, self._process.stdout):
            try:
                stream.close()
            except (OSError, ValueError):
                pass
        deadline = time.monotonic() + 1
        for thread in (self._reader, self._writer, self._timer):
            if thread is not threading.current_thread() and thread.ident is not None:
                thread.join(max(0, deadline - time.monotonic()))


def _individual(value):
    """Mirror SDK 1.65's valid individual-account shape, not account ownership."""
    steam_id(value)
    if not ((value & 0xFFFFFFFF) > 0 and ((value >> 32) & 0xFFFFF) == 1
            and ((value >> 52) & 0xF) == 1 and 1 <= (value >> 56) <= 4):
        raise ProtocolError("Invalid individual Steam identity")
    return value


def _production_process_options(identity):
    # Preserve a launcher's inherited Steam context unchanged. Never manufacture
    # it by adding an App ID, and never mistake these variables for proof of
    # entitlement: the native SDK must still verify runtime ID/license/user.
    # A Steam-app CGameID has the app's numeric identity; non-Steam shortcut or
    # mismatched contexts are not an approved fallback for this component.
    expected = str(steam_component.app_id(identity))
    identities = {"steamappid", "steamgameid", "steamoverlaygameid", "steam_appid",
                  "steam_gameid", "steam_overlay_gameid"}
    environment = dict(os.environ)
    if any(value != expected for key, value in environment.items() if key.casefold() in identities):
        raise steam_component.ComponentUnavailable("steam-component-inherited-identity-conflict")
    options = {"env": environment, "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    if hasattr(subprocess, "STARTUPINFO"):
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = 0
        options["startupinfo"] = startup
    return options


class ProductionSession(DevelopmentSession):
    """Disabled-by-default production draft; only a fixed verified bundle runs.

    The caller owns actual App/Popen/run/slot validation and closes this session
    when that binding is lost. Neither browser paths nor browser-supplied process
    identities are accepted here. This class does not grant Steam entitlement or
    enable the public release gate.
    """
    def __init__(self):
        self._component = steam_component.require_component()
        self._offers = {}
        self._granted_peers = set()
        self._relay_status = "unknown"
        self._join_expected = None
        self._start(self._component.directory, self._component.executable, "--production",
                    process_options=_production_process_options(self._component.app_id))

    def host(self, port, endpoint_valid):
        raise ValueError("Production hosting requires a service-owned GameEndpoint")

    def host_game(self, endpoint):
        if not isinstance(endpoint, GameEndpoint) or not endpoint.valid():
            raise ValueError("The selected live game endpoint is no longer owned")
        return DevelopmentSession.host(self, endpoint.port, endpoint.valid)

    def invite(self, peer):
        return super().invite(_individual(peer))

    def revoke(self, peer):
        return super().revoke(_individual(peer))

    def _prune_offers(self):
        now = time.monotonic()
        for token, offer in list(self._offers.items()):
            if offer[2] <= now:
                self._offers.pop(token)
                self._invitations.pop(offer[1], None)

    def join(self, token):
        with self._lock:
            self._prune_offers()
            offer = self._offers.get(token) if type(token) is str else None
            if offer is None or self._state != "idle":
                raise ValueError("Select a current invitation from this Steam session")
            sender, lobby, _, _ = offer
            self._join_expected = (lobby, sender)
            try:
                request = DevelopmentSession.join(self, lobby)
            except BaseException:
                self._join_expected = None
                raise
            # A local invitation is single-use. A later rejoin requires a fresh
            # current notification, never a retained raw lobby ID.
            self._offers.pop(token, None)
            self._invitations.pop(lobby, None)
            return request

    def dismiss(self, token):
        with self._lock:
            self._prune_offers()
            offer = self._offers.pop(token, None) if type(token) is str else None
            if offer is None:
                raise ValueError("Select a current invitation from this Steam session")
            self._invitations.pop(offer[1], None)
            return self._command(9, ID.pack(offer[1]))

    def close_room(self):
        with self._lock:
            self._offers.clear()
            self._granted_peers.clear()
            self._invitations.clear()
            self._join_expected = None
        return super().close_room()

    def close(self):
        with self._lock:
            self._offers.clear()
            self._granted_peers.clear()
            self._invitations.clear()
            self._join_expected = None
        return super().close()

    def snapshot(self):
        with self._lock:
            self._prune_offers()
            result = super().snapshot()
            result.pop("lobbyId")
            result.update(mode="production", appId=self._component.app_id,
                          productionReady=self._component.production_ready,
                          twoClientAcceptance=self._component.two_client_acceptance,
                          steamContextReady=self._state not in {"starting", "closed"},
                          relayStatus=self._relay_status if not self._closed.is_set() else "unknown",
                          grantedPeers=[str(peer) for peer in sorted(self._granted_peers)],
                          invitations=[{"token": token, "senderId": str(offer[0]),
                                        "expiresInSeconds": max(0, int(offer[2] - time.monotonic())),
                                        "joinRequested": offer[3]} for token, offer in self._offers.items()])
            return result

    def events(self):
        with self._lock:
            self._prune_offers()
            return [row for row in super().events()
                    if row["kind"] != "invitation" or row.get("token") in self._offers]

    def _event(self, kind, **fields):
        # Only bounded status information is allowed into the service/UI layer.
        # Raw lobby IDs, nonces, IPC bytes and SDK diagnostics stay private.
        if kind == "invitation":
            fields = {key: fields[key] for key in ("token", "senderId", "joinRequested")}
        elif kind in {"peer-closed", "invitation-sent"}:
            peer = _individual(int(fields["peerId"]))
            with self._lock:
                if kind == "invitation-sent":
                    if peer not in self._granted_peers and len(self._granted_peers) >= 8:
                        raise ProtocolError("Production grant bound exceeded")
                    self._granted_peers.add(peer)
                else:
                    self._granted_peers.discard(peer)
            fields = {"peerId": str(peer)}
        elif kind == "error":
            code = fields.get("code", "")
            fields = {"code": code if code and len(code) <= 80 and all(c in "abcdefghijklmnopqrstuvwxyz0123456789-" for c in code)
                      else "steam-helper-error"}
        elif kind == "relay-status":
            fields = {"status": fields["status"]}
        elif kind in {"friends-updated", "room-created", "local-listener-ready",
                      "room-closed", "transport-closed", "invitation-dismissed"}:
            fields = {}
        else:
            raise ProtocolError("Unknown production session event")
        super()._event(kind, **fields)

    def _dispatch(self, kind, request, payload):
        with self._lock:
            if self._closed.is_set():
                return
            if kind == 138:
                if self._state != "starting" or request != 0 or len(payload) != PRODUCTION_READY.size:
                    raise ProtocolError("Invalid production helper initialization")
                protocol, compiled, runtime, peer = PRODUCTION_READY.unpack(payload)
                if protocol != steam_component.PROTOCOL_VERSION or compiled != self._component.app_id or runtime != compiled:
                    raise ProtocolError("Production helper identity mismatch")
                self._self_id = _individual(peer)
                self._state = "idle"
                self._ready.set()
                return
            if self._state == "starting" or kind == 128:
                raise ProtocolError("Production handshake is required")
            unsolicited = {131: (16, 16), 133: (8 + 48, 8 + MAX_FRAME), 137: (52, 52),
                           139: (16, 16), 141: (1, 1)}
            replies = {129: (2, MAX_IPC), 130: (8, 8), 132: (48, 48), 134: (8, 8),
                       135: (0, 0), 140: (8, 8), 255: (1, 80)}
            limits = unsolicited.get(kind) or replies.get(kind)
            if kind == 136:
                limits = (8, 8)
            if (limits is None or not limits[0] <= len(payload) <= limits[1]
                    or kind in unsolicited and request != 0 or kind in replies and request == 0):
                raise ProtocolError("Invalid production message shape")
            if kind == 141:
                if request != 0 or len(payload) != 1 or payload[0] > 3:
                    raise ProtocolError("Invalid relay availability response")
                self._relay_status = ("unknown", "checking", "available", "unavailable")[payload[0]]
                self._event("relay-status", status=self._relay_status)
                return
            if kind in (131, 139):
                if request != 0 or len(payload) != 16:
                    raise ProtocolError("Invalid production invitation")
                if self._state == "closing":
                    return  # A queued pre-close notification cannot revive an offer.
                sender, lobby = struct.unpack("!QQ", payload)
                _individual(sender); steam_id(lobby)
                if sender == self._self_id:
                    raise ProtocolError("Self invitation is invalid")
                self._prune_offers()
                for token, offer in list(self._offers.items()):
                    if offer[1] == lobby:
                        del self._offers[token]
                if len(self._offers) >= 8:
                    old = self._offers.pop(next(iter(self._offers)))
                    self._invitations.pop(old[1], None)
                token = secrets.token_urlsafe(24)
                deadline = time.monotonic() + 600
                self._offers[token] = (sender, lobby, deadline, kind == 131)
                self._invitations[lobby] = deadline
                self._event("invitation", token=token, senderId=str(sender), joinRequested=kind == 131)
                return
            if kind == 140:
                pending = self._pending.pop(request, None)
                if pending is None:
                    return
                if pending[0] != 9 or len(payload) != 8:
                    raise ProtocolError("Invitation dismissal does not match its command")
                self._event("invitation-dismissed")
                return
            if kind == 132:
                pending = self._pending.get(request)
                if pending is not None and pending[0] == 4:
                    if len(payload) != 48:
                        raise ProtocolError("Invalid joined-room response")
                    sender, lobby = struct.unpack_from("!QQ", payload)
                    if self._join_expected != (lobby, _individual(sender)):
                        raise ProtocolError("Joined room does not match the selected invitation")
                    self._join_expected = None
        super()._dispatch(kind, request, payload)
        if kind == 129:
            with self._lock:
                for friend in self._friends:
                    _individual(int(friend["id"]))
