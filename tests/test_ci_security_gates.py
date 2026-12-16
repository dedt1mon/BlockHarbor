"""Exercise required-check failure handling and the release's security boundary.

The tiny readers below inspect this repository's fixed workflow structure; they
are not a YAML parser. The executable aggregate scripts are tested directly, so
these regressions need no additional application/runtime dependency.
"""

import contextlib
import io
import itertools
import os
from pathlib import Path
import re
import textwrap
import unittest
from unittest.mock import patch


WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
RESULTS = ("success", "failure", "cancelled", "skipped", "", "unknown")


def workflow(name):
    return (WORKFLOWS / name).read_text(encoding="utf-8")


def job(source, name):
    jobs = source.split("\njobs:\n", 1)[1]
    match = re.search(r"^  " + re.escape(name) + r":\n(.*?)(?=^  [a-z][a-z0-9-]*:\n|\Z)",
                      jobs, re.M | re.S)
    if not match:
        raise AssertionError("Missing workflow job: " + name)
    return match.group(1)


def field(source, name):
    match = re.search(r"^    " + re.escape(name) + r": (.*)$", source, re.M)
    if not match:
        raise AssertionError("Missing job field: " + name)
    return match.group(1)


def needs(source):
    raw = field(source, "needs")
    if not raw.startswith("[") or not raw.endswith("]"):
        raise AssertionError("Expected an explicit dependency list")
    return {value.strip() for value in raw[1:-1].split(",")}


def script(source):
    matches = re.findall(r"^        run: \|\n((?:          [^\n]*\n|\n)+)", source, re.M)
    if len(matches) != 1:
        raise AssertionError("Expected one explicit aggregate script")
    return textwrap.dedent(matches[0])


class AggregateResultsTests(unittest.TestCase):
    def execute(self, filename, name, environment):
        source = script(job(workflow(filename), name))
        output = io.StringIO()
        with patch.dict(os.environ, environment), contextlib.redirect_stdout(output):
            exec(compile(source, filename + ":" + name, "exec"), {})
        return output.getvalue()

    def test_security_gate_accepts_only_success(self):
        for result in RESULTS:
            with self.subTest(result=result):
                if result == "success":
                    self.assertIn("passed", self.execute("security-audit.yml", "security-gate",
                                                         {"ANALYSIS_RESULT": result}))
                else:
                    with self.assertRaises(SystemExit):
                        self.execute("security-audit.yml", "security-gate", {"ANALYSIS_RESULT": result})

    def test_validation_gate_requires_both_platforms_even_after_failure_or_skip(self):
        for linux, windows in itertools.product(RESULTS, repeat=2):
            with self.subTest(linux=linux, windows=windows):
                environment = {"LINUX_RESULT": linux, "WINDOWS_RESULT": windows}
                if linux == windows == "success":
                    self.assertIn("passed", self.execute("audit-validation.yml", "validation-gate", environment))
                else:
                    with self.assertRaises(SystemExit):
                        self.execute("audit-validation.yml", "validation-gate", environment)


class WorkflowTrustTests(unittest.TestCase):
    def test_required_checks_have_stable_names_and_unfiltered_pr_triggers(self):
        for filename, identifier, name, dependencies in (
            ("security-audit.yml", "security-gate", "Security gate", {"analysis"}),
            ("audit-validation.yml", "validation-gate", "Validation gate", {"linux", "windows"}),
        ):
            with self.subTest(workflow=filename):
                source = workflow(filename)
                trigger = source.split("\npermissions:\n", 1)[0]
                self.assertRegex(trigger, r"(?m)^  pull_request:\n    branches: \[main\]$")
                self.assertNotRegex(trigger, r"(?m)^\s+(?:paths|paths-ignore):")
                aggregate = job(source, identifier)
                self.assertEqual(field(aggregate, "name"), name)
                self.assertEqual(needs(aggregate), dependencies)
                self.assertEqual(field(aggregate, "if"), "${{ always() }}")
                self.assertEqual(field(aggregate, "permissions"), "{}")
                self.assertNotIn("uses:", aggregate)
                self.assertIn("shell: python", aggregate)
                for dependency in dependencies:
                    self.assertIn(dependency.upper() + "_RESULT: ${{ needs." + dependency + ".result }}",
                                  aggregate)

    def test_standalone_security_keeps_push_pr_schedule_and_dispatch(self):
        trigger = workflow("security-audit.yml").split("\npermissions:\n", 1)[0]
        self.assertRegex(trigger, r"(?m)^  push:\n    branches: \[main\]$")
        for event in ("pull_request", "schedule", "workflow_dispatch"):
            self.assertRegex(trigger, r"(?m)^  " + event + ":")

    def test_all_security_scanners_analyze_callers_exact_sha_without_write_tokens(self):
        source = workflow("security-analysis.yml")
        self.assertRegex(source, r"(?m)^on:\n  workflow_call:\n$")
        self.assertIn("\npermissions:\n  contents: read\n", source)
        self.assertNotIn("concurrency:", source)
        self.assertNotIn("secrets:", source)
        self.assertNotIn("continue-on-error:", source)
        self.assertNotRegex(source, r"(?m)^\s+\w[\w-]*: write\s*$")
        expected = {"python-dependencies", "python-source", "actions-source", "go-dependencies"}
        jobs = source.split("\njobs:\n", 1)[1]
        self.assertEqual(set(re.findall(r"^  ([a-z][a-z0-9-]*):$", jobs, re.M)), expected)
        for name in expected:
            with self.subTest(scanner=name):
                scanner = job(source, name)
                self.assertNotRegex(scanner, r"(?m)^    if:")
                self.assertIn("persist-credentials: false\n          ref: ${{ github.sha }}", scanner)
                self.assertNotIn("secrets.", scanner)

    def test_read_only_reuse_is_local_and_does_not_forward_secrets_or_choose_another_ref(self):
        for filename, name in (("security-audit.yml", "analysis"), ("release.yml", "security")):
            with self.subTest(workflow=filename):
                caller = job(workflow(filename), name)
                self.assertEqual(field(caller, "uses"), "$/.github/workflows/security-analysis.yml")
                self.assertIn("    permissions:\n      contents: read\n", caller)
                self.assertNotIn("secrets:", caller)
                self.assertNotIn("with:", caller)
                self.assertNotIn("continue-on-error:", caller)

    def test_every_release_route_requires_successful_security_dependency(self):
        source = workflow("release.yml")
        release = job(source, "release")
        self.assertEqual(needs(release), {"security", "tests", "windows-session-records"})
        # The release and its audit accept exactly the same trusted branch set.
        # Neither uses an override such as always() to bypass failed dependencies.
        condition = field(release, "if")
        self.assertEqual(field(job(source, "security"), "if"), condition)
        self.assertNotRegex(condition, r"\b(?:always|cancelled|failure)\s*\(")
        self.assertIn("github.ref == 'refs/heads/main'", condition)
        self.assertIn("refs/heads/preview/", condition)
        self.assertIn("refs/heads/feature/platform-installers-", condition)
        trigger = source.split("\npermissions:\n", 1)[0]
        self.assertIn("  workflow_dispatch:", trigger)
        for name in ("tests", "windows-session-records", "release"):
            self.assertIn("persist-credentials: false\n          ref: ${{ github.sha }}", job(source, name))

    def test_release_compiles_java_fixtures_with_the_same_jdk_on_both_runners(self):
        for name in ("tests", "release"):
            with self.subTest(job=name):
                runner = job(workflow("release.yml"), name)
                setup = runner.index("uses: actions/setup-java@")
                java = runner.index("java-version: '21.0.13+100000002.0.LTS'", setup)
                self.assertLess(java, runner.index("tools/run_test_suite.py"))

    def test_sarif_publishing_cannot_execute_checkout_code_or_supply_the_release_gate(self):
        publish = job(workflow("security-audit.yml"), "publish-sarif")
        self.assertEqual(needs(publish), {"analysis"})
        condition = field(publish, "if")
        self.assertIn("github.ref == 'refs/heads/main'", condition)
        self.assertIn("github.event_name != 'pull_request'", condition)
        self.assertIn("!cancelled()", condition)
        self.assertIn("      security-events: write", publish)
        self.assertNotIn("checkout@", publish)
        self.assertNotIn("run:", publish)
        self.assertNotIn("run-id:", publish)
        self.assertNotIn("repository:", publish)
        self.assertNotIn("publish-sarif", needs(job(workflow("security-audit.yml"), "security-gate")))

    def test_datapack_source_and_genuine_consumer_proofs_are_mandatory_on_both_platforms(self):
        source = workflow("audit-validation.yml")
        commands = (
            "python -u tools/verify_execution_datapack_agent.py --output artifacts/execution-datapack-agent.json",
            "python -u tools/verify_execution_datapack_consumer.py --output artifacts/execution-datapack-consumer/report.json",
            "python -u tools/verify_execution_datapack_discovery.py --output artifacts/execution-datapack-discovery/report.json",
            "python -u tools/verify_execution_resource_reload.py --output artifacts/execution-resource-reload/report.json",
        )
        for platform in ("linux", "windows"):
            with self.subTest(platform=platform):
                validation = job(source, platform)
                self.assertIn("java-version: '21.0.13+100000002.0.LTS'", validation)
                steps = re.split(r"(?m)^      - ", validation)
                for command in commands:
                    matching = [step for step in steps if "        run: " + command + "\n" in step]
                    self.assertEqual(len(matching), 1)
                    self.assertNotRegex(matching[0], r"(?m)^        (?:if|continue-on-error):")
                for report in ("artifacts/execution-datapack-agent.json",
                               "artifacts/execution-datapack-consumer/report.json",
                               "artifacts/execution-datapack-discovery/report.json",
                               "artifacts/execution-resource-reload/report.json"):
                    self.assertIn("            " + report + "\n", validation)
        windows = job(source, "windows")
        self.assertIn("Copy-Item artifacts/execution-datapack-agent.json (Join-Path $devArtifact 'execution-datapack-agent.json')", windows)
        self.assertIn("Copy-Item artifacts/execution-datapack-consumer/report.json (Join-Path $devArtifact 'execution-datapack-consumer.json')", windows)
        self.assertIn("Copy-Item artifacts/execution-datapack-discovery/report.json (Join-Path $devArtifact 'execution-datapack-discovery.json')", windows)
        self.assertIn("Copy-Item artifacts/execution-resource-reload/report.json (Join-Path $devArtifact 'execution-resource-reload.json')", windows)

    def test_dynamic_resource_proof_and_original_sidecar_are_mandatory(self):
        self._assert_original_consumer_sidecar("dynamic-resources", 10)

    def test_complete_m1_live_consumer_proof_and_original_sidecar_are_mandatory(self):
        self._assert_original_consumer_sidecar("m1-composition", 12)

    def test_m2_current_comparison_and_guest_preparation_proofs_are_mandatory(self):
        for tool, directory, filename, maximum_minutes in (
            ("verify_m2_current_comparison", "m2-current-comparison", "verification.json", 12),
            ("verify_run_guest_preparation", "run-guest-preparation", "report.json", 3),
        ):
            report = "artifacts/" + directory + "/" + filename
            command = "python -u tools/" + tool + ".py --output " + report
            with self.subTest(tool=tool):
                self._assert_original_sidecar(command, report, directory + ".json", maximum_minutes)
                for platform in ("linux", "windows"):
                    validation = job(workflow("audit-validation.yml"), platform)
                    self.assertLess(validation.index("tools/verify_execution_m1_composition.py"), validation.index(command))
                    self.assertLess(validation.index(command), validation.index("tools/run_test_suite.py"))

    def test_m2_proof_sources_include_the_actual_readers_and_application_fixture(self):
        root = WORKFLOWS.parents[1]
        current = (root / "tools/verify_m2_current_comparison.py").read_text(encoding="utf-8")
        guest = (root / "tools/verify_run_guest_preparation.py").read_text(encoding="utf-8")
        for source in (current, guest):
            self.assertIn("sourceSha256", source)
            self.assertIn("sourceCommit", source)
            self.assertIn('"minecraftMainInvoked": False', source)
        self.assertIn("*m1._sources()", current)
        self.assertIn('ROOT / "launcher/run_current_comparison.py"', current)
        for path in ("tools/fixtures/run_guest_preparation.py", "tests/test_run_preparation.py", "main.py", "requirements.txt"):
            self.assertIn('ROOT / "' + path + '"', guest)
        self.assertIn('ROOT.joinpath("launcher").rglob("*.py")', guest)
        self.assertIn('ROOT.joinpath("launcher").rglob("*.json")', guest)

    def _assert_original_consumer_sidecar(self, name, maximum_minutes):
        report = "artifacts/execution-" + name + "/report.json"
        command = "python -u tools/verify_execution_" + name.replace("-", "_") + ".py --output " + report
        self._assert_original_sidecar(command, report, "execution-" + name + ".json", maximum_minutes)

    def _assert_original_sidecar(self, command, report, sidecar, maximum_minutes):
        source = workflow("audit-validation.yml")
        evidence = {"linux": ("audit-browser-linux",),
                    "windows": ("audit-windows-mod-route", "audit-windows-installer-diagnostics",
                                "audit-windows-validation")}
        for platform, artifacts in evidence.items():
            with self.subTest(platform=platform):
                validation = job(source, platform)
                steps = re.split(r"(?m)^      - ", validation)
                matching = [step for step in steps if "        run: " + command + "\n" in step]
                self.assertEqual(len(matching), 1)
                self.assertNotRegex(matching[0], r"(?m)^        (?:if|continue-on-error):")
                timeout = re.search(r"(?m)^        timeout-minutes: ([0-9]+)$", matching[0])
                self.assertIsNotNone(timeout)
                self.assertTrue(1 <= int(timeout.group(1)) <= maximum_minutes)
                for artifact in artifacts:
                    uploads = [step for step in steps if "          name: " + artifact + "\n" in step]
                    self.assertEqual(len(uploads), 1, artifact)
                    self.assertIn("        if: always()\n", uploads[0])
                    self.assertIn("actions/upload-artifact@", uploads[0])
                    self.assertIn("            " + report + "\n", uploads[0])
        windows = job(source, "windows")
        copies = [step for step in re.split(r"(?m)^      - ", windows)
                  if "          Copy-Item " + report
                  + " (Join-Path $devArtifact '" + sidecar + "')\n" in step]
        self.assertEqual(len(copies), 1)
        self.assertIn("        id: development\n", copies[0])
        self.assertIn("tools/build_installer.py --profile development", copies[0])

    def test_no_privileged_pr_trigger_unpinned_action_or_fail_open_override_is_added(self):
        for filename in ("security-audit.yml", "security-analysis.yml", "release.yml", "audit-validation.yml"):
            with self.subTest(workflow=filename):
                source = workflow(filename)
                self.assertNotRegex(source, r"(?m)^  (?:workflow_run|pull_request_target):")
                self.assertNotIn("continue-on-error:", source)
                for action in re.findall(r"\buses: ([^\s#]+)", source):
                    self.assertTrue(action.startswith("$/.github/workflows/")
                                    or re.fullmatch(r"[^@]+@[a-f0-9]{40}", action), action)


if __name__ == "__main__":
    unittest.main()
