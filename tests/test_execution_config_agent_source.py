"""The shipped startup agent must remain attributable to its owned source."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import warnings
from zipfile import ZipFile, ZipInfo

from tools import build_execution_config_agent as builder
from tools import verify_execution_config_agent_source as verifier


class ExecutionConfigAgentSourceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.bundled, self.rebuilt = self.root / "bundled.jar", self.root / "rebuilt.jar"
        self.metadata = self.root / "metadata.json"
        self.members = {"blockharbor/execution/Agent.class": b"\xca\xfe\xba\xbe\0\0\0\x41owned fixture",
                        "META-INF/MANIFEST.MF": builder.MANIFEST}
        self.write(self.bundled, self.members)
        self.write(self.rebuilt, self.members)

    def write(self, path, members, *, timestamp=(1980, 1, 1, 0, 0, 0)):
        with ZipFile(path, "w") as archive:
            for name, data in sorted(members.items()):
                info = ZipInfo(name, timestamp)
                info.filename = info.orig_filename = name
                archive.writestr(info, data)

    def compare(self):
        return verifier.compare_artifacts(self.bundled, self.rebuilt)

    def test_identical_members_and_archive_bytes_pass(self):
        self.assertEqual(self.compare(), {"comparedMembers": sorted(self.members), "byteForByte": True})

    def test_changed_class_manifest_and_added_resource_fail(self):
        for name in (*self.members, "extra.class"):
            with self.subTest(name=name):
                self.write(self.bundled, {**self.members, name: b"not the source build"})
                with self.assertRaisesRegex(ValueError, "differs from source"):
                    self.compare()

    def test_missing_member_is_not_excused(self):
        self.write(self.bundled, {"META-INF/MANIFEST.MF": builder.MANIFEST})
        with self.assertRaisesRegex(ValueError, "missing"):
            self.compare()

    def test_changed_zip_metadata_breaks_reproducibility(self):
        self.write(self.bundled, self.members, timestamp=(2000, 1, 1, 0, 0, 0))
        with self.assertRaisesRegex(ValueError, "byte-for-byte"):
            self.compare()

    def test_duplicate_member_or_case_alias_is_rejected(self):
        for name in ("META-INF/MANIFEST.MF", "meta-inf/manifest.mf"):
            with self.subTest(name=name):
                self.write(self.bundled, self.members)
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", UserWarning)
                    with ZipFile(self.bundled, "a") as archive:
                        archive.writestr(name, b"hidden manifest")
                with self.assertRaisesRegex(ValueError, "duplicate"):
                    self.compare()

    def test_unexpected_member_paths_and_oversize_archives_are_rejected(self):
        for name in ("../escape.class", "/absolute.class", "bad\\member", "directory/"):
            with self.subTest(name=name):
                self.write(self.bundled, {**self.members, name: b"unexpected"})
                with self.assertRaisesRegex(ValueError, "Unexpected"):
                    self.compare()
        self.write(self.bundled, self.members)
        with patch.object(verifier, "MAX_ARCHIVE", 16):
            with self.assertRaisesRegex(ValueError, "Invalid"):
                self.compare()

    def test_execution_classes_and_startup_only_manifest_are_required(self):
        for members, message in (({"META-INF/MANIFEST.MF": builder.MANIFEST}, "Java 21"),
                                 ({**self.members, "blockharbor/execution/Agent.class": b"not bytecode"}, "Java 21"),
                                 ({**self.members, "META-INF/MANIFEST.MF": b"Agent-Class: late.attach\r\n"}, "startup-only")):
            with self.subTest(message=message):
                self.write(self.bundled, members)
                self.write(self.rebuilt, members)
                with self.assertRaisesRegex(ValueError, message):
                    self.compare()

    def test_metadata_duplicate_keys_and_non_object_are_rejected(self):
        for text in ('{"sha256":"one","sha256":"two"}', '{"sourceSha256":{"source":"one","source":"two"}}', '[]'):
            with self.subTest(text=text):
                self.metadata.write_text(text, encoding="utf-8")
                with self.assertRaises(ValueError):
                    verifier.read_metadata(self.metadata)

    def test_metadata_mismatch_stops_before_contract_and_report(self):
        expected = {"format": builder.FORMAT, "sourceSha256": {"owned.java": "expected"}}
        self.metadata.write_text(json.dumps({**expected, "extra": True}), encoding="utf-8")
        output = self.root / "report.json"
        with patch.object(builder, "build", return_value=expected), \
                patch.object(verifier, "compare_artifacts", return_value={}), \
                patch.object(builder, "contract_test") as contract:
            with self.assertRaisesRegex(ValueError, "metadata differs"):
                verifier.verify("unused-java", output, bundled=self.bundled, metadata=self.metadata)
            contract.assert_not_called()
        self.assertFalse(output.exists())

    def test_native_read_guard_evidence_is_platform_specific_and_complete(self):
        self.assertEqual(builder._contract_result(
            "PASS: 91 owned config-agent contracts; nativeWindowsReadGuard=passed; nativeWindowsPublication=passed\n", windows=True),
            {"checks": 91, "nativeWindowsReadGuard": "passed", "nativeWindowsPublication": "passed"})
        self.assertEqual(builder._contract_result(
            "PASS: 81 owned config-agent contracts; nativeWindowsReadGuard=not-applicable; nativeWindowsPublication=not-applicable\n", windows=False),
            {"checks": 81, "nativeWindowsReadGuard": "not-applicable", "nativeWindowsPublication": "not-applicable"})

    def test_missing_native_guard_or_stale_contract_count_is_rejected(self):
        for text, windows in (("PASS: 21 owned config-agent contracts\n", True),
                              ("PASS: 80 owned config-agent contracts; nativeWindowsReadGuard=not-applicable\n", True),
                              ("PASS: 75 owned config-agent contracts; nativeWindowsReadGuard=not-applicable\n", True),
                              ("PASS: 79 owned config-agent contracts; nativeWindowsReadGuard=passed\n", True),
                              ("PASS: 80 owned config-agent contracts; nativeWindowsReadGuard=passed\n", False),
                              ("PASS: 91 owned config-agent contracts; nativeWindowsReadGuard=passed; nativeWindowsPublication=not-applicable\n", True),
                              ("PASS: 91 owned config-agent contracts; nativeWindowsReadGuard=passed; nativeWindowsPublication=true\n", True),
                              ("PASS: 91 owned config-agent contracts; nativeWindowsReadGuard=passed; nativeWindowsPublication=passed\n", False),
                              ("PASS: 81 owned config-agent contracts; nativeWindowsReadGuard=not-applicable; nativeWindowsPublication=passed\n", False)):
            with self.subTest(text=text, windows=windows):
                with self.assertRaisesRegex(ValueError, "native config-agent guard/publication evidence"):
                    builder._contract_result(text, windows=windows)


if __name__ == "__main__":
    unittest.main()
