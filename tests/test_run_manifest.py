"""Captured launch inputs remain honest, bounded and independent of live files."""

import copy
import hashlib
import io
import json
import os
import socket
import tempfile
import time
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from launcher import lifecycle, run_manifest as manifests


RUNTIME = {"minecraft": "1.21.1", "loader": "fabric", "loaderVersion": "0.16.14",
           "installedId": "fabric-loader-0.16.14-1.21.1"}


def archive(metadata=None, **extra):
    result = io.BytesIO()
    with zipfile.ZipFile(result, "w") as output:
        if metadata is not None:
            output.writestr("fabric.mod.json", json.dumps(metadata))
        for name, value in extra.items():
            output.writestr(name, value)
    return result.getvalue()


def row(path="mods/example.jar", data=b"mod", kind="mod", role="unknown"):
    return {"path": path, "kind": kind, "role": role, "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(), "sha512": hashlib.sha512(data).hexdigest()}


def document(files=(), **runtime):
    return {"format": "BlockHarborRunManifest/1", "capture": "captured-before-start", "shareable": False,
            "policy": "explicit-inputs-v1", "runtime": {**RUNTIME, **runtime},
            "coverage": {"mods": "top-level-archives", "configs": "explicit", "scripts": "explicit",
                         "runtime": "identity-only", "world": "not-captured", "complete": False, "issues": []},
            "files": list(files)}


class RunManifestTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.instance = self.root / "instances" / ("a" * 32)
        self.instance.mkdir(parents=True)
        self.runtime = dict(RUNTIME)

    @staticmethod
    def put(root, name, data):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def capture(self, **kwargs):
        return manifests.capture(self.root, self.instance, self.runtime, **kwargs)

    def saved(self):
        folder = self.root / "run-snapshots" / "manifests"
        return sorted(folder.glob("*.json")) if folder.exists() else []

    def staged(self):
        return list((self.root / "run-snapshots").glob("run-snapshot-*"))

    def test_actual_slot_bytes_are_retained_instead_of_original_profile(self):
        self.put(self.instance, "mods/example.jar", b"original profile bytes")
        slot = self.root / "game-runs" / ("a" * 32) / "slot-1"
        source = self.put(slot, "mods/example.jar", b"actual second window bytes")
        captured = manifests.capture(self.root, slot, self.runtime)
        entry = captured.manifest["files"][0]
        target = manifests.verified_object(self.root, entry)
        self.assertEqual(target.read_bytes(), b"actual second window bytes")
        self.assertFalse(os.path.samestat(source.stat(), target.stat()))
        self.assertEqual(target.stat().st_nlink, 1)
        self.assertEqual(manifests.read_manifest(self.root, captured.snapshot_id), captured.manifest)
        self.assertEqual(captured.snapshot_id, manifests.manifest_id(captured.manifest))
        self.assertEqual(self.staged(), [])

    def test_copy_object_checks_same_open_bytes_and_creates_independent_file(self):
        source = self.put(self.instance, "mods/example.jar", b"original retained bytes")
        captured = self.capture()
        entry = captured.manifest["files"][0]
        target = self.root / "materialized.jar"
        with patch.object(manifests, "verified_object", side_effect=AssertionError("No check-then-reopen")):
            result = manifests.copy_verified_object(self.root, entry, target)
        cached = manifests.verified_object(self.root, entry)
        self.assertEqual(result, target)
        self.assertEqual(target.read_bytes(), source.read_bytes())
        self.assertEqual(target.stat().st_nlink, 1)
        self.assertFalse(os.path.samestat(target.stat(), cached.stat()))
        self.assertFalse(os.path.samestat(target.stat(), source.stat()))
        target.write_bytes(b"independent edited profile")
        self.assertEqual(cached.read_bytes(), b"original retained bytes")

    def test_copy_object_does_not_overwrite_or_remove_existing_destination(self):
        self.put(self.instance, "mods/example.jar", b"mod")
        entry = self.capture().manifest["files"][0]
        target = self.put(self.root, "existing.jar", b"my existing file")
        with self.assertRaises(FileExistsError):
            manifests.copy_verified_object(self.root, entry, target)
        self.assertEqual(target.read_bytes(), b"my existing file")
        directory = self.root / "existing-directory"
        directory.mkdir()
        with self.assertRaises(OSError):
            manifests.copy_verified_object(self.root, entry, directory)
        self.assertTrue(directory.is_dir())

    def test_copy_object_checks_both_hashes_and_removes_partial_copy(self):
        self.put(self.instance, "mods/example.jar", b"mod")
        entry = self.capture().manifest["files"][0]
        target = self.root / "materialized.jar"
        entry["sha512"] = "0" * 128
        with self.assertRaises(ValueError):
            manifests.copy_verified_object(self.root, entry, target)
        self.assertFalse(target.exists())

    def test_copy_object_bounds_read_by_declared_size(self):
        self.put(self.instance, "mods/example.jar", b"mod")
        entry = self.capture().manifest["files"][0]
        cached = manifests.verified_object(self.root, entry)
        cached.write_bytes(b"oversized retained object")
        target = self.root / "materialized.jar"
        with patch.object(manifests, "_hash_stream", side_effect=AssertionError("Must reject before reading")), \
                self.assertRaises(ValueError):
            manifests.copy_verified_object(self.root, entry, target)
        self.assertFalse(target.exists())

    def test_copy_object_cancellation_and_disk_error_remove_only_new_file(self):
        self.put(self.instance, "mods/example.jar", b"mod")
        entry = self.capture().manifest["files"][0]
        target = self.root / "materialized.jar"

        def cancelled(_source, *, output, **_kwargs):
            output.write(b"partial")
            raise lifecycle.OperationCancelled("cancelled copy")

        with patch.object(manifests, "_read_file", side_effect=cancelled), \
                self.assertRaises(lifecycle.OperationCancelled):
            manifests.copy_verified_object(self.root, entry, target)
        self.assertFalse(target.exists())
        with patch.object(manifests.os, "fsync", side_effect=OSError("disk full")), self.assertRaises(OSError):
            manifests.copy_verified_object(self.root, entry, target)
        self.assertFalse(target.exists())

    def test_copy_object_refuses_source_replacement_before_open(self):
        self.put(self.instance, "mods/example.jar", b"first")
        entry = self.capture().manifest["files"][0]
        cached = manifests.verified_object(self.root, entry)
        target = self.root / "materialized.jar"
        original = os.open

        def replace(path, flags, *args, **kwargs):
            if Path(path) == cached:
                cached.rename(cached.with_suffix(".old"))
                cached.write_bytes(b"other")
            return original(path, flags, *args, **kwargs)

        with patch.object(manifests.os, "open", side_effect=replace), self.assertRaises(ValueError):
            manifests.copy_verified_object(self.root, entry, target)
        self.assertFalse(target.exists())

    def test_copy_object_failed_cleanup_preserves_replacement_by_another_writer(self):
        self.put(self.instance, "mods/example.jar", b"mod")
        entry = self.capture().manifest["files"][0]
        target = self.root / "materialized.jar"

        def replace(_source, *, output, **_kwargs):
            output.close()
            target.rename(target.with_suffix(".previous"))
            target.write_bytes(b"another writer")
            raise ValueError("source failure after destination replacement")

        with patch.object(manifests, "_read_file", side_effect=replace), self.assertRaises(ValueError):
            manifests.copy_verified_object(self.root, entry, target)
        self.assertEqual(target.read_bytes(), b"another writer")

    def test_identical_content_has_same_id_in_another_folder_and_deduplicates_objects(self):
        self.put(self.instance, "mods/first.jar", b"same bytes")
        self.put(self.instance, "mods/second.jar", b"same bytes")
        first = self.capture()
        other = self.root / "another-instance"
        self.put(other, "mods/second.jar", b"same bytes")
        self.put(other, "mods/first.jar", b"same bytes")
        second = manifests.capture(self.root, other, self.runtime)
        self.assertEqual(first.snapshot_id, second.snapshot_id)
        self.assertEqual(len(list((self.root / "run-snapshots/objects/sha256").iterdir())), 1)
        self.assertEqual(len(self.saved()), 1)
        mutable = first.manifest
        mutable["files"][0]["sha256"] = "0" * 64
        self.assertNotEqual(first.manifest, mutable)

    def test_same_filename_changed_bytes_leave_previous_snapshot_intact(self):
        source = self.put(self.instance, "mods/example.jar", b"first")
        first = self.capture()
        first_object = manifests.verified_object(self.root, first.manifest["files"][0])
        source.write_bytes(b"second")
        second = self.capture()
        self.assertNotEqual(first.snapshot_id, second.snapshot_id)
        self.assertEqual(first_object.read_bytes(), b"first")
        self.assertEqual(manifests.verified_object(self.root, second.manifest["files"][0]).read_bytes(), b"second")
        self.assertEqual(len(self.saved()), 2)

    def test_capture_stays_local_and_contains_no_private_instance_data(self):
        self.put(self.instance, "mods/example.jar", b"mod")
        for name in ("config/accounts.json", "options.txt", "servers.dat", "logs/latest.log",
                     "saves/world/level.dat", "saves/world/serverconfig/server.toml", "screenshots/private.png"):
            self.put(self.instance, name, b"NeverRetainThisSecret")
        with patch.object(socket, "create_connection", side_effect=AssertionError("no network")), \
                patch.object(socket.socket, "connect", side_effect=AssertionError("no network")):
            captured = self.capture()
        data = captured.manifest
        self.assertEqual([entry["path"] for entry in data["files"]], ["mods/example.jar"])
        self.assertFalse(data["shareable"])
        self.assertFalse(data["coverage"]["complete"])
        self.assertEqual(data["capture"], "captured-before-start")
        self.assertEqual(data["coverage"]["world"], "not-captured")
        self.assertEqual(data["coverage"]["runtime"], "identity-only")
        raw = self.saved()[0].read_text()
        self.assertNotIn(str(self.instance), raw)
        self.assertNotIn("NeverRetainThisSecret", raw)
        for path in (self.root / "run-snapshots/objects/sha256").iterdir():
            self.assertNotIn(b"NeverRetainThisSecret", path.read_bytes())

    def test_only_explicitly_selected_configs_and_scripts_are_retained(self):
        files = {"config/mod/general.toml": b"specific = true", "defaultconfigs/mod.toml": b"default = 1",
                 "scripts/recipe.zs": b"recipe", "kubejs/server_scripts/recipe.js": b"script"}
        for name, data in files.items():
            self.put(self.instance, name, data)
        self.put(self.instance, "config/personal.json", b"private preference")
        captured = self.capture(shared_paths=tuple(files))
        self.assertEqual({entry["path"] for entry in captured.manifest["files"]}, set(files))
        for entry in captured.manifest["files"]:
            self.assertEqual(entry["role"], "unknown")
            self.assertEqual(manifests.verified_object(self.root, entry).read_bytes(), files[entry["path"]])

    def test_private_or_implicit_selections_are_rejected(self):
        for path in ("config/accounts.json", "config/auth/session.json", "saves/world/serverconfig/a.toml",
                     "logs/latest.log", "config/*", "../secret", "mods/example.jar", "config"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.capture(shared_paths=(path,))
        with self.assertRaises(ValueError):
            self.capture(shared_paths="config/mod.toml")
        self.assertEqual(self.saved(), [])

    def test_nested_and_unrecognized_mod_inputs_report_partial_coverage(self):
        self.put(self.instance, "mods/1.21.1/nested.jar", b"not implicitly included")
        self.put(self.instance, "mods/readme.txt", b"notes")
        self.put(self.instance, "mods/example.jar.disabled", b"disabled")
        data = self.capture().manifest
        self.assertEqual(data["files"], [])
        self.assertEqual(data["coverage"]["issues"], ["nested-mod-inputs", "unrecognized-mod-inputs"])
        self.assertFalse(data["coverage"]["complete"])

    def test_missing_modded_pin_and_special_runtime_remain_explicitly_incomplete(self):
        self.runtime["loaderVersion"] = None
        self.assertIn("missing-loader-version", self.capture().manifest["coverage"]["issues"])
        self.runtime.update(loader="vanilla", installedId="1.21.1")
        self.assertEqual(self.capture().manifest["coverage"]["issues"], [])
        self.runtime.update(loader="cleanroom", loaderVersion="0.3.15", minecraft="1.12.2", installedId="Cleanroom-0.3.15")
        self.assertIn("unsupported-runtime-inputs", self.capture().manifest["coverage"]["issues"])

    def test_bounded_retained_metadata_is_the_only_source_of_client_role(self):
        self.put(self.instance, "mods/client.jar", archive({"schemaVersion": 1, "environment": "client"}))
        self.put(self.instance, "mods/unknown.jar", archive({"schemaVersion": 1, "environment": "*"}))
        self.put(self.instance, "mods/hybrid.jar", archive({"schemaVersion": 1, "environment": "client"},
                 **{"META-INF/mods.toml": "modLoader = 'javafml'"}))
        self.put(self.instance, "mods/broken.jar", b"not an archive")
        self.put(self.instance, "mods/huge.jar", archive(**{"fabric.mod.json": " " * (1024**2 + 1)}))
        roles = {entry["path"]: entry["role"] for entry in self.capture().manifest["files"]}
        self.assertEqual(roles["mods/client.jar"], "client")
        self.assertTrue(all(role == "unknown" for name, role in roles.items() if name != "mods/client.jar"))

    def test_role_reader_uses_private_staged_copy_and_bounded_zip_directory(self):
        source = self.put(self.instance, "mods/example.jar", archive({"schemaVersion": 1, "environment": "client"}))
        original = manifests.metadata_zip
        visited = []
        def checked(path):
            visited.append(Path(path))
            self.assertNotEqual(Path(path), source)
            self.assertIn("run-snapshots", Path(path).parts)
            return original(path)
        with patch.object(manifests, "metadata_zip", side_effect=checked):
            self.capture()
        self.assertEqual(len(visited), 1)

    def test_recheck_hashes_content_even_when_size_and_mtime_are_restored(self):
        source = self.put(self.instance, "mods/example.jar", b"first")
        captured = self.capture()
        before = source.stat()
        source.write_bytes(b"other")
        os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))
        with self.assertRaises(ValueError):
            captured.recheck()
        self.assertEqual(manifests.verified_object(self.root, captured.manifest["files"][0]).read_bytes(), b"first")

    def test_recheck_detects_added_removed_inputs_and_replaced_instance(self):
        source = self.put(self.instance, "mods/example.jar", b"mod")
        captured = self.capture()
        extra = self.put(self.instance, "mods/added.jar", b"extra")
        with self.assertRaises(ValueError):
            captured.recheck()
        extra.unlink()
        source.unlink()
        with self.assertRaises(ValueError):
            captured.recheck()
        source.write_bytes(b"mod")
        old = self.instance.with_name("previous")
        self.instance.rename(old)
        self.put(self.instance, "mods/example.jar", b"mod")
        with self.assertRaises(ValueError):
            captured.recheck()

    def test_source_replacement_between_lstat_and_open_is_rejected(self):
        source = self.put(self.instance, "mods/example.jar", b"first")
        original, replaced = os.open, False
        def changing(path, flags, *args, **kwargs):
            nonlocal replaced
            if Path(path) == source and not replaced:
                replaced = True
                source.rename(source.with_suffix(".old"))
                source.write_bytes(b"other")
            return original(path, flags, *args, **kwargs)
        with patch.object(manifests.os, "open", side_effect=changing), self.assertRaises(ValueError):
            self.capture()
        self.assertTrue(replaced)
        self.assertEqual(self.saved(), [])
        self.assertEqual(self.staged(), [])

    def test_windows_without_usn_rehashes_same_handle_with_bounded_reads(self):
        source = self.put(self.instance, "mods/example.jar", b"first")
        original = manifests._hash_stream
        handles = []
        def changing(stream, size, maximum, output=None):
            handles.append(stream.fileno())
            result = original(stream, size, maximum, output)
            if len(handles) == 1:
                before = source.stat()
                source.write_bytes(b"other")
                os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))
            return result
        with patch.object(manifests, "_WINDOWS", True), patch.object(manifests, "_change_token", return_value=None), \
                patch.object(manifests, "_hash_stream", side_effect=changing), self.assertRaises(ValueError):
            manifests._read_file(source, output=io.BytesIO())
        self.assertEqual(len(handles), 2)
        self.assertEqual(handles[0], handles[1])

    @staticmethod
    def windows_stat(info, *, ctime, **changes):
        values = {name: getattr(info, name) for name in (
            "st_mode", "st_dev", "st_ino", "st_size", "st_mtime_ns", "st_nlink")}
        # Emulate Windows: the same birth time, but distinct path/fd ctime
        # semantics even though both results refer to one unchanged file.
        return SimpleNamespace(**{**values, "st_birthtime_ns": 10,
                                 "st_ctime_ns": ctime, **changes})

    def test_windows_path_birth_ctime_and_handle_change_ctime_can_describe_the_same_file(self):
        source = self.put(self.instance, "mods/example.jar", b"unchanged bytes")
        info, output = source.stat(), io.BytesIO()
        path_info = self.windows_stat(info, ctime=10)
        fd_info = self.windows_stat(info, ctime=20)
        with patch.object(manifests, "_WINDOWS", True), \
                patch.object(manifests, "_ordinary", side_effect=[path_info, path_info]), \
                patch.object(manifests.os, "fstat", side_effect=[fd_info, fd_info]), \
                patch.object(manifests, "_change_token", return_value=None), \
                patch.object(manifests, "_hash_stream", wraps=manifests._hash_stream) as hashing:
            result = manifests._read_file(source, output=output)
        self.assertEqual(result, {key: row(data=b"unchanged bytes")[key]
                                  for key in ("size", "sha256", "sha512")})
        self.assertEqual(output.getvalue(), b"unchanged bytes")
        self.assertEqual(hashing.call_count, 2)

    def test_windows_cross_api_identity_still_rejects_changed_file_or_timestamps_before_hashing(self):
        source = self.put(self.instance, "mods/example.jar", b"unchanged bytes")
        info = source.stat()
        path_info = self.windows_stat(info, ctime=10)
        for name in ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_birthtime_ns"):
            with self.subTest(field=name):
                fd_info = self.windows_stat(info, ctime=20, **{name: getattr(path_info, name) + 1})
                with patch.object(manifests, "_WINDOWS", True), \
                        patch.object(manifests, "_ordinary", return_value=path_info), \
                        patch.object(manifests.os, "fstat", return_value=fd_info), \
                        patch.object(manifests, "_hash_stream", wraps=manifests._hash_stream) as hashing, \
                        self.assertRaisesRegex(ValueError, "изменился"):
                    manifests._read_file(source)
                hashing.assert_not_called()

    def test_windows_same_api_ctime_changes_still_invalidate_a_read(self):
        source = self.put(self.instance, "mods/example.jar", b"unchanged bytes")
        info = source.stat()
        for changed_api in ("path", "handle"):
            with self.subTest(api=changed_api):
                path_before = self.windows_stat(info, ctime=10)
                path_after = self.windows_stat(info, ctime=11 if changed_api == "path" else 10)
                fd_before = self.windows_stat(info, ctime=20)
                fd_after = self.windows_stat(info, ctime=21 if changed_api == "handle" else 20)
                with patch.object(manifests, "_WINDOWS", True), \
                        patch.object(manifests, "_ordinary", side_effect=[path_before, path_after]), \
                        patch.object(manifests.os, "fstat", side_effect=[fd_before, fd_after]), \
                        patch.object(manifests, "_change_token", return_value="unchanged-usn"), \
                        patch.object(manifests, "_hash_stream", wraps=manifests._hash_stream) as hashing, \
                        self.assertRaisesRegex(ValueError, "изменился"):
                    manifests._read_file(source)
                self.assertEqual(hashing.call_count, 1)

    @unittest.skipUnless(os.name == "nt", "Native Windows path/fd timestamp semantics")
    def test_native_windows_rewritten_file_keeps_real_path_and_handle_metadata_compatible(self):
        source = self.put(self.instance, "mods/example.jar", b"original")
        # Ensure ChangeTime advances past creation on the affected CPython
        # builds. Do not require the upstream discrepancy on future builds.
        time.sleep(0.02)
        source.write_bytes(b"rewritten input")
        captured = self.capture()
        captured.recheck()
        entry = captured.manifest["files"][0]
        self.assertEqual(manifests.verified_object(self.root, entry).read_bytes(), b"rewritten input")
        self.assertEqual(manifests.read_manifest(self.root, captured.snapshot_id), captured.manifest)

    def test_growing_source_never_reads_or_retains_beyond_bound(self):
        class Growing(io.BytesIO):
            def __init__(self):
                super().__init__(b"x" * 100)
                self.count = 0
            def read(self, size=-1):
                value = super().read(size)
                self.count += len(value)
                return value
        stream, output = Growing(), io.BytesIO()
        with self.assertRaises(ValueError):
            manifests._hash_stream(stream, 16, 16, output)
        self.assertEqual(stream.count, 17)
        self.assertEqual(output.getvalue(), b"")

    def test_redirected_source_or_storage_is_rejected_without_touching_target(self):
        outside = self.put(self.root, "outside/example.jar", b"protected")
        mods = self.instance / "mods"
        mods.mkdir()
        linked = mods / "example.jar"
        linked.symlink_to(outside)
        with self.assertRaises(ValueError):
            self.capture()
        linked.unlink()
        mods.rmdir()
        mods.symlink_to(outside.parent, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.capture()
        mods.unlink()
        (self.root / "run-snapshots").symlink_to(outside.parent, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.capture()
        self.assertEqual(outside.read_bytes(), b"protected")
        self.assertEqual(list(outside.parent.iterdir()), [outside])

    def test_existing_cas_corruption_and_hardlinks_are_rejected(self):
        self.put(self.instance, "mods/example.jar", b"original")
        captured = self.capture()
        entry = captured.manifest["files"][0]
        target = manifests.verified_object(self.root, entry)
        target.write_bytes(b"modified")
        with self.assertRaises(ValueError):
            self.capture()
        with self.assertRaises(ValueError):
            manifests.verified_object(self.root, entry)
        target.write_bytes(b"original")
        alias = self.root / "hardlinked"
        os.link(target, alias)
        with self.assertRaises(ValueError):
            self.capture()
        with self.assertRaises(ValueError):
            manifests.verified_object(self.root, entry)
        self.assertEqual(alias.read_bytes(), b"original")
        self.assertEqual(len(self.saved()), 1)

    def test_symlink_in_existing_object_directory_does_not_overwrite_target(self):
        self.put(self.instance, "mods/example.jar", b"original")
        captured = self.capture()
        entry = captured.manifest["files"][0]
        target = manifests.verified_object(self.root, entry)
        target.unlink()
        outside = self.put(self.root, "outside.data", b"protected")
        target.symlink_to(outside)
        with self.assertRaises(ValueError):
            self.capture()
        self.assertEqual(outside.read_bytes(), b"protected")

    def test_cancellation_during_capture_does_not_publish_manifest(self):
        self.put(self.instance, "mods/example.jar", b"mod")
        scope, original = lifecycle.CancellationScope(), manifests._read_file
        def cancel_after_copy(path, **kwargs):
            result = original(path, **kwargs)
            if kwargs.get("output") is not None:
                scope.cancel()
            return result
        with lifecycle.bind(scope), patch.object(manifests, "_read_file", side_effect=cancel_after_copy):
            with self.assertRaises(lifecycle.OperationCancelled):
                self.capture()
        self.assertEqual(self.saved(), [])
        self.assertEqual(self.staged(), [])

    def test_cancellation_during_publish_preserves_old_snapshot_and_no_partial_new_manifest(self):
        source = self.put(self.instance, "mods/example.jar", b"old")
        previous = self.capture()
        source.write_bytes(b"new")
        scope, original = lifecycle.CancellationScope(), os.replace
        def cancel_after_object(start, target):
            result = original(start, target)
            if Path(target).parent.name == "sha256":
                scope.cancel()
            return result
        with lifecycle.bind(scope), patch.object(manifests.os, "replace", side_effect=cancel_after_object):
            with self.assertRaises(lifecycle.OperationCancelled):
                self.capture()
        self.assertEqual(len(self.saved()), 1)
        self.assertEqual(manifests.read_manifest(self.root, previous.snapshot_id), previous.manifest)
        self.assertEqual(self.staged(), [])

    def test_failed_manifest_publication_leaves_no_incomplete_document(self):
        self.put(self.instance, "mods/example.jar", b"mod")
        original = os.replace
        def fail_manifest(start, target):
            if Path(target).parent.name == "manifests":
                raise OSError("simulated disk error")
            return original(start, target)
        with patch.object(manifests.os, "replace", side_effect=fail_manifest), self.assertRaises(OSError):
            self.capture()
        self.assertEqual(self.saved(), [])
        self.assertEqual(self.staged(), [])
        captured = self.capture()
        self.assertEqual(manifests.read_manifest(self.root, captured.snapshot_id), captured.manifest)

    def test_capture_file_count_file_size_and_total_limits_fail_closed(self):
        self.put(self.instance, "mods/first.jar", b"1234")
        self.put(self.instance, "mods/second.jar", b"5678")
        for name, limit in (("MAX_FILES", 1), ("MAX_FILE", 3), ("MAX_BYTES", 7)):
            with self.subTest(limit=name), patch.object(manifests, name, limit), self.assertRaises(ValueError):
                self.capture()
        self.assertEqual(self.saved(), [])
        self.assertEqual(self.staged(), [])

    def test_retained_budget_allows_reuse_but_never_deletes_old_snapshots(self):
        source = self.put(self.instance, "mods/example.jar", b"old")
        previous = self.capture()
        stored = sum(path.stat().st_size for path in (self.root / "run-snapshots").rglob("*") if path.is_file())
        with patch.object(manifests, "MAX_STORED_BYTES", stored):
            self.assertEqual(self.capture().snapshot_id, previous.snapshot_id)
            source.write_bytes(b"new")
            with self.assertRaises(ValueError):
                self.capture()
        self.assertEqual(len(self.saved()), 1)
        self.assertEqual(manifests.verified_object(self.root, previous.manifest["files"][0]).read_bytes(), b"old")
        self.assertEqual(source.read_bytes(), b"new")
        self.assertEqual(self.staged(), [])

    def test_parallel_captures_cannot_both_spend_the_same_storage_budget(self):
        first = self.root / "first"
        second = self.root / "second"
        self.put(first, "mods/example.jar", b"one")
        self.put(second, "mods/example.jar", b"two")
        budget = len(manifests._canonical(manifests.validate_manifest(document([row(data=b"one")])))) + 3
        with patch.object(manifests, "MAX_STORED_BYTES", budget), ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(manifests.capture, self.root, path, self.runtime) for path in (first, second)]
            results = []
            for future in futures:
                try:
                    results.append(future.result())
                except ValueError as error:
                    results.append(error)
        self.assertEqual(sum(isinstance(result, manifests.CapturedManifest) for result in results), 1)
        self.assertEqual(sum(isinstance(result, ValueError) for result in results), 1)
        self.assertEqual(len(self.saved()), 1)
        self.assertEqual(self.staged(), [])

    def test_read_helpers_do_not_create_storage_or_follow_aliases(self):
        with self.assertRaises(FileNotFoundError):
            manifests.storage_directory(self.root)
        with self.assertRaises(FileNotFoundError):
            manifests.run_directory(self.root)
        with self.assertRaises(FileNotFoundError):
            manifests.read_manifest(self.root, "a" * 64)
        self.assertFalse((self.root / "run-snapshots").exists())
        folder = manifests.run_directory(self.root, create=True)
        self.assertEqual(folder, self.root / "run-snapshots/runs")
        self.assertEqual(list(folder.iterdir()), [])

    def test_read_manifest_rejects_noncanonical_corrupted_or_redirected_json(self):
        captured = self.capture()
        saved = self.saved()[0]
        original = saved.read_bytes()
        for raw in (original + b"\n", b'{"format":"wrong"}', b'{"format":1,"format":2}', b'[]'):
            with self.subTest(raw=raw):
                saved.write_bytes(raw)
                with self.assertRaises(ValueError):
                    manifests.read_manifest(self.root, captured.snapshot_id)
        saved.write_bytes(original)
        alias = self.root / "manifest-hardlink"
        os.link(saved, alias)
        with self.assertRaises(ValueError):
            manifests.read_manifest(self.root, captured.snapshot_id)


class RunManifestSchemaTests(unittest.TestCase):
    def test_file_and_issue_order_are_canonical_but_paths_remain_significant(self):
        value = document([row("mods/z.jar", b"z"), row("mods/a.jar", b"a")])
        value["coverage"]["issues"] = ["unrecognized-mod-inputs", "nested-mod-inputs"]
        reordered = copy.deepcopy(value)
        reordered["files"].reverse()
        reordered["coverage"]["issues"].reverse()
        self.assertEqual(manifests.manifest_id(value), manifests.manifest_id(reordered))
        reordered["files"][0]["path"] = "mods/renamed.jar"
        self.assertNotEqual(manifests.manifest_id(value), manifests.manifest_id(reordered))

    def test_unknown_bounded_policy_and_scope_are_readable_without_raising_guarantees(self):
        value = document()
        value["policy"] = "future-policy"
        value["coverage"]["mods"] = "future-scope"
        self.assertEqual(manifests.validate_manifest(value), value)
        for field, bad in (("shareable", True), ("capture", "immutable"), ("format", "BlockHarborSharedBuild")):
            damaged = {**value, field: bad}
            with self.subTest(field=field), self.assertRaises(ValueError):
                manifests.validate_manifest(damaged)
        value["coverage"]["complete"] = True
        with self.assertRaises(ValueError):
            manifests.validate_manifest(value)

    def test_malformed_metadata_unknown_fields_and_invalid_hashes_are_value_errors(self):
        malformed = []
        for key, bad in (("role", []), ("role", {}), ("kind", []), ("path", []),
                         ("size", True), ("size", -1), ("sha256", "A" * 64), ("sha512", "bad")):
            value = document([row()])
            value["files"][0][key] = bad
            malformed.append(value)
        value = document([row()])
        value["files"][0]["token"] = "private"
        malformed.append(value)
        value = document()
        value["runtime"]["cache"] = "/private/path"
        malformed.append(value)
        value = document()
        value["unknown"] = "no"
        malformed.append(value)
        for value in malformed:
            with self.subTest(value=value), self.assertRaises(ValueError):
                manifests.validate_manifest(value)

    def test_traversal_windows_names_unicode_aliases_and_parent_collisions_are_rejected(self):
        for path in ("/mods/a.jar", "mods/../a.jar", "mods\\a.jar", "mods/a.jar:stream",
                     "mods/CON.jar", "mods/trailing.jar.", "mods/trailing.jar ", "mods/a\x00.jar",
                     "mods/\ud800.jar", "config/.private", "config/accounts.json"):
            value = document([row(path)])
            with self.subTest(path=path), self.assertRaises(ValueError):
                manifests.validate_manifest(value)
        for paths in (("mods/A.jar", "mods/a.jar"), ("mods/café.jar", "mods/cafe\u0301.jar"),
                      ("config/Mod/a.toml", "config/mod/b.toml"), ("config/a", "config/a/b")):
            files = [row(path, kind="mod" if path.startswith("mods/") else "config") for path in paths]
            with self.subTest(paths=paths), self.assertRaises(ValueError):
                manifests.validate_manifest(document(files))

    def test_same_digest_cannot_claim_different_size_or_secondary_hash(self):
        first, second = row("mods/first.jar"), row("mods/second.jar")
        second["sha512"] = "0" * 128
        with self.assertRaises(ValueError):
            manifests.validate_manifest(document([first, second]))

    def test_runtime_identity_requires_exact_fields_and_valid_versions(self):
        for values in ({"loader": "other"}, {"minecraft": "../private"}, {"installedId": "bad/id"},
                       {"loaderVersion": "invalid/pin"}, {"loader": "vanilla", "loaderVersion": "0.1"}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                manifests.validate_manifest(document(**values))
        self.assertIsNone(manifests.validate_manifest(document(loaderVersion=None))["runtime"]["loaderVersion"])

    def test_manifest_and_issue_limits_are_bounded(self):
        value = document([row()])
        with patch.object(manifests, "MAX_MANIFEST", 100), self.assertRaises(ValueError):
            manifests.validate_manifest(value)
        value["coverage"]["issues"] = ["same", "same"]
        with self.assertRaises(ValueError):
            manifests.validate_manifest(value)
        value["coverage"]["issues"] = ["issue-" + str(i) for i in range(manifests.MAX_ISSUES + 1)]
        with self.assertRaises(ValueError):
            manifests.validate_manifest(value)


if __name__ == "__main__":
    unittest.main()
