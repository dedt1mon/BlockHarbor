"""Owned extraction, baseline identity and candidate build routing checks."""

from __future__ import annotations

from contextlib import closing
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from tools.windows_perf import preparation_probe, runner_support as runner

NONCE = "1" * 32
REQUIRED = ("main.py", "launcher/game.py", "launcher/version.py",
            "runtime/python.exe", "runtime/python313._pth")


def make_suite(parent, name="suite", nonce=NONCE):
    suite = parent / name
    suite.mkdir()
    (suite / runner.MARKER).write_text(json.dumps({
        "format": 1, "purpose": runner.PURPOSE, "kind": "suite",
        "nonce": nonce, "root": str(suite),
    }), encoding="utf-8")
    return suite


def make_case(suite, name="case", nonce=NONCE):
    case = suite / name
    case.mkdir(parents=True)
    (case / runner.MARKER).write_text(json.dumps({
        "format": 1, "purpose": runner.PURPOSE, "kind": "case",
        "nonce": nonce, "root": str(case), "suiteRoot": str(suite), "caseId": "2" * 32,
    }), encoding="utf-8")
    return case


def package(extra=()):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in REQUIRED:
            archive.writestr(name, (name + "\n").encode())
        for name, value in extra:
            if isinstance(name, str):
                # ZipInfo normalizes backslashes on Windows; malformed archive
                # fixtures must retain their actual unsafe on-disk filename.
                entry = zipfile.ZipInfo(name)
                entry.filename = entry.orig_filename = name
            else:
                entry = name  # Preserve the symlink fixture's metadata.
            archive.writestr(entry, value, compress_type=zipfile.ZIP_DEFLATED)
    payload = stream.getvalue()
    image = bytearray(512)
    image[:2] = b"MZ"
    struct.pack_into("<I", image, 0x3C, 0x80)
    image[0x80:0x86] = b"PE\0\0\x64\x86"
    struct.pack_into("<H", image, 0x80 + 20, 240)
    struct.pack_into("<H", image, 0x80 + 24, 0x20B)
    struct.pack_into("<I", image, 0x80 + 24 + 60, 512)
    struct.pack_into("<I", image, 0x80 + 24 + 108, 16)
    return bytes(image) + payload + struct.pack(
        "<Q32s16s", len(payload), hashlib.sha256(payload).digest(), b"BlockHarborPKG18")


class ExtractionTests(unittest.TestCase):
    def test_verified_executable_produces_compatible_receipt_without_mutating_source(self):
        with tempfile.TemporaryDirectory() as temp:
            suite = make_suite(Path(temp))
            exe, output = suite / "baseline.exe", suite / "app"
            original = package()
            exe.write_bytes(original)
            result = runner.extract_executable(exe, output, suite, NONCE,
                expected_sha256=hashlib.sha256(original).hexdigest())
            _, receipt = preparation_probe.verify_app_directory(output)
            self.assertEqual(receipt["receiptFiles"], len(REQUIRED))
            self.assertEqual(result["payload_sha256"], receipt["packageDigest"])
            self.assertEqual(exe.read_bytes(), original)
            self.assertFalse(result["instrumented"])
            with self.assertRaises(ValueError):
                runner.extract_executable(exe, output, suite, NONCE)

    def test_wrong_baseline_hash_and_corrupt_payload_fail_before_any_extraction(self):
        with tempfile.TemporaryDirectory() as temp:
            suite = make_suite(Path(temp))
            exe, output = suite / "baseline.exe", suite / "app"
            original = package()
            exe.write_bytes(original)
            with self.assertRaises(ValueError):
                runner.extract_executable(exe, output, suite, NONCE, expected_sha256="0" * 64)
            self.assertFalse(output.exists())
            damaged = bytearray(original)
            damaged[520] ^= 1
            exe.write_bytes(damaged)
            with self.assertRaises(ValueError):
                runner.extract_executable(exe, output, suite, NONCE)
            self.assertFalse(output.exists())

    def test_windows_archive_escapes_aliases_and_conflicts_are_rejected_before_writes(self):
        link = zipfile.ZipInfo("redirect")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        cases = [
            [("../outside", b"bad")], [("folder\\outside", b"bad")],
            [("file:stream", b"bad")], [("NUL.txt", b"bad")],
            [(".INSTALLED.JSON", b"bad")], [("MAIN.py", b"bad")],
            [("file", b"bad"), ("file/child", b"bad")], [(link, b"../outside")],
            [("bad. /child", b"bad")], [("/absolute", b"bad")],
        ]
        for extra in cases:
            with self.subTest(extra=str(extra)), tempfile.TemporaryDirectory() as temp:
                parent = Path(temp)
                sentinel = parent / "outside"
                sentinel.write_bytes(b"untouched")
                suite = make_suite(parent)
                exe, output = suite / "bad.exe", suite / "app"
                exe.write_bytes(package(extra))
                with self.assertRaises(ValueError):
                    runner.extract_executable(exe, output, suite, NONCE)
                self.assertFalse(output.exists())
                self.assertEqual(sentinel.read_bytes(), b"untouched")

    def test_owned_paths_reject_foreign_nonce_ancestors_and_symlink_destinations(self):
        with tempfile.TemporaryDirectory() as temp:
            parent = Path(temp)
            suite, foreign = make_suite(parent), parent / "foreign"
            case = make_case(suite)
            foreign.mkdir()
            self.assertEqual(runner.owned_root(case, NONCE), case)
            with self.assertRaises(ValueError):
                runner.owned_root(case, "f" * 32)
            with self.assertRaises(ValueError):
                runner.write_json(suite, foreign / "report.json", {})
            try:
                (case / "linked").symlink_to(foreign, target_is_directory=True)
            except OSError:
                return  # Windows without symlink privileges still checks ownership above.
            with self.assertRaises(ValueError):
                runner.write_json(case, case / "linked" / "report.json", {})
            self.assertFalse((foreign / "report.json").exists())


class FixtureAndIdentityTests(unittest.TestCase):
    def test_cold_seed_does_not_precreate_profiles_or_use_default_windows_vault_path(self):
        with tempfile.TemporaryDirectory() as temp:
            suite = make_suite(Path(temp))
            case = make_case(suite)
            app = suite / "app"
            app.mkdir()
            with patch.dict(os.environ):
                result = runner.seed_empty(app, case, NONCE)
                self.assertNotEqual(Path(result["data_root"]), Path(os.environ["LOCALAPPDATA"]) / "BlockHarbor")
            with closing(sqlite3.connect(case / "data" / "settings.sqlite3")) as database:
                tables = database.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                settings = dict(database.execute("SELECT key,value FROM settings"))
            self.assertEqual(tables, [("settings",)])
            self.assertEqual(settings["starterPending"], "1")
            self.assertEqual(settings["steamAutoStart"], "0")
            self.assertEqual(settings["autoUpdate"], "0")
            before = (case / "data" / "settings.sqlite3").read_bytes()
            with self.assertRaises(ValueError):
                runner.seed_empty(app, case, NONCE)
            self.assertEqual((case / "data" / "settings.sqlite3").read_bytes(), before)

    def test_comparison_identity_requires_same_inputs_and_preserves_uncomparable_observation(self):
        with tempfile.TemporaryDirectory() as temp:
            suite = make_suite(Path(temp))
            sample, conditions = suite / "raw.json", suite / "conditions.json"
            value = {"schema": 1, "status": "passed", "scenario": "play-installed",
                     "measurement_kind": "windows-exe-ui", "method": "physical-ui",
                     "confirmation": "human-confirmed", "metrics": {"menu_ms": 1234}}
            sample.write_text(json.dumps(value))
            conditions.write_text(json.dumps({"comparison_conditions": {"machineNonce": NONCE}}))

            def register(name, fingerprint=None, variant="baseline"):
                return runner.register_sample(sample, suite / (name + ".json"), suite, NONCE,
                    variant=variant, repetition=1, conditions=conditions, exe_hash="a" * 64,
                    content_fingerprint=fingerprint)["comparison_key"]

            self.assertIsNone(register("missing"))
            first = register("baseline", "b" * 64)
            self.assertEqual(first, register("candidate", "b" * 64, "candidate"))
            self.assertNotEqual(first, register("different-java", "c" * 64))
            self.assertEqual(json.loads((suite / "missing.json").read_text())["metrics"], {"menu_ms": 1234})
            value["confirmation"] = "automatic"
            sample.write_text(json.dumps(value))
            self.assertNotEqual(first, register("different-method", "b" * 64))
            value["scenario"] = "startup-cold"
            sample.write_text(json.dumps(value))
            self.assertIsNotNone(register("cold"))

    def test_candidate_builder_uses_its_own_packaging_module_in_a_fresh_process(self):
        with tempfile.TemporaryDirectory() as temp:
            parent = Path(temp)
            suite = make_suite(parent)
            source = parent / "candidate"
            tools = source / "tools"
            tools.mkdir(parents=True)
            (tools / "windows_payload.py").write_text("IDENTITY = 'candidate-packaging'\n")
            (tools / "build_windows.py").write_text(
                "import argparse,json\nfrom pathlib import Path\nimport windows_payload\n"
                "p=argparse.ArgumentParser()\n"
                "for name in ('go','cache','output'): p.add_argument('--'+name)\n"
                "a=p.parse_args()\nout=Path(a.output); out.mkdir()\n"
                "(out/'BlockHarbor.exe').write_text(windows_payload.IDENTITY)\n"
                "(out/'arguments.json').write_text(json.dumps(vars(a)))\n")
            compiler = suite / "go.exe"
            compiler.write_bytes(b"not executed by this routing fixture")
            output, cache = suite / "build", suite / "cache"
            completed = subprocess.run([sys.executable, "-B", str(Path(runner.__file__).resolve()),
                "build-candidate", "--source", str(source), "--output", str(output),
                "--cache", str(cache), "--suite-root", str(suite), "--nonce", NONCE,
                "--go", str(compiler)], capture_output=True, text=True, timeout=10)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual((output / "BlockHarbor.exe").read_text(), "candidate-packaging")
            self.assertEqual(json.loads((output / "arguments.json").read_text()), {
                "go": str(compiler), "cache": str(cache), "output": str(output)})


class UIReuseTests(unittest.TestCase):
    def retained_suite(self, parent):
        old = make_suite(parent, "retained", "3" * 32)
        seed = make_case(old, "cases/baseline-cold-1", "3" * 32)
        exe = old / "variants" / "baseline" / "BlockHarbor.exe"
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"pinned published executable for this isolated test")
        pin = {"executable": {"sha256": hashlib.sha256(exe.read_bytes()).hexdigest(),
                              "size": exe.stat().st_size}}
        (old / "baseline-lock.json").write_text(json.dumps(pin))
        (old / "samples").mkdir()
        (old / "samples" / "baseline-cold-1.json").write_text(json.dumps({
            "schema": 1, "status": "passed", "scenario": "cold", "variant": "baseline",
            "repetition": 1, "measurement_kind": "supplemental-backend",
            "executable_sha256": pin["executable"]["sha256"],
        }))
        cache = seed / "data" / "game-cache"
        (seed / "fixture.json").write_text(json.dumps({
            "minecraft": "1.21.1", "neoforge": "21.1.267", "cachePath": str(cache),
            "dataRoot": str(seed / "data"),
        }))
        dependencies = {
            "assets/objects/ab/asset": b"verified asset bytes",
            "libraries/net/neoforged/loader.jar": b"verified library bytes",
            "runtime/java-21/bin/java.exe": b"verified Java input",
            "versions/1.21.1/1.21.1.jar": b"verified Minecraft client",
            "installer-cache/neoforge/installer.jar": b"verified installer",
            "installer-cache/neoforge/source.json": b'{"sha256":"fixture"}',
            "installer-inputs/neoforge/manifest.json": b'{"format":1}',
        }
        excluded = {
            "worlds/private/level.dat": b"old private world",
            "mods/user.jar": b"old user mod",
            "settings.sqlite3": b"old settings in unexpected cache position",
            "libraries/worlds/nested.dat": b"nested world is still not an input",
            "versions/1.21.1/.blockharbor-install.json": b"old installation receipt",
            "versions/neoforge/.blockharbor-loader-ready.json": b"old loader receipt",
            "runtime/java-21/.blockharbor-verified.json": b"old Java verification receipt",
            "runtime/java-21/.BLOCKHARBOR-VERIFIED.JSON": b"same receipt on Windows",
            "libraries/incomplete.jar.part": b"unfinished download",
            "libraries/uppercase.jar.PART": b"unfinished download on Windows",
            "installer-cache/neoforge/installer.json": b"partial download metadata",
            "installer-cache/neoforge/INSTALLER.JSON": b"same partial metadata on Windows",
            "runtime/.blockharbor-java-partial/incomplete": b"unfinished unpack",
            "runtime/.BLOCKHARBOR-JAVA-UPPERCASE/incomplete": b"unfinished unpack on Windows",
            ".blockharbor-loader-catalog.json": b"old catalog",
        }
        for name, content in {**dependencies, **excluded}.items():
            target = cache / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        (seed / "data" / "settings.sqlite3").write_bytes(b"private old profile; do not read or copy")
        suite = make_suite(parent, "new")
        case = make_case(suite, "cases/baseline-ui-first-prepare")
        (case / "data").mkdir()
        (case / "data" / "settings.sqlite3").write_bytes(b"new isolated fixture settings")
        return old, seed, cache, suite, case, pin, dependencies

    def test_reuse_is_an_independent_dependency_copy_with_no_old_receipts_or_profile_data(self):
        with tempfile.TemporaryDirectory() as temp:
            old, _seed, cache, suite, case, pin, dependencies = self.retained_suite(Path(temp))
            before = {str(p.relative_to(old)): (p.read_bytes(), p.stat().st_mtime_ns)
                      for p in old.rglob("*") if p.is_file()}
            with patch.object(runner, "_baseline_pin", return_value=pin):
                result = runner.seed_ui_cache(old, case, suite, NONCE)
                candidate = make_case(suite, "cases/candidate-ui-first-prepare")
                runner.seed_ui_cache(old, candidate, suite, NONCE)
            destination = case / "data" / "game-cache"
            actual = {str(p.relative_to(destination)).replace(os.sep, "/"): p.read_bytes()
                      for p in destination.rglob("*") if p.is_file()}
            self.assertEqual(actual, dependencies)
            self.assertEqual(result["copied_bytes"], sum(map(len, dependencies.values())))
            self.assertEqual(result["copied_files"], len(dependencies))
            self.assertTrue(result["normal_play_revalidates"])
            self.assertTrue(result["copied_before_measurement"])
            self.assertFalse(result["completion_receipts_copied"])
            self.assertFalse(result["profiles_worlds_settings_copied"])
            self.assertFalse(result["empty_cache_preparation"])
            self.assertNotIn(str(old), json.dumps(result))
            self.assertEqual((case / "data" / "settings.sqlite3").read_bytes(), b"new isolated fixture settings")
            # Mutation during the baseline warmup must not affect the retained
            # source or the candidate's independent input copy.
            relative = "assets/objects/ab/asset"
            self.assertFalse(os.path.samefile(destination / relative, cache / relative))
            (destination / relative).write_bytes(b"baseline-only edit")
            self.assertEqual((candidate / "data" / "game-cache" / relative).read_bytes(), dependencies[relative])
            after = {str(p.relative_to(old)): (p.read_bytes(), p.stat().st_mtime_ns)
                     for p in old.rglob("*") if p.is_file()}
            self.assertEqual(before, after)

    def test_reuse_rejects_foreign_markers_failed_samples_wrong_baseline_and_fixture_escapes(self):
        changes = [
            ("suite", {"purpose": "unrelated application"}),
            ("suite", {"nonce": None}),
            ("suite", {"root": "/another-root"}),
            ("case", {"nonce": "f" * 32}),
            ("sample", {"status": "failed"}),
            ("sample", {"executable_sha256": "f" * 64}),
            ("sample", {"scenario": "replay"}),
            ("fixture", {"cachePath": "/real-user-data"}),
            ("fixture", {"dataRoot": "/real-user-data"}),
            ("fixture", {"neoforge": "21.1.other"}),
            ("exe", None),
        ]
        for kind, update in changes:
            with self.subTest(kind=kind, update=update), tempfile.TemporaryDirectory() as temp:
                old, seed, _cache, suite, case, pin, _dependencies = self.retained_suite(Path(temp))
                target = {"suite": old / runner.MARKER, "case": seed / runner.MARKER,
                          "sample": old / "samples" / "baseline-cold-1.json",
                          "fixture": seed / "fixture.json",
                          "exe": old / "variants" / "baseline" / "BlockHarbor.exe"}[kind]
                if kind == "exe":
                    target.write_bytes(b"x" * target.stat().st_size)
                else:
                    value = json.loads(target.read_text())
                    value.update(update)
                    target.write_text(json.dumps(value))
                with patch.object(runner, "_baseline_pin", return_value=pin), self.assertRaises(ValueError):
                    runner.seed_ui_cache(old, case, suite, NONCE)
                self.assertFalse((case / "data" / "game-cache").exists())

    def test_reuse_rejects_redirected_sources_and_destinations_without_touching_target(self):
        for target_kind in ("source-file", "source-suite", "destination"):
            with self.subTest(target_kind=target_kind), tempfile.TemporaryDirectory() as temp:
                parent = Path(temp)
                old, _seed, cache, suite, case, pin, _dependencies = self.retained_suite(parent)
                outside = parent / "real-user-data"
                outside.mkdir()
                sentinel = outside / "world.dat"
                sentinel.write_bytes(b"untouched real data")
                try:
                    if target_kind == "source-file":
                        (cache / "libraries" / "redirected.jar").symlink_to(sentinel)
                    elif target_kind == "source-suite":
                        redirected = parent / "redirected-suite"
                        redirected.symlink_to(old, target_is_directory=True)
                        old = redirected
                    else:
                        (case / "data" / "game-cache").symlink_to(outside, target_is_directory=True)
                except OSError:
                    continue  # Windows without symlink privilege still exercises ordinary guards.
                with patch.object(runner, "_baseline_pin", return_value=pin), self.assertRaises(ValueError):
                    runner.seed_ui_cache(old, case, suite, NONCE)
                self.assertEqual(list(outside.iterdir()), [sentinel])
                self.assertEqual(sentinel.read_bytes(), b"untouched real data")

    def test_reuse_rejects_existing_cache_foreign_destination_and_oversize_inputs_before_writes(self):
        for fault in ("existing", "foreign-case", "same-suite", "file-limit", "byte-limit"):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as temp:
                old, _seed, _cache, suite, case, pin, _dependencies = self.retained_suite(Path(temp))
                destination = case / "data" / "game-cache"
                if fault == "existing":
                    destination.mkdir()
                    (destination / "keep").write_bytes(b"existing cache stays unchanged")
                elif fault == "foreign-case":
                    case = make_case(old, "foreign-target", "3" * 32)
                elif fault == "same-suite":
                    old = suite
                with patch.object(runner, "_baseline_pin", return_value=pin), \
                     patch.object(runner, "MAX_REUSED_CACHE_FILES", 1 if fault == "file-limit" else 100000), \
                     patch.object(runner, "MAX_REUSED_CACHE_BYTES", 1 if fault == "byte-limit" else 20 * 1024**3), \
                     self.assertRaises(ValueError):
                    runner.seed_ui_cache(old, case, suite, NONCE)
                if fault == "existing":
                    self.assertEqual((destination / "keep").read_bytes(), b"existing cache stays unchanged")
                    self.assertEqual(len(list(destination.iterdir())), 1)
                else:
                    self.assertFalse(destination.exists())


if __name__ == "__main__":
    unittest.main()
