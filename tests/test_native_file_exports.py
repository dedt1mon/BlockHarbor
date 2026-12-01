"""Native saves preserve original files and use the actual Downloads location."""

import ctypes
import io
import tempfile
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from launcher import file_exports


class NativeFileExportTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.folder = self.root / "Downloads"
        self.folder.mkdir()
        self.enterContext(patch.object(file_exports, "downloads_directory", return_value=self.folder))

    def test_collisions_keep_original_bytes_and_preserve_extension(self):
        first = self.folder / "Снимок.png"
        first.write_bytes(b"original")
        (self.folder / "Снимок (1).png").write_bytes(b"earlier export")
        saved = file_exports.save_to_downloads("Снимок.png", b"full image bytes")
        self.assertEqual(saved.name, "Снимок (2).png")
        self.assertEqual(saved.read_bytes(), b"full image bytes")
        self.assertEqual(first.read_bytes(), b"original")
        self.assertEqual((self.folder / "Снимок (1).png").read_bytes(), b"earlier export")

    def test_long_unicode_name_stays_within_windows_name_limit_after_collision(self):
        name = "Снимок-" + "x" * 169 + ".png"
        (self.folder / name).write_bytes(b"original")
        saved = file_exports.save_to_downloads(name, b"new")
        self.assertEqual(len(saved.name), 180)
        self.assertTrue(saved.name.endswith(" (1).png"))
        self.assertEqual((self.folder / name).read_bytes(), b"original")

    def test_unsafe_names_and_nonbytes_never_create_an_export(self):
        for name in ("../outside.txt", r"C:\outside.png", "/tmp/outside.png", "folder/file.png",
                     "CON.png", "nul.txt", ".hidden", "trailing. ", "a\x00b", "", None):
            with self.subTest(name=name), self.assertRaises(ValueError):
                file_exports.save_to_downloads(name, b"payload")
        with self.assertRaises(TypeError):
            file_exports.save_to_downloads("name.txt", "not bytes")
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_file_copy_and_stream_save_leave_sources_unchanged_and_open(self):
        source = self.root / "original.bin"
        original = b"full binary\x00payload" * 10000
        source.write_bytes(original)
        saved = file_exports.save_file_to_downloads("archive.zip", source)
        self.assertEqual(saved.read_bytes(), original)
        self.assertEqual(source.read_bytes(), original)
        stream = io.BytesIO(b"prefix" + original)
        stream.seek(len(b"prefix"))
        streamed = file_exports.save_stream_to_downloads("stream.zip", stream)
        self.assertEqual(streamed.read_bytes(), original)
        self.assertFalse(stream.closed)

    def test_failed_source_or_fsync_does_not_leave_a_partial_final_file(self):
        original = self.folder / "archive.zip"
        original.write_bytes(b"previous export")
        stream = Mock()
        stream.read.side_effect = [b"partial", OSError("source disconnected")]
        with self.assertRaisesRegex(OSError, "source disconnected"):
            file_exports.save_stream_to_downloads("archive.zip", stream)
        with patch.object(file_exports.os, "fsync", side_effect=OSError("disk full")), self.assertRaisesRegex(OSError, "disk full"):
            file_exports.save_to_downloads("archive.zip", b"new complete data")
        with self.assertRaises(FileNotFoundError):
            file_exports.save_file_to_downloads("missing.zip", self.root / "missing-source")
        self.assertEqual(list(self.folder.iterdir()), [original])
        self.assertEqual(original.read_bytes(), b"previous export")

    def test_simultaneous_saves_choose_unique_names_without_overwriting(self):
        payloads = [f"export {i}".encode() for i in range(8)]
        with ThreadPoolExecutor(max_workers=8) as pool:
            paths = list(pool.map(lambda data: file_exports.save_to_downloads("build.zip", data), payloads))
        self.assertEqual(len(set(paths)), len(payloads))
        self.assertEqual({path.read_bytes() for path in paths}, set(payloads))

    def test_existing_symlink_name_is_a_collision_and_its_target_is_untouched(self):
        source = self.root / "other-file"
        source.write_bytes(b"do not overwrite")
        candidate = self.folder / "image.png"
        try:
            candidate.symlink_to(source)
        except OSError:
            self.skipTest("Symlink creation unavailable")
        saved = file_exports.save_to_downloads("image.png", b"export")
        self.assertEqual(saved.name, "image (1).png")
        self.assertEqual(source.read_bytes(), b"do not overwrite")


class NativeDownloadsDirectoryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_windows_known_folder_uses_downloads_guid_and_frees_native_memory(self):
        destination = self.root / "Перенесённые загрузки"
        native_text = ctypes.create_unicode_buffer(str(destination))
        shell = SimpleNamespace(SHGetKnownFolderPath=Mock())
        ole = SimpleNamespace(CoTaskMemFree=Mock())

        def query(identifier, flags, token, out):
            self.assertEqual(identifier.raw[:16], uuid.UUID("374de290-123f-4565-9164-39c4925e467b").bytes_le)
            self.assertEqual((flags, token), (0, None))
            out._obj.value = ctypes.addressof(native_text)
            return 0

        shell.SHGetKnownFolderPath.side_effect = query
        with patch.object(file_exports.ctypes, "WinDLL", side_effect=lambda name, **kw: shell if name == "shell32" else ole, create=True):
            self.assertEqual(file_exports._windows_downloads(), destination)
        self.assertEqual(ole.CoTaskMemFree.call_args.args[0].value, ctypes.addressof(native_text))
        self.assertEqual(shell.SHGetKnownFolderPath.restype, ctypes.c_long)

    def test_windows_resolution_does_not_fall_back_to_home_downloads(self):
        folder = self.root / "Перенесённые загрузки"
        with patch.object(file_exports.sys, "platform", "win32"), \
                patch.object(file_exports, "_windows_downloads", return_value=folder), \
                patch.object(Path, "home", side_effect=AssertionError("must use known folder")):
            self.assertEqual(file_exports.downloads_directory(), folder)
            self.assertTrue(folder.is_dir())
        with patch.object(file_exports.sys, "platform", "win32"), \
                patch.object(file_exports, "_windows_downloads", return_value=Path("relative")), self.assertRaises(OSError):
            file_exports.downloads_directory()

    def test_windows_shell_opens_the_folder_without_a_browser_or_subprocess(self):
        with patch.object(file_exports.sys, "platform", "win32"), \
                patch.object(file_exports, "downloads_directory", return_value=self.root), \
                patch.object(file_exports.os, "startfile", create=True) as start, \
                patch.object(file_exports.subprocess, "Popen") as spawn:
            self.assertEqual(file_exports.open_downloads(), self.root)
        start.assert_called_once_with(str(self.root))
        spawn.assert_not_called()


if __name__ == "__main__":
    unittest.main()
