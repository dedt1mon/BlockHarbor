"""Keep the genuine script-consumer gate's managed runtime independently owned."""

import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from launcher import execution_java
from tools import smoke_execution_runtime as runtime
from tools import verify_execution_script_consumer as consumer


class ScriptConsumerWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_sequential_windows_consumers_preserve_prior_runtime_and_clean_owned_images(self):
        # Use the actual strict managed-image builder with tiny, verified cached
        # bytes. A prior gate's shared image must neither be reused nor removed.
        parent = self.root / "TEMP"
        parent.mkdir()
        artifacts = self.root / "runtime-artifacts"
        artifacts.mkdir()
        raw = b"owned non-executable runtime fixture"
        sha1 = hashlib.sha1(raw, usedforsecurity=False).hexdigest()
        sha256 = hashlib.sha256(raw).hexdigest()
        (artifacts / sha256).write_bytes(raw)
        catalog = {"root": "runtime/java-runtime-delta/windows-x64/java-runtime-delta", "version": "owned-fixture",
                   "platform": "windows-x64", "manifest": "owned-fixture", "executable": "bin/java.exe",
                   "directories": ["bin"], "files": [{"path": "bin/java.exe", "size": len(raw),
                     "sha1": sha1, "sha256": sha256,
                     "url": "https://piston-data.mojang.com/v1/objects/" + sha1 + "/java.exe"}]}
        previous = runtime._managed_image(parent / "runtime-cache", artifacts, catalog)
        marker = previous / "earlier-consumer.txt"
        marker.write_bytes(b"preserve earlier consumer")
        engine = self.root / "owned-engine.jar"
        with zipfile.ZipFile(engine, "w") as archive:
            archive.writestr("META-INF/jarjar/metadata.json", json.dumps({"jars": []}))
        agent = self.root / "owned-agent.jar"
        agent.write_bytes(b"owned non-executable agent fixture")
        metadata = {"sha256": hashlib.sha256(agent.read_bytes()).hexdigest()}
        metadata_path = self.root / "owned-agent.json"
        metadata_path.write_text(json.dumps(metadata), encoding="ascii")
        original_temporary = tempfile.TemporaryDirectory
        original_runtime = consumer.common.native._runtime
        containers, images = [], []

        def temporary(*args, **kwargs):
            kwargs["dir"] = parent
            value = original_temporary(*args, **kwargs)
            containers.append(Path(value.name).resolve())
            return value

        def build(_java, output):
            output.write_bytes(agent.read_bytes())
            return dict(metadata)

        def prepare(java, work, cache, supplied):
            executable, _details = original_runtime(java, work, cache, supplied)
            image = Path(executable).parent.parent
            self.assertEqual(work, containers[-1] / "w")
            self.assertEqual(image, containers[-1] / "runtime-cache" / catalog["root"])
            self.assertEqual(Path(executable).read_bytes(), raw)
            images.append(image)
            raise RuntimeError("stop after owned runtime preparation")

        upstream = {name: [] for name in ("upstream", "processed", "classes", "installer")}
        with patch.object(consumer.tempfile, "TemporaryDirectory", side_effect=temporary), \
                patch.object(consumer.sys, "platform", "win32"), \
                patch.object(execution_java, "catalog", return_value=catalog), \
                patch.object(consumer.common, "_upstream", return_value=upstream), \
                patch.object(consumer.common, "_download", return_value=engine), \
                patch.object(consumer.builder, "build", side_effect=build), \
                patch.object(consumer.builder, "ARTIFACT", agent), \
                patch.object(consumer.builder, "METADATA", metadata_path), \
                patch.object(consumer.common.native, "_runtime", side_effect=prepare):
            for index in range(2):
                report_path = self.root / f"report-{index}.json"
                with self.assertRaisesRegex(RuntimeError, "stop after owned runtime preparation"):
                    consumer.verify("unused-compiler", report_path, self.root / "unused-inputs",
                                    runtime_artifact_cache=artifacts)
                self.assertEqual(marker.read_bytes(), b"preserve earlier consumer")
                self.assertFalse(containers[-1].exists())
                report = json.loads(report_path.read_bytes())
                self.assertEqual(report["status"], "failed")
                self.assertEqual(report["error"], "RuntimeError: stop after owned runtime preparation")
        self.assertEqual(len(images), 2)
        self.assertNotEqual(images[0], images[1])
        self.assertFalse(any(image.exists() for image in images))
        self.assertEqual((previous / "bin/java.exe").read_bytes(), raw)
        self.assertEqual((artifacts / sha256).read_bytes(), raw)


if __name__ == "__main__":
    unittest.main()
