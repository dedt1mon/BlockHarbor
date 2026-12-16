"""Adversarial packaging-reader tests using explicitly synthetic receipts."""

import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from launcher import room_wire
from tools import verify_room_tcp as verifier


class TcpVerifierTests(unittest.TestCase):
    def receipt(self):
        # This local schema fixture is never exported as execution evidence.
        self.enterContext(patch.object(verifier, "source_hashes", return_value={"fixture.py": "a" * 64}))
        self.bundle = self.enterContext(patch.object(verifier, "validate_bundle", return_value={"synthetic": True}))
        identifiers = [".".join(row) for row in verifier._specifications()]
        return {"format": verifier.FORMAT, "status": "PASS", "scope": copy.deepcopy(verifier.SCOPE),
            "platform": "linux", "pythonVersion": "3.13.0", "sourceCommit": "b" * 40,
            "sourceSha256": {"fixture.py": "a" * 64},
            "checks": [{"id": identifier, "status": "PASS", "testsRun": 1, "failures": 0, "errors": 0,
                        "skipped": 0, "expectedFailures": 0, "unexpectedSuccesses": 0} for identifier in identifiers],
            "nativeEvidence": {"process": {"pid": 321, "birth": "synthetic-reader-fixture"},
                "loopbackHost": "127.0.0.1", "ownedListener": "PASS", "wrongBirthDenied": "PASS",
                "releasedListenerDenied": "PASS", "atomicReplaceWhileOpen": "PASS", "retainedOriginalBytes": "PASS",
                "replacementBytes": "PASS", "nativeWindows": False},
            "tcpEvidence": {"verifiedBytes": verifier.ROUND_TRIP_BYTES, "sha256": verifier.ROUND_TRIP_SHA256,
                "halfClose": "PASS", "concurrentRoomMessage": "PASS", "localHost": "127.0.0.1",
                "provider": "authenticated-fixture"}}

    def test_reader_requires_every_assertion_without_skips_or_expected_failures(self):
        value = self.receipt()
        self.assertIs(verifier.validate_report(verifier.ROOT, value), value)
        for field, wrong in (("testsRun", 0), ("testsRun", True), ("failures", 1), ("errors", 1),
                             ("skipped", 1), ("expectedFailures", 1), ("unexpectedSuccesses", 1),
                             ("status", "FAIL")):
            changed = copy.deepcopy(value)
            changed["checks"][0][field] = wrong
            with self.subTest(field=field, wrong=wrong), self.assertRaises(ValueError):
                verifier.validate_report(verifier.ROOT, changed)

    def test_reader_rejects_missing_duplicated_reordered_and_unknown_scenarios(self):
        value = self.receipt()
        for rows in (value["checks"][:-1], value["checks"] + [value["checks"][0]],
                     list(reversed(value["checks"])), [value["checks"][0]] * len(value["checks"]),
                     [{**value["checks"][0], "id": "tests.unknown.fake"}, *value["checks"][1:]]):
            with self.subTest(length=len(rows)), self.assertRaises(ValueError):
                verifier.validate_report(verifier.ROOT, {**value, "checks": rows})

    def test_reader_never_promotes_controlled_tcp_to_live_steam_or_game_acceptance(self):
        value = self.receipt()
        for key in ("gameMain", "liveSteam", "twoComputerGameplay", "gpuRendering", "voiceChannel",
                    "carrier", "worldAuthority", "minecraftAuthentication", "genuineObserver", "ui"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                verifier.validate_report(verifier.ROOT, {**value, "scope": {**value["scope"], key: "PASS"}})

    def test_native_windows_claim_needs_matching_platform_and_actual_probe_fields(self):
        value = self.receipt()
        with self.assertRaises(ValueError):
            verifier.validate_report(verifier.ROOT, value, require_windows=True)
        with self.assertRaises(ValueError):
            verifier.validate_report(verifier.ROOT, {**value, "platform": "win32"})
        native = {**value["nativeEvidence"], "nativeWindows": True}
        windows = {**value, "platform": "win32", "nativeEvidence": native}
        self.assertIs(verifier.validate_report(verifier.ROOT, windows, require_windows=True), windows)
        for key in ("ownedListener", "wrongBirthDenied", "releasedListenerDenied", "atomicReplaceWhileOpen",
                    "retainedOriginalBytes", "replacementBytes"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                verifier.validate_report(verifier.ROOT, {**windows, "nativeEvidence": {**native, key: "NOT_RUN"}})
        with self.assertRaises(ValueError):
            verifier.validate_report(verifier.ROOT, {**windows, "nativeEvidence": {**native, "nativeWindows": 1}})

    def test_reader_requires_exact_returned_bytes_digest_and_half_close(self):
        value = self.receipt()
        for key, wrong in (("verifiedBytes", 1), ("verifiedBytes", True), ("sha256", "0" * 64),
                           ("halfClose", "NOT_RUN"), ("concurrentRoomMessage", "NOT_RUN"),
                           ("localHost", "0.0.0.0"), ("provider", "live-steam")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                verifier.validate_report(verifier.ROOT, {**value, "tcpEvidence": {**value["tcpEvidence"], key: wrong}})

    def test_wrong_commit_sources_or_changed_observer_bundle_refuse_packaging(self):
        value = self.receipt()
        with self.assertRaises(ValueError):
            verifier.validate_report(verifier.ROOT, value, expected_commit="c" * 40)
        for sources in ({}, {"fixture.py": "f" * 64}, {"fixture.py": "a" * 64, "unknown.py": "d" * 64}):
            with self.assertRaises(ValueError):
                verifier.validate_report(verifier.ROOT, {**value, "sourceSha256": sources})
        self.bundle.side_effect = ValueError("Controlled bundle integrity failure")
        with self.assertRaises(ValueError):
            verifier.validate_report(verifier.ROOT, value)

    def test_reader_rejects_ambiguous_json_and_has_no_execution_side_effects(self):
        value = self.receipt()
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = directory / "report.json"
        raw = room_wire.json_bytes(value)
        path.write_bytes(raw)
        with patch.object(verifier.subprocess, "check_output", side_effect=AssertionError("No command allowed")), \
                patch.object(verifier, "_native_probe", side_effect=AssertionError("No new probe allowed")):
            self.assertEqual(verifier.read_report(path), value)
            self.assertEqual(path.read_bytes(), raw)
            path.write_bytes(b'{"status":"PASS",' + raw[1:])
            with self.assertRaises(ValueError):
                verifier.read_report(path)


if __name__ == "__main__":
    unittest.main()
