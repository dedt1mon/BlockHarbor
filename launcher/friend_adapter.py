"""Development e4steam handshake between one Minecraft window and its launcher.

Only a verified local game may hold the connect screen, share its own world
or resume the guest's previous selection. No URLs, file paths or mod names
are accepted from the loopback protocol. Never persist an invite address.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import hmac
from pathlib import Path
import re
import secrets
import socket
import sqlite3
import threading
import time

from . import (build_errors, e4steam, friend_join, friend_mods, friend_preflight,
               friend_session, lifecycle, privacy, private_mods, product, steam_bridge_endpoint)

_JAR = Path(__file__).resolve().parents[1] / "bundled/execution/blockharbor-friend-sync.jar"
_SHA256 = "fd48bfadc56bb4205eb63e6b51125384a42bfe041e6afa68ffed12a7c49c0144"
_ERRORS = (OSError, ValueError, RuntimeError, sqlite3.Error)
_PASS, _WAIT = b"PASS\n", b"WAIT\n"


@dataclass(frozen=True, repr=False)
class Selection:
    endpoint: str
    hashes: tuple
    until: float = field(default_factory=lambda: time.monotonic() + 600)


def prepare(instance, natives, version, loader, revision=None):
    if (not product.profile().development or not product.local_execution_enabled()
            or not friend_preflight.eligible(version, loader)
            or e4steam.release_info(version, loader)["coreVersion"] != "0.3.8"):
        return None
    if (natives.parent != instance / ".blockharbor-natives" or natives.resolve() != natives
            or not re.fullmatch("launch-[a-zA-Z0-9_-]+", natives.name)):
        raise ValueError("Invalid launch directory")
    if revision is not None and revision.mod_inputs:
        from . import execution_mods, execution_revision
        mods = revision.directory / execution_revision.INPUTS / execution_mods.DIRECTORY
    else:
        mods = e4steam._mods_folder(instance)
    core = next(a for a in e4steam._plan(version, loader) if a.role == "core")
    if mods.resolve() != mods or not e4steam._verified(mods / core.filename, core):
        return None
    if _JAR.resolve() != _JAR or not 0 < _JAR.stat().st_size <= 1024**2:
        raise ValueError("Invalid mod sync adapter")
    raw = _JAR.read_bytes()
    if hashlib.sha256(raw).hexdigest() != _SHA256:
        raise ValueError("Invalid mod sync adapter")
    jar = natives / "bh-friend.jar"
    with jar.open("xb") as stream:
        stream.write(raw)
    return Channel("-javaagent:" + str(jar.relative_to(instance)))


@dataclass(eq=False, repr=False)
class _Lease:
    role: str
    endpoint: str
    nonce: str
    until: float
    state: bytes = _WAIT
    refreshed: threading.Event = field(default_factory=threading.Event)


class Channel:
    def __init__(self, argument):
        self.argument = argument
        self.key = secrets.token_hex(32)
        self.stopped = threading.Event()
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            self.listener.bind(("127.0.0.1", 0))
            self.listener.listen(4)
            self.listener.settimeout(.4)
        except BaseException:
            self.listener.close()
            raise
        self.current = self.worker = self.resume = self.returning = None

    def environment(self, inherited, returning):
        result = {k: v for k, v in inherited.items() if not k.upper().startswith("BH_SYNC_")}
        result.update(BH_SYNC_PORT=str(self.listener.getsockname()[1]), BH_SYNC_KEY=self.key,
                      BH_SYNC_RESUME="1" if returning else "0")
        return result

    def attach(self, app, process, identity, profile, folder, restart, resume):
        self.app, self.process, self.identity = app, process, dict(identity)
        self.pid, self.folder = profile["id"], folder
        self.version, self.loader = profile["version"], profile["loader"]
        self.restart = restart
        if isinstance(getattr(resume, "selection", None), Selection):
            self.resume = resume
        self.scan = friend_join._background(lambda: friend_mods.inventory(
            self.folder, self.version, self.loader))
        threading.Thread(target=self._listen, name="bh-friend-window", daemon=True).start()

    def close(self):
        self.stopped.set()
        self.listener.close()

    def _running(self):
        return not self.stopped.is_set() and not self.app.closing.is_set() and self.process.poll() is None

    def _active(self, lease):
        return self.current is lease and time.monotonic() < lease.until and self._running()

    def _listen(self):
        try:
            while self._running():
                try:
                    client, _ = self.listener.accept()
                    with client:
                        client.settimeout(.6)
                        line = b""
                        while len(line) < 208 and b"\n" not in line:
                            block = client.recv(208 - len(line))
                            if not block:
                                break
                            line += block
                        if (line.endswith(b"\n") and hmac.compare_digest(line[:65], (self.key + " ").encode())
                                and steam_bridge_endpoint.owns_connection(self.identity, client)):
                            client.sendall(self._request(line[65:-1].decode("ascii")))
                except _ERRORS:
                    if self.listener.fileno() < 0:
                        break
        finally:
            self.close()

    def _request(self, text):
        now = time.monotonic()
        if text == "TITLE":
            ticket, self.resume = self.resume, None
            if (ticket and ticket.selection.until > now and self.current is None
                    and self.scan.done() and not self.scan.exception()
                    and ticket.required.issubset(self.scan.result())):
                self.returning = ticket.selection.endpoint
                return ("JOIN " + self.returning + "\n").encode("ascii")
            # Allow a cold disk to finish inventory before issuing the single return.
            if ticket and not self.scan.done():
                self.resume = ticket
                return _WAIT
            return _PASS
        parts = text.split(" ")
        if len(parts) == 2 and parts[0] == "CANCEL":
            if self.current and self.current.role == "JOIN" and self.current.nonce == parts[1]:
                self.current = None
            return _PASS
        if len(parts) == 2 and parts[0] == "HOST":
            role, nonce, endpoint = "HOST", "", parts[1]
        elif len(parts) == 3 and parts[0] == "JOIN" and re.fullmatch("[0-9a-f]{32}", parts[1]):
            role, nonce, endpoint = parts
        else:
            return _PASS
        friend_session.owner(endpoint)  # exact canonical, bounded Steam world address
        self.resume = None
        previous = self.current
        if (previous and (previous.role, previous.nonce, previous.endpoint) == (role, nonce, endpoint)
                and now < previous.until and (nonce or self.worker.is_alive())):
            previous.until = now + (4 if role == "HOST" else 1.6)
            previous.refreshed.set()
            return previous.state if nonce else _PASS
        self.current = None  # revoke the previous window selection before accepting another
        returning, self.returning = self.returning, None
        if nonce and returning == endpoint:
            # No second restart loop, even if the host changed its files.
            return _PASS
        lease = self.current = _Lease(role, endpoint, nonce, now + (4 if role == "HOST" else 1.6))
        previous_worker = self.worker
        self.worker = threading.Thread(target=self._run, args=(lease, previous_worker),
                                       name="bh-friend-preflight", daemon=True)
        self.worker.start()
        return _WAIT if nonce else _PASS

    def _run(self, lease, previous):
        active = lambda: self._active(lease)
        handed_off = False
        private = ()
        try:
            if previous is not None:
                while previous.is_alive() and active():
                    previous.join(.15)
            if not active():
                return
            with lifecycle.bind(self.app.scope):
                mine = self.scan.result(timeout=60)
                if not active():
                    return
                if lease.role == "HOST":
                    friend_session.serve(self.app, self.folder, self.version, self.loader, lease.endpoint, active)
                    return
                result = friend_session.fetch(self.app, self.folder, self.version, self.loader,
                                              lease.endpoint, active, lambda message: None)
                if result is None:
                    return
                manifest, private = result
                if not active():
                    return
                missing = tuple(sorted(set(manifest) - set(mine)))
                if not missing:
                    return
                # fetch already filtered server-only files. The normal install
                # transaction rechecks the authority for every missing digest.
                friend_mods._validate_manifest(manifest, self.loader)
                if len(missing) > friend_mods.MAX_MISSING or any(item.digest not in missing for item in private):
                    raise ValueError("Состав модов изменился. Повтори подключение.")
                wanted = frozenset(mine) | frozenset(missing)
                ticket = friend_join.ReturnToWorld(Selection(lease.endpoint, manifest), wanted, private)

                def selected():
                    return active() and (not private or privacy.private_mods_enabled(self.app.store))

                # A slow network lookup may outlast the connect screen. Require
                # another live heartbeat from the same JVM before WM_CLOSE.
                lease.refreshed.clear()
                if lease.refreshed.wait(1.5) and selected():
                    self.restart(ticket, mine, selected)
                    handed_off = True
        except lifecycle.OperationCancelled:
            pass
        except Exception as exc:
            if active():
                # Never include an OS exception, transport message or an invite token.
                reason = str(exc) if isinstance(exc, ValueError) else ""
                if not re.fullmatch(r"[А-ЯЁ][^\r\n]{0,300}", reason) or re.search(
                        r"(?i)\.steam|[a-f0-9]{16}|://|[\\/]", reason):
                    reason = "Не удалось завершить сверку модов через Steam."
                try:
                    build_errors.record_friend_mods(self.app.store, self.pid, reason)
                    self.app.experience.notify(reason, "warning")
                except _ERRORS:
                    pass
        finally:
            if not handed_off:
                private_mods.release(private)
                lease.state = _PASS
