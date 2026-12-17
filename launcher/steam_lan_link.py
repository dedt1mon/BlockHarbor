"""Version-matched Steam friends for an explicitly shared Minecraft LAN world.

Only the trusted local world observer can provide a host endpoint. The network
carries no host, port, player credentials, paths or JVM commands. Private
JAR exchange needs a separate live grant and both players' consent.
One worker calls start/tick/close. RoomTcp owns all socket and stream workers.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import re
import secrets
import sqlite3
import time
from typing import Callable

from . import friend_mods, private_mods, product, room_transport
from .room_tcp import RoomTcp, Tunnel

# Exact-sized control frames on the ordered Steam stream lane, independent of
# BHSM data and BHTC close frames. A guest searches every two seconds. A host
# echoes its 16-byte query cookie and adds a fresh, per-friend 32-byte grant.
_PREFIX = b"BHSL\x01"
_SKIN = _PREFIX + b"s"
# Optional follow-up to a normal version-only v1 grant. A 1.8 guest can
# re-resolve that exact open world after switching to the 1.8.9 client.
_LEGACY_WORLD = _PREFIX + b"w"
_ASK = _PREFIX + b"m"
_REPLY = _PREFIX + b"M"
_PRIVATE = _PREFIX + b"p"
# Keep the original wire format for inventories at or below this size.
# Two authenticated frames fit the expanded inventory without altering any
# shared Steam transport, skin or TCP packet limits.
_SINGLE_HASHES = 240
_SINGLE_BYTES = _SINGLE_HASHES * 64
_WORLD_BYTES = 16
_TITLE_BYTES = 64 * 4
_PREFLIGHT_SECONDS = 45
_INSTALL_SECONDS = 300
_RESUME_SECONDS = 600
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


def _title(value):
    # This field is only a label. Strip Minecraft tags, formatting, control
    # characters and bidi overrides before the string can reach the browser.
    if type(value) is not str:
        return ""
    clean = "".join(c if c.isalnum() or c in "._-" else " " for c in value[:256])
    return " ".join(clean.split())[:64].rstrip()


def manifest_frames(hashes, loader, single=b"+"):
    """Frame a validated inventory for either Steam route, before adding grants."""
    friend_mods._validate_manifest(hashes, loader)
    raw = b"".join(hashes)
    if len(raw) <= _SINGLE_BYTES:
        return ((single, raw),)
    # Distinct markers keep both pieces unusable as standalone inventories.
    check = len(hashes).to_bytes(2, "big") + hashlib.sha256(raw).digest()
    return ((b"[", check + raw[:_SINGLE_BYTES]), (b"]", raw[_SINGLE_BYTES:]))


@dataclass
class ManifestReader:
    """One short-lived selection or pairing owns exactly one pending prefix."""
    single: bytes = b"+"
    head: bytes = b""

    def feed(self, kind, payload, loader):
        invalid = "Некорректный список модов мира."
        if self.head:
            if kind != b"]" or len(payload) != int.from_bytes(self.head[:2], "big") * 64 - _SINGLE_BYTES:
                raise ValueError(invalid)
            raw = self.head[34:] + payload
            if hashlib.sha256(raw).digest() != self.head[2:34]:
                raise ValueError(invalid)
            self.head = b""
        elif kind == b"[":
            if (len(payload) != 34 + _SINGLE_BYTES or loader == "vanilla"
                    or not _SINGLE_HASHES < int.from_bytes(payload[:2], "big") <= friend_mods.MAX_HASHES):
                raise ValueError(invalid)
            self.head = payload
            return None
        elif kind == self.single and len(payload) <= _SINGLE_BYTES:
            raw = payload
        else:
            raise ValueError(invalid)
        hashes = tuple(raw[i:i+64] for i in range(0, len(raw), 64))
        friend_mods._validate_manifest(hashes, loader)
        return hashes


@dataclass(eq=False, repr=False)
class Pending:
    """Opaque local selection. Never serialized into UI state, files or Steam."""
    peer_id: str
    world: bytes
    hashes: tuple[bytes, ...] | bool
    menu: str
    manual: bool
    _version: str
    _loader: str
    _expires: float
    _consumed: bool = False
    _local_steam: str = ""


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
    world: bytes = b""
    title: str = ""
    title_until: float = 0.0
    world_receipt: bytes = b""
    answer_after: float = 0.0
    answered: bytes = b""
    queued_challenge: bytes = b""
    replies: tuple[bytes, ...] = ()
    offered: tuple[bytes, ...] = ()
    offer_until: float = 0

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
    manual: bool = False
    previous_menu: str | None = None
    world: bytes = b""
    resume: Pending | None = None
    challenge: bytes = b""
    request_after: float = 0.0
    pending: Pending | None = None
    approved: bool = False
    reader: ManifestReader = field(default_factory=ManifestReader)
    private_requested: bool = False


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
        self.inventory = None
        self.private_factory = None
        self._exchanges = {}
        self._offer_after = 0
        self.title = ""
        self.login_gate = None
        self._loader = None
        self._legacy18 = False
        self._world = b""
        self._menu = None
        self._failure = ""

    def enable_legacy18(self, manual_gate=None):
        # A login selector is needed only when a *1.8* JVM clicks the
        # browser. Neither the compatible guest nor other releases use it.
        if self._version != "1.8" or self.loader or self._endpoint or self._leases or self._tickets:
            raise ValueError("Unexpected Vanilla 1.8 context")
        self._legacy18 = True
        self._tcp.login_gate = manual_gate

    @property
    def loader(self):
        return self._loader

    @loader.setter
    def loader(self, loader):
        # Distinct discovery tags prevent a downgrade to a version-only grant
        # when only one side supports the preflight protocol.
        if (loader not in ("vanilla", "forge", "neoforge", "fabric", "quilt")
                or self._leases or self._tickets or self._join or self._endpoint):
            raise ValueError("Select a supported loader before Steam discovery")
        key = self._version.encode("ascii") + b"\0" + loader.encode("ascii") + b"\0"
        self._query = _PREFIX + b"Q" + key
        self._offer = _PREFIX + b"A" + key
        self._loader = loader

    def start(self):
        return not self._closed and self._transport.refresh()

    def failure_reason(self):
        # Capture a bounded status while the provider still owns this attempt.
        # close() deliberately replaces the reason with "disconnected".
        reason = self._transport.capability().get("reason")
        return reason if reason in room_transport.STEAM_REASONS else "disconnected"

    def failure_detail(self):
        return self._transport.failure_detail()

    def _discard_private(self, peer):
        entry = self._exchanges.pop(peer, None)
        if entry:
            entry[1].close()

    def _drop(self, peer):
        self._discard_private(peer)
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
        if self.loader or self._legacy18:
            # Some LAN browsers retain the first name observed for a port.
            # Allow one refresh for the host's own JVM announcement. Do not
            # delay an accepted Steam invitation or wait for the mod scan.
            lease.title_until = now + _INTERVAL + 0.5
        try:
            if nonce is None:
                lease.tunnel = self._tcp.register_host(self._endpoint, alive=lease.alive)
                self._tcp.allow_peer(lease.tunnel, peer, alive=lease.alive)
            else:
                if self.loader:
                    self._tcp.login_gate = self.login_gate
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

    def _answer(self, peer, data, now):
        # Never exchange inventory during discovery. The request is bound to
        # the granted friend and the current world. No filename, URL, file or
        # credential is sent; only SHA-512 digests can be represented.
        lease = self._leases.get(peer)
        if (self._endpoint is None or len(data) != len(_ASK) + 48 or not lease
                or not lease.alive() or lease.replies or peer in self._exchanges
                or now < lease.answer_after or lease.answered == data[-16:]
                or data[len(_ASK):-16] != lease.tunnel.nonce or lease.tunnel.snapshot()["closed"]
                or not self._endpoint.valid()):
            return
        lease.answer_after = now + 0.5
        try:
            # This callback reads the cached result of an asynchronous scan.
            # A pending scan is retried by the guest, not awaited on the pump.
            hashes = self.inventory() if callable(self.inventory) else False
        except (ValueError, OSError, RuntimeError, TypeError):
            hashes = False
        if hashes is None:
            return
        prefix = _REPLY + data[len(_ASK):]
        try:
            frames = manifest_frames(hashes, self.loader)
            lease.offered = hashes
        except ValueError:
            lease.offered = ()
            frames = ((b"-", b""),)
        lease.answered = b""
        lease.queued_challenge = data[-16:]
        lease.replies = tuple(prefix + kind + body for kind, body in frames)

    def _pump_manifest(self, peer, lease):
        # A saturated carrier must resume at the first unqueued part. No
        # private requests may use a challenge until the last frame is queued.
        if (not self._endpoint or not lease.alive() or not self._transport.is_current(peer)
                or lease.tunnel.snapshot()["closed"] or not self._endpoint.valid()):
            lease.replies = ()
            return
        while lease.replies:
            if not self._send(peer, lease.replies[0]):
                return
            lease.replies = lease.replies[1:]
        lease.answered = lease.queued_challenge
        lease.offer_until = self._clock() + _INSTALL_SECONDS

    def _request(self, now):
        job = self._join
        if (not job or not job.tunnel or job.sent or job.pending or now < job.request_after
                or not self._live(job)):
            return
        if not job.challenge:
            job.challenge = secrets.token_bytes(16)
        sent = self._send(job.peer, _ASK + job.tunnel.nonce + job.challenge)
        job.request_after = now + (0.75 if sent else 0.1)

    def _reply(self, peer, data, now):
        job = self._join
        if (not self._target(peer) or not job.challenge or job.pending or job.sent or not self._live(job)
                or not data.startswith(_REPLY + job.tunnel.nonce + job.challenge)):
            return
        body = data[len(_REPLY) + 48:]
        if body == b"-":
            hashes = False
        else:
            try:
                hashes = job.reader.feed(body[:1], body[1:], self.loader)
            except ValueError:
                return
            if hashes is None:
                return
        if job.resume and (hashes is False or set(job.resume.hashes) != set(hashes)):
            self._cancel("inventory-changed")
            return
        job.pending = Pending(peer.peer_id, job.world, hashes, job.menu, job.manual,
                              self._version, self.loader, now + _RESUME_SECONDS)
        job.deadline = now + _INSTALL_SECONDS

    def request_private(self, pending, missing):
        friend_mods._validate_manifest(missing, self.loader)
        job = self._join
        if (not self.private_factory or pending is None or self.pending() is not pending
                or job.private_requested or not pending.hashes or not missing
                or len(missing) > private_mods.MAX_FILES or not set(missing).issubset(pending.hashes)):
            raise ValueError("Вход в мир отменён.")
        tag = job.tunnel.nonce + job.challenge
        session = self.private_factory(job.peer, pending.hashes, missing, host=False)
        if not self._send(job.peer, _PRIVATE + tag + b"?" + b"".join(missing)):
            session.close()
            raise ValueError("Не удалось запросить моды. Подключись ещё раз.")
        self._exchanges[job.peer] = tag, session
        job.private_requested = True
        job.deadline = self._clock() + private_mods.TRANSFER_SECONDS
        pending._expires = job.deadline + _RESUME_SECONDS
        return session

    def _private(self, peer, data, now):
        # Bind every frame to this exact authenticated peer epoch, live LAN
        # lease and one inventory challenge. Ignore obsolete data without
        # touching ordinary game, skin or discovery traffic.
        lease = self._leases.get(peer)
        if (not lease or not lease.alive() or lease.tunnel.snapshot()["closed"]
                or len(data) < 49 or data[:32] != lease.tunnel.nonce):
            return
        tag, body = data[:48], data[48:]
        if self._endpoint is not None:
            if not self._endpoint.valid() or lease.answered != tag[32:]:
                return
            if body.startswith(b"?"):
                # The original validated list is the only grant. A later disk
                # scan must never widen it or let an old challenge read new files.
                offered, lease.offered = lease.offered, ()
                if (not self.private_factory or now < self._offer_after or self._exchanges
                        or now >= lease.offer_until or not offered
                        or not 1 <= len(body[1:]) <= private_mods.MAX_FILES * 64 or len(body[1:]) % 64):
                    self._send(peer, _PRIVATE + tag + b"N")
                    return
                needed = tuple(body[i:i+64] for i in range(1, len(body), 64))
                try:
                    friend_mods._validate_manifest(needed, self.loader)
                    if not set(needed).issubset(offered):
                        raise ValueError("Неверный запрос модов.")
                    session = self.private_factory(peer, offered, needed, host=True)
                except (ValueError, OSError, TypeError, RuntimeError, sqlite3.Error):
                    self._send(peer, _PRIVATE + tag + b"N")
                    return
                self._offer_after = now + 10
                self._exchanges[peer] = tag, session
                return
        elif not self._target(peer) or not self.pending() or self._join.challenge != tag[32:]:
            return
        active = self._exchanges.get(peer)
        if active and active[0] == tag:
            active[1].receive(body)

    def _pump_private(self):
        for peer, (tag, session) in tuple(self._exchanges.items()):
            lease = self._leases.get(peer)
            host = self._endpoint
            if (not lease or not lease.alive() or not self._transport.is_current(peer)
                    or lease.tunnel.snapshot()["closed"] or tag[:32] != lease.tunnel.nonce
                    or (host is not None and (not host.valid() or tag[32:] != lease.answered))
                    or (host is None and (not self._target(peer) or not self.pending()
                                          or self._join.challenge != tag[32:]))):
                self._discard_private(peer)
                continue
            session.step(lambda body: self._send(peer, _PRIVATE + tag + body))
            if session.done:
                # On success the guest's FriendJoin holds the immutable files.
                self._exchanges.pop(peer)
                if host is None and not session.error:
                    now = self._clock()
                    self._join.deadline = now + _INSTALL_SECONDS
                    self._join.pending._expires = now + _RESUME_SECONDS

    def _legacy_grant(self, peer, data, now):
        lease = self._leases.get(peer)
        if (not lease or not lease.alive() or not lease.world_receipt
                or not data.startswith(lease.world_receipt)
                or not 16 <= len(data) - len(lease.world_receipt) <= 16 + _TITLE_BYTES
                or lease.tunnel.snapshot()["closed"]):
            return
        meta = data[len(lease.world_receipt):]
        lease.world_receipt = b""
        try:
            label = _title(meta[16:].decode("utf-8"))
        except UnicodeError:
            return
        world = meta[:16]
        if lease.world and lease.world != world:
            self._drop(peer)
            if self._target(peer):
                self._cancel("host-changed")
            return
        lease.world, lease.title = world, label
        if not self._target(peer):
            return
        job = self._join
        if job.sent or not self._live(job):
            return
        if job.world and job.world != world:
            self._cancel("host-changed")
            return
        job.world = world
        if job.resume:
            job.approved = True
        elif self._tcp.login_gate is not None and job.pending is None:
            local = self._transport.local_identity()
            if local:
                job.pending = Pending(peer.peer_id, world, (), job.menu, job.manual, "1.8", "vanilla",
                                      now + _RESUME_SECONDS, _local_steam=local)

    def _control(self, peer, data, now):
        if self._legacy18 and self._endpoint is None and data.startswith(_LEGACY_WORLD):
            self._legacy_grant(peer, data, now)
            return
        if self.loader and data.startswith(_PRIVATE):
            self._private(peer, data[len(_PRIVATE):], now)
            return
        if self.loader and data.startswith(_ASK):
            self._answer(peer, data, now)
            return
        if self.loader and data.startswith(_REPLY):
            self._reply(peer, data, now)
            return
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
                extra = b""
                if self.loader:
                    title = _title(self.title or getattr(self._endpoint, "title", ""))
                    extra = self._world + title.encode("utf-8")
                granted = self._send(peer, self._offer + extra + ticket + tunnel.nonce)
                if granted and self._legacy18:
                    # The metadata contains no remote address and grants no
                    # authority without the preceding challenge and exact lease.
                    self._send(peer, _LEGACY_WORLD + ticket + tunnel.nonce + self._world +
                               _title(self.title).encode("utf-8"))
        elif (self._discover or self._target(peer)) and data.startswith(self._offer):
            size = len(data) - len(self._offer) - 48
            if (not self.loader and size != 0
                    or self.loader and not _WORLD_BYTES <= size <= _WORLD_BYTES + _TITLE_BYTES):
                return
            search = self._tickets.get(peer)
            if search is None or search.expires <= now or search.cookie != data[-48:-32]:
                return
            if self.loader:
                extra = data[len(self._offer):-48]
                world = extra[:_WORLD_BYTES]
                try:
                    title = _title(extra[_WORLD_BYTES:].decode("utf-8"))
                except UnicodeError:
                    return
                lease = self._leases.get(peer)
                if (self._target(peer) and self._join.world and self._join.world != world):
                    self._cancel("host-changed")
                    self._tickets.pop(peer, None)
                    self._drop(peer)
                    return
                if lease and lease.world != world:
                    self._drop(peer)
            # Consume once. Unsolicited/repeated offers cannot open listeners
            # or renew stale authority. The next search issues a new receipt.
            self._tickets.pop(peer)
            tunnel = self._admit(peer, data[-32:], now)
            if tunnel is not None:
                lease = self._leases[peer]
                if self.loader:
                    lease.world, lease.title = world, title
                elif self._legacy18:
                    lease.world_receipt = _LEGACY_WORLD + search.cookie + tunnel.nonce
                self._send_skin(peer, lease, now)
            if self._target(peer) and not self._join.sent:
                if self.loader or self._legacy18:
                    if self._join.tunnel and self._join.tunnel is not tunnel:
                        self._cancel("disconnected")
                        return
                    if self.loader:
                        self._join.world = world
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

    def _begin(self, peer, menu, now, *, manual=False, world=b"", resume=None):
        # A listing observed before the click is insufficient. Require the
        # chosen identity to answer a new challenge, even across a JVM restart.
        self._tickets.pop(peer, None)
        if self._legacy18 and peer in self._leases:
            self._leases[peer].world_receipt = b""
        self._next.pop(peer, None)
        self._failure = ""
        duration = _PREFLIGHT_SECONDS if self.loader or self._legacy18 else _LIFETIME
        self._join = _Join(peer, menu, now + duration, manual=manual,
                           previous_menu=self._menu, world=world, resume=resume)

    def select(self, port, menu):
        """Called only for an owned JVM login waiting in the local socket gate."""
        if (not (self.loader or self._legacy18 and self._tcp.login_gate is not None)
                or self._closed or self._endpoint or self._join
                or type(port) is not int or not menu):
            return False
        for peer, lease in self._leases.items():
            if (lease.alive() and lease.world and self._transport.is_current(peer)
                    and not lease.tunnel.snapshot()["closed"]
                    and lease.tunnel.address == ("127.0.0.1", port)):
                self._begin(peer, menu, self._clock(), manual=True, world=lease.world)
                return True
        return False

    def resume(self, pending, menu):
        """Re-resolve the same authenticated host, never its previous port."""
        now = self._clock()
        loader = "vanilla" if self._legacy18 else self.loader
        if (not loader or not menu or self._closed or self._endpoint or self._join
                or type(pending) is not Pending or pending._consumed or now >= pending._expires
                or pending._version != self._version or pending._loader != loader
                or pending.hashes is False):
            return False
        if self._legacy18 and (self._tcp.login_gate is not None or pending.hashes != ()
                               or len(pending.world) != _WORLD_BYTES or not pending._local_steam
                               or pending._local_steam != self._transport.local_identity()):
            return False
        for peer in self._transport.peers():
            if peer.peer_id == pending.peer_id and self._transport.is_current(peer):
                pending._consumed = True
                self._begin(peer, menu, now, world=pending.world, resume=pending)
                return True
        return False

    def _live(self, job):
        lease = self._leases.get(job.peer)
        return bool(job.tunnel and lease and self._clock() < job.deadline
                    and lease.tunnel is job.tunnel and lease.alive()
                    and self._transport.is_current(job.peer) and not job.tunnel.snapshot()["closed"])

    def pending(self):
        job = self._join
        if job and job.pending and not job.approved and self._live(job):
            return job.pending
        return None

    def approve(self, pending):
        """Release only the exact job whose inventory the local launcher checked."""
        if pending is None or pending is not self.pending() or pending.hashes is False:
            return False
        job = self._join
        job.approved = True
        job.deadline = self._clock() + 25
        if job.manual:
            job.sent = True  # The JVM already has an open socket. Never dispatch a second join.
        return True

    def dispatched(self, port):
        job = self._join
        return bool(type(port) is int and job and job.sent and job.approved and self._live(job)
                    and job.tunnel.address == ("127.0.0.1", port))

    def _cancel(self, reason):
        if self._join:
            self._discard_private(self._join.peer)
        self._failure = reason
        self._join = None

    def abort(self):
        self._cancel("")

    def failure(self):
        return self._failure

    def _accepted(self, menu, peers, now):
        # Peer frames, matching names and live worlds never initiate play.
        api = self._transport.invite_api()
        if api is None:
            return
        if not menu or self._join is not None:
            api.discard_join()
            return
        current = {p.peer_id: p for p in peers if self._transport.is_current(p)}
        peer = api.take_join(self._version, current, menu=menu)
        if peer is not None:
            self._begin(peer, menu, now)

    def dispatch(self, channel):
        """Hand the JVM only the locally allocated tunnel port, once per acceptance."""
        job = self._join
        if (not job or job.sent or job.manual or self.loader and not job.approved
                or self._legacy18 and (self._tcp.login_gate is not None or job.resume and not job.approved)
                or not self._live(job)):
            return False
        lease = self._leases.get(job.peer)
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
            self._world = secrets.token_bytes(_WORLD_BYTES) if (self.loader or self._legacy18) and endpoint else b""
        self._discover = discover
        self._menu = listening
        peers = self._transport.peers()
        job = self._join
        if job is not None:
            # Minecraft closes its menu before opening the socket. Keep the
            # selected listener alive through that transition and during play.
            lease = self._leases.get(job.peer)
            if job.sent and lease and lease.tunnel is job.tunnel and lease.tunnel.snapshot()["streams"]:
                job.deadline = now + 5
            if job.manual:
                # A browser click removes the menu before the pending login.
                # A brief stale read is possible while its heartbeat catches up.
                if not listening:
                    job.previous_menu = None
                changed = listening and listening != job.previous_menu
            else:
                changed = listening != job.menu and (not job.sent or listening)
            if changed:
                self._cancel("menu-changed")
            elif now >= job.deadline:
                self._cancel("timeout")
            elif (job.peer not in peers or (job.sent or self.loader and job.tunnel) and not self._live(job)):
                self._cancel("disconnected")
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
        if self.loader:
            self._request(now)
            self._pump_private()
        for peer, lease in tuple(self._leases.items()):
            if lease.replies:
                self._pump_manifest(peer, lease)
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
                if not lease.title and now < lease.title_until:
                    continue
                address = lease.tunnel.address
                if address is not None and address[0] == "127.0.0.1":
                    if self._legacy18 and not lease.world:
                        continue
                    label = (lease.title or f"Minecraft {self._version}") if self.loader or self._legacy18 else _name(peer)
                    entries.append((label, address[1]))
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
