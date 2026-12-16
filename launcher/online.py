"""Development-only presence. One short-lived random ID per active launcher group.

Only the background worker touches the network. No usernames, game identifiers,
hash inventories, stable installation ID, session cookie or machine ID is sent.
"""
from __future__ import annotations

import http.client
import json
import re
import secrets
import threading
import time

from . import product, sessions, tls

# Deliberately distinct from both the stable channel and the skin/catalog service.
HOST = ""
INTERVAL = 25
FRESH = 65


def _send(key, leave=False):
    if (not product.profile().development or not HOST
            or not re.fullmatch(r"[0-9a-f]{48}", key)):
        raise ValueError("Presence is disabled")
    con = http.client.HTTPSConnection(HOST, timeout=4, context=tls.context())
    try:
        con.request("POST", "/v1/leave" if leave else "/v1/online", body=key.encode("ascii"),
                    headers={"Content-Type": "text/plain", "User-Agent": "BlockHarbor-Development"})
        response = con.getresponse()
        if response.status != 200:
            raise ValueError("Presence unavailable")
        data = response.read(129)
        if len(data) > 128:
            raise ValueError("Oversized count")
        value = json.loads(data)
        if (not isinstance(value, dict) or set(value) != {"count"} or type(value["count"]) is not int
                or not (0 if leave else 1) <= value["count"] <= 1000000):
            raise ValueError("Invalid presence")
        return value["count"]
    finally:
        con.close()


class Presence:
    def __init__(self, coordinator):
        self.coordinator = coordinator
        self.cancel = threading.Event()
        self.worker = None
        self.data = None

    def start(self):
        if product.profile().development and HOST and self.worker is None:
            self.worker = threading.Thread(target=self._run, name="bh-dev-online", daemon=True)
            self.worker.start()

    def snapshot(self, local):
        if not HOST:
            return {"scope": "local", "count": local}
        cached = self.data
        count = cached[1] if cached and 0 <= time.monotonic() - cached[0] < FRESH else None
        return {"scope": "global", "count": count}

    def _membership(self):
        # Share one ephemeral code across windows of the same data directory.
        # The next session gets a new code after the last window closes.
        path = self.coordinator.directory / "dev-online.state"
        with self.coordinator.registry():
            row = sessions.read_record(path)
            members = {data.get("session") for data, live in self.coordinator._records() if live}
            previous = row.get("windows")
            reuse = (isinstance(previous, list) and any(type(s) is str and s in members for s in previous)
                     and re.fullmatch("[0-9a-f]{48}", str(row.get("key", ""))))
            key = row["key"] if reuse else secrets.token_hex(24)
            windows = [s for s in members if type(s) is str and re.fullmatch("[0-9a-f]{24}", s)]
            sessions.atomic_json(path, {"key": key, "windows": windows})
            return key

    def _run(self):
        try:
            key = self._membership()
        except (ValueError, RuntimeError, OSError):
            return
        while not self.cancel.is_set():
            try:
                self.data = time.monotonic(), _send(key)
            except (OSError, ValueError, http.client.HTTPException):
                pass
            self.cancel.wait(INTERVAL)
        try:
            with self.coordinator.registry():
                path = self.coordinator.directory / "dev-online.state"
                row = sessions.read_record(path)
                if row.get("key") != key:
                    return
                others = [s for s in row.get("windows", []) if s != self.coordinator.session]
                if others:
                    sessions.atomic_json(path, {"key": key, "windows": others})
                    return
                path.unlink(missing_ok=True)
            _send(key, leave=True)
        except (OSError, ValueError, RuntimeError, http.client.HTTPException):
            pass  # Closed or killed clients also expire on the server.

    def close(self):
        self.cancel.set()
        if self.worker:
            self.worker.join(0.25)
