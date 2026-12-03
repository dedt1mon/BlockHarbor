"""Supplemental preparation measurements using an unchanged packaged runtime.

This is a diagnostic process, not the launcher's EXE or a Minecraft menu timer.
All interception is local to this process and is restored before it exits. Run
with the verified package's runtime/python.exe, -B, and an owned benchmark case.
"""

from __future__ import annotations

import argparse
import contextlib
import functools
import hashlib
import importlib
import io
import json
import lzma
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch
import zipfile

sys.dont_write_bytecode = True

MARKER = ".blockharbor-benchmark-root.json"
PURPOSE = "blockharbor-windows-performance"
MINECRAFT = "1.21.1"
NEOFORGE = "21.1.267"
INSTALLED = "neoforge-" + NEOFORGE
METHOD = "pinned-game-install-instrumented-v1"
HEX32 = re.compile(r"[0-9a-f]{32}\Z")
SCENARIOS = ("cold", "verified-inputs", "replay", "cancel-resume", "interruption-resume")
MAX_EVENTS = 100000
MAX_CACHE_FILES = 100000
MAX_CACHE_BYTES = 20 * 1024**3


def require(condition, message):
    if not condition:
        raise ValueError(message)


def plain_path(value, *, exists=False):
    path = Path(os.path.abspath(value))
    for item in (path, *path.parents):
        try:
            info = item.lstat()
        except FileNotFoundError:
            continue
        require(not stat.S_ISLNK(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400,
                "Benchmark paths must not contain symbolic links or reparse points")
    if exists:
        require(path.exists(), "Required benchmark path is missing")
    return path


def read_json(path, limit=32768):
    path = plain_path(path, exists=True)
    require(path.is_file() and path.stat().st_size <= limit, "Invalid benchmark JSON file")
    return json.loads(path.read_text(encoding="utf-8-sig"))


def owned_case(value, nonce):
    require(isinstance(nonce, str) and HEX32.fullmatch(nonce), "Invalid benchmark nonce")
    root = plain_path(value, exists=True)
    marker = read_json(root / MARKER)
    require(isinstance(marker, dict) and marker.get("format") == 1
            and marker.get("purpose") == PURPOSE and marker.get("kind") == "case"
            and marker.get("nonce") == nonce and HEX32.fullmatch(str(marker.get("caseId", "")))
            and marker.get("root") == str(root), "Case marker does not authorize this directory")
    suite = plain_path(marker.get("suiteRoot", ""), exists=True)
    require(root != suite and root.is_relative_to(suite), "Case is outside its benchmark suite")
    owner = read_json(suite / MARKER)
    require(isinstance(owner, dict) and owner.get("format") == 1
            and owner.get("purpose") == PURPOSE and owner.get("kind") == "suite"
            and owner.get("nonce") == nonce and owner.get("root") == str(suite),
            "Suite marker does not authorize this case")
    return root, suite


def inside(root, value):
    path = plain_path(value)
    require(path != root and path.is_relative_to(root), "Output is outside the owned case")
    require(path.name != MARKER, "Output must not replace an ownership marker")
    return path


def write_json(root, destination, data):
    path = inside(root, destination)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".writing")
    require(not temporary.exists(), "A benchmark output write is already in progress")
    with temporary.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    plain_path(path)
    os.replace(temporary, path)


def isolated_environment(root):
    env = dict(os.environ)
    for key, leaf in (("LOCALAPPDATA", "local"), ("APPDATA", "roaming"), ("TEMP", "tmp"), ("TMP", "tmp")):
        folder = inside(root, root / leaf)
        folder.mkdir(parents=True, exist_ok=True)
        env[key] = str(folder)
    for key in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "JAVA_HOME", "JDK_HOME", "VIRTUAL_ENV", "CONDA_PREFIX"):
        env.pop(key, None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def file_digest(path, algorithm="sha256"):
    digest = hashlib.new(algorithm)
    with Path(path).open("rb") as stream:
        while block := stream.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def verify_app_directory(value):
    """Read-only receipt verification; the outer runner binds this to its EXE."""
    app = plain_path(value, exists=True)
    receipt = read_json(app / ".installed.json", 8 * 1024**2)
    entries = receipt.get("Entries", []) if isinstance(receipt, dict) else []
    require(isinstance(entries, list) and 0 < len(entries) <= 30000, "Invalid packaged file receipt")
    names, total = set(), 0
    for row in entries:
        require(isinstance(row, dict), "Invalid packaged file entry")
        name = row.get("Name", "")
        require(isinstance(name, str), "Invalid packaged file name")
        parts = PurePosixPath(name).parts
        require(parts and not PurePosixPath(name).is_absolute() and ".." not in parts
                and "\\" not in name and ":" not in name and "\0" not in name
                and name.casefold() not in names, "Unsafe packaged file entry")
        names.add(name.casefold())
        size, digest = row.get("Size"), row.get("Hash")
        require(type(size) is int and 0 <= size <= 1024**3
                and isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest),
                "Invalid packaged checksum")
        total += size
        require(total <= 4 * 1024**3, "Packaged receipt exceeds the diagnostic bound")
        path = plain_path(app.joinpath(*parts), exists=True)
        require(path.is_relative_to(app) and path.is_file() and path.stat().st_size == size
                and file_digest(path) == digest, "Packaged file failed verification: " + name)
    require({"main.py", "launcher/game.py", "launcher/version.py", "runtime/python.exe"} <= names,
            "Packaged application is incomplete")
    return app, {"packageDigest": receipt.get("Package"), "receiptFiles": len(entries)}


def load_app(app):
    sys.path.insert(0, str(app))
    names = ("game", "preparation", "lifecycle", "build_archive", "store", "version", "modfiles")
    modules = {}
    for name in names:
        module = importlib.import_module("launcher." + name)
        require(Path(module.__file__).resolve().is_relative_to(app), "Imported application code from outside the package")
        modules[name] = module
    return SimpleNamespace(**modules)


def existing_fixture(root):
    record = read_json(root / "fixture.json")
    data = inside(root, root / "data")
    pid = record.get("profileId") if isinstance(record, dict) else None
    require(isinstance(pid, str) and HEX32.fullmatch(pid), "Invalid fixture profile identity")
    instance = inside(root, data / "instances" / pid)
    cache = inside(root, data / "game-cache")
    require(record.get("dataRoot") == str(data) and record.get("instancePath") == str(instance)
            and record.get("cachePath") == str(cache) and record.get("minecraft") == MINECRAFT
            and record.get("neoforge") == NEOFORGE, "Fixture paths or versions do not match this case")
    from urllib.parse import quote
    database = plain_path(data / "settings.sqlite3", exists=True)
    with contextlib.closing(sqlite3.connect("file:" + quote(database.as_posix(), safe="/:") + "?mode=ro", uri=True)) as connection:
        row = connection.execute("SELECT version,loader FROM profiles WHERE id=?", (pid,)).fetchone()
        require(row == (MINECRAFT, "neoforge"), "Fixture profile changed")
    stamp = read_json(instance / ".blockharbor-install.json")
    require(stamp.get("version") == MINECRAFT and stamp.get("loader") == "neoforge"
            and stamp.get("loader_version") == NEOFORGE, "Fixture loader pin changed")
    return record


def fixture(root, app):
    """Create only a pinned, local-profile build; no credentials or network."""
    data = inside(root, root / "data")
    require(data != Path(os.environ.get("LOCALAPPDATA", "")) / "BlockHarbor",
            "Custom fixture must not enable the installed user's WinCred vault")
    record_path = root / "fixture.json"
    if record_path.exists():
        record = existing_fixture(root)
        store = app.store.Store(data)
        return store, record
    require(not data.exists() or not any(data.iterdir()), "Refusing to seed nonempty application data")
    store = app.store.Store(data)
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w") as archive:
        archive.writestr(app.build_archive.MANIFEST, json.dumps({
            "format": "BlockHarbor", "formatVersion": 1, "name": "Benchmark NeoForge 1.21.1",
            "minecraft": MINECRAFT, "loader": "neoforge", "loaderVersion": NEOFORGE,
        }))
    raw.seek(0)
    profile = app.build_archive.import_build(store, raw)
    case = read_json(root / MARKER)
    store.set_many({"mode": "local", "nickname": "BHPerf" + case["caseId"][:10], "memory": "4096",
                    "steamAutoStart": "0", "autoUpdate": "0", "checkUpdatesOnStart": "0", "starterPending": "0"})
    record = {"dataRoot": str(data), "profileId": profile["id"], "cachePath": str(data / "game-cache"),
              "instancePath": str(store.folder(profile["id"])), "minecraft": MINECRAFT, "neoforge": NEOFORGE,
              "mode": "local", "memoryMb": 4096, "normalPlayCosmeticsPreserved": True}
    write_json(root, record_path, record)
    return store, record


def copy_seed_cache(root, seed, nonce):
    seed, suite = owned_case(seed, nonce)
    _, current_suite = owned_case(root, nonce)
    require(seed != root and suite == current_suite, "Seed must be a different case in the same owned suite")
    completed = read_json(seed / "install-phase.json", 64 * 1024**2)
    require(completed.get("status") == "passed" and completed.get("details", {}).get("installed") == INSTALLED,
            "Seed must come from a successfully completed cold preparation")
    source = plain_path(seed / "data" / "game-cache", exists=True)
    destination = inside(root, root / "data" / "game-cache")
    require(not destination.exists(), "Refusing to replace an existing destination cache")
    files, total = [], 0
    for directory, dirs, names in os.walk(source, followlinks=False):
        for name in dirs:
            plain_path(Path(directory) / name, exists=True)
        for name in names:
            path = plain_path(Path(directory) / name, exists=True)
            require(path.is_file(), "Seed cache contains a non-regular file")
            if name.startswith((".blockharbor-download-", ".blockharbor-java-")) or name.endswith(".part"):
                continue
            total += path.stat().st_size
            files.append(path)
            require(len(files) <= MAX_CACHE_FILES and total <= MAX_CACHE_BYTES, "Seed cache exceeds the diagnostic bound")
    for source_file in files:
        target = destination / source_file.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_file, target)
    return {"files": len(files), "bytes": total, "copiedBeforeMeasurement": True,
            "completedLoaderReceiptRecheckedAgainstNewCachePath": True}


def union_ms(spans, phase):
    intervals = sorted((row["start_ms"], row["end_ms"]) for row in spans if row["phase"] == phase)
    total, end = 0.0, None
    for start, finish in intervals:
        if end is None or start > end:
            total += finish - start
            end = finish
        elif finish > end:
            total += finish - end
            end = finish
    return round(total, 3)


class _OutputTap:
    def __init__(self, original, note):
        self.original, self.note = original, note

    def __getattr__(self, name):
        return getattr(self.original, name)

    def write(self, data):
        count = self.original.write(data)
        self.note(len(data) if count is None else count)
        return count


class PreparationTrace:
    """Transparent, process-local timing; no TLS, hash, or lifecycle bypass."""

    def __init__(self, app, cache, scope, *, fault=None, fault_after_bytes=8 * 1024**2):
        self.app, self.cache, self.scope = app, Path(cache), scope
        self.fault, self.fault_after_bytes = fault, fault_after_bytes
        self.lock, self.local = threading.RLock(), threading.local()
        self.started = time.perf_counter()
        self.spans, self.network, self.messages = [], [], []
        self.complete = {}
        self.body_bytes = 0
        self.fault_at = None
        self.completed_at_fault = {}
        self.coverage = set()

    def now(self):
        return (time.perf_counter() - self.started) * 1000

    def append(self, collection, row):
        with self.lock:
            require(len(collection) < MAX_EVENTS, "Diagnostic event limit reached")
            collection.append(row)

    @contextlib.contextmanager
    def span(self, name):
        started, ok = self.now(), False
        try:
            yield
            ok = True
        finally:
            self.append(self.spans, {"phase": name, "start_ms": round(started, 3),
                                    "end_ms": round(self.now(), 3), "ok": ok})

    def wrap(self, name, function):
        @functools.wraps(function)
        def timed(*args, **kwargs):
            with self.span(name):
                return function(*args, **kwargs)
        return timed

    def status(self, value):
        self.append(self.messages, {"at_ms": round(self.now(), 3), "message": str(value)[:500]})

    def relative(self, path):
        try:
            return Path(path).resolve().relative_to(self.cache.resolve()).as_posix()
        except (OSError, ValueError):
            return None

    def note(self, transfer, count):
        if not count:
            return
        fire = False
        with self.lock:
            self.body_bytes += count
            transfer["body_bytes"] += count
            if (self.fault and self.fault_at is None and transfer["target"]
                    and self.body_bytes >= self.fault_after_bytes and len(self.complete) >= 2):
                self.fault_at = self.now()
                self.completed_at_fault = dict(self.complete)
                fire = True
        if fire:
            if self.fault == "cancel":
                self.scope.cancel()
                raise self.app.lifecycle.OperationCancelled("Controlled benchmark cancellation")
            raise ConnectionError("Controlled benchmark transport interruption")

    def transport(self, original):
        @functools.wraps(original)
        def receive(url, output, *args, **kwargs):
            from urllib.parse import urlsplit
            parsed = urlsplit(url)
            row = {"host": parsed.hostname, "resource": parsed.path.rsplit("/", 1)[-1][:200],
                   "target": getattr(self.local, "target", None), "start_ms": round(self.now(), 3),
                   "body_bytes": 0, "ok": False, "requested_resume_from_bytes": 0}
            partial = isinstance(output, self.app.preparation._PartialDownload)
            if partial:
                # This is only the local offset offered to the transport. Its
                # normal response/validator checks may restart the file at 0.
                row["requested_resume_from_bytes"] = output.tell()
            previous = getattr(self.local, "transfer", None)
            self.local.transfer = row
            # Keep the real _PartialDownload object: its type controls Range,
            # ETag validation, representation resets and safe continuation.
            target = output if partial else _OutputTap(output, lambda n: self.note(row, n))
            try:
                with self.span("download"):
                    result = original(url, target, *args, **kwargs)
                row["ok"] = True
                return result
            finally:
                row["end_ms"] = round(self.now(), 3)
                self.append(self.network, row)
                self.local.transfer = previous
        return receive

    @contextlib.contextmanager
    def install(self):
        prep, game = self.app.preparation, self.app.game
        with contextlib.ExitStack() as stack:
            for name in ("_receive", "_receive_requests"):
                stack.enter_context(patch.object(prep, name, self.transport(getattr(prep, name))))
            self.coverage.add("download")
            original_write = prep._PartialDownload.write

            def partial_write(partial, data):
                count = original_write(partial, data)
                row = getattr(self.local, "transfer", None)
                if row is not None:
                    self.note(row, len(data) if count is None else count)
                return count

            stack.enter_context(patch.object(prep._PartialDownload, "write", partial_write))
            original_call = prep.Download.__call__

            def download(downloader, url, path, *args, **kwargs):
                previous = getattr(self.local, "target", None)
                target = self.relative(path)
                self.local.target = target
                try:
                    result = original_call(downloader, url, path, *args, **kwargs)
                    digest = kwargs.get("sha1", args[1] if len(args) > 1 else None)
                    if target and isinstance(digest, str) and re.fullmatch(r"[0-9a-fA-F]{40}", digest):
                        with self.lock:
                            self.complete[target] = {"sha1": digest.lower(), "size": Path(path).stat().st_size,
                                                     "verified_at_ms": round(self.now(), 3)}
                    return result
                finally:
                    self.local.target = previous

            stack.enter_context(patch.object(prep.Download, "__call__", download))
            neo = importlib.import_module("launcher.neoforge_install")
            bundled = importlib.import_module("launcher.bundled_loaders")
            for module, name in ((prep, "_valid"), (prep, "runtime_problem"),
                                 (game, "_verified_install_file"), (neo, "_verified")):
                stack.enter_context(patch.object(module, name, self.wrap("verification", getattr(module, name))))
            self.coverage.add("verification")
            stack.enter_context(patch.object(bundled, "_consume", self.wrap("bundled_copy_verify", bundled._consume)))
            self.coverage.add("bundled_copy_verify")
            stack.enter_context(patch.object(lzma.LZMAFile, "read", self.wrap("decompression", lzma.LZMAFile.read)))
            stack.enter_context(patch.object(zipfile.ZipFile, "_extract_member", self.wrap("extraction", zipfile.ZipFile._extract_member)))
            self.coverage.update(("decompression", "extraction"))
            library = importlib.import_module("minecraft_launcher_lib.install")
            runtime = importlib.import_module("minecraft_launcher_lib.runtime")
            provider = importlib.import_module("minecraft_launcher_lib.mod_loader._neoforge")
            helper = importlib.import_module("minecraft_launcher_lib._helper")
            modules = (library, runtime, provider, helper)
            functions = [(runtime, "install_jvm_runtime", "java_runtime"),
                         (library, "install_libraries", "libraries"),
                         (library, "install_assets", "assets"),
                         (runtime, "get_sha1_hash", "verification")]
            for owner, name, phase in functions:
                original = getattr(owner, name, None)
                if not callable(original):
                    continue
                replacement = self.wrap(phase, original)
                for module in modules:
                    for alias, value in list(vars(module).items()):
                        if value is original:
                            stack.enter_context(patch.object(module, alias, replacement))
                self.coverage.add(phase)
            loader_class = getattr(provider, "Neoforge", None)
            if loader_class is not None and callable(getattr(loader_class, "install", None)):
                stack.enter_context(patch.object(loader_class, "install", self.wrap("loader", loader_class.install)))
                self.coverage.add("loader")
            original_run = self.app.lifecycle.run

            def run(command, *args, **kwargs):
                phase = "java_process" if isinstance(command, (list, tuple)) and command and Path(str(command[0])).name.lower() in {"java", "java.exe"} else "process"
                with self.span(phase):
                    return original_run(command, *args, **kwargs)

            stack.enter_context(patch.object(self.app.lifecycle, "run", run))
            self.coverage.add("java_process")
            yield self

    def metrics(self, elapsed):
        result = {"preparation_ms": round(elapsed, 3), "download_body_bytes": self.body_bytes,
                  "wire_bytes": None, "fault_at_ms": round(self.fault_at, 3) if self.fault_at is not None else None}
        for phase in ("download", "verification", "bundled_copy_verify", "decompression", "extraction", "java_runtime", "libraries", "assets", "loader", "java_process"):
            result[phase + "_ms"] = union_ms(self.spans, phase) if phase in self.coverage else None
        result["java_installer_extraction_ms"] = None
        return result


def manifest(cache, entries):
    verified, missing = {}, []
    for relative, entry in entries.items():
        path = plain_path(Path(cache) / relative)
        if path.is_file() and path.stat().st_size == entry["size"] and file_digest(path, "sha1") == entry["sha1"]:
            verified[relative] = entry
        else:
            missing.append(relative)
    return {"verified": verified, "missing_or_changed": missing}


def reuse_check(before, cache, trace, *, since_ms=0):
    after = manifest(cache, before)
    redownloaded = sorted({row["target"] for row in trace.network
                          if row["target"] in before and row["body_bytes"] > 0 and row["start_ms"] >= since_ms})
    return {"eligible_files": len(before), "unchanged_files": len(after["verified"]),
            "missing_or_changed": after["missing_or_changed"], "redownloaded_completed_files": redownloaded,
            "passed": not after["missing_or_changed"] and not redownloaded,
            "coverage": "Previously completed files with an explicit trusted SHA-1 observed by this probe"}


def dependency_fingerprint(app, cache):
    """Bind comparisons to dependency identities, excluding local ctime/paths.

    Generated installer output ZIP timestamps are not input identities. Declared
    Minecraft/library digests plus normalized managed-Java SHA-1 records are.
    """
    cache = Path(cache)
    base = read_json(app.game._manifest_path(cache, MINECRAFT), 32 * 1024**2)
    resolved = app.game._launch_metadata(cache, INSTALLED)

    def stable(value):
        if isinstance(value, dict):
            return {key: stable(item) for key, item in sorted(value.items())
                    if key not in {"url", "time", "releaseTime"}}
        if isinstance(value, list):
            return [stable(item) for item in value]
        return value

    java = []
    runtime = cache / "runtime"
    if runtime.is_dir():
        for path in sorted(runtime.rglob("*")):
            if path.name != ".version" and path.suffix != ".sha1":
                continue
            path = plain_path(path, exists=True)
            require(path.is_file() and path.stat().st_size <= 8 * 1024**2, "Invalid managed-Java identity record")
            if path.name == ".version":
                java.append({"record": path.relative_to(runtime).as_posix(), "version": path.read_text("utf-8").strip()})
            else:
                hashes = []
                for line in path.read_text("utf-8").splitlines():
                    name, separator, digest = line.partition(" /#// ")
                    pieces = digest.split()
                    require(separator and len(pieces) == 2 and re.fullmatch(r"[0-9a-fA-F]{40}", pieces[0])
                            and pieces[1].isdigit(), "Invalid managed-Java identity checksum")
                    hashes.append([name.replace("\\", "/"), pieces[0].lower()])
                java.append({"record": path.relative_to(runtime).as_posix(), "files": sorted(hashes)})
    require(java, "No managed Java identity is available")
    identity = {"minecraft": MINECRAFT, "neoforge": NEOFORGE,
                "minecraftDownloads": stable(base.get("downloads", {})), "assetIndex": stable(base.get("assetIndex", {})),
                "javaVersion": stable(base.get("javaVersion", {})), "java": java,
                "libraries": stable(resolved.get("libraries", [])), "mainClass": resolved.get("mainClass")}
    raw = json.dumps(identity, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    return {"sha256": hashlib.sha256(raw).hexdigest(), "identity": identity,
            "basis": "Declared dependency hashes and normalized managed-Java hashes/version; excludes URLs, local paths, ctime and generated JAR timestamps"}


def inspect_installed_fixture(root, app):
    """Read the identity of a fixture already launched by the normal UI.

    Do not call _missing_install_file here: its Java validation can update a
    persistent verification index, altering the next measured launch. The
    launcher's unchanged checks run during real Play; this helper only reads
    the loader receipt, dependency identities and normal Play configuration.
    """
    record = existing_fixture(root)
    cache, instance = Path(record["cachePath"]), Path(record["instancePath"])
    require(app.game._completed_loader(cache, MINECRAFT, "neoforge", NEOFORGE, INSTALLED),
            "Prepared loader has no valid completion receipt")
    content = dependency_fingerprint(app, cache)
    mods, total = [], 0
    directory = plain_path(instance / "mods")
    if directory.exists():
        for path in sorted(directory.iterdir()):
            if path.suffix.lower() != ".jar":
                continue
            path = plain_path(path, exists=True)
            require(path.is_file(), "Active mod is not a regular file")
            total += path.stat().st_size
            require(len(mods) < 500 and total <= 4 * 1024**3, "Active mods exceed the inspection bound")
            mods.append({"file": path.name, "size": path.stat().st_size, "sha256": file_digest(path)})
    options = plain_path(instance / "options.txt")
    option_values = None
    if options.exists():
        require(options.is_file() and options.stat().st_size <= 1024**2, "Invalid test-game options")
        option_values = sorted(options.read_text("utf-8").splitlines())
    from urllib.parse import quote
    with contextlib.closing(sqlite3.connect("file:" + quote((root / "data" / "settings.sqlite3").as_posix(), safe="/:") + "?mode=ro", uri=True)) as connection:
        memory = dict(connection.execute("SELECT key,value FROM settings WHERE key IN (?,?)",
                                         ("memory", "performanceMemory:" + record["profileId"])))
    identity = {**content["identity"], "activeMods": mods, "gameOptions": option_values,
                "memory": memory.get("performanceMemory:" + record["profileId"], memory.get("memory", "auto"))}
    raw = json.dumps(identity, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    digest = hashlib.sha256(raw).hexdigest()
    return {"schema": 1, "scenario": "fingerprint-only", "status": "passed",
            "measurement_kind": "supplemental-backend", "method": "installed-fixture-content-inspection-v1",
            "confirmation": "automatic", "metrics": {}, "content_fingerprint": digest, "fixture": record,
            "details": {"dependencyFingerprint": digest, "identity": identity,
                        "network_requested": False, "game_launched": False,
                        "validation_indexes_updated": False,
                        "full_installation_validation": "Runs in normal Play; not repeated by this read-only inspection",
                        "basis": content["basis"] + "; additionally includes active mod bytes, test-game options and configured heap"}}


def stop_requested(root, nonce):
    request = root / "stop.request"
    if not os.path.lexists(request):
        return False
    value = read_json(request, 1024)
    return isinstance(value, dict) and value.get("nonce") == nonce


def phase_run(root, app, fixture_data, phase, fault_after_bytes, before=None, *, timeout_seconds=1800, nonce=None):
    cache, instance = Path(fixture_data["cachePath"]), Path(fixture_data["instancePath"])
    scope = app.lifecycle.CancellationScope()
    fault = "cancel" if phase == "cancel" else "interrupt" if phase == "interrupt" else None
    outcome, error, installed = "failed", None, None
    stopped, timed_out, finished = threading.Event(), threading.Event(), threading.Event()
    deadline = time.monotonic() + max(0, timeout_seconds)
    if timeout_seconds <= 0:
        timed_out.set()
        scope.cancel()
    elif nonce is not None and stop_requested(root, nonce):
        stopped.set()
        scope.cancel()

    def watch():
        while not finished.wait(0.1):
            try:
                requested = nonce is not None and stop_requested(root, nonce)
            except (OSError, ValueError):
                requested = True  # A malformed/reparse stop request fails closed.
            if requested or time.monotonic() >= deadline:
                (stopped if requested else timed_out).set()
                scope.cancel()
                return

    monitor = threading.Thread(target=watch, name="bh-benchmark-stop", daemon=True)
    trace = PreparationTrace(app, cache, scope, fault=fault, fault_after_bytes=fault_after_bytes)
    monitor.start()
    try:
        with app.lifecycle.bind(scope), trace.install():
            installed = app.game.install(MINECRAFT, "neoforge", cache, instance, trace.status)
        require(installed == INSTALLED, "Preparation selected a different loader")
        outcome = "complete"
    except app.lifecycle.OperationCancelled:
        outcome = "cancelled"
    except Exception as exc:
        error = type(exc).__name__ + ": " + str(exc)[:1000]
    finally:
        finished.set()
        monitor.join(timeout=2)
    # Preparation, fault offsets and every span share this trace's single T0.
    elapsed = trace.now()
    expected = outcome == ("cancelled" if phase == "cancel" else "complete")
    if fault and trace.fault_at is None:
        expected, error = False, "Controlled fault was not reached; do not report this as a recovery measurement"
    if stopped.is_set() or timed_out.is_set():
        expected, error = False, "Benchmark stop requested" if stopped.is_set() else "Benchmark preparation deadline reached"
    status = "passed" if expected else "failed"
    identity = None
    if outcome == "complete":
        try:
            require(app.game._missing_install_file(cache, MINECRAFT, INSTALLED) is None,
                    "Prepared cache has missing or invalid files")
            require(app.game._completed_loader(cache, MINECRAFT, "neoforge", NEOFORGE, INSTALLED),
                    "Prepared loader has no valid completion receipt")
            identity = dependency_fingerprint(app, cache)
            write_json(root, root / (phase + "-dependency-identity.json"), identity)
        except Exception as exc:
            status, error = "failed", type(exc).__name__ + ": " + str(exc)[:1000]
    complete = manifest(cache, trace.complete)
    write_json(root, root / (phase + "-completed.json"), complete)
    reuse = None
    if phase == "interrupt" and trace.fault_at is not None:
        reuse = reuse_check(trace.completed_at_fault, cache, trace, since_ms=trace.fault_at)
    elif before:
        reuse = reuse_check(before, cache, trace)
    if reuse and not reuse["passed"]:
        status, error = "failed", "A completed verified file was changed or downloaded again during recovery"
    metrics = trace.metrics(elapsed)
    if phase == "interrupt" and trace.fault_at is not None:
        metrics["recovery_ms"] = round(elapsed - trace.fault_at, 3)
    return {"schema": 1, "scenario": phase, "status": status, "measurement_kind": "supplemental-backend",
            "method": METHOD, "confirmation": "automatic", "metrics": metrics,
            "content_fingerprint": identity["sha256"] if identity else None,
            "fixture": fixture_data, "details": {"outcome": outcome, "error": error, "installed": installed,
              "fault": fault, "fault_triggered": trace.fault_at is not None, "reuse": reuse,
              "stop_requested": stopped.is_set(), "timed_out": timed_out.is_set(),
              "dependencyFingerprint": identity["sha256"] if identity else None,
              "completed_manifest": phase + "-completed.json", "verified_completed_count": len(complete["verified"]),
              "network_accounting": "Accepted decoded HTTP response-body bytes, including metadata and retry bodies; excludes TLS/HTTP headers and bytes rejected before a destination write",
              "resume_accounting": "requested_resume_from_bytes is the local partial length offered to transport validation, not a confirmed resumed offset; a full response or changed validator can restart from zero",
              "timing_accounting": "Preparation, fault offsets and intervals share one process-local monotonic T0. Per-category values merge overlapping worker intervals; nested categories are not additive.",
              "limits": ["Instrumented game.install diagnostic; not EXE, UI responsiveness, Play preflight, or Minecraft menu time",
                         "Native extraction and LZMA decompression are observed in Python; extraction inside the Java installer is included only in java_process_ms",
                         "Filesystem cache was not flushed; no claim of an empty OS page cache",
                         "No Microsoft credentials, Steam client, real profile, or user world is used"]},
            "spans": trace.spans, "network": trace.network, "messages": trace.messages}


def child(root, app_dir, nonce, phase, output, fault_after_bytes, timeout_seconds):
    command = [sys.executable, "-B", "-X", "utf8", str(Path(__file__).resolve()),
               "--app-dir", str(app_dir), "--root", str(root), "--nonce", nonce,
               "--scenario", "cold", "--worker-phase", phase, "--output", str(output),
               "--fault-after-bytes", str(fault_after_bytes), "--timeout-seconds", str(timeout_seconds)]
    # The child owns the cancellation scope and its Java subprocesses. Let it
    # close them itself; subprocess.run(timeout=...) would kill only Python.
    process = subprocess.Popen(command, cwd=root, env=isolated_environment(root))
    try:
        returncode = process.wait()
    except KeyboardInterrupt:
        write_json(root, root / "stop.request", {"nonce": nonce})
        returncode = process.wait()
    require(output.is_file(), "Preparation worker did not save its result")
    value = read_json(output, 64 * 1024**2)
    require(returncode == 0 and value.get("status") == "passed", "Preparation worker failed; inspect " + output.name)
    return value


def execute(args, root, app_dir):
    environment = isolated_environment(root)
    os.environ.clear()
    os.environ.update(environment)
    tempfile.tempdir = str(root / "tmp")
    app = load_app(app_dir)
    if args.fingerprint_only:
        return inspect_installed_fixture(root, app)
    store, fixture_data = fixture(root, app)
    del store
    if args.fixture_only:
        return {"schema": 1, "scenario": "fixture-only", "status": "passed",
                "measurement_kind": "supplemental-backend", "method": "pinned-fixture-offline-v1",
                "confirmation": "automatic", "metrics": {}, "fixture": fixture_data,
                "details": {"network_requested": False, "game_launched": False}}
    if args.worker_phase:
        before = None
        if args.worker_phase == "resume":
            before = read_json(root / "cancel-completed.json", 32 * 1024**2)["verified"]
        return phase_run(root, app, fixture_data, args.worker_phase, args.fault_after_bytes, before,
                         timeout_seconds=args.deadline - time.monotonic(), nonce=args.nonce)
    seed = None
    if args.scenario in {"verified-inputs", "replay"}:
        require(args.seed_root is not None, "This scenario requires --seed-root from a completed owned case")
        seed = copy_seed_cache(root, args.seed_root, args.nonce)
    elif args.seed_root is not None:
        raise ValueError("A cold/recovery scenario must not receive a populated seed cache")
    require(not Path(fixture_data["cachePath"]).exists() or args.scenario in {"verified-inputs", "replay"},
            "Cold/recovery cache already exists")
    phases = ["warmup", "replay"] if args.scenario == "replay" else ["cancel", "resume"] if args.scenario == "cancel-resume" else ["interrupt"] if args.scenario == "interruption-resume" else ["install"]
    results = []
    for phase in phases:
        remaining = args.deadline - time.monotonic()
        require(remaining > 0 and not stop_requested(root, args.nonce), "Benchmark stopped before the next preparation phase")
        results.append(child(root, app_dir, args.nonce, phase, root / (phase + "-phase.json"), args.fault_after_bytes, remaining))
    measured = results[-1]
    metrics = dict(measured["metrics"])
    if args.scenario == "cancel-resume":
        metrics["cancelled_attempt_ms"] = results[0]["metrics"]["preparation_ms"]
        metrics["total_including_cancel_ms"] = sum(row["metrics"]["preparation_ms"] for row in results)
        metrics["cancelled_attempt_body_bytes"] = results[0]["metrics"]["download_body_bytes"]
        metrics["total_including_cancel_body_bytes"] = sum(row["metrics"]["download_body_bytes"] for row in results)
    return {"schema": 1, "scenario": args.scenario, "status": "passed", "measurement_kind": "supplemental-backend",
            "method": METHOD, "confirmation": "automatic", "metrics": metrics, "fixture": fixture_data,
            "content_fingerprint": measured["content_fingerprint"],
            "details": {"seed": seed, "phases": [phase + "-phase.json" for phase in phases],
              "warmup_excluded": args.scenario == "replay", "complete_files_reuse": measured["details"].get("reuse"),
              "dependencyFingerprint": measured["details"].get("dependencyFingerprint"),
              "interruption_semantics": "One controlled ConnectionError after receiving part of a body, followed by the launcher's normal retry path; not a power-loss test" if args.scenario == "interruption-resume" else None,
              "cancellation_semantics": "CancellationScope cancellation during an active download, then resume in a fresh packaged-Python process" if args.scenario == "cancel-resume" else None,
              "normal_play_preflight_excluded": True, "limits": measured["details"]["limits"]}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app-dir", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--nonce", required=True)
    parser.add_argument("--scenario", choices=SCENARIOS, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seed-root", type=Path)
    inspection = parser.add_mutually_exclusive_group()
    inspection.add_argument("--fixture-only", action="store_true")
    inspection.add_argument("--fingerprint-only", action="store_true")
    parser.add_argument("--fault-after-bytes", type=int, default=8 * 1024**2)
    parser.add_argument("--timeout-seconds", type=float, default=1800)
    parser.add_argument("--worker-phase", choices=("install", "warmup", "replay", "cancel", "resume", "interrupt"), help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    require(0 < args.timeout_seconds <= 7200, "Timeout must be positive and no greater than two hours")
    args.deadline = time.monotonic() + args.timeout_seconds
    root, _ = owned_case(args.root, args.nonce)
    output = inside(root, args.output)
    require(1024 <= args.fault_after_bytes <= 512 * 1024**2, "Invalid controlled-fault byte threshold")
    report = {"schema": 1, "scenario": args.scenario, "status": "failed", "measurement_kind": "supplemental-backend",
              "method": METHOD, "confirmation": "none", "metrics": {}}
    try:
        if os.name != "nt":
            report.update(status="unavailable", details={"reason": "Windows packaged runtime required; no Windows speedup was measured"})
        else:
            app, receipt = verify_app_directory(args.app_dir)
            require(Path(sys.executable).resolve() == (app / "runtime" / "python.exe").resolve(),
                    "Run the probe with this package's runtime/python.exe")
            report = execute(args, root, app)
            report.setdefault("details", {})["packageVerification"] = receipt
    except Exception as exc:
        report.update(status="failed", details={"error": type(exc).__name__ + ": " + str(exc)[:1200]})
    write_json(root, output, report)
    print(json.dumps({"scenario": report["scenario"], "status": report["status"], "output": str(output)}, ensure_ascii=False), flush=True)
    return 0 if report["status"] == "passed" else 2 if report["status"] == "unavailable" else 1


if __name__ == "__main__":
    raise SystemExit(main())
