"""Current-profile inspection stays read-only and never impersonates a launch."""

import copy
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from launcher import execution_configs, execution_neoforge, game, lifecycle
from launcher import run_candidates as candidates, run_manifest
from launcher.store import Store


FABRIC = {"minecraft": "1.21.1", "loader": "fabric", "loaderVersion": "0.16.14",
          "installedId": "fabric-loader-0.16.14-1.21.1"}
MOD = b"observed mod bytes\n"
SEED = (b"attributeAdvancedTooltipDebugInfo = true\n"
        b'logLegacyTagWarnings = "DEV_SHORT"\n'
        b'logUntranslatedItemTagWarnings = "SILENCED"\n'
        b"maxAdhocChannelLimit = 2048\n"
        b"splitPacketMaxSizeLimitMb = 128\n")


class LocalCandidateTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = Store(self.root)
        self.source_count = 0
        self.required = self.capture()

    @staticmethod
    def write(folder, relative, data):
        path = folder / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def capture(self, *, runtime=None, files=None, config=None, shared_paths=()):
        self.source_count += 1
        folder = self.root / "source-inputs" / str(self.source_count)
        folder.mkdir(parents=True)
        for relative, data in (files if files is not None else {"mods/demo.jar": MOD}).items():
            self.write(folder, relative, data)
        runtime = dict(runtime or FABRIC)
        selection = None
        if config is not None:
            self.write(folder, execution_configs.CONFIG_PATH, config)
            selection = execution_configs.select(folder, runtime)
            self.assertIsNotNone(selection)
        return run_manifest.capture(self.root, folder, runtime, configuration=selection,
                                    shared_paths=shared_paths).manifest

    def profile(self, name="Candidate", *, runtime=None, files=None, stamp="full", metadata=True):
        runtime = dict(runtime or FABRIC)
        pid = self.store.create(name, runtime["minecraft"], runtime["loader"])
        folder = self.store.folder(pid)
        for relative, data in (files if files is not None else {"mods/demo.jar": MOD}).items():
            self.write(folder, relative, data)
        if stamp != "absent":
            value = {"version": runtime["minecraft"], "loader": runtime["loader"],
                     "loader_version": runtime["loaderVersion"]}
            if stamp == "full":
                value.update(id=runtime["installedId"], cache=str(self.root / "game-cache"), java=None)
            self.write(folder, candidates.STAMP, json.dumps(value).encode())
        if metadata and stamp == "full":
            value = {"id": runtime["installedId"], "mainClass": "reviewed.fixture.Main", "libraries": []}
            if runtime["loader"] != "vanilla":
                value["inheritsFrom"] = runtime["minecraft"]
            self.write(self.root, self.metadata_name(runtime), json.dumps(value).encode())
        return pid, folder

    @staticmethod
    def metadata_name(runtime):
        installed = runtime["installedId"]
        return "game-cache/versions/" + installed + "/" + installed + ".json"

    def find(self, manifest=None, **kwargs):
        manifest = self.required if manifest is None else manifest
        before = copy.deepcopy(manifest)
        result = candidates.find(self.store, manifest, busy=kwargs.pop("busy", lambda _pid: False), **kwargs)
        self.assertEqual(manifest, before)
        self.assertEqual(result["inspection"], "current-profile")
        self.assertEqual(result["scope"], "selected-inputs")
        self.assertEqual(result["compatibility"], "unconfirmed")
        self.assertIs(result["shareable"], False)
        self.assertIs(result["complete"], False)
        self.assertEqual(result["sourceSnapshotId"], run_manifest.manifest_id(manifest))
        serialized = json.dumps(result)
        for forbidden in ("captured-before-start", "candidateSnapshotId", "revisionId", "receipt"):
            self.assertNotIn(forbidden, serialized)
        return result

    @staticmethod
    def rows(result):
        return {row["profileId"]: row for row in result["rows"]}

    def inventory(self):
        return {path.relative_to(self.root).as_posix():
                (path.stat().st_size, path.stat().st_mtime_ns, path.stat().st_ino,
                 hashlib.sha256(path.read_bytes()).hexdigest())
                for path in self.root.rglob("*") if path.is_file()}

    def test_empty_profile_list_is_a_complete_empty_search(self):
        result = self.find()
        self.assertEqual(result["profileCount"], 0)
        self.assertEqual(result["rows"], [])

    def test_all_matches_are_returned_sorted_and_progress_finishes(self):
        last, _ = self.profile("Zulu")
        first, _ = self.profile("alpha")
        bad, _ = self.profile("Difference", files={"mods/demo.jar": b"other"})
        progress = []

        def status(_message):
            pass

        status.progress = progress.append
        result = self.find(status=status)
        self.assertEqual(result["profileCount"], 3)
        self.assertEqual([row["profileId"] for row in result["rows"]], [first, last, bad])
        self.assertEqual([row["compositionMatch"] for row in result["rows"]], ["exact", "exact", "different"])
        self.assertEqual(progress[-1], {"candidateProgress": {"checked": 3, "total": 3}})
        self.assertEqual([item["candidateProgress"]["checked"] for item in progress], [1, 2, 3])

    def test_search_does_not_write_files_cas_or_launch_or_connect(self):
        pid, folder = self.profile()
        self.write(folder, "saves/Private/level.dat", b"PRIVATE_WORLD")
        self.write(folder, "options.txt", b"PRIVATE_OPTIONS")
        before, profiles = self.inventory(), self.store.all()
        with patch.object(run_manifest, "capture", side_effect=AssertionError("No capture")), \
                patch.object(game, "install", side_effect=AssertionError("No installation")), \
                patch.object(subprocess, "Popen", side_effect=AssertionError("No command")), \
                patch.object(socket, "create_connection", side_effect=AssertionError("No connection")), \
                patch.object(socket.socket, "connect", side_effect=AssertionError("No socket")):
            result = self.find()
        self.assertEqual(self.rows(result)[pid]["compositionMatch"], "exact")
        self.assertEqual(self.inventory(), before)
        self.assertEqual(self.store.all(), profiles)
        self.assertNotIn("PRIVATE_", json.dumps(result))

    def test_same_size_and_mtime_different_content_is_detected(self):
        pid, folder = self.profile()
        path = folder / "mods/demo.jar"
        before = path.stat()
        path.write_bytes(b"changed! mod bytes\n")
        self.assertEqual(path.stat().st_size, before.st_size)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        row = self.rows(self.find())[pid]
        self.assertEqual(row["compositionMatch"], "different")
        self.assertEqual(row["counts"], {"missing": 0, "extra": 0, "changed": 1})
        self.assertEqual(row["differences"]["changed"], ["mods/demo.jar"])

    def test_missing_and_extra_client_mods_are_strict_differences(self):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr("fabric.mod.json", json.dumps({"schemaVersion": 1, "id": "client", "environment": "client"}))
        pid, _ = self.profile(files={"mods/client.jar": output.getvalue()})
        row = self.rows(self.find())[pid]
        self.assertEqual(row["compositionMatch"], "different")
        self.assertEqual(row["counts"], {"missing": 1, "extra": 1, "changed": 0})
        self.assertEqual(row["differences"]["missing"], ["mods/demo.jar"])
        self.assertEqual(row["differences"]["extra"], ["mods/client.jar"])

    def test_known_pin_and_installed_id_differences_are_reported(self):
        other = {**FABRIC, "loaderVersion": "0.16.15", "installedId": "fabric-loader-0.16.15-1.21.1"}
        pid, _ = self.profile(runtime=other)
        row = self.rows(self.find())[pid]
        self.assertEqual(row["compositionMatch"], "different")
        self.assertEqual(row["runtimeDifferences"], ["installedId", "loaderVersion"])
        self.assertEqual(row["counts"], {"missing": 0, "extra": 0, "changed": 0})

    def test_minimal_copy_stamp_is_planned_not_an_installed_identity(self):
        pid, folder = self.profile(stamp="minimal")
        self.write(folder, ".blockharbor-snapshot-copy.json", json.dumps({
            "format": "BlockHarborSnapshotCopy/1", "snapshotId": run_manifest.manifest_id(self.required),
            "scope": "selected-inputs", "compatibility": "unconfirmed", "shareable": False,
        }).encode())
        row = self.rows(self.find())[pid]
        self.assertEqual(row["compositionMatch"], "unknown")
        self.assertIsNone(row["runtime"]["installedId"])
        self.assertEqual(row["runtime"]["loaderVersion"], FABRIC["loaderVersion"])
        self.assertIn("installation-unconfirmed", row["reasons"])
        self.write(folder, "mods/demo.jar", b"provenance cannot hide changed bytes")
        self.assertEqual(self.rows(self.find())[pid]["compositionMatch"], "different")

    def test_absent_stamp_and_missing_pin_cannot_produce_exact(self):
        absent, _ = self.profile("Absent", stamp="absent")
        no_pin, _ = self.profile("No pin", runtime={**FABRIC, "loaderVersion": None})
        rows = self.rows(self.find())
        for pid in (absent, no_pin):
            with self.subTest(pid=pid):
                self.assertEqual(rows[pid]["compositionMatch"], "unknown")
                self.assertIn("candidate:loader-version-unknown", rows[pid]["reasons"])
                self.assertIsNone(rows[pid]["runtime"]["installedId"])

    def test_missing_or_wrong_metadata_does_not_confirm_installation(self):
        pid, _ = self.profile(metadata=False)
        metadata = self.root / self.metadata_name(FABRIC)
        for value in (None, {"id": FABRIC["installedId"], "mainClass": "Main", "libraries": [], "inheritsFrom": "1.20.1"},
                      {"id": FABRIC["installedId"], "mainClass": "", "libraries": [], "inheritsFrom": "1.21.1"}):
            with self.subTest(value=value):
                if value is not None:
                    self.write(self.root, self.metadata_name(FABRIC), json.dumps(value).encode())
                row = self.rows(self.find())[pid]
                self.assertEqual(row["compositionMatch"], "unknown")
                self.assertIsNone(row["runtime"]["installedId"])
        self.assertTrue(metadata.exists())

    def test_foreign_cache_path_is_not_followed(self):
        pid, folder = self.profile()
        stamp = json.loads((folder / candidates.STAMP).read_bytes())
        stamp["cache"] = str(self.root.parent / "PRIVATE_FOREIGN_CACHE")
        self.write(folder, candidates.STAMP, json.dumps(stamp).encode())
        reader, reads = run_manifest._read_file, []

        def observed(path, **kwargs):
            reads.append(path)
            return reader(path, **kwargs)

        with patch.object(run_manifest, "_read_file", side_effect=observed):
            row = self.rows(self.find())[pid]
        self.assertEqual(row["compositionMatch"], "unknown")
        self.assertFalse(any("PRIVATE_FOREIGN_CACHE" in str(path) for path in reads))
        self.assertFalse(any("versions" in path.parts for path in reads))
        self.assertNotIn("PRIVATE_FOREIGN_CACHE", json.dumps(row))

    def test_duplicate_or_oversized_stamp_affects_only_that_profile(self):
        bad, folder = self.profile("Bad stamp")
        good, _ = self.profile("Good stamp")
        for raw in (b'{"version":"1.21.1","version":"PRIVATE_DUPLICATE"}', b" " * (candidates.MAX_STAMP + 1)):
            with self.subTest(size=len(raw)):
                self.write(folder, candidates.STAMP, raw)
                result = self.find()
                self.assertEqual(self.rows(result)[bad]["compositionMatch"], "unavailable")
                self.assertEqual(self.rows(result)[good]["compositionMatch"], "exact")
                self.assertNotIn("PRIVATE_DUPLICATE", json.dumps(result))

    def test_vanilla_identity_is_known_without_a_loader_pin(self):
        runtime = {"minecraft": "1.21.1", "loader": "vanilla", "loaderVersion": None, "installedId": "1.21.1"}
        required = self.capture(runtime=runtime, files={})
        pid, _ = self.profile(runtime=runtime, files={})
        row = self.rows(self.find(required))[pid]
        self.assertEqual(row["compositionMatch"], "exact")
        self.assertEqual(row["reasons"], [])

    def test_mods_only_scope_never_reads_configs_or_other_private_files(self):
        pid, folder = self.profile()
        for relative in (execution_configs.CONFIG_PATH, "config/accounts.json", "scripts/private.zs", "kubejs/server_scripts/private.js",
                         "saves/Home/level.dat", "logs/latest.log", "options.txt"):
            self.write(folder, relative, b"PRIVATE_SECRET")
        reader, reads = run_manifest._read_file, []

        def observed(path, **kwargs):
            reads.append(path)
            self.assertNotIn("config", path.relative_to(self.root).parts)
            self.assertNotIn("scripts", path.relative_to(self.root).parts)
            return reader(path, **kwargs)

        with patch.object(run_manifest, "_read_file", side_effect=observed):
            row = self.rows(self.find())[pid]
        self.assertEqual(row["compositionMatch"], "exact")
        self.assertEqual({path.relative_to(folder).as_posix() for path in reads if path.is_relative_to(folder)},
                         {candidates.STAMP, "mods/demo.jar"})

    def test_m1h_projection_matches_values_and_never_exposes_source_text(self):
        required = self.capture(runtime=execution_neoforge.RUNTIME, config=b"# PRIVATE_SOURCE\n" + SEED)
        pid, folder = self.profile(runtime=execution_neoforge.RUNTIME)
        self.write(folder, execution_configs.CONFIG_PATH, b"# PRIVATE_CANDIDATE\r\n" + SEED.replace(b"DEV_SHORT", b"dev_short"))
        self.write(folder, "config/accounts.json", b"PRIVATE_TOKEN")
        before = self.inventory()
        result = self.find(required)
        row = self.rows(result)[pid]
        self.assertEqual(row["compositionMatch"], "exact")
        self.assertNotIn("PRIVATE_", json.dumps(result))
        self.assertNotIn("maxAdhocChannelLimit", json.dumps(result))
        self.assertEqual(self.inventory(), before)

    def test_m1h_changed_value_is_a_changed_config(self):
        required = self.capture(runtime=execution_neoforge.RUNTIME, config=SEED)
        pid, folder = self.profile(runtime=execution_neoforge.RUNTIME)
        self.write(folder, execution_configs.CONFIG_PATH, SEED.replace(b"128", b"256"))
        row = self.rows(self.find(required))[pid]
        self.assertEqual(row["compositionMatch"], "different")
        self.assertEqual(row["differences"]["changed"], [execution_configs.CONFIG_PATH])

    def test_missing_config_is_different_but_malformed_projection_is_unknown(self):
        required = self.capture(runtime=execution_neoforge.RUNTIME, config=SEED)
        pid, folder = self.profile(runtime=execution_neoforge.RUNTIME)
        missing = self.rows(self.find(required))[pid]
        self.assertEqual(missing["compositionMatch"], "different")
        self.assertEqual(missing["differences"]["missing"], [execution_configs.CONFIG_PATH])
        self.write(folder, execution_configs.CONFIG_PATH, SEED + b'apiKey = "PRIVATE_TOKEN"\n')
        invalid = self.rows(self.find(required))[pid]
        self.assertEqual(invalid["compositionMatch"], "unknown")
        self.assertIn("config-unavailable", invalid["reasons"])
        self.assertEqual(invalid["counts"]["missing"], 0)
        self.assertNotIn("PRIVATE_TOKEN", json.dumps(invalid))

    def test_unknown_policy_and_unreviewed_shared_files_never_grant_reads(self):
        self.profile()
        unknown = copy.deepcopy(self.required)
        unknown["policy"] = "future-policy-v2"
        shared = self.capture(files={"mods/demo.jar": MOD, "scripts/local.zs": b"private script"}, shared_paths=("scripts/local.zs",))
        # M1i capture now grants a reviewed explicit-file policy. A legacy
        # generic manifest must not acquire those new read permissions merely
        # because it happens to contain a config/script-shaped path.
        shared["policy"] = run_manifest.POLICY
        for manifest in (unknown, shared):
            with self.subTest(policy=manifest["policy"]), \
                    patch.object(run_manifest, "_read_file", side_effect=AssertionError("No policy-granted reads")), \
                    self.assertRaises(ValueError):
                self.find(manifest)

    def test_symlinked_file_directory_and_metadata_are_unavailable(self):
        probe = self.root / "symlink-probe"
        try:
            probe.symlink_to(self.root, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("Symlink creation unavailable")
        probe.unlink()
        for number, relative in enumerate(("mods/demo.jar", "mods", candidates.STAMP, "metadata", "instance")):
            with self.subTest(relative=relative):
                runtime = {**FABRIC, "installedId": "fixture-profile-" + str(number)}
                pid, folder = self.profile("Link " + str(number), runtime=runtime)
                path = self.root / self.metadata_name(runtime) if relative == "metadata" else folder if relative == "instance" else folder / relative
                is_directory = path.is_dir()
                target = self.root / ("linked-target-" + str(number))
                path.rename(target)
                path.symlink_to(target, target_is_directory=is_directory)
                self.assertEqual(self.rows(self.find())[pid]["compositionMatch"], "unavailable")

    def test_hardlinked_mod_or_config_cannot_produce_a_match(self):
        required = self.capture(runtime=execution_neoforge.RUNTIME, config=SEED)
        for number, relative in enumerate(("mods/demo.jar", execution_configs.CONFIG_PATH)):
            with self.subTest(relative=relative):
                pid, folder = self.profile("Hardlink " + str(number), runtime=execution_neoforge.RUNTIME)
                self.write(folder, execution_configs.CONFIG_PATH, SEED)
                path = folder / relative
                target = self.root / ("hardlink-source-" + str(number))
                shutil.copyfile(path, target)
                path.unlink()
                try:
                    os.link(target, path)
                except (OSError, NotImplementedError):
                    self.skipTest("Hardlink creation unavailable")
                self.assertEqual(self.rows(self.find(required))[pid]["compositionMatch"], "unavailable")

    def test_change_to_earlier_file_during_scan_is_not_exact(self):
        required = self.capture(files={"mods/a.jar": MOD, "mods/z.jar": MOD})
        pid, folder = self.profile(files={"mods/a.jar": MOD, "mods/z.jar": MOD})
        earlier, later = folder / "mods/a.jar", folder / "mods/z.jar"
        original = earlier.stat()
        reader, changed = run_manifest._read_file, False

        def racing(path, **kwargs):
            nonlocal changed
            result = reader(path, **kwargs)
            if path == later and not changed:
                changed = True
                earlier.write_bytes(b"changed! mod bytes\n")
                os.utime(earlier, ns=(original.st_atime_ns, original.st_mtime_ns))
            return result

        with patch.object(run_manifest, "_read_file", side_effect=racing):
            row = self.rows(self.find(required))[pid]
        self.assertTrue(changed)
        self.assertEqual(row["compositionMatch"], "unavailable")

    def test_metadata_changed_after_initial_read_is_not_exact(self):
        pid, folder = self.profile()
        metadata = self.root / self.metadata_name(FABRIC)
        reader, changed = run_manifest._read_file, False

        def racing(path, **kwargs):
            nonlocal changed
            result = reader(path, **kwargs)
            if path == folder / "mods/demo.jar" and not changed:
                changed = True
                metadata.write_bytes(b'{"id":"replaced"}')
            return result

        with patch.object(run_manifest, "_read_file", side_effect=racing):
            row = self.rows(self.find())[pid]
        self.assertEqual(row["compositionMatch"], "unavailable")
        self.assertEqual(row["reasons"], ["inputs-changed"])

    def test_projected_config_changed_during_recheck_is_not_exact(self):
        required = self.capture(runtime=execution_neoforge.RUNTIME, config=SEED)
        pid, folder = self.profile(runtime=execution_neoforge.RUNTIME)
        config = self.write(folder, execution_configs.CONFIG_PATH, SEED)
        reader, mod_reads = run_manifest._read_file, 0

        def racing(path, **kwargs):
            nonlocal mod_reads
            result = reader(path, **kwargs)
            if path == folder / "mods/demo.jar":
                mod_reads += 1
                if mod_reads == 2:
                    config.write_bytes(SEED.replace(b"128", b"256"))
            return result

        with patch.object(run_manifest, "_read_file", side_effect=racing):
            row = self.rows(self.find(required))[pid]
        self.assertEqual(mod_reads, 2)
        self.assertEqual(row["compositionMatch"], "unavailable")

    def test_new_mod_directory_during_scan_is_not_an_empty_match(self):
        required = self.capture(files={})
        pid, folder = self.profile(files={})
        (folder / "mods").rmdir()
        reader, changed = run_manifest._read_file, False

        def racing(path, **kwargs):
            nonlocal changed
            result = reader(path, **kwargs)
            if path == folder / candidates.STAMP and not changed:
                changed = True
                self.write(folder, "mods/new.jar", MOD)
            return result

        with patch.object(run_manifest, "_read_file", side_effect=racing):
            row = self.rows(self.find(required))[pid]
        self.assertEqual(row["compositionMatch"], "unavailable")

    def test_busy_profiles_are_skipped_before_and_after_reading(self):
        first, _ = self.profile("Already running")
        later, _ = self.profile("Became busy")
        calls = {first: 0, later: 0}

        def busy(pid):
            calls[pid] += 1
            return pid == first or calls[pid] > 1

        rows = self.rows(self.find(busy=busy))
        self.assertEqual(calls[first], 1)
        self.assertEqual(calls[later], 2)
        for row in rows.values():
            self.assertEqual(row["compositionMatch"], "unavailable")
            self.assertEqual(row["reasons"], ["profile-busy"])

    def test_unsupported_runtime_is_not_inspected(self):
        runtime = {"minecraft": "b1.7.3", "loader": "bta", "loaderVersion": None, "installedId": "bta"}
        pid, _ = self.profile(runtime=runtime)
        with patch.object(run_manifest, "_read_file", side_effect=AssertionError("Unsupported profile is not inspected")):
            row = self.rows(self.find())[pid]
        self.assertEqual(row["reasons"], ["unsupported-runtime"])

    def test_cancellation_during_file_read_propagates_without_partial_result(self):
        _, folder = self.profile()
        before = self.inventory()
        scope, reader = lifecycle.CancellationScope(), run_manifest._read_file

        def cancelling(path, **kwargs):
            result = reader(path, **kwargs)
            if path == folder / "mods/demo.jar":
                scope.cancel()
            return result

        with lifecycle.bind(scope), patch.object(run_manifest, "_read_file", side_effect=cancelling), \
                self.assertRaises(lifecycle.OperationCancelled):
            self.find()
        self.assertEqual(self.inventory(), before)

    def test_global_file_and_byte_budgets_abort_instead_of_returning_partial_matches(self):
        self.profile("One")
        self.profile("Two")
        before = self.inventory()
        for limit, value in (("MAX_SCAN_FILES", 7), ("MAX_SCAN_BYTES", 1)):
            with self.subTest(limit=limit), patch.object(candidates, limit, value), self.assertRaises(ValueError):
                self.find()
        self.assertEqual(self.inventory(), before)

    def test_profile_overflow_is_explicit_before_any_profile_reads(self):
        self.profile("One")
        self.profile("Two")
        with patch.object(candidates, "MAX_PROFILES", 1), \
                patch.object(run_manifest, "_read_file", side_effect=AssertionError("No partial inspection")), \
                self.assertRaisesRegex(ValueError, "Поиск не завершён"):
            self.find()

    def test_windows_budget_reserves_the_possible_same_handle_rehash(self):
        budget = candidates._Budget()
        with patch.object(run_manifest, "_WINDOWS", True), patch.object(candidates, "MAX_SCAN_BYTES", 10):
            budget.consume(5)
            self.assertEqual((budget.files, budget.size), (2, 10))
            with self.assertRaises(ValueError):
                budget.consume(1)

    def test_growing_mod_cannot_read_beyond_its_reserved_budget(self):
        pid, folder = self.profile()
        target = folder / "mods/demo.jar"
        reader, seen = run_manifest._read_file, []

        def grow_before_open(path, **kwargs):
            if path == target:
                seen.append(kwargs["maximum"])
                path.write_bytes(MOD * 4)
                with patch.object(run_manifest, "_hash_stream", side_effect=AssertionError("Do not hash unreserved growth")):
                    return reader(path, **kwargs)
            return reader(path, **kwargs)

        with patch.object(run_manifest, "_read_file", side_effect=grow_before_open):
            row = self.rows(self.find())[pid]
        self.assertEqual(seen, [len(MOD)])
        self.assertEqual(row["compositionMatch"], "unavailable")

    def test_small_metadata_read_is_bounded_by_reserved_size_not_schema_ceiling(self):
        target = self.write(self.root, "small.json", b"{}")
        reader = run_manifest._read_file

        def grow_before_open(path, **kwargs):
            self.assertEqual(kwargs["maximum"], 2)
            path.write_bytes(b'{"grown":true}')
            with patch.object(run_manifest, "_hash_stream", side_effect=AssertionError("Do not hash unreserved growth")):
                return reader(path, **kwargs)

        with patch.object(run_manifest, "_read_file", side_effect=grow_before_open), self.assertRaises(ValueError):
            candidates._read_bound(self.root, target, candidates.MAX_METADATA, candidates._Budget())

    def test_projected_config_counts_toward_the_profile_file_limit(self):
        runtime = dict(execution_neoforge.RUNTIME)
        required = self.capture(runtime=runtime, config=SEED)
        pid, folder = self.profile(runtime=runtime, files={"mods/demo.jar": MOD, "mods/extra.jar": MOD})
        self.write(folder, execution_configs.CONFIG_PATH, SEED)
        with patch.object(run_manifest, "MAX_FILES", 2):
            row = self.rows(self.find(required))[pid]
        self.assertEqual(row["compositionMatch"], "unavailable")

    def test_bounded_details_keep_full_counts_and_do_not_expose_hashes_or_paths(self):
        files = {"mods/extra-" + str(index).zfill(2) + ".jar": MOD for index in range(candidates.MAX_DETAILS + 4)}
        pid, _ = self.profile(files=files)
        row = self.rows(self.find())[pid]
        self.assertEqual(row["counts"]["extra"], len(files))
        self.assertEqual(len(row["differences"]["extra"]), candidates.MAX_DETAILS)
        self.assertTrue(row["detailsTruncated"])
        serialized = json.dumps(row)
        for forbidden in (str(self.root), "sha256", "sha512", "source-inputs", hashlib.sha256(MOD).hexdigest()):
            self.assertNotIn(forbidden, serialized)
        with patch.object(candidates, "MAX_DETAIL_BYTES", 1):
            bounded = self.rows(self.find())[pid]
        self.assertEqual(bounded["counts"], row["counts"])
        self.assertTrue(bounded["detailsTruncated"])
        self.assertEqual(bounded["differences"], {"missing": [], "extra": [], "changed": []})

    def test_unrecognized_mod_inputs_preserve_uncertainty(self):
        pid, folder = self.profile()
        self.write(folder, "mods/README.txt", b"not a reviewed mod input")
        self.write(folder, "mods/nested/hidden.jar", MOD)
        row = self.rows(self.find())[pid]
        self.assertEqual(row["compositionMatch"], "unknown")
        self.assertIn("candidate:coverage:unrecognized-mod-inputs", row["reasons"])
        self.assertIn("candidate:coverage:nested-mod-inputs", row["reasons"])

    def test_one_unreadable_mod_keeps_other_profile_results(self):
        bad, folder = self.profile("Unreadable")
        good, _ = self.profile("Readable")
        reader = run_manifest._read_file

        def denied(path, **kwargs):
            if path == folder / "mods/demo.jar":
                raise PermissionError("PRIVATE_PATH: " + str(path))
            return reader(path, **kwargs)

        with patch.object(run_manifest, "_read_file", side_effect=denied):
            result = self.find()
        self.assertEqual(self.rows(result)[bad]["compositionMatch"], "unavailable")
        self.assertEqual(self.rows(result)[good]["compositionMatch"], "exact")
        self.assertNotIn("PRIVATE_PATH", json.dumps(result))

    def test_profile_collection_change_aborts_the_whole_search(self):
        self.profile()
        changed = False

        def status(_message):
            pass

        def progress(_value):
            nonlocal changed
            if not changed:
                changed = True
                self.store.create("Added concurrently", "1.21.1", "fabric")

        status.progress = progress
        with self.assertRaisesRegex(ValueError, "Список сборок изменился"):
            self.find(status=status)


if __name__ == "__main__":
    unittest.main()
