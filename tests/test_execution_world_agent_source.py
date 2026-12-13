"""The owned observer JAR, metadata and contract evidence must match its source."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import warnings
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

from tools import build_execution_world_agent as builder
from tools import verify_execution_world_agent_source as verifier


class ExecutionWorldAgentSourceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.bundled, self.rebuilt = self.root / "bundled.jar", self.root / "rebuilt.jar"
        self.metadata = self.root / "metadata.json"
        # Deliberately non-executable archive fixtures exercise the verifier's
        # comparison contract. The separate real-JVM harness compiles owned Java.
        self.members = {"blockharbor/execution/world/OwnedFixture.class": b"\xca\xfe\xba\xbe\0\0\0\x41owned archive fixture",
                        "META-INF/MANIFEST.MF": builder.MANIFEST}
        self.write(self.bundled, self.members)
        self.write(self.rebuilt, self.members)

    def write(self, path, members, *, timestamp=(1980, 1, 1, 0, 0, 0), compression=ZIP_STORED):
        with ZipFile(path, "w") as archive:
            for name, data in sorted(members.items()):
                info = ZipInfo(name, timestamp)
                info.filename = info.orig_filename = name
                info.compress_type = compression
                archive.writestr(info, data)

    def compare(self):
        return verifier.compare_artifacts(self.bundled, self.rebuilt)

    def test_identical_members_and_archive_bytes_pass(self):
        self.assertEqual(self.compare(), {"comparedMembers": sorted(self.members), "byteForByte": True})

    def test_changed_class_manifest_and_added_resource_fail(self):
        for name in (*self.members, "unknown.class"):
            with self.subTest(name=name):
                self.write(self.bundled, {**self.members, name: b"not the owned source build"})
                with self.assertRaisesRegex(ValueError, "differs from source"):
                    self.compare()

    def test_missing_member_is_not_excused(self):
        self.write(self.bundled, {"META-INF/MANIFEST.MF": builder.MANIFEST})
        with self.assertRaisesRegex(ValueError, "missing"):
            self.compare()

    def test_changed_zip_metadata_or_compression_breaks_byte_reproducibility(self):
        for options in ({"timestamp": (2000, 1, 1, 0, 0, 0)}, {"compression": ZIP_DEFLATED}):
            with self.subTest(options=options):
                self.write(self.bundled, self.members, **options)
                with self.assertRaisesRegex(ValueError, "byte-for-byte"):
                    self.compare()

    def test_duplicate_member_or_case_alias_is_rejected(self):
        for name in ("META-INF/MANIFEST.MF", "meta-inf/manifest.mf"):
            with self.subTest(name=name):
                self.write(self.bundled, self.members)
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", UserWarning)
                    with ZipFile(self.bundled, "a") as archive:
                        archive.writestr(name, b"hidden alternate manifest")
                with self.assertRaisesRegex(ValueError, "duplicate"):
                    self.compare()

    def test_noncanonical_member_paths_are_rejected(self):
        for name in ("../escape.class", "/absolute.class", "bad\\member", "directory/", "a//b.class",
                     "a/./b.class", "C:stream.class", "bad\nmember.class"):
            with self.subTest(name=name):
                self.write(self.bundled, {**self.members, name: b"unexpected"})
                with self.assertRaisesRegex(ValueError, "Unexpected"):
                    self.compare()

    def test_archive_byte_and_member_counts_are_bounded(self):
        with patch.object(verifier, "MAX_ARCHIVE", 16):
            with self.assertRaisesRegex(ValueError, "Invalid"):
                self.compare()
        self.write(self.bundled, {f"owned/{index}.class": b"" for index in range(verifier.MAX_MEMBERS + 1)})
        with self.assertRaisesRegex(ValueError, "size"):
            self.compare()
        self.bundled.write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "Invalid"):
            self.compare()

    def test_actual_bundled_observer_fits_its_reviewed_finite_member_bound(self):
        # Exercise the actual CI archive reader, not only the builder or a
        # two-member mock. The /5 constant-control projection adds five
        # reviewed records/helpers; this bound is exact for the owned build.
        members = verifier.archive_members(builder.ARTIFACT)
        self.assertEqual(len(members), 99)
        self.assertEqual(sum(name.endswith(".class") for name in members), 97)
        self.assertEqual({name for name in members if not name.endswith(".class")},
                         {"META-INF/MANIFEST.MF", "META-INF/LICENSE"})
        self.assertEqual(verifier.MAX_MEMBERS, 99)
        self.assertLessEqual(sum(map(len, members.values())), verifier.MAX_ARCHIVE)
        self.bundled.write_bytes(builder.ARTIFACT.read_bytes())
        with ZipFile(self.bundled, "a") as archive:
            archive.writestr("unexpected-extra-resource", b"extra")
        with self.assertRaisesRegex(ValueError, "size"):
            verifier.archive_members(self.bundled)

    def test_missing_classes_wrong_java_version_and_late_attach_manifest_are_rejected(self):
        name = "blockharbor/execution/world/OwnedFixture.class"
        for members, message in (({"META-INF/MANIFEST.MF": builder.MANIFEST}, "Java 21"),
                                 ({**self.members, name: b"not bytecode"}, "Java 21"),
                                 ({**self.members, name: b"\xca\xfe\xba\xbe\0\0\0\x40wrong Java version"}, "Java 21"),
                                 ({**self.members, "META-INF/MANIFEST.MF": b"Agent-Class: late.attach\r\n"}, "startup-only")):
            with self.subTest(message=message):
                self.write(self.bundled, members)
                self.write(self.rebuilt, members)
                with self.assertRaisesRegex(ValueError, message):
                    self.compare()

    def test_metadata_duplicate_keys_and_non_object_are_rejected(self):
        for text in ('{"sha256":"one","sha256":"two"}', '{"sourceSha256":{"source":"one","source":"two"}}',
                     '[]', 'null', '"not metadata"'):
            with self.subTest(text=text):
                self.metadata.write_text(text, encoding="utf-8")
                with self.assertRaises(ValueError):
                    verifier.read_metadata(self.metadata)

    def test_metadata_empty_oversize_and_invalid_utf8_are_rejected(self):
        for raw in (b"", b" " * (verifier.MAX_METADATA + 1), b"\xff"):
            with self.subTest(length=len(raw)):
                self.metadata.write_bytes(raw)
                with self.assertRaises((ValueError, UnicodeError)):
                    verifier.read_metadata(self.metadata)

    def test_metadata_mismatch_stops_before_contract_and_success_report(self):
        expected = {"format": builder.FORMAT, "sourceSha256": {"owned.java": "expected"}}
        self.metadata.write_text(json.dumps({**expected, "unknown": True}), encoding="utf-8")
        output = self.root / "report.json"
        with patch.object(builder, "build", return_value=expected), \
                patch.object(verifier, "compare_artifacts", return_value={}), \
                patch.object(builder, "contract_test") as contract:
            with self.assertRaisesRegex(ValueError, "metadata differs"):
                verifier.verify("unused-java", output, bundled=self.bundled, metadata=self.metadata)
            contract.assert_not_called()
        self.assertFalse(output.exists())

    def test_failed_owned_contract_cannot_write_success_evidence(self):
        expected = {"format": builder.FORMAT, "sourceSha256": {"owned.java": "expected"}}
        self.metadata.write_text(json.dumps(expected), encoding="utf-8")
        output = self.root / "report.json"
        with patch.object(builder, "build", return_value=expected), \
                patch.object(verifier, "compare_artifacts", return_value={}), \
                patch.object(builder, "contract_test", side_effect=RuntimeError("owned contract failed")), \
                patch.object(subprocess, "run") as compiler:
            with self.assertRaisesRegex(RuntimeError, "owned contract failed"):
                verifier.verify("unused-java", output, bundled=self.bundled, metadata=self.metadata)
            compiler.assert_not_called()
        self.assertFalse(output.exists())

    def test_verified_report_keeps_source_commit_hashes_and_actual_contract_details(self):
        expected = {"format": builder.FORMAT, "sourceSha256": {"owned.java": "expected"},
                    "sha256": "1" * 64, "sha512": "2" * 128}
        self.metadata.write_text(json.dumps(expected), encoding="utf-8")
        output = self.root / "report.json"
        details = {"checks": 1000, "nativeWindowsReadGuard": "not-applicable"}
        with patch.object(builder, "build", return_value=expected), \
                patch.object(verifier, "compare_artifacts", return_value={"byteForByte": True, "comparedMembers": sorted(self.members)}), \
                patch.object(builder, "contract_test", return_value=details), \
                patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "owned JDK fixture")), \
                patch("builtins.print"), \
                patch.dict(os.environ, {"GITHUB_SHA": "a" * 40}):
            report = verifier.verify("unused-java", output, bundled=self.bundled, metadata=self.metadata)
        self.assertEqual(report, json.loads(output.read_text(encoding="utf-8")))
        self.assertEqual(report["sourceCommit"], "a" * 40)
        self.assertEqual(report["agentSha256"], expected["sha256"])
        self.assertEqual(report["agentSha512"], expected["sha512"])
        self.assertEqual(report["jvmContractDetails"], details)

    def test_contract_output_requires_explicit_matching_platform_guard_evidence(self):
        for windows, status, count in ((True, "passed", 961), (False, "not-applicable", 956)):
            text = f"PASS: {count} owned world-observer contracts; nativeWindowsReadGuard=" + status + "\n"
            self.assertEqual(builder._contract_result(text, windows=windows),
                             {"checks": count, "nativeWindowsReadGuard": status})

    def test_missing_guard_stale_count_wrong_platform_or_extra_output_cannot_pass(self):
        for text, windows in (("PASS: 1000 owned world-observer contracts\n", True),
                              ("PASS: 1000 owned world-observer contracts; nativeWindowsReadGuard=not-applicable\n", True),
                              ("PASS: 1000 owned world-observer contracts; nativeWindowsReadGuard=passed\n", False),
                              ("PASS: 0 owned world-observer contracts; nativeWindowsReadGuard=passed\n", True),
                              ("PASS: 29 owned world-observer contracts; nativeWindowsReadGuard=not-applicable\n", False),
                              ("PASS: 627 owned world-observer contracts; nativeWindowsReadGuard=not-applicable\n", False),
                              ("PASS: 632 owned world-observer contracts; nativeWindowsReadGuard=passed\n", True),
                              ("PASS: 775 owned world-observer contracts; nativeWindowsReadGuard=not-applicable\n", False),
                              ("PASS: 780 owned world-observer contracts; nativeWindowsReadGuard=passed\n", True),
                              ("PASS: 955 owned world-observer contracts; nativeWindowsReadGuard=not-applicable\n", False),
                              ("PASS: 960 owned world-observer contracts; nativeWindowsReadGuard=passed\n", True),
                              ("warning\nPASS: 1000 owned world-observer contracts; nativeWindowsReadGuard=passed\n", True)):
            with self.subTest(text=text, windows=windows):
                with self.assertRaises(ValueError):
                    builder._contract_result(text, windows=windows)

    def test_source_hash_inventory_includes_every_owned_production_source_and_builder(self):
        expected = {path.relative_to(builder.ROOT).as_posix()
                    for path in (builder.ROOT / "java/execution_world_agent/src").rglob("*.java")}
        expected.add("tools/build_execution_world_agent.py")
        if (builder.ROOT / "LICENSE").is_file():
            expected.add("LICENSE")
        self.assertEqual(set(builder.source_hashes()), expected)
        self.assertFalse(any("/test/" in name for name in expected))


if __name__ == "__main__":
    unittest.main()
