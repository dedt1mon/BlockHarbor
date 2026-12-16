"""Version-matched Steam friends for an explicitly shared Minecraft LAN world.

Only the trusted local world observer can provide a host endpoint. The network
carries no host, port, player credentials, paths, file exchange or JVM commands.
One worker calls start/tick/close. RoomTcp owns all socket and stream workers.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import secrets
import sqlite3
import time
from typing import Callable

from . import product, room_transport
from .room_tcp import RoomTcp, Tunnel

# Exact-sized control frames on the ordered Steam stream lane, independent of
# BHSM data and BHTC close frames. A guest searches every two seconds. A host
# echoes its 16-byte query cookie and adds a fresh, per-friend 32-byte grant.
_PREFIX = b"BHSL\x01"
_SKIN = _PREFIX + b"s"
_INTERVAL = 2.0
_LIFETIME = 12.0
# HostBridge's initial invitation lasts an hour. Roll it only while idle.
_IDLE_ROLLOVER = 55 * 60


def _carrier():
    # A game-only carrier never enables the paused launcher room services.
    # Do not compete with them for the helper's single Windows process.
    if product.friends_paused() and product.local_execution_enabled():
        from .steam_room_provider import SteamRoomProvider
        return room_transport.RoomTransport(SteamRoomProvider())
    return room_transport.RoomTransport(room_transport.UnavailableProvider())


def _name(peer):
    # Persona names are untrusted MOTD text. In particular, never allow LAN
    # delimiter tags, Minecraft formatting codes or bidi control characters.
    text = "".join(c if c.isalnum() or c in "._-" else " " for c in peer.display_name)
    return " ".join(text.split())[:32].rstrip() or "Steam"


@dataclass(eq=False)
class _Lease:
    clock: Callable[[], float]
    expires: float
    renew_after: float
    tunnel: Tunnel | None = None
    skin_sent: bool = False
    skin_received: bool = False
    wait_until: float = 0.0
    skin_retry: float = 0.0
    skin_attempts: int = 0

    def alive(self):
        return self.clock() < self.expires


@dataclass(frozen=True)
class _Search:
    cookie: bytes
    expires: float


@dataclass
class _Join:
    peer: room_transport.PeerHandle
    menu: str
    deadline: float
    tunnel: Tunnel | None = None
    sent: bool = False


class SteamLanLink:
    def __init__(self, version, transport=None, *, clock=time.monotonic):
        if type(version) is not str or not re.fullmatch(r"[1-9][0-9]{0,2}(?:\.[0-9]{1,3}){1,2}", version):
            raise ValueError("A Minecraft release version is required")
        self._version = version
        self._query = _PREFIX + b"?" + version.encode("ascii") + b"\0"
        self._offer = _PREFIX + b"!" + version.encode("ascii") + b"\0"
        self._clock = clock
        self._transport = _carrier() if transport is None else transport
        self._tcp = RoomTcp(self._transport)
        self._closed = False
        self._endpoint = None
        self._leases = {}
        self._next = {}
        self._tickets = {}
        self._join = None
        self._discover = False
        self.skins = None

    def start(self):
        return not self._closed and self._transport.refresh()

    def failure_reason(self):
        # Capture a bounded status while the provider still owns this attempt.
        # close() deliberately replaces the reason with "disconnected".
        reason = self._transport.capability().get("reason")
        return reason if reason in room_transport.STEAM_REASONS else "disconnected"

    def failure_detail(self):
        return self._transport.failure_detail()

    def _drop(self, peer):
        lease = self._leases.pop(peer, None)
        if lease is not None:
            lease.expires = float("-inf")
            self._tcp.unregister(lease.tunnel)

    def _clear(self):
        self._tickets.clear()
        self._next.clear()
        self._join = None
        # Revoke everyone before waiting for the first socket to shut down.
        for lease in self._leases.values():
            lease.expires = float("-inf")
        for peer in tuple(self._leases):
            self._drop(peer)

    def _send(self, peer, raw):
        try:
            self._transport.send_stream(peer, raw)
        except (BufferError, room_transport.StalePeer):
            return False
        return True

    def _admit(self, peer, nonce, now):
        # Never reuse an admission after a role change, expiry, or peer
        # reconnect, even if the same name, PID and LAN port appear again.
        lease = self._leases.get(peer)
        if lease is not None:
            state = lease.tunnel.snapshot()
            current = (nonce == lease.tunnel.nonce if nonce is not None else
                       now < lease.renew_after or state["streams"] > 0)
            if lease.alive() and not state["closed"] and current:
                lease.expires = now + _LIFETIME
                return lease.tunnel
            self._drop(peer)

        lease = _Lease(self._clock, now + _LIFETIME, now + _IDLE_ROLLOVER)
        try:
            if nonce is None:
                lease.tunnel = self._tcp.register_host(self._endpoint, alive=lease.alive)
                self._tcp.allow_peer(lease.tunnel, peer, alive=lease.alive)
            else:
                lease.tunnel = self._tcp.register_guest(peer, nonce, alive=lease.alive)
        except (ValueError, OSError, RuntimeError):
            if lease.tunnel is not None:
                self._tcp.unregister(lease.tunnel)
            return None
        self._leases[peer] = lease
        return lease.tunnel

    def _can_exchange_skins(self):
        if self.skins is None:
            return False
        allowed = getattr(self.skins, "allow_exchange", None)
        if allowed is None:
            return product.profile().development
        try:
            return allowed() is True
        except (OSError, ValueError, RuntimeError, sqlite3.Error):
            return False  # A profile read failure must never expose the player.

    def _send_skin(self, peer, lease, now):
        lease.skin_retry = 0.0
        if (lease.skin_sent or lease.skin_attempts >= 4 or not lease.alive()
                or not self._can_exchange_skins()):
            return
        # One bounded RGBA frame over the ordered Steam lane. A 128-bit tag
        # binds this cosmetic to the already granted per-peer world tunnel.
        frame = _SKIN + lease.tunnel.nonce[:16] + self.skins.outgoing
        # A saturated stream queue may reject the first frame on either
        # end. Retry only unqueued offers and always recheck sharing first.
        if not lease.skin_attempts:
            lease.wait_until = now + 0.65
        lease.skin_attempts += 1
        if self._send(peer, frame):
            lease.skin_sent = True
        elif lease.skin_attempts < 4:
            lease.skin_retry = now + 0.05 * lease.skin_attempts

    def _control(self, peer, data, now):
        if data.startswith(_SKIN):
            lease = self._leases.get(peer)
            if (self.skins is None or lease is None or not lease.alive() or lease.skin_received
                    or lease.tunnel.snapshot()["closed"]
                    or data[len(_SKIN):len(_SKIN)+16] != lease.tunnel.nonce[:16]):
                return
            # Cosmetics are optional. Refuse replays and malformed canvases
            # without closing an active Minecraft connection.
            lease.skin_received = True
            if not self._can_exchange_skins():
                return
            try:
                if self.skins.receive(peer.peer_id, data[len(_SKIN)+16:]) and self._endpoint is not None:
                    self._send_skin(peer, lease, now)
            except (OSError, ValueError, TypeError):
                pass
            return
        if self._endpoint is not None:
            if (not data.startswith(self._query) or len(data) != len(self._query) + 16
                    or now < self._next.get(peer, 0)):
                return
            self._next[peer] = now + 0.5
            ticket = data[-16:]
            tunnel = self._admit(peer, None, now)
            if tunnel is not None:
                self._send(peer, self._offer + ticket + tunnel.nonce)
        elif (self._discover or self._target(peer)) and data.startswith(self._offer) and len(data) == len(self._offer) + 48:
            search = self._tickets.get(peer)
            if search is None or search.expires <= now or search.cookie != data[-48:-32]:
                return
            # Consume once. Unsolicited/repeated offers cannot open listeners
            # or renew stale authority. The next search issues a new receipt.
            self._tickets.pop(peer)
            tunnel = self._admit(peer, data[-32:], now)
            if tunnel is not None:
                self._send_skin(peer, self._leases[peer], now)
            if self._target(peer) and not self._join.sent:
                self._join.tunnel = tunnel

    def _poll(self, now):
        for event in self._transport.poll():
            peer = event.peer
            if event.kind == "disconnected":
                self._tcp.peer_closed(peer)
            elif event.kind == "stream":
                if event.payload.startswith(_PREFIX):
                    try:
                        if self._transport.is_current(peer):
                            self._control(peer, event.payload, now)
                    finally:
                        self._transport.ack_stream(event)
                elif peer in self._leases:
                    self._tcp.handle_event(event)
                else:
                    self._transport.ack_stream(event)

    def invite_api(self):
        if not self._closed and self._endpoint is not None and self._endpoint.valid():
            return self._transport.invite_api()
        return None

    def _target(self, peer):
        return self._join is not None and self._join.peer is peer

    def joining(self):
        return self._join is not None

    def _accepted(self, menu, peers, now):
        # Only Steam's local acceptance callback can choose a target. A peer
        # frame, MOTD, matching name or a live world alone never initiates play.
        api = self._transport.invite_api()
        if api is None:
            return
        if not menu or self._join is not None:
            api.discard_join()
            return
        current = {p.peer_id: p for p in peers if self._transport.is_current(p)}
        peer = api.take_join(self._version, current, menu=menu)
        if peer is not None:
            # An existing listing may describe a world that has already closed.
            # Require a new response to a post-click, per-peer challenge.
            self._tickets.pop(peer, None)
            self._next.pop(peer, None)
            self._join = _Join(peer, menu, now + _LIFETIME)

    def dispatch(self, channel):
        """Hand the JVM only the locally allocated tunnel port, once per acceptance."""
        job = self._join
        if job is None or job.sent or job.tunnel is None:
            return False
        lease = self._leases.get(job.peer)
        if (self._clock() >= job.deadline or not lease or lease.tunnel is not job.tunnel
                or not lease.alive() or not self._transport.is_current(job.peer)
                or job.tunnel.snapshot()["closed"]):
            return False
        # Normally one Steam round-trip. Older launchers can ignore the optional
        # frame and still join, with a hard upper bound on the cosmetic wait.
        if (lease.skin_sent or lease.skin_retry) and not lease.skin_received and self._clock() < lease.wait_until:
            return False
        address = job.tunnel.address
        if address is None or address[0] != "127.0.0.1" or not channel.join(job.menu, address[1]):
            return False
        job.sent = True
        job.deadline = self._clock() + 25
        return True

    def tick(self, endpoint, *, listening=False, discover=True):
        """Listening supplies a per-screen nonce. Discovery only lists loopback LAN entries."""
        if self._closed or not self._transport.capability()["available"]:
            self._clear()
            raise OSError("Steam carrier unavailable")
        now = self._clock()
        discover = endpoint is None and discover
        listening = endpoint is None and listening
        if endpoint is not self._endpoint:
            self._clear()
            self._endpoint = endpoint
        self._discover = discover
        peers = self._transport.peers()
        job = self._join
        if job is not None:
            # Minecraft closes its menu before opening the socket. Keep the
            # selected listener alive through that transition and during play.
            lease = self._leases.get(job.peer)
            if job.sent and lease and lease.tunnel is job.tunnel and lease.tunnel.snapshot()["streams"]:
                job.deadline = now + 5
            if (job.peer not in peers or now >= job.deadline
                    or (listening != job.menu and (not job.sent or listening))
                    or (job.sent and (not lease or lease.tunnel is not job.tunnel or not lease.alive()
                                     or job.tunnel.snapshot()["closed"]))):
                self._join = None
        self._accepted(listening, peers, now)
        for peer in tuple(self._leases):
            lease = self._leases[peer]
            if (not lease.alive() or not self._transport.is_current(peer)
                    or lease.tunnel.snapshot()["closed"]
                    or endpoint is None and not discover and not self._target(peer)):
                self._drop(peer)
        for registry in (self._tickets, self._next):
            for peer in tuple(registry):
                if peer not in peers or endpoint is None and not discover and not self._target(peer):
                    del registry[peer]
        self._poll(now)
        for peer, lease in tuple(self._leases.items()):
            if lease.skin_retry and now >= lease.skin_retry:
                self._send_skin(peer, lease, now)
        if self._endpoint is not None:
            return ()

        entries = []
        for peer in peers:
            if not (discover or self._target(peer)) or not self._transport.is_current(peer):
                continue
            if now >= self._next.get(peer, 0):
                # Retry the outstanding search. A reply delayed beyond one
                # interval still matches, but an old answer cannot resurrect it.
                search = self._tickets.get(peer)
                if search is None or search.expires <= now:
                    search = _Search(secrets.token_bytes(16), now + _LIFETIME)
                if self._send(peer, self._query + search.cookie):
                    self._tickets[peer] = search
                    # A browser refresh may have just filled the host's 500 ms
                    # request window. Only retry faster during explicit admission.
                    fast = self._target(peer) and self._join.tunnel is None
                    self._next[peer] = now + (0.6 if fast else _INTERVAL)
                else:
                    self._next[peer] = now + 0.1
            lease = self._leases.get(peer)
            if discover and lease is not None and lease.alive():
                address = lease.tunnel.address
                if address is not None and address[0] == "127.0.0.1":
                    entries.append((_name(peer), address[1]))
        return tuple(entries)

    def guest_connected(self):
        """A real TCP stream can outlive Minecraft's multiplayer browser.

        An advertised world alone must never keep discovery running. This
        indicates transport activity, not a completed Minecraft login.
        """
        return self._endpoint is None and any(
            lease.alive() and lease.tunnel.snapshot()["streams"] > 0
            for lease in self._leases.values()
        )

    def close(self):
        if self._closed:
            return
        self._closed = True
        self._clear()
        self._tcp.close()
        self._transport.close()
