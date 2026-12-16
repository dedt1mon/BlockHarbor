"""Durable guest intent is accepted once and survives the window's search/job."""

import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import main
import test_run_candidate_recheck as candidates_fixture
import test_run_preparation as preparation_fixture
from launcher import game, product, run_candidates, run_manifest, run_preparation


BUILD_ID = "1234567890abcdef1234567890abcdef12345678"
SOURCE_RUN = "a" * 32


class GuestPreparationApiTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(product, "DEVELOPMENT_FRIENDS_ENABLED", True))
        self.enterContext(patch.object(product, "_identity", product.make_identity("development", BUILD_ID)))
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.root), "XDG_DATA_HOME": str(self.root)}))
        self.enterContext(patch.object(run_preparation, "_windows_x64", return_value=True))
        if sys.platform != "win32":
            self.enterContext(patch.object(run_preparation, "_replace_stamp_with_backup",
                                          side_effect=preparation_fixture.replace_with_backup_fixture))
        for target in ("socket.create_connection", "socket.getaddrinfo", "socket.socket.connect", "socket.socket.connect_ex"):
            self.enterContext(patch(target, side_effect=AssertionError("No live network in guest preparation fixtures")))
        self.apps = []
        self.addCleanup(self.close_apps)
        self.app = self.new_app()
        self.fixture = candidates_fixture.CandidateFixture(self.app.store)
        self.app.store.set_many({"mode": "local", "nickname": "GuestFixture", "memory": "1024"})
        self.source_open = True

        def resolve(run_id, snapshot_id, _runs):
            if not self.source_open or run_id != SOURCE_RUN or snapshot_id != self.fixture.snapshot.snapshot_id:
                raise ValueError("Исходный запуск недоступен.")
            return self.fixture.manifest

        self.resolve = self.enterContext(patch.object(self.app.run_snapshots, "resolve_for_copy", side_effect=resolve))
        self.installer = preparation_fixture.FixtureInstaller(self, self.fixture).activate()
        for name in ("launch", "launch_local"):
            self.enterContext(patch.object(game, name, side_effect=AssertionError("Preparation must not launch Minecraft")))

    def new_app(self):
        app = main.App(self.root / "development")
        self.apps.append(app)
        return app

    def close_apps(self):
        for app in reversed(self.apps):
            app.close(timeout=3)

    def wait_job(self, acknowledgement, app=None):
        app = app or self.app
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            result = app.job_snapshot()
            if result["id"] == acknowledgement["job"] and not result["busy"]:
                return result
            time.sleep(.01)
        self.fail("Guest preparation job did not finish")

    def search(self, *, exact=True):
        (self.fixture.folder / "mods/selected.jar").write_bytes(candidates_fixture.MOD if exact else b"different local bytes")
        result = self.wait_job(self.app.action("findRunSnapshotCandidates", {
            "runId": SOURCE_RUN, "snapshotId": self.fixture.snapshot.snapshot_id,
        }))
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["guestPreparation"]["available"], result)
        return result

    def params(self, search, *, mode="existing", **kwargs):
        return {"searchJob": search["id"], "snapshotId": self.fixture.snapshot.snapshot_id, "mode": mode,
                **({"profileId": self.fixture.pid} if mode == "existing" else {"name": "Гостевая копия", "allowCatalog": False}),
                **kwargs}

    def start(self, search, **kwargs):
        return self.app.action("startRunGuestPreparation", self.params(search, **kwargs))

    def item(self, acknowledgement, app=None):
        rows = (app or self.app).ui_job_snapshot(include_activity=False)["runGuestPreparations"]["items"]
        return next(row for row in rows if row["operationId"] == acknowledgement["operationId"])

    def test_existing_candidate_is_read_only_and_does_not_select_or_install(self):
        search = self.search()
        before, profiles, active = self.fixture.payload_inventory(), self.app.store.all(), self.app.store.get("active")
        acknowledgement = self.start(search)
        result = self.wait_job(acknowledgement)
        self.assertTrue(result["ok"], result)
        self.assertEqual(set(acknowledgement), {"operationId", "job", "replayed"})
        self.assertFalse(acknowledgement["replayed"])
        self.assertEqual(result["kind"], "run-guest-preparation")
        verified = result["guestPreparationResult"]
        self.assertEqual(verified["profileId"], self.fixture.pid)
        self.assertEqual(verified["sourceSnapshotId"], self.fixture.snapshot.snapshot_id)
        self.assertEqual(verified["compositionMatch"], "exact")
        self.assertEqual(verified["scope"], "selected-inputs")
        self.assertEqual(verified["compatibility"], "unconfirmed")
        self.assertFalse(verified["complete"])
        self.assertFalse(verified["shareable"])
        self.assertEqual(self.item(acknowledgement)["stage"], "ready")
        self.assertTrue(self.item(acknowledgement)["canLaunch"])
        self.assertEqual(self.fixture.payload_inventory(), before)
        self.assertEqual(self.app.store.all(), profiles)
        self.assertEqual(self.app.store.get("active"), active)
        self.assertEqual(self.installer.calls, [])
        self.assertEqual(self.app.coordinator.active_runs(), [])

    def test_copy_prepares_exact_recipe_in_one_job_without_selecting(self):
        search = self.search(exact=False)
        count, active = len(self.app.store.all()), self.app.store.get("active")
        acknowledgement = self.start(search, mode="copy")
        result = self.wait_job(acknowledgement)
        self.assertTrue(result["ok"], result)
        verified = result["guestPreparationResult"]
        pid = verified["profileId"]
        self.assertNotIn(pid, {self.fixture.original, self.fixture.pid})
        self.assertEqual(len(self.app.store.all()), count + 1)
        self.assertEqual(self.app.store.get("active"), active)
        self.assertEqual((self.app.store.folder(pid) / "mods/selected.jar").read_bytes(), candidates_fixture.MOD)
        self.assertEqual(game._record(self.app.store.folder(pid))["loader_version"], "21.1.267")
        self.assertEqual(self.item(acknowledgement)["stage"], "ready")
        self.assertTrue(self.installer.calls)
        self.assertEqual(self.app.coordinator.active_runs(), [])
        self.assertEqual((self.fixture.folder / "mods/selected.jar").read_bytes(), b"different local bytes")

    def test_own_completed_search_and_strict_intent_are_required(self):
        search = self.search()
        good = self.params(search)
        invalid = [None, [], {}, {**good, "searchJob": "f" * 10}, {**good, "snapshotId": "f" * 64},
                   {**good, "profileId": self.fixture.original}, {**good, "mode": "repair"},
                   {**good, "profileId": True}, {**good, "manifest": self.fixture.manifest},
                   {**good, "path": str(self.fixture.folder)}, {**good, "allowCatalog": True},
                   self.params(search, mode="copy"), self.params(search, mode="copy", allowCatalog=1),
                   self.params(search, mode="copy", name="bad\nname")]
        before = self.app.guest_preparations.state()
        for params in invalid:
            with self.subTest(params=params), self.assertRaises(ValueError):
                self.app.action("startRunGuestPreparation", params)
        other = self.new_app()
        with self.assertRaises(ValueError):
            other.action("startRunGuestPreparation", good)
        self.assertEqual(self.app.guest_preparations.state(), before)
        self.assertTrue(self.wait_job(self.start(search))["ok"])

    def test_lost_ack_replays_same_operation_and_does_not_start_twice(self):
        search = self.search()
        with self.app.coordinator.operation():
            accepted = self.start(search)
            replay = self.start(search)
            self.assertEqual(replay, {**accepted, "replayed": True})
            with self.assertRaises(ValueError):
                self.start(search, profileId=self.fixture.original)
        self.assertTrue(self.wait_job(accepted)["ok"])
        self.assertEqual(self.start(search), {**accepted, "replayed": True})
        self.assertEqual(len(self.app.guest_preparations.state()["items"]), 1)

    def test_durable_acceptance_survives_scheduler_rejection_and_restart(self):
        search = self.search(exact=False)
        with patch.object(self.app, "_guest_preparation_job", side_effect=ValueError("another operation won")):
            accepted = self.start(search, mode="copy")
            self.assertIsNone(accepted["job"])
            self.assertFalse(accepted["replayed"])
            replay = self.start(search, mode="copy")
            self.assertEqual(replay, {**accepted, "replayed": True})
        self.assertTrue(self.item(accepted)["canResume"])
        self.source_open = False
        self.app.close(timeout=3)
        reopened = self.new_app()
        self.assertTrue(self.item(accepted, reopened)["canResume"])
        result = self.wait_job(reopened.action("resumeRunGuestPreparation", {"operationId": accepted["operationId"]}), reopened)
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.item(accepted, reopened)["stage"], "ready")
        self.assertEqual(len(reopened.store.all()), 3)
        self.assertEqual(reopened.store.get("active"), self.fixture.original)

    def test_polling_is_metadata_only_independent_of_active_and_source(self):
        search = self.search()
        with patch.object(self.app, "_guest_preparation_job", side_effect=ValueError("queue unavailable")):
            accepted = self.start(search)
        self.source_open = False
        self.app.run_candidate_search = None
        self.app.store.set("active", self.fixture.original)
        with patch.object(run_candidates, "_inspect", side_effect=AssertionError("Poll must not inspect inputs")), \
                patch.object(run_manifest, "capture", side_effect=AssertionError("Poll must not capture inputs")), \
                patch.object(game, "install", side_effect=AssertionError("Poll must not install")):
            full = self.app.state()["runGuestPreparations"]
            poll = self.app.ui_job_snapshot(include_activity=False)["runGuestPreparations"]
        self.assertEqual(full, poll)
        self.assertEqual(full["items"][0]["operationId"], accepted["operationId"])
        self.assertEqual(self.app.state()["runSnapshots"]["guestPreparation"], "durable-local-v1")

    def test_thread_creation_failure_keeps_durable_intent_and_releases_busy_state(self):
        search = self.search()
        with patch.object(main.threading.Thread, "start", side_effect=RuntimeError("controlled thread limit")):
            accepted = self.start(search)
        self.assertIsNone(accepted["job"])
        self.assertFalse(self.app.job_snapshot()["busy"])
        self.assertIsNone(self.app.catalog_scope)
        self.assertTrue(self.item(accepted)["canResume"])
        result = self.wait_job(self.app.action("resumeRunGuestPreparation", {"operationId": accepted["operationId"]}))
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(self.app.guest_preparations.state()["items"]), 1)

    def test_cancel_before_worker_starts_is_durable_and_never_installs(self):
        search = self.search(exact=False)
        with self.app.coordinator.operation():
            accepted = self.start(search, mode="copy")
            cancelled = self.app.action("cancelRunGuestPreparation", {"operationId": accepted["operationId"]})
            self.assertTrue(cancelled["cancelRequested"])
        result = self.wait_job(accepted)
        self.assertFalse(result["ok"], result)
        self.assertEqual(self.installer.calls, [])
        self.assertEqual(len(self.app.store.all()), 2)
        with self.assertRaises(ValueError):
            self.app.action("resumeRunGuestPreparation", {"operationId": accepted["operationId"]})
        final = self.app.action("cancelRunGuestPreparation", {"operationId": accepted["operationId"]})
        if final.get("job"):
            self.assertTrue(self.wait_job(final)["ok"])
        self.assertEqual(self.item(accepted)["stage"], "cancelled")

    def test_ready_is_not_overwritten_by_late_cancel(self):
        accepted = self.start(self.search())
        self.assertTrue(self.wait_job(accepted)["ok"])
        cancelled = self.app.action("cancelRunGuestPreparation", {"operationId": accepted["operationId"]})
        self.assertFalse(cancelled["cancelRequested"])
        self.assertEqual(self.item(accepted)["stage"], "ready")

    def test_preparation_and_legacy_copy_cannot_claim_the_same_search(self):
        search = self.search(exact=False)
        with patch.object(self.app, "_guest_preparation_job", side_effect=ValueError("queue unavailable")):
            self.start(search, mode="copy")
        with self.assertRaises(ValueError):
            self.app.action("createRunSnapshotSearchCopy", {"searchJob": search["id"],
                "snapshotId": self.fixture.snapshot.snapshot_id, "name": "Second copy"})
        search = self.search(exact=False)
        legacy = self.app.action("createRunSnapshotSearchCopy", {"searchJob": search["id"],
            "snapshotId": self.fixture.snapshot.snapshot_id, "name": "Legacy copy"})
        self.assertTrue(self.wait_job(legacy)["ok"])
        with self.assertRaises(ValueError):
            self.start(search, mode="copy")

    def test_profile_changes_after_acceptance_do_not_gain_installer_authority(self):
        search = self.search()
        before = self.fixture.payload_inventory()
        with self.app.coordinator.operation():
            accepted = self.start(search)
            (self.fixture.folder / "mods/selected.jar").write_bytes(b"user changed their candidate")
        result = self.wait_job(accepted)
        self.assertFalse(result["ok"], result)
        self.assertNotIn("guestPreparationResult", result)
        self.assertEqual(self.installer.calls, [])
        self.assertEqual(self.app.store.get("active"), self.fixture.original)
        self.assertEqual(game._record(self.fixture.folder)["id"], candidates_fixture.RUNTIME["installedId"])
        self.assertEqual(set(self.fixture.payload_inventory()), set(before))

    def test_full_file_idle_guard_runs_after_copy_publication_and_before_installer(self):
        search = self.search(exact=False)
        checked = []

        def deny_locked_files(profile_id):
            self.assertEqual(self.app.store.profile(profile_id)["id"], profile_id)
            checked.append(profile_id)
            raise ValueError("Controlled foreign file owner blocks preparation")

        with patch.object(self.app, "require_profile_idle", side_effect=deny_locked_files):
            accepted = self.start(search, mode="copy")
            result = self.wait_job(accepted)
        self.assertFalse(result["ok"], result)
        self.assertEqual(len(checked), 1)
        self.assertEqual(len(self.app.store.all()), 3)
        self.assertEqual(self.installer.calls, [])
        self.assertTrue(self.item(accepted)["canResume"])
        resumed = self.app.action("resumeRunGuestPreparation", {"operationId": accepted["operationId"]})
        result = self.wait_job(resumed)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["guestPreparationResult"]["profileId"], checked[0])
        self.assertEqual(len(self.app.store.all()), 3)

    def test_resume_cancel_and_guarded_play_reject_forged_ids_and_extra_fields(self):
        for action in ("resumeRunGuestPreparation", "cancelRunGuestPreparation"):
            for params in (None, {}, {"operationId": True}, {"operationId": "../escape"},
                           {"operationId": "f" * 32, "allowCatalog": True}, {"operationId": "f" * 32}):
                with self.subTest(action=action, params=params), self.assertRaises(ValueError):
                    self.app.action(action, params)
        for identifier in (None, True, "../escape", "f" * 32):
            with self.subTest(guestPreparationId=identifier), self.assertRaises(ValueError):
                self.app.action("play", {"id": self.fixture.pid, "allowWithoutSteam": True,
                                         "guestPreparationId": identifier})

    def test_completed_copy_is_owned_by_the_unified_workflow(self):
        accepted = self.start(self.search(exact=False), mode="copy")
        result = self.wait_job(accepted)
        self.assertTrue(result["ok"], result)
        pid = result["guestPreparationResult"]["profileId"]
        self.app.store.set("active", pid)
        self.assertIsNone(self.app.state()["runSnapshotPreparation"]["item"])
        for action, params in (("prepareRunSnapshotCopy", {"profileId": pid, "snapshotId": self.fixture.snapshot.snapshot_id}),
                               ("resumeRunSnapshotCopy", {"copyId": pid}), ("discardRunSnapshotCopy", {"copyId": pid})):
            with self.subTest(action=action), self.assertRaises(ValueError):
                self.app.action(action, params)

    def test_unsupported_runtime_is_reported_before_durable_acceptance(self):
        with patch.object(run_preparation, "_windows_x64", return_value=False):
            result = self.wait_job(self.app.action("findRunSnapshotCandidates", {
                "runId": SOURCE_RUN, "snapshotId": self.fixture.snapshot.snapshot_id,
            }))
            self.assertTrue(result["ok"], result)
            self.assertFalse(result["guestPreparation"]["available"])
            with self.assertRaises(ValueError):
                self.start(result)
        self.assertEqual(self.app.guest_preparations.state()["items"], [])
