"""Owned Vanilla games, fresh LAN discovery and private Quick Play requests.

No process ID, port, filesystem path or server address comes from an HTTP
request. A LAN log line is only a hint; GameEndpoint proves socket ownership.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import time

from . import sessions
from .steam_bridge_endpoint import GameEndpoint

VERSION = "1.21.1"
RUN_ID = re.compile(r"[a-f0-9]{32}\Z")
LOOPBACK = re.compile(r"127\.0\.0\.1:([1-9][0-9]{0,4})\Z")
LAN_LINE = re.compile(rb"^\[\d{2}:\d{2}:\d{2}\] \[(?:Render thread|Server thread)/INFO\]: Started serving on ([1-9][0-9]{0,4})\r?$")
MAX_LOG = 512 * 1024
PREFIX = 4096


class GameUnavailable(ValueError):
    """A stable, non-secret reason code, translated by the GUI service."""


def require_profile(app, profile_id, *, guest=False):
    profile = app.store.profile(profile_id)
    if (profile["version"], profile["loader"]) != (VERSION, "vanilla"):
        raise GameUnavailable("steam-game-version")
    if app.store.get("mode", "local") not in {"local", "direct"}:
        raise GameUnavailable("steam-game-mode")
    if guest and app.profile_running(profile_id):
        raise GameUnavailable("steam-guest-already-running")
    return profile


def _ordinary(path, *, directory=False, missing=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        if missing:
            return None
        raise GameUnavailable("steam-game-log-unavailable") from None
    if (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400
            or path.resolve() != path
            or not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))):
        raise GameUnavailable("steam-game-path-redirected")
    return info


@dataclass(frozen=True)
class LanLogMark:
    folder: Path
    created_ns: int
    identity: tuple | None
    size: int
    prefix: bytes

    @classmethod
    def capture(cls, folder):
        folder = Path(folder).resolve()
        _ordinary(folder, directory=True)
        logs = folder / "logs"
        if _ordinary(logs, directory=True, missing=True) is None:
            return cls(folder, time.time_ns(), None, 0, b"")
        path = logs / "latest.log"
        info = _ordinary(path, missing=True)
        if info is None:
            return cls(folder, time.time_ns(), None, 0, b"")
        with path.open("rb") as source:
            prefix = source.read(PREFIX)
        return cls(folder, time.time_ns(), (info.st_dev, info.st_ino), info.st_size, prefix)

    def ports(self):
        logs = self.folder / "logs"
        if _ordinary(logs, directory=True, missing=True) is None:
            return ()
        path = logs / "latest.log"
        info = _ordinary(path, missing=True)
        if info is None:
            return ()
        # A replaced/truncated file must have been written after the pre-launch
        # mark. An append uses its byte boundary, never an older LAN line.
        with path.open("rb") as source:
            prefix = source.read(len(self.prefix))
            same = self.identity == (info.st_dev, info.st_ino) and prefix == self.prefix and info.st_size >= self.size
            if not same and info.st_mtime_ns < self.created_ns:
                return ()
            start = self.size if same else 0
            bounded = max(start, info.st_size - MAX_LOG)
            source.seek(bounded)
            raw = source.read(MAX_LOG)
            if bounded > start:
                raw = raw.partition(b"\n")[2]
        ports = []
        for line in raw.splitlines():
            match = LAN_LINE.fullmatch(line)
            if match and 1 <= int(match[1]) <= 65535:
                value = int(match[1])
                if value not in ports:
                    ports.append(value)
        return tuple(ports)


@dataclass(frozen=True)
class OwnedGame:
    app: object
    coordinator: object
    run_id: str
    profile_id: str
    profile_name: str
    slot: int
    folder: Path
    process: subprocess.Popen
    identity: dict
    log_mark: LanLogMark | None

    @classmethod
    def inspect(cls, app, run_id):
        if type(run_id) is not str or not RUN_ID.fullmatch(run_id):
            raise GameUnavailable("steam-game-not-owned")
        coordinator = app.coordinator
        with app.process_lock, coordinator.record_lock:
            run, tracked, claim = app.launch_runs.get(run_id), app.games.get(run_id), coordinator.claims.get(run_id)
            if (app.closing.is_set() or coordinator.closed or not isinstance(run, dict)
                    or not isinstance(tracked, tuple) or len(tracked) != 2 or not isinstance(claim, dict)
                    or claim.get("stage") != "game" or claim.get("profile") != run.get("profile")
                    or claim.get("slot") != run.get("slot")):
                raise GameUnavailable("steam-game-not-owned")
            process, identity = tracked[0], claim.get("process")
            if (not isinstance(process, subprocess.Popen) or not isinstance(identity, dict)
                    or type(identity.get("pid")) is not int or type(identity.get("birth")) is not str
                    or identity["birth"] in {"", "unknown"} or process.pid != identity["pid"]
                    or process.poll() is not None or sessions.process_identity(process.pid) != identity):
                raise GameUnavailable("steam-game-not-owned")
            profile_id, slot = run["profile"], run["slot"]
            folder, mark = Path(run["folder"]).resolve(), run.get("steamLogMark")
        profile = require_profile(app, profile_id)
        owned = cls(app, coordinator, run_id, profile_id, profile["name"], slot, folder, process,
                    dict(identity), mark if isinstance(mark, LanLogMark) and mark.folder == folder else None)
        if not owned.valid():
            raise GameUnavailable("steam-game-not-owned")
        return owned

    def valid(self):
        app, coordinator = self.app, self.coordinator
        if app.closing.is_set() or app.coordinator is not coordinator:
            return False
        with app.process_lock, coordinator.record_lock:
            run, tracked, claim = app.launch_runs.get(self.run_id), app.games.get(self.run_id), coordinator.claims.get(self.run_id)
            valid = (not coordinator.closed and isinstance(run, dict) and isinstance(tracked, tuple)
                     and len(tracked) == 2 and tracked[0] is self.process and self.process.poll() is None
                     and run.get("profile") == self.profile_id and run.get("slot") == self.slot
                     and Path(run.get("folder", "")).resolve() == self.folder and isinstance(claim, dict)
                     and claim.get("stage") == "game" and claim.get("process") == self.identity
                     and claim.get("profile") == self.profile_id and claim.get("slot") == self.slot)
        return valid and sessions.process_identity(self.process.pid) == self.identity

    def endpoint(self):
        if self.log_mark is None or not self.valid():
            raise GameUnavailable("steam-game-log-unavailable")
        found = []
        for port in self.log_mark.ports():
            try:
                found.append(OwnedGameEndpoint(self, port))
            except ValueError:
                continue
        if len(found) > 1:
            raise GameUnavailable("steam-game-ambiguous")
        return found[0] if found else None


class OwnedGameEndpoint(GameEndpoint):
    def __init__(self, game, port):
        self.game = game
        super().__init__(game.coordinator, game.run_id, port)

    def valid(self):
        return self.game.valid() and super().valid() and self.game.valid()


def selected_game(app, profile_id):
    require_profile(app, profile_id)
    with app.process_lock:
        candidates = [run_id for run_id in app.games if app.launch_runs.get(run_id, {}).get("profile") == profile_id]
    owned = []
    for run_id in candidates:
        try:
            owned.append(OwnedGame.inspect(app, run_id))
        except (GameUnavailable, OSError):
            continue
    if len(owned) != 1:
        raise GameUnavailable("steam-game-ambiguous" if owned else "steam-game-not-running")
    return owned[0]


@dataclass(frozen=True)
class QuickPlay:
    folder: Path
    address: str
    relative_log: str
    created_ns: int
    valid: object

    @classmethod
    def prepare(cls, folder, address, valid):
        match = LOOPBACK.fullmatch(address) if type(address) is str else None
        if not match or not 1 <= int(match[1]) <= 65535 or not callable(valid) or not valid():
            raise GameUnavailable("steam-guest-connection-lost")
        folder = Path(folder).resolve()
        _ordinary(folder, directory=True)
        logs = folder / ".blockharbor-steam-session"
        if _ordinary(logs, directory=True, missing=True) is None:
            logs.mkdir()
        relative = ".blockharbor-steam-session/" + secrets.token_hex(16) + ".json"
        if os.path.lexists(folder / relative):
            raise GameUnavailable("steam-game-path-redirected")
        return cls(folder, address, relative, time.time_ns(), valid)

    def options(self, instance, record):
        if (Path(instance).resolve() != self.folder or record.get("version") != VERSION
                or record.get("loader") != "vanilla" or not self.valid()):
            raise GameUnavailable("steam-guest-connection-lost")
        # Mojang's Quick Play command line is supported by launcher-lib 8.0.
        # https://www.minecraft.net/en-us/article/minecraft-snapshot-23w14a
        # https://minecraft-launcher-lib.readthedocs.io/en/stable/modules/command.html
        return {"quickPlayMultiplayer": self.address, "quickPlayPath": self.relative_log}

    def verify_command(self, command):
        _ordinary(self.folder / ".blockharbor-steam-session", directory=True)
        if os.path.lexists(self.folder / self.relative_log):
            raise GameUnavailable("steam-game-path-redirected")
        for flag, expected in (("--quickPlayMultiplayer", self.address), ("--quickPlayPath", self.relative_log)):
            positions = [n for n, arg in enumerate(command) if arg == flag]
            if len(positions) != 1 or positions[0] + 1 >= len(command) or command[positions[0] + 1] != expected:
                raise GameUnavailable("steam-quick-play-unavailable")
        if not self.valid():
            raise GameUnavailable("steam-guest-connection-lost")

    def login_received(self, game):
        """Accept only this launch's own Vanilla login receipt, never a TCP count.

        Official 1.21.1 client SHA1 30c73b1c5da787909b2f73340419fdf13b9def88:
        QuickPlayLog's flat entry codec is written asynchronously after
        ClientPacketListener.handleLogin creates the client world. It proves a
        server login, not that rendering has finished or two-PC acceptance ran.
        """
        if game.folder != self.folder or not game.valid() or not self.valid():
            return False
        path = self.folder / self.relative_log
        try:
            _ordinary(path.parent, directory=True)
            info = _ordinary(path, missing=True)
            if info is None or not 0 < info.st_size <= 65536 or info.st_mtime_ns < self.created_ns:
                return False
            with path.open("rb") as source:
                raw = source.read(65537)
            if len(raw) > 65536:
                return False
            def unique(rows):
                value = {}
                for key, item in rows:
                    if key in value:
                        raise ValueError("duplicate receipt key")
                    value[key] = item
                return value
            value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
            if not isinstance(value, list) or len(value) != 1 or not isinstance(value[0], dict):
                return False
            entry = value[0]
            if (set(entry) != {"type", "id", "name", "lastPlayedTime", "gamemode"}
                    or entry["type"] != "multiplayer" or entry["id"] != self.address
                    or type(entry["name"]) is not str or len(entry["name"]) > 512
                    or entry["gamemode"] not in {"survival", "creative", "adventure", "spectator"}
                    or type(entry["lastPlayedTime"]) is not str
                    or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?Z", entry["lastPlayedTime"])):
                return False
            played = datetime.fromisoformat(entry["lastPlayedTime"].replace("Z", "+00:00")).timestamp()
            return self.created_ns / 1e9 <= played <= time.time() + 5 and game.valid() and self.valid()
        except (OSError, ValueError, UnicodeError, RecursionError, OverflowError):
            # Mojang writes after deleting the old file, so a partial or absent
            # asynchronous receipt is normal and never upgrades the UI state.
            return False
