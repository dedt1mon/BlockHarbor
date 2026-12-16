"""Privacy, source binding and old-mod compatibility for reviewed initial values."""

import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from launcher import execution_configs as configs, execution_mods as mods, execution_neoforge as neo
from launcher import run_compare, run_manifest, run_materialize, run_snapshots
from launcher.store import Store
from test_execution_mods import archive


SEED = (
    b"attributeAdvancedTooltipDebugInfo = true\n"
    b'logLegacyTagWarnings = "DEV_SHORT"\n'
    b'logUntranslatedItemTagWarnings = "SILENCED"\n'
    b"maxAdhocChannelLimit = 2048\n"
    b"splitPacketMaxSizeLimitMb = 128\n"
)


class ProjectionTests(unittest.TestCase):
    def test_only_known_scalars_survive_comments_order_and_enum_case(self):
        source = b"# token=PRIVATE_NOTE\n" + SEED.replace(b"DEV_SHORT", b"dev_short")
        source = b"\r\n".join(reversed(source.rstrip().split(b"\n"))) + b"\r\n"
        self.assertEqual(configs.project(source), SEED)
        self.assertNotIn(b"PRIVATE_NOTE", configs.project(source))

    def test_all_exact_enum_values_have_the_same_case_semantics_as_fml(self):
        for enum in configs.ENUMS:
            with self.subTest(enum=enum):
                source = SEED.replace(b"DEV_SHORT", enum.lower().encode())
                self.assertIn(('logLegacyTagWarnings = "' + enum + '"').encode(), configs.project(source))

    def test_unknown_private_fields_are_not_silently_removed(self):
        for extra in (b'apiKey = "PRIVATE_VALUE"\n', b"[private]\ntoken = \"PRIVATE_VALUE\"\n"):
            with self.subTest(extra=extra[:8]), self.assertRaises(ValueError) as error:
                configs.project(SEED + extra)
            self.assertNotIn("PRIVATE_VALUE", str(error.exception))

    def test_boolean_integer_enum_and_size_boundaries_are_strict(self):
        invalid = (
            SEED.replace(b"true", b"1"),
            SEED.replace(b"2048", b"true"),
            SEED.replace(b"2048", b"1023"),
            SEED.replace(b"2048", b"16385"),
            SEED.replace(b"128", b"0"),
            SEED.replace(b"128", b"2049"),
            SEED.replace(b"128", b"128.0"),
            SEED.replace(b"DEV_SHORT", b"UNKNOWN"),
            SEED.replace(b"DEV_SHORT", b"http://private.invalid"),
            SEED + b"\xff",
            b"#" * (configs.MAX_SOURCE_BYTES + 1),
            b"\n".join(SEED.split(b"\n")[1:]),
        )
        for source in invalid:
            with self.subTest(length=len(source)), self.assertRaises(ValueError):
                configs.project(source)
        for count in (1, 2048):
            self.assertIn(str(count).encode(), configs.project(SEED.replace(b"128", str(count).encode())))

    def test_merge_changes_only_approved_tokens_and_preserves_original_notes(self):
        source = b"# private original note\r\n" + SEED.replace(b"\n", b"  # keep this\r\n")
        changed = SEED.replace(b"true", b"false").replace(b"128", b"256")
        result = configs.merge_projection(source, changed)
        self.assertEqual(configs.project(result), changed)
        self.assertEqual(result, source.replace(b"true", b"false").replace(b"128", b"256"))
        self.assertEqual(configs.merge_projection(source, SEED), source)

    def test_noncanonical_or_unpreservable_merge_is_refused(self):
        quoted = SEED.replace(b"maxAdhocChannelLimit", b'"maxAdhocChannelLimit"')
        self.assertEqual(configs.project(quoted), SEED)
        for original, projected in ((quoted, SEED), (SEED, b"# private\n" + SEED)):
            with self.subTest(original=original[:12]), self.assertRaises(ValueError):
                configs.merge_projection(original, projected)


class ConfigSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = Store(self.root)
        self.profile = self.store.create("Config test", "1.21.1", "neoforge")
        self.instance = self.store.folder(self.profile)
        self.run = "b" * 32
        self.runtime = dict(neo.RUNTIME)
        self.prepared = SimpleNamespace(instance=self.instance, runtime_identity=lambda: dict(self.runtime))
        self.service = run_snapshots.RunSnapshots(self.root)
        self.put("mods/example.jar", archive())
        self.source = self.put(configs.CONFIG_PATH, b"# PRIVATE_SOURCE_COMMENT\n" + SEED)

    def put(self, name, data):
        path = self.instance / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def capture(self):
        result = self.service.capture(self.run, self.profile, 0, self.prepared)
        self.assertIsNotNone(result.captured)
        return result

    def inputs(self):
        folder = self.root / "execution-revisions" / (self.profile + ".0." + self.run + "." + "c" * 16) / "inputs"
        folder.mkdir(parents=True)
        return folder

    def test_snapshot_retains_safe_projection_and_excludes_other_personal_files(self):
        self.put("config/quickskin-client.json", b'{"token":"PRIVATE_ACCOUNT_TOKEN"}')
        self.put("CustomSkinLoader/CustomSkinLoader.json", b"PRIVATE_CSL")
        self.put("saves/home/serverconfig/neoforge-server.toml", b"PRIVATE_WORLD")
        attempt = self.capture()
        manifest = attempt.captured.manifest
        self.assertTrue(configs.known_manifest(manifest))
        self.assertEqual([row["path"] for row in manifest["files"]],
                         [configs.CONFIG_PATH, "mods/example.jar"])
        seed = next(row for row in manifest["files"] if row["kind"] == "config")
        self.assertEqual(configs.verify_object(self.root, seed), SEED)
        for path in (self.root / "run-snapshots/objects/sha256").iterdir():
            self.assertNotIn(b"PRIVATE_", path.read_bytes())
        self.assertFalse(manifest["shareable"])
        self.assertFalse(manifest["coverage"]["complete"])
        self.assertEqual(self.source.read_bytes(), b"# PRIVATE_SOURCE_COMMENT\n" + SEED)

    def test_mixed_snapshot_still_selects_private_mods_only(self):
        attempt = self.capture()
        selected = attempt.require_mod_inputs(self.prepared)
        plan = mods.plan(selected, runtime=self.runtime, inputs=self.inputs())
        self.assertIsNotNone(plan)
        self.assertEqual(plan.paths, ("m/example.jar",))
        self.assertEqual(plan.file_count, 1)
        self.assertEqual(plan.copy()[0]["sourcePath"], "mods/example.jar")
        self.assertEqual(plan.manifest["snapshotId"], attempt.captured.snapshot_id)

    def test_missing_or_unknown_config_keeps_original_mod_only_policy(self):
        for source in (None, SEED + b'account = "PRIVATE"\n', b"broken =", SEED.replace(b"128", b"0")):
            with self.subTest(source=source is None):
                if source is None:
                    self.source.unlink(missing_ok=True)
                else:
                    self.source.write_bytes(source)
                attempt = self.capture()
                self.assertEqual(attempt.captured.manifest["policy"], run_manifest.POLICY)
                self.assertIsNone(attempt.captured._configuration)
                self.assertEqual(len(attempt.captured.manifest["files"]), 1)

    def test_unsupported_source_format_keeps_original_mod_only_policy(self):
        self.source.write_bytes(SEED.replace(b"maxAdhocChannelLimit", b'"maxAdhocChannelLimit"'))
        self.assertEqual(self.capture().captured.manifest["policy"], run_manifest.POLICY)

    def test_shared_source_file_is_excluded_before_capture(self):
        alias = self.source.with_suffix(".linked")
        try:
            os.link(self.source, alias)
        except OSError:
            self.skipTest("Hardlinks are not supported by this filesystem")
        self.assertEqual(self.capture().captured.manifest["policy"], run_manifest.POLICY)
        self.assertEqual(alias.read_bytes(), self.source.read_bytes())

    def test_same_size_restored_mtime_edit_is_detected_after_selection(self):
        attempt = self.capture()
        info = self.source.stat()
        self.source.write_bytes(self.source.read_bytes().replace(b"128", b"129"))
        os.utime(self.source, ns=(info.st_atime_ns, info.st_mtime_ns))
        with self.assertRaises(ValueError):
            attempt.require_mod_inputs(self.prepared)

    def test_final_source_identity_check_includes_the_config(self):
        attempt = self.capture()
        selected = attempt.require_mod_inputs(self.prepared)
        selected.recheck()
        replacement = self.source.with_suffix(".replacement")
        replacement.write_bytes(self.source.read_bytes())
        os.replace(replacement, self.source)
        with self.assertRaises(ValueError):
            selected.check_unchanged()

    def test_selected_config_cannot_be_rebound_to_another_instance_or_runtime(self):
        selection = configs.select(self.instance, self.runtime)
        other = self.root / "other"
        other.mkdir()
        with self.assertRaises(ValueError):
            selection.require_binding(other, self.runtime)
        with self.assertRaises(ValueError):
            selection.require_binding(self.instance, {**self.runtime, "loaderVersion": "21.1.268"})

    def test_local_copy_keeps_selected_values_after_original_changes(self):
        snapshot = self.capture().captured
        self.source.write_bytes(SEED.replace(b"128", b"256"))
        result = run_materialize.create_profile(self.store, snapshot.snapshot_id, name="Retained values")
        copied = self.store.folder(result["id"]) / configs.CONFIG_PATH
        self.assertEqual(copied.read_bytes(), SEED)
        self.assertNotIn(b"PRIVATE_SOURCE_COMMENT", copied.read_bytes())
        self.assertFalse(os.path.samestat(copied.stat(), self.source.stat()))
        self.assertIn(b"256", self.source.read_bytes())

    def test_compare_matches_known_values_and_detects_a_changed_setting(self):
        before = self.capture().captured.manifest
        self.source.write_bytes(b"# Different private note\n" + SEED)
        same = self.capture().captured.manifest
        self.assertEqual(run_compare.compare(before, same)["compositionMatch"], "exact")
        self.source.write_bytes(SEED.replace(b"128", b"256"))
        changed = self.capture().captured.manifest
        result = run_compare.compare(before, changed)
        self.assertEqual(result["compositionMatch"], "different")
        self.assertEqual([row["path"] for row in result["changed"]], [configs.CONFIG_PATH])
        self.assertEqual(result["compatibility"], "unconfirmed")

    def test_corrupt_projected_cas_cannot_be_used_for_mods_or_local_copy(self):
        attempt = self.capture()
        selected = attempt.require_mod_inputs(self.prepared)
        entry = next(row for row in attempt.captured.manifest["files"] if row["kind"] == "config")
        (self.root / "run-snapshots/objects/sha256" / entry["sha256"]).write_bytes(SEED.replace(b"128", b"256"))
        with self.assertRaises(ValueError):
            mods.plan(selected, runtime=self.runtime, inputs=self.inputs())
        with self.assertRaises(ValueError):
            run_materialize.create_profile(self.store, attempt.captured.snapshot_id, name="Must not publish")
        self.assertEqual(len(self.store.all()), 1)

    def test_unknown_mixed_policy_remains_unsupported(self):
        manifest = self.capture().captured.manifest
        manifest["policy"] = "unknown-config-policy"
        self.assertFalse(run_materialize.capability(manifest)["supported"])
        self.assertEqual(run_compare.compare(manifest, manifest)["compositionMatch"], "unknown")

    def test_unrecognized_mod_inputs_do_not_erase_the_projection_snapshot(self):
        self.put("mods/README.txt", b"unrecognized mod input")
        attempt = self.capture()
        self.assertIn("unrecognized-mod-inputs", attempt.captured.manifest["coverage"]["issues"])
        self.assertFalse(run_materialize.capability(attempt.captured.manifest)["supported"])
        self.assertIsNone(mods.plan(attempt.require_mod_inputs(self.prepared),
                                   runtime=self.runtime, inputs=self.inputs()))

    def test_canonical_seed_is_not_a_raw_file_sharing_permission(self):
        snapshot = self.capture().captured
        self.assertFalse(snapshot.manifest["shareable"])
        self.assertEqual(snapshot.manifest["coverage"]["world"], "not-captured")
        self.assertFalse(snapshot.manifest["coverage"]["complete"])
        self.assertNotIn("PRIVATE_SOURCE_COMMENT", repr(snapshot._configuration))


if __name__ == "__main__":
    unittest.main()
