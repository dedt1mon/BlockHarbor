"""Exercise the actual frozen Cocoa/WebKit host on an Apple Silicon runner.

This is a packaging smoke test, not Minecraft, Microsoft sign-in, clean-Mac
Gatekeeper or physical GPU acceptance. It never emits a launcher session token.
"""

from __future__ import annotations

import argparse
import json
import platform
import queue
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def smoke(app, output):
    if sys.platform != "darwin" or platform.machine() != "arm64":
        raise RuntimeError("Run the frozen host smoke test on Apple Silicon macOS.")
    executable = Path(app) / "Contents" / "MacOS" / "BlockHarbor"
    loaded = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/loaded":
                loaded.set()
                body = b"ok"
            else:
                body = (b"<!doctype html><meta charset=utf-8><title>BlockHarbor host smoke</title>"
                        b"<input type=file accept='.zip'><script>fetch('/loaded')</script>")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with tempfile.TemporaryDirectory(prefix="blockharbor-cocoa-smoke-") as temporary, \
            ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        profile = Path(temporary) / "window-profile"
        profile.mkdir()
        replies = queue.Queue()
        process = subprocess.Popen([str(executable), "--desktop-host"], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        def listen():
            for line in process.stdout:
                try:
                    value = json.loads(line)
                except ValueError:
                    continue
                if isinstance(value, dict) and "ready" in value:
                    replies.put(value)
        reader = threading.Thread(target=listen, daemon=True)
        reader.start()
        try:
            configuration = {"url": f"http://127.0.0.1:{server.server_port}/?window=smoke#fixture",
                             "profile": str(profile), "width": 900, "height": 600,
                             "title": "BlockHarbor packaging smoke"}
            process.stdin.write(json.dumps(configuration) + "\n")
            process.stdin.flush()
            ready = replies.get(timeout=30)
            if ready.get("ready") is not True or not loaded.wait(timeout=30):
                raise RuntimeError("Frozen Cocoa host did not render its loopback JavaScript page.")
            for command in ("hide", "focus", "minimize", "focus", "maximize", "close"):
                process.stdin.write(json.dumps({"command": command}) + "\n")
                process.stdin.flush()
            process.wait(timeout=20)
            if process.returncode != 0:
                raise RuntimeError("Frozen Cocoa host did not close cleanly.")
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
            process.stdin.close()
            process.stdout.close()
            # Framework errors have no real credentials in this synthetic smoke.
            diagnostics = process.stderr.read()
            process.stderr.close()
            server.shutdown()
        report = {"schema": 1, "status": "PASS", "scope": "frozen-cocoa-host-only",
                  "architecture": platform.machine(), "macOS": platform.mac_ver()[0],
                  "checks": {"frozenDesktopDispatch": "PASS", "nativeWindowReady": "PASS",
                             "loopbackJavaScript": "PASS", "commandsAndCleanExit": "PASS"},
                  "notValidated": ["native file selection", "Microsoft sign-in", "Minecraft",
                                   "physical GPU", "clean Mac Gatekeeper", "launcher update"],
                  "nativeDiagnostics": diagnostics[-10000:]}
        Path(output).parent.mkdir(parents=True, exist_ok=True)
        Path(output).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(smoke(args.app, args.output), indent=2))
