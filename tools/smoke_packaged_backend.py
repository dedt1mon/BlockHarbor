#!/usr/bin/env python3
"""Exercise a packaged BlockHarbor backend and its production assets.

Run the installed Flatpak or frozen macOS executable with its existing
--no-browser --data options. The session URL and raw API/log contents remain
private. This does not render a window, authenticate, or start Minecraft.
"""

from __future__ import annotations

import argparse
from contextlib import closing
from dataclasses import dataclass, field
import hashlib
from html.parser import HTMLParser
import http.client
import json
import os
from pathlib import Path
import platform
import queue
import re
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time


APP_ID = "io.github.dedt1mon.BlockHarbor"
SOURCE = Path(__file__).resolve().parents[1]
STARTER = {"name": "Моя сборка", "version": "1.20.1", "loader": "forge"}
MAX_LINE = 8192
MAX_BODY = 4 * 1024**2
ASSET = re.compile(r"/[a-z0-9][a-z0-9.-]*\.(?:js|css|svg|png)\Z", re.ASCII)
SESSION_URL = re.compile(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/#([A-Za-z0-9_-]{32,128})\Z", re.ASCII)


class SmokeFailure(Exception):
    """Only a constant, non-sensitive failure code may enter a report."""

    def __init__(self, code):
        if not isinstance(code, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,79}", code):
            code = "invalid-failure-code"
        self.code = code
        super().__init__(code)


def require(condition, code):
    if not condition:
        raise SmokeFailure(code)


def public_failure(error):
    # Exception messages, CalledProcessError output and HTTP response bodies can
    # contain a session URL or settings. Never copy any of them to diagnostics.
    return {"code": error.code if isinstance(error, SmokeFailure) else "unexpected-error",
            "type": type(error).__name__ if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,79}", type(error).__name__)
            else "Exception"}


@dataclass(frozen=True)
class Endpoint:
    port: int
    token: str = field(repr=False)

    @classmethod
    def parse(cls, line):
        if not isinstance(line, str) or len(line) > MAX_LINE:
            return None
        match = SESSION_URL.fullmatch(line.removesuffix("\n").removesuffix("\r"))
        if not match or not 1 <= int(match[1]) <= 65535:
            return None
        return cls(int(match[1]), match[2])


class OwnedData:
    """Create a new private tree; only its original inode may be removed."""

    def __init__(self, parent):
        self.root = Path(tempfile.mkdtemp(prefix="blockharbor-backend-smoke-", dir=parent)).resolve()
        info = self.root.lstat()
        self.identity = (info.st_dev, info.st_ino)
        self.data = self.root / "data"  # App must create this itself.

    def cleanup(self):
        try:
            info = self.root.lstat()
        except FileNotFoundError:
            raise SmokeFailure("owned-directory-disappeared") from None
        require(stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode)
                and (info.st_dev, info.st_ino) == self.identity, "owned-directory-replaced")
        shutil.rmtree(self.root)


def flatpak_cache():
    expected = Path.home() / ".var" / "app" / APP_ID / "cache"
    for item in (expected, *expected.parents):
        require(not item.is_symlink(), "redirected-flatpak-cache")
    require(expected.resolve() == expected.absolute(), "redirected-flatpak-cache")
    expected.mkdir(parents=True, exist_ok=True)
    return expected


def captured(command):
    result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding="utf-8", errors="replace", timeout=30)
    require(result.returncode == 0, "package-inspection-failed")
    require(len(result.stdout) <= MAX_LINE, "package-inspection-too-large")
    return result.stdout.strip()


def target(app, update_report, version):
    if app is not None:
        require(sys.platform == "darwin" and platform.machine() == "arm64", "apple-silicon-required")
        executable = Path(app).resolve() / "Contents" / "MacOS" / "BlockHarbor"
        require(executable.is_file() and not executable.is_symlink()
                and os.access(executable, os.X_OK), "frozen-executable-missing")
        return [str(executable)], "macos", Path(tempfile.gettempdir()).resolve(), {}
    require(sys.platform.startswith("linux"), "flatpak-linux-required")
    receipt = json.loads(Path(update_report).read_text(encoding="utf-8"))
    require(isinstance(receipt, dict) and receipt.get("kind") == "local-signed-flatpak-update"
            and receipt.get("status") == "PASS" and receipt.get("appId") == APP_ID
            and receipt.get("publicChannel") is False, "signed-update-receipt-required")
    commit = captured(["flatpak", "info", "--user", "--show-commit", APP_ID])
    require(re.fullmatch(r"[a-f0-9]{64}", commit) and commit == receipt.get("newCommit")
            and commit != receipt.get("oldCommit"), "installed-commit-mismatch")
    package = receipt.get("after", {}).get("package", {})
    require(package.get("version") == version and package.get("sourceDirty") is False,
            "package-version-mismatch")
    return ["flatpak", "run", "--user", APP_ID], "flatpak", flatpak_cache(), {"ostreeCommit": commit}


class PrivateOutput:
    def __init__(self, process):
        self.endpoint = queue.Queue(maxsize=1)
        self.interrupt_seen = False
        self.bytes = {"stdout": 0, "stderr": 0}
        self.threads = []
        for name in ("stdout", "stderr"):
            thread = threading.Thread(target=self._read, args=(getattr(process, name), name), daemon=True)
            thread.start()
            self.threads.append(thread)

    def _read(self, stream, name):
        continuation = False
        while chunk := stream.readline(MAX_LINE + 1):
            self.bytes[name] += len(chunk)
            text = chunk.decode("utf-8", errors="replace")
            if name == "stderr" and text.rstrip() == "KeyboardInterrupt":
                self.interrupt_seen = True
            if name == "stdout" and not continuation and len(chunk) <= MAX_LINE:
                endpoint = Endpoint.parse(text)
                if endpoint is not None:
                    try:
                        self.endpoint.put_nowait(endpoint)
                    except queue.Full:
                        pass
            continuation = not chunk.endswith(b"\n")

    def wait(self, process, deadline):
        while time.monotonic() < deadline:
            require(process.poll() is None, "backend-exited-before-ready")
            try:
                return self.endpoint.get(timeout=min(0.2, max(0.001, deadline - time.monotonic())))
            except queue.Empty:
                pass
        raise SmokeFailure("backend-ready-timeout")

    def finish(self, process):
        for thread in self.threads:
            thread.join(timeout=2)
        require(not any(thread.is_alive() for thread in self.threads), "backend-output-pipes-open")
        for name in ("stdout", "stderr"):
            getattr(process, name).close()


def request(endpoint, path, deadline, *, authenticated=True):
    remaining = deadline - time.monotonic()
    require(remaining > 0, "http-deadline")
    headers = {"Authorization": "Bearer " + endpoint.token} if authenticated else {}
    # Direct connection: environment proxies and redirects cannot receive auth.
    connection = http.client.HTTPConnection("127.0.0.1", endpoint.port, timeout=min(10, remaining))
    try:
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        body = response.read(MAX_BODY + 1)
        require(len(body) <= MAX_BODY, "http-response-too-large")
        return response.status, response.getheader("Content-Type", ""), body
    finally:
        connection.close()


def api(endpoint, path, deadline):
    status, content_type, body = request(endpoint, path, deadline)
    require(status == 200 and content_type.startswith("application/json"), "api-response-invalid")
    value = json.loads(body)
    require(isinstance(value, dict), "api-object-required")
    return value


class Assets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.paths = set()

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        key = "src" if tag in {"script", "img"} else "href" if tag == "link" else None
        if key and key in values:
            value = values[key]
            require(isinstance(value, str) and ASSET.fullmatch(value), "nonlocal-ui-asset")
            self.paths.add(value)


def check_assets(endpoint, deadline):
    status, content_type, body = request(endpoint, "/", deadline)
    require(status == 200 and content_type.startswith("text/html"), "index-response-invalid")
    require(body == (SOURCE / "ui" / "index.html").read_bytes(), "index-content-mismatch")
    parser = Assets()
    parser.feed(body.decode("utf-8"))
    require({"/app.js", "/style.css"} <= parser.paths and len(parser.paths) <= 64, "ui-asset-list-invalid")
    # This production dialog is loaded on demand and is absent from index.html.
    parser.paths.update({"/build-import.js", "/build-import.css"})
    result = []
    for path in sorted(parser.paths):
        status, content_type, body = request(endpoint, path, deadline)
        require(status == 200 and body, "ui-asset-response-invalid")
        require(body == (SOURCE / "ui" / path[1:]).read_bytes(), "ui-asset-content-mismatch")
        result.append({"path": path, "bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()})
    return result


def check_state(state, version):
    require(state.get("appVersion") == version, "api-version-mismatch")
    profiles = state.get("profiles")
    require(isinstance(profiles, list) and len(profiles) == 1 and isinstance(profiles[0], dict),
            "starter-profile-count")
    profile = profiles[0]
    require(all(profile.get(key) == value for key, value in STARTER.items()), "starter-profile-content")
    pid = profile.get("id")
    require(isinstance(pid, str) and re.fullmatch(r"[a-f0-9]{32}", pid)
            and state.get("active") == pid, "starter-active-profile")
    require(state.get("mode") == "local" and state.get("gameRunning") is False
            and state.get("launcherCount") == 1, "fresh-backend-state")
    return pid


def check_data(data, pid):
    database = data / "settings.sqlite3"
    require(database.is_file() and not database.is_symlink() and database.stat().st_size <= 16 * 1024**2,
            "fresh-database-missing")
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=5)) as connection:
        require(connection.execute("PRAGMA quick_check").fetchall() == [("ok",)], "database-integrity")
        rows = connection.execute("SELECT id,name,version,loader FROM profiles").fetchall()
        require(rows == [(pid, STARTER["name"], STARTER["version"], STARTER["loader"])], "persisted-starter-mismatch")
        settings = dict(connection.execute("SELECT key,value FROM settings WHERE key IN ('active','starterPending')"))
        require(settings == {"active": pid, "starterPending": "0"}, "persisted-starter-settings")
    for name in ("mods", "resourcepacks", "shaderpacks"):
        folder = data / "instances" / pid / name
        require(folder.is_dir() and not folder.is_symlink() and folder.resolve().is_relative_to(data),
                "starter-directory-missing")


def stop_owned(process):
    """Signal only the new session created by this Popen, never an app name."""
    if process.poll() is not None:
        return {"signal": None, "forced": False, "exitCode": process.returncode}
    require(os.getpgid(process.pid) == process.pid, "owned-process-group-changed")
    for sig, timeout in ((signal.SIGINT, 15), (signal.SIGTERM, 5), (signal.SIGKILL, 5)):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            pass
        try:
            returncode = process.wait(timeout=timeout)
            return {"signal": sig.name, "forced": sig != signal.SIGINT, "exitCode": returncode}
        except subprocess.TimeoutExpired:
            continue
    raise SmokeFailure("owned-process-did-not-stop")


def smoke(app, update_report, version, output):
    require(isinstance(version, str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version), "expected-version-invalid")
    report = {"schema": 1, "kind": "packaged-backend-and-production-assets", "status": "RUNNING",
              "publicChannel": False, "architecture": platform.machine(), "checks": {},
              "notValidated": ["native window rendering", "file selection portals", "Microsoft sign-in",
                               "Java or Minecraft downloads", "Minecraft gameplay or worlds", "launcher update",
                               "physical GPU", "Ubuntu or Fedora desktop", "Steam Deck", "Gatekeeper"]}
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    process = owned = private = None
    with output.open("x", encoding="utf-8") as destination:
        try:
            report["stage"] = "package-identity"
            command, provider, parent, identity = target(app, update_report, version)
            report.update(identity, provider=provider, expectedVersion=version)
            owned = OwnedData(parent)
            environment = {key: value for key, value in os.environ.items()
                           if key not in {"PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "VIRTUAL_ENV", "CONDA_PREFIX"}
                           and not key.startswith("BLOCKHARBOR_")}
            report["stage"] = "real-backend-startup"
            process = subprocess.Popen(command + ["--no-browser", "--data", str(owned.data)],
                                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       env=environment, cwd=owned.root, start_new_session=True)
            private = PrivateOutput(process)
            endpoint = private.wait(process, time.monotonic() + 60)
            report["checks"]["packagedMainStartup"] = "PASS"
            deadline = time.monotonic() + 60
            report["stage"] = "authenticated-api"
            require(request(endpoint, "/api/state", deadline, authenticated=False)[0] == 403,
                    "unauthenticated-api-accepted")
            pid = check_state(api(endpoint, "/api/state", deadline), version)
            updates = api(endpoint, "/api/feature?action=updateState", deadline)
            require(updates.get("current") == version and isinstance(updates.get("managedUpdate"), dict)
                    and updates["managedUpdate"].get("kind") == provider, "update-provider-mismatch")
            report["checks"].update(authenticatedState="PASS", unauthenticatedStateDenied="PASS",
                                    expectedVersion="PASS", expectedUpdateProvider="PASS", starterProfile="PASS")
            report["stage"] = "production-static-assets"
            report["assets"] = check_assets(endpoint, deadline)
            report["checks"]["productionStaticAssets"] = "PASS"
            report["stage"] = "fresh-data-and-clean-exit"
            check_data(owned.data, pid)
            records = list((owned.data / "launcher-sessions").glob("*.json"))
            require(len(records) == 1 and records[0].name == "1.json", "own-session-record-missing")
            require(process.poll() is None, "backend-exited-before-stop")
            report["shutdown"] = stop_owned(process)
            private.finish(process)
            code = process.returncode
            require(not report["shutdown"]["forced"] and report["shutdown"]["signal"] == "SIGINT"
                    and (code in {0, -signal.SIGINT, 128 + signal.SIGINT}
                         or code == 1 and private.interrupt_seen), "backend-did-not-close-cleanly")
            require(not list((owned.data / "launcher-sessions").glob("*.json")), "own-session-not-released")
            check_data(owned.data, pid)
            report["checks"].update(freshDataCreated="PASS", starterPersisted="PASS",
                                    ownSessionReleased="PASS", boundedCleanShutdown="PASS")
            report.update(status="PASS", stage="complete", starterProfile=dict(STARTER))
        except BaseException as error:
            report.update(status="FAILED", error=public_failure(error))
        finally:
            try:
                if process is not None and process.poll() is None:
                    report["shutdown"] = stop_owned(process)
                if private is not None:
                    private.finish(process)
                    report["diagnostics"] = {"stdoutBytes": private.bytes["stdout"],
                                             "stderrBytes": private.bytes["stderr"],
                                             "interruptObserved": private.interrupt_seen,
                                             "rawOutputRetained": False}
                if owned is not None:
                    owned.cleanup()
                    report["checks"]["temporaryDataRemoved"] = "PASS"
            except BaseException as error:
                report.update(status="FAILED", cleanupError=public_failure(error))
            destination.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--app", type=Path)
    selection.add_argument("--flatpak", action="store_true")
    parser.add_argument("--update-report", type=Path)
    parser.add_argument("--expected-version", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if bool(args.update_report) != args.flatpak:
        parser.error("--update-report is required only with --flatpak")
    try:
        report = smoke(args.app, args.update_report, args.expected_version, args.output)
    except BaseException as error:
        report = {"status": "FAILED", "error": public_failure(error)}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
