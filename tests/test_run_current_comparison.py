"""Private portable comparison; owned non-executable production recipe fixtures.

These tests authenticate no real process. Native producer/reader acceptance is
kept in the genuine gates; here real preparation and bounded catalog reads test
which identities may, and may not, be normalized away.
"""

import copy
import hashlib
import json
from pathlib import Path
import tempfile
from types import MethodType
import unittest
from unittest.mock import patch

from launcher import execution_revision as revisions, run_current_comparison as comparison
from launcher import run_effective_resources as resources
import test_execution_world_route as world_fixture
import test_execution_script_route as script_fixture
from test_run_effective_resources import Budget


def projection(**changes):
    values = {name: comparison.Component("observed", str(index + 1) * 64)
              for index, name in enumerate(comparison.COMPONENTS)}
    values.update(changes)
    return comparison.Projection(values)


class CurrentComparisonTests(unittest.TestCase):
    def test_equal_five_components_have_no_private_content_in_public_result(self):
        left = projection()
        result = comparison.compare(left, projection())
        self.assertEqual(result["compositionMatch"], "exact")
        self.assertEqual(set(result["components"].values()), {"exact"})
        self.assertEqual(result["reasons"], [])
        self.assertFalse(result["shareable"])
        self.assertEqual(result["compatibility"], "unconfirmed")
        for component in left.components.values():
            self.assertNotIn(component.fingerprint, json.dumps(result))
            self.assertNotIn(component.fingerprint, repr(component))
        self.assertEqual(comparison.validate_public(result), result)
        self.assertEqual(repr(left), "Projection()")

    def test_every_content_component_can_independently_differ(self):
        for name in comparison.COMPONENTS:
            with self.subTest(component=name):
                result = comparison.compare(projection(), projection(**{name: comparison.Component("observed", "f" * 64)}))
                self.assertEqual(result["compositionMatch"], "different")
                self.assertEqual(result["reasons"], [name + "-different"])
                self.assertEqual(result["components"][name], "different")

    def test_missing_and_partial_content_never_produces_a_positive_match(self):
        for state, expected in (("partial", "unknown"), ("unavailable", "unavailable")):
            result = comparison.compare(projection(), projection(scripts=comparison.Component(state)))
            self.assertEqual(result["compositionMatch"], "unknown")
            self.assertEqual(result["components"]["scripts"], expected)
        self.assertEqual(comparison.unavailable()["compositionMatch"], "unavailable")
        different = comparison.compare(projection(), projection(
            scripts=comparison.Component("partial"), serverConfig=comparison.Component("observed", "a" * 64)))
        self.assertEqual(different["compositionMatch"], "different")
        self.assertEqual(different["components"]["scripts"], "unknown")

    def test_no_engine_is_a_distinct_authenticated_component_not_an_absent_reader(self):
        absent = comparison.Component("not-required", "3" * 64)
        self.assertEqual(comparison.compare(projection(scripts=absent), projection(scripts=absent))["compositionMatch"], "exact")
        self.assertEqual(comparison.compare(projection(), projection(scripts=absent))["components"]["scripts"], "different")
        self.assertEqual(comparison.compare(projection(scripts=absent), projection(scripts=comparison.Component("unavailable")))["components"]["scripts"], "unavailable")
        with self.assertRaises(ValueError):
            projection(execution=absent)

    def test_projection_is_detached_and_frozen_and_rejects_unknown_shapes(self):
        values = dict(projection().components)
        first = comparison.Projection(values)
        values["execution"] = comparison.Component("partial")
        self.assertEqual(first.components["execution"].status, "observed")
        with self.assertRaises(TypeError):
            first.components["execution"] = values["execution"]
        for values in ({}, {**first.components, "foreign": comparison.Component("partial")},
                       {**first.components, "execution": {"status": "observed", "fingerprint": "a" * 64}}):
            with self.subTest(values=list(values)), self.assertRaises(ValueError):
                comparison.Projection(values)
        for state, digest in (("partial", "a" * 64), ("unavailable", "b" * 64), ("observed", None), ("other", None)):
            with self.subTest(state=state), self.assertRaises(ValueError):
                comparison.Component(state, digest)

    def test_public_validation_requires_derived_status_reasons_and_exact_fields(self):
        valid = comparison.unavailable()
        changes = ({"digest": "a" * 64}, {"runId": "b" * 32}, {"path": "PRIVATE_PATH"}, {"complete": False},
                   {"shareable": 0}, {"compatibility": "confirmed"}, {"compositionMatch": "exact"},
                   {"policy": "unknown-policy"}, {"reasons": []})
        for change in changes:
            with self.subTest(change=change), self.assertRaises(ValueError):
                comparison.validate_public({**valid, **change})
        actual = comparison.validate_public(valid)
        actual["components"]["execution"] = "exact"
        self.assertEqual(valid["components"]["execution"], "unavailable")

    def test_config_and_server_content_do_not_accept_raw_values_or_paths(self):
        first = comparison.configs_fingerprint("a" * 64, "b" * 64)
        self.assertNotEqual(first, comparison.configs_fingerprint("a" * 64, "c" * 64))
        self.assertNotEqual(first, comparison.configs_fingerprint("c" * 64, "b" * 64))
        self.assertNotEqual(comparison.server_fingerprint("a" * 64), comparison.server_fingerprint("b" * 64))
        for value in ("private-value", "../private/path", {"generation": 1}, True):
            with self.subTest(value=value), self.assertRaises(ValueError):
                comparison.configs_fingerprint("a" * 64, value)


class PreparedExecutionComparisonTests(unittest.TestCase):
    def fixture(self, *, scripts=False, all_routes=False):
        fixture = (script_fixture.ScriptRouteTests if scripts else world_fixture.WorldFixture)("runTest")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        if all_routes:
            from launcher import execution_config_route as common, execution_configs
            from launcher import execution_selected_config_route as selected
            from test_execution_configs import SEED
            actual = fixture.root / "instances" / fixture.profile
            actual.parent.mkdir()
            fixture.instance.rename(actual)
            fixture.instance = actual
            fixture.prepared.instance = actual
            fixture.mod = actual / "mods/Example.jar"
            fixture.enable_datapacks(count=2, ordered=True)
            (fixture.instance / execution_configs.CONFIG_PATH).write_bytes(SEED)
            chosen = "config/neoforge-client.toml"
            (fixture.instance / chosen).write_bytes(b"selectedValue = 12\n")
            fixture.selected += (chosen, *fixture.datapack_shared_paths)
            self.enterContext(patch.object(common, "_consumer", side_effect=lambda rows, _inputs:
                next(row for row in rows if row["sourcePath"] == common.CONSUMER)))
            self.enterContext(patch.object(common, "_owned_agent", return_value=(b"non-executable config adapter", "bundled/execution/blockharbor-config-route.jar")))
            self.enterContext(patch.object(selected, "SECURE_SHA", hashlib.sha256((fixture.cache / selected.SECURE).read_bytes()).hexdigest()))

            def capture(current):
                current.capture_calls += 1
                attempt = current.snapshots.capture(current.run, current.profile, 0, current.prepared,
                    shared_paths=current.selected, datapack_paths=current.datapack_paths)
                return attempt.require_mod_inputs(current.prepared)

            fixture.capture = MethodType(capture, fixture)
        return fixture

    def test_real_preparation_has_equal_content_across_private_roots_and_run_nonces(self):
        fixture = self.fixture()
        first = fixture.prepare()
        fixture.next_run()
        second = fixture.prepare()
        self.assertNotEqual(first.revision_id, second.revision_id)
        self.assertNotEqual(first.directory, second.directory)
        self.assertNotEqual(first.manifest["worldObservation"]["runId"], second.manifest["worldObservation"]["runId"])
        self.assertEqual(comparison.execution_fingerprint(first.manifest), comparison.execution_fingerprint(second.manifest))
        self.assertTrue(any(row["kind"] == "java-runtime" for row in first.manifest["files"]))

    def test_all_six_generated_routes_are_normalized_but_semantic_bytes_are_preserved(self):
        fixture = self.fixture(scripts=True, all_routes=True)
        first = fixture.prepare()
        fixture.next_run()
        second = fixture.prepare()
        for name in ("modInputs", "configurationInputs", "worldObservation", "selectedConfigurationInputs", "selectedScriptInputs", "datapackInputs"):
            self.assertIn(name, first.manifest)
        generated = {row["kind"] for row in first.manifest["files"] if row["kind"].endswith("-config")}
        self.assertTrue({"mod-route-config", "config-route-config", "world-observer-config", "selected-config-route-config",
                         "script-route-config", "datapack-route-config"} <= generated)
        expected = comparison.execution_fingerprint(first.manifest)
        self.assertEqual(expected, comparison.execution_fingerprint(second.manifest))
        value = first.manifest
        row = next(row for row in value["files"] if row["kind"] == "selected-kubejs-script")
        row["sha256"] = "1" * 64
        self.assertNotEqual(expected, comparison.execution_fingerprint(value))

    def test_order_and_original_libraries_mods_runtime_and_resource_authority_remain_significant(self):
        original = self.fixture().prepare().manifest
        expected = comparison.execution_fingerprint(original)
        for name in ("classpath", "modulePath", "loaderInputs"):
            changed = copy.deepcopy(original)
            self.assertGreater(len(changed[name]), 1)
            changed[name].reverse()
            with self.subTest(order=name):
                self.assertNotEqual(expected, comparison.execution_fingerprint(changed))
        for kind in ("version-metadata", "java-runtime", "mod", "world-observer-agent", "world-resource-sources"):
            changed = copy.deepcopy(original)
            row = next(row for row in changed["files"] if row["kind"] == kind)
            row["sha512"] = "e" * 128
            with self.subTest(kind=kind):
                self.assertNotEqual(expected, comparison.execution_fingerprint(changed))

    def test_unknown_recipe_field_kind_or_descriptor_alias_is_refused(self):
        original = self.fixture().prepare().manifest
        cases = []
        value = copy.deepcopy(original); value["futureRecipe"] = {}; cases.append(value)
        value = copy.deepcopy(original); value["files"][0]["kind"] = "unknown-input"; cases.append(value)
        value = copy.deepcopy(original); value["modInputs"]["policy"] = "unknown-policy"; cases.append(value)
        value = copy.deepcopy(original); value["worldObservation"]["policy"] = "neoforge-local-world-v4"; cases.append(value)
        value = copy.deepcopy(original); value["javaRuntime"]["publisherManifest"]["sha256"] = "f" * 64; cases.append(value)
        value = copy.deepcopy(original); next(row for row in value["files"] if row["kind"] == "world-observer-config")["sourcePath"] = "generated/unreviewed.conf"; cases.append(value)
        value = copy.deepcopy(original); value.pop("javaRuntime"); cases.append(value)
        value = copy.deepcopy(original); value["coverage"] = {"mods": "independent-neoforge-folder", "java": "independent-managed-image", "complete": False}; cases.append(value)
        for value in cases:
            with self.subTest(keys=list(value)), self.assertRaises(ValueError):
                comparison.execution_fingerprint(value)

    def test_actual_scope_receipts_ignore_only_generations_and_keep_result_order_hashes(self):
        fixture = self.fixture(scripts=True)
        revision = fixture.prepare()
        receipt = fixture.write_receipt(revision)
        recipe = revision.manifest["selectedScriptInputs"]
        expected = comparison.scripts_fingerprint(receipt["scopes"], engine_recipe=recipe)
        scopes, other = copy.deepcopy(receipt["scopes"]), copy.deepcopy(recipe)
        for scope in scopes.values():
            scope["generation"] += 50
        other.update(runId="c" * 32, profileId="d" * 32, slot=4, snapshotId="e" * 64, nonce="f" * 32, descriptorSha256="a" * 64)
        self.assertEqual(expected, comparison.scripts_fingerprint(scopes, engine_recipe=other))
        scopes["server"]["digest"] = "f" * 64
        self.assertNotEqual(expected, comparison.scripts_fingerprint(scopes, engine_recipe=other))
        for scope_change in ({"status": "partial"}, {"unknownCount": 1}, {"failedCount": 1}, {"generation": True}):
            invalid = copy.deepcopy(receipt["scopes"]); invalid["client"].update(scope_change)
            with self.subTest(change=scope_change), self.assertRaises(ValueError):
                comparison.scripts_fingerprint(invalid, engine_recipe=recipe)
        with self.assertRaises(ValueError):
            comparison.scripts_fingerprint(receipt["scopes"], engine_recipe={**recipe, "producerSha256": "0" * 64})

    def test_actual_no_engine_inventory_has_separate_recipe_and_no_unknown_allowance(self):
        value = self.fixture().prepare().manifest["selectedScriptPolicy"]
        self.assertEqual(value["status"], "not-required")
        digest = comparison.no_scripts_fingerprint(value)
        self.assertRegex(digest, r"^[a-f0-9]{64}$")
        for change in ({"status": "partial"}, {"engineCount": 1}, {"unknownCount": 1}, {"reasons": ["script-inventory-unavailable"]}, {"complete": True}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                comparison.no_scripts_fingerprint({**value, **change})


class LogicalResourceComparisonTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.contents = (b"first verified resource\n", b"second verified resource\n")

    def catalog(self, layout="joined"):
        providers = [{"kind": "copied-directory", "digest": "a" * 64}]
        logical, blobs = [], []
        carriers = {}
        for index, raw in enumerate(self.contents):
            carrier = b"".join(self.contents) if layout == "joined" else b"verified older padding\n" + raw
            carrier_hash = hashlib.sha256(carrier).hexdigest(); carriers[carrier_hash] = carrier
            digest = hashlib.sha256(raw).hexdigest()
            member = {"provider": 0, "sha256": digest, "size": len(raw)}
            logical.append({"key": f"owned:function/example{index}.mcfunction", "stack": [member], "winner": dict(member)})
            blobs.append({"sha256": digest, "size": len(raw), "containerSha256": carrier_hash,
                          "offset": sum(map(len, self.contents[:index])) if layout == "joined" else len(b"verified older padding\n")})
        return {"format": resources.FORMAT, "policy": resources.POLICY, "providers": providers, "resources": logical,
                "blobs": sorted(blobs, key=lambda value: value["sha256"]),
                "containers": [{"sha256": digest, "size": len(carriers[digest])} for digest in sorted(carriers)]}, carriers

    def read(self, value, carriers, name):
        directory = self.root / name
        raw = revisions._canonical(value) + b"\n"
        digest = hashlib.sha256(raw).hexdigest()
        path = directory / "resources/catalogs" / (digest + ".json")
        path.parent.mkdir(parents=True); path.write_bytes(raw)
        for key, content in carriers.items():
            path = directory / "resources/containers" / (key + ".bin")
            path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(content)
        expected = {"status": "partial" if any(p["kind"] == "unknown" for p in value["providers"]) else "observed",
                    "digest": digest, "resourceCount": len(value["resources"]),
                    "stackCount": sum(len(row["stack"]) for row in value["resources"]),
                    "providerCount": len(value["providers"]),
                    "unknownProviders": sum(p["kind"] == "unknown" for p in value["providers"])}
        return resources.read(directory, expected, Budget()), directory, expected

    def test_verified_different_storage_segmentation_has_same_content_and_warm_cache(self):
        first, _, _ = self.read(*self.catalog(), "first")
        second, root, expected = self.read(*self.catalog("split"), "second")
        self.assertNotEqual(first.signature, second.signature)
        self.assertEqual(first.content_digest, second.content_digest)
        self.assertRegex(first.content_digest, r"^[a-f0-9]{64}$")
        with patch.object(resources.route, "_bytes", side_effect=AssertionError("warm comparison cannot reread bodies")):
            self.assertIs(resources.read(root, expected, Budget(), second), second)

    def test_provider_order_recipe_stack_and_winner_are_never_flattened_away(self):
        catalog, carriers = self.catalog()
        catalog["providers"].append({"kind": "verified-kubejs", "digest": "b" * 64})
        catalog["resources"][0]["stack"].append({**catalog["resources"][0]["winner"], "provider": 1})
        first, _, _ = self.read(catalog, carriers, "baseline")
        for index, change in enumerate(("provider-order", "provider-kind", "provider-digest", "stack-order", "winner")):
            value = copy.deepcopy(catalog)
            if change == "provider-order": value["providers"].reverse()
            if change == "provider-kind": value["providers"][1]["kind"] = "captured-kubejs"
            if change == "provider-digest": value["providers"][1]["digest"] = "c" * 64
            if change == "stack-order": value["resources"][0]["stack"].reverse()
            if change == "winner": value["resources"][0]["winner"]["provider"] = 1
            with self.subTest(change=change):
                other, _, _ = self.read(value, carriers, f"changed-{index}")
                self.assertNotEqual(first.content_digest, other.content_digest)

    def test_unknown_provider_has_no_comparison_fingerprint(self):
        value = {"format": resources.FORMAT, "policy": resources.POLICY,
                 "providers": [{"kind": "unknown", "digest": None}], "resources": [], "containers": [], "blobs": []}
        result, _, _ = self.read(value, {}, "partial")
        self.assertIsNone(result.content_digest)

    def test_corrupt_physical_bytes_prevent_any_comparison_projection(self):
        value, carriers = self.catalog()
        key = next(iter(carriers)); carriers[key] = b"x" * len(carriers[key])
        with self.assertRaises(ValueError):
            self.read(value, carriers, "corrupt")


if __name__ == "__main__":
    unittest.main()
