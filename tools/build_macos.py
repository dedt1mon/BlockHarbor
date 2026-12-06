"""Build an arm64 app/DMG on macOS; public promotion requires measured acceptance.

No certificate is necessary for an explicitly INTERNAL ad-hoc build. A Developer
ID Application identity and notarytool keychain profile are required for a
notarized candidate. Even a notarized candidate is not automatically a public
release: promote requires the exact DMG's completed clean-Mac acceptance record.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

if __package__ or str(Path(__file__).resolve().parent) not in sys.path:
    from tools.public_steam_policy import LEGACY_RUNTIME_FILES, verify_public_runtime
else:
    from public_steam_policy import LEGACY_RUNTIME_FILES, verify_public_runtime

PROJECT = Path(__file__).resolve().parents[1]
PACKAGING = PROJECT / "packaging" / "macos"
APP_ID = "io.github.dedt1mon.BlockHarbor"
MINIMUM_MACOS = "15.0"
IDENTITY = re.compile(r"Developer ID Application: .+ \(([A-Z0-9]{10})\)\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
MACH_O = {b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe", b"\xfe\xed\xfa\xce",
          b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca", b"\xca\xfe\xba\xbf", b"\xbf\xba\xfe\xca"}
ACCEPTANCE_STEPS = (
    "downloadedQuarantinedDmg", "gatekeeperDefaultPolicy", "dragToApplications",
    "microsoftSignIn", "nativeArchiveDialog", "importTestBuild", "downloadDependencies",
    "createWorld", "updateLauncher", "reopenSameWorld", "buildsPreserved",
    "settingsPreserved", "worldsPreserved", "graphics", "quitAndRelaunch",
)


class BuildError(ValueError):
    pass


def digest(path):
    result = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def app_version():
    tree = ast.parse((PROJECT / "launcher" / "version.py").read_text("utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "VERSION"
                                               for target in node.targets):
            value = ast.literal_eval(node.value)
            if isinstance(value, str) and re.fullmatch(r"(?:0|[1-9][0-9]{0,3})\.(?:0|[1-9][0-9]{0,3})\.(?:0|[1-9][0-9]{0,3})", value):
                return value
    raise BuildError("Invalid launcher version.")


def require_native_arm():
    if sys.platform != "darwin" or platform.machine() != "arm64":
        raise BuildError("Build and signing require a native Apple Silicon Mac; cross-builds and Rosetta are unsupported.")
    if int(platform.mac_ver()[0].split(".")[0]) < 15:
        raise BuildError("This first macOS recipe requires macOS 15 or later.")
    for name in ("codesign", "hdiutil", "lipo", "xcrun", "ditto", "spctl"):
        if not shutil.which(name):
            raise BuildError("Missing macOS build tool: " + name)


def run(command, *, capture=False, **kwargs):
    return subprocess.run([str(part) for part in command], check=True, text=True,
                          capture_output=capture, **kwargs)


def output_directory(value):
    target = Path(value).resolve()
    if target == PROJECT or PROJECT in target.parents:
        raise BuildError("Use an output directory outside the source repository.")
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise BuildError("Choose a new or empty output directory.")
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def validate_identity(identity):
    match = IDENTITY.fullmatch(identity or "")
    if not match:
        raise BuildError("Use a Developer ID Application identity, including its 10-character Team ID.")
    return match.group(1)


def transport_security():
    # macOS 14+ treats numeric IP addresses as ATS domains. Never disable ATS
    # globally or for arbitrary WebKit content to reach the loopback backend.
    return {"NSAllowsLocalNetworking": True,
            "NSExceptionDomains": {"127.0.0.1": {
                "NSExceptionAllowsInsecureHTTPLoads": True,
                "NSIncludesSubdomains": False,
            }}}


def verify_arm_bundle(app):
    app = Path(app).resolve()
    checked = set()
    binaries = []
    for path in app.rglob("*"):
        resolved = path.resolve()
        if not resolved.is_relative_to(app):
            raise BuildError("An app symlink escapes its bundle: " + str(path.relative_to(app)))
        if not path.is_file() or resolved in checked:
            continue
        checked.add(resolved)
        with path.open("rb") as stream:
            magic = stream.read(4)
        if magic not in MACH_O:
            continue
        arches = run(["lipo", "-archs", path], capture=True).stdout.strip().split()
        if arches != ["arm64"]:
            raise BuildError("Non-arm64 executable in Apple Silicon bundle: " + str(path.relative_to(app)))
        binaries.append(str(path.relative_to(app)))
    if not binaries or not (app / "Contents" / "MacOS" / "BlockHarbor").is_file():
        raise BuildError("No native BlockHarbor executable was built.")
    run(["codesign", "--verify", "--deep", "--strict", "--verbose=2", app])
    return binaries


def verify_developer_id(app, team):
    result = run(["codesign", "--display", "--verbose=4", app], capture=True)
    details = result.stdout + result.stderr
    if ("Authority=Developer ID Application:" not in details
            or "TeamIdentifier=" + team not in details
            or "runtime" not in details or "Timestamp=" not in details):
        raise BuildError("Developer ID, hardened runtime, secure timestamp or Team ID verification failed.")


def notarize(path, profile_name, keychain=None):
    command = ["xcrun", "notarytool", "submit", path, "--keychain-profile", profile_name,
               "--wait", "--timeout", "30m", "--output-format", "json"]
    if keychain:
        command.extend(["--keychain", keychain])
    reply = json.loads(run(command, capture=True).stdout)
    if reply.get("status") != "Accepted" or not isinstance(reply.get("id"), str):
        raise BuildError("Apple notarization was not accepted; inspect the private notarytool submission log.")
    return {"id": reply["id"], "status": "Accepted"}


def build(args):
    require_native_arm()
    signed = args.mode == "notarized-candidate"
    team = validate_identity(args.identity) if signed else None
    if signed and not args.notary_profile:
        raise BuildError("A notarytool keychain profile is required; do not pass an Apple account password.")
    if not signed and (args.identity or args.notary_profile or args.notary_keychain):
        raise BuildError("Internal mode uses ad-hoc signing only. Select notarized-candidate for Developer ID signing.")
    output = output_directory(args.output)
    cache = Path(args.cache).resolve()
    cache.mkdir(parents=True, exist_ok=True)
    version = app_version()
    revision = run(["git", "rev-parse", "HEAD"], capture=True, cwd=PROJECT).stdout.strip()
    dirty = bool(run(["git", "status", "--porcelain"], capture=True, cwd=PROJECT).stdout.strip())
    if signed and dirty:
        raise BuildError("A notarized candidate must be built from a committed, clean checkout.")
    with tempfile.TemporaryDirectory(prefix="blockharbor-mac-", dir=output.parent) as temporary:
        work = Path(temporary)
        staged = work / "inputs"
        staged.mkdir()
        # Python modules are collected into PyInstaller's module archive. Only
        # reviewed runtime catalogs are data; never ship test-created bytecode.
        (staged / "launcher").mkdir()
        for catalog in (PROJECT / "launcher").glob("*.json"):
            if "launcher/" + catalog.name in LEGACY_RUNTIME_FILES:
                continue
            shutil.copy2(catalog, staged / "launcher" / catalog.name)
        shutil.copytree(PROJECT / "bundled", staged / "bundled",
                        ignore=shutil.ignore_patterns("neoforge-21.1.267", "__pycache__", "e4steam"))
        # Reuse the same size/hash-checked recovery artifacts as Windows.
        from prepare_neoforge_bundle import prepare
        prepare(cache, staged)
        for name in LEGACY_RUNTIME_FILES:
            (staged / name).unlink(missing_ok=True)
        verify_public_runtime(path.relative_to(staged).as_posix()
                              for path in staged.rglob("*") if path.is_file())
        icon = work / "BlockHarbor.icns"
        from PIL import Image
        with Image.open(PROJECT / "ui" / "icon.png") as source:
            source.convert("RGBA").resize((1024, 1024), Image.Resampling.LANCZOS).save(icon, format="ICNS")
        command = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir",
                   "--windowed", "--name", "BlockHarbor", "--target-arch", "arm64",
                   "--osx-bundle-identifier", APP_ID, "--icon", icon,
                   "--distpath", work / "dist", "--workpath", work / "build", "--specpath", work,
                   "--paths", PROJECT, "--collect-submodules", "launcher",
                   "--exclude-module", "launcher.e4steam", "--exclude-module", "launcher.room_bridge",
                   "--collect-all", "minecraft_launcher_lib",
                   "--hidden-import", "WebKit", "--hidden-import", "AppKit",
                   "--hidden-import", "PyObjCTools.AppHelper",
                   "--add-data", str(PROJECT / "ui") + ":ui",
                   "--add-data", str(staged / "launcher") + ":launcher",
                   "--add-data", str(staged / "bundled") + ":bundled",
                   "--add-data", str(PROJECT / "THIRD_PARTY.md") + ":.",
                   "--add-data", str(PROJECT / "LICENSE") + ":.",
                   "--add-data", str(PROJECT / "PRIVACY.md") + ":.",
                   "--add-data", str(PROJECT / "CODE_SIGNING.md") + ":.",
                   "--osx-entitlements-file", PACKAGING / "entitlements.plist"]
        if signed:
            command.extend(["--codesign-identity", args.identity])
        command.append(PACKAGING / "entry.py")
        run(command, cwd=PROJECT, env={**os.environ, "MACOSX_DEPLOYMENT_TARGET": MINIMUM_MACOS})
        app = work / "dist" / "BlockHarbor.app"
        info_path = app / "Contents" / "Info.plist"
        info = plistlib.loads(info_path.read_bytes())
        info.update({"CFBundleShortVersionString": version, "CFBundleVersion": version,
                     "LSMinimumSystemVersion": MINIMUM_MACOS, "LSArchitecturePriority": ["arm64"],
                     "LSRequiresNativeExecution": True, "NSHighResolutionCapable": True,
                     "CFBundleDisplayName": "BlockHarbor" if signed else "BlockHarbor Internal",
                     "BlockHarborDistribution": args.mode,
                     "NSAppTransportSecurity": transport_security()})
        info_path.write_bytes(plistlib.dumps(info, sort_keys=True))
        # PyInstaller signs nested Mach-O components with the supplied identity.
        # Only the outer bundle was changed above; re-sign it without --deep.
        signing = ["codesign", "--force", "--sign", args.identity if signed else "-",
                   "--entitlements", PACKAGING / "entitlements.plist"]
        if signed:
            signing.extend(["--options", "runtime", "--timestamp"])
        run([*signing, app])
        binaries = verify_arm_bundle(app)
        app_notary = dmg_notary = None
        if signed:
            verify_developer_id(app, team)
            app_zip = work / "BlockHarbor-notarization.zip"
            run(["ditto", "-c", "-k", "--keepParent", app, app_zip])
            app_notary = notarize(app_zip, args.notary_profile, args.notary_keychain)
            run(["xcrun", "stapler", "staple", app])
            run(["xcrun", "stapler", "validate", app])
            run(["spctl", "--assess", "--type", "execute", "--verbose=2", app])
        disk_source = work / "disk"
        disk_source.mkdir()
        app_name = "BlockHarbor.app" if signed else "BlockHarbor-Internal.app"
        run(["ditto", app, disk_source / app_name])
        (disk_source / "Applications").symlink_to("/Applications", target_is_directory=True)
        (disk_source / "README.txt").write_text(
            ("Developer ID signed and Apple notarized. See the download page for tested game profiles.\n" if signed
             else "INTERNAL TEST ONLY. Ad-hoc signed; not Developer ID signed or notarized.\n")
            + "Apple Silicon / macOS 15+. Drag the app to Applications.\n"
            + "Do not disable Gatekeeper. Builds, settings and worlds are stored outside this app.\n"
            + "Intel, Better than Adventure and Cleanroom on macOS are not validated.\n", encoding="utf-8")
        label = "notarized-candidate" if signed else "INTERNAL"
        filename = f"BlockHarbor-{version}-macOS-arm64-{label}.dmg"
        dmg = work / filename
        run(["hdiutil", "create", "-volname", "BlockHarbor" if signed else "BlockHarbor Internal",
             "-srcfolder", disk_source, "-fs", "HFS+", "-format", "UDZO", dmg])
        if signed:
            run(["codesign", "--force", "--sign", args.identity, "--timestamp", dmg])
            run(["codesign", "--verify", "--strict", "--verbose=2", dmg])
            dmg_notary = notarize(dmg, args.notary_profile, args.notary_keychain)
            run(["xcrun", "stapler", "staple", dmg])
            run(["xcrun", "stapler", "validate", dmg])
            run(["spctl", "--assess", "--type", "open", "--context", "context:primary-signature",
                 "--verbose=2", dmg])
        report = {"schema": 1, "applicationId": APP_ID, "version": version, "architecture": "arm64",
                  "minimumMacOS": MINIMUM_MACOS, "mode": args.mode,
                  "sourceCommit": revision, "sourceDirty": dirty,
                  "python": platform.python_version(), "macOS": platform.mac_ver()[0],
                  "dmg": {"file": filename, "sha256": digest(dmg), "size": dmg.stat().st_size},
                  "nativeBinariesVerified": binaries, "developerIdTeam": team,
                  "appNotarization": app_notary, "dmgNotarization": dmg_notary,
                  "cleanMacAcceptance": "NOT_RUN", "publicReleaseEligible": False,
                  "excludedClaims": ["Intel Mac", "Steam Deck", "BTA on macOS", "Cleanroom on macOS",
                                     "Minecraft graphics and Microsoft sign-in without acceptance"]}
        output.mkdir(exist_ok=True)
        shutil.copy2(dmg, output / filename)
        run(["ditto", disk_source / app_name, output / app_name])
        (output / "macos-build-report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        (output / "SHA256SUMS.txt").write_text(report["dmg"]["sha256"] + "  " + filename + "\n", encoding="ascii")
        return report


def validate_acceptance(report, receipt, dmg):
    if not isinstance(report, dict) or not isinstance(receipt, dict):
        raise BuildError("Invalid candidate or acceptance record.")
    app_notary, dmg_notary = report.get("appNotarization"), report.get("dmgNotarization")
    if (report.get("schema") != 1 or report.get("applicationId") != APP_ID
            or report.get("architecture") != "arm64" or report.get("mode") != "notarized-candidate"
            or report.get("sourceDirty") is not False or not report.get("developerIdTeam")
            or not isinstance(app_notary, dict) or app_notary.get("status") != "Accepted"
            or not isinstance(dmg_notary, dict) or dmg_notary.get("status") != "Accepted"
            or not re.fullmatch(r"\d+\.\d+\.\d+", str(report.get("version", "")))):
        raise BuildError("Only a verified Developer ID signed and notarized candidate can be promoted.")
    expected = report.get("dmg", {}).get("sha256", "")
    if not SHA256.fullmatch(expected) or digest(dmg) != expected:
        raise BuildError("The candidate DMG does not match its build report.")
    if (receipt.get("schema") != 1 or receipt.get("applicationId") != APP_ID
            or receipt.get("dmgSha256") != expected or receipt.get("sourceCommit") != report.get("sourceCommit")
            or receipt.get("architecture") != "arm64" or receipt.get("physicalMac") is not True
            or receipt.get("cleanUserProfile") is not True
            or not isinstance(receipt.get("tester"), str) or not receipt["tester"].strip()
            or not isinstance(receipt.get("macModel"), str) or not receipt["macModel"].strip()
            or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(receipt.get("testedOn", "")))
            or any(not isinstance(receipt.get(key), str) or not receipt[key].strip()
                   for key in ("macOS", "minecraftVersion", "loader", "javaVersionAndArchitecture"))
            or not isinstance(receipt.get("checks"), dict)
            or any(receipt.get("checks", {}).get(step) != "PASS" for step in ACCEPTANCE_STEPS)):
        raise BuildError("Complete the exact candidate's physical clean-Mac acceptance record before public promotion.")
    previous = receipt.get("previousVersion")
    if (not isinstance(previous, str) or not re.fullmatch(r"\d+\.\d+\.\d+", previous)
            or tuple(map(int, previous.split("."))) >= tuple(map(int, report["version"].split(".")))):
        raise BuildError("Acceptance must include an update from an earlier launcher version.")
    if receipt.get("updateMethod") != "replace-app-in-Applications":
        raise BuildError("The first macOS channel verifies drag-to-Applications replacement; an updater is not claimed.")
    return expected


def promote(args):
    report = json.loads(Path(args.report).read_text("utf-8"))
    receipt = json.loads(Path(args.acceptance).read_text("utf-8"))
    name = report.get("dmg", {}).get("file")
    if not isinstance(name, str) or Path(name).name != name or not name.endswith(".dmg"):
        raise BuildError("Invalid candidate DMG filename.")
    dmg = Path(args.report).resolve().parent / name
    expected = validate_acceptance(report, receipt, dmg)
    output = output_directory(args.output)
    output.mkdir(exist_ok=True)
    final_name = f"BlockHarbor-{report['version']}-macOS-arm64.dmg"
    shutil.copy2(dmg, output / final_name)
    if digest(output / final_name) != expected:
        raise BuildError("Promoted DMG copy changed.")
    final_report = {**report, "publicReleaseEligible": True, "cleanMacAcceptance": receipt,
                    "dmg": {**report["dmg"], "file": final_name}}
    (output / "macos-release-report.json").write_text(json.dumps(final_report, indent=2) + "\n", encoding="utf-8")
    (output / "SHA256SUMS.txt").write_text(expected + "  " + final_name + "\n", encoding="ascii")
    return final_report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="command", required=True)
    builder = modes.add_parser("build")
    builder.add_argument("--output", type=Path, required=True)
    builder.add_argument("--cache", type=Path, default=Path(tempfile.gettempdir()) / "blockharbor-macos-cache")
    builder.add_argument("--mode", choices=("internal", "notarized-candidate"), default="internal")
    builder.add_argument("--identity")
    builder.add_argument("--notary-profile")
    builder.add_argument("--notary-keychain", type=Path)
    promotion = modes.add_parser("promote")
    promotion.add_argument("--report", type=Path, required=True)
    promotion.add_argument("--acceptance", type=Path, required=True)
    promotion.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = build(args) if args.command == "build" else promote(args)
    except (BuildError, subprocess.CalledProcessError) as exc:
        parser.exit(1, str(exc) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
