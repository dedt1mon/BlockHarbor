"""Native Windows crash-handoff acceptance using owned JVM/Python fixtures.

Six controlled parent-death boundaries verify the suspended native spawn and
the /2 ownership journal. Two real JVMs then outlive normal launcher helpers,
read private class/resource copies after the source cache is changed, and are
cleaned independently. This is not Minecraft, Steam, packaged UI close, or a
proof of every internal interruption within CreateProcessW. The observer never
inherits or duplicates the native handoff job. One separate observer-owned job
with ActiveProcessLimit=1 supplies the controlled nested-job rejection case.

Required Windows CI invocation:
    python -u tools/smoke_windows_handoff.py --output artifacts/windows-handoff/report.json
Unavailable Windows APIs/JDK or incomplete evidence fail; nothing is skipped.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import traceback


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import smoke_execution_revision as base

PROFILE = "c" * 32
PHASES = ("before-create", "created", "identified", "bound", "resumed", "released")
PROBE = ROOT / "tools/fixtures/windows_handoff/probe.py"
PROBE_ARGS = ("привет мир", 'quote"inside', "C:\\trailing\\", "", "символ🙂")
PROBE_ENV = "значение с пробелом 🙂"
REQUIRED_CHECKS = (
    "owned-fixtures-compiled", *("crash-" + phase for phase in PHASES),
    "legacy-pending-remains-conservative", "unknown-owner-remains-conservative",
    "native-unicode-stdio-and-exit259", "released-exit259-recovered",
    "two-normal-helpers-exited-two-jvms-retained", "nested-job-active-limit-rejected",
    "live-private-files-independent",
    "source-cache-replaced-before-read", "jvm-1-private-late-read", "jvm-1-independent-cleanup",
    "jvm-2-private-late-read", "jvm-2-independent-cleanup",
)


class ObservedProcess:
    """An exact fixture process handle; never a job or a later PID guess."""

    def __init__(self, pid, expected=None, *, set_quota=False):
        from ctypes import wintypes

        if type(pid) is not int or not 0 < pid < 2**32:
            raise ValueError("Fixture reported an invalid PID")
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        declarations = (
            ("OpenProcess", wintypes.HANDLE, [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]),
            ("CloseHandle", wintypes.BOOL, [wintypes.HANDLE]),
            ("GetProcessTimes", wintypes.BOOL, [wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)] * 4)]),
            ("GetExitCodeProcess", wintypes.BOOL, [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]),
            ("WaitForSingleObject", wintypes.DWORD, [wintypes.HANDLE, wintypes.DWORD]),
            ("TerminateProcess", wintypes.BOOL, [wintypes.HANDLE, wintypes.UINT]),
        )
        for name, result, args in declarations:
            method = getattr(self.kernel, name)
            method.restype, method.argtypes = result, args
        # Query + synchronize + terminate only this owned fixture on failure.
        self.handle = self.kernel.OpenProcess(0x1000 | 0x100000 | 1 | (0x100 if set_quota else 0), False, pid)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
            if not self.kernel.GetProcessTimes(self.handle, ctypes.byref(created), ctypes.byref(exited),
                                               ctypes.byref(kernel), ctypes.byref(user)):
                raise ctypes.WinError(ctypes.get_last_error())
            self.identity = {"pid": pid, "birth": str((created.dwHighDateTime << 32) | created.dwLowDateTime)}
            if expected is not None and self.identity != expected:
                raise ValueError("Fixture PID was reused before the observer acquired its handle")
        except BaseException:
            self.close()
            raise

    def poll(self):
        from ctypes import wintypes

        state = self.kernel.WaitForSingleObject(self.handle, 0)
        if state == 258:
            return None
        if state != 0:
            raise OSError("Unexpected fixture process wait result: " + str(state))
        code = wintypes.DWORD()
        if not self.kernel.GetExitCodeProcess(self.handle, ctypes.byref(code)):
            raise ctypes.WinError(ctypes.get_last_error())
        return int(code.value)

    def wait(self, timeout=20):
        base._wait(lambda: self.poll() is not None, "Fixture process did not signal exit", timeout=timeout)
        return self.poll()

    def terminate(self):
        if self.poll() is None and not self.kernel.TerminateProcess(self.handle, 1):
            raise ctypes.WinError(ctypes.get_last_error())
        self.wait(timeout=10)

    def close(self):
        if getattr(self, "handle", None):
            self.kernel.CloseHandle(self.handle)
            self.handle = None


def _helper_interpreter():
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    if not pythonw.is_file():
        raise RuntimeError("The Windows acceptance requires the installed pythonw.exe launcher host")
    return pythonw


def _root(path):
    (path / "instances" / PROFILE).mkdir(parents=True)
    return path


def _coordinator(root):
    from launcher import execution_lifecycle, sessions

    value = sessions.SessionCoordinator(root)
    value.supplemental_runs = lambda: execution_lifecycle.active_runs(root)
    return value


def _lease(coordinator, root):
    from launcher import execution_lifecycle

    run = coordinator.claim(PROFILE, concurrent=True)
    return run, execution_lifecycle.begin(root, profile_id=PROFILE, run_id=run,
                                          session=coordinator.session, owner=coordinator.owner,
                                          slot=coordinator.run_slot(run))


def _check_state(row, phase, identity):
    expected = "spawn-pending" if phase in PHASES[:3] else "bound"
    if (row.get("format") != "BlockHarborExecutionLease/2"
            or row.get("handoff") != "win32-suspended-job/1" or row.get("state") != expected):
        raise ValueError("Checkpoint journal does not match the native spawn boundary")
    if expected == "bound":
        if identity is None or row.get("process") != identity:
            raise ValueError("Bound checkpoint lost its exact process identity")
    elif row.get("process") is not None:
        raise ValueError("Pending checkpoint unexpectedly claims a process identity")


def _probe_command(control):
    return [sys.executable, "-I", str(PROBE), str(control), *PROBE_ARGS]


def _check_probe(control, stderr):
    result = base._json(control / "probe.json")
    if (result.get("arguments") != list(PROBE_ARGS) or result.get("environment") != PROBE_ENV
            or result.get("stdin") != "" or Path(result.get("cwd", "")).resolve() != control.resolve()):
        raise ValueError("Native spawn changed Unicode arguments, environment, cwd or DEVNULL stdin")
    if stderr.read_bytes() != "owned stderr: проверка\n".encode("utf-8"):
        raise ValueError("Native spawn did not preserve the exact redirected stderr bytes")
    helper_log = control / "helper.log"
    if helper_log.is_file() and b"owned stdout must go to DEVNULL" in helper_log.read_bytes():
        raise ValueError("Native spawn inherited launcher stdout instead of DEVNULL")


def _helper(spec_path):
    from launcher import execution_lifecycle, execution_revision, windows_spawn

    spec = base._json(spec_path)
    root, control = Path(spec["root"]), Path(spec["control"])
    coordinator = _coordinator(root)
    child = lease = None
    try:
        with coordinator.operation(wait=True):
            run, lease = _lease(coordinator, root)
            environment = dict(os.environ)
            environment["BH_HANDOFF_UNICODE"] = PROBE_ENV
            revision = None
            if spec.get("kind", "jvm") == "jvm":
                revision = execution_revision.prepare(lease.directory, Path(spec["cache"]),
                                                      base._builder(spec["java"], control),
                                                      runtime=base.RUNTIME, environment=environment)
                revision.verify()
                command = list(revision.command)
                cp = command[command.index("-cp") + 1].split(os.pathsep)
            else:
                (lease.directory / "owned-input.txt").write_bytes(b"fixture owned input")
                command, cp = _probe_command(control), []
            receipt = {"runId": run, "slot": coordinator.run_slot(run), "owner": coordinator.owner,
                       "directory": str(lease.directory), "classpath": cp,
                       "revisionId": revision.revision_id if revision is not None else None}
            base._write_json(control / "claim.json", receipt)

            def checkpoint(phase, process):
                if phase != spec.get("checkpoint"):
                    return
                # At "created" the production handoff has not obtained its
                # birth value yet. The fixture exports identity from that exact
                # already-owned handle solely to authenticate its observer;
                # it does not set Process.identity or publish the bound journal.
                observer_identity = None if process is None else (
                    process.identity or process._api.identity(process._handle, process.pid))
                base._write_json(control / "checkpoint.json", {
                    **receipt, "phase": phase, "pid": process.pid if process is not None else None,
                    "identity": getattr(process, "identity", None),
                    "observerIdentity": observer_identity,
                })
                base._wait(lambda: (control / "continue.gate").is_file(),
                           "Observer did not release the checkpoint", timeout=60)

            if spec.get("legacy"):
                lease.arm(revision)
                checkpoint("legacy-pending", None)
                raise RuntimeError("Legacy checkpoint should have been terminated by its observer")
            with (control / "jvm.log").open("wb") as stderr:
                with windows_spawn.prepare(command, cwd=control, env=environment, stderr=stderr,
                                           _checkpoint=checkpoint) as prepared:
                    lease.arm_suspended(revision)
                    attempts = []
                    if spec.get("expected_rejection"):
                        native_create = prepared._api.create_process

                        def count_create(*args, **kwargs):
                            attempts.append(True)
                            return native_create(*args, **kwargs)

                        prepared._api.create_process = count_create
                    rejection = None
                    try:
                        child = prepared.start(bind=lease.bind_suspended)
                    except windows_spawn.SpawnFailure as error:
                        if not spec.get("expected_rejection"):
                            raise
                        child = error.process
                        if not error.cleanup_safe or (child is not None and child.poll() is None):
                            raise RuntimeError("Nested-job rejection did not prove exact owned rollback") from error
                        rejection = {"nativeReturned": False, "cleanupSafe": True, "failureStage": error.stage}
                    if spec.get("expected_rejection"):
                        if child is not None:
                            code = child.wait(timeout=10)
                            if code == 0 or lease.attach(child) is not True:
                                raise RuntimeError("Nested-job rejected child did not supply exact exit proof")
                        else:
                            code = None
                        if len(attempts) != 1 or (control / "probe.json").exists():
                            raise RuntimeError("Nested-job rejection retried creation or executed the payload")
                        row = execution_lifecycle._read(lease.directory)
                        if (row["format"] != "BlockHarborExecutionLease/2"
                                or not (lease.directory / "owned-input.txt").is_file()):
                            raise RuntimeError("Nested-job failure changed protocol or lost retained inputs")
                        base._write_json(control / "rejected.json", {
                            **receipt, **(rejection or {"nativeReturned": True, "cleanupSafe": True}),
                            "createAttempts": len(attempts), "payloadExecuted": False,
                            "exactChildExitCode": code, "journalBeforeExit": row["state"],
                            "inputsRetainedUntilOwnerExit": True,
                        })
                        return
            if lease.attach(child) is not True:
                raise RuntimeError("Returned native process did not reach the durable running journal")
            coordinator.attach(run, child)
            ready = "ready.json" if revision is not None else "probe.json"
            base._wait(lambda: child.poll() is not None or (control / ready).is_file(),
                       "Owned child did not reach its waiting gate")
            if child.poll() is not None:
                raise RuntimeError("Owned child exited before the observer gate")
            base._write_json(control / "receipt.json", {**receipt, "process": child.identity})
        coordinator.close()
    except BaseException:
        if child is not None:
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
    path = control / "spec.json"
    base._write_json(path, spec)
    with (control / "helper.log").open("wb") as log:
        process = subprocess.Popen([str(_helper_interpreter()), "-B", "-X", "utf8",
                                    str(Path(__file__).resolve()), "--helper", str(path)],
                                   stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                   close_fds=True, creationflags=subprocess.CREATE_NO_WINDOW)
    helpers.append(process)
    return process


def _await_file(helper, path):
    base._wait(lambda: path.is_file() or helper.poll() is not None, "Helper did not reach " + path.name)
    if not path.is_file():
        log = path.parent / "helper.log"
        raise RuntimeError("Helper exited before " + path.name + ": " + log.read_text("utf-8", errors="replace")[-12000:])
    return base._json(path)


def _prune(root):
    from launcher import execution_lifecycle

    coordinator = _coordinator(root)
    try:
        with coordinator.operation(wait=True):
            return execution_lifecycle.prune(root)
    finally:
        coordinator.close()


def _crash(spec, helpers, controls, observed):
    from launcher import execution_lifecycle

    helper = _launch_helper(spec, helpers, controls)
    control = Path(spec["control"])
    checkpoint = _await_file(helper, control / "checkpoint.json")
    if checkpoint.get("phase") != spec["checkpoint"]:
        raise ValueError("Wrong controlled crash checkpoint")
    child = None
    if checkpoint["pid"] is not None:
        identity = checkpoint.get("observerIdentity")
        if not isinstance(identity, dict) or identity.get("pid") != checkpoint["pid"]:
            raise ValueError("Checkpoint lacks the owned-handle observer identity")
        child = ObservedProcess(checkpoint["pid"], identity)
        observed.append(child)
        if child.poll() is not None:
            raise ValueError("Fixture child exited before the observer killed the helper")
    row = execution_lifecycle._read(Path(checkpoint["directory"]))
    if spec.get("legacy"):
        if row["format"] != execution_lifecycle.FORMAT or row["state"] != "spawn-pending":
            raise ValueError("Legacy case did not retain the original lease format")
    else:
        _check_state(row, spec["checkpoint"], child.identity if child is not None else None)
    # Only Popen's exact helper handle is terminated. The observer never owns
    # a job handle which could mask last-handle-close behavior.
    helper.kill()
    helper.wait(timeout=10)
    if not base._ended(checkpoint["owner"]):
        raise ValueError("Actual Python spawner is still alive after its handle signaled")
    directory = Path(checkpoint["directory"])
    if spec.get("legacy"):
        if _prune(Path(spec["root"])) != 0 or not directory.is_dir():
            raise ValueError("A legacy ambiguous pending record was incorrectly recovered")
        return {"checkpoint": "legacy-pending", "journal": "retained", "ownerExited": True}
    if spec["checkpoint"] == "released":
        if child is None or child.poll() is not None:
            raise ValueError("Released child did not survive its Python launcher")
        if _prune(Path(spec["root"])) != 0 or not directory.is_dir():
            raise ValueError("Bound journal was deleted while its exact child was alive")
        if spec.get("kind", "jvm") == "jvm":
            base._wait(lambda: (control / "ready.json").is_file() or child.poll() is not None,
                       "Surviving JVM did not reach its delayed-read gate")
            (control / "read.gate").write_bytes(b"read\n")
            base._read_result(control, {**checkpoint, "process": child.identity})
        else:
            base._wait(lambda: (control / "probe.json").is_file() or child.poll() is not None,
                       "Surviving Unicode probe did not reach its gate")
            _check_probe(control, control / "jvm.log")
        (control / "exit.gate").write_bytes(b"exit\n")
        exit_code = child.wait()
        if spec.get("kind") == "probe" and exit_code != 259:
            raise ValueError("Owned probe did not return exit code 259")
        if spec.get("kind", "jvm") == "jvm" and exit_code != 0:
            raise ValueError("Surviving JVM ended unsuccessfully")
    elif child is not None:
        exit_code = child.wait()
    else:
        exit_code = None
    if _prune(Path(spec["root"])) != 1 or directory.exists():
        raise ValueError("Completed native handoff was not recovered independently")
    return {"checkpoint": spec["checkpoint"], "journalBeforeDeath": row["state"],
            "ownerExited": True, "process": child.identity if child is not None else None,
            "exactChildExitCode": exit_code, "jobHandleCopied": False,
            "survivedHelper": spec["checkpoint"] == "released", "revisionRemoved": True}


def _native_probe(root, control):
    from launcher import windows_spawn

    control.mkdir(parents=True)
    coordinator = _coordinator(root)
    child = None
    try:
        with coordinator.operation(wait=True):
            _run_id, lease = _lease(coordinator, root)
            environment = dict(os.environ)
            environment["BH_HANDOFF_UNICODE"] = PROBE_ENV
            with (control / "stderr.log").open("wb") as stderr:
                with windows_spawn.prepare(_probe_command(control), cwd=control,
                                           env=environment, stderr=stderr) as pending:
                    lease.arm_suspended()
                    child = pending.start(bind=lease.bind_suspended)
            base._wait(lambda: (control / "probe.json").is_file() or child.poll() is not None,
                       "Unicode probe did not reach its waiting gate")
            _check_probe(control, control / "stderr.log")
            try:
                child.wait(timeout=0.01)
            except subprocess.TimeoutExpired:
                pass
            else:
                raise ValueError("A running native process did not preserve wait timeout semantics")
            (control / "exit.gate").write_bytes(b"exit\n")
            if child.wait(timeout=20) != 259 or child.poll() != 259:
                raise ValueError("Native wait/poll mistook exit code 259 for a living process")
            if lease.attach(child) is not True or not lease.discard_finished():
                raise ValueError("Exact native exit proof did not permit owned cleanup")
            return {"exitCode": 259, "waitTimeout": "preserved", "unicodeArgs": len(PROBE_ARGS),
                    "unicodeEnvironment": True, "unicodeCwd": True, "stdin": "DEVNULL", "stderr": "exact-bytes"}
    finally:
        if child is not None:
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=10)
            child.close()
        coordinator.close()


def _nested_rejection(spec, helpers, controls, live):
    """Constrain only the paused helper; never duplicate its inner handoff job."""
    from launcher import windows_spawn

    helper = _launch_helper(spec, helpers, controls)
    control = Path(spec["control"])
    checkpoint = _await_file(helper, control / "checkpoint.json")
    if checkpoint["phase"] != "before-create" or checkpoint["pid"] is not None:
        raise ValueError("External job must be assigned before the native creation attempt")
    owner = ObservedProcess(helper.pid, checkpoint["owner"], set_quota=True)
    api = windows_spawn._Win32()
    job = None
    try:
        job = api.job()
        limits = windows_spawn._JobLimits()
        limits.basic.flags = 0x2000 | 0x8  # KILL_ON_JOB_CLOSE | ACTIVE_PROCESS.
        limits.basic.active_processes = 1
        if not api.kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            raise RuntimeError("Cannot configure the controlled external job") from api.error()
        assign = api.kernel.AssignProcessToJobObject
        assign.restype, assign.argtypes = ctypes.c_int32, [ctypes.c_void_p, ctypes.c_void_p]
        if not assign(job, owner.handle):
            raise RuntimeError("Runner rejected setup of the controlled external job") from api.error()
        (control / "continue.gate").write_bytes(b"attempt native child\n")
        result = _await_file(helper, control / "rejected.json")
        if helper.wait(timeout=15) != 0 or owner.poll() is None:
            raise ValueError("Constrained helper did not complete its owned rejection path")
        if (result.get("createAttempts") != 1 or result.get("payloadExecuted") is not False
                or result.get("cleanupSafe") is not True or (control / "probe.json").exists()):
            raise ValueError("Nested-job restriction was bypassed or left an uncertain child")
        directory = Path(result["directory"])
        if _prune(Path(spec["root"])) != 1 or directory.exists():
            raise ValueError("Stopped constrained helper did not release its owned revision")
        if any(process.poll() is not None or not Path(receipt["directory"]).is_dir() for receipt, process in live):
            raise ValueError("External job rejection affected an unrelated live JVM")
        return {"activeProcessLimit": 1, "createAttempts": 1, "payloadExecuted": False,
                "nativeReturned": result["nativeReturned"], "journalBeforeExit": result["journalBeforeExit"],
                "inputsRetainedUntilOwnerExit": True, "recoveredAfterOwnerExit": True,
                "otherLiveJvmsRetained": len(live), "handoffJobHandleCopied": False}
    finally:
        if helper.poll() is None:
            helper.kill()
            helper.wait(timeout=10)
        if job is not None:
            api.close(job)
        owner.close()


def _complete(report):
    names = [check.get("name") for check in report["checks"]]
    if (len(names) != len(set(names)) or set(names) != set(REQUIRED_CHECKS)
            or any(check.get("status") != "passed" for check in report["checks"])
            or len(report["runs"]) != 2 or len(report["crashes"]) != len(PHASES)):
        raise ValueError("Native acceptance evidence is incomplete or duplicated")
    if ([row.get("checkpoint") for row in report["crashes"]] != list(PHASES)
            or any(row.get("jobHandleCopied") is not False or row.get("revisionRemoved") is not True
                   for row in report["crashes"])
            or len({row.get("slot") for row in report["runs"]}) != 2
            or len({row.get("process", {}).get("pid") for row in report["runs"]}) != 2):
        raise ValueError("Native acceptance does not describe distinct owned processes and crash boundaries")


def verify(java, output):
    from launcher import execution_lifecycle, sessions

    report = {"schema": 1, "status": "failed", "platform": sys.platform,
              "sourceCommit": os.environ.get("GITHUB_SHA"), "checks": [], "runs": [], "crashes": [],
              "minecraftLaunched": False, "steamMultiplayerTested": False,
              "coverage": "Controlled Windows native spawn boundaries, real JVM late reads, exact handle exit, "
                          "persistent journal recovery and owned Unicode/259 probe. No packaged UI, Minecraft, "
                          "Steam, or claim of every interruption inside CreateProcessW."}
    helpers, controls, observed = [], [], []
    temporary = tempfile.TemporaryDirectory(prefix="bhh-")
    work = Path(temporary.name).resolve()
    phase = "platform"

    def passed(name, **evidence):
        report["checks"].append({"name": name, "status": "passed", **evidence})

    try:
        if sys.platform != "win32":
            raise RuntimeError("This mandatory native acceptance requires Windows")
        phase = "jdk"
        if not java:
            raise RuntimeError("A JDK with jdk.compiler is required")
        java = str(Path(java).resolve(strict=True))
        report["jdk"] = base._run([java, "-version"])
        report["helperHost"] = _helper_interpreter().name
        phase = "compile-fixtures"
        cache, client, payload, replacement = base._build_fixture(java, work)
        passed("owned-fixtures-compiled", realJvm=True, externalDownloads=0)

        for index, point in enumerate(PHASES):
            phase = "crash-" + point
            spec = {"root": str(_root(work / ("d" + str(index)))), "cache": str(cache), "java": java,
                    "control": str(work / ("c" + str(index))), "checkpoint": point}
            evidence = _crash(spec, helpers, controls, observed)
            report["crashes"].append(evidence)
            passed(phase, **evidence)

        phase = "legacy-pending-remains-conservative"
        root = _root(work / "legacy")
        spec = {"root": str(root), "cache": str(cache), "java": java,
                "control": str(work / "cl"), "legacy": True, "checkpoint": "legacy-pending"}
        legacy = _crash(spec, helpers, controls, observed)
        passed(phase, **legacy)
        # Deliberately malformed fixture, not a product-authored /2 state.
        phase = "unknown-owner-remains-conservative"
        directory = next((root / execution_lifecycle.DIRECTORY).iterdir())
        row = base._json(directory / execution_lifecycle.MARKER)
        row.update(format="BlockHarborExecutionLease/2", handoff="win32-suspended-job/1")
        row["owner"]["birth"] = "unknown"
        base._write_json(directory / execution_lifecycle.MARKER, row)
        if _prune(root) != 0 or not directory.is_dir():
            raise ValueError("Unknown process birth was treated as proof of exit")
        passed(phase, retained=True)

        phase = "native-unicode-stdio-and-exit259"
        passed(phase, **_native_probe(_root(work / "unicode"), work / "путь with space"))
        phase = "released-exit259-recovered"
        spec = {"root": str(_root(work / "exit259")), "kind": "probe",
                "control": str(work / "crash проверка"), "checkpoint": "released"}
        passed(phase, **_crash(spec, helpers, controls, observed))

        phase = "two-normal-helpers"
        root, receipts, normal_controls = _root(work / "normal"), [], []
        for index in range(2):
            control = work / ("normal-" + str(index))
            spec = {"root": str(root), "cache": str(cache), "java": java, "control": str(control)}
            helper = _launch_helper(spec, helpers, controls)
            receipt = _await_file(helper, control / "receipt.json")
            if helper.wait(timeout=15) != 0:
                raise ValueError("Normal Python launcher helper failed")
            child = ObservedProcess(receipt["process"]["pid"], receipt["process"])
            observed.append(child)
            if child.poll() is not None or not base._ended(receipt["owner"]):
                raise ValueError("Normal launcher exit did not preserve its JVM")
            if (control / "result.json").exists():
                raise ValueError("JVM performed its delayed read before source replacement")
            receipts.append((receipt, child))
            normal_controls.append(control)
        if len({row[0]["directory"] for row in receipts}) != 2 or len({row[0]["slot"] for row in receipts}) != 2:
            raise ValueError("Independent JVM launches shared a revision or slot")
        recovered = {row["runId"]: row for row in execution_lifecycle.active_runs(root)}
        if any(recovered.get(row["runId"], {}).get("process") != child.identity for row, child in receipts):
            raise ValueError("Reopened journal did not recover both exact running JVMs")
        passed("two-normal-helpers-exited-two-jvms-retained", helperHost=report["helperHost"], independentSlots=True)

        phase = "nested-job-active-limit-rejected"
        spec = {"root": str(_root(work / "nested")), "kind": "probe", "expected_rejection": True,
                "control": str(work / "nested-control"), "checkpoint": "before-create"}
        passed(phase, **_nested_rejection(spec, helpers, controls, receipts))

        phase = "independent-files"
        original, replaced, original_stat = base._digest(payload), base._digest(replacement), payload.stat()
        for index, (receipt, _child) in enumerate(receipts):
            for member, (source, copied) in enumerate(zip((client, payload), receipt["classpath"])):
                if os.path.samefile(source, copied) or base._digest(source) != base._digest(copied):
                    raise ValueError("Native launch shares or changes a source JAR")
                if index and os.path.samefile(receipts[0][0]["classpath"][member], copied):
                    raise ValueError("Two native launches share a mutable private JAR")
        if _prune(root) != 0:
            raise ValueError("Live native revisions were removed")
        passed("live-private-files-independent", physicalCopies=True)
        os.replace(replacement, payload)
        os.utime(payload, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
        if (base._digest(payload) != replaced or payload.stat().st_size != original_stat.st_size
                or payload.stat().st_mtime_ns != original_stat.st_mtime_ns):
            raise ValueError("Controlled source replacement failed")
        if any(base._digest(row["classpath"][1]) != original for row, _child in receipts):
            raise ValueError("Replacing the cache changed a native launch's private JAR")
        passed("source-cache-replaced-before-read", originalSha256=original, replacementSha256=replaced,
               sameSize=True, sameMtime=payload.stat().st_mtime_ns == original_stat.st_mtime_ns)
        for index, ((receipt, child), control) in enumerate(zip(receipts, normal_controls), 1):
            phase = "jvm-%d-private-late-read" % index
            (control / "read.gate").write_bytes(b"read\n")
            result = base._read_result(control, receipt)
            if child.poll() is not None or _prune(root) != 0:
                raise ValueError("Live JVM was not retained after its private read")
            passed(phase, **result)
            report["runs"].append({"process": child.identity, "revisionId": receipt["revisionId"],
                                   "slot": receipt["slot"], **result})
            phase = "jvm-%d-independent-cleanup" % index
            (control / "exit.gate").write_bytes(b"exit\n")
            if child.wait() != 0 or _prune(root) != 1 or Path(receipt["directory"]).exists():
                raise ValueError("Finished native JVM revision was not independently recovered")
            if index == 1 and (receipts[1][1].poll() is not None or not Path(receipts[1][0]["directory"]).is_dir()):
                raise ValueError("Finishing one JVM affected the other live revision")
            passed(phase, otherLiveRevisionRetained=index == 1)
        _complete(report)
        report["status"] = "passed"
    except BaseException as error:
        report["failure"] = {"phase": phase, "error": str(error), "traceback": traceback.format_exc()[-20000:]}
    finally:
        for control in controls:
            for name in ("continue.gate", "read.gate", "exit.gate"):
                try:
                    (control / name).write_bytes(b"cleanup\n")
                except OSError:
                    pass
        for helper in helpers:
            try:
                if helper.poll() is None:
                    helper.kill()
                    helper.wait(timeout=10)
            except (OSError, subprocess.TimeoutExpired) as error:
                report["cleanupError"], report["status"] = str(error), "failed"
        for child in observed:
            try:
                if child.poll() is None:
                    child.terminate()
                child.close()
            except (OSError, TimeoutError) as error:
                report["cleanupError"], report["status"] = str(error), "failed"
        report["logs"] = [{"control": control.name,
                           "helper": (control / "helper.log").read_text("utf-8", errors="replace")[-5000:]
                           if (control / "helper.log").exists() else "",
                           "child": (control / "jvm.log").read_text("utf-8", errors="replace")[-5000:]
                           if (control / "jvm.log").exists() else ""} for control in controls]
        sources = [Path(__file__).resolve(), PROBE, Path(base.__file__).resolve(),
                   *sorted(base.FIXTURES.rglob("*.java")), ROOT / "launcher/windows_spawn.py",
                   ROOT / "launcher/execution_lifecycle.py", ROOT / "launcher/execution_revision.py",
                   ROOT / "launcher/sessions.py"]
        report["sourceSha256"] = {path.relative_to(ROOT).as_posix(): base._digest(path) for path in sources if path.is_file()}
        try:
            temporary.cleanup()
        except OSError as error:
            report["cleanupError"], report["status"] = str(error), "failed"
        output = Path(output)
        output.parent.mkdir(parents=True, exist_ok=True)
        base._write_json(output, report)
    print(("PASS" if report["status"] == "passed" else "FAIL") + ": Windows suspended native handoff acceptance", flush=True)
    if report["status"] != "passed":
        print(json.dumps(report.get("failure", report.get("cleanupError")), ensure_ascii=False), flush=True)
    return report["status"] == "passed"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--java", default=shutil.which("java"))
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
