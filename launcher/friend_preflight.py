"""Development preflight for profiles where e4steam owns Minecraft networking.

The two launchers use a short-lived code *before* either JVM starts. Nothing
listens for TCP, opens a world or pretends to be the game. Steam supplies both
identities outside messages. Only a current authenticated friend who knows the
code can request one inventory. The private lane also requires both launchers'
explicit opt-ins. No code, peer ID or path is persisted.
"""
from __future__ import annotations

import hmac
import re
import secrets
import time

from . import (e4steam, friend_mods, lifecycle, privacy, private_mods, product,
               room_transport, steam_lan, steam_lan_link)

_PREFIX = b"BHMP\x01"
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_WAIT, _TRANSFER = 120, 600
_LOST = "Связь с другом прервалась. Начни сверку заново."
_PRIVATE = "Для передачи приватных модов включите разрешение в настройках приватности на обоих ПК."
_CHANGED = "Сборка изменилась. Повтори сверку модов."


def eligible(version, loader):
    return (product.profile().development and product.friends_paused()
            and loader in ("fabric", "quilt", "forge", "neoforge")
            and type(version) is str and version in steam_lan._RELEASES
            and version in steam_lan._published()[loader] and steam_lan._platform()
            and e4steam.support(version, loader))


def manual_supported(version, loader):
    return eligible(version, loader) or (product.profile().development and loader in
        ("forge", "fabric", "neoforge", "quilt") and steam_lan.eligible(version, loader))


def _parse(value):
    if type(value) is str and value.isascii() and re.fullmatch(
            r"(?:[A-Za-z0-9]{16}|[A-Za-z0-9]{4}(?:-[A-Za-z0-9]{4}){3})?", value):
        return value.replace("-", "").upper()
    raise ValueError("Введи код друга из 16 букв и цифр.")


def _digests(raw, loader):
    hashes = tuple(raw[index:index + 64] for index in range(0, len(raw), 64))
    friend_mods._validate_manifest(hashes, loader)
    return hashes


class _Pair:
    def __init__(self, link, version, loader, code):
        self.link = link
        self.local = link.local_identity()
        if not self.local:
            raise ValueError(_LOST)
        self.host = not code
        self.code = code or "".join(secrets.choice(_ALPHABET) for _ in range(16))
        self.context = _PREFIX + version.encode("ascii") + b"\0" + loader.encode("ascii") + b"\0"
        self.peer = self.session = None
        self.deadline = time.monotonic() + _WAIT
        self._last_ping = self._last_offer = float("-inf")
        self._nonce = secrets.token_bytes(16)

    def _tag(self, peer, suffix):
        # A friend who sees an offer cannot forward it to claim another
        # friend's grant. Guest challenge prevents accepting a stale offer.
        owner, guest = ("steam:" + self.local).encode("ascii"), peer.peer_id.encode("ascii")
        if not self.host:
            owner, guest = guest, owner
        return hmac.digest(self.code.encode("ascii"),
                           self.context + owner + b"\0" + guest + b"\0" + suffix, "sha256")[:16]

    def _send(self, peer, body):
        try:
            self.link.send_stream(peer, _PREFIX + body)
            return True
        except BufferError:
            return False
        except room_transport.StalePeer:
            if self.peer is not None:
                raise ValueError(_LOST) from None
            return False

    def _bind(self, peer, nonce):
        self.peer = peer
        self.session = self._tag(peer, b"S" + nonce)
        self.deadline = time.monotonic() + _TRANSFER

    def _pair(self, peer, body):
        if self.host:
            if (len(body) == 33 and body[:1] == b"G"
                    and hmac.compare_digest(body[17:], self._tag(peer, body[:17]))):
                self._bind(peer, body[1:17])
        elif len(body) == 17 and body[:1] == b"H" and hmac.compare_digest(body[1:], self._tag(peer, b"H")):
            request = b"G" + self._nonce
            if self._send(peer, request + self._tag(peer, request)):
                self._bind(peer, self._nonce)

    def _proof(self, payload, host):
        # A previous offer could be replayed to a guest reusing an old code.
        # Never send the session key itself, even in keepalive messages.
        return hmac.digest(self.session, (b"H" if host else b"G") + payload, "sha256")[:16]

    def send(self, kind, body=b""):
        payload = kind + body
        return self._send(self.peer, b"D" + self._proof(payload, self.host) + payload)

    def control(self, kind, body=b""):
        if not self.send(kind, body):
            raise ValueError(_LOST)

    def check(self):
        lifecycle.check()
        if time.monotonic() >= self.deadline:
            if self.peer:
                raise ValueError("Время передачи истекло. Создай новый код и повтори сверку.")
            raise ValueError("Друг не найден. Проверь код, версию Minecraft, загрузчик и вход в Steam.")
        if (not self.link.capability()["available"] or self.link.local_identity() != self.local
                or self.peer is not None and not self.link.is_current(self.peer)):
            raise ValueError(_LOST)

    def poll(self):
        self.check()
        now = time.monotonic()
        if not self.peer and self.host and now - self._last_offer >= 1:
            self._last_offer = now
            for peer in self.link.peers():
                self._send(peer, b"H" + self._tag(peer, b"H"))
        elif self.peer and now - self._last_ping >= 5:
            self._last_ping = now
            self.send(b".")
        frames = []
        for event in self.link.poll():
            if event.kind != "stream":
                continue
            try:
                peer = event.peer
                if not self.link.is_current(peer) or not event.payload.startswith(_PREFIX):
                    continue
                body = event.payload[len(_PREFIX):]
                if self.peer is None:
                    self._pair(peer, body)
                elif (peer is self.peer and len(body) >= 18 and body[:1] == b"D"
                      and hmac.compare_digest(body[1:17], self._proof(body[17:], not self.host))):
                    if body[17:18] == b"X":
                        raise ValueError(_LOST)
                    if body[17:18] == b"N":
                        raise ValueError(_PRIVATE)
                    if body[17:18] != b".":
                        frames.append((body[17:18], body[18:]))
            finally:
                self.link.ack_stream(event)
        self.check()
        return frames


def _exchange(app, pair, folder, version, loader, mine, status, *, client_only=False):
    session = None
    manifest = None
    answer = False
    progress = -1
    allowed = lambda: privacy.private_mods_enabled(app.store)
    reader = steam_lan_link.ManifestReader(single=b"M")
    try:
        if pair.host:
            status.progress({"friendCode": "-".join(pair.code[i:i+4] for i in range(0, 16, 4))})
            status("Отправь код только другу в Steam. Код действует две минуты.")
        else:
            status("Ищем друга в Steam…")
        while not pair.peer:
            pair.poll()
            lifecycle.wait(.04)
        status.progress({"friendCode": None})
        status("Сверяем моды с другом…")
        outgoing = steam_lan_link.manifest_frames(mine, loader, single=b"M") if pair.host else ()
        while True:
            # Retry only unsent frames. The peer and session are rechecked
            # before each iteration even if transport credits are exhausted.
            pair.check()
            while outgoing and pair.send(*outgoing[0]):
                outgoing = outgoing[1:]
            for kind, body in pair.poll():
                if outgoing:
                    raise ValueError(_LOST)
                if not pair.host and manifest is None:
                    manifest = reader.feed(kind, body, loader)
                    if manifest is None:
                        continue
                    missing = tuple(sorted(set(manifest) - set(mine)))
                    unknown = []
                    if missing:
                        status("Сверяем моды с каталогом Modrinth…")
                        selected = friend_mods.resolve(missing, version, loader, app.closing.is_set, unknown=unknown)
                        # A dedicated-server-only file is never part of the client's restart plan.
                        if client_only:
                            required = {item.digest for item in selected} | set(unknown)
                            excluded = set(missing) - required
                            manifest = tuple(d for d in manifest if d not in excluded)
                        pair.check()
                    if unknown:
                        if not allowed():
                            pair.send(b"N")
                            raise ValueError(_PRIVATE)
                        needed = tuple(unknown)
                        session = private_mods.Exchange(folder, version, loader, allowed, pair.peer,
                                                        manifest, needed)
                        pair.deadline = time.monotonic() + private_mods.TRANSFER_SECONDS
                        status("Запрашиваем приватные моды у друга…")
                        pair.control(b"R", b"".join(needed))
                elif kind == b"R" and pair.host and session is None:
                    needed = _digests(body, loader)
                    if (not needed or len(needed) > private_mods.MAX_FILES
                            or not set(needed).issubset(mine)):
                        raise ValueError(_LOST)
                    if not allowed():
                        pair.send(b"N")
                        raise ValueError(_PRIVATE)
                    status("Друг запросил приватные моды…")
                    session = private_mods.Exchange(folder, version, loader, allowed, pair.peer,
                                                    mine, needed, host=True)
                    pair.deadline = time.monotonic() + private_mods.TRANSFER_SECONDS
                elif kind == b"P" and session is not None:
                    session.receive(body)
                elif kind == b"C" and pair.host and not body:
                    answer = True
                elif kind == b"A" and not pair.host and answer and not body:
                    return manifest, session
                else:
                    raise ValueError(_LOST)
            if session is not None:
                session.step(lambda frame: pair.send(b"P", frame))
                if not pair.host and session.files and session.received != progress:
                    progress = session.received
                    status.progress({"friendDownload": {"done": progress,
                                                         "total": sum(f.size for f in session.files)}})
                if session.done and session.error:
                    raise ValueError(session.error)
            if session is None or session.done:
                if pair.host and answer:
                    pair.control(b"A")
                    # Let the native pipe flush the completion receipt.
                    lifecycle.wait(.35)
                    return None, session
                if not pair.host and manifest is not None and not answer:
                    pair.control(b"C")
                    answer = True
            lifecycle.wait(.008 if session else .04)
    except BaseException:
        if session:
            session.close()
        if pair.peer and pair.link.is_current(pair.peer):
            try:
                pair.send(b"X")
            except (OSError, ValueError):
                pass
        raise
    finally:
        if progress >= 0:
            status.progress({"friendDownload": None})
        status.progress({"friendCode": None})


def _run(app, pid, version, loader, code, status):
    def check_profile():
        app.require_profile_idle(pid)
        current = app.store.profile(pid)
        if (version, loader) != (current["version"], current["loader"]):
            raise ValueError(_CHANGED)

    check_profile()
    if app.coordinator.snapshot()["runningProfiles"]:
        raise ValueError("Перед сверкой закрой все окна Minecraft.")
    folder = app.store.folder(pid)
    status("Проверяем моды сборки…")
    mine = friend_mods.inventory(folder, version, loader)
    session = None
    try:
        status("Подключаемся к Steam…")
        link = steam_lan_link._carrier()
        try:
            if not link.refresh():
                raise ValueError("Открой Steam на обоих ПК и повтори сверку модов.")
            pair = _Pair(link, version, loader, code)
            manifest, session = _exchange(app, pair, folder, version, loader, mine, status)
        finally:
            link.close()
        if pair.host:
            return "Список модов передан. Дождись установки у друга и запусти Minecraft."
        check_profile()
        if (app.store.folder(pid) != folder or mine != friend_mods.inventory(folder, version, loader)):
            raise ValueError(_CHANGED)
        plan = friend_mods.prepare(folder, version, loader, manifest, status, app.closing.is_set,
                                   private=session.files if session else ())
        try:
            check_profile()
            if session and not privacy.private_mods_enabled(app.store):
                raise ValueError(_PRIVATE)
            lifecycle.check()
            count = plan.commit()
            return "Моды установлены. Можно играть." if count else "Все необходимые моды уже есть."
        finally:
            plan.close()
    finally:
        if session:
            session.close()


def start(app, params):
    if (set(params) != {"id", "code"} or type(params["id"]) is not str
            or not product.profile().development):
        raise ValueError("Сверка модов недоступна.")
    pid, code = params["id"], _parse(params["code"])
    profile = app.store.profile(pid)
    version, loader = profile["version"], profile["loader"]
    if not manual_supported(version, loader):
        raise ValueError("Для этой сборки ручная сверка модов недоступна.")
    return app.start_job(
        lambda status: _run(app, pid, version, loader, code, status), profile=pid, cancellable=True,
        job_data={"kind": "friend-preflight", "profileId": pid})
