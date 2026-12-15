"""The real-JVM gate must never turn missing or foreign evidence into success."""

import contextlib
import copy
import base64
import hashlib
import io
import json
from pathlib import Path, PureWindowsPath
import tempfile
import unittest
from unittest.mock import patch

from tools import smoke_execution_mods as smoke


class ExecutionModsSmokeContractTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_missing_jdk_writes_failed_report_without_download_or_skip(self):
        output = self.root / "report.json"
        with patch.object(smoke, "_upstream") as upstream, contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(smoke.verify(None, output, self.root / "cache"))
        upstream.assert_not_called()
        report = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["failure"]["phase"], "jdk")
        self.assertEqual(report["checks"], [])
        self.assertFalse(report["minecraftLaunched"])
        self.assertFalse(report["fullModDiscoverer"])
        self.assertNotIn("skipped", report)

    def test_agent_options_transport_canonical_unicode_config_as_ascii(self):
        config = self.root / "Моды test" / "route.conf"
        config.parent.mkdir()
        config.touch()
        options = smoke._agent_option(config)
        self.assertTrue(options.isascii())
        self.assertTrue(options.startswith("config64/1:"))
        encoded = options.removeprefix("config64/1:")
        self.assertEqual(base64.b64decode(encoded, validate=True).decode("utf-8"), str(config.resolve()))
        self.assertEqual(base64.b64encode(str(config.resolve()).encode("utf-8")).decode("ascii"), encoded)

    def test_native_transport_shortens_only_root_and_preserves_jar_names(self):
        owned = self.root / "Моды test"
        owned.mkdir()
        alias = self.root / "CHECKE~1"
        with patch("launcher.execution_mod_route.native_root", return_value=alias) as native:
            for relative in ("l/loader-4.0.45.jar", "l/JarJarFileSystems-0.4.1.jar", "m/Selected.JAR"):
                with self.subTest(relative=relative):
                    self.assertEqual(smoke._native_under(owned, owned / relative), str(alias / relative))
            self.assertEqual(native.call_args_list, [unittest.mock.call(owned)] * 3)
            with self.assertRaises(ValueError):
                smoke._native_under(owned, self.root / "outside.jar")

    def test_windows_private_work_remains_unicode_in_each_supported_codepage(self):
        parent = PureWindowsPath("C:/fixture-parent")
        for codepage, expected in ((1251, "mod-fixture Моды test"), (1252, "mod-fixture Mód test"),
                                   (65001, "mod-fixture Моды test")):
            with self.subTest(codepage=codepage):
                name = smoke._windows_work_name(parent, codepage)
                self.assertEqual(name, expected)
                self.assertFalse(name.isascii())
                self.assertIn(" ", name)
                value = str(parent / name)
                self.assertEqual(value.encode("cp" + str(codepage)).decode("cp" + str(codepage)), value)

    def test_windows_private_work_never_falls_back_to_ascii_or_hides_foreign_ancestors(self):
        parent = PureWindowsPath("C:/fixture-parent")
        for codepage in (None, True, "1252", 0, -1, 65536, 65534, 20127):
            with self.subTest(codepage=codepage), self.assertRaises(ValueError):
                smoke._windows_work_name(parent, codepage)
        with self.assertRaisesRegex(ValueError, "No supported Unicode private path"):
            smoke._windows_work_name(parent / "Несовместимый ancestor", 1252)

    def test_missing_native_alias_fails_before_download_and_never_skips(self):
        java = self.root / "jdk/bin/java"
        java.parent.mkdir(parents=True)
        java.touch()
        output = self.root / "report.json"

        def native(path):
            return path if str(path).isascii() else None

        with patch("launcher.execution_mod_route.native_root", side_effect=native), \
                patch.object(smoke, "_run", return_value="openjdk 21"), \
                patch.object(smoke, "_upstream") as upstream, contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(smoke.verify(str(java), output, self.root / "cache"))
        upstream.assert_not_called()
        report = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["failure"]["phase"], "native-paths")
        self.assertIn("ASCII native path alias is unavailable", report["failure"]["message"])
        self.assertEqual(report["checks"], [])
        self.assertNotIn("skipped", report)

    def test_windows_runtime_requires_physical_ascii_image_outside_unicode_mod_work(self):
        from launcher import execution_java
        from tools import smoke_execution_runtime as runtime

        work = self.root / "Моды test"
        work.mkdir()
        catalog = execution_java.catalog()
        cache = self.root / "runtime-cache"
        image = cache / catalog["root"]
        executable = image / catalog["executable"]
        executable.parent.mkdir(parents=True)
        executable.touch()
        with patch.object(smoke.sys, "platform", "win32"), \
                patch.object(execution_java, "catalog", return_value=catalog), \
                patch.object(runtime, "_managed_image", return_value=image) as managed, \
                patch.object(runtime, "_verified_file") as verify_file, \
                patch.object(smoke, "_native_root", side_effect=AssertionError("Do not alias the physical image")):
            selected, proof = smoke._runtime("unused-compiler-java", work, self.root / "objects", None)
            managed.assert_called_once_with(cache, self.root / "objects", catalog)
            self.assertEqual(selected, str(executable.resolve()))
            self.assertEqual(verify_file.call_count, len(catalog["files"]))
            self.assertEqual(proof["placement"], {"kind": "ascii-sibling-temporary-root",
                "canonicalImageRoot": str(image.resolve()), "canonicalExecutable": str(executable.resolve()),
                "physicalPathIsAscii": True, "unicodeImagePathTested": False})

            # Even an ASCII spelling supplied by the caller cannot conceal a
            # canonical image under the Unicode work root.
            foreign = work / "runtime/bin/java.exe"
            with patch.object(smoke.Path, "resolve", return_value=foreign), \
                    self.assertRaisesRegex(ValueError, "physically ASCII runtime"):
                smoke._runtime("unused-compiler-java", work, self.root / "objects", "ASCII~1/bin/java.exe")
            self.assertEqual(managed.call_count, 1)
            self.assertEqual(verify_file.call_count, len(catalog["files"]))

    def entry(self, raw=b"installer authenticated bytes"):
        name = "owned/fixture/1/fixture-1.jar"
        return {"path": name, "url": smoke.MOJANG + name, "size": len(raw),
                "sha1": hashlib.sha1(raw, usedforsecurity=False).hexdigest()}

    def test_corrupt_profile_cache_is_failed_without_redownload(self):
        entry = self.entry()
        target = self.root / ("profile-" + entry["sha1"])
        target.write_bytes(b"x" * entry["size"])
        with patch.object(smoke, "urlopen") as network, self.assertRaisesRegex(ValueError, "size/hash"):
            smoke._profile_fetch(entry, self.root)
        network.assert_not_called()
        self.assertEqual(target.read_bytes(), b"x" * entry["size"])

    def test_profile_dependency_cannot_change_origin_or_escape_path(self):
        entry = self.entry()
        cases = [{**entry, "url": "https://example.invalid/fixture.jar"},
                 {**entry, "path": "../fixture.jar", "url": smoke.MOJANG + "../fixture.jar"},
                 {**entry, "size": 20 * 1024**2}, {**entry, "sha1": "missing"}]
        with patch.object(smoke, "urlopen") as network:
            for case in cases:
                with self.subTest(case=case), self.assertRaisesRegex(ValueError, "Unsupported"):
                    smoke._profile_fetch(case, self.root)
        network.assert_not_called()

    def test_gate_completion_requires_every_named_check_once(self):
        complete = {"checks": [{"name": name, "status": "passed"} for name in smoke.CHECKS],
                    "runs": [{}, {}, {}]}
        smoke._complete(complete)
        missing = copy.deepcopy(complete)
        missing["checks"].pop()
        duplicate = copy.deepcopy(complete)
        duplicate["checks"][-1] = duplicate["checks"][0]
        failed = copy.deepcopy(complete)
        failed["checks"][3]["status"] = "skipped"
        two_runs = {**complete, "runs": [{}, {}]}
        for report in (missing, duplicate, failed, two_runs):
            with self.subTest(report=report), self.assertRaisesRegex(ValueError, "missing mandatory"):
                smoke._complete(report)

    def test_receipt_requires_exact_paths_line_count_and_final_lf(self):
        run = {"config": self.root / "route.conf", "receipt": self.root / "receipt"}
        config = smoke._config(self.root / "inputs/m", self.root / "inputs/l/loader-4.0.45.jar", run["receipt"])
        run["config"].write_bytes(config)
        lines = config.splitlines()
        expected = b"BlockHarborExecutionModsReceipt/1\n" + lines[1] + b"\n" + lines[2] + b"\n"
        run["receipt"].write_bytes(expected)
        smoke._check_receipt(run)
        for bad in (expected[:-1], expected + b"extra\n", expected.replace(b"mods=", b"other=")):
            run["receipt"].write_bytes(bad)
            with self.subTest(raw=bad), self.assertRaisesRegex(ValueError, "receipt"):
                smoke._check_receipt(run)

    def test_empty_mod_evidence_cannot_use_original_or_foreign_loader(self):
        game = self.root / "game"
        java = self.root / "runtime/bin/java"
        java.parent.mkdir(parents=True)
        java.touch()
        prepared = {"mods": self.root / "inputs/m", "loader": self.root / "inputs/l/loader-4.0.45.jar", "java": java}
        result = {"mods": str(prepared["mods"]), "game": str(game), "config": str(game / "config"),
                  "fmlModule": "fml_loader", "fmlClassLoader": "MC-BOOTSTRAP",
                  "fmlOrigin": "union:" + prepared["loader"].as_uri().removeprefix("file:") + "%231!/",
                  "javaHome": str(java.parent.parent), "processCommand": str(java), "early": [], "topLevel": [],
                  "emptyAfterOriginalAddition": True}
        with patch.object(smoke.neo, "_jar_uri", return_value=prepared["loader"]):
            smoke._check_result(result, prepared, game, empty=True)
            for key, value in (("mods", str(game / "mods")), ("early", [str(game / "mods/late.jar")]),
                               ("fmlModule", "foreign")):
                with self.subTest(key=key), self.assertRaises(ValueError):
                    smoke._check_result({**result, key: value}, prepared, game, empty=True)
        with patch.object(smoke.neo, "_jar_uri", return_value=self.root / "foreign-loader.jar"), self.assertRaises(ValueError):
            smoke._check_result(result, prepared, game, empty=True)


if __name__ == "__main__":
    unittest.main()
