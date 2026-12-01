"""Atomic session records survive temporary Windows sharing violations."""
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from launcher import sessions


class SessionRecordRaceTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "state.json"

    def test_transient_windows_reader_lock_retries_same_atomic_record(self):
        sessions.atomic_json(self.path, {"profiles": {"old": {}}})
        real_replace = sessions._replace_record
        calls = []

        def replace(source, target):
            calls.append(target)
            if len(calls) < 3:
                error = PermissionError("temporary sharing violation")
                error.winerror = 5
                raise error
            return real_replace(source, target)

        with patch.object(sessions, "_replace_record", side_effect=replace):
            sessions.atomic_json(self.path, {"profiles": {}})
        self.assertEqual(len(calls), 3)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), {"profiles": {}})
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])

    def test_persistent_denial_stops_and_preserves_previous_record(self):
        sessions.atomic_json(self.path, {"profiles": {"old": {}}})
        error = PermissionError("denied")
        error.winerror = 5
        with patch.object(sessions, "_replace_record", side_effect=error) as replace, self.assertRaises(PermissionError):
            sessions.atomic_json(self.path, {"profiles": {}})
        self.assertEqual(replace.call_count, 6)
        self.assertIn("old", sessions.read_record(self.path)["profiles"])
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])

    def test_removal_retries_a_transient_reader_without_replacing_the_record(self):
        sessions.atomic_json(self.path, {"session": "owned"})
        real_unlink = sessions._unlink_record
        calls = []

        def unlink(path):
            if path == self.path:
                calls.append(path)
                if len(calls) < 3:
                    error = PermissionError("reader holds delete-denying handle")
                    error.winerror = 32
                    raise error
            return real_unlink(path)

        with patch.object(sessions, "_unlink_record", side_effect=unlink):
            sessions.remove_record(self.path)
        self.assertEqual(len(calls), 3)
        self.assertFalse(self.path.exists())

    def test_removal_preserves_record_after_persistent_windows_denial(self):
        sessions.atomic_json(self.path, {"session": "owned"})
        error = PermissionError("persistent denial")
        error.winerror = 32
        with patch.object(sessions, "_unlink_record", side_effect=error) as unlink:
            with self.assertRaises(PermissionError):
                sessions.remove_record(self.path)
        self.assertEqual(unlink.call_count, 6)
        self.assertEqual(sessions.read_record(self.path), {"session": "owned"})

    def test_real_polling_does_not_block_final_owned_record_removal(self):
        sessions.atomic_json(self.path, {"session": "owned"})
        started, stopped = threading.Event(), threading.Event()

        def read():
            while not stopped.is_set():
                sessions.read_record(self.path)
                started.set()

        worker = threading.Thread(target=read, daemon=True)
        worker.start()
        try:
            self.assertTrue(started.wait(2))
            sessions.remove_record(self.path)
        finally:
            stopped.set()
            worker.join(timeout=3)
        self.assertFalse(worker.is_alive())
        self.assertFalse(self.path.exists())

    def test_real_concurrent_polling_and_replacement_keep_records_valid(self):
        sessions.atomic_json(self.path, {"sequence": 0, "profiles": {}})
        stopped = threading.Event()
        seen = []

        def read():
            while not stopped.is_set():
                value = sessions.read_record(self.path)
                if value:
                    seen.append(value)

        worker = threading.Thread(target=read, daemon=True)
        worker.start()
        try:
            for sequence in range(1, 101):
                sessions.atomic_json(self.path, {"sequence": sequence, "profiles": {}})
        finally:
            stopped.set()
            worker.join(timeout=3)
        self.assertFalse(worker.is_alive())
        self.assertTrue(seen)
        self.assertTrue(all(type(row.get("sequence")) is int and row.get("profiles") == {} for row in seen))
        self.assertEqual(sessions.read_record(self.path)["sequence"], 100)

    def test_held_snapshot_allows_atomic_replacement_and_removal_without_retry(self):
        self.path = self.path.with_name("состояние-🧭.json")
        old, new = {"sequence": 1, "profiles": {}}, {"sequence": 2, "profiles": {}}
        sessions.atomic_json(self.path, old)
        with sessions._record_reader(self.path) as previous:
            self.assertFalse(os.get_inheritable(previous.fileno()))
            with patch.object(sessions.time, "sleep", side_effect=AssertionError("our reader blocked atomic replacement")):
                sessions.atomic_json(self.path, new)
            self.assertEqual(json.loads(previous.read()), old)
            self.assertEqual(sessions.read_record(self.path), new)
            with sessions._record_reader(self.path) as current:
                with patch.object(sessions.time, "sleep", side_effect=AssertionError("our reader blocked owned removal")):
                    sessions.remove_record(self.path)
                self.assertFalse(self.path.exists())
                self.assertEqual(json.loads(current.read()), new)
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])

    @unittest.skipUnless(os.name == "nt", "Native Windows delete-denying external reader")
    def test_external_reader_without_delete_sharing_still_preserves_old_record_on_denial(self):
        old = {"sequence": 1, "profiles": {}}
        sessions.atomic_json(self.path, old)
        with self.path.open("rb") as external:
            with patch.object(sessions.time, "sleep"), self.assertRaises(PermissionError):
                sessions.atomic_json(self.path, {"sequence": 2, "profiles": {}})
            with patch.object(sessions.time, "sleep"), self.assertRaises(PermissionError):
                sessions.remove_record(self.path)
            self.assertEqual(json.loads(external.read()), old)
            self.assertEqual(sessions.read_record(self.path), old)
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])

    @unittest.skipUnless(os.name == "nt", "Native Windows read-only file protection")
    def test_readonly_record_still_refuses_replacement_and_removal(self):
        import stat

        old = {"sequence": 1, "profiles": {}}
        sessions.atomic_json(self.path, old)
        self.path.chmod(stat.S_IREAD)
        try:
            with patch.object(sessions.time, "sleep"), self.assertRaises(PermissionError):
                sessions.atomic_json(self.path, {"sequence": 2, "profiles": {}})
            with patch.object(sessions.time, "sleep"), self.assertRaises(PermissionError):
                sessions.remove_record(self.path)
            self.assertEqual(sessions.read_record(self.path), old)
            self.assertTrue(self.path.stat().st_file_attributes & stat.FILE_ATTRIBUTE_READONLY)
            self.assertEqual(list(self.path.parent.glob("*.tmp")), [])
        finally:
            self.path.chmod(stat.S_IREAD | stat.S_IWRITE)

    def test_exclusive_temp_collision_does_not_delete_another_writers_file(self):
        sessions.atomic_json(self.path, {"sequence": 1})
        existing = self.path.with_name(self.path.name + ".collision.tmp")
        existing.write_text("another writer", encoding="utf-8")
        with patch.object(sessions.secrets, "token_hex", return_value="collision"), self.assertRaises(FileExistsError):
            sessions.atomic_json(self.path, {"sequence": 2})
        self.assertEqual(existing.read_text(encoding="utf-8"), "another writer")
        self.assertEqual(sessions.read_record(self.path), {"sequence": 1})

    def test_windows_native_change_uses_correct_unicode_layout_and_closes_its_handle(self):
        import ctypes

        target = self.path.with_name("состояние-🧭.json")
        for destination in (target, None):
            with self.subTest(destination=destination):
                captured = []

                def change(handle, info_class, buffer, size):
                    captured.append((handle, info_class, ctypes.string_at(buffer, size)))
                    return True

                kernel = SimpleNamespace(CreateFileW=Mock(return_value=1234), CloseHandle=Mock(),
                    GetFileType=Mock(return_value=1), GetFileInformationByHandleEx=Mock(return_value=True),
                    SetFileInformationByHandle=Mock(side_effect=change))
                with patch.object(ctypes, "WinDLL", return_value=kernel, create=True):
                    self.assertTrue(sessions._windows_record_change(self.path, destination))
                kernel.CreateFileW.assert_called_once_with(str(self.path.absolute()), 0x10080, 7, None, 3, 0x00200000, None)
                kernel.CloseHandle.assert_called_once_with(1234)
                handle, info_class, raw = captured[0]
                self.assertEqual(handle, 1234)
                self.assertEqual(int.from_bytes(raw[:4], "little"), 3)
                if destination is None:
                    self.assertEqual((info_class, len(raw)), (21, 4))
                else:
                    self.assertEqual(info_class, 22)
                    pointer_size = ctypes.sizeof(ctypes.c_void_p)
                    root_offset = 8 if pointer_size == 8 else 4
                    length_offset = root_offset + pointer_size
                    name_offset = length_offset + 4
                    self.assertEqual(raw[root_offset:length_offset], bytes(pointer_size))
                    encoded = str(target.absolute()).encode("utf-16-le")
                    self.assertEqual(int.from_bytes(raw[length_offset:name_offset], "little"), len(encoded))
                    self.assertEqual(raw[name_offset:name_offset + len(encoded)], encoded)

    def test_windows_native_change_falls_back_only_when_operation_is_unsupported(self):
        import ctypes

        for code in (1, 50, 87, 120, 5, 32, 33):
            with self.subTest(code=code):
                error = OSError("native operation failed")
                error.winerror = code
                kernel = SimpleNamespace(CreateFileW=Mock(return_value=1234), CloseHandle=Mock(),
                    GetFileType=Mock(return_value=1), GetFileInformationByHandleEx=Mock(return_value=True),
                    SetFileInformationByHandle=Mock(return_value=False))
                with (patch.object(ctypes, "WinDLL", return_value=kernel, create=True),
                      patch.object(ctypes, "get_last_error", return_value=code, create=True),
                      patch.object(ctypes, "WinError", return_value=error, create=True)):
                    if code in (1, 50, 87, 120):
                        self.assertFalse(sessions._windows_record_change(self.path, self.path.with_suffix(".new")))
                    else:
                        with self.assertRaises(OSError) as raised:
                            sessions._windows_record_change(self.path, self.path.with_suffix(".new"))
                        self.assertIs(raised.exception, error)
                kernel.CloseHandle.assert_called_once_with(1234)

    def test_windows_native_change_rejects_directory_reparse_and_non_disk_handles(self):
        import ctypes

        for file_type, attributes in ((1, 0x10), (1, 0x400), (3, 0)):
            with self.subTest(file_type=file_type, attributes=attributes):
                def query(handle, info_class, buffer, size):
                    ctypes.cast(buffer, ctypes.POINTER(ctypes.c_uint32))[0] = attributes
                    return True

                kernel = SimpleNamespace(CreateFileW=Mock(return_value=1234), CloseHandle=Mock(),
                    GetFileType=Mock(return_value=file_type), GetFileInformationByHandleEx=Mock(side_effect=query),
                    SetFileInformationByHandle=Mock())
                with patch.object(ctypes, "WinDLL", return_value=kernel, create=True), self.assertRaises(ValueError):
                    sessions._windows_record_change(self.path, self.path.with_suffix(".new"))
                kernel.SetFileInformationByHandle.assert_not_called()
                kernel.CloseHandle.assert_called_once_with(1234)

    def test_opened_snapshot_read_is_bounded_even_if_file_grows_after_stat(self):
        sessions.atomic_json(self.path, {"sequence": 1})
        open_record = sessions._record_reader

        def grow(path):
            path.write_bytes(b'{"value":"' + b"x" * 65536 + b'"}')
            return open_record(path)

        with patch.object(sessions, "_record_reader", side_effect=grow):
            self.assertEqual(sessions.read_record(self.path), {})

    def test_windows_reader_closes_exactly_the_owner_when_handle_adoption_fails(self):
        import ctypes

        for failed_stage in ("adopt", "fdopen", "reparse"):
            with self.subTest(failed_stage=failed_stage):
                kernel = SimpleNamespace(CreateFileW=Mock(return_value=1234), CloseHandle=Mock())
                reader = Mock()
                reader.fileno.return_value = 23
                crt = SimpleNamespace(open_osfhandle=Mock(return_value=23))
                native_os = SimpleNamespace(name="nt", O_RDONLY=0, O_BINARY=0x8000, O_NOINHERIT=0x80,
                    fdopen=Mock(return_value=reader), close=Mock(),
                    fstat=Mock(return_value=SimpleNamespace(st_mode=0o100600, st_file_attributes=0x400)))
                if failed_stage == "adopt":
                    crt.open_osfhandle.side_effect = OSError("CRT adoption failed")
                elif failed_stage == "fdopen":
                    native_os.fdopen.side_effect = OSError("stream creation failed")
                with (patch.object(ctypes, "WinDLL", return_value=kernel, create=True),
                      patch.dict("sys.modules", {"msvcrt": crt}),
                      patch.object(sessions, "os", native_os), self.assertRaises((OSError, ValueError))):
                    sessions._record_reader(self.path)
                kernel.CreateFileW.assert_called_once_with(str(self.path), 0x80000000, 5, None, 3, 0x00200000, None)
                crt.open_osfhandle.assert_called_once_with(1234, 0x8080)
                if failed_stage == "adopt":
                    kernel.CloseHandle.assert_called_once_with(1234)
                    native_os.close.assert_not_called()
                    reader.close.assert_not_called()
                elif failed_stage == "fdopen":
                    kernel.CloseHandle.assert_not_called()
                    native_os.close.assert_called_once_with(23)
                    reader.close.assert_not_called()
                else:
                    kernel.CloseHandle.assert_not_called()
                    native_os.close.assert_not_called()
                    reader.close.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
