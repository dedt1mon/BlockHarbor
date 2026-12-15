"""Pinned 2.7.14 -> ordinary 3.0.0 migration on a clean hosted Windows user.

The real installers and packaged launchers share an owned default data root.
Rollback means app-only removal/reinstallation, never restoration of old DB
pages over newer data. No game, Steam session or public release is started.
"""
from __future__ import annotations

import argparse
import ast
from contextlib import contextmanager
import gzip
import hashlib
import io
import json
import math
import os
from pathlib import Path
import platform
import re
import secrets
import stat
import struct
import subprocess
import sys
import tempfile
import traceback
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from launcher import product
from tools import smoke_windows_development as development
from tools import smoke_windows_release as release
from tools.installer_localization import read_catalog
from tools.product_identity import read_packaged_identity, read_packaged_version
from tools.smoke_windows_desktop import Deadline, Native, kill_owned
from tools.windows_payload import read_payload


FORMAT = "BlockHarborM7WindowsUpgrade/1"
TARGET_VERSION = "3.0.0"
BASELINE = {"version": "2.7.14", "sha256": "05d0bb37640c00f9ebffb3d586e68e0ee826d8e126c666746a81692a5f6b19c9",
            "bytes": 81406413}
MAX_INPUT = 256 * 1024**2
MAX_REPORT = 512 * 1024
CLIENT_ID = "00000000-0000-4000-8000-000000000001"
ROOM_KEYS = ("roomExchange", "roomJoin", "roomAppearance", "roomTcp")
IDLE_PROVIDER = {"available": False, "provider": "steam-native-480", "reason": "not-started", "liveSteam": "NOT_RUN"}
STAGES = ("preflight", "baseline-install", "baseline-fixtures", "candidate-upgrade", "candidate-new-writes",
          "candidate-reinstall", "candidate-reopen", "candidate-app-only-uninstall", "baseline-reinstall",
          "baseline-reopen", "candidate-return", "candidate-return-reopen", "owned-cleanup")
RUNTIMES = (("baseline", "2.7.14"), ("candidate", TARGET_VERSION), ("candidate-reopen", TARGET_VERSION),
            ("rollback-baseline", "2.7.14"), ("candidate-return", TARGET_VERSION))
UPGRADES = ("candidate-upgrade", "candidate-reinstall", "candidate-return")
SCOPE = {"runner": "clean-official-github-hosted-Windows", "data": "owned-default-root-fixtures",
         "installation": "real-NSIS-install-and-autoupdate", "runtime": "real-packaged-authenticated-local-API",
         "credentials": "synthetic-Windows-Credential-Manager", "gameMain": "NOT_RUN", "liveSteam": "NOT_RUN",
         "twoComputerGameplay": "NOT_RUN", "publicRelease": "NOT_PUBLISHED"}
ROLLBACK = {"status": "passed", "baselineVersion": "2.7.14", "dataPreserved": True,
            "newCandidateWritesPreserved": True, "returnedToCandidate": True, "scope": "controlled-owned-data-fixtures"}


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _hex(value, length):
    return type(value) is str and re.fullmatch(r"[a-f0-9]{" + str(length) + "}", value) is not None


def _integer(value, minimum, maximum):
    return type(value) is int and minimum <= value <= maximum


def fingerprint(path):
    path = Path(path)
    before = path.lstat()
    _require(stat.S_ISREG(before.st_mode) and not path.is_symlink() and before.st_nlink == 1
             and not getattr(before, "st_file_attributes", 0) & 0x400 and 0 < before.st_size <= MAX_INPUT,
             "M7 input must be one bounded ordinary file")
    value = {"sha256": release.digest(path), "bytes": before.st_size}
    after = path.lstat()
    _require((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) ==
             (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns), "M7 input changed during hashing")
    return value


def _source_version(root):
    path = Path(root) / "launcher/version.py"
    raw = path.read_bytes()
    _require(0 < len(raw) <= 8192, "Invalid source version module")
    values = {}
    for node in ast.parse(raw.decode("utf-8-sig")).body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and type(node.value.value) is str:
            continue
        _require(isinstance(node, ast.Assign) and len(node.targets) == 1
                 and isinstance(node.targets[0], ast.Name) and isinstance(node.value, ast.Constant)
                 and node.targets[0].id not in values, "Source version must use unique literal values")
        values[node.targets[0].id] = node.value.value
    _require(values == {"VERSION": TARGET_VERSION, "DATA_SCHEMA": 1}
             and type(values["DATA_SCHEMA"]) is int, "M7 migration requires the unchanged data schema 1")
    return raw


def verify_candidate(portable, build_id, version, *, root=ROOT):
    _require(_hex(build_id, 40) and version == TARGET_VERSION, "M7 requires exact 3.0.0 and a full build ID")
    before = fingerprint(portable)
    _require(read_packaged_identity(portable) == product.make_identity("stable", build_id),
             "M7 candidate is not the exact ordinary stable product")
    _require(read_packaged_version(portable) == version, "Candidate packaged version does not match 3.0.0")
    payload = read_payload(Path(portable))
    with Path(portable).open("rb") as stream:
        stream.seek(payload.start)
        with ZipFile(io.BytesIO(stream.read(payload.size))) as archive:
            _require(archive.read("launcher/version.py") == _source_version(root),
                     "Candidate version/schema bytes do not match this source checkout")
    _require(fingerprint(portable) == before, "Candidate changed during preflight")
    return before


def source_hashes(root=ROOT):
    root = Path(root).resolve()
    required = {"main.py", "requirements.txt", "LICENSE", "tools/smoke_windows_m7_upgrade.py",
                "tests/test_windows_m7_upgrade_smoke.py", "tools/smoke_windows_release.py",
                "tools/smoke_windows_development.py", "tools/smoke_windows_desktop.py",
                "tools/product_identity.py", "tools/windows_payload.py", "tools/windows_signing.py",
                "tools/public_steam_policy.py", "tools/installer_diagnostics.py", "tools/installer_windows.nsi",
                "tools/installer_localization.py", "tools/installer-locales.json", "tools/build_installer.py",
                "tools/build_windows.py", "launcher/version.py", "launcher/product.py", "ui/index.html"}
    paths = {root / name for name in required}
    for folder, patterns in (("launcher", ("*.py", "*.json")), ("ui", ("*.js", "*.css", "*.html", "*.json"))):
        for pattern in patterns:
            paths.update((root / folder).rglob(pattern))
    _require(all(path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(root) for path in paths),
             "M7 source inventory is missing or redirected")
    return {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(paths)}


def _snapshot(data, files):
    value = release.upgrade_state(data, files)
    raw = json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode()
    return value, {"profiles": len(value["profiles"]), "userFiles": len(value["files"]),
                   "semanticSha256": hashlib.sha256(raw).hexdigest()}


def _preserved(data, expected):
    release.verify_upgrade_state(data, expected)
    return _snapshot(data, expected["files"])[1]


def _create(call, name, version):
    call("api/action", {"action": "create", "name": name, "version": version,
                        "loader": "vanilla", "allowWithoutSteam": True})


def _profile_files(data, profiles):
    files = []
    for profile in profiles:
        _require(_hex(profile.get("id"), 32), "Invalid owned profile ID")
        base = "instances/" + profile["id"] + "/"
        name = "M7 мир обновления".encode("utf-8")
        nbt = b"\x0a\0\0\x0a\0\x04Data\x08\0\x09LevelName" + struct.pack(">H", len(name)) + name + b"\0\0"
        packed = io.BytesIO()
        with ZipFile(packed, "w") as archive:
            archive.writestr("pack.mcmeta", '{"pack":{"pack_format":1,"description":"Owned M7 byte fixture"}}')
            archive.writestr("assets/m7/retention.txt", "M7 owned package bytes\n")
        contents = {base + "saves/M7 мир/level.dat": gzip.compress(nbt, mtime=0),
                    base + "saves/M7 мир/data/m7.fixture": b"owned world bytes must survive\n",
                    base + "options.txt": b"renderDistance:12\nlang:de_de\n",
                    base + "config/m7-upgrade.cfg": b"owned-retention-fixture=true\n",
                    base + "resourcepacks/m7-upgrade.zip": packed.getvalue()}
        for relative, content in contents.items():
            target = data / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            parent = target.parent
            while parent != data.parent:
                info = parent.lstat()
                _require(stat.S_ISDIR(info.st_mode) and not parent.is_symlink()
                         and not getattr(info, "st_file_attributes", 0) & 0x400, "Owned fixture parent was redirected")
                parent = parent.parent
            with target.open("xb") as output:
                output.write(content)
            files.append(relative)
    return files


def verify_user_state(state, expected, memory):
    _require(type(state) is dict and state.get("language") == "de" and state.get("mode") == "direct"
             and state.get("memory") == memory and state.get("clientId") == CLIENT_ID
             and state.get("steamAutoStart") is False and state.get("skinSharingEnabled") is False,
             "Packaged runtime changed retained account, language, memory or privacy settings")
    profiles = state.get("profiles")
    _require(type(profiles) is list and all(type(row) is dict for row in profiles), "Missing packaged profile state")
    actual = sorted((row.get("id"), row.get("name"), row.get("version"), row.get("loader")) for row in profiles)
    _require(actual == expected["profiles"], "Packaged runtime lost or changed retained profiles")


def verify_candidate_state(state, build_id):
    _require(type(state) is dict and state.get("appVersion") == TARGET_VERSION
             and state.get("appDisplayVersion") == TARGET_VERSION and state.get("appDisplayName") == "BlockHarbor"
             and state.get("buildProfile") == "stable" and state.get("buildId") == build_id
             and state.get("roomFeaturesEnabled") is True, "Installed 3.0.0 candidate lost its stable identity or features")
    _require(type(state.get("runSnapshots")) is dict and state["runSnapshots"].get("phase") == "M1a"
             and all(type(state.get(key)) is dict for key in ROOM_KEYS), "Installed candidate lost M1-M6 API state")
    exchange = state["roomExchange"]
    _require(exchange.get("capability") == IDLE_PROVIDER and exchange.get("peers") == []
             and exchange.get("rooms") == [], "State read initialized or fabricated a Steam room")
    return {"profile": "stable", "version": TARGET_VERSION, "buildId": build_id, "roomFeaturesEnabled": True,
            "runPhase": "M1a", "roomKeys": list(ROOM_KEYS), "capability": dict(IDLE_PROVIDER)}


def _installer_language(folder, version):
    values = development.verify_registration(development.STABLE, folder, version)
    _require(values[development.STABLE.app_registry_key].get("InstallerLanguage", (None,))[0] == 1031,
             "Installer replaced the saved German language")


@contextmanager
def _runtime(installed, data, label, version, report):
    before = len(report["runtimeShutdowns"])
    try:
        with development.runtime(installed, data, version, report) as call:
            yield call
    finally:
        if len(report["runtimeShutdowns"]) == before + 1:
            report["runtimeShutdowns"][-1].update(label=label, version=version)


def _readiness(installed):
    receipt = {}
    release.wait_for_installer_readiness(installed, receipt)
    return {key: receipt[key] for key in ("status", "attempts", "elapsedSeconds", "alreadyFree",
            "filesProbed", "activationLocks", "win32Errors", "finalWin32Error")}


def _full_cleanup(native, folder, data, ownership):
    """Use both real uninstall consent pages only for our captured default root."""
    development.require_owned_data(data, ownership)
    development.verify_registration(development.STABLE, folder, TARGET_VERSION)
    messages = read_catalog(profile="stable")["de"]
    process = subprocess.Popen(subprocess.list2cmdline([str(folder / "Uninstall.exe")]) + " _?=" + str(folder),
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    timer = Deadline(150)

    def page(text):
        def find():
            _require(process.poll() is None, "Owned cleanup exited before its confirmation/finish page")
            return next((window for window in native.windows(process) if native.control(window, text)), None)
        return timer.wait(find, "Owned cleanup page did not appear", 45)

    try:
        window = page(messages["RemoveApp"])
        _require(native.send(native.control(window, messages["RemoveApp"]), 0xF0) == 1,
                 "Full removal was unexpectedly preselected")
        native.check(native.control(window, messages["RemoveAll"]), True)
        native.click(native.user.GetDlgItem(window, 1))
        window = page(messages["RemoveAllSummary"].split("\n")[0])
        development.require_owned_data(data, ownership)
        development.verify_registration(development.STABLE, folder, TARGET_VERSION)
        native.click(native.user.GetDlgItem(window, 1))

        def finished():
            _require(process.poll() is None, "Owned cleanup exited before its finish page")
            for window in native.windows(process):
                if not any(row["text"] == messages["RemovedTitle"] for row in native.controls(window)):
                    continue
                button = native.user.GetDlgItem(window, 1)
                if button and native.user.IsWindowVisible(button) and native.user.IsWindowEnabled(button):
                    return window
            return None

        window = timer.wait(finished, "Owned cleanup finish page did not appear", 45)
        _require(not os.path.lexists(data) and not (folder / "BlockHarbor.exe").exists()
                 and not development.registered(development.STABLE), "Owned full cleanup was incomplete")
        native.click(native.user.GetDlgItem(window, 1))
        timer.wait(lambda: process.poll() is not None, "Owned cleanup did not exit", 20)
        _require(process.returncode == 0, "Owned cleanup failed")
    finally:
        kill_owned(process)
        if getattr(process, "_handle", None) is not None:
            process._handle.Close()


def new_report(args):
    return {"format": FORMAT, "schema": 1, "status": "failed", "sourceCommit": args.build_id,
            "sourceSha256": {}, "platform": {"os": sys.platform, "machine": platform.machine(),
                                               "bits": struct.calcsize("P") * 8},
            "nativeWindows": False, "baseline": dict(BASELINE), "candidate": {}, "scope": dict(SCOPE),
            "stage": "preflight", "completedStages": [], "installations": [], "runtimeShutdowns": [],
            "readiness": {}, "candidateStates": {}, "retention": {}, "credentialsPreserved": False,
            "appOnlyUninstallPreservedData": False, "ownedCleanup": False, "rollback": {"status": "NOT_RUN"}}


def _write(output, report):
    raw = json.dumps(report, sort_keys=True, ensure_ascii=True, indent=2, allow_nan=False).encode() + b"\n"
    _require(len(raw) <= MAX_REPORT, "M7 report exceeds its byte budget")
    output.write_bytes(raw)


def run(args, report):
    _require(args.version == TARGET_VERSION and _hex(args.build_id, 40), "M7 requires 3.0.0 and a full build ID")
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, timeout=10).strip()
    _require(commit == args.build_id, "M7 build ID is not this checkout")
    local = development.ensure_clean_host()
    _require(sys.platform == "win32" and struct.calcsize("P") == 8
             and platform.machine().casefold() in {"amd64", "x86_64"}, "M7 requires native Windows x64")
    native = Native()
    _require(native.available(), "M7 requires the native uninstall confirmation desktop")
    sources = source_hashes()
    report.update(sourceSha256=sources, nativeWindows=True)

    @contextmanager
    def phase(name):
        report["stage"] = name
        _write(args.output, report)
        print("M7 Windows upgrade: " + name, flush=True)
        yield
        report["completedStages"].append(name)
        _write(args.output, report)

    with phase("preflight"):
        if args.download_stable_setup:
            development.download_stable_setup(args.stable_setup)
        _require(development.verify_stable_setup(args.stable_setup) == BASELINE, "M7 baseline authority changed")
        report["candidate"] = {"profile": "stable", "version": TARGET_VERSION, "buildId": args.build_id,
                               "setup": fingerprint(args.setup),
                               "portable": verify_candidate(args.portable, args.build_id, args.version)}
        _require(args.setup.resolve() != args.portable.resolve(), "Installer and portable are the same file")
    data = local / development.STABLE.data_directory
    vault = development.FixtureVault(development.STABLE)
    credential_name, credential = "bhci" + secrets.token_hex(4), secrets.token_hex(32)
    ownership = None
    with tempfile.TemporaryDirectory(prefix="bh-m7-upgrade-", dir=os.environ["RUNNER_TEMP"]) as temporary:
        folder = Path(temporary) / "M7 Обновление приложения"
        installed = folder / "BlockHarbor.exe"

        def own():
            development.require_owned_data(data, ownership)

        def credential_intact():
            _require(vault.read(development.FIXTURE_ORIGIN, credential_name) == [credential],
                     "Upgrade, rollback or app-only removal changed the synthetic credential")

        def install(name, setup, version, *, upgrade=False, language=None):
            own()
            if version == BASELINE["version"]:
                _require(development.verify_stable_setup(setup) == BASELINE, "Baseline changed before execution")
                expected_hash = BASELINE["sha256"]
            else:
                _require(fingerprint(setup) == report["candidate"]["setup"]
                         and fingerprint(args.portable) == report["candidate"]["portable"],
                         "Candidate changed before execution")
                expected_hash = report["candidate"]["setup"]["sha256"]
            if upgrade:
                report["readiness"][name] = _readiness(installed)
            release.install(setup, folder, upgrade=upgrade, language=language)
            development.verify_registration(development.STABLE, folder, version)
            development.shortcut_hashes(development.STABLE)
            if version == TARGET_VERSION:
                _require(fingerprint(installed) == report["candidate"]["portable"],
                         "Installer embedded a different portable")
            own()
            report["installations"].append({"operation": name, "version": version, "setupSha256": expected_hash,
                                             "upgrade": upgrade, "language": language, "exitCode": 0})

        try:
            with phase("baseline-install"):
                ownership = development.prepare_data(data)
                vault.remember(development.FIXTURE_ORIGIN, credential_name, credential)
                install("baseline-install", args.stable_setup, BASELINE["version"], language="ru")
                baseline_portable = fingerprint(installed)
            with phase("baseline-fixtures"):
                with _runtime(installed, data, "baseline", BASELINE["version"], report) as call:
                    for name, version in (("Сборка до M7", "1.20.1"), ("Second retained build", "1.21.1")):
                        _create(call, name, version)
                    call("api/action", {"action": "settings", "mode": "direct", "memory": "6144",
                                        "clientId": CLIENT_ID, "steamAutoStart": False, "skinSharingEnabled": False})
                    call("api/action", {"action": "settings", "language": "de"})
                    profiles = call("api/state")["profiles"]
                    _require(len(profiles) == 2, "Baseline did not create exactly two owned profiles")
                own()
                files = _profile_files(data, profiles) + ["language-preferences.ini"]
                before, report["retention"]["baseline"] = _snapshot(data, files)
                credential_intact()
            with phase("candidate-upgrade"):
                install("candidate-upgrade", args.setup, TARGET_VERSION, upgrade=True)
                _installer_language(folder, TARGET_VERSION)
                report["retention"]["afterUpgrade"] = _preserved(data, before)
            with phase("candidate-new-writes"):
                with _runtime(installed, data, "candidate", TARGET_VERSION, report) as call:
                    state = call("api/state")
                    report["candidateStates"]["candidate"] = verify_candidate_state(state, args.build_id)
                    verify_user_state(state, before, 6144)
                    _preserved(data, before)
                    _create(call, "Создано версией 3.0.0", "1.21.1")
                    call("api/action", {"action": "settings", "memory": "8192"})
                    previous_ids = {row[0] for row in before["profiles"]}
                    new_profiles = [row for row in call("api/state")["profiles"] if row["id"] not in previous_ids]
                    _require(len(new_profiles) == 1, "Candidate did not create exactly one new profile")
                own()
                files += _profile_files(data, new_profiles)
                after, report["retention"]["candidateWrites"] = _snapshot(data, files)
                _require(len(after["profiles"]) == 3 and after["settings"]["memory"] == "8192",
                         "New 3.0.0 settings/profile writes did not persist")
                credential_intact()
            with phase("candidate-reinstall"):
                install("candidate-reinstall", args.setup, TARGET_VERSION, upgrade=True, language="ru")
                _installer_language(folder, TARGET_VERSION)
                report["retention"]["afterReinstall"] = _preserved(data, after)
            with phase("candidate-reopen"):
                with _runtime(installed, data, "candidate-reopen", TARGET_VERSION, report) as call:
                    state = call("api/state")
                    report["candidateStates"]["candidate-reopen"] = verify_candidate_state(state, args.build_id)
                    verify_user_state(state, after, 8192)
                    _preserved(data, after)
                credential_intact()
            with phase("candidate-app-only-uninstall"):
                own()
                development.uninstall_app(folder, development.STABLE)
                report["retention"]["afterAppOnly"] = _preserved(data, after)
                credential_intact()
                report["appOnlyUninstallPreservedData"] = True
            with phase("baseline-reinstall"):
                install("baseline-reinstall", args.stable_setup, BASELINE["version"])
                _require(fingerprint(installed) == baseline_portable, "Rollback did not restore the pinned baseline portable")
                _installer_language(folder, BASELINE["version"])
                _preserved(data, after)
            with phase("baseline-reopen"):
                with _runtime(installed, data, "rollback-baseline", BASELINE["version"], report) as call:
                    verify_user_state(call("api/state"), after, 8192)
                    # The old application must also save against the newer DB.
                    call("api/action", {"action": "settings", "memory": "8192"})
                    report["retention"]["afterRollback"] = _preserved(data, after)
                credential_intact()
            with phase("candidate-return"):
                install("candidate-return", args.setup, TARGET_VERSION, upgrade=True)
                _installer_language(folder, TARGET_VERSION)
                _preserved(data, after)
            with phase("candidate-return-reopen"):
                with _runtime(installed, data, "candidate-return", TARGET_VERSION, report) as call:
                    state = call("api/state")
                    report["candidateStates"]["candidate-return"] = verify_candidate_state(state, args.build_id)
                    verify_user_state(state, after, 8192)
                    report["retention"]["afterReturn"] = _preserved(data, after)
                credential_intact()
                report.update(credentialsPreserved=True, rollback=dict(ROLLBACK))
            with phase("owned-cleanup"):
                _full_cleanup(native, folder, data, ownership)
                _require(not vault.targets(), "Owned cleanup left synthetic credential records")
                development.ensure_clean_host()
                report["ownedCleanup"] = True
        finally:
            # Failures never recursively remove a KnownFolder data root. Only
            # our app installation and the exact synthetic credential are owned.
            if (folder / "BlockHarbor.exe").is_file() and (folder / "Uninstall.exe").is_file():
                try:
                    values = development.registered(development.STABLE)
                    _require(len(values) == 2 and all(Path(v["InstallLocation"][0]).resolve() == folder.resolve()
                             for v in values.values()), "Cleanup registration no longer belongs to this fixture")
                    development.uninstall_app(folder, development.STABLE)
                except Exception:
                    report.setdefault("cleanupFailures", []).append("owned-application")
            remaining = vault.read(development.FIXTURE_ORIGIN, credential_name)
            if remaining == [credential]:
                vault.delete(development.FIXTURE_ORIGIN, credential_name)
            elif remaining:
                report.setdefault("cleanupFailures", []).append("changed-credential")
    _require(sources == source_hashes(), "M7 source changed during native verification")
    _require(fingerprint(args.setup) == report["candidate"]["setup"]
             and fingerprint(args.portable) == report["candidate"]["portable"], "M7 artifacts changed during verification")
    report.update(status="passed", stage="complete")
    validate_report(report, expected_commit=args.build_id, require_rollback=True)


def _fingerprint_value(value):
    return (type(value) is dict and set(value) == {"sha256", "bytes"} and _hex(value["sha256"], 64)
            and _integer(value["bytes"], 1, MAX_INPUT))


def _probe(value, *, readiness=False):
    keys = {"status", "attempts", "elapsedSeconds", "alreadyFree", "win32Errors", "finalWin32Error"}
    if readiness:
        keys |= {"filesProbed", "activationLocks"}
    _require(type(value) is dict and set(value) == keys and value["status"] == "passed", "Incomplete native release/readiness probe")
    _require(_integer(value["attempts"], 1, 512) and type(value["alreadyFree"]) is bool
             and value["alreadyFree"] == (value["attempts"] == 1)
             and type(value["elapsedSeconds"]) in (int, float) and math.isfinite(value["elapsedSeconds"])
             and 0 <= value["elapsedSeconds"] <= 60 and type(value["finalWin32Error"]) is int
             and value["finalWin32Error"] == 0 and type(value["win32Errors"]) is list
             and len(value["win32Errors"]) == value["attempts"] - 1
             and all(type(code) is int and code in (32, 33) for code in value["win32Errors"]), "Invalid native probe result")
    if readiness:
        _require(_integer(value["activationLocks"], 0, 256)
                 and _integer(value["filesProbed"], value["attempts"], 257 * value["attempts"]), "Invalid installer readiness counts")


def _validate_report(value, *, root=ROOT, expected_commit=None, expected_setup_sha256=None,
                     expected_portable_sha256=None, require_rollback=False, require_windows=True):
    fields = {"format", "schema", "status", "sourceCommit", "sourceSha256", "platform", "nativeWindows", "baseline",
              "candidate", "scope", "stage", "completedStages", "installations", "runtimeShutdowns", "readiness",
              "candidateStates", "retention", "credentialsPreserved", "appOnlyUninstallPreservedData", "ownedCleanup", "rollback"}
    _require(type(value) is dict and set(value) == fields and value["format"] == FORMAT
             and type(value["schema"]) is int and value["schema"] == 1 and value["status"] == "passed",
             "Incomplete M7 native upgrade report")
    _require(type(require_windows) is bool and type(require_rollback) is bool, "Invalid native report requirements")
    # This report format is inherently native Windows even if the caller omits
    # the additional requirement. A controlled Linux fixture is not migration evidence.
    host = value["platform"]
    _require(type(host) is dict and set(host) == {"os", "machine", "bits"} and host["os"] == "win32"
             and type(host["machine"]) is str and host["machine"].casefold() in {"amd64", "x86_64"}
             and type(host["bits"]) is int and host["bits"] == 64 and value["nativeWindows"] is True,
             "Native Windows x64 upgrade evidence is required")
    _require(_hex(value["sourceCommit"], 40) and (expected_commit is None or value["sourceCommit"] == expected_commit),
             "M7 report belongs to another source commit")
    _require(value["scope"] == SCOPE and value["baseline"] == BASELINE and type(value["baseline"]["bytes"]) is int,
             "M7 report changed its baseline or acceptance scope")
    candidate = value["candidate"]
    _require(type(candidate) is dict and set(candidate) == {"profile", "version", "buildId", "setup", "portable"}
             and candidate["profile"] == "stable" and candidate["version"] == TARGET_VERSION
             and candidate["buildId"] == value["sourceCommit"]
             and _fingerprint_value(candidate["setup"]) and _fingerprint_value(candidate["portable"]), "Invalid M7 candidate artifacts")
    _require((expected_setup_sha256 is None or candidate["setup"]["sha256"] == expected_setup_sha256)
             and (expected_portable_sha256 is None or candidate["portable"]["sha256"] == expected_portable_sha256),
             "M7 migration used different candidate artifact bytes")
    _require(value["stage"] == "complete" and value["completedStages"] == list(STAGES), "M7 migration has incomplete or reordered stages")
    expected_installs = [("baseline-install", "2.7.14", False, "ru"), ("candidate-upgrade", TARGET_VERSION, True, None),
                         ("candidate-reinstall", TARGET_VERSION, True, "ru"), ("baseline-reinstall", "2.7.14", False, None),
                         ("candidate-return", TARGET_VERSION, True, None)]
    _require(type(value["installations"]) is list and len(value["installations"]) == len(expected_installs), "Missing actual installer operations")
    for row, (operation, version, upgrade, language) in zip(value["installations"], expected_installs, strict=True):
        expected_hash = BASELINE["sha256"] if version == BASELINE["version"] else candidate["setup"]["sha256"]
        _require(type(row) is dict and row == {"operation": operation, "version": version, "upgrade": upgrade,
                 "language": language, "setupSha256": expected_hash, "exitCode": 0}
                 and type(row["upgrade"]) is bool and type(row["exitCode"]) is int, "Unverified installer transition")
    shutdowns = value["runtimeShutdowns"]
    _require(type(shutdowns) is list and len(shutdowns) == len(RUNTIMES), "Missing packaged runtime executions")
    for row, (label, version) in zip(shutdowns, RUNTIMES, strict=True):
        _require(type(row) is dict and set(row) == {"label", "version", "status", "ownedBootstrapPid", "taskkillExitCode",
                 "bootstrapExitCode", "processHandleClosed", "exclusiveProbe"} and row["label"] == label
                 and row["version"] == version and row["status"] == "passed" and row["processHandleClosed"] is True
                 and _integer(row["ownedBootstrapPid"], 1, 2**32 - 1)
                 and (row["taskkillExitCode"] is None or type(row["taskkillExitCode"]) is int and row["taskkillExitCode"] == 0)
                 and _integer(row["bootstrapExitCode"], -(2**31), 2**32 - 1), "Packaged runtime ownership/shutdown was not confirmed")
        _probe(row["exclusiveProbe"])
    _require(type(value["readiness"]) is dict and set(value["readiness"]) == set(UPGRADES), "Missing native installer readiness evidence")
    for row in value["readiness"].values():
        _probe(row, readiness=True)
    states = value["candidateStates"]
    expected_state = {"profile": "stable", "version": TARGET_VERSION, "buildId": value["sourceCommit"], "roomFeaturesEnabled": True,
                      "runPhase": "M1a", "roomKeys": list(ROOM_KEYS), "capability": IDLE_PROVIDER}
    _require(type(states) is dict and set(states) == {"candidate", "candidate-reopen", "candidate-return"}
             and all(row == expected_state and row["roomFeaturesEnabled"] is True and row["capability"]["available"] is False
                     for row in states.values()), "Installed runtime identity/features or idle Steam state changed")
    retention = value["retention"]
    _require(type(retention) is dict and set(retention) == {"baseline", "afterUpgrade", "candidateWrites", "afterReinstall",
             "afterAppOnly", "afterRollback", "afterReturn"}, "Incomplete data preservation evidence")
    for key, row in retention.items():
        old = key in {"baseline", "afterUpgrade"}
        _require(type(row) is dict and set(row) == {"profiles", "userFiles", "semanticSha256"}
                 and type(row["profiles"]) is int and row["profiles"] == (2 if old else 3)
                 and type(row["userFiles"]) is int and row["userFiles"] == (11 if old else 16)
                 and _hex(row["semanticSha256"], 64), "Invalid owned data inventory")
    _require(retention["afterUpgrade"] == retention["baseline"]
             and retention["candidateWrites"]["semanticSha256"] != retention["baseline"]["semanticSha256"]
             and all(retention[key] == retention["candidateWrites"] for key in
                     ("afterReinstall", "afterAppOnly", "afterRollback", "afterReturn")), "M7 upgrade/rollback lost newer user data")
    _require(value["credentialsPreserved"] is True and value["appOnlyUninstallPreservedData"] is True
             and value["ownedCleanup"] is True and value["rollback"] == ROLLBACK
             and all(value["rollback"][key] is True for key in ("dataPreserved", "newCandidateWritesPreserved", "returnedToCandidate")),
             "M7 rollback, credential retention or owned cleanup is unverified")
    _source_version(root)
    _require(type(value["sourceSha256"]) is dict and value["sourceSha256"] == source_hashes(root), "M7 report source hashes are stale")
    return value


def validate_report(value, *, root=ROOT, expected_commit=None, expected_setup_sha256=None,
                    expected_portable_sha256=None, require_rollback=False, require_windows=True):
    """Pure, bounded-schema acceptance; malformed evidence always raises ValueError."""
    try:
        return _validate_report(value, root=root, expected_commit=expected_commit,
                                expected_setup_sha256=expected_setup_sha256,
                                expected_portable_sha256=expected_portable_sha256,
                                require_rollback=require_rollback, require_windows=require_windows)
    except (OSError, KeyError, TypeError, IndexError, AttributeError, OverflowError, RecursionError, SyntaxError) as error:
        raise ValueError("Malformed M7 native upgrade report or unavailable source evidence") from error


def _unique(pairs):
    value = {}
    for key, child in pairs:
        _require(key not in value, "Duplicate M7 report field")
        value[key] = child
    return value


def read_report(path, *, root=ROOT, expected_commit=None, expected_setup_sha256=None,
                expected_portable_sha256=None, require_rollback=False, require_windows=True):
    try:
        path = Path(path)
        info = path.lstat()
        _require(stat.S_ISREG(info.st_mode) and not path.is_symlink()
                 and not getattr(info, "st_file_attributes", 0) & 0x400 and 0 < info.st_size <= MAX_REPORT, "Invalid M7 report file")
        with path.open("rb") as stream:
            raw = stream.read(MAX_REPORT + 1)
        _require(len(raw) == info.st_size, "M7 report changed or exceeded its byte budget")
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique,
                           parse_constant=lambda _: (_ for _ in ()).throw(ValueError("Nonfinite M7 report value")))
        return validate_report(value, root=root, expected_commit=expected_commit, expected_setup_sha256=expected_setup_sha256,
                               expected_portable_sha256=expected_portable_sha256, require_rollback=require_rollback,
                               require_windows=require_windows)
    except (OSError, KeyError, TypeError, IndexError, AttributeError, OverflowError, RecursionError) as error:
        raise ValueError("Unreadable or malformed M7 native upgrade report") from error


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--setup", type=Path, required=True)
    parser.add_argument("--portable", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--build-id", required=True)
    parser.add_argument("--stable-setup", type=Path, required=True)
    parser.add_argument("--download-stable-setup", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.version != TARGET_VERSION or not _hex(args.build_id, 40):
        parser.error("M7 requires ordinary version 3.0.0 and the exact full Git build ID")
    if args.output.resolve() in {path.resolve() for path in (args.setup, args.portable, args.stable_setup)}:
        parser.error("The report must not overwrite an input executable")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    # Preserve a previous original proof rather than overwrite it on a rerun.
    with args.output.open("xb"):
        pass
    report = new_report(args)
    try:
        run(args, report)
    except Exception as error:
        report.update(status="failed", errorType=type(error).__name__)
        frames = traceback.extract_tb(error.__traceback__)
        if frames:
            report["failedCheck"] = {"file": Path(frames[-1].filename).name, "line": frames[-1].lineno}
        # Native command errors and HTTP exceptions can contain tokens/paths.
        print("FAIL: M7 native upgrade at " + report["stage"] + " (" + type(error).__name__ + ")", file=sys.stderr)
    finally:
        _write(args.output, report)
    if report["status"] != "passed":
        return 1
    print("PASS: native 2.7.14 -> 3.0.0 upgrade, retained newer writes, controlled rollback and return")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
