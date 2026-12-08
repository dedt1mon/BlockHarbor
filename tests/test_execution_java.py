"""Managed Java eligibility, complete source ownership and copy verification."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from launcher import execution_java as java, execution_neoforge as neo
from launcher import execution_revision as revisions, lifecycle
from execution_java_fixture import PAYLOADS, mock_image, write_image


class JavaCatalogTests(unittest.TestCase):
    def test_code_owned_pin_covers_the_complete_official_image(self):
        spec = java.catalog()
        self.assertEqual(len(spec["files"]), 402)
        self.assertEqual(len(spec["directories"]), 82)
        self.assertEqual(sum(row["size"] for row in spec["files"]), 100488844)
        self.assertEqual(spec["manifest"]["sha1"], "24da0f69072f1c2a97918923d89e78ff75e0d6d6")
        self.assertEqual(spec["manifest"]["sha256"], java.PUBLISHER_SHA256)
        rows = {row["path"]: row for row in spec["files"]}
        for name in ("bin/java.exe", "bin/jli.dll", "bin/server/jvm.dll", "lib/modules",
                     "lib/security/cacerts", "lib/tzdb.dat", "conf/security/java.security", "release"):
            self.assertIn(name, rows)
        self.assertTrue(any(name.startswith("legal/") for name in rows))
        self.assertNotIn(".version", rows)
        self.assertNotIn("java-runtime-delta.sha1", rows)
        self.assertEqual(set(spec["directories"]), java._parents(rows))

    def test_catalog_results_are_fresh_and_cannot_mutate_the_code_owned_pin(self):
        first = java.catalog()
        first["files"][0]["sha256"] = "0" * 64
        self.assertNotEqual(first, java.catalog())

    def test_tampered_catalog_cannot_supply_new_expected_payload_hashes(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        raw = Path(java.__file__).with_name(java.CATALOG).read_bytes()
        target = root / java.CATALOG
        target.write_bytes(raw.replace(b'"21.0.13.1-1"', b'"21.0.13.1-2"'))
        with patch.object(java, "__file__", str(root / "execution_java.py")):
            with self.assertRaises(ValueError):
                java.catalog()

    def test_catalog_hashing_preserves_cancellation(self):
        with patch.object(lifecycle, "check", side_effect=lifecycle.OperationCancelled("cancelled")):
            with self.assertRaises(lifecycle.OperationCancelled):
                java.catalog()


class JavaImagePathTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.inputs = self.root / "Данные space" / "inputs"
        self.inputs.mkdir(parents=True)

    def test_canonical_unicode_path_must_round_trip_in_the_actual_acp(self):
        for name, codepage, expected in (
                ("Данные space", 1251, True), ("Данные space", 1252, False),
                ("Данные space", 65001, True), ("image-😀", 1251, False),
                ("image-😀", 1252, False), ("image-😀", 65001, True)):
            with self.subTest(name=name, codepage=codepage):
                inputs = self.root / name / "inputs"
                inputs.mkdir(parents=True, exist_ok=True)
                with patch.object(java, "_WINDOWS", True), patch.object(java, "_get_acp", return_value=codepage):
                    self.assertIs(java._image_path_supported(inputs), expected)

    def test_ascii_physical_path_needs_no_codepage_api(self):
        inputs = self.root / "inputs"
        inputs.mkdir()
        self.assertTrue(str(inputs).isascii())
        with patch.object(java, "_WINDOWS", True), patch.object(java, "_get_acp") as acp:
            self.assertTrue(java._image_path_supported(inputs))
        acp.assert_not_called()

    def test_non_windows_fixtures_do_not_claim_or_require_native_acp_support(self):
        with patch.object(java, "_WINDOWS", False), patch.object(java, "_get_acp") as acp:
            self.assertTrue(java._image_path_supported(self.inputs))
        acp.assert_not_called()

    def test_missing_invalid_or_unavailable_codepage_is_unsupported(self):
        for codepage in (None, True, "1251", 0, -1, 65536, 65534):
            with self.subTest(codepage=codepage), patch.object(java, "_WINDOWS", True), \
                    patch.object(java, "_get_acp", return_value=codepage):
                self.assertFalse(java._image_path_supported(self.inputs))
        for error in (OSError("GetACP unavailable"), AttributeError("No GetACP export")):
            with self.subTest(error=error), patch.object(java, "_WINDOWS", True), \
                    patch.object(java, "_get_acp", side_effect=error):
                self.assertFalse(java._image_path_supported(self.inputs))

    def test_unexpected_api_errors_are_not_silently_converted_to_fallback(self):
        with patch.object(java, "_WINDOWS", True), \
                patch.object(java, "_get_acp", side_effect=RuntimeError("unexpected implementation failure")):
            with self.assertRaisesRegex(RuntimeError, "unexpected implementation failure"):
                java._image_path_supported(self.inputs)

    def test_ascii_alias_does_not_prove_unicode_physical_image_support(self):
        alias = self.root / "ASCII~1"
        alias.mkdir()
        resolve = Path.resolve

        def physical(path, *args, **kwargs):
            return self.inputs if path == alias else resolve(path, *args, **kwargs)

        # Model the GetFinalPathName result of a DOS alias. The canonical input
        # contract rejects it before the ASCII fast path or any ACP lookup.
        with patch.object(Path, "resolve", physical), patch.object(java, "_WINDOWS", True), \
                patch.object(java, "_get_acp") as acp:
            with self.assertRaises(ValueError):
                java._image_path_supported(alias)
        acp.assert_not_called()

    def test_every_physical_parent_must_be_an_ordinary_canonical_directory(self):
        lstat = Path.lstat

        def redirected_parent(path, *args, **kwargs):
            info = lstat(path, *args, **kwargs)
            if path == self.inputs.parent:
                return SimpleNamespace(st_mode=info.st_mode, st_dev=info.st_dev, st_ino=info.st_ino,
                                       st_file_attributes=0x400)
            return info

        with patch.object(Path, "lstat", redirected_parent), patch.object(java, "_get_acp") as acp:
            with self.assertRaises(ValueError):
                java._image_path_supported(self.inputs)
        acp.assert_not_called()

    def test_failed_acp_lookup_does_not_hide_a_replaced_target(self):
        def failed_lookup():
            self.inputs.rename(self.inputs.with_name("previous-inputs"))
            self.inputs.mkdir()
            raise OSError("lookup failed after replacement")

        with patch.object(java, "_WINDOWS", True), patch.object(java, "_get_acp", side_effect=failed_lookup):
            with self.assertRaisesRegex(ValueError, "изменилась"):
                java._image_path_supported(self.inputs)

    def test_compatible_acp_does_not_hide_a_replaced_parent(self):
        def lookup():
            parent = self.inputs.parent
            parent.rename(parent.with_name("previous-parent"))
            self.inputs.mkdir(parents=True)
            return 1251

        with patch.object(java, "_WINDOWS", True), patch.object(java, "_get_acp", side_effect=lookup):
            with self.assertRaisesRegex(ValueError, "изменилась"):
                java._image_path_supported(self.inputs)


class JavaImagePlanTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cache, self.inputs = self.root / "cache", self.root / "inputs"
        self.inputs.mkdir()
        self.spec = write_image(self.cache)
        self.enterContext(mock_image(self.spec))
        self.image = self.cache / java.ROOT
        self.executable = self.image / java.EXECUTABLE
        self.marker = self.cache / java.MARKER
        self.command = (str(self.executable), "-cp", "owned-classpath.jar", neo.MAIN_CLASS,
                        "--username", "PrivatePlayer", "--accessToken", "PrivateToken")

    def plan(self, *, command=None, runtime=None, **kwargs):
        return java.plan(self.cache, self.inputs, self.command if command is None else command,
                         dict(neo.RUNTIME) if runtime is None else runtime,
                         managed_java=kwargs.pop("managed_java", True),
                         environment=kwargs.pop("environment", {}), **kwargs)

    def assert_hard_error(self, action):
        with self.assertRaises(ValueError) as caught:
            action()
        self.assertNotIsInstance(caught.exception, revisions.UnsupportedExecutionRevision)
        self.assertEqual(list(self.inputs.iterdir()), [])

    def test_plan_rebases_only_the_actual_java_executable_and_keeps_every_file(self):
        plan = self.plan()
        self.assertIsInstance(plan, java.JavaPlan)
        self.assertEqual(plan.command[0], str(self.inputs / "r/bin/java.exe"))
        self.assertEqual(plan.command[1:], self.command[1:])
        self.assertEqual(plan.selections, tuple((java.ROOT + "/" + path, "r/" + path, "java-runtime")
                                              for path in sorted(PAYLOADS)))
        self.assertEqual(set(plan.expected), {"r/" + path for path in PAYLOADS})
        self.assertEqual(plan.manifest["fileCount"], len(PAYLOADS))
        self.assertEqual(plan.manifest["executable"], "r/bin/java.exe")
        raw = json.dumps(plan.manifest)
        for private in (str(self.cache), str(self.inputs), "PrivatePlayer", "PrivateToken"):
            self.assertNotIn(private, raw)
            self.assertNotIn(private, repr(plan))
        self.assertEqual(list(self.inputs.iterdir()), [])
        plan.recheck_source()

    def test_explicit_java_override_requires_caller_opt_in_even_at_canonical_path(self):
        for value in (False, None, 1, "true"):
            with self.subTest(value=value):
                with patch.object(java, "catalog", side_effect=AssertionError("must not read")):
                    self.assertIsNone(self.plan(managed_java=value))

    def test_host_and_exact_game_recipe_gate_before_source_io(self):
        shutil.rmtree(self.cache)
        with patch.object(java, "_HOST_SUPPORTED", False):
            self.assertIsNone(self.plan())
        for runtime in ({}, {**neo.RUNTIME, "minecraft": "1.21.4"},
                        {**neo.RUNTIME, "loaderVersion": "21.1.266"},
                        {**neo.RUNTIME, "loader": "fabric"}, {**neo.RUNTIME, "extra": True}):
            with self.subTest(runtime=runtime):
                self.assertIsNone(self.plan(runtime=runtime))

    def test_path_java_javaw_and_other_executable_are_not_replaced(self):
        for path in ("java", str(self.image / "bin/javaw.exe"), str(self.root / "external.exe"),
                     str(self.image / "bin" / ".." / "bin" / "java.exe")):
            with self.subTest(path=path):
                self.assertIsNone(self.plan(command=(path, *self.command[1:])))

    def test_other_valid_version_remains_external_without_a_pin_claim(self):
        self.marker.write_text("21.0.12-1", encoding="ascii")
        with patch.object(java, "catalog", side_effect=AssertionError("must not read")):
            self.assertIsNone(self.plan())

    def test_unsupported_physical_target_precedes_pinned_marker_and_catalog_reads(self):
        self.inputs = self.root / "Данные space" / "inputs"
        self.inputs.mkdir(parents=True)
        with patch.object(java, "_WINDOWS", True), patch.object(java, "_get_acp", return_value=1252), \
                patch.object(java, "_marker", side_effect=AssertionError("marker must not be selected")) as marker, \
                patch.object(java, "catalog", side_effect=AssertionError("catalog must not be read")) as catalog:
            self.assertIsNone(self.plan())
        marker.assert_not_called()
        catalog.assert_not_called()
        self.assertEqual(list(self.inputs.iterdir()), [])

    def test_supported_unicode_target_keeps_complete_selection_and_corruption_failures(self):
        self.inputs = self.root / "Данные space" / "inputs"
        self.inputs.mkdir(parents=True)
        with patch.object(java, "_WINDOWS", True), patch.object(java, "_get_acp", return_value=1251):
            plan = self.plan()
            self.assertEqual(plan.command[0], str(self.inputs / "r/bin/java.exe"))
            self.assertEqual(len(plan.selections), len(PAYLOADS))
            self.marker.write_bytes(b"malformed/version")
            self.assert_hard_error(self.plan)

    def test_missing_marker_at_selected_managed_path_is_a_hard_error(self):
        self.marker.unlink()
        self.assert_hard_error(self.plan)

    def test_malformed_and_oversized_markers_are_hard_errors(self):
        for raw in (b"", b"21.0.13.1-1\n", b" bad", b"bad/version", b"\xff", b"x" * 129):
            with self.subTest(raw=raw):
                self.marker.write_bytes(raw)
                self.assert_hard_error(self.plan)

    def test_marker_must_be_a_regular_unshared_file(self):
        alias = self.root / "marker-alias"
        try:
            os.link(self.marker, alias)
        except OSError as error:
            self.skipTest("Hardlinks unavailable: " + str(error))
        self.assert_hard_error(self.plan)

    def test_missing_known_runtime_file_is_a_hard_error(self):
        (self.image / "release").unlink()
        self.assert_hard_error(self.plan)

    def test_extra_runtime_file_is_not_silently_omitted(self):
        (self.image / "conf/unexpected.properties").write_bytes(b"unexpected runtime input")
        self.assert_hard_error(self.plan)

    def test_extra_empty_directory_is_not_silently_omitted(self):
        (self.image / "unexpected").mkdir()
        self.assert_hard_error(self.plan)

    def test_changed_file_size_stops_before_copy(self):
        (self.image / "bin/server/jvm.dll").write_bytes(b"different")
        self.assert_hard_error(self.plan)

    def test_source_hardlink_is_rejected(self):
        try:
            os.link(self.image / "lib/modules", self.root / "outside-modules")
        except OSError as error:
            self.skipTest("Hardlinks unavailable: " + str(error))
        self.assert_hard_error(self.plan)

    def test_source_file_symlink_is_rejected(self):
        target = self.image / "lib/modules"
        outside = self.root / "outside-modules"
        outside.write_bytes(target.read_bytes())
        target.unlink()
        try:
            target.symlink_to(outside)
        except OSError as error:
            self.skipTest("Symlinks unavailable: " + str(error))
        self.assert_hard_error(self.plan)

    def test_source_directory_symlink_is_rejected(self):
        original = self.image / "lib"
        outside = self.root / "outside-lib"
        original.rename(outside)
        try:
            original.symlink_to(outside, target_is_directory=True)
        except OSError as error:
            self.skipTest("Symlinks unavailable: " + str(error))
        self.assert_hard_error(self.plan)

    def test_local_sha1_inventory_and_version_metadata_stay_outside_image(self):
        (self.image.parent / (java.COMPONENT + ".sha1")).write_text("not a publisher proof")
        (self.image.parent / ".blockharbor-verified.json").write_text("{}")
        plan = self.plan()
        self.assertEqual(len(plan.selections), len(PAYLOADS))
        self.assertFalse(any(".sha1" in row[0] or row[0] == java.MARKER for row in plan.selections))

    def test_real_copy_rows_match_pin_and_are_independent_regular_files(self):
        plan = self.plan()
        plan.recheck_source()
        for source, private, kind in plan.selections:
            row = revisions._copy(self.cache, self.inputs, source, private, kind, plan.expected[private]["size"])
            plan.validate_copied(row)
            original, copied = self.cache / source, self.inputs / private
            self.assertEqual(original.read_bytes(), copied.read_bytes())
            self.assertEqual(copied.stat().st_nlink, 1)
            self.assertFalse(os.path.samestat(original.stat(), copied.stat()))
        plan.recheck_source()

    def test_same_size_and_mtime_source_corruption_is_rejected_by_copied_bytes(self):
        target = self.image / "bin/server/jvm.dll"
        before = target.stat()
        target.write_bytes(b"X" * before.st_size)
        os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
        plan = self.plan()
        source, private, kind = next(row for row in plan.selections if row[1] == "r/bin/server/jvm.dll")
        row = revisions._copy(self.cache, self.inputs, source, private, kind, before.st_size)
        with self.assertRaises(ValueError) as caught:
            plan.validate_copied(row)
        self.assertNotIsInstance(caught.exception, revisions.UnsupportedExecutionRevision)

    def test_copy_validation_rejects_wrong_path_source_kind_size_or_hash(self):
        plan = self.plan()
        source, private, kind = plan.selections[0]
        valid = {"path": private, "sourcePath": source, "kind": kind, **plan.expected[private]}
        plan.validate_copied(valid)
        for change in ({"path": []}, {"path": "r/other"}, {"sourcePath": "elsewhere"},
                       {"kind": "library"}, {"size": True}, {"size": 1}, {"sha256": "0" * 64}):
            with self.subTest(change=change):
                with self.assertRaises(ValueError):
                    plan.validate_copied({**valid, **change})

    def test_source_recheck_rejects_version_change(self):
        plan = self.plan()
        self.marker.write_text("21.0.14-1")
        with self.assertRaises(ValueError):
            plan.recheck_source()

    def test_source_recheck_rejects_an_extra_file(self):
        plan = self.plan()
        (self.image / "lib/unexpected.dll").write_bytes(b"outside the pin")
        with self.assertRaises(ValueError):
            plan.recheck_source()

    def test_source_recheck_detects_replaced_image_with_identical_bytes(self):
        plan = self.plan()
        old = self.image.with_name("old-owned-image")
        self.image.rename(old)
        write_image(self.cache)
        with self.assertRaises(ValueError):
            plan.recheck_source()

    def test_source_hash_expectations_and_manifest_cannot_be_mutated_by_the_caller(self):
        plan = self.plan()
        key = next(iter(plan.expected))
        with self.assertRaises(TypeError):
            plan.expected[key]["sha256"] = "0" * 64
        with self.assertRaises(TypeError):
            plan.expected[key] = {}
        first = plan.manifest
        first["version"] = "other"
        self.assertEqual(plan.manifest["version"], java.VERSION)

    def test_prepare_and_source_recheck_preserve_cancellation(self):
        plan = self.plan()
        for action in (self.plan, plan.recheck_source):
            with self.subTest(action=action):
                with patch.object(lifecycle, "check", side_effect=lifecycle.OperationCancelled("cancelled")):
                    with self.assertRaises(lifecycle.OperationCancelled):
                        action()

    def test_known_pin_catalog_failure_does_not_fall_back(self):
        with patch.object(java, "catalog", side_effect=ValueError("bad catalog")):
            self.assert_hard_error(self.plan)

    def test_private_command_limit_counts_quoted_utf16_units(self):
        with self.assertRaises(revisions.UnsupportedExecutionRevision) as caught:
            self.plan(command=(self.command[0], "-Dfixture=" + "😀" * 17000, *self.command[1:]))
        self.assertEqual(caught.exception.reason, "windows-java-command-length")
        self.assertEqual(list(self.inputs.iterdir()), [])

    def test_source_and_destination_path_limits_include_parent_directories(self):
        for path in (Path("C:/") / ("a" * 260) / "java.exe", Path("C:/") / ("a" * 248) / "x"):
            with self.subTest(path=path):
                with self.assertRaises(revisions.UnsupportedExecutionRevision):
                    java._windows_file(path)

    def test_confirmed_jdk_redirects_keep_java_external(self):
        for arg in ("-XXaltjvm=C:/outside", "-J-XXaltjvm=C:/outside", "-Djava.home=C:/outside",
                    "-Djava.home", "-Dsun.boot.library.path=C:/outside", "-Dsun.boot.library.path"):
            with self.subTest(arg=arg):
                self.assertIsNone(self.plan(command=(self.command[0], arg, *self.command[1:])))

    def test_alternate_vm_environment_presence_uses_captured_windows_keys(self):
        for env in ({"JDK_ALTERNATE_VM": "C:/outside"}, {"jdk_alternate_vm": ""},
                    {"Jdk_Alternate_Vm": "server"}):
            with self.subTest(env=env):
                self.assertIsNone(self.plan(environment=env))
        with patch.dict(os.environ, {"JDK_ALTERNATE_VM": "outside"}):
            self.assertIsNotNone(self.plan(environment={}))

    def test_game_arguments_are_not_misread_as_jvm_redirects(self):
        self.assertIsNotNone(self.plan(command=(*self.command, "-XXaltjvm=game-value", "-Djava.home=game-value")))
        self.assertIsNotNone(self.plan(command=(self.command[0], "-Djava.homeSuffix=not-a-redirect", *self.command[1:])))


if __name__ == "__main__":
    unittest.main()
