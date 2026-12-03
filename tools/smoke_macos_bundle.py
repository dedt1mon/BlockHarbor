"""Exercise the actual frozen Cocoa/WebKit host on an Apple Silicon runner.

This is a packaging smoke test, not Minecraft, Microsoft sign-in, clean-Mac
Gatekeeper or physical GPU acceptance. It never emits a launcher session token.
"""

from __future__ import annotations

import argparse
from collections import deque
import json
import platform
import queue
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def smoke(app, output, *, source_initialization=False):
    if sys.platform != "darwin" or platform.machine() != "arm64":
        raise RuntimeError("Run the frozen host smoke test on Apple Silicon macOS.")
    command = ([sys.executable, str(Path(__file__).resolve().parents[1] / "main.py"), "--desktop-host"]
               if source_initialization else [str(Path(app) / "Contents" / "MacOS" / "BlockHarbor"), "--desktop-host"])
    loaded = threading.Event()
    requests = []
    native_events = []
    diagnostics = deque(maxlen=200)
    report = {"schema": 1, "status": "RUNNING",
              "scope": "source-cocoa-initialization-only" if source_initialization else "frozen-cocoa-host-only",
              "architecture": platform.machine(), "macOS": platform.mac_ver()[0],
              "checks": {}, "notValidated": ["native file selection", "Microsoft sign-in", "Minecraft",
                                             "physical GPU", "clean Mac Gatekeeper", "launcher update"]}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            requests.append(self.path[:1000])  # Synthetic page only; no real account or token.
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
        process = subprocess.Popen(command, stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        def listen():
            for line in process.stdout:
                try:
                    value = json.loads(line)
                except ValueError:
                    continue
                if isinstance(value, dict) and "ready" in value:
                    replies.put(value)
                elif isinstance(value, dict) and value.get("event") == "navigation-error":
                    native_events.append({key: value.get(key) for key in ("event", "phase", "domain", "code")})
        def errors():
            for line in process.stderr:
                diagnostics.append(line.rstrip()[:1000])
        reader = threading.Thread(target=listen, daemon=True)
        error_reader = threading.Thread(target=errors, daemon=True)
        reader.start()
        error_reader.start()
        try:
            configuration = {"url": f"http://127.0.0.1:{server.server_port}/?window=smoke#fixture",
                             "profile": str(profile), "width": 900, "height": 600,
                             "title": "BlockHarbor packaging smoke"}
            process.stdin.write(json.dumps(configuration) + "\n")
            process.stdin.flush()
            report["stage"] = "native-window-ready"
            try:
                ready = replies.get(timeout=30)
            except queue.Empty:
                raise RuntimeError("Frozen Cocoa host did not report readiness within 30 seconds.") from None
            if ready.get("ready") is not True:
                raise RuntimeError("Frozen Cocoa host reported a startup failure.")
            report["checks"]["sourceDesktopDispatch" if source_initialization else "frozenDesktopDispatch"] = "PASS"
            report["checks"]["nativeWindowReady"] = "PASS"
            if not source_initialization:
                report["stage"] = "loopback-javascript"
                if not loaded.wait(timeout=30):
                    raise RuntimeError("Frozen Cocoa host did not render its loopback JavaScript page.")
                report["checks"]["loopbackJavaScript"] = "PASS"
            else:
                # The system Python executable has its own Info.plist/ATS policy.
                # Rendering is tested separately using the final app bundle.
                report["checks"]["loopbackJavaScript"] = "NOT_RUN"
            report["stage"] = "window-commands-and-exit"
            for command in ("hide", "focus", "minimize", "focus", "maximize", "close"):
                process.stdin.write(json.dumps({"command": command}) + "\n")
                process.stdin.flush()
            process.wait(timeout=20)
            if process.returncode != 0:
                raise RuntimeError("Frozen Cocoa host did not close cleanly.")
            report["checks"]["commandsAndCleanExit"] = "PASS"
            report.update(status="PASS", stage="complete")
        except BaseException as exc:
            report.update(status="FAILED", error=str(exc) or type(exc).__name__)
            raise
        finally:
            if process.poll() is None:
                try:
                    # ready=false is a failure handshake; preserve diagnostics
                    # emitted immediately afterwards before terminating a hang.
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            report["exitCode"] = process.returncode
            try:
                process.stdin.close()
            except OSError:
                pass
            reader.join(timeout=1)
            error_reader.join(timeout=1)
            process.stdout.close()
            process.stderr.close()
            server.shutdown()
            report.update(nativeDiagnostics=list(diagnostics), nativeEvents=native_events,
                          syntheticHttpRequests=requests)
            Path(output).parent.mkdir(parents=True, exist_ok=True)
            Path(output).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
            if report["status"] != "PASS":
                print(json.dumps(report, indent=2), flush=True)
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--app", type=Path)
    target.add_argument("--source-initialization", action="store_true")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(smoke(args.app, args.output, source_initialization=args.source_initialization), indent=2))
