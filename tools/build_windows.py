"""Build a self-extracting BlockHarbor.exe on Linux, macOS, or Windows.

Requires Python 3.10+ and Go (CI pins Go 1.27.5 for published binaries).
Example: python tools/build_windows.py --output ../BlockHarbor-Windows-x64
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import struct
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from windows_resources import write_object
from build_native_window import build_native_window
from prepare_neoforge_bundle import prepare as prepare_neoforge_bundle, verify_staged
from windows_signing import Signer
from windows_payload import read_payload
from public_steam_policy import development_steam_member, verify_public_runtime
from verify_steam_room_runtime import validate_bundle as validate_steam_room_bundle
from verify_world_join_agent import validate_bundle as validate_world_join_bundle
from verify_room_appearance_agent import validate_bundle as validate_room_appearance_bundle
from verify_room_tcp import validate_bundle as validate_room_tcp_bundle
from product_identity import make_identity, source_identity, write_go_identity, write_metadata
from launcher.product import room_feature_build_eligible

TOOLS = Path(__file__).resolve().parent
PROJECT = TOOLS.parent
RUNTIME_DIRECTORIES = frozenset({"launcher", "ui", "bundled"})
DEVELOPMENT_DIRECTORIES = frozenset({"docs", "tests", "tools", "bridge", "java", "community-registry"})
ROOT_DOCUMENTS = frozenset({
    "README.md", "CHANGELOG.md", "THIRD_PARTY.md", "SECURITY.md", "SUPPORT.md",
    "CONTRIBUTING.md", "CODE_OF_CONDUCT.md", "CODE_SIGNING.md", "PRIVACY.md", "requirements.txt",
    "LICENSE", "LICENSE.md", "LICENSE.txt", "NOTICE", "NOTICE.md", "NOTICE.txt",
    "COPYING", "COPYING.md", "COPYING.txt",
})
DEVELOPMENT_ARCHIVE = "source/BlockHarbor-development.zip"


def fetch(entry, cache):
    destination = cache / entry["file"]
    if (
        destination.is_file()
        and sha256(destination.read_bytes()).hexdigest() == entry["sha256"]
    ):
        return destination
    with urlopen(entry["url"], timeout=90) as response:
        data = response.read()
    if sha256(data).hexdigest() != entry["sha256"]:
        raise ValueError("SHA-256 mismatch: " + entry["file"])
    with tempfile.NamedTemporaryFile(dir=cache, delete=False) as out:
        staged = Path(out.name)
    try:
        staged.write_bytes(data)
        os.replace(staged, destination)
    finally:
        staged.unlink(missing_ok=True)
    return destination


def install_archives(cache, stage):
    lock = json.loads((TOOLS / "windows-lock.json").read_text("utf-8"))
    entries = [lock["python"], *lock["wheels"]]
    with ThreadPoolExecutor(max_workers=5) as pool:
        archives = list(pool.map(lambda entry: fetch(entry, cache), entries))
    runtime = stage / "runtime"
    packages = runtime / "Lib" / "site-packages"
    packages.mkdir(parents=True)
    for idx, archive in enumerate(archives):
        with ZipFile(archive) as zipped:
            if corrupt := zipped.testzip():
                raise ValueError(f"Bad archive member {archive.name}: {corrupt}")
            if idx and any(".data/" in name for name in zipped.namelist()):
                raise ValueError(
                    "Unexpected wheel installation scheme: " + archive.name
                )
            zipped.extractall(runtime if idx == 0 else packages)
    (runtime / "python313._pth").write_text(
        "python313.zip\n.\nLib/site-packages\n..\n", encoding="ascii"
    )


def build_stub(go, stage, *, identity=None):
    identity = identity or make_identity("stable")
    environment = {
        **os.environ,
        "GOOS": "windows",
        "GOARCH": "amd64",
        "GOAMD64": "v1",
        "CGO_ENABLED": "0",
        "GOTOOLCHAIN": "local",
        "GOWORK": "off",
        "GOFLAGS": "",
    }
    binary = stage / "BlockHarbor.exe"
    # Building a package directory lets Go include the generated .syso resources.
    # All intermediate resources live outside the distributable payload.
    with tempfile.TemporaryDirectory(dir=stage.parent) as temp:
        source = Path(temp)
        for name in ("bootstrap_windows.go", "bootstrap_payload.go"):
            shutil.copyfile(TOOLS / name, source / name)
        write_go_identity(source / "product_identity.go", identity.profile)
        (source / "go.mod").write_text(
            "module blockharbor-bootstrap\n\ngo 1.20\n", encoding="ascii"
        )
        default_icon, alternatives = PROJECT / "ui" / "icon.ico", ()
        if identity.profile.development:
            from render_windows_icon import SHORTCUT_SEASONS, build_season, seasonal_icons
            icons = seasonal_icons(stage / "ui")
            default_icon = icons[build_season()]
            alternatives = tuple(icons[name] for name in SHORTCUT_SEASONS)
        write_object(default_icon, source / "windows_amd64.syso", additional_icons=alternatives,
                     profile=identity.profile, build_id=identity.build_id)
        subprocess.run(
            [
                go,
                "build",
                "-trimpath",
                "-buildvcs=false",
                "-ldflags",
                "-H=windowsgui -s -w -buildid=",
                "-o",
                str(binary),
                ".",
            ],
            check=True,
            env=environment,
            cwd=source,
        )
    goroot = subprocess.check_output(
        [go, "env", "GOROOT"], text=True, env=environment
    ).strip()
    notices = stage / "runtime" / "go-notices"
    notices.mkdir()
    for name in ("LICENSE", "PATENTS"):
        shutil.copy2(Path(goroot) / name, notices / name)
    binary_data = binary.read_bytes()
    (pe,) = struct.unpack_from("<I", binary_data, 0x3C)
    (machine,) = struct.unpack_from("<H", binary_data, pe + 4)
    (subsystem,) = struct.unpack_from("<H", binary_data, pe + 24 + 68)
    if binary_data[pe : pe + 4] != b"PE\0\0" or machine != 0x8664 or subsystem != 2:
        raise ValueError("Expected x64 Windows GUI executable")


def _write_members(archive, files):
    """Stable bytes independent of filesystem traversal order and file mtimes."""
    names = [name.casefold() for name, _ in files]
    if len(names) != len(set(names)):
        raise ValueError("Duplicate payload member")
    for name, path in sorted(files):
        info = ZipInfo(name, (2026, 1, 1, 0, 0, 0))
        info.create_system = 3
        info.compress_type = ZIP_DEFLATED
        info.external_attr = 0o100644 << 16
        archive.writestr(info, path.read_bytes(), compresslevel=8)


def pack_program(stage, target, *, identity=None):
    """Append the compressed runtime and application as one verified PE overlay."""
    identity = identity or make_identity("stable")
    write_metadata(stage, identity)
    room_features = room_feature_build_eligible(identity)
    if room_features:
        validate_steam_room_bundle(PROJECT)
        validate_world_join_bundle(PROJECT)
        validate_room_appearance_bundle(PROJECT)
        validate_room_tcp_bundle(PROJECT)
    # Do not publish an EXE which silently returns to the unavailable upstream
    # Maven servers because a pinned installer/library/source object was omitted.
    verify_staged(stage)
    files, development = [], []
    for base in (stage, PROJECT):
        for path in base.rglob("*"):
            rel = path.relative_to(base)
            if development_steam_member(rel.as_posix()) and not room_features:
                continue
            # A development smoke test may unpack a bundle beside the source.
            # Release bytes always come from the verified, freshly staged copy.
            if (base == PROJECT and len(rel.parts) > 1
                    and rel.parts[:2] == ("bundled", "neoforge-21.1.267")):
                continue
            if not path.is_file() or any(
                part.startswith(".") or part == "__pycache__" for part in rel.parts
            ):
                continue
            if rel.as_posix() == "BlockHarbor.exe" or path.suffix == ".pyc":
                continue
            if base == PROJECT:
                # Build identity comes only from this invocation, never from a
                # leftover generated file in the source checkout.
                if rel.as_posix().casefold() == "launcher/_build_profile.json":
                    continue
                # Runtime files still receive the bootstrap's individual hash
                # checks. Keep development sources together so a warm launch
                # verifies one archive instead of opening hundreds of files.
                # An unrelated build artifact must not silently enter the EXE.
                if (path.suffix.casefold() == ".pyc"
                        or any(part.casefold() in {"artifacts", "__pycache__"} for part in rel.parts)):
                    continue
                if rel.parts[0] in DEVELOPMENT_DIRECTORIES:
                    development.append((rel.as_posix(), path))
                    continue
                if not (rel.parts[0] in RUNTIME_DIRECTORIES
                        or rel.as_posix() == "main.py"
                        or (len(rel.parts) == 1 and rel.name in ROOT_DOCUMENTS)):
                    continue
            files.append((rel.as_posix(), path))
    verify_public_runtime((name for name, _ in files), profile=identity.profile.name, identity=identity)
    with tempfile.TemporaryDirectory() as temporary, tempfile.TemporaryFile() as packed:
        source = Path(temporary) / "BlockHarbor-development.zip"
        with ZipFile(source, "w") as archive:
            _write_members(archive, development)
        files.append((DEVELOPMENT_ARCHIVE, source))
        with ZipFile(packed, "w") as archive:
            _write_members(archive, files)
        size = packed.tell()
        packed.seek(0)
        digest = sha256()
        with target.open("xb") as final, (stage / "BlockHarbor.exe").open("rb") as stub:
            shutil.copyfileobj(stub, final)
            while chunk := packed.read(1024 * 1024):
                digest.update(chunk)
                final.write(chunk)
            final.write(
                struct.pack("<Q32s16s", size, digest.digest(), b"BlockHarborPKG18")
            )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--go", default="go", help="Path to the Go compiler")
    parser.add_argument("--profile", choices=("stable", "development"), default="stable")
    parser.add_argument("--build-id", help="Exact source Git commit; defaults to the current checkout")
    parser.add_argument(
        "--cache",
        type=Path,
        default=Path(tempfile.gettempdir()) / "blockharbor-build-cache",
    )
    parser.add_argument(
        "--output", type=Path, default=PROJECT.parent / "BlockHarbor-Windows-x64"
    )
    parser.add_argument(
        "--runtime-only",
        action="store_true",
        help="Emit only the unpacked runtime for development",
    )
    args = parser.parse_args()
    if args.profile == "development" and args.runtime_only:
        parser.error("Development requires a complete packaged EXE; --runtime-only does not isolate the source application")
    identity = source_identity(args.profile, args.build_id)
    signer = Signer.from_environment()
    output = args.output.resolve()
    if output == PROJECT or PROJECT in output.parents:
        raise SystemExit("Use an output directory outside the project.")
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise SystemExit("Choose a new or empty output directory: " + str(output))
    output.parent.mkdir(parents=True, exist_ok=True)
    cache = args.cache.resolve()
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        stage = Path(temp) / "distribution"
        stage.mkdir()
        install_archives(cache, stage)
        write_metadata(stage, identity)
        build_native_window(args.go, cache, stage, identity=identity)
        prepare_neoforge_bundle(cache, stage)
        # A release must contain the entire verified startup cache exactly once.
        if (PROJECT / "bundled/e4steam/builtins-v1.bin").exists():
            raise ValueError("Remove the duplicate locally generated component archive")
        import build_builtin_pack
        build_builtin_pack.stage_offline(PROJECT / "packaging/offline", stage)
        # Keep valid upstream signatures. Sign otherwise unsigned PE runtime
        # components before they become bytes inside the verified ZIP payload.
        if signer.inline:
            signer.sign_runtime(stage / "runtime")
        if not args.runtime_only:
            build_stub(args.go, stage, identity=identity)
            release = Path(temp) / "release"
            release.mkdir()
            pack_program(stage, release / "BlockHarbor.exe", identity=identity)
            if signer.inline:
                signer.sign(release / "BlockHarbor.exe")
            # signpath deliberately emits an unsigned intermediate here. CI
            # submits this exact artifact and verifies it before packaging.
            read_payload(release / "BlockHarbor.exe")
            stage = release
        if output.exists():
            output.rmdir()
        stage.rename(output)
    print(output)


if __name__ == "__main__":
    main()
