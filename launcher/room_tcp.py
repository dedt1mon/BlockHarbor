"""Ephemeral TCP tunnels over the already authenticated room carrier.

The product coordinator supplies live process/world and permission authority.
No browser or network value selects a host address, executable or local port.
TCP forwards bytes unchanged; it does not authenticate a Minecraft account,
announce a successful game login, provide skins or transport a UDP voice lane.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import queue
import secrets
import threading
import time

from . import steam_bridge as bridge
from .room_transport import MAX_PEERS, MAX_STREAM_PEER_FRAMES, PeerHandle, StalePeer, TransportEvent


MAX_TUNNELS = 32
MAX_PEER_TUNNELS = 4
SEND_SECONDS = 10
_CLOSE_PREFIX = b"BHTC\x01"


def _alive(callback):
    try:
        return callback() is True
    except (OSError, ValueError, RuntimeError, KeyError, TypeError):
        return False


def _peer_number(peer):
    if type(peer) is not PeerHandle or not peer.peer_id.startswith("steam:"):
        raise ValueError("A current authenticated Steam peer is required")
    text = peer.peer_id[6:]
    if not text.isascii() or not text.isdecimal() or len(text) != 17 or text[0] == "0":
        raise ValueError("Invalid authenticated Steam identity")
    number = int(text)
    if (number >> 56 != 1 or number >> 52 & 15 != 1
            or number >> 32 & 0xfffff != 1 or not number & 0xffffffff):
        raise ValueError("A public individual Steam identity is required")
    return number


@dataclass(eq=False)
class _Grant:
    peer: PeerHandle
    alive: object
    active: bool = True


@dataclass(eq=False)
class Tunnel:
    """An owned local handle, not an object reconstructible from a public DTO.

    ``nonce`` is private control data for this one admission. The product may
    send it to its permitted peer, but must not place it in UI state or logs.
    A closed handle and a revoked peer grant can never be registered again.
    """
    _owner: object = field(repr=False)
    role: str
    nonce: bytes = field(repr=False)
    _alive: object = field(repr=False)
    _bridge: object = field(default=None, repr=False)
    _peer: PeerHandle | None = field(default=None, repr=False)
    _grants: dict = field(default_factory=dict, repr=False)
    _closed: bool = False
    _reason: str = ""

    @property
    def address(self):
        with self._owner._lock:
            if self._closed or self.role != "guest" or self._bridge is None:
                return None
            return self._bridge.address

    def snapshot(self):
        with self._owner._lock:
            current = self._bridge
            closed, reason = self._closed, self._reason
        state = current.snapshot() if current is not None else {"closed": True, "streams": 0, "peers": 0, "reason": "closed"}
        return {"role": self.role, "closed": closed or state["closed"],
                "streams": 0 if closed else state["streams"],
                "peers": 0 if closed else state["peers"],
                "reason": reason if closed else state["reason"]}


@dataclass(eq=False)
class _Worker:
    peer: PeerHandle
    pending: queue.Queue = field(default_factory=lambda: queue.Queue(maxsize=MAX_STREAM_PEER_FRAMES))
    stop: threading.Event = field(default_factory=threading.Event)
    thread: object = None


class RoomTcp:
    """Trusted tunnel registry; reads and construction never start Steam.

    Register one fresh host tunnel per permitted guest admission. ``alive``
    callbacks return exactly True only while their original world/permission
    remains current. The caller must use terminally revocable authority, not
    infer a new world from the same process or reused listening-port number.

    ``handle_event`` is a nonblocking RoomExchange pump hook. Per-peer workers
    write to local TCP sockets and return transport credits after consumption;
    a stalled player cannot block every other peer or the ordinary room pump.
    """

    def __init__(self, transport):
        self.transport = transport
        self.login_gate = None
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._handles = {}
        self._workers = {}
        self._retired = []
        self._watcher = None

    def _activate(self):
        with self._lock:
            if self._stop.is_set():
                raise ValueError("TCP coordinator is closed")
            if self._watcher is None:
                self._watcher = threading.Thread(target=self._watch, name="bh-room-tcp-watch", daemon=True)
                self._watcher.start()

    def _owned(self, handle):
        return (type(handle) is Tunnel and handle._owner is self and not handle._closed
                and self._handles.get(handle.nonce) is handle)

    def _room(self, handle):
        with self._lock:
            valid = not self._stop.is_set() and self._owned(handle)
        return valid and _alive(handle._alive)

    def _permission(self, handle, peer):
        if not self._room(handle) or not self.transport.is_current(peer):
            return False
        with self._lock:
            if handle.role == "guest":
                return handle._peer is peer
            grant = handle._grants.get(_peer_number(peer))
            valid = grant is not None and grant.active and grant.peer is peer
        return valid and _alive(grant.alive)

    def _capacity(self, peer=None, *, adding=True):
        if self._stop.is_set() or adding and len(self._handles) + len(self._retired) >= MAX_TUNNELS:
            raise ValueError("TCP tunnel limit or closed coordinator")
        if peer is not None:
            count = sum(handle._peer is peer or any(grant.active and grant.peer is peer for grant in handle._grants.values())
                        for handle in self._handles.values())
            if count >= MAX_PEER_TUNNELS:
                raise ValueError("TCP peer tunnel limit")

    def _host_endpoint(self, handle, endpoint):
        if not self._room(handle) or not _alive(endpoint.valid):
            return False
        with self._lock:
            grants = tuple(handle._grants.values())
        # A host handle is one admission. Recheck it before and after the
        # actual connect(), even if a disconnect races a previously polled OPEN.
        return not grants or all(grant.active and self.transport.is_current(grant.peer) and _alive(grant.alive)
                                 for grant in grants)

    def register_host(self, endpoint, *, alive):
        if (not callable(alive) or not callable(getattr(endpoint, "valid", None))
                or type(getattr(endpoint, "port", None)) is not int
                or not 1 <= endpoint.port <= 65535 or not _alive(alive) or not _alive(endpoint.valid)):
            raise ValueError("A confirmed current game world and owned endpoint are required")
        self._activate()
        with self._lock:
            self._capacity()
            handle = Tunnel(self, "host", secrets.token_bytes(32), alive)
            self._handles[handle.nonce] = handle
        core = None
        try:
            core = bridge.HostBridge(endpoint.port, lambda: self._host_endpoint(handle, endpoint),
                                     lambda peer, raw: self._send(handle, peer, raw), nonce=handle.nonce)
            with self._lock:
                handle._bridge = core
                valid = self._owned(handle) and not self._stop.is_set()
            if not valid or not self._room(handle):
                raise ValueError("TCP world changed while preparing its endpoint")
            return handle
        except BaseException:
            self.unregister(handle)
            # close()/unregister() may have removed the reserved handle while
            # the constructor was outside our lock and _bridge was still None.
            if core is not None:
                core.close()
            raise

    def allow_peer(self, handle, peer, *, alive):
        number = _peer_number(peer)
        if not callable(alive) or not self._room(handle) or not self.transport.is_current(peer) or not _alive(alive):
            raise ValueError("A current TCP admission is required")
        with self._lock:
            if not self._owned(handle) or handle.role != "host" or handle._bridge is None:
                raise ValueError("An owned host tunnel is required")
            if handle._grants:
                raise ValueError("Create a fresh tunnel for a new TCP admission")
            self._capacity(peer, adding=False)
            grant = _Grant(peer, alive)
            handle._grants[number] = grant
            core = handle._bridge
        try:
            core.allow_peer(number, expires_in=3600)
            if not self._permission(handle, peer):
                raise ValueError("TCP admission changed while enabling it")
        except Exception:
            self.revoke_peer(handle, peer)
            raise

    def register_guest(self, peer, nonce, *, alive):
        number = _peer_number(peer)
        if (type(nonce) is not bytes or len(nonce) != 32 or not callable(alive)
                or not self.transport.is_current(peer) or not _alive(alive)):
            raise ValueError("A current permitted remote TCP admission is required")
        self._activate()
        with self._lock:
            self._capacity(peer)
            if nonce in self._handles:
                raise ValueError("TCP admission nonce is already in use")
            handle = Tunnel(self, "guest", nonce, alive, _peer=peer)
            self._handles[nonce] = handle
        core = None
        try:
            core = bridge.GuestBridge(number, nonce, lambda remote, raw: self._send(handle, remote, raw),
                                      login_gate=self.login_gate)
            with self._lock:
                handle._bridge = core
                valid = self._owned(handle) and not self._stop.is_set()
            if not valid or not self._permission(handle, peer):
                raise ValueError("TCP admission changed while opening loopback")
            return handle
        except BaseException:
            self.unregister(handle)
            if core is not None:
                core.close()
            raise

    def _send(self, handle, number, raw):
        _kind, nonce, stream, _sequence, _payload = bridge.decode(raw)
        if nonce != handle.nonce:
            raise ValueError("TCP frame belongs to another admission")
        deadline = time.monotonic() + SEND_SECONDS
        while True:
            with self._lock:
                if not self._owned(handle) or handle._bridge is None:
                    raise StalePeer("TCP admission was revoked")
                if handle.role == "guest":
                    peer = handle._peer
                else:
                    grant = handle._grants.get(number)
                    peer = grant.peer if grant is not None and grant.active else None
                core = handle._bridge
            if (peer is None or _peer_number(peer) != number or not self._permission(handle, peer)
                    or not core.has_stream(number, stream)):
                raise StalePeer("TCP admission or stream is no longer current")
            try:
                self.transport.send_stream(peer, raw)
                return
            except BufferError:
                if time.monotonic() >= deadline or self._stop.wait(.005):
                    raise BufferError("TCP receiver remained congested") from None

    def handle_event(self, event):
        if type(event) is not TransportEvent:
            raise ValueError("An original transport event is required")
        if event.kind == "disconnected":
            self.peer_closed(event.peer)
            return
        if event.kind != "stream":
            return
        if self._stop.is_set() or not self.transport.is_current(event.peer):
            self.transport.ack_stream(event)
            return
        try:
            _peer_number(event.peer)
            self._activate()
            with self._lock:
                worker = self._workers.get(event.peer)
                if worker is None:
                    if len(self._workers) >= MAX_PEERS:
                        raise BufferError("TCP worker limit")
                    worker = _Worker(event.peer)
                    worker.thread = threading.Thread(target=self._work, args=(worker,),
                                                     name="bh-room-tcp-peer", daemon=True)
                    self._workers[event.peer] = worker
                    worker.thread.start()
                worker.pending.put_nowait(event)
        except (ValueError, BufferError, queue.Full):
            self.peer_closed(event.peer)
            self.transport.ack_stream(event)

    def _work(self, worker):
        try:
            while not self._stop.is_set() and not worker.stop.is_set():
                try:
                    event = worker.pending.get(timeout=.1)
                except queue.Empty:
                    continue
                try:
                    if event.payload[:4] == _CLOSE_PREFIX[:4]:
                        if not event.payload.startswith(_CLOSE_PREFIX) or len(event.payload) != len(_CLOSE_PREFIX) + 32:
                            raise bridge.ProtocolError("Invalid terminal TCP frame")
                        with self._lock:
                            handle = self._handles.get(event.payload[len(_CLOSE_PREFIX):])
                            grant = handle._grants.get(_peer_number(event.peer)) if handle is not None else None
                            permitted = handle is not None and (handle._peer is event.peer or grant is not None and grant.peer is event.peer)
                        if permitted:
                            self._shutdown(handle, notify=False)
                        continue
                    _kind, nonce, _stream, _sequence, _payload = bridge.decode(event.payload)
                    with self._lock:
                        handle = self._handles.get(nonce)
                    if handle is not None and self._permission(handle, event.peer):
                        core = handle._bridge
                        if core is not None:
                            core.receive(_peer_number(event.peer), event.payload)
                except (OSError, ValueError, RuntimeError):
                    # Invalid bytes revoke TCP rights for this exact peer only.
                    # Existing file transfers and other players remain separate.
                    self.peer_closed(event.peer)
                finally:
                    self.transport.ack_stream(event)
        finally:
            while True:
                try:
                    self.transport.ack_stream(worker.pending.get_nowait())
                except queue.Empty:
                    break
            with self._lock:
                if self._workers.get(worker.peer) is worker:
                    del self._workers[worker.peer]

    def revoke_peer(self, handle, peer):
        try:
            number = _peer_number(peer)
        except ValueError:
            return False
        with self._lock:
            if not self._owned(handle) or handle.role != "host":
                return False
            grant = handle._grants.get(number)
            if grant is None or grant.peer is not peer or not grant.active:
                return False
            grant.active = False
            core = handle._bridge
        self._retire(handle)
        if core is not None:
            core.revoke_peer(number)
        return True

    def _notify_close(self, handle):
        # Closing grants no socket access and remains valid after permission
        # revocation. Exact peer generation plus this admission's nonce prevent
        # a delayed close from affecting a replacement room/tunnel.
        with self._lock:
            peers = ((handle._peer,) if handle.role == "guest" else
                     tuple(grant.peer for grant in handle._grants.values()))
        for peer in peers:
            if peer is not None and self.transport.is_current(peer):
                try:
                    self.transport.send_stream(peer, _CLOSE_PREFIX + handle.nonce)
                except (OSError, ValueError, RuntimeError, BufferError):
                    # The high-level admission heartbeat is also finite; never
                    # block cleanup on a congested or already vanished carrier.
                    pass

    def _retire(self, handle, reason="closed", *, notify=True):
        with self._lock:
            if not self._owned(handle):
                return False
            handle._closed, handle._reason = True, reason
            self._handles.pop(handle.nonce)
            for grant in handle._grants.values():
                grant.active = False
            self._retired.append(handle)
        if notify:
            self._notify_close(handle)
        return True

    def _shutdown(self, handle, *, notify=True):
        if not self._retire(handle, notify=notify):
            return False
        core = handle._bridge
        if core is not None:
            core.close()
        with self._lock:
            if handle in self._retired:
                self._retired.remove(handle)
        return True

    def unregister(self, handle):
        return self._shutdown(handle)

    def peer_closed(self, peer):
        """Revoke exact-epoch authority immediately, without joining workers."""
        with self._lock:
            worker = self._workers.get(peer)
            if worker is not None:
                worker.stop.set()
            handles = tuple(self._handles.values())
        for handle in handles:
            if handle.role == "guest":
                if handle._peer is peer:
                    self._retire(handle, "transport-closed")
            else:
                self.revoke_peer(handle, peer)

    def _watch(self):
        while not self._stop.wait(.1):
            with self._lock:
                handles = tuple(self._handles.values())
                workers = tuple(self._workers.values())
                retired, self._retired = self._retired, []
            for handle in retired:
                if handle._bridge is not None:
                    handle._bridge.close()
            for handle in handles:
                with self._lock:
                    core = handle._bridge
                    grants = tuple(handle._grants.values())
                if not self._room(handle) or core is not None and core.snapshot()["closed"]:
                    self.unregister(handle)
                    continue
                if handle.role == "guest":
                    if not self._permission(handle, handle._peer):
                        self.unregister(handle)
                else:
                    for grant in grants:
                        if grant.active and not self._permission(handle, grant.peer):
                            self.revoke_peer(handle, grant.peer)
            for worker in workers:
                if not self.transport.is_current(worker.peer):
                    self.peer_closed(worker.peer)

    def close(self):
        with self._lock:
            if self._stop.is_set():
                return
            self._stop.set()
            handles = tuple(self._handles.values()) + tuple(self._retired)
            self._retired.clear()
            self._handles.clear()
            for handle in handles:
                handle._closed, handle._reason = True, "closed"
                for grant in handle._grants.values():
                    grant.active = False
            workers = tuple(self._workers.values())
            for worker in workers:
                worker.stop.set()
        for handle in handles:
            self._notify_close(handle)
            if handle._bridge is not None:
                handle._bridge.close()
        deadline = time.monotonic() + 2
        for thread in (self._watcher, *(worker.thread for worker in workers)):
            if thread is not None and thread is not threading.current_thread():
                thread.join(max(0, deadline - time.monotonic()))
