"""Exercise the runner's real watchdog in isolated, short-lived processes."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest


PROJECT = Path(__file__).resolve().parents[1]


class TestSuiteRunnerTests(unittest.TestCase):
    def run_fixture(self, fixture, *, timeout=0.4, linger=0.65, discovery="return suite"):
        # A child keeps these deliberately short watchdogs separate from the
        # watchdog of the real suite that is running this regression test.
        with tempfile.TemporaryDirectory() as directory:
            report_path = Path(directory) / "tests.json"
            program = textwrap.dedent("""\
                import sys
                import time
                import unittest
                from tools import run_test_suite as runner
            """)
            program += textwrap.dedent(fixture) + "\n"
            program += "def discover(_start):\n" + textwrap.indent(textwrap.dedent(discovery), "    ") + "\n"
            program += textwrap.dedent(f"""\
                class ShortWatchdogResult(runner.TimedResult):
                    watchdog_timeout = {timeout!r}

                runner.TimedResult = ShortWatchdogResult
                runner.unittest.defaultTestLoader.discover = discover
                sys.argv = ['run_test_suite', '--output', sys.argv[1]]
                try:
                    code = runner.main()
                finally:
                    print('RUNNER_FINISHED', file=sys.stderr, flush=True)
                    time.sleep({linger!r})
                raise SystemExit(code)
            """)
            completed = subprocess.run(
                [sys.executable, "-c", program, str(report_path)], cwd=PROJECT,
                capture_output=True, text=True, timeout=20,
            )
            report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.exists() else None
        self.assertIn("RUNNER_FINISHED", completed.stderr, completed.stderr)
        self.assertNotIn("Timeout (", completed.stderr.split("RUNNER_FINISHED", 1)[1], completed.stderr)
        return completed, report

    def test_progressing_suite_can_outlive_watchdog_without_dumping(self):
        completed, report = self.run_fixture("""\
            class Healthy(unittest.TestCase):
                def runTest(self):
                    time.sleep(0.35)

            suite = unittest.TestSuite(Healthy() for _ in range(4))
        """, timeout=1.0, linger=1.25)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertNotIn("Timeout (", completed.stderr)
        self.assertEqual((report["tests"], report["passed"], report["failed"], report["errors"]), (4, 4, 0, 0))
        self.assertGreater(sum(item["seconds"] for item in report["slowest"]), 1.0)

    def test_stalled_case_still_emits_traceback_and_then_cleans_up(self):
        completed, report = self.run_fixture("""\
            class Slow(unittest.TestCase):
                def test_slow(self):
                    time.sleep(0.95)

            suite = unittest.defaultTestLoader.loadTestsFromTestCase(Slow)
        """)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("Timeout (", completed.stderr)
        self.assertIn("in test_slow", completed.stderr)
        self.assertEqual((report["tests"], report["passed"]), (1, 1))

    def test_class_fixture_between_cases_remains_covered(self):
        completed, report = self.run_fixture("""\
            class First(unittest.TestCase):
                def runTest(self):
                    pass

            class SlowFixture(unittest.TestCase):
                @classmethod
                def setUpClass(cls):
                    time.sleep(0.95)

                def runTest(self):
                    pass

            suite = unittest.TestSuite([First(), SlowFixture()])
        """)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("Timeout (", completed.stderr)
        self.assertIn("in setUpClass", completed.stderr)
        self.assertEqual((report["tests"], report["passed"]), (2, 2))

    def test_failed_case_preserves_nonzero_exit_and_report(self):
        completed, report = self.run_fixture("""\
            class Failing(unittest.TestCase):
                def runTest(self):
                    self.fail('expected runner fixture failure')

            suite = unittest.TestSuite([Failing()])
        """)
        self.assertEqual(completed.returncode, 1, completed.stderr)
        self.assertNotIn("Timeout (", completed.stderr)
        self.assertEqual((report["tests"], report["passed"], report["failedCases"], report["failed"]), (1, 0, 1, 1))
        self.assertIn("expected runner fixture failure", report["failures"][0]["traceback"])

    def test_discovery_exception_preserves_failure_and_cancels_watchdog(self):
        completed, report = self.run_fixture("", discovery="raise RuntimeError('expected discovery failure')")
        self.assertEqual(completed.returncode, 1, completed.stderr)
        self.assertIn("RuntimeError: expected discovery failure", completed.stderr)
        self.assertNotIn("Timeout (", completed.stderr)
        self.assertIsNone(report)


if __name__ == "__main__":
    unittest.main()
