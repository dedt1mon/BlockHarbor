"""Source-bound M5 App/IPC/room-relay verification with explicit live limits.

The owned Python children substitute Minecraft/e4/Quick Skin observations.
Passing this verifier never marks Steam, genuine rendering or two-PC play PASS.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import io
from pathlib import Path
import re
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
for directory in (ROOT, ROOT / "tests"):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))

from launcher import room_wire
from tests.test_room_appearance import AppearanceIntegrationTests, AppearancePrimaryTests, AppearanceProtocolTests
from tools.fixtures.room_appearance import SCOPE

FORMAT = "BlockHarborM5RoomAppearance/1"
CLASSES = (AppearanceIntegrationTests, AppearancePrimaryTests, AppearanceProtocolTests)
CASES = tuple((case, method) for case in CLASSES for method in sorted(name for name in dir(case) if name.startswith("test_")))
CHECKS = tuple(method.removeprefix("test_").replace("_", "-") for _case, method in CASES)
THREE_PROCESSES = frozenset({"test_second_window_independence_and_explicit_primary_cas",
                              "test_star_relay_has_no_guest_link_and_revokes_only_one_admission"})


def _source_hashes():
    paths = {Path(__file__).resolve(), ROOT / "main.py", ROOT / "requirements.txt",
             ROOT / "tests/test_room_appearance.py", ROOT / "tools/fixtures/room_appearance.py",
             ROOT / "tools/fixtures/room_join.py", ROOT / "tests/test_room_join.py", ROOT / "tests/test_room_transport.py",
             ROOT / "tests/test_room_exchange.py", ROOT / "tests/test_run_candidate_recheck.py",
             ROOT / "tests/test_run_preparation.py", ROOT / "tests/test_run_manifest.py",
             *ROOT.joinpath("launcher").rglob("*.py"), *ROOT.joinpath("launcher").rglob("*.json")}
    return {path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(paths)}


def _commit():
    value = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if not re.fullmatch(r"[a-f0-9]{40}", value):
        raise ValueError("M5 source commit is unavailable")
    return value


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _completed(value):
    """Strict finite reader; no process launch or evidence construction."""
    _require(type(value) is dict and set(value) == {"format", "status", "scope", "sourceCommit", "sourceSha256", "checks"}, "Invalid M5 report fields")
    _require(value["format"] == FORMAT and value["status"] == "PASS", "M5 report is incomplete")
    _require(type(value["sourceCommit"]) is str and re.fullmatch(r"[a-f0-9]{40}", value["sourceCommit"]), "Invalid M5 commit")
    scope = value["scope"]
    _require(type(scope) is dict and set(scope) == set(SCOPE) | {"nativeWindowsFilePolicy"}
             and type(scope["nativeWindowsFilePolicy"]) is bool, "Invalid M5 scope")
    for key, expected in SCOPE.items():
        _require(type(scope[key]) is type(expected) and scope[key] == expected, "M5 report overclaims live acceptance")
    _require(type(value["checks"]) is list and len(value["checks"]) == len(CASES), "Missing M5 checks")
    for index, (case, method) in enumerate(CASES):
        row = value["checks"][index]
        _require(type(row) is dict and set(row) == {"name", "status", "testsRun", "failures", "errors", "skipped", "ownedProcesses"}, "Invalid M5 check")
        _require(row["name"] == CHECKS[index] and row["status"] == "PASS", "M5 check missing or unsuccessful")
        for field, expected in (("testsRun", 1), ("failures", 0), ("errors", 0), ("skipped", 0)):
            _require(type(row[field]) is int and row[field] == expected, "M5 assertion run did not complete")
        processes = row["ownedProcesses"]
        count = (3 if method in THREE_PROCESSES else 2) if case is AppearanceIntegrationTests else 0
        _require(type(processes) is list and len(processes) == count, "M5 process evidence is missing")
        seen = set()
        for process in processes:
            _require(type(process) is dict and set(process) == {"pid", "birth"}
                     and type(process["pid"]) is int and 0 < process["pid"] < 2**31
                     and type(process["birth"]) is str and 0 < len(process["birth"]) <= 128
                     and process["birth"] != "unknown" and process["pid"] not in seen, "M5 process identity is invalid")
            seen.add(process["pid"])
    _require(type(value["sourceSha256"]) is dict and value["sourceSha256"] == _source_hashes(), "M5 report describes different source bytes")
    return value


def read_report(path):
    path = Path(path)
    _require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= 2 * 1024 * 1024, "Invalid M5 report file")
    return _completed(room_wire.loads(path.read_bytes(), maximum=2 * 1024 * 1024))


def verify():
    value = {"format": FORMAT, "status": "FAIL", "scope": {**SCOPE, "nativeWindowsFilePolicy": sys.platform == "win32"},
             "sourceCommit": _commit(), "sourceSha256": _source_hashes(), "checks": []}
    for index, (case, method) in enumerate(CASES):
        instance, output = case(method), io.StringIO()
        result = unittest.TextTestRunner(stream=output, verbosity=0).run(unittest.TestSuite([instance]))
        passed = result.wasSuccessful() and result.testsRun == 1 and not result.skipped
        processes = copy.deepcopy(getattr(getattr(instance, "fixture", None), "process_identities", []))
        value["checks"].append({"name": CHECKS[index], "status": "PASS" if passed else "FAIL", "testsRun": result.testsRun,
            "failures": len(result.failures), "errors": len(result.errors), "skipped": len(result.skipped), "ownedProcesses": processes})
        if not passed:
            print(output.getvalue(), file=sys.stderr)
            return value
    if value["sourceSha256"] != _source_hashes():
        print("M5 source changed during verification; rerun on a stable checkout.", file=sys.stderr)
        return value
    value["status"] = "PASS"
    return _completed(value)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    arguments = parser.parse_args(argv)
    value = verify()
    arguments.output.parent.mkdir(parents=True, exist_ok=True)
    arguments.output.write_bytes(room_wire.json_bytes(value))
    print("M5 owned-process appearance and room relay:", value["status"], "(live Steam/Minecraft/skin rendering NOT_RUN)")
    return 0 if value["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
