"""Single-process Minecraft chat integration for an explicitly opened LAN world.

Only fixed records cross the per-launch directory. A picker click cannot
select an account. A verified guest handoff names only a local tunnel port.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
import queue
import re
import secrets
import stat
import tempfile
import threading
import time

from . import lifecycle, modfiles, product

_ROOT = Path(__file__).resolve().parents[1]
_JAR = _ROOT / "bundled/execution/blockharbor-vanilla-lan.jar"
_CATALOG = Path(__file__).with_name("vanilla_lan_catalog.json")
_WORLD = re.compile(rb"([1-9][0-9]{0,4}) ([0-9a-f]{32})")
_FRESH = 5


def prepare(cache, instance, natives, version, *, loader="vanilla", revision=None, guest_only=False):
    """Return a per-window channel only for an exact published client."""
    if not product.friends_paused() or not product.local_execution_enabled():
        return None
    meta = json.loads(_CATALOG.read_bytes())
    target = meta["releases"].get(version)
    if not target or loader not in {"vanilla", "forge", "fabric", "quilt", "neoforge"}:
        return None
    binding = version if loader == "vanilla" else version + "+" + loader
    if loader != "vanilla" and binding not in meta.get("loaders", {}):
        return None
    if (natives.parent != instance / ".blockharbor-natives" or natives.resolve() != natives
            or not re.fullmatch("launch-[a-zA-Z0-9_-]+", natives.name)):
        raise ValueError("Invalid launch directory")
    if revision is None:
        client = cache / "versions" / version / (version + ".jar")
    else:
        # Frozen Fabric launches read the private client copy. A newer or
        # missing cache entry cannot decide which binding may run in this JVM.
        from .execution_revision import INPUTS
        files = [row for row in revision.manifest["files"] if row["kind"] == "client"]
        if len(files) != 1:
            return None
        inputs = revision.directory / INPUTS
        client = inputs / files[0]["path"]
        if not client.resolve().is_relative_to(inputs):
            return None
    if (client.resolve() != client or not client.is_file()
            or modfiles.file_hash(client, modfiles.file_stamp(client), "sha1") != target["sha1"]):
        return None
    if _JAR.resolve() != _JAR or _JAR.stat().st_size != meta["size"]:
        raise ValueError("Missing Minecraft chat adapter")
    raw = _JAR.read_bytes()
    if hashlib.sha256(raw).hexdigest() != meta["sha256"]:
        raise ValueError("Incorrect Minecraft chat adapter")
    jar = natives / "bh-lan.jar"
    with lifecycle.guard(), jar.open("xb") as stream:
        stream.write(raw)
    return Channel(natives, "-javaagent:" + str(jar.relative_to(instance)) + "=" + binding,
                   overlay=not guest_only and _stage_overlay(natives))


def _stage_overlay(natives):
    # Isolate Steam from the shared instance and the game's java.library.path.
    # A missing runtime must never prevent Minecraft or LAN from starting.
    from . import steam_room_provider
    try:
        libraries = steam_room_provider.overlay_libraries()
        if not libraries:
            return False
        folder = natives / "bh-overlay"
        with lifecycle.guard():
            folder.mkdir(mode=0o700)
            for name, data in libraries.items():
                with (folder / name).open("xb") as stream:
                    stream.write(data)
        return True
    except (OSError, ValueError):
        return False


class Channel:
    def __init__(self, root, argument, *, overlay=False):
        self.join_key = secrets.token_bytes(32)
        self.overlay = overlay
        self.root = root
        self.argument = argument
        self._published = None

    def _read(self, suffix, *, fresh=True):
        try:
            path = self.root / ("bh-lan." + suffix)
            info = path.lstat()
            limit = 80 if suffix == "offline" else 64
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or getattr(info, "st_file_attributes", 0) & 0x400
                    or info.st_size > limit or path.resolve() != path
                    or fresh and not -1 <= time.time() - info.st_mtime <= _FRESH):
                return None
            if info.st_size == 0:
                return b""
            with path.open("rb") as stream:
                return stream.read(limit + 1)
        except OSError:
            return None

    def ready(self):
        return self._read("ready", fresh=False) == b""

    def title(self):
        return self._read("title") == b""

    def menu(self):
        nonce = self._read("menu")
        return nonce.decode("ascii") if nonce and re.fullmatch(rb"[0-9a-f]{32}", nonce) else None

    def legacy_worlds(self, menu, entries):
        # The per-JVM browser receives only local ports and plain display
        # labels. It never multicasts a listener or changes servers.dat.
        if (not self.argument.endswith(("=1.8", "=1.8.9")) or not menu
                or self.menu() != menu or self.world() is not None):
            return False
        from .steam_lan_link import _title
        lines = [f"BH18 {menu} {int(time.time() * 1000)}"]
        for title, port in entries[:16]:
            label = _title(title)
            if label and type(port) is int and 1024 <= port <= 65535:
                lines.append(f"{port} {label}")
        message = "\n".join(lines).encode("utf-8")
        signature = hmac.digest(self.join_key, message, "sha256").hex().encode("ascii")
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.root, delete=False) as out:
                temporary = Path(out.name)
                out.write(message + b"\n" + signature)
            if self.menu() != menu or self.world() is not None:
                return False
            os.replace(temporary, self.root / "bh-lan.worlds")
            return True
        except OSError:
            return False
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def join(self, menu, port):
        # A short-lived, single-use capability for this running game and menu.
        # No remote address, name, command line or credentials cross this channel.
        if (type(port) is not int or not 1024 <= port <= 65535 or type(menu) is not str
                or self.menu() != menu or self.world() is not None):
            return False
        message = f"{menu} {port} {int(time.time() * 1000)}".encode("ascii")
        signature = hmac.digest(self.join_key, message, "sha256").hex().encode("ascii")
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.root, delete=False) as out:
                temporary = Path(out.name)
                out.write(message + b" " + signature)
            if self.menu() != menu:
                return False
            os.replace(temporary, self.root / "bh-lan.join")
            return True
        except OSError:
            return False
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def cancel_join(self):
        self._remove("join")

    def world(self):
        match = _WORLD.fullmatch(self._read("world") or b"")
        if match and 1 <= int(match[1]) <= 65535:
            return int(match[1]), match[2].decode("ascii")
        return None

    def _remove(self, *suffixes):
        try:
            if self.root.resolve() != self.root:
                return
        except OSError:
            return
        for suffix in suffixes:
            try:
                (self.root / ("bh-lan." + suffix)).unlink(missing_ok=True)
            except OSError:
                pass

    def clear(self):
        if self._published is not None:
            self._remove("invite", "state", "offline")
            self._published = None

    def publish(self, world, language, online, *, reason=None):
        state = True if online else reason or False
        key = (world.port, world.source, state) if world and isinstance(world.source, str) else None
        if key == self._published:
            return
        self.clear()
        if key is None or self.world() != key[:2]:
            return
        raw = f"{world.port} {world.source} {'ru' if language == 'ru' else 'en'}".encode("ascii")
        if not online and reason in {"steam-client-not-running", "login-required", "initialization-failed",
                                     "helper-busy", "helper-missing", "unsupported-platform",
                                     "integrity-error", "disconnected"}:
            raw += b" " + reason.encode("ascii")
        target = self.root / ("bh-lan.state" if online else "bh-lan.offline")
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.root, delete=False) as out:
                temporary = Path(out.name)
                out.write(raw)
            os.replace(temporary, target)
            self._published = key
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def clicked(self, world):
        token = self._read("invite")
        if token is None:
            return False
        # A create-new file can briefly be empty before its writer closes.
        if not token:
            return False
        self._remove("invite")
        return bool(world and self._published == (world.port, world.source, True)
                    and token == world.source.encode("ascii")
                    and self.world() == (world.port, world.source) and world.valid())


class _PickerRows:
    """One immutable view per refresh. No Steam identifiers cross into the UI."""
    def __init__(self):
        self.state = "loading"
        self.rows = ()

    def __call__(self):
        return self.rows


class Invites:
    """The optional host picker sends only Steam invitations. Guests have no window."""
    def __init__(self, language, version):
        self.language, self.version = language, version
        self._dialog = self._world = self._api = None
        self._view = _PickerRows()
        self._ids = {}
        self._requests = queue.Queue(maxsize=16)

    def _close_picker(self):
        if self._dialog is not None:
            self._dialog.set()
        if self._api is not None:
            self._api.close()
        self._api = self._dialog = None
        self._ids.clear()
        self._view.rows = ()
        self._view = _PickerRows()

    def close(self):
        self._close_picker()
        self._world = None

    @staticmethod
    def _show(target, args, closed):
        def run():
            try:
                target(*args, closed)
            except (OSError, ValueError, RuntimeError):
                pass
            finally:
                closed.set()
        threading.Thread(target=run, name="bh-steam-invitation", daemon=True).start()

    def _choose(self, key, closed):
        if (closed is not self._dialog or closed.is_set()
                or not any(k == key and status in {"online", "failed"}
                           for k, _, status in self._view.rows)):
            return False
        try:
            self._requests.put_nowait((closed, key))
            return True
        except queue.Full:
            return False

    def poll(self, link, world, clicked=False):
        if world is not self._world:
            self.close()
            self._world = world
        if world is None:
            return
        if self._dialog is not None and self._dialog.is_set():
            self._close_picker()
        if self._dialog is None and self._api is None:
            if not clicked or not world.valid():
                return
            self._api = link.invite_api()
            if self._api is not None:
                self._api.open(self.version)
        # Even when both games are running, the recipient must accept in Steam.
        # A fresh identity or display name invalidates any queued selection.
        friends = self._api.friends() if self._api is not None else None
        people = sorted(friends or (), key=lambda row: (row[2] == "offline", row[1].casefold()))
        self._ids = {(uid, name): self._ids.get((uid, name)) or secrets.token_hex(12)
                     for uid, name, _ in people}
        self._view.rows = tuple((self._ids[uid, name], name, status) for uid, name, status in people)
        if self._api is None:
            self._view.state = "unavailable"
        else:
            self._view.state = "ready" if people else ("loading" if friends is None else "empty")
        if self._dialog is None:
            from .lan_invite_window import show_picker
            self._dialog = closed = threading.Event()
            self._show(show_picker, (self.language, world.port, self.version,
                        self._view, lambda key: self._choose(key, closed)), closed)
        for _ in range(16):
            try:
                origin, key = self._requests.get_nowait()
            except queue.Empty:
                break
            if origin is not self._dialog or origin.is_set() or not world.valid():
                continue
            for (target, _), current in self._ids.items():
                if current == key:
                    self._api.send(target)
                    break
