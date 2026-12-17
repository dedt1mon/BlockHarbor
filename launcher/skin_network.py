"""Publish local appearances and configure CSL receivers before a game launch.

Minecraft's local profile has no authenticated name authority. A random owner
key prevents an unrelated launcher from overwriting an already claimed name;
Microsoft profiles retain the official Mojang skin source ahead of this API.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
import threading
import time
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import aliases, lifecycle, privacy, product, skins, skin_sync, skin_identity, vanilla_skin
from .community_catalog import ORIGIN
from .version import VERSION

ROOT = ORIGIN + "/v1/skins/"
_SOURCE = "BlockHarbor shared skins"
_LOCK = threading.RLock()
_MAX_REPLY = 4096
_REFRESH = 10 * 60
_RETRY = 60
_NETWORK_BUDGET = 6
_UNAVAILABLE = "Сервис общих скинов временно недоступен. Локальный скин сохранён."
_OLD_REJECTION = "Сервис отклонил ключ общего скина. Локальный скин сохранён."
_CONFLICT = (
    "Для общего скина этого ника нужен прежний ключ владельца. Ник и локальный скин доступны для игры. "
    "Полное удаление очищает локальные ключи и при доступном сервисе снимает свою публикацию. "
    "Запись с утраченным ключом нельзя удалить по одному нику."
)


class SkinNetworkError(ValueError):
    def __init__(self, message, *, code="unavailable"):
        super().__init__(message)
        self.code = code


class _NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _owner_conflict(response, method):
    # The registry uses 409 for a claimed PUT and a specific JSON error for
    # an unowned DELETE. A gateway, absent IP or missing Authorization header
    # can also yield 401/403. Do not send backup keys for those failures.
    if response.code == 409:
        return True
    if response.code not in (401, 403):
        return False
    if (response.headers or {}).get("Content-Type", "").split(";")[0].strip().lower() != "application/json":
        return False
    try:
        raw = response.read(_MAX_REPLY + 1)
        if len(raw) > _MAX_REPLY:
            return False
        reply = json.loads(raw)
    except (OSError, HTTPException, ValueError, RecursionError):
        return False
    if not isinstance(reply, dict):
        return False
    if "code" in reply:
        return reply["code"] == "skin_owner_mismatch"
    # Also understand the two exact legacy messages until the server upgrade.
    # Never display, store or log a proxy response.
    return (reply.get("error") == "Этот скин принадлежит другому профилю."
            or (method == "PUT" and reply.get("error") ==
                "Этот ник уже используется другим профилем BlockHarbor. Выбери другой ник для общего скина."))


class SkinAPI:
    origin = ORIGIN

    def request_before(self, deadline, method, name, token, pixels=None, model="classic"):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SkinNetworkError("Восстановление общего скина не завершилось вовремя. Ник и локальный скин доступны; передача повторится при следующем запуске.")
        return self.request(method, name, token, pixels, model, timeout=min(_NETWORK_BUDGET, remaining))

    def request(self, method, name, token, pixels=None, model="classic", *, timeout=_NETWORK_BUDGET):
        name = skins.validate_nickname(name)
        if not re.fullmatch(r"[a-f0-9]{64}", token):
            raise SkinNetworkError("Не удалось прочитать ключ общего скина.")
        lifecycle.check()
        headers = {"User-Agent": "BlockHarbor/" + VERSION,
                   "Accept": "application/json", "Authorization": "Bearer " + token}
        if pixels is not None:
            headers.update({"Content-Type": "image/png", "X-Skin-Model": model})
        request = Request(self.origin + "/v1/skins/profile/" + name,
                          method=method, data=pixels, headers=headers)
        try:
            # A cosmetic outage must not turn game preparation into a retry
            # queue. Recovery attempts share the first request's deadline.
            # No redirects: ownership credentials must remain at this origin.
            with lifecycle.response(build_opener(_NoRedirects()).open(request, timeout=timeout)) as response:
                raw = response.read(_MAX_REPLY + 1)
            if len(raw) > _MAX_REPLY:
                raise SkinNetworkError("Сервис скинов вернул слишком большой ответ.")
            value = json.loads(raw)
            if not isinstance(value, dict):
                raise ValueError()
            return value
        except HTTPError as exc:
            code = exc.code
            try:
                conflict = _owner_conflict(exc, method)
            finally:
                exc.close()
            if conflict:
                reason = _CONFLICT
            elif code == 429:
                reason = "Общий скин не обновлён: достигнут лимит сервиса. Повтори позже."
            else:
                reason = _UNAVAILABLE
            raise SkinNetworkError(reason, code="conflict" if conflict else "unavailable") from None
        except (OSError, HTTPException) as exc:
            lifecycle.check()
            raise SkinNetworkError("Не удалось передать скин друзьям. Игра запустится с локальным скином; передача повторится при следующем запуске.") from exc
        except (ValueError, TypeError, RecursionError) as exc:
            if isinstance(exc, SkinNetworkError):
                raise
            raise SkinNetworkError("Сервис не подтвердил обновление общего скина.") from exc


def _managed_local(source):
    return (isinstance(source, dict) and source.get("type") == "Legacy"
            and re.fullmatch(r"BlockHarbor [a-z0-9_]{3,16}", str(source.get("name", "")))
            and re.fullmatch(r"LauncherSkins/[a-z0-9_]{3,16}/skin-\{USERNAME\}\.png",
                             str(source.get("skin", ""))))


def _managed_shared(source):
    return (isinstance(source, dict) and source.get("name") == _SOURCE
            and source.get("type") == "CustomSkinAPI" and source.get("root") == ROOT)


def disable_receiver(instance_dir):
    """Remove only our network source; keep local skins and imported settings."""
    instance = Path(instance_dir).resolve()
    config = instance / "CustomSkinLoader" / "CustomSkinLoader.json"
    if (config.is_symlink() or config.parent.resolve() != config.parent
            or not config.resolve().is_relative_to(instance)):
        raise skins.SkinError("Файл настроек загрузчика скинов перенаправлен.")
    if not config.exists():
        return
    if config.stat().st_size > 2 * 1024**2:
        raise skins.SkinError("Файл настроек загрузчика скинов слишком велик.")
    try:
        data = json.loads(config.read_text("utf-8-sig"))
    except (ValueError, UnicodeError) as exc:
        raise skins.SkinError("Не удалось прочитать настройки загрузчика скинов.") from exc
    if not isinstance(data, dict) or not isinstance(data.get("loadlist", []), list):
        raise skins.SkinError("Проверь формат настроек загрузчика скинов.")
    remaining = [source for source in data.get("loadlist", []) if not _managed_shared(source)]
    if remaining != data.get("loadlist", []):
        data["loadlist"] = remaining
        skins._write_inside(instance, config, (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode())


def enforce_privacy(store, instance_dir):
    """Recheck a possibly changed choice at the final owned launch boundary."""
    enabled = privacy.skin_sharing_enabled(store)
    if not enabled:
        disable_receiver(instance_dir)
    return enabled


def configure_receiver(instance_dir, nickname, *, local_profile=True, has_skin=False, shared_enabled=True):
    """Use one owned local texture plus the shared API, preserving other sources."""
    name = skins.validate_nickname(nickname) if nickname else ""
    instance = Path(instance_dir).resolve()
    config = instance / "CustomSkinLoader" / "CustomSkinLoader.json"
    if (config.is_symlink() or config.parent.resolve() != config.parent
            or not config.resolve().is_relative_to(instance)):
        raise skins.SkinError("Файл настроек загрузчика скинов перенаправлен.")
    if config.exists():
        if config.stat().st_size > 2 * 1024**2:
            raise skins.SkinError("Файл настроек загрузчика скинов слишком велик.")
        try:
            data = json.loads(config.read_text("utf-8-sig"))
        except (ValueError, UnicodeError) as exc:
            raise skins.SkinError("Не удалось прочитать настройки загрузчика скинов.") from exc
        if not isinstance(data, dict) or not isinstance(data.get("loadlist", []), list):
            raise skins.SkinError("Проверь формат настроек загрузчика скинов.")
    else:
        data = {"loadlist": [{"name": "Mojang", "type": "MojangAPI"}],
                "forceLoadAllTextures": False}
    original = json.dumps(data, ensure_ascii=False, sort_keys=True)
    own, others = [], []
    for source in data.get("loadlist", []):
        if _managed_shared(source):
            continue
        if _managed_local(source):
            if has_skin and source["name"] == "BlockHarbor " + name.lower():
                own.append(source)
            # Do not keep another launcher's old local nickname as a higher
            # priority texture for a friend now using that name.
            continue
        others.append(source)
    shared = {"name": _SOURCE, "type": "CustomSkinAPI", "root": ROOT}
    if not shared_enabled:
        data["loadlist"] = own + others
    elif local_profile:
        data["loadlist"] = own + [shared] + others
    else:
        official = [site for site in others if isinstance(site, dict)
                    and site.get("type") in ("MojangAPI", "GameProfile")]
        fallback = [site for site in others if site not in official]
        # Preserve the owner's saved local preview for themselves; third-party
        # local names never override other authenticated Java profiles.
        data["loadlist"] = own + (official or [{"name": "Mojang", "type": "MojangAPI"}]) + [shared] + fallback
    data.setdefault("enableLocalProfileCache", True)
    if json.dumps(data, ensure_ascii=False, sort_keys=True) != original or not config.exists():
        skins._write_inside(instance, config,
                            (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode())
    return config


def _identity_schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS skin_network_identity (
        origin TEXT NOT NULL, profile TEXT NOT NULL, token TEXT NOT NULL,
        username TEXT NOT NULL DEFAULT '',
        digest TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '',
        synced_at REAL NOT NULL DEFAULT 0, attempted_at REAL NOT NULL DEFAULT 0,
        attempt_key TEXT NOT NULL DEFAULT '', last_status TEXT NOT NULL DEFAULT 'local',
        last_message TEXT NOT NULL DEFAULT '', recovery_saved INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(origin,profile))""")
    columns = {row[1] for row in db.execute("PRAGMA table_info(skin_network_identity)")}
    for name, declaration in (("last_status", "TEXT NOT NULL DEFAULT 'local'"),
                              ("last_message", "TEXT NOT NULL DEFAULT ''"),
                              ("recovery_saved", "INTEGER NOT NULL DEFAULT 0")):
        if name not in columns:
            db.execute("ALTER TABLE skin_network_identity ADD COLUMN " + name + " " + declaration)


def initialize_identity(store):
    """Back up saved owner keys on startup, without network or a game launch."""
    with _LOCK, store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        _identity_schema(db)
        # Earlier clients diagnosed every HTTP denial as an invalid key.
        # Correct only that stale profile status; keep keys and history intact.
        db.execute("UPDATE skin_network_identity SET last_message=?,attempt_key='' "
                   "WHERE origin=? AND last_status='unavailable' AND last_message=?",
                   (_UNAVAILABLE, ORIGIN, _OLD_REJECTION))
    skin_identity.migrate(store)


def sharing_status(store, nickname):
    """Public UI status contains no credential, fingerprint or backup paths."""
    result = {"state": "local", "message": "", "canPlay": True, "recoverySaved": False}
    if not privacy.skin_sharing_enabled(store):
        return {**result, "state": "disabled"}
    if not nickname:
        return result
    try:
        name = skins.validate_nickname(nickname).lower()
        with store.connection() as db:
            row = db.execute("SELECT last_status,last_message,recovery_saved FROM skin_network_identity WHERE origin=? AND profile=?",
                             (ORIGIN, name)).fetchone()
        if row:
            result.update(state=row["last_status"], message=row["last_message"],
                          recoverySaved=bool(row["recovery_saved"]))
    except (OSError, ValueError, sqlite3.Error):
        pass
    return result


def _identity(store, origin, name, *, allow_recovery=False):
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        _identity_schema(db)
        profile = name.lower()
        row = db.execute("SELECT * FROM skin_network_identity WHERE origin=? AND profile=?",
                         (origin, profile)).fetchone()
        if row is None:
            recovered = skin_identity.recovery_keys(store, origin, profile)
            key = recovered[0] if recovered else secrets.token_hex(32)
            saved, protected = skin_identity.store_key(store, origin, profile, key)
            db.execute("INSERT INTO skin_network_identity(origin,profile,token,recovery_saved) VALUES (?,?,?,?)",
                       (origin, profile, saved, int(protected)))
            row = db.execute("SELECT * FROM skin_network_identity WHERE origin=? AND profile=?",
                             (origin, profile)).fetchone()
        row = dict(row)
        try:
            row["token"] = skin_identity.read_key(row["token"])
        except (OSError, ValueError, AttributeError) as exc:
            # A damaged SQLite value should not suppress a genuine backup.
            # A candidate is only committed after verified publication. Never
            # generate a replacement or use a recovered key for a DELETE here.
            recovered = skin_identity.recovery_keys(store, origin, profile) if allow_recovery else []
            if recovered:
                row.update(token=recovered[0], last_status="local")
                return row
            raise SkinNetworkError("Не удалось прочитать ключ общего скина. Ник и локальный скин доступны для игры; сохранённые ключи не изменены.") from exc
        return row


def _set_status(store, origin, name, state, message=""):
    with store.connection() as db:
        db.execute("UPDATE skin_network_identity SET last_status=?,last_message=? WHERE origin=? AND profile=?",
                   (state, message, origin, name.lower()))


def synchronize(store, nickname, image=None, model="classic", *, api=None, now=None):
    """Refresh at most every ten minutes, immediately after an appearance edit."""
    if not privacy.skin_sharing_enabled(store):
        return {"shared": False, "disabled": True}
    api = api or SkinAPI()
    now = time.time() if now is None else now
    name = skins.validate_nickname(nickname)
    pixels = skin_sync._texture(image, model) if image is not None else None
    digest = hashlib.sha256(pixels).hexdigest() if pixels is not None else ""
    desired = name.lower() + ":" + digest + ":" + model
    with _LOCK:
        # Independent launcher windows may be playing under different names.
        # Their owner keys must not rename each other's still-active record.
        try:
            row = _identity(store, api.origin, name, allow_recovery=pixels is not None)
        except SkinNetworkError as exc:
            _set_status(store, api.origin, name, exc.code, str(exc))
            raise
        current = row["username"].lower() + ":" + row["digest"] + ":" + row["model"]
        if (pixels is not None and row["last_status"] == "shared"
                and current == desired and 0 <= now-row["synced_at"] < _REFRESH):
            return {"shared": True, "cached": True}
        if pixels is None and not row["username"]:
            if row["last_status"] == "conflict":
                return {"shared": False, "cached": True, "warning": _CONFLICT, "conflict": True}
            if row["last_status"] == "unavailable":
                _set_status(store, api.origin, name, "local")
            return {"shared": False, "cached": True}
        if row["attempt_key"] == desired and 0 <= now-row["attempted_at"] < _RETRY:
            return {"shared": False, "deferred": True}
        with store.connection() as db:
            db.execute("UPDATE skin_network_identity SET attempted_at=?,attempt_key=? WHERE origin=? AND profile=?",
                       (now, desired, api.origin, row["profile"]))
        key = row["token"]
        deadline = time.monotonic() + _NETWORK_BUDGET

        def request(method, target, token, data=None):
            lifecycle.check()
            if not privacy.skin_sharing_enabled(store):
                raise SkinNetworkError("Обмен общими скинами отключён в настройках.", code="disabled")
            if time.monotonic() >= deadline:
                raise SkinNetworkError("Восстановление общего скина не завершилось вовремя. Ник и локальный скин доступны; передача повторится при следующем запуске.")
            bounded = getattr(api, "request_before", None)
            return (bounded(deadline, method, target, token, data, model) if callable(bounded)
                    else api.request(method, target, token, data, model))

        try:
            if pixels is None:
                result = request("DELETE", row["username"], key)
                if result.get("removed") is not True:
                    raise SkinNetworkError("Сервис не подтвердил снятие старого скина.")
                name, model = "", ""
            else:
                try:
                    result = request("PUT", name, key, pixels)
                except SkinNetworkError as exc:
                    if exc.code != "conflict":
                        raise
                    # A reinstalled launcher may already have created a new
                    # key. Only try secrets actually retained by this user.
                    candidates = [candidate for candidate in skin_identity.recovery_keys(store, api.origin, row["profile"])
                                  if candidate != key]
                    for candidate in candidates:
                        try:
                            result = request("PUT", name, candidate, pixels)
                            key = candidate
                            break
                        except SkinNetworkError as recovery_error:
                            if recovery_error.code != "conflict":
                                raise
                    else:
                        raise exc
                if (not isinstance(result.get("username"), str)
                        or result["username"].lower() != name.lower()
                        or result.get("sha256") != digest or result.get("model") != model):
                    raise SkinNetworkError("Сервис не подтвердил обновление общего скина.")
        except SkinNetworkError as exc:
            _set_status(store, api.origin, row["profile"], exc.code, str(exc))
            raise
        with store.connection() as db:
            # Serialize vault merges with another window's startup backup.
            db.execute("BEGIN IMMEDIATE")
            saved, protected = skin_identity.store_key(store, api.origin, row["profile"], key, preferred=True)
            db.execute("UPDATE skin_network_identity SET token=?,username=?,digest=?,model=?,synced_at=?,last_status=?,last_message='',attempt_key='',recovery_saved=? WHERE origin=? AND profile=?",
                       (saved, name, digest, model, now, "shared" if pixels is not None else "local",
                        int(protected), api.origin, row["profile"]))
        return {"shared": pixels is not None, "cached": False}


def _protect_local_appearance(instance_dir, nickname, model, *, shared_enabled=True):
    # A neutral, local-only texture covers just this exact nickname when the
    # user has removed their PNG after a claim conflict. Other friends still
    # receive shared skins. It is never uploaded or added to the wardrobe.
    from PIL import Image, ImageDraw

    pixels = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(pixels)
    for rectangle, color in (((0, 0, 31, 15), (155, 169, 165, 255)),
                             ((16, 16, 39, 31), (57, 78, 65, 255)),
                             ((40, 16, 55, 31), (57, 78, 65, 255)),
                             ((0, 16, 15, 31), (39, 49, 49, 255)),
                             ((16, 48, 31, 63), (39, 49, 49, 255)),
                             ((32, 48, 47, 63), (57, 78, 65, 255))):
        draw.rectangle(rectangle, fill=color)
    skins.install_local_skin(skins._encode_png(pixels), instance_dir, nickname, model)
    configure_receiver(instance_dir, nickname, local_profile=True, has_skin=True,
                       shared_enabled=shared_enabled)


def prepare_player(store, instance_dir, version, loader, nickname, image=None,
                   model="classic", *, mode="local", status=None, notify=None):
    """Prepare optional cosmetics; an explicit privacy choice must be honoured."""
    enabled = enforce_privacy(store, instance_dir)
    # An unreadable/redirected configuration must not silently leave our
    # previous network source enabled against an explicit privacy choice.
    result = {"supported": False, "disabled": not enabled}
    lan_skin = None
    try:
        if mode == "local" and vanilla_skin.supported(version, loader):
            result.update(supported=True, shared=False)
            if image is not None:
                result["vanilla"] = vanilla_skin.capture(image, model)
            return result
        from . import builtin_mods
        if aliases.skin_release(version, loader) is None or "skin-loader" in builtin_mods.omitted(instance_dir, version, loader):
            return result
        if not enabled and image is None:
            result = {"supported": True, "shared": False, "disabled": True}
            return result
        if status:
            status("Готовим скины игроков…")
        aliases.ensure_skin_support(instance_dir, version, loader)
        if image is not None and nickname:
            skins.install_local_skin(image, instance_dir, nickname, model)
        enabled = privacy.skin_sharing_enabled(store)
        configure_receiver(instance_dir, nickname, local_profile=mode == "local",
                           has_skin=image is not None, shared_enabled=enabled)
        # Take a snapshot for this launch only. Never republish an old local
        # file just because a previous receiver left its configuration behind.
        if (mode == "local" and enabled and image is not None and nickname
                and product.game_features_enabled()):
            lan_skin = vanilla_skin.capture(image, model)
        # Online accounts use their authenticated Minecraft profile. Do not
        # claim an unauthenticated shared name on their behalf.
        result = synchronize(store, nickname, image, model) if mode == "local" and enabled else {"shared": False, "disabled": not enabled}
        if result.get("conflict") and image is None:
            _protect_local_appearance(instance_dir, nickname, model,
                                      shared_enabled=privacy.skin_sharing_enabled(store))
        result = {"supported": True, **result}
        return result
    except (OSError, ValueError) as exc:
        lifecycle.check()
        message = str(exc) if isinstance(exc, (SkinNetworkError, skins.SkinError)) else "Не удалось подготовить общие скины. Запуск игры продолжен."
        quiet_conflict = isinstance(exc, SkinNetworkError) and exc.code == "conflict"
        if quiet_conflict and image is None and mode == "local":
            try:
                _protect_local_appearance(instance_dir, nickname, model,
                                          shared_enabled=privacy.skin_sharing_enabled(store))
            except (OSError, ValueError):
                lifecycle.check()
                quiet_conflict = False
                message = "Не удалось подготовить локальный вид персонажа в этой сборке. Запуск игры продолжен."
        # A claimed shared nickname is an internal publishing state, not an
        # unsolicited warning about the player's usable local nickname/skin.
        # A failed local fallback is still a real error the player should see.
        if notify and not quiet_conflict:
            event = hashlib.sha256((nickname + "\0" + message).encode()).hexdigest()[:24]
            notify(message, "error", event_key="skin-network:" + event + ":" + str(int(time.time()) // 600))
        result = {"supported": True, "shared": False, "warning": message}
        return result
    finally:
        # Downloads, publishing and a conflict fallback may have yielded to
        # another settings window. Cleanup is outside the cosmetic error
        # handler: a failed privacy change must not be swallowed as a warning.
        if not enforce_privacy(store, instance_dir):
            result.update(shared=False, disabled=True)
        elif lan_skin is not None:
            # A registry outage must not disable the peer handoff.
            result["lan_skin"] = lan_skin
