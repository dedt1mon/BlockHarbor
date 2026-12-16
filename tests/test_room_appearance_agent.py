"""Read-only evidence mutations, using owned fixture data rather than live acceptance."""

from __future__ import annotations

import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools import verify_room_appearance_agent as verify


class RoomAppearanceAgentEvidenceTests(unittest.TestCase):
    def fixture(self):
        metadata = verify.validate_bundle(verify.ROOT)
        wrappers = [{"class": owner, "method": name, "descriptor": desc, "behavior": behavior,
                     "originalCodePreserved": True, "patchedClassSha256": verify.PATCHED_PINS[owner]}
                    for owner, hooks in verify._hooks().items() for (name, desc), behavior in hooks.items()]
        reflection = [{"class": verify.QS + owner, "member": name, "descriptor": desc,
                       "classSha256": verify.REFLECTION_PINS[verify.QS + owner]}
                      for owner, members in verify._quick_specs().items() for name, desc in members]
        reflection += [{"class": verify.QS + "client/services/PlayerAppearanceService", "member": name, "descriptor": "Z"}
                       for name in ("applyingNetworkUpdate", "reloadingTransparency", "applyingAssignedSkin")]
        members = [{"class": owner, "member": name, "descriptor": desc, "classSha256": verify.MC_PINS[owner]}
                   for (owner, name), desc in verify.MC_MEMBERS.items()]
        return {"format": verify.FORMAT, "status": "passed", "sourceCommit": None,
                "agentSha256": metadata["sha256"], "sourceSha256": metadata["sourceSha256"],
                "minecraft": "NOT_RUN", "steam": "NOT_RUN", "twoComputer": "NOT_RUN", "gpuPixels": "NOT_RUN",
                "sourceBuild": {"status": "passed", "byteForByte": True},
                "ownedJvmContracts": {"status": "passed", "checks": verify.OWNED_CHECKS, "jvmVerification": "-Xverify:all"},
                "upstream": copy.deepcopy(verify.UPSTREAM), "documentedQuickSkinSourceCommit": verify.SOURCE_COMMIT,
                "javaPythonPng": {"status": "passed", "byteForByte": True, "file": "java-pixel-skin.png", "size": 14679,
                                  "sha256": "edd3540f83bf7fb061093ffab0bd122abf13e4678dc4055214a5025b6eeebb7a"},
                "optionalCustomSkinLoader": {"status": "passed", "required": False,
                    "role": "ordinary baseline only; private PNG never added to its sources"},
                "genuineQuickSkin": {"status": "passed", "classes": 6, "wrappers": wrappers, "reflectionMembers": reflection,
                    "executedGenuineTransportMethods": 4, "ownedNetworkBoundaryCalls": 0, "genuinePureStateChecks": 15, "minecraft": "NOT_RUN",
                    "callsiteAudit": {"packetCallers": {"sendToServer": 18, "sendToPlayer": 22}, "directGameSendSinks": 2,
                        "publicUploadSinks": 1, "menuSaveResult": "ignored-by-all-menu-callers", "gameSelection": "applyLook->syncIfLocal",
                        "renderSourceClassSha256": "e2e8ffb198f4bcd853cad75d70f1c90509249b035fb18dce5fde029bc935b523",
                        "runtimeConsumer": "actual merged PlayerInfo.getSkin call chain required before ready"}},
                "genuineMinecraft": {"status": "passed", "members": members, "minecraft": "NOT_RUN", "identityPolicy": "existing-game-UUID-preserved"}}

    def test_reader_is_pure_and_does_not_rewrite(self):
        value = self.fixture(); before = copy.deepcopy(value)
        with tempfile.TemporaryDirectory(prefix="appearance-report-") as directory:
            path = Path(directory) / "report.json"; raw = json.dumps(value); path.write_text(raw, encoding="utf-8")
            with patch.object(verify.subprocess, "run", side_effect=AssertionError("No JVM")), \
                    patch.object(verify.join.urllib.request, "urlopen", side_effect=AssertionError("No network")), \
                    patch.object(Path, "write_text", side_effect=AssertionError("No report regeneration")):
                self.assertEqual(verify._completed(value), value)
                self.assertEqual(verify.read_report(path), value)
            self.assertEqual(path.read_text("utf-8"), raw)
        self.assertEqual(value, before)

    def test_all_required_phases_and_no_extra_authority(self):
        base = self.fixture()
        for key in base:
            value = copy.deepcopy(base); del value[key]
            with self.subTest(missing=key), self.assertRaises(ValueError):
                verify._completed(value)
        value = copy.deepcopy(base); value["unknown"] = "claim"
        with self.assertRaises(ValueError):
            verify._completed(value)

    def test_source_and_upstream_bindings(self):
        for key, changed in (("agentSha256", "0" * 64), ("sourceSha256", {}),
                             ("documentedQuickSkinSourceCommit", "0" * 40)):
            value = self.fixture(); value[key] = changed
            with self.subTest(key=key), self.assertRaises(ValueError):
                verify._completed(value)
        value = self.fixture(); value["upstream"]["quickskin.jar"]["sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            verify._completed(value)

    def test_genuine_patched_bytes_are_exact(self):
        for field, changed in (("patchedClassSha256", "0" * 64), ("originalCodePreserved", False),
                               ("originalCodePreserved", 1), ("behavior", "public-send")):
            value = self.fixture(); value["genuineQuickSkin"]["wrappers"][0][field] = changed
            with self.subTest(field=field, changed=changed), self.assertRaises(ValueError):
                verify._completed(value)

    def test_every_reflection_class_hash_is_bound(self):
        base = self.fixture()
        for index, row in enumerate(base["genuineQuickSkin"]["reflectionMembers"]):
            if "classSha256" not in row:
                continue
            value = copy.deepcopy(base); value["genuineQuickSkin"]["reflectionMembers"][index]["classSha256"] = "0" * 64
            with self.subTest(owner=row["class"], member=row["member"]), self.assertRaises(ValueError):
                verify._completed(value)

    def test_every_mojang_descriptor_and_class_hash_is_bound(self):
        base = self.fixture()
        for index, row in enumerate(base["genuineMinecraft"]["members"]):
            for field, changed in (("descriptor", "(Ljava/lang/Object;)V"), ("classSha256", "0" * 64)):
                value = copy.deepcopy(base); value["genuineMinecraft"]["members"][index][field] = changed
                with self.subTest(member=row["member"], field=field), self.assertRaises(ValueError):
                    verify._completed(value)

    def test_false_boolean_and_number_substitutions(self):
        for section, field, changed in (("sourceBuild", "byteForByte", 1), ("sourceBuild", "byteForByte", False),
                ("javaPythonPng", "byteForByte", False), ("javaPythonPng", "size", True),
                ("optionalCustomSkinLoader", "required", 0), ("ownedJvmContracts", "checks", float(verify.OWNED_CHECKS)),
                ("genuineQuickSkin", "ownedNetworkBoundaryCalls", False)):
            value = self.fixture(); value[section][field] = changed
            with self.subTest(section=section, field=field, changed=changed), self.assertRaises(ValueError):
                verify._completed(value)

    def test_missing_duplicate_or_extra_member(self):
        for section, field in (("genuineQuickSkin", "wrappers"), ("genuineQuickSkin", "reflectionMembers"), ("genuineMinecraft", "members")):
            for mutation in ("missing", "duplicate", "extra"):
                value = self.fixture(); rows = value[section][field]
                if mutation == "missing": rows.pop()
                elif mutation == "duplicate": rows.append(copy.deepcopy(rows[0]))
                else: rows[0]["unknown"] = True
                with self.subTest(section=section, field=field, mutation=mutation), self.assertRaises(ValueError):
                    verify._completed(value)

    def test_fixtures_never_claim_live_acceptance(self):
        for key in ("minecraft", "steam", "twoComputer", "gpuPixels"):
            value = self.fixture(); value[key] = "passed"
            with self.subTest(key=key), self.assertRaises(ValueError):
                verify._completed(value)

    def test_invalid_json_paths_and_nonfinite_values(self):
        value = self.fixture(); value["javaPythonPng"]["size"] = float("nan")
        with self.assertRaises(ValueError): verify._completed(value)
        with tempfile.TemporaryDirectory(prefix="appearance-json-") as directory:
            path = Path(directory) / "report.json"
            for raw in ('{"format":1,"format":1}', " " * (512 * 1024 + 1)):
                path.write_text(raw, encoding="utf-8")
                with self.assertRaises(ValueError): verify.read_report(path)
            with self.assertRaises(ValueError): verify.read_report(Path(directory))


if __name__ == "__main__":
    unittest.main()
