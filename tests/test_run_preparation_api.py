"""Development preparation jobs preserve the selected copy and window choice."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import main
import test_run_preparation as fixtures
from launcher import e4steam, game, lifecycle, product, run_candidates, skin_network
from launcher import run_preparation


BUILD_ID = "1234567890abcdef1234567890abcdef12345678"


class SnapshotPreparationApiTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(product, "DEVELOPMENT_FRIENDS_ENABLED", True))
        self.enterContext(patch.object(product, "_identity", product.make_identity("development", BUILD_ID)))
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.root), "XDG_DATA_HOME": str(self.root)}))
        self.enterContext(patch.object(run_preparation, "_windows_x64", return_value=True))
        if sys.platform != "win32":
            self.enterContext(patch.object(run_preparation, "_replace_stamp_with_backup", side_effect=fixtures.replace_with_backup_fixture))
        for target in ("socket.create_connection", "socket.getaddrinfo", "socket.socket.connect", "socket.socket.connect_ex"):
            self.enterContext(patch(target, side_effect=AssertionError("No external network in preparation API fixtures")))
        self.app = main.App(self.root / "development")
        self.addCleanup(self.app.close, timeout=3)
        self.fixture = fixtures.CopyFixture(self.app.store)
        self.installer = fixtures.FixtureInstaller(self, self.fixture).activate()
        for target, name in ((game, "launch"), (game, "launch_local"),
                             (skin_network, "prepare_player"), (e4steam, "ensure_if_supported"),
                             (subprocess, "Popen"), (self.app.coordinator, "claim"), (self.app.coordinator, "run_slot"),
                             (self.app.experience, "prepare_game_wardrobe"), (self.app.window, "game_started")):
            self.enterContext(patch.object(target, name, side_effect=AssertionError("Preparation must not claim or start a game")))

    def start(self, **params):
        return self.app.action("prepareRunSnapshotCopy", {
            "profileId": self.fixture.pid, "snapshotId": self.fixture.snapshot.snapshot_id, **params,
        })

    def wait_job(self, response, app=None):
        app = app or self.app
        self.assertIn("job", response)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            result = app.job_snapshot()
            if result["id"] == response["job"] and not result["busy"]:
                return result
            time.sleep(.01)
        self.fail("Preparation job did not finish")

    def test_prepare_api_without_account_uses_exact_recipe_and_returns_no_launch_or_new_profile(self):
        self.app.account = None
        self.app.store.set("mode", "direct")
        profiles, active = self.app.store.all(), self.app.store.get("active")
        result = self.wait_job(self.start())
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["kind"], "run-snapshot-prepare")
        self.assertEqual(result["profileId"], self.fixture.pid)
        self.assertEqual(result["preparedProfile"], self.fixture.pid)
        self.assertEqual(result["sourceSnapshotId"], self.fixture.snapshot.snapshot_id)
        self.assertEqual(result["installedId"], fixtures.RUNTIME["installedId"])
        self.assertNotIn("createdProfile", result)
        self.assertFalse(result["cancellable"])
        self.assertEqual(self.app.store.all(), profiles)
        self.assertEqual(self.app.store.get("active"), active)
        self.assertEqual(self.app.coordinator.active_runs(), [])
        self.assertEqual(self.app.launch_runs, {})
        self.assertEqual(game._record(self.fixture.folder)["id"], fixtures.RUNTIME["installedId"])
        self.fixture.assert_private(self)

    def test_state_and_job_poll_expose_metadata_for_the_active_copy_without_content_inspection(self):
        self.app.store.set("active", self.fixture.pid)
        with patch.object(run_candidates, "_inspect", side_effect=AssertionError("Polling must not hash selected files")), \
                patch.object(game, "install", side_effect=AssertionError("Polling must not install")):
            full = self.app.state()["runSnapshotPreparation"]
            poll = self.app.ui_job_snapshot(include_activity=False)["runSnapshotPreparation"]
        self.assertEqual(full, poll)
        self.assertEqual(full["format"], "BlockHarborSnapshotPreparation/1")
        self.assertEqual(full["item"]["profileId"], self.fixture.pid)
        self.assertEqual(full["item"]["snapshotId"], self.fixture.snapshot.snapshot_id)
        self.assertTrue(full["item"]["canPrepare"])
        self.assertEqual(self.installer.calls, [])

    def test_prepare_and_cancel_actions_require_exact_ids_and_no_client_paths(self):
        good = {"profileId": self.fixture.pid, "snapshotId": self.fixture.snapshot.snapshot_id}
        for params in (None, [], {}, {"profileId": self.fixture.pid}, {**good, "profileId": True},
                       {**good, "profileId": "../outside"}, {**good, "snapshotId": "z" * 64},
                       {**good, "folder": str(self.fixture.folder)}, {**good, "name": "forged"},
                       {**good, "requiredLoaderVersion": "21.1.999"}, {**good, "runId": "a" * 32}):
            with self.subTest(params=params), self.assertRaises(ValueError):
                self.app.action("prepareRunSnapshotCopy", params)
        for params in (None, [], {}, {"job": True}, {"job": "../outside"}, {"job": "a" * 10, "profileId": self.fixture.pid}):
            with self.subTest(cancel=params), self.assertRaises(ValueError):
                self.app.action("cancelRunSnapshotPreparation", params)
        for params in ({**good, "profileId": "f" * 32}, {**good, "snapshotId": "f" * 64}):
            result = self.wait_job(self.app.action("prepareRunSnapshotCopy", params))
            self.assertFalse(result["ok"], result)
        self.assertEqual(self.installer.calls, [])
        self.fixture.assert_unprepared(self)

    def test_queued_profile_becoming_busy_requires_idle_again_before_preparation(self):
        blocked = []
        original_running = self.app.profile_running

        def running(pid):
            return pid in blocked or original_running(pid)

        with patch.object(self.app, "profile_running", side_effect=running):
            with self.app.coordinator.operation():
                response = self.start()
                blocked.append(self.fixture.pid)
            result = self.wait_job(response)
        self.assertFalse(result["ok"], result)
        self.assertEqual(self.installer.calls, [])
        self.fixture.assert_unprepared(self)

    def test_profile_deleted_after_queue_is_not_restored_or_prepared(self):
        with self.app.coordinator.operation():
            response = self.start()
            self.app.store.move_profile(self.fixture.pid)
        result = self.wait_job(response)
        self.assertFalse(result["ok"], result)
        self.assertEqual(self.installer.calls, [])
        self.assertFalse(self.fixture.folder.exists())
        deleted = self.app.store.deleted_instances / self.fixture.pid
        self.assertEqual((deleted / game.STAMP).read_bytes(), self.fixture.minimal_stamp)
        self.assertEqual((deleted / "mods/selected.jar").read_bytes(), fixtures.MOD)
        self.assertEqual(self.app.store.get("active"), self.fixture.original)

    def test_profile_directory_moved_after_queue_is_not_recreated(self):
        destination = self.root / "Manually moved copy"
        with self.app.coordinator.operation():
            response = self.start()
            self.fixture.folder.rename(destination)
        result = self.wait_job(response)
        self.assertFalse(result["ok"], result)
        self.assertEqual(self.installer.calls, [])
        self.assertFalse(self.fixture.folder.exists())
        self.assertEqual((destination / game.STAMP).read_bytes(), self.fixture.minimal_stamp)
        self.assertEqual((destination / "mods/selected.jar").read_bytes(), fixtures.MOD)
        self.assertEqual(self.app.store.all(), self.fixture.profiles)

    def test_cancel_while_waiting_for_shared_operation_never_starts_install(self):
        with self.app.coordinator.operation():
            response = self.start()
            pending = self.app.job_snapshot()
            self.assertEqual(pending["kind"], "run-snapshot-prepare")
            self.assertTrue(pending["cancellable"])
            cancelled = self.app.action("cancelRunSnapshotPreparation", {"job": response["job"]})
            self.assertTrue(cancelled["cancelRequested"])
            result = self.wait_job(response)
        self.assertTrue(result["cancelled"], result)
        self.assertFalse(self.app.scope.event.is_set())
        self.assertEqual(self.installer.calls, [])
        self.fixture.assert_unprepared(self)
        self.assertTrue(self.wait_job(self.start())["ok"])

    def test_cancel_processor_preserves_profile_and_verified_cache_then_repeat_succeeds(self):
        started = threading.Event()

        def processor():
            started.set()
            lifecycle.wait(20)
            self.fail("Processor did not observe cancellation")

        self.installer.on_processor = processor
        response = self.start()
        self.assertTrue(started.wait(3))
        result = self.app.action("cancelRunSnapshotPreparation", {"job": response["job"]})
        self.assertTrue(result["cancelRequested"])
        finished = self.wait_job(response)
        self.assertTrue(finished["cancelled"], finished)
        self.fixture.assert_unprepared(self)
        self.assertEqual((self.installer.cache / "libraries" / self.installer.library_path).read_bytes(), self.installer.library)
        self.installer.on_processor = lambda: None
        self.assertTrue(self.wait_job(self.start())["ok"])
        self.assertEqual(self.installer.downloads.count(self.installer.library_url), 1)
        self.assertFalse(self.app.scope.event.is_set())

    def test_stale_or_other_kind_cancel_never_signals_current_job_scope(self):
        previous_job, previous_scope = self.app.job, self.app.catalog_scope
        scope = lifecycle.CancellationScope()
        try:
            for kind, requested in (("run-snapshot-copy", "a" * 10), ("run-snapshot-prepare", "b" * 10)):
                self.app.job = {"id": "a" * 10, "kind": kind, "busy": True}
                self.app.catalog_scope = scope
                with self.subTest(kind=kind, requested=requested), self.assertRaises(ValueError):
                    self.app.action("cancelRunSnapshotPreparation", {"job": requested})
                self.assertFalse(scope.event.is_set())
                self.assertNotIn("cancelRequested", self.app.job)
        finally:
            self.app.job, self.app.catalog_scope = previous_job, previous_scope

    def test_completion_keeps_profile_selected_while_another_copy_was_preparing(self):
        started, proceed = threading.Event(), threading.Event()

        def processor():
            started.set()
            self.assertTrue(proceed.wait(3), "Fixture never released processor")

        self.installer.on_processor = processor
        self.app.store.set("active", self.fixture.pid)
        other = self.app.store.create("Другой выбранный профиль", "1.21.1", "vanilla")
        self.app.store.set("active", self.fixture.pid)
        response = self.start()
        try:
            self.assertTrue(started.wait(3))
            self.app.store.set("active", other)
        finally:
            proceed.set()
        result = self.wait_job(response)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["preparedProfile"], self.fixture.pid)
        self.assertEqual(self.app.store.get("active"), other)
        self.assertEqual(self.app.state()["active"], other)
        self.assertNotIn("createdProfile", result)
        self.assertEqual(len(self.app.store.all()), 3)

    def test_prism_is_disabled_and_existing_care_recovery_error_is_preserved(self):
        self.app.store.set("mode", "prism")
        result = self.wait_job(self.start())
        self.assertFalse(result["ok"], result)
        self.app.store.set("mode", "local")
        self.app.care.recovery_errors[self.fixture.pid] = "Owned restore fixture needs attention"
        # Keep the synthetic unresolved Care failure across coordinator startup
        # recovery, just as a persisted conflicting restore would remain.
        with patch.object(self.app.care, "recover_pending"):
            result = self.wait_job(self.start())
        self.assertFalse(result["ok"], result)
        self.assertIn("Owned restore fixture needs attention", result["message"])
        self.assertEqual(self.installer.calls, [])
        self.fixture.assert_unprepared(self)

    def test_stable_has_no_preparation_service_state_or_actions(self):
        with patch.object(product, "_identity", product.make_identity("stable")):
            stable = main.App(self.root / "stable")
            try:
                self.assertIsNone(stable.snapshot_preparation)
                self.assertNotIn("runSnapshotPreparation", stable.state())
                self.assertNotIn("runSnapshotPreparation", stable.ui_job_snapshot(include_activity=False))
                for action, params in (("prepareRunSnapshotCopy", {"profileId": self.fixture.pid, "snapshotId": self.fixture.snapshot.snapshot_id}),
                                       ("cancelRunSnapshotPreparation", {"job": "a" * 10})):
                    with self.subTest(action=action), self.assertRaises(ValueError):
                        stable.action(action, params)
            finally:
                stable.close(timeout=3)


if __name__ == "__main__":
    unittest.main()
