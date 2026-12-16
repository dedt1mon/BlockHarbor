"""Owned migration fixtures and strict readers; native execution stays in CI."""
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import warnings
from zipfile import ZipFile

from launcher import product
from tools import smoke_windows_m7_upgrade as smoke
from tests.test_product_profiles import native_header


COMMIT = "a" * 40


def controlled_report_fixture(*, root=smoke.ROOT, commit=COMMIT, setup=None, portable=None):
    """In-memory reader contract fixture, never an observed Windows execution."""
    value = smoke.new_report(SimpleNamespace(build_id=commit))
    setup = setup or {"sha256": "c" * 64, "bytes": 8192}
    portable = portable or {"sha256": "d" * 64, "bytes": 4096}
    value.update(status="passed", stage="complete", completedStages=list(smoke.STAGES), nativeWindows=True,
                 platform={"os": "win32", "machine": "AMD64", "bits": 64}, sourceSha256=smoke.source_hashes(root),
                 candidate={"profile": "stable", "version": "3.0.1", "buildId": commit,
                            "setup": dict(setup), "portable": dict(portable)},
                 credentialsPreserved=True, appOnlyUninstallPreservedData=True, ownedCleanup=True,
                 rollback=dict(smoke.ROLLBACK))
    transitions = (("baseline-install", "2.7.14", False, "ru"), ("candidate-upgrade", "3.0.1", True, None),
                   ("candidate-reinstall", "3.0.1", True, "ru"), ("baseline-reinstall", "2.7.14", False, None),
                   ("candidate-return", "3.0.1", True, None))
    value["installations"] = [{"operation": operation, "version": version, "upgrade": upgrade, "language": language,
                                "setupSha256": smoke.BASELINE["sha256"] if version == "2.7.14" else setup["sha256"],
                                "exitCode": 0} for operation, version, upgrade, language in transitions]
    probe = {"status": "passed", "attempts": 1, "elapsedSeconds": 0.001, "alreadyFree": True,
             "win32Errors": [], "finalWin32Error": 0}
    value["runtimeShutdowns"] = [{"label": label, "version": version, "status": "passed", "ownedBootstrapPid": 1000 + i,
                                  "taskkillExitCode": 0, "bootstrapExitCode": 1, "processHandleClosed": True,
                                  "exclusiveProbe": dict(probe)} for i, (label, version) in enumerate(smoke.RUNTIMES)]
    value["readiness"] = {name: {**probe, "filesProbed": 1, "activationLocks": 0} for name in smoke.UPGRADES}
    state = {"profile": "stable", "version": "3.0.1", "buildId": commit, "roomFeaturesEnabled": False,
             "localExecutionEnabled": True, "gameLanEnabled": True, "privacyControls": True}
    value["candidateStates"] = {name: copy.deepcopy(state) for name in ("candidate", "candidate-reopen", "candidate-return")}
    old = {"profiles": 2, "userFiles": 11, "semanticSha256": "1" * 64}
    new = {"profiles": 3, "userFiles": 16, "semanticSha256": "2" * 64}
    value["retention"] = {name: dict(old if name in ("baseline", "afterUpgrade") else new)
                           for name in ("baseline", "afterUpgrade", "candidateWrites", "afterReinstall",
                                        "afterAppOnly", "afterRollback", "afterReturn")}
    return value


class CandidateInputTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.root / "checkout"
        (self.source / "launcher").mkdir(parents=True)
        self.version = b'VERSION = "3.0.1"\nDATA_SCHEMA = 1\n'
        (self.source / "launcher/version.py").write_bytes(self.version)
        self.portable = self.root / "portable.exe"

    def package(self, *, profile="stable", build_id=COMMIT, version=None, metadata=True, duplicate=False):
        packed = io.BytesIO()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with ZipFile(packed, "w") as archive:
                archive.writestr("launcher/version.py", self.version if version is None else version)
                if metadata:
                    blob = product.encode_identity(product.make_identity(profile, build_id))
                    archive.writestr(product.METADATA_PATH, blob)
                    if duplicate:
                        archive.writestr(product.METADATA_PATH, blob)
        raw = packed.getvalue()
        self.portable.write_bytes(native_header() + raw + struct.pack("<Q32s16s", len(raw), hashlib.sha256(raw).digest(), b"BlockHarborPKG18"))

    def test_real_overlay_requires_exact_stable_identity_version_schema_and_source_bytes(self):
        self.package()
        before = self.portable.read_bytes()
        self.assertEqual(smoke.verify_candidate(self.portable, COMMIT, "3.0.1", root=self.source),
                         {"sha256": hashlib.sha256(before).hexdigest(), "bytes": len(before)})
        variants = ({"profile": "development"}, {"build_id": "b" * 40}, {"metadata": False}, {"duplicate": True},
                    {"version": b'VERSION = "2.7.14"\nDATA_SCHEMA = 1\n'},
                    {"version": b'VERSION = "3.0.1"\nDATA_SCHEMA = 2\n'},
                    {"version": b'# changed package source\n' + self.version})
        for arguments in variants:
            with self.subTest(arguments=arguments):
                self.package(**arguments)
                with self.assertRaises(ValueError):
                    smoke.verify_candidate(self.portable, COMMIT, "3.0.1", root=self.source)

    def test_corrupt_or_redirected_portable_is_rejected_without_program_execution(self):
        self.package()
        raw = bytearray(self.portable.read_bytes())
        raw[-60] ^= 1
        self.portable.write_bytes(raw)
        with patch.object(smoke.subprocess, "Popen", side_effect=AssertionError("must not execute")):
            with self.assertRaises(ValueError):
                smoke.verify_candidate(self.portable, COMMIT, "3.0.1", root=self.source)
        self.package()
        link = self.root / "linked.exe"
        try:
            os.link(self.portable, link)
        except OSError as error:
            self.skipTest("Hardlinks unavailable: " + type(error).__name__)
        with self.assertRaisesRegex(ValueError, "ordinary"):
            smoke.fingerprint(self.portable)


class HostAndInputBoundaries(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.args = SimpleNamespace(setup=self.root / "candidate-setup.exe", portable=self.root / "portable.exe",
                                    stable_setup=self.root / "stable.exe", download_stable_setup=False,
                                    version="3.0.1", build_id=COMMIT, output=self.root / "report.json")

    def test_existing_or_non_hosted_user_is_rejected_before_fixture_or_native_writes(self):
        with patch.object(smoke.subprocess, "check_output", return_value=COMMIT), \
                patch.object(smoke.development, "ensure_clean_host", side_effect=RuntimeError("existing user data")), \
                patch.object(smoke.development, "prepare_data") as prepare, \
                patch.object(smoke.release, "install") as install, patch.object(smoke, "Native") as native:
            with self.assertRaisesRegex(RuntimeError, "existing user data"):
                smoke.run(self.args, smoke.new_report(self.args))
        prepare.assert_not_called()
        install.assert_not_called()
        native.assert_not_called()
        self.assertFalse(self.args.output.exists())

    def test_wrong_pinned_baseline_cannot_create_data_or_invoke_installer(self):
        self.args.stable_setup.write_bytes(b"MZ not the pinned 2.7.14")
        with patch.object(smoke.subprocess, "check_output", return_value=COMMIT), \
                patch.object(smoke.development, "ensure_clean_host", return_value=self.root), \
                patch.object(smoke.sys, "platform", "win32"), patch.object(smoke.platform, "machine", return_value="AMD64"), \
                patch.object(smoke, "Native", return_value=Mock(available=Mock(return_value=True))), \
                patch.object(smoke.development, "prepare_data") as prepare, patch.object(smoke.release, "install") as install:
            with self.assertRaisesRegex(ValueError, "pinned size or SHA"):
                smoke.run(self.args, smoke.new_report(self.args))
        prepare.assert_not_called()
        install.assert_not_called()
        self.assertFalse((self.root / "BlockHarbor").exists())
        self.assertEqual(json.loads(self.args.output.read_bytes())["completedStages"], [])

    def test_cli_never_overwrites_an_input_or_an_existing_original_report(self):
        self.args.setup.write_bytes(b"keep existing executable")
        argv = ["--setup", str(self.args.setup), "--portable", str(self.args.portable), "--stable-setup", str(self.args.stable_setup),
                "--version", "3.0.1", "--build-id", COMMIT, "--output", str(self.args.setup)]
        with patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
            smoke.main(argv)
        self.assertEqual(self.args.setup.read_bytes(), b"keep existing executable")
        self.args.output.write_bytes(b"an earlier original proof")
        argv[-1] = str(self.args.output)
        with self.assertRaises(FileExistsError):
            smoke.main(argv)
        self.assertEqual(self.args.output.read_bytes(), b"an earlier original proof")

    def test_cli_failure_records_stage_without_secret_or_user_path(self):
        argv = ["--setup", str(self.args.setup), "--portable", str(self.args.portable), "--stable-setup", str(self.args.stable_setup),
                "--version", "3.0.1", "--build-id", COMMIT, "--output", str(self.args.output)]
        with patch.object(smoke.subprocess, "check_output", return_value=COMMIT), \
                patch.object(smoke.development, "ensure_clean_host", side_effect=RuntimeError("Bearer PRIVATE /Users/owner")), \
                patch("sys.stderr", io.StringIO()) as errors:
            self.assertEqual(smoke.main(argv), 1)
        raw = self.args.output.read_text()
        report = json.loads(raw)
        self.assertEqual((report["status"], report["stage"], report["errorType"]), ("failed", "preflight", "RuntimeError"))
        self.assertNotIn("PRIVATE", raw + errors.getvalue())
        self.assertNotIn("/Users/owner", raw + errors.getvalue())


class DataAndStateContracts(unittest.TestCase):
    def test_owned_profile_settings_and_file_fixtures_survive_real_application_reopen(self):
        import main
        with tempfile.TemporaryDirectory() as temporary, patch("launcher.aliases.ensure_skin_support"):
            data = Path(temporary) / "data"
            ownership = smoke.development.prepare_data(data)

            def start():
                app = main.App(data)
                app.initialize_first_run()
                return app

            def caller(app):
                def call(path, body=None):
                    if path == "api/state":
                        return app.state()
                    params = dict(body)
                    return app.action(params.pop("action"), params)
                return call

            app = start()
            try:
                call = caller(app)
                for name, version in (("Сборка до M7", "1.20.1"), ("Second retained build", "1.21.1")):
                    smoke._create(call, name, version)
                call("api/action", {"action": "settings", "mode": "direct", "memory": "6144", "clientId": smoke.CLIENT_ID,
                                    "steamAutoStart": False, "skinSharingEnabled": False})
                call("api/action", {"action": "settings", "language": "de"})
                profiles = call("api/state")["profiles"]
            finally:
                app.close()
            files = smoke._profile_files(data, profiles) + ["language-preferences.ini"]
            before, receipt = smoke._snapshot(data, files)
            self.assertEqual((receipt["profiles"], receipt["userFiles"]), (2, 11))
            app = start()
            try:
                call = caller(app)
                smoke.verify_user_state(call("api/state"), before, 6144)
                self.assertEqual(smoke._preserved(data, before), receipt)
                smoke._create(call, "Создано версией 3.0.1", "1.21.1")
                call("api/action", {"action": "settings", "memory": "8192"})
                new_profiles = [row for row in call("api/state")["profiles"] if row["id"] not in {p[0] for p in before["profiles"]}]
            finally:
                app.close()
            files += smoke._profile_files(data, new_profiles)
            after, newer = smoke._snapshot(data, files)
            self.assertEqual((newer["profiles"], newer["userFiles"]), (3, 16))
            self.assertNotEqual(newer["semanticSha256"], receipt["semanticSha256"])
            app = start()
            try:
                smoke.verify_user_state(app.state(), after, 8192)
                self.assertEqual(smoke._preserved(data, after), newer)
            finally:
                app.close()
            smoke.development.require_owned_data(data, ownership)
            world = data / next(name for name in files if name.endswith("level.dat"))
            world.write_bytes(b"changed world bytes")
            with self.assertRaises(AssertionError):
                smoke._preserved(data, after)

    def test_packaged_state_must_enable_features_without_initializing_steam(self):
        state = {"appVersion": "3.0.1", "appDisplayVersion": "3.0.1", "appDisplayName": "BlockHarbor",
                 "buildProfile": "stable", "buildId": COMMIT, "roomFeaturesEnabled": False,
                 "localExecutionEnabled": True, "gameLanEnabled": True, "privacyControls": True}
        self.assertTrue(smoke.verify_candidate_state(state, COMMIT)["gameLanEnabled"])
        changes = (lambda v: v.update(buildProfile="development"), lambda v: v.update(buildId="b" * 40),
                   lambda v: v.update(roomFeaturesEnabled=True), lambda v: v.update(roomFeaturesEnabled=0),
                   lambda v: v.update(roomTcp={}), lambda v: v.pop("privacyControls"),
                   lambda v: v.update(localExecutionEnabled=False), lambda v: v.update(gameLanEnabled=1),
                   lambda v: v.update(roomExchange={"peers": [{"id": "unrequested"}]}))
        for change in changes:
            value = copy.deepcopy(state)
            change(value)
            with self.assertRaises(ValueError):
                smoke.verify_candidate_state(value, COMMIT)


class StrictMigrationReportTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "report.json"
        self.value = controlled_report_fixture()

    def validate(self, value):
        return smoke.validate_report(value, expected_commit=COMMIT, expected_setup_sha256="c" * 64,
                                     expected_portable_sha256="d" * 64, require_rollback=True, require_windows=True)

    def test_original_reader_is_pure_and_keeps_exact_json_bytes(self):
        raw = json.dumps(self.value, indent=1).encode()
        self.path.write_bytes(raw)
        with patch.object(smoke.subprocess, "run", side_effect=AssertionError("reader ran a program")), \
                patch.object(smoke.subprocess, "Popen", side_effect=AssertionError("reader started a runtime")), \
                patch.object(smoke.subprocess, "check_output", side_effect=AssertionError("reader called git")), \
                patch.object(smoke.development, "download_stable_setup", side_effect=AssertionError("reader downloaded")):
            parsed = smoke.read_report(self.path, expected_commit=COMMIT, expected_setup_sha256="c" * 64,
                                       expected_portable_sha256="d" * 64, require_rollback=True)
        self.assertEqual(parsed, self.value)
        self.assertEqual(self.path.read_bytes(), raw)

    def test_lost_data_stale_artifacts_missing_native_steps_and_unsupported_identity_fail(self):
        changes = (lambda v: v.update(nativeWindows=False), lambda v: v["platform"].update(os="linux"),
                   lambda v: v.update(sourceCommit="b" * 40), lambda v: v["candidate"]["setup"].update(sha256="e" * 64),
                   lambda v: v["completedStages"].remove("baseline-reopen"), lambda v: v["runtimeShutdowns"].pop(3),
                   lambda v: v["runtimeShutdowns"][0].update(processHandleClosed=False),
                   lambda v: v["retention"]["afterRollback"].update(semanticSha256="3" * 64),
                   lambda v: v["rollback"].update(newCandidateWritesPreserved=False),
                   lambda v: v["sourceSha256"].update({"main.py": "f" * 64}),
                   lambda v: v["candidateStates"]["candidate"].update(roomFeaturesEnabled=1),
                   lambda v: v["scope"].update(gameMain="PASS"))
        for index, change in enumerate(changes):
            with self.subTest(index=index):
                value = copy.deepcopy(self.value)
                change(value)
                with self.assertRaises(ValueError):
                    self.validate(value)

    def test_malformed_nested_values_produce_predictable_rejection(self):
        changes = (lambda v: v.update(baseline=None), lambda v: v.update(candidate=[]),
                   lambda v: v["candidateStates"].update(candidate=None), lambda v: v["retention"].update(afterRollback=[]),
                   lambda v: v["runtimeShutdowns"].__setitem__(0, None),
                   lambda v: v["runtimeShutdowns"][0]["exclusiveProbe"].update(elapsedSeconds=10**400),
                   lambda v: v["readiness"]["candidate-upgrade"].update(elapsedSeconds=float("nan")))
        for index, change in enumerate(changes):
            with self.subTest(index=index):
                value = copy.deepcopy(self.value)
                change(value)
                with self.assertRaises(ValueError):
                    self.validate(value)

    def test_file_reader_rejects_duplicate_nonfinite_oversized_and_missing_json(self):
        for raw in (b'{"status":"passed","status":"passed"}', b'{"schema":NaN}', b" " * (smoke.MAX_REPORT + 1)):
            self.path.write_bytes(raw)
            with self.assertRaises(ValueError):
                smoke.read_report(self.path)
        self.path.unlink()
        with self.assertRaises(ValueError):
            smoke.read_report(self.path)


if __name__ == "__main__":
    unittest.main()
