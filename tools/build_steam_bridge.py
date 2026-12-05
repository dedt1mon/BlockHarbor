"""Build a development-only adapter from an already supplied official Steamworks SDK.

No download, enrollment, agreement acceptance or production App ID selection is
performed. The destination must not exist. Run with a local compiler toolchain.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SOURCES = (ROOT / "tools/steam_bridge/steam_helper.cpp", ROOT / "tools/steam_bridge/wire.hpp")


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def sdk_file(root, relative):
    path = root / relative
    if path.is_symlink() or not path.is_file() or path.resolve().relative_to(root) != Path(relative):
        raise ValueError("The supplied official SDK does not contain the expected regular file: " + relative)
    return path


def sdk_version(root):
    """Record the provided SDK's label; it is not an authenticity assertion."""
    readme = root / "Readme.txt"
    if not readme.exists():
        return None
    readme = sdk_file(root, "Readme.txt")
    with readme.open("rb") as source:
        text = source.read(256 * 1024).decode("utf-8", errors="replace")
    match = re.search(r"(?m)^v([0-9]+\.[0-9]+(?:\.[0-9]+)?)\b", text)
    return match[1] if match else None


def build(sdk, output, compiler=None):
    sdk = Path(sdk).resolve(strict=True)
    header = sdk_file(sdk, "public/steam/steam_api.h")
    sdk_file(sdk, "public/steam/isteamnetworkingmessages.h")
    output = Path(output).absolute()
    if output.exists() or output.is_symlink():
        raise ValueError("Use a new output directory for this development-only build")
    if sys.platform not in ("linux", "win32"):
        raise ValueError("This build recipe currently supports Linux x86-64 and Windows x64")
    if sys.maxsize <= 2**32 or platform.machine().lower() not in ("amd64", "x86_64"):
        raise ValueError("An x86-64 build environment is required")
    windows = sys.platform == "win32"
    library_name = "steam_api64.dll" if windows else "libsteam_api.so"
    library = sdk_file(sdk, "redistributable_bin/" + ("win64/" if windows else "linux64/") + library_name)
    link = sdk_file(sdk, "redistributable_bin/win64/steam_api64.lib") if windows else library
    compiler = compiler or shutil.which("cl.exe" if windows else "c++")
    if not compiler:
        raise ValueError("Run inside a local C++17 x64 compiler environment")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="blockharbor-steam-build-", dir=output.parent) as temporary:
        staged = Path(temporary)
        executable = staged / ("blockharbor-steam-dev.exe" if windows else "blockharbor-steam-dev")
        if windows:
            args = [compiler, "/nologo", "/std:c++17", "/EHsc", "/O2", "/MT", "/W4", "/WX",
                    "/external:I" + str(sdk / "public"), "/external:W0", str(SOURCES[0]), str(link), "/link", "/OUT:" + str(executable)]
        else:
            args = [compiler, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", str(SOURCES[0]),
                    "-isystem", str(sdk / "public"), str(link), "-Wl,-rpath,$ORIGIN", "-pthread", "-o", str(executable)]
        subprocess.run(args, cwd=staged, check=True, timeout=180)
        shutil.copyfile(library, staged / library_name)
        (staged / "steam_appid.txt").write_bytes(b"480\n")
        receipt = {
            "schema": 1, "mode": "development-480", "appId": 480,
            "target": "windows-x64" if windows else "linux-x86_64",
            "sdkVersion": sdk_version(sdk),
            "productionReady": False, "steamTwoClientAcceptance": "NOT_RUN",
            "sdkHeaderSha256": digest(header),
            "sources": {path.name: digest(path) for path in SOURCES},
            "files": {name: {"size": (staged / name).stat().st_size, "sha256": digest(staged / name)}
                      for name in (executable.name, library_name, "steam_appid.txt")},
            "sdkTerms": "https://partner.steamgames.com/documentation/sdk_access_agreement/",
        }
        (staged / "steam-bridge-build.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
        # Compile output (PDB/OBJ) is not copied into the runtime directory.
        output.mkdir()
        try:
            for name in (*receipt["files"], "steam-bridge-build.json"):
                shutil.copy2(staged / name, output / name)
        except BaseException:
            shutil.rmtree(output)
            raise
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", type=Path, required=True, help="Official SDK already obtained by its licensee")
    parser.add_argument("--output", type=Path, required=True, help="New directory; never bundled into the ordinary release")
    parser.add_argument("--compiler", help="Local C++17 x64 compiler executable")
    args = parser.parse_args()
    try:
        print(json.dumps(build(args.sdk, args.output, args.compiler), indent=2))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, "Steam development build failed: " + str(error) + "\n")
