"""Darwin ownership regression: /proc must not make live owners disappear."""

import ctypes
import os
import struct
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

from launcher import sessions


class DarwinProcessIdentityTests(unittest.TestCase):
    def response(self, *, pid=1234, status=2, seconds=1_800_000_000,
                 microseconds=123456, size=136):
        def read(actual_pid, flavor, arg, buffer, capacity):
            self.assertEqual((actual_pid, flavor, arg, capacity), (1234, 3, 0, 136))
            # Independent layout from Apple's public proc_bsdinfo header.
            raw = struct.pack("=12I48s5IiQQ", 0, status, 0, pid, 1,
                              *([0] * 7), b"", *([0] * 5), 0, seconds, microseconds)
            ctypes.memmove(buffer, raw, len(raw))
            return size
        return Mock(side_effect=read)

    def identity(self, read, *, kill=None):
        with patch.object(sessions, "_darwin_pidinfo", return_value=read), \
                patch.object(sessions.os, "kill", side_effect=kill) as signal:
            return sessions._darwin_process_identity(1234), signal

    def test_darwin_creation_time_uses_microseconds_and_correct_abi(self):
        self.assertEqual(ctypes.sizeof(sessions._DarwinProcessInfo), 136)
        self.assertEqual(sessions._DarwinProcessInfo.start_seconds.offset, 120)
        value, signal = self.identity(self.response())
        self.assertEqual(value, {"pid": 1234, "birth": "darwin:1800000000:123456"})
        signal.assert_not_called()

    def test_darwin_route_does_not_read_proc_files(self):
        with patch.object(sessions.os, "name", "posix"), \
                patch.object(sessions.sys, "platform", "darwin"), \
                patch.object(sessions, "_darwin_pidinfo", return_value=self.response()), \
                patch.object(sessions.Path, "read_text", side_effect=AssertionError("/proc read")):
            self.assertEqual(sessions.process_identity(1234)["birth"], "darwin:1800000000:123456")

    def test_reused_pid_is_not_the_previous_game(self):
        with patch.object(sessions.os, "name", "posix"), \
                patch.object(sessions.sys, "platform", "darwin"), \
                patch.object(sessions, "_darwin_pidinfo", return_value=self.response(microseconds=123457)):
            self.assertFalse(sessions.process_alive({"pid": 1234, "birth": "darwin:1800000000:123456"}))
            self.assertTrue(sessions.process_alive({"pid": 1234, "birth": "darwin:1800000000:123457"}))

    def test_zombie_is_not_an_active_owner(self):
        value, signal = self.identity(self.response(status=5))
        self.assertIsNone(value)
        signal.assert_not_called()

    def test_partial_or_wrong_process_data_never_claims_a_creation_time(self):
        for kwargs in ({"size": 128}, {"size": 0}, {"pid": 9876},
                       {"seconds": 0}, {"microseconds": 1_000_000}):
            with self.subTest(kwargs=kwargs):
                value, signal = self.identity(self.response(**kwargs))
                self.assertEqual(value, {"pid": 1234, "birth": "unknown"})
                signal.assert_called_once_with(1234, 0)

    def test_access_denied_is_conservatively_alive(self):
        value, _ = self.identity(self.response(size=0), kill=PermissionError())
        self.assertEqual(value, {"pid": 1234, "birth": "unknown"})

    def test_exited_process_is_dead_after_short_read(self):
        value, _ = self.identity(self.response(size=0), kill=ProcessLookupError())
        self.assertIsNone(value)

    def test_unavailable_library_uses_liveness_probe(self):
        with patch.object(sessions, "_darwin_pidinfo", side_effect=OSError("not available")), \
                patch.object(sessions.os, "kill") as signal:
            self.assertEqual(sessions._darwin_process_identity(1234), {"pid": 1234, "birth": "unknown"})
            signal.assert_called_once_with(1234, 0)

    def test_pid_t_overflow_never_calls_native_api(self):
        with patch.object(sessions, "_darwin_pidinfo") as read:
            self.assertIsNone(sessions._darwin_process_identity(2**31))
            read.assert_not_called()

    def test_invalid_public_ids_are_rejected(self):
        for pid in (None, True, "1234", 0, -1, 2**32):
            self.assertIsNone(sessions.process_identity(pid))

    @unittest.skipUnless(sys.platform == "darwin", "Requires native macOS libproc")
    def test_native_mac_owner_has_precise_creation_time(self):
        identity = sessions.process_identity(os.getpid())
        self.assertIsNotNone(identity)
        self.assertTrue(identity["birth"].startswith("darwin:"))
        self.assertTrue(sessions.process_alive(identity))

    @unittest.skipUnless(sys.platform == "darwin", "Requires native macOS libproc")
    def test_native_mac_child_stops_owning_data_when_it_exits(self):
        child = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.buffer.read(1)"],
                                 stdin=subprocess.PIPE)
        try:
            identity = sessions.process_identity(child.pid)
            self.assertTrue(sessions.process_alive(identity))
            child.communicate(b"x", timeout=10)
            self.assertFalse(sessions.process_alive(identity))
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=10)


if __name__ == "__main__":
    unittest.main()
