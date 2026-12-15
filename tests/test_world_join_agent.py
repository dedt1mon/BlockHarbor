"""Pure delivered-evidence contracts; fixture dictionaries do not claim a game run."""

from __future__ import annotations

import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools import verify_world_join_agent as verify


class WorldJoinAgentEvidenceTests(unittest.TestCase):
    def fixture(self):
        metadata = verify.validate_bundle(verify.ROOT)
        return {"format": verify.REPORT_FORMAT, "schema": 1, "status": "passed", "sourceCommit": None,
                "agentSha256": metadata["sha256"], "sourceSha256": metadata["sourceSha256"],
                "minecraft": "NOT_RUN", "steam": "NOT_RUN", "upstream": copy.deepcopy(verify.UPSTREAM),
                "sourceBuild": {"status": "passed", "byteForByte": True, "members": len(metadata["entriesSha256"])},
                "ownedJvmContract": {"checks": 90, "nativeWindowsIo": "not-applicable", "jvmVerification": "-Xverify:all", "minecraft": "NOT_RUN", "steam": "NOT_RUN"},
                "genuineE4Consumer": {"status": "passed", "sourceClassSha256": verify.builder.PRODUCER["runtimeClassSha256"],
                                      "patchedClassSha256": verify.PATCHED_RUNTIME_SHA256, "preservedMethods": 177, "preservedFields": 85,
                                      "wrappers": 2, "nativePeerDispatch": ["receiveDedicatedPackets", "receivePackets"],
                                      "genuineReflectionMembers": 17, "upstreamMinecraftIdentityPolicy": "unchanged", "steam": "NOT_RUN"},
                "genuineMinecraftMembers": {"status": "passed", "version": "1.21.1", "members": verify._minecraft_members(),
                                            "minecraft": "NOT_RUN", "scope": verify.MINECRAFT_SCOPE},
                "genuinePrivacySinks": copy.deepcopy(verify.PRIVACY_EVIDENCE)}

    def test_completed_reader_is_pure_and_preserves_input(self):
        value = self.fixture()
        before = copy.deepcopy(value)
        with patch.object(verify.subprocess, "run", side_effect=AssertionError("No JVM")), \
                patch.object(verify.urllib.request, "urlopen", side_effect=AssertionError("No network")):
            self.assertEqual(value, verify._completed(value))
        self.assertEqual(value, before)

    def test_missing_phase_refused(self):
        for key in self.fixture():
            value = self.fixture()
            del value[key]
            with self.subTest(key=key), self.assertRaises(ValueError):
                verify._completed(value)

    def test_live_acceptance_claim_refused(self):
        for key in ("minecraft", "steam"):
            value = self.fixture()
            value[key] = "passed"
            with self.subTest(key=key), self.assertRaises(ValueError):
                verify._completed(value)

    def test_exact_source_and_artifact_required(self):
        for key in ("agentSha256", "sourceSha256"):
            value = self.fixture()
            value[key] = "0" * 64 if key == "agentSha256" else {}
            with self.subTest(key=key), self.assertRaises(ValueError):
                verify._completed(value)

    def test_genuine_peer_and_body_proof_cannot_be_removed(self):
        for key, changed in (("nativePeerDispatch", ["receivePackets"]), ("preservedMethods", 176),
                             ("patchedClassSha256", "0" * 64), ("upstreamMinecraftIdentityPolicy", "changed")):
            value = self.fixture()
            value["genuineE4Consumer"][key] = changed
            with self.subTest(key=key), self.assertRaises(ValueError):
                verify._completed(value)

    def test_genuine_game_member_inventory_exact(self):
        value = self.fixture()
        value["genuineMinecraftMembers"]["members"].pop()
        with self.assertRaises(ValueError):
            verify._completed(value)

    def test_typed_reproducibility_and_counts(self):
        for key, changed in (("byteForByte", 1), ("members", 17.0)):
            value = self.fixture()
            value["sourceBuild"][key] = changed
            with self.subTest(key=key), self.assertRaises(ValueError):
                verify._completed(value)

    def test_unknown_fields_refused(self):
        value = self.fixture()
        value["steamToken"] = "forbidden"
        with self.assertRaises(ValueError):
            verify._completed(value)

    def test_private_alias_sink_evidence_exact(self):
        for field in ("classes", "serverData", "display", "transport", "identityPolicy"):
            value = self.fixture()
            value["genuinePrivacySinks"].pop(field)
            with self.subTest(field=field), self.assertRaises(ValueError):
                verify._completed(value)

    def test_native_io_evidence_cannot_be_omitted(self):
        value = self.fixture()
        value["ownedJvmContract"].pop("nativeWindowsIo")
        with self.assertRaises(ValueError):
            verify._completed(value)

    def test_report_reader_rejects_duplicate_json_and_oversize(self):
        with tempfile.TemporaryDirectory(prefix="join-evidence-") as temporary:
            path = Path(temporary).resolve() / "report.json"
            path.write_text('{"schema":1,"schema":1}', encoding="utf-8")
            with self.assertRaises(ValueError):
                verify.read_report(path)
            path.write_bytes(b" " * (128 * 1024 + 1))
            with self.assertRaises(ValueError):
                verify.read_report(path)

    def test_read_report_accepts_complete_owned_fixture(self):
        with tempfile.TemporaryDirectory(prefix="join-evidence-") as temporary:
            path = Path(temporary).resolve() / "report.json"
            value = self.fixture()
            path.write_text(json.dumps(value), encoding="utf-8")
            self.assertEqual(verify.read_report(path), value)


if __name__ == "__main__":
    unittest.main()
