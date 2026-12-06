"""Windows developer launcher for one explicitly selected, owned Vanilla LAN run.

This is a source-only development tool. It neither enables the production Steam
capability nor imports ownership from another window's on-disk session records.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shlex
import stat
import struct
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import main as launcher_main
from launcher import sessions
from launcher.steam_bridge_endpoint import GameEndpoint
from launcher.steam_bridge_session import DevelopmentSession, inspect_build
from launcher.store import Store

MINECRAFT_VERSION = "1.21.1"
MAX_COMMAND = 1024
CLOSE_SECONDS = 10


def _data_root(directory):
    """Allow Windows short names while rejecting actual redirected components."""
    supplied = Path(directory).absolute()
    # resolve() expands legitimate Windows 8.3/case aliases as well as links.
    # Inspect the supplied spelling first, including components before '..',
    # so canonicalization cannot conceal a symlink or directory junction.
    missing_parent = None
    for part in reversed((supplied, *supplied.parents)):
        try:
            info = part.lstat()
        except FileNotFoundError as error:
            if part != supplied and missing_parent is None:
                missing_parent = error
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("Choose a development folder without redirected path components")
    root = supplied.resolve()
    normal = launcher_main.default_root().resolve()
    if root.is_relative_to(normal) or normal.is_relative_to(root):
        raise ValueError("Choose a new, unredirected development folder outside normal launcher data")
    # A nonexistent parent must not be erased by resolve('missing/../new').
    # The caller creates only the final directory, never a parent hierarchy.
    if missing_parent is not None:
        raise missing_parent
    if not stat.S_ISDIR(supplied.parent.lstat().st_mode):
        raise NotADirectoryError("The development data parent must be an existing directory")
    return root


def prepare_data(directory, nickname):
    """Create new isolated metadata; never reuse or alter an existing data root."""
    if type(nickname) is not str or not re.fullmatch(r"[A-Za-z0-9_]{3,16}", nickname):
        raise ValueError("Choose a local nickname with 3–16 ASCII letters, digits or underscores")
    root = _data_root(directory)
    # mkdir is exclusive, including an existing empty directory or dangling link.
    # Keep any partially initialized folder on failure; never delete user files.
    root.mkdir()
    store = Store(root)
    store.create("Steam LAN dev · Vanilla " + MINECRAFT_VERSION, MINECRAFT_VERSION, "vanilla")
    store.set_many({
        "starterPending": "0", "mode": "local", "nickname": nickname,
        "steamAutoStart": "0", "autoUpdate": "0", "checkUpdatesOnStart": "0",
    })
    return root


class WindowsConsole:
    """Poll the owning Windows console instead of leaving input() blocked on X."""
    def __init__(self, output):
        if sys.platform != "win32" or sys.stdin is None or not sys.stdin.isatty():
            raise ValueError("Run this developer tool in an interactive Windows terminal")
        import msvcrt
        self._keys, self._output = msvcrt, output

    def read(self, stopped):
        self._output.write("steam-game> ")
        self._output.flush()
        chars, overflow, special = [], False, False
        while not stopped.wait(0.05):
            if not self._keys.kbhit():
                continue
            char = self._keys.getwch()
            if special:
                special = False
                continue
            if char in ("\x00", "\xe0"):
                special = True
            elif char in ("\x03", "\x04", "\x1a"):
                raise EOFError
            elif char in ("\r", "\n"):
                self._output.write("\n")
                self._output.flush()
                if overflow:
                    raise ValueError("Developer command exceeds 1024 characters")
                return "".join(chars)
            elif char == "\b":
                if chars and not overflow:
                    chars.pop()
                    self._output.write("\b \b")
                    self._output.flush()
            elif char.isprintable():
                if len(chars) < MAX_COMMAND and not overflow:
                    chars.append(char)
                    self._output.write(char)
                    self._output.flush()
                else:
                    overflow = True
        raise EOFError


class GameConsole:
    """Own one helper for this actual App, with no public control endpoint."""
    def __init__(self, app, directory, *, development=False, console=None, output=None):
        if development is not True or not isinstance(app, launcher_main.App):
            raise ValueError("An explicit development session and the actual launcher App are required")
        if app.closing.is_set():
            raise ValueError("The launcher window is closing")
        self.app = app
        self._coordinator = app.coordinator
        self.output = sys.stdout if output is None else output
        self.console = WindowsConsole(self.output) if console is None else console
        self.stopped = threading.Event()
        self.closed = threading.Event()
        self._close_error = None
        self.session = DevelopmentSession(directory, development=True)
        self._remove_cancel = app.scope.on_cancel(self.stopped.set)
        self._cleanup = threading.Thread(target=self._finish, name="steam-game-close", daemon=True)
        self._worker = threading.Thread(target=self._run, name="steam-game-console", daemon=True)
        try:
            self._cleanup.start()
            self._worker.start()
        except BaseException:
            self.stopped.set()
            if self._cleanup.ident is not None:
                # An idempotent second session.close() may return while its
                # first caller is still stopping the helper. Await that owner.
                self.close()
            else:
                try:
                    self.session.close()
                finally:
                    self._remove_cancel()
                    self.closed.set()
            raise

    def _require_open(self):
        if self.stopped.is_set() or self.app.closing.is_set():
            raise ValueError("The developer launcher is closing")

    def _owned_game(self, run_id):
        self._require_open()
        if type(run_id) is not str or not re.fullmatch(r"[a-f0-9]{32}", run_id):
            raise ValueError("Select a run ID from this console's games command")
        app = self.app
        coordinator = self._coordinator
        if app.coordinator is not coordinator:
            raise ValueError("The launcher coordinator changed")
        # Match App._track_game's lock order. Never manufacture a claim, accept
        # a PID, or use active_runs(): that API also includes other windows.
        with app.process_lock, coordinator.record_lock:
            run = app.launch_runs.get(run_id)
            tracked = app.games.get(run_id)
            claim = coordinator.claims.get(run_id)
            if (coordinator.closed or not isinstance(run, dict)
                    or not isinstance(tracked, tuple) or len(tracked) != 2
                    or not isinstance(claim, dict) or claim.get("stage") != "game"
                    or claim.get("profile") != run.get("profile")
                    or claim.get("slot") != run.get("slot")):
                raise ValueError("The selected run is not an active game owned by this window")
            process = tracked[0]
            identity = claim.get("process")
            if (not isinstance(process, subprocess.Popen)
                    or not isinstance(identity, dict) or type(identity.get("pid")) is not int
                    or type(identity.get("birth")) is not str
                    or identity["birth"] in ("", "unknown")
                    or getattr(process, "pid", None) != identity["pid"]
                    or process.poll() is not None
                    or sessions.process_identity(process.pid) != identity):
                raise ValueError("The selected game's process identity is no longer live")
            identity = dict(identity)
            profile_id, slot = run["profile"], run["slot"]
        profile = app.store.profile(profile_id)
        if profile["loader"] != "vanilla" or profile["version"] != MINECRAFT_VERSION:
            raise ValueError("This developer stage hosts only Vanilla " + MINECRAFT_VERSION)
        details = {"runId": run_id, "profileId": profile_id, "name": profile["name"],
                   "version": profile["version"], "loader": profile["loader"], "slot": slot}
        return details, process, identity

    def games(self):
        self._require_open()
        with self.app.process_lock:
            run_ids = tuple(self.app.games)
        rows = []
        for run_id in run_ids:
            try:
                rows.append(self._owned_game(run_id)[0])
            except (ValueError, OSError):
                continue
        return rows

    def host_game(self, run_id, port):
        details, process, identity = self._owned_game(run_id)
        self._require_open()
        app, coordinator = self.app, self._coordinator
        endpoint = GameEndpoint(coordinator, run_id, port)

        def same_run():
            if self.stopped.is_set() or app.closing.is_set() or app.coordinator is not coordinator:
                return False
            with app.process_lock, coordinator.record_lock:
                tracked = app.games.get(run_id)
                run = app.launch_runs.get(run_id)
                claim = coordinator.claims.get(run_id)
                return (not coordinator.closed and isinstance(tracked, tuple) and len(tracked) == 2
                        and tracked[0] is process and process.poll() is None
                        and isinstance(run, dict) and run.get("profile") == details["profileId"]
                        and run.get("slot") == details["slot"] and isinstance(claim, dict)
                        and claim.get("stage") == "game" and claim.get("process") == identity
                        and claim.get("profile") == details["profileId"] and claim.get("slot") == details["slot"])

        def valid():
            # Preserve both the exact App/Popen binding and GameEndpoint's OS
            # socket/PID-birth proof before, after and throughout every stream.
            return same_run() and endpoint.valid() and same_run()

        return self.session.host(endpoint.port, valid)

    def command(self, line):
        self._require_open()
        if type(line) is not str or len(line) > MAX_COMMAND:
            raise ValueError("Developer command exceeds its bound")
        words = shlex.split(line)
        if not words:
            return None
        command = words[0]
        if command == "games" and len(words) == 1:
            return self.games()
        if command == "status" and len(words) == 1:
            return self.session.snapshot()
        if command == "events" and len(words) == 1:
            return self.session.events()
        if command == "friends" and len(words) == 1:
            self.session.friends()
            return "Requested; inspect status/events."
        if command == "host-game" and len(words) == 3:
            self.host_game(words[1], int(words[2]))
            return "Creating a private room for the selected owned Vanilla LAN endpoint."
        if command == "invite" and len(words) == 2:
            self.session.invite(int(words[1]))
            return "Invitation requested for this selected friend."
        if command == "join" and len(words) == 2:
            self.session.join(int(words[1]))
            return "Join requested; use status for the loopback address after readiness."
        if command == "revoke" and len(words) == 2:
            self.session.revoke(int(words[1]))
            return "Selected peer revoked."
        if command == "close" and len(words) == 1:
            self.session.close_room()
            return "Room closing; Minecraft is unchanged. Wait for idle before hosting again."
        if command == "quit" and len(words) == 1:
            self.stopped.set()
            self.app.request_close()
            return None
        raise ValueError("Unknown command or unexpected arguments")

    def _run(self):
        try:
            print("Development App ID 480; production capability remains disabled.", file=self.output, flush=True)
            print("Use this source window to launch Vanilla and Open to LAN.", file=self.output, flush=True)
            print("Commands: games, status, events, friends, host-game RUN_ID PORT,", file=self.output, flush=True)
            print("invite STEAM_ID, join LOBBY_ID, revoke STEAM_ID, close, quit.", file=self.output, flush=True)
            while not self.stopped.is_set():
                try:
                    result = self.command(self.console.read(self.stopped))
                    if result is not None:
                        print(json.dumps(result, ensure_ascii=False, indent=2), file=self.output, flush=True)
                except (ValueError, RuntimeError, OSError) as error:
                    print("Command failed:", error, file=self.output, flush=True)
        except (EOFError, KeyboardInterrupt):
            pass
        finally:
            self.stopped.set()
            self.app.request_close()

    def _finish(self):
        self.stopped.wait()
        try:
            self.session.close()
        except BaseException as error:
            self._close_error = error
        finally:
            self._remove_cancel()
            self.closed.set()

    def close(self):
        self.stopped.set()
        deadline = time.monotonic() + CLOSE_SECONDS
        if not self.closed.wait(CLOSE_SECONDS):
            raise RuntimeError("Steam developer helper did not stop before its deadline")
        for thread in (self._worker, self._cleanup):
            if thread is not threading.current_thread() and thread.ident is not None:
                thread.join(max(0, deadline - time.monotonic()))
        if self._close_error is not None:
            raise RuntimeError("Steam developer cleanup failed") from self._close_error
        if self._worker.is_alive() or self._cleanup.is_alive():
            raise RuntimeError("Steam developer console did not stop before its deadline")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--development-480", action="store_true", required=True)
    parser.add_argument("--build", type=Path, required=True, help="Existing verified Windows development helper")
    parser.add_argument("--data", type=Path, required=True, help="New isolated data folder; must not exist")
    parser.add_argument("--nickname", required=True, help="Distinct local player name for this participant")
    args = parser.parse_args(argv)
    if sys.platform != "win32" or struct.calcsize("P") != 8:
        raise ValueError("This developer launcher targets 64-bit Windows")
    console = WindowsConsole(sys.stdout)
    inspect_build(args.build)
    root = prepare_data(args.data, args.nickname)
    launcher_main.run(["--data", str(root)], service_factory=lambda app: GameConsole(
        app, args.build, development=args.development_480, console=console,
    ))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
    except (ValueError, RuntimeError, OSError) as error:
        print("Steam game development session unavailable:", error, file=sys.stderr)
        raise SystemExit(1)
