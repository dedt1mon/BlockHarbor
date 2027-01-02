"""Build the signed-payload per-user BlockHarbor installer. NSIS 3.13 + Python 3.11."""
from pathlib import Path
import argparse
from datetime import date
import hashlib
import json
import lzma
import os
import re
import runpy
import shutil
import struct
import subprocess
import tempfile
import tomllib
import zlib

ROOT = Path(__file__).resolve().parents[1]
SETUP = ROOT / "tools/build_setup"
WEBVIEW = "8d44f412d5e751fa5b8c894c4454897f575a9be2872d6a50a50df41bf9639309"
LANGS = ("English", "Russian", "German", "Spanish", "French", "PortugueseBR", "Polish", "SimpChinese", "Japanese", "Arabic")
SEASONS = ("winter", "spring", "summer", "autumn")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def theme(directory, compiler):
    # The 3.0.1 renderer paints native controls in this wizard only.
    # No theme DLL is installed or loaded by the Rust desktop application.
    target = directory / "BlockHarborTheme.dll"
    subprocess.run([compiler, "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
                    "-shared", "-static", "-s", "-Wl,--no-insert-timestamp", "-I", str(directory),
                    "-o", str(target.resolve()), str(SETUP / "theme.c"),
                    "-lcomctl32", "-luxtheme", "-ldwmapi", "-lgdi32", "-luser32", "-lole32", "-luuid"], check=True)
    data = target.read_bytes()
    pe = struct.unpack_from("<I", data, 60)[0]
    if (data[:2] != b"MZ" or data[pe:pe+6] != b"PE\0\0\x64\x86"
            or not struct.unpack_from("<H", data, pe+22)[0] & 0x2000
            or any(b"BlockHarborTheme"+part+b"\0" not in data for part in
                   (b"Init", b"Icon", b"PrepareMessage", b"PrepareLanguage", b"Folders", b"Compact", b"OwnLink", b"IdentifyLink", b"Shutdown"))
            or any(api not in data for api in (b"GetLocalTime", b"LoadImageW", b"DestroyIcon",
                                           b"SHGetKnownFolderPath", b"sqlite3_open_v2", b"sqlite3_progress_handler"))
            or any(dep in data.lower() for dep in (b"libgcc", b"libstdc", b"winpthread-1.dll"))):
        raise ValueError("Expected standalone x64 BlockHarbor theme with all entry points")


def seasonal_assets(directory, version, season):
    art = runpy.run_path(str(SETUP / "installer_artwork.py"))
    palettes = art["PALETTES"]
    if tuple(palettes) != SEASONS:
        raise ValueError("Unexpected season order")
    default = season or art["season_for_month"](date.today().month)
    # Generate both MUI's fallback colors and the renderer from one definition.
    # The renderer reads the user's local clock independently at each startup.
    lines = ["typedef struct { COLORREF " + ", ".join(art["CONTROLS"]) + "; } Colors;",
             "static const Colors PALETTES[4] = {"]
    for key in SEASONS:
        path = SETUP / "icons" / f"{key}.ico"
        shutil.copyfile(path, directory / path.name)
        panorama = SETUP / "panoramas" / f"{key}.bmp"
        shutil.copyfile(panorama, directory / panorama.name)
        if key == default:
            shutil.copyfile(path, directory / "icon.ico")
        values = [palettes[key][control] for control in art["CONTROLS"]]
        if any(not re.fullmatch(r"[0-9A-F]{6}", value) for value in values):
            raise ValueError(f"Invalid {key} palette")
        lines.append("    {" + ", ".join(f"RGB(0x{v[:2]}, 0x{v[2:4]}, 0x{v[4:]})" for v in values) + "},")
    lines.append("};")
    calendar = [SEASONS.index(art["season_for_month"](m)) for m in range(1, 13)]
    lines.append("static const int CALENDAR[12] = {" + ", ".join(map(str, calendar)) + "};")
    (directory / "wizard_palette.h").write_text("\n".join(lines)+"\n", encoding="ascii")
    defines = [f'!define BH_{k.upper()} "{palettes[default][k]}"' for k in ("background", "panel", "text")]
    (directory / "wizard_palette.nsh").write_text("\n".join(defines)+"\n", encoding="ascii")
    print("Explorer icon:", default, "- native wizards: saved preference or local calendar")


def generate(directory, compiler, season=None):
    version = tomllib.loads((ROOT / "core/Cargo.toml").read_text(encoding="utf-8"))["package"]["version"]
    if not re.fullmatch(r"4\.[012]\.(?:0|[1-9][0-9]{0,4})", version) or int(version.split(".")[2]) > 65535:
        raise ValueError("This installer is only for stable 4.0.x, 4.1.x and 4.2.x versions")
    seasonal_assets(directory, version, season)
    theme(directory, compiler)
    (directory / "version.nsh").write_text(
        f'!define VERSION "{version}"\n!define FILEVER "{version}.0"\n', encoding="utf-8")
    translations = json.loads((SETUP / "languages.json").read_text(encoding="utf-8"))
    if set(translations) != set(LANGS):
        raise ValueError("Expected 10 installer languages")
    lines = [f'!insertmacro MUI_LANGUAGE "{lang}"' for lang in LANGS]
    for lang in LANGS:
        strings = translations[lang]
        if set(strings) != set(translations["English"]):
            raise ValueError(f"{lang} has incomplete installer strings")
        for key, text in strings.items():
            if (not re.fullmatch(r"[A-Za-z]+", key) or not text.strip()
                    or any(c in text for c in ('$', '\0', '\r', '\ufffd'))):
                raise ValueError(f"{lang} has an invalid value for {key}")
            text = text.replace('"', '$\\"').replace("\n", "$\\r$\\n")
            lines.append('LangString %s ${LANG_%s} "%s"' % (key,lang.upper(),text))
    (directory / "languages.nsh").write_text("\n".join(lines)+"\n", encoding="utf-8-sig")
    for src, name in [(SETUP / "installer.nsi", "installer.nsi"),
                      (ROOT / "LICENSE", "LICENSE"), (ROOT / "docs/THIRD_PARTY.txt", "THIRD_PARTY.txt")]:
        shutil.copyfile(src, directory / name)
    return version


def wizard_records(archive):
    """Read independent NSIS members, including the nested uninstaller."""
    marker = b"\xef\xbe\xad\xdeNullsoftInst"
    header = archive.index(marker) - 4
    if header < 0 or len(archive) - header < 32:
        raise ValueError("Invalid NSIS header")
    flags, _, header_size, archive_size = struct.unpack_from("<I16sII", archive, header)
    if flags not in (8, 9) or archive_size != len(archive) - header:
        raise ValueError("Expected complete NSIS archive with mandatory CRC")
    # The uninstaller record excludes the PE stub that is copied at install.
    # The outer CRC includes both the uninstaller and the PE resource patch.
    end = len(archive) - 4
    if header and zlib.crc32(memoryview(archive)[512:end]) != struct.unpack_from("<I", archive, end)[0]:
        raise ValueError("Installer CRC mismatch")
    at, remaining = header + 28, 256 << 20
    records = []
    while at < end:
        if at + 4 > end:
            raise ValueError("Truncated NSIS member length")
        field, = struct.unpack_from("<I", archive, at)
        size = field & 0x7fffffff
        at += 4
        if at + size > end:
            raise ValueError("Truncated NSIS member")
        raw = archive[at:at+size]
        at += size
        # NSIS stores non-compressible members verbatim. Each compressed
        # member has its own LZMA properties and end marker, no shared state.
        if field >> 31:
            if raw[:5] != b"\x5d\x00\x00\x40\x00":
                raise ValueError("Unexpected NSIS LZMA settings")
            decoder = lzma.LZMADecompressor(
                format=lzma.FORMAT_RAW,
                filters=[dict(id=lzma.FILTER_LZMA1, dict_size=1 << 22, lc=3, lp=0, pb=2)],
            )
            raw = decoder.decompress(raw[5:], max_length=remaining+1)
            if not decoder.eof or decoder.unused_data:
                raise ValueError("Incomplete NSIS stream or oversized package")
        remaining -= len(raw)
        if remaining < 0 or len(records) >= 128:
            raise ValueError("Unexpected NSIS package size")
        records.append(raw)
    if not records or len(records[0]) != header_size:
        raise ValueError("NSIS instruction header size mismatch")
    return records


def verify_icon(icon, installer):
    """Check all the actual PE DIB frames, independent of the runtime ICO files."""
    header = installer[:installer.index(b"\xef\xbe\xad\xdeNullsoftInst")]
    expected = (16, 20, 24, 32, 40, 48, 64, 128, 256)
    if struct.unpack_from("<HHH", icon) != (0, 1, len(expected)):
        raise ValueError("Invalid installer ICO header")
    for i, side in enumerate(expected):
        w, h, _, _, planes, bits, size, offset = struct.unpack_from("<BBBBHHII", icon, 6 + i * 16)
        if ((w or 256, h or 256, planes, bits) != (side, side, 1, 32)
                or size < 40 + side * side * 4 or offset + size > len(icon)
                or icon[offset:offset+size] not in header):
            raise ValueError(f"Missing PE icon frame {side}x{side}")


def verify_wizards(stage, installer):
    """Verify what is actually embedded before publishing the local test build."""
    verify_icon((stage / "icon.ico").read_bytes(), installer)
    setup = wizard_records(installer)
    uninstall = wizard_records(next(r for r in setup if r[4:20] == b"\xef\xbe\xad\xdeNullsoftInst"))
    mappings = json.loads((SETUP / "languages.json").read_text(encoding="utf-8"))
    for records, image, labels in [
        (setup, "welcome", ("WelcomeTitle", "FolderTitle", "DesktopShortcut", "StartPin", "TaskbarPin", "InstalledTitle")),
        (uninstall, "uninstall", ("RemoveTitle", "RemoveApp", "RemoveAll", "RemovedTitle")),
    ]:
        for name in ("worker.exe", "BlockHarborTheme.dll"):
            if (stage / name).read_bytes() not in records:
                raise ValueError(f"{name} missing from the {image} wizard")
        worker = records.index((stage / "worker.exe").read_bytes())
        if worker <= records.index((stage / "BlockHarborTheme.dll").read_bytes()):
            raise ValueError("The wizard must load the theme before staging its worker")
        for season in SEASONS:
            for extension in ("ico", "bmp"):
                if (stage / f"{season}.{extension}").read_bytes() not in records[:worker]:
                    raise ValueError(f"{season}.{extension} missing from the {image} wizard")
        for lang, catalog in mappings.items():
            for key in labels:
                if catalog[key].encode("utf-16le") not in records[0]:
                    raise ValueError(f"Missing wizard string {lang}/{key}")
    for name in ("BlockHarbor.bhupdate", "MicrosoftEdgeWebview2Setup.exe", "LICENSE", "THIRD_PARTY.txt"):
        if (stage / name).read_bytes() not in setup:
            raise ValueError(f"Incorrect setup package member {name}")
    print("Both x64 wizards verified with independent seasonal resources, all ten languages and deferred worker.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--season", choices=SEASONS,
                        help="Set Explorer icon and fallback artwork. Dialogs use the saved preference or local date.")
    parser.add_argument("--cc", default="gcc" if os.name == "nt" else "x86_64-w64-mingw32-gcc", help="GNU-compatible C compiler targeting Windows x64")
    parser.add_argument("--update", type=Path, required=True, help="Signed X.bhupdate and adjacent release directory X")
    parser.add_argument("--webview", type=Path, required=True, help="Pinned MicrosoftEdgeWebview2Setup.exe")
    parser.add_argument("--output", type=Path, required=True, help="New .exe destination")
    parser.add_argument("--worker", type=Path, default=ROOT / "target/x86_64-pc-windows-gnu/release/examples/setup.exe")
    parser.add_argument("--verify", type=Path, help="Optional native cargo example verify_release")
    args = parser.parse_args()
    output = args.output.resolve()
    if args.output.is_symlink() or output.suffix.lower() != ".exe" or output.exists():
        raise ValueError("Choose a new installer path")
    update = args.update.resolve(strict=True)
    release = update.with_suffix("")
    if digest(args.webview) != WEBVIEW or WEBVIEW not in (ROOT / "core/examples/setup/windows.rs").read_text(encoding="utf-8"):
        raise ValueError("The Microsoft WebView2 bootstrapper is not the pinned build")
    verifier = [str(args.verify.resolve(strict=True))] if args.verify else [
        "cargo", "run", "--quiet", "--locked", "--example", "verify_release", "--"]
    subprocess.run(verifier + [str(release), str(update)], cwd=ROOT, check=True)
    worker = args.worker.read_bytes()
    if (worker[:2] != b"MZ" or struct.unpack_from("<H",worker,struct.unpack_from("<I",worker,60)[0]+4)[0] != 0x8664
            or WEBVIEW.encode() not in worker or b"WinVerifyTrust" not in worker):
        raise ValueError("Expected the x64 setup worker with WebView2 signature policy")
    with tempfile.TemporaryDirectory(prefix="bh-setup-") as temp:
        stage = Path(temp)
        version = generate(stage, args.cc, args.season)
        if (json.loads((release / "release.json").read_bytes())["version"] != version
                or version.encode() not in worker
                or (ROOT / "core/src/maintenance/public.key").read_bytes() not in worker):
            raise ValueError("Mismatched setup, launcher or updater key")
        shutil.copyfile(update, stage / "BlockHarbor.bhupdate")
        shutil.copyfile(args.webview, stage / "MicrosoftEdgeWebview2Setup.exe")
        (stage / "worker.exe").write_bytes(worker)
        prefix = "/" if os.name == "nt" else "-"
        subprocess.run(["makensis", prefix+"V2", prefix+"WX", prefix+"INPUTCHARSET", "UTF8", "installer.nsi"],
                       cwd=stage, check=True)
        built = stage / "BlockHarbor-Setup.exe"
        verified = built.read_bytes()
        verify_wizards(stage, verified)
        header = verified[:4096]
        if struct.unpack_from("<H", header, struct.unpack_from("<I", header, 60)[0]+4)[0] != 0x8664:
            raise ValueError("NSIS target must be amd64-unicode")
        output.parent.mkdir(exist_ok=True, parents=True)
        with output.open("xb") as f:
            f.write(verified)
        if digest(output) != digest(built):
            raise IOError("Installer copy verification failed")
        print("SHA256", digest(output), output.name)


if __name__ == "__main__":
    main()
