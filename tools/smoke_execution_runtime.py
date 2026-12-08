"""Verify full private managed Java images on native Windows with owned probes.

Two independent copies of the pinned Mojang Windows image execute the official
NeoForge BootstrapLauncher and an owned Consumer service. The actual process
image and java.home are checked independently. Both helpers exit normally;
source Java bytes are changed and then removed before delayed ZIP, private
truststore/TLS, timezone and headless font operations. Separate controlled
crashes prove conservative pre-binding runtime ownership and exact bound-child
cleanup. No observer duplicates the temporary handoff job.

This does not launch Minecraft or Steam, isolate Windows DLLs/system fonts, or
prove every interruption inside CreateProcessW. Missing capabilities or inputs
fail this mandatory Windows acceptance instead of being counted as skips.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import zipfile


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import smoke_execution_revision as base
from tools import smoke_neoforge_execution as neo
from tools import smoke_windows_handoff as native

FIXTURES = ROOT / "tools/fixtures/execution_runtime"
RUNTIME = dict(neo.RUNTIME)
PROFILE = "d" * 32
HANDOFF = "win32-suspended-runtime/1"
CRASH_PHASES = ("before-create", "created", "released")
ZIP_VALUE = "BlockHarbor private Java: позднее чтение\n"
REQUIRED_CHECKS = (
    "pinned-managed-image-verified", "owned-runtime-probe-compiled",
    "crash-before-create-pending-retained", "crash-created-image-pending-retained",
    "crash-released-bound-retained-until-exit", "two-normal-helpers-exited-jvms-retained",
    "two-private-images-independent", "two-private-process-images-observed",
    "source-image-changed-same-size-and-mtime", "source-image-removed-before-late-reads",
    "jvm-1-private-runtime-late-reads", "jvm-1-independent-cleanup",
    "jvm-2-private-runtime-late-reads", "jvm-2-independent-cleanup",
)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("Pinned Java input must not redirect to another URL")


def _verified_file(path, entry):
    path = Path(path)
    if path.stat().st_size != entry["size"]:
        raise ValueError("Pinned Java file has a different size: " + entry["path"])
    sha1 = hashlib.sha1(usedforsecurity=False)
    sha256 = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            sha1.update(block)
            sha256.update(block)
    if sha1.hexdigest() != entry["sha1"] or sha256.hexdigest() != entry["sha256"]:
        raise ValueError("Pinned Java file failed its reviewed hashes: " + entry["path"])


def _fetch(entry, artifact_cache):
    url = urlsplit(entry["url"])
    if (url.scheme != "https" or url.netloc != "piston-data.mojang.com"
            or url.query or url.fragment or not url.path.startswith("/v1/objects/")):
        raise ValueError("Unexpected origin in the pinned Java catalog")
    target = artifact_cache / entry["sha256"]
    if target.exists():
        _verified_file(target, entry)
        return target
    temporary = None
    try:
        request = Request(entry["url"], headers={"User-Agent": "BlockHarbor-owned-runtime-acceptance/1"})
        with build_opener(_NoRedirect()).open(request, timeout=45) as response:
            if response.status != 200 or response.url != entry["url"]:
                raise ValueError("Pinned Java download changed its origin")
            with tempfile.NamedTemporaryFile(dir=artifact_cache, prefix="runtime-", suffix=".part", delete=False) as out:
                temporary = Path(out.name)
                length = 0
                while block := response.read(1024 * 1024):
                    length += len(block)
                    if length > entry["size"]:
                        raise ValueError("Pinned Java download exceeded its declared size")
                    out.write(block)
        _verified_file(temporary, entry)
        os.replace(temporary, target)
        return target
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _managed_image(cache, artifact_cache, catalog):
    artifact_cache.mkdir(parents=True, exist_ok=True)
    # The download cache is keyed by complete reviewed SHA-256 bytes. Duplicate
    # license files need only one network request, but every image path is copied.
    entries = {entry["sha256"]: entry for entry in catalog["files"]}
    pool = ThreadPoolExecutor(max_workers=8)
    futures = [pool.submit(_fetch, entry, artifact_cache) for entry in entries.values()]
    try:
        for future in as_completed(futures):
            future.result()
    except BaseException:
        for future in futures:
            future.cancel()
        raise
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    image = cache / catalog["root"]
    image.mkdir(parents=True)
    for relative in catalog["directories"]:
        (image / relative).mkdir(parents=True, exist_ok=True)
    for entry in catalog["files"]:
        destination = image / entry["path"]
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(artifact_cache / entry["sha256"], destination)
        _verified_file(destination, entry)
    (image.parent / ".version").write_text(catalog["version"], encoding="utf-8")
    return image


def _builder(java, control, classpath):
    build = neo._builder(java, control, classpath)

    def command(inputs):
        result = build(inputs)
        result.insert(1, "-Djava.awt.headless=true")
        return result
    return command


def _root(path):
    (path / "instances" / PROFILE).mkdir(parents=True)
    return path


def _lease(coordinator, root):
    from launcher import execution_lifecycle

    run = coordinator.claim(PROFILE, concurrent=True)
    return run, execution_lifecycle.begin(root, profile_id=PROFILE, run_id=run,
        session=coordinator.session, owner=coordinator.owner, slot=coordinator.run_slot(run))


def _check_state(row, phase, identity):
    expected = "spawn-pending" if phase in CRASH_PHASES[:2] else "bound"
    if (row.get("format") != "BlockHarborExecutionLease/2" or row.get("handoff") != HANDOFF
            or row.get("state") != expected):
        raise ValueError("Runtime checkpoint has a different ownership protocol")
    if expected == "bound":
        if identity is None or row.get("process") != identity:
            raise ValueError("Bound runtime checkpoint lost the exact process identity")
    elif row.get("process") is not None:
        raise ValueError("Unbound runtime checkpoint unexpectedly claims a child")


def _private_files(receipt, catalog, *, verify_bytes=True):
    directory = Path(receipt["directory"]).resolve(strict=True)
    image = Path(receipt["javaHome"]).resolve(strict=True)
    inputs = directory / "inputs"
    if not image.is_relative_to(inputs):
        raise ValueError("Private Java image left its retained revision")
    executable = (image / catalog["executable"]).resolve(strict=True)
    if executable != Path(receipt["java"]).resolve(strict=True):
        raise ValueError("Selected private Java executable disagrees with its catalog")
    manifest = base._json(directory / "revision.json")
    rows = [row for row in manifest["files"] if row["kind"] == "java-runtime"]
    expected = {catalog["root"] + "/" + entry["path"]: entry for entry in catalog["files"]}
    if len(rows) != len(expected) or {row["sourcePath"] for row in rows} != set(expected):
        raise ValueError("Revision omitted or duplicated pinned runtime files")
    found = set()
    for path in image.rglob("*"):
        if path.is_symlink() or getattr(path.lstat(), "st_file_attributes", 0) & 0x400:
            raise ValueError("Private runtime image contains a redirected entry")
        found.add(path.relative_to(image).as_posix())
    if found != set(catalog["directories"]) | {entry["path"] for entry in catalog["files"]}:
        raise ValueError("Private runtime image has an unexpected complete inventory")
    paths = {}
    for row in rows:
        entry = expected[row["sourcePath"]]
        actual = (inputs / row["path"]).resolve(strict=True)
        if (actual != image / entry["path"] or row["size"] != entry["size"]
                or row["sha256"] != entry["sha256"] or actual.stat().st_nlink != 1):
            raise ValueError("Runtime manifest does not describe independent reviewed bytes")
        if verify_bytes:
            _verified_file(actual, entry)
        paths[entry["path"]] = actual
    return paths


def _helper(spec_path):
    from launcher import execution_java, execution_lifecycle, execution_revision, windows_spawn

    spec = base._json(spec_path)
    root, control = Path(spec["root"]), Path(spec["control"])
    coordinator = native._coordinator(root)
    child = lease = None
    try:
        with coordinator.operation(wait=True):
            run, lease = _lease(coordinator, root)
            environment = dict(os.environ)
            revision = execution_revision.prepare(lease.directory, Path(spec["cache"]),
                _builder(spec["java"], control, spec["classpath"]), runtime=RUNTIME,
                environment=environment, managed_java=True)
            if revision.runtime_image is not True:
                raise ValueError("Mandatory acceptance did not select a private runtime")
            revision.verify()
            command = list(revision.command)
            image = Path(command[0]).parent.parent
            receipt = {"runId": run, "slot": coordinator.run_slot(run), "owner": coordinator.owner,
                       "directory": str(lease.directory), "java": command[0], "javaHome": str(image),
                       "revisionId": revision.revision_id}
            _private_files(receipt, execution_java.catalog(), verify_bytes=False)
            base._write_json(control / "claim.json", receipt)

            def checkpoint(phase, process):
                if phase != spec.get("checkpoint"):
                    return
                observer_identity = None if process is None else (
                    process.identity or process._api.identity(process._handle, process.pid))
                base._write_json(control / "checkpoint.json", {
                    **receipt, "phase": phase, "pid": process.pid if process is not None else None,
                    "observerIdentity": observer_identity,
                })
                base._wait(lambda: (control / "continue.gate").is_file(),
                           "Runtime observer did not release the checkpoint", timeout=90)

            with (control / "jvm.log").open("wb") as stderr:
                with windows_spawn.prepare(command, cwd=control, env=environment, stderr=stderr,
                                           _checkpoint=checkpoint) as prepared:
                    lease.arm_suspended(revision, runtime_image=revision.runtime_image)
                    child = prepared.start(bind=lease.bind_suspended)
            if lease.attach(child) is not True:
                raise ValueError("Private runtime child did not reach the running journal")
            coordinator.attach(run, child)
            base._wait(lambda: (control / "ready.json").is_file() or child.poll() is not None,
                       "Private Java did not reach its pre-read gate", timeout=45)
            if child.poll() is not None:
                raise ValueError("Private Java exited before delayed runtime reads")
            base._write_json(control / "receipt.json", {**receipt, "process": child.identity})
        coordinator.close()
    except BaseException:
        if child is not None:
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=10)
            if lease is not None:
                lease.attach(child)
        raise
    finally:
        if child is not None:
            child.close()
        coordinator.close()


def _launch_helper(spec, helpers, controls):
    control = Path(spec["control"])
    control.mkdir(parents=True)
    controls.append(control)
    with zipfile.ZipFile(control / "late.zip", "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("runtime-payload.txt", ZIP_VALUE.encode("utf-8"))
    path = control / "spec.json"
    base._write_json(path, spec)
    with (control / "helper.log").open("wb") as log:
        helper = subprocess.Popen([str(native._helper_interpreter()), "-B", "-X", "utf8",
                                   str(Path(__file__).resolve()), "--helper", str(path)],
                                  stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                  close_fds=True, creationflags=subprocess.CREATE_NO_WINDOW)
    helpers.append(helper)
    return helper


def _await_file(helper, path):
    # A whole image is copied, fsynced and hashed before this file is written.
    # Its preparation intentionally has a larger bound than the tiny JAR smoke.
    base._wait(lambda: path.is_file() or helper.poll() is not None,
               "Runtime helper did not reach " + path.name, timeout=90)
    if not path.is_file():
        log = (path.parent / "helper.log").read_text("utf-8", errors="replace")[-12000:]
        raise RuntimeError("Runtime helper exited before " + path.name + ": " + log)
    return base._json(path)


def _image(process):
    from ctypes import wintypes

    query = process.kernel.QueryFullProcessImageNameW
    query.restype = wintypes.BOOL
    query.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    capacity = wintypes.DWORD(32768)
    buffer = ctypes.create_unicode_buffer(capacity.value)
    if not query(process.handle, 0, buffer, ctypes.byref(capacity)):
        raise ctypes.WinError(ctypes.get_last_error())
    return Path(buffer.value).resolve(strict=True)


def _ready(control, receipt, child):
    base._wait(lambda: (control / "ready.json").is_file() or child.poll() is not None,
               "Private runtime fixture did not reach its ready gate", timeout=45)
    ready = base._json(control / "ready.json")
    expected_home = Path(receipt["javaHome"]).resolve(strict=True)
    expected_java = Path(receipt["java"]).resolve(strict=True)
    if (ready.get("state") != "waiting-before-runtime-read"
            or Path(ready.get("javaHome", "")).resolve() != expected_home
            or Path(ready.get("processCommand", "")).resolve() != expected_java
            or _image(child) != expected_java or ready.get("architecture") not in {"amd64", "x86_64"}
            or ready.get("classLoader") != "MC-BOOTSTRAP" or ready.get("javaVersion") != "21.0.13.1"
            or child.poll() is not None):
        raise ValueError("Actual Windows image, java.home or official bootstrap differs from the private command")
    if (control / "result.json").exists():
        raise ValueError("Runtime fixture performed late reads before its gate")
    return ready


def _late_result(control, receipt, child, catalog):
    base._wait(lambda: (control / "result.json").is_file() or child.poll() is not None,
               "Private runtime failed its delayed resource operations", timeout=45)
    result = base._json(control / "result.json")
    entries = {entry["path"]: entry for entry in catalog["files"]}
    image = Path(receipt["javaHome"]).resolve(strict=True)
    if (Path(result.get("javaHome", "")).resolve() != image
            or Path(result.get("processCommand", "")).resolve() != Path(receipt["java"]).resolve()
            or result.get("zipValue") != ZIP_VALUE
            or result.get("zipSha256") != hashlib.sha256(ZIP_VALUE.encode("utf-8")).hexdigest()
            or Path(result.get("trustStorePath", "")).resolve() != image / "lib/security/cacerts"
            or result.get("trustStoreSha256") != entries["lib/security/cacerts"]["sha256"]
            or type(result.get("acceptedIssuers")) is not int or result["acceptedIssuers"] <= 0
            or result.get("tls13") is not True
            or Path(result.get("timezonePath", "")).resolve() != image / "lib/tzdb.dat"
            or result.get("timezoneSha256") != entries["lib/tzdb.dat"]["sha256"]
            or result.get("moscowOffsetSeconds") != 10800
            or result.get("headless") is not True
            or type(result.get("fontFamilies")) is not int or result["fontFamilies"] <= 0
            or type(result.get("renderedPixels")) is not int or result["renderedPixels"] <= 0
            or not isinstance(result.get("renderSha256"), str) or len(result["renderSha256"]) != 64
            or child.poll() is not None):
        raise ValueError("Late runtime evidence is incomplete or refers to another image")
    return result


def _crash(spec, catalog, helpers, controls, observed):
    from launcher import execution_lifecycle

    helper = _launch_helper(spec, helpers, controls)
    control = Path(spec["control"])
    checkpoint = _await_file(helper, control / "checkpoint.json")
    if checkpoint.get("phase") != spec["checkpoint"]:
        raise ValueError("Runtime helper stopped at the wrong boundary")
    child = None
    if checkpoint["pid"] is not None:
        identity = checkpoint.get("observerIdentity")
        if not isinstance(identity, dict) or identity.get("pid") != checkpoint["pid"]:
            raise ValueError("Runtime checkpoint omitted its exact observer identity")
        child = native.ObservedProcess(checkpoint["pid"], identity)
        observed.append(child)
        if child.poll() is not None or _image(child) != Path(checkpoint["java"]).resolve(strict=True):
            raise ValueError("Created runtime process did not use the private executable")
    directory = Path(checkpoint["directory"])
    row = execution_lifecycle._read(directory)
    _check_state(row, spec["checkpoint"], child.identity if child is not None else None)
    _private_files(checkpoint, catalog)
    helper.kill()
    helper.wait(timeout=10)
    if not base._ended(checkpoint["owner"]):
        raise ValueError("Runtime spawner did not finish after its exact handle signaled")
    if spec["checkpoint"] in CRASH_PHASES[:2]:
        code = child.wait() if child is not None else None
        if native._prune(Path(spec["root"])) != 0 or not directory.is_dir():
            raise ValueError("Ambiguous runtime pending was cleaned using owner exit alone")
        paths = _private_files(checkpoint, catalog)
        if execution_lifecycle._read(directory) != row:
            raise ValueError("Runtime pending proof was silently promoted after helper death")
        return {"checkpoint": spec["checkpoint"], "journalBeforeDeath": row["state"],
                "ownerExited": True, "process": child.identity if child is not None else None,
                "exactChildExitCode": code, "privateImageObserved": child is not None,
                "jobHandleCopied": False, "revisionRetained": True, "filesRetained": len(paths)}
    if child is None or child.poll() is not None:
        raise ValueError("Released private Java did not survive the helper")
    _ready(control, checkpoint, child)
    if native._prune(Path(spec["root"])) != 0 or not directory.is_dir():
        raise ValueError("Bound runtime was removed while its exact child remained alive")
    (control / "read.gate").write_bytes(b"read\n")
    _late_result(control, checkpoint, child, catalog)
    (control / "exit.gate").write_bytes(b"exit\n")
    code = child.wait()
    if code != 0 or native._prune(Path(spec["root"])) != 1 or directory.exists():
        raise ValueError("Bound runtime did not clean after exact child exit")
    return {"checkpoint": spec["checkpoint"], "journalBeforeDeath": row["state"],
            "ownerExited": True, "process": child.identity, "exactChildExitCode": code,
            "privateImageObserved": True, "jobHandleCopied": False, "survivedHelper": True,
            "retainedWhileAlive": True, "revisionRemoved": True}


def _exact_identity(value):
    """Accept an exact native Windows identity, never a PID-only placeholder."""
    return (isinstance(value, dict) and set(value) == {"pid", "birth"}
            and type(value["pid"]) is int and 0 < value["pid"] < 2**32
            and isinstance(value["birth"], str)
            and re.fullmatch(r"[1-9][0-9]{0,19}", value["birth"]) is not None
            and int(value["birth"]) < 2**64)


def _complete(report):
    if (report.get("platform") != "win32" or report.get("helperHost") != "pythonw.exe"
            or report.get("runtime") != RUNTIME or report.get("minecraftLaunched") is not False
            or report.get("steamMultiplayerTested") is not False):
        raise ValueError("Private-runtime acceptance has a different or incomplete native context")
    names = [row.get("name") for row in report["checks"]]
    if (len(names) != len(set(names)) or set(names) != set(REQUIRED_CHECKS)
            or any(row.get("status") != "passed" for row in report["checks"])
            or len(report["runs"]) != 2 or len(report["crashes"]) != len(CRASH_PHASES)):
        raise ValueError("Private-runtime acceptance evidence is incomplete or duplicated")
    if (any(not _exact_identity(row.get("process")) for row in report["runs"])
            or any(not _exact_identity(row.get("process")) for row in report["crashes"][1:])
            or report["crashes"][0].get("process") is not None):
        raise ValueError("Private-runtime acceptance is missing an exact process identity")
    image = report.get("javaImage", {})
    if (image.get("component") != "java-runtime-delta" or image.get("platform") != "windows-x64"
            or image.get("version") != "21.0.13.1-1" or image.get("fileCount") != 402
            or image.get("byteCount") != 100488844 or image.get("handoff") != HANDOFF
            or image.get("manifest", {}).get("sha256")
            != "35e132734be6c965cb43019e678bf634da142fdede8a1a6e06661c5171bcb7ea"
            or any(row.get("fileCount") != 402 or row.get("byteCount") != 100488844
                   for row in report["runs"])):
        raise ValueError("Private-runtime evidence describes an incomplete or different pinned image")
    if ([row.get("checkpoint") for row in report["crashes"]] != list(CRASH_PHASES)
            or any(row.get("jobHandleCopied") is not False for row in report["crashes"])
            or any(row.get("ownerExited") is not True for row in report["crashes"])
            or any(row.get("revisionRetained") is not True or row.get("filesRetained") != 402
                   or row.get("journalBeforeDeath") != "spawn-pending" for row in report["crashes"][:2])
            or report["crashes"][1].get("privateImageObserved") is not True
            or report["crashes"][2].get("revisionRemoved") is not True
            or report["crashes"][2].get("retainedWhileAlive") is not True
            or report["crashes"][2].get("survivedHelper") is not True
            or report["crashes"][2].get("journalBeforeDeath") != "bound"
            or report["crashes"][2].get("exactChildExitCode") != 0
            or len({row.get("slot") for row in report["runs"]}) != 2
            or len({row["process"]["pid"] for row in report["runs"]}) != 2
            or len({row.get("javaHome") for row in report["runs"]}) != 2
            or any(row.get("windowsImageConfirmed") is not True for row in report["runs"])):
        raise ValueError("Private-runtime acceptance lost distinct image or lifetime evidence")


def verify(java, output, artifact_cache):
    from launcher import execution_java, execution_lifecycle

    report = {"schema": 1, "status": "failed", "platform": sys.platform,
              "sourceCommit": os.environ.get("GITHUB_SHA"), "runtime": RUNTIME,
              "checks": [], "runs": [], "crashes": [], "minecraftLaunched": False,
              "steamMultiplayerTested": False,
              "coverage": "Pinned managed Java file image, exact private executable and java.home, "
                          "delayed ZIP/private truststore/TLS/timezone/headless font operations and controlled "
                          "runtime handoff ownership. No Minecraft, Steam, packaged game UI, system DLL/font "
                          "isolation, or claim of every interruption within CreateProcessW."}
    helpers, controls, observed = [], [], []
    temporary = tempfile.TemporaryDirectory(prefix="bhr-")
    work = Path(temporary.name).resolve()
    phase = "platform"

    def passed(name, **evidence):
        report["checks"].append({"name": name, "status": "passed", **evidence})

    try:
        if sys.platform != "win32":
            raise RuntimeError("This mandatory private-runtime acceptance requires Windows")
        phase = "jdk"
        if not java:
            raise RuntimeError("A JDK 21 compiler is required for the owned runtime probe")
        java = str(Path(java).resolve(strict=True))
        report["jdk"] = base._run([java, "-version"])
        report["helperHost"] = native._helper_interpreter().name
        phase = "compile-fixtures"
        upstream = neo._upstream(artifact_cache / "neoforge")
        fixture = neo._build_fixture(java, work, upstream)
        classes = work / "runtime-probe"
        neo._compile(java, FIXTURES, classes)
        neo._jar(fixture["cache"] / neo.BOOT, classes)
        passed("owned-runtime-probe-compiled", officialBootstrap=True, minecraftLaunched=False)
        phase = "pinned-runtime-download"
        catalog = execution_java.catalog()
        source_image = _managed_image(fixture["cache"], artifact_cache / "java", catalog)
        count, size = len(catalog["files"]), sum(row["size"] for row in catalog["files"])
        report["javaImage"] = {"component": catalog["component"], "platform": catalog["platform"],
                              "version": catalog["version"], "fileCount": count, "byteCount": size,
                              "manifest": catalog["manifest"], "handoff": HANDOFF}
        passed("pinned-managed-image-verified", files=count, bytes=size,
               uniqueObjects=len({row["sha256"] for row in catalog["files"]}))
        common = {"cache": str(fixture["cache"]), "java": str(source_image / catalog["executable"]),
                  "classpath": fixture["classpath"]}
        for index, point in enumerate(CRASH_PHASES):
            phase = "runtime-crash-" + point
            spec = {**common, "root": str(_root(work / ("d" + str(index)))),
                    "control": str(work / ("c" + str(index))), "checkpoint": point}
            evidence = _crash(spec, catalog, helpers, controls, observed)
            report["crashes"].append(evidence)
            passed(REQUIRED_CHECKS[2 + index], **evidence)

        phase = "two-private-runtime-launches"
        root, launches = _root(work / "n"), []
        for index in range(2):
            control = work / ("n" + str(index))
            helper = _launch_helper({**common, "root": str(root), "control": str(control)}, helpers, controls)
            receipt = _await_file(helper, control / "receipt.json")
            if helper.wait(timeout=20) != 0 or not base._ended(receipt["owner"]):
                raise ValueError("Normal runtime helper did not finish successfully")
            child = native.ObservedProcess(receipt["process"]["pid"], receipt["process"])
            observed.append(child)
            ready = _ready(control, receipt, child)
            launches.append((control, receipt, child, ready))
        if (len({row[1]["directory"] for row in launches}) != 2
                or len({row[1]["slot"] for row in launches}) != 2):
            raise ValueError("Two private runtimes shared a revision or slot")
        recovered = {row["runId"]: row for row in execution_lifecycle.active_runs(root)}
        if any(recovered.get(receipt["runId"], {}).get("process") != child.identity
               for _control, receipt, child, _ready_row in launches):
            raise ValueError("Reopened runtime journals lost their actual surviving JVMs")
        passed("two-normal-helpers-exited-jvms-retained", helperHost=report["helperHost"], independentSlots=True)
        maps = [_private_files(row[1], catalog) for row in launches]
        for relative in maps[0]:
            source = source_image / relative
            if (os.path.samefile(maps[0][relative], maps[1][relative])
                    or any(os.path.samefile(source, paths[relative]) for paths in maps)):
                raise ValueError("A private runtime file shares its writable source or another run")
        if native._prune(root) != 0:
            raise ValueError("Recovery removed a still-running private runtime")
        passed("two-private-images-independent", filesPerImage=count, bytesPerImage=size, hardlinks=False)
        passed("two-private-process-images-observed", queryFullProcessImageName=True, javaHome=True,
               distinctExecutables=len({str(_image(row[2])) for row in launches}))

        phase = "change-source-runtime"
        changed = source_image / "release"
        stat = changed.stat()
        original = changed.read_bytes()
        if not original:
            raise ValueError("Pinned runtime release metadata is empty")
        changed.write_bytes(bytes([original[0] ^ 1]) + original[1:])
        os.utime(changed, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        if (changed.stat().st_size != stat.st_size or changed.stat().st_mtime_ns != stat.st_mtime_ns
                or changed.read_bytes() == original):
            raise ValueError("Source mutation did not preserve size and mtime")
        for paths in maps:
            if paths["release"].read_bytes() != original:
                raise ValueError("Changing source runtime changed a private image")
        passed("source-image-changed-same-size-and-mtime", relativePath="release", sameSize=True, sameMtime=True)
        shutil.rmtree(source_image)
        if source_image.exists() or not (source_image.parent / ".version").is_file():
            raise ValueError("Owned source image removal changed the external version marker contract")
        for row in launches:
            _private_files(row[1], catalog)
            if row[2].poll() is not None or (row[0] / "result.json").exists():
                raise ValueError("Private JVM ended or read before source runtime removal")
        passed("source-image-removed-before-late-reads", files=count, externalVersionMarkerRetained=True)

        for index, (control, receipt, child, ready) in enumerate(launches):
            phase = "late-runtime-read-" + str(index + 1)
            (control / "read.gate").write_bytes(b"read\n")
            result = _late_result(control, receipt, child, catalog)
            if native._prune(root) != 0 or not Path(receipt["directory"]).is_dir():
                raise ValueError("Live private runtime was cleaned after its delayed reads")
            passed("jvm-%d-private-runtime-late-reads" % (index + 1), **result)
            report["runs"].append({"runId": receipt["runId"], "slot": receipt["slot"],
                                   "revisionId": receipt["revisionId"], "process": child.identity,
                                   "javaHome": receipt["javaHome"], "windowsImageConfirmed": True,
                                   "javaVersion": ready["javaVersion"], "runtimeVersion": ready["runtimeVersion"],
                                   "fileCount": count, "byteCount": size, **result})
            phase = "runtime-cleanup-" + str(index + 1)
            (control / "exit.gate").write_bytes(b"exit\n")
            if child.wait() != 0 or native._prune(root) != 1 or Path(receipt["directory"]).exists():
                raise ValueError("Private image did not clean after its exact JVM exit")
            if index == 0 and (launches[1][2].poll() is not None
                               or not Path(launches[1][1]["directory"]).is_dir()):
                raise ValueError("Cleaning one private image affected the other live JVM")
            passed("jvm-%d-independent-cleanup" % (index + 1), otherLiveRevisionRetained=index == 0)
        _complete(report)
        report["status"] = "passed"
    except BaseException as error:
        report["failure"] = {"phase": phase, "error": str(error), "traceback": traceback.format_exc()[-20000:]}
    finally:
        for control in controls:
            for gate in ("read.gate", "exit.gate", "continue.gate"):
                try:
                    (control / gate).write_bytes(b"cleanup\n")
                except OSError:
                    pass
        for helper in helpers:
            try:
                if helper.poll() is None:
                    helper.kill()
                helper.wait(timeout=10)
            except (OSError, subprocess.TimeoutExpired) as error:
                report["cleanupError"] = str(error)
                report["status"] = "failed"
        for child in observed:
            try:
                if child.poll() is None:
                    child.terminate()
                child.wait(timeout=10)
            except (OSError, TimeoutError) as error:
                report["cleanupError"] = str(error)
                report["status"] = "failed"
            finally:
                child.close()
        report["jvmLogs"] = [(control / "jvm.log").read_text("utf-8", errors="replace")[-10000:]
                             if (control / "jvm.log").is_file() else "" for control in controls]
        sources = [Path(__file__).resolve(), *sorted(FIXTURES.rglob("*.java")),
                   ROOT / "tools/smoke_execution_revision.py", ROOT / "tools/smoke_neoforge_execution.py",
                   ROOT / "tools/smoke_windows_handoff.py", *sorted(neo.FIXTURES.rglob("*.java")),
                   *(ROOT / "launcher" / name for name in (
                       "execution_java.py", "execution_java_windows.json", "execution_revision.py",
                       "execution_neoforge.py", "execution_neoforge_indexes.py", "execution_lifecycle.py",
                       "windows_spawn.py", "sessions.py", "game.py", "neoforge_bundle.json"))]
        report["sourceSha256"] = {path.relative_to(ROOT).as_posix(): base._digest(path)
                                  for path in sources if path.is_file()}
        try:
            # This is the acceptance's own temporary tree, after its exact child
            # handles were stopped. Product prune deliberately retains ambiguous
            # runtime pending records; the fixture does not promote that to GC.
            temporary.cleanup()
        except OSError as error:
            report["cleanupError"] = str(error)
            report["status"] = "failed"
        output.parent.mkdir(parents=True, exist_ok=True)
        base._write_json(output, report)
    print(("PASS" if report["status"] == "passed" else "FAIL") + ": private managed Java Windows acceptance", flush=True)
    if report["status"] != "passed":
        print(json.dumps(report.get("failure", report.get("cleanupError")), ensure_ascii=False), flush=True)
    return report["status"] == "passed"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--java", default=shutil.which("java"), help="JDK 21 compiler host")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--artifact-cache", type=Path, default=ROOT / "artifacts/execution-runtime-inputs")
    parser.add_argument("--helper", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.helper:
        _helper(args.helper)
        return
    if args.output is None:
        parser.error("--output is required")
    raise SystemExit(0 if verify(args.java, args.output, args.artifact_cache) else 1)


if __name__ == "__main__":
    main()
