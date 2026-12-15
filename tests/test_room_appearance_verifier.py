"""The M5 report reader cannot turn missing or synthetic live evidence into PASS."""
import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from launcher import room_wire
from tools import verify_room_appearance as verifier


class AppearanceVerifierTests(unittest.TestCase):
    def report(self):
        # A schema fixture, deliberately never written as an acceptance report.
        checks = []
        for index, (case, method) in enumerate(verifier.CASES):
            count = (3 if method in verifier.THREE_PROCESSES else 2) if case is verifier.AppearanceIntegrationTests else 0
            checks.append({"name": verifier.CHECKS[index], "status": "PASS", "testsRun": 1, "failures": 0,
                "errors": 0, "skipped": 0, "ownedProcesses": [{"pid": 100 + offset, "birth": "controlled-schema-fixture"} for offset in range(count)]})
        return {"format": verifier.FORMAT, "status": "PASS", "scope": {**verifier.SCOPE, "nativeWindowsFilePolicy": False},
                "sourceCommit": "1" * 40, "sourceSha256": verifier._source_hashes(), "checks": checks}

    def test_reader_is_finite_and_does_not_launch_a_verification_or_process(self):
        value = self.report()
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "report.json"
            target.write_bytes(room_wire.json_bytes(value))
            with patch.object(verifier, "verify", side_effect=AssertionError("No rerun")), \
                    patch.object(verifier.subprocess, "check_output", side_effect=AssertionError("No process")):
                self.assertEqual(verifier.read_report(target), value)

    def test_live_rendering_or_steam_claims_and_missing_checks_are_rejected(self):
        original = self.report()
        for key in ("actualSkinRendering", "actualQuickSkinInterception", "steamClientUsed", "minecraftMainInvoked"):
            changed = copy.deepcopy(original)
            changed["scope"][key] = True
            with self.subTest(key=key), self.assertRaises(ValueError):
                verifier._completed(changed)
        for mutate in (lambda value: value["checks"].pop(),
                       lambda value: value["checks"][0].update(skipped=1),
                       lambda value: value["checks"][0].update(testsRun=True),
                       lambda value: value["checks"][0]["ownedProcesses"].pop(),
                       lambda value: value.update(sourceSha256={})):
            changed = copy.deepcopy(original)
            mutate(changed)
            with self.assertRaises(ValueError):
                verifier._completed(changed)


if __name__ == "__main__":
    unittest.main()
