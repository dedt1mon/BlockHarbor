"""Filesystem and current-world integration; owned protocol fixtures, no game claim."""

import copy
import hashlib
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from launcher import execution_revision as revisions, run_composition as composition
from launcher import run_effective_resources as resources, run_world_observation as worlds
import test_execution_world_route as fixture

WORLD = "d" * 32


class CompositionObservationTests(fixture.WorldFixture):
    def setUp(self):
        super().setUp()
        self.revision = self.prepare()
        self.bind(self.revision)
        self.service = worlds.WorldObservations(self.root)
        self.content = b"say owned resource fixture\n"
        self.blob = hashlib.sha256(self.content).hexdigest()
        member = {"provider": 0, "sha256": self.blob, "size": len(self.content)}
        self.catalog = {"format": resources.FORMAT, "policy": resources.POLICY,
            "providers": [{"kind": "copied-zip", "digest": "a" * 64}],
            "resources": [{"key": "owned:function/start.mcfunction", "stack": [member], "winner": member}],
            "containers": [{"sha256": self.blob, "size": len(self.content)}],
            "blobs": [{"sha256": self.blob, "size": len(self.content), "containerSha256": self.blob, "offset": 0}]}
        self.raw = {"status": "observed", "digest": None, "resourceCount": 1,
                    "stackCount": 1, "providerCount": 1, "unknownProviders": 0}
        self.write_catalog()

    def write_catalog(self):
        raw = revisions._canonical(self.catalog) + b"\n"
        self.raw["digest"] = hashlib.sha256(raw).hexdigest()
        base = self.revision.directory / "resources"
        (base / "catalogs").mkdir(parents=True, exist_ok=True)
        (base / "containers").mkdir(exist_ok=True)
        (base / "catalogs" / (self.raw["digest"] + ".json")).write_bytes(raw)
        (base / "containers" / (self.blob + ".bin")).write_bytes(self.content)

    def publish(self, sequence, *, raw=None, generation=3, world=WORLD, state="open"):
        applied = {"status": "applied", "generation": generation,
                   "selectedInputs": {"status": "unavailable", "indices": None},
                   "effectiveResources": copy.deepcopy(self.raw if raw is None else raw)}
        if state != "open":
            world = None
            applied = {"status": "unavailable", "generation": None}
        self.report(self.revision, sequence=sequence, state=state, world=world,
                    appliedResources=applied,
                    serverConfig={"status": "observed", "generation": 7, "digest": "b" * 64}
                    if state == "open" else worlds._unavailable_server())
        return self.service.state([self.active])["items"][0]

    def live(self, **kwargs):
        self.assertEqual(self.publish(1, **kwargs)["state"], "unavailable")
        self.now += .2
        return self.publish(2, **kwargs)

    def effective(self, item):
        return item["appliedResources"]["effectiveResources"]

    def change_during_catalog_read(self, sequence, *, raw=None, generation=None):
        original = worlds._qualify_effective

        def changed(binding, report, budget):
            value = original(binding, report, budget)
            applied = copy.deepcopy(report["appliedResources"])
            if raw is not None:
                applied["effectiveResources"] = copy.deepcopy(raw)
            if generation is not None:
                applied["generation"] = generation
            self.report(self.revision, sequence=report["sequence"] + 1, state=report["state"],
                        world=report["worldSessionId"], appliedResources=applied,
                        serverConfig=report["serverConfig"])
            return value

        with patch.object(worlds, "_qualify_effective", side_effect=changed):
            return self.publish(sequence)

    def test_exact_private_catalog_confirms_resources_but_missing_consumers_stay_partial(self):
        item = self.live()
        self.assertEqual(self.effective(item)["status"], "observed")
        self.assertNotEqual(self.effective(item)["digest"], self.raw["digest"])
        result = item["composition"]
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["components"]["worldResources"], "observed")
        self.assertEqual(result["generations"]["worldResources"], 3)
        self.assertEqual(result["generations"]["serverConfig"], 7)
        self.assertEqual(result["components"]["execution"], "unavailable")
        self.assertIn("execution-unconfirmed", result["reasons"])
        for secret in (str(self.root), "owned:function", self.blob, "nonce", "birth", "pid"):
            self.assertNotIn(secret, json.dumps(item))
        self.assertFalse(result["shareable"])

    def test_raw_counts_and_catalog_must_agree_without_losing_valid_world(self):
        raw = {**self.raw, "resourceCount": 2}
        item = self.live(raw=raw)
        self.assertEqual(item["state"], "open")
        self.assertEqual(item["serverConfig"]["status"], "observed")
        self.assertEqual(self.effective(item)["status"], "unavailable")
        self.assertEqual(self.effective(self.publish(3))["status"], "unavailable")
        self.assertEqual(self.effective(self.publish(4, generation=4))["status"], "observed")

    def test_unhashable_optional_status_preserves_valid_base_world_and_server(self):
        for status in ([], {}, True, None):
            with self.subTest(status=status):
                self.service = worlds.WorldObservations(self.root)
                item = self.live(raw={**self.raw, "status": status})
                self.assertEqual(item["state"], "open")
                self.assertEqual(item["serverConfig"]["status"], "observed")
                self.assertEqual(self.effective(item)["status"], "unavailable")

    def test_deferred_poll_budget_requires_fresh_baseline_without_corrupting_generation(self):
        def deferred(directory, expected, budget, cached):
            budget.take(budget.remaining + 1)
        with patch.object(resources, "read", side_effect=deferred):
            item = self.live()
        self.assertEqual(item["state"], "open")
        self.assertEqual(self.effective(item)["status"], "unavailable")
        self.assertEqual(self.effective(self.publish(3))["status"], "unavailable")
        self.assertEqual(self.effective(self.publish(4))["status"], "observed")

    def test_missing_container_is_terminal_for_same_generation_even_after_repair(self):
        # This owned file fixture has no Java producer holding native guards.
        # Exercise the recheck path without changing the host's Path semantics.
        with patch.object(resources, "os", SimpleNamespace(name="posix")):
            self.live()
            (self.revision.directory / "resources/containers" / (self.blob + ".bin")).unlink()
            self.assertEqual(self.effective(self.publish(3))["status"], "unavailable")
            self.write_catalog()
            self.assertEqual(self.effective(self.publish(4))["status"], "unavailable")
            self.assertEqual(self.effective(self.publish(5, generation=4))["status"], "observed")

    def test_unknown_provider_is_partial_with_no_individual_resource_claim(self):
        self.catalog["providers"].append({"kind": "unknown", "digest": None})
        self.catalog["resources"] = []
        self.catalog.update(containers=[], blobs=[])
        self.raw.update(status="partial", resourceCount=0, stackCount=0, providerCount=2, unknownProviders=1)
        self.write_catalog()
        item = self.live()
        self.assertEqual(self.effective(item)["status"], "partial")
        self.assertIn("worldResources-partial", item["composition"]["reasons"])

    def test_world_close_and_reopen_rebind_resource_digest(self):
        old = self.effective(self.live())["digest"]
        closed = self.publish(3, state="closed")
        self.assertEqual(closed["composition"], composition.unavailable())
        self.assertEqual(self.effective(closed), resources.unavailable())
        reopened = self.publish(4, world="e" * 32, generation=1)
        self.assertEqual(reopened["state"], "open")
        self.assertNotEqual(old, self.effective(reopened)["digest"])

    def test_heartbeat_advances_sequence_without_changing_content_identity(self):
        first = self.live()["composition"]
        later = self.publish(3)["composition"]
        self.assertEqual(first["digest"], later["digest"])
        self.assertEqual(later["sequence"], 3)

    def test_world_changes_during_catalog_read_do_not_mix_receipt_generations(self):
        original = worlds._qualify_effective
        calls = []
        def changed(binding, report, budget):
            value = original(binding, report, budget)
            self.report(self.revision, sequence=report["sequence"] + 1, state="closed", world=None)
            calls.append(True)
            return value
        self.live()
        with patch.object(worlds, "_qualify_effective", side_effect=changed):
            item = self.publish(3)
        self.assertTrue(calls)
        self.assertEqual(item["state"], "unavailable")
        self.assertEqual(item["composition"], composition.unavailable())

    def test_same_generation_catalog_change_never_reuses_previous_success(self):
        self.live()
        old = copy.deepcopy(self.raw)
        self.catalog["providers"][0]["digest"] = "c" * 64
        self.write_catalog()
        self.assertEqual(self.effective(self.publish(3))["status"], "unavailable")
        self.assertEqual(self.effective(self.publish(4, raw=old))["status"], "unavailable")
        self.assertEqual(self.effective(self.publish(5, generation=4))["status"], "observed")

    def test_second_read_revocation_cannot_restore_the_same_applied_generation(self):
        self.live()
        raced = self.change_during_catalog_read(3, raw=resources.unavailable())
        self.assertEqual(raced["state"], "unavailable")
        self.assertEqual(raced["composition"], composition.unavailable())
        self.publish(5)
        restored = self.publish(6)
        self.assertEqual(restored["state"], "open")
        self.assertEqual(restored["appliedResources"]["status"], "applied")
        self.assertEqual(restored["appliedResources"]["generation"], 3)
        self.assertEqual(restored["serverConfig"]["status"], "observed")
        self.assertEqual(self.effective(restored), resources.unavailable())
        self.assertEqual(restored["composition"]["components"]["worldResources"], "unavailable")
        self.assertIn("resources-unconfirmed", restored["composition"]["reasons"])
        self.assertEqual(self.effective(self.publish(7, generation=4))["status"], "unavailable")
        self.assertEqual(self.effective(self.publish(8, generation=4))["status"], "observed")

    def test_cold_second_read_revocation_keeps_a_generation_floor(self):
        self.assertEqual(self.change_during_catalog_read(1, raw=resources.unavailable())["state"], "unavailable")
        self.publish(3)
        self.assertEqual(self.effective(self.publish(4)), resources.unavailable())
        self.publish(5, generation=4)
        self.assertEqual(self.effective(self.publish(6, generation=4))["status"], "observed")

    def test_second_read_catalog_mutation_then_reversion_is_terminal(self):
        original = copy.deepcopy(self.raw)
        self.catalog["providers"][0]["digest"] = "c" * 64
        self.write_catalog()
        changed = copy.deepcopy(self.raw)
        self.raw = original
        self.live()
        self.assertEqual(self.change_during_catalog_read(3, raw=changed)["state"], "unavailable")
        self.publish(5)
        self.assertEqual(self.effective(self.publish(6)), resources.unavailable())
        self.publish(7, generation=4)
        self.assertEqual(self.effective(self.publish(8, generation=4))["status"], "observed")

    def test_newer_generation_during_catalog_read_is_fenced_without_terminal_taint(self):
        self.live()
        self.assertEqual(self.change_during_catalog_read(3, generation=4)["state"], "unavailable")
        self.assertEqual(self.effective(self.publish(5, generation=4))["status"], "unavailable")
        self.assertEqual(self.effective(self.publish(6, generation=4))["status"], "observed")

    def test_unread_kubejs_provider_cannot_upgrade_inside_the_applied_generation(self):
        self.catalog["providers"][0]["kind"] = "captured-kubejs"
        self.write_catalog()
        captured = copy.deepcopy(self.raw)
        self.catalog.update(providers=[{"kind": "unknown", "digest": None}], resources=[], containers=[], blobs=[])
        self.raw.update(status="partial", resourceCount=0, stackCount=0, providerCount=1, unknownProviders=1)
        self.write_catalog()
        partial = copy.deepcopy(self.raw)
        self.assertEqual(self.effective(self.live())["status"], "partial")
        self.assertEqual(self.effective(self.publish(3, raw=captured)), resources.unavailable())
        self.assertEqual(self.effective(self.publish(4, raw=partial)), resources.unavailable())
        self.assertEqual(self.effective(self.publish(5, raw=captured, generation=4))["status"], "observed")


class CompositionConsumerVectorTests(unittest.TestCase):
    def script(self):
        return {"generation": 8, "unsupportedCount": 0,
            "worldBinding": {"status": "applied", "worldSessionId": WORLD, "resourceGeneration": 4, "serverGeneration": 7},
            "scopes": {name: {"status": "observed", "generation": generation,
                "digest": str(index + 1) * 64, "selectedCount": 1, "readCount": 1,
                "evaluatedCount": 1, "ignoredCount": 0, "unknownCount": 0, "failedCount": 0}
                for index, (name, generation) in enumerate((("startup", 1), ("client", 3), ("server", 7)))}}

    def evidence(self, value):
        return worlds._script_evidence(value, composition.unavailable_evidence("scripts"),
            {"worldSessionId": WORLD, "appliedResources": {"status": "applied", "generation": 4}})

    def test_independent_scope_generations_need_exact_applied_world_correlation(self):
        value = self.script()
        self.assertEqual(self.evidence(value).status, "observed")
        for key, changed in (("worldSessionId", "e" * 32), ("resourceGeneration", 5), ("serverGeneration", 8)):
            wrong = copy.deepcopy(value); wrong["worldBinding"][key] = changed
            result = self.evidence(wrong)
            self.assertEqual(result.status, "partial")
            self.assertEqual(result.unknown_count, 1)

    def test_pending_empty_scope_still_requires_its_manager_boundary(self):
        value = self.script()
        value["scopes"]["client"].update(status="pending", selectedCount=0, readCount=0, evaluatedCount=0, digest=None)
        self.assertEqual(self.evidence(value).status, "partial")

    def test_unknown_discovered_scripts_and_failed_selection_are_partial(self):
        for mutate in (lambda s: s.update(unknownCount=1),
                       lambda s: s.update(status="partial", failedCount=1, evaluatedCount=0)):
            value = self.script(); mutate(value["scopes"]["startup"])
            self.assertEqual(self.evidence(value).status, "partial")

    def test_selected_configuration_requires_current_safe_common_acceptance(self):
        value = SimpleNamespace(status="observed", generation=2, digest="d" * 64,
            required_count=0, observed_count=0, builtin_common_evidence=None)
        self.assertEqual(worlds._config_evidence(value).status, "partial")
        value.builtin_common_evidence = {"policy": "neoforge-common-accepted-values-v1",
            "status": "observed", "generation": 3, "digest": "a" * 64,
            "required_count": 1, "observed_count": 1, "unknown_count": 0}
        self.assertEqual(worlds._config_evidence(value).status, "observed")
        value.builtin_common_evidence["status"] = "unavailable"
        self.assertEqual(worlds._config_evidence(value).status, "partial")
