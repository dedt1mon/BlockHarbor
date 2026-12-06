"""Compile a disabled production candidate from the supplied official SDK 1.65.

This does not obtain an App ID, enable Steam services, prove a launch context,
publish anything, or mark live acceptance PASS. The default output is disabled.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import platform
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from launcher import steam_component
from tools.build_steam_bridge import SOURCES, digest, sdk_file, sdk_version


def build(sdk, output, *, app_id, compiler=None, target=None):
    identity = steam_component.app_id(app_id)
    sdk = Path(sdk).resolve(strict=True)
    header = sdk_file(sdk, "public/steam/steam_api.h")
    sdk_file(sdk, "public/steam/isteamnetworkingmessages.h")
    if sdk_version(sdk) != "1.65":
        raise ValueError("This candidate recipe requires the supplied SDK 1.65")
    output = Path(output).absolute()
    if output.exists() or output.is_symlink():
        raise ValueError("Use a new output directory for this disabled production candidate")
    if (sys.platform not in ("linux", "win32") or sys.maxsize <= 2**32
            or platform.machine().lower() not in ("amd64", "x86_64")):
        raise ValueError("An x86-64 Linux or Windows build environment is required")
    target = target or ("windows-x64" if sys.platform == "win32" else "linux-x86_64")
    if target not in {"windows-x64", "linux-x86_64"}:
        raise ValueError("Select a supported explicit x64 target")
    windows = target == "windows-x64"
    if windows != (sys.platform == "win32") and (not windows or not compiler):
        raise ValueError("Windows cross-compilation requires an explicit x64 Windows compiler")
    name = steam_component.EXECUTABLE if windows else "blockharbor-steam"
    library_name = steam_component.LIBRARY if windows else "libsteam_api.so"
    library = sdk_file(sdk, "redistributable_bin/" + ("win64/" if windows else "linux64/") + library_name)
    link = sdk_file(sdk, "redistributable_bin/win64/steam_api64.lib") if windows else library
    compiler = compiler or shutil.which("cl.exe" if windows else "c++")
    if not compiler:
        raise ValueError("Run inside a local C++17 x64 compiler environment")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="blockharbor-steam-component-", dir=output.parent) as temporary:
        staged = Path(temporary)
        executable = staged / name
        define = "BLOCKHARBOR_PRODUCTION_APP_ID=" + str(identity)
        if windows and Path(compiler).name.lower() in {"cl.exe", "cl"}:
            args = [compiler, "/nologo", "/std:c++17", "/EHsc", "/O2", "/MT", "/W4", "/WX", "/D" + define,
                    "/external:I" + str(sdk / "public"), "/external:W0", str(SOURCES[0]), str(link),
                    "/link", "/DYNAMICBASE", "/NXCOMPAT", "/OUT:" + str(executable)]
        else:
            args = [compiler, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-D" + define,
                    str(SOURCES[0]), "-isystem", str(sdk / "public"), str(link)]
            args += (["-static", "-Wl,--dynamicbase,--nxcompat,--no-insert-timestamp"] if windows
                     else ["-Wl,-rpath,$ORIGIN", "-pthread"])
            args += ["-o", str(executable)]
        subprocess.run(args, cwd=staged, check=True, timeout=180)
        shutil.copyfile(library, staged / library_name)
        receipt = {
            "schema": 1, "mode": "production", "appId": identity,
            "protocolVersion": steam_component.PROTOCOL_VERSION,
            "namespace": steam_component.namespace(identity),
            "target": "windows-x64" if windows else "linux-x86_64", "sdkVersion": "1.65",
            "productionReady": False, "steamTwoClientAcceptance": "NOT_RUN",
            "nativeWindowsRuntime": "NOT_RUN", "steamInitialization": "NOT_RUN", "minecraftJoin": "NOT_RUN",
            "sdkHeaderSha256": digest(header), "sources": {path.name: digest(path) for path in SOURCES},
            "files": {filename: {"size": (staged / filename).stat().st_size, "sha256": digest(staged / filename)}
                      for filename in (name, library_name)},
            "sdkTerms": "https://partner.steamgames.com/documentation/sdk_access_agreement/",
        }
        raw_receipt = (json.dumps(receipt, indent=2) + "\n").encode("utf-8")
        (staged / steam_component.RECEIPT).write_bytes(raw_receipt)
        config = {
            "schema": 1, "mode": "production", "enabled": False, "appId": identity,
            "protocolVersion": steam_component.PROTOCOL_VERSION, "launchContext": "steam-client",
            "receipt": {"name": steam_component.RECEIPT, "sha256": hashlib.sha256(raw_receipt).hexdigest()},
        }
        (staged / steam_component.CONFIG).write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
        # Deliberately no steam_appid.txt, app-ID environment script, or SDK sources.
        output.mkdir()
        try:
            for filename in (*receipt["files"], steam_component.RECEIPT, steam_component.CONFIG):
                shutil.copy2(staged / filename, output / filename)
        except BaseException:
            shutil.rmtree(output)
            raise
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="New disabled candidate directory; not a release action")
    parser.add_argument("--app-id", type=int, required=True, help="Owner-supplied assigned App ID; never 480")
    parser.add_argument("--compiler")
    parser.add_argument("--target", choices=("windows-x64", "linux-x86_64"))
    args = parser.parse_args()
    try:
        print(json.dumps(build(args.sdk, args.output, app_id=args.app_id, compiler=args.compiler, target=args.target), indent=2))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, "Steam production candidate build failed: " + str(error) + "\n")
