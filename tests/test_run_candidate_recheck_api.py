"""Search-bound rechecks stay read-only until the UI makes an ordinary choice."""

from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import main
import test_run_candidate_recheck as fixtures
from launcher import e4steam, game, lifecycle, product, run_candidates, run_manifest, skin_network


BUILD_ID = "1234567890abcdef1234567890abcdef12345678"
SOURCE_RUN = "a" * 32


class CandidateRecheckApiTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(product, "DEVELOPMENT_FRIENDS_ENABLED", True))
        self.enterContext(patch.object(product, "_identity", product.make_identity("development", BUILD_ID)))
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.root), "XDG_DATA_HOME": str(self.root)}))
        for target in ("socket.create_connection", "socket.getaddrinfo", "socket.socket.connect", "socket.socket.connect_ex"):
            self.enterContext(patch(target, side_effect=AssertionError("No network in local candidate selection")))
        self.app = main.App(self.root / "development")
        self.addCleanup(self.app.close, timeout=3)
        self.fixture = fixtures.CandidateFixture(self.app.store)
        self.source_open = True

        def resolve(run_id, snapshot_id, _runs):
            if not self.source_open or run_id != SOURCE_RUN or snapshot_id != self.fixture.snapshot.snapshot_id:
                raise ValueError("Сохранённый исходный запуск больше недоступен.")
            return self.fixture.manifest

        # Source liveness/identity has its real-process coverage in the capture
        # suite. Here only that boundary is controlled; search and recheck read
        # real current profile files through the production worker/coordinator.
        self.resolve = self.enterContext(patch.object(self.app.run_snapshots, "resolve_for_copy", side_effect=resolve))
        for target, name in ((game, "install"), (game, "launch"), (game, "launch_local"),
                             (skin_network, "prepare_player"), (e4steam, "ensure_if_supported"),
                             (subprocess, "Popen"), (self.app.coordinator, "claim"), (self.app.coordinator, "run_slot"),
                             (self.app.experience, "prepare_game_wardrobe"), (self.app.window, "game_started")):
            self.enterContext(patch.object(target, name, side_effect=AssertionError("Recheck must not prepare or launch")))

    def wait_job(self, response, app=None):
        app = app or self.app
        self.assertIn("job", response)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            result = app.job_snapshot()
            if result["id"] == response["job"] and not result["busy"]:
                return result
            time.sleep(.01)
        self.fail("Candidate operation did not finish")

    def search(self):
        result = self.wait_job(self.app.action("findRunSnapshotCandidates", {
            "runId": SOURCE_RUN, "snapshotId": self.fixture.snapshot.snapshot_id,
        }))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["kind"], "run-snapshot-candidates")
        return result

    def params(self, search, **overrides):
        return {"searchJob": search["id"], "snapshotId": self.fixture.snapshot.snapshot_id,
                "profileId": self.fixture.pid, **overrides}

    def start(self, search, **overrides):
        return self.app.action("recheckRunSnapshotCandidate", self.params(search, **overrides))

    def test_successful_search_rechecks_requested_exact_profile_without_selecting_or_copying(self):
        other, _ = self.fixture.profile("Второе совпадение")
        self.app.store.set("active", self.fixture.original)
        search = self.search()
        before, profiles = self.fixture.payload_inventory(), self.app.store.all()
        self.assertEqual(self.app.state()["runSnapshots"]["candidateSelection"], "rechecked-local-v1")
        with patch.object(run_candidates, "find", side_effect=AssertionError("Do not repeat all-profile search")), \
                patch.object(run_manifest, "capture", side_effect=AssertionError("No new retained snapshot")):
            result = self.wait_job(self.start(search, profileId=other))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["kind"], "run-snapshot-candidate-recheck")
        self.assertEqual(result["searchJob"], search["id"])
        self.assertEqual(result["sourceSnapshotId"], self.fixture.snapshot.snapshot_id)
        self.assertEqual(result["profileId"], other)
        self.assertEqual(result["candidateRecheck"]["profileId"], other)
        self.assertEqual(result["candidateRecheck"]["compositionMatch"], "exact")
        self.assertFalse(result["cancellable"])
        self.assertNotIn("createdProfile", result)
        self.assertNotIn("preparedProfile", result)
        self.assertEqual(self.fixture.payload_inventory(), before)
        self.assertEqual(self.app.store.all(), profiles)
        self.assertEqual(self.app.store.get("active"), self.fixture.original)
        self.assertEqual(self.app.coordinator.active_runs(), [])
        self.assertEqual(self.app.launch_runs, {})

    def test_successful_search_survives_source_exit_and_detaches_manifest_from_source_result(self):
        search = self.search()
        calls = self.resolve.call_count
        self.source_open = False
        self.fixture.manifest["runtime"]["loaderVersion"] = "21.1.999"
        self.fixture.manifest["files"].clear()
        result = self.wait_job(self.start(search))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["candidateRecheck"]["runtime"], fixtures.RUNTIME)
        self.assertEqual(self.resolve.call_count, calls)
        self.assertEqual(self.app.store.get("active"), self.fixture.original)

    def test_exact_request_schema_rejects_client_paths_and_forged_bindings_before_inspection(self):
        different, _ = self.fixture.profile("Не совпадает", data=b"other bytes")
        self.app.store.set("active", self.fixture.original)
        search = self.search()
        good = self.params(search)
        bad = (None, [], {}, {"profileId": self.fixture.pid},
               {**good, "searchJob": True}, {**good, "searchJob": "f" * 10},
               {**good, "snapshotId": "f" * 64}, {**good, "profileId": "f" * 32},
               {**good, "profileId": different}, {**good, "profileId": "../outside"},
               {**good, "path": str(self.fixture.folder)}, {**good, "manifest": self.fixture.manifest},
               {**good, "exact": True}, {**good, "runId": SOURCE_RUN})
        with patch.object(run_candidates, "recheck", side_effect=AssertionError("Invalid binding must not inspect")):
            for params in bad:
                with self.subTest(params=params), self.assertRaises(ValueError):
                    self.app.action("recheckRunSnapshotCandidate", params)
        self.assertEqual(self.app.store.get("active"), self.fixture.original)

    def test_new_successful_search_replaces_old_authority_but_its_own_choice_works(self):
        first, latest = self.search(), self.search()
        self.assertNotEqual(first["id"], latest["id"])
        with patch.object(run_candidates, "recheck", side_effect=AssertionError("Stale search must not inspect")), \
                self.assertRaises(ValueError):
            self.start(first)
        self.assertTrue(self.wait_job(self.start(latest))["ok"])

    def test_replacement_search_failure_or_cancellation_invalidates_previous_choice(self):
        for outcome in ("failed", "cancelled"):
            with self.subTest(outcome=outcome):
                self.source_open = True
                previous = self.search()
                with self.app.coordinator.operation():
                    response = self.app.action("findRunSnapshotCandidates", {
                        "runId": SOURCE_RUN, "snapshotId": self.fixture.snapshot.snapshot_id,
                    })
                    if outcome == "cancelled":
                        self.app.action("cancelRunSnapshotCandidates", {"job": response["job"]})
                    else:
                        self.source_open = False
                result = self.wait_job(response)
                self.assertFalse(result["ok"], result)
                self.assertNotIn("candidateSearch", result)
                with patch.object(run_candidates, "recheck", side_effect=AssertionError("Invalidated search must not inspect")), \
                        self.assertRaises(ValueError):
                    self.start(previous)
                self.assertEqual(self.app.store.get("active"), self.fixture.original)

    def test_report_edits_cannot_authorize_a_nonmatching_profile(self):
        different, _ = self.fixture.profile("Другой состав", data=b"different")
        self.app.store.set("active", self.fixture.original)
        search = self.search()
        row = next(item for item in search["candidateSearch"]["rows"] if item["profileId"] == different)
        row.update(compositionMatch="exact", counts={"missing": 0, "extra": 0, "changed": 0},
                   differences={"missing": [], "extra": [], "changed": []}, reasons=[], runtimeDifferences=[])
        with patch.object(run_candidates, "recheck", side_effect=AssertionError("Returned report is not authority")), \
                self.assertRaises(ValueError):
            self.start(search, profileId=different)

    def test_profile_changed_deleted_moved_or_busy_after_queue_is_rejected(self):
        blocked = set()
        actual_running = self.app.profile_running
        with patch.object(self.app, "profile_running", side_effect=lambda pid: pid in blocked or actual_running(pid)):
            for mutation in ("changed", "deleted", "moved", "busy"):
                with self.subTest(mutation=mutation):
                    pid, folder = self.fixture.profile(mutation)
                    self.app.store.set("active", self.fixture.original)
                    search = self.search()
                    with self.app.coordinator.operation():
                        response = self.start(search, profileId=pid)
                        if mutation == "changed":
                            path = folder / "mods/selected.jar"
                            original = path.stat()
                            path.write_bytes(b"x" * len(fixtures.MOD))
                            os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))
                        elif mutation == "deleted":
                            self.app.store.move_profile(pid)
                        elif mutation == "moved":
                            folder.rename(self.root / "Moved local candidate")
                        else:
                            blocked.add(pid)
                    result = self.wait_job(response)
                    self.assertFalse(result["ok"], result)
                    self.assertNotIn("candidateRecheck", result)
                    self.assertEqual(self.app.store.get("active"), self.fixture.original)
                    if mutation in ("deleted", "moved"):
                        self.assertFalse(folder.exists())

    def test_care_or_execution_recovery_failure_blocks_recheck_without_profile_error_history(self):
        search = self.search()
        before = self.fixture.payload_inventory()
        self.app.care.recovery_errors[self.fixture.pid] = "Owned recovery fixture needs attention"
        with patch.object(self.app.care, "recover_pending"), \
                patch.object(main.build_errors, "record_operation", side_effect=AssertionError("Read-only recheck must not write profile history")):
            result = self.wait_job(self.start(search))
        self.assertFalse(result["ok"], result)
        self.assertNotIn("candidateRecheck", result)
        self.assertEqual(self.fixture.payload_inventory(), before)
        self.assertEqual(self.app.store.get("active"), self.fixture.original)

    def test_cancel_while_waiting_never_inspects_and_does_not_invalidate_the_successful_search(self):
        search = self.search()
        before = self.fixture.payload_inventory()
        with self.app.coordinator.operation(), \
                patch.object(run_candidates, "recheck", side_effect=AssertionError("Cancelled work must not inspect")):
            response = self.start(search)
            pending = self.app.job_snapshot()
            self.assertEqual(pending["kind"], "run-snapshot-candidate-recheck")
            self.assertTrue(pending["cancellable"])
            cancelled = self.app.action("cancelRunSnapshotCandidateRecheck", {"job": response["job"]})
            self.assertTrue(cancelled["cancelRequested"])
            result = self.wait_job(response)
        self.assertTrue(result["cancelled"], result)
        self.assertNotIn("candidateRecheck", result)
        self.assertFalse(self.app.scope.event.is_set())
        self.assertEqual(self.fixture.payload_inventory(), before)
        self.assertEqual(self.app.store.get("active"), self.fixture.original)
        self.assertTrue(self.wait_job(self.start(search))["ok"])

    def test_cancel_during_hashing_preserves_files_and_retry_rechecks_them(self):
        search = self.search()
        before = self.fixture.payload_inventory()
        started = threading.Event()
        reader = run_manifest._read_file

        def during_read(path, **kwargs):
            if path == self.fixture.folder / "mods/selected.jar":
                started.set()
                lifecycle.wait(20)
                self.fail("Recheck did not observe cancellation")
            return reader(path, **kwargs)

        with patch.object(run_manifest, "_read_file", side_effect=during_read):
            response = self.start(search)
            self.assertTrue(started.wait(3))
            self.app.action("cancelRunSnapshotCandidateRecheck", {"job": response["job"]})
            result = self.wait_job(response)
        self.assertTrue(result["cancelled"], result)
        self.assertNotIn("candidateRecheck", result)
        self.assertEqual(self.fixture.payload_inventory(), before)
        self.assertEqual(self.app.store.get("active"), self.fixture.original)
        self.assertTrue(self.wait_job(self.start(search))["ok"])

    def test_accepted_cancel_after_read_success_prevents_terminal_selection_evidence(self):
        for operation in ("search", "recheck"):
            with self.subTest(operation=operation):
                initial_notified = threading.Event()
                initial_notify = self.app.experience.notify

                def initial_notification(*args, **kwargs):
                    try:
                        return initial_notify(*args, **kwargs)
                    finally:
                        initial_notified.set()

                with patch.object(self.app.experience, "notify", side_effect=initial_notification):
                    search = self.search()
                    self.assertTrue(initial_notified.wait(3), "Initial search notification was not completed")
                reached, release, notified = threading.Event(), threading.Event(), threading.Event()
                original_operation = self.app.coordinator.operation
                original_notify = self.app.experience.notify
                notifications = []

                @contextmanager
                def before_terminal(*args, **kwargs):
                    with original_operation(*args, **kwargs):
                        yield
                    # Actual content reads and operation-lock release are done,
                    # but the worker has not published its terminal result.
                    reached.set()
                    self.assertTrue(release.wait(3), "Fixture never released terminal publication")

                def notification(message, kind):
                    try:
                        notifications.append((message, kind))
                        return original_notify(message, kind)
                    finally:
                        notified.set()

                with patch.object(self.app.coordinator, "operation", side_effect=before_terminal), \
                        patch.object(self.app.experience, "notify", side_effect=notification):
                    response = (self.app.action("findRunSnapshotCandidates", {
                        "runId": SOURCE_RUN, "snapshotId": self.fixture.snapshot.snapshot_id,
                    }) if operation == "search" else self.start(search))
                    try:
                        self.assertTrue(reached.wait(3), "Worker did not finish reading")
                        action = ("cancelRunSnapshotCandidates" if operation == "search"
                                  else "cancelRunSnapshotCandidateRecheck")
                        self.assertTrue(self.app.action(action, {"job": response["job"]})["cancelRequested"])
                    finally:
                        release.set()
                    result = self.wait_job(response)
                    self.assertTrue(notified.wait(3), "Actual final notification was not recorded")
                self.assertTrue(result["cancelled"], result)
                self.assertFalse(result["ok"], result)
                self.assertEqual(notifications, [(result["message"], "error")])
                self.assertNotIn("candidateRecheck", result)
                self.assertNotIn("candidateSearch", result)
                self.assertEqual(self.app.store.get("active"), self.fixture.original)
                if operation == "search":
                    for old in (search, {"id": response["job"]}):
                        with self.assertRaises(ValueError):
                            self.start(old)
                else:
                    self.assertTrue(self.wait_job(self.start(search))["ok"])

    def test_cancel_rejects_stale_identity_kind_and_client_fields(self):
        original_job, original_scope = self.app.job, self.app.catalog_scope
        scope = lifecycle.CancellationScope()
        try:
            for kind, requested in (("run-snapshot-candidates", "a" * 10),
                                    ("run-snapshot-candidate-recheck", "b" * 10)):
                self.app.job = {"id": "a" * 10, "kind": kind, "busy": True}
                self.app.catalog_scope = scope
                with self.subTest(kind=kind), self.assertRaises(ValueError):
                    self.app.action("cancelRunSnapshotCandidateRecheck", {"job": requested})
                self.assertFalse(scope.event.is_set())
                self.assertNotIn("cancelRequested", self.app.job)
            for params in (None, [], {}, {"job": True}, {"job": "../outside"},
                           {"job": "a" * 10, "profileId": self.fixture.pid}):
                with self.subTest(params=params), self.assertRaises(ValueError):
                    self.app.action("cancelRunSnapshotCandidateRecheck", params)
            self.assertFalse(scope.event.is_set())
        finally:
            self.app.job, self.app.catalog_scope = original_job, original_scope

    def test_success_keeps_a_newer_window_selection_while_recheck_is_pending(self):
        other, _ = self.fixture.profile("Новый выбор пользователя")
        self.app.store.set("active", self.fixture.original)
        search = self.search()
        started, proceed = threading.Event(), threading.Event()
        reader = run_manifest._read_file

        def hold_read(path, **kwargs):
            if path == self.fixture.folder / "mods/selected.jar" and not started.is_set():
                started.set()
                self.assertTrue(proceed.wait(3), "Fixture never released selected file")
            return reader(path, **kwargs)

        with patch.object(run_manifest, "_read_file", side_effect=hold_read):
            response = self.start(search)
            try:
                self.assertTrue(started.wait(3))
                self.app.action("select", {"id": other})
            finally:
                proceed.set()
            result = self.wait_job(response)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["candidateRecheck"]["profileId"], self.fixture.pid)
        self.assertEqual(self.app.store.get("active"), other)

    def test_search_binding_belongs_to_its_window_and_is_not_reconstructed_after_restart(self):
        search = self.search()
        other = main.App(self.app.store.root)
        self.addCleanup(other.close, timeout=3)
        with patch.object(run_candidates, "recheck", side_effect=AssertionError("Foreign search must not inspect")), \
                self.assertRaises(ValueError):
            other.action("recheckRunSnapshotCandidate", self.params(search))
        self.assertEqual(other.store.get("active"), self.fixture.original)
        self.app.close(timeout=3)
        reopened = main.App(self.app.store.root)
        self.addCleanup(reopened.close, timeout=3)
        with self.assertRaises(ValueError):
            reopened.action("recheckRunSnapshotCandidate", self.params(search))

    def test_stable_has_no_candidate_selection_capability_or_actions(self):
        with patch.object(product, "_identity", product.make_identity("stable")):
            stable = main.App(self.root / "stable")
        self.addCleanup(stable.close, timeout=3)
        self.assertIsNone(stable.run_snapshots)
        self.assertNotIn("runSnapshots", stable.state())
        for action, params in (("recheckRunSnapshotCandidate", {"searchJob": "a" * 10,
                                "snapshotId": self.fixture.snapshot.snapshot_id, "profileId": self.fixture.pid}),
                               ("cancelRunSnapshotCandidateRecheck", {"job": "a" * 10})):
            with self.subTest(action=action), self.assertRaises(ValueError):
                stable.action(action, params)


if __name__ == "__main__":
    unittest.main()
