"""Managed installers cannot discover, download or run the Windows updater."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import main
from launcher import platforms, updates
from launcher.store import Store
from launcher.transfers import TransferManager


class PlatformDataRootTests(unittest.TestCase):
    def test_windows_keeps_existing_localappdata_even_when_xdg_is_set(self):
        with patch.object(platforms.sys, "platform", "win32"), \
                patch.dict(os.environ, {"LOCALAPPDATA": "/test/windows-data", "XDG_DATA_HOME": "/test/flatpak-data"}):
            self.assertEqual(main.default_root(), Path("/test/windows-data/BlockHarbor"))
            self.assertIsNone(platforms.external_updates())

    def test_linux_uses_absolute_sandbox_data_path_and_preserves_legacy_fallback(self):
        with tempfile.TemporaryDirectory() as temporary:
            # Mocking sys.platform does not change pathlib's host path flavour.
            # Use a real absolute host path so this also exercises XDG on Windows.
            home = Path(temporary).resolve()
            sandbox = home / ".var" / "app" / platforms.APP_ID / "data"
            with patch.object(platforms.sys, "platform", "linux"), \
                    patch.object(platforms.Path, "home", return_value=home):
                with patch.dict(os.environ, {"XDG_DATA_HOME": str(sandbox), "LOCALAPPDATA": "/not-linux"}):
                    self.assertEqual(main.default_root(), sandbox / "BlockHarbor")
                for invalid in ("", "relative-data"):
                    with patch.dict(os.environ, {"XDG_DATA_HOME": invalid, "LOCALAPPDATA": "/not-linux"}):
                        self.assertEqual(main.default_root(), home / ".local" / "share" / "BlockHarbor")

    def test_mac_uses_writable_application_support_not_bundle_or_other_platform_root(self):
        with patch.object(platforms.sys, "platform", "darwin"), \
                patch.object(platforms.Path, "home", return_value=Path("/Users/tester")), \
                patch.dict(os.environ, {"XDG_DATA_HOME": "/read-only/app", "LOCALAPPDATA": "/windows-only"}):
            self.assertEqual(main.default_root(), Path("/Users/tester/Library/Application Support/BlockHarbor"))
            self.assertEqual(platforms.external_updates()["kind"], "macos")

    def test_flatpak_provider_requires_exact_app_identity_and_linux(self):
        for platform, identity, expected in (("linux", platforms.APP_ID, True),
                                             ("linux", "io.github.other.App", False),
                                             ("darwin", platforms.APP_ID, False),
                                             ("win32", platforms.APP_ID, False)):
            with self.subTest(platform=platform, identity=identity), \
                    patch.object(platforms.sys, "platform", platform), \
                    patch.dict(os.environ, {"FLATPAK_ID": identity}):
                self.assertEqual(platforms.flatpak(), expected)


class ManagedUpdateProviderTests(unittest.TestCase):
    def setUp(self):
        self.directory = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.directory)
        self.store = Store(self.root)
        self.transfers = TransferManager(self.root)
        self.addCleanup(self.transfers.close, timeout=1)
        self.provider = {"kind": "flatpak", "title": "Обновления Flatpak",
                         "message": "Use the same Flatpak repository.",
                         "command": "flatpak update " + platforms.APP_ID}
        self.service = updates.UpdateService(self.store, self.transfers, "2.7.1",
                                             managed_update=self.provider)
        self.addCleanup(self.service.close, timeout=1)

    def test_check_and_automatic_tick_never_contact_release_service(self):
        with patch.object(updates, "open_https", side_effect=AssertionError("Windows release network")) as network, \
                patch.object(self.service, "_check", side_effect=AssertionError("Windows release discovery")) as discover, \
                patch.object(updates.subprocess, "Popen", side_effect=AssertionError("Windows updater launched")) as spawn:
            self.service.start_auto()
            self.service.tick_auto()
            state = self.service.handle("updateCheck", {})
            self.assertEqual(state["managedUpdate"], self.provider)
            self.assertFalse(state["autoEnabled"])
            self.assertFalse(state["available"])
            self.assertIsNone(state["release"])
            self.assertIsNone(state["pending"])
            self.assertIsNone(self.service._auto_worker)
            network.assert_not_called()
            discover.assert_not_called()
            spawn.assert_not_called()

    def test_managed_install_and_download_actions_cannot_create_exe_tasks(self):
        with patch.object(self.transfers, "submit", side_effect=AssertionError("Unexpected download")) as download, \
                patch.object(updates.subprocess, "Popen", side_effect=AssertionError("Unexpected installer")) as spawn:
            for action in ("updateDownload", "updateInstall", "updateRollback", "updateChannel", "updateAutomatic", "updateCancelInstall"):
                with self.subTest(action=action), self.assertRaisesRegex(ValueError, "Flatpak"):
                    self.service.handle(action, {"enabled": True, "channel": "preview", "acknowledge": True})
            for operation in (self.service.download, self.service.schedule_install,
                              lambda: self.service.set_automatic(True)):
                with self.assertRaisesRegex(ValueError, "Flatpak"):
                    operation()
            download.assert_not_called()
            spawn.assert_not_called()
        self.assertFalse(list(self.root.rglob("*.exe")))

    def test_managed_provider_preserves_windows_preference_and_ignores_pending_windows_receipts(self):
        self.store.set("autoUpdate", "1")
        saved = self.root / "updates/state.json"
        saved.write_text(json.dumps({"pending": {"stage": "queued", "version": "9.0.0"}, "private": "keep"}))
        original = saved.read_bytes()
        with patch.object(updates.UpdateService, "_load", side_effect=AssertionError("Do not restore Windows receipt")):
            service = updates.UpdateService(self.store, self.transfers, "2.7.1", managed_update=self.provider)
        try:
            self.assertFalse(service.automatic_enabled())
            self.assertIsNone(service.pending)
            service.start_auto()
            self.assertEqual(self.store.get("autoUpdate"), "1")
        finally:
            service.close(timeout=1)
        self.assertEqual(saved.read_bytes(), original)

    def test_unmanaged_windows_service_retains_existing_updater_contract(self):
        service = updates.UpdateService(self.store, self.transfers, "2.7.1")
        try:
            with patch.object(service, "_check", return_value={"real": "windows-discovery"}) as discover:
                self.assertEqual(service.check(), {"real": "windows-discovery"})
                discover.assert_called_once()
            self.assertIsNone(service.state()["managedUpdate"])
            self.assertTrue(service.automatic_enabled())
        finally:
            service.close(timeout=1)


if __name__ == "__main__":
    unittest.main()
