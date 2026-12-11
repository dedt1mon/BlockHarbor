"""Reject incomplete discovery evidence and byte-translation regression fixtures."""

import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from tools import verify_execution_datapack_discovery as discovery


class DatapackDiscoveryEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_strict_order_descriptor_and_markers_survive_windows_text_translation(self):
        source = self.root / "owned-input.bin"
        source.write_bytes(b"non-executable fixture bytes")
        names = {*discovery.BOOT_NAMES, *discovery.GAME_NAMES,
                 discovery.consumer.UNIVERSAL, discovery.consumer.SRG, discovery.consumer.EXTRA,
                 discovery.consumer.PATCHED, discovery.consumer.PAXI, discovery.consumer.YUNG}
        upstream = {"paths": dict.fromkeys(names, source)}
        fixtures = {"probe": source, "service": source}
        instance = self.root / "instance"
        instance.mkdir()

        def windows_write_text(path, data, encoding=None, errors=None, newline=None):
            with path.open("w", encoding=encoding, errors=errors, newline="\r\n" if newline is None else newline) as stream:
                return stream.write(data)

        with patch.object(Path, "write_text", windows_write_text):
            control = self.root / "control.txt"
            control.write_text("control\n", encoding="ascii")
            self.assertEqual(control.read_bytes(), b"control\r\n")
            prepared = discovery._prepare(self.root / "work", upstream, source, fixtures, instance, 0)
        descriptor = prepared["config"].read_bytes()
        self.assertNotIn(b"\r", descriptor)
        self.assertTrue(descriptor.startswith(b"BlockHarborExecutionDatapacks/2\nrun="))
        self.assertEqual(json.loads(prepared["order"].read_bytes()), {"loadOrder": ["beta.zip", "alpha.zip"]})
        self.assertEqual((prepared["root"] / "expected-order.txt").read_bytes(), b"beta.zip\nalpha.zip\n")
        for path, name in zip(prepared["packs"], discovery.PACK_NAMES):
            with zipfile.ZipFile(path) as archive:
                member = archive.read(discovery.MEMBER)
            self.assertEqual((prepared["root"] / ("expected-" + name[:-4] + ".txt")).read_bytes(), member)
            self.assertNotIn(b"\r", member)

    def test_report_cannot_pass_using_only_success_and_expected_counts(self):
        partial = {"status": "passed", "repositoryLoads": 4, "resourceReads": 12,
                   "selectedOrder": ["beta.zip", "alpha.zip"], "winnerPack": "alpha.zip"}
        with self.assertRaisesRegex(AssertionError, "exact required"):
            discovery._result(partial, ["beta.zip", "alpha.zip"])

    def test_startup_negative_requires_exact_reason_and_no_probe_entry(self):
        prepared = {"root": self.root, "result": self.root / "result.json"}
        with patch.object(discovery, "_command", return_value=["owned-command"]):
            for reason, marker in (("TARGET", False), ("BOOTSTRAP", True)):
                with self.subTest(reason=reason, marker=marker):
                    entered = self.root / "probe-entered"
                    entered.unlink(missing_ok=True)
                    if marker:
                        entered.write_bytes(b"entered")
                    result = subprocess.CompletedProcess([], 88, "", "BlockHarbor datapack route refused (" + reason + ").\n")
                    with patch.object(discovery.subprocess, "run", return_value=result):
                        with self.assertRaisesRegex(AssertionError, "before the genuine"):
                            discovery._negative(None, self.root, prepared, None, self.root / "report.json", "owned-negative")

    def test_duplicate_dependency_basename_cannot_choose_arbitrary_origin(self):
        first = discovery.BOOT_NAMES[0]
        upstream = {"paths": {first: self.root / "first", "foreign/" + first: self.root / "second"}}
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            discovery._paths(upstream)


if __name__ == "__main__":
    unittest.main()
