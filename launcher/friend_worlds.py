"""Ephemeral presence for a Steam friends-only world, separate from all grants.

The room protocol uses an unsigned, monotone 128-bit request sequence. Reserve a
counter range for clients able to read the optional presence envelope. Legacy
requests still receive an ordinary list. The range conveys no authority.
"""
import secrets
import time

from .room_join_protocol import identity, peer_steam_id, require

BASE = 0x42480601 << 96
FRESH = 5.0
ASK_SECONDS = 60


def supports(request_id):
    return int(request_id, 16) >> 96 == BASE >> 96


class FriendWorlds:
    """Access under the exchange lock. No network or filesystem reads here."""

    def __init__(self):
        self.sources = ()
        self.observed = 0.0
        self.local = []
        self.tokens = {}
        self.remote = {}
        self.requests = {}

    def observe(self, reports):
        now = time.monotonic()
        sources = tuple(sorted((run, world) for run, reason, world in reports if world and reason == "ready"))
        if sources != self.sources or now - self.observed > FRESH:
            self.tokens.clear()
        self.sources, self.observed = sources, now
        self.local = [{"runId": run, "reason": reason} for run, reason, _world in reports]

    def discard(self, peer):
        for table in (self.tokens, self.remote, self.requests):
            table.pop(peer, None)

    def _current(self, peer, now):
        row = self.remote.get(peer)
        return row if row and now - row["seen"] <= FRESH else None

    def ask(self, peer, token):
        now = time.monotonic()
        row = self._current(peer, now)
        if not row or row["open"] != identity(token):
            raise ValueError("Приглашение изменилось. Нажми «Подключиться» заново.")
        self.requests[peer] = (token, now + ASK_SECONDS)

    def _asking(self, peer, row, now):
        target, until = self.requests.get(peer, (None, 0))
        return target if row and target == row["open"] and now < until else None

    def encode(self, peer, rooms):
        """Only an opaque session hint crosses the wire. No world name, address or manifest."""
        peer_steam_id(peer)
        now = time.monotonic()
        opened = None
        if self.sources and now - self.observed <= FRESH:
            if peer not in self.tokens:
                self.tokens[peer] = secrets.token_hex(16)
            opened = self.tokens[peer]
        return {"rooms": rooms, "open": opened, "ask": self._asking(peer, self._current(peer, now), now)}

    def receive(self, peer, sequence, value):
        peer_steam_id(peer)
        require(type(value) is dict and set(value) == {"rooms", "open", "ask"})
        opened, ask = (identity(value[key], optional=True) for key in ("open", "ask"))
        now = time.monotonic()
        previous = self.remote.get(peer)
        if previous and previous["seq"] >= sequence:
            return
        if not previous or previous["open"] != opened or now - previous["seen"] > FRESH:
            self.requests.pop(peer, None)
        self.remote[peer] = {"seq": sequence, "seen": now, "open": opened, "ask": ask}

    def state(self, peers):
        now = time.monotonic()
        active = now - self.observed <= FRESH
        visible = []
        for alias, peer in peers:
            row = self._current(peer, now)
            if not row:
                continue
            requested = bool(active and row["ask"] and row["ask"] == self.tokens.get(peer))
            if requested or row["open"]:
                visible.append({"peerId": alias, "token": row["open"], "requested": requested,
                                "waiting": bool(self._asking(peer, row, now))})
        return {"local": list(self.local) if active else [], "friends": visible}
