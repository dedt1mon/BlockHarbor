"""Window-local concurrent creation. Only file publication uses the desktop lock."""

from collections import deque
from contextlib import ExitStack
import re
import secrets
import threading
import time

from . import lifecycle


class BuildStatus:
    def __init__(self, queue, row, publish, stack):
        self.queue, self.row = queue, row
        self.publish, self.stack = publish, stack
        self.updated = time.monotonic()
        self.commit_started = False

    def __call__(self, message):
        lifecycle.check()
        with self.queue.lock:
            text = str(message)[:350]
            # A component's byte percentage is not an estimate for the whole queue.
            match = re.fullmatch(r"(.+) · (100|[1-9]?[0-9]) ?%", text)
            self.row.update(message=text, component=match[1] if match else "",
                            progress=int(match[2]) if match else None)
            self.updated = time.monotonic()

    def commit(self):
        """Enter once, retaining the guard through the SQLite publication."""
        if not self.commit_started:
            self("Устанавливаем встроенные компоненты…")
            self.stack.enter_context(self.publish(self))
            self.commit_started = True


class BuildQueue:
    LIMIT = 3

    def __init__(self, later, publish):
        self.later, self.publish = later, publish
        self.lock = threading.RLock()
        self.rows = {}
        self.work = {}
        self.pending = deque()
        self.workers = 0
        self.last_requested = None

    def snapshot(self):
        with self.lock:
            return [dict(row) for row in self.rows.values()]

    def busy(self):
        with self.lock:
            return any(r["busy"] for r in self.rows.values())

    def submit(self, name, version, loader, work, *, profile=None):
        with self.lock:
            if profile:
                for key, row in self.rows.items():
                    if row["profileId"] == profile and row["busy"]:
                        return {"ok": True, "creation": key}
            key = secrets.token_hex(12)
            row = dict(id=key, name=name, version=version, loader=loader,
                       profileId=profile, busy=True, ok=True, component="", progress=None, message="В очереди…")
            self.rows[key] = row
            self.work[key] = work
            self.pending.append(key)
            if not profile:
                self.last_requested = key
            if self.workers < self.LIMIT:
                self.workers += 1
                try:
                    self.later(0, self._drain)
                except Exception:
                    self.workers -= 1
                    self.pending.pop()
                    del self.work[key], self.rows[key]
                    raise
            return {"ok": True, "creation": key}

    def resolve(self, key, *, retry):
        with self.lock:
            row = self.rows.get(key) if isinstance(key, str) else None
            if row is None or row["busy"] or row["ok"]:
                raise ValueError("Задача создания уже закрыта.")
            result = {"ok": True}
            if retry:
                result = self.submit(row["name"], row["version"], row["loader"],
                                     self.work[key], profile=row["profileId"])
            del self.rows[key], self.work[key]
            return result

    def _drain(self):
        while True:
            with self.lock:
                if not self.pending:
                    self.workers -= 1
                    return
                key = self.pending.popleft()
                row, work = self.rows[key], self.work[key]
            try:
                with ExitStack() as stack:
                    status = BuildStatus(self, row, self.publish, stack)
                    status("Подбираем компоненты…")
                    result = work(status)
            except Exception as exc:
                result = {"ok": False, "message": str(exc)[:350] if isinstance(exc, (ValueError, OSError))
                          else "Не удалось подготовить сборку. Повтори попытку."}
            with self.lock:
                row.update(result, busy=False, component="", progress=None)
                if row["ok"]:
                    del self.work[key]
                # Keep failures actionable. Completed rows only signal a one-time UI refresh.
                done = [k for k, r in self.rows.items() if not r["busy"] and r["ok"]]
                for old in done[:-12]:
                    del self.rows[old]
