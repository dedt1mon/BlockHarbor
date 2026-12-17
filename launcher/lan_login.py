"""Hold a local Minecraft Login until its Steam admission has been prepared.

The game browser makes TCP connections of its own. Only the running guest
JVM's Login handshake can request preflight. Pings never start an install.
No Minecraft data is consumed, stored in the queue or sent to the launcher UI.
"""
from __future__ import annotations

import queue
import socket
import threading
import time

from .steam_bridge_endpoint import owns_connection


_HEADER_LIMIT = 1056
_LEGACY = frozenset({"1.3.1", "1.3.2", "1.4.2", "1.4.4", "1.4.5", "1.4.6",
                     "1.4.7", "1.5.1", "1.5.2", "1.6.1", "1.6.2", "1.6.4"})


def _varint(data, index):
    """Nonnegative VarInt. IndexError means the header is still arriving."""
    value = 0
    for shift in range(0, 35, 7):
        part = data[index]
        index += 1
        value |= (part & 127) << shift
        if part < 128:
            if value > 0x7fffffff or shift and not part:
                break
            return value, index
    raise ValueError("Invalid handshake VarInt")


def _legacy(data, port):
    # Before 1.7: id, protocol, username and host (UTF-16BE), 32-bit port.
    if data[0] != 2:
        raise ValueError("Unknown legacy request")
    length = data[2] * 256 + data[3]
    if not 1 <= length <= 16:
        raise ValueError("Invalid legacy name length")
    index = 4 + 2 * length
    size = data[index] * 256 + data[index + 1]
    if not 1 <= size <= 255:
        raise ValueError("Invalid legacy address length")
    end = index + 2 + 2 * size
    if len(data) < end + 4:
        return None
    address = data[index+2:end].decode("utf-16-be").split("\0", 1)[0]
    if address != "127.0.0.1" or int.from_bytes(data[end:end+4], "big") != port:
        raise ValueError("Not the selected local tunnel")
    return "login"


def _intent(data, port, legacy=False):
    """Recognize only status and login, never server-initiated transfers."""
    try:
        if data[0] == 0xfe:
            return "status"  # Legacy server-list fallback, also used by newer clients.
        if legacy:
            return _legacy(data, port)
        length, cursor = _varint(data, 0)
        end = length + cursor
        if length < 7 or end > _HEADER_LIMIT:
            raise ValueError("Invalid handshake size")
        if len(data) < end:
            return None
        if data[cursor] != 0:
            raise ValueError("Missing handshake packet")
        _, cursor = _varint(data, cursor + 1)
        size, cursor = _varint(data, cursor)
        if not 1 <= size <= 1020 or cursor + size + 3 != end:
            raise ValueError("Invalid handshake address")
        # Forge and NeoForge can append an FML marker to the address.
        if (data[cursor:end-3].split(b"\0", 1)[0] != b"127.0.0.1"
                or int.from_bytes(data[end-3:end-1], "big") != port):
            raise ValueError("Not the selected local tunnel")
        if data[end-1] == 1:
            return "status"
        if data[end-1] == 2:
            return "login"
        raise ValueError("Unexpected handshake intention")
    except IndexError:
        return None


def _peek(sock, port, legacy):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        try:
            data = sock.recv(_HEADER_LIMIT, socket.MSG_PEEK)
        except socket.timeout:
            continue
        if not data:
            break
        intent = _intent(data, port, legacy)
        if intent is not None:
            return intent
        if len(data) == _HEADER_LIMIT:
            break
        # A partial header keeps the socket readable despite MSG_PEEK.
        time.sleep(0.01)
    return None


class _Request:
    def __init__(self, identity, sock, port):
        self.port = port
        self._identity, self._sock = identity, sock
        self._deadline = time.monotonic() + 25
        self._lock = threading.Lock()
        self._done = threading.Event()
        self._allow = False

    def alive(self):
        return (not self._done.is_set() and self._sock.fileno() >= 0
                and self.remaining() > 0)

    def remaining(self):
        return self._deadline - time.monotonic()

    def confirmed(self):
        return self.alive() and owns_connection(self._identity, self._sock) and self.alive()

    def complete(self, allow):
        with self._lock:
            if self._done.is_set():
                return
            self._allow = allow is True and self.alive()
            self._done.set()

    def wait(self):
        try:
            while not self._done.wait(0.25):
                # Unread game data can mask FIN. Recheck ESTABLISHED on the
                # exact socket so clicking Cancel revokes the operation.
                if not self.confirmed():
                    return False
            return self._allow and owns_connection(self._identity, self._sock)
        finally:
            self.complete(False)


class LoginGate:
    """One bounded, per-JVM queue shared by its guest tunnels."""
    def __init__(self, identity, version=None):
        self._identity = dict(identity)
        self._legacy = version in _LEGACY
        self._queue = queue.Queue(maxsize=4)

    def __call__(self, sock):
        port = sock.getsockname()[1]
        intent = _peek(sock, port, self._legacy)
        if intent is None or not owns_connection(self._identity, sock):
            return False
        if intent == "status":
            return True
        request = _Request(self._identity, sock, port)
        try:
            self._queue.put_nowait(request)
        except queue.Full:
            return False
        return request.wait()

    def poll(self):
        for _ in range(self._queue.maxsize):
            try:
                request = self._queue.get_nowait()
            except queue.Empty:
                return None
            if request.alive():
                return request
        return None
