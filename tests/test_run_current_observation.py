"""Current comparisons retain M1 process/vector authority; protocol fixtures only."""

import copy
import hashlib
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from launcher import execution_lifecycle as leases, execution_revision as revisions
from launcher import lifecycle, run_current_comparison as comparison, run_effective_resources as resources
from launcher import run_world_observation as worlds
import test_execution_world_route as fixture


class CurrentObservationTests(fixture.WorldFixture):
    def setUp(self):
        super().setUp()
        self.service = worlds.WorldObservations(self.root)
        self.rows = []
        self.content = b"say owned current-comparison fixture\n"
        self.blob = hashlib.sha256(self.content).hexdigest()
        member = {"provider": 0, "sha256": self.blob, "size": len(self.content)}
        self.catalog = {"format": resources.FORMAT, "policy": resources.POLICY,
            "providers": [{"kind": "copied-zip", "digest": "a" * 64}],
            "resources": [{"key": "owned:function/start.mcfunction", "stack": [member], "winner": member}],
            "containers": [{"sha256": self.blob, "size": len(self.content)}],
            "blobs": [{"sha256": self.blob, "size": len(self.content), "containerSha256": self.blob, "offset": 0}]}
        for index in range(2):
            if index:
                self.next_run()
            revision = self.prepare()
            active = self.bind(revision, pid=12345 + index, birth=str(54321 + index))
            self.rows.append({"revision": revision, "active": active, "world": str(index + 1) * 32,
                              "sequence": 0, "generation": index + 3, "serverGeneration": index + 7,
                              "catalog": copy.deepcopy(self.catalog)})
            self.write_catalog(index)

    def write_catalog(self, index, *, storage=None):
        row = self.rows[index]
        catalog = row["catalog"]
        raw = revisions._canonical(catalog) + b"\n"
        row["raw"] = {"status": "observed", "digest": hashlib.sha256(raw).hexdigest(), "resourceCount": 1,
                      "stackCount": 1, "providerCount": 1, "unknownProviders": 0}
        base = row["revision"].directory / "resources"
        (base / "catalogs").mkdir(parents=True, exist_ok=True)
        (base / "containers").mkdir(exist_ok=True)
        (base / "catalogs" / (row["raw"]["digest"] + ".json")).write_bytes(raw)
        for digest, data in (storage or {self.blob: self.content}).items():
            (base / "containers" / (digest + ".bin")).write_bytes(data)

    def publish(self, index, *, state="open", raw=None):
        row = self.rows[index]
        row["sequence"] += 1
        self.active = row["active"]
        applied = {"status": "applied", "generation": row["generation"],
                   "selectedInputs": {"status": "unavailable", "indices": None},
                   "effectiveResources": copy.deepcopy(row["raw"] if raw is None else raw)}
        self.report(row["revision"], sequence=row["sequence"], state=state,
            world=row["world"] if state == "open" else None,
            appliedResources=applied if state == "open" else {"status": "unavailable", "generation": None},
            serverConfig={"status": "observed", "generation": row["serverGeneration"], "digest": "b" * 64}
                         if state == "open" else worlds._unavailable_server())

    def runs(self):
        return [row["active"] for row in self.rows]

    def compare(self, runs=None):
        return self.service.compare(self.runs() if runs is None else runs,
                                    *(row["active"]["runId"] for row in self.rows[:2]))

    def warm(self):
        for index in range(len(self.rows)):
            self.publish(index)
        self.assertEqual(self.compare()["compositionMatch"], "unavailable")
        self.now += .2
        for index in range(len(self.rows)):
            self.publish(index)
        result = self.compare()
        self.assertEqual(result["components"]["serverConfig"], "exact")
        self.assertEqual(result["components"]["worldResources"], "exact")
        self.assertEqual(result["compositionMatch"], "unknown")
        return result

    def test_equal_resources_and_values_ignore_process_world_and_generations(self):
        result = self.warm()
        state = self.service.state(self.runs())
        self.assertEqual(len({item["composition"]["digest"] for item in state["items"]}), 2)
        self.assertEqual(set(result), {"format", "policy", "compositionMatch", "components", "reasons", "compatibility", "shareable"})
        public = json.dumps(result)
        for private in (str(self.root), self.blob, "owned:function", "b" * 64, "12345", "54321",
                        *(row["active"]["runId"] for row in self.rows), "fingerprint", "digest"):
            self.assertNotIn(private, public)
        self.assertEqual(comparison.validate_public(result), result)
        self.assertFalse(result["shareable"])

    def test_same_logical_resources_in_different_storage_layout_compare_equal(self):
        row = self.rows[1]
        storage = b"unused-prefix" + self.content + b"unused-suffix"
        digest = hashlib.sha256(storage).hexdigest()
        row["catalog"]["containers"] = [{"sha256": digest, "size": len(storage)}]
        row["catalog"]["blobs"][0].update(containerSha256=digest, offset=len(b"unused-prefix"))
        self.write_catalog(1, storage={digest: storage})
        self.assertNotEqual(self.rows[0]["raw"]["digest"], row["raw"]["digest"])
        self.warm()

    def test_changed_provider_semantics_are_different_after_new_generation(self):
        self.warm()
        self.rows[1]["catalog"]["providers"][0]["digest"] = "c" * 64
        self.rows[1]["generation"] += 1
        self.write_catalog(1)
        self.publish(1)
        result = self.compare()
        self.assertEqual(result["components"]["worldResources"], "different")
        self.assertEqual(result["compositionMatch"], "different")
        self.assertEqual(result["components"]["serverConfig"], "exact")

    def test_unknown_provider_never_makes_the_same_partial_catalog_exact(self):
        for index, row in enumerate(self.rows):
            row["catalog"].update(providers=[{"kind": "unknown", "digest": None}], resources=[], containers=[], blobs=[])
            self.write_catalog(index)
            row["raw"].update(status="partial", resourceCount=0, stackCount=0, unknownProviders=1)
            self.publish(index)
        self.compare()
        for index in range(2):
            self.publish(index)
        result = self.compare()
        self.assertEqual(result["components"]["worldResources"], "unknown")
        self.assertEqual(result["compositionMatch"], "unknown")

    def test_cold_restart_ttl_and_closed_world_remove_all_current_matches(self):
        self.warm()
        restarted = worlds.WorldObservations(self.root)
        self.assertEqual(restarted.compare(self.runs(), *(row["active"]["runId"] for row in self.rows)), comparison.unavailable())
        self.now += worlds.TTL_SECONDS + .1
        self.assertEqual(self.compare(), comparison.unavailable())
        for index in range(2):
            self.publish(index)
        self.assertEqual(self.compare()["components"]["worldResources"], "exact")
        self.publish(0, state="closed")
        self.assertEqual(self.compare(), comparison.unavailable())

    def test_replaced_process_owner_or_missing_requested_run_cannot_reuse_projection(self):
        self.warm()
        with patch.object(leases, "_probe", return_value="dead"):
            self.assertEqual(self.compare(), comparison.unavailable())
        self.assertEqual(self.compare([self.rows[1]["active"]]), comparison.unavailable())
        self.assertEqual(self.compare([]), comparison.unavailable())

    def test_whole_inventory_preserves_unselected_run_history(self):
        self.warm()
        self.next_run()
        revision = self.prepare()
        active = self.bind(revision, pid=12347, birth="54323")
        self.rows.append({"revision": revision, "active": active, "world": "3" * 32, "sequence": 0,
                          "generation": 9, "serverGeneration": 11, "catalog": copy.deepcopy(self.catalog)})
        self.write_catalog(2)
        self.publish(2)
        self.service.state(self.runs())
        self.publish(2)
        self.service.state(self.runs())
        third_key = worlds._key(worlds._run(active))
        original = self.service._progress[third_key]
        self.assertTrue(original.confirmed)
        self.assertEqual(self.compare()["components"]["worldResources"], "exact")
        self.assertIs(self.service._progress[third_key], original)
        self.assertTrue(original.confirmed)

    def test_ambiguous_or_oversized_inventory_does_not_choose_a_positive_row(self):
        self.warm()
        for runs in (self.runs() + [copy.deepcopy(self.rows[0]["active"])],
                     [self.rows[0]["active"]] * (worlds.MAX_RUNS + 1), None, {}):
            with self.subTest(runs=type(runs).__name__):
                args = self.runs() if runs is None else runs
                if runs is None:
                    result = self.service.compare(None, *(row["active"]["runId"] for row in self.rows))
                else:
                    result = self.compare(args)
                self.assertEqual(result, comparison.unavailable())

    def test_final_vector_fence_detects_world_change_after_initial_read(self):
        self.warm()
        original = self.service._recheck_current
        called = False
        def recheck(observation, budget):
            nonlocal called
            if not called:
                called = True
                self.publish(0, state="closed")
            return original(observation, budget)
        with patch.object(self.service, "_recheck_current", side_effect=recheck):
            self.assertEqual(self.compare(), comparison.unavailable())

    def test_final_catalog_revocation_remains_terminal_after_reversion(self):
        self.warm()
        original = self.service._recheck_current
        called = False
        def recheck(observation, budget):
            nonlocal called
            if not called:
                called = True
                self.publish(0, raw=resources.unavailable())
            return original(observation, budget)
        with patch.object(self.service, "_recheck_current", side_effect=recheck):
            self.assertEqual(self.compare(), comparison.unavailable())
        for _ in range(2):
            self.publish(0)
            self.compare()
        self.assertEqual(self.compare()["components"]["worldResources"], "unavailable")
        self.rows[0]["generation"] += 1
        self.publish(0)
        self.assertEqual(self.compare()["components"]["worldResources"], "unavailable")
        self.publish(0)
        self.assertEqual(self.compare()["components"]["worldResources"], "exact")

    def test_final_catalog_file_check_does_not_trust_a_warm_private_projection(self):
        self.warm()
        original = self.service._recheck_current
        called = False
        def recheck(observation, budget):
            nonlocal called
            if not called:
                called = True
                path = self.rows[0]["revision"].directory / "resources/containers" / (self.blob + ".bin")
                path.unlink()
            return original(observation, budget)
        with patch.object(resources, "os", SimpleNamespace(name="posix")), \
             patch.object(self.service, "_recheck_current", side_effect=recheck):
            self.assertEqual(self.compare(), comparison.unavailable())

    def test_process_exit_during_second_fence_revokes_the_first_projection(self):
        self.warm()
        original = self.service._recheck_current
        first = self.rows[0]["active"]["process"]
        dead = False
        def recheck(observation, budget):
            nonlocal dead
            value = original(observation, budget)
            if observation is not None and observation.run["process"] == first:
                dead = True
            return value
        with patch.object(self.service, "_recheck_current", side_effect=recheck), \
             patch.object(leases, "_probe", side_effect=lambda identity: "dead" if dead and identity == first else "alive"):
            self.assertEqual(self.compare(), comparison.unavailable())

    def test_comparison_accepts_only_ids_and_never_swallows_cancellation(self):
        run_id = self.rows[0]["active"]["runId"]
        for invalid in (None, {}, True, "a" * 64, "../world", "https://example.invalid"):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                self.service.compare(self.runs(), run_id, invalid)
        self.warm()
        with patch.object(worlds, "_report", side_effect=lifecycle.OperationCancelled()):
            with self.assertRaises(lifecycle.OperationCancelled):
                self.compare()


if __name__ == "__main__":
    unittest.main()
