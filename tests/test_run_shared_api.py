"""The real App grants common-file selection only to a bound Development profile."""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import main
from launcher import game, lifecycle, product, run_manifest, run_shared_inputs as shared
from test_run_shared_inputs import SharedFixture


BUILD_ID = "1234567890abcdef1234567890abcdef12345678"


class SharedInputApiTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(product, "DEVELOPMENT_FRIENDS_ENABLED", True))
        self.enterContext(patch.object(product, "_identity", product.make_identity("development", BUILD_ID)))
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.root), "XDG_DATA_HOME": str(self.root)}))
        for target in ("socket.create_connection", "socket.getaddrinfo", "socket.socket.connect", "socket.socket.connect_ex"):
            self.enterContext(patch(target, side_effect=AssertionError("Common-file API must not connect")))
        self.app = main.App(self.root / "development")
        self.addCleanup(self.app.close, timeout=3)
        self.fixture = SharedFixture(self, root=self.app.store.root)
        self.profile, self.folder = self.fixture.profile, self.fixture.folder
        self.fixture.write("config/example.toml", b"balance = 17\n")
        self.fixture.write("scripts/start.zs", b"print('selected');\n")
        for name in ("install", "launch", "launch_local"):
            self.enterContext(patch.object(game, name, side_effect=AssertionError("Selection cannot install or launch")))

    def describe(self, **changes):
        return self.app.action("getRunSharedInputs", {"profileId": self.profile, **changes})

    def save(self, value, paths, **changes):
        return self.app.action("saveRunSharedInputs", {"profileId": self.profile,
            "revision": value["revision"], "paths": paths, **changes})

    def test_capability_is_metadata_only_and_stable_has_no_api_authority(self):
        with patch.object(shared, "describe", side_effect=AssertionError("Startup state cannot enumerate common files")):
            state = self.app.state()
            self.app.ui_job_snapshot(include_activity=False)
        self.assertEqual(state["runSnapshots"]["sharedInputs"], "explicit-shared-inputs-v1")
        self.assertEqual(state["runSnapshots"]["sharedDatapacks"], "explicit-global-datapack-zips-v1")
        with patch.object(product, "_identity", product.make_identity("stable")):
            stable = main.App(self.root / "stable")
        self.addCleanup(stable.close, timeout=3)
        for action, params in (("getRunSharedInputs", {"profileId": self.profile}),
            ("saveRunSharedInputs", {"profileId": self.profile, "revision": "0" * 64, "paths": []})):
            with self.subTest(action=action), self.assertRaises(ValueError): stable.action(action, params)
        self.assertNotIn("runSnapshots", stable.state())

    def test_get_and_save_preserve_active_source_and_nonselected_private_files(self):
        other = self.app.store.create("Текущая сборка", "1.21.1", "neoforge")
        private = self.fixture.write("config/accounts.json", b"PRIVATE_ACCOUNT")
        before = self.app.job_snapshot()
        value = self.describe()
        result = self.save(value, ["scripts/start.zs", "config/example.toml"])
        self.assertEqual(result["selected"], ["config/example.toml", "scripts/start.zs"])
        self.assertEqual(result, self.describe())
        self.assertEqual(self.app.store.get("active"), other)
        self.assertEqual(self.app.job_snapshot(), before)
        self.assertEqual(private.read_bytes(), b"PRIVATE_ACCOUNT")
        self.assertEqual((self.folder / "config/example.toml").read_bytes(), b"balance = 17\n")
        self.assertEqual(self.app.coordinator.active_runs(), [])
        self.assertFalse((self.app.store.root / "run-snapshots").exists())
        self.assertNotIn(str(self.app.store.root), json.dumps(result))
        self.assertNotIn("PRIVATE_ACCOUNT", json.dumps(result))

    def test_v2_api_saves_whole_global_zip_choices_without_reading_or_installing_them(self):
        for relative in ("datapacks/root.zip", "config/paxi/datapacks/paxi.zip"):
            file = self.fixture.write(relative, b"")
            with file.open("r+b") as stream:
                stream.truncate(shared.MAX_FILE_BYTES + 1)
        active = self.app.store.get("active")
        with patch.object(run_manifest, "_read_file", side_effect=AssertionError("Selection is metadata-only")):
            value = self.describe()
            result = self.save(value, ["datapacks/root.zip", "config/paxi/datapacks/paxi.zip", "config/example.toml"])
        self.assertEqual(value["format"], "BlockHarborSharedInputs/2")
        kinds = {row["path"]: row["kind"] for row in result["files"]}
        self.assertEqual(kinds["datapacks/root.zip"], "datapack")
        self.assertEqual(kinds["config/paxi/datapacks/paxi.zip"], "datapack")
        self.assertEqual(shared.capture_options(self.app.store, self.profile), {
            "shared_paths": ("config/example.toml",),
            "datapack_paths": ("config/paxi/datapacks/paxi.zip", "datapacks/root.zip")})
        self.assertEqual(self.app.store.get("active"), active)
        self.assertEqual(self.app.coordinator.active_runs(), [])
        self.assertFalse((self.app.store.root / "run-snapshots").exists())

    def test_api_rejects_extra_fields_invalid_types_and_client_paths_before_service(self):
        value = self.describe()
        get = {"profileId": self.profile}
        save = {**get, "revision": value["revision"], "paths": []}
        invalid_get = (None, [], {}, {**get, "profileId": True}, {**get, "profileId": "../outside"},
                       {**get, "path": str(self.folder)}, {**get, "paths": []})
        invalid_save = (None, [], {}, {**save, "revision": True}, {**save, "revision": "F" * 64},
                        {**save, "paths": "config/example.toml"}, {**save, "paths": None},
                        {**save, "profileId": "x" * 32}, {**save, "allowCatalog": True},
                        {**save, "manifest": {}}, {**save, "snapshotId": "0" * 64})
        with patch.object(shared, "describe", side_effect=AssertionError("Malformed inventory request reached service")), \
                patch.object(shared, "save", side_effect=AssertionError("Malformed save reached service")):
            for action, cases in (("getRunSharedInputs", invalid_get), ("saveRunSharedInputs", invalid_save)):
                for params in cases:
                    with self.subTest(action=action, params=params), self.assertRaises(ValueError):
                        self.app.action(action, params)
        self.assertEqual(shared.selected(self.app.store, self.profile), ())

    def test_two_windows_cannot_silently_overwrite_a_newer_selection(self):
        stale = self.describe()
        peer = main.App(self.app.store.root)
        self.addCleanup(peer.close, timeout=3)
        peer.action("saveRunSharedInputs", {"profileId": self.profile, "revision": stale["revision"],
                                            "paths": ["scripts/start.zs"]})
        with self.assertRaises(ValueError): self.save(stale, ["config/example.toml"])
        self.assertEqual(self.describe()["selected"], ["scripts/start.zs"])
        current = self.describe()
        self.assertEqual(self.save(current, ["config/example.toml"])["selected"], ["config/example.toml"])

    def test_running_profile_care_error_and_active_job_each_block_saving(self):
        value = self.describe()
        with patch.object(self.app, "profile_running", return_value=True), self.assertRaises(ValueError):
            self.save(value, ["scripts/start.zs"])
        self.app.care.recovery_errors[self.profile] = "Конкретная ошибка восстановления сборки"
        # Persisted conflicting Care recovery survives this coordinator hook;
        # the synthetic fixture error must not be cleared by its normal scan.
        with patch.object(self.app.care, "recover_pending"), \
                self.assertRaisesRegex(ValueError, "Конкретная ошибка восстановления сборки"):
            self.save(value, ["scripts/start.zs"])
        self.app.care.recovery_errors.clear()
        with patch.object(self.app, "job_snapshot", return_value={"busy": True}), self.assertRaises(ValueError):
            self.save(value, ["scripts/start.zs"])
        self.assertEqual(shared.selected(self.app.store, self.profile), ())

    def test_revision_from_another_profile_does_not_authorize_target_selection(self):
        other = self.app.store.create("Другие настройки", "1.21.1", "neoforge")
        self.fixture.put(self.app.store.folder(other), "config/example.toml", b"balance = 17\n")
        foreign = self.app.action("getRunSharedInputs", {"profileId": other})
        with self.assertRaises(ValueError): self.save(foreign, ["config/example.toml"])
        self.assertEqual(shared.selected(self.app.store, self.profile), ())
        self.assertEqual(shared.selected(self.app.store, other), ())

    def test_deleted_profile_is_not_recreated_by_a_previously_open_editor(self):
        value = self.describe()
        self.app.store.move_profile(self.profile)
        with self.assertRaises(ValueError): self.save(value, ["scripts/start.zs"])
        self.assertFalse(self.folder.exists())
        self.assertEqual(self.app.store.get("runSharedInputs:" + self.profile, "ABSENT"), "ABSENT")
        self.assertEqual((self.app.store.deleted_instances / self.profile / "scripts/start.zs").read_bytes(), b"print('selected');\n")

    def test_saved_but_now_missing_path_remains_visible_until_explicit_removal(self):
        saved = self.save(self.describe(), ["scripts/start.zs"])
        (self.folder / "scripts/start.zs").unlink()
        current = self.describe()
        self.assertEqual(current["selected"], ["scripts/start.zs"])
        self.assertNotIn("scripts/start.zs", {row["path"] for row in current["files"]})
        with self.assertRaises(ValueError): self.save(saved, ["scripts/start.zs"])
        self.assertEqual(self.save(current, [])["selected"], [])
        self.assertEqual(shared.selected(self.app.store, self.profile), ())

    def test_inventory_io_failures_hide_absolute_paths_and_preserve_selection(self):
        value = self.describe()
        original = run_manifest._ordinary
        def unreadable(path, **kwargs):
            if Path(path) == self.folder: raise OSError("SECRET_ABSOLUTE_PATH /private/account/data")
            return original(path, **kwargs)
        with patch.object(run_manifest, "_ordinary", side_effect=unreadable):
            for action, params in (("getRunSharedInputs", {"profileId": self.profile}),
                ("saveRunSharedInputs", {"profileId": self.profile, "revision": value["revision"], "paths": ["scripts/start.zs"]})):
                with self.subTest(action=action), self.assertRaises(ValueError) as error:
                    self.app.action(action, params)
                self.assertNotIn("SECRET_ABSOLUTE_PATH", str(error.exception))
                self.assertNotIn("/private/account/data", str(error.exception))
        self.assertEqual(shared.selected(self.app.store, self.profile), ())

    def test_cancellation_is_not_disguised_as_an_inventory_error(self):
        with patch.object(shared, "_inventory", side_effect=lifecycle.OperationCancelled("fixture cancelled")):
            with self.assertRaises(lifecycle.OperationCancelled): self.describe()
        self.assertEqual(shared.selected(self.app.store, self.profile), ())


if __name__ == "__main__":
    unittest.main()
