"""Run association is local, bounded, cancellable, and survives a launcher exit."""

import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from launcher import lifecycle, run_manifest, run_snapshots, sessions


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
