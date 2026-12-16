"""Build the dedicated carrier and Windows game overlay bridge from an explicitly supplied SDK 1.65.

The SDK is neither downloaded nor copied into the product. Only the compiled
binaries, Valve redistributable, fixed App ID file and provenance receipt leave
the temporary build directory. A successful build is not live Steam evidence.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
SOURCES = ("tools/steam_room/steam_room.cpp", "tools/steam_room/wire.hpp",
           "tools/steam_room/overlay.cpp", "tools/build_steam_room.py")
SDK_HEADERS = tuple("public/steam/" + name + ".h" for name in (
    "isteamapps", "isteamappticket", "isteamclient", "isteamcontroller", "isteamdualsense",
    "isteamfriends", "isteamgamecoordinator", "isteamgameserver", "isteamgameserverstats",
    "isteamhtmlsurface", "isteamhttp", "isteaminput", "isteaminventory", "isteammatchmaking",
    "isteammusic", "isteamnetworking", "isteamnetworkingmessages", "isteamnetworkingsockets",
    "isteamnetworkingutils", "isteamparentalsettings", "isteamps3overlayrenderer", "isteamremoteplay",
    "isteamremotestorage", "isteamscreenshots", "isteamtimeline", "isteamugc", "isteamuser",
    "isteamuserstats", "isteamutils", "isteamvideo", "matchmakingtypes", "steam_api",
    "steam_api_common", "steam_api_flat", "steam_api_internal", "steam_gameserver", "steamclientpublic",
    "steamencryptedappticket", "steamhttpenums", "steamnetworkingfakeip", "steamnetworkingtypes",
    "steamps3params", "steamtypes", "steamuniverse"))


def _record(path):
    path = Path(path)
    before = path.stat()
    if (path.is_symlink() or not path.is_file() or path.resolve() != path.absolute()
            or before.st_nlink != 1 or not 0 < before.st_size <= 128 * 1024**2):
        raise ValueError("Expected a bounded ordinary build input")
    with path.open("rb") as source:
        opened = os.fstat(source.fileno())
        if not os.path.samestat(before, opened):
            raise ValueError("Build input was replaced")
        digest = hashlib.file_digest(source, "sha256").hexdigest()
        after = os.fstat(source.fileno())
    current = path.stat()
    if (not os.path.samestat(before, current) or not os.path.samestat(opened, after)
            or before.st_size != current.st_size or before.st_mtime_ns != current.st_mtime_ns
            or opened.st_size != after.st_size or opened.st_mtime_ns != after.st_mtime_ns):
        raise ValueError("Build input changed")
    return {"size": before.st_size, "sha256": digest}


def _sdk_files(sdk, target):
    actual = {path.relative_to(sdk).as_posix() for path in (sdk / "public/steam").rglob("*.h")}
    if actual != set(SDK_HEADERS):
        raise ValueError("Expected the exact SDK 1.65 public header inventory")
    readme = sdk / "Readme.txt"
    _record(readme)
    text = readme.read_bytes()[:256 * 1024].decode("utf-8", errors="replace")
    if not re.search(r"(?m)^v1\.65\b", text):
        raise ValueError("This carrier recipe requires the supplied SDK 1.65")
    libraries = (("redistributable_bin/win64/steam_api64.dll", "redistributable_bin/win64/steam_api64.lib")
                 if target == "windows-x64" else ("redistributable_bin/linux64/libsteam_api.so",))
    return {relative: _record(sdk / relative) for relative in (*SDK_HEADERS, *libraries)}


def build(sdk, output, *, compiler=None, target=None):
    sdk = Path(sdk).absolute()
    if sdk.is_symlink() or not sdk.is_dir() or sdk.resolve() != sdk:
        raise ValueError("Use the ordinary extracted supplied SDK directory")
    output = Path(output).absolute()
    if output.exists() or output.is_symlink():
        raise ValueError("Use a fresh output directory")
    target = target or ("windows-x64" if sys.platform == "win32" else "linux-x86_64")
    if target not in {"windows-x64", "linux-x86_64"}:
        raise ValueError("Unsupported native carrier target")
    if not compiler:
        if target == "windows-x64" and sys.platform != "win32":
            raise ValueError("Supply the Windows x64 cross-compiler explicitly")
        compiler = shutil.which("cl.exe" if target == "windows-x64" else "c++")
    if not compiler:
        raise ValueError("A C++17 native compiler is required")
    compiler = str(Path(compiler).absolute())
    windows = target == "windows-x64"
    executable = "blockharbor-steam-room.exe" if windows else "blockharbor-steam-room"
    library = "steam_api64.dll" if windows else "libsteam_api.so"
    runtime_relative = "redistributable_bin/" + ("win64/" if windows else "linux64/") + library
    sdk_inputs = _sdk_files(sdk, target)
    source_inputs = {relative: _record(ROOT / relative)["sha256"] for relative in SOURCES}
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="steam-room-build-", dir=output.parent) as temporary:
        staged = Path(temporary)
        msvc = Path(compiler).name.lower() in {"cl", "cl.exe"}
        if msvc and (not windows or sys.platform != "win32"):
            raise ValueError("MSVC requires native Windows x64")
        if not windows and platform.machine().lower() not in {"amd64", "x86_64"}:
            raise ValueError("Linux carrier requires an x86-64 toolchain")
        targets = {executable: SOURCES[0]}
        if windows:
            targets["blockharbor-steam-overlay.dll"] = SOURCES[2]
        steam_lib = str(sdk / "redistributable_bin/win64/steam_api64.lib")
        environment = dict(os.environ, SOURCE_DATE_EPOCH="0")
        for name, source in targets.items():
            shared = name != executable
            binary = staged / name
            if msvc:
                args = [compiler, "/nologo", "/std:c++17", "/EHsc", "/O2", "/MT", "/W4", "/WX", "/DNDEBUG",
                        "/external:I" + str(sdk / "public"), "/external:W0", str(ROOT / source), steam_lib,
                        "/LD" if shared else "bcrypt.lib", "/link", "/OUT:" + str(binary)]
            else:
                args = [compiler, "-std=c++17", "-O2", "-DNDEBUG", "-Wall", "-Wextra", "-Werror",
                        "-ffile-prefix-map=" + str(ROOT) + "=BlockHarbor",
                        "-ffile-prefix-map=" + str(sdk) + "=steamworks-sdk",
                        "-isystem", str(sdk / "public"), str(ROOT / source)]
                if windows:
                    args += [steam_lib, "-static", "-shared" if shared else "-lbcrypt", "-Wl,--no-insert-timestamp"]
                else:
                    args += [str(sdk / runtime_relative), "-pthread", "-ldl", "-Wl,-rpath,$ORIGIN"]
                args += ["-o", str(binary)]
            subprocess.run(args, cwd=staged, env=environment, check=True, timeout=180)
        if source_inputs != {relative: _record(ROOT / relative)["sha256"] for relative in SOURCES} or sdk_inputs != _sdk_files(sdk, target):
            raise ValueError("Source or supplied SDK changed during compilation")
        shutil.copyfile(sdk / runtime_relative, staged / library)
        (staged / "steam_appid.txt").write_bytes(b"480\n")
        receipt = {"format": "BlockHarborSteamRoomBuild/1", "schema": 1, "appId": 480, "protocol": 1,
                   "target": target, "sdkVersion": "1.65", "sources": source_inputs, "sdkFiles": sdk_inputs,
                   "files": {name: _record(staged / name) for name in (*targets, library, "steam_appid.txt")},
                   "liveSteam": "NOT_RUN", "twoClientAcceptance": "NOT_RUN"}
        (staged / "steam-room-build.json").write_text(json.dumps(receipt, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        output.mkdir()
        for name in (*receipt["files"], "steam-room-build.json"):
            shutil.copy2(staged / name, output / name)
        return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--compiler")
    parser.add_argument("--target", choices=("windows-x64", "linux-x86_64"))
    args = parser.parse_args(argv)
    try:
        receipt = build(args.sdk, args.output, compiler=args.compiler, target=args.target)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, "Steam room build failed: " + str(error) + "\n")
    print(json.dumps(receipt, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
