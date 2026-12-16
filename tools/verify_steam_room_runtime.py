"""Verify the exact Development room bundle and load it on native Windows.

The runtime probe loads the real executable/SDK DLL without SteamAPI_Init.
It proves the native dependency boundary, never a signed-in Steam session.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import struct
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
FORMAT = "BlockHarborSteamRoomVerification/1"
DIRECTORY = "bundled/steam-room/windows-x64"
EXE = "blockharbor-steam-room.exe"
DLL = "steam_api64.dll"
OVERLAY = "blockharbor-steam-overlay.dll"
RECEIPT = "steam-room-build.json"
FILES = {EXE, DLL, OVERLAY, "steam_appid.txt"}
SOURCES = {"tools/steam_room/steam_room.cpp", "tools/steam_room/wire.hpp",
           "tools/steam_room/overlay.cpp", "tools/build_steam_room.py"}
SDK_DLL = {"size": 319128, "sha256": "e6d9bafb9a41e42fba7b21553db49f8719027af3f0deb23ff86cfc44d60e776d"}
SDK_HEADER = {"size": 13091, "sha256": "2e936125192e54277657bc022688694c9e5ec40801d4e4fcdd939724b80d3670"}
SDK_LINK = {"size": 369416, "sha256": "7b68c738457211a088bdcf583ca08a294b48345dbb59a8aa3c8c63f3646c894c"}
PROBE = {"format": "BlockHarborSteamRoomRuntime/1", "protocol": 1, "appId": 480,
         "runtimeLoaded": True, "steamInitialized": False}
CHECKS = ("exact-development-runtime-files", "native-sources-match-build-receipt",
          "provided-sdk-165-redistributable-pin", "production-provider-validates-native-windows-layout",
          "windows-x64-native-load-without-steam-init")


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _hash(value):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _unique(pairs):
    value = {}
    for key, item in pairs:
        _require(key not in value, "Duplicate receipt key")
        value[key] = item
    return value


def _record(record):
    _require(type(record) is dict and set(record) == {"size", "sha256"}
             and type(record["size"]) is int and 0 < record["size"] <= 64 * 1024**2
             and _hash(record["sha256"]), "Invalid bounded file record")


def _receipt(value):
    keys = {"format", "schema", "appId", "protocol", "target", "sdkVersion", "sources",
            "sdkFiles", "files", "liveSteam", "twoClientAcceptance"}
    _require(type(value) is dict and set(value) == keys, "Unexpected native build receipt")
    _require(value["format"] == "BlockHarborSteamRoomBuild/1" and type(value["schema"]) is int
             and value["schema"] == 1 and type(value["appId"]) is int and value["appId"] == 480
             and type(value["protocol"]) is int and value["protocol"] == 1
             and value["target"] == "windows-x64" and value["sdkVersion"] == "1.65"
             and value["liveSteam"] == value["twoClientAcceptance"] == "NOT_RUN",
             "Native receipt changes the supported target or acceptance scope")
    _require(type(value["sources"]) is dict and set(value["sources"]) == SOURCES
             and all(_hash(item) for item in value["sources"].values()), "Missing native source identity")
    _require(type(value["files"]) is dict and set(value["files"]) == FILES, "Unexpected native runtime inventory")
    for record in value["files"].values():
        _record(record)
    sdk = value["sdkFiles"]
    _require(type(sdk) is dict and len(sdk) == 46, "Missing exact SDK source inventory")
    headers = {name for name in sdk if type(name) is str and re.fullmatch(r"public/steam/[A-Za-z0-9_]+\.h", name)}
    _require(len(headers) == 44 and set(sdk) == headers | {
        "redistributable_bin/win64/steam_api64.lib", "redistributable_bin/win64/steam_api64.dll"},
        "SDK build input paths differ from the provided 44 headers and Windows libraries")
    for name, record in sdk.items():
        _require(type(name) is str and len(name) <= 160 and "\\" not in name
                 and all(part not in {"", ".", ".."} for part in name.split("/"))
                 and (name.startswith("public/steam/") or name.startswith("redistributable_bin/win64/")),
                 "Noncanonical SDK input path")
        _record(record)
    _require(sdk.get("public/steam/steam_api.h") == SDK_HEADER
             and sdk.get("redistributable_bin/win64/steam_api64.lib") == SDK_LINK
             and sdk.get("redistributable_bin/win64/steam_api64.dll") == SDK_DLL
             and value["files"][DLL] == SDK_DLL,
             "Native bundle differs from the supplied Steamworks SDK 1.65")
    appid = b"480\n"
    _require(value["files"]["steam_appid.txt"] == {"size": len(appid), "sha256": hashlib.sha256(appid).hexdigest()},
             "Native App ID differs from the authorized context")
    return value


def _bytes(path, limit):
    _require(path.is_file() and not path.is_symlink() and path.resolve() == path.absolute(),
             "Native source or runtime was redirected")
    _require(0 < path.stat().st_size <= limit, "Native source or runtime exceeds its bound")
    with path.open("rb") as source:
        raw = source.read(limit + 1)
    _require(len(raw) <= limit, "Native source or runtime grew during validation")
    return raw


def validate_bundle(project=ROOT):
    """Mandatory pack-time validation; callable cross-platform, no native launch."""
    project = Path(project).absolute()
    folder = project / DIRECTORY
    _require(folder.is_dir() and not folder.is_symlink() and folder.resolve() == folder,
             "Development requires its native Steam room bundle")
    _require({path.name for path in folder.iterdir()} == FILES | {RECEIPT}, "Unexpected native bundle file set")
    value = _receipt(json.loads(_bytes(folder / RECEIPT, 64 * 1024), object_pairs_hook=_unique))
    for name, expected in value["sources"].items():
        _require(hashlib.sha256(_bytes(project / name, 1024**2)).hexdigest() == expected,
                 "Native sources changed after compilation: " + name)
    for name, record in value["files"].items():
        raw = _bytes(folder / name, 16 * 1024**2)
        _require(len(raw) == record["size"] and hashlib.sha256(raw).hexdigest() == record["sha256"],
                 "Native runtime bytes changed: " + name)
        if name in {EXE, DLL, OVERLAY}:
            _require(len(raw) >= 256 and raw[:2] == b"MZ", "Native Windows file is not PE")
            offset = struct.unpack_from("<I", raw, 0x3C)[0]
            _require(offset + 26 <= len(raw) and raw[offset:offset + 4] == b"PE\0\0"
                     and struct.unpack_from("<H", raw, offset + 4)[0] == 0x8664
                     and struct.unpack_from("<H", raw, offset + 24)[0] == 0x20B,
                     "Native component must be a Windows x64 PE32+ image")
    return value


def _source_names():
    names = SOURCES | {"tools/verify_steam_room_runtime.py", "tools/public_steam_policy.py",
                       "tools/build_windows.py", "launcher/steam_room_provider.py",
                       "launcher/room_transport.py", "launcher/room_wire.py"}
    names |= {DIRECTORY + "/" + name for name in FILES | {RECEIPT}}
    return names


def _source_hashes():
    return {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in sorted(_source_names())}


def _completed(report):
    keys = {"schema", "format", "status", "sourceCommit", "sourceSha256", "platform", "pythonVersion",
            "bundle", "nativeRuntime", "checks", "liveSteam", "twoClientAcceptance", "minecraftJoin"}
    _require(type(report) is dict and set(report) == keys and type(report["schema"]) is int and report["schema"] == 1
             and report["format"] == FORMAT and report["status"] == "passed"
             and type(report["sourceCommit"]) is str and re.fullmatch(r"[a-f0-9]{40}", report["sourceCommit"]),
             "Invalid native verification receipt")
    _require(report["platform"] == "win32" and type(report["pythonVersion"]) is str
             and re.fullmatch(r"3\.[0-9]+\.[0-9]+", report["pythonVersion"]), "Native Windows runtime was not exercised")
    _require(type(report["sourceSha256"]) is dict and set(report["sourceSha256"]) == _source_names()
             and all(type(name) is str and _hash(value) for name, value in report["sourceSha256"].items()),
             "Missing exact runtime verifier source identity")
    _receipt(report["bundle"])
    native = report["nativeRuntime"]
    _require(type(native) is dict and set(native) == set(PROBE)
             and all(type(native[key]) is type(value) and native[key] == value for key, value in PROBE.items()),
             "Native loader evidence differs or claims a Steam initialization")
    _require(report["checks"] == [{"name": name, "status": "passed"} for name in CHECKS]
             and report["liveSteam"] == report["twoClientAcceptance"] == report["minecraftJoin"] == "NOT_RUN",
             "Native runtime verification widened its scope")
    return report


def verify(output):
    output = Path(output).absolute()
    output.parent.mkdir(parents=True, exist_ok=True)
    source = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    report = {"schema": 1, "format": FORMAT, "status": "running", "sourceCommit": source,
              "sourceSha256": _source_hashes(), "platform": sys.platform, "pythonVersion": sys.version.split()[0],
              "liveSteam": "NOT_RUN", "twoClientAcceptance": "NOT_RUN", "minecraftJoin": "NOT_RUN"}
    try:
        bundle = validate_bundle()
        _require(sys.platform == "win32", "This gate requires native Windows")
        from launcher.steam_room_provider import inspect_bundle
        _require(inspect_bundle() == ROOT / DIRECTORY / EXE, "Production provider chose another native runtime")
        completed = subprocess.run([str(ROOT / DIRECTORY / EXE), "--check-runtime"], cwd=ROOT / DIRECTORY,
                                   stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=15)
        _require(len(completed.stdout) <= 4096 and len(completed.stderr) <= 4096, "Native probe output exceeds its bound")
        runtime = json.loads(completed.stdout, object_pairs_hook=_unique)
        _require(validate_bundle() == bundle and _source_hashes() == report["sourceSha256"],
                 "Native verifier input changed during execution")
        report.update(status="passed", bundle=bundle, nativeRuntime=runtime,
                      checks=[{"name": name, "status": "passed"} for name in CHECKS])
        _completed(report)
    except Exception as error:
        report.update(status="failed", error=type(error).__name__ + ": " + str(error))
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/steam-room-runtime/report.json")
    args = parser.parse_args()
    result = verify(args.output)
    print(json.dumps({"status": result["status"], "checks": len(result.get("checks", [])),
                      **({"error": result["error"]} if "error" in result else {})}))
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
