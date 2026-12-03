"""Private subprocess protocol shared by GTK and Cocoa desktop windows.

The authenticated URL is passed through an inherited pipe, never a command line.
Only the launcher origin can navigate inside the owned application window.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

MAX_MESSAGE = 16384


def _address(value):
    if not isinstance(value, str) or any(ord(c) < 33 for c in value):
        raise ValueError("Invalid window address")
    address = urlsplit(value)
    if address.username is not None or address.password is not None:
        raise ValueError("Credentials are not a window origin")
    address.port  # Validate malformed ports before comparing origins.
    return address


def allowed_navigation(url, origin):
    try:
        target, source = _address(url), _address(origin)
        return (source.scheme == "http" and source.hostname == "127.0.0.1"
                and source.port is not None and 0 < source.port < 65536
                and (target.scheme, target.hostname, target.port)
                == (source.scheme, source.hostname, source.port))
    except (ValueError, TypeError):
        return False


def external_https(url):
    try:
        parsed = _address(url)
        return parsed.scheme == "https" and bool(parsed.hostname) and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
    except (ValueError, TypeError):
        return False


def ready():
    print('{"ready":true}', flush=True)


def commands(stream=None):
    stream = stream or sys.stdin
    while True:
        raw = stream.readline(MAX_MESSAGE + 1)
        if not raw or len(raw) > MAX_MESSAGE:
            yield "close"
            return
        try:
            value = json.loads(raw)
        except (ValueError, TypeError):
            continue
        if isinstance(value, dict) and isinstance(value.get("command"), str) and value["command"] in {"focus", "hide", "close", "minimize", "maximize"}:
            yield value["command"]
            if value["command"] == "close":
                return


def main():
    try:
        raw = sys.stdin.readline(MAX_MESSAGE + 1)
        if len(raw) > MAX_MESSAGE:
            raise ValueError("Window configuration is too large")
        config = json.loads(raw)
        if not isinstance(config, dict) or not allowed_navigation(config.get("url"), config.get("url")):
            raise ValueError("Window requires its own loopback origin")
        profile = Path(config["profile"])
        if not profile.is_absolute() or not profile.is_dir() or profile.is_symlink():
            raise ValueError("Window profile must be a private directory")
        if sys.platform == "darwin":
            from .macos_window import run
        elif sys.platform.startswith("linux"):
            from .linux_window import run
        else:
            raise ValueError("Unsupported desktop host")
        return run(config)
    except Exception as exc:
        # Never print config, URL, cookies, or exception arguments containing a
        # private URL. Native diagnostics go to the launcher's private host log.
        # Emit bounded, sanitized frames before the failure reply: the parent
        # may reap the failed child as soon as it receives ready=false.
        import traceback
        frames = [{"file": Path(frame.f_code.co_filename).name,
                   "line": line, "function": frame.f_code.co_name}
                  for frame, line in traceback.walk_tb(exc.__traceback__)]
        print(json.dumps({"event": "desktop-host-error", "type": type(exc).__name__,
                          "frames": frames[-20:]}), file=sys.stderr, flush=True)
        print('{"ready":false,"error":"Не удалось запустить системное окно BlockHarbor."}', flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
