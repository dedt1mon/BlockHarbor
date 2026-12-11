"""Evidence attribution and owned-helper cleanup, without game/Java simulation claims."""

import json
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from tools import verify_execution_datapack_consumer as consumer


class DatapackConsumerEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_descriptor_and_marker_preserve_exact_bytes_under_windows_newline_translation(self):
        source = self.root / "owned-input.bin"
        source.write_bytes(b"non-executable fixture input")
        names = {*consumer.BOOT, *consumer.LAYER, consumer.UNIVERSAL, consumer.SRG,
                 consumer.EXTRA, consumer.PATCHED, consumer.PAXI, consumer.YUNG}
        upstream = {"paths": dict.fromkeys(names, source)}
        instance = self.root / "instance"
        instance.mkdir()
        marker = "say BLOCKHARBOR-M1L-A\n"

        def windows_write_text(path, data, encoding=None, errors=None, newline=None):
            # Reproduce Windows' default text output on every test host. This
            # leaves explicit newline policies and binary writers unchanged.
            with path.open("w", encoding=encoding, errors=errors,
                           newline="\r\n" if newline is None else newline) as stream:
                return stream.write(data)

        with patch.object(Path, "write_text", windows_write_text):
            control = self.root / "windows-default.txt"
            control.write_text("control\n", encoding="ascii")
            self.assertEqual(control.read_bytes(), b"control\r\n")
            prepared = consumer._prepare(self.root / "work", upstream, source, instance, 0, marker)
        with self.subTest(artifact="strict agent descriptor"):
            descriptor = prepared["config"].read_bytes()
            self.assertNotIn(b"\r", descriptor)
            self.assertTrue(descriptor.startswith(b"BlockHarborExecutionDatapacks/1\nrun="))
            self.assertTrue(descriptor.endswith(b"\n"))
        with self.subTest(artifact="expected member bytes"):
            with zipfile.ZipFile(prepared["private"]) as archive:
                member = archive.read(consumer.MEMBER)
            self.assertEqual(member, marker.encode("ascii"))
            self.assertEqual((prepared["root"] / "expected.txt").read_bytes(), member)

    def test_partial_success_cannot_replace_genuine_consumer_evidence(self):
        # This was sufficient for the old partial result check, despite having
        # no genuine factory/reader/origin or bounded-scope assertions at all.
        partial = {"status": "passed", "memberReads": 7, "openPrimary": True,
                   "openFull": True, "emptyMinecraftStubs": False}
        with self.assertRaisesRegex(AssertionError, "exact required"):
            consumer._consumer_result(partial)

    def test_unrelated_exit_88_cannot_pass_a_provider_origin_negative(self):
        prepared = {"root": self.root, "result": self.root / "result.json"}
        with patch.object(consumer, "_command", return_value=["owned-command"]):
            for reason in ("BOOTSTRAP", "TARGET"):
                result = subprocess.CompletedProcess([], 88, "", "BlockHarbor datapack route refused (" + reason + ").\n")
                with self.subTest(reason=reason), patch.object(consumer.subprocess, "run", return_value=result):
                    with self.assertRaisesRegex(AssertionError, "origin/startup refusal"):
                        consumer._negative(None, self.root, prepared, None, self.root / "report.json", "wrong-module")
        self.assertFalse((self.root / "consumer-provider-attempt").exists())

    def test_identity_publication_failure_stops_the_actual_owned_python_child(self):
        spec = self.root / "launch.json"
        spec.write_text(json.dumps({"command": [sys.executable, "-c", "import time; time.sleep(30)"],
                                    "cwd": str(self.root), "log": str(self.root / "child.log"),
                                    "identity": str(self.root / "identity.json")}), encoding="utf-8")
        original_popen = subprocess.Popen
        children = []

        def spawn(*args, **kwargs):
            child = original_popen(*args, **kwargs)
            children.append(child)
            return child

        try:
            with patch.object(consumer.subprocess, "Popen", side_effect=spawn), \
                    patch.object(consumer, "_write_json", side_effect=OSError("owned identity publication failed")) as publish:
                with self.assertRaisesRegex(OSError, "identity publication failed"):
                    consumer._launch_helper(spec)
                publish.assert_called_once()
            self.assertEqual(len(children), 1)
            self.assertIsNotNone(children[0].poll())
        finally:
            for child in children:
                if child.poll() is None:
                    child.kill()
                child.wait(timeout=10)

    def test_one_cleanup_failure_does_not_leave_the_other_owned_child_unattempted(self):
        children = [{"pid": 101, "birth": "1"}, {"pid": 102, "birth": "2"}]
        with patch.object(consumer, "_exact_alive", side_effect=[OSError("first identity unavailable"), True]), \
                patch.object(consumer.os, "kill") as kill, patch.object(consumer, "_ended", return_value=True), \
                patch.object(consumer, "_wait", side_effect=lambda predicate, label, timeout: predicate()):
            with self.assertRaisesRegex(RuntimeError, "first identity unavailable"):
                consumer._stop_children(children)
        kill.assert_called_once_with(102, signal.SIGTERM)


if __name__ == "__main__":
    unittest.main()
