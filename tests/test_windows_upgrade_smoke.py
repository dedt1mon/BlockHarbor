"""The upgrade gate must reject unverified executables and lost player data."""

import hashlib
import io
import json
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
        self.assertEqual(receipt, {"version": "2.7.11", "sha256": self.pin, "bytes": len(self.content)})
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

    def test_generic_installer_failure_and_assertion_are_not_assigned_an_invented_guard(self):
        for error, exit_code in [(subprocess.CalledProcessError(2, "owned-setup"), 2),
                                 (AssertionError("world bytes changed"), None)]:
            report = {"stage": "preserve-worlds", "completedStages": []}
            release.record_upgrade_failure(report, error)
            self.assertEqual(report["status"], "failed")
            self.assertEqual(report["stage"], "preserve-worlds")
            self.assertEqual(report["setupExitCode"], exit_code)
            self.assertIsNone(report["diagnosticGuard"])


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
