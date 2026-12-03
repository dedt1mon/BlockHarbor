"""Offline recovery preserves source reports and exports a narrow diagnostic ZIP."""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from tools.windows_perf import recover, runner_support
from tools.windows_perf.preparation_probe import METHOD, PreparationTrace


NONCE = "1" * 32
SECRET = r"C:\Users\PRIVATE_USER\secrets\token=sk-private-token"


def fixture(parent, *, preparations=True):
    root = parent / "suite"
    root.mkdir()
    (root / runner_support.MARKER).write_text(json.dumps({
        "format": 1, "purpose": runner_support.PURPOSE, "kind": "suite",
        "nonce": NONCE, "root": str(root),
    }), encoding="utf-8")
    (root / "conditions.json").write_text(json.dumps({
        "schema": 1, "requestedRuns": 5, "comparison_conditions": {"machineNonce": NONCE},
    }), encoding="utf-8")
    (root / "baseline-lock.json").write_text(json.dumps({"version": "2.7.0", "executable": {"sha256": "a" * 64}}), encoding="utf-8")
    (root / "variants.json").write_text(json.dumps({"variant": "baseline", "executable_sha256": "a" * 64}), encoding="utf-8")
    samples = root / "samples"
    samples.mkdir()
    ui = {"schema": 1, "scenario": "startup-cold", "variant": "baseline", "repetition": 1,
          "status": "unavailable", "measurement_kind": "windows-exe-ui", "confirmation": "none",
          "comparison_key": "a" * 64, "method": "owned-native-click-settings-home-uia-v1",
          "metrics": {name: None for name in recover.UI_METRICS if name != "play_click_from_process_ms"},
          "reasons": ["uia-helper-start-failed", SECRET],
          "failure_diagnostic": {"exception_type": "System.InvalidOperationException",
              "error_id": "InvalidOperation", "category": "InvalidOperation", "script_line": 321,
              "message": SECRET, "command": SECRET},
          "cleanup": {"graceful": True, "remaining_owned_processes": 0, "command": SECRET},
          "details": {"private": SECRET}, "raw_command": SECRET}
    ui["metrics"]["play_click_ms_from_process"] = None
    rows = [ui]
    if preparations:
        trace = PreparationTrace(None, root / "not-a-real-cache", None)
        for scenario in ("cold", "verified-inputs", "replay", "cancel-resume", "interruption-resume"):
            for repetition in range(1, 6):
                rows.append({"schema": 1, "scenario": scenario, "variant": "baseline", "repetition": repetition,
                    "status": "passed", "measurement_kind": "supplemental-backend", "method": METHOD,
                    "confirmation": "automatic", "comparison_key": "b" * 64,
                    "metrics": trace.metrics(1000 + repetition), "details": {"private": SECRET}})
    for ordinal, row in enumerate(rows):
        (samples / f"sample-{ordinal:02}.json").write_text(json.dumps(row), encoding="utf-8")
    # Recovery must not inspect or export gameplay/cache contents.
    private = root / "cases" / "fixture" / "data" / "instances" / "instance" / "saves"
    private.mkdir(parents=True)
    (private / "sentinel.dat").write_text(SECRET, encoding="utf-8")
    return root


def target(root):
    return root / ("recovery-" + "2" * 32) / "result"


def snapshot(root, *, excluding=None):
    return {path.relative_to(root).as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
            for path in root.rglob("*") if path.is_file()
            and (excluding is None or not path.is_relative_to(excluding))}


class RecoveryTests(unittest.TestCase):
    def test_recovers_26_protocol_samples_offline_without_touching_originals(self):
        with tempfile.TemporaryDirectory() as temp:
            root = fixture(Path(temp))
            output = target(root)
            before = snapshot(root)
            with patch("socket.getaddrinfo", side_effect=AssertionError("Recovery contacted network")), \
                    patch("subprocess.Popen", side_effect=AssertionError("Recovery started a process")):
                result = recover.recover(root, NONCE, output)
            self.assertEqual(result["status"], "recovered")
            self.assertFalse(result["new_measurements"])
            self.assertFalse(result["source_samples_modified"])
            self.assertEqual(snapshot(root, excluding=output.parent), before)
            with zipfile.ZipFile(result["archive"]) as archive:
                self.assertEqual(set(archive.namelist()), {"report/summary.md", "report/comparison.json",
                    "diagnostics.json", "conditions.json", "baseline-lock.json", "variants.json"})
                contents = "\n".join(archive.read(name).decode("utf-8") for name in archive.namelist())
                self.assertNotIn(SECRET, contents)
                self.assertNotIn("sk-private-token", contents)
                comparison = json.loads(archive.read("report/comparison.json"))
                self.assertEqual(comparison["sample_count"], 26)
                self.assertEqual(len(comparison["groups"]), 6)
                self.assertFalse(any(group["comparison"]["eligible"] for group in comparison["groups"]))
                diagnostics = json.loads(archive.read("diagnostics.json"))
            ui = diagnostics["ui_samples"][0]
            self.assertEqual(ui["reasons"], ["uia-helper-start-failed"])
            self.assertEqual(ui["failure_diagnostic"], {"exception_type": "System.InvalidOperationException",
                "error_id": "InvalidOperation", "category": "InvalidOperation", "script_line": 321})
            self.assertEqual(ui["cleanup"], {"graceful": True, "remaining_owned_processes": 0})
            self.assertIsNone(ui["metrics"]["play_click_from_process_ms"])
            self.assertNotIn("play_click_ms_from_process", ui["metrics"])
            coverage = diagnostics["windows_baseline_coverage"]
            self.assertEqual(coverage["startup-cold"]["status"], "incomplete")
            self.assertEqual(coverage["startup-warm"]["status"], "not-measured")
            self.assertEqual(coverage["play-installed"]["status"], "not-measured")

    def test_malformed_json_preserves_diagnostic_zip_and_returns_nonzero(self):
        with tempfile.TemporaryDirectory() as temp:
            root = fixture(Path(temp), preparations=False)
            (root / "samples" / "malformed.json").write_text('{"private":"' + SECRET, encoding="utf-8")
            before = snapshot(root)
            output = target(root)
            with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                code = recover.main(["--suite-root", str(root), "--nonce", NONCE, "--output", str(output)])
            self.assertEqual(code, 1)
            self.assertEqual(snapshot(root, excluding=output.parent), before)
            with zipfile.ZipFile(output / "reports-to-share.zip") as archive:
                self.assertNotIn("report/comparison.json", archive.namelist())
                self.assertNotIn("report/summary.md", archive.namelist())
                diagnostics = json.loads(archive.read("diagnostics.json"))
                self.assertNotIn("sk-private-token", archive.read("diagnostics.json").decode())
            self.assertEqual(diagnostics["recovery_status"], "diagnostics-only")
            self.assertEqual(diagnostics["summary_issue"], {"code": "summary-not-recovered", "exception_type": "ValueError"})
            self.assertEqual(len(diagnostics["ui_samples"]), 1)

    def test_invalid_metric_error_message_is_not_exported_as_diagnostics(self):
        with tempfile.TemporaryDirectory() as temp:
            root = fixture(Path(temp), preparations=False)
            sample = root / "samples" / "sample-00.json"
            data = json.loads(sample.read_text())
            data["metrics"]["private_token_should_not_escape_ms"] = "invalid"
            sample.write_text(json.dumps(data), encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()):
                result = recover.recover(root, NONCE, target(root))
            self.assertEqual(result["status"], "diagnostics-only")
            with zipfile.ZipFile(result["archive"]) as archive:
                text = archive.read("diagnostics.json").decode()
                self.assertNotIn("private_token_should_not_escape", text)
                self.assertNotIn("sk-private-token", text)

    def test_wrong_nonce_foreign_or_existing_output_cannot_overwrite_anything(self):
        with tempfile.TemporaryDirectory() as temp:
            parent = Path(temp)
            root = fixture(parent, preparations=False)
            before = snapshot(root)
            invalid = [("f" * 32, target(root)), (NONCE, parent / "foreign"),
                       (NONCE, root / "samples" / "new-output")]
            for nonce, output in invalid:
                with self.subTest(output=str(output)), self.assertRaises(ValueError):
                    recover.recover(root, nonce, output)
                self.assertFalse(output.exists())
            self.assertEqual(snapshot(root), before)
            output = target(root)
            output.mkdir(parents=True)
            (output / "sentinel").write_text("retain this output")
            before = snapshot(root)
            with self.assertRaisesRegex(ValueError, "never overwritten"):
                recover.recover(root, NONCE, output)
            self.assertEqual(snapshot(root), before)

    def test_redirected_input_or_output_is_rejected_before_output_creation(self):
        for redirected in ("input", "output", "metadata"):
            with self.subTest(redirected=redirected), tempfile.TemporaryDirectory() as temp:
                parent = Path(temp)
                root = fixture(parent, preparations=False)
                external = parent / "external"
                external.mkdir()
                (external / "private.json").write_text('{"private":"not benchmark data"}')
                output = target(root)
                try:
                    if redirected == "input":
                        (root / "samples" / "link.json").symlink_to(external / "private.json")
                    elif redirected == "metadata":
                        (root / "variants.json").unlink()
                        (root / "variants.json").symlink_to(external / "private.json")
                    else:
                        output.parent.symlink_to(external, target_is_directory=True)
                except OSError:
                    continue
                with self.assertRaises(ValueError):
                    recover.recover(root, NONCE, output)
                self.assertFalse(output.exists())
                self.assertEqual((external / "private.json").read_text(), '{"private":"not benchmark data"}')

    def test_script_loads_own_helpers_with_isolated_stdlib_python(self):
        with tempfile.TemporaryDirectory() as temp:
            parent = Path(temp)
            root = fixture(parent, preparations=False)
            completed = subprocess.run([sys.executable, "-I", "-S", str(Path(recover.__file__).resolve()),
                "--suite-root", str(root), "--nonce", NONCE, "--output", str(target(root))],
                cwd=parent, capture_output=True, text=True, timeout=10)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            value = json.loads(completed.stdout)
            self.assertEqual(value["status"], "recovered")
            self.assertTrue(Path(value["archive"]).is_file())


if __name__ == "__main__":
    unittest.main()
