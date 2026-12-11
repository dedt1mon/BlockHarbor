"""Bounded retained metadata inventory; ZIP fixtures are deliberately non-executable."""

import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

from launcher import execution_script_policy as policy


def archive(entries):
    result = io.BytesIO()
    with zipfile.ZipFile(result, "w") as stream:
        for name, value in entries.items():
            stream.writestr(name, value)
    return result.getvalue()


def declaration(identity="ordinary"):
    return ('modLoader="javafml"\nloaderVersion="[4,)"\nlicense="MIT"\n[[mods]]\nmodId="'
            + identity + '"\nversion="1.0"\n').encode()


def nested_entry(path):
    return {"identifier": {"group": "owned.fixture", "artifact": "non-executable"},
            "version": {"range": "[1,)", "artifactVersion": "1"}, "path": path}


class ScriptInventoryTests(unittest.TestCase):
    def setUp(self):
        self.inputs = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def row(self, raw, *, name="m/mod.jar", kind="mod"):
        path = self.inputs / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return {"path": name, "sourcePath": "mods/" + path.name if kind == "mod" else "libraries/" + path.name,
                "kind": kind, "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest(), "sha512": hashlib.sha512(raw).hexdigest()}

    def test_selected_filename_never_establishes_engine_identity(self):
        rows = [self.row(archive({"META-INF/neoforge.mods.toml": declaration()}), name="m/kubejs.jar")]
        result = policy.engine_inventory(self.inputs, rows)
        self.assertEqual(result["engines"], [])
        self.assertEqual(result["metadataFailures"], 0)
        self.assertEqual(policy.Assessment((), None, None, result, 0).public["status"], "not-required")
        self.assertFalse(policy.Assessment((), None, None, result, 0).public["complete"])

    def test_no_selected_files_with_real_declared_engine_is_partial(self):
        row = self.row(archive({"META-INF/neoforge.mods.toml": declaration("crafttweaker")}))
        result = policy.engine_inventory(self.inputs, [row])
        view = policy.Assessment((), None, None, result, 0).public
        self.assertEqual(view["status"], "partial")
        self.assertEqual(view["engineCount"], 1)
        self.assertIn("unsupported-script-engine", view["reasons"])

    def test_declared_jarjar_and_classpath_metadata_are_inspected(self):
        child = archive({"META-INF/neoforge.mods.toml": declaration("kubejs")})
        name = "META-INF/jarjar/child.jar"
        outer = archive({name: child, "META-INF/jarjar/metadata.json": json.dumps({"jars": [nested_entry(name)]})})
        row = self.row(outer, name="j/0001/library.jar", kind="library")
        result = policy.engine_inventory(self.inputs, [row])
        self.assertEqual(result["checkedArchives"], 2)
        self.assertEqual(result["metadataFailures"], 0)
        self.assertEqual(result["engines"], [{"id": "kubejs", "version": "1.0", "sha256": row["sha256"], "path": row["path"], "nested": True}])
        self.assertEqual(policy.Assessment((), None, None, result, 0).public["status"], "partial")

    def test_invalid_or_missing_nested_declaration_never_proves_absence(self):
        samples = [b'{"jars":false}', b'{"jars":[{}]}',
                   json.dumps({"jars": [nested_entry("META-INF/jarjar/missing.jar")]}).encode(),
                   b'{"jars":[],"jars":[]}']
        for raw in samples:
            with self.subTest(raw=raw):
                row = self.row(archive({"META-INF/jarjar/metadata.json": raw}))
                result = policy.engine_inventory(self.inputs, [row])
                self.assertEqual(result["metadataFailures"], 1)
                self.assertEqual(policy.Assessment((), None, None, result, 0).public["status"], "partial")

    def test_malformed_mod_metadata_and_external_plugin_are_unknown(self):
        for raw in (b'[[mods]]\nmodId=2\nversion="1"', b'license="MIT"', b'[[mods]]\nmodId="kubejs"'):
            with self.subTest(raw=raw):
                row = self.row(archive({"META-INF/neoforge.mods.toml": raw}))
                self.assertEqual(policy.engine_inventory(self.inputs, [row])["metadataFailures"], 1)
        row = self.row(archive({"kubejs.plugins.txt": "owned.example.Plugin"}))
        result = policy.engine_inventory(self.inputs, [row])
        self.assertEqual(result["additionalPlugins"], 1)
        self.assertEqual(policy.Assessment((), None, None, result, 0).public["status"], "partial")

    def test_inventory_digest_binds_retained_bytes_not_only_engine_count(self):
        first = self.row(archive({"META-INF/neoforge.mods.toml": declaration(), "payload": "first"}))
        digest = policy.engine_inventory(self.inputs, [first])["sourceInventoryDigest"]
        second = self.row(archive({"META-INF/neoforge.mods.toml": declaration(), "payload": "second"}))
        self.assertNotEqual(policy.engine_inventory(self.inputs, [second])["sourceInventoryDigest"], digest)

    def test_exact_finite_paths_and_stock_depth(self):
        for name in policy.SCOPES:
            self.assertEqual(policy.scope(f"kubejs/{name}_scripts/folder/Я.ts"), name)
        for name in ("scripts/test.zs", "kubejs/server_scripts/test.d.ts", "kubejs/server_scripts/test.JS",
                     "kubejs/server_scripts/.hidden.js", "kubejs/server_scripts/CON.js", "kubejs/server_scripts/a/../b.js",
                     "kubejs/server_scripts/" + "a/" * 10 + "b.js"):
            with self.subTest(name=name):
                self.assertIsNone(policy.scope(name))


if __name__ == "__main__":
    unittest.main()
