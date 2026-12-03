"""Owned extraction, baseline identity and candidate build routing checks."""

from __future__ import annotations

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


def make_suite(parent):
    suite = parent / "suite"
    suite.mkdir()
    (suite / runner.MARKER).write_text(json.dumps({
        "format": 1, "purpose": runner.PURPOSE, "kind": "suite",
        "nonce": NONCE, "root": str(suite),
    }), encoding="utf-8")
    return suite


def make_case(suite):
    case = suite / "case"
    case.mkdir()
    (case / runner.MARKER).write_text(json.dumps({
        "format": 1, "purpose": runner.PURPOSE, "kind": "case",
        "nonce": NONCE, "root": str(case), "suiteRoot": str(suite), "caseId": "2" * 32,
    }), encoding="utf-8")
    return case


def package(extra=()):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in REQUIRED:
            archive.writestr(name, (name + "\n").encode())
        for name, value in extra:
            archive.writestr(name, value)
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
            with sqlite3.connect(case / "data" / "settings.sqlite3") as database:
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


if __name__ == "__main__":
    unittest.main()
