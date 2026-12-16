"""Completed-report refusal contracts use controlled evidence, never game proof."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools import verify_tcp_world_agent as verifier


class TcpWorldVerifierTests(unittest.TestCase):
    def setUp(self):
        self.metadata = {"sha256": "a" * 64, "sourceSha256": {"controlled-source.py": "b" * 64},
                         "entriesSha256": {"controlled.class": "c" * 64}}
        self.enterContext(patch.object(verifier, "validate_bundle", return_value=self.metadata))
        self.report = {"format": verifier.REPORT_FORMAT, "schema": 1, "status": "passed", "sourceCommit": None,
                       "agentSha256": self.metadata["sha256"], "sourceSha256": self.metadata["sourceSha256"],
                       "sourceBuild": {"status": "passed", "byteForByte": True, "members": 1},
                       "ownedJvmContract": {"checks": 46, "nativeWindowsIo": "not-applicable", "jvmVerification": "-Xverify:all",
                                            "scope": verifier.OWNED_SCOPE, "minecraft": "NOT_RUN", "steam": "NOT_RUN"},
                       "upstream": verifier.UPSTREAM, "genuineMinecraft": verifier._genuine_expected(),
                       "minecraft": "NOT_RUN", "steam": "NOT_RUN", "graphics": "NOT_RUN"}

    def test_reader_accepts_only_exact_source_and_artifact_binding(self):
        self.assertEqual(verifier._completed(self.report), self.report)
        for change in ({"agentSha256": "d" * 64}, {"sourceSha256": {"controlled-source.py": "d" * 64}},
                       {"sourceCommit": "short"}, {"schema": True}, {"status": "failed"},
                       {"sourceBuild": {"status": "passed", "byteForByte": 1, "members": 1}}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                verifier._completed({**self.report, **change})

    def test_missing_actual_contract_or_claimed_game_run_is_refused(self):
        for section in ("ownedJvmContract", "genuineMinecraft", "upstream", "sourceBuild"):
            with self.subTest(section=section), self.assertRaises(ValueError):
                verifier._completed({key: value for key, value in self.report.items() if key != section})
        for key in ("minecraft", "steam", "graphics"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                verifier._completed({**self.report, key: "passed"})

    def test_wrong_genuine_member_or_omitted_wrapper_is_refused(self):
        changed = copy.deepcopy(self.report)
        changed["genuineMinecraft"]["members"][0]["runtimeMethod"] = "adjacentVersionGuess"
        with self.assertRaises(ValueError):
            verifier._completed(changed)

    def test_removed_owned_jvm_contracts_cannot_complete_the_report(self):
        for count in (True, 42, 45, 47, 10000):
            changed = copy.deepcopy(self.report); changed["ownedJvmContract"]["checks"] = count
            with self.subTest(count=count), self.assertRaises(ValueError):
                verifier._completed(changed)
        changed = copy.deepcopy(self.report); changed["genuineMinecraft"]["wrappers"] = 4
        with self.assertRaises(ValueError):
            verifier._completed(changed)

    def test_duplicate_json_and_unbounded_evidence_are_refused(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())); report = root / "report.json"
        report.write_text('{"status":"failed","status":"passed"}', encoding="utf-8")
        with self.assertRaises(ValueError):
            verifier.read_report(report)
        report.write_text(json.dumps({**self.report, "extra": "x" * 8193}), encoding="utf-8")
        with self.assertRaises(ValueError):
            verifier.read_report(report)


if __name__ == "__main__":
    unittest.main()
