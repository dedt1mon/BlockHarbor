"""A successful empty search authorizes one independent, unselected copy."""

import copy
import json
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
from launcher import e4steam, game, lifecycle, product, run_candidates, run_manifest, run_materialize, skin_network
from launcher import run_copy_recovery as recovery


BUILD_ID = "1234567890abcdef1234567890abcdef12345678"
SOURCE_RUN = "a" * 32
COPY_NAME = "Отдельная копия поиска"


class SearchCopyApiTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(product, "DEVELOPMENT_FRIENDS_ENABLED", True))
        self.enterContext(patch.object(product, "_identity", product.make_identity("development", BUILD_ID)))
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.root), "XDG_DATA_HOME": str(self.root)}))
        for target in ("socket.create_connection", "socket.getaddrinfo", "socket.socket.connect", "socket.socket.connect_ex"):
            self.enterContext(patch(target, side_effect=AssertionError("Search-copy must not use a network")))
        self.app = main.App(self.root / "development")
        self.addCleanup(self.app.close, timeout=3)
        self.fixture = fixtures.CandidateFixture(self.app.store)
        self.captured_manifest = copy.deepcopy(self.fixture.snapshot.manifest)
        (self.fixture.folder / "mods/selected.jar").write_bytes(b"Different local mod; do not repair it")
        self.source_open = True

        def resolve(run_id, snapshot_id, _runs):
            if not self.source_open or run_id != SOURCE_RUN or snapshot_id != self.fixture.snapshot.snapshot_id:
                raise ValueError("Сохранённый исходный запуск больше недоступен.")
            return self.fixture.manifest

        # Source-process identity is covered by capture tests. Only this
        # boundary is controlled; search, CAS, copy journal and App worker are real.
        self.resolve = self.enterContext(patch.object(self.app.run_snapshots, "resolve_for_copy", side_effect=resolve))
        for target, name in ((game, "install"), (game, "launch"), (game, "launch_local"),
                             (skin_network, "prepare_player"), (e4steam, "ensure_if_supported"),
                             (subprocess, "Popen"), (self.app.coordinator, "claim"), (self.app.coordinator, "run_slot"),
                             (self.app.experience, "prepare_game_wardrobe"), (self.app.window, "game_started")):
            self.enterContext(patch.object(target, name, side_effect=AssertionError("Copy must not install or launch")))

    def wait_job(self, response, app=None):
        app = app or self.app
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            result = app.job_snapshot()
            if result["id"] == response["job"] and not result["busy"]:
                return result
            time.sleep(.01)
        self.fail("Search-copy operation did not finish")

    def search(self, *, empty=True):
        result = self.wait_job(self.app.action("findRunSnapshotCandidates", {
            "runId": SOURCE_RUN, "snapshotId": self.fixture.snapshot.snapshot_id,
        }))
        self.assertTrue(result["ok"], result)
        exact = [row for row in result["candidateSearch"]["rows"] if row["compositionMatch"] == "exact"]
        if empty:
            self.assertEqual(exact, [], result)
        else:
            self.assertTrue(exact, result)
        return result

    def params(self, search, **overrides):
        return {"searchJob": search["id"], "snapshotId": self.fixture.snapshot.snapshot_id,
                "name": COPY_NAME, **overrides}

    def start(self, search, **overrides):
        return self.app.action("createRunSnapshotSearchCopy", self.params(search, **overrides))

    def assert_active(self, expected):
        self.assertEqual(self.app.store.get("active"), expected)
        with self.app.store.connection() as db:
            self.assertEqual(db.execute("SELECT value FROM settings WHERE key='active'").fetchone()[0], expected)

    def assert_copy(self, acknowledgement, result, *, name=COPY_NAME):
        self.assertEqual(set(acknowledgement), {"job", "copyId", "replayed"})
        self.assertRegex(acknowledgement["job"], r"^[a-f0-9]{10}$")
        self.assertRegex(acknowledgement["copyId"], r"^[a-f0-9]{32}$")
        self.assertIs(acknowledgement["replayed"], False)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["id"], acknowledgement["job"])
        self.assertEqual(result["kind"], "run-snapshot-copy")
        self.assertEqual(result["copyOperation"], "search")
        self.assertEqual(result["copyId"], acknowledgement["copyId"])
        self.assertEqual(result["createdProfile"], acknowledgement["copyId"])
        self.assertEqual(result["sourceSnapshotId"], self.fixture.snapshot.snapshot_id)
        self.assertEqual(result["fileCount"], len(self.captured_manifest["files"]))
        self.assertEqual(result["byteCount"], sum(row["size"] for row in self.captured_manifest["files"]))
        self.assertFalse(result["cancellable"])
        self.assertNotIn("preparedProfile", result)
        self.assertEqual(self.app.store.profile(result["createdProfile"])["name"], name)
        folder = self.app.store.folder(result["createdProfile"])
        expected = {game.STAMP, run_materialize.RECEIPT}
        for entry in self.captured_manifest["files"]:
            expected.add(entry["path"])
            path = folder / entry["path"]
            cached = run_manifest.verified_object(self.app.store.root, entry)
            self.assertEqual(path.read_bytes(), cached.read_bytes())
            self.assertFalse(os.path.samestat(path.stat(), cached.stat()))
            self.assertEqual(path.stat().st_nlink, 1)
        self.assertEqual({p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()}, expected)
        receipt = json.loads((folder / run_materialize.RECEIPT).read_text("utf-8"))
        self.assertFalse(receipt["shareable"])
        self.assertEqual(receipt["compatibility"], "unconfirmed")
        self.assertEqual(self.app.coordinator.active_runs(), [])
        self.assertEqual(self.app.launch_runs, {})
        return folder

    def test_empty_search_creates_independent_copy_without_installing_or_selecting(self):
        search = self.search()
        before, count = self.fixture.payload_inventory(), len(self.app.store.all())
        self.assertEqual(self.app.state()["runSnapshots"]["candidateCopy"], "search-bound-local-v1")
        response = self.start(search, name="  " + COPY_NAME + "  ")
        result = self.wait_job(response)
        self.assertEqual(result["searchJob"], search["id"])
        self.assert_copy(response, result)
        self.assertEqual(len(self.app.store.all()), count + 1)
        after = self.fixture.payload_inventory()
        self.assertEqual({name: after[name] for name in before}, before)
        self.assert_active(self.fixture.original)

    def test_source_exit_and_changes_after_search_do_not_change_retained_copy(self):
        search = self.search()
        source_calls = self.resolve.call_count
        self.source_open = False
        (self.fixture.source / "mods/selected.jar").write_bytes(b"New private source bytes")
        # The provider's returned Python object is not the retained authority.
        self.fixture.manifest["runtime"]["loaderVersion"] = "21.1.999"
        self.fixture.manifest["files"].clear()
        response = self.start(search)
        result = self.wait_job(response)
        self.assert_copy(response, result)
        self.assertEqual((self.fixture.source / "mods/selected.jar").read_bytes(), b"New private source bytes")
        self.assertEqual(self.resolve.call_count, source_calls)
        self.assert_active(self.fixture.original)

    def test_missing_cached_mod_reuses_an_idle_managed_profile_and_reports_sources(self):
        search = self.search()
        mod = next(entry for entry in self.captured_manifest["files"] if entry["kind"] == "mod")
        cached = run_manifest.verified_object(self.app.store.root, mod)
        cached.unlink()
        self.source_open = False
        before = self.fixture.payload_inventory()
        response = self.start(search)
        result = self.wait_job(response)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["createdProfile"], response["copyId"])
        folder = self.app.store.folder(response["copyId"])
        self.assertEqual((folder / mod["path"]).read_bytes(), fixtures.MOD)
        self.assertFalse(os.path.samestat((folder / mod["path"]).stat(), (self.fixture.source / mod["path"]).stat()))
        self.assertFalse(cached.exists(), "Fallback does not repair or replace CAS")
        self.assertEqual(result["inputSources"], {"format": "BlockHarborCopyInputs/1",
            "cacheFiles": len(self.captured_manifest["files"]) - 1, "localFiles": 1, "existingFiles": 0})
        public = self.app.ui_job_snapshot(include_activity=False)
        self.assertEqual(public["inputSources"], result["inputSources"])
        self.assertNotIn(str(self.root), json.dumps(public["inputSources"]))
        after = self.fixture.payload_inventory()
        self.assertEqual({name: after[name] for name in before}, before)
        self.assert_active(self.fixture.original)
        self.assertEqual(self.resolve.call_count, 1)

    def test_missing_cached_mod_does_not_read_a_profile_known_to_be_running(self):
        search = self.search()
        mod = next(entry for entry in self.captured_manifest["files"] if entry["kind"] == "mod")
        run_manifest.verified_object(self.app.store.root, mod).unlink()
        before = len(self.app.store.all())
        with patch.object(self.app, "profile_running", side_effect=lambda pid: pid == self.fixture.original):
            result = self.wait_job(self.start(search))
        self.assertFalse(result["ok"], result)
        self.assertNotIn("createdProfile", result)
        self.assertEqual(len(self.app.store.all()), before)
        self.assertEqual((self.fixture.source / mod["path"]).read_bytes(), fixtures.MOD)
        self.assert_active(self.fixture.original)

    def test_schema_and_forged_requests_fail_before_allocating_a_copy(self):
        search = self.search()
        good = self.params(search)
        invalid = (None, [], {}, {"searchJob": search["id"]},
                   {**good, "searchJob": True}, {**good, "searchJob": "A" * 10},
                   {**good, "searchJob": "f" * 10}, {**good, "snapshotId": "f" * 64},
                   {**good, "snapshotId": "../elsewhere"}, {**good, "name": True},
                   {**good, "name": " "}, {**good, "name": "x" * 49},
                   {**good, "name": "bad\nname"}, {**good, "name": "bad\x7fname"},
                   {**good, "manifest": self.fixture.manifest}, {**good, "path": str(self.fixture.source)},
                   {**good, "profileId": self.fixture.pid}, {**good, "copyId": "b" * 32},
                   {**good, "selectOnCommit": True}, {**good, "runId": SOURCE_RUN})
        before, job = self.fixture.payload_inventory(), self.app.job_snapshot()
        with patch.object(run_materialize, "create_profile", side_effect=AssertionError("Invalid request must not copy")):
            for params in invalid:
                with self.subTest(params=params), self.assertRaises(ValueError):
                    self.app.action("createRunSnapshotSearchCopy", params)
        self.assertEqual(self.app.job_snapshot(), job)
        self.assertEqual(self.fixture.payload_inventory(), before)
        self.assert_active(self.fixture.original)
        self.assertTrue(self.wait_job(self.start(search))["ok"], "Rejected requests must not consume the valid claim")

    def test_exact_matches_block_copy_even_if_the_returned_report_is_edited(self):
        (self.fixture.folder / "mods/selected.jar").write_bytes(fixtures.MOD)
        search = self.search(empty=False)
        search["candidateSearch"]["rows"].clear()
        search["candidateSearch"]["profileCount"] = 0
        before = self.fixture.payload_inventory()
        with patch.object(run_materialize, "create_profile", side_effect=AssertionError("Exact matches forbid fallback copy")), \
                self.assertRaises(ValueError):
            self.start(search)
        self.assertEqual(self.fixture.payload_inventory(), before)
        self.assert_active(self.fixture.original)

    def test_no_successful_search_and_another_window_do_not_grant_copy_authority(self):
        with self.assertRaises(ValueError):
            self.start({"id": "f" * 10})
        search = self.search()
        other = main.App(self.root / "development")
        self.addCleanup(other.close, timeout=3)
        with patch.object(run_materialize, "create_profile", side_effect=AssertionError("Other window has no search binding")), \
                self.assertRaises(ValueError):
            other.action("createRunSnapshotSearchCopy", self.params(search))
        self.assert_active(self.fixture.original)

    def test_new_search_revokes_old_authority_and_failed_or_cancelled_search_never_authorizes(self):
        first, latest = self.search(), self.search()
        with self.assertRaises(ValueError):
            self.start(first)
        for outcome in ("failed", "cancelled"):
            with self.subTest(outcome=outcome):
                with self.app.coordinator.operation():
                    pending = self.app.action("findRunSnapshotCandidates", {
                        "runId": SOURCE_RUN, "snapshotId": self.fixture.snapshot.snapshot_id,
                    })
                    with self.assertRaises(ValueError):
                        self.start(latest)
                    if outcome == "cancelled":
                        self.app.action("cancelRunSnapshotCandidates", {"job": pending["job"]})
                    else:
                        self.source_open = False
                result = self.wait_job(pending)
                self.assertFalse(result["ok"], result)
                for claimed in (latest, {"id": pending["job"]}):
                    with self.assertRaises(ValueError):
                        self.start(claimed)
                self.source_open = True
                latest = self.search()
        self.assertTrue(self.wait_job(self.start(latest))["ok"])

    def test_replay_of_lost_acknowledgement_returns_one_job_and_copy_while_pending_and_complete(self):
        search = self.search()
        count = len(self.app.store.all())
        actual_create = run_materialize.create_profile
        with patch.object(run_materialize, "create_profile", wraps=actual_create) as create:
            with self.app.coordinator.operation():
                first = self.start(search)
                pending = self.start(search)
                self.assertEqual(pending, {**first, "replayed": True})
            terminal = self.wait_job(first)
            self.assert_copy(first, terminal)
            self.app.action("select", {"id": self.fixture.pid})
            before, job = self.fixture.payload_inventory(), self.app.job_snapshot()
            replay = self.start(search)
            self.assertEqual(replay, {**first, "replayed": True})
            self.assertEqual(create.call_count, 1)
        self.assertEqual(self.app.job_snapshot(), job)
        self.assertEqual(self.fixture.payload_inventory(), before)
        self.assertEqual(len(self.app.store.all()), count + 1)
        self.assert_active(self.fixture.pid)

    def test_concurrent_requests_share_one_accepted_operation(self):
        search = self.search()
        barrier = threading.Barrier(3)
        results, errors = [], []

        def request():
            try:
                barrier.wait(timeout=3)
                results.append(self.start(search))
            except Exception as error:
                errors.append(error)

        with self.app.coordinator.operation():
            threads = [threading.Thread(target=request, daemon=True) for _ in range(2)]
            for thread in threads:
                thread.start()
            barrier.wait(timeout=3)
            for thread in threads:
                thread.join(timeout=3)
                self.assertFalse(thread.is_alive(), "Concurrent copy request deadlocked")
        self.assertTrue(results, errors)
        self.assertTrue(all(isinstance(error, ValueError) for error in errors), errors)
        self.assertEqual(sum(response["replayed"] is False for response in results), 1)
        self.assertEqual(len({response["copyId"] for response in results}), 1)
        self.assertEqual(len({response["job"] for response in results}), 1)
        result = self.wait_job(results[0])
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(self.app.store.all()), 3)
        self.assert_active(self.fixture.original)

    def test_replay_cannot_rename_or_reclaim_an_operation_replaced_by_another_job(self):
        search = self.search()
        first = self.start(search)
        self.assertTrue(self.wait_job(first)["ok"])
        before = self.fixture.payload_inventory()
        with self.assertRaises(ValueError):
            self.start(search, name="Другое название")
        later = self.app.start_job(lambda _status: "Поздняя отдельная операция")
        self.assertTrue(self.wait_job(later)["ok"])
        with patch.object(run_materialize, "create_profile", side_effect=AssertionError("Old claim cannot allocate again")), \
                self.assertRaises(ValueError):
            self.start(search)
        self.assertEqual(self.fixture.payload_inventory(), before)
        self.assertEqual(self.app.job_snapshot()["id"], later["job"])
        self.assert_active(self.fixture.original)

    def test_replay_does_not_recreate_a_profile_deleted_after_success(self):
        search = self.search()
        response = self.start(search)
        result = self.wait_job(response)
        self.assertTrue(result["ok"], result)
        folder = self.app.store.folder(result["createdProfile"])
        self.app.store.move_profile(result["createdProfile"])
        self.app.store.purge_profile(result["createdProfile"])
        before = self.fixture.payload_inventory()
        with patch.object(run_materialize, "create_profile", side_effect=AssertionError("Historical receipt must not recreate files")):
            self.assertEqual(self.start(search), {**response, "replayed": True})
        self.assertFalse(folder.exists())
        self.assertEqual(self.fixture.payload_inventory(), before)
        self.assertEqual(len(self.app.store.all()), 2)
        self.assert_active(self.fixture.original)

    def test_queued_copy_rechecks_retained_manifest_and_does_not_publish_if_it_disappears(self):
        search = self.search()
        manifest_path = run_manifest.storage_directory(self.app.store.root) / "manifests" / (self.fixture.snapshot.snapshot_id + ".json")
        saved = manifest_path.read_bytes()
        before_profiles = self.app.store.all()
        with self.app.coordinator.operation(), \
                patch.object(run_materialize, "create_profile", side_effect=AssertionError("Missing manifest must not reserve a copy")):
            response = self.start(search)
            manifest_path.unlink()
        result = self.wait_job(response)
        self.assertFalse(result["ok"], result)
        self.assertNotIn("createdProfile", result)
        self.assertNotIn(str(self.app.store.root), result["message"])
        self.assertEqual(self.app.store.all(), before_profiles)
        self.assert_active(self.fixture.original)
        manifest_path.write_bytes(saved)
        self.assertEqual(self.start(search), {**response, "replayed": True})
        self.assertEqual(self.app.store.all(), before_profiles)

    def test_changed_retained_object_fails_and_replay_does_not_retry_even_after_bytes_are_restored(self):
        search = self.search()
        entry = next(row for row in self.captured_manifest["files"] if row["kind"] == "mod")
        cached = run_manifest.verified_object(self.app.store.root, entry)
        saved, profiles = cached.read_bytes(), self.app.store.all()
        with self.app.coordinator.operation():
            response = self.start(search)
            cached.write_bytes(b"X" * len(saved))
        result = self.wait_job(response)
        self.assertFalse(result["ok"], result)
        self.assertNotIn("createdProfile", result)
        self.assertEqual(self.app.store.all(), profiles)
        self.assert_active(self.fixture.original)
        cached.write_bytes(saved)
        with patch.object(run_materialize, "create_profile", side_effect=AssertionError("Replay must not retry failed copy")):
            self.assertEqual(self.start(search), {**response, "replayed": True})
        newer = self.start(self.search())
        self.assertNotEqual(newer["copyId"], response["copyId"])
        self.assertTrue(self.wait_job(newer)["ok"])

    def test_queued_cancellation_consumes_the_claim_without_creating_or_reviving_a_copy(self):
        search = self.search()
        before, profiles = self.fixture.payload_inventory(), self.app.store.all()
        with self.app.coordinator.operation(), \
                patch.object(run_materialize, "create_profile", side_effect=AssertionError("Cancelled queued copy must not start")):
            response = self.start(search)
            cancel = self.app.action("cancelRunSnapshotCopy", {"job": response["job"]})
            self.assertTrue(cancel["cancelRequested"])
            result = self.wait_job(response)
        self.assertTrue(result["cancelled"], result)
        self.assertNotIn("createdProfile", result)
        self.assertEqual(self.start(search), {**response, "replayed": True})
        self.assertEqual(self.app.store.all(), profiles)
        self.assertEqual(self.fixture.payload_inventory(), before)
        self.assert_active(self.fixture.original)
        newer = self.start(self.search())
        self.assertNotEqual(newer["copyId"], response["copyId"])
        self.assertTrue(self.wait_job(newer)["ok"])

    def test_cancel_during_real_object_copy_preserves_source_and_does_not_publish(self):
        search = self.search()
        started = threading.Event()
        reader = run_manifest._read_file
        partial = []

        class PartialOutput:
            def __init__(self, output):
                self.output = output

            def write(inner, data):
                inner.output.write(data[:min(5, len(data))])
                inner.output.flush()
                partial.append(Path(inner.output.name))
                started.set()
                lifecycle.wait(20)
                self.fail("Copy did not observe cancellation")

        def hold_copy(path, *, output=None, **kwargs):
            destination = getattr(output, "name", None)
            if (isinstance(destination, str) and Path(destination).is_relative_to(self.app.store.instances)
                    and Path(path).parent.name == "sha256"):
                output = PartialOutput(output)
            return reader(path, output=output, **kwargs)

        before, profiles = self.fixture.payload_inventory(), self.app.store.all()
        with patch.object(run_manifest, "_read_file", side_effect=hold_copy):
            response = self.start(search)
            self.assertTrue(started.wait(3), "Worker never reached a retained-object read")
            self.assertEqual(partial[0].stat().st_size, 5, "The cancellation fixture must interrupt an actual partial copy")
            self.app.action("cancelRunSnapshotCopy", {"job": response["job"]})
            result = self.wait_job(response)
        self.assertTrue(result["cancelled"], result)
        self.assertNotIn("createdProfile", result)
        self.assertEqual(self.app.store.all(), profiles)
        after = self.fixture.payload_inventory()
        self.assertEqual({name: after[name] for name in before}, before)
        self.assert_active(self.fixture.original)

    def test_late_cancellation_keeps_committed_profile_without_changing_selection(self):
        search = self.search()
        reached, release = threading.Event(), threading.Event()
        checkpoint = recovery._checkpoint

        def hold_commit(name, copy_id):
            if name == "committed":
                reached.set()
                self.assertTrue(release.wait(3), "Fixture did not release committed copy")
            return checkpoint(name, copy_id)

        with patch.object(recovery, "_checkpoint", side_effect=hold_commit):
            response = self.start(search)
            try:
                self.assertTrue(reached.wait(3), "Copy did not commit")
                self.app.action("cancelRunSnapshotCopy", {"job": response["job"]})
            finally:
                release.set()
            result = self.wait_job(response)
        self.assert_copy(response, result)
        self.assertFalse(result.get("cancelled", False))
        self.assertEqual(self.app.snapshot_copies.state()["items"], [])
        self.assert_active(self.fixture.original)

    def test_newer_user_selection_survives_publication(self):
        search = self.search()
        reached, release = threading.Event(), threading.Event()
        checkpoint = recovery._checkpoint

        def before_publication(name, copy_id):
            if name == "verified":
                reached.set()
                self.assertTrue(release.wait(3), "Fixture did not release copy publication")
            return checkpoint(name, copy_id)

        with patch.object(recovery, "_checkpoint", side_effect=before_publication):
            response = self.start(search)
            try:
                self.assertTrue(reached.wait(3), "Copy did not reach its final verification")
                self.app.action("select", {"id": self.fixture.pid})
            finally:
                release.set()
            result = self.wait_job(response)
        self.assert_copy(response, result)
        self.assert_active(self.fixture.pid)

    def test_instant_completion_publishes_claim_before_acknowledgement(self):
        search = self.search()

        class ImmediateThread:
            def __init__(self, *, target, **_kwargs):
                self.target = target

            def start(self):
                self.target()

        with patch.object(main.threading, "Thread", ImmediateThread):
            response = self.start(search)
        self.assert_copy(response, self.app.job_snapshot())
        self.assertEqual(self.start(search), {**response, "replayed": True})
        self.assertEqual(len(self.app.store.all()), 3)
        self.assert_active(self.fixture.original)

    def test_stable_does_not_offer_or_accept_search_copy(self):
        with patch.object(product, "_identity", product.make_identity("stable")):
            stable = main.App(self.root / "stable")
        self.addCleanup(stable.close, timeout=3)
        self.assertIsNone(stable.run_snapshots)
        self.assertIsNone(stable.snapshot_copies)
        with self.assertRaises(ValueError):
            stable.action("createRunSnapshotSearchCopy", self.params({"id": "a" * 10}))
        self.assertNotIn("runSnapshots", stable.state())


if __name__ == "__main__":
    unittest.main()
