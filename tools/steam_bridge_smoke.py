"""Explicit Steamworks 480 developer session; never used by launcher HTTP routes."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import socket
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from launcher.sessions import process_identity
from launcher.steam_bridge_endpoint import owns_listener
from launcher.steam_bridge_session import DevelopmentSession


class EchoService:
    """An owned, loopback-only test target, not an unverified Minecraft server."""
    def __init__(self):
        self.stop = threading.Event()
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(4)
        self.listener.settimeout(0.2)
        self.port = self.listener.getsockname()[1]
        self.identity = process_identity(os.getpid())
        self.lock = threading.Lock()
        self.connections = set()
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def valid(self):
        return not self.stop.is_set() and owns_listener(self.identity, self.port)

    def _serve(self):
        while not self.stop.is_set():
            try:
                connection, _ = self.listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with self.lock:
                if len(self.connections) >= 4:
                    connection.close()
                    continue
                self.connections.add(connection)
            threading.Thread(target=self._echo, args=(connection,), daemon=True).start()

    def _echo(self, connection):
        try:
            connection.settimeout(0.5)
            while not self.stop.is_set():
                try:
                    data = connection.recv(16384)
                except socket.timeout:
                    continue
                if not data:
                    connection.shutdown(socket.SHUT_WR)
                    return
                connection.sendall(data)
        except OSError:
            pass
        finally:
            connection.close()
            with self.lock:
                self.connections.discard(connection)

    def close(self):
        self.stop.set()
        self.listener.close()
        with self.lock:
            connections = list(self.connections)
        for connection in connections:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            connection.close()
        self.thread.join(timeout=1)


def probe(address, size=256 * 1024):
    """Checks real returned bytes; successful IPC/Steam send alone is insufficient."""
    if type(size) is not int or not 1 <= size <= 8 * 1024 * 1024:
        raise ValueError("Probe size must be between 1 byte and 8 MiB")
    host, port = address.rsplit(":", 1)
    if host != "127.0.0.1":
        raise ValueError("Only the joined room's loopback endpoint is accepted")
    data = (bytes(range(256)) * ((size + 255) // 256))[:size]
    started = time.monotonic()
    errors = []
    with socket.create_connection((host, int(port)), timeout=20) as connection:
        connection.settimeout(20)
        def send():
            try:
                connection.sendall(data)
                connection.shutdown(socket.SHUT_WR)
            except OSError as error:
                errors.append(error)
        sender = threading.Thread(target=send, daemon=True)
        sender.start()
        digest = hashlib.sha256()
        received = 0
        try:
            while True:
                block = connection.recv(16384)
                if not block:
                    break
                received += len(block)
                if received > size:
                    raise ValueError("Echo target returned unexpected extra data")
                digest.update(block)
        finally:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            sender.join(timeout=1)
    if errors or received != size or digest.digest() != hashlib.sha256(data).digest():
        raise RuntimeError("Echo payload/EOF verification failed")
    return {"verifiedBytes": received, "seconds": round(time.monotonic() - started, 4),
            "sha256": digest.hexdigest(), "scope": "explicit echo test; not Minecraft acceptance"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--development-480", action="store_true", required=True)
    parser.add_argument("--build", type=Path, required=True)
    args = parser.parse_args(argv)
    echo = None
    session = DevelopmentSession(args.build, development=args.development_480)
    print("Development App ID 480. Production capability is disabled.")
    print("Commands: status, events, friends, host-test, invite STEAM_ID, join LOBBY_ID,")
    print("probe [BYTES], revoke STEAM_ID, close, quit. No invitation is sent automatically.")
    try:
        while True:
            try:
                words = shlex.split(input("steam-dev> "))
                if not words:
                    continue
                command = words[0]
                if command == "quit":
                    break
                if command == "status" and len(words) == 1:
                    print(json.dumps(session.snapshot(), ensure_ascii=False, indent=2))
                elif command == "events" and len(words) == 1:
                    print(json.dumps(session.events(), ensure_ascii=False, indent=2))
                elif command == "friends" and len(words) == 1:
                    session.friends(); print("Requested; use status/events to read the result.")
                elif command == "host-test" and len(words) == 1:
                    if echo is not None:
                        raise ValueError("Close the previous test room first")
                    echo = EchoService()
                    try:
                        session.host(echo.port, echo.valid)
                    except Exception:
                        echo.close(); echo = None
                        raise
                    print("Creating a private room for the owned echo service.")
                elif command == "invite" and len(words) == 2:
                    session.invite(int(words[1])); print("Invitation requested for this selected friend.")
                elif command == "join" and len(words) == 2:
                    session.join(int(words[1])); print("Join requested; inspect events/status for readiness.")
                elif command == "probe" and len(words) <= 2:
                    address = session.snapshot()["address"]
                    if not address:
                        raise ValueError("Join a friend's host-test room first")
                    print(json.dumps(probe(address, int(words[1]) if len(words) == 2 else 262144), indent=2))
                elif command == "revoke" and len(words) == 2:
                    session.revoke(int(words[1]))
                elif command == "close" and len(words) == 1:
                    session.close_room()
                    if echo is not None:
                        echo.close(); echo = None
                else:
                    raise ValueError("Unknown command or unexpected arguments")
            except (ValueError, RuntimeError, OSError) as error:
                print("Command failed:", error)
    except (EOFError, KeyboardInterrupt):
        pass
    finally:
        session.close()
        if echo is not None:
            echo.close()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, RuntimeError, OSError) as error:
        print("Steam development session unavailable:", error, file=sys.stderr)
        raise SystemExit(1)
