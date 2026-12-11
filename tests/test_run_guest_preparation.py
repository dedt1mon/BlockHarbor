"""Guest preparation journals bind an explicit target, not an ephemeral UI job."""

from __future__ import annotations

import copy
import json
from pathlib import Path
import secrets
import shutil
import socket
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from launcher import game, lifecycle, run_candidates, run_copy_recovery, run_manifest
from launcher import run_guest_preparation as guest, run_preparation, run_shared_inputs
from launcher.store import Store
from test_run_preparation import FixtureInstaller, replace_with_backup_fixture
from test_run_shared_integration import SharedCaptureFixture


class GuestFixture:
    def __init__(self, test):
        self.test = test
        self.shared = SharedCaptureFixture(test)
        self.store, self.root = self.shared.store, self.shared.root
        attempt = self.shared.capture()
        test.assertIsNotNone(attempt.captured)
        attempt.recheck()
        self.snapshot = attempt.captured
        self.service = guest.GuestPreparations(self.store)
        test.enterContext(patch.object(run_preparation, "_windows_x64", return_value=True))
        if sys.platform != "win32":
            test.enterContext(patch.object(run_preparation, "_replace_stamp_with_backup", side_effect=replace_with_backup_fixture))
        for name in ("create_connection", "getaddrinfo"):
            test.enterContext(patch.object(socket, name, side_effect=AssertionError("No network in guest fixtures")))
        test.enterContext(patch.object(socket.socket, "connect", side_effect=AssertionError("No network in guest fixtures")))

    def reserve(self, *, existing=None, search=None, name="Подготовленная копия", allow=False):
        kwargs = {"mode": "existing", "profile_id": existing} if existing else {"mode": "copy", "name": name, "allow_catalog": allow}
        return self.service.reserve(search or secrets.token_hex(5), self.snapshot.snapshot_id, self.snapshot.manifest, **kwargs)

    def item(self, operation_id):
        return next(row for row in self.service.state()["items"] if row["operationId"] == operation_id)

    def installer(self, profile_id):
        return FixtureInstaller(self.test, SimpleNamespace(root=self.root, folder=self.store.instances / profile_id)).activate()


class GuestPreparationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = GuestFixture(self)
        self.store, self.root, self.service = self.fixture.store, self.fixture.root, self.fixture.service
        self.snapshot = self.fixture.snapshot

    def test_reservation_survives_store_reopen_before_any_worker_or_profile_write(self):
        before = self.store.all()
        result = self.fixture.reserve()
        reopened = guest.GuestPreparations(Store(self.root))
        item = reopened.state()["items"][0]
        self.assertEqual(item["operationId"], result["operationId"])
        self.assertEqual(item["stage"], "reserved")
        self.assertTrue(item["canResume"])
        self.assertFalse((self.store.instances / item["profileId"]).exists())
        self.assertEqual(self.store.all(), before)
        self.assertTrue(reopened.owns_copy(item["profileId"]))

    def test_repeated_acceptance_binds_one_id_and_rejects_changed_consent_or_name(self):
        search = secrets.token_hex(5)
        first = self.fixture.reserve(search=search)
        again = self.fixture.reserve(search=search)
        self.assertEqual(again, {"operationId": first["operationId"], "replayed": True})
        for kwargs in ({"name": "Другая копия"}, {"allow": True}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.fixture.reserve(search=search, **kwargs)
        self.assertEqual(len(self.service.state()["items"]), 1)

    def test_existing_target_is_exact_read_only_and_needs_no_copy_receipt_or_installer(self):
        pid, folder = self.fixture.shared.candidate()
        before = {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()}
        settings, profiles = self.store.settings(), self.store.all()
        operation = self.fixture.reserve(existing=pid)["operationId"]
        with patch.object(game, "install", side_effect=AssertionError("Existing target cannot install")), \
                patch.object(run_preparation.SnapshotPreparation, "prepare", side_effect=AssertionError("Existing target cannot write a receipt")):
            result = self.service.run(operation, require_idle=lambda _pid: self.fail("Existing branch is read-only"))
        self.assertEqual(result["profileId"], pid)
        self.assertEqual(result["compositionMatch"], "exact")
        self.assertFalse(result["complete"])
        self.assertFalse(result["shareable"])
        self.assertEqual(result["compatibility"], "unconfirmed")
        self.assertEqual(self.store.settings(), settings)
        self.assertEqual(self.store.all(), profiles)
        self.assertEqual(before, {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()})
        self.assertTrue(self.fixture.item(operation)["canLaunch"])
        self.assertEqual(self.service.for_launch(operation, pid)["manifest"], self.snapshot.manifest)

    def test_existing_changed_same_size_input_cannot_become_ready(self):
        pid, folder = self.fixture.shared.candidate()
        operation = self.fixture.reserve(existing=pid)["operationId"]
        path = folder / "scripts/start.zs"
        before = path.stat()
        path.write_bytes(b"X" * before.st_size)
        import os
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        with self.assertRaises(ValueError): self.service.run(operation)
        self.assertFalse(self.fixture.item(operation)["canLaunch"])

    def test_existing_target_busy_or_replaced_is_not_rebound(self):
        pid, folder = self.fixture.shared.candidate()
        operation = self.fixture.reserve(existing=pid)["operationId"]
        with self.assertRaises(ValueError): self.service.run(operation, busy=lambda _pid: True)
        moved = folder.with_name(folder.name + "-preserved")
        folder.rename(moved)
        folder.mkdir()
        with self.assertRaises(ValueError): self.service.run(operation)
        self.assertTrue((moved / "mods/example.jar").exists())
        self.assertEqual(list(folder.iterdir()), [])

    def test_selection_change_while_interrupted_cannot_change_the_durable_target(self):
        pid, _folder = self.fixture.shared.candidate(selected=list(self.fixture.shared.payloads))
        operation = self.fixture.reserve(existing=pid)["operationId"]
        view = run_shared_inputs.describe(self.store, pid)
        run_shared_inputs.save(self.store, pid, [], view["revision"])
        with self.assertRaises(ValueError): self.service.run(operation)
        self.assertFalse(self.fixture.item(operation)["canLaunch"])

    def test_existing_cancel_before_worker_is_durable_and_read_only(self):
        pid, folder = self.fixture.shared.candidate()
        operation = self.fixture.reserve(existing=pid)["operationId"]
        request = self.service.request_cancel(operation)
        self.assertTrue(request["accepted"])
        reopened = guest.GuestPreparations(Store(self.root))
        item = next(x for x in reopened.state()["items"] if x["operationId"] == operation)
        self.assertFalse(item["canResume"])
        self.assertTrue(item["canCancel"])
        result = reopened.cancel(operation)
        self.assertTrue(result["cancelled"])
        self.assertTrue(folder.is_dir())
        with self.assertRaises(lifecycle.OperationCancelled): reopened.run(operation)

    def test_cancel_after_ready_is_definitively_rejected_and_keeps_launch_result(self):
        pid, _ = self.fixture.shared.candidate()
        operation = self.fixture.reserve(existing=pid)["operationId"]
        result = self.service.run(operation)
        request = self.service.request_cancel(operation)
        self.assertEqual((request["accepted"], request["terminal"], request["cancelRequested"]), (False, True, False))
        self.assertFalse(self.service.cancel(operation)["cancelled"])
        self.assertEqual(self.service.run(operation), result)

    def test_cross_window_cancel_during_recheck_cannot_publish_ready(self):
        pid, _ = self.fixture.shared.candidate()
        operation = self.fixture.reserve(existing=pid)["operationId"]
        other = guest.GuestPreparations(Store(self.root))
        def checkpoint(name, ident):
            if name == "verified":
                self.assertTrue(other.request_cancel(ident)["accepted"])
        with patch.object(guest, "_checkpoint", side_effect=checkpoint), self.assertRaises(lifecycle.OperationCancelled):
            self.service.run(operation)
        item = self.fixture.item(operation)
        self.assertEqual(item["stage"], "cancelled")
        self.assertFalse(item["canLaunch"])

    def test_window_shutdown_is_pending_and_can_resume_without_explicit_cancel(self):
        pid, _ = self.fixture.shared.candidate()
        operation = self.fixture.reserve(existing=pid)["operationId"]
        scope = lifecycle.CancellationScope()
        def checkpoint(name, _ident):
            if name == "verifying": scope.cancel()
        with patch.object(guest, "_checkpoint", side_effect=checkpoint), lifecycle.bind(scope):
            with self.assertRaises(lifecycle.OperationCancelled): self.service.run(operation)
        item = self.fixture.item(operation)
        self.assertTrue(item["canResume"])
        self.assertFalse(self.service._row(operation)["cancel_requested"])
        self.assertEqual(self.service.run(operation)["profileId"], pid)

    def test_copy_runs_real_installer_once_and_reuses_one_child_on_ready_replay(self):
        before = self.store.all()
        active = self.store.get("active")
        operation = self.fixture.reserve()["operationId"]
        pid = self.fixture.item(operation)["profileId"]
        installer = self.fixture.installer(pid)
        idle = []
        result = self.service.run(operation, require_idle=idle.append)
        self.assertEqual(result["profileId"], pid)
        self.assertEqual(len(self.store.all()), len(before) + 1)
        self.assertEqual(self.store.get("active"), active)
        self.assertEqual(idle, [pid])
        self.assertEqual(len(installer.calls), 1)
        self.assertEqual(self.service.run(operation), result)
        self.assertEqual(len(installer.calls), 1)
        self.assertEqual(run_shared_inputs.selected(self.store, pid), tuple(sorted(self.fixture.shared.payloads)))

    def test_prepare_error_keeps_committed_profile_and_resumes_same_target(self):
        operation = self.fixture.reserve()["operationId"]
        pid = self.fixture.item(operation)["profileId"]
        installer = self.fixture.installer(pid)
        installer.on_processor = lambda: (_ for _ in ()).throw(RuntimeError("fixture processor interruption"))
        with self.assertRaises(ValueError): self.service.run(operation)
        self.assertEqual(self.store.profile(pid)["id"], pid)
        self.assertEqual(self.fixture.item(operation)["stage"], "preparing")
        installer.on_processor = lambda: None
        self.assertEqual(self.service.run(operation)["profileId"], pid)
        self.assertEqual(len(self.store.all()), 2)

    def test_committed_child_receipt_survives_ordinary_journal_pruning(self):
        operation = self.fixture.reserve()["operationId"]
        pid = self.fixture.item(operation)["profileId"]
        def interrupted(name, _ident):
            if name == "copy-committed": raise RuntimeError("outer acknowledgement lost")
        with patch.object(guest, "_checkpoint", side_effect=interrupted), self.assertRaises(ValueError):
            self.service.run(operation)
        with self.store.connection() as db:
            db.execute("DELETE FROM snapshot_copy_operations WHERE id=?", (pid,))
        self.fixture.installer(pid)
        self.assertEqual(self.service.run(operation)["profileId"], pid)
        self.assertEqual(len(self.store.all()), 2)

    def test_deleted_committed_child_is_never_recreated(self):
        operation = self.fixture.reserve()["operationId"]
        pid = self.fixture.item(operation)["profileId"]
        def interrupted(name, _ident):
            if name == "copy-committed": raise RuntimeError("outer acknowledgement lost")
        with patch.object(guest, "_checkpoint", side_effect=interrupted), self.assertRaises(ValueError):
            self.service.run(operation)
        self.store.move_profile(pid)
        with self.assertRaises(ValueError): self.service.run(operation)
        self.assertFalse((self.store.instances / pid).exists())
        self.assertEqual(len(self.store.all()), 1)

    def test_copy_cancel_after_commit_preserves_profile_and_never_runs_installer(self):
        operation = self.fixture.reserve()["operationId"]
        pid = self.fixture.item(operation)["profileId"]
        def cancelled(name, ident):
            if name == "copy-committed": self.service.request_cancel(ident)
        with patch.object(guest, "_checkpoint", side_effect=cancelled), \
                patch.object(game, "install", side_effect=AssertionError("Cancel cannot install")), \
                self.assertRaises(lifecycle.OperationCancelled):
            self.service.run(operation)
        self.assertEqual(self.store.profile(pid)["id"], pid)
        self.assertEqual(self.fixture.item(operation)["stage"], "cancelled")

    def test_metadata_state_does_not_read_manifests_scan_files_or_contact_sources(self):
        operation = self.fixture.reserve()["operationId"]
        with patch.object(run_manifest, "read_manifest", side_effect=AssertionError("Metadata only")), \
                patch.object(run_manifest, "_read_file", side_effect=AssertionError("Metadata only")), \
                patch.object(run_candidates, "find", side_effect=AssertionError("No scans")):
            state = guest.GuestPreparations(Store(self.root)).state()
        self.assertEqual(state["items"][0]["operationId"], operation)
        self.assertEqual(state["format"], guest.STATE_FORMAT)

    def test_capability_refuses_wrong_platform_mode_runtime_and_policy_before_acceptance(self):
        with patch.object(run_preparation, "_windows_x64", return_value=False):
            with self.assertRaisesRegex(ValueError, "Windows"): self.fixture.reserve()
        self.store.set("mode", "prism")
        with self.assertRaises(ValueError): self.fixture.reserve()
        self.store.set("mode", "local")
        wrong = copy.deepcopy(self.snapshot.manifest)
        wrong["runtime"]["loaderVersion"] = "21.1.268"
        wrong["runtime"]["installedId"] = "neoforge-21.1.268"
        self.assertFalse(guest.capability(wrong)["available"])
        self.assertEqual(self.service.state()["items"], [])

    def test_strict_persisted_intent_rejects_boolean_coercion_and_unknown_fields(self):
        operation = self.fixture.reserve()["operationId"]
        original = self.service._row(operation)["payload"]
        for change in ({"allowCatalog": 1}, {"unknown": True}, {"profileId": "../outside"}):
            with self.subTest(change=change):
                payload = {**json.loads(original), **change}
                with self.store.connection() as db:
                    db.execute("UPDATE snapshot_guest_preparations SET payload=? WHERE id=?", (json.dumps(payload), operation))
                with self.assertRaises(ValueError): self.service.run(operation)
        self.assertEqual(len(self.store.all()), 1)

    def test_reservation_limits_apply_before_allocating_another_copy(self):
        with patch.object(guest, "MAX_PENDING", 1):
            first = self.fixture.reserve()
            with self.assertRaises(ValueError): self.fixture.reserve()
        self.assertEqual([row["operationId"] for row in self.service.state()["items"]], [first["operationId"]])
        self.assertEqual(len(self.store.all()), 1)

    def test_launch_requires_ready_and_exact_target_and_unchanged_selection(self):
        pid, _ = self.fixture.shared.candidate()
        operation = self.fixture.reserve(existing=pid)["operationId"]
        with self.assertRaises(ValueError): self.service.for_launch(operation, pid)
        self.service.run(operation)
        with self.assertRaises(ValueError): self.service.for_launch(operation, self.fixture.shared.profile)
        view = run_shared_inputs.describe(self.store, pid)
        run_shared_inputs.save(self.store, pid, list(self.fixture.shared.payloads), view["revision"])
        with self.assertRaises(ValueError): self.service.for_launch(operation, pid)

    def test_reserved_file_io_failure_never_exposes_a_private_absolute_path(self):
        pid, folder = self.fixture.shared.candidate()
        operation = self.fixture.reserve(existing=pid)["operationId"]
        original = run_manifest._ordinary
        def broken(path, **kwargs):
            if Path(path) == folder: raise OSError("SECRET_ABSOLUTE_PATH")
            return original(path, **kwargs)
        with patch.object(run_manifest, "_ordinary", side_effect=broken):
            with self.assertRaises(ValueError) as caught: self.service.run(operation)
        self.assertNotIn("SECRET_ABSOLUTE_PATH", str(caught.exception))

    def test_cross_window_cancel_at_child_commit_boundary_never_publishes_profile(self):
        operation = self.fixture.reserve()["operationId"]
        pid = self.fixture.item(operation)["profileId"]
        other = guest.GuestPreparations(Store(self.root))
        def cancel(name, _ident):
            if name == "verified": self.assertTrue(other.request_cancel(operation)["accepted"])
        with patch.object(run_copy_recovery, "_checkpoint", side_effect=cancel), self.assertRaises(lifecycle.OperationCancelled):
            self.service.run(operation)
        self.assertEqual(len(self.store.all()), 1)
        self.assertFalse((self.store.instances / pid).exists())
        self.assertEqual(self.fixture.item(operation)["stage"], "cancelled")

    def test_cross_window_cancel_before_preparation_publication_keeps_minimal_stamp(self):
        operation = self.fixture.reserve()["operationId"]
        pid = self.fixture.item(operation)["profileId"]
        self.fixture.installer(pid)
        other = guest.GuestPreparations(Store(self.root))
        def cancel(name, _context):
            if name == "attempt-publishing": self.assertTrue(other.request_cancel(operation)["accepted"])
        with patch.object(run_preparation, "_checkpoint", side_effect=cancel), self.assertRaises(lifecycle.OperationCancelled):
            self.service.run(operation)
        stamp = game._record(self.store.instances / pid)
        self.assertEqual(set(stamp), {"version", "loader", "loader_version"})
        self.assertEqual(len(self.store.all()), 2)
        self.assertEqual(self.fixture.item(operation)["stage"], "cancelled")

    def test_lost_ack_replays_while_the_first_worker_still_owns_its_mutex(self):
        pid, _ = self.fixture.shared.candidate()
        search = secrets.token_hex(5)
        operation = self.fixture.reserve(existing=pid, search=search)["operationId"]
        held, release, replayed = threading.Event(), threading.Event(), threading.Event()
        outcomes, errors = [], []
        def checkpoint(name, _ident):
            if name == "verified":
                held.set()
                if not release.wait(5): raise AssertionError("Fixture gate was not released")
        def execute():
            try: self.service.run(operation)
            except BaseException as error: errors.append(error)
        def retry():
            try: outcomes.append(self.fixture.reserve(existing=pid, search=search))
            except BaseException as error: errors.append(error)
            finally: replayed.set()
        with patch.object(guest, "_checkpoint", side_effect=checkpoint):
            worker = threading.Thread(target=execute)
            worker.start()
            try:
                self.assertTrue(held.wait(3), "First worker never acquired its durable operation")
                second = threading.Thread(target=retry)
                second.start()
                try:
                    self.assertTrue(replayed.wait(2), "Retry waited for the worker's filesystem mutex")
                    self.assertFalse(release.is_set())
                finally:
                    release.set()
                    second.join(timeout=3)
            finally:
                release.set()
                worker.join(timeout=3)
        self.assertEqual(errors, [])
        self.assertEqual(outcomes, [{"operationId": operation, "replayed": True}])

    def test_replaced_committed_copy_is_not_adopted_as_the_first_preparation_target(self):
        operation = self.fixture.reserve()["operationId"]
        pid = self.fixture.item(operation)["profileId"]
        folder, original = self.store.instances / pid, self.root / "preserved-owned-copy"
        def replace(name, _ident):
            if name == "copy-committed":
                folder.rename(original)
                shutil.copytree(original, folder)
        with patch.object(guest, "_checkpoint", side_effect=replace), \
                patch.object(game, "install", side_effect=AssertionError("Foreign directory cannot authorize preparation")), \
                self.assertRaises(ValueError):
            self.service.run(operation)
        self.assertEqual(set(game._record(folder)), {"version", "loader", "loader_version"})
        self.assertTrue(original.is_dir())
        self.assertFalse(self.fixture.item(operation)["canLaunch"])

    def test_target_replaced_after_outer_binding_cannot_receive_prepared_stamp(self):
        operation = self.fixture.reserve()["operationId"]
        pid = self.fixture.item(operation)["profileId"]
        folder, original = self.store.instances / pid, self.root / "original-before-preparation"
        self.fixture.installer(pid)
        def replace(_pid):
            folder.rename(original)
            shutil.copytree(original, folder)
        with self.assertRaises(ValueError): self.service.run(operation, require_idle=replace)
        self.assertEqual(set(game._record(folder)), {"version", "loader", "loader_version"})
        self.assertTrue(original.is_dir())
        self.assertFalse(self.fixture.item(operation)["canLaunch"])


if __name__ == "__main__":
    unittest.main()
