"""Run association is local, bounded, cancellable, and survives a launcher exit."""

import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from launcher import lifecycle, run_manifest, run_materialize, run_snapshots, sessions


class RunSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.service = run_snapshots.RunSnapshots(self.root)
        self.profile = "b" * 32
        self.run = "a" * 32
        self.identity = {"pid": 12345, "birth": "10000"}
        self.instance = self.root / "instances" / self.profile
        (self.instance / "mods").mkdir(parents=True)
        (self.instance / "mods" / "local.jar").write_bytes(b"self-made mod fixture")
        self.runtime = {"minecraft": "1.21.1", "loader": "fabric", "loaderVersion": "0.16.10",
                        "installedId": "fabric-loader-0.16.10-1.21.1"}
        self.prepared = SimpleNamespace(instance=self.instance, runtime_identity=lambda: dict(self.runtime))

    def active(self, *, run_id=None, identity=None, slot=0, **changes):
        return {"runId": run_id or self.run, "profile": self.profile, "slot": slot,
                "stage": "game", "process": identity or self.identity,
                "processAlive": True, "ownerLive": True, **changes}

    def capture(self, *, run_id=None, slot=0):
        attempt = self.service.capture(run_id or self.run, self.profile, slot, self.prepared)
        self.assertIsNotNone(attempt.captured)
        attempt.recheck()
        self.assertTrue(attempt.checked)
        return attempt

    def bind(self, *, run_id=None, slot=0):
        self.assertTrue(self.service.attach(run_id or self.run, self.profile, slot, self.identity))

    def row(self, active=None, service=None):
        return (service or self.service).state([active or self.active()])["runs"][0]

    def test_capture_is_bound_only_after_recheck_and_process_attachment(self):
        attempt = self.capture()
        self.assertFalse((self.root / "run-snapshots" / "runs").exists())
        self.bind()
        row = self.row()
        self.assertEqual(row["capture"], "captured-before-start")
        self.assertEqual(row["snapshotId"], attempt.captured.snapshot_id)
        self.assertEqual(row["runtime"], self.runtime)
        self.assertEqual(row["fileCount"], 1)
        self.assertEqual(row["byteCount"], len(b"self-made mod fixture"))
        self.assertFalse(row["shareable"])
        self.assertEqual(row["compatibility"], "unconfirmed")
        self.assertEqual(self.service._pending, {})

    def test_reopen_surviving_process_keeps_original_bytes_without_claiming_immutable_game(self):
        attempt = self.capture()
        self.bind()
        entry = attempt.captured.manifest["files"][0]
        original = run_manifest.verified_object(self.root, entry)
        (self.instance / "mods" / "local.jar").write_bytes(b"a later replacement")
        reopened = run_snapshots.RunSnapshots(self.root)
        row = self.row(self.active(ownerLive=False), reopened)
        self.assertEqual(row["snapshotId"], attempt.captured.snapshot_id)
        self.assertEqual(original.read_bytes(), b"self-made mod fixture")
        self.assertFalse(row["shareable"])
        self.assertEqual(reopened.state([])["runs"], [])
        self.assertTrue(original.is_file())  # No lifecycle action performs eager GC.

    def test_capture_and_recheck_failures_allow_play_but_cancellation_does_not(self):
        for error in (OSError("private absolute path"), ValueError("invalid input")):
            with self.subTest(error=type(error).__name__), patch.object(run_manifest, "capture", side_effect=error):
                messages = []
                attempt = self.service.capture(self.run, self.profile, 0, self.prepared, status=messages.append)
                attempt.recheck()
                self.bind()
                self.assertEqual(self.row()["capture"], "unavailable")
                self.assertNotIn(str(error), json.dumps(messages))
        with patch.object(run_manifest, "capture", side_effect=lifecycle.OperationCancelled("closed")):
            with self.assertRaises(lifecycle.OperationCancelled):
                self.service.capture(self.run, self.profile, 0, self.prepared)
        self.service.discard(self.run)
        self.assertEqual(self.service._pending, {})

    def test_changed_source_invalidates_association_and_does_not_raise_from_optional_recheck(self):
        attempt = self.service.capture(self.run, self.profile, 0, self.prepared)
        (self.instance / "mods" / "local.jar").write_bytes(b"changed after capture")
        attempt.recheck()
        self.assertIsNone(attempt.captured)
        self.bind()
        row = self.row()
        self.assertEqual((row["capture"], row["reason"], row["snapshotId"]),
                         ("unavailable", "inputs-changed", None))

    def test_unchecked_attempt_never_becomes_confirmed(self):
        self.service.capture(self.run, self.profile, 0, self.prepared)
        self.bind()
        self.assertEqual(self.row()["reason"], "inputs-not-rechecked")

    def test_cancelled_recheck_blocks_spawn_but_post_spawn_attach_survives_cancel(self):
        attempt = self.capture()
        scope = lifecycle.CancellationScope()
        with lifecycle.bind(scope):
            scope.cancel()
            with self.assertRaises(lifecycle.OperationCancelled):
                attempt.recheck()
            self.bind()  # Already spawned: persist identity without an orphaning exception.
        self.assertEqual(self.row()["capture"], "captured-before-start")

    def test_journal_failure_never_raises_after_process_spawn(self):
        self.capture()
        with patch.object(sessions, "atomic_json", side_effect=PermissionError("no write")):
            self.assertFalse(self.service.attach(self.run, self.profile, 0, self.identity))
        self.assertEqual(self.service._pending, {})
        self.assertEqual(self.row()["reason"], "record-unavailable")

    def test_prism_unknown_identity_and_recycled_pid_cannot_claim_snapshot(self):
        self.capture()
        self.assertTrue(self.service.attach(self.run, self.profile, 0, self.identity, supported=False))
        self.assertEqual(self.row()["reason"], "unsupported-launch-mode")
        self.capture()
        self.bind()
        self.assertEqual(self.row(self.active(identity={"pid": 12345, "birth": "10001"}))["reason"],
                         "run-identity-mismatch")
        self.assertEqual(self.row(self.active(identity={"pid": 12345, "birth": "unknown"}))["reason"],
                         "unverified-process")
        self.assertEqual(self.row(self.active(processAlive=False))["reason"], "unverified-process")
        self.assertEqual(self.row(self.active(profile="c" * 32))["reason"], "run-identity-mismatch")

    def test_state_does_not_create_storage_or_expose_process_or_paths(self):
        empty = self.service.state([self.active(stage="preparing", process=None)])
        self.assertEqual(empty["runs"][0]["capture"], "preparing")
        self.assertFalse((self.root / "run-snapshots").exists())
        self.capture()
        self.bind()
        raw = json.dumps(self.service.state([self.active()]))
        for private in (str(self.root), '"pid"', '"birth"', "12345", '"files"', "local.jar"):
            self.assertNotIn(private, raw)

    def test_execution_scope_is_independent_of_optional_mod_capture(self):
        execution = {"status": "isolated", "scope": "classpath", "revisionId": "d" * 64,
                     "fileCount": 4, "byteCount": 8192}
        row = self.row(self.active(execution=execution, ownerLive=False))
        self.assertEqual(row["capture"], "unavailable")
        self.assertEqual(row["execution"], execution)
        self.assertIsNot(row["execution"], execution)
        row["execution"]["status"] = "unconfirmed"
        self.assertEqual(execution["status"], "isolated")
        raw = json.dumps(self.service.state([self.active(execution=execution)]))
        for private in (str(self.root), '"pid"', '"birth"', "12345", '"files"'):
            self.assertNotIn(private, raw)

    def test_reviewed_runtime_scope_survives_projection_without_claiming_mod_compatibility(self):
        execution = {"status": "isolated", "scope": "classpath-java", "revisionId": "d" * 64,
                     "fileCount": 406, "byteCount": 100497036}
        row = self.row(self.active(execution=execution, ownerLive=False))
        self.assertEqual(row["execution"], execution)
        self.assertEqual(row["capture"], "unavailable")
        self.assertFalse(row["shareable"])
        self.assertEqual(row["compatibility"], "unconfirmed")
        self.assertIsNot(row["execution"], execution)

    def test_reviewed_private_mod_scope_does_not_claim_configs_world_or_shareability(self):
        execution = {"status": "isolated", "scope": "classpath-java-mods", "revisionId": "d" * 64,
                     "fileCount": 409, "byteCount": 100499036}
        row = self.row(self.active(execution=execution, ownerLive=False))
        self.assertEqual(row["execution"], execution)
        self.assertEqual(row["capture"], "unavailable")
        self.assertEqual(row["compatibility"], "unconfirmed")
        self.assertFalse(row["shareable"])
        self.assertNotIn("configs", row["execution"])
        self.assertNotIn("world", row["execution"])
        self.assertIsNot(row["execution"], execution)

    def test_execution_scope_requires_known_live_game_identity(self):
        execution = {"status": "isolated", "scope": "classpath", "revisionId": "d" * 64,
                     "fileCount": 4, "byteCount": 8192}
        cases = (self.active(), self.active(stage="preparing", execution=execution),
                 self.active(identity={"pid": 12345, "birth": "unknown"}, execution=execution),
                 self.active(processAlive=False, execution=execution))
        for active in cases:
            with self.subTest(active=active):
                self.assertEqual(self.row(active)["execution"], {"status": "unconfirmed"})

    def test_execution_scope_rejects_bad_metadata_and_never_passes_private_fields(self):
        execution = {"status": "isolated", "scope": "classpath", "revisionId": "d" * 64,
                     "fileCount": 4, "byteCount": 8192}
        invalid = [None, [], "isolated", {}, {"status": "isolated"},
                   {**execution, "path": "C:/private/library.jar"},
                   {**execution, "status": "complete"}, {**execution, "scope": "whole-game"},
                   {**execution, "revisionId": "D" * 64}, {**execution, "revisionId": "../private"},
                   *({**execution, "fileCount": value} for value in (True, 0, -1, 4097, "4")),
                   *({**execution, "byteCount": value} for value in (True, -1, 8 * 1024**3 + 1, "8192"))]
        for value in invalid:
            with self.subTest(value=value):
                row = self.row(self.active(execution=value))
                self.assertEqual(row["execution"], {"status": "unconfirmed"})
                self.assertNotIn("private", json.dumps(row))

    def test_two_runs_compare_captured_bytes_and_reject_nonlive_or_bad_identifiers(self):
        self.capture()
        self.bind()
        other = "d" * 32
        self.capture(run_id=other, slot=1)
        self.bind(run_id=other, slot=1)
        active = [self.active(), self.active(run_id=other, slot=1)]
        with patch.object(sessions, "process_identity", return_value=self.identity):
            result = self.service.compare(self.run, other, active)
        self.assertEqual(result["compositionMatch"], "exact")
        self.assertEqual(result["compatibility"], "unconfirmed")
        self.assertFalse(result["shareable"])
        for run_id in ("../accounts.json", "", None, other + "/x"):
            with self.subTest(run_id=run_id), self.assertRaises(ValueError):
                self.service.compare(run_id, other, active)
        with self.assertRaises(ValueError):
            self.service.compare(self.run, other, active[:1])
        with patch.object(sessions, "process_identity", return_value={"pid": 12345, "birth": "10001"}), \
                self.assertRaises(ValueError):
            self.service.compare(self.run, other, active)

    def test_process_ending_during_manifest_read_invalidates_compare(self):
        self.capture()
        self.bind()
        with patch.object(sessions, "process_identity", side_effect=[self.identity, self.identity, None]), \
                self.assertRaisesRegex(ValueError, "завершился"):
            self.service.compare(self.run, self.run, [self.active()])

    def test_copy_selection_returns_saved_detached_inputs_without_reopening_source(self):
        attempt = self.capture()
        self.bind()
        snapshot_id = attempt.captured.snapshot_id
        (self.instance / "mods" / "local.jar").unlink()
        reopened = run_snapshots.RunSnapshots(self.root)
        with patch.object(sessions, "process_identity", return_value=self.identity) as identify:
            selected = reopened.resolve_for_copy(self.run, snapshot_id, [self.active(ownerLive=False)])
        self.assertEqual(identify.call_count, 2)
        self.assertEqual(selected, attempt.captured.manifest)
        self.assertFalse(selected["shareable"])
        self.assertFalse(selected["coverage"]["complete"])
        selected["runtime"]["loaderVersion"] = "0.17.0"
        self.assertEqual(run_manifest.read_manifest(self.root, snapshot_id)["runtime"], self.runtime)

    def test_copy_selection_rejects_bad_or_stale_identifiers_before_manifest_read(self):
        attempt = self.capture()
        self.bind()
        snapshot_id = attempt.captured.snapshot_id
        with patch.object(run_manifest, "read_manifest", side_effect=AssertionError("Unselected manifest read")):
            for run_id in ("../accounts.json", "", None, True, {}, self.run.upper(), self.run + "/x"):
                with self.subTest(run_id=run_id), self.assertRaises(ValueError):
                    self.service.resolve_for_copy(run_id, snapshot_id, [self.active()])
            for expected in ("../accounts.json", "", None, True, {}, snapshot_id.upper(), "a" * 63):
                with self.subTest(snapshot=expected), self.assertRaises(ValueError):
                    self.service.resolve_for_copy(self.run, expected, [self.active()])
            with patch.object(sessions, "process_identity", return_value=self.identity), \
                    self.assertRaisesRegex(ValueError, "снимок запуска изменился"):
                self.service.resolve_for_copy(self.run, "0" * 64, [self.active()])

    def test_copy_selection_rejects_missing_duplicate_or_mismatched_live_run(self):
        attempt = self.capture()
        self.bind()
        snapshot_id = attempt.captured.snapshot_id
        invalid_rows = [
            [], [self.active(), self.active()], [self.active(stage="preparing")],
            [self.active(processAlive=False)], [self.active(profile="c" * 32)],
            [self.active(slot=1)], [self.active(identity={"pid": 12345, "birth": "unknown"})],
            [self.active(identity={"pid": 12345, "birth": "10001"})],
            [self.active(profile="../other")], [self.active(slot=True)],
            [{"runId": self.run}],
        ]
        with patch.object(run_manifest, "read_manifest", side_effect=AssertionError("Unconfirmed manifest read")):
            for active in invalid_rows:
                with self.subTest(active=active), self.assertRaises(ValueError):
                    self.service.resolve_for_copy(self.run, snapshot_id, active)
            for identity in (None, {"pid": 12345, "birth": "10001"}):
                with self.subTest(actual=identity), \
                        patch.object(sessions, "process_identity", return_value=identity), \
                        self.assertRaises(ValueError):
                    self.service.resolve_for_copy(self.run, snapshot_id, [self.active()])

    def test_copy_selection_rechecks_process_after_manifest_read(self):
        attempt = self.capture()
        self.bind()
        for identity in (None, {"pid": 12345, "birth": "10001"}):
            with self.subTest(actual=identity), \
                    patch.object(sessions, "process_identity", side_effect=[self.identity, identity]), \
                    self.assertRaisesRegex(ValueError, "во время выбора снимка"):
                self.service.resolve_for_copy(self.run, attempt.captured.snapshot_id, [self.active()])

    def test_copy_selection_checks_journal_summary_against_canonical_manifest(self):
        attempt = self.capture()
        self.bind()
        path = self.root / "run-snapshots" / "runs" / (self.run + ".json")
        original = json.loads(path.read_bytes())
        changes = [
            {"fileCount": original["fileCount"] + 1},
            {"byteCount": original["byteCount"] + 1},
            {"runtime": {**original["runtime"], "loaderVersion": "0.17.0"}},
        ]
        for fields in changes:
            sessions.atomic_json(path, {**original, **fields})
            with self.subTest(fields=fields), \
                    patch.object(sessions, "process_identity", return_value=self.identity), \
                    self.assertRaisesRegex(ValueError, "не соответствует сохранённому снимку"):
                self.service.resolve_for_copy(self.run, attempt.captured.snapshot_id, [self.active()])

    def test_copy_state_is_advisory_and_selection_rereads_a_cached_manifest(self):
        attempt = self.capture()
        self.bind()
        snapshot_id = attempt.captured.snapshot_id
        manifest_path = self.root / "run-snapshots" / "manifests" / (snapshot_id + ".json")
        state = self.service.state([self.active()])
        self.assertEqual(state["phase"], "M1a")
        self.assertEqual(state["preparation"], "local-copy-v1")
        self.assertEqual(state["runs"][0]["copy"], {"available": True, "reason": None})
        manifest_path.write_bytes(b"{broken manifest}")
        self.assertTrue(self.row()["copy"]["available"])
        with patch.object(sessions, "process_identity", return_value=self.identity), \
                self.assertRaisesRegex(ValueError, "Сохранённый снимок недоступен"):
            self.service.resolve_for_copy(self.run, snapshot_id, [self.active()])

    def test_copy_state_never_hashes_objects_and_caches_only_small_capabilities(self):
        self.capture()
        self.bind()
        read_manifest = run_manifest.read_manifest
        with patch.object(run_manifest, "read_manifest", wraps=read_manifest) as read, \
                patch.object(run_manifest, "verified_object", side_effect=AssertionError("State must not hash JARs")), \
                patch.object(run_manifest, "_verify", side_effect=AssertionError("State must not verify objects")):
            first = self.row()
            first["copy"]["available"] = False
            second = self.row()
        self.assertTrue(second["copy"]["available"])
        self.assertEqual(read.call_count, 1)
        self.assertEqual(list(self.service._copy_capabilities.values()), [{"available": True, "reason": None}])

    def test_copy_capability_cache_is_bounded_and_eviction_rereads_metadata(self):
        snapshots = []
        with patch.object(run_snapshots, "_MAX_CAPABILITIES", 2):
            for index in range(3):
                (self.instance / "mods" / "local.jar").write_bytes(str(index).encode())
                attempt = self.capture()
                self.bind()
                snapshots.append((attempt.captured.snapshot_id, self.row()))
        self.assertEqual(len(self.service._copy_capabilities), 2)
        self.assertNotIn(snapshots[0][0], self.service._copy_capabilities)
        with patch.object(run_manifest, "read_manifest", wraps=run_manifest.read_manifest) as read:
            capability = self.service._copy_state(snapshots[0][1])
        self.assertTrue(capability["available"])
        read.assert_called_once_with(self.root, snapshots[0][0])

    def test_copy_capability_reports_incomplete_inputs_and_missing_pin(self):
        for issue in ("missing-loader-version", "incomplete-inputs"):
            with self.subTest(issue=issue):
                if issue == "missing-loader-version":
                    self.runtime["loaderVersion"] = None
                else:
                    self.runtime["loaderVersion"] = "0.16.10"
                    (self.instance / "mods" / "nested").mkdir()
                attempt = self.capture()
                self.bind()
                self.assertEqual(self.row()["copy"], {"available": False, "reason": issue})
                with patch.object(sessions, "process_identity", return_value=self.identity), \
                        self.assertRaisesRegex(ValueError, "нельзя использовать"):
                    self.service.resolve_for_copy(self.run, attempt.captured.snapshot_id, [self.active()])

    def test_unavailable_copy_state_does_not_expose_manifest_failure_or_create_storage(self):
        self.assertEqual(self.row()["copy"], {"available": False, "reason": "snapshot-unavailable"})
        self.assertFalse((self.root / "run-snapshots").exists())
        self.capture()
        self.bind()
        with patch.object(run_manifest, "read_manifest", side_effect=OSError("private filesystem detail")):
            row = self.row()
        self.assertEqual(row["copy"], {"available": False, "reason": "snapshot-unavailable"})
        self.assertNotIn("private", json.dumps(row))

    def test_copy_selection_cancellation_propagates_without_reading_the_source(self):
        attempt = self.capture()
        self.bind()
        with patch.object(sessions, "process_identity", return_value=self.identity), \
                patch.object(run_manifest, "read_manifest", side_effect=lifecycle.OperationCancelled("closed")), \
                self.assertRaises(lifecycle.OperationCancelled):
            self.service.resolve_for_copy(self.run, attempt.captured.snapshot_id, [self.active()])

    def test_copy_selection_does_not_reuse_cached_capability_as_authority(self):
        attempt = self.capture()
        self.bind()
        self.assertTrue(self.row()["copy"]["available"])
        with patch.object(sessions, "process_identity", return_value=self.identity), \
                patch.object(run_materialize, "capability", return_value={"supported": False, "reason": "unsupported-policy"}), \
                self.assertRaisesRegex(ValueError, "нельзя использовать"):
            self.service.resolve_for_copy(self.run, attempt.captured.snapshot_id, [self.active()])

    def test_corrupt_oversized_duplicate_or_linked_record_is_unavailable(self):
        self.capture()
        self.bind()
        record = self.root / "run-snapshots" / "runs" / (self.run + ".json")
        original = record.read_bytes()
        for raw in (b"{bad", b" " * (run_snapshots._MAX_RECORD + 1), b'{"format":1,"format":2}',
                    original.replace(b'"slot":0', b'"slot":true')):
            with self.subTest(raw=raw[:30]):
                record.write_bytes(raw)
                self.assertEqual(self.row()["reason"], "record-unavailable")
        record.write_bytes(original)
        alias = self.root / "alias.json"
        try:
            os.link(record, alias)
        except OSError as error:
            self.skipTest("Hardlinks unavailable: " + str(error))
        self.assertEqual(self.row()["reason"], "record-unavailable")
        self.assertFalse(self.service.attach(self.run, self.profile, 0, self.identity))
        self.assertEqual(alias.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
