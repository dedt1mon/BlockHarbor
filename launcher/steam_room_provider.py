"""Packaged Development Steam carrier; no game, socket or user-selected helper.

Only an explicit transport refresh starts the native process. Steam supplies
the peer identity outside the BHMR message body; the native connection
generation and the Python handle are both required for every frame and credit.
The cached capability describes initialization, never two-client acceptance.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import platform
import queue
import re
import secrets
import stat
import struct
import subprocess
import sys
import threading
import time

from . import steam_invites
from .room_transport import MAX_PEERS, STEAM_PROVIDER, STEAM_REASONS, StalePeer
from .room_wire import MAX_FRAME


_BUNDLED = Path(__file__).resolve().parents[1] / "bundled" / "steam-room" / "windows-x64"
_EXECUTABLE = "blockharbor-steam-room.exe"
_LIBRARY = "steam_api64.dll"
_OVERLAY = "blockharbor-steam-overlay.dll"
_RECEIPT = "steam-room-build.json"
_FILES = {_EXECUTABLE, _LIBRARY, _OVERLAY, "steam_appid.txt"}
_SOURCES = {"tools/steam_room/steam_room.cpp", "tools/steam_room/wire.hpp",
           "tools/steam_room/overlay.cpp", "tools/build_steam_room.py"}
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_SDK_HEADER = {"size": 13091, "sha256": "2e936125192e54277657bc022688694c9e5ec40801d4e4fcdd939724b80d3670"}
_SDK_RUNTIME = {"size": 319128, "sha256": "e6d9bafb9a41e42fba7b21553db49f8719027af3f0deb23ff86cfc44d60e776d"}
_SDK_LINK = {"size": 369416, "sha256": "7b68c738457211a088bdcf583ca08a294b48345dbb59a8aa3c8c63f3646c894c"}
MAX_IPC = 70 * 1024
MAX_QUEUED_BYTES = 1024 * 1024
MAX_PEER_BYTES = 128 * 1024
MAX_PENDING_SENDS = 32
# The SDK helper drops a peer on overflow of its eight-slot packet queue.
# Leave one slot for native handshake traffic, even in bursts of tiny frames.
MAX_PEER_SENDS = 7
START_SECONDS = 10
CONTROL_SECONDS = 10
REFRESH_SECONDS = 5
_INIT, _REFRESH, _SEND, _CLOSE, _STOP = range(1, 6)
_READY, _UP, _DOWN, _FRAME, _CREDIT, _REFRESHED = range(128, 134)
_ERROR = 255
_EXIT_STAGES = {64: "pipe-setup", 65: "pipe-isolation", 66: "single-instance",
                67: "steam-init", 69: "steam-context", 70: "native-loop"}
_FAILURE_DETAIL = re.compile(
    r"(?:setup=(?:unsupported-platform|helper-missing)"
    r"|event=(?:bundle-verification|process-create)"
    r"|phase=(?:before|after)-ready event=(?:ready-timeout|ipc-start|refresh-queue|close-queue"
    r"|native-error|read-eof|read-error|ipc-invalid|write-error|process-exit|control-timeout|credit-timeout"
    r"|disconnected) exit=(?:running|unknown|0x[0-9A-F]{8}(?: \((?:" + "|".join(_EXIT_STAGES.values())
    + r")\))?))(?: (?:winerror|errno)=[0-9]{1,10})?"
)


def safe_failure_detail(value):
    """Accept only local event labels and numeric codes, even from a saved record."""
    return value if type(value) is str and len(value) <= 180 and _FAILURE_DETAIL.fullmatch(value) else ""


def _capability(reason=None):
    return {"available": reason is None, "provider": STEAM_PROVIDER,
            "reason": reason, "liveSteam": "NOT_RUN"}


def _os_code(error):
    # Paths, account names and SDK diagnostics must never enter an export.
    for name in ("winerror", "errno"):
        code = getattr(error, name, None)
        if type(code) is int and 0 <= code <= 0xFFFFFFFF:
            return f" {name}={code}"
    return ""


def _exit_status(process, *, drain=False):
    # Capture the *unforced* status. On Windows the last pipe handle can
    # close a little before the process handle becomes signalled.
    try:
        code = process.poll()
        if code is None and drain:
            code = process.wait(timeout=0.1)
    except subprocess.TimeoutExpired:
        return "running"
    except OSError:
        return "unknown"
    if code is None:
        return "running"
    if type(code) is not int:
        return "unknown"
    stage = _EXIT_STAGES.get(code)
    result = f"0x{code & 0xFFFFFFFF:08X}"
    return result + (f" ({stage})" if stage else "")


def _supported():
    return (sys.platform == "win32" and sys.maxsize > 2**32
            and platform.machine().lower() in {"amd64", "x86_64"})


def _unique(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("Duplicate native build receipt key")
        value[key] = item
    return value


def _ordinary(path, *, directory=False):
    info = path.lstat()
    if (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400
            or not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
            or (not directory and info.st_nlink != 1)):
        raise ValueError("Native bundle is not an ordinary owned layout")
    return info


def _stamp(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _identity(info):
    # Windows Python versions differ in lstat/fstat ctime interpretation. Keep
    # each API's own ctime fence, and use shared identity fields across APIs.
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _read(path, limit):
    before = _ordinary(path)
    if not 0 < before.st_size <= limit:
        raise ValueError("Native bundle member exceeds its bound")
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        if _identity(opened) != _identity(before):
            raise ValueError("Native bundle member changed")
        raw = stream.read(limit + 1)
        if _stamp(os.fstat(stream.fileno())) != _stamp(opened):
            raise ValueError("Native bundle member changed")
    if len(raw) != before.st_size or _stamp(_ordinary(path)) != _stamp(before):
        raise ValueError("Native bundle member changed")
    return raw


def _inspect_bundle():
    """Verify the fixed packaged files immediately before their owned launch.

    This is package integrity, not a signature or an external SDK enrollment.
    No path or executable supplied by a peer, settings file or environment is
    accepted. The enclosing Development package supplies this receipt.
    """
    root = _BUNDLED.absolute()
    for ancestor in (root, *root.parents):
        _ordinary(ancestor, directory=True)
    if {path.name for path in root.iterdir()} != _FILES | {_RECEIPT}:
        raise ValueError("Unexpected native bundle member")
    receipt = json.loads(_read(root / _RECEIPT, 64 * 1024).decode("utf-8"), object_pairs_hook=_unique)
    keys = {"format", "schema", "appId", "protocol", "target", "sdkVersion", "sources", "sdkFiles",
            "files", "liveSteam", "twoClientAcceptance"}
    if (type(receipt) is not dict or set(receipt) != keys
            or receipt["format"] != "BlockHarborSteamRoomBuild/1"
            or type(receipt["schema"]) is not int or receipt["schema"] != 1
            or type(receipt["protocol"]) is not int or receipt["protocol"] != 1
            or type(receipt["appId"]) is not int or receipt["appId"] != 480
            or receipt["target"] != "windows-x64" or receipt["sdkVersion"] != "1.65"
            or receipt["liveSteam"] != "NOT_RUN" or receipt["twoClientAcceptance"] != "NOT_RUN"
            or type(receipt["sources"]) is not dict or set(receipt["sources"]) != _SOURCES
            or any(type(value) is not str or _HASH.fullmatch(value) is None for value in receipt["sources"].values())
            or type(receipt["files"]) is not dict or set(receipt["files"]) != _FILES
            or type(receipt["sdkFiles"]) is not dict or len(receipt["sdkFiles"]) != 46):
        raise ValueError("Invalid native build receipt")
    for key, value in receipt["sdkFiles"].items():
        if (type(key) is not str or not (re.fullmatch(r"public/steam/[a-zA-Z0-9_]+\.h", key)
                or key in {"redistributable_bin/win64/steam_api64.dll", "redistributable_bin/win64/steam_api64.lib"})):
            raise ValueError("Invalid SDK member identity")
        _file_record(value)
    libraries = {}
    for name, record in receipt["files"].items():
        _file_record(record)
        limit = 16 * 1024 * 1024 if name == _EXECUTABLE else 4 * 1024 * 1024
        raw = _read(root / name, limit)
        if len(raw) != record["size"] or hashlib.sha256(raw).hexdigest() != record["sha256"]:
            raise ValueError("Native bundle bytes differ from their receipt")
        if name in {_LIBRARY, _OVERLAY}:
            libraries[name] = raw
        if name == "steam_appid.txt" and raw != b"480\n":
            raise ValueError("Unexpected native App ID")
    sdk_library = receipt["sdkFiles"].get("redistributable_bin/win64/steam_api64.dll")
    if (sdk_library != receipt["files"][_LIBRARY] or sdk_library != _SDK_RUNTIME
            or receipt["sdkFiles"].get("public/steam/steam_api.h") != _SDK_HEADER
            or "public/steam/isteamnetworkingmessages.h" not in receipt["sdkFiles"]
            or receipt["sdkFiles"].get("redistributable_bin/win64/steam_api64.lib") != _SDK_LINK):
        raise ValueError("Native runtime is not the recorded SDK redistributable")
    return root / _EXECUTABLE, libraries


def inspect_bundle():
    return _inspect_bundle()[0]


def steam_environment(inherited):
    """Make a child-only copy for the Development Steam helper or overlay."""
    env = {k: v for k, v in inherited.items() if k.casefold() not in {"steamappid", "steamgameid"}}
    env.update(SteamAppId="480", SteamGameId="480")
    return env


def overlay_libraries():
    """Provide the exact two verified byte buffers for this launch only."""
    if not _supported():
        return {}
    return _inspect_bundle()[1]


def _file_record(value):
    if (type(value) is not dict or set(value) != {"size", "sha256"}
            or type(value["size"]) is not int or not 0 < value["size"] <= 64 * 1024 * 1024
            or type(value["sha256"]) is not str or _HASH.fullmatch(value["sha256"]) is None):
        raise ValueError("Invalid native bundle file record")


def _envelope(kind, request, body=b""):
    if (type(kind) is not int or not 0 <= kind <= 255 or type(request) is not int
            or not 0 <= request < 2**32 or type(body) is not bytes or len(body) + 5 > MAX_IPC):
        raise ValueError("Invalid native IPC envelope")
    return struct.pack("!IBI", len(body) + 5, kind, request) + body


def _read_exact(stream, count):
    chunks = bytearray()
    while len(chunks) < count:
        raw = stream.read(count - len(chunks))
        if not raw:
            raise EOFError("Native room helper pipe closed")
        chunks.extend(raw)
    return bytes(chunks)


def _frame_size(stream, *, starting):
    # Some Steamworks builds write a diagnostic to stdout during InitEx.
    # Only consume a short list of complete SDK lines *before* READY. Never
    # resync within binary data or log the Steam ID/path from those lines.
    for line in range(7):
        raw = _read_exact(stream, 4)
        size = struct.unpack("!I", raw)[0]
        if 5 <= size <= MAX_IPC:
            return size
        if not starting or line == 6 or raw not in (b"[S_A", b"Stea", b"Sett"):
            raise ValueError("Invalid native IPC length")
        data = bytearray(raw)
        while len(data) < 512 and data[-1] != 10:
            data.extend(_read_exact(stream, 1))
        if not data.endswith(b"\n") or not data.startswith((
                b"[S_API] SteamAPI_Init(): ", b"SteamInternal_SetMinidumpSteamID:  Caching Steam ID:",
                b"SteamInternal_SetMinidumpSteamID:  Setting Steam ID:", b"Setting breakpad minidump AppID = ")):
            raise ValueError("Unexpected SDK startup output")
        if any(ch < 32 or ch == 127 for ch in data[:-1].removesuffix(b"\r")):
            raise ValueError("Invalid SDK startup output")
    raise ValueError("Too many SDK startup lines")


def _steam_id(value):
    # Public individual desktop users only; never a lobby, server or body ID.
    if not 0 < value < 2**64 or value >> 56 != 1 or value >> 52 & 15 != 1 or not value & 0xffffffff:
        raise ValueError("Invalid native Steam peer identity")
    return value


@dataclass
class _Peer:
    generation: int
    handle: object


@dataclass
class _Attempt:
    process: object
    receiver: object
    stop: threading.Event = field(default_factory=threading.Event)
    ready: threading.Event = field(default_factory=threading.Event)
    outgoing: queue.Queue = field(default_factory=lambda: queue.Queue(maxsize=40))
    threads: list = field(default_factory=list)
    peers: dict = field(default_factory=dict)
    authenticating: dict = field(default_factory=dict)
    credits: dict = field(default_factory=dict)
    controls: dict = field(default_factory=dict)
    cleanup: threading.Lock = field(default_factory=threading.Lock)
    initialized: bool = False
    request: int = 0
    token: int = 0
    generation: int = 0
    last_refresh: float = 0.0
    self_id: int | None = None
    invites: steam_invites.SteamInvites | None = None


class SteamRoomProvider:
    """One owned native process with bounded queues and restartable startup."""

    def __init__(self):
        self._lock = threading.RLock()
        self._lifecycle = threading.Lock()
        self._attempt = None
        self._closed = False
        self._reason = ("unsupported-platform" if not _supported() else
                        "not-started" if (_BUNDLED / _RECEIPT).is_file() else "helper-missing")
        self._failure_detail = "" if self._reason == "not-started" else "setup=" + self._reason

    def capability(self):
        with self._lock:
            return _capability(self._reason)

    def failure_detail(self):
        """Bounded local diagnostics, separate from the public capability."""
        with self._lock:
            return safe_failure_detail(self._failure_detail)

    def local_identity(self):
        """The current native READY identity; never browser supplied."""
        with self._lock:
            attempt = self._attempt
            if attempt is None or not self._current(attempt) or not attempt.initialized or attempt.self_id is None:
                return None
            return str(attempt.self_id)

    def _current(self, attempt):
        return not self._closed and self._attempt is attempt and not attempt.stop.is_set()

    def start(self, receiver):
        with self._lifecycle:
            with self._lock:
                if self._closed:
                    raise StalePeer("Steam room provider is closed")
                if self._reason in {"unsupported-platform", "helper-missing", "integrity-error"}:
                    return
                old = self._attempt
                if old is not None and self._current(old) and old.initialized:
                    return
                self._attempt = None
                self._failure_detail = ""
            if old is not None:
                self._dispose(old)
            try:
                executable = inspect_bundle()
            except (OSError, ValueError, UnicodeError) as error:
                with self._lock:
                    self._reason = "integrity-error"
                    self._failure_detail = "event=bundle-verification" + _os_code(error)
                return
            with self._lock:
                if self._closed:
                    return
            try:
                # Only the verified Development helper uses this SDK identity.
                # Never inherit an unrelated game ID from a parent process.
                env = steam_environment(os.environ)
                process = subprocess.Popen([str(executable), "--room-exchange"], cwd=executable.parent, env=env,
                                           stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                           bufsize=0, close_fds=True,
                                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except OSError as error:
                with self._lock:
                    self._reason = "initialization-failed"
                    self._failure_detail = "event=process-create" + _os_code(error)
                return
            attempt = _Attempt(process, receiver)
            with self._lock:
                if self._closed:
                    attempt.stop.set()
                else:
                    self._attempt = attempt
                    self._reason = "not-started"
            if attempt.stop.is_set():
                self._dispose(attempt)
                return
            try:
                self._control(attempt, _INIT, secrets.token_bytes(32))
                attempt.threads = [
                    threading.Thread(target=self._read, args=(attempt,), name="bh-steam-room-read", daemon=True),
                    threading.Thread(target=self._write, args=(attempt,), name="bh-steam-room-write", daemon=True),
                    threading.Thread(target=self._watch, args=(attempt,), name="bh-steam-room-watch", daemon=True),
                ]
                for thread in attempt.threads:
                    thread.start()
                if not attempt.ready.wait(START_SECONDS):
                    self._failed(attempt, "initialization-failed", "ready-timeout")
            except Exception as error:
                self._failed(attempt, "initialization-failed", "ipc-start", error)
                self._dispose(attempt)
                raise
            if attempt.stop.is_set():
                self._dispose(attempt)

    def invite_api(self):
        with self._lock:
            active = self._attempt
            return active.invites if active is not None and self._current(active) else None

    def _invite_request(self, attempt, kind, body):
        # The invitation state uses this same lock. Keep room control and
        # data credits independent from optional, transient UI requests.
        if (not self._current(attempt) or not attempt.initialized or attempt.request >= 2**32 - 1
                or attempt.outgoing.qsize() >= 36):
            return None
        request = attempt.request + 1
        attempt.outgoing.put_nowait(_envelope(kind, request, body))
        attempt.request = request
        return request

    def _control(self, attempt, kind, body=b""):
        with self._lock:
            if not self._current(attempt):
                return
            if kind == _REFRESH and any(row[0] == _REFRESH for row in attempt.controls.values()):
                return
            if attempt.request >= 2**32 - 1 or len(attempt.controls) >= 4:
                raise ValueError("Native control lifetime limit")
            request = attempt.request + 1
            attempt.outgoing.put_nowait(_envelope(kind, request, body))
            attempt.request = request
            attempt.controls[request] = (kind, time.monotonic())
            if kind == _REFRESH:
                attempt.last_refresh = time.monotonic()

    def refresh(self):
        with self._lock:
            attempt = self._attempt
            if attempt is None or not self._current(attempt) or not attempt.initialized:
                return False
        try:
            self._control(attempt, _REFRESH)
        except (ValueError, queue.Full):
            self._failed(attempt, "disconnected", "refresh-queue")
            return False
        return self.capability()["available"]

    def send(self, peer, raw):
        if type(raw) is not bytes or not 0 < len(raw) <= MAX_FRAME:
            raise ValueError("Invalid Steam room frame bound")
        with self._lock:
            attempt = self._attempt
            if attempt is None or not self._current(attempt) or not attempt.initialized:
                raise StalePeer("Steam room helper is unavailable")
            found = next(((identity, row) for identity, row in attempt.peers.items() if row.handle is peer), None)
            if found is None:
                if any(getattr(peer, "peer_id", None) == "steam:" + str(identity)
                       for identity in attempt.authenticating):
                    # authenticated() publishes the handle to RoomTransport
                    # before returning it to this adapter. Its pump may run in
                    # that narrow interval: accept no bytes and let it retry.
                    raise BufferError("Steam peer handle publication is pending")
                raise StalePeer("Steam peer connection generation changed")
            identity, row = found
            total = sum(item[2] for item in attempt.credits.values())
            owned = [item[2] for item in attempt.credits.values() if item[:2] == (identity, row.generation)]
            if (len(attempt.credits) >= MAX_PENDING_SENDS or total + len(raw) > MAX_QUEUED_BYTES
                    or len(owned) >= MAX_PEER_SENDS or sum(owned) + len(raw) > MAX_PEER_BYTES
                    or attempt.outgoing.qsize() >= 32):
                raise BufferError("Steam room carrier credit is full")
            if attempt.token >= 2**64 - 1:
                raise StalePeer("Steam room carrier token exhausted")
            token = attempt.token + 1
            attempt.outgoing.put_nowait(_envelope(_SEND, 0, struct.pack("!QQQ", identity, row.generation, token) + raw))
            attempt.token = token
            attempt.credits[token] = (identity, row.generation, len(raw), time.monotonic())

    def _forget(self, attempt, identity):
        row = attempt.peers.pop(identity, None)
        if row is not None:
            attempt.credits = {key: value for key, value in attempt.credits.items()
                               if value[:2] != (identity, row.generation)}
        return row

    def close_peer(self, peer):
        with self._lock:
            attempt = self._attempt
            if attempt is None or not self._current(attempt):
                return
            found = next(((identity, row) for identity, row in attempt.peers.items() if row.handle is peer), None)
            if found is None:
                return
            identity, row = found
            self._forget(attempt, identity)
            try:
                attempt.outgoing.put_nowait(_envelope(_CLOSE, 0, struct.pack("!QQ", identity, row.generation)))
                failed = False
            except queue.Full:
                failed = True
        attempt.receiver.disconnected(peer, "closed")
        if failed:
            self._failed(attempt, "disconnected", "close-queue")

    def _event(self, attempt, kind, request, body):
        with self._lock:
            if not self._current(attempt):
                return
            if kind == _ERROR:
                reason = body.decode("ascii")
                if reason not in STEAM_REASONS or reason in {"not-started", "helper-missing", "unsupported-platform"}:
                    raise ValueError("Unknown native error")
                if request and request not in attempt.controls:
                    raise ValueError("Unbound native error")
            elif kind == _READY:
                if (len(body) != 13 or struct.unpack("!BI", body[:5]) != (1, 480) or attempt.initialized
                        or attempt.controls.get(request, (None,))[0] != _INIT):
                    raise ValueError("Unbound native READY")
                attempt.self_id = _steam_id(struct.unpack("!Q", body[5:])[0])
                del attempt.controls[request]
                attempt.invites = steam_invites.SteamInvites(
                    self._lock, attempt.self_id, lambda k, b: self._invite_request(attempt, k, b))
                attempt.initialized = True
                self._reason = None
                self._failure_detail = ""
                attempt.ready.set()
                return
            elif kind in steam_invites.EVENTS:
                if not attempt.initialized or attempt.invites is None:
                    raise ValueError("Steam invitation before initialization")
                attempt.invites.receive(kind, request, body)
                return
            elif kind == _REFRESHED:
                if body or attempt.controls.get(request, (None,))[0] != _REFRESH or not attempt.initialized:
                    raise ValueError("Unbound native refresh result")
                del attempt.controls[request]
                return
            elif request or not attempt.initialized:
                raise ValueError("Unexpected native event identity")
        if kind == _ERROR:
            self._failed(attempt, reason, "native-error")
            return
        if kind == _UP:
            if len(body) < 19:
                raise ValueError("Short native peer event")
            identity, generation, size = struct.unpack("!QQH", body[:18])
            _steam_id(identity)
            if not 1 <= size <= 128 or len(body) != 18 + size or identity == attempt.self_id:
                raise ValueError("Invalid native peer event")
            name = body[18:].decode("utf-8")
            name = "".join(char if ord(char) >= 32 and ord(char) != 127 else "\ufffd" for char in name)
            name = name.strip()[:80].strip() or "Steam friend"
            with self._lock:
                if generation <= attempt.generation or len(attempt.peers) >= MAX_PEERS and identity not in attempt.peers:
                    raise ValueError("Stale or excessive native peer generation")
                attempt.generation = generation
                previous = self._forget(attempt, identity)
                attempt.authenticating[identity] = generation
            if previous is not None:
                attempt.receiver.disconnected(previous.handle, "changed")
            try:
                handle = attempt.receiver.authenticated("steam:" + str(identity), name)
                with self._lock:
                    current = self._current(attempt)
                    if current:
                        attempt.peers[identity] = _Peer(generation, handle)
            finally:
                with self._lock:
                    attempt.authenticating.pop(identity, None)
            if not current:
                attempt.receiver.disconnected(handle, "unavailable")
            return
        if kind not in {_DOWN, _FRAME, _CREDIT} or len(body) < 16:
            raise ValueError("Unknown native room event")
        identity, generation = struct.unpack("!QQ", body[:16])
        _steam_id(identity)
        with self._lock:
            row = attempt.peers.get(identity)
            if row is None or row.generation != generation:
                return  # An old connection can never acquire the new handle.
            if kind == _DOWN:
                if len(body) != 16:
                    raise ValueError("Invalid native disconnect")
                self._forget(attempt, identity)
            elif kind == _CREDIT:
                if len(body) != 28:
                    raise ValueError("Invalid native send credit")
                token, size = struct.unpack("!QI", body[16:])
                expected = attempt.credits.get(token)
                if expected is None or expected[:3] != (identity, generation, size):
                    raise ValueError("Mismatched native send credit")
                del attempt.credits[token]
                return
            elif not 0 < len(body) - 16 <= MAX_FRAME:
                raise ValueError("Invalid native frame size")
        if kind == _DOWN:
            attempt.receiver.disconnected(row.handle, "unavailable")
        else:
            attempt.receiver.received(row.handle, body[16:])

    def _read(self, attempt):
        try:
            while not attempt.stop.is_set():
                size = _frame_size(attempt.process.stdout, starting=not attempt.initialized)
                raw = _read_exact(attempt.process.stdout, size)
                kind, request = struct.unpack("!BI", raw[:5])
                self._event(attempt, kind, request, raw[5:])
        except EOFError:
            self._failed(attempt, "disconnected", "read-eof")
        except OSError as error:
            self._failed(attempt, "disconnected", "read-error", error)
        except Exception:
            self._failed(attempt, "integrity-error", "ipc-invalid")

    def _write(self, attempt):
        try:
            while not attempt.stop.is_set():
                try:
                    raw = attempt.outgoing.get(timeout=0.05)
                except queue.Empty:
                    continue
                view = memoryview(raw)
                while view and not attempt.stop.is_set():
                    count = attempt.process.stdin.write(view)
                    if not count:
                        raise OSError("Native room helper pipe closed")
                    view = view[count:]
                attempt.process.stdin.flush()
        except (OSError, ValueError) as error:
            # Preserve a final structured error already buffered on stdout.
            if not attempt.stop.wait(0.2):
                self._failed(attempt, "disconnected", "write-error", error)

    def _watch(self, attempt):
        while not attempt.stop.wait(0.1):
            with self._lock:
                if not self._current(attempt):
                    return
                now = time.monotonic()
                control_expired = any(now - row[1] >= CONTROL_SECONDS for row in attempt.controls.values())
                credit_expired = any(now - row[3] >= CONTROL_SECONDS for row in attempt.credits.values())
                refresh = attempt.initialized and now - attempt.last_refresh >= REFRESH_SECONDS
            if attempt.process.poll() is not None:
                if not attempt.stop.wait(0.2):
                    self._failed(attempt, "disconnected", "process-exit")
                return
            if control_expired or credit_expired:
                self._failed(attempt, "disconnected", "control-timeout" if control_expired else "credit-timeout")
                return
            if refresh:
                try:
                    self._control(attempt, _REFRESH)
                except (ValueError, queue.Full):
                    self._failed(attempt, "disconnected", "refresh-queue")
                    return

    def _failed(self, attempt, reason, event="disconnected", error=None):
        with self._lock:
            if not self._current(attempt):
                return
        status = _exit_status(attempt.process, drain=event in {"native-error", "read-eof", "read-error"})
        with self._lock:
            if not self._current(attempt):
                return
            self._reason = reason
            phase = "after-ready" if attempt.initialized else "before-ready"
            self._failure_detail = f"phase={phase} event={event} exit={status}" + _os_code(error)
            attempt.stop.set()
            attempt.ready.set()
            peers = tuple(attempt.peers.values())
            attempt.peers.clear()
            attempt.authenticating.clear()
            attempt.credits.clear()
            attempt.controls.clear()
        for row in peers:
            attempt.receiver.disconnected(row.handle, "unavailable")
        try:
            if attempt.process.poll() is None:
                attempt.process.terminate()
        except OSError:
            pass

    def _dispose(self, attempt, *, graceful=False):
        with attempt.cleanup:
            if graceful and not attempt.stop.is_set() and attempt.process.poll() is None:
                # Shutdown is an owned control operation, not a final data
                # delivery. Drop queued data and give the native main loop a
                # short opportunity to call SteamAPI_Shutdown before fallback.
                with self._lock:
                    while True:
                        try:
                            attempt.outgoing.get_nowait()
                        except queue.Empty:
                            break
                    if attempt.request < 2**32 - 1:
                        attempt.request += 1
                        attempt.outgoing.put_nowait(_envelope(_STOP, attempt.request))
                try:
                    attempt.process.wait(timeout=0.3)
                except subprocess.TimeoutExpired:
                    pass
            attempt.stop.set()
            attempt.ready.set()
            process = attempt.process
            if process.poll() is None:
                try:
                    process.terminate()
                except OSError:
                    pass
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=1)
            current = threading.current_thread()
            for thread in attempt.threads:
                if thread is not current and thread.ident is not None:
                    thread.join(0.4)
            for stream in (process.stdin, process.stdout):
                if stream is not None:
                    stream.close()
            if any(thread is not current and thread.is_alive() for thread in attempt.threads):
                raise RuntimeError("Native room helper threads did not stop")

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._reason = "disconnected"
            attempt, self._attempt = self._attempt, None
            peers = tuple(attempt.peers.values()) if attempt is not None else ()
        for row in peers:
            attempt.receiver.disconnected(row.handle, "closed")
        if attempt is not None:
            self._dispose(attempt, graceful=True)
