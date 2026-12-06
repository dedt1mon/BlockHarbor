"""Window-owned Steam GUI service, disabled by the public release policy.

HTTP actions enqueue bounded commands. Reads return a cached, sanitized view;
they never start Steam or a helper. Production factories and capability
providers are internal dependencies, never browser or environment parameters.
"""
from __future__ import annotations

import copy
import queue
import re
import secrets
import threading
import time

from . import lifecycle, steam_game, steam_release

ERRORS = {
    "steamworks-release-blocked": steam_release.MESSAGE,
    "steam-service-stale": "Состояние комнаты изменилось. Проверь его и повтори действие.",
    "steam-service-busy": "Дождись завершения текущего действия Steam.",
    "steam-context-unavailable": "Не удалось подключиться к Steam. Открой Steam под своим аккаунтом и повтори подключение.",
    "steam-command-failed": "Steam не подтвердил действие. Обнови состояние комнаты и повтори попытку.",
    "steam-invite-expired": "Приглашение истекло или уже использовано. Попроси друга отправить новое.",
    "steam-friend-unavailable": "Друг недоступен для этого действия. Обнови список друзей.",
    "steam-room-state": "Это действие недоступно в текущем состоянии комнаты.",
    "steam-game-version": "Выбери отдельную сборку Vanilla 1.21.1 для этой проверки совместной игры.",
    "steam-game-mode": "Для совместной игры выбери встроенный локальный режим или вход Microsoft. Запуск через Prism здесь пока не поддерживается.",
    "steam-game-not-running": "Запусти выбранную сборку Vanilla 1.21.1, открой свой мир и затем выбери «Открыть для сети».",
    "steam-game-ambiguous": "Для выбранной сборки открыто несколько игровых сеансов. Оставь одно окно Minecraft для совместной игры.",
    "steam-game-not-owned": "Игровой сеанс больше не принадлежит этому окну лаунчера. Запусти сборку здесь заново.",
    "steam-game-log-unavailable": "Не удалось подтвердить новый LAN-сеанс. Открой мир для сети после запуска через это окно лаунчера.",
    "steam-game-path-redirected": "Не удалось безопасно прочитать данные игрового сеанса.",
    "steam-game-ended": "Игровой сеанс закрыт. Для нового входа нужно новое приглашение.",
    "steam-guest-already-running": "Закрой гостевое окно Minecraft перед принятием нового приглашения. Лаунчер запустит игру и подключит её автоматически.",
    "steam-guest-connection-lost": "Соединение с хозяином закрыто. Попроси новое приглашение для повторного входа.",
    "steam-quick-play-unavailable": "Эта установка Minecraft не поддержала проверенный автоматический вход. Восстанови Vanilla 1.21.1 и повтори попытку.",
    "steam-game-launch-failed": "Minecraft не удалось запустить. Проверь сообщение запуска в лаунчере и попроси новое приглашение.",
    "steam-game-login-timeout": "Minecraft не подтвердил вход на сервер. Проверь окно игры, закрой его и попроси новое приглашение.",
}
MESSAGES = {
    "disabled": steam_release.MESSAGE,
    "idle": "Подключись к Steam, чтобы получить список друзей и приглашения.",
    "network-starting": "Подключаемся к Steam…",
    "waiting-lan": "В Minecraft открой свой мир для сети. Лаунчер найдёт новый сеанс автоматически.",
    "hosting": "Комната открыта. Выбери друга и отправь приглашение.",
    "joining": "Принимаем приглашение и готовим соединение…",
    "launching": "Запускаем Minecraft и ожидаем подтверждение входа от игры…",
    "joined": "Minecraft подтвердил вход на сервер. Завершение загрузки мира видно в окне игры.",
    "closing": "Закрываем соединение Steam…",
    "peer-closed": ERRORS["steam-guest-connection-lost"],
    "context-blocked": ERRORS["steam-context-unavailable"],
    "error": ERRORS["steam-command-failed"],
}
TOKEN = re.compile(r"[A-Za-z0-9_-]{20,128}\Z")
ID = re.compile(r"[1-9][0-9]{0,19}\Z")


def release_capability():
    policy = steam_release.capability()
    if policy.get("available") is not True:
        return policy
    from . import steam_component
    return steam_component.capability()


def _session_factory():
    from .steam_bridge_session import ProductionSession
    return ProductionSession()


def _name(value, default):
    if type(value) is not str:
        return default
    return "".join(c for c in value if c >= " " and c not in "\x7f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")[:128] or default


def _id(value):
    return type(value) is str and ID.fullmatch(value) is not None and int(value) < 2**64


class _PendingClose(Exception):
    pass


class GuestLaunch:
    """An internal one-use launch intent; no raw connect target enters the API."""
    def __init__(self, owner, profile_id, address, generation):
        self.owner, self.profile_id, self.address, self.generation = owner, profile_id, address, generation
        self.session = owner._session
        self.scope = lifecycle.CancellationScope()
        self.quick_play = None
        self.game = None
        self.login_epoch = None
        self.started_at = None
        self.disconnected_at = None

    def valid(self):
        current = (not self.scope.event.is_set() and not self.owner._stop.is_set()
                and not self.owner._close_requested.is_set()
                and self.owner._guest is self and self.owner._generation == self.generation
                and self.owner._session is self.session and self.owner._native_state == "joined")
        if not current or self.session is None:
            return False
        native = self.session.snapshot()
        return (native.get("state") == "joined" and native.get("address") == self.address
                and isinstance(native.get("bridge"), dict) and native["bridge"].get("closed") is False)

    def prepare(self, folder):
        if self.quick_play is not None or not self.valid():
            raise steam_game.GameUnavailable("steam-guest-connection-lost")
        self.quick_play = steam_game.QuickPlay.prepare(folder, self.address, self.valid)
        return self.quick_play

    def before_start(self):
        if not self.valid():
            raise steam_game.GameUnavailable("steam-guest-connection-lost")

    def started(self, run_id):
        self.game = steam_game.OwnedGame.inspect(self.owner.app, run_id)
        self.started_at = time.monotonic()
        self.owner._wake.set()

    def finished(self, final):
        if not final.get("ok") and self.valid():
            self.owner._notices.put(("guest-failed", self))
            self.owner._wake.set()


class SteamService:
    READ_ACTIONS = frozenset({"steamState"})
    ACTIONS = READ_ACTIONS | {"steamFriends", "steamHost", "steamInvite", "steamAccept", "steamDismiss",
                              "steamRejoin", "steamRevoke", "steamClose"}
    JOBS = frozenset()

    @staticmethod
    def error_message(error):
        if isinstance(error, steam_game.GameUnavailable):
            return ERRORS.get(str(error), ERRORS["steam-command-failed"])
        return str(error)

    def __init__(self, app, *, session_factory=_session_factory, capability_provider=release_capability):
        self.app = app
        self._factory = session_factory
        self._capability = dict(capability_provider())
        app_id = self._capability.get("appId")
        self.runtime_available = (self._capability.get("available") is True and type(app_id) is int
                                  and 0 < app_id < 2**32 and app_id != 480)
        self._lock = threading.RLock()
        self._wake, self._stop, self._close_requested = threading.Event(), threading.Event(), threading.Event()
        self._commands = queue.Queue(maxsize=8)
        self._notices = queue.SimpleQueue()
        self._thread = None
        self._session = None
        self._native_state = "idle"
        self._relay_status = "unknown"
        self._phase = "idle" if self.runtime_available else "disabled"
        self._role = "none"
        self._generation, self._revision = secrets.token_hex(16), 0
        self._profile_id = self._profile_name = ""
        self._error = ""
        self._busy = False
        self._friends, self._invites, self._grants = {}, {}, []
        self._host = self._guest = None
        self._host_deadline = 0
        self._join_profile = ""
        self._view = {}
        self._remove_cancel = app.scope.on_cancel(self._cancel)
        self._publish()

    def _cancel(self):
        self._stop.set()
        guest = self._guest
        if guest is not None:
            guest.scope.cancel()
        self._wake.set()

    def capability(self):
        return {"runtimeAvailable": self.runtime_available,
                "twoClientAcceptance": self._capability.get("twoClientAcceptance", "NOT_RUN"),
                "productionReady": self._capability.get("productionReady") is True}

    def snapshot(self):
        with self._lock:
            return copy.deepcopy(self._view)

    def _publish(self):
        with self._lock:
            idle = self._phase in {"idle", "peer-closed", "context-blocked", "error"} and self._role == "none"
            ready = self._session is not None and self._native_state not in {"closed", "error", "starting"}
            friends = [{"id": peer, "name": name, "canInvite": self._phase == "hosting" and not self._busy}
                       for peer, name in list(self._friends.items())[:256]]
            invitations = [{"token": token, "fromName": self._friends.get(row["senderId"], ""),
                            "expiresInSeconds": row["expiresInSeconds"], "canAccept": idle and not self._busy}
                           for token, row in list(self._invites.items())[:8]]
            peers = [{"id": peer, "name": self._friends.get(peer, ""), "state": "invited",
                      "canRevoke": self._phase == "hosting" and not self._busy} for peer in self._grants[:8]]
            value = {"state": self._phase, "revision": self._revision, "sessionGeneration": self._generation,
                     "profileId": self._profile_id, "profileName": self._profile_name, "role": self._role,
                     "friends": friends, "invites": invitations, "peers": peers, "contextReady": ready,
                     "relayStatus": self._relay_status,
                     "canHost": self.runtime_available and idle and not self._busy,
                     "canAccept": self.runtime_available and idle and not self._busy,
                     "canRefreshFriends": self.runtime_available and not self._busy and self._phase != "closing",
                     "canClose": self.runtime_available and (self._busy or self._phase not in {"idle", "disabled"}),
                     "canReconnect": self._phase == "peer-closed" and bool(invitations) and not self._busy,
                     "message": ERRORS.get(self._error, MESSAGES.get(self._phase, MESSAGES["error"])),
                     "error": self._error, "twoClientAcceptance": self._capability.get("twoClientAcceptance", "NOT_RUN")}
            # Expiry countdowns do not invalidate an otherwise current action;
            # the opaque token is checked again by the native session on use.
            def stable(row):
                row = copy.deepcopy(row)
                row.pop("revision", None)
                for invite in row.get("invites", []):
                    invite.pop("expiresInSeconds", None)
                return row
            if stable(value) != stable(self._view):
                self._revision += 1
            value["revision"] = self._revision
            self._view = value

    def handle(self, action, params, status=None):
        if action not in self.ACTIONS:
            raise ValueError("Неизвестное действие Steam.")
        if action == "steamState":
            return {"ok": True, "room": self.snapshot()}
        self.app.require_mutations_allowed()
        with self._lock:
            if not self.runtime_available:
                raise ValueError(ERRORS["steamworks-release-blocked"])
            if (type(params.get("expectedRevision")) is not int or params["expectedRevision"] != self._revision
                    or params.get("sessionGeneration") != self._generation):
                raise ValueError(ERRORS["steam-service-stale"])
            if self._busy and action != "steamClose":
                raise ValueError(ERRORS["steam-service-busy"])
            if action == "steamClose" and self._close_requested.is_set():
                return {"ok": True, "room": self.snapshot()}
            if self._commands.full():
                raise ValueError(ERRORS["steam-service-busy"])
            allowed = {"expectedRevision", "sessionGeneration"} | {
                "steamFriends": set(), "steamHost": {"id"}, "steamInvite": {"friendId"},
                "steamAccept": {"token", "id"}, "steamRejoin": {"token", "id"},
                "steamDismiss": {"token"}, "steamRevoke": {"peerId"}, "steamClose": set(),
            }[action]
            if set(params) - allowed:
                raise ValueError(ERRORS["steam-room-state"])
            if action in {"steamHost", "steamAccept", "steamRejoin"} and (
                    type(params.get("id")) is not str or not steam_game.RUN_ID.fullmatch(params["id"])):
                raise ValueError(ERRORS["steam-game-version"])
            if action in {"steamAccept", "steamRejoin", "steamDismiss"} and (
                    type(params.get("token")) is not str or params["token"] not in self._invites):
                raise ValueError(ERRORS["steam-invite-expired"])
            if action == "steamInvite" and (params.get("friendId") not in self._friends or self._phase != "hosting"):
                raise ValueError(ERRORS["steam-friend-unavailable"])
            if action == "steamRevoke" and (params.get("peerId") not in self._grants or self._phase != "hosting"):
                raise ValueError(ERRORS["steam-friend-unavailable"])
            self._busy = True
            self._error = ""
            if action == "steamClose":
                self._close_requested.set()
                if self._guest is not None:
                    self._guest.scope.cancel()
                self._phase = "closing"
            elif action == "steamFriends" and self._session is None:
                self._phase = "network-starting"
            self._commands.put_nowait((action, dict(params)))
            self._publish()
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, daemon=True, name="blockharbor-steam")
                self._thread.start()
            self._wake.set()
            return {"ok": True, "room": self.snapshot()}

    def _ensure_session(self):
        if self._close_requested.is_set():
            raise _PendingClose()
        if self._session is None:
            session = self._factory()
            with self._lock:
                cancelled = self._stop.is_set() or self._close_requested.is_set()
                if not cancelled:
                    self._session = session
                    self._generation = secrets.token_hex(16)
                    self._native_state = "idle"
            if cancelled:
                try:
                    session.close()
                finally:
                    if self._stop.is_set():
                        raise lifecycle.OperationCancelled()
                    raise _PendingClose()
        return self._session

    def _execute(self, action, params):
        if action == "steamClose":
            self._drop_room("closing")
            self._close_requested.clear()
            return
        if action == "steamHost":
            if self._role != "none":
                raise steam_game.GameUnavailable("steam-room-state")
            owned = steam_game.selected_game(self.app, params["id"])
            self._ensure_session()
            with self._lock:
                if self._close_requested.is_set():
                    raise _PendingClose()
                self._host, self._role = owned, "host"
                self._profile_id, self._profile_name = owned.profile_id, _name(owned.profile_name, "Minecraft")
                self._phase, self._host_deadline = "waiting-lan", time.monotonic() + 300
            return
        if action in {"steamAccept", "steamRejoin"}:
            if self._role != "none":
                raise steam_game.GameUnavailable("steam-room-state")
            profile = steam_game.require_profile(self.app, params["id"], guest=True)
            session = self._ensure_session()
            session.join(params["token"])
            with self._lock:
                if self._close_requested.is_set():
                    raise _PendingClose()
                self._join_profile = profile["id"]
                self._profile_id, self._profile_name = profile["id"], _name(profile["name"], "Minecraft")
                self._role, self._phase = "guest", "joining"
            return
        session = self._ensure_session()
        if action == "steamFriends":
            session.friends()
            with self._lock:
                if self._role == "none" and not self._close_requested.is_set():
                    self._phase = "idle"
        elif action == "steamInvite":
            session.invite(int(params["friendId"]))
        elif action == "steamDismiss":
            session.dismiss(params["token"])
        elif action == "steamRevoke":
            session.revoke(int(params["peerId"]))

    def _drop_room(self, phase, error=""):
        if self._guest is not None:
            self._guest.scope.cancel()
        self._guest = self._host = None
        self._join_profile = ""
        self._role, self._phase, self._error = "none", phase, error
        self._generation = secrets.token_hex(16)
        self._invites, self._grants = {}, []
        if self._session is not None:
            self._session.close_room()
        elif phase == "closing":
            self._phase = "idle"

    def _tick(self):
        session = self._session
        if session is None:
            return
        native = session.snapshot()
        if self._stop.is_set() or self._close_requested.is_set():
            return
        self._native_state = native.get("state", "closed")
        self._relay_status = native.get("relayStatus", "unknown")
        if self._relay_status not in {"unknown", "checking", "available", "unavailable"}:
            self._relay_status = "unknown"
        friends = {}
        for row in native.get("friends", [])[:256]:
            if isinstance(row, dict) and _id(row.get("id")):
                friends[row["id"]] = _name(row.get("name"), "")
        offers = {}
        for row in native.get("invitations", [])[:8]:
            if (isinstance(row, dict) and type(row.get("token")) is str and TOKEN.fullmatch(row["token"])
                    and _id(row.get("senderId")) and type(row.get("expiresInSeconds")) is int
                    and 0 < row["expiresInSeconds"] <= 600):
                offers[row["token"]] = {"senderId": row["senderId"], "expiresInSeconds": row["expiresInSeconds"]}
        self._friends, self._invites = friends, offers
        self._grants = [peer for peer in native.get("grantedPeers", [])[:8] if _id(peer)]
        for event in session.events()[:64]:
            if event.get("kind") == "error":
                self._error = "steam-command-failed"
                if self._role == "guest" or (self._role == "host" and self._phase != "hosting"):
                    self._drop_room("error", self._error)
                    return
        if self._stop.is_set() or self._close_requested.is_set():
            return
        while not self._notices.empty():
            kind, guest = self._notices.get_nowait()
            if kind == "guest-failed" and self._guest is guest:
                self._drop_room("error", "steam-game-launch-failed")
                return
        if self._native_state in {"closed", "error"}:
            self._drop_room("context-blocked", "steam-context-unavailable")
            session.close()
            self._session = None
            return
        if self._host is not None:
            if not self._host.valid():
                self._drop_room("peer-closed", "steam-game-ended")
            elif self._phase == "waiting-lan":
                endpoint = self._host.endpoint()
                if endpoint is not None:
                    if self._stop.is_set() or self._close_requested.is_set():
                        return
                    session.host_game(endpoint)
                    with self._lock:
                        if not self._stop.is_set() and not self._close_requested.is_set():
                            self._phase = "network-starting"
                elif time.monotonic() >= self._host_deadline:
                    self._drop_room("error", "steam-game-log-unavailable")
            elif self._native_state == "hosting":
                self._phase = "hosting"
            elif self._native_state in {"idle", "closing"}:
                self._drop_room("peer-closed", "steam-game-ended")
        elif self._role == "guest":
            if self._native_state == "joined" and (native.get("bridge") or {}).get("closed") is True:
                self._drop_room("peer-closed", "steam-guest-connection-lost")
            elif self._native_state == "joined" and self._guest is None:
                with self._lock:
                    if self._stop.is_set() or self._close_requested.is_set():
                        return
                    guest = GuestLaunch(self, self._join_profile, native.get("address"), self._generation)
                    self._guest = guest
                    self._phase = "launching"
                self.app.play_steam_guest(guest)
            elif self._native_state not in {"joining", "joined"}:
                self._drop_room("peer-closed", "steam-guest-connection-lost")
            elif self._guest is not None and self._guest.game is not None:
                if not self._guest.game.valid():
                    self._drop_room("peer-closed", "steam-game-ended")
                else:
                    bridge = native.get("bridge") or {}
                    epoch, streams = bridge.get("connectionEpoch"), bridge.get("streams")
                    connected = (type(epoch) is int and epoch > 0 and type(streams) is int
                                 and 0 < streams <= 4 and bridge.get("closed") is False)
                    guest = self._guest
                    if guest.login_epoch is not None:
                        if not connected or guest.login_epoch != epoch:
                            self._drop_room("peer-closed", "steam-guest-connection-lost")
                    elif guest.quick_play is not None and guest.quick_play.login_received(guest.game):
                        if connected:
                            guest.login_epoch = epoch
                            self._phase = "joined"
                        else:
                            self._drop_room("peer-closed", "steam-guest-connection-lost")
                    else:
                        now = time.monotonic()
                        attempted = type(epoch) is int and epoch > 0 and streams == 0
                        if attempted:
                            if guest.disconnected_at is None:
                                guest.disconnected_at = now
                            elif now - guest.disconnected_at >= 2:
                                self._drop_room("peer-closed", "steam-guest-connection-lost")
                        else:
                            guest.disconnected_at = None
                        if (self._guest is guest and guest.started_at is not None
                                and now - guest.started_at >= 180):
                            self._drop_room("error", "steam-game-login-timeout")
        elif self._phase == "closing" and self._native_state == "idle":
            self._phase = "idle"

    def _run(self):
        try:
            with lifecycle.bind(self.app.scope):
                while not self._stop.is_set():
                    try:
                        action, params = self._commands.get_nowait()
                    except queue.Empty:
                        action = None
                    try:
                        if action is not None:
                            self._execute(action, params)
                        if not self._close_requested.is_set():
                            self._tick()
                    except lifecycle.OperationCancelled:
                        break
                    except _PendingClose:
                        pass
                    except Exception as error:
                        code = str(error) if isinstance(error, steam_game.GameUnavailable) else "steam-context-unavailable" if self._session is None else "steam-command-failed"
                        code = code if code in ERRORS else "steam-command-failed"
                        if self._role == "guest" or (self._role == "host" and self._phase != "hosting"):
                            self._drop_room("error", code)
                        else:
                            self._error = code
                            self._phase = "context-blocked" if code == "steam-context-unavailable" else "error"
                    finally:
                        if action is not None:
                            self._busy = not self._commands.empty()
                        self._publish()
                    self._wake.wait(0.2)
                    self._wake.clear()
        finally:
            guest, session = self._guest, self._session
            try:
                if guest is not None:
                    guest.scope.cancel()
                if session is not None:
                    session.close()
            except Exception:
                pass  # Cleanup must still detach cancellation, without echoing native diagnostics.
            finally:
                self._session = None
                self._remove_cancel()

    def close(self, timeout=2):
        self._cancel()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(max(0, timeout))
        elif thread is None and not self.app.scope.event.is_set():
            # A cancelled scope clears its callbacks in cancel's deferred
            # dispatch. Unregistering here would wait on an unrelated atomic
            # game/job guard and defeat App.close's bounded shutdown.
            self._remove_cancel()
