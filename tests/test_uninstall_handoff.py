"""The Settings handoff opens a known wizard, never deletes or kills anything."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from launcher import uninstall
from main import App


class UninstallTargetTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.folder = self.root / "installed"
        self.folder.mkdir()
        self.exe = self.folder / "BlockHarbor.exe"
        self.wizard = self.folder / "Uninstall.exe"
        self.exe.touch()
        self.wizard.touch()
        self.enterContext(patch.object(uninstall.sys, "platform", "win32"))
        self.registration = self.enterContext(patch.object(uninstall, "_registration", return_value=(str(self.folder), str(self.folder))))
        self.enterContext(patch.dict(os.environ, {"BLOCKHARBOR_LAUNCHER_EXE": str(self.exe), "BLOCKHARBOR_BOOTSTRAP_PID": "31415"}))

    def test_registered_current_install_opens_normal_wizard_after_both_processes_exit(self):
        self.assertEqual(uninstall.availability(), {"available": True, "reason": ""})
        with patch.object(uninstall.subprocess, "Popen") as spawn, patch.object(uninstall.os, "getpid", return_value=27182):
            uninstall.launch()
        self.assertEqual(spawn.call_args.args[0], [str(self.wizard), "/WAITPID=27182", "/WAITBOOTSTRAP=31415"])
        self.assertEqual(spawn.call_args.kwargs["cwd"], self.folder)
        self.assertTrue(spawn.call_args.kwargs["close_fds"])

    def test_portable_copy_cannot_uninstall_a_different_registered_install(self):
        portable = self.root / "BlockHarbor.exe"
        portable.touch()
        with patch.dict(os.environ, {"BLOCKHARBOR_LAUNCHER_EXE": str(portable)}):
            self.assertFalse(uninstall.availability()["available"])
            with self.assertRaises(ValueError):
                uninstall.launch()

    def test_mismatched_registration_missing_wizard_and_redirected_wizard_are_rejected(self):
        self.registration.return_value = (str(self.folder), str(self.root))
        self.assertFalse(uninstall.availability()["available"])
        self.registration.return_value = (str(self.folder), str(self.folder))
        self.wizard.unlink()
        self.assertFalse(uninstall.availability()["available"])
        self.wizard.symlink_to(self.exe)
        self.assertFalse(uninstall.availability()["available"])

    def test_old_installer_missing_wait_protocol_stays_open_with_actionable_reason(self):
        self.registration.side_effect = FileNotFoundError("UninstallWaitProtocol")
        result = uninstall.availability()
        self.assertFalse(result["available"])
        self.assertIn("установщика", result["reason"])

    def test_target_is_checked_again_at_click_time(self):
        self.assertTrue(uninstall.availability()["available"])
        self.wizard.unlink()
        with patch.object(uninstall.subprocess, "Popen") as spawn, self.assertRaises(ValueError):
            uninstall.launch()
        spawn.assert_not_called()


class AppUninstallTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("launcher.aliases.ensure_skin_support"))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "data"
        self.app = App(self.root)
        self.addCleanup(self.app.close)
        self.app.shutdown = Mock()
        self.spawn = self.enterContext(patch.object(uninstall, "launch"))
        self.later = self.enterContext(patch.object(self.app, "later"))

    def test_success_hands_off_once_then_schedules_normal_shutdown(self):
        result = self.app.action("uninstallLauncher", {})
        self.assertTrue(result["closing"])
        self.spawn.assert_called_once_with()
        self.later.assert_called_once_with(0.5, self.app.request_close)
        with self.assertRaises(ValueError):
            self.app.action("uninstallLauncher", {})
        self.spawn.assert_called_once()

    def test_busy_download_other_window_or_game_never_launches_wizard(self):
        with patch.object(self.app.transfers, "active", return_value=True):
            with self.assertRaisesRegex(ValueError, "загрузок"):
                self.app.action("uninstallLauncher", {})
        other = App(self.root)
        try:
            with self.assertRaisesRegex(ValueError, "остальные окна"):
                self.app.action("uninstallLauncher", {})
        finally:
            other.close()
        with patch.object(self.app, "game_running", return_value=True):
            with self.assertRaisesRegex(ValueError, "Minecraft"):
                self.app.action("uninstallLauncher", {})
        self.spawn.assert_not_called()
        self.later.assert_not_called()

    def test_spawn_failure_does_not_close_or_block_the_launcher(self):
        self.spawn.side_effect = OSError("cannot open wizard")
        with self.assertRaises(OSError):
            self.app.action("uninstallLauncher", {})
        self.assertFalse(self.app.uninstall_pending)
        self.later.assert_not_called()
        self.app.action("settings", {"steamAutoStart": True})


if __name__ == "__main__":
    unittest.main()
