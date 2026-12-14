"""Bounded M3 messages over an explicitly supplied authenticated provider.

The Development factory selects only its packaged native Steam carrier. It
does not discover executables or read an environment switch. Carriers establish
identity outside message bytes and bind callbacks to the exact connection
handle. Controlled providers are not evidence of live Steam acceptance.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import hashlib
import hmac
import re
import secrets
import threading
import time
from types import MappingProxyType
from typing import Protocol

from . import room_wire as wire


MAX_PEERS = 8
MAX_EVENTS = 64
MAX_MESSAGES = 64
MAX_PEER_MESSAGES = 8
MAX_ACTIVE_MESSAGES = 2
MAX_COUNTER = 2**64 - 1
MAX_BUFFERED_BYTES = 16 * 1024 * 1024
MAX_CONTROL_FRAMES = 64
MAX_SENDS_PER_POLL = 32
HANDSHAKE_SECONDS = 10
MESSAGE_SECONDS = 60
IDLE_SECONDS = 120
_PEER = re.compile(r"[A-Za-z0-9._:-]{1,128}\Z")
_EMPTY_HASH = hashlib.sha256(b"").hexdigest()
STEAM_PROVIDER = "steam-native-480"
STARTABLE_REASONS = frozenset({"not-started", "steam-client-not-running", "login-required",
                               "initialization-failed", "disconnected"})
STEAM_REASONS = STARTABLE_REASONS | {"helper-missing", "unsupported-platform", "integrity-error"}


class TransportError(ValueError):
    pass


class StalePeer(TransportError):
    pass


@dataclass(frozen=True, eq=False)
class PeerHandle:
    peer_id: str
    display_name: str
    epoch: str


@dataclass(frozen=True)
class TransportEvent:
    kind: str
    peer: PeerHandle
    header: MappingProxyType | None = None
    payload: bytes = b""
    reason: str | None = None


class Provider(Protocol):
    """Trusted adapter contract; callers cannot derive identity from wire JSON.

    ``start(receiver)`` registers an authenticated connection with
    ``receiver.authenticated(peer_id, display_name)`` and retains its returned
    handle. Every ``received``/``disconnected`` callback carries that *same*
    handle. A carrier may never relabel a queued old packet with a new handle.
    ``send`` is nonblocking, reliable and ordered for a connection: returning
    accepts the bytes, BufferError accepts nothing. It must reject stale
    handles. Callback provenance is a carrier responsibility, not a JSON flag.
    """

    def capability(self) -> dict: ...
    def start(self, receiver: "RoomTransport") -> None: ...
    def send(self, peer: PeerHandle, raw: bytes) -> None: ...
    def close_peer(self, peer: PeerHandle) -> None: ...
    def close(self) -> None: ...


def unavailable():
    return {"available": False, "provider": "unavailable",
            "reason": "standalone-steam-context-unconfirmed", "liveSteam": "NOT_RUN"}


class UnavailableProvider:
    def capability(self):
        return unavailable()

    def start(self, receiver):
        raise TransportError("No released standalone room provider")

    def send(self, peer, raw):
        raise StalePeer("No authenticated room connection")

    def close_peer(self, peer):
        pass

    def close(self):
        pass


def validate_capability(value):
    """Validate the finite public capability, without granting peer authority."""
    expected = {"available", "provider", "reason", "liveSteam"}
    if type(value) is not dict or set(value) != expected or type(value["available"]) is not bool:
        raise TransportError("Invalid provider capability")
    if value == unavailable():
        return dict(value)
    if value == {"available": True, "provider": "authenticated-fixture",
                 "reason": None, "liveSteam": "NOT_RUN"}:
        return dict(value)
    if (value["provider"] == STEAM_PROVIDER and value["liveSteam"] == "NOT_RUN"
            and ((value["available"] and value["reason"] is None)
                 or (not value["available"] and type(value["reason"]) is str
                     and value["reason"] in STEAM_REASONS))):
        return dict(value)
    raise TransportError("Unconfirmed room provider capability")


def startable(value):
    value = validate_capability(value)
    return value["available"] or value["provider"] == STEAM_PROVIDER and value["reason"] in STARTABLE_REASONS


def _capability(provider):
    return validate_capability(provider.capability())


@dataclass
class _Outgoing:
    header: dict
    payload: bytes
    created: float
    sequence: int = 0
    offset: int = 0
    pending: bytes | None = None
    end: int = 0
    sent: bool = False


@dataclass
class _Incoming:
    header: dict
    size: int
    digest: str
    created: float
    body: bytearray
    hasher: object = field(default_factory=hashlib.sha256)
    sequence: int = 1
    offset: int = 0


@dataclass
class _Connection:
    handle: PeerHandle
    created: float
    activity: float
    peer_epoch: str | None = None
    announced: bool = False
    control: deque = field(default_factory=deque)
    outgoing: dict = field(default_factory=dict)
    incoming: dict = field(default_factory=dict)
    outgoing_counter: int = 0
    incoming_counter: int = 0


class RoomTransport:
    """Nonblocking message coordinator; construction and cached reads do no IO.

    ``start`` is explicit. ``poll`` performs bounded sends and returns immutable
    events. Backends must check ``is_current(event.peer)`` again at authority or
    durable-commit boundaries; a disconnect revokes a handle immediately even
    if a previously polled event is still being processed.
    """

    def __init__(self, provider: Provider, *, clock=time.monotonic):
        self._provider = provider
        self._capability = _capability(provider)
        self._clock = clock
        self._lock = threading.RLock()
        self._start_lock = threading.Lock()
        self._flush_lock = threading.Lock()
        self._connections = {}
        self._events = deque()
        self._event_bytes = 0
        self._closing = deque()
        self._started = False
        self._starting = False
        self._closed = False
        self._cursor = 0
        self._epoch_seed = secrets.token_bytes(32)
        self._connection_counter = 0

    def capability(self):
        # Provider capability is an already captured state: no subprocess,
        # filesystem scan, Steam callback pump or network call is permitted.
        value = _capability(self._provider)
        with self._lock:
            self._capability = value
            if not value["available"]:
                for state in tuple(self._connections.values()):
                    self._discard(state, "unavailable", close_provider=False)
                self._closing.clear()
                if not self._starting:
                    self._started = False
            return dict(value)

    def local_identity(self):
        """Return only a current provider-attested Steam desktop identity."""
        if not self.capability()["available"]:
            return None
        accessor = getattr(self._provider, "local_identity", None)
        value = accessor() if callable(accessor) else None
        if type(value) is not str or not value.isascii() or not value.isdecimal() or len(value) != 17:
            return None
        identity = int(value)
        if (identity >> 56 != 1 or (identity >> 52) & 15 != 1
                or (identity >> 32) & 0xfffff != 1 or not identity & 0xffffffff):
            return None
        return value

    def start(self):
        # Only explicit caller actions take this bounded startup lock. A failed
        # native initialization does not destroy the exchange's durable READY
        # recipes, and a later explicit refresh can retry the same service.
        with self._start_lock:
            value = self.capability()
            with self._lock:
                if self._closed:
                    raise TransportError("Room transport is closed")
                if not startable(value):
                    return False
                if self._started:
                    return value["available"]
                self._started = self._starting = True
            try:
                self._provider.start(self)
            except Exception:
                with self._lock:
                    self._started = False
                    for state in tuple(self._connections.values()):
                        self._discard(state, "unavailable")
                raise
            finally:
                with self._lock:
                    self._starting = False
            value = self.capability()
            return value["available"]

    def refresh(self):
        """Explicit start/retry and bounded discovery; never called by state."""
        if not self.start():
            return False
        refresh = getattr(self._provider, "refresh", None)
        if refresh is not None:
            refresh()
        return self.capability()["available"]

    def _owned(self, peer):
        if type(peer) is not PeerHandle:
            return None
        state = self._connections.get(peer.peer_id)
        return state if state is not None and state.handle is peer else None

    def is_current(self, peer):
        with self._lock:
            state = self._owned(peer)
            return bool(not self._closed and state is not None and state.announced)

    def peers(self):
        with self._lock:
            return tuple(state.handle for state in self._connections.values() if state.announced)

    def _memory(self):
        return self._event_bytes + sum(
            sum(len(item.payload) for item in state.outgoing.values())
            + sum(item.size for item in state.incoming.values())
            for state in self._connections.values())

    def _control(self, state, header):
        if len(state.control) >= MAX_CONTROL_FRAMES:
            raise wire.WireError("Room control queue limit")
        state.control.append(wire.encode(header))

    def _session_header(self, state, kind, **fields):
        return {"type": kind, "epoch": state.handle.epoch,
                "peerEpoch": state.peer_epoch, **fields}

    def _event(self, state, header, payload):
        # Keep one disconnect slot for every live connection; do not silently
        # drop a body or turn queue pressure into a successful delivery.
        if len(self._events) >= MAX_EVENTS - len(self._connections):
            raise wire.WireError("Room delivery queue limit")
        self._events.append(TransportEvent("frame", state.handle,
                                           MappingProxyType(dict(header)), payload))
        self._event_bytes += len(payload)

    def _discard(self, state, reason, *, close_provider=True):
        if self._owned(state.handle) is not state:
            return
        del self._connections[state.handle.peer_id]
        kept = deque()
        for event in self._events:
            if event.peer is state.handle:
                self._event_bytes -= len(event.payload)
            else:
                kept.append(event)
        self._events = kept
        state.control.clear()
        state.outgoing.clear()
        state.incoming.clear()
        if state.announced:
            self._events.append(TransportEvent("disconnected", state.handle, reason=reason))
        if close_provider:
            self._closing.append(state.handle)

    def authenticated(self, peer_id, display_name):
        """Provider-only callback after its own actual identity authentication."""
        self.capability()
        if (type(peer_id) is not str or _PEER.fullmatch(peer_id) is None
                or type(display_name) is not str or not 1 <= len(display_name) <= 128
                or any(ord(char) < 32 or ord(char) == 127 for char in display_name)):
            raise TransportError("Invalid authenticated peer metadata")
        try:
            if len(display_name.encode("utf-8")) > 512:
                raise TransportError("Peer display name exceeds its bound")
        except UnicodeError as error:
            raise TransportError("Invalid peer display name") from error
        with self._lock:
            if self._closed or not self._started or not self._capability["available"]:
                raise TransportError("Room provider is not started")
            if len(self._closing) >= MAX_EVENTS or self._connection_counter >= MAX_COUNTER:
                raise TransportError("Room connection lifetime limit")
            previous = self._connections.get(peer_id)
            if previous is not None:
                self._discard(previous, "changed")
            if len(self._connections) >= MAX_PEERS or len(self._events) >= MAX_EVENTS - MAX_PEERS - 1:
                raise TransportError("Authenticated peer limit")
            now = self._clock()
            self._connection_counter += 1
            epoch = hmac.new(self._epoch_seed, self._connection_counter.to_bytes(8, "big"),
                             hashlib.sha256).hexdigest()[:32]
            handle = PeerHandle(peer_id, display_name, epoch)
            state = _Connection(handle, now, now)
            self._connections[peer_id] = state
            self._control(state, {"type": "hello", "epoch": handle.epoch})
            return handle

    def disconnected(self, peer, reason="unavailable"):
        if type(reason) is not str or reason not in wire.REASONS:
            reason = "unavailable"
        with self._lock:
            state = self._owned(peer)
            if state is not None:
                self._discard(state, reason, close_provider=False)

    def send(self, peer, header, payload=b""):
        header = wire.message(header, payload)
        with self._lock:
            state = self._owned(peer)
            if self._closed or state is None or not state.announced:
                raise StalePeer("Room peer epoch is no longer current")
            if (len(state.outgoing) >= MAX_PEER_MESSAGES
                    or sum(len(s.outgoing) for s in self._connections.values()) >= MAX_MESSAGES
                    or self._memory() + len(payload) > MAX_BUFFERED_BYTES):
                raise BufferError("Room message queue limit")
            if state.outgoing_counter >= MAX_COUNTER:
                self._discard(state, "unavailable")
                raise StalePeer("Room message epoch limit")
            state.outgoing_counter += 1
            identity = state.handle.epoch[:16] + format(state.outgoing_counter, "016x")
            state.outgoing[identity] = _Outgoing(header, payload, self._clock())
            return identity

    def cancel(self, peer, message_id, reason="revoked"):
        if type(reason) is not str or reason not in wire.REASONS:
            raise TransportError("Unknown room cancellation reason")
        with self._lock:
            state = self._owned(peer)
            if state is None or not state.announced or message_id not in state.outgoing:
                return False
            item = state.outgoing.pop(message_id)
            # A queued message never put on the carrier needs no remote cancel.
            if item.sequence > 0 or item.sent:
                try:
                    self._control(state, self._session_header(state, "cancel",
                                  messageId=message_id, reason=reason))
                except wire.WireError:
                    self._discard(state, "invalid")
            return True

    def _acknowledge(self, state, header, raw, sequence, offset):
        self._control(state, self._session_header(state, "ack", messageId=header["messageId"],
                      sequence=sequence, offset=offset, frameSha256=hashlib.sha256(raw).hexdigest()))

    @staticmethod
    def _message_counter(state, identity, *, outgoing=False):
        epoch = state.handle.epoch if outgoing else state.peer_epoch
        if (type(identity) is not str or len(identity) != 32 or epoch is None
                or identity[:16] != epoch[:16]):
            raise wire.WireError("Room message direction does not match its epoch")
        try:
            counter = int(identity[16:], 16)
        except ValueError as error:
            raise wire.WireError("Invalid room message counter") from error
        if not 1 <= counter <= MAX_COUNTER or identity[16:] != format(counter, "016x"):
            raise wire.WireError("Invalid room message counter")
        return counter

    def _begin(self, state, header, raw):
        identity = header["messageId"]
        counter = self._message_counter(state, identity)
        if counter <= state.incoming_counter:
            raise wire.WireError("Replayed room message identity")
        if (len(state.incoming) >= MAX_ACTIVE_MESSAGES
                or self._memory() + header["size"] > MAX_BUFFERED_BYTES):
            raise wire.WireError("Room receive budget exceeded")
        # The provider is ordered within this exact epoch. Gaps are allowed
        # for messages cancelled before send; an old begin never becomes valid
        # again. No lifetime-sized replay set is retained.
        state.incoming_counter = counter
        item = _Incoming(dict(header["header"]), header["size"], header["sha256"],
                         self._clock(), bytearray(header["size"]))
        if item.size == 0:
            if not hmac.compare_digest(item.digest, _EMPTY_HASH):
                raise wire.WireError("Empty room message digest mismatch")
            self._event(state, item.header, b"")
        else:
            state.incoming[identity] = item
        self._acknowledge(state, header, raw, 0, 0)

    def _chunk(self, state, header, payload, raw):
        identity = header["messageId"]
        self._message_counter(state, identity)
        item = state.incoming.get(identity)
        if (item is None or header["sequence"] != item.sequence or header["offset"] != item.offset
                or len(payload) != min(wire.MAX_CHUNK, item.size - item.offset)):
            raise wire.WireError("Room chunk order or range mismatch")
        end = item.offset + len(payload)
        item.body[item.offset:end] = payload
        item.hasher.update(payload)
        item.offset = end
        item.sequence += 1
        if end == item.size:
            if not hmac.compare_digest(item.hasher.hexdigest(), item.digest):
                raise wire.WireError("Room message body digest mismatch")
            body = bytes(item.body)
            wire.message(item.header, body)
            del state.incoming[identity]
            self._event(state, item.header, body)
        self._acknowledge(state, header, raw, header["sequence"], end)

    def _ack(self, state, header):
        identity = header["messageId"]
        counter = self._message_counter(state, identity, outgoing=True)
        if counter > state.outgoing_counter:
            raise wire.WireError("Unknown room acknowledgement")
        item = state.outgoing.get(identity)
        if item is None:
            return  # A completed/cancelled message never credits another.
        if (item.pending is None or not item.sent or header["sequence"] != item.sequence
                or header["offset"] != item.end
                or not hmac.compare_digest(header["frameSha256"], hashlib.sha256(item.pending).hexdigest())):
            raise wire.WireError("Room acknowledgement does not match the exact frame")
        item.offset = item.end
        if item.offset == len(item.payload):
            del state.outgoing[identity]
        else:
            item.sequence += 1
            item.pending = None
            item.sent = False

    def received(self, peer, raw):
        """Provider-only callback; stale callbacks cannot affect a new epoch."""
        with self._lock:
            state = self._owned(peer)
            if self._closed or state is None:
                return
            try:
                frame = wire.decode(raw)
                header, payload = frame.header, frame.payload
                kind = header["type"]
                if kind == "hello":
                    if state.peer_epoch is not None:
                        raise wire.WireError("Repeated room transport hello")
                    state.peer_epoch = header["epoch"]
                    self._control(state, self._session_header(state, "ready"))
                else:
                    if (state.peer_epoch is None or header["epoch"] != state.peer_epoch
                            or header["peerEpoch"] != state.handle.epoch):
                        raise wire.WireError("Room transport epoch mismatch")
                    if kind == "ready":
                        if state.announced or len(self._events) >= MAX_EVENTS - len(self._connections):
                            raise wire.WireError("Unexpected room readiness")
                        state.announced = True
                        self._events.append(TransportEvent("connected", state.handle))
                    elif not state.announced:
                        raise wire.WireError("Room message before epoch handshake")
                    elif kind == "begin":
                        self._begin(state, header, raw)
                    elif kind == "chunk":
                        self._chunk(state, header, payload, raw)
                    elif kind == "ack":
                        self._ack(state, header)
                    elif kind == "cancel":
                        identity = header["messageId"]
                        if self._message_counter(state, identity) > state.incoming_counter:
                            raise wire.WireError("Unknown room cancellation")
                        # Cancellation belongs to the sender's message
                        # direction. It can never remove our outgoing item,
                        # even if the two peers deliberately choose equal IDs.
                        state.incoming.pop(identity, None)
                state.activity = self._clock()
            except wire.WireError:
                self._discard(state, "invalid")

    def _packet(self, state):
        if state.control:
            return state.control[0], None
        if not state.announced:
            return None
        for identity, item in list(state.outgoing.items())[:MAX_ACTIVE_MESSAGES]:
            if item.sent:
                continue
            if item.pending is None:
                if item.sequence == 0:
                    header = self._session_header(state, "begin", messageId=identity,
                                                  size=len(item.payload), sha256=hashlib.sha256(item.payload).hexdigest(),
                                                  header=item.header)
                    item.pending = wire.encode(header)
                    item.end = 0
                else:
                    body = item.payload[item.offset:item.offset + wire.MAX_CHUNK]
                    header = self._session_header(state, "chunk", messageId=identity,
                                                  sequence=item.sequence, offset=item.offset)
                    item.pending = wire.encode(header, body)
                    item.end = item.offset + len(body)
            return item.pending, identity
        return None

    def _flush(self):
        if not self._flush_lock.acquire(blocking=False):
            return
        try:
            self._flush_once()
        finally:
            self._flush_lock.release()

    def _flush_once(self):
        # Provider calls are outside the coordinator lock. A synchronous
        # callback can only address the exact handle selected below.
        for _ in range(MAX_SENDS_PER_POLL):
            with self._lock:
                if self._closed:
                    break
                states = list(self._connections.values())
                selected = None
                for step in range(len(states)):
                    index = (self._cursor + step) % len(states)
                    state = states[index]
                    packet = self._packet(state)
                    if packet is not None:
                        selected = state, packet[0], packet[1]
                        self._cursor = index + 1
                        break
                if selected is None:
                    break
                state, raw, identity = selected
                item = state.outgoing.get(identity) if identity is not None else None
                if item is not None:
                    item.sent = True
            try:
                self._provider.send(state.handle, raw)
            except BufferError:
                with self._lock:
                    if self._owned(state.handle) is state and item is not None and state.outgoing.get(identity) is item:
                        item.sent = False
                break  # Retry no earlier than the next explicit poll.
            except Exception:
                with self._lock:
                    self._discard(state, "unavailable")
            else:
                with self._lock:
                    if self._owned(state.handle) is state:
                        if identity is None and state.control and state.control[0] is raw:
                            state.control.popleft()
                        state.activity = self._clock()
        with self._lock:
            closing = tuple(self._closing)
            self._closing.clear()
        for handle in closing:
            try:
                self._provider.close_peer(handle)
            except Exception:
                # Authority was already revoked; carrier cleanup cannot undo it.
                pass

    def poll(self, max_events=32):
        if type(max_events) is not int or not 1 <= max_events <= MAX_EVENTS:
            raise TransportError("Invalid room event poll bound")
        self.capability()
        with self._lock:
            now = self._clock()
            for state in tuple(self._connections.values()):
                expired = (not state.announced and now - state.created >= HANDSHAKE_SECONDS)
                expired |= now - state.activity >= IDLE_SECONDS
                expired |= any(now - item.created >= MESSAGE_SECONDS for item in state.outgoing.values())
                expired |= any(now - item.created >= MESSAGE_SECONDS for item in state.incoming.values())
                if expired:
                    self._discard(state, "unavailable")
        self._flush()
        with self._lock:
            events = []
            while self._events and len(events) < max_events:
                event = self._events.popleft()
                self._event_bytes -= len(event.payload)
                if event.kind == "disconnected" or self.is_current(event.peer):
                    events.append(event)
            return tuple(events)

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            for state in tuple(self._connections.values()):
                self._discard(state, "closed", close_provider=False)
            self._closing.clear()
        self._provider.close()


def create_transport():
    """Select only the fixed packaged Development carrier; stable stays closed."""
    from . import product
    if not product.profile().development:
        return RoomTransport(UnavailableProvider())
    from .steam_room_provider import SteamRoomProvider
    return RoomTransport(SteamRoomProvider())
