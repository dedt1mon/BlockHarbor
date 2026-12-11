"""Explicit global ZIPs survive capture, bounded reuse and guarded preparation."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import secrets
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

from launcher import execution_configs as configs, game, run_candidates, run_compare
from launcher import run_catalog_sources, run_copy_recovery, run_datapack_inputs as packs
from launcher import run_manifest, run_materialize, run_preparation, run_shared_inputs as shared
from launcher.store import Store
from test_run_copy_recovery import crash_copy, EXIT_CODE
from test_run_preparation import FixtureInstaller, replace_with_backup_fixture
from test_run_shared_integration import SharedCaptureFixture, RUNTIME
import test_run_guest_launch as guest_launch


ROOT_PACK = "datapacks/root.zip"
PAXI_PACK = "config/paxi/datapacks/paxi.zip"
RAW_PATH = "scripts/shared.zs"
LARGE_SIZE = 4 * 1024**2 + 257


def pack_bytes(label="root", *, size=1024):
    """An owned pack with a valid metadata root and harmless comment function."""
    output = io.BytesIO()
    line = ("# owned fixture " + label + "\n").encode()
    body = (line * (size // len(line) + 1))[:size]
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, data in (("pack.mcmeta", json.dumps({"pack": {"pack_format": 48,
                            "description": "Owned selected ZIP fixture " + label}}).encode()),
                           ("data/fixture/function/test.mcfunction", body)):
            info = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            archive.writestr(info, data)
    return output.getvalue()


class DatapackCaptureFixture(SharedCaptureFixture):
    def __init__(self, test, *, payloads=None, projected=True):
        if payloads is None:
            payloads = {ROOT_PACK: pack_bytes("root"), PAXI_PACK: pack_bytes("paxi"),
                        RAW_PATH: b'print("selected raw companion");\n'}
        super().__init__(test, payloads=payloads, projected=projected)

    def capture(self, *, instance=None):
        prepared = self.prepared if instance is None else SimpleNamespace(
            instance=instance, runtime_identity=lambda: dict(RUNTIME))
        return self.snapshots.capture(self.run, self.profile, 0, prepared,
                                      **shared.capture_options(self.store, self.profile))


class DatapackCompositionIntegrationTests(unittest.TestCase):
    def setUp(self):
        for target in ("socket.create_connection", "socket.socket.connect"):
            self.enterContext(patch(target, side_effect=AssertionError("No network in selected datapack fixtures")))
        self.use_fixture()

    def use_fixture(self, **kwargs):
        self.fixture = DatapackCaptureFixture(self, **kwargs)
        self.root, self.store = self.fixture.root, self.fixture.store
        self.profile, self.folder = self.fixture.profile, self.fixture.folder

    def capture(self):
        attempt = self.fixture.capture()
        self.assertIsNotNone(attempt.captured, attempt.reason)
        attempt.recheck()
        self.assertTrue(attempt.checked)
        return attempt.captured

    def rows(self, manifest):
        report = run_candidates.find(self.store, manifest, busy=lambda _pid: False)
        return {row["profileId"]: row for row in report["rows"]}

    def copy(self, captured, **kwargs):
        return run_materialize.create_profile(self.store, captured.snapshot_id,
            name="Независимая копия с датапаком", select_on_commit=False, **kwargs)

    def test_large_selected_zip_is_retained_copied_independently_and_recaptured_exactly(self):
        self.use_fixture(payloads={ROOT_PACK: pack_bytes(size=LARGE_SIZE),
                                  PAXI_PACK: pack_bytes("paxi"), RAW_PATH: b"selected raw script\n"})
        captured = self.capture()
        self.assertEqual(captured.manifest["policy"], packs.PROJECTED_POLICY)
        entries = {entry["path"]: entry for entry in captured.manifest["files"]}
        self.assertGreater(entries[ROOT_PACK]["size"], shared.MAX_FILE_BYTES)
        self.assertEqual(entries[ROOT_PACK]["kind"], "datapack")
        self.assertEqual(entries[PAXI_PACK]["kind"], "config", "Legacy Paxi path classification must stay readable")
        self.assertEqual(shared.manifest_datapack_paths(captured.manifest), tuple(sorted((ROOT_PACK, PAXI_PACK))))
        self.assertEqual(shared.manifest_paths(captured.manifest), tuple(sorted(self.fixture.payloads)))
        self.fixture.select([])
        result = self.copy(captured)
        folder = self.store.folder(result["id"])
        for relative, data in self.fixture.payloads.items():
            copied, original = folder / relative, self.folder / relative
            self.assertEqual(copied.read_bytes(), data)
            self.assertEqual(copied.stat().st_nlink, 1)
            self.assertFalse(os.path.samestat(copied.stat(), original.stat()))
        self.assertFalse((folder / "saves").exists())
        self.assertFalse((folder / "config/personal-client.toml").exists())
        self.assertEqual(shared.selected(self.store, self.profile), ())
        self.assertEqual(self.store.get("active"), self.profile)
        recaptured = run_manifest.capture(self.root, folder, RUNTIME,
            configuration=configs.select(folder, RUNTIME), **shared.capture_options(self.store, result["id"]))
        self.assertEqual(recaptured.snapshot_id, captured.snapshot_id)
        compared = run_compare.compare(captured.manifest, recaptured.manifest)
        self.assertEqual(compared["compositionMatch"], "exact")
        self.assertEqual(compared["compatibility"], "unconfirmed")
        self.assertFalse(compared["shareable"])
        self.assertEqual(captured.manifest["coverage"]["world"], "not-captured")
        self.assertFalse(captured.manifest["coverage"]["complete"])

    def test_candidate_streams_large_zip_and_preserves_the_separate_raw_budget(self):
        self.use_fixture(payloads={ROOT_PACK: pack_bytes(size=LARGE_SIZE), RAW_PATH: b"raw\n"})
        captured = self.capture()
        profile, folder = self.fixture.candidate(selected=list(self.fixture.payloads))
        pack_path = folder / ROOT_PACK
        original_read = run_manifest._read_file
        reads = []
        def read(path, **kwargs):
            if Path(path) == pack_path:
                self.assertIsNone(kwargs.get("output"), "A large pack body was retained by comparison")
                reads.append(kwargs["maximum"])
            return original_read(path, **kwargs)
        with patch.object(shared, "MAX_TOTAL_BYTES", len(self.fixture.payloads[RAW_PATH]) + 1), \
                patch.object(run_manifest, "_read_file", side_effect=read):
            row = self.rows(captured.manifest)[profile]
        self.assertEqual(row["compositionMatch"], "exact", row)
        self.assertEqual(len(reads), 2, "The selected pack needs one streamed observation and one fresh recheck")
        self.assertTrue(all(value == len(self.fixture.payloads[ROOT_PACK]) for value in reads))

    def test_nonprojected_pack_policy_compares_exactly_without_claiming_world_coverage(self):
        self.use_fixture(projected=False, payloads={ROOT_PACK: pack_bytes()})
        captured = self.capture()
        self.assertEqual(captured.manifest["policy"], packs.POLICY)
        compared = run_compare.compare(captured.manifest, captured.manifest)
        self.assertEqual(compared["compositionMatch"], "exact", compared)
        self.assertEqual(compared["reasons"], [])
        self.assertEqual(compared["compatibility"], "unconfirmed")
        self.assertFalse(compared["shareable"])
        self.assertEqual(captured.manifest["coverage"]["world"], "not-captured")
        self.assertFalse(captured.manifest["coverage"]["complete"])

    def test_candidate_reports_missing_changed_and_additional_selected_packs(self):
        captured = self.capture()
        profile, folder = self.fixture.candidate()
        extra = "datapacks/extra.zip"
        self.fixture.put(folder, extra, pack_bytes("extra"))
        shared.save(self.store, profile, [*self.fixture.payloads, extra], shared.describe(self.store, profile)["revision"])
        (folder / ROOT_PACK).unlink()
        changed = folder / PAXI_PACK
        info = changed.stat()
        replacement = pack_bytes("Paxi")
        self.assertEqual(len(replacement), info.st_size)
        changed.write_bytes(replacement)
        os.utime(changed, ns=(info.st_atime_ns, info.st_mtime_ns))
        row = self.rows(captured.manifest)[profile]
        self.assertEqual(row["compositionMatch"], "different", row)
        self.assertEqual(row["differences"], {"missing": [ROOT_PACK], "changed": [PAXI_PACK], "extra": [extra]})

    def test_same_size_pack_change_during_candidate_read_makes_result_unavailable(self):
        captured = self.capture()
        profile, folder = self.fixture.candidate()
        target = folder / ROOT_PACK
        before, original_read = target.stat(), run_manifest._read_file
        changed = False
        def read(path, **kwargs):
            nonlocal changed
            result = original_read(path, **kwargs)
            if Path(path) == target and not changed:
                changed = True
                replacement = pack_bytes("Root")
                self.assertEqual(len(replacement), before.st_size)
                target.write_bytes(replacement)
                os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
            return result
        with patch.object(run_manifest, "_read_file", side_effect=read):
            row = self.rows(captured.manifest)[profile]
        self.assertTrue(changed)
        self.assertEqual(row["compositionMatch"], "unavailable", row)

    def test_pack_appearing_after_absence_cannot_be_accepted_from_stale_candidate_inventory(self):
        captured = self.capture()
        profile, folder = self.fixture.candidate()
        target = folder / ROOT_PACK
        target.unlink()
        original_read = run_candidates._read_stream_bound
        changed = False
        def read(root, path, maximum, budget):
            nonlocal changed
            binding = original_read(root, path, maximum, budget)
            if path == target and not changed:
                self.assertIsNone(binding.size)
                changed = True
                target.write_bytes(self.fixture.payloads[ROOT_PACK])
            return binding
        with patch.object(run_candidates, "_read_stream_bound", side_effect=read):
            row = self.rows(captured.manifest)[profile]
        self.assertTrue(changed)
        self.assertEqual(row["compositionMatch"], "unavailable", row)

    def test_streamed_growth_cannot_consume_more_than_the_reserved_initial_size(self):
        path = self.folder / ROOT_PACK
        size = path.stat().st_size
        original_read = run_manifest._read_file
        calls = []
        def grow(file, **kwargs):
            if Path(file) == path:
                calls.append(kwargs["maximum"])
                self.assertEqual(kwargs["maximum"], size)
                with path.open("ab") as output:
                    output.write(b"unexpected appended bytes")
            return original_read(file, **kwargs)
        budget = run_candidates._Budget()
        with patch.object(run_manifest, "_read_file", side_effect=grow), self.assertRaises(ValueError):
            run_candidates._read_stream_bound(self.root, path, packs.MAX_FILE_BYTES, budget)
        self.assertEqual(calls, [size])
        self.assertEqual(budget.size, size * (2 if run_manifest._WINDOWS else 1))

    def test_candidate_checks_remaining_pack_aggregate_before_reading_next_body(self):
        self.use_fixture(payloads={ROOT_PACK: pack_bytes("root"), PAXI_PACK: pack_bytes("paxi"),
                                  "datapacks/third.zip": pack_bytes("third")})
        captured = self.capture()
        profile, folder = self.fixture.candidate(selected=list(self.fixture.payloads))
        selected_limit = sum(map(len, self.fixture.payloads.values())) + 1
        paths = {folder / relative for relative in self.fixture.payloads}
        for path in paths:
            path.write_bytes(b"G" * selected_limit)
        original_read = run_manifest._read_file
        successful, calls = 0, []
        def read(path, **kwargs):
            nonlocal successful
            if Path(path) not in paths:
                return original_read(path, **kwargs)
            calls.append(kwargs["maximum"])
            self.assertLessEqual(kwargs["maximum"], 2 * selected_limit - successful)
            result = original_read(path, **kwargs)
            successful += result["size"]
            return result
        with patch.object(packs, "MAX_TOTAL_BYTES", selected_limit), \
                patch.object(run_manifest, "_read_file", side_effect=read):
            row = self.rows(captured.manifest)[profile]
        self.assertTrue(calls)
        self.assertLessEqual(successful, 2 * selected_limit)
        self.assertNotEqual(row["compositionMatch"], "exact", row)

    def test_legacy_paxi_selection_keeps_raw_limits_until_explicit_save(self):
        self.store.set(self.fixture.key, json.dumps({"format": "BlockHarborSharedInputSelection/1", "paths": [PAXI_PACK]}))
        options = shared.capture_options(self.store, self.profile)
        self.assertEqual(options, {"shared_paths": (PAXI_PACK,), "datapack_paths": ()})
        before = self.capture()
        self.assertEqual(before.manifest["policy"], shared.PROJECTED_POLICY)
        self.assertEqual(shared.manifest_datapack_paths(before.manifest), ())
        self.assertEqual(run_manifest.read_manifest(self.root, before.snapshot_id), before.manifest)
        self.fixture.write(PAXI_PACK, pack_bytes("paxi", size=LARGE_SIZE))
        with self.assertRaises(ValueError):
            self.fixture.capture()
        self.fixture.select([PAXI_PACK])
        after = self.capture()
        self.assertEqual(after.manifest["policy"], packs.PROJECTED_POLICY)
        self.assertEqual(shared.manifest_datapack_paths(after.manifest), (PAXI_PACK,))
        self.assertEqual(run_manifest.read_manifest(self.root, before.snapshot_id), before.manifest)

    def test_missing_large_pack_reuses_only_exact_local_path_without_catalog(self):
        self.use_fixture(payloads={ROOT_PACK: pack_bytes(size=LARGE_SIZE)})
        captured = self.capture()
        profile, donor = self.fixture.candidate()
        entry = next(row for row in captured.manifest["files"] if row["path"] == ROOT_PACK)
        cached = run_manifest.verified_object(self.root, entry)
        cached.unlink()
        (self.folder / ROOT_PACK).unlink()
        original = (donor / ROOT_PACK).read_bytes()
        with patch.object(run_catalog_sources, "_open", side_effect=AssertionError("No catalogue for selected pack bytes")) as opened:
            result = self.copy(captured, allow_catalog=True)
        opened.assert_not_called()
        self.assertEqual(result["inputSources"]["localFiles"], 1)
        self.assertEqual(result["inputSources"]["catalogFiles"], 0)
        self.assertEqual((self.store.folder(result["id"]) / ROOT_PACK).read_bytes(), original)
        self.assertEqual((donor / ROOT_PACK).read_bytes(), original)
        self.assertFalse(cached.exists())
        self.assertEqual(shared.selected(self.store, profile), ())

    def test_equal_pack_bytes_at_an_unselected_path_never_authorize_reuse(self):
        captured = self.capture()
        entry = next(row for row in captured.manifest["files"] if row["path"] == ROOT_PACK)
        run_manifest.verified_object(self.root, entry).unlink()
        renamed = self.folder / "datapacks/not-selected.zip"
        (self.folder / ROOT_PACK).rename(renamed)
        profiles = self.store.all()
        with patch.object(run_catalog_sources, "_open", side_effect=AssertionError("No catalogue fallback for packs")) as opened:
            with self.assertRaises((ValueError, OSError)):
                self.copy(captured, allow_catalog=True)
        opened.assert_not_called()
        self.assertEqual(self.store.all(), profiles)
        self.assertEqual(renamed.read_bytes(), self.fixture.payloads[ROOT_PACK])

    def prepare_copy(self):
        captured = self.capture()
        copied = self.copy(captured)
        folder = self.store.folder(copied["id"])
        self.enterContext(patch.object(run_preparation, "_windows_x64", return_value=True))
        if sys.platform != "win32":
            self.enterContext(patch.object(run_preparation, "_replace_stamp_with_backup", side_effect=replace_with_backup_fixture))
        installer = FixtureInstaller(self, SimpleNamespace(root=self.root, folder=folder)).activate()
        return captured, copied["id"], folder, installer

    def test_real_preparation_path_streams_large_zip_and_preserves_selected_bytes(self):
        self.use_fixture(payloads={ROOT_PACK: pack_bytes(size=LARGE_SIZE), RAW_PATH: b"raw companion\n"})
        captured, profile, folder, installer = self.prepare_copy()
        original_read = run_manifest._read_file
        reads = []
        def read(path, **kwargs):
            if Path(path) == folder / ROOT_PACK:
                self.assertIsNone(kwargs.get("output"), "Preparation buffered a selected ZIP body")
                reads.append(kwargs["maximum"])
            return original_read(path, **kwargs)
        with patch.object(run_manifest, "_read_file", side_effect=read):
            result = run_preparation.SnapshotPreparation(self.store).prepare(profile, captured.snapshot_id)
        self.assertEqual(result["preparedProfile"], profile)
        self.assertEqual(result["installedId"], RUNTIME["installedId"])
        self.assertEqual(installer.processors, ["21.1.267"])
        self.assertTrue(reads)
        self.assertEqual((folder / ROOT_PACK).read_bytes(), self.fixture.payloads[ROOT_PACK])
        self.assertEqual(shared.capture_options(self.store, profile)["datapack_paths"], (ROOT_PACK,))
        self.assertEqual(self.store.get("active"), self.profile)

    def test_preparation_rejects_same_size_pack_mutation_and_preserves_writer_bytes(self):
        captured, profile, folder, installer = self.prepare_copy()
        stamp = (folder / game.STAMP).read_bytes()
        target = folder / ROOT_PACK
        info = target.stat()
        replacement = pack_bytes("Root")
        self.assertEqual(len(replacement), info.st_size)
        def change():
            target.write_bytes(replacement)
            os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns))
        installer.on_processor = change
        with self.assertRaises((ValueError, OSError)):
            run_preparation.SnapshotPreparation(self.store).prepare(profile, captured.snapshot_id)
        self.assertEqual((folder / game.STAMP).read_bytes(), stamp)
        self.assertEqual(target.read_bytes(), replacement)
        self.assertEqual(self.store.get("active"), self.profile)

    def test_preparation_rejects_changed_explicit_pack_selection(self):
        captured, profile, folder, installer = self.prepare_copy()
        stamp = (folder / game.STAMP).read_bytes()
        def change():
            shared.save(self.store, profile, [RAW_PATH], shared.describe(self.store, profile)["revision"])
        installer.on_processor = change
        with self.assertRaises((ValueError, OSError)):
            run_preparation.SnapshotPreparation(self.store).prepare(profile, captured.snapshot_id)
        self.assertEqual((folder / game.STAMP).read_bytes(), stamp)
        self.assertEqual(shared.selected(self.store, profile), (RAW_PATH,))
        self.assertEqual((folder / ROOT_PACK).read_bytes(), self.fixture.payloads[ROOT_PACK])


class DatapackCopyRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.fixture = DatapackCaptureFixture(self, projected=False, payloads={ROOT_PACK: pack_bytes(size=8192)})
        self.root, self.store = self.fixture.root, self.fixture.store
        attempt = self.fixture.capture()
        attempt.recheck()
        self.snapshot = attempt.captured
        self.assertIsNotNone(self.snapshot)
        self.before_profiles = self.store.all()

    def crash(self, boundary):
        copy_id = secrets.token_hex(16)
        result = crash_copy(self.root, self.snapshot.snapshot_id, copy_id, boundary)
        self.assertEqual(result.returncode, EXIT_CODE, result.stderr.decode("utf-8", errors="replace"))
        self.store = Store(self.root)
        return copy_id, self.store.instances / copy_id

    def test_before_commit_exit_recovers_original_pack_choices_atomically(self):
        copy_id, folder = self.crash("before-commit")
        self.assertEqual(self.store.all(), self.before_profiles)
        self.assertEqual(self.store.get("runSharedInputs:" + copy_id, "ABSENT"), "ABSENT")
        self.fixture.select([])
        result = run_copy_recovery.SnapshotCopies(self.store).resume(copy_id)
        self.assertEqual(result["id"], copy_id)
        self.assertEqual(shared.capture_options(self.store, copy_id), {"shared_paths": (), "datapack_paths": (ROOT_PACK,)})
        self.assertEqual((folder / ROOT_PACK).read_bytes(), self.fixture.payloads[ROOT_PACK])
        self.assertEqual(shared.selected(self.store, self.fixture.profile), ())

    def test_partial_pack_recovers_retained_bytes_without_overwriting_changed_source(self):
        copy_id, folder = self.crash("partial-payload")
        target = folder / ROOT_PACK
        self.assertEqual(target.read_bytes(), self.fixture.payloads[ROOT_PACK][:113])
        source = self.fixture.folder / ROOT_PACK
        replacement = pack_bytes("later")
        source.write_bytes(replacement)
        result = run_copy_recovery.SnapshotCopies(self.store).resume(copy_id)
        self.assertEqual(result["id"], copy_id)
        self.assertEqual(target.read_bytes(), self.fixture.payloads[ROOT_PACK])
        self.assertEqual(source.read_bytes(), replacement)
        self.assertEqual(shared.capture_options(self.store, copy_id)["datapack_paths"], (ROOT_PACK,))

    def test_modified_partial_pack_is_preserved_without_publishing_choices(self):
        copy_id, folder = self.crash("partial-payload")
        target = folder / ROOT_PACK
        changed = b"X" + target.read_bytes()[1:]
        target.write_bytes(changed)
        with self.assertRaises((ValueError, OSError)):
            run_copy_recovery.SnapshotCopies(self.store).resume(copy_id)
        self.assertEqual(target.read_bytes(), changed)
        self.assertEqual(self.store.all(), self.before_profiles)
        self.assertEqual(self.store.get("runSharedInputs:" + copy_id, "ABSENT"), "ABSENT")


class DatapackGuardedLaunchTests(unittest.TestCase):
    # Reuse fixture mechanics, without importing or subclassing another suite.
    stop_all = guest_launch.GuestLaunchTests.stop_all
    install = guest_launch.GuestLaunchTests.install
    spawn_child = guest_launch.GuestLaunchTests.spawn_child
    wait_job = guest_launch.GuestLaunchTests.wait_job
    play = guest_launch.GuestLaunchTests.play
    assert_not_started = guest_launch.GuestLaunchTests.assert_not_started

    def setUp(self):
        original_fixture = guest_launch.fixtures.CandidateFixture
        payload = pack_bytes(size=LARGE_SIZE)
        def fixture(store):
            result = original_fixture(store)
            for profile, folder in ((result.original, result.source), (result.pid, result.folder)):
                SharedCaptureFixture.put(folder, ROOT_PACK, payload)
                shared.save(store, profile, [ROOT_PACK], shared.describe(store, profile)["revision"])
            result.snapshot = run_manifest.capture(result.root, result.source, RUNTIME,
                configuration=configs.select(result.source, RUNTIME), **shared.capture_options(store, result.original))
            result.manifest = result.snapshot.manifest
            return result
        self.enterContext(patch.object(guest_launch.fixtures, "CandidateFixture", side_effect=fixture))
        guest_launch.GuestLaunchTests.setUp(self)

    def test_guarded_launch_captures_actual_large_pack_in_the_selected_slot(self):
        result = self.play()
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.received_pins, ["21.1.267"])
        self.assertEqual(len(self.children), 1)
        rows = self.app.state()["runSnapshots"]["runs"]
        self.assertEqual(rows[0]["snapshotId"], self.fixture.snapshot.snapshot_id)
        manifest = run_manifest.read_manifest(self.app.store.root, rows[0]["snapshotId"])
        entry = next(row for row in manifest["files"] if row["path"] == ROOT_PACK)
        self.assertGreater(entry["size"], shared.MAX_FILE_BYTES)
        self.assertEqual(entry["kind"], "datapack")
        self.assertEqual(manifest["coverage"]["world"], "not-captured")
        self.assertFalse(manifest["shareable"])

    def test_actual_slot_pack_change_after_ready_recheck_blocks_child_start(self):
        def wardrobe(_profile, *, instance_dir, **_kwargs):
            (instance_dir / ROOT_PACK).write_bytes(pack_bytes("changed-slot"))
            return {}
        self.wardrobe.side_effect = wardrobe
        result = self.play()
        self.assert_not_started(result)
        self.assertEqual(self.received_pins, ["21.1.267"])

    def test_changed_source_pack_cannot_reuse_ready_authority(self):
        (self.fixture.folder / ROOT_PACK).write_bytes(pack_bytes("later-source"))
        result = self.play()
        self.assert_not_started(result)
        self.installer.assert_not_called()


if __name__ == "__main__":
    unittest.main()
