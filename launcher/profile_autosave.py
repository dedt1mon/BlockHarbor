"""Small ordered player-profile commits, independent of Minecraft file jobs."""

from __future__ import annotations

import hashlib
import re
import threading
import time

from . import lifecycle, skins
from .sessions import SessionBusy


SESSION_LIMIT = 256
SESSION_TTL = 3600
_SESSION = re.compile(r"(?:[a-f0-9]{32}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})\Z")


class ProfileAutosave:
    def __init__(self, app):
        self.app = app
        self.lock = threading.RLock()
        self.sessions = {}
        self.sync_pending = False
        self.apply_pending = False
        self.sync_worker = None

    @staticmethod
    def _ordering(params):
        ordered = "profileSession" in params or "profileRevision" in params
        session, revision = params.get("profileSession"), params.get("profileRevision")
        if ordered and (
            not isinstance(session, str) or not _SESSION.fullmatch(session)
            or type(revision) is not int or not 1 <= revision <= 2**53 - 1
        ):
            raise ValueError("Некорректный запрос автосохранения профиля.")
        return ordered, session, revision

    def _receipt(self, params, uploaded, revision, *, ignored=False, skin_present=None):
        store = self.app.store
        fields = {key for key in ("nickname", "realName", "model") if key in params}
        if uploaded:
            fields.add("model")
        saved = {key: store.get(key, "classic" if key == "model" else "") for key in fields}
        if uploaded or "model" in params:
            saved["skin"] = self.app.skin_path().is_file() if skin_present is None else skin_present
        result = {"ok": True, "message": "Успешно сохранено", "profile": saved}
        if revision is not None:
            result["profileRevision"] = revision
        if ignored:
            result["ignored"] = True
        return result

    def save(self, params, uploaded):
        """Commit only supplied fields; an omitted/unfinished nickname is irrelevant."""
        ordered, session, revision = self._ordering(params)
        if uploaded is not None and not isinstance(uploaded, bytes):
            raise ValueError("Выбери скин в формате PNG.")
        if uploaded and len(uploaded) > 1024 * 1024:
            raise ValueError("Файл скина превышает 1 МБ.")
        app, values = self.app, {}
        with app.activity(), self.lock:
            app.require_mutations_allowed()
            moment = time.monotonic()
            self.sessions = {key: value for key, value in self.sessions.items()
                             if moment - value[1] <= SESSION_TTL}
            if ordered:
                prior = self.sessions.get(session)
                if prior and revision <= prior[0]:
                    return self._receipt(params, uploaded, prior[0], ignored=True)
                if prior is None and len(self.sessions) >= SESSION_LIMIT:
                    raise ValueError("Открыто слишком много сессий автосохранения профиля.")

            # Validate the entire supplied patch before writing a texture or DB.
            # Never copy stale defaults from this window into another field.
            if "nickname" in params:
                values["nickname"] = app.requested_nickname(params)
            if "realName" in params:
                real = params["realName"]
                if not isinstance(real, str):
                    raise ValueError("Укажи имя своего профиля Minecraft.")
                values["realName"] = skins.validate_nickname(real) if real.strip() else ""
            # The short registry lock shares the updater's handoff boundary but
            # does not wait for a download's Minecraft-files operation lock.
            # Cancellation cannot split the texture/SQLite commit. A failed
            # write leaves the old content-addressed texture and pointer intact.
            with app.coordinator.registry():
                app.require_mutations_allowed()
                app.coordinator._require_no_update()
                model = params.get("model", app.store.get("model", "classic"))
                if uploaded or "model" in params:
                    skins._check_model(model)
                if "model" in params:
                    values["model"] = model
                pixels, skin_present = None, None
                if uploaded:
                    pixels = skins.appearance_skin(uploaded, model)
                    values["model"] = model
                    skin_present = True
                elif "model" in params:
                    current = app.skin_path()
                    skin_present = current.is_file()
                    if skin_present:
                        skins.appearance_skin(current, model)

                with lifecycle.guard():
                    app.require_mutations_allowed()
                    if pixels is not None:
                        values["skinDigest"] = skins.save_texture(app.store.root, pixels)
                    if "model" in values and pixels is None:
                        # A model-only edit must also fit this slot's latest
                        # persisted PNG. Its wardrobe/Java path need not use our
                        # registry lock, so validate and write in one SQLite
                        # transaction without overwriting that omitted PNG.
                        with app.store.connection() as db:
                            db.execute("BEGIN IMMEDIATE")
                            row = db.execute("SELECT value FROM settings WHERE key=?",
                                             (app.store.player_key("skinDigest"),)).fetchone()
                            persisted_skin = app.skin_path(row[0] if row else "")
                            if persisted_skin.is_file():
                                skins.appearance_skin(persisted_skin, model)
                            db.executemany("REPLACE INTO settings VALUES (?, ?)", app.store.player_items(values))
                        app.store.remember(values)
                    elif values:
                        app.store.set_many(values)
                    if ordered:
                        self.sessions[session] = (revision, moment, dict(values), skin_present)
                    result = self._receipt(params, uploaded, revision, skin_present=skin_present)

        if pixels is not None or "model" in values:
            # Local persistence has succeeded. Synchronizing existing in-game
            # selectors is best effort and must never turn that success into an
            # API failure or occupy the launcher's single foreground job slot.
            try:
                self._schedule_sync()
            except Exception:
                pass
        return result

    def read_receipt(self, params):
        """A lost HTTP reply cannot be inferred from the presence of some skin."""
        if set(params) != {"profileSession", "profileRevision"} or not re.fullmatch(
                r"[1-9][0-9]{0,15}", str(params["profileRevision"])):
            raise ValueError("Некорректный запрос автосохранения профиля.")
        _, session, revision = self._ordering({**params, "profileRevision": int(params["profileRevision"])})
        store = self.app.store
        with self.lock:
            prior = self.sessions.get(session)
            if not prior or prior[0] != revision or time.monotonic() - prior[1] > SESSION_TTL:
                return {"ok": False}
            values, present = prior[2:]
            with store.connection() as db:
                db.execute("BEGIN")
                for key, expected in store.player_items(values):
                    row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
                    if not row or row[0] != expected:
                        return {"ok": False}
            if "skinDigest" in values:
                path = self.app.skin_path(values["skinDigest"])
                if (not path.is_file() or path.is_symlink() or path.stat().st_size > 1024 * 1024
                        or hashlib.sha256(path.read_bytes()).hexdigest() != values["skinDigest"]):
                    return {"ok": False}
            profile = {name: value for name, value in values.items() if name != "skinDigest"}
            if present is not None:
                profile["skin"] = present
            return {"ok": True, "profileSession": session, "profileRevision": revision, "profile": profile}

    def add_to_wardrobe(self, params):
        app = self.app
        with app.activity(), self.lock, app.coordinator.registry(), lifecycle.guard():
            app.require_mutations_allowed()
            app.coordinator._require_no_update()
            result = app.experience._save_skin(params, defer_sync=True)
        try:
            self._schedule_sync(apply_skin=False)
        except Exception:
            # The next game launch also synchronizes the saved wardrobe.
            pass
        return result

    def _schedule_sync(self, *, apply_skin=True):
        with self.lock:
            self.sync_pending = True
            # Adding a wardrobe entry must not select the main profile in
            # an active room. Preserve any pending explicit player choice.
            self.apply_pending |= apply_skin
            if self.sync_worker is not None:
                return
            with self.app.lifecycle_lock:
                self.app.scope.check()
                thread = threading.Thread(target=self._sync, daemon=True,
                                          name="blockharbor-profile-wardrobe")
                self.sync_worker = thread
                try:
                    thread.start()
                except BaseException:
                    self.sync_worker = None
                    raise

    def _sync(self):
        try:
            with self.app.activity():
                # Rapid model/PNG edits coalesce, while a save arriving during a
                # running sync requests one more pass using the latest profile.
                lifecycle.wait(0.15)
                while True:
                    with self.lock:
                        if not self.sync_pending:
                            self.sync_worker = None
                            return
                        self.sync_pending = False
                        apply_skin, self.apply_pending = self.apply_pending, False
                    try:
                        with self.app.coordinator.operation(wait=True, timeout=5):
                            self.app.require_mutations_allowed()
                            if apply_skin:
                                self.app.apply_player_skin()
                            self.app.experience.sync_game_wardrobes()
                    except SessionBusy:
                        with self.lock:
                            self.sync_pending = True
                            self.apply_pending |= apply_skin
                        lifecycle.wait(0.5)
                    except lifecycle.OperationCancelled:
                        raise
                    except Exception:
                        # Per-build diagnostics belong to the sync hook inside
                        # its operation guard. In particular, an update handoff
                        # must not trigger a new unguarded notification write.
                        # The next launch prepares choices from the saved PNG.
                        pass
        except lifecycle.OperationCancelled:
            pass
        finally:
            with self.lock:
                if self.sync_worker is threading.current_thread():
                    self.sync_worker = None
