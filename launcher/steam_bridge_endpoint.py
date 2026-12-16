"""Prove that a loopback listener or outgoing connection belongs to this game's PID."""
from __future__ import annotations

import os
from pathlib import Path
import socket
import struct
import sys

from . import sessions


def _linux_owns(pid, port, target=None):
    base = Path("/proc") / str(pid)
    if (base / "ns/net").stat().st_ino != Path("/proc/self/ns/net").stat().st_ino:
        return False
    inodes = set()
    with os.scandir(base / "fd") as entries:
        for number, entry in enumerate(entries):
            if number >= 4096:
                return False
            try:
                descriptor = os.readlink(entry.path)
            except FileNotFoundError:
                continue
            if descriptor.startswith("socket:[") and descriptor.endswith("]"):
                inodes.add(descriptor[8:-1])
    matches = []
    for table in ("tcp", "tcp6"):
        with (base / "net" / table).open("rb") as source:
            raw = source.read(4 * 1024 * 1024 + 1)
        if len(raw) > 4 * 1024 * 1024:
            return False
        for row in raw.splitlines()[1:]:
            columns = row.split()
            if len(columns) < 10 or columns[3] != (b"0A" if target is None else b"01"):
                continue
            address, local_port = columns[1].split(b":", 1)
            if target is None:
                accepted = address in (b"00000000", b"0100007F") if table == "tcp" else address == b"0" * 32
            else:
                remote, remote_port = columns[2].split(b":", 1)
                loopback = b"0100007F" if table == "tcp" else b"0000000000000000FFFF00000100007F"
                accepted = address == remote == loopback and int(remote_port, 16) == target
            if accepted and int(local_port, 16) == port:
                matches.append(columns[9].decode("ascii") in inodes)
    return bool(matches) and all(matches)


def _windows_owns(pid, port, target=None):
    import ctypes
    from ctypes import wintypes

    class Row4(ctypes.Structure):
        _fields_ = [(name, wintypes.DWORD) for name in ("state", "local", "port", "remote", "remotePort", "pid")]

    class Row6(ctypes.Structure):
        _fields_ = [("local", ctypes.c_ubyte * 16), ("scope", wintypes.DWORD), ("port", wintypes.DWORD),
                    ("remote", ctypes.c_ubyte * 16), ("remoteScope", wintypes.DWORD), ("remotePort", wintypes.DWORD),
                    ("state", wintypes.DWORD), ("pid", wintypes.DWORD)]

    function = ctypes.WinDLL("iphlpapi", use_last_error=True).GetExtendedTcpTable
    function.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL,
                         wintypes.ULONG, ctypes.c_int, wintypes.ULONG]
    function.restype = wintypes.DWORD
    owners = []
    # TCP_TABLE_OWNER_PID_LISTENER or TCP_TABLE_OWNER_PID_CONNECTIONS.
    table = 3 if target is None else 4
    for family, row_type in ((2, Row4), (23, Row6)):
        size = wintypes.DWORD(0)
        if function(None, ctypes.byref(size), False, family, table, 0) not in (0, 122):
            return False
        for _ in range(3):
            if not 4 <= size.value <= 4 * 1024 * 1024:
                return False
            capacity = size.value
            buffer = ctypes.create_string_buffer(capacity)
            result = function(buffer, ctypes.byref(size), False, family, table, 0)
            if result == 122:
                continue
            if result or size.value > capacity:
                return False
            count = struct.unpack_from("=I", buffer.raw)[0]
            if count > (capacity - 4) // ctypes.sizeof(row_type):
                return False
            for index in range(count):
                row = row_type.from_buffer_copy(buffer, 4 + index * ctypes.sizeof(row_type))
                if socket.ntohs(row.port & 0xFFFF) != port:
                    continue
                if target is None:
                    accepted = (socket.inet_ntoa(struct.pack("=I", row.local)) in ("0.0.0.0", "127.0.0.1")) if family == 2 else bytes(row.local) == bytes(16)
                    if row.state == 2 and accepted:
                        owners.append(row.pid)
                elif row.state == 5 and socket.ntohs(row.remotePort & 0xFFFF) == target:
                    # Java can use a dual-stack socket for an IPv4 destination.
                    if family == 2:
                        matched = row.local == row.remote == struct.unpack("=I", socket.inet_aton("127.0.0.1"))[0]
                    else:
                        matched = bytes(row.local) == bytes(row.remote) == bytes(10) + b"\xff\xff\x7f\0\0\1"
                    if not matched:
                        continue
                    owners.append(row.pid)
            break
        else:
            return False
    return bool(owners) and all(owner == pid for owner in owners)


def _owns(identity, port, target=None):
    if (not isinstance(identity, dict) or type(identity.get("pid")) is not int
            or type(identity.get("birth")) is not str or identity["birth"] in ("", "unknown")
            or type(port) is not int or not 1 <= port <= 65535):
        return False
    try:
        if sessions.process_identity(identity["pid"]) != identity:
            return False
        if sys.platform == "win32":
            owned = _windows_owns(identity["pid"], port, target)
        elif sys.platform == "linux":
            owned = _linux_owns(identity["pid"], port, target)
        else:
            return False
        return owned and sessions.process_identity(identity["pid"]) == identity
    except (OSError, ValueError, IndexError, TypeError):
        return False


def owns_listener(identity, port):
    return _owns(identity, port)


def owns_connection(identity, sock):
    """Check the client side of this exact accepted IPv4 loopback socket."""
    try:
        client, port = sock.getpeername()
        server, target = sock.getsockname()
        return client == server == "127.0.0.1" and _owns(identity, port, target)
    except (OSError, ValueError):
        return False


class GameEndpoint:
    """Take identity from the launcher's owned claim, never from HTTP parameters."""
    def __init__(self, coordinator, run_id, port):
        if type(run_id) is not str or not run_id or len(run_id) > 64:
            raise ValueError("Select an owned game run")
        self._coordinator, self._run_id, self.port = coordinator, run_id, port
        with coordinator.record_lock:
            claim = coordinator.claims.get(run_id)
            if not isinstance(claim, dict) or claim.get("stage") != "game":
                raise ValueError("The selected Minecraft run is not active in this window")
            self._identity = dict(claim.get("process") or {})
        if not self.valid():
            raise ValueError("The selected game does not own this local listening port")

    def valid(self):
        coordinator = self._coordinator
        with coordinator.record_lock:
            claim = coordinator.claims.get(self._run_id)
            valid = (not coordinator.closed and isinstance(claim, dict) and claim.get("stage") == "game"
                     and claim.get("process") == self._identity)
        return valid and owns_listener(self._identity, self.port)
