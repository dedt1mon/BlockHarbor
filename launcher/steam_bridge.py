"""Bounded TCP bridge for an explicitly enabled Steamworks development session.

The transport must supply the peer identity authenticated by Steam, separately
from the message bytes. No frame can select a local host, port, file or command.
This module does not download an SDK, select an App ID or enable a release gate.
"""

from __future__ import annotations

import hmac
import secrets
import socket
import struct
import threading
import time
from collections import deque
from dataclasses import dataclass, field


PROTOCOL = 1
MAX_DATA = 16 * 1024
MAX_PEERS = 8
MAX_STREAMS = 32
MAX_PEER_STREAMS = 4
MAX_OPENS_PER_MINUTE = 16
MAX_SEEN_STREAMS = 4096
OPEN, READY, DATA, EOF, CLOSE = range(1, 6)
HEADER = struct.Struct("!4sBB32sIIH")
MAX_FRAME = HEADER.size + MAX_DATA


class ProtocolError(ValueError):
    """Untrusted peer traffic failed the closed protocol contract."""


def steam_id(value):
    if type(value) is not int or not 0 < value < 2**64:
        raise ValueError("A Steam peer must be a nonzero unsigned 64-bit identity")
    return value


def encode(kind, nonce, stream, sequence, payload=b""):
    if type(kind) is not int or kind not in (OPEN, READY, DATA, EOF, CLOSE):
        raise ProtocolError("Unknown message kind")
    if type(nonce) is not bytes or len(nonce) != 32:
        raise ProtocolError("Invalid room nonce")
    if type(stream) is not int or not 0 < stream < 2**32:
        raise ProtocolError("Invalid stream identity")
    if type(sequence) is not int or not 0 <= sequence < 2**32:
        raise ProtocolError("Invalid sequence")
    if type(payload) is not bytes or len(payload) > MAX_DATA:
        raise ProtocolError("Message exceeds the payload limit")
    if (kind == DATA and not payload) or (kind != DATA and payload):
        raise ProtocolError("Payload is not valid for this message kind")
    return HEADER.pack(b"BHSM", PROTOCOL, kind, nonce, stream, sequence, len(payload)) + payload


def decode(raw):
    if type(raw) is not bytes or not HEADER.size <= len(raw) <= MAX_FRAME:
        raise ProtocolError("Invalid message size")
    magic, version, kind, nonce, stream, sequence, length = HEADER.unpack_from(raw)
    if magic != b"BHSM" or version != PROTOCOL or len(raw) != HEADER.size + length:
        raise ProtocolError("Invalid protocol header")
    # Keep one validation contract for outgoing and incoming frames.
    encode(kind, nonce, stream, sequence, raw[HEADER.size:])
    return kind, nonce, stream, sequence, raw[HEADER.size:]


@dataclass
class _Stream:
    peer: int
    number: int
    sock: socket.socket | None = None
    incoming: int = 0
    outgoing: int = 0
    local_eof: bool = False
    remote_eof: bool = False
    ready: threading.Event = field(default_factory=threading.Event)
    send_lock: threading.Lock = field(default_factory=threading.Lock)
    activity: float = field(default_factory=time.monotonic)
    pending: bool = False


class _Bridge:
    def __init__(self, nonce, send, *, idle_seconds=120, clock=time.monotonic):
        if type(nonce) is not bytes or len(nonce) != 32 or not callable(send):
            raise ValueError("A room nonce and reliable transport are required")
        if not 1 <= idle_seconds <= 3600:
            raise ValueError("Idle timeout is outside the supported range")
        self.nonce, self._send, self._clock = nonce, send, clock
        self._idle = idle_seconds
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._streams = {}
        self._seen = set()
        self._threads = set()
        self._reason = ""
        self._thread(self._watch_idle)

    def _watch_idle(self):
        # A half-closed TCP stream has no reader left to enforce its timeout.
        while not self._stop.wait(0.5):
            with self._lock:
                expired = [s for s in self._streams.values() if self._clock() - s.activity > self._idle]
            for stream in expired:
                if not stream.pending:
                    self._out(stream, CLOSE)
                self._drop(stream)

    def _thread(self, target, *args):
        def run():
            try:
                target(*args)
            finally:
                with self._lock:
                    self._threads.discard(threading.current_thread())
        thread = threading.Thread(target=run, name="steam-bridge-tcp", daemon=True)
        with self._lock:
            if self._stop.is_set():
                return
            self._threads.add(thread)
        thread.start()

    def _reserve(self, peer, number, sock=None, *, pending=False):
        with self._lock:
            key = (peer, number)
            if self._stop.is_set() or key in self._seen:
                raise ProtocolError("Closed room or reused stream")
            if len(self._seen) >= MAX_SEEN_STREAMS or len(self._streams) >= MAX_STREAMS:
                raise ProtocolError("Room stream limit reached")
            if sum(s.peer == peer for s in self._streams.values()) >= MAX_PEER_STREAMS:
                raise ProtocolError("Peer stream limit reached")
            stream = _Stream(peer, number, sock, activity=self._clock(), pending=pending)
            self._seen.add(key)
            self._streams[key] = stream
            return stream

    def _out(self, stream, kind, payload=b""):
        # The transport enqueues without synchronously calling receive(). A
        # per-stream lock preserves sequence order across TCP, cancel and EOF
        # threads; the session lock is never held during backpressure waits.
        with stream.send_lock:
            with self._lock:
                if self._stop.is_set() or self._streams.get((stream.peer, stream.number)) is not stream:
                    return False
                raw = encode(kind, self.nonce, stream.number, stream.outgoing, payload)
                stream.outgoing += 1
                stream.activity = self._clock()
            try:
                self._send(stream.peer, raw)
                return True
            except (OSError, ValueError, RuntimeError, BufferError):
                self._drop(stream)
                return False

    def _drop(self, stream):
        with self._lock:
            self._streams.pop((stream.peer, stream.number), None)
            stream.ready.set()
            sock, stream.sock = stream.sock, None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            sock.close()

    def _read(self, stream):
        if not stream.ready.wait(10):
            self._out(stream, CLOSE)
            self._drop(stream)
            return
        try:
            while not self._stop.is_set():
                with self._lock:
                    sock = stream.sock
                    expired = self._clock() - stream.activity > self._idle
                if sock is None:
                    return
                if expired:
                    raise TimeoutError("Idle bridge stream")
                try:
                    payload = sock.recv(MAX_DATA)
                except socket.timeout:
                    continue
                if not payload:
                    with self._lock:
                        stream.local_eof = True
                    self._out(stream, EOF)
                    with self._lock:
                        finished = stream.remote_eof
                    if finished:
                        self._drop(stream)
                    return
                if not self._out(stream, DATA, payload):
                    return
        except OSError:
            self._out(stream, CLOSE)
            self._drop(stream)

    def _deliver(self, peer, raw):
        steam_id(peer)
        kind, nonce, number, sequence, payload = decode(raw)
        if not hmac.compare_digest(nonce, self.nonce):
            raise ProtocolError("Message belongs to another room")
        if kind == OPEN:
            return self._open(peer, number, sequence)
        with self._lock:
            stream = self._streams.get((peer, number))
            if stream is None:
                # A final frame can cross a local cancellation. It cannot reopen a stream.
                if (peer, number) in self._seen and kind in (EOF, CLOSE):
                    return
                raise ProtocolError("Message has no authorized stream")
            if stream.pending:
                raise ProtocolError("No stream has been opened for this connection")
            if sequence != stream.incoming:
                raise ProtocolError("Out-of-order or replayed message")
            stream.incoming += 1
            stream.activity = self._clock()
            if kind == READY:
                if stream.ready.is_set() or sequence != 0:
                    raise ProtocolError("Unexpected stream acknowledgement")
                stream.ready.set()
                return
            if kind != CLOSE and not stream.ready.is_set():
                raise ProtocolError("Data arrived before stream acknowledgement")
            if kind == DATA and stream.remote_eof:
                raise ProtocolError("Data arrived after EOF")
            if kind == EOF:
                if stream.remote_eof:
                    raise ProtocolError("Duplicate EOF")
                stream.remote_eof = True
            sock = stream.sock
        if kind == CLOSE:
            self._drop(stream)
            return
        if sock is None:
            raise ProtocolError("Closed local socket")
        try:
            if kind == DATA:
                sock.sendall(payload)
            elif kind == EOF:
                sock.shutdown(socket.SHUT_WR)
                if stream.local_eof:
                    self._drop(stream)
        except OSError:
            self._out(stream, CLOSE)
            self._drop(stream)

    def receive(self, peer, raw):
        if self._stop.is_set():
            raise ProtocolError("Room is closed")
        try:
            self._deliver(peer, raw)
        except (ProtocolError, ValueError):
            self.revoke_peer(peer)
            raise

    def revoke_peer(self, peer):
        with self._lock:
            streams = [s for s in self._streams.values() if s.peer == peer]
        for stream in streams:
            self._drop(stream)

    def snapshot(self):
        with self._lock:
            return {"closed": self._stop.is_set(), "streams": len(self._streams),
                    "peers": len({s.peer for s in self._streams.values()}), "reason": self._reason}

    def has_stream(self, peer, number):
        with self._lock:
            return not self._stop.is_set() and (peer, number) in self._streams

    def close(self, reason="closed"):
        with self._lock:
            if self._stop.is_set():
                return
            self._reason = reason if reason in ("closed", "endpoint-closed", "transport-closed") else "closed"
            self._stop.set()
            streams = list(self._streams.values())
        # The coordinator closes the native room as one control operation.
        # Never wait for one congested transport enqueue per TCP stream here.
        for stream in streams:
            self._drop(stream)
        with self._lock:
            threads = list(self._threads)
        deadline = time.monotonic() + 2
        for thread in threads:
            if thread is not threading.current_thread() and thread.ident is not None:
                thread.join(max(0, deadline - time.monotonic()))


class HostBridge(_Bridge):
    """Only a trusted caller can choose/verify the selected Minecraft endpoint."""
    def __init__(self, port, endpoint_valid, send, *, nonce=None, **kwargs):
        if type(port) is not int or not 1 <= port <= 65535 or not callable(endpoint_valid):
            raise ValueError("A verified local Minecraft endpoint is required")
        if endpoint_valid() is not True:
            raise ValueError("The selected game no longer owns the local endpoint")
        super().__init__(nonce or secrets.token_bytes(32), send, **kwargs)
        self._port, self._endpoint_valid = port, endpoint_valid
        self._grants, self._active_peers, self._open_times = {}, set(), {}
        try:
            self._thread(self._watch_endpoint)
        except BaseException:
            # The idle watcher already exists even when this constructor has
            # not returned an object to its owning coordinator yet.
            self.close()
            raise

    def _valid_endpoint(self):
        try:
            return self._endpoint_valid() is True
        except (OSError, ValueError, RuntimeError):
            return False

    def _watch_endpoint(self):
        while not self._stop.wait(0.5):
            if not self._valid_endpoint():
                self.close("endpoint-closed")
                return

    def allow_peer(self, peer, *, expires_in=600):
        steam_id(peer)
        if type(expires_in) not in (int, float) or not 1 <= expires_in <= 3600:
            raise ValueError("Invitation expiry is outside the supported range")
        with self._lock:
            if self._stop.is_set():
                raise ValueError("Room is closed")
            if peer not in self._grants and len(self._grants) >= MAX_PEERS:
                raise ValueError("Room participant limit reached")
            self._grants[peer] = self._clock() + expires_in

    def revoke_peer(self, peer):
        with self._lock:
            self._grants.pop(peer, None)
            self._active_peers.discard(peer)
            self._open_times.pop(peer, None)
        super().revoke_peer(peer)

    def _open(self, peer, number, sequence):
        with self._lock:
            now = self._clock()
            if sequence != 0 or (peer not in self._active_peers and self._grants.get(peer, 0) <= now):
                raise ProtocolError("No current invitation for this Steam identity")
            history = self._open_times.setdefault(peer, deque())
            while history and history[0] <= now - 60:
                history.popleft()
            if len(history) >= MAX_OPENS_PER_MINUTE:
                raise ProtocolError("Too many connection attempts")
            history.append(now)
            stream = self._reserve(peer, number)
            stream.incoming = 1
            self._active_peers.add(peer)
        self._thread(self._connect, stream)

    def _connect(self, stream):
        sock = None
        try:
            if not self._valid_endpoint():
                raise OSError("Game endpoint is no longer owned")
            sock = socket.create_connection(("127.0.0.1", self._port), timeout=3)
            sock.settimeout(0.5)
            with self._lock:
                valid = (not self._stop.is_set() and stream.peer in self._active_peers
                         and self._streams.get((stream.peer, stream.number)) is stream)
            if not valid or not self._valid_endpoint():
                raise OSError("Game endpoint changed while connecting")
            with self._lock:
                if (self._stop.is_set() or stream.peer not in self._active_peers
                        or self._streams.get((stream.peer, stream.number)) is not stream):
                    raise OSError("Room closed while connecting")
                stream.sock = sock
                stream.ready.set()
            sock = None
            if self._out(stream, READY):
                self._read(stream)
        except OSError:
            self._out(stream, CLOSE)
            self._drop(stream)
        finally:
            if sock is not None:
                sock.close()


class GuestBridge(_Bridge):
    def __init__(self, host, nonce, send, *, login_gate=None, **kwargs):
        self.host = steam_id(host)
        self._login_gate = login_gate
        self._listener = None
        super().__init__(nonce, send, **kwargs)
        self._next_stream = 1
        try:
            self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self._listener.bind(("127.0.0.1", 0))
            self._listener.listen(MAX_PEER_STREAMS)
            self._listener.settimeout(0.2)
            self.address = self._listener.getsockname()
            self._thread(self._accept)
        except BaseException:
            self.close()
            raise

    def _open(self, peer, number, sequence):
        raise ProtocolError("A guest cannot expose a listening game endpoint")

    def receive(self, peer, raw):
        if peer != self.host:
            raise ProtocolError("Message is not from the selected host")
        super().receive(peer, raw)

    def _accept(self):
        while not self._stop.is_set():
            try:
                sock, address = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            try:
                if address[0] != "127.0.0.1":
                    raise ProtocolError("Only loopback clients can join")
                sock.settimeout(0.5)
                with self._lock:
                    number = self._next_stream
                    self._next_stream += 1
                stream = self._reserve(self.host, number, sock, pending=self._login_gate is not None)
                if stream.pending:
                    self._thread(self._guarded_open, stream, sock)
                elif self._out(stream, OPEN):
                    self._thread(self._read, stream)
            except (ProtocolError, OSError):
                sock.close()

    def _guarded_open(self, stream, sock):
        # Reserve against the usual connection limit, but keep the host
        # unaware of pending local logins. Other streams can still be accepted.
        try:
            if self._login_gate(sock) is not True:
                self._drop(stream)
                return
        except (OSError, ValueError, RuntimeError):
            self._drop(stream)
            return
        with self._lock:
            if self._stop.is_set() or stream.sock is not sock:
                return
            stream.pending = False
        if self._out(stream, OPEN):
            self._read(stream)

    def close(self, reason="closed"):
        # Closing a descriptor from another thread can leave its blocked
        # accept() holding the listening socket until the timeout on POSIX.
        # Shutdown wakes that waiter before releasing the descriptor.
        if self._listener is not None:
            try:
                self._listener.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self._listener.close()
        super().close(reason)
