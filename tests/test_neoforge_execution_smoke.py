"""The native acceptance must fail rather than misreport unavailable evidence."""

import contextlib
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools import smoke_neoforge_execution as smoke


class NeoForgeSmokeEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_missing_jdk_is_a_failed_report_without_download_or_skip(self):
        output = self.root / "report.json"
        with patch.object(smoke, "_upstream") as download, contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(smoke.verify(None, output, self.root / "cache"))
        download.assert_not_called()
        report = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["failure"]["phase"], "jdk")
        self.assertEqual(report["checks"], [])
        self.assertNotIn("skipped", report)

    def test_equal_length_corrupt_artifact_cache_cannot_be_used_or_silently_replaced(self):
        raw = b"reviewed bytes"
        entry = {"path": "test/library/1/library-1.jar", "url": smoke.ORIGIN + "test/library/1/library-1.jar",
                 "size": len(raw), "sha1": hashlib.sha1(raw, usedforsecurity=False).hexdigest(),
                 "sha256": hashlib.sha256(raw).hexdigest()}
        cached = self.root / entry["sha256"]
        cached.write_bytes(b"x" * len(raw))
        with patch.object(smoke, "urlopen") as network, self.assertRaisesRegex(ValueError, "hashes"):
            smoke._fetch(entry, self.root, self.root / "bundle")
        network.assert_not_called()
        self.assertEqual(cached.read_bytes(), b"x" * len(raw))

    def test_pinned_artifact_requires_both_recorded_hashes(self):
        path = self.root / "input.jar"
        path.write_bytes(b"owned fixture")
        entry = {"path": "input.jar", "size": path.stat().st_size,
                 "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "sha1": "0" * 40}
        with self.assertRaisesRegex(ValueError, "hashes"):
            smoke._verified_bytes(path, entry)

    def test_file_and_union_origins_resolve_the_same_physical_jar(self):
        path = self.root / "library with пробел.jar"
        path.write_bytes(b"owned fixture")
        uri = path.as_uri()
        self.assertEqual(smoke._file_uri(uri), path)
        union = "union:" + uri.removeprefix("file:") + "%23123!/"
        self.assertEqual(smoke._jar_uri(union), path)
        self.assertEqual(smoke._jar_uri(union + smoke.RESOURCE, member=smoke.RESOURCE), path)
        with self.assertRaisesRegex(ValueError, "member"):
            smoke._jar_uri(union + "another/resource.txt", member=smoke.RESOURCE)
        with self.assertRaises(ValueError):
            smoke._jar_uri(union + smoke.RESOURCE)

    def test_remote_or_ambiguous_origin_is_not_evidence_of_a_private_jar(self):
        path = self.root / "input.jar"
        path.touch()
        for uri in ("https://example.invalid/input.jar", "file://remote/input.jar",
                    path.as_uri() + "?redirect", path.as_uri() + "#fragment",
                    "union:" + path.as_uri().removeprefix("file:") + "!/",
                    "union:" + path.as_uri().removeprefix("file:") + "%23unknown!/"):
            with self.subTest(uri=uri), self.assertRaises(ValueError):
                smoke._jar_uri(uri)

    def test_matching_resource_bytes_from_a_different_jar_are_rejected(self):
        private = {}
        for index, source in enumerate((smoke.BOOTSTRAP, smoke.SECURE_JAR, smoke.BOOT, smoke.PAYLOAD, smoke.NASHORN)):
            path = self.root / (str(index) + ".jar")
            path.touch()
            private[source] = str(path)
        foreign = self.root / "foreign.jar"
        foreign.touch()
        directory = self.root / "l"
        directory.mkdir()
        result = {"classValue": smoke.ORIGINAL, "resourceValue": smoke.ORIGINAL + "\n",
                  "resourceSha256": hashlib.sha256((smoke.ORIGINAL + "\n").encode()).hexdigest(),
                  "classLoader": "MC-BOOTSTRAP", "libraryDirectory": str(directory)}
        for field, source in (("bootstrapOrigin", smoke.BOOTSTRAP), ("secureJarOrigin", smoke.SECURE_JAR),
                              ("serviceOrigin", smoke.BOOT), ("payloadOrigin", smoke.PAYLOAD),
                              ("payloadModuleLocation", smoke.PAYLOAD), ("nashornOrigin", smoke.NASHORN)):
            result[field] = Path(private[source]).as_uri()
        result["resourceOrigin"] = "union:" + foreign.as_uri().removeprefix("file:") + "%231!/" + smoke.RESOURCE
        receipt = {"private": private, "libraryDirectory": str(directory)}
        with patch.object(smoke, "_wait"), patch.object(smoke, "_json", return_value=result), self.assertRaisesRegex(ValueError, "SecureJarHandler"):
            smoke._read_result(self.root, receipt)


if __name__ == "__main__":
    unittest.main()
