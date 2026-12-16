"""The live comparison supplements owned snapshots and grants no copy authority."""

import copy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import main
from launcher import lifecycle, run_current_comparison, run_snapshots, sessions


class CurrentComparisonApiTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.service = run_snapshots.RunSnapshots(self.root)
        self.profile = "d" * 32
        self.ids = [char * 32 for char in "abc"]
        folder = self.root / "instances" / self.profile
        (folder / "mods").mkdir(parents=True)
        (folder / "mods" / "local.jar").write_bytes(b"selected input fixture")
        runtime = {"minecraft": "1.21.1", "loader": "neoforge", "loaderVersion": "21.1.267",
                   "installedId": "neoforge-21.1.267"}
        prepared = SimpleNamespace(instance=folder, runtime_identity=lambda: dict(runtime))
        self.active = []
        self.identities = {}
        for slot, run_id in enumerate(self.ids):
            identity = {"pid": 12000 + slot, "birth": str(30000 + slot)}
            self.identities[identity["pid"]] = identity
            captured = self.service.capture(run_id, self.profile, slot, prepared)
            captured.recheck()
            self.assertTrue(self.service.attach(run_id, self.profile, slot, identity))
            self.active.append({"runId": run_id, "profile": self.profile, "slot": slot,
                                "stage": "game", "process": identity, "processAlive": True,
                                "ownerLive": True})
        self.enterContext(patch.object(sessions, "process_identity", side_effect=self.identities.get))
        self.app = main.App.__new__(main.App)
        self.app.scope = lifecycle.CancellationScope()
        self.app.run_snapshots = self.service
        self.app.coordinator = SimpleNamespace(active_runs=Mock(return_value=self.active), close=Mock())
        self.observer = Mock()
        self.app.world_observations = self.observer
        self.observer.compare.return_value = run_current_comparison.unavailable()

    def params(self, **changes):
        return {"requiredRunId": self.ids[0], "candidateRunId": self.ids[1], **changes}

    def compare(self, **changes):
        return self.app.action("compareRunSnapshots", self.params(**changes))

    @staticmethod
    def current(**changes):
        values = {name: "exact" for name in run_current_comparison.COMPONENTS}
        values.update(changes)
        states = list(values.values())
        match = ("different" if "different" in states else "exact" if all(s == "exact" for s in states)
                 else "unavailable" if all(s == "unavailable" for s in states) else "unknown")
        return {"format": run_current_comparison.FORMAT, "policy": run_current_comparison.POLICY,
                "compositionMatch": match, "components": values,
                "reasons": sorted(name + "-" + state for name, state in values.items() if state != "exact"),
                "compatibility": "unconfirmed", "shareable": False}

    def test_selected_inputs_remain_exact_when_current_values_differ_or_are_unknown(self):
        saved = self.service.compare(self.ids[0], self.ids[1], self.active)
        for current in (self.current(), self.current(sharedConfigs="different"),
                        self.current(worldResources="unknown"), run_current_comparison.unavailable()):
            with self.subTest(current=current["compositionMatch"]):
                self.observer.compare.return_value = current
                result = self.compare()
                self.assertEqual({key: value for key, value in result.items() if key != "currentComposition"}, saved)
                self.assertEqual(result["compositionMatch"], "exact")
                self.assertEqual(result["currentComposition"], current)
                self.assertFalse(result["shareable"])
                self.assertEqual(result["compatibility"], "unconfirmed")
                self.assertNotIn("complete", result["currentComposition"])
                self.assertIsNot(result["currentComposition"], current)
                self.assertIsNot(result["currentComposition"]["components"], current["components"])

    def test_observer_receives_whole_inventory_and_exact_run_pair_including_same_profile_slots(self):
        self.observer.compare.return_value = self.current()
        result = self.compare(candidateRunId=self.ids[2])
        self.observer.compare.assert_called_once_with(self.active, self.ids[0], self.ids[2])
        self.assertIs(self.observer.compare.call_args.args[0], self.active)
        self.assertEqual(len(self.observer.compare.call_args.args[0]), 3)
        self.app.coordinator.active_runs.assert_called_once_with()
        self.assertEqual(result["currentComposition"]["compositionMatch"], "exact")

    def test_missing_observer_or_local_read_failure_cannot_promote_selected_match(self):
        for missing in ("absent", "none"):
            with self.subTest(missing=missing):
                if missing == "absent":
                    del self.app.world_observations
                else:
                    self.app.world_observations = None
                result = self.compare()
                self.assertEqual(result["compositionMatch"], "exact")
                self.assertEqual(result["currentComposition"], run_current_comparison.unavailable())
        self.observer.compare.assert_not_called()
        self.app.world_observations = self.observer
        for error in (OSError("private path"), ValueError("private token"), TypeError("bad evidence"),
                      KeyError("private field"), AttributeError("legacy observer")):
            with self.subTest(error=type(error).__name__):
                self.observer.compare.side_effect = error
                result = self.compare()
                self.assertEqual(result["currentComposition"], run_current_comparison.unavailable())
                self.assertNotIn("private", json.dumps(result))

    def test_invalid_optional_reports_are_replaced_without_leaking_private_fields(self):
        exact = self.current()
        unknown = self.current(scripts="unknown")
        invalid = [None, [], "exact", {}, {**exact, "path": "C:/private/value"},
                   {**exact, "policy": "future"}, {**exact, "shareable": 0},
                   {**exact, "compatibility": "confirmed"}, {**exact, "reasons": ["private"]},
                   {**unknown, "compositionMatch": "exact"},
                   {**exact, "components": {**exact["components"], "worldResources": "observed"}}]
        for report in invalid:
            with self.subTest(report=report):
                self.observer.compare.return_value = report
                result = self.compare()
                self.assertEqual(result["compositionMatch"], "exact")
                self.assertEqual(result["currentComposition"], run_current_comparison.unavailable())
                self.assertNotIn("private", json.dumps(result))

    def test_unowned_or_stopped_snapshot_is_rejected_before_current_observation(self):
        for params in (self.params(requiredRunId="e" * 32), self.params(candidateRunId="../private"),
                       self.params(requiredRunId=True), self.params(candidateRunId=None)):
            with self.subTest(params=params), self.assertRaises(ValueError):
                self.app.action("compareRunSnapshots", params)
        changed = copy.deepcopy(self.active)
        changed[1]["processAlive"] = False
        self.app.coordinator.active_runs.return_value = changed
        with self.assertRaises(ValueError):
            self.compare()
        self.observer.compare.assert_not_called()

    def test_extra_client_authority_is_rejected_without_inventory_or_observer_reads(self):
        for params in (None, [], {}, self.params(manifest={}), self.params(path="/private"),
                       self.params(currentComposition=self.current()), self.params(snapshotId="f" * 64)):
            with self.subTest(params=params), self.assertRaises(ValueError):
                self.app.action("compareRunSnapshots", params)
        self.app.coordinator.active_runs.assert_not_called()
        self.observer.compare.assert_not_called()

    def test_stable_and_cancelled_requests_do_not_read_current_observations(self):
        self.app.run_snapshots = None
        with self.assertRaises(ValueError):
            self.compare()
        self.app.run_snapshots = self.service
        self.app.scope.cancel()
        with self.assertRaises(lifecycle.OperationCancelled):
            self.compare()
        self.app.coordinator.active_runs.assert_not_called()
        self.observer.compare.assert_not_called()

    def test_cancellation_after_saved_comparison_propagates_from_current_observer(self):
        cancelled = lifecycle.OperationCancelled("current comparison cancelled")
        self.observer.compare.side_effect = cancelled
        with patch.object(self.service, "compare", wraps=self.service.compare) as saved:
            with self.assertRaises(lifecycle.OperationCancelled) as caught:
                self.compare()
            saved.assert_called_once_with(self.ids[0], self.ids[1], self.active)
        self.observer.compare.assert_called_once_with(self.active, self.ids[0], self.ids[1])
        self.assertIs(caught.exception, cancelled)


if __name__ == "__main__":
    unittest.main()
