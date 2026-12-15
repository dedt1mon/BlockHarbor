"""Native acceptance cannot promote missing or inconsistent evidence to PASS."""

import contextlib
import copy
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools import smoke_windows_handoff as smoke


class WindowsHandoffEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_non_windows_host_is_failure_not_a_successful_skip(self):
        output = self.root / "report.json"
        with patch.object(smoke.sys, "platform", "linux"), patch.object(smoke.base, "_build_fixture") as build:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertFalse(smoke.verify(None, output))
        build.assert_not_called()
        report = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["failure"]["phase"], "platform")
        self.assertEqual(report["checks"], [])
        self.assertNotIn("skipped", report)

    def test_missing_jdk_on_windows_is_an_explicit_failed_report(self):
        output = self.root / "report.json"
        with patch.object(smoke.sys, "platform", "win32"), patch.object(smoke.base, "_build_fixture") as build:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertFalse(smoke.verify(None, output))
        build.assert_not_called()
        report = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["failure"]["phase"], "jdk")
        self.assertFalse(report["minecraftLaunched"])
        self.assertFalse(report["steamMultiplayerTested"])

    def test_bound_receipt_cannot_describe_a_different_process(self):
        identity = {"pid": 3, "birth": "123"}
        row = {"format": "BlockHarborExecutionLease/2", "handoff": "win32-suspended-job/1",
               "state": "bound", "process": identity}
        smoke._check_state(row, "released", identity)
        with self.assertRaisesRegex(ValueError, "exact process"):
            smoke._check_state(row, "released", {"pid": 3, "birth": "124"})
        with self.assertRaisesRegex(ValueError, "exact process"):
            smoke._check_state(row, "bound", None)

    def test_pending_receipt_after_resume_is_rejected(self):
        row = {"format": "BlockHarborExecutionLease/2", "handoff": "win32-suspended-job/1",
               "state": "spawn-pending", "process": None}
        smoke._check_state(row, "before-create", None)
        with self.assertRaisesRegex(ValueError, "boundary"):
            smoke._check_state(row, "resumed", {"pid": 3, "birth": "123"})

    def test_legacy_or_unknown_handoff_tag_cannot_supply_native_evidence(self):
        row = {"format": "BlockHarborExecutionLease/2", "handoff": "win32-suspended-job/1",
               "state": "spawn-pending", "process": None}
        for key, value in (("format", "BlockHarborExecutionLease/1"), ("handoff", "unknown")):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "boundary"):
                smoke._check_state({**row, key: value}, "before-create", None)

    def test_unicode_probe_rejects_changed_arguments_environment_stdio_and_cwd(self):
        control = self.root / "unicode проверка"
        control.mkdir()
        stderr = control / "stderr.log"
        stderr.write_bytes("owned stderr: проверка\n".encode("utf-8"))
        result = {"arguments": list(smoke.PROBE_ARGS), "environment": smoke.PROBE_ENV,
                  "stdin": "", "cwd": str(control)}
        with patch.object(smoke.base, "_json", return_value=result):
            smoke._check_probe(control, stderr)
        for key, value in (("arguments", ["different"]), ("environment", "changed"),
                           ("stdin", "inherited input"), ("cwd", str(self.root))):
            with self.subTest(key=key), patch.object(smoke.base, "_json", return_value={**result, key: value}):
                with self.assertRaisesRegex(ValueError, "Unicode arguments"):
                    smoke._check_probe(control, stderr)
        stderr.write_bytes(b"different stream")
        with patch.object(smoke.base, "_json", return_value=result), self.assertRaisesRegex(ValueError, "stderr"):
            smoke._check_probe(control, stderr)
        stderr.write_bytes("owned stderr: проверка\n".encode("utf-8"))
        (control / "helper.log").write_bytes(b"owned stdout must go to DEVNULL\n")
        with patch.object(smoke.base, "_json", return_value=result), self.assertRaisesRegex(ValueError, "stdout"):
            smoke._check_probe(control, stderr)

    @staticmethod
    def complete_report():
        return {"checks": [{"name": name, "status": "passed"} for name in smoke.REQUIRED_CHECKS],
                "runs": [{"slot": index, "process": {"pid": index + 1}} for index in range(2)],
                "crashes": [{"checkpoint": name, "jobHandleCopied": False, "revisionRemoved": True}
                            for name in smoke.PHASES]}

    def test_missing_or_failed_check_is_not_complete_evidence(self):
        report = self.complete_report()
        smoke._complete(report)
        missing = copy.deepcopy(report)
        missing["checks"].pop()
        with self.assertRaisesRegex(ValueError, "incomplete"):
            smoke._complete(missing)
        report["checks"][0]["status"] = "failed"
        with self.assertRaisesRegex(ValueError, "incomplete"):
            smoke._complete(report)

    def test_duplicate_result_does_not_replace_an_unperformed_boundary(self):
        report = self.complete_report()
        report["checks"][-1] = report["checks"][0]
        with self.assertRaisesRegex(ValueError, "duplicated"):
            smoke._complete(report)
        report = self.complete_report()
        report["crashes"][-1] = report["crashes"][0]
        with self.assertRaisesRegex(ValueError, "distinct"):
            smoke._complete(report)

    def test_observer_job_copy_or_reused_jvm_cannot_prove_independent_handoff(self):
        report = self.complete_report()
        report["crashes"][0]["jobHandleCopied"] = True
        with self.assertRaisesRegex(ValueError, "distinct"):
            smoke._complete(report)
        report = self.complete_report()
        report["runs"][1]["process"] = report["runs"][0]["process"]
        with self.assertRaisesRegex(ValueError, "distinct"):
            smoke._complete(report)


if __name__ == "__main__":
    unittest.main()
