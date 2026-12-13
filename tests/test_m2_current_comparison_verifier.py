"""The genuine comparison report cannot broaden its controlled execution scope."""

from contextlib import redirect_stderr, redirect_stdout
import copy
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from launcher import run_current_comparison as comparison
from tools import verify_m2_current_comparison as verifier


def pair(*, changed=False):
    left = {name: comparison.Component("observed", "a" * 64) for name in comparison.COMPONENTS}
    left["execution"] = comparison.Component("partial")
    right = dict(left)
    if changed:
        right["worldResources"] = comparison.Component("observed", "b" * 64)
    return comparison.compare(comparison.Projection(left), comparison.Projection(right))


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
