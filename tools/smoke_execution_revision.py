"""Exercise private Fabric classpaths with real JVMs after their launcher exits.

This uses owned, tiny Java fixtures rather than Minecraft, Fabric downloads or
Steam. It tests delayed class/resource reads, persistent process ownership and
cleanup. It does not claim that Java itself, native libraries, assets, mods,
worlds or the complete game environment are immutable.

The required CI invocation is:
    python -u tools/smoke_execution_revision.py --output artifacts/execution-revision/report.json
A JDK with jdk.compiler is required; a missing compiler is a failure, not a skip.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import traceback
import zipfile


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FIXTURES = ROOT / "tools" / "fixtures" / "execution_revision"
MAIN = "net.fabricmc.loader.impl.launch.knot.KnotClient"
ORIGINAL = "ORIGINAL-INPUTS"
REPLACED = "REPLACED-INPUTS"
RESOURCE = "blockharbor/acceptance/payload.txt"
RUNTIME = {"minecraft": "1.20.1", "loader": "fabric", "loaderVersion": "0.16.10",
           "installedId": "fabric-loader-0.16.10-1.20.1"}
PROFILE = "a" * 32


def _digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _json(path):
    data = Path(path).read_bytes()
    if len(data) > 1024 * 1024:
        raise ValueError("Fixture JSON exceeds its bound")
    return json.loads(data)


def _write_json(path, value):
    path = Path(path)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def _wait(predicate, label, *, timeout=20):
    deadline = time.monotonic() + timeout
    while True:
        value = predicate()
        if value:
            return value
        if time.monotonic() >= deadline:
            raise TimeoutError(label)
        time.sleep(0.05)


def _run(command, *, timeout=45):
    result = subprocess.run([str(value) for value in command], capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=timeout, check=False)
    if result.returncode:
        raise RuntimeError("Fixture command failed (exit %d):\n%s" % (
            result.returncode, (result.stdout + result.stderr)[-16000:]))
    return (result.stdout + result.stderr).strip()


def _compile(java, source, destination):
    destination.mkdir(parents=True)
    _run([java, "com.sun.tools.javac.Main", "-source", "8", "-target", "8", "-g:none",
          "-encoding", "UTF-8", "-Xlint:all,-options", "-Werror", "-d", destination, source])


def _jar(path, classes, *, marker=None):
    members = {file.relative_to(classes).as_posix(): file.read_bytes() for file in classes.rglob("*.class")}
    if not members:
        raise ValueError("Fixture compilation produced no executable classes")
    members["META-INF/MANIFEST.MF"] = b"Manifest-Version: 1.0\r\n\r\n"
    if marker is not None:
        members[RESOURCE] = (marker + "\n").encode("ascii")
    path.parent.mkdir(parents=True, exist_ok=True)
    # Stored members make the changed payload exactly the same length. This
    # proves that byte independence is not accidentally a size-only check.
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, data in sorted(members.items()):
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data)


def _build_fixture(java, work):
    cache = work / "cache"
    main_source = FIXTURES / "net/fabricmc/loader/impl/launch/knot/KnotClient.java"
    payload_source = FIXTURES / "blockharbor/acceptance/LatePayload.java"
    main_classes, original_classes, replaced_classes = (work / name for name in
                                                       ("main-classes", "original-classes", "replaced-classes"))
    _compile(java, main_source, main_classes)
    _compile(java, payload_source, original_classes)
    replaced_source = work / "replacement-source" / "LatePayload.java"
    replaced_source.parent.mkdir()
    text = payload_source.read_text("utf-8")
    if text.count('"' + ORIGINAL + '"') != 1:
        raise ValueError("Fixture payload marker is ambiguous")
    replaced_source.write_text(text.replace('"' + ORIGINAL + '"', '"' + REPLACED + '"'), encoding="utf-8")
    _compile(java, replaced_source, replaced_classes)
    client = cache / "versions" / "1.20.1" / "1.20.1.jar"
    payload = cache / "libraries" / "blockharbor" / "acceptance" / "1" / "acceptance-1.jar"
    replacement = work / "replacement.jar"
    _jar(client, main_classes)
    _jar(payload, original_classes, marker=ORIGINAL)
    _jar(replacement, replaced_classes, marker=REPLACED)
    if payload.stat().st_size != replacement.stat().st_size or _digest(payload) == _digest(replacement):
        raise ValueError("Replacement fixture must have changed bytes with the same length")
    base = {"id": "1.20.1", "mainClass": "net.minecraft.client.main.Main"}
    fabric = {"id": RUNTIME["installedId"], "inheritsFrom": "1.20.1", "jar": "1.20.1", "mainClass": MAIN,
              "libraries": [{"name": "blockharbor:acceptance:1"}]}
    _write_json(client.with_suffix(".json"), base)
    installed = cache / "versions" / RUNTIME["installedId"]
    installed.mkdir()
    _write_json(installed / (RUNTIME["installedId"] + ".json"), fabric)
    return cache, client, payload, replacement


def _builder(java, control):
    def command(frozen_cache):
        frozen_cache = Path(frozen_cache)
        metadata = _json(frozen_cache / "versions" / RUNTIME["installedId"] / (RUNTIME["installedId"] + ".json"))
        base = _json(frozen_cache / "versions" / metadata["inheritsFrom"] / (metadata["inheritsFrom"] + ".json"))
        if base["id"] != RUNTIME["minecraft"]:
            raise ValueError("Fixture base metadata changed unexpectedly")
        group, artifact, version = metadata["libraries"][0]["name"].split(":")
        client = frozen_cache / "versions" / metadata["jar"] / (metadata["jar"] + ".jar")
        payload = frozen_cache / "libraries" / group.replace(".", "/") / artifact / version / (artifact + "-" + version + ".jar")
        # Find the fixture main in the first JAR before any late payload lookup.
        return [str(java), "-cp", os.pathsep.join((str(client), str(payload))), metadata["mainClass"], str(control)]
    return command


def _helper(spec_path):
    from launcher import execution_lifecycle, execution_revision, sessions

    spec = _json(spec_path)
    root, control = Path(spec["root"]), Path(spec["control"])
    coordinator = sessions.SessionCoordinator(root)
    coordinator.supplemental_runs = lambda: execution_lifecycle.active_runs(root)
    lease = child = None
    try:
        with coordinator.operation(wait=True):
            run_id = coordinator.claim(PROFILE, concurrent=True)
            lease = execution_lifecycle.begin(root, profile_id=PROFILE, run_id=run_id,
                                              session=coordinator.session, owner=coordinator.owner,
                                              slot=coordinator.run_slot(run_id))
            environment = dict(os.environ)
            revision = execution_revision.prepare(lease.directory, Path(spec["cache"]),
                                                  _builder(spec["java"], control), runtime=RUNTIME,
                                                  environment=environment)
            revision.verify()
            manifest = revision.manifest
            command = list(revision.command)
            cp = command[command.index("-cp") + 1].split(os.pathsep)
            if len(cp) != 2:
                raise ValueError("Fixture command lost a classpath member")
            directory = Path(lease.directory).resolve(strict=True)
            for item in cp:
                Path(item).resolve(strict=True).relative_to(directory)
            source_classpath = ["versions/1.20.1/1.20.1.jar",
                                "libraries/blockharbor/acceptance/1/acceptance-1.jar"]
            selected = {row["sourcePath"]: row["path"] for row in manifest["files"]
                        if row["kind"] in {"client", "library"}}
            private_classpath = [selected[source] for source in source_classpath]
            if private_classpath != ["c/0000.jar", "c/0001.jar"] or manifest["classpath"] != private_classpath:
                raise ValueError("Manifest did not preserve the source order using compact private JAR paths")
            for actual, relative in zip(cp, private_classpath):
                if Path(actual).resolve(strict=True) != (directory / "inputs" / relative).resolve(strict=True):
                    raise ValueError("Actual JVM command does not match the retained manifest paths")
            if any(row["path"] != row["sourcePath"] for row in manifest["files"] if row["kind"] == "version-metadata"):
                raise ValueError("Frozen metadata lost its original version-relative path")
            lease.arm(revision)
            kwargs = {"cwd": control, "stdin": subprocess.DEVNULL, "stderr": subprocess.STDOUT,
                      "env": environment, "close_fds": True}
            if os.name == "nt":
                kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
            else:
                kwargs["start_new_session"] = True
            with (control / "jvm.log").open("wb") as output:
                child = subprocess.Popen(command, stdout=output, **kwargs)
            if lease.attach(child) is not True:
                raise RuntimeError("Execution revision did not durably attach the real JVM identity")
            coordinator.attach(run_id, child)
            identity = sessions.process_identity(child.pid)
            if not identity or identity.get("birth") in ("", "unknown"):
                raise RuntimeError("The JVM has no exact process birth identity")
            _wait(lambda: child.poll() is not None or (control / "ready.json").is_file(), "JVM did not reach the pre-read gate")
            if child.poll() is not None or _json(control / "ready.json") != {"state": "waiting-before-payload-read"}:
                raise RuntimeError("The JVM exited before the delayed read")
            _write_json(control / "receipt.json", {
                "runId": run_id, "profileId": PROFILE, "slot": coordinator.run_slot(run_id),
                "owner": coordinator.owner, "process": identity, "directory": str(directory),
                "revisionId": revision.revision_id, "classpath": cp,
                "privateClasspath": private_classpath, "sourceClasspath": source_classpath,
                "execution": {"status": "isolated", "scope": "classpath", "revisionId": revision.revision_id,
                              "fileCount": len(manifest["files"]),
                              "byteCount": sum(row["size"] for row in manifest["files"])},
            })
        # This is the ordinary launcher-close path. Its orphan session and the
        # execution journal must continue to protect the still-running JVM.
        coordinator.close()
    except BaseException:
        if child is not None and child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=10)
        if lease is not None and child is None:
            lease.abort_before_spawn()
        raise
    finally:
        coordinator.close()


def _exact_alive(identity):
    from launcher import sessions
    return sessions.process_identity(identity["pid"]) == identity


def _ended(identity):
    from launcher import sessions
    current = sessions.process_identity(identity["pid"])
    if current is not None and current.get("birth") == "unknown":
        raise RuntimeError("Process identity became unknown; completion cannot be confirmed")
    return current is None or current != identity


def _prune(coordinator, root):
    from launcher import execution_lifecycle
    with coordinator.operation(wait=True):
        execution_lifecycle.prune(root)


def _read_result(control, receipt):
    _wait(lambda: (control / "result.json").is_file() or _ended(receipt["process"]), "JVM did not complete the delayed read")
    result = _json(control / "result.json")
    cp = [Path(value).resolve(strict=True) for value in receipt["classpath"]]
    if (result.get("classValue") != ORIGINAL or result.get("resourceValue") != ORIGINAL + "\n"
            or result.get("resourceSha256") != hashlib.sha256((ORIGINAL + "\n").encode("ascii")).hexdigest()):
        raise ValueError("JVM read changed or unexpected class/resource bytes")
    if (Path(result["bootJar"]).resolve(strict=True) != cp[0]
            or Path(result["classJar"]).resolve(strict=True) != cp[1]
            or Path(result["resourceJar"]).resolve(strict=True) != cp[1]):
        raise ValueError("JVM read a class or resource outside its private classpath")
    return {"classValue": result["classValue"], "resourceSha256": result["resourceSha256"],
            "bootAndPayloadOrigins": "private-revision", "lateRead": "passed"}


def verify(java, output):
    from launcher import execution_lifecycle, sessions

    report = {"schema": 1, "status": "failed", "sourceCommit": os.environ.get("GITHUB_SHA"),
              "platform": sys.platform, "checks": [], "runs": [],
              "coverage": "Real JVM delayed class/resource reads from two private Fabric-shaped classpaths after "
                          "launcher helper exit; owned fixtures only. No Minecraft, Steam or complete runtime immutability."}
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    coordinator = None
    controls, receipts = [], []
    phase = "jdk"
    # Keep the fixture below ordinary Windows path limits as production does;
    # the real core preflight remains enabled in the mandatory Windows run.
    temporary = tempfile.TemporaryDirectory(prefix="bhx-")
    work = Path(temporary.name).resolve()

    def passed(name, **evidence):
        report["checks"].append({"name": name, "status": "passed", **evidence})

    try:
        if not java:
            raise RuntimeError("A JDK with jdk.compiler is required")
        java = str(Path(java).resolve(strict=True))
        report["jdk"] = _run([java, "-version"])
        phase = "compile-fixtures"
        cache, client, payload, replacement = _build_fixture(java, work)
        passed("owned-fixtures-compiled", targetBytecode=8, externalDownloads=0)
        root = work / "d"
        (root / "instances" / PROFILE).mkdir(parents=True)
        original_digest, replaced_digest = _digest(payload), _digest(replacement)
        original_stat = payload.stat()
        phase = "launcher-helpers"
        for index in range(2):
            control = work / ("control-" + str(index + 1))
            control.mkdir()
            controls.append(control)
            spec = control / "spec.json"
            _write_json(spec, {"root": str(root), "cache": str(cache), "control": str(control), "java": java})
            _run([sys.executable, Path(__file__).resolve(), "--helper", spec], timeout=45)
            receipt = _json(control / "receipt.json")
            receipts.append(receipt)
            if not _ended(receipt["owner"]) or not _exact_alive(receipt["process"]):
                raise ValueError("Launcher did not exit while its exact JVM remained alive")
            if (control / "result.json").exists():
                raise ValueError("Payload was read before the source cache replacement")
        coordinator = sessions.SessionCoordinator(root)
        coordinator.supplemental_runs = lambda: execution_lifecycle.active_runs(root)
        active = {row["runId"]: row for row in coordinator.active_runs()}
        for receipt in receipts:
            if active.get(receipt["runId"], {}).get("process") != receipt["process"]:
                raise ValueError("Reopened launcher did not recover the exact JVM identity")
            if active[receipt["runId"]].get("execution") != receipt["execution"]:
                raise ValueError("Reopened launcher did not recover the confirmed classpath scope")
        if len({row["directory"] for row in receipts}) != 2 or len({row["slot"] for row in receipts}) != 2:
            raise ValueError("Independent launches unexpectedly share a revision or workspace slot")
        passed("two-launchers-exited-two-jvms-retained", exactProcessBirths=True, independentSlots=True,
               recoveredExecutionScope="isolated-classpath")

        phase = "independent-files"
        for index, receipt in enumerate(receipts):
            for member, (source, copied) in enumerate(zip((client, payload), receipt["classpath"])):
                if os.path.samefile(source, copied) or _digest(source) != _digest(copied):
                    raise ValueError("Revision file is shared with the mutable cache or contains different bytes")
                if index and os.path.samefile(receipts[0]["classpath"][member], copied):
                    raise ValueError("Separate launches share a mutable classpath file")
        _prune(coordinator, root)
        if any(not Path(row["directory"]).is_dir() for row in receipts):
            raise ValueError("Cleanup deleted a live JVM's private classpath")
        passed("live-revisions-protected-after-launcher-exit", separatePhysicalCopies=True, compactClasspath=True)

        phase = "replace-source-cache"
        os.replace(replacement, payload)
        os.utime(payload, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
        if (_digest(payload) != replaced_digest or payload.stat().st_size != original_stat.st_size
                or payload.stat().st_mtime_ns != original_stat.st_mtime_ns):
            raise ValueError("Source cache replacement did not preserve the intended size and timestamp")
        for receipt in receipts:
            if _digest(receipt["classpath"][1]) != original_digest:
                raise ValueError("Replacing the source cache changed a private execution JAR")
        passed("source-cache-replaced-before-payload-read", originalSha256=original_digest,
               replacementSha256=replaced_digest, sameSize=True, sameMtime=True)

        for index, (control, receipt) in enumerate(zip(controls, receipts)):
            phase = "late-read-" + str(index + 1)
            if not _exact_alive(receipt["process"]):
                raise ValueError("The original JVM ended before the delayed read")
            (control / "read.gate").write_bytes(b"read\n")
            result = _read_result(control, receipt)
            _prune(coordinator, root)
            if not Path(receipt["directory"]).is_dir() or not _exact_alive(receipt["process"]):
                raise ValueError("Cleanup did not retain a JVM waiting after its late read")
            passed("jvm-%d-read-original-private-bytes" % (index + 1), **result)
            report["runs"].append({"runId": receipt["runId"], "slot": receipt["slot"],
                                   "revisionId": receipt["revisionId"], "process": receipt["process"],
                                   "privateClasspath": receipt["privateClasspath"],
                                   "sourceClasspath": receipt["sourceClasspath"], **result})
            phase = "exact-process-cleanup-" + str(index + 1)
            (control / "exit.gate").write_bytes(b"exit\n")
            _wait(lambda: _ended(receipt["process"]), "JVM identity did not finish")
            _prune(coordinator, root)
            if Path(receipt["directory"]).exists():
                raise ValueError("Finished JVM revision was not removed")
            if index == 0 and (not _exact_alive(receipts[1]["process"])
                               or not Path(receipts[1]["directory"]).is_dir()):
                raise ValueError("Cleaning one finished revision affected the other live JVM")
            passed("jvm-%d-cleaned-only-after-exact-identity-ended" % (index + 1), otherLiveRevisionRetained=index == 0)
        report["status"] = "passed"
    except BaseException as error:
        report["failure"] = {"phase": phase, "error": str(error), "traceback": traceback.format_exc()[-20000:]}
    finally:
        # Release only these owned fixtures. Unexpected native failures still
        # produce a failed report; cleanup does not turn them into a pass.
        for control in controls:
            for gate in ("read.gate", "exit.gate"):
                try:
                    (control / gate).write_bytes(b"cleanup\n")
                except OSError:
                    pass
        for receipt in receipts:
            try:
                _wait(lambda: _ended(receipt["process"]), "Fixture cleanup timed out", timeout=5)
            except (TimeoutError, RuntimeError):
                if _exact_alive(receipt["process"]):
                    try:
                        os.kill(receipt["process"]["pid"], signal.SIGTERM)
                        _wait(lambda: _ended(receipt["process"]), "Terminated fixture did not finish", timeout=5)
                    except OSError:
                        pass
                    except (TimeoutError, RuntimeError) as error:
                        report["cleanupError"] = str(error)
                        report["status"] = "failed"
        if coordinator is not None:
            coordinator.close()
        report["jvmLogs"] = [(control / "jvm.log").read_text("utf-8", errors="replace")[-8000:]
                             if (control / "jvm.log").exists() else "" for control in controls]
        sources = [Path(__file__).resolve(), *sorted(FIXTURES.rglob("*.java")),
                   ROOT / "launcher/execution_revision.py", ROOT / "launcher/execution_lifecycle.py"]
        report["sourceSha256"] = {path.relative_to(ROOT).as_posix(): _digest(path) for path in sources if path.is_file()}
        try:
            temporary.cleanup()
        except OSError as error:
            report["cleanupError"] = str(error)
            report["status"] = "failed"
        _write_json(output, report)
    print(("PASS" if report["status"] == "passed" else "FAIL") + ": execution revision real JVM acceptance", flush=True)
    if report["status"] != "passed":
        print(json.dumps(report.get("failure", report.get("cleanupError")), ensure_ascii=False), flush=True)
    return report["status"] == "passed"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--java", default=shutil.which("java"), help="A JDK java executable including jdk.compiler")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--helper", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.helper:
        _helper(args.helper)
        return
    if args.output is None:
        parser.error("--output is required")
    raise SystemExit(0 if verify(args.java, args.output) else 1)


if __name__ == "__main__":
    main()
