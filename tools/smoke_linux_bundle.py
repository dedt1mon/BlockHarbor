#!/usr/bin/env python3
"""Run the installed Flatpak's real GTK/WebKit host after its update smoke.

This renders a synthetic loopback page in the packaged native host. It does not
grant home access, select files, authenticate a player, or claim a playable world.
Run within xvfb-run and dbus-run-session on a native Flatpak-capable Linux runner.
"""

from __future__ import annotations

import argparse
from collections import deque
import json
import platform
import queue
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import uuid

APP_ID = "io.github.dedt1mon.BlockHarbor"


def capture(command):
    return subprocess.run(command, check=True, capture_output=True, text=True, timeout=30).stdout.strip()


def verified_installation(update_report):
    receipt = json.loads(Path(update_report).read_text("utf-8"))
    if (receipt.get("status") != "PASS" or receipt.get("kind") != "local-signed-flatpak-update"
            or receipt.get("appId") != APP_ID or receipt.get("publicChannel") is not False):
        raise ValueError("First complete the isolated signed Flatpak update smoke test.")
    installed = capture(["flatpak", "info", "--user", "--show-commit", APP_ID])
    if installed != receipt.get("newCommit") or installed == receipt.get("oldCommit"):
        raise ValueError("The installed Flatpak is not the second package verified by the update test.")
    return installed


def private_cache_path(value):
    path = Path(value)
    expected = Path.home() / ".var" / "app" / APP_ID / "cache"
    if (not path.is_absolute() or path != expected or path.is_symlink()
            or path.resolve() != expected.absolute()):
        raise ValueError("The native host smoke requires the installed Flatpak's isolated cache path.")
    return path


def smoke(update_report, output):
    report = {"schema": 1, "status": "RUNNING", "kind": "installed-flatpak-native-host",
              "appId": APP_ID, "architecture": platform.machine(), "publicChannel": False,
              "notValidated": ["portal file selection", "Microsoft sign-in", "Minecraft world",
                               "physical GPU", "Fedora KDE", "Steam Deck Desktop Mode",
                               "Steam Deck Gaming Mode", "friends on two devices"]}
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    diagnostics = deque(maxlen=200)
    process = server = None
    temporary = None
    try:
        report["ostreeCommit"] = verified_installation(update_report)
        cache = private_cache_path(capture([
            "flatpak", "run", "--user", "--command=python3", APP_ID,
            "-c", "import os; print(os.environ['XDG_CACHE_HOME'])",
        ]))
        cache.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix="blockharbor-native-smoke-", dir=cache)
        profile = Path(temporary.name)
        loaded = threading.Event()
        nonce = uuid.uuid4().hex

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path == "/loaded/" + nonce:
                    loaded.set()
                    body = b"ok"
                else:
                    body = ("<!doctype html><meta charset=utf-8><title>BlockHarbor GTK host smoke</title>"
                            "<input type=file accept='.zip'><script>fetch('/loaded/"
                            + nonce + "')</script>").encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        replies = queue.Queue()
        process = subprocess.Popen(["flatpak", "run", "--user", APP_ID, "--desktop-host"],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True)

        def stdout_reader():
            for line in process.stdout:
                try:
                    value = json.loads(line)
                except ValueError:
                    continue
                if isinstance(value, dict) and "ready" in value:
                    replies.put(value)

        def stderr_reader():
            for line in process.stderr:
                diagnostics.append(line.rstrip()[:1000])

        readers = [threading.Thread(target=stdout_reader, daemon=True),
                   threading.Thread(target=stderr_reader, daemon=True)]
        for reader in readers:
            reader.start()
        configuration = {"url": f"http://127.0.0.1:{server.server_port}/?window=smoke#fixture",
                         "profile": str(profile), "width": 900, "height": 600,
                         "title": "BlockHarbor packaging smoke"}
        process.stdin.write(json.dumps(configuration) + "\n")
        process.stdin.flush()
        report["stage"] = "native-window-ready"
        try:
            ready = replies.get(timeout=40)
        except queue.Empty:
            raise RuntimeError("The installed Flatpak did not report native host readiness within 40 seconds.") from None
        if ready.get("ready") is not True:
            raise RuntimeError("The installed Flatpak reported a native host startup failure.")
        report["stage"] = "loopback-javascript"
        if not loaded.wait(timeout=40):
            raise RuntimeError("The installed GTK/WebKit host did not execute its loopback page's JavaScript.")
        report["stage"] = "window-commands-and-exit"
        for command in ("hide", "focus", "minimize", "focus", "maximize", "close"):
            process.stdin.write(json.dumps({"command": command}) + "\n")
            process.stdin.flush()
        process.wait(timeout=20)
        if process.returncode != 0:
            raise RuntimeError("The installed GTK/WebKit host exited unsuccessfully.")
        report.update(status="PASS", stage="complete", checks={
            "installedSecondPackage": "PASS", "packagedDesktopDispatch": "PASS",
            "nativeWindowReady": "PASS", "loopbackJavaScript": "PASS",
            "commandsAndCleanExit": "PASS",
        })
    except BaseException as exc:
        report.update(status="FAILED", error=str(exc) or type(exc).__name__)
        raise
    finally:
        if process:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
            report["exitCode"] = process.returncode
            process.stdin.close()
            for reader in readers:
                reader.join(timeout=1)
            process.stdout.close()
            process.stderr.close()
        if server:
            server.shutdown()
            server.server_close()
        if temporary:
            temporary.cleanup()
        report["nativeDiagnostics"] = list(diagnostics)
        output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--update-report", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(smoke(args.update_report, args.output), indent=2))
