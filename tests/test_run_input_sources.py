"""Reuse missing snapshot inputs from verified local bytes without adopting profiles."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch

from launcher import execution_configs, execution_neoforge, game, lifecycle
from launcher import run_input_sources, run_manifest, run_materialize
from launcher.store import Store


FABRIC = {"minecraft": "1.21.1", "loader": "fabric", "loaderVersion": "0.16.14",
          "installedId": "fabric-loader-0.16.14-1.21.1"}
SEED = (b"attributeAdvancedTooltipDebugInfo = true\n"
        b'logLegacyTagWarnings = "DEV_SHORT"\n'
        b'logUntranslatedItemTagWarnings = "SILENCED"\n'
        b"maxAdhocChannelLimit = 2048\n"
        b"splitPacketMaxSizeLimitMb = 128\n")
MOD_A = b"selected first local input\n" * 31
MOD_B = b"selected second cached input\n" * 29


class InputFixture:
    """Plain fixture shared with the real-process recovery tests."""

    def __init__(self, test):
        temporary = test.enterContext(tempfile.TemporaryDirectory())
        self.root = (Path(temporary) / "Данные с пробелами").resolve()
        self.store = Store(self.root)
        self.active = self.store.create("Текущая личная сборка", "1.21.1", "fabric")
        self.source_number = 0

    @staticmethod
    def put(folder, relative, data):
        path = Path(folder) / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def capture(self, files=None, *, config=None, runtime=None, shared_paths=()):
        self.source_number += 1
        # The capture source deliberately is not a managed profile. Its current
        # contents cannot silently become an authorized local fallback source.
        folder = self.root / "source-inputs" / str(self.source_number)
        folder.mkdir(parents=True)
        for relative, content in (files if files is not None else {"mods/required.jar": MOD_A}).items():
            self.put(folder, relative, content)
        runtime = dict(runtime or FABRIC)
        selection = None
        if config is not None:
            self.put(folder, execution_configs.CONFIG_PATH, config)
            selection = execution_configs.select(folder, runtime)
            if selection is None:
                raise AssertionError("The fixture needs a supported config projection")
        return run_manifest.capture(self.root, folder, runtime, configuration=selection,
                                    shared_paths=shared_paths)

    def donor(self, files=None, *, name="Местный источник", runtime=None):
        runtime = dict(runtime or FABRIC)
        profile_id = self.store.create(name, runtime["minecraft"], runtime["loader"])
        folder = self.store.folder(profile_id)
        for relative, content in (files or {}).items():
            self.put(folder, relative, content)
        self.store.set("active", self.active)
        return profile_id, folder

    def object_path(self, entry):
        return self.root / "run-snapshots/objects/sha256" / entry["sha256"]

    def missing(self, snapshot, *paths):
        selected = set(paths) if paths else {entry["path"] for entry in snapshot.manifest["files"]}
        result = []
        for entry in snapshot.manifest["files"]:
            if entry["path"] in selected:
                path = self.object_path(entry)
                path.unlink(missing_ok=True)
                result.append(path)
        return result

    def create(self, snapshot, *, busy=lambda _profile_id: False, **kwargs):
        snapshot_id = snapshot.snapshot_id if hasattr(snapshot, "snapshot_id") else snapshot
        return run_materialize.create_profile(self.store, snapshot_id, name="Независимая копия",
                                              busy=busy, select_on_commit=False, **kwargs)

    @staticmethod
    def tree(folder):
        return {path.relative_to(folder).as_posix():
                (path.read_bytes(), path.stat().st_dev, path.stat().st_ino, path.stat().st_nlink)
                for path in folder.rglob("*") if path.is_file()}


class LocalInputSourceTests(unittest.TestCase):
    def setUp(self):
        self.fixture = InputFixture(self)
        self.root, self.store = self.fixture.root, self.fixture.store
        self.enterContext(patch.object(socket, "create_connection", side_effect=AssertionError("No network")))
        self.enterContext(patch.object(socket.socket, "connect", side_effect=AssertionError("No network")))
        self.enterContext(patch.object(game, "install", side_effect=AssertionError("No runtime preparation")))

    def assert_sources(self, result, *, cache=0, local=0, existing=0):
        self.assertEqual(result["inputSources"], {"format": "BlockHarborCopyInputs/1",
                         "cacheFiles": cache, "localFiles": local, "existingFiles": existing})
        self.assertEqual(cache + local + existing, result["fileCount"])

    def assert_rejected(self, snapshot, *, busy=lambda _profile_id: False):
        profiles, active = self.store.all(), self.store.get("active")
        with self.assertRaises((OSError, ValueError)):
            self.fixture.create(snapshot, busy=busy)
        self.assertEqual(self.store.all(), profiles)
        self.assertEqual(self.store.get("active"), active)

    def test_verified_cache_never_reads_local_donors(self):
        snapshot = self.fixture.capture()
        _pid, donor = self.fixture.donor({"mods/different-name.zip": MOD_A})
        before = self.fixture.tree(donor)
        original_read = run_manifest._read_file

        def read(path, **kwargs):
            self.assertFalse(Path(path).is_relative_to(donor), "A complete CAS entry caused a donor read")
            return original_read(path, **kwargs)

        with patch.object(run_manifest, "_read_file", side_effect=read):
            result = self.fixture.create(snapshot)
        copied = self.store.folder(result["id"]) / "mods/required.jar"
        self.assertEqual(copied.read_bytes(), MOD_A)
        self.assertEqual(self.fixture.tree(donor), before)
        if "inputSources" in result:
            self.assert_sources(result, cache=1)

    def test_mixed_cache_and_renamed_local_file_create_independent_outputs(self):
        snapshot = self.fixture.capture({"mods/local.jar": MOD_A, "mods/cached.jar": MOD_B})
        missing, = self.fixture.missing(snapshot, "mods/local.jar")
        _pid, donor = self.fixture.donor({"mods/completely-different-name.zip": MOD_A,
                                         "options.txt": b"private options", "saves/Home/level.dat": b"private world"})
        before_donor = self.fixture.tree(donor)
        before_cas = self.fixture.tree(self.root / "run-snapshots")
        result = self.fixture.create(snapshot)
        self.assert_sources(result, cache=1, local=1)
        folder = self.store.folder(result["id"])
        self.assertEqual((folder / "mods/local.jar").read_bytes(), MOD_A)
        self.assertEqual((folder / "mods/cached.jar").read_bytes(), MOD_B)
        self.assertEqual(self.store.get("active"), self.fixture.active)
        self.assertFalse(missing.exists(), "Local reuse unexpectedly wrote back into CAS")
        self.assertEqual(self.fixture.tree(self.root / "run-snapshots"), before_cas)
        self.assertEqual(self.fixture.tree(donor), before_donor)
        self.assertFalse((folder / "options.txt").exists())
        self.assertFalse((folder / "saves").exists())
        output, source = folder / "mods/local.jar", donor / "mods/completely-different-name.zip"
        self.assertEqual(output.stat().st_nlink, 1)
        self.assertFalse(os.path.samestat(output.stat(), source.stat()))
        output.write_bytes(b"independent edit")
        self.assertEqual(source.read_bytes(), MOD_A)

    def test_source_counts_count_selected_paths_not_unique_content_objects(self):
        snapshot = self.fixture.capture({"mods/a.jar": MOD_A, "mods/b.jar": MOD_A})
        self.fixture.missing(snapshot)
        _pid, donor = self.fixture.donor({"mods/shared-name.jar": MOD_A})
        result = self.fixture.create(snapshot)
        self.assert_sources(result, local=2)
        folder = self.store.folder(result["id"])
        first, second = folder / "mods/a.jar", folder / "mods/b.jar"
        self.assertEqual(first.read_bytes(), MOD_A)
        self.assertEqual(second.read_bytes(), MOD_A)
        self.assertFalse(os.path.samestat(first.stat(), second.stat()))
        self.assertFalse(os.path.samestat(first.stat(), (donor / "mods/shared-name.jar").stat()))

    def test_same_size_and_mtime_do_not_authorize_wrong_content(self):
        snapshot = self.fixture.capture()
        self.fixture.missing(snapshot)
        _pid, donor = self.fixture.donor({"mods/required.jar": MOD_A})
        path = donor / "mods/required.jar"
        observed = path.stat()
        wrong = b"X" + MOD_A[1:]
        path.write_bytes(wrong)
        os.utime(path, ns=(observed.st_atime_ns, observed.st_mtime_ns))
        self.assert_rejected(snapshot)
        self.assertEqual(path.read_bytes(), wrong)
        self.assertEqual(path.stat().st_mtime_ns, observed.st_mtime_ns)

    def test_sha512_mismatch_cannot_be_hidden_by_matching_sha256(self):
        snapshot = self.fixture.capture()
        self.fixture.missing(snapshot)
        self.fixture.donor({"mods/correct-sha256.jar": MOD_A})
        manifest = copy.deepcopy(snapshot.manifest)
        manifest["files"][0]["sha512"] = "0" * 128
        manifest = run_manifest.validate_manifest(manifest)
        identifier = run_manifest.manifest_id(manifest)
        path = self.root / "run-snapshots/manifests" / (identifier + ".json")
        path.write_bytes(json.dumps(manifest, ensure_ascii=False, sort_keys=True,
                                   separators=(",", ":")).encode("utf-8"))
        self.assert_rejected(identifier)

    def test_unmanaged_source_and_unrelated_local_paths_are_not_donors(self):
        snapshot = self.fixture.capture()
        self.fixture.missing(snapshot)
        self.fixture.put(self.root, "game-cache/unrelated/required.jar", MOD_A)
        self.fixture.put(self.root, "downloads/required.jar", MOD_A)
        self.assert_rejected(snapshot)
        self.assertEqual((self.root / "source-inputs/1/mods/required.jar").read_bytes(), MOD_A)

    def test_busy_donor_is_not_read_and_an_idle_donor_remains_usable(self):
        snapshot = self.fixture.capture()
        self.fixture.missing(snapshot)
        busy_id, busy_folder = self.fixture.donor({"mods/required.jar": MOD_A}, name="Занятой источник")
        _idle_id, idle = self.fixture.donor({"mods/renamed.jar": MOD_A}, name="Свободный источник")
        read = run_manifest._read_file

        def checked(path, **kwargs):
            self.assertFalse(Path(path).is_relative_to(busy_folder), "A busy profile was inspected")
            return read(path, **kwargs)

        with patch.object(run_manifest, "_read_file", side_effect=checked):
            result = self.fixture.create(snapshot, busy=lambda pid: pid == busy_id)
        self.assert_sources(result, local=1)
        self.assertEqual((idle / "mods/renamed.jar").read_bytes(), MOD_A)

    def test_only_busy_donor_does_not_publish_a_profile(self):
        snapshot = self.fixture.capture()
        self.fixture.missing(snapshot)
        busy_id, donor = self.fixture.donor({"mods/required.jar": MOD_A})
        read = run_manifest._read_file

        def checked(path, **kwargs):
            self.assertFalse(Path(path).is_relative_to(donor), "A busy donor was read")
            return read(path, **kwargs)

        with patch.object(run_manifest, "_read_file", side_effect=checked):
            self.assert_rejected(snapshot, busy=lambda pid: pid == busy_id)

    def test_corrupt_cas_is_not_repaired_or_bypassed_by_matching_local_bytes(self):
        snapshot = self.fixture.capture()
        cached = self.fixture.object_path(snapshot.manifest["files"][0])
        wrong = b"X" + MOD_A[1:]
        cached.write_bytes(wrong)
        _pid, donor = self.fixture.donor({"mods/valid.jar": MOD_A})
        before = self.fixture.tree(donor)
        self.assert_rejected(snapshot)
        self.assertEqual(cached.read_bytes(), wrong)
        self.assertEqual(self.fixture.tree(donor), before)

    def test_cas_directory_is_not_treated_as_a_missing_object(self):
        snapshot = self.fixture.capture()
        cached, = self.fixture.missing(snapshot)
        cached.mkdir()
        self.fixture.donor({"mods/valid.jar": MOD_A})
        self.assert_rejected(snapshot)
        self.assertTrue(cached.is_dir())

    def test_dangling_cas_symlink_is_not_treated_as_a_missing_object(self):
        snapshot = self.fixture.capture()
        cached, = self.fixture.missing(snapshot)
        try:
            cached.symlink_to(self.root / "nonexistent-target")
        except (OSError, NotImplementedError):
            self.skipTest("Creating symlinks is unavailable on this host")
        self.fixture.donor({"mods/valid.jar": MOD_A})
        self.assert_rejected(snapshot)
        self.assertTrue(cached.is_symlink())

    def test_hardlinked_cas_is_not_bypassed_by_matching_local_bytes(self):
        snapshot = self.fixture.capture()
        cached = self.fixture.object_path(snapshot.manifest["files"][0])
        try:
            os.link(cached, self.root / "second-cas-link")
        except OSError:
            self.skipTest("Creating hard links is unavailable on this host")
        self.fixture.donor({"mods/valid.jar": MOD_A})
        self.assert_rejected(snapshot)
        self.assertEqual(cached.stat().st_nlink, 2)

    def assert_linked_donor_rejected(self, kind):
        snapshot = self.fixture.capture()
        self.fixture.missing(snapshot)
        _pid, donor = self.fixture.donor()
        target = self.fixture.put(self.root, "outside-managed/real.jar", MOD_A)
        path = donor / "mods/linked.jar"
        path.parent.mkdir(exist_ok=True)
        try:
            if kind == "hardlink":
                os.link(target, path)
            else:
                path.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest("Creating " + kind + " is unavailable on this host")
        self.assert_rejected(snapshot)
        self.assertEqual(target.read_bytes(), MOD_A)

    def test_hardlinked_donor_file_is_not_an_authorized_source(self):
        self.assert_linked_donor_rejected("hardlink")

    def test_symlinked_donor_file_is_not_an_authorized_source(self):
        self.assert_linked_donor_rejected("symlink")

    def test_only_known_config_projection_is_copied_without_private_text(self):
        runtime = dict(execution_neoforge.RUNTIME)
        snapshot = self.fixture.capture({}, config=SEED + b"# original secret note\n", runtime=runtime)
        missing, = self.fixture.missing(snapshot)
        local_config = SEED.replace(b" = ", b"=", 1) + b"# donor secret token: NEVER COPY\n"
        _pid, donor = self.fixture.donor({execution_configs.CONFIG_PATH: local_config,
                                         "config/accounts.json": b"private-account",
                                         "config/personal-client.toml": b"private-setting=true\n",
                                         "options.txt": b"private-options"}, runtime=runtime)
        before = self.fixture.tree(donor)
        read = run_manifest._read_file

        def selected_only(path, **kwargs):
            path = Path(path)
            if path.is_relative_to(donor):
                self.assertEqual(path, donor / execution_configs.CONFIG_PATH)
            return read(path, **kwargs)

        with patch.object(run_manifest, "_read_file", side_effect=selected_only):
            result = self.fixture.create(snapshot)
        self.assert_sources(result, local=1)
        folder = self.store.folder(result["id"])
        self.assertEqual((folder / execution_configs.CONFIG_PATH).read_bytes(), execution_configs.project(SEED))
        self.assertEqual({path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file()},
                         {execution_configs.CONFIG_PATH, game.STAMP, run_materialize.RECEIPT})
        self.assertEqual(self.fixture.tree(donor), before)
        self.assertFalse(missing.exists())

    def test_unknown_config_keys_do_not_get_projected_or_imported(self):
        runtime = dict(execution_neoforge.RUNTIME)
        snapshot = self.fixture.capture({}, config=SEED, runtime=runtime)
        self.fixture.missing(snapshot)
        _pid, donor = self.fixture.donor({execution_configs.CONFIG_PATH: SEED + b'privateToken = "secret"\n'},
                                         runtime=runtime)
        before = self.fixture.tree(donor)
        self.assert_rejected(snapshot)
        self.assertEqual(self.fixture.tree(donor), before)

    def test_legacy_general_config_and_scripts_do_not_expand_local_source_scope(self):
        for relative in ("config/shared.toml", "scripts/recipe.zs", "kubejs/server_scripts/recipe.js"):
            with self.subTest(relative=relative):
                fixture = InputFixture(self)
                snapshot = fixture.capture({relative: b"selected shared input"}, shared_paths=(relative,))
                fixture.missing(snapshot)
                legacy = copy.deepcopy(snapshot.manifest)
                legacy["policy"] = run_manifest.POLICY
                legacy_id = run_manifest.manifest_id(legacy)
                (fixture.root / "run-snapshots/manifests" / (legacy_id + ".json")).write_bytes(run_manifest._canonical(legacy))
                _pid, donor = fixture.donor({relative: b"selected shared input"})
                profiles = fixture.store.all()
                read = run_manifest._read_file

                def no_unapproved_read(path, **kwargs):
                    self.assertNotEqual(Path(path), donor / relative)
                    return read(path, **kwargs)

                with patch.object(run_manifest, "_read_file", side_effect=no_unapproved_read), \
                        self.assertRaises((OSError, ValueError)):
                    fixture.create(legacy_id)
                self.assertEqual(fixture.store.all(), profiles)

    def test_cancellation_after_local_match_never_publishes_or_changes_donor(self):
        snapshot = self.fixture.capture()
        self.fixture.missing(snapshot)
        _pid, donor = self.fixture.donor({"mods/selected.jar": MOD_A})
        before, profiles = self.fixture.tree(donor), self.store.all()
        scope = lifecycle.CancellationScope()
        observed = []

        def checkpoint(name, _context):
            if name == "local-source-selected":
                observed.append(name)
                scope.cancel()

        with patch.object(run_input_sources, "_checkpoint", side_effect=checkpoint), lifecycle.bind(scope), \
                self.assertRaises(lifecycle.OperationCancelled):
            self.fixture.create(snapshot)
        self.assertTrue(observed)
        self.assertEqual(self.store.all(), profiles)
        self.assertEqual(self.fixture.tree(donor), before)

    def test_donor_changed_after_match_cannot_publish_a_stale_selection(self):
        snapshot = self.fixture.capture()
        self.fixture.missing(snapshot)
        _pid, donor = self.fixture.donor({"mods/selected.jar": MOD_A})
        source = donor / "mods/selected.jar"
        stamp, wrong, observed = source.stat(), b"X" + MOD_A[1:], []

        def checkpoint(name, _context):
            if name == "local-source-selected" and not observed:
                observed.append(name)
                source.write_bytes(wrong)
                os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))

        with patch.object(run_input_sources, "_checkpoint", side_effect=checkpoint):
            self.assert_rejected(snapshot)
        self.assertTrue(observed)
        self.assertEqual(source.read_bytes(), wrong)

    def test_donor_becoming_busy_during_copy_prevents_publication(self):
        snapshot = self.fixture.capture()
        self.fixture.missing(snapshot)
        donor_id, donor = self.fixture.donor({"mods/selected.jar": MOD_A})
        busy, observed = set(), []

        def checkpoint(name, _context):
            if name == "local-source-read":
                observed.append(name)
                busy.add(donor_id)

        with patch.object(run_input_sources, "_checkpoint", side_effect=checkpoint):
            self.assert_rejected(snapshot, busy=lambda pid: pid in busy)
        self.assertTrue(observed)
        self.assertEqual((donor / "mods/selected.jar").read_bytes(), MOD_A)

    def test_oversized_owned_output_is_rejected_before_reading_beyond_reserved_bytes(self):
        from launcher import run_copy_recovery as recovery

        snapshot = self.fixture.capture()
        missing, = self.fixture.missing(snapshot)
        _pid, donor = self.fixture.donor({"mods/selected.jar": MOD_A})
        profiles, before = self.store.all(), self.fixture.tree(donor)
        copy_id = "8" * 32
        target = self.store.instances / copy_id / "mods/required.jar"
        changed = MOD_A + b"unexpected extra bytes"
        grown, observed_maxima, target_opens = [], [], []
        original_read, original_open = run_manifest._read_file, os.open

        def checkpoint(name, operation_id):
            if name == "file-copied" and operation_id == copy_id and not grown:
                self.assertEqual(target.read_bytes(), MOD_A)
                target.write_bytes(changed)
                grown.append(name)

        def read(path, **kwargs):
            if Path(path) == target:
                observed_maxima.append(kwargs.get("maximum"))
            return original_read(path, **kwargs)

        def open_file(path, flags, *args, **kwargs):
            if grown and Path(path) == target:
                target_opens.append(flags)
            return original_open(path, flags, *args, **kwargs)

        with patch.object(recovery, "_checkpoint", side_effect=checkpoint), \
                patch.object(run_manifest, "_read_file", side_effect=read), \
                patch.object(os, "open", side_effect=open_file), self.assertRaises(ValueError):
            self.fixture.create(snapshot, copy_id=copy_id)
        self.assertEqual(grown, ["file-copied"])
        self.assertEqual(observed_maxima, [len(MOD_A)])
        self.assertEqual(target_opens, [], "An oversized output was opened for an unbudgeted read")
        self.assertEqual(target.read_bytes(), changed, "Uncertain modified output must survive cleanup")
        self.assertEqual(self.fixture.tree(donor), before)
        self.assertEqual(self.store.all(), profiles)
        self.assertEqual(self.store.get("active"), self.fixture.active)
        self.assertFalse(missing.exists())

    def test_profile_entry_and_read_limits_fail_without_partial_publication(self):
        for constant, maximum in (("MAX_PROFILES", 1), ("MAX_ENTRIES", 1), ("MAX_READ_BYTES", len(MOD_A) - 1)):
            with self.subTest(limit=constant):
                fixture = InputFixture(self)
                snapshot = fixture.capture()
                fixture.missing(snapshot)
                _pid, donor = fixture.donor({"mods/a-unmatched.jar": b"X" + MOD_A[1:],
                                            "mods/b-unmatched.jar": b"Y" + MOD_A[1:],
                                            "mods/z-matching.jar": MOD_A})
                profiles, before = fixture.store.all(), fixture.tree(donor)
                with patch.object(run_input_sources, constant, maximum), self.assertRaises((OSError, ValueError)):
                    fixture.create(snapshot)
                self.assertEqual(fixture.store.all(), profiles)
                self.assertEqual(fixture.store.get("active"), fixture.active)
                self.assertEqual(fixture.tree(donor), before)


if __name__ == "__main__":
    unittest.main()
