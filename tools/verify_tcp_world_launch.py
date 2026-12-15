"""Exercise the normal Vanilla command and retained-input preparation on this OS.

Official metadata, selected libraries, client and logging configuration are
downloaded and authenticated. No GameMain, Minecraft login, Steam or graphics
are run. Windows CI selects its actual official native artifacts; Linux is a
validation host. Platform recipe digests are expected inputs, not runtime proof.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from launcher import execution_lifecycle, execution_revision, game, sessions, tcp_world_launch as launch
from tools import build_tcp_world_agent as builder, verify_execution_datapack_consumer as download
from tools import verify_world_join_agent as shared

FORMAT = "BlockHarborTcpWorldLaunchVerification/1"
METADATA = {
    "url": "https://piston-meta.mojang.com/v1/packages/0614beae96a61922fc396c3f51a5f9b46895ba6c/1.21.1.json",
    "size": 38472, "sha1": "0614beae96a61922fc396c3f51a5f9b46895ba6c",
    "sha256": "71d831a29e8c8aeb7effb5b8bfb80b629f3069af2afbcda8cf25250d1ffcdcbd",
    "sha512": "3747618c96244518a524a39f2d87d836b8ccefa019a5cbc5c8a6fb31f35b4d150258baa7e7645b495727529b8cce1f43caca9642dbac575b789ac981d19c058b",
}
# Ordered path/kind/official-size/SHA-1 inventories derived from these exact
# metadata bytes for x64. The actual gate never mocks the running OS.
PLATFORMS = {
    "linux": {"sourceFiles": 58, "classpath": 57, "indexes": 25, "bytes": 88782627,
              "selectionSha256": "4a29675e283e214eca32dddfa49adc322084777a2b3314d1b2b4a264c6be7e72"},
    "win32": {"sourceFiles": 72, "classpath": 71, "indexes": 39, "bytes": 93577294,
              "selectionSha256": "3b327d5a04d33ff5a4b18bf0cf27bebe32bf0bf43e5692608e7605bc074f0fa4"},
}
SCOPE = {"command": "launcher.game._execution_command", "platformSelection": "actual-host-x64",
         "credentials": "controlled-placeholders-preserved", "minecraft": "NOT_RUN", "steam": "NOT_RUN",
         "graphics": "NOT_RUN", "javaProcess": "version-only", "worlds": "NOT_OPENED"}
PREPARATION = {"prepare": "passed", "verify": "passed", "leaseArm": "passed", "cleanup": "passed",
               "loggingConfig": "retained", "otherAgents": 0, "authentication": "unchanged"}


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _digest(value):
    return hashlib.sha256(execution_revision._canonical(value)).hexdigest()


def source_hashes(root=ROOT):
    root = Path(root)
    paths = {root / name for name in builder.source_hashes(root)}
    paths.update((root / "launcher").glob("*.py"))
    paths.update(root / name for name in ("requirements.txt", "tools/verify_tcp_world_launch.py",
                                         "tools/verify_execution_datapack_consumer.py", "launcher/tcp_world_agent.json"))
    _require(all(path.is_file() and not path.is_symlink() for path in paths), "Missing launch preparation source")
    return {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(paths)}


def _library():
    import minecraft_launcher_lib
    _require(importlib.metadata.version("minecraft-launcher-lib") == "8.0", "The normal command requires pinned launcher-lib 8.0")
    root = Path(minecraft_launcher_lib.__file__).resolve().parent
    files = sorted(root.glob("*.py"))
    _require(files and all(path.is_file() and not path.is_symlink() for path in files), "Unverifiable launcher-lib sources")
    return {"version": "8.0", "sourceSha256": {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in files}}


def _selection(rows):
    return _digest([{key: row[key] for key in ("path", "kind", "size", "sha1")} for row in rows])


def _inventory(value, selected, bundle):
    _require(type(value) is list and len(value) == len(selected) + 3, "Incomplete retained input inventory")
    expected = {}
    for index, row in enumerate(selected):
        name = "log.xml" if row["kind"] == "logging-config" else f"c/{index:04d}.jar"
        expected[name] = {"sourcePath": row["path"], "kind": row["kind"],
                          **{key: row[key] for key in ("size", "sha256", "sha512")}}
    expected[launch.METADATA] = {"sourcePath": launch.METADATA, "kind": "version-metadata",
                                **{key: METADATA[key] for key in ("size", "sha256", "sha512")}}
    expected[launch.AGENT] = {"sourcePath": launch.AGENT_SOURCE, "kind": "tcp-world-agent",
                             **{key: bundle[key] for key in ("size", "sha256", "sha512")}}
    _require(all(type(row) is dict and set(row) == {"path", "sourcePath", "kind", "size", "sha256", "sha512"} for row in value),
             "Unexpected retained input fields")
    _require([row["path"] for row in value] == sorted(expected.keys() | {launch.CONFIG}), "Retained path inventory differs")
    for row in value:
        if row["path"] == launch.CONFIG:
            _require(row["sourcePath"] == "generated/tcp-world.txt" and row["kind"] == "tcp-world-descriptor"
                     and type(row["size"]) is int and 0 < row["size"] <= launch.MAX_DESCRIPTOR
                     and type(row["sha256"]) is str and re.fullmatch(r"[a-f0-9]{64}", row["sha256"])
                     and type(row["sha512"]) is str and re.fullmatch(r"[a-f0-9]{128}", row["sha512"]),
                     "Invalid private descriptor evidence")
        else:
            _require({key: item for key, item in row.items() if key != "path"} == expected[row["path"]],
                     "Retained input does not match official bytes")


def validate_report(value, *, root=ROOT, expected_commit=None, require_windows=False):
    """Pure completed report reader; no downloads, process or game invocation."""
    shared._finite(value)
    keys = {"format", "schema", "status", "scope", "platform", "pythonVersion", "javaFeature", "sourceCommit",
            "sourceSha256", "observerSha256", "launcherLibrary", "metadata", "selection", "preparation", "retained"}
    _require(type(value) is dict and set(value) == keys and value["format"] == FORMAT and value["schema"] == 1
             and type(value["schema"]) is int and value["status"] == "passed" and value["scope"] == SCOPE,
             "Incomplete Vanilla launch evidence")
    host = value["platform"]
    _require(type(host) is dict and set(host) == {"os", "machine", "bits"} and type(host["os"]) is str and host["os"] in PLATFORMS
             and type(host["machine"]) is str and host["machine"].lower() in {"amd64", "x86_64"}
             and type(host["bits"]) is int and host["bits"] == 64 and (not require_windows or host["os"] == "win32"),
             "Unsupported or relabeled validation platform")
    _require(type(value["sourceCommit"]) is str and re.fullmatch(r"[a-f0-9]{40}", value["sourceCommit"])
             and (expected_commit is None or value["sourceCommit"] == expected_commit)
             and type(value["pythonVersion"]) is str and re.fullmatch(r"3\.[0-9]+\.[0-9]+", value["pythonVersion"])
             and type(value["javaFeature"]) is int and value["javaFeature"] == 21, "Invalid runtime/source provenance")
    bundle = builder.validate_bundle(root)
    _require(value["sourceSha256"] == source_hashes(root) and value["observerSha256"] == bundle["sha256"]
             and value["launcherLibrary"] == _library() and value["metadata"] == METADATA,
             "Launch evidence is not bound to the exact source and official metadata")
    selection, recipe = value["selection"], PLATFORMS[host["os"]]
    _require(type(selection) is dict and set(selection) == {"recipe", "inventory", "inventorySha256"}
             and selection["recipe"] == recipe and type(selection["inventory"]) is list
             and len(selection["inventory"]) == recipe["sourceFiles"], "Incomplete actual platform selection")
    rows = selection["inventory"]
    for row in rows:
        _require(type(row) is dict and set(row) == {"path", "kind", "size", "sha1", "sha256", "sha512", "indexed"}
                 and type(row["path"]) is str and row["path"] == PurePosixPath(row["path"]).as_posix()
                 and not PurePosixPath(row["path"]).is_absolute() and ".." not in PurePosixPath(row["path"]).parts
                 and "\\" not in row["path"] and type(row["size"]) is int and 0 < row["size"] <= 64 * 1024**2
                 and type(row["kind"]) is str and row["kind"] in {"client", "library", "logging-config"} and type(row["indexed"]) is bool
                 and all(type(row[key]) is str and re.fullmatch(r"[a-f0-9]{%d}" % length, row[key])
                         for key, length in (("sha1", 40), ("sha256", 64), ("sha512", 128))), "Invalid official artifact inventory")
        reviewed = launch.MOJANG_INDEXES.get(row["path"])
        _require(row["indexed"] == (reviewed is not None), "Unknown or omitted indexed artifact")
        if reviewed is not None:
            _require((row["sha1"], row["size"], row["sha256"]) == reviewed, "Official index exception changed bytes")
    _require(len({row["path"] for row in rows}) == len(rows) and _selection(rows) == recipe["selectionSha256"]
             and sum(row["indexed"] for row in rows) == recipe["indexes"]
             and sum(row["size"] for row in rows) == recipe["bytes"]
             and selection["inventorySha256"] == _digest(rows), "Actual native artifact selection changed")
    _require(rows[-2]["path"] == launch.CLIENT and rows[-2]["sha256"] == launch.CLIENT_SHA256
             and rows[-1]["path"] == "assets/log_configs/client-1.12.xml"
             and rows[-1]["sha256"] == "03e30ee5bd5c1fc723d1049e2e4e8b3ad4c4992514f3206fc4b54637488b83e4",
             "Wrong official client/log configuration")
    _require(value["preparation"] == PREPARATION and type(value["preparation"]["otherAgents"]) is int,
             "Normal preparation/arming was not completed")
    retained = value["retained"]
    _require(type(retained) is dict and set(retained) == {"fileCount", "byteCount", "inventory", "inventorySha256", "revisionId"}
             and type(retained["fileCount"]) is int and retained["fileCount"] == recipe["sourceFiles"] + 3
             and type(retained["byteCount"]) is int and type(retained["revisionId"]) is str
             and re.fullmatch(r"[a-f0-9]{64}", retained["revisionId"]), "Incomplete retained revision summary")
    _inventory(retained["inventory"], rows, bundle)
    _require(retained["inventorySha256"] == _digest(retained["inventory"])
             and retained["byteCount"] == sum(row["size"] for row in retained["inventory"]), "Retained revision digest/count changed")
    return value


def read_report(path, *, root=ROOT, expected_commit=None, require_windows=False):
    path = Path(path)
    _require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= 512 * 1024, "Invalid Vanilla launch report")
    return validate_report(json.loads(path.read_text("utf-8"), object_pairs_hook=shared._unique), root=root,
                           expected_commit=expected_commit, require_windows=require_windows)


def _prepare(java, cache, work):
    store, instance, natives = (work / name for name in ("s", "instance", "natives"))
    for path in (store, instance, natives):
        path.mkdir()
    lease = execution_lifecycle.begin(store, profile_id="a" * 32, run_id="b" * 32, session="c" * 24,
                                       owner=sessions.process_identity(os.getpid()))
    options = {"username": "ControlledPreparation", "uuid": "0" * 32, "token": "controlled-not-login",
               "gameDirectory": str(instance), "nativesDirectory": str(natives), "executablePath": str(java),
               "jvmArguments": ["-Xmx512M", "-Dstderr.encoding=UTF-8", "-Dsun.stderr.encoding=UTF-8"],
               "enableLoggingConfig": True, "launcherName": "BlockHarbor", "launcherVersion": game.VERSION}
    try:
        revision = launch.prepare(lease.directory, cache, lambda inputs: game._execution_command("1.21.1", cache, inputs, options),
                                  runtime=launch.RUNTIME, environment=dict(os.environ))
        revision.verify(); lease.arm(revision)
        summary = execution_lifecycle._read(lease.directory)
        _require(summary["state"] == "spawn-pending" and summary["process"] is None, "Unexpected process or missing lease arm")
        for argument, expected in (("--username", options["username"]), ("--uuid", options["uuid"]), ("--accessToken", options["token"]),
                                   ("--gameDir", str(instance)), ("--assetsDir", str(cache / "assets"))):
            _require(revision.command.count(argument) == 1 and revision.command[revision.command.index(argument) + 1] == expected,
                     "Normal game/authentication argument was changed")
        _require(sum(arg.startswith("-javaagent:") for arg in revision.command) == 1
                 and revision.manifest["logging"] == "log.xml" and revision.manifest["runtime"] == launch.RUNTIME
                 and options["token"].encode() not in revision._raw and options["username"].encode() not in revision._raw,
                 "Incorrect agent/logging/manifest privacy")
        rows = revision.manifest["files"]
        result = {"fileCount": len(rows), "byteCount": sum(row["size"] for row in rows), "inventory": rows,
                  "inventorySha256": _digest(rows), "revisionId": revision.revision_id}
        _require(summary["revision"] == {key: result[key] for key in ("revisionId", "fileCount", "byteCount")}, "Lease summary differs")
    finally:
        _require(lease.abort_before_spawn(), "Owned no-spawn revision cleanup failed")
    return result


def verify(java, output, artifact_cache):
    output = Path(output).resolve(); output.parent.mkdir(parents=True, exist_ok=True)
    report = {"format": FORMAT, "schema": 1, "status": "failed", "scope": SCOPE}
    try:
        host = {"os": sys.platform, "machine": platform.machine(), "bits": struct.calcsize("P") * 8}
        _require(host["os"] in PLATFORMS and host["bits"] == 64 and host["machine"].lower() in {"amd64", "x86_64"},
                 "Vanilla launch verification supports actual Windows/Linux x64 hosts")
        bundle = builder.validate_bundle(ROOT)
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, timeout=10).strip()
        java = Path(java).resolve()
        version = subprocess.run([str(java), "-version"], capture_output=True, text=True, timeout=15, check=True)
        _require(re.search(r'(?:java|openjdk) version "21(?:\.|\")', version.stdout + version.stderr), "Java 21 is required")
        report.update(platform=host, pythonVersion=platform.python_version(), javaFeature=21, sourceCommit=commit,
                      sourceSha256=source_hashes(), observerSha256=bundle["sha256"], launcherLibrary=_library(), metadata=METADATA)
        artifact_cache = Path(artifact_cache).resolve()
        metadata = download._download(METADATA, artifact_cache)
        raw = metadata.read_bytes(); document = json.loads(raw, object_pairs_hook=shared._unique)
        with tempfile.TemporaryDirectory(prefix="bh-vl-") as temporary:
            work = Path(temporary).resolve(); cache = work / "client"; cache.mkdir()
            rows = [(path.relative_to(cache).as_posix(), "library", dict(entry)) for path, entry in game._library_files(cache, document)]
            rows.append((launch.CLIENT, "client", {**document["downloads"]["client"], "sha256": launch.CLIENT_SHA256}))
            logging = document["logging"]["client"]["file"]
            rows.append(("assets/log_configs/" + logging["id"], "logging-config", dict(logging)))
            def retain(row):
                name, kind, entry = row
                source = download._download(entry, artifact_cache)
                destination = download._copy(source, cache / name)
                content = destination.read_bytes()
                indexed = False
                if kind in {"client", "library"}:
                    with zipfile.ZipFile(destination) as archive:
                        indexed = "META-INF/INDEX.LIST" in archive.namelist()
                return {"path": name, "kind": kind, "size": len(content), "indexed": indexed,
                        **{key: hashlib.new(key, content).hexdigest() for key in ("sha1", "sha256", "sha512")}}
            with ThreadPoolExecutor(max_workers=6) as pool:
                selected = list(pool.map(retain, rows))
            _require(_selection(selected) == PLATFORMS[host["os"]]["selectionSha256"], "Normal platform selection differs from the exact recipe")
            metadata_destination = cache / launch.METADATA
            metadata_destination.parent.mkdir(parents=True, exist_ok=True); metadata_destination.write_bytes(raw)
            report["selection"] = {"recipe": PLATFORMS[host["os"]], "inventory": selected, "inventorySha256": _digest(selected)}
            report["retained"] = _prepare(java, cache, work)
            report.update(preparation=PREPARATION, status="passed")
            validate_report(report)
    except Exception as error:
        report.update(status="failed", failure=type(error).__name__ + ": " + str(error))
        output.write_text(json.dumps(report, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        raise
    output.write_text(json.dumps(report, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    print("PASS: actual " + sys.platform + " Vanilla command, official native classpath, logging, retained verification and lease arm; GameMain/Steam NOT_RUN")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--java", default=shutil.which("java"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--artifact-cache", type=Path, default=ROOT / "artifacts/tcp-world-launch-inputs")
    args = parser.parse_args()
    if not args.java:
        parser.error("Java 21 is required")
    verify(args.java, args.output, args.artifact_cache)


if __name__ == "__main__":
    main()
