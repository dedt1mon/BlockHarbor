"""Bounded global ZIP choices and retained-archive validation; no game runs."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import warnings
import zipfile
import zlib

from launcher import datapacks, lifecycle, run_datapack_inputs as inputs


_DEFAULT_METADATA = {"pack": {"pack_format": 48, "description": "Retained input fixture"}}


def metadata_bytes(value=_DEFAULT_METADATA):
    return value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False).encode("utf-8")


def pack_bytes(files=(), *, metadata=_DEFAULT_METADATA, method=zipfile.ZIP_DEFLATED, stream=None):
    stream = io.BytesIO() if stream is None else stream
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(stream, "w", compression=method) as archive:
            if metadata is not None:
                archive.writestr("pack.mcmeta", metadata_bytes(metadata))
            for name, value in files:
                entry = name if isinstance(name, zipfile.ZipInfo) else zipfile.ZipInfo(name)
                if isinstance(name, str):
                    # Preserve malformed wire paths even where ZipInfo normally
                    # changes the native separator or strips a NUL suffix.
                    entry.filename = entry.orig_filename = name
                archive.writestr(entry, value, compress_type=method)
    return stream.getvalue()


def record_offsets(raw, name):
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        entry = archive.getinfo(name)
    end = raw.rfind(b"PK\x05\x06")
    count = struct.unpack_from("<H", raw, end + 10)[0]
    offset = struct.unpack_from("<I", raw, end + 16)[0]
    for _ in range(count):
        name_size, extra_size, comment_size = struct.unpack_from("<3H", raw, offset + 28)
        flags = struct.unpack_from("<H", raw, offset + 8)[0]
        decoded = raw[offset + 46:offset + 46 + name_size].decode("utf-8" if flags & 0x800 else "cp437")
        if decoded == name:
            return entry, entry.header_offset, offset
        offset += 46 + name_size + extra_size + comment_size
    raise AssertionError("Missing fixture central record")


class StreamingWriter(io.BytesIO):
    def seek(self, *args):
        raise OSError("streaming export")


def descriptor_offset(raw, entry):
    name_size, extra_size = struct.unpack_from("<2H", raw, entry.header_offset + 26)
    return entry.header_offset + 30 + name_size + extra_size + entry.compress_size


def replace_single_descriptor(raw, replacement):
    """Keep the fixture's central directory valid after changing only its DD."""
    entry, _, central = record_offsets(raw, "pack.mcmeta")
    start = descriptor_offset(raw, entry)
    changed = bytearray(raw[:start] + replacement + raw[central:])
    end = changed.rfind(b"PK\x05\x06")
    struct.pack_into("<I", changed, end + 16, start + len(replacement))
    return bytes(changed)


class GlobalDatapackPathTests(unittest.TestCase):
    def test_only_two_immediate_lowercase_zip_roots_are_recognized(self):
        allowed = ["datapacks/test.zip", "config/paxi/datapacks/My pack.zip", "datapacks/рецепты.zip"]
        for value in allowed:
            with self.subTest(value=value):
                self.assertIs(inputs.is_path(value), True)
        invalid = [None, True, 5, b"datapacks/test.zip", Path("datapacks/test.zip"), [], {},
                   "datapacks", "datapacks/", "datapacks/test.ZIP", "datapacks/test.zip.disabled",
                   "config/paxi/datapacks/nested/test.zip", "datapacks/nested/test.zip",
                   "saves/World/datapacks/test.zip", "mods/test.zip", "config/paxi/Test.zip",
                   "Datapacks/test.zip", "config/Paxi/datapacks/test.zip", "datapacks\\test.zip",
                   "/datapacks/test.zip", "datapacks//test.zip", "datapacks/../test.zip",
                   "datapacks/./test.zip", "datapacks/.zip", "datapacks/.hidden.zip",
                   "datapacks/CON.zip", "datapacks/LPT¹.zip", "datapacks/secret:stream.zip",
                   "datapacks/bad\x00.zip", "datapacks/bad\x7f.zip", "datapacks/bad\ud800.zip",
                   "datapacks/" + "x" * 177 + ".zip", "datapacks/test.zip "]
        for value in invalid:
            with self.subTest(value=repr(value)):
                self.assertIs(inputs.is_path(value), False)

    def test_selection_is_sorted_without_mutating_or_merging_distinct_paths(self):
        paths = ["datapacks/a.zip", "config/paxi/datapacks/a.zip"]
        before = list(paths)
        self.assertEqual(inputs.validate_paths(paths), tuple(sorted(paths)))
        self.assertEqual(paths, before)
        self.assertEqual(inputs.validate_paths(()), ())

    def test_selection_refuses_case_unicode_aliases_and_duplicate_paths(self):
        cases = [["datapacks/a.zip", "datapacks/a.zip"],
                 ["datapacks/a.zip", "datapacks/A.zip"],
                 ["datapacks/Caf\u00e9.zip", "datapacks/Cafe\u0301.zip"]]
        for paths in cases:
            with self.subTest(paths=paths), self.assertRaises(ValueError):
                inputs.validate_paths(paths)

    def test_selection_shape_count_and_unsupported_paths_fail(self):
        self.assertEqual(len(inputs.validate_paths([f"datapacks/{i}.zip" for i in range(32)])), 32)
        for paths in (None, {}, set(), "datapacks/a.zip", iter(()), ["config/a.toml"],
                      [f"datapacks/{i}.zip" for i in range(33)]):
            with self.subTest(paths=repr(paths)), self.assertRaises(ValueError):
                inputs.validate_paths(paths)

    def test_path_only_module_use_does_not_load_paxi_catalogue_or_read_files(self):
        code = """
import builtins
import sys
from unittest.mock import patch
from launcher import run_datapack_inputs as inputs
assert 'launcher.datapacks' not in sys.modules
def forbidden(*args, **kwargs):
    raise AssertionError('Path predicates cannot open files')
with patch.object(builtins, 'open', forbidden):
    assert inputs.is_path('datapacks/a.zip')
    assert inputs.validate_paths([]) == ()
    assert inputs.validate_paths(['datapacks/a.zip']) == ('datapacks/a.zip',)
assert 'launcher.datapacks' not in sys.modules
"""
        result = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)


class GlobalDatapackArchiveTests(unittest.TestCase):
    def invalid(self, raw):
        stream = io.BytesIO(raw)
        position = min(7, len(raw))
        stream.seek(position)
        with self.assertRaisesRegex(ValueError, inputs.ARCHIVE_ERROR):
            inputs.validate_archive(stream)
        self.assertEqual(stream.tell(), position)
        self.assertFalse(stream.closed)
        self.assertEqual(stream.getvalue(), raw)

    def test_accepts_stored_and_deflated_archives_and_preserves_stream(self):
        for method in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raw = pack_bytes([("data/example/function/test.mcfunction", b"# fixture\n" * 15000),
                              ("data/", b"")], method=method)
            stream = io.BytesIO(raw)
            stream.seek(17)
            with self.subTest(method=method), patch.object(zipfile.ZipFile, "extract", side_effect=AssertionError), \
                    patch.object(zipfile.ZipFile, "extractall", side_effect=AssertionError):
                self.assertIsNone(inputs.validate_archive(stream))
            self.assertFalse(stream.closed)
            self.assertEqual(stream.tell(), 17)
            self.assertEqual(stream.getvalue(), raw)

    def test_accepts_open_binary_file_without_reopening_its_path(self):
        raw = pack_bytes([( "data/test/function/test.mcfunction", b"# fixture\n")])
        with tempfile.TemporaryFile("w+b") as stream:
            stream.write(raw)
            stream.seek(11)
            with patch("builtins.open", side_effect=AssertionError("Caller stream must be reused")):
                inputs.validate_archive(stream)
            self.assertEqual(stream.tell(), 11)
            self.assertFalse(stream.closed)

    def test_caller_paths_raw_bytes_and_nonbinary_or_unseekable_streams_fail(self):
        class NonSeekable(io.BytesIO):
            def seek(self, *args):
                raise OSError("not seekable")
        for source in (None, "private.zip", Path("private.zip"), pack_bytes(), bytearray(pack_bytes()),
                       io.StringIO("not binary"), NonSeekable(pack_bytes())):
            with self.subTest(source=type(source).__name__), patch("builtins.open", side_effect=AssertionError), \
                    self.assertRaises(ValueError):
                inputs.validate_archive(source)

    def test_metadata_needs_exact_root_and_valid_existing_declaration(self):
        invalid = [pack_bytes(metadata=None), pack_bytes([("wrapper/pack.mcmeta", metadata_bytes())], metadata=None),
                   pack_bytes([("PACK.MCMETA", metadata_bytes())], metadata=None),
                   pack_bytes([("pack.mcmeta/", b"")], metadata=None),
                   pack_bytes(metadata=b"not JSON"), pack_bytes(metadata=[]),
                   pack_bytes(metadata={"pack": {"pack_format": True, "description": "bad"}}),
                   pack_bytes(metadata={"pack": {"pack_format": 48}}),
                   pack_bytes(metadata={"pack": {"description": "no format"}}),
                   pack_bytes(metadata={"pack": {"pack_format": 48, "supported_formats": [1, 2], "description": "bad"}}),
                   pack_bytes(metadata=b'{"pack":{"pack_format":48,"description":"a","description":"b"}}'),
                   pack_bytes(metadata=b'{"pack":{"pack_format":NaN,"description":"bad"}}')]
        for index, raw in enumerate(invalid):
            with self.subTest(index=index):
                self.invalid(raw)

    def test_metadata_validity_does_not_assert_a_target_minecraft_version(self):
        declarations = [{"pack": {"pack_format": 99999, "description": "future declaration"}},
                        {"pack": {"min_format": [94, 1], "max_format": [94, 1], "description": "modern declaration"}}]
        for metadata in declarations:
            with self.subTest(metadata=metadata):
                self.assertIsNone(inputs.validate_archive(io.BytesIO(pack_bytes(metadata=metadata))))

    def test_metadata_limit_includes_whitespace_bytes(self):
        raw = metadata_bytes()
        padded = raw + b" " * (inputs.MAX_METADATA_BYTES - len(raw))
        inputs.validate_archive(io.BytesIO(pack_bytes(metadata=padded)))
        self.invalid(pack_bytes(metadata=padded + b" "))

    def test_unsafe_entry_paths_are_refused_without_extraction(self):
        invalid = ["/absolute", "../outside", "data/../outside", "./pack.mcmeta", "data//test", "data\\test",
                   "C:/outside", "data/file:stream", "data/bad\x00suffix", "data/bad\x7f", "data/bad\n",
                   "a/" * 33 + "x", "data/" + "x" * 510]
        for name in invalid:
            with self.subTest(name=repr(name)):
                self.invalid(pack_bytes([(name, b"value")]))

    def test_duplicate_case_unicode_and_parent_aliases_are_refused(self):
        cases = [[("data/a", b"1"), ("data/a", b"2")],
                 [("data/a", b"1"), ("data/A", b"2")],
                 [("data/Caf\u00e9", b"1"), ("data/Cafe\u0301", b"2")],
                 [("Data/a", b"1"), ("data/b", b"2")],
                 [("data/Caf\u00e9/a", b"1"), ("data/Cafe\u0301/b", b"2")],
                 [("pack.mcmeta", metadata_bytes())]]
        for files in cases:
            with self.subTest(files=files):
                self.invalid(pack_bytes(files))

    def test_file_directory_conflicts_and_payload_directories_are_refused(self):
        cases = [[("data", b"file"), ("data/child", b"value")],
                 [("data/child", b"value"), ("data", b"file")],
                 [("data/", b""), ("data", b"file")],
                 [("data/", b"not an empty directory")]]
        for files in cases:
            with self.subTest(files=files):
                self.invalid(pack_bytes(files))

    def test_links_special_nodes_and_inconsistent_directory_modes_fail(self):
        for mode, name in ((stat.S_IFLNK, "data/link"), (stat.S_IFIFO, "data/pipe"),
                           (stat.S_IFCHR, "data/device"), (stat.S_IFDIR, "data/file"),
                           (stat.S_IFREG, "data/directory/")):
            entry = zipfile.ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = (mode | 0o600) << 16
            with self.subTest(mode=mode):
                self.invalid(pack_bytes([(entry, b"")]))
        entry = zipfile.ZipInfo("data/dos-directory")
        entry.create_system = 0
        entry.external_attr = 0x10
        self.invalid(pack_bytes([(entry, b"")]))

    def test_encryption_unknown_flags_and_unsupported_compression_fail(self):
        raw = pack_bytes()
        _, local, central = record_offsets(raw, "pack.mcmeta")
        for flags in (1, 0x40, 0x2000):
            changed = bytearray(raw)
            struct.pack_into("<H", changed, local + 6, flags)
            struct.pack_into("<H", changed, central + 8, flags)
            with self.subTest(flags=flags):
                self.invalid(bytes(changed))
        changed = bytearray(raw)
        struct.pack_into("<H", changed, local + 8, zipfile.ZIP_BZIP2)
        struct.pack_into("<H", changed, central + 10, zipfile.ZIP_BZIP2)
        self.invalid(bytes(changed))

    def test_full_member_crc_is_checked_beyond_metadata(self):
        name = "data/test/function/test.mcfunction"
        raw = pack_bytes([(name, b"# harmless fixture")], method=zipfile.ZIP_STORED)
        _, local, _ = record_offsets(raw, name)
        name_size, extra_size = struct.unpack_from("<2H", raw, local + 26)
        changed = bytearray(raw)
        changed[local + 30 + name_size + extra_size + 3] ^= 1
        self.invalid(bytes(changed))

    def test_forged_smaller_expanded_size_cannot_hide_deflate_output(self):
        name = "data/test/function/test.mcfunction"
        body = b"A" * 128
        raw = pack_bytes([(name, body)])
        _, local, central = record_offsets(raw, name)
        changed = bytearray(raw)
        for offset in (local + 22, central + 24):
            struct.pack_into("<I", changed, offset, 16)
        for offset in (local + 14, central + 16):
            struct.pack_into("<I", changed, offset, zlib.crc32(body[:16]))
        # This deliberately demonstrates the ordinary ZipExtFile truncation
        # which the retained-input validator must not mistake for full proof.
        with zipfile.ZipFile(io.BytesIO(changed)) as archive:
            self.assertEqual(archive.read(name), body[:16])
        self.invalid(bytes(changed))

    def test_truncated_deflate_stream_requires_real_end_of_stream(self):
        name = "data/test/function/test.mcfunction"
        raw = pack_bytes([(name, b"abcdef" * 2000)])
        entry, local, central = record_offsets(raw, name)
        changed = bytearray(raw)
        for offset in (local + 18, central + 20):
            struct.pack_into("<I", changed, offset, entry.compress_size - 1)
        self.invalid(bytes(changed))

    def test_trailing_compressed_data_is_not_another_silent_payload(self):
        raw = pack_bytes()
        entry, local, central = record_offsets(raw, "pack.mcmeta")
        extra = b"unused compressed bytes"
        changed = bytearray(raw[:central] + extra + raw[central:])
        new_central = central + len(extra)
        for offset in (local + 18, new_central + 20):
            struct.pack_into("<I", changed, offset, entry.compress_size + len(extra))
        end = changed.rfind(b"PK\x05\x06")
        struct.pack_into("<I", changed, end + 16, new_central)
        self.invalid(bytes(changed))

    def test_local_name_header_and_central_directory_must_agree(self):
        raw = pack_bytes()
        _, local, _ = record_offsets(raw, "pack.mcmeta")
        changed = bytearray(raw)
        changed[local + 30] = ord("P")
        self.invalid(bytes(changed))
        changed = bytearray(raw)
        struct.pack_into("<H", changed, local + 8, zipfile.ZIP_STORED)
        self.invalid(bytes(changed))

    def test_archive_entry_count_and_directory_limits_precede_zipinfo_allocation(self):
        raw = pack_bytes([("data/file", b"value")])
        for setting, value in (("MAX_ARCHIVE_ENTRIES", 1), ("MAX_DIRECTORY_BYTES", 46),
                               ("MAX_FILE_BYTES", len(raw) - 1)):
            with self.subTest(setting=setting), patch.object(inputs, setting, value), \
                    patch.object(zipfile, "ZipFile", side_effect=AssertionError("Unsafe directory allocation")):
                self.invalid(raw)

    def test_forged_count_and_concatenated_or_trailing_archives_fail(self):
        raw = pack_bytes([("data/file", b"value")])
        changed = bytearray(raw)
        end = changed.rfind(b"PK\x05\x06")
        struct.pack_into("<2H", changed, end + 8, 1, 1)
        with patch.object(zipfile, "ZipFile", side_effect=AssertionError("Count must be checked first")):
            self.invalid(bytes(changed))
        for data in (b"prefix" + raw, raw + b"suffix", raw[:-8], b"", b"not ZIP"):
            with self.subTest(size=len(data)):
                self.invalid(data)

    def test_per_member_and_total_expanded_budgets_fail_before_payload_reads(self):
        raw = pack_bytes([("data/a", b"A" * 200), ("data/b", b"B" * 200)])
        with patch.object(inputs, "MAX_EXPANDED_BYTES", 300), \
                patch.object(inputs, "_member", side_effect=AssertionError("Total must be checked before bodies")):
            self.invalid(raw)
        with patch.object(inputs, "MAX_EXPANDED_BYTES", 100), \
                patch.object(inputs, "_member", side_effect=AssertionError("Member must be checked before bodies")):
            self.invalid(raw)

    def test_large_expansion_ratio_is_bounded_but_small_repetitive_files_work(self):
        small = pack_bytes([("data/a", b"A" * (1024**2))])
        inputs.validate_archive(io.BytesIO(small))
        large = pack_bytes([("data/a", b"A" * (2 * 1024**2))])
        with patch.object(inputs, "_member", side_effect=AssertionError("Ratio must be checked before inflation")):
            self.invalid(large)

    def test_streamed_export_with_data_descriptors_is_supported(self):
        raw = pack_bytes([("data/a", b"# streaming\n" * 1000)], stream=StreamingWriter())
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            self.assertTrue(all(entry.flag_bits & 8 for entry in archive.infolist()))
        inputs.validate_archive(io.BytesIO(raw))

    def test_data_descriptor_crc_and_sizes_must_match_the_central_record(self):
        raw = pack_bytes(stream=StreamingWriter())
        entry, _, _ = record_offsets(raw, "pack.mcmeta")
        start = descriptor_offset(raw, entry)
        self.assertEqual(raw[start:start + 4], b"PK\x07\x08")
        for field, offset in (("crc", 4), ("compressed", 8), ("expanded", 12)):
            changed = bytearray(raw)
            changed[start + offset] ^= 1
            with self.subTest(field=field):
                # Payload and central metadata are intact. The standard reader
                # ignores this contradiction, which must not qualify our ZIP.
                with zipfile.ZipFile(io.BytesIO(changed)) as archive:
                    self.assertEqual(archive.read("pack.mcmeta"), metadata_bytes())
                self.invalid(bytes(changed))

    def test_missing_or_truncated_descriptor_cannot_consume_central_directory(self):
        raw = pack_bytes(stream=StreamingWriter())
        entry, _, central = record_offsets(raw, "pack.mcmeta")
        descriptor = raw[descriptor_offset(raw, entry):central]
        self.assertEqual(len(descriptor), 16)
        for length in (0, 4, 8, 12):
            with self.subTest(length=length):
                self.invalid(replace_single_descriptor(raw, descriptor[:length]))

    def test_unsigned_32_bit_descriptor_is_supported(self):
        raw = pack_bytes(stream=StreamingWriter())
        entry, _, central = record_offsets(raw, "pack.mcmeta")
        descriptor = raw[descriptor_offset(raw, entry):central]
        changed = replace_single_descriptor(raw, descriptor[4:])
        with zipfile.ZipFile(io.BytesIO(changed)) as archive:
            self.assertEqual(archive.read("pack.mcmeta"), metadata_bytes())
        inputs.validate_archive(io.BytesIO(changed))

    def test_descriptor_cannot_overlap_the_next_local_header(self):
        raw = pack_bytes([("data/a", b"# fixture")], stream=StreamingWriter())
        first, _, _ = record_offsets(raw, "pack.mcmeta")
        second, _, second_central = record_offsets(raw, "data/a")
        start = descriptor_offset(raw, first)
        self.assertEqual(start + 16, second.header_offset)
        changed = bytearray(raw)
        struct.pack_into("<I", changed, second_central + 42, start + 12)
        self.invalid(bytes(changed))

    def test_zip64_descriptors_are_not_accepted_as_ordinary_32_bit_records(self):
        raw = pack_bytes(stream=StreamingWriter())
        entry, _, _ = record_offsets(raw, "pack.mcmeta")
        wide = struct.pack("<IQQ", entry.CRC, entry.compress_size, entry.file_size)
        for descriptor in (wide, b"PK\x07\x08" + wide):
            with self.subTest(size=len(descriptor)):
                self.invalid(replace_single_descriptor(raw, descriptor))

    def test_zip64_required_headers_are_rejected_even_for_a_small_payload(self):
        stream = StreamingWriter()
        with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            with archive.open("pack.mcmeta", "w", force_zip64=True) as target:
                target.write(metadata_bytes())
        self.invalid(stream.getvalue())
        raw = pack_bytes(stream=StreamingWriter())
        _, local, central = record_offsets(raw, "pack.mcmeta")
        changed = bytearray(raw)
        struct.pack_into("<H", changed, local + 4, 45)
        struct.pack_into("<H", changed, central + 6, 45)
        self.invalid(bytes(changed))

    def test_large_archive_is_streamed_without_retaining_nonmetadata_bodies(self):
        class Meter(io.BytesIO):
            def __init__(self, raw):
                super().__init__(raw)
                self.maximum = 0

            def read(self, amount=-1):
                raw = super().read(amount)
                self.maximum = max(self.maximum, len(raw))
                return raw
        raw = pack_bytes([("data/a", b"# large fixture\n" * 400000)], method=zipfile.ZIP_STORED)
        self.assertGreater(len(raw), 4 * 1024**2)
        stream = Meter(raw)
        inputs.validate_archive(stream)
        self.assertLessEqual(stream.maximum, inputs.MAX_DIRECTORY_BYTES)
        self.assertLess(stream.maximum, len(raw) // 2)

    def test_cancellation_propagates_and_restores_stream_position(self):
        stream = io.BytesIO(pack_bytes([("data/a", b"# fixture")]))
        stream.seek(5)
        with patch.object(lifecycle, "check", side_effect=lifecycle.OperationCancelled("cancelled")), \
                self.assertRaises(lifecycle.OperationCancelled):
            inputs.validate_archive(stream)
        self.assertEqual(stream.tell(), 5)
        self.assertFalse(stream.closed)


if __name__ == "__main__":
    unittest.main()
