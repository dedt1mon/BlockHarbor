"""The aggregate must not promote partial, stale or cross-run evidence."""

import copy
from dataclasses import replace
import json
import unittest

from launcher import run_composition as composition


class RunCompositionTests(unittest.TestCase):
    def setUp(self):
        self.binding = composition.Binding("a" * 32, "b" * 32, 0, "c" * 64, "d" * 64,
                                           "e" * 32, 7, 42, "133800000000000000")
        self.evidence = {name: composition.Evidence(policy, "observed", None if name == "execution" else index,
                                                    format(index, "064x"), 2, 2, 0)
                         for index, (name, policy) in enumerate(composition.COMPONENT_POLICIES.items(), 1)}

    def test_complete_requires_all_five_independently_validated_components(self):
        result = composition.assemble(self.binding, self.evidence)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["reasons"], [])
        self.assertFalse(result["shareable"])
        self.assertEqual(result["compatibility"], "unconfirmed")
        self.assertNotEqual(result["generations"]["serverConfig"], result["generations"]["worldResources"])

    def test_each_missing_component_is_an_explicit_partial_gap(self):
        for component in composition.COMPONENTS:
            with self.subTest(component=component):
                evidence = dict(self.evidence)
                del evidence[component]
                result = composition.assemble(self.binding, evidence)
                self.assertEqual(result["status"], "partial")
                self.assertEqual(result["components"][component], "unavailable")
                self.assertEqual(len(result["reasons"]), 1)

    def test_unknown_provider_is_partial_despite_successful_apply(self):
        self.evidence["worldResources"] = replace(self.evidence["worldResources"], status="partial", observed_count=1, unknown_count=1)
        result = composition.assemble(self.binding, self.evidence)
        self.assertEqual(result["status"], "partial")
        self.assertIn("worldResources-partial", result["reasons"])

    def test_zero_selected_scripts_requires_authenticated_not_required_inventory(self):
        self.evidence["scripts"] = replace(self.evidence["scripts"], status="not-required", required_count=0,
                                           observed_count=0, unknown_count=0)
        result = composition.assemble(self.binding, self.evidence)
        self.assertEqual(result["status"], "complete")
        del self.evidence["scripts"]
        self.assertEqual(composition.assemble(self.binding, self.evidence)["status"], "partial")

    def test_not_required_cannot_omit_configs_or_world_resources(self):
        for component in ("execution", "sharedConfigs", "serverConfig", "worldResources"):
            evidence = dict(self.evidence)
            evidence[component] = replace(evidence[component], status="not-required", required_count=0, observed_count=0)
            with self.subTest(component=component), self.assertRaises(ValueError):
                composition.assemble(self.binding, evidence)

    def test_unavailable_binding_retains_no_old_identity_digest_or_generation(self):
        result = composition.assemble(None, self.evidence)
        self.assertEqual(result, composition.unavailable())
        self.assertEqual(result["status"], "unavailable")
        self.assertIsNone(result["worldSessionId"])
        self.assertIsNone(result["revisionId"])
        self.assertIsNone(result["digest"])
        self.assertTrue(all(value is None for value in result["generations"].values()))

    def test_changed_process_world_revision_or_snapshot_changes_bound_digest(self):
        initial = composition.assemble(self.binding, self.evidence)["digest"]
        for key, value in (("pid", 43), ("birth", "133800000000000001"), ("world_session_id", "f" * 32),
                           ("revision_id", "0" * 64), ("snapshot_id", "1" * 64), ("slot", 1),
                           ("run_id", "2" * 32), ("profile_id", "3" * 32)):
            with self.subTest(key=key):
                self.assertNotEqual(composition.assemble(replace(self.binding, **{key: value}), self.evidence)["digest"], initial)

    def test_heartbeat_progress_alone_does_not_change_content_observation_digest(self):
        old = composition.assemble(self.binding, self.evidence)
        new = composition.assemble(replace(self.binding, sequence=8), self.evidence)
        self.assertEqual(old["digest"], new["digest"])
        self.assertEqual(new["sequence"], 8)

    def test_each_producer_generation_and_content_is_in_version_vector(self):
        old = composition.assemble(self.binding, self.evidence)["digest"]
        for name in composition.COMPONENTS:
            evidence = dict(self.evidence)
            evidence[name] = replace(evidence[name], digest="f" * 64)
            with self.subTest(component=name, changed="digest"):
                self.assertNotEqual(composition.assemble(self.binding, evidence)["digest"], old)
            if name != "execution":
                evidence[name] = replace(self.evidence[name], generation=100)
                with self.subTest(component=name, changed="generation"):
                    self.assertNotEqual(composition.assemble(self.binding, evidence)["digest"], old)

    def test_private_fingerprints_and_process_identity_are_not_public(self):
        result = composition.assemble(self.binding, self.evidence)
        text = json.dumps(result)
        self.assertNotIn(self.binding.birth, text)
        self.assertNotIn('"pid"', text)
        for value in self.evidence.values():
            self.assertNotIn(value.digest, text)

    def test_unknown_component_policy_or_unvalidated_producer_dict_refused(self):
        for evidence in ({**self.evidence, "extra": self.evidence["execution"]},
                         {**self.evidence, "scripts": self.evidence["scripts"].private()},
                         {**self.evidence, "scripts": replace(self.evidence["scripts"], policy="future-policy")}):
            with self.assertRaises(ValueError):
                composition.assemble(self.binding, evidence)

    def test_invalid_claims_cannot_encode_complete(self):
        changes = ({"status": "observed", "unknown_count": 1}, {"observed_count": 1},
                   {"generation": True}, {"generation": 0}, {"generation": 2**53},
                   {"digest": "F" * 64}, {"required_count": True}, {"unknown_count": -1},
                   {"status": "unavailable"}, {"status": "partial"})
        for change in changes:
            with self.subTest(change=change), self.assertRaises(ValueError):
                composition.assemble(self.binding, {**self.evidence, "sharedConfigs": replace(self.evidence["sharedConfigs"], **change)})

    def test_invalid_process_or_world_binding_refused(self):
        for change in ({"slot": True}, {"slot": -1}, {"slot": 128}, {"pid": 0}, {"pid": 2**32},
                       {"birth": "unknown"}, {"world_session_id": None}, {"sequence": 0}, {"sequence": 2**53}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                composition.assemble(replace(self.binding, **change), self.evidence)

    def test_private_semantic_equality_ignores_generation_but_requires_same_policy_and_complete_evidence(self):
        left = self.evidence["serverConfig"]
        self.assertTrue(composition.semantic_match(left, replace(left, generation=999), "serverConfig"))
        self.assertFalse(composition.semantic_match(left, replace(left, digest="f" * 64), "serverConfig"))
        self.assertIsNone(composition.semantic_match(left, composition.unavailable_evidence("serverConfig"), "serverConfig"))
        self.assertIsNone(composition.semantic_match(left, replace(left, policy="unknown"), "serverConfig"))

    def test_assembly_does_not_mutate_evidence_or_previous_snapshot(self):
        before = copy.deepcopy(self.evidence)
        first = composition.assemble(self.binding, self.evidence)
        first["components"]["scripts"] = "unavailable"
        self.assertEqual(self.evidence, before)
        self.assertEqual(composition.assemble(self.binding, self.evidence)["status"], "complete")


if __name__ == "__main__":
    unittest.main()
