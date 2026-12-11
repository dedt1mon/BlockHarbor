"""A search match is re-read before it can be offered for ordinary selection."""

import copy
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from launcher import execution_configs, execution_neoforge, game, lifecycle
from launcher import run_candidates as candidates, run_manifest
from launcher.store import Store


RUNTIME = dict(execution_neoforge.RUNTIME)
MOD = b"selected local candidate bytes\n"
SEED = (b"attributeAdvancedTooltipDebugInfo = true\n"
        b'logLegacyTagWarnings = "DEV_SHORT"\n'
        b'logUntranslatedItemTagWarnings = "SILENCED"\n'
        b"maxAdhocChannelLimit = 2048\n"
        b"splitPacketMaxSizeLimitMb = 128\n")


def write_bytes(root, relative, data):
    path = Path(root) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


class CandidateFixture:
    """Shared plain helper; importing it does not collect another test suite."""

    def __init__(self, store):
        self.store, self.root = store, Path(store.root)
        self.original = store.create("Текущая сборка", RUNTIME["minecraft"], RUNTIME["loader"])
        self.source = store.folder(self.original)
        write_bytes(self.source, "mods/selected.jar", MOD)
        write_bytes(self.source, execution_configs.CONFIG_PATH, SEED)
        selection = execution_configs.select(self.source, RUNTIME)
        self.snapshot = run_manifest.capture(self.root, self.source, RUNTIME, configuration=selection)
        self.manifest = self.snapshot.manifest
        self.pid, self.folder = self.profile()
        self.store.set("active", self.original)

    def profile(self, name="Совпадающая местная сборка", *, data=MOD, config=SEED):
        pid = self.store.create(name, RUNTIME["minecraft"], RUNTIME["loader"])
        folder = self.store.folder(pid)
        write_bytes(folder, "mods/selected.jar", data)
        write_bytes(folder, execution_configs.CONFIG_PATH, config)
        write_bytes(folder, "saves/Private/level.dat", b"private user world")
        write_bytes(folder, "options.txt", b"private user options")
        write_bytes(folder, game.STAMP, json.dumps({
            "version": RUNTIME["minecraft"], "loader": RUNTIME["loader"],
            "loader_version": RUNTIME["loaderVersion"], "id": RUNTIME["installedId"],
            "cache": str(self.root / "game-cache"), "java": None,
        }).encode())
        installed = RUNTIME["installedId"]
        write_bytes(self.root, "game-cache/versions/" + installed + "/" + installed + ".json",
                    json.dumps({"id": installed, "inheritsFrom": RUNTIME["minecraft"],
                                "mainClass": "owned.fixture.Main", "libraries": []}).encode())
        return pid, folder

    def payload_inventory(self):
        result = {}
        roots = (self.root / "instances", self.root / "game-cache", run_manifest.storage_directory(self.root))
        for root in roots:
            for path in root.rglob("*"):
                if path.is_file():
                    info = path.stat()
                    result[path.relative_to(self.root).as_posix()] = (
                        info.st_size, info.st_mtime_ns, info.st_ino, hashlib.sha256(path.read_bytes()).hexdigest())
        return result


class CandidateRecheckTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = Store(self.root)
        self.fixture = CandidateFixture(self.store)

    def recheck(self, *, pid=None, manifest=None, **kwargs):
        return candidates.recheck(
            self.store, self.fixture.manifest if manifest is None else manifest,
            self.fixture.pid if pid is None else pid,
            busy=kwargs.pop("busy", lambda _pid: False), **kwargs,
        )

    def test_exact_result_is_bounded_current_evidence_without_side_effects(self):
        before = self.fixture.payload_inventory()
        profiles, active = self.store.all(), self.store.get("active")
        manifest = copy.deepcopy(self.fixture.manifest)
        with patch.object(game, "install", side_effect=AssertionError("No installer")), \
                patch.object(game, "launch", side_effect=AssertionError("No game")), \
                patch.object(game, "launch_local", side_effect=AssertionError("No game")), \
                patch.object(subprocess, "Popen", side_effect=AssertionError("No process")), \
                patch.object(socket.socket, "connect", side_effect=AssertionError("No network")), \
                patch.object(run_manifest, "capture", side_effect=AssertionError("No new snapshot")), \
                patch.object(run_manifest, "copy_verified_object", side_effect=AssertionError("No copy")):
            result = self.recheck()
        self.assertEqual(result, {
            "format": "BlockHarborCandidateRecheck/1", "sourceSnapshotId": self.fixture.snapshot.snapshot_id,
            "profileId": self.fixture.pid, "name": self.store.profile(self.fixture.pid)["name"],
            "runtime": RUNTIME, "compositionMatch": "exact", "scope": "selected-inputs",
            "compatibility": "unconfirmed", "shareable": False, "complete": False,
        })
        self.assertEqual(self.fixture.manifest, manifest)
        self.assertEqual(self.fixture.payload_inventory(), before)
        self.assertEqual(self.store.all(), profiles)
        self.assertEqual(self.store.get("active"), active)
        for private in (str(self.root), "private user", "sha256", "sha512", "saves/"):
            self.assertNotIn(private, json.dumps(result))

    def test_only_selected_profile_is_inspected_even_with_unreadable_other_profiles(self):
        _, other = self.fixture.profile("Не выбранная сборка")
        self.store.set("active", self.fixture.original)
        reader, read = run_manifest._read_file, []

        def selected_only(path, **kwargs):
            if other in path.parents:
                self.fail("Recheck must not scan an unrelated profile")
            read.append(path)
            return reader(path, **kwargs)

        with patch.object(candidates, "_profiles", side_effect=AssertionError("No all-profile enumeration")), \
                patch.object(run_manifest, "_read_file", side_effect=selected_only):
            result = self.recheck()
        self.assertEqual(result["profileId"], self.fixture.pid)
        self.assertGreaterEqual(read.count(self.fixture.folder / "mods/selected.jar"), 2)

    def test_changed_bytes_with_original_name_size_and_mtime_are_rejected(self):
        path = self.fixture.folder / "mods/selected.jar"
        original = path.stat()
        path.write_bytes(b"x" * len(MOD))
        os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))
        self.assertEqual(path.stat().st_size, original.st_size)
        self.assertEqual(path.stat().st_mtime_ns, original.st_mtime_ns)
        before = self.fixture.payload_inventory()
        with self.assertRaises(ValueError):
            self.recheck()
        self.assertEqual(self.fixture.payload_inventory(), before)
        self.assertEqual(self.store.get("active"), self.fixture.original)

    def test_missing_extra_unknown_and_unconfirmed_inputs_never_become_exact(self):
        def change_pin(folder):
            stamp = json.loads((folder / game.STAMP).read_text())
            stamp["loader_version"] = "21.1.999"
            (folder / game.STAMP).write_text(json.dumps(stamp))

        changes = {
            "missing": lambda f: (f / "mods/selected.jar").unlink(),
            "extra": lambda f: write_bytes(f, "mods/additional-client.jar", b"extra"),
            "unknown": lambda f: write_bytes(f, "mods/README.txt", b"unselected input"),
            "wrong-pin": change_pin,
            "missing-stamp": lambda f: (f / game.STAMP).unlink(),
            "invalid-stamp": lambda f: (f / game.STAMP).write_bytes(b"{invalid"),
            "changed-config": lambda f: (f / execution_configs.CONFIG_PATH).write_bytes(SEED.replace(b"128", b"256")),
            "invalid-config": lambda f: (f / execution_configs.CONFIG_PATH).write_bytes(b"[invalid"),
        }
        for label, change in changes.items():
            with self.subTest(change=label):
                pid, folder = self.fixture.profile(label)
                change(folder)
                self.store.set("active", self.fixture.original)
                before = self.fixture.payload_inventory()
                with self.assertRaises(ValueError):
                    self.recheck(pid=pid)
                self.assertEqual(self.fixture.payload_inventory(), before)
                self.assertEqual(self.store.get("active"), self.fixture.original)

    def test_unreadable_file_is_an_explained_failure_without_private_path(self):
        reader = run_manifest._read_file

        def denied(path, **kwargs):
            if path == self.fixture.folder / "mods/selected.jar":
                raise PermissionError("PRIVATE_ERROR: " + str(path))
            return reader(path, **kwargs)

        with patch.object(run_manifest, "_read_file", side_effect=denied), self.assertRaises(ValueError) as caught:
            self.recheck()
        self.assertTrue(str(caught.exception))
        self.assertNotIn(str(self.root), str(caught.exception))
        self.assertNotIn("PRIVATE_ERROR", str(caught.exception))

    def test_deleted_or_moved_profile_is_not_recreated(self):
        for operation in ("deleted", "moved"):
            with self.subTest(operation=operation):
                pid, folder = self.fixture.profile(operation)
                if operation == "deleted":
                    self.store.move_profile(pid)
                    destination = self.store.deleted_instances / pid
                else:
                    destination = self.root / (operation + "-candidate")
                    folder.rename(destination)
                self.store.set("active", self.fixture.original)
                with self.assertRaises(ValueError):
                    self.recheck(pid=pid)
                self.assertFalse(folder.exists())
                self.assertEqual((destination / "mods/selected.jar").read_bytes(), MOD)
                self.assertEqual(self.store.get("active"), self.fixture.original)

    def test_busy_before_or_after_reading_never_returns_an_exact_choice(self):
        with patch.object(run_manifest, "_read_file", side_effect=AssertionError("Busy profile must not be read")), \
                self.assertRaises(ValueError):
            self.recheck(busy=lambda _pid: True)
        calls = []

        def became_busy(pid):
            calls.append(pid)
            return len(calls) > 1

        with self.assertRaises(ValueError):
            self.recheck(busy=became_busy)
        self.assertGreaterEqual(len(calls), 2)

    def test_mod_changed_during_config_read_cannot_be_trusted_as_new_baseline(self):
        target = self.fixture.folder / "mods/selected.jar"
        config = self.fixture.folder / execution_configs.CONFIG_PATH
        reader, changed = run_manifest._read_file, False
        original = target.stat()

        def racing(path, **kwargs):
            nonlocal changed
            result = reader(path, **kwargs)
            if path == config and not changed:
                changed = True
                target.write_bytes(b"x" * len(MOD))
                os.utime(target, ns=(original.st_atime_ns, original.st_mtime_ns))
            return result

        with patch.object(run_manifest, "_read_file", side_effect=racing), self.assertRaises(ValueError):
            self.recheck()
        self.assertTrue(changed)

    def test_projected_config_changed_during_mod_recheck_is_rejected(self):
        mod = self.fixture.folder / "mods/selected.jar"
        config = self.fixture.folder / execution_configs.CONFIG_PATH
        reader, reads = run_manifest._read_file, 0

        def racing(path, **kwargs):
            nonlocal reads
            result = reader(path, **kwargs)
            if path == mod:
                reads += 1
                if reads == 2:
                    config.write_bytes(SEED.replace(b"128", b"256"))
            return result

        with patch.object(run_manifest, "_read_file", side_effect=racing), self.assertRaises(ValueError):
            self.recheck()
        self.assertEqual(reads, 2)

    def test_private_config_comments_and_world_data_do_not_prevent_selected_match(self):
        config = self.fixture.folder / execution_configs.CONFIG_PATH
        config.write_bytes(SEED + b"# private local comment\n")
        write_bytes(self.fixture.folder, "config/client-personal.toml", b"private = true\n")
        before = self.fixture.payload_inventory()
        self.assertEqual(self.recheck()["compositionMatch"], "exact")
        self.assertEqual(self.fixture.payload_inventory(), before)

    def test_shared_hardlinked_mod_is_rejected_without_touching_either_name(self):
        target = self.fixture.folder / "mods/selected.jar"
        linked = self.root / "shared-selected.jar"
        os.link(target, linked)
        with self.assertRaises(ValueError):
            self.recheck()
        self.assertEqual(target.read_bytes(), MOD)
        self.assertEqual(linked.read_bytes(), MOD)

    def test_bounded_recheck_honors_cancellation_and_resource_limits(self):
        before = self.fixture.payload_inventory()
        for limit in ("MAX_SCAN_FILES", "MAX_SCAN_BYTES"):
            with self.subTest(limit=limit), patch.object(candidates, limit, 1), self.assertRaises(ValueError):
                self.recheck()
        scope, reader = lifecycle.CancellationScope(), run_manifest._read_file

        def cancelling(path, **kwargs):
            result = reader(path, **kwargs)
            if path == self.fixture.folder / "mods/selected.jar":
                scope.cancel()
            return result

        with lifecycle.bind(scope), patch.object(run_manifest, "_read_file", side_effect=cancelling), \
                self.assertRaises(lifecycle.OperationCancelled):
            self.recheck()
        self.assertEqual(self.fixture.payload_inventory(), before)

    def test_invalid_profile_ids_or_unsupported_policy_do_not_authorize_reads(self):
        manifest = copy.deepcopy(self.fixture.manifest)
        manifest["policy"] = "unknown-future-policy"
        with patch.object(run_manifest, "_read_file", side_effect=AssertionError("No ungranted file reads")):
            for pid in (True, [], "../outside", "a" * 31, "A" * 32, "f" * 32):
                with self.subTest(profile=pid), self.assertRaises(ValueError):
                    self.recheck(pid=pid)
            with self.assertRaises(ValueError):
                self.recheck(manifest=manifest)


if __name__ == "__main__":
    unittest.main()
