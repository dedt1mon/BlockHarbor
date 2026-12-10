"""Private mods bind current-run capture, copied bytes and late source checks."""

from dataclasses import replace
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import warnings
import zipfile

from launcher import execution_mods as mods, execution_neoforge, lifecycle, run_manifest, run_snapshots


def archive(entries=None, *, compression=zipfile.ZIP_STORED):
    result = io.BytesIO()
    with zipfile.ZipFile(result, "w", compression=compression) as output:
        for name, value in entries or [("example/resource.txt", b"selected mod bytes")]:
            output.writestr(name, value)
    return result.getvalue()


class ExecutionModTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.profile = "a" * 32
        self.run = "b" * 32
        self.instance = self.root / "instances" / self.profile
        self.instance.mkdir(parents=True)
        self.runtime = dict(execution_neoforge.RUNTIME)
        self.prepared = SimpleNamespace(instance=self.instance, runtime_identity=lambda: dict(self.runtime))
        self.service = run_snapshots.RunSnapshots(self.root)

    def put(self, name="mods/example.jar", data=None, *, instance=None):
        path = (instance or self.instance) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(archive() if data is None else data)
        return path

    def capture(self, *, run_id=None, slot=0, prepared=None):
        prepared = prepared or self.prepared
        attempt = self.service.capture(run_id or self.run, self.profile, slot, prepared)
        return attempt, attempt.require_mod_inputs(prepared)

    def inputs(self, *, run_id=None, slot=0, profile=None, root=None):
        path = (root or self.root) / "execution-revisions" / (
            f"{profile or self.profile}.{slot}.{run_id or self.run}." + "c" * 16) / "inputs"
        path.mkdir(parents=True)
        return path

    def plan(self, selected=None, *, inputs=None, **options):
        if selected is None:
            _attempt, selected = self.capture()
        return mods.plan(selected, runtime=self.runtime, inputs=inputs or self.inputs(), **options)

    def test_copy_uses_verified_objects_and_keeps_names_and_independent_inodes(self):
        source_a = self.put("mods/A.JAR", archive([("a.txt", b"A")]))
        source_z = self.put("mods/z.jar", archive([("z.txt", b"Z")]))
        attempt, selected = self.capture()
        plan = self.plan(selected)
        self.assertEqual(plan.paths, ("m/A.JAR", "m/z.jar"))
        self.assertEqual(plan.file_count, 2)
        self.assertEqual(plan.byte_count, source_a.stat().st_size + source_z.stat().st_size)
        with patch.object(run_manifest, "verified_object", side_effect=AssertionError("No check then reopen")):
            rows = plan.copy()
        for source, row, entry in zip((source_a, source_z), rows, attempt.captured.manifest["files"]):
            private = plan.inputs / row["path"]
            cached = run_manifest.verified_object(self.root, entry)
            self.assertEqual(private.read_bytes(), source.read_bytes())
            self.assertFalse(os.path.samestat(private.stat(), source.stat()))
            self.assertFalse(os.path.samestat(private.stat(), cached.stat()))
            self.assertEqual(private.stat().st_nlink, 1)
            self.assertEqual(row["kind"], "mod")
            self.assertEqual(row["sourcePath"], entry["path"])
        self.assertEqual(plan.manifest["snapshotId"], selected.snapshot_id)
        self.assertNotIn(str(self.root), json.dumps(plan.manifest))
        projected = plan.manifest
        projected["files"].clear()
        self.assertEqual(plan.file_count, 2)

    def test_actual_second_slot_instance_is_bound(self):
        self.put(data=archive([("value", b"main profile")]))
        actual = self.root / "game-runs" / self.profile / "slot-1"
        source = self.put(data=archive([("value", b"second window")]), instance=actual)
        prepared = SimpleNamespace(instance=actual, runtime_identity=lambda: dict(self.runtime))
        _attempt, selected = self.capture(slot=1, prepared=prepared)
        plan = self.plan(selected, inputs=self.inputs(slot=1))
        row, = plan.copy()
        self.assertEqual(selected.instance, actual)
        self.assertEqual((plan.inputs / row["path"]).read_bytes(), source.read_bytes())
        with self.assertRaises(ValueError):
            selected.require_binding(run_id=self.run, profile_id=self.profile, slot=1,
                                     instance=self.instance, runtime=self.runtime)

    def test_empty_set_creates_owned_empty_directory(self):
        _attempt, selected = self.capture()
        plan = self.plan(selected)
        self.assertEqual((plan.file_count, plan.byte_count, plan.paths), (0, 0, ()))
        self.assertEqual(plan.copy(), [])
        self.assertEqual(list((plan.inputs / mods.DIRECTORY).iterdir()), [])
        self.put()
        with self.assertRaises(ValueError):
            selected.check_unchanged()

    def test_optional_failure_cannot_become_a_required_capability(self):
        with patch.object(run_manifest, "capture", side_effect=OSError("private input path")):
            attempt = self.service.capture(self.run, self.profile, 0, self.prepared)
        with self.assertRaises(ValueError):
            attempt.require_mod_inputs(self.prepared)
        self.assertFalse(attempt.checked)
        self.assertIsNone(attempt.captured)

    def test_strict_recheck_never_swallows_changed_capture(self):
        source = self.put()
        attempt = self.service.capture(self.run, self.profile, 0, self.prepared)
        source.write_bytes(archive([("different", b"new bytes")]))
        with self.assertRaises(ValueError):
            attempt.require_mod_inputs(self.prepared)
        self.assertFalse(attempt.checked)
        self.assertEqual(attempt.reason, "inputs-changed")
        self.assertIsNone(attempt.captured)

    def test_runtime_instance_and_snapshot_id_must_match(self):
        self.put()
        for change in ("runtime", "instance", "snapshot"):
            with self.subTest(change=change):
                attempt = self.service.capture(self.run, self.profile, 0, self.prepared)
                prepared = self.prepared
                if change == "runtime":
                    prepared = SimpleNamespace(instance=self.instance,
                                               runtime_identity=lambda: {**self.runtime, "loaderVersion": "21.1.266"})
                elif change == "instance":
                    another = self.root / "another-instance"
                    another.mkdir()
                    prepared = SimpleNamespace(instance=another, runtime_identity=lambda: dict(self.runtime))
                else:
                    attempt.captured = replace(attempt.captured, snapshot_id="0" * 64)
                with self.assertRaises(ValueError):
                    attempt.require_mod_inputs(prepared)
                self.assertFalse(attempt.checked)

    def test_plan_requires_same_run_profile_slot_and_product_root(self):
        self.put()
        _attempt, selected = self.capture()
        other_root = self.root / "other-product"
        cases = ({"run_id": "d" * 32}, {"profile": "d" * 32}, {"slot": 1}, {"root": other_root})
        for changes in cases:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.plan(selected, inputs=self.inputs(**changes))

    def test_other_runtime_or_external_java_never_selects_private_mods(self):
        inputs = self.inputs()
        self.assertIsNone(mods.plan(None, runtime=self.runtime, inputs=inputs, runtime_image=False))
        self.assertIsNone(mods.plan(None, runtime={**self.runtime, "loaderVersion": "21.1.268"}, inputs=inputs))
        self.assertIsNone(mods.plan(None, runtime={**self.runtime, "minecraft": "1.21.2"}, inputs=inputs))
        with self.assertRaises(ValueError):
            mods.plan(None, runtime=self.runtime, inputs=inputs)
        self.assertEqual(list(inputs.iterdir()), [])

    def test_zip_nested_and_unknown_inputs_are_explicitly_unsupported(self):
        for index, kind in enumerate(("zip", "nested", "unknown")):
            with self.subTest(kind=kind):
                instance = self.root / kind
                instance.mkdir()
                if kind == "nested":
                    self.put("mods/child/mod.jar", instance=instance)
                else:
                    self.put("mods/example." + ("zip" if kind == "zip" else "disabled"), instance=instance)
                prepared = SimpleNamespace(instance=instance, runtime_identity=lambda: dict(self.runtime))
                _attempt, selected = self.capture(slot=index, prepared=prepared)
                inputs = self.inputs(slot=index)
                self.assertIsNone(self.plan(selected, inputs=inputs))
                self.assertEqual(list(inputs.iterdir()), [])

    def test_unknown_policy_and_legacy_generic_config_capture_are_unsupported(self):
        self.put()
        self.put("config/game.toml", b"mutable = true")
        captured = run_manifest.capture(self.root, self.instance, self.runtime, shared_paths=("config/game.toml",))
        # Only the new reviewed M1i policy can coexist with private mods.
        # An older generic document containing a non-mod path stays unknown.
        manifest = captured.manifest
        manifest["policy"] = run_manifest.POLICY
        raw = run_manifest._canonical(manifest)
        captured = replace(captured, _raw=raw, snapshot_id=hashlib.sha256(raw).hexdigest())
        selected = mods.select(self.root, captured, run_id=self.run, profile_id=self.profile,
                               slot=0, instance=self.instance, runtime=self.runtime)
        self.assertIsNone(self.plan(selected))
        captured = run_manifest.capture(self.root, self.instance, self.runtime)
        manifest = captured.manifest
        manifest["policy"] = "future-policy"
        raw = run_manifest._canonical(manifest)
        captured = replace(captured, _raw=raw, snapshot_id=hashlib.sha256(raw).hexdigest())
        selected = mods.select(self.root, captured, run_id="d" * 32, profile_id=self.profile,
                               slot=0, instance=self.instance, runtime=self.runtime)
        self.assertIsNone(self.plan(selected, inputs=self.inputs(run_id="d" * 32)))

    def test_external_discovery_services_and_modular_declarations_are_unsupported(self):
        names = ["META-INF/services/" + name for name in mods._DISCOVERY_SERVICES]
        names.extend(("module-info.class", "META-INF/versions/21/module-info.class"))
        for index, name in enumerate(sorted(names)):
            with self.subTest(name=name):
                self.put(data=archive([(name, b"example.Provider")]))
                _attempt, selected = self.capture(slot=index)
                inputs = self.inputs(slot=index)
                self.assertIsNone(self.plan(selected, inputs=inputs))
                self.assertEqual(list(inputs.iterdir()), [])

    def test_transformation_service_is_allowed_with_exact_filename_case(self):
        self.put("mods/early.JAR", archive([
            ("META-INF/services/cpw.mods.modlauncher.api.ITransformationService", b"example.EarlyService")]))
        plan = self.plan()
        self.assertIsNotNone(plan)
        self.assertEqual(plan.paths, ("m/early.JAR",))

    def test_jarjar_children_are_pinned_inside_the_exact_whole_parent(self):
        child = archive([("dependency/resource.txt", b"nested dependency")])
        metadata = {"jars": [{"identifier": {"group": "example", "artifact": "embedded"},
                              "version": {"range": "[1,2)", "artifactVersion": "1"},
                              "path": "META-INF/jarjar/dependency.jar"}]}
        parent = archive([("META-INF/jarjar/metadata.json", json.dumps(metadata)),
                          ("META-INF/jarjar/dependency.jar", child)])
        original = self.put(data=parent)
        plan = self.plan()
        row, = plan.copy()
        original.unlink()
        private = plan.inputs / row["path"]
        self.assertEqual(private.read_bytes(), parent)
        with zipfile.ZipFile(private) as retained:
            self.assertEqual(retained.read("META-INF/jarjar/dependency.jar"), child)
        self.assertEqual(plan.file_count, 1)

    def test_normalization_cannot_hide_an_external_discovery_service(self):
        service = "net.neoforged.neoforgespi.locating.IModFileReader"
        for index, prefix in enumerate(("META-INF//services/", "META-INF/services/./", "/META-INF/services/")):
            with self.subTest(prefix=prefix):
                self.put(data=archive([(prefix + service, b"example.ExternalReader")]))
                _attempt, selected = self.capture(slot=index)
                self.assertIsNone(self.plan(selected, inputs=self.inputs(slot=index)))

    def test_unsupported_zip_layouts_do_not_create_a_partial_private_directory(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            duplicate = archive([("a", b"one"), ("a", b"two")])
        samples = (b"not a jar", duplicate, archive([("../escape", b"no")]),
                   archive([("a", b"unsupported compression")], compression=zipfile.ZIP_BZIP2))
        for index, data in enumerate(samples):
            with self.subTest(index=index):
                self.put(data=data)
                _attempt, selected = self.capture(slot=index)
                inputs = self.inputs(slot=index)
                self.assertIsNone(self.plan(selected, inputs=inputs))
                self.assertEqual(list(inputs.iterdir()), [])

    def test_corrupt_cas_is_fatal_even_for_an_unsupported_archive(self):
        self.put()
        attempt, selected = self.capture()
        entry, = attempt.captured.manifest["files"]
        cached = run_manifest.verified_object(self.root, entry)
        data = cached.read_bytes()
        cached.write_bytes(b"X" + data[1:])
        inputs = self.inputs()
        with self.assertRaises(ValueError):
            self.plan(selected, inputs=inputs)
        self.assertEqual(list(inputs.iterdir()), [])

    def test_cas_change_after_planning_stops_copy_and_rolls_back_only_owned_mods(self):
        self.put()
        attempt, selected = self.capture()
        plan = self.plan(selected)
        protected = plan.inputs / "existing-library.jar"
        protected.write_bytes(b"already pinned library")
        cached = run_manifest.verified_object(self.root, attempt.captured.manifest["files"][0])
        cached.write_bytes(b"invalid CAS after plan")
        with self.assertRaises(ValueError):
            plan.copy()
        self.assertFalse((plan.inputs / mods.DIRECTORY).exists())
        self.assertEqual(protected.read_bytes(), b"already pinned library")

    def test_cancellation_during_copy_rolls_back_private_mods_but_preserves_cas(self):
        self.put("mods/a.jar")
        self.put("mods/b.jar", archive([("b", b"second")]))
        attempt, selected = self.capture()
        plan = self.plan(selected)
        original_copy = run_manifest.copy_verified_object
        copied = []

        def cancel_after_one(root, entry, destination):
            result = original_copy(root, entry, destination)
            copied.append(destination)
            raise lifecycle.OperationCancelled("cancelled after private write")

        with patch.object(run_manifest, "copy_verified_object", side_effect=cancel_after_one):
            with self.assertRaises(lifecycle.OperationCancelled):
                plan.copy()
        self.assertEqual(len(copied), 1)
        self.assertFalse((plan.inputs / mods.DIRECTORY).exists())
        for entry in attempt.captured.manifest["files"]:
            self.assertTrue(run_manifest.verified_object(self.root, entry).is_file())

    def test_cancel_during_archive_inspection_is_never_reported_as_unsupported(self):
        self.put()
        _attempt, selected = self.capture()
        inputs = self.inputs()
        with patch.object(mods, "_archive_policy", side_effect=lifecycle.OperationCancelled("closed")):
            with self.assertRaises(lifecycle.OperationCancelled):
                self.plan(selected, inputs=inputs)
        self.assertEqual(list(inputs.iterdir()), [])

    def test_existing_private_directory_is_not_overwritten_or_removed(self):
        self.put()
        plan = self.plan()
        target = plan.inputs / mods.DIRECTORY
        target.mkdir()
        preserved = target / "existing.jar"
        preserved.write_bytes(b"someone else's file")
        with self.assertRaises(FileExistsError):
            plan.copy()
        self.assertEqual(preserved.read_bytes(), b"someone else's file")

    def test_original_hardlink_is_copied_but_cas_hardlink_is_rejected(self):
        source = self.put()
        outside = self.root / "source-alias.jar"
        try:
            os.link(source, outside)
        except OSError as error:
            self.skipTest(str(error))
        attempt, selected = self.capture()
        plan = self.plan(selected)
        row, = plan.copy()
        private = plan.inputs / row["path"]
        self.assertEqual(private.stat().st_nlink, 1)
        self.assertFalse(os.path.samestat(private.stat(), outside.stat()))
        cached = run_manifest.verified_object(self.root, attempt.captured.manifest["files"][0])
        os.link(cached, self.root / "cas-alias.jar")
        other = self.inputs(run_id="e" * 32)
        # Same selected run is required even when testing a fresh destination.
        with self.assertRaises(ValueError):
            mods._supported_archive(cached, attempt.captured.manifest["files"][0])
        self.assertEqual(list(other.iterdir()), [])

    def test_original_and_private_symlinks_are_rejected_without_touching_target(self):
        source = self.put()
        outside = self.root / "outside.jar"
        source.rename(outside)
        try:
            source.symlink_to(outside)
        except OSError as error:
            self.skipTest(str(error))
        attempt = self.service.capture(self.run, self.profile, 0, self.prepared)
        with self.assertRaises(ValueError):
            attempt.require_mod_inputs(self.prepared)
        source.unlink()
        source.write_bytes(outside.read_bytes())
        plan = self.plan()
        target = plan.inputs / mods.DIRECTORY
        target.symlink_to(self.instance / "mods", target_is_directory=True)
        with self.assertRaises(FileExistsError):
            plan.copy()
        self.assertEqual(source.read_bytes(), outside.read_bytes())

    def test_lightweight_check_detects_added_removed_replaced_and_changed_files(self):
        source = self.put()
        _attempt, selected = self.capture()
        for action in ("added", "removed", "replaced", "changed"):
            with self.subTest(action=action):
                if action != "added":
                    source.write_bytes(archive())
                    _attempt, selected = self.capture()
                if action == "added":
                    added = self.put("mods/new.jar")
                elif action == "removed":
                    source.unlink()
                elif action == "replaced":
                    temporary = self.root / "replacement.jar"
                    temporary.write_bytes(source.read_bytes())
                    os.replace(temporary, source)
                else:
                    source.write_bytes(b"new input")
                with patch.object(run_manifest, "_hash_stream", side_effect=AssertionError("No full hash in guard")):
                    with self.assertRaises(ValueError):
                        selected.check_unchanged()
                if action == "added":
                    added.unlink()

    def test_full_recheck_rejects_same_size_changed_bytes_with_restored_mtime(self):
        source = self.put()
        _attempt, selected = self.capture()
        before = source.stat()
        content = source.read_bytes()
        source.write_bytes(b"Q" + content[1:])
        os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))
        with self.assertRaises(ValueError):
            selected.recheck()
        with self.assertRaises(ValueError):
            selected.check_unchanged()

    def test_privacy_config_remains_live_and_outside_mod_selection(self):
        self.put()
        config = self.put("CustomSkinLoader/CustomSkinLoader.json", b'{"loadlist":["shared"]}')
        _attempt, selected = self.capture()
        plan = self.plan(selected)
        rows = plan.copy()
        selected.recheck()
        config.write_bytes(b'{"loadlist":[]}')
        with patch.object(run_manifest, "_hash_stream", side_effect=AssertionError("No full hash in guard")):
            selected.check_unchanged()
        self.assertEqual(config.read_bytes(), b'{"loadlist":[]}')
        self.assertEqual([row["sourcePath"] for row in rows], ["mods/example.jar"])

    def test_two_runs_keep_independent_generations_after_original_and_cas_changes(self):
        source = self.put(data=archive([("value", b"first")]))
        attempt, selected = self.capture()
        first = self.plan(selected)
        first_row, = first.copy()
        first_private = first.inputs / first_row["path"]
        first_bytes = first_private.read_bytes()
        source.write_bytes(archive([("value", b"second")]))
        _attempt, selected = self.capture(run_id="d" * 32)
        second = self.plan(selected, inputs=self.inputs(run_id="d" * 32))
        second_row, = second.copy()
        second_private = second.inputs / second_row["path"]
        self.assertNotEqual(first_private.read_bytes(), second_private.read_bytes())
        self.assertFalse(os.path.samestat(first_private.stat(), second_private.stat()))
        run_manifest.verified_object(self.root, attempt.captured.manifest["files"][0]).unlink()
        source.unlink()
        self.assertEqual(first_private.read_bytes(), first_bytes)
        self.assertTrue(second_private.is_file())

    def library_row(self, inputs, data, *, source="libraries/example/library/1/library-1.jar", kind="library"):
        path = inputs / "j" / "private-library.jar"
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(data)
        return {"path": path.relative_to(inputs).as_posix(), "sourcePath": source, "kind": kind,
                "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                "sha512": hashlib.sha512(data).hexdigest()}

    def test_unknown_classpath_discovery_and_bootstrap_providers_decline_mod_scope(self):
        inputs = self.inputs()
        providers = mods._DISCOVERY_SERVICES | mods._BOOTSTRAP_SERVICES
        with patch.object(mods, "_library_allowlist", return_value={}):
            for provider in sorted(providers):
                with self.subTest(provider=provider):
                    row = self.library_row(inputs, archive([("META-INF/services/" + provider, b"example.Provider")]))
                    self.assertFalse(mods.policy_for_libraries([row], inputs))

    def test_unknown_ordinary_classpath_archive_remains_supported(self):
        inputs = self.inputs()
        row = self.library_row(inputs, archive())
        with patch.object(mods, "_library_allowlist", return_value={}):
            self.assertTrue(mods.policy_for_libraries([row], inputs))

    def test_module_provider_exception_requires_exact_source_path_and_bytes(self):
        inputs = self.inputs()
        data = archive([("module-info.class", b"reviewed named module"),
                        ("META-INF/services/net.neoforged.neoforgespi.locating.IModFileReader", b"example.StockReader")])
        row = self.library_row(inputs, data)
        allowed = {row["sourcePath"]: (row["size"], row["sha256"])}
        with patch.object(mods, "_library_allowlist", return_value=allowed):
            self.assertTrue(mods.policy_for_libraries([row], inputs))
            renamed = {**row, "sourcePath": "libraries/other/provider/1/provider-1.jar"}
            self.assertFalse(mods.policy_for_libraries([renamed], inputs))
            changed = self.library_row(inputs, archive([("module-info.class", b"another module")]))
            self.assertFalse(mods.policy_for_libraries([changed], inputs))

    def test_classpath_policy_checks_the_same_private_bytes_even_for_a_stock_exception(self):
        inputs = self.inputs()
        row = self.library_row(inputs, archive([("module-info.class", b"stock")]))
        with patch.object(mods, "_library_allowlist", return_value={row["sourcePath"]: (row["size"], row["sha256"])}):
            path = inputs / row["path"]
            path.write_bytes(b"!" * row["size"])
            with self.assertRaises(ValueError):
                mods.policy_for_libraries([row], inputs)

    def test_bootstrap_ignored_client_alias_and_nonjar_runtime_rows_do_not_add_providers(self):
        inputs = self.inputs()
        row = self.library_row(inputs, archive([("module-info.class", b"ignored client")]), kind="client")
        native = {**row, "kind": "java-runtime", "path": "r/lib/modules"}
        with patch.object(mods, "_library_allowlist", return_value={}):
            self.assertTrue(mods.policy_for_libraries([row, native], inputs))

    def test_changed_code_owned_catalog_never_grants_provider_exceptions(self):
        path = self.root / "catalog.json"
        value = json.loads(mods.LIBRARY_CATALOG.read_bytes())
        value["files"].clear()
        path.write_text(json.dumps(value), encoding="utf-8")
        with patch.object(mods, "LIBRARY_CATALOG", path):
            with self.assertRaises(ValueError):
                mods._library_allowlist()

    def test_malformed_catalog_path_is_value_error_not_a_type_escape(self):
        path = self.root / "catalog.json"
        for invalid in (None, [], 7, {"private": "path"}):
            with self.subTest(invalid=invalid):
                value = json.loads(mods.LIBRARY_CATALOG.read_bytes())
                value["files"][0]["path"] = invalid
                raw = json.dumps(value).encode()
                path.write_bytes(raw)
                with patch.object(mods, "LIBRARY_CATALOG", path), \
                        patch.object(mods, "LIBRARY_CATALOG_SHA256", hashlib.sha256(raw).hexdigest()):
                    with self.assertRaises(ValueError):
                        mods._library_allowlist()


if __name__ == "__main__":
    unittest.main()
