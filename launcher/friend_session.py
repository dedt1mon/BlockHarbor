"""Development mod check for one selected, verified e4steam endpoint.

This helper owns only its native launcher carrier. The game keeps ownership of
e4steam. Never put an address, challenge or derived code in UI state or logs.
"""
from __future__ import annotations

import hashlib
import hmac
from pathlib import Path
import re
import threading
import time
from types import SimpleNamespace

from . import friend_mods, friend_preflight, lifecycle, privacy, steam_lan_link

_DISCOVERY = 5.0
_RETRY = .4
_ENDPOINT = re.compile(r"s-([1-9a-z][0-9a-z]{0,12})-(0|[1-9a-z][0-9a-z]{0,24})\.steam")
_DOMAIN = b"BlockHarbor/e4steam/selected-mods/v1\0"
_INVALID = "Не удалось подтвердить адрес мира Steam."
_LOST = "Связь с миром прервалась. Подключись к другу заново."


def owner(endpoint):
    """Accept only canonical SteamAddress.inviteString and desktop Steam IDs."""
    match = _ENDPOINT.fullmatch(endpoint) if type(endpoint) is str else None
    if not match or int(match[2], 36) >= 1 << 128:
        raise ValueError(_INVALID)
    account = int(match[1], 36)
    if account >> 32 != 0x01100001 or not account & 0xffffffff:
        raise ValueError(_INVALID)
    return str(account)


class _Status:
    def __init__(self, callback=None):
        self.callback = callback

    def __call__(self, message):
        if self.callback is not None:
            self.callback(message)

    def progress(self, update):
        # _exchange is shared with manual pairing. Never expose friendCode.
        callback = getattr(self.callback, "progress", None)
        if callable(callback) and "friendDownload" in update:
            callback({"friendDownload": update["friendDownload"]})


class _WorldPair(friend_preflight._Pair):
    def __init__(self, link, version, loader, endpoint, cancelled, *, host, deadline):
        expected = owner(endpoint)
        key = hashlib.sha256(_DOMAIN + endpoint.encode("ascii")).hexdigest()
        super().__init__(link, version, loader, key)
        if (self.local == expected) != host:
            raise ValueError(_INVALID)
        self.host = host
        self.expected = "steam:" + expected
        self.cancelled = cancelled
        self.deadline = deadline
        self._last_offer = float("inf")  # No manual-code offers or broadcasts.
        self._next_query = 0

    def check(self):
        friend_mods._check(self.cancelled)
        super().check()

    def poll(self):
        self.check()
        if not self.host and self.peer is None and time.monotonic() >= self._next_query:
            self._next_query = time.monotonic() + _RETRY
            for peer in self.link.peers():
                if peer.peer_id == self.expected:
                    query = b"Q" + self._nonce
                    self._send(peer, query + self._tag(peer, query))
                    break
        return super().poll()

    def _pair(self, peer, body):
        # Both sides prove knowledge of the selected endpoint with fresh
        # challenges. An old guest request cannot re-open an inventory.
        if not self.host and peer.peer_id != self.expected:
            return
        if len(body) not in (33, 49) or not hmac.compare_digest(body[-16:], self._tag(peer, body[:-16])):
            return
        if self.host and len(body) == 33 and body[:1] == b"Q":
            reply = b"H" + body[1:17] + self._nonce
            self._send(peer, reply + self._tag(peer, reply))
        elif len(body) == 49:
            nonces = body[1:33]
            if self.host and body[:1] == b"G" and nonces[16:] == self._nonce:
                self._bind(peer, nonces)
            elif not self.host and body[:1] == b"H" and nonces[:16] == self._nonce:
                proof = b"G" + nonces
                if self._send(peer, proof + self._tag(peer, proof)):
                    self._bind(peer, nonces)


def _open(link, cancelled, deadline):
    # Native Steam initialization can wait longer than the guest's entire
    # discovery window. A slow helper cannot hold the game at the join screen.
    ready = threading.Event()
    available = False

    def start():
        nonlocal available
        try:
            available = link.refresh()
        except (OSError, ValueError, RuntimeError):
            pass
        finally:
            ready.set()

    threading.Thread(target=start, name="bh-mod-session-start", daemon=True).start()
    while not ready.wait(.04):
        friend_mods._check(cancelled)
        if time.monotonic() >= deadline:
            return False
    friend_mods._check(cancelled)
    return available and time.monotonic() < deadline


def serve(app, folder, version, loader, endpoint, active):
    """Serve the running world's inventory to successive authenticated guests."""
    owner(endpoint)
    if not friend_preflight.eligible(version, loader):
        return
    cancelled = lambda: app.closing.is_set() or not active()
    if cancelled():
        return
    link = steam_lan_link._carrier()
    try:
        if not _open(link, cancelled, float("inf")):
            return
        folder = Path(folder).absolute()
        mine = friend_mods._scan(folder, version, loader, cancelled).manifest
        while not cancelled():
            pair = _WorldPair(link, version, loader, endpoint, cancelled, host=True, deadline=float("inf"))
            try:
                _, session = friend_preflight._exchange(app, pair, folder, version, loader, mine, _Status())
                if session:
                    session.close()
            except lifecycle.OperationCancelled:
                return
            except (OSError, ValueError, RuntimeError):
                # A single guest leaving or declining must not terminate the
                # host. A changed account must never inherit the old world.
                if not pair.peer or link.local_identity() != pair.local:
                    return
    except lifecycle.OperationCancelled:
        return
    finally:
        link.close()


def fetch(app, folder, version, loader, endpoint, active, status):
    """None means legacy play. After binding, a transfer error must be visible.

    Successful return transfers ownership of temporary JAR handles to Restart.
    Call private_mods.release(files) if the restart is no longer needed.
    """
    owner(endpoint)
    if not friend_preflight.eligible(version, loader):
        return None
    cancelled = lambda: app.closing.is_set() or not active()
    friend_mods._check(cancelled)
    deadline = time.monotonic() + _DISCOVERY
    link = steam_lan_link._carrier()
    pair = session = None
    try:
        try:
            if not _open(link, cancelled, deadline):
                return None
            pair = _WorldPair(link, version, loader, endpoint, cancelled, host=False, deadline=deadline)
            folder = Path(folder).absolute()

            def local_hashes():
                # Defer local disk scans until the selected host has replied.
                yield from friend_mods._scan(folder, version, loader, cancelled).manifest

            context = SimpleNamespace(store=app.store, closing=SimpleNamespace(is_set=cancelled))
            manifest, session = friend_preflight._exchange(
                context, pair, folder, version, loader, local_hashes(), _Status(status), client_only=True)
        finally:
            link.close()
        friend_mods._check(cancelled)
        files = ()
        if session:
            if not privacy.private_mods_enabled(app.store):
                raise ValueError(friend_preflight._PRIVATE)
            files, session.files = session.files, ()
        return manifest, files
    except lifecycle.OperationCancelled:
        raise
    except (OSError, ValueError, RuntimeError) as error:
        if pair is None or pair.peer is None:
            return None
        if isinstance(error, ValueError):
            raise
        raise ValueError(_LOST) from None
    finally:
        if session:
            session.close()
