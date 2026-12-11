"""Reject incomplete discovery evidence and byte-translation regression fixtures."""

import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from tools import verify_execution_datapack_discovery as discovery
from tools import smoke_execution_runtime as runtime
from launcher import execution_java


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

    def test_sequential_windows_helpers_own_runtime_images_and_preserve_shared_cache(self):
        # Exercise the actual eager-mkdir runtime image builder on every host.
        # A previous consumer's TEMP/runtime-cache must remain untouched, while
        # each discovery invocation owns a distinct image and cleans it up.
        parent = self.root / "TEMP"
        parent.mkdir()
        artifacts = self.root / "runtime-artifacts"
        artifacts.mkdir()
        raw = b"owned non-executable Java-image fixture"
        sha1 = hashlib.sha1(raw, usedforsecurity=False).hexdigest()
        sha256 = hashlib.sha256(raw).hexdigest()
        (artifacts / sha256).write_bytes(raw)
        catalog = {"root": "runtime/java-runtime-delta/windows-x64/java-runtime-delta", "version": "owned-fixture",
                   "platform": "windows-x64", "manifest": "owned-fixture", "executable": "bin/java.exe",
                   "directories": ["bin"], "files": [{"path": "bin/java.exe", "size": len(raw),
                     "sha1": sha1, "sha256": sha256, "url": "https://piston-data.mojang.com/v1/objects/" + sha1 + "/java.exe"}]}
        earlier = runtime._managed_image(parent / "runtime-cache", artifacts, catalog)
        marker = earlier / "previous-consumer.txt"
        marker.write_bytes(b"preserve previous helper")
        fake_agent = self.root / "agent.jar"
        fake_agent.write_bytes(b"owned agent fixture")
        metadata = {"sha256": hashlib.sha256(fake_agent.read_bytes()).hexdigest()}
        fake_metadata = self.root / "agent.json"
        fake_metadata.write_text(json.dumps(metadata), encoding="ascii")
        original_temporary = tempfile.TemporaryDirectory
        original_runtime = discovery.native._runtime
        containers, preparations = [], []

        def temporary(*args, **kwargs):
            kwargs["dir"] = parent
            value = original_temporary(*args, **kwargs)
            containers.append(Path(value.name).resolve())
            return value

        def build(_java, output):
            output.write_bytes(fake_agent.read_bytes())
            return dict(metadata)

        def prepare(java, work, cache, supplied):
            executable, _details = original_runtime(java, work, cache, supplied)
            image = Path(executable).parent.parent
            self.assertEqual(image, work.parent / "runtime-cache" / catalog["root"])
            preparations.append((work, image))
            raise RuntimeError("stop after owned runtime preparation")

        upstream = {name: [] for name in ("upstream", "processed", "classes", "installer")}
        with patch.object(discovery.tempfile, "TemporaryDirectory", side_effect=temporary), \
                patch.object(discovery.sys, "platform", "win32"), \
                patch.object(execution_java, "catalog", return_value=catalog), \
                patch.object(discovery.consumer, "_upstream", return_value=upstream), \
                patch.object(discovery, "_class_pins", return_value=[]), \
                patch.object(discovery, "_compile", return_value={}), \
                patch.object(discovery.builder, "build", side_effect=build), \
                patch.object(discovery.builder, "ARTIFACT", fake_agent), \
                patch.object(discovery.builder, "METADATA", fake_metadata), \
                patch.object(discovery.native, "_runtime", side_effect=prepare):
            for index in range(2):
                with self.assertRaisesRegex(RuntimeError, "stop after owned runtime preparation"):
                    discovery.verify("unused-compiler", self.root / f"report-{index}.json", self.root / "unused-inputs",
                                     runtime_artifact_cache=artifacts)
                self.assertEqual(marker.read_bytes(), b"preserve previous helper")
                self.assertFalse(containers[-1].exists())
        self.assertEqual(len(preparations), 2)
        self.assertNotEqual(preparations[0][1], preparations[1][1])
        for (work, image), container in zip(preparations, containers):
            self.assertEqual(work.parent, container)
            self.assertTrue(image.is_relative_to(container))
            self.assertFalse(image.exists())
        self.assertEqual((earlier / "bin/java.exe").read_bytes(), raw)


if __name__ == "__main__":
    unittest.main()
