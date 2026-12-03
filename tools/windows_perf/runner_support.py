"""Local-only support for the opt-in Windows performance harness.

This module never runs the release smoke suite, an installer, an uninstaller,
or a production update. It only writes under an explicitly marked fresh suite.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import runpy
import sqlite3
import stat
import sys
import zipfile
from pathlib import Path, PurePosixPath

TOOLS = Path(__file__).resolve().parents[1]

MARKER = ".blockharbor-benchmark-root.json"
PURPOSE = "blockharbor-windows-performance"
NONCE = re.compile(r"[0-9a-f]{32}\Z")
DEVICE = re.compile(r"(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(?:\..*)?\Z", re.I)
MAX_EXECUTABLE = 512 * 1024 * 1024
MAX_UNPACKED = 1024 * 1024 * 1024
MAX_REUSED_CACHE_FILES = 100000
MAX_REUSED_CACHE_BYTES = 20 * 1024**3
CACHE_DIRECTORIES = frozenset({"assets", "libraries", "runtime", "versions", "installer-cache", "installer-inputs"})
CACHE_STAMPS = frozenset({".blockharbor-install.json", ".blockharbor-loader-ready.json",
                          ".blockharbor-install.lock", ".blockharbor-verified.json"})
CACHE_TEMP_PREFIXES = (".blockharbor-download-", ".blockharbor-java-", ".blockharbor-inputs-",
                       ".blockharbor-metadata-", ".blockharbor-export-", ".blockharbor-verify-")
CACHE_PROFILE_NAMES = frozenset({"worlds", "saves", "mods", "profiles", "accounts", "screenshots",
                                  "settings.sqlite3", "settings.sqlite3-wal", "settings.sqlite3-shm", "options.txt"})


def ordinary_path(path: Path, *, file=False):
    """Reject redirected paths, including Windows junctions, before any write."""
    path = Path(os.path.abspath(path))
    for part in reversed((path, *path.parents)):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("A benchmark path is redirected")
        if part != path and not stat.S_ISDIR(info.st_mode):
            raise ValueError("A benchmark parent is not a directory")
    if file and (not path.is_file() or not stat.S_ISREG(path.stat().st_mode)):
        raise ValueError("A regular benchmark file is required")
    return path


def inside(root, path, *, allow_root=False):
    root, path = ordinary_path(root), ordinary_path(path)
    if not path.is_relative_to(root) or (path == root and not allow_root):
        raise ValueError("Path is outside the owned benchmark directory")
    return path


def read_json(path):
    path = ordinary_path(path, file=True)
    if path.stat().st_size > 4 * 1024 * 1024:
        raise ValueError("Benchmark JSON is too large")
    return json.loads(path.read_text(encoding="utf-8-sig"))


def owned_root(root, nonce, *, kind="case"):
    root = ordinary_path(root)
    if not isinstance(nonce, str) or not NONCE.fullmatch(nonce):
        raise ValueError("Invalid benchmark nonce")
    marker = read_json(root / MARKER)
    if (marker.get("format") != 1 or marker.get("purpose") != PURPOSE
            or marker.get("kind") != kind or marker.get("nonce") != nonce
            or ordinary_path(marker.get("root", "")) != root):
        raise ValueError("Benchmark ownership marker mismatch")
    if kind == "case":
        suite = owned_root(marker.get("suiteRoot", ""), nonce, kind="suite")
        inside(suite, root)
        if not NONCE.fullmatch(marker.get("caseId", "")):
            raise ValueError("Invalid benchmark case identity")
    return root


def write_json(root, path, value):
    path = inside(root, path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Existing data is not removed. Replacing a named report is permitted only
    # after its entire existing ancestry has been checked above.
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def zip_members(archive):
    members = archive.infolist()
    if not 1 <= len(members) <= 20000 or sum(i.file_size for i in members) > MAX_UNPACKED:
        raise ValueError("Embedded package exceeds benchmark extraction limits")
    paths, files = {}, set()
    for info in members:
        name = info.filename
        path = PurePosixPath(name.rstrip("/"))
        mode = info.external_attr >> 16
        if (name != info.orig_filename or "\\" in name or not name or name.casefold() == ".installed.json"
                or path.is_absolute() or str(path) != name.rstrip("/")
                or info.flag_bits & 1 or info.file_size > 256 * 1024 * 1024
                or stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR)):
            raise ValueError("Invalid embedded package member")
        if any(part in ("", ".", "..") or part.endswith((".", " "))
               or any(ord(c) < 32 or c in '<>:"|?*' for c in part)
               or DEVICE.fullmatch(part) for part in path.parts):
            raise ValueError("Unsafe Windows package path")
        key = str(path).casefold()
        if key in paths:
            raise ValueError("Duplicate embedded package member")
        paths[key] = (info, path)
        if not info.is_dir():
            files.add(key)
    for _info, path in paths.values():
        if any(str(parent).casefold() in files for parent in path.parents if str(parent) != "."):
            raise ValueError("Conflicting embedded package paths")
    return list(paths.values())


def extract_executable(executable, output, suite_root, nonce, *, expected_sha256=None):
    # This CLI command has its own process. Do not eagerly import this checkout's
    # packaging helper: build-candidate must import its selected checkout's copy.
    sys.path.insert(0, str(TOOLS))
    from windows_payload import inspect_payload

    suite = owned_root(suite_root, nonce, kind="suite")
    source = inside(suite, ordinary_path(executable, file=True))
    output = inside(suite, output)
    if output.exists():
        raise ValueError("Choose a fresh extraction directory")
    if not 0 < source.stat().st_size <= MAX_EXECUTABLE:
        raise ValueError("Unexpected executable size")
    data = source.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if expected_sha256 is not None and digest != expected_sha256:
        raise ValueError("Executable SHA-256 differs from the pinned baseline")
    payload = inspect_payload(data)  # Includes package SHA-256 and PE bounds.
    with zipfile.ZipFile(io.BytesIO(data[payload.start:payload.start + payload.size])) as archive:
        members = zip_members(archive)
        names = {str(path) for _info, path in members}
        required = {"runtime/python.exe", "runtime/python313._pth", "main.py", "launcher/version.py", "launcher/game.py"}
        if not required.issubset(names):
            raise ValueError("Embedded application is incomplete")
        output.mkdir(parents=True)
        receipt_entries = []
        for info, relative in members:
            target = inside(output, output.joinpath(*relative.parts))
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            member_digest = hashlib.sha256()
            with archive.open(info) as incoming, target.open("xb") as destination:
                copied = 0
                while chunk := incoming.read(1024 * 1024):
                    copied += len(chunk)
                    if copied > info.file_size:
                        raise ValueError("Package member grew during extraction")
                    member_digest.update(chunk)
                    destination.write(chunk)
                if copied != info.file_size:
                    raise ValueError("Truncated embedded package member")
            receipt_entries.append({"Name": str(relative), "Size": copied, "Hash": member_digest.hexdigest()})
    # The package's original bootstrap creates this same per-file receipt on
    # first launch. Here it is generated only for the separate diagnostic copy,
    # directly from bytes bound to the verified EXE and ZIP CRC/SHA-256.
    # Actual EXE startup cases still let the unmodified Go bootstrap do its work.
    receipt = {"Package": payload.digest.hex(), "Entries": receipt_entries,
               "BenchmarkDiagnosticExtraction": True, "SourceExecutableSHA256": digest}
    with (output / ".installed.json").open("x", encoding="utf-8") as stream:
        json.dump(receipt, stream, ensure_ascii=False, indent=2)
    result = {"app_dir": str(output), "python_exe": str(output / "runtime/python.exe"),
              "executable_sha256": digest, "payload_sha256": payload.digest.hex(),
              "members": len(members), "instrumented": False}
    write_json(suite, output.parent / (output.name + "-provenance.json"), result)
    return result


def seed_empty(app_dir, root, nonce):
    root = owned_root(root, nonce)
    app_dir = ordinary_path(app_dir)
    suite = owned_root(read_json(root / MARKER)["suiteRoot"], nonce, kind="suite")
    inside(suite, app_dir)
    data = inside(root, root / "data")
    local = inside(root, root / "local")
    if data == local / "BlockHarbor":
        raise ValueError("Benchmark data would activate the real Windows credential vault")
    if (data / "settings.sqlite3").exists():
        raise ValueError("A cold-start database must be fresh")
    for name in ("local", "roaming", "temp"):
        (root / name).mkdir(exist_ok=True)
    # These changes affect this short-lived helper process only.
    os.environ.update(LOCALAPPDATA=str(local), APPDATA=str(root / "roaming"),
                      TEMP=str(root / "temp"), TMP=str(root / "temp"), TMPDIR=str(root / "temp"))
    # Only preseed the settings table needed to disable external side effects.
    # The actual EXE still creates its other tables and default starter metadata
    # during the timed launch. No existing user's database is copied or opened.
    data.mkdir()
    connection = sqlite3.connect(data / "settings.sqlite3")
    try:
        with connection:
            connection.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            connection.executemany("INSERT INTO settings VALUES (?, ?)", {
                "autoUpdate": "0", "checkUpdatesOnStart": "0", "steamAutoStart": "0",
                "mode": "local", "nickname": "BHPerfTest", "memory": "4096", "starterPending": "1",
            }.items())
    finally:
        connection.close()
    return {"data_root": str(data), "local_root": str(local), "profiles": 0,
            "profile_kind": "fresh-safety-settings-only-default-starter-pending"}


def _baseline_pin():
    return read_json(Path(__file__).with_name("baseline-2.7.0.json"))


def seed_ui_cache(source_suite, root, suite_root, nonce):
    """Copy only game-cache inputs from an explicitly selected prior test suite.

    No application modules or old executables are run here. The first normal
    Play in the new case verifies these files and recreates its own receipts.
    """
    suite = owned_root(suite_root, nonce, kind="suite")
    root = owned_root(root, nonce)
    if ordinary_path(read_json(root / MARKER)["suiteRoot"]) != suite:
        raise ValueError("UI case belongs to a different benchmark suite")
    source_suite = ordinary_path(source_suite)
    source_nonce = read_json(source_suite / MARKER).get("nonce")
    source_suite = owned_root(source_suite, source_nonce, kind="suite")
    if source_suite.is_relative_to(suite) or suite.is_relative_to(source_suite):
        raise ValueError("Old and new benchmark suites must be separate directories")
    pinned = _baseline_pin()
    expected = pinned["executable"]["sha256"]
    old_lock = read_json(source_suite / "baseline-lock.json")
    if old_lock.get("executable", {}).get("sha256") != expected:
        raise ValueError("Reuse source does not identify the published baseline")
    executable = ordinary_path(source_suite / "variants" / "baseline" / "BlockHarbor.exe", file=True)
    if executable.stat().st_size != pinned["executable"]["size"]:
        raise ValueError("Reused baseline executable size differs from the pinned release")
    with executable.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest != expected:
        raise ValueError("Reused baseline executable SHA-256 differs from the pinned release")

    seed = owned_root(source_suite / "cases" / "baseline-cold-1", source_nonce)
    if ordinary_path(read_json(seed / MARKER)["suiteRoot"]) != source_suite:
        raise ValueError("Seed case belongs to another suite")
    sample = read_json(source_suite / "samples" / "baseline-cold-1.json")
    if (sample.get("schema") != 1 or sample.get("status") != "passed"
            or sample.get("scenario") != "cold" or sample.get("variant") != "baseline"
            or sample.get("repetition") != 1 or sample.get("measurement_kind") != "supplemental-backend"
            or sample.get("executable_sha256") != expected):
        raise ValueError("Reuse requires a successful baseline cold preparation")
    fixture = read_json(seed / "fixture.json")
    source = inside(seed, seed / "data" / "game-cache")
    if (fixture.get("minecraft") != "1.21.1" or fixture.get("neoforge") != "21.1.267"
            or ordinary_path(fixture.get("cachePath", "")) != source
            or ordinary_path(fixture.get("dataRoot", "")) != seed / "data"):
        raise ValueError("Reuse source is not the pinned isolated NeoForge fixture")
    if not source.is_dir():
        raise ValueError("Completed source cache is missing")
    destination = inside(root, root / "data" / "game-cache")
    if destination.exists():
        raise ValueError("UI cache destination must be fresh")
    planned, total, skipped, scanned = [], 0, 0, 0
    for current, directories, names in os.walk(source, followlinks=False):
        current = ordinary_path(current)
        scanned += len(directories) + len(names)
        if scanned > MAX_REUSED_CACHE_FILES:
            raise ValueError("Source cache exceeds the UI reuse entry limit")
        for name in tuple(directories):
            folder = ordinary_path(current / name)
            relative = folder.relative_to(source)
            folded = name.casefold()
            if (relative.parts[0].casefold() not in CACHE_DIRECTORIES or folded in CACHE_PROFILE_NAMES
                    or folded.startswith(CACHE_TEMP_PREFIXES)):
                directories.remove(name)
                skipped += 1
        for name in names:
            path = ordinary_path(current / name, file=True)
            relative = path.relative_to(source)
            folded, top = name.casefold(), relative.parts[0].casefold()
            if (top not in CACHE_DIRECTORIES
                    or folded in CACHE_STAMPS or folded in CACHE_PROFILE_NAMES
                    or folded.startswith(CACHE_TEMP_PREFIXES)
                    or folded.endswith(".part")
                    or (top == "installer-cache" and folded == "installer.json")):
                skipped += 1
                continue
            size = path.stat().st_size
            planned.append((path, relative, size))
            total += size
            if len(planned) > MAX_REUSED_CACHE_FILES or total > MAX_REUSED_CACHE_BYTES:
                raise ValueError("Source cache exceeds the UI reuse limit")
    if not planned:
        raise ValueError("Source cache contains no reusable dependency files")
    # Plan and validate all source paths first. Ordinary copies cannot mutate
    # the source through hardlinks, and no profile/settings/world tree is read.
    destination.mkdir(parents=True)
    for original, relative, expected_size in planned:
        ordinary_path(original, file=True)
        target = inside(destination, destination / relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        with original.open("rb") as incoming, target.open("xb") as outgoing:
            copied = 0
            while chunk := incoming.read(min(1024 * 1024, expected_size - copied + 1)):
                copied += len(chunk)
                if copied > expected_size:
                    raise ValueError("Source cache grew during copying; discard this test case")
                outgoing.write(chunk)
            if copied != expected_size:
                raise ValueError("Source cache changed during copying; discard this test case")
    result = {"mode": "copied-prior-baseline-cache-without-receipts", "source_case": "baseline-cold-1",
              "source_executable_sha256": expected, "copied_files": len(planned), "copied_bytes": total,
              "skipped_entries": skipped, "copied_before_measurement": True,
              "normal_play_revalidates": True, "completion_receipts_copied": False,
              "profiles_worlds_settings_copied": False, "empty_cache_preparation": False}
    write_json(root, root / "reports" / "cache-reuse.json", result)
    return result


def register_sample(sample, output, suite_root, nonce, *, variant, repetition, conditions, exe_hash, content_fingerprint=None):
    suite = owned_root(suite_root, nonce, kind="suite")
    source = inside(suite, sample)
    value = read_json(source)
    if (value.get("schema") != 1 or value.get("status") not in {"passed", "failed", "unavailable"}
            or not isinstance(value.get("metrics"), dict)):
        raise ValueError("Invalid benchmark sample protocol")
    if variant not in ("baseline", "candidate") or not 1 <= repetition <= 10:
        raise ValueError("Invalid sample variant/repetition")
    if not isinstance(exe_hash, str) or not re.fullmatch("[0-9a-f]{64}", exe_hash):
        raise ValueError("Invalid executable identity")
    hardware = read_json(inside(suite, conditions))
    fingerprint = content_fingerprint or value.get("content_fingerprint")
    if value.get("scenario") == "startup-cold":
        fingerprint = "fresh-profile-default-starter-pending"
    needs_identity = value.get("scenario") != "startup-cold"
    identity_available = isinstance(fingerprint, str) and re.fullmatch("[0-9a-f]{64}", fingerprint) is not None
    common = {
        "machine": hardware.get("comparison_conditions"),
        "scenario": value.get("scenario"), "kind": value.get("measurement_kind"),
        "method": value.get("method"), "confirmation": value.get("confirmation"),
        "reference_build": {"minecraft": "1.21.1", "loader": "neoforge", "loaderVersion": "21.1.267", "memoryMB": 4096},
        "content_fingerprint": fingerprint,
    }
    if common["machine"] is None or not all(common[k] for k in ("scenario", "kind", "method", "confirmation")):
        raise ValueError("Sample cannot be compared without explicit conditions/method")
    key = hashlib.sha256(json.dumps(common, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if needs_identity and not identity_available:
        # Keep a real timing observation, but never silently compare different
        # Java/library inputs as if their identities had been established.
        key = None
    value.update(variant=variant, repetition=repetition, comparison_key=key,
                 executable_sha256=exe_hash, conditions=common)
    write_json(suite, output, value)
    return {"sample": str(output), "status": value["status"], "comparison_key": key}


def build_candidate(source, output, cache, suite_root, nonce, go):
    """Use the existing builder with its sibling imports in isolated Python."""
    suite = owned_root(suite_root, nonce, kind="suite")
    source = ordinary_path(source)
    builder = ordinary_path(source / "tools" / "build_windows.py", file=True)
    output, cache = inside(suite, output), inside(suite, cache)
    compiler = ordinary_path(go, file=True)
    if output.exists():
        raise ValueError("Candidate output must be fresh")
    # Embeddable CPython's ._pth intentionally ignores the script directory.
    # Add only the explicitly selected checkout's tools path for this process.
    previous_path, previous_argv = list(sys.path), list(sys.argv)
    try:
        sys.path.insert(0, str(builder.parent))
        sys.argv = [str(builder), "--go", str(compiler), "--cache", str(cache), "--output", str(output)]
        runpy.run_path(str(builder), run_name="__main__")
    finally:
        sys.path[:] = previous_path
        sys.argv[:] = previous_argv
    return {"candidate_executable": str(output / "BlockHarbor.exe"), "published": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    extract = sub.add_parser("extract")
    extract.add_argument("--exe", type=Path, required=True)
    extract.add_argument("--output", type=Path, required=True)
    extract.add_argument("--suite-root", type=Path, required=True)
    extract.add_argument("--nonce", required=True)
    extract.add_argument("--expected-sha256")
    seed = sub.add_parser("seed-empty")
    seed.add_argument("--app-dir", type=Path, required=True)
    seed.add_argument("--root", type=Path, required=True)
    seed.add_argument("--nonce", required=True)
    reuse = sub.add_parser("seed-ui-cache")
    for key in ("source-suite", "root", "suite-root"):
        reuse.add_argument("--" + key, type=Path, required=True)
    reuse.add_argument("--nonce", required=True)
    register = sub.add_parser("register")
    for key in ("sample", "output", "suite-root", "conditions"):
        register.add_argument("--" + key, type=Path, required=True)
    register.add_argument("--nonce", required=True)
    register.add_argument("--variant", choices=("baseline", "candidate"), required=True)
    register.add_argument("--repetition", type=int, required=True)
    register.add_argument("--exe-hash", required=True)
    register.add_argument("--content-fingerprint")
    build = sub.add_parser("build-candidate")
    for key in ("source", "output", "cache", "suite-root", "go"):
        build.add_argument("--" + key, type=Path, required=True)
    build.add_argument("--nonce", required=True)
    args = parser.parse_args()
    if args.command == "extract":
        result = extract_executable(args.exe, args.output, args.suite_root, args.nonce,
                                    expected_sha256=args.expected_sha256)
    elif args.command == "seed-empty":
        result = seed_empty(args.app_dir, args.root, args.nonce)
    elif args.command == "seed-ui-cache":
        result = seed_ui_cache(args.source_suite, args.root, args.suite_root, args.nonce)
    elif args.command == "register":
        result = register_sample(args.sample, args.output, args.suite_root, args.nonce,
                                 variant=args.variant, repetition=args.repetition,
                                 conditions=args.conditions, exe_hash=args.exe_hash,
                                 content_fingerprint=args.content_fingerprint)
    else:
        result = build_candidate(args.source, args.output, args.cache, args.suite_root, args.nonce, args.go)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
