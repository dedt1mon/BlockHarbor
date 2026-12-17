"""Development runtime cannot adopt stable data, registrations or update jobs."""

from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import main
from launcher import experience, platforms, product, skin_identity, uninstall, updates, window, windows_identity


BUILD_ID = "1234567890abcdef1234567890abcdef12345678"


class DevelopmentRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(product, "_identity", product.make_identity("development", BUILD_ID)))
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.root), "XDG_DATA_HOME": str(self.root)}))

    def test_default_data_and_shell_identity_are_separate_from_stable(self):
        with patch.object(platforms.sys, "platform", "win32"):
            self.assertEqual(platforms.data_root(), self.root / "BlockHarbor-Dev")
            self.assertEqual(platforms.external_updates()["kind"], "development")
        values = dict(windows_identity.property_values(self.root / "BlockHarbor.exe"))
        self.assertEqual(values[4], "BlockHarbor Development")
        self.assertEqual(values[5], "BlockHarbor.Development")
        # Product identity is fixed by packaged metadata, never by inherited env.
        with patch.dict(os.environ, {"BLOCKHARBOR_PROFILE": "stable", "BLOCKHARBOR_DATA_DIR": str(self.root / "BlockHarbor")}):
            self.assertEqual(product.profile().name, "development")
            self.assertEqual(platforms.data_root(), self.root / "BlockHarbor-Dev")

    def test_overlapping_stable_roots_are_rejected_before_any_app_owner_or_file_write(self):
        stable = self.root / "BlockHarbor"
        stable.mkdir()
        sentinel = stable / "settings.sqlite3"
        sentinel.write_bytes(b"stable database sentinel")
        with patch.object(platforms.sys, "platform", "win32"), \
                patch.object(main, "SessionCoordinator", side_effect=AssertionError("Must reject before session registration")) as owner:
            for target in (stable, stable / "instances" / "world", stable / ".." / "BlockHarbor", self.root):
                with self.subTest(target=target), self.assertRaisesRegex(ValueError, "стабильного"):
                    main.App(target)
            owner.assert_not_called()
        self.assertEqual(sentinel.read_bytes(), b"stable database sentinel")
        self.assertEqual(list(stable.iterdir()), [sentinel])
        self.assertEqual(platforms.validate_data_root(self.root / "BlockHarbor-Dev"), self.root / "BlockHarbor-Dev")
        self.assertFalse((self.root / "BlockHarbor-Dev").exists())

    def test_alias_to_stable_data_is_rejected(self):
        stable = self.root / "BlockHarbor"
        stable.mkdir()
        alias = self.root / "looks-like-test-data"
        try:
            alias.symlink_to(stable, target_is_directory=True)
        except OSError as exc:
            self.skipTest("Directory symlinks unavailable: " + str(exc))
        with patch.object(platforms.sys, "platform", "win32"):
            for target in (alias, alias / "nested"):
                with self.subTest(target=target), self.assertRaisesRegex(ValueError, "стабильного"):
                    platforms.validate_data_root(target)
        self.assertEqual(list(stable.iterdir()), [])

    def test_legacy_preparation_cannot_bypass_data_guard(self):
        from launcher import legacy_acceptance
        stable = self.root / "BlockHarbor"
        with patch.object(platforms.sys, "platform", "win32"), \
                patch.object(sys, "argv", ["main.py", "--data", str(stable), "--prepare-legacy-acceptance"]), \
                patch.object(legacy_acceptance, "prepare_data") as prepare, \
                self.assertRaisesRegex(ValueError, "стабильного"):
            main.run()
        prepare.assert_not_called()
        self.assertFalse(stable.exists())

    def test_app_wires_managed_updates_and_exposes_the_actual_build(self):
        with patch("launcher.aliases.ensure_skin_support"):
            app = main.App(self.root / "BlockHarbor-Dev")
        self.addCleanup(app.close)
        app.store.set("autoUpdate", "1")
        state = app.state()
        self.assertEqual(state["buildProfile"], "development")
        self.assertEqual(state["buildId"], BUILD_ID)
        self.assertEqual(state["appVersion"], main.VERSION)
        self.assertEqual(state["appDisplayName"], "BlockHarbor Development")
        self.assertIn(BUILD_ID[:12], state["appDisplayVersion"])
        with patch.object(updates, "open_https", side_effect=AssertionError("No release discovery")), \
                patch.object(app.transfers, "submit", side_effect=AssertionError("No installer download")), \
                patch.object(updates.subprocess, "Popen", side_effect=AssertionError("No installer process")):
            app.updates.start_auto()
            app.updates.tick_auto()
            info = app.updates.handle("updateCheck", {})
            self.assertEqual(info["managedUpdate"]["kind"], "development")
            self.assertFalse(info["autoEnabled"])
            self.assertIsNone(app.updates._auto_worker)
            for action in ("updateDownload", "updateInstall", "updateRollback", "updateAutomatic", "updateChannel"):
                with self.subTest(action=action), self.assertRaisesRegex(ValueError, "development"):
                    app.updates.handle(action, {"enabled": True, "channel": "stable", "acknowledge": True})
        self.assertFalse((self.root / "BlockHarbor").exists())

    def test_development_never_opens_the_stable_windows_credential_backend(self):
        # An explicit path cannot opt development back into the stable vault.
        with patch.object(skin_identity, "os", SimpleNamespace(name="nt", environ=os.environ, path=os.path)), \
                patch.object(skin_identity, "WindowsCredentials") as vault:
            for root in (self.root / "BlockHarbor", self.root / "custom"):
                self.assertIsNone(skin_identity.vault_for(SimpleNamespace(root=root)))
            vault.assert_not_called()
            own = SimpleNamespace(root=self.root / "BlockHarbor-Dev")
            self.assertIs(skin_identity.vault_for(own), vault.return_value)
            vault.assert_called_once_with()
        target = skin_identity.WindowsCredentials.target("https://skin-test.invalid", "player")
        self.assertTrue(target.startswith("BlockHarbor-Dev/SharedSkin/v1/"))
        with patch.object(product, "_identity", product.make_identity("stable")), \
                patch.object(skin_identity, "os", SimpleNamespace(name="nt", environ=os.environ, path=os.path)):
            self.assertIsNone(skin_identity.vault_for(own))
            stable = skin_identity.WindowsCredentials.target("https://skin-test.invalid", "player")
            self.assertTrue(stable.startswith("BlockHarbor/SharedSkin/v1/"))
            self.assertNotEqual(target, stable)

    def test_aliased_development_directory_cannot_open_a_credential_vault(self):
        stable = self.root / "BlockHarbor"
        stable.mkdir()
        alias = self.root / "BlockHarbor-Dev"
        try:
            alias.symlink_to(stable, target_is_directory=True)
        except OSError as exc:
            self.skipTest("Directory symlinks unavailable: " + str(exc))
        with patch.object(skin_identity, "os", SimpleNamespace(name="nt", environ=os.environ, path=os.path)), \
                patch.object(skin_identity, "WindowsCredentials") as vault:
            for path in (alias, stable):
                self.assertIsNone(skin_identity.vault_for(SimpleNamespace(root=path)))
            vault.assert_not_called()

    def test_development_html_is_marked_before_window_registration(self):
        source = (main.HERE / "ui/index.html").read_bytes()
        page = main.launcher_html(source).decode("utf-8")
        self.assertIn('<body data-build-profile="development">', page)
        self.assertIn("<title>BlockHarbor Development</title>", page)
        self.assertNotIn("data-product-name", page)
        self.assertIn('name="blockharbor-build" content="' + BUILD_ID + '"', page)
        self.assertIn('V<span data-app-version>3.0.1</span>', page)
        self.assertNotIn("Development " + BUILD_ID[:12], page)
        with patch.object(product, "_identity", product.make_identity("stable")):
            self.assertEqual(main.launcher_html(source), source)

    def test_native_window_uses_its_product_class_and_title(self):
        frame = object.__new__(window.NativeFrame)
        frame.user = Mock()
        frame.user.GetWindowTextW.side_effect = lambda handle, buffer, length: setattr(buffer, "value", "BlockHarbor Development")
        frame.user.GetWindowThreadProcessId.side_effect = lambda handle, pid: setattr(pid._obj, "value", 1234)
        for name, expected_pid in (("BlockHarborDevelopmentWindow", 1234), ("BlockHarborWindow", 0)):
            frame.user.GetClassNameW.side_effect = lambda handle, buffer, length, name=name: setattr(buffer, "value", name)
            self.assertEqual(frame._identity(7)[2], expected_pid)
        frame.alive = Mock(return_value=True)
        frame.hwnd, frame.registration_marker = 7, "a" * 24
        frame._identity = Mock(return_value=("Chrome_WidgetWin_1", "BlockHarbor Development [" + frame.registration_marker + "]", 1234))
        self.assertTrue(frame.current())
        frame._identity.return_value = ("Chrome_WidgetWin_1", "BlockHarbor [" + frame.registration_marker + "]", 1234)
        self.assertFalse(frame.current())

    def test_build_shortcut_has_a_distinct_name_and_preserves_the_data_root(self):
        executable = self.root / "Program Files" / "BlockHarbor.exe"
        executable.parent.mkdir()
        executable.touch()
        custom = self.root / "development data"
        store = SimpleNamespace(root=custom, get=Mock(return_value="winter"), profile=Mock(return_value={"name": "Same world"}))
        owner = SimpleNamespace(store=store)
        names = []
        for profile in (product.make_identity("stable"), product.make_identity("development", BUILD_ID)):
            with patch.object(product, "_identity", profile), \
                    patch.object(experience, "os", SimpleNamespace(name="nt", environ=os.environ, getenv=os.getenv)), \
                    patch.dict(os.environ, {"BLOCKHARBOR_LAUNCHER_EXE": str(executable)}), \
                    patch.object(experience.subprocess, "CREATE_NO_WINDOW", 0, create=True), \
                    patch.object(experience.subprocess, "run") as run, \
                    patch.object(windows_identity, "mark_desktop_shortcut"):
                experience.Experience.shortcut(owner, "a" * 32)
                env = run.call_args.kwargs["env"]
                names.append(env["BH_SHORTCUT_NAME"])
                self.assertEqual(env["BH_SHORTCUT_INDEX"], "2" if profile.profile.development else "0")
                self.assertEqual(env["BH_SHORTCUT_TARGET"], str(executable))
                self.assertEqual(env["BH_SHORTCUT_ARGS"], subprocess.list2cmdline(["--data", str(custom), "--profile", "a" * 32]))
        self.assertEqual(names[0], "BlockHarbor — Same world-aaaaaa.lnk")
        self.assertEqual(names[1], "BlockHarbor Development — Same world-aaaaaa.lnk")

    def test_update_lookup_and_uninstaller_only_consult_development_registration(self):
        stable, development = self.root / "stable-install", self.root / "dev-install"
        for folder in (stable, development):
            folder.mkdir()
            (folder / "BlockHarbor.exe").touch()
            (folder / "Uninstall.exe").touch()
        opened = []

        @contextmanager
        def open_key(hive, key, reserved, access):
            opened.append(key)
            yield key

        def value(key, name):
            if name == "UninstallWaitProtocol":
                return 1, 4
            return str(development if key.endswith("BlockHarbor-Dev") else stable), 1

        registry = SimpleNamespace(HKEY_CURRENT_USER=1, KEY_READ=2, KEY_WOW64_64KEY=4,
                                   REG_SZ=1, REG_DWORD=4, OpenKey=open_key, QueryValueEx=value)
        with patch.dict(sys.modules, {"winreg": registry}), \
                patch.object(uninstall.sys, "platform", "win32"), \
                patch.dict(os.environ, {"BLOCKHARBOR_LAUNCHER_EXE": ""}):
            service = object.__new__(updates.UpdateService)
            self.assertEqual(service._launcher(), development / "BlockHarbor.exe")
            with patch.dict(os.environ, {"BLOCKHARBOR_LAUNCHER_EXE": str(development / "BlockHarbor.exe")}):
                self.assertEqual(uninstall.executable(), development / "Uninstall.exe")
            with patch.dict(os.environ, {"BLOCKHARBOR_LAUNCHER_EXE": str(stable / "BlockHarbor.exe")}):
                with self.assertRaisesRegex(ValueError, "не относится"):
                    uninstall.executable()
        self.assertTrue(opened)
        self.assertTrue(all(key.endswith("BlockHarbor-Dev") for key in opened))


if __name__ == "__main__":
    unittest.main()
