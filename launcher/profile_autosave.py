"""Small ordered player-profile commits, independent of Minecraft file jobs."""

from __future__ import annotations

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
                        # Existing windows deliberately keep their own texture.
                        # A model-only edit must also fit the latest persisted
                        # default PNG, which another window may have replaced.
                        # Its wardrobe/explicit Java path need not use our
                        # registry lock, so validate and write in one SQLite
                        # transaction without overwriting that omitted PNG.
                        with app.store.connection() as db:
                            db.execute("BEGIN IMMEDIATE")
                            row = db.execute("SELECT value FROM settings WHERE key='skinDigest'").fetchone()
                            persisted_skin = app.skin_path(row[0] if row else "")
                            if persisted_skin.is_file():
                                skins.appearance_skin(persisted_skin, model)
                            db.executemany("REPLACE INTO settings VALUES (?, ?)", values.items())
                        app.store.remember(values)
                    elif values:
                        app.store.set_many(values)
                    if ordered:
                        self.sessions[session] = (revision, moment)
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

    def _schedule_sync(self):
        with self.lock:
            self.sync_pending = True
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
                    try:
                        with self.app.coordinator.operation(wait=True, timeout=5):
                            self.app.require_mutations_allowed()
                            self.app.experience.sync_game_wardrobes()
                    except SessionBusy:
                        with self.lock:
                            self.sync_pending = True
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
