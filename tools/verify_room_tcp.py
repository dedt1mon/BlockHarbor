"""Source-bound M6 TCP/control checks with real local sockets and native IO.

The carrier and world observations used by the Python scenarios are controlled
fixtures. Neither a working echo tunnel nor native socket ownership proves a
Minecraft login, a live Steam connection or two-computer gameplay.
"""
from __future__ import annotations

import argparse
import ast
import copy
import hashlib
import importlib
import io
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from launcher import room_wire, sessions
from launcher.run_world_observation import _report_reader
from launcher.steam_bridge_endpoint import owns_listener


FORMAT = "BlockHarborM6TcpVerification/1"
MODULES = ("tests.test_room_tcp", "tests.test_room_tcp_service", "tests.test_room_tcp_api")
MINIMUM_CASES = {"tests.test_room_tcp": 22, "tests.test_room_tcp_service": 25, "tests.test_room_tcp_api": 13}
ROUND_TRIP = "tests.test_room_tcp.RoomTcpTests.test_real_tcp_megabyte_round_trip_and_half_close_with_concurrent_room_message"
ROUND_TRIP_BYTES = 1024 * 1024
ROUND_TRIP_SHA256 = hashlib.sha256(bytes(range(256)) * 4096).hexdigest()
SCOPE = {
    "tcp": "real-local-loopback-sockets",
    "carrier": "controlled-authenticated-provider",
    "worldAuthority": "controlled-observer-receipts",
    "minecraftAuthentication": "unchanged-not-exercised",
    "genuineObserver": "separate-jvm-gate",
    "ui": "separate-node-and-browser-gates",
    "gameMain": "NOT_RUN",
    "liveSteam": "NOT_RUN",
    "twoComputerGameplay": "NOT_RUN",
    "gpuRendering": "NOT_RUN",
    "voiceChannel": "NOT_IMPLEMENTED",
}
MAX_REPORT = 2 * 1024 * 1024


def _require(value, message):
    if not value:
        raise ValueError(message)


def _specifications(root=ROOT):
    """Read the complete finite test set without importing or executing tests."""
    root = Path(root)
    cases = []
    for module in MODULES:
        path = root / (module.replace(".", "/") + ".py")
        _require(path.is_file() and not path.is_symlink(), "A mandatory TCP scenario module is missing")
        tree = ast.parse(path.read_text("utf-8"), filename=str(path))
        found = []
        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            methods = sorted(item.name for item in node.body
                             if isinstance(item, ast.FunctionDef) and item.name.startswith("test_"))
            for method in methods:
                found.append((module, node.name, method))
        _require(len(found) >= MINIMUM_CASES[module], "A mandatory TCP scenario module lost required checks")
        cases.extend(sorted(found))
    identifiers = [".".join(row) for row in cases]
    _require(len(identifiers) == len(set(identifiers)) and ROUND_TRIP in identifiers,
             "The TCP scenario inventory is incomplete or ambiguous")
    return tuple(cases)


def source_hashes(root=ROOT):
    root = Path(root).resolve()
    required = {
        "main.py", "requirements.txt", "LICENSE", "tools/verify_room_tcp.py",
        "tools/build_tcp_world_agent.py", "tools/verify_tcp_world_agent.py", "tools/verify_world_join_agent.py",
        "tools/verify_tcp_world_launch.py",
        "tools/steam_bridge_smoke.py", "tools/smoke_room_tcp_ui.py", "tests/test_steam_bridge.py",
        "tests/test_room_transport.py", "tests/test_room_tcp.py", "tests/test_room_tcp_service.py",
        "tests/test_room_tcp_api.py", "tests/test_execution_launch.py",
        "ui/app.js", "ui/index.html", "ui/room-tcp.js", "ui/room-tcp.css", "ui/room-capabilities.js",
        "tests/ui-room-tcp.cjs", "tests/ui-room-capabilities.cjs",
        "launcher/tcp_world_agent.json", "bundled/execution/blockharbor-tcp-world.jar",
    }
    paths = {root / name for name in required}
    paths.update(root.joinpath("launcher").rglob("*.py"))
    paths.update(root.joinpath("launcher").rglob("*.json"))
    for pattern in ("*.js", "*.css", "*.html", "*.json"):
        paths.update(root.joinpath("ui").rglob(pattern))
    paths.update(root.joinpath("java/tcp_world_agent").rglob("*.java"))
    paths.update(root.joinpath("tests").glob("test_tcp_world*.py"))
    paths.update(root.joinpath("tests").glob("test_room_tcp*.py"))
    paths.update(root.joinpath("tests").glob("test_room_capabilities.py"))
    _require(any("java/tcp_world_agent/src/" in path.as_posix() for path in paths), "TCP observer sources are missing")
    _require(all(path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(root) for path in paths),
             "TCP source inventory is missing or redirected")
    return {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(paths)}


def validate_bundle(root=ROOT):
    """Pure package guard for the exact shipped observer and owned sources."""
    from tools.build_tcp_world_agent import validate_bundle as validate_observer
    return validate_observer(Path(root))


def _commit(root=ROOT):
    value = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True, timeout=10).strip()
    _require(re.fullmatch(r"[0-9a-f]{40}", value), "TCP source commit is unavailable")
    return value


def _native_probe():
    from tools.steam_bridge_smoke import EchoService
    _require(sys.platform in {"win32", "linux"}, "Native TCP verification requires Windows or Linux")
    echo = EchoService()
    try:
        identity = sessions.process_identity(os.getpid())
        _require(type(identity) is dict and identity.get("birth") not in {None, "", "unknown"},
                 "Native probe has no owned process identity")
        _require(echo.listener.getsockname() == ("127.0.0.1", echo.port), "Native probe is not loopback-only")
        _require(owns_listener(identity, echo.port), "OS did not confirm the owned TCP listener")
        _require(not owns_listener({**identity, "birth": identity["birth"] + "-changed"}, echo.port),
                 "An obsolete process identity acquired a TCP endpoint")
        port = echo.port
    finally:
        echo.close()
    _require(not owns_listener(identity, port), "Released TCP listener retained endpoint authority")
    with tempfile.TemporaryDirectory(prefix="bh-m6-io-") as temporary:
        path = Path(temporary) / "receipt.bin"
        replacement = Path(temporary) / "next.bin"
        path.write_bytes(b"original-owned-receipt")
        replacement.write_bytes(b"replacement-owned-receipt")
        with _report_reader(path) as original:
            # Windows MoveFileEx rejects an open destination even with DELETE
            # sharing; use the application's POSIX-semantics publication.
            sessions._replace_record(replacement, path)
            _require(original.read() == b"original-owned-receipt", "Open receipt changed after atomic publication")
        _require(path.read_bytes() == b"replacement-owned-receipt", "Atomic publication did not expose the new receipt")
    return {"process": identity, "loopbackHost": "127.0.0.1", "ownedListener": "PASS",
            "wrongBirthDenied": "PASS", "releasedListenerDenied": "PASS",
            "atomicReplaceWhileOpen": "PASS", "retainedOriginalBytes": "PASS", "replacementBytes": "PASS",
            "nativeWindows": sys.platform == "win32"}


def validate_report(root, value, *, expected_commit=None, require_windows=False):
    """Strict report reader: no subprocess, networking or evidence construction."""
    root = Path(root)
    fields = {"format", "status", "scope", "platform", "pythonVersion", "sourceCommit", "sourceSha256",
              "checks", "nativeEvidence", "tcpEvidence"}
    _require(type(value) is dict and set(value) == fields and value["format"] == FORMAT and value["status"] == "PASS",
             "Incomplete TCP report or unexpected fields")
    _require(type(value["scope"]) is dict and value["scope"] == SCOPE, "TCP report overclaims live acceptance")
    _require(type(value["platform"]) is str and value["platform"] in {"win32", "linux"}, "Unverified TCP platform")
    _require(type(require_windows) is bool and (not require_windows or value["platform"] == "win32"),
             "Native Windows TCP evidence is required")
    _require(type(value["pythonVersion"]) is str and re.fullmatch(r"3\.[0-9]{1,2}\.[0-9]{1,3}", value["pythonVersion"]),
             "Invalid TCP Python runtime")
    _require(type(value["sourceCommit"]) is str and re.fullmatch(r"[0-9a-f]{40}", value["sourceCommit"]),
             "Invalid TCP source commit")
    if expected_commit is not None:
        _require(value["sourceCommit"] == expected_commit, "TCP report belongs to another commit")
    identifiers = [".".join(row) for row in _specifications(root)]
    checks = value["checks"]
    _require(type(checks) is list and len(checks) == len(identifiers), "Missing or extra TCP scenarios")
    for identifier, row in zip(identifiers, checks, strict=True):
        _require(type(row) is dict and set(row) == {"id", "status", "testsRun", "failures", "errors", "skipped",
                                                   "expectedFailures", "unexpectedSuccesses"}, "Invalid TCP scenario evidence")
        _require(row["id"] == identifier and row["status"] == "PASS", "Missing, reordered or failed TCP scenario")
        for key, expected in (("testsRun", 1), ("failures", 0), ("errors", 0), ("skipped", 0),
                              ("expectedFailures", 0), ("unexpectedSuccesses", 0)):
            _require(type(row[key]) is int and row[key] == expected, "TCP scenario did not complete every assertion")
    native = value["nativeEvidence"]
    _require(type(native) is dict and set(native) == {"process", "loopbackHost", "ownedListener", "wrongBirthDenied",
        "releasedListenerDenied", "atomicReplaceWhileOpen", "retainedOriginalBytes", "replacementBytes", "nativeWindows"},
        "Invalid native TCP evidence")
    _require(native["loopbackHost"] == "127.0.0.1" and type(native["nativeWindows"]) is bool
             and native["nativeWindows"] == (value["platform"] == "win32"), "Native TCP platform mismatch")
    for field in ("ownedListener", "wrongBirthDenied", "releasedListenerDenied", "atomicReplaceWhileOpen",
                  "retainedOriginalBytes", "replacementBytes"):
        _require(native[field] == "PASS", "Native TCP IO check is missing")
    process = native["process"]
    _require(type(process) is dict and set(process) == {"pid", "birth"} and type(process["pid"]) is int
             and 0 < process["pid"] < 2**31 and type(process["birth"]) is str
             and 0 < len(process["birth"]) <= 128 and process["birth"] != "unknown", "Unbound native TCP probe process")
    evidence = value["tcpEvidence"]
    _require(type(evidence) is dict and set(evidence) == {"verifiedBytes", "sha256", "halfClose", "concurrentRoomMessage",
                                                        "localHost", "provider"}, "Missing TCP returned-byte evidence")
    _require(type(evidence["verifiedBytes"]) is int and evidence["verifiedBytes"] == ROUND_TRIP_BYTES
             and evidence["sha256"] == ROUND_TRIP_SHA256 and evidence["halfClose"] == "PASS"
             and evidence["concurrentRoomMessage"] == "PASS" and evidence["localHost"] == "127.0.0.1"
             and evidence["provider"] == "authenticated-fixture", "TCP returned-byte evidence is incomplete")
    _require(type(value["sourceSha256"]) is dict and value["sourceSha256"] == source_hashes(root),
             "TCP report describes different source bytes")
    validate_bundle(root)
    return value


def read_report(path, *, root=ROOT, expected_commit=None, require_windows=False):
    path = Path(path)
    _require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= MAX_REPORT, "Invalid TCP report file")
    return validate_report(root, room_wire.loads(path.read_bytes(), maximum=MAX_REPORT),
                           expected_commit=expected_commit, require_windows=require_windows)


def verify(root=ROOT):
    root = Path(root)
    _require(root.resolve() == ROOT, "Run the verifier from its own source checkout")
    validate_bundle(root)
    sources = source_hashes(root)
    value = {"format": FORMAT, "status": "FAIL", "scope": copy.deepcopy(SCOPE), "platform": sys.platform,
             "pythonVersion": sys.version.split()[0], "sourceCommit": _commit(root), "sourceSha256": sources,
             "checks": [], "nativeEvidence": {}, "tcpEvidence": {}}
    for module, class_name, method in _specifications(root):
        case = getattr(importlib.import_module(module), class_name)
        _require(isinstance(case, type) and issubclass(case, unittest.TestCase), "TCP scenario is not a unittest case")
        instance, output = case(method), io.StringIO()
        result = unittest.TextTestRunner(stream=output, verbosity=0).run(unittest.TestSuite([instance]))
        passed = (result.wasSuccessful() and result.testsRun == 1 and not result.skipped
                  and not result.expectedFailures and not result.unexpectedSuccesses)
        identifier = ".".join((module, class_name, method))
        value["checks"].append({"id": identifier, "status": "PASS" if passed else "FAIL", "testsRun": result.testsRun,
            "failures": len(result.failures), "errors": len(result.errors), "skipped": len(result.skipped),
            "expectedFailures": len(result.expectedFailures), "unexpectedSuccesses": len(result.unexpectedSuccesses)})
        if not passed:
            print(output.getvalue(), file=sys.stderr)
            return value
        if identifier == ROUND_TRIP:
            value["tcpEvidence"] = copy.deepcopy(instance.tcp_evidence)
    value["nativeEvidence"] = _native_probe()
    if sources != source_hashes(root):
        print("TCP source changed during verification; rerun on a stable checkout.", file=sys.stderr)
        return value
    value["status"] = "PASS"
    return validate_report(root, value)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    value = verify()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(room_wire.json_bytes(value))
    print("M6 controlled TCP and native IO:", value["status"], f"({len(value['checks'])} scenarios; live Steam/GameMain NOT_RUN)")
    return 0 if value["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
