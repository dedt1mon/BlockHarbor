"""The genuine comparison report cannot broaden its controlled execution scope."""

from contextlib import redirect_stderr, redirect_stdout
import copy
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from launcher import run_composition, run_current_comparison as comparison
from tools import verify_m2_current_comparison as verifier


def pair(*, changed=False):
    left = {name: comparison.Component("observed", "a" * 64) for name in comparison.COMPONENTS}
    left["execution"] = comparison.Component("partial")
    right = dict(left)
    if changed:
        right["worldResources"] = comparison.Component("observed", "b" * 64)
    return comparison.compare(comparison.Projection(left), comparison.Projection(right))


def prepared_pair(*, phase=1):
    return [{"active": {"runId": f"{i + 1:032x}", "profile": f"{i + 11:032x}"},
             "slot": 0, "child": SimpleNamespace(pid=1000 + i, poll=lambda: None),
             "phases": [{"index": phase, "worldState": "open", "worldSessionId": f"{phase * 10 + i:032x}",
                         "appliedGeneration": 1, "effectiveStatus": "observed"}]} for i in range(2)]


def current_state(prepared, *, partial_scripts=False):
    items = []
    for i, p in enumerate(prepared):
        phase = p["phases"][-1]
        context = run_composition.Binding(p["active"]["runId"], p["active"]["profile"], 0,
            "a" * 64, f"{i + 101:064x}", phase["worldSessionId"], 10, p["child"].pid, str(10000 + i))
        evidence = {}
        for name in comparison.COMPONENTS:
            partial = partial_scripts and i == 0 and name == "scripts"
            evidence[name] = run_composition.Evidence(run_composition.COMPONENT_POLICIES[name],
                "partial" if partial else "observed", None if name == "execution" else 1,
                "b" * 64, 1, 0 if partial else 1, 1 if partial else 0)
        items.append({"runId": context.run_id, "profileId": context.profile_id, "slot": 0,
            "state": "open", "worldSessionId": phase["worldSessionId"],
            "appliedResources": {"generation": 1, "effectiveResources": {"status": "observed"}},
            "composition": run_composition.assemble(context, evidence)})
    return {"format": verifier.worlds.FORMAT, "items": items}


class ControlledObserver:
    def __init__(self, states, comparisons):
        self.states, self.comparisons = states, comparisons
        self.state_calls = self.compare_calls = 0

    def state(self, active):
        value = self.states[min(self.state_calls, len(self.states) - 1)]
        self.state_calls += 1
        return value

    def compare(self, active, left, right):
        value = self.comparisons[min(self.compare_calls, len(self.comparisons) - 1)]
        self.compare_calls += 1
        return value


class PollClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = 0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        self.sleeps += 1


class CoherentCurrentComparisonTests(unittest.TestCase):
    def test_partial_scripts_after_successful_comparison_need_complete_snapshot(self):
        prepared = prepared_pair()
        partial = current_state(prepared, partial_scripts=True)
        complete = current_state(prepared)
        observer = ControlledObserver([partial, complete], [pair()])
        original = copy.deepcopy([partial, complete])
        self.assertEqual(verifier._compare(observer, prepared), pair())
        clock = PollClock()
        with patch.object(verifier.m1, "time", clock):
            state, value = verifier._coherent_current(observer, prepared, pair()["components"])
        self.assertIs(state, complete)
        self.assertEqual(value, pair())
        self.assertEqual((observer.state_calls, observer.compare_calls, clock.sleeps), (2, 3, 1))
        self.assertEqual([partial, complete], original)
        self.assertEqual(len(verifier._assert_distinct_identities(state, prepared)), 2)

    def test_comparison_readiness_can_lag_a_complete_state(self):
        prepared = prepared_pair()
        complete = current_state(prepared)
        observer = ControlledObserver([complete], [comparison.unavailable(), pair()])
        clock = PollClock()
        with patch.object(verifier.m1, "time", clock):
            state, value = verifier._coherent_current(observer, prepared, pair()["components"])
        self.assertIs(state, complete)
        self.assertEqual(value, pair())
        self.assertEqual((observer.state_calls, observer.compare_calls, clock.sleeps), (2, 2, 1))

    def test_ready_state_and_comparison_cannot_be_combined_from_different_attempts(self):
        prepared = prepared_pair()
        first = current_state(prepared)
        partial = current_state(prepared, partial_scripts=True)
        accepted = current_state(prepared)
        observer = ControlledObserver([first, partial, accepted], [comparison.unavailable(), pair(), pair()])
        clock = PollClock()
        with patch.object(verifier.m1, "time", clock):
            state, value = verifier._coherent_current(observer, prepared, pair()["components"])
        self.assertIs(state, accepted)
        self.assertEqual(value, pair())
        self.assertEqual((observer.state_calls, observer.compare_calls, clock.sleeps), (3, 3, 2))

    def test_persistent_state_or_comparison_mismatch_keeps_one_deadline_and_last_reads(self):
        for unavailable_part in ("state", "comparison"):
            with self.subTest(unavailable_part=unavailable_part):
                prepared = prepared_pair()
                state = current_state(prepared, partial_scripts=unavailable_part == "state")
                value = pair(changed=unavailable_part == "comparison")
                observer, clock = ControlledObserver([state], [value]), PollClock()
                with patch.object(verifier.m1, "time", clock), self.assertRaises(AssertionError) as failed:
                    verifier._coherent_current(observer, prepared, pair()["components"])
                recorded = json.loads(str(failed.exception).split("\nLast current checkpoint: ", 1)[1])
                self.assertEqual(recorded, {"state": state, "comparison": value})
                self.assertGreaterEqual(clock.now, 40)
                self.assertLess(clock.now, 40.15)
                self.assertEqual(observer.state_calls, observer.compare_calls)
                self.assertEqual(observer.state_calls, clock.sleeps)

    def test_complete_wrong_world_never_satisfies_current_phase(self):
        prepared = prepared_pair()
        other = prepared_pair(phase=7)
        state = current_state(other)
        observer, clock = ControlledObserver([state], [pair()]), PollClock()
        with patch.object(verifier.m1, "time", clock), self.assertRaises(AssertionError) as failed:
            verifier._coherent_current(observer, prepared, pair()["components"])
        recorded = json.loads(str(failed.exception).split("\nLast current checkpoint: ", 1)[1])
        self.assertEqual(recorded["state"], state)
        self.assertEqual(observer.state_calls, observer.compare_calls)
        self.assertGreaterEqual(clock.now, 40)
        self.assertLess(clock.now, 40.15)

    def test_colliding_digest_or_world_identity_fails_after_readiness_without_retry(self):
        for collision in ("digest", "world"):
            with self.subTest(collision=collision):
                prepared = prepared_pair()
                if collision == "world":
                    prepared[1]["phases"][-1]["worldSessionId"] = prepared[0]["phases"][-1]["worldSessionId"]
                state = current_state(prepared)
                if collision == "digest":
                    state["items"][1]["composition"]["digest"] = state["items"][0]["composition"]["digest"]
                observer, clock = ControlledObserver([state], [pair()]), PollClock()
                with patch.object(verifier.m1, "time", clock):
                    accepted, _ = verifier._coherent_current(observer, prepared, pair()["components"])
                    with self.assertRaises(AssertionError) as failed:
                        verifier._assert_distinct_identities(accepted, prepared)
                recorded = json.loads(str(failed.exception).split("\nAccepted public state: ", 1)[1])
                self.assertEqual(recorded, state)
                self.assertEqual((observer.state_calls, observer.compare_calls, clock.sleeps), (1, 1, 0))

    def test_reopened_identity_reuse_fails_with_the_accepted_snapshot(self):
        first_prepared = prepared_pair()
        first = verifier._assert_distinct_identities(current_state(first_prepared), first_prepared)
        prepared = prepared_pair(phase=7)
        prepared[0]["phases"][-1]["worldSessionId"] = first[0]["worldSessionId"]
        state = current_state(prepared)
        observer, clock = ControlledObserver([state], [pair()]), PollClock()
        with patch.object(verifier.m1, "time", clock):
            accepted, _ = verifier._coherent_current(observer, prepared, pair()["components"])
            with self.assertRaises(AssertionError) as failed:
                verifier._assert_reopened_identities(accepted, prepared, first)
        recorded = json.loads(str(failed.exception).split("\nAccepted public state: ", 1)[1])
        self.assertEqual(recorded, state)
        self.assertEqual((observer.state_calls, observer.compare_calls, clock.sleeps), (1, 1, 0))

    def test_forged_comparison_authority_is_not_retried_until_success(self):
        for partial in (False, True):
            with self.subTest(partial_state=partial):
                prepared = prepared_pair()
                forged = {**pair(), "shareable": True}
                states = [current_state(prepared, partial_scripts=partial), current_state(prepared)]
                observer, clock = ControlledObserver(states, [forged, pair()]), PollClock()
                with patch.object(verifier.m1, "time", clock), self.assertRaises(ValueError):
                    verifier._coherent_current(observer, prepared, pair()["components"])
                self.assertEqual((observer.state_calls, observer.compare_calls, clock.sleeps), (1, 1, 0))


class CurrentComparisonVerifierTests(unittest.TestCase):
    def test_controlled_execution_stays_unknown_with_four_confirmed_components(self):
        value = pair()
        expected = {"execution": "unknown", **dict.fromkeys(verifier.COMPONENTS, "exact")}
        self.assertIs(verifier._checked(value, expected), value)
        self.assertEqual(value["compositionMatch"], "unknown")
        self.assertFalse(verifier.SCOPE["productionExecutionComparison"])
        self.assertFalse(verifier.SCOPE["minecraftMainInvoked"])
        self.assertEqual(verifier.SCOPE["liveWorldAcceptance"], "NOT_RUN")

    def test_genuine_resource_difference_is_independent_of_controlled_execution(self):
        value = pair(changed=True)
        self.assertIs(verifier._checked(value, value["components"]), value)
        self.assertEqual(value["compositionMatch"], "different")

    def test_full_exact_cannot_be_substituted_for_controlled_recipe(self):
        projection = comparison.Projection({name: comparison.Component("observed", "a" * 64)
                                           for name in comparison.COMPONENTS})
        exact = comparison.compare(projection, projection)
        with self.assertRaises(AssertionError):
            verifier._checked(exact, exact["components"])

    def test_forged_result_unknown_schema_private_fields_and_authority_are_rejected(self):
        for change in (lambda value: value.update(compositionMatch="exact"),
                       lambda value: value.update(shareable=True),
                       lambda value: value.update(shareable=0),
                       lambda value: value.update(compatibility="confirmed"),
                       lambda value: value.update(policy="unknown-policy"),
                       lambda value: value.update(digest="PRIVATE"),
                       lambda value: value["components"].update(script="exact"),
                       lambda value: value["reasons"].append("PRIVATE")):
            value = copy.deepcopy(pair())
            change(value)
            with self.subTest(change=change), self.assertRaises((ValueError, AssertionError)):
                verifier._checked(value, pair()["components"])

    def test_cli_resolves_jdk_name_before_running_consumers(self):
        with tempfile.TemporaryDirectory() as directory:
            output = str(Path(directory) / "verification.json")
            stream = io.StringIO()
            with patch.object(verifier.sys, "argv", ["verify", "--java", "java", "--output", output]), \
                 patch.object(verifier.shutil, "which", return_value="/owned/full-jdk/bin/java") as which, \
                 patch.object(verifier, "verify", return_value={"status": "passed", "checks": list(verifier.CHECKS)}) as run, \
                 redirect_stdout(stream):
                self.assertEqual(verifier.main(), 0)
            self.assertEqual(run.call_args.args[0], "/owned/full-jdk/bin/java")
            self.assertEqual(which.call_args.args, ("java",))
            self.assertIn('"status": "passed"', stream.getvalue())

    def test_missing_jdk_is_a_failure_before_any_receipt_or_process_work(self):
        with patch.object(verifier.sys, "argv", ["verify", "--java", "missing-java"]), \
             patch.object(verifier.shutil, "which", return_value=None), \
             patch.object(verifier, "verify") as run, redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stopped:
            verifier.main()
        self.assertEqual(stopped.exception.code, 2)
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
