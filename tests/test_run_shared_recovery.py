"""Common-file copies recover real process exits with atomic selection ownership."""

from __future__ import annotations

import json
from pathlib import Path
import secrets
import unittest
from unittest.mock import patch

from launcher import run_catalog_sources, run_copy_recovery as recovery, run_manifest, run_shared_inputs as shared
from launcher.store import Store
from test_run_copy_recovery import crash_copy, EXIT_CODE
from test_run_shared_integration import SharedCaptureFixture


RAW = b"balance = 17\n# explicitly selected common file\n" * 256


class SharedCopyRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.fixture = SharedCaptureFixture(self, projected=False, payloads={"config/example.toml": RAW})
        self.root, self.store = self.fixture.root, self.fixture.store
        attempt = self.fixture.capture()
        self.assertIsNotNone(attempt.captured)
        attempt.recheck()
        self.snapshot = attempt.captured
        self.entry = next(row for row in self.snapshot.manifest["files"] if row["path"] == "config/example.toml")
        self.before_profiles = self.store.all()

    def crash(self, boundary, *, copy_id=None, action="create"):
        copy_id = copy_id or secrets.token_hex(16)
        result = crash_copy(self.root, self.snapshot.snapshot_id, copy_id, boundary, action=action)
        self.assertEqual(result.returncode, EXIT_CODE, result.stderr.decode("utf-8", errors="replace"))
        self.store = Store(self.root)
        return copy_id, self.store.instances / copy_id

    def assert_unpublished(self, copy_id):
        self.assertEqual(self.store.all(), self.before_profiles)
        self.assertEqual(self.store.get("active"), self.fixture.profile)
        self.assertEqual(self.store.get("runSharedInputs:" + copy_id, "ABSENT"), "ABSENT")

    def test_before_commit_exit_rolls_back_profile_and_choices_then_resume_inherits_retained_manifest(self):
        copy_id, folder = self.crash("before-commit")
        self.assert_unpublished(copy_id)
        self.assertEqual((folder / self.entry["path"]).read_bytes(), RAW)
        self.fixture.select([])
        result = recovery.SnapshotCopies(self.store).resume(copy_id)
        self.assertEqual(result["id"], copy_id)
        self.assertEqual(shared.selected(Store(self.root), copy_id), ("config/example.toml",))
        self.assertEqual(shared.selected(self.store, self.fixture.profile), ())
        self.assertEqual(len(self.store.all()), len(self.before_profiles) + 1)
        self.assertEqual(recovery.SnapshotCopies(self.store).state()["items"], [])

    def test_exit_after_commit_replays_one_profile_with_its_choices(self):
        copy_id, folder = self.crash("committed")
        self.assertEqual(shared.selected(self.store, copy_id), ("config/example.toml",))
        before = self.store.all()
        result = recovery.SnapshotCopies(Store(self.root)).resume(copy_id)
        self.assertEqual(result["id"], copy_id)
        self.assertEqual(self.store.all(), before)
        self.assertEqual((folder / self.entry["path"]).read_bytes(), RAW)
        self.assertEqual(shared.selected(Store(self.root), copy_id), ("config/example.toml",))

    def test_complete_owned_raw_file_resumes_after_all_original_sources_disappear(self):
        copy_id, folder = self.crash("file-copied")
        self.assert_unpublished(copy_id)
        self.assertEqual((folder / self.entry["path"]).read_bytes(), RAW)
        cached = run_manifest.verified_object(self.root, self.entry)
        cached.unlink()
        (self.fixture.folder / self.entry["path"]).unlink()
        def no_donors(_profile):
            raise AssertionError("A complete owned raw output should not need donor discovery")
        with patch.object(run_catalog_sources, "_open", side_effect=AssertionError("No network on complete-output recovery")):
            result = recovery.SnapshotCopies(self.store, busy=no_donors).resume(copy_id)
        self.assertEqual(result["inputSources"]["existingFiles"], 1)
        self.assertEqual(result["inputSources"]["cacheFiles"], 1)
        self.assertEqual((folder / self.entry["path"]).read_bytes(), RAW)
        self.assertEqual(shared.selected(self.store, copy_id), (self.entry["path"],))
        self.assertFalse(cached.exists())

    def test_partial_owned_raw_file_restarts_from_verified_snapshot_without_editing_source(self):
        copy_id, folder = self.crash("partial-payload")
        self.assert_unpublished(copy_id)
        target = folder / self.entry["path"]
        self.assertEqual(target.read_bytes(), RAW[:113])
        source = self.fixture.folder / self.entry["path"]
        source.write_bytes(b"later personal change")
        result = recovery.SnapshotCopies(self.store).resume(copy_id)
        self.assertEqual(result["id"], copy_id)
        self.assertEqual(target.read_bytes(), RAW)
        self.assertEqual(source.read_bytes(), b"later personal change")
        self.assertEqual(shared.selected(self.store, copy_id), (self.entry["path"],))

    def test_modified_owned_partial_is_preserved_and_never_publishes_choices(self):
        copy_id, folder = self.crash("partial-payload")
        target = folder / self.entry["path"]
        changed = b"Z" + target.read_bytes()[1:]
        target.write_bytes(changed)
        with self.assertRaises((ValueError, OSError)):
            recovery.SnapshotCopies(self.store).resume(copy_id)
        self.assert_unpublished(copy_id)
        self.assertEqual(target.read_bytes(), changed)
        self.assertEqual((self.fixture.folder / self.entry["path"]).read_bytes(), RAW)

    def test_discard_with_missing_cas_does_not_search_shared_donors_to_authorize_delete(self):
        copy_id, folder = self.crash("partial-payload")
        target = folder / self.entry["path"]
        before = target.read_bytes()
        run_manifest.verified_object(self.root, self.entry).unlink()
        source = self.fixture.folder / self.entry["path"]
        read = run_manifest._read_file
        def checked(path, **kwargs):
            self.assertNotEqual(Path(path), source, "Cleanup inspected a donor to authorize removal")
            return read(path, **kwargs)
        def no_donors(_profile):
            raise AssertionError("Cleanup cannot enumerate donor profiles")
        with patch.object(run_manifest, "_read_file", side_effect=checked), \
                patch.object(run_catalog_sources, "_open", side_effect=AssertionError("Cleanup cannot connect")):
            result = recovery.SnapshotCopies(self.store, busy=no_donors).discard(copy_id)
        self.assertTrue(result["cancelled"])
        self.assertTrue(result["retained"])
        self.assert_unpublished(copy_id)
        self.assertEqual(target.read_bytes(), before)
        self.assertEqual(source.read_bytes(), RAW)

    def test_cancel_before_commit_never_leaves_selection_for_an_unpublished_profile(self):
        copy_id, folder = self.crash("verified")
        self.assert_unpublished(copy_id)
        result = recovery.SnapshotCopies(self.store).discard(copy_id)
        self.assertTrue(result["cancelled"])
        self.assertFalse(folder.exists())
        self.assert_unpublished(copy_id)
        self.assertEqual(shared.selected(self.store, self.fixture.profile), ("config/example.toml",))


if __name__ == "__main__":
    unittest.main()
