"""Controlled two-owned-process carrier. Never used by a production factory.

The parent creates the pipe and prebinds the remote fixture identity. No wire
field, Steam process, filename or environment value supplies that identity.
This verifies launcher protocol behavior, not Steam authentication/P2P/relay.
"""

from __future__ import annotations

import queue
import threading

from launcher.room_transport import StalePeer
from launcher.room_wire import MAX_FRAME


class PipeProvider:
    def __init__(self, connection, *, peer_id, display_name):
        self._connection = connection
        self._peer_id = peer_id
        self._display_name = display_name
        self._receiver = None
        self._handle = None
        self._stop = threading.Event()
        self._outgoing = queue.Queue(maxsize=16)
        self._lock = threading.RLock()
        self._threads = []
        self._started = False
        self._closed = False
        self._sent = 0
        self._received = 0
        self._sent_bytes = 0
        self._received_bytes = 0
        self._maximum = 0
        self._failed = False

    def capability(self):
        return {"available": True, "provider": "authenticated-fixture",
                "reason": None, "liveSteam": "NOT_RUN"}

    def start(self, receiver):
        with self._lock:
            if self._closed or self._started:
                raise ValueError("Controlled pipe provider already started or closed")
            self._started = True
            self._receiver = receiver
            self._handle = receiver.authenticated(self._peer_id, self._display_name)
            self._threads = [
                threading.Thread(target=self._read, name="room-fixture-pipe-read", daemon=True),
                threading.Thread(target=self._write, name="room-fixture-pipe-write", daemon=True),
            ]
            for thread in self._threads:
                thread.start()

    def send(self, peer, raw):
        if type(raw) is not bytes or not 0 < len(raw) <= MAX_FRAME:
            raise ValueError("Controlled pipe frame exceeds its bound")
        with self._lock:
            if self._closed or peer is not self._handle:
                raise StalePeer("Controlled pipe handle is stale")
            try:
                self._outgoing.put_nowait(raw)
            except queue.Full as error:
                raise BufferError("Controlled pipe queue is full") from error

    def _failure(self):
        with self._lock:
            if self._stop.is_set():
                return
            self._failed = True
            receiver, handle = self._receiver, self._handle
        if receiver is not None:
            receiver.disconnected(handle, "unavailable")
        try:
            self.close()
        except RuntimeError:
            # The owning verifier must still enforce its process deadline and
            # inspect threadsStopped; a failed teardown is never a live PASS.
            pass

    def _read(self):
        try:
            while not self._stop.is_set():
                if not self._connection.poll(0.05):
                    continue
                raw = self._connection.recv_bytes(MAX_FRAME)
                if not raw:
                    raise ValueError("Empty controlled pipe packet")
                with self._lock:
                    self._received += 1
                    self._received_bytes += len(raw)
                    self._maximum = max(self._maximum, len(raw))
                self._receiver.received(self._handle, raw)
        except (EOFError, OSError, ValueError, TypeError):
            self._failure()

    def _write(self):
        try:
            while not self._stop.is_set():
                try:
                    raw = self._outgoing.get(timeout=0.05)
                except queue.Empty:
                    continue
                if self._stop.is_set():
                    return
                self._connection.send_bytes(raw)
                with self._lock:
                    self._sent += 1
                    self._sent_bytes += len(raw)
                    self._maximum = max(self._maximum, len(raw))
        except (EOFError, OSError, ValueError, TypeError):
            self._failure()

    def close_peer(self, peer):
        if peer is self._handle:
            self.close()

    def close(self):
        with self._lock:
            first = not self._closed
            self._closed = True
            self._stop.set()
            threads = tuple(self._threads)
        if first:
            self._connection.close()
        current = threading.current_thread()
        for thread in threads:
            if thread is not current:
                thread.join(0.6)
        if any(thread is not current and thread.is_alive() for thread in threads):
            raise RuntimeError("Controlled pipe workers did not stop within their bound")

    def evidence(self):
        with self._lock:
            return {"scope": "two-owned-process-pipe", "liveSteam": "NOT_RUN",
                    "identitySource": "trusted-parent-fixture", "identityFromFrame": False,
                    "steamClientUsed": False, "networkSocketsCreated": False,
                    "framesSent": self._sent, "framesReceived": self._received,
                    "bytesSent": self._sent_bytes, "bytesReceived": self._received_bytes,
                    "maximumFrameBytes": self._maximum, "transportFailed": self._failed,
                    "threadsStopped": self._stop.is_set() and all(not t.is_alive() for t in self._threads)}
