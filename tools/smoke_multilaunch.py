"""Offline integration smoke for independent windows of the same logical build.

Run with the launcher interpreter, including its extracted release runtime:
  python tools/smoke_multilaunch.py --root C:/AI/BlockHarbor-multilaunch-smoke

The production App, store, coordinator, workspace preparation, metrics and
DesktopWindow logic run unchanged. Installation, network skins and Steam are
stubbed; each JVM is explicitly a real Python subprocess stand-in. Native frame
operations are recorded by a small probe. No Minecraft, Java or browser starts.
Prepared-launch validation and M1 capture/recheck stay real when enabled. JVM
execution and world-observer callbacks are recorded as requested but NOT_RUN.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import secrets
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

PROJECT = Path(__file__).resolve().parents[1]
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

from launcher import builtin_mods, e4steam, game, lifecycle, product, skin_network
from launcher.version import VERSION
from main import App

MARKER = ".blockharbor-multilaunch-smoke.json"
PURPOSE = {"format": 1, "purpose": "isolated-multilaunch-smoke"}
CHILD = """
import json, os, sys, time
from pathlib import Path
ready, stop, token = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
world = Path('saves') / ('python-standin-' + token) / 'level.dat'
shot = Path('screenshots') / ('python-standin-' + token + '.txt')
for path, value in ((world, 'Python stand-in world ' + token), (shot, 'Python stand-in screenshot ' + token)):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value, encoding='utf-8')
world_lock = world.with_name('session.lock').open('a+b')
if os.name != 'nt':
    import fcntl
    fcntl.lockf(world_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
ready.write_text(json.dumps({'pid': os.getpid(), 'cwd': str(Path.cwd().resolve()),
                            'kind': 'python-process-stand-in', 'world': str(world),
                            'screenshot': str(shot)}), encoding='utf-8')
deadline = time.monotonic() + 120
while not stop.exists() and time.monotonic() < deadline:
    time.sleep(.02)
world_lock.close()
sys.exit(0 if stop.exists() else 97)
"""


def require(condition, message):
    if not condition:
        raise AssertionError(message)


class FrameProbe:
    """Observe the real DesktopWindow hide/restore decisions without a GUI."""

    hwnd = 1

    def __init__(self):
        self.hides = self.restores = self.closes = 0
        self.open = True

    def hide(self):
        self.hides += 1
        return True

    def focus(self):
        self.restores += 1
        return self.open

    def alive(self):
        return self.open

    def close(self):
        self.closes += 1
        self.open = False
        return True


def attach_frame(app):
    probe = FrameProbe()
    app.window.native = probe
    app.window.url = "http://127.0.0.1/unused-smoke-frame"
    return probe


class OfflineRuntime:
    """Replace only external preparation/launch boundaries, with bounded children."""

    def __init__(self, root, timeout=60):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.deadline = time.monotonic() + timeout
        self.stack = ExitStack()
        self.children = []
        self.installations = []
        self.denied_network = []
        self.fail_next_spawn = False
        self.install_hook = None
        self.prepared_launches = self.capture_rechecks = 0
        self.jvm_factory_requests = self.world_observer_requests = 0

    def __enter__(self):
        def deny(*_args, **_kwargs):
            self.denied_network.append("network-attempt")
            raise AssertionError("The offline multi-launch smoke attempted network access")

        for target in ("socket.create_connection", "socket.getaddrinfo", "socket.socket.connect", "socket.socket.connect_ex"):
            self.stack.enter_context(patch(target, side_effect=deny))
        self.stack.enter_context(patch.object(game, "install", side_effect=self.install))
        self.stack.enter_context(patch.object(game, "launch_local", side_effect=self.spawn))
        self.stack.enter_context(patch.object(game, "launch", side_effect=self.spawn))
        self.stack.enter_context(patch.object(skin_network, "prepare_player", return_value={}))
        self.stack.enter_context(patch.object(e4steam, "ensure_if_supported", return_value=False))
        return self

    def __exit__(self, *_error):
        try:
            for child in reversed(self.children):
                try:
                    self.stop(child)
                except (OSError, subprocess.TimeoutExpired):
                    child["process"].kill()
                    child["process"].communicate(timeout=5)
        finally:
            self.stack.close()

    def install(self, version, loader, cache, folder, status):
        require(game._check(version, loader) == "vanilla", "The offline stand-in only installs a Vanilla identity")
        self.installations.append({"version": version, "loader": loader, "folder": str(folder)})
        status("Offline smoke: installation boundary replaced")
        if self.install_hook:
            self.install_hook()
        # App's prepared-launch path consumes the completed install ID and its
        # matching receipt even though this harness never downloads Minecraft.
        game._atomic_json(Path(folder) / game.STAMP, {
            "id": version, "version": version, "loader": loader,
            "loader_version": None, "cache": str(Path(cache).resolve()),
        })
        return version

    def spawn(self, cache, folder, identity, *, memory_mb, status, before_start=None,
              prepared=None, capture=None, execution_factory=None, observe_world=False,
              on_tcp_world_prepared=None):
        require(observe_world is False, "The Python stand-in cannot observe a Minecraft world")
        require(execution_factory is None or callable(execution_factory), "Invalid JVM execution factory")
        require(on_tcp_world_prepared is None or (callable(on_tcp_world_prepared) and execution_factory is not None),
                "A world observer needs the selected JVM execution factory")
        if prepared is not None:
            require(isinstance(prepared, game.PreparedLaunch)
                    and prepared.cache == Path(cache).resolve() and prepared.instance == Path(folder).resolve(),
                    "Prepared launch belongs to another stand-in directory")
            current = game.prepare_launch(cache, folder, expected_installed=prepared.installed,
                                          expected_version=prepared.version, expected_loader=prepared.loader)
            require(current == prepared, "Prepared stand-in installation changed")
            self.prepared_launches += 1
        else:
            require(capture is None and execution_factory is None and on_tcp_world_prepared is None,
                    "Capture requires a completed prepared launch")
        # The external launch boundary remains a Python process. Consume the
        # real M1 snapshot callback, but never call JVM revision/agent factories
        # or manufacture a world-observer receipt for this unsupported process.
        self.jvm_factory_requests += execution_factory is not None
        self.world_observer_requests += on_tcp_world_prepared is not None
        if capture is not None:
            if before_start is not None:
                before_start()
            builtin_mods.require_loader(folder, prepared.version, prepared.loader, prepared.loader_version)
            attempt = capture(prepared)
            if before_start is not None:
                before_start()
            if attempt is not None:
                attempt.recheck()
                self.capture_rechecks += 1
            lifecycle.check()
        token = secrets.token_hex(6)
        ready, stop = self.root / (token + ".json"), self.root / (token + ".stop")
        # Keep the production launch contract: the final privacy check happens
        # after preparation and before either a real or injected spawn attempt.
        with lifecycle.guard():
            if before_start is not None:
                before_start()
            if prepared is not None:
                builtin_mods.require_loader(folder, prepared.version, prepared.loader, prepared.loader_version)
            if self.fail_next_spawn:
                self.fail_next_spawn = False
                raise OSError("Injected Python stand-in spawn failure")
            process = subprocess.Popen(
                [sys.executable, "-B", "-X", "utf8", "-c", CHILD, str(ready), str(stop), token],
                cwd=folder, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace",
            )
        child = {"process": process, "folder": Path(folder).resolve(), "stop": stop,
                 "token": token, "memoryMiB": memory_mb}
        self.children.append(child)
        deadline = min(self.deadline, time.monotonic() + 10)
        while time.monotonic() < deadline:
            if process.poll() is not None:
                _out, error = process.communicate(timeout=2)
                raise AssertionError("Python process stand-in exited before readiness: " + error)
            if ready.is_file():
                try:
                    receipt = json.loads(ready.read_text(encoding="utf-8"))
                except (ValueError, OSError):
                    pass  # The child's small readiness file can still be in flight.
                else:
                    require(receipt["pid"] == process.pid, "Readiness belongs to a different process")
                    require(Path(receipt["cwd"]).resolve() == child["folder"], "Child inherited the wrong working directory")
                    child["receipt"] = receipt
                    return process
            time.sleep(.01)
        raise AssertionError("Python process stand-in did not become ready before its deadline")

    @staticmethod
    def stop(child):
        process = child["process"]
        if process.poll() is None:
            child["stop"].write_text("stop", encoding="utf-8")
        _out, error = process.communicate(timeout=5)
        require(process.returncode == 0, "Python process stand-in failed: " + str(process.returncode) + " " + error)


def wait_job(app, accepted, deadline):
    while time.monotonic() < deadline:
        result = app.job_snapshot()
        require(result["id"] == accepted["job"], "Another job replaced the requested launch")
        if not result["busy"]:
            return result
        time.sleep(.01)
    raise AssertionError("Launch preparation did not finish within the smoke deadline")


def launch(app, pid, runtime):
    before = len(runtime.children)
    result = wait_job(app, app.action("play", {"id": pid, "allowWithoutSteam": True}), runtime.deadline)
    require(result["ok"], "App rejected the stand-in launch: " + result["message"])
    require(len(runtime.children) == before + 1, "Launch did not create exactly one new process")
    return runtime.children[-1]


def counts(app, pid, expected):
    result = app.job_snapshot()
    require(result["runningCounts"] == ({pid: expected} if expected else {}), "Incorrect running window count: " + repr(result))
    require(result["runningProfiles"] == ([pid] if expected else []), "Build reservation did not match its remaining processes")
    require(result["preparingProfiles"] == [], "Finished launch retained a preparing reservation")
    return result


def mutation_blocked(app, pid, path):
    original = path.read_bytes()
    try:
        app.action("remove", {"id": pid, "kind": "resourcepacks", "name": path.name})
    except ValueError as error:
        require("Закрой" in str(error), "Mutation failed for an unrelated reason: " + str(error))
    else:
        raise AssertionError("Build files changed while a process was still running")
    require(path.read_bytes() == original, "A rejected mutation changed build data")


def resourcepack_fixture(path, marker):
    with ZipFile(path, "w") as archive:
        archive.writestr("pack.mcmeta", json.dumps({"pack": {"pack_format": 1, "description": "Offline lifecycle fixture"}}))
        archive.writestr("stand-in.txt", marker)


def run_scenario(root, *, timeout=60, report=None):
    """Run the same checks from unit tests and the packaged-runtime CLI."""
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    require(not (root / "data").exists(), "Scenario data must be a new, isolated directory")
    report = report if report is not None else {}
    report.update(format=1, version=VERSION, platform=platform.platform(), python=platform.python_version(),
                  interpreter=sys.executable, started=datetime.now(timezone.utc).isoformat(),
                  javaLaunched=False, minecraftLaunched=False, browserLaunched=False,
                  childKind="python-process-stand-in", nativeFrame="probe",
                  jvmFactoryExecution="NOT_RUN", worldObserverExecution="NOT_RUN", liveSteam="NOT_RUN",
                  nativeEngineIdentityChecked=False, ok=False, phases=[])
    started = time.monotonic()
    apps = []
    with OfflineRuntime(root / "children", timeout=timeout) as runtime:
        try:
            if os.name == "nt":
                # Exercise the real WinAPI ABI used to find Prism's private
                # engine, without launching Prism. The gate's earlier launcher
                # can legitimately use this same exact packaged interpreter.
                from launcher.prism_watch import engine_process
                from launcher.sessions import process_alive
                observed = engine_process(Path(sys.executable))
                require(observed is not None, "Native exact-path engine lookup did not find the packaged interpreter")
                require(type(observed.pid) is int and 0 < observed.pid < 2**32,
                        "Native engine lookup returned an invalid process identity")
                require(observed.identity.get("birth") not in {None, "unknown"}
                        and process_alive(observed.identity), "Native engine lookup lost the live process birth identity")
                require(observed.poll() is None, "Native engine observer treated the live interpreter as exited")
                report["nativeEngineIdentityChecked"] = True
                report["observedNativePid"] = observed.pid
            app = App(root / "data")
            apps.append(app)
            report.update(buildProfile=product.profile().name, buildId=product.build_id(),
                          roomFeaturesEnabled=app.run_snapshots is not None)
            frame = attach_frame(app)
            pid = app.store.create("Одна сборка — несколько окон", "1.21.1", "vanilla")
            app.store.set_many({"nickname": "SmokePlayer", "memory": "1024", "checkUpdatesOnStart": "0"})
            source = app.store.folder(pid)
            removable = source / "resourcepacks" / "smoke-removable.zip"
            resourcepack_fixture(removable, "offline mutation sentinel")
            (source / "config").mkdir()
            (source / "config" / "smoke.txt").write_text("shared build configuration", encoding="utf-8")
            canonical_world = source / "saves" / "canonical-only" / "level.dat"
            canonical_world.parent.mkdir(parents=True)
            canonical_world.write_bytes(b"do not copy a running world")

            first, second = launch(app, pid, runtime), launch(app, pid, runtime)
            slot1 = app.store.root / "game-runs" / pid / "slot-1"
            require(first["process"].pid != second["process"].pid, "Two requests reused the same process")
            require(first["folder"] == source and second["folder"] == slot1, "The second process did not get slot 1")
            require((slot1 / "saves" / "canonical-only" / "level.dat").samefile(canonical_world),
                    "Additional window did not see the original world or copied it")
            require((slot1 / "config" / "smoke.txt").read_bytes() == (source / "config" / "smoke.txt").read_bytes(), "Build configuration was not copied")
            counts(app, pid, 2)
            require(frame.hides == 1 and frame.restores == 0, "Two live processes changed the parked frame incorrectly")
            mutation_blocked(app, pid, removable)
            world = slot1 / second["receipt"]["world"]
            require(world.samefile(source / second["receipt"]["world"]), "The second game wrote to a private saves branch")
            screenshot = slot1 / second["receipt"]["screenshot"]
            saved = {world: world.read_bytes(), screenshot: screenshot.read_bytes()}
            before_runs = set(app.launch_runs)
            runtime.fail_next_spawn = True
            failure = wait_job(app, app.action("play", {"id": pid, "allowWithoutSteam": True}), runtime.deadline)
            require(not failure["ok"] and "stand-in spawn failure" in failure["message"], "Third-process failure was not exercised")
            counts(app, pid, 2)
            require(set(app.launch_runs) == before_runs and set(app.coordinator.claims) == before_runs, "Failed third launch released or leaked a different run")
            require(first["process"].poll() is None and second["process"].poll() is None, "Third-launch failure stopped an existing process")
            require(app.metrics.state(pid)["activeCount"] == 2, "Failed launch corrupted live per-run metrics")
            report["phases"].append({"name": "same-build-and-failed-third", "ok": True, "running": 2,
                                     "failedThirdPreservedExistingRuns": True, "sourceWorldNotCopied": True,
                                     "mutationBlocked": True,
                                     "pids": [first["process"].pid, second["process"].pid],
                                     "directories": [str(first["folder"]), str(second["folder"])]})

            runtime.stop(first)
            counts(app, pid, 1)
            require(second["process"].poll() is None and frame.restores == 0, "First exit closed the other process or restored the frame")
            require(app.metrics.state(pid)["activeCount"] == 1, "First exit discarded the other session's metrics")
            mutation_blocked(app, pid, removable)
            runtime.stop(second)
            counts(app, pid, 0)
            require(frame.restores == 1, "Frame was not restored exactly once after the last local process")
            app.action("remove", {"id": pid, "kind": "resourcepacks", "name": removable.name})
            require(not removable.exists(), "Mutation remained blocked after all games exited")
            resourcepack_fixture(removable, "offline mutation sentinel restored")
            require(all(path.read_bytes() == value for path, value in saved.items()), "Closing windows lost their separate saved data")
            report["phases"].append({"name": "independent-exit-and-restoration", "ok": True,
                                     "observedCounts": [2, 1, 0], "frameRestores": frame.restores,
                                     "mutationBlockedWithOneWindow": True, "mutationAllowedAfterLastExit": True})

            third, fourth = launch(app, pid, runtime), launch(app, pid, runtime)
            counts(app, pid, 2)
            require(fourth["folder"] == slot1, "Idle additional workspace was not reused")
            require(all(path.read_bytes() == value for path, value in saved.items()), "Reusing slot 1 replaced its worlds or screenshots")
            app.close(timeout=3)
            require(third["process"].poll() is None and fourth["process"].poll() is None, "Closing the launcher terminated a game stand-in")
            reopened = App(root / "data")
            apps.append(reopened)
            reopened_frame = attach_frame(reopened)
            counts(reopened, pid, 2)
            mutation_blocked(reopened, pid, removable)
            require(not reopened.games, "Reopened launcher fabricated local Popen handles")
            require(reopened.state()["profiles"][0]["extraGameFolders"], "Reopened UI lost access to persistent extra folders")
            fifth = launch(reopened, pid, runtime)
            slot2 = reopened.store.root / "game-runs" / pid / "slot-2"
            require(fifth["folder"] == slot2, "Reopened launcher overwrote a surviving window's workspace")
            counts(reopened, pid, 3)
            runtime.stop(third)
            counts(reopened, pid, 2)
            runtime.stop(fourth)
            counts(reopened, pid, 1)
            mutation_blocked(reopened, pid, removable)
            require(reopened_frame.restores == 0, "Surviving local window restored the launcher too early")
            runtime.stop(fifth)
            counts(reopened, pid, 0)
            require(reopened_frame.restores == 1, "Final reopened-launcher process did not restore its frame")
            require(all(path.read_bytes() == value for path, value in saved.items()), "Reopen lost additional-window user data")
            require(len(reopened.store.all()) == 1, "Extra windows appeared as duplicate builds")
            require(reopened.state()["profiles"][0]["extraGameFolders"], "Saved additional files disappeared from the UI after all exits")
            report["phases"].append({"name": "close-reopen-and-slot-two", "ok": True,
                                     "survivingPids": [third["process"].pid, fourth["process"].pid],
                                     "newPid": fifth["process"].pid, "newDirectory": str(fifth["folder"]),
                                     "newSlot": 2,
                                     "observedCounts": [2, 3, 2, 1, 0], "savedWorldAndScreenshot": True})
            require(not runtime.denied_network, "Offline smoke attempted networking")
            report["ok"] = True
            return report
        finally:
            for app in reversed(apps):
                app.close(timeout=3)
            report["networkDeniedAttempts"] = len(runtime.denied_network)
            report.update(preparedLaunches=runtime.prepared_launches, captureRechecks=runtime.capture_rechecks,
                          jvmFactoryRequests=runtime.jvm_factory_requests, worldObserverRequests=runtime.world_observer_requests)
            report["processes"] = [{"pid": child["process"].pid, "directory": str(child["folder"]),
                                    "memoryMiB": child["memoryMiB"], "kind": "python-process-stand-in"}
                                   for child in runtime.children]
            report["seconds"] = round(time.monotonic() - started, 2)


def owned_root(value):
    root = Path(value).resolve()
    marker = root / MARKER
    if root.exists() and any(root.iterdir()):
        require(marker.is_file() and not marker.is_symlink(), "Refusing a non-smoke directory")
        require(marker.stat().st_size < 4096 and json.loads(marker.read_text(encoding="utf-8")) == PURPOSE,
                "Invalid smoke directory marker")
    root.mkdir(parents=True, exist_ok=True)
    if not marker.exists():
        marker.write_text(json.dumps(PURPOSE) + "\n", encoding="utf-8")
    return root


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="Dedicated smoke directory; real user data is refused")
    parser.add_argument("--timeout", type=float, default=60, help="Scenario deadline in seconds (15–180)")
    args = parser.parse_args()
    if not 15 <= args.timeout <= 180:
        parser.error("--timeout must be between 15 and 180 seconds")
    root = owned_root(args.root)
    run = Path(tempfile.mkdtemp(prefix="run-", dir=root))
    report = {"runDirectory": str(run), "ok": False}
    try:
        run_scenario(run, timeout=args.timeout, report=report)
        if report["nativeEngineIdentityChecked"]:
            print("PASS: native Windows exact-path engine identity for the packaged Python interpreter", flush=True)
        for phase in report["phases"]:
            print("PASS: multi-launch Python stand-ins / " + phase["name"], flush=True)
    except Exception as error:
        report["ok"] = False
        report["error"] = type(error).__name__ + ": " + str(error)
        print("FAIL: " + report["error"], file=sys.stderr, flush=True)
    finally:
        (root / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print("Report: " + str(root / "report.json"), flush=True)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
