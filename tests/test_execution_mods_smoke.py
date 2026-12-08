"""The real-JVM gate must never turn missing or foreign evidence into success."""

import contextlib
import copy
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools import smoke_execution_mods as smoke


class ExecutionModsSmokeContractTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_missing_jdk_writes_failed_report_without_download_or_skip(self):
        output = self.root / "report.json"
        with patch.object(smoke, "_upstream") as upstream, contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(smoke.verify(None, output, self.root / "cache"))
        upstream.assert_not_called()
        report = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["failure"]["phase"], "jdk")
        self.assertEqual(report["checks"], [])
        self.assertFalse(report["minecraftLaunched"])
        self.assertFalse(report["fullModDiscoverer"])
        self.assertNotIn("skipped", report)

    def entry(self, raw=b"installer authenticated bytes"):
        name = "owned/fixture/1/fixture-1.jar"
        return {"path": name, "url": smoke.MOJANG + name, "size": len(raw),
                "sha1": hashlib.sha1(raw, usedforsecurity=False).hexdigest()}

    def test_corrupt_profile_cache_is_failed_without_redownload(self):
        entry = self.entry()
        target = self.root / ("profile-" + entry["sha1"])
        target.write_bytes(b"x" * entry["size"])
        with patch.object(smoke, "urlopen") as network, self.assertRaisesRegex(ValueError, "size/hash"):
            smoke._profile_fetch(entry, self.root)
        network.assert_not_called()
        self.assertEqual(target.read_bytes(), b"x" * entry["size"])

    def test_profile_dependency_cannot_change_origin_or_escape_path(self):
        entry = self.entry()
        cases = [{**entry, "url": "https://example.invalid/fixture.jar"},
                 {**entry, "path": "../fixture.jar", "url": smoke.MOJANG + "../fixture.jar"},
                 {**entry, "size": 20 * 1024**2}, {**entry, "sha1": "missing"}]
        with patch.object(smoke, "urlopen") as network:
            for case in cases:
                with self.subTest(case=case), self.assertRaisesRegex(ValueError, "Unsupported"):
                    smoke._profile_fetch(case, self.root)
        network.assert_not_called()

    def test_gate_completion_requires_every_named_check_once(self):
        complete = {"checks": [{"name": name, "status": "passed"} for name in smoke.CHECKS],
                    "runs": [{}, {}, {}]}
        smoke._complete(complete)
        missing = copy.deepcopy(complete)
        missing["checks"].pop()
        duplicate = copy.deepcopy(complete)
        duplicate["checks"][-1] = duplicate["checks"][0]
        failed = copy.deepcopy(complete)
        failed["checks"][3]["status"] = "skipped"
        two_runs = {**complete, "runs": [{}, {}]}
        for report in (missing, duplicate, failed, two_runs):
            with self.subTest(report=report), self.assertRaisesRegex(ValueError, "missing mandatory"):
                smoke._complete(report)

    def test_receipt_requires_exact_paths_line_count_and_final_lf(self):
        run = {"config": self.root / "route.conf", "receipt": self.root / "receipt"}
        config = smoke._config(self.root / "inputs/m", self.root / "inputs/l/loader-4.0.45.jar", run["receipt"])
        run["config"].write_bytes(config)
        lines = config.splitlines()
        expected = b"BlockHarborExecutionModsReceipt/1\n" + lines[1] + b"\n" + lines[2] + b"\n"
        run["receipt"].write_bytes(expected)
        smoke._check_receipt(run)
        for bad in (expected[:-1], expected + b"extra\n", expected.replace(b"mods=", b"other=")):
            run["receipt"].write_bytes(bad)
            with self.subTest(raw=bad), self.assertRaisesRegex(ValueError, "receipt"):
                smoke._check_receipt(run)

    def test_empty_mod_evidence_cannot_use_original_or_foreign_loader(self):
        game = self.root / "game"
        java = self.root / "runtime/bin/java"
        java.parent.mkdir(parents=True)
        java.touch()
        prepared = {"mods": self.root / "inputs/m", "loader": self.root / "inputs/l/loader-4.0.45.jar", "java": java}
        result = {"mods": str(prepared["mods"]), "game": str(game), "config": str(game / "config"),
                  "fmlModule": "fml_loader", "fmlClassLoader": "MC-BOOTSTRAP",
                  "fmlOrigin": "union:" + prepared["loader"].as_uri().removeprefix("file:") + "%231!/",
                  "javaHome": str(java.parent.parent), "processCommand": str(java), "early": [], "topLevel": [],
                  "emptyAfterOriginalAddition": True}
        with patch.object(smoke.neo, "_jar_uri", return_value=prepared["loader"]):
            smoke._check_result(result, prepared, game, empty=True)
            for key, value in (("mods", str(game / "mods")), ("early", [str(game / "mods/late.jar")]),
                               ("fmlModule", "foreign")):
                with self.subTest(key=key), self.assertRaises(ValueError):
                    smoke._check_result({**result, key: value}, prepared, game, empty=True)
        with patch.object(smoke.neo, "_jar_uri", return_value=self.root / "foreign-loader.jar"), self.assertRaises(ValueError):
            smoke._check_result(result, prepared, game, empty=True)


if __name__ == "__main__":
    unittest.main()
