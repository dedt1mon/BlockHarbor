import json
from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class SteamProductionAdapterTests(unittest.TestCase):
    def test_actual_production_adapter_with_handwritten_sdk_doubles(self):
        compiler = os.environ.get("BH_STEAM_TEST_CXX")
        if not compiler and os.name == "nt" and os.environ.get("MSYS2_LOCATION"):
            candidate = Path(os.environ["MSYS2_LOCATION"]) / "clang64/bin/clang++.exe"
            if candidate.is_file():
                compiler = str(candidate)
        compiler = compiler or shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")
        if not compiler:
            if os.environ.get("BH_REQUIRE_NATIVE_STEAM_TESTS") == "1":
                self.fail("Mandatory SDK-free native test requires a C++17 compiler")
            self.skipTest("SDK-free adapter tests require C++17")
        with tempfile.TemporaryDirectory() as temporary:
            executable = Path(temporary) / ("production-fixture.exe" if os.name == "nt" else "production-fixture")
            args = [compiler, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror",
                    "-I", str(ROOT / "tests/fixtures/steam_api_stub"),
                    str(ROOT / "tests/fixtures/steam_adapter_production.cpp"), "-o", str(executable)]
            if os.name == "nt":
                args.append("-static")  # No external C++ DLL setup is needed to run the fixture.
            compiled = subprocess.run(args, capture_output=True, text=True, timeout=60)
            self.assertEqual(compiled.returncode, 0, compiled.stdout + compiled.stderr)
            result = subprocess.run([str(executable)], check=True, capture_output=True, text=True, timeout=10)
            report = json.loads(result.stdout)
            self.assertEqual(report["scope"], "SDK-free production adapter contracts")
            self.assertEqual(report["scenarios"], 8)
            self.assertEqual(report["steamTwoClientAcceptance"], "NOT_RUN")
