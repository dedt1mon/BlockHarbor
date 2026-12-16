"""Explicit local Steam invitations. Friend listings are never network peers.

Only the helper launched for this game can supply an identity. Neither a roster
entry nor a Steam join callback grants a connection, port or world invitation.
"""
from __future__ import annotations

import queue
import re
import struct
import time
import unicodedata

_LIST, _INVITE = 7, 8
_ROSTER, _SENT, _JOIN = 135, 136, 138
EVENTS = {_ROSTER, _SENT, _JOIN}
_RESPONSE = {_LIST: _ROSTER, _INVITE: _SENT}
_VERSION = re.compile(rb"[1-9][0-9]{0,2}(?:\.[0-9]{1,3}){1,2}")


def _friend(value, owner):
    if value == owner or value >> 32 != 0x01100001 or not value & 0xffffffff:
        raise ValueError("Invalid Steam friend")
    return "steam:" + str(value)


def _roster(body, owner):
    if len(body) < 2:
        raise ValueError("Missing Steam roster")
    count, = struct.unpack_from("!H", body)
    if count > 500:
        raise ValueError("Oversized Steam roster")
    result = {}
    offset = 2
    for _ in range(count):
        if offset + 11 > len(body):
            raise ValueError("Short Steam friend")
        user, online, size = struct.unpack_from("!QBH", body, offset)
        key = _friend(user, owner)
        offset += 11
        if key in result or online > 1 or not 1 <= size <= 128 or offset + size > len(body):
            raise ValueError("Invalid Steam friend record")
        text = body[offset:offset + size].decode("utf-8", errors="replace")
        name = " ".join("".join(ch if unicodedata.category(ch) not in {"Cc", "Cf", "Cs"}
                               else " " for ch in text).split())[:64].strip()
        result[key] = (name or "Steam friend", bool(online))
        offset += size
    if offset != len(body):
        raise ValueError("Unexpected Steam roster tail")
    return result


class SteamInvites:
    """Manual backup picker and authenticated join handoff for one game."""
    def __init__(self, lock, owner, send, *, clock=time.monotonic):
        self._lock, self._owner, self._send, self._now = lock, owner, send, clock
        self._pending = {}
        self._delivered = {}
        self._join = None
        self._version = None
        self._roster = None
        self._next_list = 0

    def _request(self, kind, body=b"", key=None):
        now = self._now()
        for i, pending in tuple(self._pending.items()):
            if now >= pending[2]:
                del self._pending[i]
        if len(self._pending) >= 8:
            return False
        try:
            request = self._send(kind, body)
        except (queue.Full, BufferError):
            return False
        if request is None:
            return False
        self._pending[request] = (_RESPONSE[kind], key, now + 5)
        return True

    def open(self, version):
        raw = version.encode("ascii")
        if not _VERSION.fullmatch(raw):
            raise ValueError("Invalid invitation version")
        with self._lock:
            self.close()
            self._version = raw

    def close(self):
        with self._lock:
            self._version, self._roster = None, None
            self._delivered.clear()
            self._pending.clear()
            self._next_list = 0

    def friends(self):
        """Return None while loading, a tuple (possibly empty) on reply."""
        with self._lock:
            if self._version is None:
                return None
            now = self._now()
            if now >= self._next_list and not any(
                    kind == _ROSTER and now < deadline for kind, _, deadline in self._pending.values()):
                self._next_list = now + (3 if self._request(_LIST) else 0.5)
            if self._roster is None:
                return None
            return tuple((key, name, self._status(key) if online else "offline")
                         for key, (name, online) in self._roster.items())

    def _status(self, key):
        status, until = self._delivered.get(key, ("online", 0))
        return status if self._now() < until else "online"

    def send(self, key):
        with self._lock:
            if (self._version is None or not self._roster or key not in self._roster
                    or not self._roster[key][1] or self._status(key) not in {"online", "failed"}):
                return False
            body = struct.pack("!Q", int(key[6:])) + self._version
            if not self._request(_INVITE, body, key):
                return False
            self._delivered[key] = ("sending", self._now() + 5)
            return True

    def discard_join(self):
        with self._lock:
            self._join = None

    def take_join(self, version, current, *, menu=None):
        """A click in Steam may precede authentication. Wait only in the game menu."""
        with self._lock:
            if self._join:
                key, game, until, bound = self._join
                if self._now() >= until or version != game or bound is not None and bound != menu:
                    self._join = None
                elif key in current:
                    self._join = None
                    return current[key]
                elif bound is None:
                    self._join = key, game, until, menu
        return None

    def receive(self, kind, request, body):
        # Called under the provider's lock. Only a matching helper response
        # may update this picker, even if the same port has already reopened.
        if kind == _JOIN:
            if request or not _VERSION.fullmatch(body[8:]):
                raise ValueError("Invalid join notice")
            key = _friend(struct.unpack_from("!Q", body)[0], self._owner)
            self._join = key, body[8:].decode("ascii"), self._now() + 15, None
            return
        rec = self._pending.get(request)
        if kind not in EVENTS or not request or (rec and rec[0] != kind):
            raise ValueError("Mismatched invitation response")
        if not rec:
            return  # Late response to an expired UI request.
        del self._pending[request]
        _, key, deadline = rec
        if self._now() >= deadline:
            return
        if kind == _ROSTER:
            self._roster = _roster(body, self._owner)
        elif kind == _SENT:
            if (len(body) != 9 or body[8] > 1
                    or _friend(struct.unpack_from("!Q", body)[0], self._owner) != key):
                raise ValueError("Invalid Steam invitation result")
            self._delivered[key] = ("steam-sent" if body[8] else "failed", self._now() + 10)
