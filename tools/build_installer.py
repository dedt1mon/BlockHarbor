"""Build the per-user BlockHarbor setup executable with NSIS 3.13+.

First build BlockHarbor.exe with build_windows.py, then run:
python tools/build_installer.py --launcher ../BlockHarbor-Windows-x64/BlockHarbor.exe
"""

from __future__ import annotations

import argparse
import codecs
import os
import re
import shutil
import struct
import subprocess
import tempfile
import sys
from pathlib import Path
from urllib.parse import urlsplit

try:
    from .installer_artwork import generate as generate_artwork
    from .installer_diagnostics import NSIS_FAILURE_DEFINES
    from .installer_localization import stage_include as stage_localization
    from .render_windows_icon import build_season, seasonal_icons
    from .product_identity import get_profile, read_packaged_identity, read_packaged_version, write_go_identity
    from .windows_payload import read_payload
    from .windows_signing import Signer
except ImportError:
    # Direct script invocation and test loaders both use this tools directory.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from installer_artwork import generate as generate_artwork
    from installer_diagnostics import NSIS_FAILURE_DEFINES
    from installer_localization import stage_include as stage_localization
    from render_windows_icon import build_season, seasonal_icons
    from product_identity import get_profile, read_packaged_identity, read_packaged_version, write_go_identity
    from windows_payload import read_payload
    from windows_signing import Signer

TOOLS = Path(__file__).resolve().parent
PROJECT = TOOLS.parent
from launcher.version import VERSION


def verify_launcher(path, profile="stable", *, version=None):
    selected = get_profile(profile)
    identity = read_packaged_identity(path)
    if identity.profile != selected:
        raise ValueError("The launcher product profile does not match the installer profile")
    if version is not None and read_packaged_version(path) != version:
        raise ValueError("The packaged launcher version does not match the installer version")
    return path.stat().st_size


def nsis_literal(text, *, runtime=False):
    value = str(text)
    if any(c in value for c in "\r\n\0"):
        raise ValueError("NSIS values must be single-line strings")
    if runtime:
        value = value.replace("$", "$$")
    return value.replace('"', '$\\"')


def stage_unicode_script(source, target):
    """NSIS Unicode output alone does not define the input source code page.

    Stage an explicit UTF-8 BOM for every build, independent of checkout locale,
    Git's BOM handling, and the active Windows ANSI code page.
    """
    original = source.read_text(encoding="utf-8-sig")
    if "\ufffd" in original:
        raise ValueError("Installer source contains a Unicode replacement character")
    target.write_bytes(codecs.BOM_UTF8 + original.encode("utf-8"))
    return target


def build_cleanup(go, output, profile="stable"):
    """Compile the standalone uninstaller helper outside the deleted runtime.

    os.Root.RemoveAll requires Go 1.25+. It is deliberately built from its own
    dependency-free module; no downloaded toolchain or build hooks are used.
    """
    environment = dict(os.environ)
    environment.update(
        GOOS="windows",
        GOARCH="amd64",
        GOAMD64="v1",
        CGO_ENABLED="0",
        GOTOOLCHAIN="local",
        GOWORK="off",
        GOFLAGS="",
    )
    selected = get_profile(profile)
    # Build identities are fixed source constants, never runtime flags or
    # environment overrides. Concurrent stable/development builds must not
    # mutate the checkout or borrow the other product's cleanup identity.
    with tempfile.TemporaryDirectory(prefix="blockharbor-cleanup-") as temporary:
        source = Path(temporary)
        for member in (TOOLS / "data_cleanup").iterdir():
            if member.name == "go.mod" or member.suffix == ".go":
                if member.name != "product_identity.go":
                    shutil.copyfile(member, source / member.name)
        write_go_identity(source / "product_identity.go", selected)
        subprocess.run(
            [
                str(go),
                "build",
                "-trimpath",
                "-buildvcs=false",
                "-ldflags=-H=windowsgui -s -w -buildid=",
                "-o",
                str(output.resolve()),
                ".",
            ],
            check=True,
            cwd=source,
            env=environment,
        )
    built = output.read_bytes()
    if len(built) < 128 or built[:2] != b"MZ":
        raise ValueError("The data cleanup helper is not a Windows executable")
    offset = struct.unpack_from("<I", built, 0x3C)[0]
    if built[offset : offset + 6] != b"PE\0\0\x64\x86":
        raise ValueError("The data cleanup helper must be a Windows x64 executable")


def build_theme(cc, output):
    """Compile the native control painter; only system Win32 DLLs are linked.

    The Windows workflow supplies MSYS2 clang64's clang.exe explicitly. A GNU
    compatible x64 Windows cross compiler can be supplied on other hosts.
    """
    subprocess.run(
        [str(cc), "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-shared",
         "-Wl,--no-insert-timestamp", "-o", str(output),
         str(TOOLS / "installer_theme" / "theme.c"),
         "-lcomctl32", "-luxtheme", "-ldwmapi", "-lgdi32", "-luser32"],
        check=True, cwd=TOOLS / "installer_theme",
    )
    built = output.read_bytes()
    if len(built) < 128 or built[:2] != b"MZ":
        raise ValueError("The installer theme is not a Windows DLL")
    offset = struct.unpack_from("<I", built, 0x3C)[0]
    if (offset + 24 > len(built) or built[offset:offset + 6] != b"PE\0\0\x64\x86"
            or not struct.unpack_from("<H", built, offset + 22)[0] & 0x2000):
        raise ValueError("The installer theme must be a Windows x64 DLL")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--launcher", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--version", default=VERSION)
    parser.add_argument("--profile", choices=("stable", "development"), default="stable")
    parser.add_argument("--makensis", default="makensis", help="NSIS 3.13+ compiler")
    parser.add_argument("--go", default="go", help="Go 1.25+ compiler for the safe data cleanup helper")
    parser.add_argument("--cc", default="gcc", help="GNU compatible Windows x64 C compiler (MSYS2 clang64 clang.exe on Windows)")
    parser.add_argument(
        "--nsisdir", type=Path, help="NSIS data directory for a portable compiler"
    )
    parser.add_argument("--project-url", default="", help="Public HTTPS project URL")
    parser.add_argument("--diagnostic-failure-codes", action="store_true",
                        help="Audit builds only: distinguish existing failure guards by exit code; ordinary builds retain exit 2")
    args = parser.parse_args()
    profile = get_profile(args.profile)
    if not re.fullmatch(
        r"(?:0|[1-9][0-9]{0,3})(?:\.(?:0|[1-9][0-9]{0,3})){2}", args.version
    ):
        parser.error("--version must have three numeric parts, e.g. 2.6.0")
    if args.project_url:
        url = urlsplit(args.project_url)
        if url.scheme != "https" or not url.hostname or url.username or url.password:
            parser.error("--project-url must be a public HTTPS URL without credentials")
    launcher = args.launcher.resolve()
    size = verify_launcher(launcher, args.profile, version=args.version)
    signer = Signer.from_environment()
    if signer.enabled:
        # The exact signed portable must be embedded, not signed after packing.
        signer.verify(launcher)
    output = (
        args.output or PROJECT.parent / f"{profile.data_directory}-Setup-{args.version}.exe"
    ).resolve()
    if output == launcher or PROJECT == output.parent or PROJECT in output.parents:
        parser.error(
            "Choose an output file outside the project and different from the launcher"
        )
    output.parent.mkdir(parents=True, exist_ok=True)
    environment = dict(os.environ)
    if args.nsisdir:
        environment["NSISDIR"] = str(args.nsisdir.resolve())
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        staged = Path(temp) / output.name
        cleanup = Path(temp) / "BlockHarborDataCleanup.exe"
        build_cleanup(args.go, cleanup, args.profile)
        if signer.inline:
            signer.sign(cleanup)
        theme = Path(temp) / "BlockHarborTheme.dll"
        build_theme(args.cc, theme)
        if signer.inline:
            signer.sign(theme)
        defines = {
            "APP_VERSION": args.version,
            "PRODUCT_NAME": profile.display_name,
            "PRODUCT_DIRECTORY": profile.data_directory,
            "APP_REG": profile.app_registry_key,
            "UNINSTALL_REG": profile.uninstall_registry_key,
            "PRODUCT_SHORTCUT": profile.shortcut_name,
            "PRODUCT_SHORTCUT_GROUP": profile.shortcut_group,
            "PRODUCT_INSTALLER_MUTEX": profile.installer_mutex,
            "LAUNCHER_EXE": launcher,
            "CLEANUP_EXE": cleanup,
            "THEME_DLL": theme,
            "ICON_FILE": PROJECT / "ui/icon.ico",
            "OUT_FILE": staged,
            "PROJECT_URL": args.project_url,
            "APP_SIZE": (size + cleanup.stat().st_size + theme.stat().st_size + 1023) // 1024 + 256,
            "LOCALE_INCLUDE": stage_localization(Path(temp) / "installer-locales.nsh", profile=args.profile),
        }
        if profile.development:
            defines["BH_FIXED_SHARED_SKINS"] = 1
            defines["BH_SEASONAL_SETUP"] = 1
            icons = seasonal_icons(Path(temp), bitmap=True)
            defines["ICON_FILE"] = icons[build_season()]
            defines.update({name.upper() + "_ICON": path for name, path in icons.items()})
        defines.update(NSIS_FAILURE_DEFINES)
        if args.diagnostic_failure_codes:
            defines["BLOCKHARBOR_DIAGNOSTIC_FAILURE_CODES"] = 1
        defines.update(generate_artwork(Path(temp) / "artwork", args.version, seasonal=profile.development))
        if signer.inline:
            # NSIS !uninstfinalize invokes this fixed program; no arbitrary
            # publisher command or PFX password is passed through its shell.
            hook_paths = {"BLOCKHARBOR_SIGN_PYTHON": Path(sys.executable).resolve(),
                          "BLOCKHARBOR_SIGN_SCRIPT": TOOLS / "windows_signing.py"}
            if any(any(char in str(path) for char in '%!^&|<>"\r\n') for path in hook_paths.values()):
                raise ValueError("Signing hook paths must not contain command-shell metacharacters")
            defines.update(hook_paths)
        option = "/" if os.name == "nt" else "-"
        script = stage_unicode_script(
            TOOLS / "installer_windows.nsi", Path(temp) / "installer_windows.nsi"
        )
        subprocess.run(
            [
                args.makensis,
                option + "V3",
                option + "INPUTCHARSET", "UTF8",
                *(
                    option
                    + "D"
                    + key
                    + "="
                    + nsis_literal(value, runtime=key == "PROJECT_URL")
                    for key, value in defines.items()
                ),
                str(script),
            ],
            check=True,
            cwd=TOOLS,
            env=environment,
        )
        built = staged.read_bytes()
        offset = struct.unpack_from("<I", built, 0x3C)[0]
        if built[offset : offset + 6] != b"PE\0\0\x64\x86":
            raise ValueError("NSIS did not produce the requested Windows x64 setup")
        if signer.inline:
            signer.sign(staged)
        # In signpath mode this is an unsigned intermediate. The signed
        # portable was verified above; CI signs this setup before reporting.
        os.replace(staged, output)
    print(output)


if __name__ == "__main__":
    main()
