from __future__ import annotations

import copy
import hashlib
import io
import json
from pathlib import Path
import queue
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from launcher import product, room_transport as transport, room_wire, steam_room_provider as native


SELF = 76561198000000001
PEER = 76561198000000002
OTHER = 76561198000000003


class Receiver:
    def __init__(self):
        self.peers = []
        self.frames = []
        self.closed = []

    def authenticated(self, identity, name):
        handle = object()
        self.peers.append((identity, name, handle))
        return handle

    def received(self, handle, raw):
        self.frames.append((handle, raw))

    def disconnected(self, handle, reason):
        self.closed.append((handle, reason))


class QuietProcess:
    def __init__(self):
        self.returncode = None
        self.stdin = io.BytesIO()
        self.stdout = io.BytesIO()

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = -1

    def kill(self):
        self.returncode = -2

    def wait(self, timeout=None):
        self.returncode = 0 if self.returncode is None else self.returncode
        return self.returncode


# Real owned subprocess and pipe boundaries, deliberately no Steam implementation.
# It validates the Python wrapper's startup/error/retry/teardown protocol only.
CHILD = r'''
import struct, sys
stream = sys.stdin.buffer
out = sys.stdout.buffer
def read(n):
    raw = b''
    while len(raw) < n:
        part = stream.read(n-len(raw))
        if not part: raise EOFError()
        raw += part
    return raw
def emit(kind, request, body=b''):
    out.write(struct.pack('!IBI', len(body)+5, kind, request)+body); out.flush()
try:
    while True:
        size = struct.unpack('!I', read(4))[0]
        if not 5 <= size <= 71680: raise ValueError()
        raw = read(size); kind, request = struct.unpack('!BI',raw[:5]); body=raw[5:]
        if kind == 1:
            if len(body) != 32 or not request: raise ValueError()
            if sys.argv[1] == 'fail':
                emit(255,request,b'steam-client-not-running'); break
            out.write(b"[S_API] SteamAPI_Init(): Loaded local 'steamclient64.dll' OK.\r\n")
            out.write(b"SteamInternal_SetMinidumpSteamID:  Caching Steam ID:  76561198000000001 [API loaded yes]\n")
            emit(128,request,struct.pack('!BIQ',1,480,76561198000000001))
        elif kind == 2:
            if body or not request: raise ValueError()
            emit(133,request)
        elif kind == 5:
            if body or not request: raise ValueError()
            break
        else: raise ValueError()
except EOFError:
    pass
'''


class SteamRoomProviderTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.root_patch = mock.patch.object(native, "_BUNDLED", self.root)
        self.root_patch.start()
        self.addCleanup(self.root_patch.stop)

    def make_provider(self):
        (self.root / native._RECEIPT).touch(exist_ok=True)
        with mock.patch.object(native, "_supported", return_value=True):
            value = native.SteamRoomProvider()
        self.addCleanup(value.close)
        return value

    def attempt(self):
        value = self.make_provider()
        receiver = Receiver()
        attempt = native._Attempt(QuietProcess(), receiver)
        attempt.controls[1] = (native._INIT, time.monotonic())
        value._attempt = attempt
        value._event(attempt, native._READY, 1, struct.pack("!BIQ", 1, 480, SELF))
        self.assertTrue(value.capability()["available"])
        return value, attempt, receiver

    def up(self, value, attempt, identity=PEER, generation=1, name=b"Friend"):
        value._event(attempt, native._UP, 0, struct.pack("!QQH", identity, generation, len(name)) + name)
        return attempt.peers[identity].handle

    def bundle(self):
        bodies = {native._EXECUTABLE: b"controlled executable bytes", native._LIBRARY: b"controlled SDK fixture",
                  native._OVERLAY: b"controlled overlay fixture",
                  "steam_appid.txt": b"480\n"}
        record = lambda raw: {"size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        files = {name: record(raw) for name, raw in bodies.items()}
        headers = {f"public/steam/header{i}.h": record(b"header") for i in range(42)}
        headers["public/steam/steam_api.h"] = dict(native._SDK_HEADER)
        headers["public/steam/isteamnetworkingmessages.h"] = record(b"messages")
        receipt = {"format": "BlockHarborSteamRoomBuild/1", "schema": 1, "protocol": 1, "appId": 480,
                   "target": "windows-x64", "sdkVersion": "1.65",
                   "sources": {name: "a" * 64 for name in native._SOURCES},
                   "sdkFiles": {**headers, "redistributable_bin/win64/steam_api64.dll": files[native._LIBRARY],
                                "redistributable_bin/win64/steam_api64.lib": dict(native._SDK_LINK)},
                   "files": files, "liveSteam": "NOT_RUN", "twoClientAcceptance": "NOT_RUN"}
        for name, raw in bodies.items():
            (self.root / name).write_bytes(raw)
        self.save(receipt)
        pin = mock.patch.object(native, "_SDK_RUNTIME", files[native._LIBRARY])
        pin.start()
        self.addCleanup(pin.stop)
        return receipt

    def save(self, receipt):
        (self.root / native._RECEIPT).write_text(json.dumps(receipt), encoding="utf-8")

    def test_fixed_factory_and_capability_do_not_initialize_steam(self):
        with mock.patch.object(product, "_identity", product.make_identity("stable")), \
                mock.patch.object(native.subprocess, "Popen") as popen:
            link = transport.create_transport()
            self.addCleanup(link.close)
            self.assertEqual(link.capability(), transport.unavailable())
            self.assertFalse(link.refresh())
            popen.assert_not_called()
        with mock.patch.object(product, "DEVELOPMENT_FRIENDS_ENABLED", True), \
                mock.patch.object(product, "_identity", product.make_identity("development", "1" * 40)), \
                mock.patch.object(native, "_supported", return_value=True), \
                mock.patch.object(native.subprocess, "Popen") as popen:
            link = transport.create_transport()
            self.addCleanup(link.close)
            self.assertEqual(link.capability()["reason"], "helper-missing")
            self.assertFalse(link.refresh())
            popen.assert_not_called()
        value = self.make_provider()
        with mock.patch.object(native.subprocess, "Popen") as popen:
            for _ in range(3):
                self.assertEqual(value.capability()["reason"], "not-started")
            popen.assert_not_called()

    def test_only_finite_native_capability_states_are_startable(self):
        for reason in native.STEAM_REASONS:
            cap = native._capability(reason)
            self.assertEqual(transport.startable(cap), reason in transport.STARTABLE_REASONS)
        self.assertTrue(transport.startable(native._capability()))
        for bad in ({**native._capability(), "liveSteam": "PASS"},
                    {**native._capability("disconnected"), "available": True},
                    {**native._capability(), "helperPath": "remote.exe"},
                    native._capability("remote-claimed-ready")):
            with self.subTest(bad=bad), self.assertRaises(transport.TransportError):
                transport.validate_capability(bad)

    def test_bundle_exact_bytes_members_pins_and_types_are_required(self):
        receipt = self.bundle()
        self.assertEqual(native.inspect_bundle(), self.root / native._EXECUTABLE)
        for mutate in (lambda value: value.update(schema=True),
                       lambda value: value.update(appId=481),
                       lambda value: value.update(twoClientAcceptance="PASS"),
                       lambda value: value["sources"].pop("tools/build_steam_room.py"),
                       lambda value: value["sdkFiles"]["public/steam/steam_api.h"].update(sha256="b" * 64),
                       lambda value: value["sdkFiles"].update({"../remote.dll": {"size": 1, "sha256": "a" * 64}})):
            changed = copy.deepcopy(receipt)
            mutate(changed)
            self.save(changed)
            with self.assertRaises(ValueError):
                native.inspect_bundle()
        self.save(receipt)
        (self.root / native._EXECUTABLE).write_bytes(b"different executable bytes")
        with self.assertRaises(ValueError):
            native.inspect_bundle()

    def test_bundle_rejects_duplicate_keys_and_unexpected_files(self):
        receipt = self.bundle()
        self.save(receipt)
        raw = (self.root / native._RECEIPT).read_text()
        (self.root / native._RECEIPT).write_text('{"schema":1,' + raw[1:])
        with self.assertRaises(ValueError):
            native.inspect_bundle()
        self.save(receipt)
        (self.root / "remote-helper.exe").write_bytes(b"foreign")
        with self.assertRaises(ValueError):
            native.inspect_bundle()

    def test_bundle_cross_api_ctime_difference_is_not_a_false_tamper(self):
        path = self.root / "member"
        path.write_bytes(b"original")
        original = native.os.fstat
        def changed_ctime(fd):
            value = original(fd)
            return SimpleNamespace(st_dev=value.st_dev, st_ino=value.st_ino, st_size=value.st_size,
                                   st_mtime_ns=value.st_mtime_ns, st_ctime_ns=value.st_ctime_ns + 1000000)
        with mock.patch.object(native.os, "fstat", side_effect=changed_ctime):
            self.assertEqual(native._read(path, 100), b"original")
        calls = 0
        def unstable(fd):
            nonlocal calls
            calls += 1
            value = changed_ctime(fd)
            value.st_ctime_ns += calls
            return value
        with mock.patch.object(native.os, "fstat", side_effect=unstable), self.assertRaises(ValueError):
            native._read(path, 100)

    def test_ready_is_bound_to_version_app_id_and_exact_init_request(self):
        value = self.make_provider()
        attempt = native._Attempt(QuietProcess(), Receiver())
        value._attempt = attempt
        attempt.controls[7] = (native._INIT, time.monotonic())
        for request, raw in [(1, struct.pack("!BIQ", 1, 480, SELF)),
                             (7, struct.pack("!BIQ", 2, 480, SELF)),
                             (7, struct.pack("!BIQ", 1, 481, SELF))]:
            with self.assertRaises(ValueError):
                value._event(attempt, native._READY, request, raw)
            self.assertFalse(value.capability()["available"])
        value._event(attempt, native._READY, 7, struct.pack("!BIQ", 1, 480, SELF))
        self.assertTrue(value.capability()["available"])
        self.assertEqual(attempt.receiver.peers, [])

    def test_sdk_peer_and_handle_not_payload_supply_identity(self):
        value, attempt, receiver = self.attempt()
        handle = self.up(value, attempt)
        raw = b'{"peer":"forged","steamId":"76561198000000999"}'
        value._event(attempt, native._FRAME, 0, struct.pack("!QQ", PEER, 1) + raw)
        self.assertEqual(receiver.peers[0][:2], ("steam:" + str(PEER), "Friend"))
        self.assertEqual(receiver.frames, [(handle, raw)])
        value._event(attempt, native._FRAME, 0, struct.pack("!QQ", OTHER, 1) + raw)
        self.assertEqual(len(receiver.frames), 1)

    def test_native_display_name_meets_public_dto_without_changing_identity(self):
        for name, expected in [(b"  Friend  ", "Friend"), (b" " * 128, "Steam friend"),
                               (b"x" * 128, "x" * 80), (b"\tFriend\x00", "\ufffdFriend\ufffd")]:
            value, attempt, receiver = self.attempt()
            self.up(value, attempt, name=name)
            self.assertEqual(receiver.peers[0][1], expected)
            self.assertEqual(receiver.peers[0][0], "steam:" + str(PEER))
            value.close()

    def test_reconnect_revokes_old_handle_and_never_relabels_old_frames(self):
        value, attempt, receiver = self.attempt()
        old = self.up(value, attempt)
        value.send(old, b"original")
        fresh = self.up(value, attempt, generation=2)
        self.assertIsNot(old, fresh)
        self.assertIn((old, "changed"), receiver.closed)
        for kind, tail in [(native._FRAME, b"late"), (native._DOWN, b""),
                           (native._CREDIT, struct.pack("!QI", 1, 8))]:
            value._event(attempt, kind, 0, struct.pack("!QQ", PEER, 1) + tail)
        self.assertEqual(receiver.frames, [])
        self.assertIs(attempt.peers[PEER].handle, fresh)
        with self.assertRaises(transport.StalePeer):
            value.send(old, b"stale")
        value._event(attempt, native._FRAME, 0, struct.pack("!QQ", PEER, 2) + b"fresh")
        self.assertEqual(receiver.frames, [(fresh, b"fresh")])
        with self.assertRaises(ValueError):
            self.up(value, attempt, generation=1)

    def test_real_transport_poll_during_handle_publication_retries_without_revocation(self):
        value = self.make_provider()
        link = transport.RoomTransport(value)
        self.addCleanup(link.close)
        attempt = native._Attempt(QuietProcess(), link)
        attempt.controls[1] = (native._INIT, time.monotonic())
        value._attempt = attempt
        value._event(attempt, native._READY, 1, struct.pack("!BIQ", 1, 480, SELF))
        link._started = True
        original = link.authenticated
        intermediate = []
        def interrupted(identity, name):
            handle = original(identity, name)
            # Exact race: another backend pump can see the new handle before
            # authenticated() has returned it to the native wrapper.
            intermediate.extend(link.poll())
            return handle
        with mock.patch.object(link, "authenticated", side_effect=interrupted):
            handle = self.up(value, attempt)
        self.assertEqual(intermediate, [])
        self.assertEqual(attempt.authenticating, {})
        self.assertEqual(attempt.credits, {})
        link.poll()
        self.assertEqual(len(attempt.credits), 1)
        remote_epoch = "a" * 32
        for raw in [room_wire.encode({"type": "hello", "epoch": remote_epoch}),
                    room_wire.encode({"type": "ready", "epoch": remote_epoch, "peerEpoch": handle.epoch})]:
            value._event(attempt, native._FRAME, 0, struct.pack("!QQ", PEER, 1) + raw)
        events = link.poll()
        self.assertTrue(link.is_current(handle))
        self.assertEqual([event.kind for event in events], ["connected"])

    def test_send_credit_is_exact_and_queue_pressure_accepts_nothing(self):
        value, attempt, _ = self.attempt()
        handle = self.up(value, attempt)
        value.send(handle, b"a" * native.MAX_FRAME)
        value.send(handle, b"b" * native.MAX_FRAME)
        size = attempt.outgoing.qsize()
        with self.assertRaises(BufferError):
            value.send(handle, b"not-accepted")
        self.assertEqual(attempt.outgoing.qsize(), size)
        with self.assertRaises(ValueError):
            value._event(attempt, native._CREDIT, 0, struct.pack("!QQQI", PEER, 1, 1, 1))
        self.assertEqual(len(attempt.credits), 2)
        value._event(attempt, native._CREDIT, 0, struct.pack("!QQQI", PEER, 1, 1, native.MAX_FRAME))
        value.send(handle, b"allowed-after-credit")
        self.assertEqual(len(attempt.credits), 2)

    def test_tiny_packets_reserve_native_control_slot_per_friend(self):
        value, attempt, _ = self.attempt()
        handle = self.up(value, attempt)
        other = self.up(value, attempt, OTHER, generation=2)
        for _ in range(7):
            value.send(handle, b"x")
        with self.assertRaises(BufferError):
            value.send(handle, b"later")
        self.assertEqual(attempt.token, 7)
        self.assertEqual(attempt.outgoing.qsize(), 7)
        value.send(other, b"y")
        value._event(attempt, native._CREDIT, 0, struct.pack("!QQQI", OTHER, 2, 8, 1))
        with self.assertRaises(BufferError):
            value.send(handle, b"still busy")
        value._event(attempt, native._CREDIT, 0, struct.pack("!QQQI", PEER, 1, 1, 1))
        value.send(handle, b"later")
        self.assertEqual(attempt.token, 9)
        self.assertEqual(len(attempt.credits), 7)

    def test_refresh_result_requires_exact_outstanding_request(self):
        value, attempt, _ = self.attempt()
        attempt.request = 1
        self.assertTrue(value.refresh())
        self.assertTrue(value.refresh())
        self.assertEqual(len(attempt.controls), 1)
        request = next(iter(attempt.controls))
        with self.assertRaises(ValueError):
            value._event(attempt, native._REFRESHED, request + 1, b"")
        value._event(attempt, native._REFRESHED, request, b"")
        self.assertEqual(attempt.controls, {})

    def test_failed_attempt_callbacks_cannot_restore_a_new_attempt(self):
        value, old, receiver = self.attempt()
        handle = self.up(value, old)
        value._failed(old, "disconnected")
        self.assertIn((handle, "unavailable"), receiver.closed)
        new = native._Attempt(QuietProcess(), receiver)
        new.controls[1] = (native._INIT, time.monotonic())
        value._attempt = new
        value._reason = "not-started"
        value._event(old, native._READY, 1, struct.pack("!BIQ", 1, 480, SELF))
        value._event(old, native._UP, 0, struct.pack("!QQH", PEER, 99, 4) + b"Late")
        self.assertFalse(value.capability()["available"])
        self.assertEqual(len(receiver.peers), 1)
        value._event(new, native._READY, 1, struct.pack("!BIQ", 1, 480, SELF))
        self.assertTrue(value.capability()["available"])
        self.assertEqual(value.failure_detail(), "")
        value._failed(old, "disconnected", "write-error")
        self.assertEqual(value.failure_detail(), "")

    def test_process_exit_before_ready_is_not_our_termination_code(self):
        value = self.make_provider()
        child = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.buffer.read(41); sys.exit(65)"],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
        with mock.patch.object(native, "inspect_bundle", return_value=self.root / native._EXECUTABLE), \
                mock.patch.object(native.subprocess, "Popen", return_value=child):
            value.start(Receiver())
        self.assertEqual(value.capability(), native._capability("disconnected"))
        self.assertEqual(child.poll(), 65)
        self.assertEqual(value.failure_detail(), "phase=before-ready event=read-eof exit=0x00000041 (pipe-isolation)")

    def test_windows_crash_after_ready_keeps_ntstatus_and_disconnects_peers(self):
        value, attempt, receiver = self.attempt()
        handle = self.up(value, attempt)
        attempt.process.returncode = -1073741819
        value._read(attempt)
        self.assertEqual(value.failure_detail(), "phase=after-ready event=read-eof exit=0xC0000005")
        self.assertEqual(attempt.process.returncode, -1073741819)
        self.assertEqual(receiver.closed, [(handle, "unavailable")])
        self.assertEqual(value.capability(), native._capability("disconnected"))

    def test_os_error_exports_only_numeric_codes_and_fixed_labels(self):
        value = self.make_provider()
        failure = PermissionError(13, "secret path and account", "/private/location")
        failure.winerror = 5
        with mock.patch.object(native, "inspect_bundle", return_value=self.root / native._EXECUTABLE), \
                mock.patch.object(native.subprocess, "Popen", side_effect=failure):
            value.start(Receiver())
        self.assertEqual(value.failure_detail(), "event=process-create winerror=5")
        with mock.patch.object(native, "inspect_bundle", side_effect=ValueError("private receipt")):
            value.start(Receiver())
        self.assertEqual(value.failure_detail(), "event=bundle-verification")
        for item in (None, 5, {}, "event=process-create winerror=12345678901",
                     "phase=after-ready event=secret exit=0xC0000005",
                     "phase=after-ready event=ipc-invalid exit=0xC0000005 (private)",
                     "event=process-create\nSteam ID: 76561198000000001"):
            self.assertEqual(native.safe_failure_detail(item), "")

    def test_ipc_corruption_does_not_copy_pipe_payload_to_diagnostics(self):
        value, attempt, _ = self.attempt()
        attempt.process.stdout = io.BytesIO(b"bad frame 76561198000000001")
        value._read(attempt)
        self.assertEqual(value.failure_detail(), "phase=after-ready event=ipc-invalid exit=running")
        self.assertEqual(value.capability(), native._capability("integrity-error"))

    @unittest.skipUnless(shutil.which("objdump"), "PE import inspection requires objdump")
    def test_packaged_windows_carrier_imports_flat_steamid_return_functions(self):
        # CSteamID by-value returns use incompatible MSVC and MinGW ABIs.
        # Inspect real PE imports, not the strings used by --check-runtime.
        exe = Path(__file__).resolve().parents[1] / "bundled/steam-room/windows-x64" / native._EXECUTABLE
        report = subprocess.check_output(["objdump", "-p", str(exe)], text=True, timeout=15)
        for name in ("SteamAPI_ISteamUser_GetSteamID", "SteamAPI_ISteamFriends_GetFriendByIndex"):
            self.assertIn(name, report.split())

    def test_owned_process_failure_retry_refresh_and_cleanup(self):
        value = self.make_provider()
        link = transport.RoomTransport(value)
        self.addCleanup(link.close)
        original_popen = subprocess.Popen
        children = []
        def spawn(args, **kwargs):
            self.assertEqual(args, [str(self.root / native._EXECUTABLE), "--room-exchange"])
            self.assertEqual(kwargs["cwd"], self.root)
            self.assertEqual(kwargs["env"]["SteamAppId"], "480")
            self.assertEqual(kwargs["env"]["SteamGameId"], "480")
            self.assertNotIn("shell", kwargs)
            mode = "fail" if not children else "ready"
            child = original_popen([sys.executable, "-u", "-c", CHILD, mode],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   bufsize=0, close_fds=True)
            children.append(child)
            self.addCleanup(child.stderr.close)
            return child
        with mock.patch.object(native, "inspect_bundle", return_value=self.root / native._EXECUTABLE), \
                mock.patch.object(native.subprocess, "Popen", side_effect=spawn):
            self.assertFalse(link.refresh())
            self.assertEqual(link.capability()["reason"], "steam-client-not-running")
            self.assertEqual(value.failure_detail(), "phase=before-ready event=native-error exit=0x00000000")
            self.assertTrue(link.refresh())
            self.assertTrue(link.capability()["available"])
            self.assertEqual(value.failure_detail(), "")
            self.assertEqual(link.peers(), ())
            attempt = value._attempt
            deadline = time.monotonic() + 2
            while attempt.controls and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertEqual(attempt.controls, {})
            self.assertTrue(link.refresh())
            self.assertEqual(len(children), 2)
            link.close()
            self.assertTrue(all(child.poll() is not None for child in children))
            self.assertTrue(all(not thread.is_alive() for thread in attempt.threads))
            self.assertFalse(value.capability()["available"])

    def test_partial_pipe_reads_and_oversized_envelopes_are_bounded(self):
        class Pieces:
            def __init__(self):
                self.data = io.BytesIO(b"abcdefgh")
            def read(self, count):
                return self.data.read(min(2, count))
        self.assertEqual(native._read_exact(Pieces(), 8), b"abcdefgh")
        with self.assertRaises(ValueError):
            native._envelope(3, 0, b"x" * native.MAX_IPC)
        with self.assertRaises(ValueError):
            native._envelope(3, True)


if __name__ == "__main__":
    unittest.main()
