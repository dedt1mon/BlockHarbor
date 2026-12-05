"""Compile the real adapter against hand-written asynchronous API doubles."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class SteamAdapterLifecycleTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("c++"), "SDK-free adapter test requires a local C++17 compiler")
    def test_cancelled_sdk_lobby_results_are_drained_without_reviving_rooms(self):
        with tempfile.TemporaryDirectory() as temporary:
            executable = Path(temporary) / ("adapter-test.exe" if os.name == "nt" else "adapter-test")
            compiled = subprocess.run(
                [shutil.which("c++"), "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror",
                 "-I", str(ROOT / "tests/fixtures/steam_api_stub"),
                 str(ROOT / "tests/fixtures/steam_adapter_lifecycle.cpp"), "-o", str(executable)],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(compiled.returncode, 0, compiled.stdout + compiled.stderr)
            result = subprocess.run([str(executable)], check=True, capture_output=True, text=True, timeout=10)
            report = json.loads(result.stdout)
            self.assertEqual(report["scenarios"], 7)
            self.assertEqual(report["scope"], "SDK-free actual adapter with delayed call results")


if __name__ == "__main__":
    unittest.main()
