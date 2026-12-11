"""The runtime acceptance cannot promote absent or unrelated evidence to PASS."""

import contextlib
import copy
import hashlib
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools import smoke_execution_runtime as smoke


class ExecutionRuntimeEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    @staticmethod
    def complete_report():
        return {
            "platform": "win32", "helperHost": "pythonw.exe", "runtime": dict(smoke.RUNTIME),
            "minecraftLaunched": False, "steamMultiplayerTested": False,
            "checks": [{"name": name, "status": "passed"} for name in smoke.REQUIRED_CHECKS],
            "javaImage": {"component": "java-runtime-delta", "platform": "windows-x64",
                          "version": "21.0.13.1-1", "fileCount": 402, "byteCount": 100488844,
                          "handoff": smoke.HANDOFF,
                          "manifest": {"sha256": "35e132734be6c965cb43019e678bf634da142fdede8a1a6e06661c5171bcb7ea"}},
            "runs": [{"slot": index, "process": {"pid": index + 1, "birth": str(100 + index)},
                      "javaHome": "image-" + str(index),
                      "windowsImageConfirmed": True, "fileCount": 402, "byteCount": 100488844}
                     for index in range(2)],
            "crashes": [
                {"checkpoint": "before-create", "jobHandleCopied": False, "revisionRetained": True,
                 "ownerExited": True, "filesRetained": 402, "journalBeforeDeath": "spawn-pending",
                 "process": None},
                {"checkpoint": "created", "jobHandleCopied": False, "revisionRetained": True,
                 "ownerExited": True, "filesRetained": 402, "journalBeforeDeath": "spawn-pending",
                 "privateImageObserved": True, "process": {"pid": 3, "birth": "103"}},
                {"checkpoint": "released", "jobHandleCopied": False, "revisionRemoved": True,
                 "retainedWhileAlive": True, "ownerExited": True, "survivedHelper": True,
                 "journalBeforeDeath": "bound", "exactChildExitCode": 0,
                 "process": {"pid": 4, "birth": "104"}},
            ],
        }

    def test_non_windows_is_failed_without_download_or_successful_skip(self):
        output = self.root / "report.json"
        with patch.object(smoke.sys, "platform", "linux"), patch.object(smoke.neo, "_upstream") as fetch:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertFalse(smoke.verify(None, output, self.root / "cache"))
        fetch.assert_not_called()
        report = json.loads(output.read_text())
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["failure"]["phase"], "platform")
        self.assertEqual(report["checks"], [])
        self.assertNotIn("skipped", report)
        self.assertFalse(report["minecraftLaunched"])
        self.assertFalse(report["steamMultiplayerTested"])

    def test_missing_compiler_is_explicit_failure_before_fixture_download(self):
        output = self.root / "report.json"
        with patch.object(smoke.sys, "platform", "win32"), patch.object(smoke.neo, "_upstream") as fetch:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertFalse(smoke.verify(None, output, self.root / "cache"))
        fetch.assert_not_called()
        self.assertEqual(json.loads(output.read_text())["failure"]["phase"], "jdk")

    def test_each_required_check_is_distinct_and_successful(self):
        report = self.complete_report()
        smoke._complete(report)
        for change in ("missing", "duplicate", "failed"):
            broken = copy.deepcopy(report)
            if change == "missing":
                broken["checks"].pop()
            elif change == "duplicate":
                broken["checks"][-1] = broken["checks"][0]
            else:
                broken["checks"][0]["status"] = "failed"
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "incomplete or duplicated"):
                smoke._complete(broken)

    def test_native_context_cannot_be_missing_or_claim_a_game_scenario(self):
        changes = (("platform", "linux"), ("helperHost", "python.exe"),
                   ("runtime", {**smoke.RUNTIME, "loaderVersion": "unreviewed"}),
                   ("minecraftLaunched", True), ("minecraftLaunched", 0),
                   ("steamMultiplayerTested", True), ("steamMultiplayerTested", 0))
        for key, value in changes:
            report = self.complete_report()
            report[key] = value
            with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, "native context"):
                smoke._complete(report)
        for key in ("platform", "helperHost", "runtime", "minecraftLaunched", "steamMultiplayerTested"):
            report = self.complete_report()
            del report[key]
            with self.subTest(missing=key), self.assertRaisesRegex(ValueError, "native context"):
                smoke._complete(report)

    def test_each_observed_process_requires_positive_pid_and_exact_windows_birth(self):
        invalid = (None, {}, {"pid": 1}, {"pid": None, "birth": "123"},
                   {"pid": True, "birth": "123"}, {"pid": "1", "birth": "123"},
                   {"pid": 0, "birth": "123"}, {"pid": -1, "birth": "123"},
                   {"pid": 2**32, "birth": "123"}, {"pid": 1, "birth": None},
                   {"pid": 1, "birth": "unknown"}, {"pid": 1, "birth": "0"},
                   {"pid": 1, "birth": "0123"}, {"pid": 1, "birth": "１２３"},
                   {"pid": 1, "birth": str(2**64)}, {"pid": 1, "birth": "darwin:123:456"})
        for section, index in (("runs", 0), ("runs", 1), ("crashes", 1), ("crashes", 2)):
            for identity in invalid:
                report = self.complete_report()
                report[section][index]["process"] = identity
                with self.subTest(section=section, index=index, identity=identity):
                    with self.assertRaisesRegex(ValueError, "exact process identity"):
                        smoke._complete(report)
            report = self.complete_report()
            del report[section][index]["process"]
            with self.subTest(section=section, index=index, missing=True):
                with self.assertRaisesRegex(ValueError, "exact process identity"):
                    smoke._complete(report)

    def test_image_pin_and_complete_file_count_are_required(self):
        for key, value in (("fileCount", 401), ("byteCount", 1), ("version", "unreviewed"),
                           ("platform", "linux"), ("handoff", "win32-suspended-job/1")):
            report = self.complete_report()
            report["javaImage"][key] = value
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "different pinned image"):
                smoke._complete(report)
        report = self.complete_report()
        report["runs"][0]["fileCount"] = 2
        with self.assertRaisesRegex(ValueError, "different pinned image"):
            smoke._complete(report)

    def test_pending_must_be_retained_even_after_the_owned_child_has_exited(self):
        report = self.complete_report()
        for index in (0, 1):
            broken = copy.deepcopy(report)
            broken["crashes"][index]["revisionRetained"] = False
            with self.subTest(index=index), self.assertRaisesRegex(ValueError, "lifetime evidence"):
                smoke._complete(broken)
        report["crashes"][2]["retainedWhileAlive"] = False
        with self.assertRaisesRegex(ValueError, "lifetime evidence"):
            smoke._complete(report)

    def test_unobserved_image_or_copied_job_handle_cannot_supply_native_proof(self):
        for section, index, key, value in (("crashes", 1, "privateImageObserved", False),
                                           ("crashes", 0, "jobHandleCopied", True),
                                           ("runs", 0, "windowsImageConfirmed", False)):
            report = self.complete_report()
            report[section][index][key] = value
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "lifetime evidence"):
                smoke._complete(report)

    def test_two_results_require_distinct_pid_slot_and_runtime_image(self):
        for key in ("process", "slot", "javaHome"):
            report = self.complete_report()
            report["runs"][1][key] = report["runs"][0][key]
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "lifetime evidence"):
                smoke._complete(report)

    def test_runtime_pending_rejects_legacy_jar_only_semantics(self):
        row = {"format": "BlockHarborExecutionLease/2", "handoff": smoke.HANDOFF,
               "state": "spawn-pending", "process": None}
        smoke._check_state(row, "created", None)
        for key, value in (("handoff", "win32-suspended-job/1"), ("format", "BlockHarborExecutionLease/1"),
                           ("state", "running")):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "ownership protocol"):
                smoke._check_state({**row, key: value}, "created", None)
        identity = {"pid": 23, "birth": "456"}
        bound = {**row, "state": "bound", "process": identity}
        smoke._check_state(bound, "released", identity)
        with self.assertRaisesRegex(ValueError, "exact process"):
            smoke._check_state(bound, "released", {"pid": 23, "birth": "457"})

    def _runtime_result(self):
        image = self.root / "image"
        (image / "bin").mkdir(parents=True)
        java = image / "bin/java.exe"
        java.write_bytes(b"owned fixture")
        control = self.root / "control"
        control.mkdir()
        receipt = {"java": str(java), "javaHome": str(image)}
        entries = [{"path": "lib/security/cacerts", "sha256": "a" * 64},
                   {"path": "lib/tzdb.dat", "sha256": "b" * 64}]
        result = {"javaHome": str(image), "processCommand": str(java),
                  "zipValue": smoke.ZIP_VALUE,
                  "zipSha256": hashlib.sha256(smoke.ZIP_VALUE.encode()).hexdigest(),
                  "trustStorePath": str(image / entries[0]["path"]), "trustStoreSha256": "a" * 64,
                  "acceptedIssuers": 1, "tls13": True, "timezonePath": str(image / entries[1]["path"]),
                  "timezoneSha256": "b" * 64, "moscowOffsetSeconds": 10800,
                  "headless": True, "fontFamilies": 1, "renderedPixels": 1, "renderSha256": "c" * 64}
        return control, receipt, {"files": entries}, result

    def test_late_runtime_operations_require_private_paths_hashes_and_observed_work(self):
        control, receipt, catalog, result = self._runtime_result()
        child = SimpleNamespace(poll=lambda: None)
        path = control / "result.json"
        path.write_text(json.dumps(result))
        self.assertEqual(smoke._late_result(control, receipt, child, catalog), result)
        changes = (("trustStorePath", str(self.root / "source/cacerts")),
                   ("trustStoreSha256", "d" * 64), ("timezoneSha256", "d" * 64),
                   ("acceptedIssuers", 0), ("tls13", False), ("headless", False),
                   ("fontFamilies", 0), ("renderedPixels", 0), ("zipValue", "other"))
        for key, value in changes:
            path.write_text(json.dumps({**result, key: value}))
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "Late runtime evidence"):
                smoke._late_result(control, receipt, child, catalog)

    def test_java_home_is_not_a_substitute_for_the_actual_windows_process_image(self):
        control, receipt, _catalog, _result = self._runtime_result()
        child = SimpleNamespace(poll=lambda: None)
        ready = {"state": "waiting-before-runtime-read", "javaHome": receipt["javaHome"],
                 "processCommand": receipt["java"], "architecture": "amd64",
                 "classLoader": "MC-BOOTSTRAP", "javaVersion": "21.0.13.1"}
        (control / "ready.json").write_text(json.dumps(ready))
        with patch.object(smoke, "_image", return_value=Path(receipt["java"])):
            smoke._ready(control, receipt, child)
        with patch.object(smoke, "_image", return_value=self.root / "source/java.exe"):
            with self.assertRaisesRegex(ValueError, "Actual Windows image"):
                smoke._ready(control, receipt, child)

    @staticmethod
    def entry(data=b"reviewed Java bytes"):
        sha1 = hashlib.sha1(data, usedforsecurity=False).hexdigest()
        return {"path": "bin/java.exe", "size": len(data), "sha1": sha1,
                "sha256": hashlib.sha256(data).hexdigest(),
                "url": "https://piston-data.mojang.com/v1/objects/" + sha1 + "/java.exe"}

    def test_cached_download_requires_both_publisher_and_reviewed_hashes(self):
        entry = self.entry()
        path = self.root / entry["sha256"]
        path.write_bytes(b"reviewed Java bytes")
        with patch.object(smoke, "build_opener") as network:
            self.assertEqual(smoke._fetch(entry, self.root), path)
            path.write_bytes(b"REVIEWED Java bytes")
            with self.assertRaisesRegex(ValueError, "reviewed hashes"):
                smoke._fetch(entry, self.root)
            network.assert_not_called()

    def test_download_rejects_wrong_bytes_without_publishing_or_leaving_partial_files(self):
        entry = self.entry()

        class Response(io.BytesIO):
            status = 200
            url = entry["url"]

        opener = SimpleNamespace(open=lambda *_args, **_kwargs: Response(b"REVIEWED Java bytes"))
        with patch.object(smoke, "build_opener", return_value=opener):
            with self.assertRaisesRegex(ValueError, "reviewed hashes"):
                smoke._fetch(entry, self.root)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_download_origin_and_redirect_are_not_relaxed(self):
        entry = self.entry()
        for url in ("https://example.com/v1/objects/java.exe", "http://piston-data.mojang.com/v1/objects/java.exe",
                    entry["url"] + "?redirect=1"):
            with self.subTest(url=url), patch.object(smoke, "build_opener") as network:
                with self.assertRaisesRegex(ValueError, "origin"):
                    smoke._fetch({**entry, "url": url}, self.root)
                network.assert_not_called()
        with self.assertRaisesRegex(ValueError, "must not redirect"):
            smoke._NoRedirect().redirect_request(None, None, 302, "redirect", {}, "https://example.com/java.exe")


if __name__ == "__main__":
    unittest.main()
