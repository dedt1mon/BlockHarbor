"""M1 report capture keeps authenticated freshness and exports no identities."""

import copy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from launcher import lifecycle, product, run_composition as composition
from launcher import run_composition_diagnostics as diagnostics
from launcher import run_world_observation as worlds
from launcher.store import Store
import test_execution_world_route as fixture


PROFILE = "a" * 32
BUILD = "1234567890abcdef1234567890abcdef12345678"


def public_window(*, run="b" * 32, profile=PROFILE, slot=0):
    binding = composition.Binding(run, profile, slot, "1" * 64, "2" * 64,
                                  "c" * 32, 7, 912345, "9876123450")
    evidence = {key: composition.Evidence(policy, "observed", None if key == "execution" else 3,
                                          "3" * 64, 1, 1, 0)
                for key, policy in composition.COMPONENT_POLICIES.items()}
    value = composition.assemble(binding, evidence)
    return {"runId": run, "profileId": profile, "slot": slot, "snapshotId": binding.snapshot_id,
            "state": "open", "worldSessionId": binding.world_session_id, "composition": value,
            "appliedResources": {"status": "applied", "generation": 3,
                "selectedInputs": fixture.unavailable_inputs(), "effectiveResources": {
                    "status": "observed", "digest": "4" * 64, "resourceCount": 3,
                    "stackCount": 4, "providerCount": 2, "unknownProviders": 0}},
            "serverConfig": {"status": "observed", "generation": 3, "digest": "5" * 64}}


def active(item):
    return {"profile": item["profileId"], "runId": item["runId"], "slot": item["slot"],
            "stage": "game", "processAlive": True, "process": {"pid": 912345, "birth": "9876123450"},
            "session": "PRIVATE-SESSION", "command": "PRIVATE-COMMAND"}


class ProjectionTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(product, "_identity", product.make_identity("development", BUILD)))
        self.window = public_window()

    def capture(self, items=None, runs=None, profile=PROFILE):
        items = [self.window] if items is None else items
        service = Mock()
        service.state.return_value = {"format": worlds.FORMAT, "items": items}
        runs = [active(item) for item in items] if runs is None else runs
        before = copy.deepcopy(items)
        result = diagnostics.capture(service, lambda: runs, profile)
        service.state.assert_called_once_with(runs)
        self.assertEqual(items, before)
        return result

    def test_complete_projection_has_only_bounded_public_evidence_and_exact_build(self):
        result = self.capture()
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["reasons"], [])
        self.assertEqual(result["build"]["commit"], BUILD)
        self.assertEqual(result["build"]["profile"], "development")
        self.assertEqual(result["freshness"], "validated-at-capture")
        self.assertEqual(result["windows"][0]["sequence"], 7)
        self.assertEqual(result["windows"][0]["generations"]["worldResources"], 3)
        self.assertEqual(result["windows"][0]["resourceCounts"], {
            "resourceCount": 3, "stackCount": 4, "providerCount": 2, "unknownProviders": 0})
        self.assertFalse(result["shareable"])
        self.assertEqual(result["compatibility"], "unconfirmed")
        raw = json.dumps(result)
        for secret in (PROFILE, "b" * 32, "c" * 32, "1" * 64, "2" * 64, "3" * 64, "4" * 64,
                       "5" * 64, "912345", "9876123450", "PRIVATE-SESSION", "PRIVATE-COMMAND",
                       '"pid"', '"digest"', '"worldSessionId"'):
            self.assertNotIn(secret, raw)

    def test_partial_provider_and_missing_configs_never_become_complete(self):
        value = self.window["composition"]
        value["components"].update(worldResources="partial", sharedConfigs="unavailable")
        value["generations"]["sharedConfigs"] = None
        value.update(status="partial", reasons=["configs-unconfirmed", "worldResources-partial"])
        self.window["appliedResources"]["effectiveResources"].update(
            status="partial", resourceCount=0, stackCount=0, unknownProviders=1)
        result = self.capture()
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["reasons"], value["reasons"])
        self.assertEqual(result["windows"][0]["resourceCounts"]["unknownProviders"], 1)

    def test_forged_complete_unknown_schema_bad_counts_and_wrong_generation_are_unavailable(self):
        changes = (
            lambda w: w["composition"]["components"].update(sharedConfigs="unavailable"),
            lambda w: w["composition"].update(reasons=["PRIVATE-REASON"]),
            lambda w: w["composition"].update(policy="future-policy"),
            lambda w: w["composition"].update(worldSessionId="d" * 32),
            lambda w: w["composition"]["generations"].update(sharedConfigs=True),
            lambda w: w["composition"]["components"].update(scripts="future-complete"),
            lambda w: w["composition"].update(private="PRIVATE-CONTENT"),
            lambda w: w["appliedResources"]["effectiveResources"].update(unknownProviders=1),
            lambda w: w["appliedResources"]["effectiveResources"].update(resourceCount=32769),
            lambda w: w["appliedResources"].update(generation=4),
            lambda w: w["serverConfig"].update(generation=4),
        )
        for change in changes:
            window = copy.deepcopy(self.window)
            change(window)
            with self.subTest(change=change):
                result = self.capture([window])
                self.assertEqual(result["status"], "unavailable")
                self.assertEqual(result["reasons"], ["invalid-observation"])
                self.assertTrue(all(v is None for v in result["windows"][0]["generations"].values()))
                self.assertNotIn("PRIVATE", json.dumps(result))

    def test_another_profile_is_still_polled_but_not_exported_and_windows_are_independent(self):
        second = public_window(run="d" * 32, slot=1)
        second["composition"] = composition.unavailable()
        second["state"] = "closed"
        other = public_window(run="e" * 32, profile="f" * 32)
        result = self.capture([other, second, self.window])
        self.assertEqual(result["status"], "partial")
        self.assertEqual([w["slot"] for w in result["windows"]], [0, 1])
        self.assertEqual([w["status"] for w in result["windows"]], ["complete", "unavailable"])
        self.assertEqual(result["windows"][1]["worldState"], "closed")
        self.assertNotIn("f" * 32, json.dumps(result))

    def test_missing_observer_or_run_never_claims_an_empty_complete_set(self):
        runs = Mock(side_effect=AssertionError("No observer must not access run inventory"))
        result = diagnostics.capture(None, runs, PROFILE)
        self.assertEqual(result["reasons"], ["observer-unavailable"])
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(self.capture([])["reasons"], ["no-active-runs"])
        missing = self.capture([], [active(self.window)])
        self.assertEqual(missing["reasons"], ["observation-unavailable"])
        self.assertEqual(missing["windows"][0]["slot"], 0)

    def test_oversized_or_ambiguous_inventory_cannot_be_truncated_to_positive_windows(self):
        for runs in ([active(self.window)] * (worlds.MAX_RUNS + 1), [active(self.window)] * 2):
            service = Mock()
            result = diagnostics.capture(service, lambda: runs, PROFILE)
            self.assertEqual(result["status"], "unavailable")
            self.assertEqual(result["windows"], [])
            service.state.assert_not_called()

    def test_local_failures_drop_prior_success_without_leaking_exception_or_swallowing_cancel(self):
        service = Mock()
        service.state.side_effect = [
            {"format": worlds.FORMAT, "items": [self.window]},
            OSError("/private/secret accessToken=DO-NOT-EXPORT"),
        ]
        runs = lambda: [active(self.window)]
        self.assertEqual(diagnostics.capture(service, runs, PROFILE)["status"], "complete")
        failed = diagnostics.capture(service, runs, PROFILE)
        self.assertEqual(failed["status"], "unavailable")
        self.assertEqual(failed["windows"], [])
        self.assertNotIn("DO-NOT-EXPORT", json.dumps(failed))
        service.state.side_effect = lifecycle.OperationCancelled()
        with self.assertRaises(lifecycle.OperationCancelled):
            diagnostics.capture(service, runs, PROFILE)


class CurrentServiceTests(fixture.WorldFixture):
    def setUp(self):
        super().setUp()
        self.revision = self.prepare()
        self.bind(self.revision)
        self.service = worlds.WorldObservations(self.root)

    def summary(self):
        return diagnostics.capture(self.service, lambda: [self.active], self.profile)

    def publish(self, sequence, *, world="d" * 32, state="open"):
        self.report(self.revision, sequence=sequence, state=state, world=world if state == "open" else None)
        return self.summary()

    def test_real_reader_requires_progress_expires_and_rebinds_after_world_close(self):
        first = self.publish(1)
        self.assertEqual(first["status"], "unavailable")
        self.now += .2
        fresh = self.publish(2)
        self.assertEqual(fresh["status"], "partial")
        self.assertEqual(fresh["windows"][0]["worldState"], "open")
        self.assertIn("resources-unconfirmed", fresh["reasons"])
        self.now += worlds.TTL_SECONDS + .1
        self.assertEqual(self.summary()["status"], "unavailable")
        self.assertEqual(self.publish(3)["status"], "partial")
        closed = self.publish(4, state="closed")
        self.assertEqual(closed["status"], "unavailable")
        self.assertEqual(closed["windows"][0]["worldState"], "closed")
        reopened = self.publish(5, world="e" * 32)
        self.assertEqual(reopened["status"], "partial")
        self.assertEqual(reopened["windows"][0]["sequence"], 5)
        self.assertNotIn("d" * 32, json.dumps(reopened))
        self.assertNotIn("e" * 32, json.dumps(reopened))

    def test_launcher_reader_restart_needs_new_sequence_and_does_not_restore_saved_claim(self):
        self.publish(1)
        self.assertEqual(self.publish(2)["status"], "partial")
        self.service = worlds.WorldObservations(self.root)
        self.assertEqual(self.summary()["status"], "unavailable")
        self.assertEqual(self.summary()["status"], "unavailable")
        self.assertEqual(self.publish(3)["status"], "partial")
        self.active["processAlive"] = False
        final = self.summary()
        self.assertEqual(final["status"], "unavailable")
        self.assertEqual(final["windows"], [])


class ExistingDiagnosticsHandlerTests(unittest.TestCase):
    def test_existing_analysis_and_export_use_backend_capture_without_frontend_evidence(self):
        import main
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        store = Store(root)
        profile = store.create("PRIVATE-PROFILE-NAME", "1.21.1", "neoforge")
        app = main.App.__new__(main.App)
        app.store, app.game_exit = store, None
        app.coordinator = SimpleNamespace(active_runs=Mock(return_value=[]), close=Mock())
        app.world_observations = Mock()
        app.world_observations.state.return_value = {"format": worlds.FORMAT, "items": []}
        result = app._feature_action("diagnostics", {"id": profile,
            "currentComposition": {"status": "complete", "secret": "FRONTEND-FORGED"}})
        exported = json.loads(result["report"])
        summary = result["currentComposition"]
        self.assertEqual(exported["currentComposition"], summary)
        self.assertEqual(summary["status"], "unavailable")
        self.assertEqual(summary["reasons"], ["no-active-runs"])
        self.assertIn("findings", exported)
        self.assertIn("logs", exported)
        self.assertNotIn("FRONTEND-FORGED", result["report"])
        self.assertNotIn("PRIVATE-PROFILE-NAME", result["report"])
        self.assertNotIn(str(root), result["report"])
        app.coordinator.active_runs.assert_called_once_with()
        app.world_observations.state.assert_called_once_with([])


if __name__ == "__main__":
    unittest.main()
