"""The smoke's final evidence assertion must control its report and CLI exit.

External JVM/network phases return explicit synthetic result fixtures here.
The real verify/main control flow and JSON writer run unchanged; this is a
reporting regression, not evidence that any game or JVM contract was executed.
"""

import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools import smoke_execution_world as smoke


class WorldSmokeReportingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.output = self.root / "report.json"
        self.artifact = self.root / "owned-non-executable.jar"
        self.artifact.write_bytes(b"owned non-executable reporting fixture")
        self.metadata = {"sha256": "a" * 64}
        metadata_path = self.root / "metadata.json"
        metadata_path.write_text(json.dumps(self.metadata), encoding="utf-8")
        self.stdout, self.stderr = io.StringIO(), io.StringIO()
        self.enterContext(contextlib.redirect_stdout(self.stdout))
        self.enterContext(contextlib.redirect_stderr(self.stderr))

        def build(java, output):
            Path(output).write_bytes(self.artifact.read_bytes())
            return self.metadata.copy()

        upstream = {"evidence": []}
        origin = {"status": "passed", "details": {"checks": len(smoke.origins.CASES), "cases": list(smoke.origins.CASES),
                                                    "minecraft": "NOT_RUN"},
                  "nativeReaderWriterOverlap": {"status": "passed"}}
        for target, name, options in (
                (smoke, "_source_hashes", {"return_value": {}}),
                (smoke, "_run", {"return_value": "java.instrument@21\n"}),
                (smoke, "_digest", {"return_value": "b" * 64}),
                (smoke, "_upstream", {"return_value": upstream}),
                (smoke, "_fixtures", {"return_value": {}}),
                (smoke, "_prepare", {"side_effect": self.prepare}),
                (smoke, "_command", {"side_effect": lambda java, p, fixtures, result, mode="producer": [str(p["binding"]["slot"])]}),
                (smoke.agent, "build", {"side_effect": build}),
                (smoke.agent, "contract_test", {"return_value": {
                    "checks": 961 if sys.platform == "win32" else 956,
                    "nativeWindowsReadGuard": "passed" if sys.platform == "win32" else "not-applicable"}}),
                (smoke.agent, "ARTIFACT", {"new": self.artifact}),
                (smoke.agent, "METADATA", {"new": metadata_path}),
                (smoke.mods, "_native_java", {"side_effect": str}),
                (smoke.mods, "_work_directory", {"side_effect": lambda root: (root, {})}),
                (smoke.mods, "_runtime", {"return_value": (sys.executable, {"kind": "explicit-reporting-fixture"})}),
                (smoke.origins, "verify", {"return_value": origin}),
                (smoke.subprocess, "Popen", {"side_effect": self.process}),
                (smoke.subprocess, "run", {"return_value": subprocess.CompletedProcess([], 0, b"", b"")})):
            self.enterContext(patch.object(target, name, **options))

    def prepare(self, root, index, upstream, fixtures, built, game):
        inputs = root / "inputs"
        producer = inputs / "l" / smoke.UNIVERSAL
        producer.parent.mkdir(parents=True)
        producer.write_bytes(b"owned non-executable startup refusal input")
        binding = {"runId": f"{index + 1:032x}", "profileId": "b" * 32, "slot": index,
                   "snapshotId": "c" * 64, "nonce": f"{index + 10:064x}"}
        report = root / "world-observation.json"
        report.write_text(json.dumps({"format": "BlockHarborWorldObservation/4", **binding,
                                      "pid": 30_000 + index, "sequence": 1, "state": "unavailable",
                                      "worldSessionId": None,
                                      "appliedResources": {"status": "unavailable", "generation": None,
                                                           "selectedInputs": {"status": "unavailable", "indices": None}},
                                      "serverConfig": {"status": "unavailable", "generation": None, "digest": None}}), encoding="utf-8")
        result = {"status": "passed", "actualPinnedEventDefinitions": 3, "rejectedCallbacks": 7,
                  "acceptedCallbacks": 0, "sequence": 1, "minecraft": "NOT_RUN",
                  "startupAgentOrder": ["world", "config", "mod"], "configCompanionActive": True,
                  "modCompanionStarted": True, "companionConsumerTransitions": "NOT_RUN"}
        (root / "producer-result.json").write_text(json.dumps(result), encoding="utf-8")
        (root / "refused-result.json").write_text(json.dumps({"gameContinued": True}), encoding="utf-8")
        return {"root": root, "inputs": inputs, "report": report, "binding": binding}

    @staticmethod
    def process(command, **options):
        return SimpleNamespace(pid=30_000 + int(command[0]), wait=lambda **kwargs: 0, poll=lambda: 0)

    def final_failure(self, report):
        # Establish that every prior phase completed and status had already
        # become passed. This is the exact formerly false-positive boundary.
        self.assertEqual(report["status"], "passed")
        self.assertEqual([row["name"] for row in report["checks"]], list(smoke.CHECKS))
        self.assertEqual(len(report["runs"]), 2)
        raise AssertionError("mandatory final evidence assertion failed")

    def test_final_validation_failure_returns_false_and_writes_failed_report(self):
        with patch.object(smoke, "_completed", side_effect=self.final_failure) as final:
            result = smoke.verify(sys.executable, self.output, self.root / "cache")
        final.assert_called_once()
        self.assertIs(result, False)
        report = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["failure"]["type"], "AssertionError")
        self.assertEqual(report["failure"]["message"], "mandatory final evidence assertion failed")
        self.assertIn("FAIL: scoped world-observer", self.stdout.getvalue())
        self.assertNotIn("PASS: scoped world-observer", self.stdout.getvalue())

    def test_cli_final_validation_failure_exits_one(self):
        arguments = ["smoke_execution_world.py", "--java", sys.executable, "--output", str(self.output),
                     "--artifact-cache", str(self.root / "cache")]
        with patch.object(smoke, "_completed", side_effect=self.final_failure) as final, \
                patch.object(sys, "argv", arguments), self.assertRaises(SystemExit) as stopped:
            smoke.main()
        final.assert_called_once()
        self.assertEqual(stopped.exception.code, 1)
        self.assertEqual(json.loads(self.output.read_text(encoding="utf-8"))["status"], "failed")

    def test_valid_final_evidence_still_returns_true_without_failure(self):
        self.assertIs(smoke.verify(sys.executable, self.output, self.root / "cache"), True)
        report = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "passed")
        self.assertNotIn("failure", report)
        smoke._completed(report)

    def test_producer_cannot_claim_applied_resources_or_use_legacy_report(self):
        for change in ({"format": "BlockHarborWorldObservation/1"},
                       {"format": "BlockHarborWorldObservation/2"},
                       {"format": "BlockHarborWorldObservation/3"},
                       {"appliedResources": {"status": "applied", "generation": 1}},
                       {"appliedResources": {"status": "unavailable", "generation": None}},
                       {"appliedResources": {"status": "unavailable", "generation": 1}},
                       {"appliedResources": {"status": "unavailable", "generation": None, "extra": True}},
                       {"appliedResources": {"status": "unavailable", "generation": None,
                                             "selectedInputs": {"status": "observed", "indices": [0]}}},
                       {"appliedResources": {"status": "unavailable", "generation": None,
                                             "selectedInputs": {"status": "unavailable", "indices": None, "extra": True}}},
                       {"serverConfig": {"status": "observed", "generation": 1, "digest": "a" * 64}},
                       {"serverConfig": {"status": "unavailable", "generation": 1, "digest": None}},
                       {"serverConfig": {"status": "unavailable", "generation": None, "digest": None, "extra": True}}):
            with self.subTest(change=change):
                def changed(*args):
                    result = self.prepare(*args)
                    status = json.loads(result["report"].read_text(encoding="utf-8"))
                    status.update(change)
                    result["report"].write_text(json.dumps(status), encoding="utf-8")
                    return result

                with patch.object(smoke, "_prepare", side_effect=changed):
                    self.assertIs(smoke.verify(sys.executable, self.output, self.root / "cache"), False)
                report = json.loads(self.output.read_text(encoding="utf-8"))
                self.assertEqual(report["status"], "failed")
                self.assertIn("unobserved world", report["failure"]["message"])


if __name__ == "__main__":
    unittest.main()
