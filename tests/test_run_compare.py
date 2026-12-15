"""Captured input equality never promises that a friend can join a world."""

import copy
import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from launcher import run_compare, run_manifest


def entry(path, data=b"captured bytes", *, kind="mod", role="unknown"):
    return {"path": path, "kind": kind, "role": role, "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(), "sha512": hashlib.sha512(data).hexdigest()}


def manifest(files=(), *, runtime=None, issues=()):
    return {
        "format": "BlockHarborRunManifest/1",
        "capture": "captured-before-start",
        "shareable": False,
        "policy": "explicit-inputs-v1",
        "runtime": dict(runtime or {"minecraft": "1.20.1", "loader": "fabric",
                                   "loaderVersion": "0.16.10", "installedId": "fabric-loader-0.16.10-1.20.1"}),
        "files": [dict(row) for row in files],
        "coverage": {"mods": "top-level-archives", "configs": "explicit", "scripts": "explicit",
                     "runtime": "identity-only", "world": "not-captured", "complete": False,
                     "issues": list(issues)},
    }


class RunComparisonTests(unittest.TestCase):
    def compare(self, required, candidate):
        before = copy.deepcopy((required, candidate))
        result = run_compare.compare(required, candidate)
        self.assertEqual((required, candidate), before, "Comparison must not change the input manifests")
        self.assertEqual(result["compatibility"], "unconfirmed")
        self.assertIs(result["shareable"], False)
        return result

    def test_exact_selected_inputs_do_not_claim_world_or_runtime_closure(self):
        files = [entry("mods/demo.jar"), entry("config/common.toml", b"difficulty = 2", kind="config"),
                 entry("scripts/recipes.zs", b"// reviewed recipe", kind="script")]
        required, candidate = manifest(files), manifest(reversed(files))
        result = self.compare(required, candidate)
        self.assertEqual(result["compositionMatch"], "exact")
        for key in ("missing", "extra", "changed", "runtimeDifferences", "reasons"):
            self.assertEqual(result[key], [])
        self.assertEqual(result["requiredSnapshotId"], result["candidateSnapshotId"])
        self.assertFalse(required["coverage"]["complete"])

    def test_same_name_and_size_with_changed_bytes_is_different(self):
        required = manifest([entry("mods/demo.jar", b"original")])
        candidate = manifest([entry("mods/demo.jar", b"modified")])
        result = self.compare(required, candidate)
        self.assertEqual(result["compositionMatch"], "different")
        self.assertEqual(result["missing"], [])
        self.assertEqual(result["extra"], [])
        self.assertEqual(result["changed"], [{"path": "mods/demo.jar", "required": required["files"][0],
                                             "candidate": candidate["files"][0]}])

    def test_renaming_identical_bytes_requires_the_exact_path(self):
        required = manifest([entry("mods/original.jar")])
        candidate = manifest([entry("mods/renamed.jar")])
        result = self.compare(required, candidate)
        self.assertEqual(result["compositionMatch"], "different")
        self.assertEqual([row["path"] for row in result["missing"]], ["mods/original.jar"])
        self.assertEqual([row["path"] for row in result["extra"]], ["mods/renamed.jar"])
        self.assertEqual(result["changed"], [])

    def test_extra_and_missing_client_mods_are_not_exempted(self):
        base = manifest([entry("mods/common.jar")])
        with_extra = manifest([entry("mods/common.jar"), entry("mods/client.jar", role="client")])
        for required, candidate, key in ((base, with_extra, "extra"), (with_extra, base, "missing")):
            with self.subTest(key=key):
                result = self.compare(required, candidate)
                self.assertEqual(result["compositionMatch"], "different")
                self.assertEqual([row["path"] for row in result[key]], ["mods/client.jar"])

    def test_role_hints_do_not_redefine_equal_bytes(self):
        required = manifest([entry("mods/demo.jar", role="unknown")])
        candidate = manifest([entry("mods/demo.jar", role="client")])
        result = self.compare(required, candidate)
        self.assertEqual(result["compositionMatch"], "exact")
        self.assertEqual(result["reasons"], [])

    def test_missing_modded_pin_is_unknown_on_either_side(self):
        known = manifest([entry("mods/demo.jar")])
        unknown = copy.deepcopy(known)
        unknown["runtime"]["loaderVersion"] = None
        for required, candidate in ((known, unknown), (unknown, known), (unknown, unknown)):
            with self.subTest(required=required["runtime"]["loaderVersion"],
                              candidate=candidate["runtime"]["loaderVersion"]):
                result = self.compare(required, candidate)
                self.assertEqual(result["compositionMatch"], "unknown")
                self.assertEqual(result["runtimeDifferences"], [])
                self.assertTrue(any(reason.endswith(":loader-version-unknown") for reason in result["reasons"]))

    def test_vanilla_without_a_pin_is_known(self):
        vanilla = manifest(runtime={"minecraft": "1.20.1", "loader": "vanilla", "loaderVersion": None,
                                    "installedId": "1.20.1"})
        result = self.compare(vanilla, copy.deepcopy(vanilla))
        self.assertEqual(result["compositionMatch"], "exact")
        self.assertEqual(result["reasons"], [])

    def test_known_runtime_differences_are_reported_by_field(self):
        required = manifest()
        for field, value in (("minecraft", "1.20.2"), ("loader", "quilt"),
                             ("loaderVersion", "0.16.11"), ("installedId", "fabric-loader-0.16.11-1.20.1")):
            with self.subTest(field=field):
                candidate = copy.deepcopy(required)
                candidate["runtime"][field] = value
                result = self.compare(required, candidate)
                self.assertEqual(result["compositionMatch"], "different")
                self.assertEqual(result["runtimeDifferences"], [
                    {"field": field, "required": required["runtime"][field], "candidate": value}])

    def test_incomplete_mod_inputs_do_not_make_an_empty_subset_exact(self):
        required = manifest()
        for issue in ("nested-mod-inputs", "unrecognized-mod-inputs", "unsupported-runtime-inputs"):
            with self.subTest(issue=issue):
                result = self.compare(required, manifest(issues=[issue]))
                self.assertEqual(result["compositionMatch"], "unknown")
                self.assertIn("candidate:coverage:" + issue, result["reasons"])

    def test_unknown_policy_or_scope_is_not_treated_as_our_policy(self):
        required = manifest([entry("mods/demo.jar")])
        candidate = copy.deepcopy(required)
        candidate["policy"] = "future-inputs-v2"
        result = self.compare(required, candidate)
        self.assertEqual(result["compositionMatch"], "unknown")
        self.assertIn("candidate:unsupported-policy", result["reasons"])
        for scope in ("mods", "configs", "scripts", "runtime", "world"):
            with self.subTest(scope=scope):
                candidate = copy.deepcopy(required)
                candidate["coverage"][scope] = "unrecognized-scope"
                result = self.compare(required, candidate)
                self.assertEqual(result["compositionMatch"], "unknown")
                self.assertIn("candidate:unsupported-" + scope + "-scope", result["reasons"])

    def test_known_difference_wins_without_hiding_unknown_coverage(self):
        required = manifest([entry("mods/demo.jar", b"expected")])
        candidate = manifest([entry("mods/demo.jar", b"changed")], issues=["nested-mod-inputs"])
        candidate["runtime"]["loaderVersion"] = None
        result = self.compare(required, candidate)
        self.assertEqual(result["compositionMatch"], "different")
        self.assertIn("files-changed", result["reasons"])
        self.assertIn("candidate:coverage:nested-mod-inputs", result["reasons"])
        self.assertIn("candidate:loader-version-unknown", result["reasons"])

    def test_declared_size_and_secondary_hash_are_not_ignored(self):
        required = manifest([entry("mods/demo.jar")])
        for field, value in (("size", required["files"][0]["size"] + 1), ("sha512", "0" * 128)):
            with self.subTest(field=field):
                candidate = copy.deepcopy(required)
                candidate["files"][0][field] = value
                result = self.compare(required, candidate)
                self.assertEqual(result["compositionMatch"], "different")
                self.assertEqual([row["path"] for row in result["changed"]], ["mods/demo.jar"])

    def test_output_is_deterministic_and_does_not_expose_mutable_input_rows(self):
        required = manifest([entry("mods/z.jar"), entry("mods/a.jar"), entry("mods/changed.jar", b"old")])
        candidate = manifest([entry("mods/y.jar"), entry("mods/b.jar"), entry("mods/changed.jar", b"new")],
                             issues=["nested-mod-inputs", "unrecognized-mod-inputs"])
        candidate["runtime"].update(minecraft="1.20.2", loaderVersion="0.16.11")
        result = self.compare(required, candidate)
        reordered = copy.deepcopy(candidate)
        reordered["files"].reverse()
        reordered["coverage"]["issues"].reverse()
        self.assertEqual(result, self.compare(required, reordered))
        self.assertEqual([row["path"] for row in result["missing"]], ["mods/a.jar", "mods/z.jar"])
        self.assertEqual([row["path"] for row in result["extra"]], ["mods/b.jar", "mods/y.jar"])
        self.assertEqual(result["reasons"], sorted(result["reasons"]))
        self.assertEqual(result["runtimeDifferences"], sorted(result["runtimeDifferences"], key=lambda row: row["field"]))
        result["missing"][0]["path"] = "mods/output-edit.jar"
        result["changed"][0]["required"]["sha256"] = "0" * 64
        self.assertEqual(required["files"][1]["path"], "mods/a.jar")
        self.assertNotEqual(required["files"][2]["sha256"], "0" * 64)

    def test_unknown_schema_and_unsafe_rows_fail_before_comparison(self):
        valid = manifest([entry("mods/demo.jar")])
        for mutation in (lambda row: row.update(format="BlockHarborRunManifest/2"),
                         lambda row: row["files"][0].update(path="../outside.jar"),
                         lambda row: row["files"][0].update(sha256="not-a-hash"),
                         lambda row: row.update(shareable=True)):
            with self.subTest(mutation=mutation):
                invalid = copy.deepcopy(valid)
                mutation(invalid)
                with self.assertRaises(ValueError):
                    run_compare.compare(valid, invalid)
                with self.assertRaises(ValueError):
                    run_compare.compare(invalid, valid)

    def test_same_captured_bytes_from_two_profiles_have_the_same_composition(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        payload = io.BytesIO()
        with zipfile.ZipFile(payload, "w") as archive:
            archive.writestr("fabric.mod.json", json.dumps({"schemaVersion": 1, "id": "demo",
                                                           "version": "1", "environment": "*"}))
        captures = []
        for profile_id in ("a" * 32, "b" * 32):
            instance = root / "instances" / profile_id
            (instance / "mods").mkdir(parents=True)
            (instance / "mods/demo.jar").write_bytes(payload.getvalue())
            captures.append(run_manifest.capture(root, instance, manifest()["runtime"]))
        result = self.compare(captures[0].manifest, captures[1].manifest)
        self.assertEqual(result["compositionMatch"], "exact")
        self.assertEqual(result["requiredSnapshotId"], result["candidateSnapshotId"])
        self.assertNotIn(str(root), json.dumps(result))


if __name__ == "__main__":
    unittest.main()
