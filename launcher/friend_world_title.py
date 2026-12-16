"""Read a display label from the current owned JVM's LAN announcement.

Never use a received address, port or label as a connection destination. Only
the local world observer can publish a world or select the listening JVM.
"""
from __future__ import annotations

import time

from . import sessions, steam_lan
from .steam_lan_link import _title


def _label(raw, port, full_address, address):
    match = (steam_lan._OLD_LAN if full_address else steam_lan._LAN).fullmatch(raw)
    if (match is None or int(match[2 if full_address else 1]) != port
            or raw.count(b"[AD]") != 1 or raw.count(b"[MOTD]") != 1
            or raw.count(b"[/MOTD]") != 1):
        return ""
    if full_address and match[1] not in (
            b"0.0.0.0", b"0:0:0:0:0:0:0:0", b"127.0.0.1", address.encode("ascii")):
        return ""
    return _title(raw[len(b"[MOTD]"):raw.index(b"[/MOTD]")].decode("utf-8"))


class Title:
    """A short-lived multicast receiver scoped to a single published world."""

    def __init__(self):
        self._receiver = self._world = None
        self._label = ""
        self._until = self._next = 0

    def _release(self):
        if self._receiver is not None:
            sock, self._receiver = self._receiver, None
            try:
                sock.close()
            except OSError:
                pass

    def close(self):
        self._release()
        self._world = None
        self._label = ""

    def read(self, observer):
        world = observer.world
        if not world or world.revoked.is_set():
            self.close()
            return ""
        now = time.monotonic()
        if world is not self._world:
            self.close()
            self._world = world
            self._next, self._until = now, now + 12
        if now >= self._until:
            self._release()
        if self._label or now >= self._until or now < self._next:
            return self._label
        self._next = now + 0.25
        try:
            if self._receiver is None:
                self._receiver = steam_lan._receiver()
            ports = None
            for _ in range(32):
                try:
                    raw, (address, source) = self._receiver.recvfrom(2048)
                except BlockingIOError:
                    break
                # A multicast fallback additionally knows the exact source
                # port. A chat-attached host instead provides a world nonce.
                if type(world.source) is int and world.source != source:
                    continue
                try:
                    label = _label(raw, world.port, observer.full_address, address)
                except UnicodeError:
                    continue
                if not label:
                    continue
                if ports is None:
                    ports, _ = steam_lan._udp_ports(observer.identity["pid"])
                if (source in ports and steam_lan._local(address)
                        and sessions.process_identity(observer.identity["pid"]) == observer.identity
                        and world is observer.world and world.valid()):
                    self._label = label
                    self._release()
                    break
        except (OSError, ValueError):
            self._release()  # A failed title lookup must not tear down Steam.
        return self._label
