"""The upgrade gate must reject unverified executables and lost player data."""

import hashlib
import io
import json
from contextlib import ExitStack, contextmanager
from pathlib import Path, PureWindowsPath
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from tools import smoke_windows_release as release
from tools import smoke_windows_desktop as desktop


class DownloadResponse(io.BytesIO):
    status = 200

    def __init__(self, content, *, length=None, url="https://release-assets.githubusercontent.com/fixture"):
        super().__init__(content)
        self.headers = {} if length is None else {"Content-Length": str(length)}
        self.url = url

    def geturl(self):
        return self.url


class PinnedPreviousInstallerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "previous.exe"
        self.content = b"MZ pinned release fixture"
        self.pin = hashlib.sha256(self.content).hexdigest()

    def transfer(self, response):
        with patch.object(release, "PREVIOUS_SETUP_SHA256", self.pin), \
                patch.object(release, "PREVIOUS_SETUP_BYTES", len(self.content)), \
                patch.object(release, "build_opener", return_value=Mock(open=Mock(return_value=response))):
            return release.download_previous_setup(self.path)

    def test_verified_transfer_is_the_exact_file_later_verified_before_execution(self):
        receipt = self.transfer(DownloadResponse(self.content, length=len(self.content)))
        self.assertEqual(self.path.read_bytes(), self.content)
        self.assertEqual(receipt, {"version": "2.7.13", "sha256": self.pin, "bytes": len(self.content)})
        with patch.object(release, "PREVIOUS_SETUP_SHA256", self.pin), \
                patch.object(release, "PREVIOUS_SETUP_BYTES", len(self.content)):
            self.assertEqual(release.verify_previous_setup(self.path), receipt)
            self.path.write_bytes(self.content + b"changed after download")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                release.verify_previous_setup(self.path)

    def test_wrong_hash_truncation_and_unapproved_final_host_leave_no_executable(self):
        responses = [DownloadResponse(b"unverified"),
                     DownloadResponse(self.content, length=len(self.content) + 1),
                     DownloadResponse(self.content, url="http://github.com/fixture"),
                     DownloadResponse(self.content, url="https://attacker.invalid/fixture")]
        for response in responses:
            with self.subTest(url=response.url), self.assertRaises(ValueError):
                self.transfer(response)
            self.assertFalse(self.path.exists())

    def test_declared_and_streamed_sizes_are_bounded_without_an_existing_file_overwrite(self):
        for declared in (None, len(self.content)):
            with self.subTest(declared=declared), patch.object(release, "MAX_PREVIOUS_SETUP_BYTES", 8):
                with self.assertRaisesRegex(ValueError, "size limit"):
                    self.transfer(DownloadResponse(self.content, length=declared))
                self.assertFalse(self.path.exists())
        self.path.write_bytes(b"keep this existing file")
        with self.assertRaisesRegex(ValueError, "existing"):
            self.transfer(DownloadResponse(self.content))
        self.assertEqual(self.path.read_bytes(), b"keep this existing file")

    def test_redirects_reject_downgrade_credentials_and_unrelated_hosts_before_following(self):
        redirect = release.PreviousReleaseRedirects()
        for target in ("http://github.com/file", "https://user:secret@github.com/file",
                       "https://github.com:444/file", "https://github.com.attacker.invalid/file"):
            with self.subTest(target=target), self.assertRaises(ValueError):
                redirect.redirect_request(None, None, 302, "Found", {}, target)

    def test_deadline_stops_even_a_response_that_keeps_delivering_small_chunks(self):
        with patch.object(release.time, "monotonic", side_effect=[0, 1, 181]):
            with self.assertRaisesRegex(TimeoutError, "deadline"):
                self.transfer(DownloadResponse(self.content))
        self.assertFalse(self.path.exists())

    def test_unverified_previous_installer_cannot_start_or_change_native_state(self):
        self.path.write_bytes(b"not the released executable")
        with patch.object(release, "install") as install:
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                release.test_previous_upgrade(self.path, Path("new.exe"), Path("portable.exe"),
                                              "2.7.11", Path(self.temporary.name) / "report.json")
        install.assert_not_called()
        self.assertFalse((Path(self.temporary.name) / "report.json").exists())

    def test_redirected_previous_installer_is_never_accepted(self):
        target = self.path.with_name("target.exe")
        target.write_bytes(self.content)
        try:
            self.path.symlink_to(target)
        except OSError as error:
            self.skipTest("Symlinks are unavailable: " + str(error))
        with patch.object(release, "PREVIOUS_SETUP_SHA256", self.pin):
            with self.assertRaisesRegex(ValueError, "regular file"):
                release.verify_previous_setup(self.path)


class UpgradeFixtureStartupTests(unittest.TestCase):
    def test_real_startup_keeps_exactly_the_two_explicit_upgrade_builds(self):
        import main

        with tempfile.TemporaryDirectory() as temporary:
            data = Path(temporary).resolve() / "data"
            release.prepare_upgrade_data(data)
            expected = [("Сборка до обновления", "1.20.1"), ("Second retained build", "1.21.1")]
            with patch("launcher.aliases.ensure_skin_support"):
                app = main.App(data)
                try:
                    app.initialize_first_run()
                    self.assertEqual(app.store.all(), [])
                    for name, version in expected:
                        app.action("create", {"name": name, "version": version,
                                              "loader": "vanilla", "allowWithoutSteam": True})
                    self.assertEqual(sorted((p["name"], p["version"]) for p in app.store.all()),
                                     sorted(expected))
                    app.action("settings", {"language": "de"})
                finally:
                    app.close()
                reopened = main.App(data)
                try:
                    reopened.initialize_first_run()
                    self.assertEqual(sorted((p["name"], p["version"]) for p in reopened.store.all()),
                                     sorted(expected))
                    self.assertEqual(reopened.store.get("language"), "de")
                    for setting in ("checkUpdatesOnStart", "autoUpdate", "steamAutoStart", "skinSharingEnabled"):
                        self.assertEqual(reopened.store.get(setting), "0")
                finally:
                    reopened.close()


class UpgradeRetentionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.db = sqlite3.connect(self.root / "settings.sqlite3")
        self.addCleanup(self.db.close)
        self.db.executescript("CREATE TABLE profiles(id TEXT,name TEXT,version TEXT,loader TEXT);"
                              "CREATE TABLE settings(key TEXT PRIMARY KEY,value TEXT);")
        self.db.execute("INSERT INTO profiles VALUES ('fixture','Моя сборка','1.20.1','vanilla')")
        self.db.executemany("INSERT INTO settings VALUES (?,?)", [
            ("language", "de"), ("mode", "direct"), ("clientId", "saved-client"),
            ("skinSharingEnabled", "0"), ("autoUpdate", "0"), ("memory", "6144")])
        self.db.commit()
        self.relative = "instances/fixture/saves/Мир/level.dat"
        self.world = self.root / self.relative
        self.world.parent.mkdir(parents=True)
        self.world.write_bytes(b"exact world fixture bytes")
        self.before = release.upgrade_state(self.root, [self.relative])

    def test_schema_housekeeping_does_not_hide_changes_to_user_settings_or_build_metadata(self):
        self.db.execute("INSERT INTO settings VALUES ('unrelatedNewSetting','new default')")
        self.db.commit()
        release.verify_upgrade_state(self.root, self.before)
        for key, value in (("language", "ru"), ("skinSharingEnabled", "1"), ("mode", "local"),
                           ("clientId", ""), ("memory", "4096"), ("autoUpdate", "1")):
            with self.subTest(key=key):
                self.db.execute("UPDATE settings SET value=? WHERE key=?", (value, key))
                self.db.commit()
                with self.assertRaisesRegex(AssertionError, "saved language, account configuration or privacy"):
                    release.verify_upgrade_state(self.root, self.before)
                self.db.execute("UPDATE settings SET value=? WHERE key=?", (self.before["settings"][key], key))
                self.db.commit()
        self.db.execute("UPDATE profiles SET name='unexpected rename'")
        self.db.commit()
        with self.assertRaisesRegex(AssertionError, "build metadata"):
            release.verify_upgrade_state(self.root, self.before)

    def test_world_modification_and_missing_world_fail_the_gate(self):
        self.world.write_bytes(b"changed world fixture bytes")
        with self.assertRaisesRegex(AssertionError, "world, pack or options"):
            release.verify_upgrade_state(self.root, self.before)
        self.world.unlink()
        with self.assertRaises(FileNotFoundError):
            release.verify_upgrade_state(self.root, self.before)


class OwnedRuntimeShutdownTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Native exclusive file handles require Windows")
    def test_native_probe_observes_sharing_and_releases_its_own_handle(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "owned-executable-fixture.exe"
            path.write_bytes(b"owned exclusive-open fixture")
            self.assertIsNone(release.exclusive_launcher_error(path))
            with path.open("rb"):
                self.assertEqual(release.exclusive_launcher_error(path), 32)
            self.assertIsNone(release.exclusive_launcher_error(path))
            path.unlink()

    def test_already_free_executable_is_recorded_without_waiting_or_retrying_setup(self):
        receipt = {}
        with patch.object(release, "exclusive_launcher_error", return_value=None) as probe, \
                patch.object(release.time, "monotonic", side_effect=[10, 10.003]), \
                patch.object(release.time, "sleep") as sleep, patch.object(release, "install") as install:
            release.wait_for_owned_launcher_release(Path("owned.exe"), receipt)
        probe.assert_called_once_with(Path("owned.exe"))
        sleep.assert_not_called()
        install.assert_not_called()
        self.assertEqual(receipt, {"status": "passed", "attempts": 1, "elapsedSeconds": 0.003,
                                   "alreadyFree": True, "win32Errors": [], "finalWin32Error": 0})

    def test_delayed_owned_file_release_records_the_actual_sharing_error(self):
        receipt = {}
        with patch.object(release, "exclusive_launcher_error", side_effect=[32, None]), \
                patch.object(release.time, "monotonic", side_effect=[10, 10, 10.1]), \
                patch.object(release.time, "sleep") as sleep:
            release.wait_for_owned_launcher_release(Path("owned.exe"), receipt)
        sleep.assert_called_once_with(0.1)
        self.assertEqual(receipt["status"], "passed")
        self.assertEqual(receipt["attempts"], 2)
        self.assertFalse(receipt["alreadyFree"])
        self.assertEqual(receipt["elapsedSeconds"], 0.1)
        self.assertEqual(receipt["win32Errors"], [32])
        self.assertEqual(receipt["finalWin32Error"], 0)

    def test_timeout_and_non_lock_errors_fail_without_starting_setup(self):
        for error, times, timeout, attempts in [(32, [10, 10, 11], 1, 2),
                                                (5, [10, 10], 15, 1), (2, [10, 10], 15, 1)]:
            receipt = {}
            with self.subTest(error=error), \
                    patch.object(release, "exclusive_launcher_error", return_value=error), \
                    patch.object(release.time, "monotonic", side_effect=times), \
                    patch.object(release.time, "sleep"), patch.object(release, "install") as install:
                with self.assertRaisesRegex(RuntimeError, f"Win32 error {error}"):
                    release.wait_for_owned_launcher_release(Path("owned.exe"), receipt, timeout=timeout)
                install.assert_not_called()
            self.assertEqual(receipt["status"], "failed")
            self.assertEqual(receipt["attempts"], attempts)
            self.assertEqual(receipt["finalWin32Error"], error)

    def test_native_close_failure_is_a_terminal_failed_probe_receipt(self):
        receipt = {}
        error = OSError("owned handle close failed")
        error.winerror = 6
        with patch.object(release, "exclusive_launcher_error", side_effect=error), \
                patch.object(release.time, "sleep") as sleep:
            with self.assertRaises(OSError):
                release.wait_for_owned_launcher_release(Path("owned.exe"), receipt)
        sleep.assert_not_called()
        self.assertEqual(receipt["status"], "failed")
        self.assertEqual(receipt["attempts"], 1)
        self.assertEqual(receipt["finalWin32Error"], 6)

    def test_only_owned_process_tree_is_stopped_and_handle_closed_before_probe(self):
        receipt, events = {}, []
        process = Mock(pid=321, poll=Mock(return_value=None))
        process.wait.side_effect = lambda **kwargs: events.append("wait-owned") or 1
        process._handle.Close.side_effect = lambda: events.append("close-owned-handle")
        def probe(path, report):
            self.assertEqual(path, Path("owned.exe"))
            self.assertTrue(receipt["processHandleClosed"])
            events.append("probe-exclusive")
            report["status"] = "passed"
        with patch.object(release.subprocess, "run", return_value=Mock(returncode=0)) as taskkill, \
                patch.object(release, "wait_for_owned_launcher_release", side_effect=probe):
            release.stop_upgrade_runtime(process, Path("owned.exe"), receipt)
        taskkill.assert_called_once_with(["taskkill", "/PID", "321", "/T", "/F"], timeout=15,
                                         check=False, stdout=subprocess.DEVNULL)
        self.assertEqual(events, ["wait-owned", "close-owned-handle", "probe-exclusive"])
        self.assertEqual(receipt["status"], "passed")
        self.assertEqual(receipt["bootstrapExitCode"], 1)

    def test_wait_failure_is_not_hidden_by_an_exclusive_probe(self):
        receipt = {}
        process = Mock(pid=321, poll=Mock(return_value=None))
        process.wait.side_effect = subprocess.TimeoutExpired("owned-runtime", 20)
        with patch.object(release.subprocess, "run", return_value=Mock(returncode=0)), \
                patch.object(release, "wait_for_owned_launcher_release") as probe:
            with self.assertRaises(subprocess.TimeoutExpired):
                release.stop_upgrade_runtime(process, Path("owned.exe"), receipt)
        probe.assert_not_called()
        process._handle.Close.assert_not_called()
        self.assertEqual(receipt["status"], "failed")
        self.assertEqual(receipt["exclusiveProbe"]["status"], "not-run")

    def test_failed_tree_termination_cannot_pass_when_the_bootstrap_has_exited(self):
        receipt = {}
        process = Mock(pid=321, poll=Mock(return_value=None), wait=Mock(return_value=0))
        with patch.object(release.subprocess, "run", return_value=Mock(returncode=5)), \
                patch.object(release, "wait_for_owned_launcher_release") as probe:
            with self.assertRaisesRegex(RuntimeError, "child shutdown is not confirmed"):
                release.stop_upgrade_runtime(process, Path("owned.exe"), receipt)
        probe.assert_not_called()
        process._handle.Close.assert_called_once_with()
        self.assertEqual(receipt["taskkillExitCode"], 5)
        self.assertEqual(receipt["status"], "failed")

    def test_already_exited_bootstrap_is_not_killed_by_pid(self):
        receipt = {}
        process = Mock(pid=321, poll=Mock(return_value=0), wait=Mock(return_value=0))
        with patch.object(release.subprocess, "run") as taskkill, \
                patch.object(release, "wait_for_owned_launcher_release") as probe:
            release.stop_upgrade_runtime(process, Path("owned.exe"), receipt)
        taskkill.assert_not_called()
        process._handle.Close.assert_called_once_with()
        probe.assert_called_once()
        self.assertIsNone(receipt["taskkillExitCode"])
        self.assertEqual(receipt["status"], "passed")


class InstallerGuardDiagnosticTests(unittest.TestCase):
    def test_one_setup_captures_only_stderr_and_preserves_the_original_failure(self):
        setup = PureWindowsPath(r"C:\runner temp\owned-setup.exe")
        folder = PureWindowsPath(r"C:\runner temp\Проверка установки")
        raw = b"BH_INSTALLER_GUARD/1|launcher-open|32\r\n"
        failure = subprocess.CalledProcessError(41, "original-owned-command", stderr=raw)
        with patch.object(release.subprocess, "run", side_effect=failure) as run:
            with self.assertRaises(subprocess.CalledProcessError) as caught:
                release.install(setup, folder, upgrade=True, language="de")
        self.assertIs(caught.exception, failure)
        self.assertEqual(failure.returncode, 41)
        self.assertIs(failure.stderr, raw)
        command = subprocess.list2cmdline([str(setup), "/S", "/AUTOUPDATE", "/LANG=de"])
        run.assert_called_once_with(command + " /D=" + str(folder), check=True, timeout=150,
                                    stderr=subprocess.PIPE)

    def test_only_complete_canonical_markers_record_the_exact_guard_and_uint32(self):
        for guard, native_error in (("launcher-open", 32), ("launcher-close", 6),
                                   ("activation-open", 33), ("activation-close", 4294967295),
                                   ("launcher-open", 0)):
            for ending in (b"", b"\n", b"\r\n"):
                with self.subTest(guard=guard, native_error=native_error, ending=ending):
                    marker = f"BH_INSTALLER_GUARD/1|{guard}|{native_error}"
                    raw = marker.encode("ascii") + ending
                    failure = subprocess.CalledProcessError(41, "owned-setup", stderr=raw)
                    report, output = {}, io.StringIO()
                    with patch.object(release.sys, "stderr", output):
                        release.record_upgrade_failure(report, failure)
                    self.assertEqual(report["nativeGuard"], {
                        "status": "recorded", "guard": guard, "win32Error": native_error})
                    self.assertEqual(report["status"], "failed")
                    self.assertEqual(report["setupExitCode"], 41)
                    self.assertEqual(report["diagnosticGuard"], "launcher-busy")
                    self.assertIs(failure.stderr, raw)
                    self.assertEqual(output.getvalue(), marker + "\n")

    def test_missing_invalid_or_duplicate_stderr_never_invents_a_native_source(self):
        marker = b"BH_INSTALLER_GUARD/1|launcher-open|32"
        invalid = [None, b"", marker.decode("ascii"), b"x" * 65,
                   marker.replace(b"/1", b"/2"), marker.replace(b"launcher-open", b"unknown"),
                   marker.replace(b"|32", b"|-1"), marker.replace(b"|32", b"|+32"),
                   marker.replace(b"|32", b"|032"), marker.replace(b"|32", b"|4294967296"),
                   marker.replace(b"|32", b"|1e2"), marker + b"\r", marker + b"\n\n",
                   marker + b"\r\n" + marker + b"\r\n", b"warning\n" + marker,
                   marker + b"\nprivate-payload", b" " + marker, marker + b" ",
                   marker + b"\x00", marker + b"\xff"]
        for raw in invalid:
            with self.subTest(raw=raw):
                report, output = {}, io.StringIO()
                with patch.object(release.sys, "stderr", output):
                    release.record_upgrade_failure(report, subprocess.CalledProcessError(41, "owned-setup", stderr=raw))
                self.assertEqual(report["nativeGuard"], {
                    "status": "not-recorded", "guard": None, "win32Error": None})
                self.assertEqual(report["status"], "failed")
                self.assertEqual(report["setupExitCode"], 41)
                self.assertEqual(report["diagnosticGuard"], "launcher-busy")
                self.assertEqual(output.getvalue(), "")
                self.assertNotIn("private-payload", json.dumps(report))

    def test_stdout_other_exit_codes_and_generic_errors_are_not_native_guard_sources(self):
        marker = b"BH_INSTALLER_GUARD/1|activation-open|33\r\n"
        generic = RuntimeError("owned failure")
        generic.stderr = marker
        for failure in (subprocess.CalledProcessError(41, "owned-setup", output=marker),
                        subprocess.CalledProcessError(2, "owned-setup", stderr=marker),
                        subprocess.CalledProcessError(47, "owned-setup", stderr=marker), generic):
            with self.subTest(failure=failure):
                report, output = {}, io.StringIO()
                with patch.object(release.sys, "stderr", output):
                    release.record_upgrade_failure(report, failure)
                self.assertEqual(report["nativeGuard"], {
                    "status": "not-recorded", "guard": None, "win32Error": None})
                self.assertEqual(report["status"], "failed")
                self.assertEqual(output.getvalue(), "")


class UpgradeProgressReceiptTests(unittest.TestCase):
    def test_native_error_preserves_the_failed_stage_and_compile_time_guard(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "report.json"
            report = {"status": "failed", "stage": None, "completedStages": []}
            release.upgrade_checkpoint(output, report, "previous-to-current-upgrade")
            release.upgrade_checkpoint(output, report, "upgraded-runtime-localization", previousToCurrentUpgrade=True)
            release.upgrade_checkpoint(output, report, "silent-update-with-conflicting-language")
            release.record_upgrade_failure(report, subprocess.CalledProcessError(41, "owned-setup"))
            release.write_upgrade_report(output, report)
            actual = json.loads(output.read_text())
        self.assertEqual(actual["status"], "failed")
        self.assertEqual(actual["stage"], "silent-update-with-conflicting-language")
        self.assertEqual(actual["completedStages"], ["previous-to-current-upgrade", "upgraded-runtime-localization"])
        self.assertTrue(actual["previousToCurrentUpgrade"])
        self.assertEqual(actual["setupExitCode"], 41)
        self.assertEqual(actual["diagnosticGuard"], "launcher-busy")
        self.assertEqual(actual["errorType"], "CalledProcessError")
        self.assertIn("41", actual["error"])
        self.assertEqual(actual["nativeGuard"], {
            "status": "not-recorded", "guard": None, "win32Error": None})

    def test_generic_installer_failure_and_assertion_are_not_assigned_an_invented_guard(self):
        for error, exit_code in [(subprocess.CalledProcessError(2, "owned-setup"), 2),
                                 (AssertionError("world bytes changed"), None)]:
            report = {"stage": "preserve-worlds", "completedStages": []}
            release.record_upgrade_failure(report, error)
            self.assertEqual(report["status"], "failed")
            self.assertEqual(report["stage"], "preserve-worlds")
            self.assertEqual(report["setupExitCode"], exit_code)
            self.assertIsNone(report["diagnosticGuard"])


class InstallerReadinessTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.installed = self.root / "BlockHarbor.exe"
        self.installed.write_bytes(b"owned launcher")
        self.lock = self.root / "BlockHarbor" / "activation-fixture" / ".session" / "owner.lock"
        self.lock.parent.mkdir(parents=True)
        self.lock.write_bytes(b"session bytes must remain unchanged")
        self.clock = 0.0
        self.sleeps = []
        self.stack = self.enterContext(ExitStack())
        self.stack.enter_context(patch.object(desktop, "known_local_app_data", return_value=self.root))
        self.stack.enter_context(patch.object(release.time, "monotonic", side_effect=lambda: self.clock))
        self.stack.enter_context(patch.object(release.time, "sleep", side_effect=self.advance))

    def advance(self, delay):
        self.sleeps.append(delay)
        self.clock += delay

    def test_executable_and_knownfolder_owner_lock_share_one_read_only_readiness_check(self):
        receipt = {}
        with patch.dict(release.os.environ, {"LOCALAPPDATA": str(self.root / "different-child-data")}), \
                patch.object(release, "exclusive_launcher_error", side_effect=[32, None, 33, None, None]) as probe, \
                patch.object(release.subprocess, "run") as native_command:
            release.wait_for_installer_readiness(self.installed, receipt)
        self.assertEqual([call.args[0] for call in probe.call_args_list],
                         [self.installed, self.installed, self.lock, self.installed, self.lock])
        native_command.assert_not_called()
        self.assertEqual(self.lock.read_bytes(), b"session bytes must remain unchanged")
        self.assertEqual(receipt["status"], "passed")
        self.assertEqual(receipt["win32Errors"], [32, 33])
        self.assertEqual(receipt["activationLocks"], 1)
        self.assertEqual(receipt["filesProbed"], 5)
        self.assertEqual(receipt["elapsedSeconds"], 0.2)
        self.assertFalse(receipt["alreadyFree"])

    def test_executable_wait_cannot_grant_a_fresh_timeout_to_the_activation_lock(self):
        receipt = {}
        with patch.object(release, "exclusive_launcher_error", side_effect=[32, None, 33, None, 33]):
            with self.assertRaisesRegex(RuntimeError, "activation-owner-lock.*Win32 error 33"):
                release.wait_for_installer_readiness(self.installed, receipt, timeout=0.15)
        self.assertAlmostEqual(sum(self.sleeps), 0.15)
        self.assertEqual(receipt["attempts"], 3)
        self.assertEqual(receipt["status"], "failed")
        self.assertEqual(receipt["lastProbePath"], str(self.lock))

    def test_non_lock_errors_and_close_failure_are_not_retried(self):
        close_error = OSError("native close failed")
        close_error.winerror = 6
        for result in (2, 5, close_error):
            receipt = {}
            with self.subTest(result=result), \
                    patch.object(release, "exclusive_launcher_error", side_effect=[result]) as probe:
                with self.assertRaises((RuntimeError, OSError)):
                    release.wait_for_installer_readiness(self.installed, receipt)
            self.assertEqual(probe.call_count, 1)
            self.assertEqual(receipt["status"], "failed")
            self.assertEqual(receipt["finalWin32Error"], getattr(result, "winerror", result))
        self.assertEqual(self.sleeps, [])

    def test_excessive_activation_enumeration_fails_before_any_probe_or_setup(self):
        receipt = {}
        with patch.object(Path, "glob", return_value=iter([self.lock] * 257)), \
                patch.object(release, "exclusive_launcher_error") as probe, \
                patch.object(release, "install") as install:
            with self.assertRaisesRegex(RuntimeError, "256 activation locks"):
                release.wait_for_installer_readiness(self.installed, receipt)
        probe.assert_not_called()
        install.assert_not_called()
        self.assertEqual(receipt["status"], "failed")


class FreshInstallProgressTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.output = self.root / "reports" / "fresh-install.json"
        self.portable = self.root / "portable.exe"
        self.portable.write_bytes(b"verified portable bytes")
        self.upgrade_error = None
        self.stack = self.enterContext(ExitStack())
        self.stack.enter_context(patch.dict(release.os.environ, {"RUNNER_TEMP": str(self.root)}))
        self.stack.enter_context(patch.object(desktop, "known_local_app_data", return_value=self.root))
        self.probe = self.stack.enter_context(patch.object(release, "exclusive_launcher_error", return_value=None))
        self.install = self.stack.enter_context(patch.object(release, "install", side_effect=self.install_fixture))
        self.stack.enter_context(patch.object(release, "check_registry"))
        self.runtime = self.stack.enter_context(patch.object(release, "test_runtime", side_effect=self.runtime_fixture))
        self.uninstall = self.stack.enter_context(patch.object(release, "uninstall_owned", side_effect=self.uninstall_fixture))

    def report(self):
        return json.loads(self.output.read_text(encoding="utf-8"))

    def install_fixture(self, setup, folder, *, upgrade=False):
        if upgrade:
            report = self.report()
            self.assertEqual(report["stage"], "same-version-upgrade")
            self.assertEqual(report["preUpgradeReadiness"]["status"], "passed")
            if self.upgrade_error is not None:
                raise self.upgrade_error
        folder.mkdir(exist_ok=True)
        (folder / "BlockHarbor.exe").write_bytes(self.portable.read_bytes())
        (folder / "Uninstall.exe").write_bytes(b"owned uninstaller")

    def runtime_fixture(self, installed, root, version, *, shutdowns, on_shutdown):
        shutdowns.append({"status": "passed", "processHandleClosed": True})
        on_shutdown()

    def uninstall_fixture(self, uninstaller, folder):
        self.assertTrue(self.report()["runtimeShutdowns"][0]["processHandleClosed"])
        (folder / "BlockHarbor.exe").unlink()
        uninstaller.unlink()

    def run_fixture(self):
        release.test_fresh_install(Path("owned-setup.exe"), self.portable, "2.7.14", self.output,
                                   signer=Mock(enabled=False, inline=False))

    def test_success_records_readiness_before_one_upgrade_and_shutdown_before_uninstall(self):
        self.run_fixture()
        self.assertEqual([call.kwargs for call in self.install.call_args_list], [{}, {"upgrade": True}])
        self.assertEqual(self.report()["status"], "passed")
        self.assertEqual(self.report()["stage"], "complete")
        self.assertTrue(self.report()["preUpgradeReadiness"]["alreadyFree"])
        self.uninstall.assert_called_once()

    def test_passed_readiness_never_retries_a_later_nsis_busy_rejection(self):
        self.upgrade_error = subprocess.CalledProcessError(
            41, "owned-setup", stderr=b"BH_INSTALLER_GUARD/1|launcher-open|32\r\n")
        with patch.object(release.sys, "stderr", io.StringIO()), \
                self.assertRaises(subprocess.CalledProcessError) as caught:
            self.run_fixture()
        self.assertIs(caught.exception, self.upgrade_error)
        report = self.report()
        self.assertEqual(self.install.call_count, 2)
        self.assertEqual(report["stage"], "same-version-upgrade")
        self.assertEqual(report["preUpgradeReadiness"]["status"], "passed")
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["diagnosticGuard"], "launcher-busy")
        self.assertEqual(report["setupExitCode"], 41)
        self.assertEqual(report["nativeGuard"], {
            "status": "recorded", "guard": "launcher-open", "win32Error": 32})
        self.runtime.assert_not_called()
        self.uninstall.assert_not_called()

    def test_failed_readiness_never_invokes_autoupdate(self):
        self.probe.return_value = 5
        with self.assertRaisesRegex(RuntimeError, "Win32 error 5"):
            self.run_fixture()
        self.install.assert_called_once()
        self.assertEqual(self.report()["stage"], "pre-upgrade-readiness")
        self.assertEqual(self.report()["preUpgradeReadiness"]["status"], "failed")
        self.runtime.assert_not_called()

    def test_temp_cleanup_error_cannot_erase_the_primary_busy_guard_receipt(self):
        real_temporary_directory = tempfile.TemporaryDirectory
        @contextmanager
        def failed_cleanup(**kwargs):
            with real_temporary_directory(**kwargs) as temporary:
                try:
                    yield temporary
                finally:
                    raise PermissionError("fixture cleanup remained locked")
        self.upgrade_error = subprocess.CalledProcessError(41, "owned-setup")
        with patch.object(release.tempfile, "TemporaryDirectory", side_effect=failed_cleanup):
            with self.assertRaisesRegex(PermissionError, "cleanup remained locked"):
                self.run_fixture()
        self.assertEqual(self.report()["setupExitCode"], 41)
        self.assertEqual(self.report()["diagnosticGuard"], "launcher-busy")
        self.assertEqual(self.report()["stage"], "same-version-upgrade")


class FreshRuntimeShutdownTests(unittest.TestCase):
    def test_even_early_runtime_failure_closes_owned_handle_and_persists_shutdown_receipt(self):
        shutdowns, persisted = [], []
        process = Mock(pid=321, poll=Mock(return_value=0), wait=Mock(return_value=0))
        with tempfile.TemporaryDirectory() as temporary:
            installed, root = Path(temporary) / "BlockHarbor.exe", Path(temporary)
            with patch.dict(release.os.environ, {"SystemRoot": str(root)}), \
                    patch.object(release.subprocess, "Popen", return_value=process), \
                    patch.object(release.subprocess, "run") as kill, \
                    patch.object(release, "wait_for_owned_launcher_release") as probe:
                with self.assertRaisesRegex(RuntimeError, "exited before serving"):
                    release.test_runtime(installed, root, "2.7.14", shutdowns=shutdowns,
                                         on_shutdown=lambda: persisted.append(dict(shutdowns[0])))
        kill.assert_not_called()
        process._handle.Close.assert_called_once_with()
        probe.assert_called_once()
        self.assertEqual(persisted[0]["status"], "passed")
        self.assertTrue(persisted[0]["processHandleClosed"])


class OwnedUninstallerTests(unittest.TestCase):
    def test_owned_uninstaller_uses_nsis_wait_mode_then_verifies_registration_cleanup(self):
        folder = PureWindowsPath(r"C:\runner temp\Обновление приложения")
        uninstaller = folder / "Uninstall.exe"
        events = []
        with patch.object(release.subprocess, "run", side_effect=lambda *args, **kwargs: events.append((args, kwargs))), \
                patch.object(release, "ensure_ci", side_effect=lambda: events.append("registration-checked")):
            release.uninstall_owned(uninstaller, folder)
        expected = (r'"C:\runner temp\Обновление приложения\Uninstall.exe" /S '
                    r'_?=C:\runner temp\Обновление приложения')
        self.assertEqual(events, [((expected,), {"check": True, "timeout": 90}), "registration-checked"])

    def test_real_uninstaller_failure_cannot_be_reported_as_clean_removal(self):
        error = subprocess.CalledProcessError(2, "owned-uninstaller")
        with patch.object(release.subprocess, "run", side_effect=error), \
                patch.object(release, "ensure_ci") as registration_check:
            with self.assertRaises(subprocess.CalledProcessError):
                release.uninstall_owned(Path("Uninstall.exe"), Path("owned-folder"))
            registration_check.assert_not_called()


class RequiredDesktopGateTests(unittest.TestCase):
    def test_required_cli_rejects_unavailable_and_preserves_the_explicit_report(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            argv = ["smoke", "--setup", "setup.exe", "--portable", "app.exe", "--version", "2.7.11",
                    "--output", str(output), "--require-desktop"]
            with patch.object(sys, "argv", argv), \
                    patch.object(desktop, "run", side_effect=lambda _args, report: report.update(status="unavailable")), \
                    patch.object(desktop.traceback, "print_exc"):
                with self.assertRaisesRegex(RuntimeError, "Required native Windows desktop acceptance"):
                    desktop.main()
            report = json.loads((output / "report.json").read_text())
            self.assertEqual(report["status"], "unavailable")
            self.assertIn("unavailable", report["error"])

    def test_required_cli_accepts_only_a_completed_native_pass(self):
        with tempfile.TemporaryDirectory() as temporary:
            argv = ["smoke", "--setup", "setup.exe", "--portable", "app.exe", "--version", "2.7.11",
                    "--output", temporary, "--require-desktop"]
            with patch.object(sys, "argv", argv), \
                    patch.object(desktop, "run", side_effect=lambda _args, report: report.update(status="passed")):
                desktop.main()
            self.assertEqual(json.loads((Path(temporary) / "report.json").read_text())["status"], "passed")


if __name__ == "__main__":
    unittest.main()
