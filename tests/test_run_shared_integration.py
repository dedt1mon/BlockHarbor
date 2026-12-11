"""Common files survive capture, comparison, independent copy and preparation."""

from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import socket
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from launcher import execution_configs as configs, execution_mods, execution_neoforge
from launcher import game, run_candidates, run_compare, run_input_sources, run_manifest, run_materialize
from launcher import run_catalog_sources, run_preparation, run_shared_inputs as shared, run_snapshots
from test_execution_configs import SEED
from test_execution_mods import archive
from test_run_preparation import FixtureInstaller, replace_with_backup_fixture
from test_run_shared_inputs import SharedFixture
import test_execution_config_revision as config_revision_fixture


RUNTIME = dict(execution_neoforge.RUNTIME)
PAYLOADS = {"config/example.toml": b"balance = 17\n", "defaultconfigs/recipes.toml": b"enabled = true\n",
            "scripts/start.zs": b'print("reviewed shared script");\n',
            "kubejs/server_scripts/start.js": b"ServerEvents.recipes(event => {});\n"}


class SharedCaptureFixture(SharedFixture):
    def __init__(self, test, *, root=None, projected=True, payloads=None):
        super().__init__(test, root=root)
        self.payloads = dict(PAYLOADS if payloads is None else payloads)
        self.mod = archive()
        self.write("mods/example.jar", self.mod)
        for relative, data in self.payloads.items(): self.write(relative, data)
        if projected: self.write(configs.CONFIG_PATH, b"# PRIVATE_SOURCE_COMMENT\n" + SEED)
        self.write("config/personal-client.toml", b"private client preference\n")
        self.write("saves/Home/level.dat", b"private world\n")
        self.select(list(self.payloads))
        self.prepared = SimpleNamespace(instance=self.folder, runtime_identity=lambda: dict(RUNTIME))
        self.snapshots = run_snapshots.RunSnapshots(self.root)
        self.run = "b" * 32

    def capture(self, *, instance=None):
        prepared = self.prepared if instance is None else SimpleNamespace(instance=instance, runtime_identity=lambda: dict(RUNTIME))
        return self.snapshots.capture(self.run, self.profile, 0, prepared,
                                      shared_paths=shared.selected(self.store, self.profile))

    def full_stamp(self, profile):
        folder = self.store.folder(profile)
        self.put(folder, game.STAMP, json.dumps({"version": RUNTIME["minecraft"], "loader": RUNTIME["loader"],
            "loader_version": RUNTIME["loaderVersion"], "id": RUNTIME["installedId"],
            "cache": str(self.root / "game-cache"), "java": None}).encode())
        installed = RUNTIME["installedId"]
        self.put(self.root, f"game-cache/versions/{installed}/{installed}.json",
                 json.dumps({"id": installed, "inheritsFrom": RUNTIME["minecraft"],
                             "mainClass": "reviewed.fixture.Main", "libraries": []}).encode())

    def candidate(self, *, name="Сравниваемая сборка", selected=None):
        profile = self.store.create(name, "1.21.1", "neoforge")
        folder = self.store.folder(profile)
        for relative in ("mods/example.jar", configs.CONFIG_PATH, *self.payloads):
            path = self.folder / relative
            if path.exists(): self.put(folder, relative, path.read_bytes())
        self.full_stamp(profile)
        if selected is not None:
            shared.save(self.store, profile, selected, shared.describe(self.store, profile)["revision"])
        self.store.set("active", self.profile)
        return profile, folder


class SharedCaptureIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = SharedCaptureFixture(self)
        self.root, self.store = self.fixture.root, self.fixture.store
        self.profile, self.folder = self.fixture.profile, self.fixture.folder
        self.enterContext(patch.object(socket, "create_connection", side_effect=AssertionError("No network in common-file fixtures")))
        self.enterContext(patch.object(socket.socket, "connect", side_effect=AssertionError("No network in common-file fixtures")))

    def capture(self):
        attempt = self.fixture.capture()
        self.assertIsNotNone(attempt.captured, attempt.reason)
        attempt.recheck()
        self.assertTrue(attempt.checked)
        return attempt.captured

    def rows(self, manifest):
        result = run_candidates.find(self.store, manifest, busy=lambda _pid: False)
        return {row["profileId"]: row for row in result["rows"]}

    def copy(self, captured, **kwargs):
        return run_materialize.create_profile(self.store, captured.snapshot_id, name="Самостоятельная копия",
                                              select_on_commit=False, **kwargs)

    def test_mixed_capture_keeps_projection_and_exact_selected_bytes_without_private_neighbors(self):
        captured = self.capture()
        value = captured.manifest
        self.assertEqual(value["policy"], shared.PROJECTED_POLICY)
        self.assertFalse(configs.known_manifest(value), "The original single-consumer policy must remain strict")
        self.assertTrue(configs.projected_manifest(value))
        self.assertEqual(shared.manifest_paths(value), tuple(sorted(PAYLOADS)))
        self.assertEqual({row["path"] for row in value["files"]}, {"mods/example.jar", configs.CONFIG_PATH, *PAYLOADS})
        entries = {row["path"]: row for row in value["files"]}
        self.assertEqual(configs.verify_object(self.root, entries[configs.CONFIG_PATH]), SEED)
        for relative, data in PAYLOADS.items():
            self.assertEqual(run_manifest.verified_object(self.root, entries[relative]).read_bytes(), data)
        for path in (self.root / "run-snapshots/objects/sha256").iterdir():
            self.assertNotIn(b"PRIVATE_SOURCE_COMMENT", path.read_bytes())
            self.assertNotIn(b"private client preference", path.read_bytes())
            self.assertNotIn(b"private world", path.read_bytes())
        self.assertFalse(value["shareable"])
        self.assertFalse(value["coverage"]["complete"])
        self.assertEqual(value["coverage"]["world"], "not-captured")

    def test_extra_paths_without_canonical_consumer_have_their_own_known_policy(self):
        (self.folder / configs.CONFIG_PATH).unlink()
        captured = self.capture()
        self.assertEqual(captured.manifest["policy"], shared.POLICY)
        self.assertFalse(configs.projected_manifest(captured.manifest))
        self.assertTrue(run_materialize.capability(captured.manifest)["supported"])
        self.assertEqual(shared.manifest_paths(captured.manifest), tuple(sorted(PAYLOADS)))

    def test_saving_future_selection_does_not_rebind_a_captured_running_snapshot(self):
        captured = self.capture()
        before = copy.deepcopy(captured.manifest)
        self.fixture.snapshots.attach(self.fixture.run, self.profile, 0, {"pid": 12345, "birth": "1000"})
        self.fixture.select(["scripts/start.zs"])
        active = {"runId": self.fixture.run, "profile": self.profile, "slot": 0, "stage": "game",
                  "process": {"pid": 12345, "birth": "1000"}, "processAlive": True, "ownerLive": True}
        row = self.fixture.snapshots.state([active])["runs"][0]
        self.assertEqual(row["snapshotId"], captured.snapshot_id)
        self.assertEqual(run_manifest.read_manifest(self.root, captured.snapshot_id), before)
        self.assertEqual(shared.manifest_paths(self.capture().manifest), ("scripts/start.zs",))
        self.assertEqual(shared.manifest_paths(before), tuple(sorted(PAYLOADS)))

    def test_actual_slot_selected_bytes_are_captured_instead_of_original_profile(self):
        actual = self.root / "game-runs" / self.profile / "slot-1"
        for relative in ("mods/example.jar", configs.CONFIG_PATH, *PAYLOADS):
            self.fixture.put(actual, relative, (self.folder / relative).read_bytes())
        self.fixture.put(actual, "config/example.toml", b"balance = 99\n")
        attempt = self.fixture.capture(instance=actual)
        self.assertIsNotNone(attempt.captured)
        entry = next(row for row in attempt.captured.manifest["files"] if row["path"] == "config/example.toml")
        self.assertEqual(run_manifest.verified_object(self.root, entry).read_bytes(), b"balance = 99\n")
        self.assertEqual((self.folder / "config/example.toml").read_bytes(), PAYLOADS["config/example.toml"])

    def test_selected_file_same_size_change_invalidates_prelaunch_capture(self):
        attempt = self.fixture.capture()
        path = self.folder / "scripts/start.zs"
        before = path.stat()
        path.write_bytes(b"X" + PAYLOADS["scripts/start.zs"][1:])
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        with self.assertRaises(ValueError): attempt.recheck()
        self.assertIsNone(attempt.captured)
        self.assertEqual(attempt.reason, "inputs-changed")

    def test_raw_file_growth_after_inventory_is_rejected_before_oversized_content_read(self):
        selected = ("config/example.toml",)
        self.fixture.select(list(selected))
        path = self.folder / selected[0]
        initial_size = path.stat().st_size
        original_collect, original_read = run_manifest._collect, run_manifest._read_file
        grew, observed = False, []
        def collect(instance, paths, **kwargs):
            nonlocal grew
            result = original_collect(instance, paths, **kwargs)
            if not grew:
                grew = True
                path.write_bytes(b"X" * (initial_size + 10))
            return result
        def checked(file, **kwargs):
            if Path(file) == path:
                observed.append(kwargs.get("maximum"))
                self.assertLessEqual(kwargs.get("maximum", run_manifest.MAX_FILE), initial_size)
            return original_read(file, **kwargs)
        with patch.object(run_manifest, "_collect", side_effect=collect), \
                patch.object(run_manifest, "_read_file", side_effect=checked), self.assertRaises(ValueError):
            self.fixture.capture()
        self.assertTrue(grew)
        self.assertTrue(observed, "The size-bounded source reader was not exercised")

    def test_invalid_canonical_projection_does_not_turn_required_raw_companions_into_extras(self):
        captured = self.capture()
        profile, folder = self.fixture.candidate(selected=list(PAYLOADS))
        (folder / configs.CONFIG_PATH).write_bytes(b"broken TOML = [")
        row = self.rows(captured.manifest)[profile]
        self.assertNotEqual(row["compositionMatch"], "exact")
        self.assertEqual(row["differences"]["extra"], [])
        self.assertEqual(row["differences"]["missing"], [])
        self.assertEqual(row["differences"]["changed"], [])
        self.assertIn("config-unavailable", row["reasons"])

    def test_candidates_read_required_paths_and_ignore_unselected_private_neighbors(self):
        captured = self.capture()
        profile, folder = self.fixture.candidate()
        private = self.fixture.put(folder, "config/personal-client.toml", b"PRIVATE_EXTRA")
        read = run_manifest._read_file
        def checked(path, **kwargs):
            self.assertNotEqual(Path(path), private, "Unselected config neighbor became comparison input")
            return read(path, **kwargs)
        with patch.object(run_manifest, "_read_file", side_effect=checked):
            row = self.rows(captured.manifest)[profile]
        self.assertEqual(row["compositionMatch"], "exact", row)
        self.assertEqual(row["counts"], {"missing": 0, "extra": 0, "changed": 0})
        self.assertEqual(shared.selected(self.store, profile), ())

    def test_candidate_reports_missing_changed_and_additional_explicit_paths(self):
        captured = self.capture()
        profile, folder = self.fixture.candidate(selected=list(PAYLOADS))
        missing = folder / "defaultconfigs/recipes.toml"
        missing.unlink()
        changed = folder / "config/example.toml"
        before = changed.stat()
        changed.write_bytes(b"balance = 99\n")
        os.utime(changed, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.fixture.put(folder, "scripts/extra.zs", b"extra selected code")
        # Keep the missing explicit entry in the persisted list, as a real
        # user could remove it after a successful save in another process.
        paths = sorted([*PAYLOADS, "scripts/extra.zs"])
        self.store.set("runSharedInputs:" + profile,
                       json.dumps({"format": "BlockHarborSharedInputSelection/1", "paths": paths}))
        row = self.rows(captured.manifest)[profile]
        self.assertEqual(row["compositionMatch"], "different", row)
        self.assertEqual(row["differences"]["missing"], ["defaultconfigs/recipes.toml"])
        self.assertEqual(row["differences"]["changed"], ["config/example.toml"])
        self.assertEqual(row["differences"]["extra"], ["scripts/extra.zs"])

    def test_candidate_content_race_is_unavailable_even_when_mtime_is_restored(self):
        captured = self.capture()
        profile, folder = self.fixture.candidate()
        target = folder / "config/example.toml"
        original_read, observed = run_manifest._read_file, target.stat()
        changed = False
        def read(path, **kwargs):
            nonlocal changed
            result = original_read(path, **kwargs)
            if Path(path) == target and not changed:
                changed = True
                target.write_bytes(b"balance = 99\n")
                os.utime(target, ns=(observed.st_atime_ns, observed.st_mtime_ns))
            return result
        with patch.object(run_manifest, "_read_file", side_effect=read):
            row = self.rows(captured.manifest)[profile]
        self.assertTrue(changed)
        self.assertNotEqual(row["compositionMatch"], "exact", row)

    def test_copy_inherits_only_manifest_choices_and_relaunch_recaptures_same_composition(self):
        captured = self.capture()
        self.fixture.select([])
        result = self.copy(captured)
        folder = self.store.folder(result["id"])
        self.assertEqual(shared.selected(self.store, result["id"]), tuple(sorted(PAYLOADS)))
        self.assertEqual(shared.selected(self.store, self.profile), ())
        self.assertEqual(self.store.get("active"), self.profile)
        for relative, data in PAYLOADS.items():
            path = folder / relative
            self.assertEqual(path.read_bytes(), data)
            self.assertEqual(path.stat().st_nlink, 1)
            self.assertFalse(os.path.samestat(path.stat(), (self.folder / relative).stat()))
        self.assertFalse((folder / "config/personal-client.toml").exists())
        self.assertFalse((folder / "saves").exists())
        selection = configs.select(folder, RUNTIME)
        next_capture = run_manifest.capture(self.root, folder, RUNTIME,
            shared_paths=shared.selected(self.store, result["id"]), configuration=selection)
        self.assertEqual(next_capture.snapshot_id, captured.snapshot_id)

    def test_raw_config_is_not_sent_through_the_canonical_consumer_validator(self):
        captured = self.capture()
        verify = configs.verify_object
        def exact(root, entry):
            self.assertEqual(entry["path"], configs.CONFIG_PATH)
            return verify(root, entry)
        with patch.object(configs, "verify_object", side_effect=exact):
            result = self.copy(captured)
        self.assertEqual((self.store.folder(result["id"]) / "config/example.toml").read_bytes(), PAYLOADS["config/example.toml"])

    def test_missing_raw_inputs_use_only_exact_local_paths_and_never_catalog(self):
        captured = self.capture()
        entry = next(row for row in captured.manifest["files"] if row["path"] == "scripts/start.zs")
        cached = run_manifest.verified_object(self.root, entry)
        cached.unlink()
        (self.folder / entry["path"]).unlink()
        profile, donor = self.fixture.candidate()
        self.fixture.put(donor, entry["path"], PAYLOADS[entry["path"]])
        before = {path: path.read_bytes() for path in donor.rglob("*") if path.is_file()}
        with patch.object(run_catalog_sources, "_open", side_effect=AssertionError("Selected scripts must never use catalog")) as opened:
            result = self.copy(captured, allow_catalog=True)
            opened.assert_not_called()
        self.assertEqual(result["inputSources"]["localFiles"], 1)
        self.assertEqual(result["inputSources"]["catalogFiles"], 0)
        self.assertEqual((self.store.folder(result["id"]) / entry["path"]).read_bytes(), PAYLOADS[entry["path"]])
        self.assertEqual({path: path.read_bytes() for path in before}, before)
        self.assertFalse(cached.exists())

    def test_missing_raw_file_is_not_replaced_by_equal_bytes_at_an_unselected_path(self):
        captured = self.capture()
        entry = next(row for row in captured.manifest["files"] if row["path"] == "scripts/start.zs")
        run_manifest.verified_object(self.root, entry).unlink()
        (self.folder / entry["path"]).rename(self.folder / "scripts/not-authorized.zs")
        profiles = self.store.all()
        with patch.object(run_catalog_sources, "_open", side_effect=AssertionError("No catalog for script hashes")) as opened:
            with self.assertRaises((ValueError, OSError)):
                self.copy(captured, allow_catalog=True)
            opened.assert_not_called()
        self.assertEqual(self.store.all(), profiles)
        self.assertEqual((self.folder / "scripts/not-authorized.zs").read_bytes(), PAYLOADS[entry["path"]])

    def prepare_copy(self):
        captured = self.capture()
        result = self.copy(captured)
        folder = self.store.folder(result["id"])
        fixture = SimpleNamespace(root=self.root, folder=folder)
        self.enterContext(patch.object(run_preparation, "_windows_x64", return_value=True))
        if sys.platform != "win32":
            self.enterContext(patch.object(run_preparation, "_replace_stamp_with_backup", side_effect=replace_with_backup_fixture))
        installer = FixtureInstaller(self, fixture).activate()
        return captured, result["id"], folder, installer

    def test_preparation_preserves_shared_files_and_checks_real_selected_recipe(self):
        captured, profile, folder, installer = self.prepare_copy()
        result = run_preparation.SnapshotPreparation(self.store).prepare(profile, captured.snapshot_id)
        self.assertEqual(result["preparedProfile"], profile)
        self.assertEqual(result["installedId"], RUNTIME["installedId"])
        self.assertEqual(installer.processors, ["21.1.267"])
        self.assertEqual(shared.selected(self.store, profile), tuple(sorted(PAYLOADS)))
        for relative, data in PAYLOADS.items(): self.assertEqual((folder / relative).read_bytes(), data)
        self.assertEqual(self.store.get("active"), self.profile)

    def test_preparation_refuses_a_shared_file_changed_by_another_writer_during_installer(self):
        captured, profile, folder, installer = self.prepare_copy()
        stamp = (folder / game.STAMP).read_bytes()
        target = folder / "config/example.toml"
        before = target.stat()
        def change():
            target.write_bytes(b"balance = 99\n")
            os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
        installer.on_processor = change
        with self.assertRaises((ValueError, OSError)):
            run_preparation.SnapshotPreparation(self.store).prepare(profile, captured.snapshot_id)
        self.assertEqual(target.read_bytes(), b"balance = 99\n")
        self.assertEqual((folder / game.STAMP).read_bytes(), stamp)
        self.assertEqual(self.store.get("active"), self.profile)

    def test_preparation_refuses_changed_selection_after_staging(self):
        captured, profile, folder, installer = self.prepare_copy()
        stamp = (folder / game.STAMP).read_bytes()
        def change():
            shared.save(self.store, profile, ["scripts/start.zs"], shared.describe(self.store, profile)["revision"])
        installer.on_processor = change
        with self.assertRaises((ValueError, OSError)):
            run_preparation.SnapshotPreparation(self.store).prepare(profile, captured.snapshot_id)
        self.assertEqual(shared.selected(self.store, profile), ("scripts/start.zs",))
        self.assertEqual((folder / game.STAMP).read_bytes(), stamp)

    def test_preparation_bounds_grown_common_inputs_by_remaining_aggregate_before_reading(self):
        captured, profile, folder, installer = self.prepare_copy()
        selected_limit = sum(map(len, PAYLOADS.values())) + 1
        raw_paths = {folder / relative for relative in PAYLOADS}
        for path in raw_paths: path.write_bytes(b"G" * selected_limit)
        read = run_manifest._read_file
        successful_bytes, calls = 0, []
        def bounded(path, **kwargs):
            nonlocal successful_bytes
            if Path(path) not in raw_paths: return read(path, **kwargs)
            maximum = kwargs.get("maximum", run_manifest.MAX_FILE)
            calls.append(maximum)
            self.assertLessEqual(maximum, 2 * selected_limit - successful_bytes,
                                 "Preparation attempted a body read beyond its remaining common-file budget")
            result = read(path, **kwargs)
            successful_bytes += result["size"]
            return result
        with patch.object(shared, "MAX_TOTAL_BYTES", selected_limit), \
                patch.object(run_manifest, "_read_file", side_effect=bounded), self.assertRaises(ValueError):
            run_preparation.SnapshotPreparation(self.store).prepare(profile, captured.snapshot_id)
        self.assertTrue(calls)
        self.assertLessEqual(successful_bytes, 2 * selected_limit)
        self.assertEqual(installer.calls, [])

    def test_candidate_scan_bounds_grown_common_inputs_before_next_body_read(self):
        captured = self.capture()
        profile, folder = self.fixture.candidate(selected=list(PAYLOADS))
        selected_limit = sum(map(len, PAYLOADS.values())) + 1
        raw_paths = {folder / relative for relative in PAYLOADS}
        for path in raw_paths: path.write_bytes(b"G" * selected_limit)
        read = run_manifest._read_file
        successful_bytes, calls = 0, []
        def bounded(path, **kwargs):
            nonlocal successful_bytes
            if Path(path) not in raw_paths: return read(path, **kwargs)
            maximum = kwargs.get("maximum", run_manifest.MAX_FILE)
            calls.append(maximum)
            self.assertLessEqual(maximum, 2 * selected_limit - successful_bytes,
                                 "Candidate scan attempted an unbounded remaining common-file read")
            result = read(path, **kwargs)
            successful_bytes += result["size"]
            return result
        with patch.object(shared, "MAX_TOTAL_BYTES", selected_limit), \
                patch.object(run_manifest, "_read_file", side_effect=bounded):
            row = self.rows(captured.manifest)[profile]
        self.assertTrue(calls)
        self.assertNotEqual(row["compositionMatch"], "exact")
        self.assertLessEqual(successful_bytes, 2 * selected_limit)


class SharedPrivateExecutionTests(unittest.TestCase):
    fixture = config_revision_fixture.ConfigRevisionTests.fixture
    begin = config_revision_fixture.ConfigRevisionTests.begin
    command = config_revision_fixture.ConfigRevisionTests.command
    prepare = config_revision_fixture.ConfigRevisionTests.prepare
    receipt = config_revision_fixture.ConfigRevisionTests.receipt

    def setUp(self):
        config_revision_fixture.ConfigRevisionTests.setUp(self)
        self.extra = self.instance / "scripts/start.zs"
        self.extra.parent.mkdir()
        self.extra.write_bytes(PAYLOADS["scripts/start.zs"])
        self.extra_paths = ("scripts/start.zs",)

    def capture(self):
        self.capture_calls += 1
        self.assertTrue(list((self.lease.directory / "inputs/j").rglob("*.jar")))
        self.attempt = self.snapshots.capture(self.run, self.profile, 0, self.prepared, shared_paths=self.extra_paths)
        return self.attempt.require_mod_inputs(self.prepared)

    def test_extra_script_preserves_private_mods_and_canonical_consumer_without_new_consumer_claim(self):
        revision = self.prepare()
        self.assertTrue(revision.mod_inputs)
        self.assertTrue(revision.config_inputs)
        self.assertEqual(self.attempt.captured.manifest["policy"], shared.PROJECTED_POLICY)
        self.assertEqual(revision.manifest["modInputs"]["directory"], "m")
        self.assertEqual((self.lease.directory / "inputs/m/Example.jar").read_bytes(), self.mod.read_bytes())
        self.assertEqual((self.lease.directory / "inputs" / configs.SEED_PATH).read_bytes(), SEED)
        self.assertFalse((self.lease.directory / "inputs/scripts").exists())
        self.assertNotIn("start.zs", json.dumps(revision.manifest))
        self.assertFalse(config_revision_fixture.route.confirmed(self.lease.directory))
        self.receipt()
        self.assertTrue(config_revision_fixture.route.confirmed(self.lease.directory))
        self.assertFalse(revision.manifest["coverage"]["complete"])
        self.assertFalse(revision.manifest["shareable"])
        revision.verify()

    def test_raw_selected_inputs_do_not_disable_mod_isolation_when_projected_config_is_absent(self):
        self.source.unlink()
        revision = self.prepare()
        self.assertTrue(revision.mod_inputs)
        self.assertFalse(revision.config_inputs)
        self.assertEqual(self.attempt.captured.manifest["policy"], shared.POLICY)
        self.assertFalse((self.lease.directory / "config-work").exists())
        self.assertFalse((self.lease.directory / "inputs/scripts").exists())
        revision.verify()


if __name__ == "__main__":
    unittest.main()
