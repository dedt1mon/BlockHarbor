"""The destructive hosted-runner gate must refuse unowned or mislabeled inputs."""

import hashlib
import io
import json
import os
from collections import UserDict
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import warnings
from zipfile import ZipFile

from launcher import product
from tools import smoke_windows_development as smoke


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
                    with patch.object(smoke, "read_payload", return_value=SimpleNamespace(start=0, size=path.stat().st_size)):
                        if accepted:
                            smoke.verify_development_payload(path, expected)
                        else:
                            with self.assertRaises(ValueError):
                                smoke.verify_development_payload(path, expected)


class OwnedFixtureTests(unittest.TestCase):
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
