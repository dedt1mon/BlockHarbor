"""Bound untrusted ZIP metadata before the standard library creates ZipInfo."""

import io
import struct
import unittest
import warnings
import zipfile
from unittest.mock import patch

from launcher import modfiles, store


def make_zip(entries=(("pack.mcmeta", b"{}"),), *, comment=b"", prefix=b"", zip64=False):
    stream = io.BytesIO()
    stream.write(prefix)
    with warnings.catch_warnings(), patch.object(zipfile, "ZIP_FILECOUNT_LIMIT", 0 if zip64 else 65535):
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(stream, "w") as archive:
            for name, contents in entries:
                archive.writestr(name, contents)
            archive.comment = comment
    return stream.getvalue()


def end_record(raw):
    return raw.rfind(b"PK\x05\x06")


def changed(raw, at, format, *values):
    result = bytearray(raw)
    struct.pack_into(format, result, at, *values)
    return bytes(result)


class ZipPreflightTests(unittest.TestCase):
    def reject_before_zipfile(self, raw, *, max_entries=20, max_directory_size=65536, allow_zip64=True):
        with patch.object(modfiles.zipfile, "ZipFile", side_effect=AssertionError("allocated ZipInfo")) as constructor:
            with self.assertRaises(zipfile.BadZipFile):
                with modfiles.metadata_zip(io.BytesIO(raw), max_entries=max_entries,
                                           max_directory_size=max_directory_size, allow_zip64=allow_zip64):
                    self.fail("malformed metadata was accepted")
            constructor.assert_not_called()

    def test_forged_count_and_duplicate_names_rejected_before_allocation(self):
        duplicate = make_zip([("pack.mcmeta", b"{}") for _ in range(3)])
        for raw in (duplicate, changed(duplicate, end_record(duplicate) + 8, "<HH", 1, 1)):
            with self.subTest(claimed=struct.unpack_from("<H", raw, end_record(raw) + 10)[0]):
                self.reject_before_zipfile(raw)

        distinct = make_zip([(f"assets/{index}", b"") for index in range(3)])
        for count in (0, 1, 2, 4, 65535):
            with self.subTest(count=count):
                self.reject_before_zipfile(changed(distinct, end_record(distinct) + 8, "<HH", count, count))

    def test_actual_count_and_directory_bytes_enforce_inclusive_budgets(self):
        raw = make_zip([("pack.mcmeta", b"{}"), ("assets/one", b"one"), ("assets/two", b"two")])
        size = struct.unpack_from("<I", raw, end_record(raw) + 12)[0]
        with modfiles.metadata_zip(io.BytesIO(raw), max_entries=3, max_directory_size=size) as archive:
            self.assertEqual(len(archive.infolist()), 3)
            self.assertEqual(archive.read("assets/two"), b"two")
        self.reject_before_zipfile(raw, max_entries=2)
        self.reject_before_zipfile(raw, max_directory_size=size - 1)
        self.reject_before_zipfile(changed(raw, end_record(raw) + 12, "<I", 1024**3))

    def test_truncated_records_extra_fields_and_multiple_disks_are_rejected(self):
        raw = make_zip()
        end = end_record(raw)
        central = struct.unpack_from("<I", raw, end + 16)[0]
        cases = {
            "truncated end": raw[:-1],
            "trailing bytes": raw + b"unexpected",
            "incomplete header": changed(raw, end + 12, "<I", 45),
            "oversized name": changed(raw, central + 28, "<H", 65535),
            "oversized extra": changed(raw, central + 30, "<H", 65535),
            "oversized comment": changed(raw, central + 32, "<H", 65535),
            "EOCD disk": changed(raw, end + 4, "<H", 1),
            "entry disk": changed(raw, central + 34, "<H", 1),
            "bad directory offset": changed(raw, end + 16, "<I", central + 1),
        }
        for label, value in cases.items():
            with self.subTest(label=label):
                self.reject_before_zipfile(value)

    def test_comments_and_prefixes_cannot_redirect_zipfile_to_another_directory(self):
        for zip64 in (False, True):
            for prefix in (b"", b"checked prefix\n"):
                with self.subTest(zip64=zip64, prefix=prefix):
                    raw = make_zip(comment=b"archive comment", prefix=prefix, zip64=zip64)
                    with modfiles.metadata_zip(io.BytesIO(raw), allow_zip64=True) as archive:
                        self.assertEqual(archive.read("pack.mcmeta"), b"{}")
                    # A concatenated archive has relative offsets. Reject it,
                    # rather than relying on ZipFile's inferred prefix length.
                    self.reject_before_zipfile(b"unchecked prefix\n" + raw)

        commented = make_zip(comment=b"ordinary comment")
        self.reject_before_zipfile(changed(commented, end_record(commented) + 20, "<H", 1))
        self.reject_before_zipfile(make_zip(comment=b"comment PK\x05\x06 trailing"))
        # Also cover ZipFile's no-comment fast path when a fake empty EOCD is
        # embedded at the very end of a real archive comment.
        self.reject_before_zipfile(make_zip(comment=b"comment " + b"PK\x05\x06" + bytes(18)))

    def test_zip64_supported_for_addons_but_not_small_advisory_readers(self):
        raw = make_zip(zip64=True)
        self.assertIn(b"PK\x06\x06", raw)
        self.reject_before_zipfile(raw, allow_zip64=False)
        with modfiles.metadata_zip(io.BytesIO(raw), allow_zip64=True) as archive:
            self.assertEqual(archive.read("pack.mcmeta"), b"{}")
        store.verify_pack(io.BytesIO(raw), "resourcepacks", "fabric")

    def test_zip64_records_and_locator_must_agree_before_allocation(self):
        raw = make_zip(zip64=True)
        end, record, locator = end_record(raw), raw.rfind(b"PK\x06\x06"), raw.rfind(b"PK\x06\x07")
        cases = {
            "locator offset": changed(raw, locator + 8, "<Q", record - 1),
            "locator disk": changed(raw, locator + 4, "<I", 1),
            "locator disks": changed(raw, locator + 16, "<I", 2),
            "extended record": changed(raw, record + 4, "<Q", 45),
            "record disk": changed(raw, record + 16, "<I", 1),
            "record counts": changed(raw, record + 24, "<Q", 2),
            "classic counts": changed(raw, end + 8, "<HH", 2, 2),
            "classic size": changed(raw, end + 12, "<I", 1),
            "classic offset": changed(raw, end + 16, "<I", 1),
            "record offset": changed(raw, record + 48, "<Q", 1),
        }
        for label, value in cases.items():
            with self.subTest(label=label):
                self.reject_before_zipfile(value)
        # A large 64-bit claim must be bounded without allocating its bytes.
        count_bomb = changed(raw, record + 24, "<QQ", 2**40, 2**40)
        count_bomb = changed(count_bomb, end + 8, "<HH", 65535, 65535)
        self.reject_before_zipfile(count_bomb)
        size_bomb = changed(raw, record + 40, "<Q", 2**40)
        size_bomb = changed(size_bomb, end + 12, "<I", 0xFFFFFFFF)
        self.reject_before_zipfile(size_bomb)

    def test_missing_zip64_locator_and_bad_utf8_or_nul_names_rejected(self):
        raw = make_zip()
        end = end_record(raw)
        central = struct.unpack_from("<I", raw, end + 16)[0]
        for field in (12, 16):
            self.reject_before_zipfile(changed(raw, end + field, "<I", 0xFFFFFFFF))
        nul = bytearray(raw)
        nul[central + 46] = 0
        self.reject_before_zipfile(nul)
        invalid_utf8 = bytearray(changed(raw, central + 8, "<H", 0x800))
        invalid_utf8[central + 46] = 0xFF
        self.reject_before_zipfile(invalid_utf8)

    def test_resourcepack_keeps_65535_classic_entries_above_advisory_budget(self):
        # Exactly 65535 is a valid classic ZIP count; only larger counts need
        # ZIP64. Empty entries keep this real boundary regression about 6 MiB.
        raw = make_zip([(f"assets/{index}", b"") for index in range(65534)] + [("pack.mcmeta", b"{}")])
        self.assertNotIn(b"PK\x06\x06", raw)
        self.assertEqual(struct.unpack_from("<H", raw, end_record(raw) + 10)[0], 65535)
        self.reject_before_zipfile(raw, max_entries=32768, max_directory_size=16 * 1024**2)
        store.verify_pack(io.BytesIO(raw), "resourcepacks", "fabric")

    def test_store_rejects_forged_count_duplicates_and_limits_before_zipfile(self):
        raw = make_zip([("pack.mcmeta", b"{}") for _ in range(3)])
        forged = changed(raw, end_record(raw) + 8, "<HH", 1, 1)
        for value in (raw, forged):
            with self.subTest(forged=value == forged), patch.object(modfiles.zipfile, "ZipFile") as constructor:
                with self.assertRaisesRegex(ValueError, "ZIP/JAR"):
                    store.verify_pack(io.BytesIO(value), "resourcepacks", "fabric")
                constructor.assert_not_called()
        distinct = make_zip([("pack.mcmeta", b"{}"), ("assets/texture", b"texture")])
        with patch.object(store, "MAX_ADDON_ENTRIES", 1), patch.object(modfiles.zipfile, "ZipFile") as constructor:
            with self.assertRaisesRegex(ValueError, "ZIP/JAR"):
                store.verify_pack(io.BytesIO(distinct), "resourcepacks", "fabric")
            constructor.assert_not_called()


if __name__ == "__main__":
    unittest.main()
