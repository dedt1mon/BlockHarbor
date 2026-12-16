"""Materialization uses retained bytes and publishes only a complete local copy."""

import copy
import hashlib
import io
import json
import os
import shutil
import socket
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from launcher import game, lifecycle, run_manifest, run_materialize
from launcher.store import Store


RUNTIME = {"minecraft": "1.21.1", "loader": "fabric", "loaderVersion": "0.16.14",
           "installedId": "fabric-loader-0.16.14-1.21.1"}


def jar(name="homemade"):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr(zipfile.ZipInfo("fabric.mod.json", date_time=(1980, 1, 1, 0, 0, 0)),
                         json.dumps({"schemaVersion": 1, "id": name, "version": "1.0"}))
        archive.writestr(zipfile.ZipInfo("custom/data.txt", date_time=(1980, 1, 1, 0, 0, 0)),
                         "Made locally; never executed by this test")
    return output.getvalue()


class RunMaterializeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = Store(self.root)
        self.original = self.store.create("Моя сборка", "1.21.1", "fabric")
        self.instance = self.store.folder(self.original)
        self.world = self.put("saves/Home/level.dat", b"original private world")
        self.store.set("nickname", "OriginalPlayer")
        self.store.set("performanceMemory:" + self.original, "4096")
        self.before_profiles = self.store.all()
        self.before_directories = set(self.store.instances.iterdir())

    def put(self, name, data):
        path = self.instance / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def capture(self, *, shared_paths=(), runtime=None):
        return run_manifest.capture(self.root, self.instance, runtime or RUNTIME, shared_paths=shared_paths)

    def create(self, snapshot, *, name="Отдельная копия", status=lambda _message: None, copy_id=None):
        snapshot_id = snapshot.snapshot_id if hasattr(snapshot, "snapshot_id") else snapshot
        return run_materialize.create_profile(self.store, snapshot_id, name=name, status=status, copy_id=copy_id)

    def save_manifest(self, value):
        raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        snapshot_id = hashlib.sha256(raw).hexdigest()
        path = self.root / "run-snapshots/manifests" / (snapshot_id + ".json")
        path.write_bytes(raw)
        return snapshot_id

    def assert_original(self):
        self.assertEqual(self.store.profile(self.original), self.before_profiles[0])
        self.assertEqual(self.world.read_bytes(), b"original private world")
        self.assertEqual(self.store.get("nickname"), "OriginalPlayer")
        self.assertEqual(self.store.get("performanceMemory:" + self.original), "4096")

    def assert_not_published(self):
        self.assert_original()
        self.assertEqual(self.store.all(), self.before_profiles)
        self.assertEqual(set(self.store.instances.iterdir()), self.before_directories)
        self.assertEqual(self.store.get("active"), self.original)

    def assert_retained_unpublished(self, relative, expected):
        from launcher.run_copy_recovery import SnapshotCopies

        self.assert_original()
        self.assertEqual(self.store.all(), self.before_profiles)
        self.assertEqual(self.store.get("active"), self.original)
        folder, = set(self.store.instances.iterdir()) - self.before_directories
        self.assertEqual((folder / relative).read_bytes(), expected)
        result = SnapshotCopies(self.store).discard(folder.name)
        self.assertTrue(result["cancelled"], result)
        self.assertTrue(result["retained"], result)
        self.assertEqual((folder / relative).read_bytes(), expected)
        return folder

    def require_symlink(self):
        probe = self.root / "symlink-probe"
        try:
            probe.symlink_to(self.instance, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("Creating symlinks is unavailable on this host")
        probe.unlink()

    def test_edited_and_deleted_original_files_do_not_change_retained_copy(self):
        first = self.put("mods/homemade.jar", jar())
        second = self.put("mods/other.jar", jar("other"))
        contents = {"mods/homemade.jar": first.read_bytes(), "mods/other.jar": second.read_bytes()}
        snapshot = self.capture()
        first.write_bytes(b"changed source with the same filename")
        second.unlink()
        with patch.object(socket, "create_connection", side_effect=AssertionError("No network")), \
                patch.object(socket.socket, "connect", side_effect=AssertionError("No network")), \
                patch.object(game, "install", side_effect=AssertionError("No automatic runtime installation")):
            result = self.create(snapshot, name="  Моя сборка  ")
        folder = self.store.folder(result["id"])
        self.assertNotEqual(result["id"], self.original)
        self.assertEqual(result, {"id": result["id"], "name": "Моя сборка", "snapshotId": snapshot.snapshot_id,
                                  "fileCount": 2, "byteCount": sum(map(len, contents.values())),
                                  "inputSources": {"format": "BlockHarborCopyInputs/1", "cacheFiles": 2,
                                                   "localFiles": 0, "existingFiles": 0}})
        self.assertEqual(self.store.profile(result["id"])["name"], "Моя сборка")
        for name, data in contents.items():
            self.assertEqual((folder / name).read_bytes(), data)
        self.assertEqual(first.read_bytes(), b"changed source with the same filename")
        self.assertFalse(second.exists())
        self.assert_original()

    def test_copy_remains_available_after_source_mod_directory_is_removed(self):
        self.put("mods/example.jar", jar())
        snapshot = self.capture()
        shutil.rmtree(self.instance / "mods")
        result = self.create(snapshot)
        self.assertEqual((self.store.folder(result["id"]) / "mods/example.jar").read_bytes(), jar())
        self.assertFalse((self.instance / "mods").exists())

    def test_new_files_have_no_shared_inode_with_source_or_retained_objects(self):
        source = self.put("mods/example.jar", jar())
        snapshot = self.capture()
        cached = run_manifest.verified_object(self.root, snapshot.manifest["files"][0])
        result = self.create(snapshot)
        copied = self.store.folder(result["id"]) / "mods/example.jar"
        self.assertEqual(copied.stat().st_nlink, 1)
        self.assertFalse(os.path.samestat(copied.stat(), source.stat()))
        self.assertFalse(os.path.samestat(copied.stat(), cached.stat()))
        original = cached.read_bytes()
        copied.write_bytes(b"edit the independent copy")
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(cached.read_bytes(), original)
        source.write_bytes(b"edit the original")
        self.assertEqual(copied.read_bytes(), b"edit the independent copy")

    def test_only_recorded_shared_files_are_copied_without_private_profile_data(self):
        self.put("mods/example.jar", jar())
        selected = {"config/general.toml": b"shared=true", "defaultconfigs/mod.toml": b"preset=1",
                    "scripts/recipe.zs": b"recipe", "kubejs/server_scripts/recipe.js": b"script"}
        for name, data in selected.items():
            self.put(name, data)
        for name in ("config/personal.json", "config/accounts.json", "options.txt", "servers.dat",
                     "logs/latest.log", "screenshots/private.png", ".blockharbor-builtins.json"):
            self.put(name, b"DO NOT COPY")
        self.put(game.STAMP, json.dumps({"version": "changed", "loader": "forge", "loader_version": "different",
                                       "java": "private-java-path", "cache": "private-cache-path", "id": "old"}).encode())
        snapshot = self.capture(shared_paths=tuple(selected))
        for name in selected:
            (self.instance / name).unlink()
        result = self.create(snapshot)
        folder = self.store.folder(result["id"])
        expected = {"mods/example.jar", game.STAMP, run_materialize.RECEIPT, *selected}
        actual = {path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file()}
        self.assertEqual(actual, expected)
        for name, data in selected.items():
            self.assertEqual((folder / name).read_bytes(), data)
        self.assertEqual(game._record(folder), {"version": "1.21.1", "loader": "fabric", "loader_version": "0.16.14"})
        receipt = json.loads((folder / run_materialize.RECEIPT).read_bytes())
        self.assertEqual(receipt, {"format": "BlockHarborSnapshotCopy/1", "snapshotId": snapshot.snapshot_id,
                                   "scope": "selected-inputs", "compatibility": "unconfirmed", "shareable": False})
        self.assertEqual(self.store.get("performanceMemory:" + result["id"], None), None)
        self.assert_original()

    def test_exact_loader_pin_is_seeded_without_asserting_completed_install(self):
        for loader, pin in (("fabric", "0.16.14"), ("quilt", "0.28.0"), ("forge", "52.0.1"), ("neoforge", "21.1.267")):
            with self.subTest(loader=loader):
                snapshot = self.capture(runtime={**RUNTIME, "loader": loader, "loaderVersion": pin})
                result = self.create(snapshot)
                record = game._record(self.store.folder(result["id"]))
                self.assertEqual(record, {"version": "1.21.1", "loader": loader, "loader_version": pin})
                self.assertFalse({"id", "cache", "java", "cleanroomRecipe"} & set(record))

    def test_vanilla_empty_selection_is_an_explicit_independent_profile(self):
        snapshot = self.capture(runtime={"minecraft": "1.21.1", "loader": "vanilla", "loaderVersion": None,
                                         "installedId": "1.21.1"})
        result = self.create(snapshot)
        self.assertEqual((result["fileCount"], result["byteCount"]), (0, 0))
        folder = self.store.folder(result["id"])
        self.assertEqual(game._record(folder), {"version": "1.21.1", "loader": "vanilla", "loader_version": None})
        self.assertFalse((folder / "saves").exists())

    def test_capability_rejects_unknown_or_incomplete_inputs_with_stable_reasons(self):
        base = self.capture().manifest
        self.assertEqual(run_materialize.capability(base), {"supported": True, "reason": None})
        cases = []
        value = copy.deepcopy(base)
        value["policy"] = "future-policy"
        cases.append((value, "unsupported-policy"))
        for key in ("mods", "configs", "scripts", "runtime", "world"):
            value = copy.deepcopy(base)
            value["coverage"][key] = "future-scope"
            cases.append((value, "unsupported-coverage"))
        for loader in ("bta", "cleanroom"):
            value = copy.deepcopy(base)
            value["runtime"]["loader"] = loader
            cases.append((value, "unsupported-runtime"))
        value = copy.deepcopy(base)
        value["runtime"]["loaderVersion"] = None
        cases.append((value, "missing-loader-version"))
        value = copy.deepcopy(base)
        value["coverage"]["issues"] = ["nested-mod-inputs"]
        cases.append((value, "incomplete-inputs"))
        for value, reason in cases:
            with self.subTest(reason=reason, value=value):
                before = copy.deepcopy(value)
                self.assertEqual(run_materialize.capability(value), {"supported": False, "reason": reason})
                self.assertEqual(value, before)
                with self.assertRaises(ValueError):
                    self.create(self.save_manifest(value))
                self.assert_not_published()
        for value in (None, {}, {**base, "shareable": True}, {**base, "coverage": {**base["coverage"], "complete": True}}):
            with self.subTest(invalid=value):
                self.assertEqual(run_materialize.capability(value), {"supported": False, "reason": "invalid-snapshot"})

    def test_missing_without_idle_donors_and_corrupt_cas_do_not_publish_a_partial_profile(self):
        self.put("mods/a.jar", b"first")
        self.put("mods/b.jar", b"second")
        snapshot = self.capture()
        entry = snapshot.manifest["files"][1]
        cached = run_manifest.verified_object(self.root, entry)
        cached.write_bytes(b"broken")
        with self.assertRaises(ValueError):
            self.create(snapshot)
        self.assert_retained_unpublished("mods/b.jar", b"broken")
        self.before_directories = set(self.store.instances.iterdir())
        cached.unlink()
        with self.assertRaises(ValueError):
            run_materialize.create_profile(self.store, snapshot.snapshot_id, name="Нет доступного источника",
                                           busy=lambda _profile_id: True)
        self.assert_not_published()

    def test_sha512_mismatch_cannot_be_hidden_by_matching_sha256(self):
        self.put("mods/example.jar", b"mod")
        value = self.capture().manifest
        value["files"][0]["sha512"] = "0" * 128
        with self.assertRaises(ValueError):
            self.create(self.save_manifest(value))
        self.assert_retained_unpublished("mods/example.jar", b"mod")

    def test_modified_saved_manifest_is_reread_and_rejected(self):
        snapshot = self.capture()
        path = self.root / "run-snapshots/manifests" / (snapshot.snapshot_id + ".json")
        path.write_text(path.read_text() + " ")
        with self.assertRaises(ValueError):
            self.create(snapshot)
        self.assert_not_published()

    def test_private_and_traversal_paths_in_corrupted_manifest_are_rejected(self):
        self.put("mods/example.jar", b"mod")
        base = self.capture().manifest
        for path in ("../escape.jar", "mods/../escape.jar", "mods\\escape.jar", "config/accounts.json",
                     "saves/Home/level.dat", ".blockharbor-install.json", "mods/example.jar/child"):
            with self.subTest(path=path):
                value = copy.deepcopy(base)
                value["files"][0]["path"] = path
                with self.assertRaises(ValueError):
                    self.create(self.save_manifest(value))
                self.assert_not_published()

    def test_cancel_between_files_removes_unpublished_profile(self):
        self.put("mods/a.jar", b"first")
        self.put("mods/b.jar", b"second")
        snapshot = self.capture()
        scope = lifecycle.CancellationScope()
        original = run_manifest.copy_verified_object

        def cancel_after_first(*args, **kwargs):
            result = original(*args, **kwargs)
            scope.cancel()
            return result

        with lifecycle.bind(scope), patch.object(run_manifest, "copy_verified_object", side_effect=cancel_after_first), \
                self.assertRaises(lifecycle.OperationCancelled):
            self.create(snapshot)
        self.assert_not_published()

    def test_cancel_before_final_verification_cannot_publish_profile(self):
        self.put("mods/example.jar", b"mod")
        snapshot = self.capture()
        scope = lifecycle.CancellationScope()

        def status(message):
            if message.startswith("Проверяем"):
                scope.cancel()

        with lifecycle.bind(scope), self.assertRaises(lifecycle.OperationCancelled):
            self.create(snapshot, status=status)
        self.assert_not_published()

    def test_cancellation_after_store_commit_does_not_report_a_created_profile_as_failed(self):
        from launcher import run_copy_recovery

        self.put("mods/example.jar", b"mod")
        snapshot = self.capture()
        scope = lifecycle.CancellationScope()
        committed = []
        original = run_copy_recovery._checkpoint

        def cancel_after_commit(name, copy_id):
            if name == "committed":
                committed.append(copy_id)
                scope.cancel()
            return original(name, copy_id)

        with lifecycle.bind(scope), patch.object(run_copy_recovery, "_checkpoint", side_effect=cancel_after_commit):
            result = self.create(snapshot)
        self.assertEqual(committed, [result["id"]])
        self.assertEqual((self.store.folder(result["id"]) / "mods/example.jar").read_bytes(), b"mod")
        self.assertEqual(self.store.get("active"), result["id"])

    def test_write_failure_and_insufficient_space_leave_no_ghost_profiles(self):
        self.put("mods/example.jar", b"mod")
        snapshot = self.capture()
        with patch.object(run_manifest.os, "fsync", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.create(snapshot)
        self.assert_not_published()
        with patch.object(shutil, "disk_usage", return_value=SimpleNamespace(free=0)), self.assertRaises(ValueError):
            self.create(snapshot)
        self.assert_not_published()

    def test_late_corruption_of_an_earlier_copy_is_detected_before_publication(self):
        self.put("mods/a.jar", b"first")
        self.put("mods/b.jar", b"second")
        snapshot = self.capture()
        original = run_manifest.copy_verified_object

        def copy_then_corrupt(root, row, target, **kwargs):
            result = original(root, row, target, **kwargs)
            if row["path"] == "mods/b.jar":
                (target.parent / "a.jar").write_bytes(b"other")
            return result

        with patch.object(run_manifest, "copy_verified_object", side_effect=copy_then_corrupt), self.assertRaises(ValueError):
            self.create(snapshot)
        self.assert_original()
        self.assertEqual(self.store.all(), self.before_profiles)
        self.assertEqual(self.store.get("active"), self.original)
        folder, = set(self.store.instances.iterdir()) - self.before_directories
        self.assertEqual((folder / "mods/a.jar").read_bytes(), b"other")

    def test_unexpected_files_and_modified_provenance_prevent_publication(self):
        self.put("mods/example.jar", b"mod")
        snapshot = self.capture()
        for variant in ("extra", "receipt", "stamp"):
            with self.subTest(variant=variant):
                before_directories = set(self.store.instances.iterdir())
                changed = {}
                def status(message):
                    if message.startswith("Проверяем"):
                        folder, = set(self.store.instances.iterdir()) - before_directories
                        if variant == "extra":
                            changed["path"], changed["bytes"] = folder / "unselected.txt", b"not selected"
                        elif variant == "receipt":
                            changed["path"], changed["bytes"] = folder / run_materialize.RECEIPT, b'{"shareable":true}'
                        else:
                            changed["path"], changed["bytes"] = folder / game.STAMP, b'{"java":"unselected-java"}'
                        changed["path"].write_bytes(changed["bytes"])
                with self.assertRaises(ValueError):
                    self.create(snapshot, status=status)
                self.assert_original()
                self.assertEqual(self.store.all(), self.before_profiles)
                self.assertEqual(self.store.get("active"), self.original)
                self.assertEqual(changed["path"].read_bytes(), changed["bytes"])

    def test_cas_symlink_and_destination_directory_symlink_are_rejected(self):
        self.require_symlink()
        source = self.put("mods/example.jar", b"mod")
        snapshot = self.capture()
        cached = run_manifest.verified_object(self.root, snapshot.manifest["files"][0])
        cached.unlink()
        cached.symlink_to(source)
        with self.assertRaises(ValueError):
            self.create(snapshot)
        self.assert_not_published()
        cached.unlink()
        cached.write_bytes(b"mod")
        outside = self.root / "outside"
        outside.mkdir()
        sentinel = outside / "existing.txt"
        sentinel.write_bytes(b"keep outside")
        original = run_manifest.copy_verified_object

        def redirected(root, row, target, **kwargs):
            target.parent.rmdir()
            target.parent.symlink_to(outside, target_is_directory=True)
            return original(root, row, target, **kwargs)

        with patch.object(run_manifest, "copy_verified_object", side_effect=redirected), self.assertRaises(ValueError):
            self.create(snapshot)
        self.assertEqual(list(outside.iterdir()), [sentinel])
        self.assertEqual(sentinel.read_bytes(), b"keep outside")
        self.assert_original()
        self.assertEqual(self.store.all(), self.before_profiles)
        self.assertEqual(self.store.get("active"), self.original)
        folder, = set(self.store.instances.iterdir()) - self.before_directories
        self.assertTrue((folder / "mods").is_symlink())

    def test_hardlinked_cas_is_rejected(self):
        source = self.put("mods/example.jar", b"mod")
        snapshot = self.capture()
        cached = run_manifest.verified_object(self.root, snapshot.manifest["files"][0])
        cached.unlink()
        os.link(source, cached)
        with self.assertRaises(ValueError):
            self.create(snapshot)
        self.assert_not_published()

    def test_profile_id_collision_never_overwrites_existing_build(self):
        self.put("mods/example.jar", b"mod")
        snapshot = self.capture()
        with self.assertRaises((FileExistsError, ValueError)):
            self.create(snapshot, copy_id=self.original)
        self.assert_not_published()
        self.assertEqual((self.instance / "mods/example.jar").read_bytes(), b"mod")

    def test_redirected_instance_namespace_is_rejected_before_any_profile_write(self):
        snapshot = self.capture()
        other = self.root / "other-instances"
        other.mkdir()
        with patch.object(self.store, "instances", other), self.assertRaises(ValueError):
            self.create(snapshot)
        self.assertEqual(list(other.iterdir()), [])
        self.assert_not_published()

    def test_created_copy_uses_ordinary_profile_recovery_and_removal(self):
        self.put("mods/example.jar", b"mod")
        snapshot = self.capture()
        result = self.create(snapshot)
        copied_id = result["id"]
        self.store.move_profile(copied_id)
        self.assertFalse((self.store.instances / copied_id).exists())
        self.assertEqual((self.store.deleted_instances / copied_id / "mods/example.jar").read_bytes(), b"mod")
        self.store.move_profile(copied_id, restore=True)
        self.assertEqual((self.store.folder(copied_id) / "mods/example.jar").read_bytes(), b"mod")
        self.assert_original()


if __name__ == "__main__":
    unittest.main()
