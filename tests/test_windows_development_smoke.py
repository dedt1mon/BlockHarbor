"""The destructive hosted-runner gate must refuse unowned or mislabeled inputs."""

import hashlib
import io
import json
import os
import shutil
from collections import UserDict
from contextlib import redirect_stderr
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import warnings
from zipfile import ZipFile

from launcher import product
from tools.installer_localization import read_catalog
from tools import smoke_windows_development as smoke
from launcher.version import VERSION


class Response(io.BytesIO):
    status = 200

    def __init__(self, content, *, length=None, url="https://release-assets.githubusercontent.com/fixture"):
        super().__init__(content)
        self.headers = {} if length is None else {"Content-Length": str(length)}
        self.url = url

    def geturl(self):
        return self.url


class WindowsEnvironment(UserDict):
    """Windows enumerates uppercase environment names but permits mixed lookup."""

    def __getitem__(self, key):
        return super().__getitem__(key.upper())


class DevelopmentVersionContractTests(unittest.TestCase):
    def test_current_development_version_is_independent_of_the_pinned_stable_baseline(self):
        self.assertEqual(smoke.STABLE_VERSION, "2.7.14")
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "isolation.json"
            argv = ["smoke_windows_development.py", "--setup", "development.exe",
                    "--portable", "BlockHarbor.exe", "--version", VERSION,
                    "--build-id", "a" * 40, "--stable-setup", "stable-2.7.14.exe",
                    "--output", str(output)]

            def completed(args, report):
                self.assertEqual(args.version, VERSION)
                self.assertEqual(args.stable_setup.name, "stable-2.7.14.exe")
                report.update(status="passed", stage="complete")

            with (patch.object(smoke.sys, "argv", argv), patch.object(smoke, "run", side_effect=completed) as run,
                  patch("builtins.print")):
                smoke.main()
            run.assert_called_once()
            self.assertEqual(json.loads(output.read_text())["version"], VERSION)
            output.unlink()
            argv[argv.index("--version") + 1] = "99.0.0"
            with (patch.object(smoke.sys, "argv", argv), patch.object(smoke, "run") as run,
                  redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error):
                smoke.main()
            self.assertEqual(error.exception.code, 2)
            run.assert_not_called()
            self.assertFalse(output.exists())


class PackagedRuntimeStartupTests(unittest.TestCase):
    def test_uppercase_windows_environment_reaches_packaged_runtime_without_data_override(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            data = root / "local" / "BlockHarbor-Dev"
            installed = root / "installed" / "BlockHarbor.exe"
            windows = root / "Windows"
            environment = WindowsEnvironment({"SYSTEMROOT": str(windows), "LOCALAPPDATA": str(data.parent),
                                              "PATH": "foreign tools", "JAVA_HOME": "foreign java",
                                              "PYTHONPATH": "foreign python", "VIRTUAL_ENV": "foreign venv"})
            # Reproduce the hosted-Windows failure even on the Linux test job.
            self.assertNotIn("SystemRoot", dict(environment))
            process = Mock()
            process.poll.return_value = None

            def start(arguments, **kwargs):
                self.assertEqual(arguments, [str(installed), "--no-browser"])
                child_environment = kwargs["env"]
                self.assertEqual(child_environment["SYSTEMROOT"], str(windows))
                self.assertEqual(child_environment["LOCALAPPDATA"], str(data.parent))
                self.assertEqual(child_environment["PATH"], os.pathsep.join((str(windows / "System32"), str(windows))))
                self.assertFalse({"JAVA_HOME", "PYTHONPATH", "VIRTUAL_ENV"}.intersection(child_environment))
                log = data / "logs/startup.log"
                log.parent.mkdir(parents=True)
                log.write_bytes(b"http://127.0.0.1:43123/#" + b"a" * 48 + b"\n")
                return process

            report = {"runtimeShutdowns": []}
            response = io.BytesIO(json.dumps({"appVersion": "2.7.14"}).encode())
            opener = Mock(open=Mock(return_value=response))
            with patch.object(smoke.os, "environ", environment), \
                    patch.object(smoke.subprocess, "Popen", side_effect=start) as spawn, \
                    patch.object(smoke, "build_opener", return_value=opener), \
                    patch.object(smoke.release, "stop_upgrade_runtime") as stop:
                with smoke.runtime(installed, data, "2.7.14", report) as call:
                    self.assertTrue(callable(call))
                spawn.assert_called_once()
                stop.assert_called_once_with(process, installed, report["runtimeShutdowns"][0])
            request = opener.open.call_args.args[0]
            self.assertEqual(request.full_url, "http://127.0.0.1:43123/api/state")
            self.assertEqual(request.get_header("Authorization"), "Bearer " + "a" * 48)


class FullUninstallTransitionTests(unittest.TestCase):
    def exercise(self, profile, body, *, leave_data=False):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            folder, data = root / "installed", root / profile.data_directory
            folder.mkdir()
            executable = folder / "BlockHarbor.exe"
            executable.write_bytes(b"owned application fixture")
            ownership = smoke.prepare_data(data)
            shortcuts = [root / "menu.lnk", root / "desktop.lnk"]
            for link in shortcuts:
                link.write_bytes(b"owned shortcut fixture")
            catalog = read_catalog(profile=profile.name)["ru"]
            version = "2.7.14" if profile == smoke.STABLE else "3.0.0"
            registration = {
                profile.app_registry_key: {"InstallLocation": (str(folder), 1)},
                profile.uninstall_registry_key: {"InstallLocation": (str(folder), 1),
                                                  "DisplayVersion": (version, 1),
                                                  "DisplayName": (profile.display_name, 1)},
            }
            registration_reads = []
            state = {"page": "choices", "pending": False, "polls": 0, "closed": False, "removed": False}
            process = Mock(returncode=0)
            process.poll.side_effect = lambda: 0 if state["closed"] else None
            native = Mock()

            def windows(_process):
                if state["pending"]:
                    state["polls"] += 1
                    state["page"] = ("confirmation", "progress", "finish-disabled", "finish")[min(state["polls"], 4) - 1]
                    if state["polls"] == 3:
                        if not leave_data:
                            shutil.rmtree(data)
                        executable.unlink()
                        for link in shortcuts:
                            link.unlink()
                        state["removed"] = True
                return [10]

            def controls(_window):
                if state["page"] == "choices":
                    texts = [catalog["RemoveApp"], catalog["RemoveAll"]]
                elif state["page"] == "confirmation":
                    texts = [catalog["RemoveAllSummary"]]
                elif state["page"] == "progress":
                    texts = ["Удаление файлов…"]
                else:
                    texts = [catalog["RemovedTitle"], catalog[body]]
                return [{"hwnd": 20 + index, "text": text} for index, text in enumerate(texts)]

            def click(_button):
                if state["page"] == "choices":
                    state["page"] = "confirmation"
                elif state["page"] == "confirmation":
                    # Native.click posts input; the old page remains visible.
                    state["pending"] = True
                else:
                    self.assertEqual(state["page"], "finish", "Clicked before the native finish button became enabled")
                    state["closed"] = True

            native.windows.side_effect = windows
            native.controls.side_effect = controls
            native.control.side_effect = lambda window, text: smoke.Native.control(native, window, text)
            native.click.side_effect = click
            native.send.return_value = 1
            native.user.GetDlgItem.return_value = 11
            native.user.IsWindowVisible.return_value = True
            native.user.IsWindowEnabled.side_effect = lambda _button: state["page"] == "finish"

            def registered(selected):
                self.assertEqual(selected, profile)
                registration_reads.append((state["page"], state["removed"]))
                return {} if state["removed"] else registration

            with patch.object(smoke.subprocess, "Popen", return_value=process), \
                    patch.object(smoke, "registered", side_effect=registered), \
                    patch.object(smoke, "menu_shortcut", return_value=shortcuts[0]), \
                    patch.object(smoke, "desktop_shortcut", return_value=shortcuts[1]), \
                    patch.object(smoke, "kill_owned"), \
                    patch.object(smoke.time, "sleep"):
                if leave_data:
                    with self.assertRaisesRegex(AssertionError, "left its owned data root"):
                        smoke.full_uninstall(native, folder, profile, data, ownership, version=version)
                    self.assertFalse(state["closed"], "Failed data-removal assertion must not click Finish")
                else:
                    smoke.full_uninstall(native, folder, profile, data, ownership, version=version)
                    self.assertTrue(state["closed"])
                    self.assertFalse(data.exists())
                self.assertEqual(state["polls"], 4, "Must pass the stale confirmation and disabled finish states")
                self.assertEqual(registration_reads[:2], [("choices", False), ("confirmation", False)])

    def test_stale_confirmation_is_not_finished_for_either_product_or_cleanup_result(self):
        for profile in (smoke.STABLE, smoke.DEVELOPMENT):
            for body in ("RemovedAllBody", "RemoteRetainedBody"):
                with self.subTest(profile=profile.name, body=body):
                    self.exercise(profile, body)

    def test_true_finish_page_does_not_replace_actual_data_removal_assertion(self):
        self.exercise(smoke.DEVELOPMENT, "RemoteRetainedBody", leave_data=True)

    def test_wrong_product_version_blocks_launch_or_destructive_confirmation(self):
        for profile, expected, wrong in ((smoke.STABLE, "2.7.14", "3.0.0"),
                                         (smoke.DEVELOPMENT, "3.0.0", "2.7.14")):
            for at_confirmation in (False, True):
                with self.subTest(profile=profile.name, at_confirmation=at_confirmation), \
                        tempfile.TemporaryDirectory() as temporary:
                    root = Path(temporary)
                    folder, data = root / "installed", root / profile.data_directory
                    folder.mkdir()
                    executable = folder / "BlockHarbor.exe"
                    executable.write_bytes(b"owned application fixture")
                    ownership = smoke.prepare_data(data)

                    def registration(version):
                        return {profile.app_registry_key: {"InstallLocation": (str(folder), 1)},
                                profile.uninstall_registry_key: {"InstallLocation": (str(folder), 1),
                                                                  "DisplayVersion": (version, 1),
                                                                  "DisplayName": (profile.display_name, 1)}}

                    values = [registration(expected), registration(wrong)] if at_confirmation else [registration(wrong)]
                    process = Mock()
                    process.poll.return_value = None
                    native = Mock()
                    native.windows.return_value = [10]
                    native.control.return_value = 20
                    native.send.return_value = 1
                    native.user.GetDlgItem.return_value = 11
                    with patch.object(smoke, "registered", side_effect=values) as registered, \
                            patch.object(smoke.subprocess, "Popen", return_value=process) as spawn, \
                            patch.object(smoke, "wait_for_uninstall_finish") as finish, \
                            patch.object(smoke, "kill_owned") as kill:
                        with self.assertRaisesRegex(AssertionError, "Wrong installed numeric version"):
                            smoke.full_uninstall(native, folder, profile, data, ownership, version=expected)
                        if at_confirmation:
                            spawn.assert_called_once()
                            native.click.assert_called_once_with(11)
                            kill.assert_called_once_with(process)
                        else:
                            spawn.assert_not_called()
                            native.click.assert_not_called()
                            kill.assert_not_called()
                        self.assertEqual(registered.call_count, 2 if at_confirmation else 1)
                        finish.assert_not_called()
                    smoke.require_owned_data(data, ownership)
                    self.assertEqual(executable.read_bytes(), b"owned application fixture")


class PinnedStableInputTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "stable.exe"
        self.content = b"MZ synthetic pinned stable fixture"
        self.pin = hashlib.sha256(self.content).hexdigest()

    def transfer(self, response):
        with patch.object(smoke, "STABLE_SETUP_BYTES", len(self.content)), \
                patch.object(smoke, "STABLE_SETUP_SHA256", self.pin), \
                patch.object(smoke, "build_opener", return_value=Mock(open=Mock(return_value=response))):
            return smoke.download_stable_setup(self.path)

    def test_exact_pin_is_checked_again_before_native_execution(self):
        receipt = self.transfer(Response(self.content, length=len(self.content)))
        self.assertEqual(receipt, {"version": "2.7.14", "sha256": self.pin, "bytes": len(self.content)})
        self.path.write_bytes(self.content[:-1] + b"X")
        with patch.object(smoke, "STABLE_SETUP_BYTES", len(self.content)), \
                patch.object(smoke, "STABLE_SETUP_SHA256", self.pin), \
                self.assertRaisesRegex(ValueError, "SHA-256"):
            smoke.verify_stable_setup(self.path)

    def test_bad_hash_truncation_oversize_or_external_redirect_never_leave_executable(self):
        for response in (Response(b"unverified"), Response(self.content, length=len(self.content) + 1),
                         Response(self.content, length=smoke.MAX_SETUP_BYTES + 1),
                         Response(self.content, url="https://attacker.invalid/file.exe")):
            with self.subTest(response=response), self.assertRaises(ValueError):
                self.transfer(response)
            self.assertFalse(self.path.exists())

    def test_existing_file_and_symlink_are_never_replaced_or_executed(self):
        self.path.write_bytes(b"unrelated existing file")
        with self.assertRaisesRegex(ValueError, "overwrite"):
            self.transfer(Response(self.content))
        self.assertEqual(self.path.read_bytes(), b"unrelated existing file")
        self.path.unlink()
        target = self.path.with_name("target.exe")
        target.write_bytes(self.content)
        try:
            self.path.symlink_to(target)
        except OSError:
            self.skipTest("Symlinks are unavailable")
        with self.assertRaisesRegex(ValueError, "regular file"):
            smoke.verify_stable_setup(self.path)


class PackagedProfileTests(unittest.TestCase):
    def test_only_unique_development_metadata_for_the_exact_checkout_is_accepted(self):
        expected = "a" * 40
        variants = (("development", expected, 1, True), ("stable", "", 1, False),
                    ("development", "b" * 40, 1, False), ("development", expected, 2, False))
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "portable.exe"
            for profile, build_id, copies, accepted in variants:
                with self.subTest(profile=profile, build_id=build_id, copies=copies):
                    with warnings.catch_warnings():
                        warnings.simplefilter("ignore", UserWarning)
                        with ZipFile(path, "w") as archive:
                            for _ in range(copies):
                                archive.writestr(product.METADATA_PATH,
                                                 product.encode_identity(product.make_identity(profile, build_id)))
                            if accepted:
                                for member in smoke.steam_runtime.FILES | {smoke.steam_runtime.RECEIPT}:
                                    name = smoke.steam_runtime.DIRECTORY + "/" + member
                                    archive.write(smoke.steam_runtime.ROOT / name, name)
                    with patch.object(smoke, "read_payload", return_value=SimpleNamespace(start=0, size=path.stat().st_size)):
                        if accepted:
                            smoke.verify_development_payload(path, expected)
                        else:
                            with self.assertRaises(ValueError):
                                smoke.verify_development_payload(path, expected)


    def test_native_lan_helper_required_even_while_rooms_are_paused(self):
        identity = product.make_identity("development", "b" * 40)
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "portable.exe"
            for changed in (False, True):
                with ZipFile(path, "w") as archive:
                    archive.writestr(product.METADATA_PATH, product.encode_identity(identity))
                    if changed:
                        for member in smoke.steam_runtime.FILES | {smoke.steam_runtime.RECEIPT}:
                            name = smoke.steam_runtime.DIRECTORY + "/" + member
                            raw = (smoke.steam_runtime.ROOT / name).read_bytes()
                            archive.writestr(name, b"X" + raw[1:] if member == smoke.steam_runtime.OVERLAY else raw)
                with self.subTest(changed=changed), patch.object(smoke, "read_payload",
                        return_value=SimpleNamespace(start=0, size=path.stat().st_size)), self.assertRaises(ValueError):
                    smoke.verify_development_payload(path, identity.build_id)


class OwnedFixtureTests(unittest.TestCase):
    def test_installed_development_routes_vanilla_to_lan_and_rejects_archived_exchange(self):
        import main
        from launcher import steam_room_provider
        identity = product.make_identity("development", "a" * 40)
        with (tempfile.TemporaryDirectory() as temporary, patch.object(product, "_identity", identity),
              patch.object(steam_room_provider, "_supported", return_value=True)):
            root = Path(temporary) / "dev"
            smoke.prepare_data(root)
            app = main.App(root)
            try:
                app.initialize_first_run()
                app.store.create("Development fixture", "1.20.1", "vanilla")

                def call(path, body=None):
                    if path == "api/state":
                        return app.state()
                    self.assertEqual((path, body), ("api/action", {"action": "roomExchangeRefresh"}))
                    with self.assertRaises(ValueError):
                        app.room_exchange_action(body["action"], {})
                    raise smoke.ApiFailure(400)

                smoke.verify_development_lan(call)
                for field, value in (("roomExchange", None), ("roomFeaturesEnabled", True),
                                     ("gameLanEnabled", False), ("localExecutionEnabled", False)):
                    with self.subTest(field=field), self.assertRaises(AssertionError):
                        smoke.verify_development_lan(lambda _: dict(app.state(), **{field: value}))
            finally:
                app.close()

    def test_seeded_fixture_runs_through_real_settings_validation_and_preserves_uuid(self):
        import main

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "data"
            smoke.prepare_data(root)
            with patch("launcher.aliases.ensure_skin_support"):
                app = main.App(root)
                try:
                    app.initialize_first_run()

                    def call(path, body=None):
                        if path == "api/state":
                            return app.state()
                        params = dict(body)
                        return app.action(params.pop("action"), params)

                    snapshot = smoke.seed_user_files(call, root, "Development fixture", "4096")
                    self.assertEqual(snapshot["settings"]["clientId"], "00000000-0000-4000-8000-000000000001")
                    self.assertEqual(snapshot["settings"]["mode"], "direct")
                    self.assertEqual(len(snapshot["files"]), 3)
                    smoke.release.verify_upgrade_state(root, snapshot)
                finally:
                    app.close()

    def test_real_default_root_must_be_absent_before_fixture_creation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "BlockHarbor-Dev"
            root.mkdir()
            (root / "keep-player-data").write_bytes(b"owned by someone else")
            with self.assertRaises(FileExistsError):
                smoke.prepare_data(root)
            self.assertEqual((root / "keep-player-data").read_bytes(), b"owned by someone else")
            self.assertFalse((root / "settings.sqlite3").exists())

    def test_changed_or_replaced_marker_blocks_full_removal(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "BlockHarbor-Dev"
            owner = smoke.prepare_data(root)
            smoke.require_owned_data(root, owner)
            marker = root / owner[1]
            marker.write_bytes(b"changed")
            with self.assertRaisesRegex(RuntimeError, "ownership marker"):
                smoke.require_owned_data(root, owner)
            marker.write_bytes(owner[2])
            link = root / "second-link"
            try:
                os.link(marker, link)
            except OSError:
                self.skipTest("Hardlinks are unavailable")
            with self.assertRaisesRegex(RuntimeError, "ownership marker"):
                smoke.require_owned_data(root, owner)

    def test_preexisting_development_data_blocks_host_before_any_installer_call(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / smoke.DEVELOPMENT.data_directory).mkdir()
            with patch.object(smoke.release, "ensure_ci"), \
                    patch.object(smoke, "known_local_app_data", return_value=root), \
                    patch.object(smoke, "registered", return_value={}), \
                    patch.object(smoke, "shell_folder", return_value=root), \
                    patch.object(smoke, "FixtureVault", return_value=Mock(targets=Mock(return_value=set()))), \
                    patch.dict(os.environ, {"LOCALAPPDATA": str(root), "APPDATA": str(root)}), \
                    patch.object(smoke, "install") as install:
                with self.assertRaisesRegex(RuntimeError, "existing installation"):
                    smoke.ensure_clean_host()
                install.assert_not_called()


class DevelopmentUpdaterGateTests(unittest.TestCase):
    def call(self, *, auto=False, accept_action=None):
        build_id = "a" * 40

        def request(path, body=None):
            if path == "api/state":
                return {"buildProfile": "development", "buildId": build_id,
                        "appDisplayName": "BlockHarbor Development",
                        "appDisplayVersion": "2.7.14 · Development " + build_id[:12]}
            if body["action"] == "updateState":
                return {"managedUpdate": {"kind": "development"}, "autoEnabled": auto, "available": False}
            if body["action"] == accept_action:
                return {"ok": True}
            raise smoke.ApiFailure(400)

        return request

    def test_every_mutating_update_route_must_reject_even_when_no_update_is_listed(self):
        smoke.verify_development_state(self.call(), "a" * 40, "2.7.14")
        for action in ("updateInstall", "updateDownload", "updateRollback", "updateAutomatic", "updateChannel"):
            with self.subTest(action=action), self.assertRaisesRegex(AssertionError, "forbidden updater"):
                smoke.verify_development_state(self.call(accept_action=action), "a" * 40, "2.7.14")
        with self.assertRaisesRegex(AssertionError, "stable update"):
            smoke.verify_development_state(self.call(auto=True), "a" * 40, "2.7.14")


if __name__ == "__main__":
    unittest.main()
