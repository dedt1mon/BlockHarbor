"""Mutated original owned-process receipts cannot widen the M3 proof boundary."""

import copy
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from tools import verify_room_exchange as verifier


class RoomExchangeVerifierTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory(prefix="m3-verifier-test-") as work:
            # Windows TEMP may use an alias; canonicalize only our owned test root.
            cls.value = verifier.fixture.exercise(Path(work).resolve())
        verifier._result(cls.value)

    def check_mutations(self, mutations):
        for change in mutations:
            value = copy.deepcopy(self.value)
            change(value)
            with self.subTest(change=change), self.assertRaises((ValueError, KeyError, TypeError)):
                verifier._result(value)

    def test_actual_process_receipt_keeps_controlled_carrier_and_uninstalled_runtime(self):
        self.assertIs(verifier._result(self.value), self.value)
        self.assertEqual(self.value["scope"]["liveSteam"], "NOT_RUN")
        self.assertEqual(self.value["copied"]["candidates"]["rows"][0]["compositionMatch"], "unknown")

    def test_original_receipt_cannot_be_relabelled_as_real_steam_or_minecraft(self):
        self.check_mutations([
            lambda v: v["scope"].update(liveSteam="PASS"),
            lambda v: v["scope"].update(steamClientUsed=True),
            lambda v: v["scope"].update(worldOpened=True),
            lambda v: v["scope"].update(sourceAuthority="real-game"),
            lambda v: v["scope"].update(twoPcAcceptance="PASS"),
        ])

    def test_process_and_teardown_evidence_must_survive_audit(self):
        self.check_mutations([
            lambda v: v["processes"].update(guest=copy.deepcopy(v["processes"]["host"])),
            lambda v: v["processes"]["restartedGuest"].update(birth="unknown"),
            lambda v: v["teardown"]["guest"]["provider"].update(threadsStopped=False),
            lambda v: v["teardown"]["host"]["provider"].update(framesSent=0),
            lambda v: v["teardown"]["guest"]["provider"].update(framesReceived=True),
        ])

    def test_partial_bytes_cannot_become_verified_cas_or_a_fresh_download(self):
        def partial_complete(value):
            row = next(row for row in value["beforeResume"]["local"]["objects"] if not row["complete"])
            row["complete"] = 1
        def restarted_range(value):
            before = len(value["beforeResume"]["objectRequests"])
            value["ready"]["objectRequests"][before]["offset"] = 0
        def unpermitted_range(value):
            digest = next(row["sha256"] for row in value["manifest"]["files"] if row["path"] == "mods/00-owned.jar")
            for section in ("beforeResume", "ready"):
                value[section]["objectRequests"][0] = {"objectId": digest, "offset": 0, "length": 100}
        self.check_mutations([
            partial_complete, restarted_range, unpermitted_range,
            lambda v: v["beforeResume"]["local"]["cached"].update({"mods/02-owned.jar": True}),
            lambda v: v["beforeResume"]["local"]["cached"].update({"mods/01-owned.jar": False}),
            lambda v: v.update(deniedConsent=False),
            lambda v: v.update(cancelledResumeDenied=False),
        ])

    def test_public_previews_and_received_descriptions_must_bind_exact_manifest(self):
        self.check_mutations([
            lambda v: v["preview"]["files"][0].update(contentId="f" * 64),
            lambda v: v["room"].update(unreviewed="field"),
            lambda v: v["offer"].update(unreviewed="field"),
            lambda v: v["offer"].update(peerId="e" * 32),
            lambda v: v["room"].update(byteCount=v["room"]["byteCount"] + 1),
            lambda v: v.update(grantId="d" * 32),
            lambda v: v["hostGrant"].update(roomId="c" * 32),
            lambda v: v["accepted"].update(authenticatedPeerId="unrelated-fixture"),
            lambda v: v["offlineAccepted"].update(peerContentIds=[]),
        ])

    def test_m2_handoff_cannot_claim_installation_or_replace_actual_selected_bytes(self):
        self.check_mutations([
            lambda v: v["copied"]["files"]["mods/01-owned.jar"].update(sha256="f" * 64),
            lambda v: v["copied"].update(independentFiles=False),
            lambda v: v["copied"].update(activeUnchanged=False),
            lambda v: v["copied"]["candidates"]["rows"][0].update(compositionMatch="exact"),
            lambda v: v["copied"]["candidates"].update(compatibility="confirmed"),
            lambda v: v["manifest"].update(shareable=True),
        ])

    def test_report_platform_and_contracts_are_bound_to_actual_receipt_scope(self):
        report = {"schema": 1, "format": verifier.FORMAT, "status": "passed", "sourceCommit": "f" * 40,
                  "sourceSha256": {"owned-decoder-example.py": "a" * 64}, "platform": sys.platform,
                  "pythonVersion": sys.version.split()[0], "scope": copy.deepcopy(self.value["scope"]),
                  "checks": [{"name": name, "status": "passed"} for name in verifier.CHECKS], "result": copy.deepcopy(self.value)}
        self.assertIs(verifier._completed(report), report)
        for change in (
            lambda r: r.update(platform="linux" if sys.platform == "win32" else "win32"),
            lambda r: r.update(schema=True),
            lambda r: r["checks"].pop(),
            lambda r: r.update(unreviewed="extra"),
        ):
            current = copy.deepcopy(report)
            change(current)
            with self.subTest(change=change), self.assertRaises(ValueError):
                verifier._completed(current)

    def test_owned_payload_bytes_do_not_depend_on_windows_zip_defaults(self):
        expected = verifier.fixture.payloads()
        original = zipfile.ZipInfo.__init__
        def windows_default(info, *args, **kwargs):
            original(info, *args, **kwargs)
            info.create_system = 0
        with patch.object(zipfile.ZipInfo, "__init__", windows_default):
            self.assertEqual(verifier.fixture.payloads(), expected)
        for raw in expected.values():
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                self.assertTrue(all(info.create_system == 3 for info in archive.infolist()))


if __name__ == "__main__":
    unittest.main()
