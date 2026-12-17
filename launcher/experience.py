"""Personalization, local media, notification history and UI preferences."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import secrets
import stat
import subprocess
import threading
import time
from pathlib import Path

from PIL import Image, ImageOps

from . import build_errors, game_runs, game_wardrobe, lifecycle, product, skins, ui_fonts
from .diagnostics import redact
from .file_exports import save_to_downloads
from .modfiles import file_stamp
from .store import clean_filename, input_profile

COLORS = ("green", "blue", "purple", "orange", "rose")
UI_THEMES = ("dark", "midnight", "violet", "light")
UI_SEASONS = ("auto", "winter", "spring", "summer", "autumn")
THEME_COLORS = {"dark": "#101516", "midnight": "#0e1523", "violet": "#191420", "light": "#edf1f4"}
ACCENT_COLORS = {"green": "#c5f478", "blue": "#9bcaff", "purple": "#c6afff", "orange": "#ffc285", "rose": "#ffabc5"}
LIGHT_ACCENT_COLORS = {"green": "#36703c", "blue": "#235eae", "purple": "#7146af", "orange": "#965017", "rose": "#a43b66"}
# Optional overrides are sparse in the UI. An empty setting follows the
# theme again, including after a future change to a base color.
DETAIL_COLORS = ("mainBackground", "panel", "sidebar", "divider",
                 "mainText", "secondaryText", "activeTab", "activeLabel",
                 "button", "primaryButton", "deleteButton", "input",
                 "toggle", "scrollbar", "progress", "highlight")
DEFAULT_DETAILS = {"uiDetail:" + key: "" for key in DETAIL_COLORS}
DEFAULT_APPEARANCE = {**DEFAULT_DETAILS, "uiTheme": "dark", "uiAccent": "green", "uiThemeColor": "#101516",
                      "uiSurfaceColor": "#192021", "uiAccentColor": "#c5f478", "uiTextColor": "#f1f3ec",
                      "uiScale": "100", "reducedMotion": "0", "uiFont": ""}
CACHE_BUDGET = 256 * 1024 * 1024
SCREENSHOT_LIMIT = 120
SCREENSHOT_MAX_BYTES = 32 * 1024 * 1024
SCREENSHOT_TRASH = ".blockharbor-trash"
APPEARANCE_SESSION_LIMIT = 256
APPEARANCE_SESSION_TTL = 60 * 60


class Experience:
    READ_ACTIONS = {"experienceFonts", "experienceSkinReceipt", "experienceState", "experienceGallery", "experienceNotifications", "buildErrors"}
    ACTIONS = READ_ACTIONS | {"experienceSaveBuild", "experienceFavorite", "experiencePreferences", "experienceResetPreferences", "experienceSaveSkin", "experienceUseSkin", "experienceDeleteSkin", "experienceClearNotifications", "experienceReadNotifications", "experienceNotify", "experienceShortcut", "experienceDownloadScreenshot", "experienceDeleteScreenshots", "experienceRestoreScreenshots", "experiencePurgeScreenshots", "experienceClearBuildErrors", "exportBuildErrors"}
    JOBS = set()

    def __init__(self, store, *, running=None, coordinator=None, on_skin_choice=None):
        self.store = store
        self._coordinator = coordinator
        self._on_skin_choice = on_skin_choice
        self._running = running or (lambda _pid: False)
        self._appearance_lock = threading.RLock()
        self._appearance_sessions = {}
        self.media_root = store.root / "media-cache"
        if self.media_root.resolve() != store.root.resolve() / "media-cache":
            raise ValueError("Папка изображений перенаправлена за пределы данных лаунчера.")
        self.media_root.mkdir(exist_ok=True)
        with store.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS build_details(profile TEXT PRIMARY KEY, description TEXT NOT NULL DEFAULT '', group_name TEXT NOT NULL DEFAULT '', favorite INTEGER NOT NULL DEFAULT 0, color TEXT NOT NULL DEFAULT 'green', cover TEXT NOT NULL DEFAULT '');
                CREATE TABLE IF NOT EXISTS wardrobe(id TEXT PRIMARY KEY, name TEXT NOT NULL, digest TEXT NOT NULL, model TEXT NOT NULL, created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS notifications(id INTEGER PRIMARY KEY, created REAL NOT NULL, message TEXT NOT NULL, level TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS gallery_cache(key TEXT PRIMARY KEY, image TEXT NOT NULL, checksum TEXT NOT NULL, created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS notification_events(event_key TEXT PRIMARY KEY, created REAL NOT NULL);
            """)
            # Several launcher windows may open the same pre-migration database.
            # Serialize the inspection and ALTER; never reset existing history.
            db.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(notifications)")}
            if "is_read" not in columns:
                db.execute("ALTER TABLE notifications ADD COLUMN is_read INTEGER NOT NULL DEFAULT 0")
            # Keep IDs monotonic after Clear history so a delayed acknowledgement
            # cannot mark a newly created, reused SQLite rowid as read.
            db.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('notificationSequence','0')")
            largest = db.execute("SELECT COALESCE(MAX(id),0) FROM notifications").fetchone()[0]
            db.execute("UPDATE settings SET value=CAST(MAX(CAST(value AS INTEGER),?) AS TEXT) WHERE key='notificationSequence'", (largest,))

    def metadata(self):
        with self.store.connection() as db:
            return {row["profile"]: dict(row) for row in db.execute("SELECT * FROM build_details")}

    def preferences(self):
        return self.resolve_preferences(self.store.settings())

    @staticmethod
    def resolve_preferences(settings):
        scale = settings.get("uiScale", "100")
        family = settings.get("uiFont", "")
        theme, accent = settings.get("uiTheme", "dark"), settings.get("uiAccent", "green")
        theme = theme if theme in UI_THEMES else "dark"
        accent = accent if accent in COLORS else "green"
        # Existing installations keep their colors; custom values are stored
        # independently so an older window saving unrelated fields cannot erase them.
        theme_color = settings.get("uiThemeColor", "")
        accent_color = settings.get("uiAccentColor", "")
        surface_color = settings.get("uiSurfaceColor", "")
        text_color = settings.get("uiTextColor", "")
        details = {key: value.lower() for key in DETAIL_COLORS
                   if re.fullmatch(r"#[a-fA-F0-9]{6}", value := settings.get("uiDetail:" + key, ""))}
        preview = {}
        if product.profile().development:
            season = settings.get("uiSeason")
            preview["season"] = season if season in UI_SEASONS else "auto"
        return {"theme": theme, "accent": accent,
                **preview,
                **({"detailColors": details} if details else {}),
                "themeColor": theme_color.lower() if re.fullmatch(r"#[a-fA-F0-9]{6}", theme_color) else THEME_COLORS[theme],
                "accentColor": accent_color.lower() if re.fullmatch(r"#[a-fA-F0-9]{6}", accent_color) else (LIGHT_ACCENT_COLORS if theme == "light" else ACCENT_COLORS)[accent],
                # Null means the established derived palette of an older
                # installation. The UI resolves it before displaying a HEX.
                "surfaceColor": surface_color.lower() if re.fullmatch(r"#[a-fA-F0-9]{6}", surface_color) else None,
                "textColor": text_color.lower() if re.fullmatch(r"#[a-fA-F0-9]{6}", text_color) else None,
                "scale": int(scale) if scale in ("85", "90", "100", "110", "120") else 100,
                "fontFamily": family if ui_fonts.valid(family) else "",
                "reducedMotion": settings.get("reducedMotion") == "1",
                "checkUpdatesOnStart": settings.get("checkUpdatesOnStart", "1") == "1"}

    def state(self, pid=None):
        with self.store.connection() as db:
            wardrobe = [dict(row) for row in self.store.wardrobe_rows(db)]
        return {"details": self.metadata(), "preferences": self.preferences(), "wardrobe": wardrobe,
                **self.notification_state()}

    def _wardrobe_entries(self):
        with self.store.connection() as db:
            entries = [dict(row) for row in self.store.wardrobe_rows(db)]
        digest = self.store.get("skinDigest")
        current = {"digest": digest, "model": self.store.get("model", "classic")} if re.fullmatch(r"[a-f0-9]{64}", digest) else None
        return entries, current

    def prepare_game_wardrobe(self, pid, *, status=lambda _: None, player_name=None, player_id=None, instance_dir=None, loader_version=None):
        """Launch hook only: prepare the selector and publish all saved choices."""
        lifecycle.check()
        profile = self.store.profile(pid)
        try:
            folder = self.store.folder(pid).resolve()
            if instance_dir is not None:
                candidate = Path(instance_dir).absolute()
                if candidate != folder:
                    match = re.fullmatch(r"slot-([1-9][0-9]{0,2})", candidate.name)
                    if not match or candidate != game_runs.folder(self.store.root, pid, int(match[1])):
                        raise ValueError("Папка окна Minecraft не относится к выбранной сборке.")
                folder = candidate
            entries, current = self._wardrobe_entries()
            return game_wardrobe.sync(self.store.root, folder, profile["version"], profile["loader"],
                                      entries, current=current, install=True, status=status,
                                      player_name=player_name, player_id=player_id,
                                      loader_version=loader_version)
        except lifecycle.OperationCancelled:
            raise
        except (OSError, ValueError) as error:
            message = "Гардероб в игре не подготовлен: " + str(error)
            self.notify(message, "error", event_key="wardrobe-prepare:" + pid + ":" + hashlib.sha256(message.encode()).hexdigest()[:16])
            return {"supported": bool(game_wardrobe.provider(profile["version"], profile["loader"])),
                    "ready": False, "warning": message}

    def sync_game_wardrobes(self):
        """Event hook: publish PNG choices to existing selectors, never install mods."""
        lifecycle.check()
        entries, current = self._wardrobe_entries()
        # A run slot is allocated independently of a launcher slot. A second
        # launcher can own slot zero and vice versa, even after a crash.
        owners = {}
        if self._coordinator:
            owners = {(row["profile"], row["slot"]): row.get("session")
                      for row in self._coordinator.active_runs()}
        results = []
        for profile in self.store.all():
            if not game_wardrobe.provider(profile["version"], profile["loader"]):
                continue
            try:
                targets = [{"slot": 0, "path": self.store.folder(profile["id"])}]
            except lifecycle.OperationCancelled:
                raise
            except (OSError, ValueError) as error:
                message = "Гардероб сохранён, но не обновлён в сборке «" + profile["name"] + "»: " + str(error)
                self.notify(message, "error", event_key="wardrobe-sync:" + profile["id"] + ":" + hashlib.sha256(message.encode()).hexdigest()[:16])
                results.append({"id": profile["id"], "ready": False, "warning": message})
                continue
            try:
                targets.extend(game_runs.folders(self.store.root, profile["id"]))
            except lifecycle.OperationCancelled:
                raise
            except (OSError, ValueError) as error:
                message = "Гардероб сохранён, но дополнительные окна сборки «" + profile["name"] + "» недоступны: " + str(error)
                self.notify(message, "error", event_key="wardrobe-slots:" + profile["id"] + ":" + hashlib.sha256(message.encode()).hexdigest()[:16])
            for target in targets:
                if self._coordinator:
                    key = (profile["id"], target["slot"])
                    if key in owners and owners[key] != self._coordinator.session:
                        continue
                    if key not in owners and self.store.player_slot != 1:
                        continue
                try:
                    result = game_wardrobe.sync(self.store.root, target["path"], profile["version"], profile["loader"],
                                                entries, current=current, running=self._running(profile["id"]))
                    results.append({"id": profile["id"], "slot": target["slot"], **result})
                except lifecycle.OperationCancelled:
                    raise
                except (OSError, ValueError) as error:
                    message = "Гардероб сохранён, но не обновлён в сборке «" + profile["name"] + "»: " + str(error)
                    self.notify(message, "error", event_key="wardrobe-sync:" + profile["id"] + ":" + hashlib.sha256(message.encode()).hexdigest()[:16])
                    results.append({"id": profile["id"], "slot": target["slot"], "ready": False, "warning": message})
        return results

    def game_wardrobe_state(self, pid=None):
        profiles = self.store.all()
        pid = pid or self.store.get("active")
        profile = next((row for row in profiles if row["id"] == pid), profiles[0] if profiles else None)
        if profile is None:
            return {"supported": False, "ready": False, "hint": ""}
        result = game_wardrobe.describe(self.store.folder(profile["id"]), profile["version"], profile["loader"])
        result.update(id=profile["id"], name=profile["name"], running=self._running(profile["id"]))
        return result

    def notification_state(self):
        # A single SELECT gives the bell and arrival one SQLite read snapshot.
        # A concurrent notification cannot appear only in one half of the UI.
        with self.store.connection() as db:
            row = db.execute("""
                SELECT counts.unread, latest.id, latest.created, latest.message, latest.level, latest.is_read
                FROM (SELECT COUNT(*) AS unread FROM notifications WHERE is_read=0) AS counts
                LEFT JOIN (SELECT id,created,message,level,is_read FROM notifications ORDER BY id DESC LIMIT 1) AS latest ON 1=1
            """).fetchone()
        latest = ({"id": row["id"], "created": row["created"], "message": row["message"],
                   "level": row["level"], "read": bool(row["is_read"])} if row["id"] is not None else None)
        return {"notificationUnread": row["unread"], "notificationLatest": latest}

    def notification_unread(self):
        return self.notification_state()["notificationUnread"]

    def notification_latest(self):
        return self.notification_state()["notificationLatest"]

    def notifications(self):
        with self.store.connection() as db:
            rows = db.execute("SELECT id,created,message,level,is_read FROM notifications ORDER BY id DESC LIMIT 200").fetchall()
        items = [{"id": row["id"], "created": row["created"], "message": row["message"],
                  "level": row["level"], "read": bool(row["is_read"])} for row in rows]
        return {"items": items, "unread": sum(not item["read"] for item in items),
                "lastId": items[0]["id"] if items else 0}

    def read_notifications(self, through_id):
        if type(through_id) is not int or not 0 <= through_id <= 2**63 - 1:
            raise ValueError("Неизвестная отметка прочтения уведомлений.")
        with self.store.connection() as db:
            db.execute("UPDATE notifications SET is_read=1 WHERE id<=?", (through_id,))
            row = db.execute("SELECT COALESCE(SUM(is_read=0),0) AS unread,COALESCE(MAX(id),0) AS lastId FROM notifications").fetchone()
        return {"ok": True, "unread": row["unread"], "lastId": row["lastId"]}

    def notify(self, message, level="info", *, event_key=None, created=None, deduplicate_recent=False):
        message = redact(str(message), self.store.root)[:1000]
        level = level if level in ("info", "success", "error") else "info"
        if not message:
            return False
        if event_key is not None and (not isinstance(event_key, str) or not 1 <= len(event_key) <= 240):
            raise ValueError("Неизвестный ключ уведомления.")
        moment = time.time()
        if created is not None and (type(created) not in (int, float) or not 0 < created <= moment + 300):
            raise ValueError("Некорректное время уведомления.")
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if event_key is not None:
                inserted = db.execute("INSERT OR IGNORE INTO notification_events(event_key,created) VALUES(?,?)", (event_key, moment))
                if not inserted.rowcount:
                    return False
            if event_key is None or deduplicate_recent:
                recent = db.execute("SELECT 1 FROM notifications WHERE message=? AND level=? AND created>? LIMIT 1", (message, level, moment - 4)).fetchone()
                if recent:
                    return False
            db.execute("UPDATE settings SET value=CAST(CAST(value AS INTEGER)+1 AS TEXT) WHERE key='notificationSequence'")
            sequence = int(db.execute("SELECT value FROM settings WHERE key='notificationSequence'").fetchone()[0])
            db.execute("INSERT INTO notifications(id,created,message,level,is_read) VALUES(?,?,?,?,0)",
                       (sequence, created if created is not None else moment, message, level if level in ("info", "success", "error") else "info"))
            db.execute("DELETE FROM notifications WHERE id NOT IN (SELECT id FROM notifications ORDER BY id DESC LIMIT 200)")
        return True

    def media(self, digest):
        if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("Изображение не найдено.")
        path = self.media_root / (digest + ".png")
        if path.is_symlink() or not path.resolve().is_relative_to(self.media_root.resolve()):
            raise ValueError("Изображение недоступно.")
        return path

    def _image(self, source, *, size=(960, 540), crop=False):
        try:
            with Image.open(source) as image:
                if image.width * image.height > 32_000_000:
                    raise ValueError("Изображение слишком большое: максимум 32 мегапикселя.")
                image = ImageOps.exif_transpose(image).convert("RGB")
                if crop:
                    image = ImageOps.fit(image, size, method=Image.Resampling.LANCZOS)
                else:
                    image.thumbnail(size, Image.Resampling.LANCZOS)
                out = io.BytesIO()
                image.save(out, "PNG", optimize=True)
        except (OSError, Image.DecompressionBombError) as exc:
            raise ValueError("Выбери читаемое изображение PNG, JPEG или WebP.") from exc
        raw = out.getvalue()
        digest = hashlib.sha256(raw).hexdigest()
        target = self.media(digest)
        if not target.exists():
            temp = self.media_root / (secrets.token_hex(12) + ".tmp")
            try:
                temp.write_bytes(raw)
                os.replace(temp, target)
            finally:
                temp.unlink(missing_ok=True)
        return digest

    def set_cover(self, pid, raw):
        self.store.profile(pid)
        if len(raw) > 12 * 1024 * 1024:
            raise ValueError("Обложка должна быть меньше 12 МБ.")
        digest = self._image(io.BytesIO(raw), crop=True)
        with self.store.connection() as db:
            db.execute("INSERT OR IGNORE INTO build_details(profile) VALUES(?)", (pid,))
            db.execute("UPDATE build_details SET cover=? WHERE profile=?", (digest, pid))
        self._prune_media()
        return {"ok": True, "cover": digest}

    def _prune_media(self, protected=()):
        # Original screenshots and saved covers/wardrobe remain user content.
        # Only expendable generated previews are evicted; missing previews rebuild.
        with self.store.connection() as db:
            pinned = {r[0] for r in db.execute("SELECT cover FROM build_details WHERE cover<>''")}
            pinned.update(r[0] for r in db.execute("SELECT value FROM settings WHERE key LIKE 'wardrobePreview:%'"))
            db.execute("DELETE FROM settings WHERE key LIKE 'screenshot:%' AND rowid NOT IN (SELECT rowid FROM settings WHERE key LIKE 'screenshot:%' ORDER BY rowid DESC LIMIT 512)")
            db.execute("DELETE FROM gallery_cache WHERE key NOT IN (SELECT key FROM gallery_cache ORDER BY created DESC LIMIT 512)")
        pinned.update(protected)
        files = []
        for path in self.media_root.glob("*.png"):
            if path.is_file() and not path.is_symlink() and path.resolve().parent == self.media_root.resolve():
                info = path.stat()
                files.append((info.st_mtime, info.st_size, path))
        total = sum(size for _, size, _ in files)
        removed = []
        for _, size, path in sorted(files):
            if total <= CACHE_BUDGET:
                break
            if path.stem in pinned:
                continue
            path.unlink(missing_ok=True)
            total -= size
            removed.append(path.stem)
        if removed:
            with self.store.connection() as db:
                db.executemany("DELETE FROM settings WHERE key LIKE 'screenshot:%' AND value=?", [(digest,) for digest in removed])
                db.executemany("DELETE FROM gallery_cache WHERE image=?", [(digest,) for digest in removed])

    @staticmethod
    def _redirected(path):
        info = path.lstat()
        return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)

    def _gallery_folder(self, pid, *, required=False):
        root = self.store.folder(pid)
        if self._redirected(root) or root.resolve() != self.store.instances.resolve() / pid:
            raise ValueError("Папка сборки перенаправлена. Скриншоты недоступны.")
        folder = root / "screenshots"
        if not folder.exists():
            if required or folder.is_symlink():
                raise ValueError("Папка скриншотов не найдена или перенаправлена.")
            return folder
        if not folder.is_dir() or self._redirected(folder) or folder.resolve() != root.resolve() / "screenshots":
            raise ValueError("Папка скриншотов перенаправлена за пределы сборки.")
        return folder

    @staticmethod
    def _safe_directory(parent, name, *, create=False):
        path = parent / name
        if create:
            path.mkdir(exist_ok=True)
        if not path.is_dir() or Experience._redirected(path) or path.resolve() != parent.resolve() / name:
            raise ValueError("Папка удалённых скриншотов недоступна или перенаправлена.")
        return path

    @staticmethod
    def _screenshot_name(name):
        if not isinstance(name, str) or not name or len(name) > 255 or clean_filename(name) != name or Path(name).suffix.lower() != ".png":
            raise ValueError("Недопустимое имя скриншота.")
        return name

    @staticmethod
    def _stamp(info):
        # Windows path stat exposes creation time as ctime while fstat may
        # expose ChangeTime (CPython #157671). Compare the same timestamp kind;
        # content digests and file identity still protect every destructive step.
        created_or_changed = getattr(info, "st_birthtime_ns", info.st_ctime_ns) if os.name == "nt" else info.st_ctime_ns
        return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, created_or_changed)

    def _shot_key(self, pid, path, info):
        value = [pid, path.name, *self._stamp(info), *file_stamp(path)]
        return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode()).hexdigest()

    @staticmethod
    def _shot_token(key, checksum):
        return hashlib.sha256((key + ":" + checksum).encode("ascii")).hexdigest()

    def _read_screenshot(self, path):
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode) or self._redirected(path) or before.st_size > SCREENSHOT_MAX_BYTES:
            raise ValueError("Скриншот недоступен или слишком большой.")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags)
        with os.fdopen(fd, "rb") as source:
            opened = os.fstat(source.fileno())
            if self._stamp(opened) != self._stamp(before):
                raise ValueError("Скриншот изменился. Обнови галерею.")
            raw = source.read(SCREENSHOT_MAX_BYTES + 1)
            if len(raw) > SCREENSHOT_MAX_BYTES or self._stamp(os.fstat(source.fileno())) != self._stamp(opened):
                raise ValueError("Скриншот изменился. Обнови галерею.")
        if self._stamp(path.lstat()) != self._stamp(opened):
            raise ValueError("Скриншот изменился. Обнови галерею.")
        return opened, raw, hashlib.sha256(raw).hexdigest()

    def _trash_manifest(self, pid, batch):
        if not isinstance(batch, str) or not re.fullmatch(r"[a-f0-9]{32}", batch):
            raise ValueError("Удалённые скриншоты не найдены.")
        folder = self._gallery_folder(pid, required=True)
        trash = self._safe_directory(folder, SCREENSHOT_TRASH)
        directory = self._safe_directory(trash, batch)
        manifest = directory / "manifest.json"
        if not manifest.is_file() or self._redirected(manifest) or manifest.stat().st_size > 256 * 1024:
            raise ValueError("Запись об удалении недоступна.")
        try:
            record = json.loads(manifest.read_text(encoding="utf-8"))
            if record["format"] != 1 or record["profile"] != pid or record["batch"] != batch or not isinstance(record["created"], (int, float)):
                raise ValueError()
            entries = record["images"]
            if not isinstance(entries, list) or not 1 <= len(entries) <= SCREENSHOT_LIMIT:
                raise ValueError()
            names = set()
            for entry in entries:
                name = self._screenshot_name(entry["name"])
                if name.casefold() in names or not re.fullmatch(r"[a-f0-9]{64}", entry["checksum"]) or type(entry["size"]) is not int or not 0 <= entry["size"] <= SCREENSHOT_MAX_BYTES:
                    raise ValueError()
                names.add(name.casefold())
        except (KeyError, TypeError, ValueError, UnicodeError) as exc:
            raise ValueError("Запись об удалении повреждена.") from exc
        return directory, record

    def _trash_snapshot(self, pid, batch):
        directory, record = self._trash_manifest(pid, batch)
        available = []
        for entry in record["images"]:
            path = directory / entry["name"]
            try:
                info = path.lstat()
            except FileNotFoundError:
                # A complete receipt can outlive an interrupted move/restore.
                continue
            if not stat.S_ISREG(info.st_mode) or self._redirected(path):
                raise ValueError("Удалённый скриншот недоступен или перенаправлен.")
            available.append((entry, info))
        return directory, record, available

    def _trash_token(self, record, available):
        value = {"record": record, "files": [[entry["name"], *self._stamp(info)] for entry, info in available]}
        return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    def _trash_items(self, pid):
        folder = self._gallery_folder(pid)
        trash = folder / SCREENSHOT_TRASH
        if not trash.exists():
            return []
        self._safe_directory(folder, SCREENSHOT_TRASH)
        batches = []
        for entry in trash.iterdir():
            if re.fullmatch(r"[a-f0-9]{32}", entry.name) and entry.is_dir() and not self._redirected(entry):
                batches.append(entry)
        batches.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        items = []
        for path in batches[:100]:
            try:
                _, record, available = self._trash_snapshot(pid, path.name)
                if available:
                    items.append({"id": path.name, "created": record["created"], "count": len(available), "names": [entry["name"] for entry, _ in available], "size": sum(entry["size"] for entry, _ in available), "token": self._trash_token(record, available)})
            except (OSError, ValueError):
                continue
        return items

    def gallery(self, pid):
        folder = self._gallery_folder(pid)
        files = []
        if folder.is_dir():
            for path in folder.iterdir():
                try:
                    if path.suffix.lower() == ".png" and path.is_file() and not self._redirected(path):
                        files.append((path.stat().st_mtime, path))
                except OSError:
                    continue
        files.sort(key=lambda row: row[0], reverse=True)
        with self.store.connection() as db:
            cached = {row["key"]: dict(row) for row in db.execute("SELECT * FROM gallery_cache")}
        images, updates = [], []
        for _, path in files[:SCREENSHOT_LIMIT]:
            key, checksum = "", ""
            try:
                info = path.lstat()
                if info.st_size > SCREENSHOT_MAX_BYTES:
                    continue
                key = self._shot_key(pid, path, info)
                old = cached.get(key)
                if old and not old["image"]:
                    continue
                if old and self.media(old["image"]).is_file():
                    digest, checksum = old["image"], old["checksum"]
                else:
                    info, raw, checksum = self._read_screenshot(path)
                    key = self._shot_key(pid, path, info)
                    digest = self._image(io.BytesIO(raw), size=(960, 540))
                    updates.append((key, digest, checksum, time.time()))
                images.append({"name": path.name, "modified": info.st_mtime, "size": info.st_size, "image": digest, "token": self._shot_token(key, checksum)})
            except (OSError, ValueError, Image.DecompressionBombWarning):
                if key:
                    updates.append((key, "", checksum, time.time()))
                continue
        if updates:
            with self.store.connection() as db:
                db.executemany("INSERT OR REPLACE INTO gallery_cache VALUES(?,?,?,?)", updates)
        self._prune_media(image["image"] for image in images)
        return {"images": images, "total": len(files), "limit": SCREENSHOT_LIMIT, "trash": self._trash_items(pid)}

    def download_screenshot(self, pid, name, token):
        """Export the exact original selected in the gallery without changing it."""
        folder = self._gallery_folder(pid, required=True)
        name = self._screenshot_name(name)
        if not isinstance(token, str) or not re.fullmatch(r"[a-f0-9]{64}", token):
            raise ValueError("Обнови галерею и выбери скриншот заново.")
        path = folder / name
        info, raw, checksum = self._read_screenshot(path)
        key = self._shot_key(pid, path, info)
        if not secrets.compare_digest(token, self._shot_token(key, checksum)):
            raise ValueError("Скриншот «" + name + "» изменился. Обнови галерею и проверь выбор.")
        # Gallery thumbnails are resized. Verify the bounded source again and
        # hand the original bytes to the native Downloads writer, never a URL.
        try:
            with Image.open(io.BytesIO(raw)) as image:
                if image.format != "PNG" or image.width * image.height > 32_000_000:
                    raise ValueError("Выбери читаемый скриншот PNG до 32 мегапикселей.")
                image.verify()
        except (OSError, SyntaxError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
            raise ValueError("Скриншот повреждён или недоступен для сохранения.") from exc
        self._gallery_folder(pid, required=True)
        saved = save_to_downloads(name, raw)
        return {"ok": True, "name": saved.name, "path": str(saved),
                "message": "Скриншот сохранён в «Загрузки»: " + saved.name}

    def delete_screenshots(self, pid, requested):
        folder = self._gallery_folder(pid, required=True)
        if not isinstance(requested, list) or not 1 <= len(requested) <= SCREENSHOT_LIMIT:
            raise ValueError("Выбери от 1 до 120 скриншотов.")
        seen, checked = set(), []
        # Validate the whole selection before moving anything. A stale selection
        # never deletes a replacement written under the same filename.
        for item in requested:
            if not isinstance(item, dict):
                raise ValueError("Обнови галерею и выбери скриншоты заново.")
            name = self._screenshot_name(item.get("name"))
            if name.casefold() in seen:
                raise ValueError("Один скриншот выбран несколько раз.")
            seen.add(name.casefold())
            token = item.get("token")
            if not isinstance(token, str) or not re.fullmatch(r"[a-f0-9]{64}", token):
                raise ValueError("Обнови галерею и выбери скриншоты заново.")
            path = folder / name
            info, _, checksum = self._read_screenshot(path)
            key = self._shot_key(pid, path, info)
            if not secrets.compare_digest(token, self._shot_token(key, checksum)):
                raise ValueError("Скриншот «" + name + "» изменился. Обнови галерею и проверь выбор.")
            checked.append((path, info, checksum, key))
        self._gallery_folder(pid, required=True)
        trash = self._safe_directory(folder, SCREENSHOT_TRASH, create=True)
        batch = secrets.token_hex(16)
        directory = trash / batch
        directory.mkdir()
        record = {"format": 1, "profile": pid, "batch": batch, "created": time.time(), "images": [{"name": path.name, "size": info.st_size, "checksum": checksum} for path, info, checksum, _ in checked]}
        # Write the complete receipt first. If the process ends mid-batch, every
        # file already moved is discoverable and can still be restored.
        (directory / "manifest.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        moved, skipped = [], []
        for path, info, checksum, key in checked:
            try:
                self._gallery_folder(pid, required=True)
                self._safe_directory(folder, SCREENSHOT_TRASH)
                self._safe_directory(trash, batch)
                if self._stamp(path.lstat()) != self._stamp(info) or self._redirected(path):
                    raise ValueError("Скриншот изменился.")
                os.rename(path, directory / path.name)
                moved.append(key)
            except (OSError, ValueError):
                skipped.append(path.name)
        with self.store.connection() as db:
            db.executemany("DELETE FROM gallery_cache WHERE key=?", [(key,) for key in moved])
        if not moved:
            try:
                safe_directory, _ = self._trash_manifest(pid, batch)
                (safe_directory / "manifest.json").unlink(missing_ok=True)
                safe_directory.rmdir()
            except (OSError, ValueError):
                pass
            raise ValueError("Скриншоты изменились или заняты. Обнови галерею и повтори.")
        message = "Удалено скриншотов: " + str(len(moved)) + ". Их можно вернуть из удалённых."
        if skipped:
            message += " Не удалось переместить: " + str(len(skipped)) + "."
        return {"ok": True, "deleted": len(moved), "skipped": skipped, "batch": batch, "message": message}

    def restore_screenshots(self, pid, batch):
        directory, record = self._trash_manifest(pid, batch)
        folder = self._gallery_folder(pid, required=True)
        checked = []
        for entry in record["images"]:
            source = directory / entry["name"]
            if not source.exists() and not source.is_symlink():
                continue
            info, raw, checksum = self._read_screenshot(source)
            if info.st_size != entry["size"] or checksum != entry["checksum"]:
                raise ValueError("Удалённый скриншот «" + entry["name"] + "» изменился. Восстановление отменено.")
            target = folder / entry["name"]
            if target.exists() or target.is_symlink():
                raise ValueError("В галерее уже есть «" + entry["name"] + "». Переименуй его перед восстановлением.")
            checked.append((source, target, info, checksum))
        if not checked:
            raise ValueError("Эти скриншоты уже восстановлены.")
        # Exclusive creation prevents overwriting a new F2 screenshot even if it
        # appears after the preflight check. Originals remain in trash until the
        # complete copy has been flushed successfully.
        restored = []
        try:
            for source, target, info, checksum in checked:
                self._gallery_folder(pid, required=True)
                self._trash_manifest(pid, batch)
                current, raw, current_checksum = self._read_screenshot(source)
                if self._stamp(current) != self._stamp(info) or current_checksum != checksum:
                    raise ValueError("Удалённый скриншот изменился. Повтори восстановление.")
                with target.open("xb") as output:
                    created = os.fstat(output.fileno())
                    restored.append((target, created.st_dev, created.st_ino))
                    output.write(raw)
                    output.flush()
                    os.fsync(output.fileno())
        except (OSError, ValueError):
            for target, device, inode in reversed(restored):
                try:
                    self._gallery_folder(pid, required=True)
                    info = target.lstat()
                    if (info.st_dev, info.st_ino) == (device, inode) and not self._redirected(target):
                        target.unlink()
                except (OSError, ValueError):
                    pass
            raise
        for source, _, info, _ in checked:
            self._trash_manifest(pid, batch)
            if self._stamp(source.lstat()) == self._stamp(info):
                source.unlink()
        self._trash_manifest(pid, batch)
        if all(not (directory / entry["name"]).exists() for entry in record["images"]):
            (directory / "manifest.json").unlink()
            try:
                directory.rmdir()
            except OSError:
                pass
        return {"ok": True, "restored": len(restored), "message": "Восстановлено скриншотов: " + str(len(restored)) + "."}

    def purge_screenshots(self, pid, batch, token):
        """Permanently remove only the files in one confirmed trash receipt."""
        if not isinstance(token, str) or not re.fullmatch(r"[a-f0-9]{64}", token):
            raise ValueError("Обнови список удалённых скриншотов и подтверди удаление заново.")
        directory, record, available = self._trash_snapshot(pid, batch)
        if not available or not secrets.compare_digest(token, self._trash_token(record, available)):
            raise ValueError("Удалённые скриншоты изменились. Обнови список и проверь выбор.")
        identity = self._stamp(directory.lstat())[:2]
        # Preflight the entire group before the first irreversible unlink. The
        # receipt checksum also catches edits that preserve file timestamps.
        for entry, info in available:
            current, _, checksum = self._read_screenshot(directory / entry["name"])
            if self._stamp(current) != self._stamp(info) or current.st_size != entry["size"] or checksum != entry["checksum"]:
                raise ValueError("Удалённый скриншот «" + entry["name"] + "» изменился. Удаление отменено.")
        removed, skipped = [], []
        for entry, info in available:
            try:
                current_directory, current_record = self._trash_manifest(pid, batch)
                if current_record != record or self._stamp(current_directory.lstat())[:2] != identity:
                    raise ValueError("Группа удалённых скриншотов изменилась.")
                path = current_directory / entry["name"]
                current, _, checksum = self._read_screenshot(path)
                if self._stamp(current) != self._stamp(info) or checksum != entry["checksum"]:
                    raise ValueError("Удалённый скриншот изменился.")
                path.unlink()
                removed.append(entry["name"])
            except (OSError, ValueError):
                skipped.append(entry["name"])
        if not removed:
            raise ValueError("Скриншоты изменились или заняты. Обнови список удалённых и повтори.")
        if not skipped:
            try:
                current_directory, current_record = self._trash_manifest(pid, batch)
                if current_record == record and self._stamp(current_directory.lstat())[:2] == identity:
                    # Never recurse: foreign files, directories and links in the
                    # batch are not part of the user's confirmed selection.
                    if {path.name for path in current_directory.iterdir()} == {"manifest.json"}:
                        (current_directory / "manifest.json").unlink()
                        current_directory.rmdir()
            except (OSError, ValueError):
                # Already removed images stay removed; a leftover receipt is
                # harmless and must not turn successful deletion into an error.
                pass
        message = "Окончательно удалено скриншотов: " + str(len(removed)) + "."
        if skipped:
            message += " Не удалось удалить: " + str(len(skipped)) + ". Обнови список и повтори."
        return {"ok": True, "deleted": len(removed), "skipped": skipped, "batch": batch, "message": message}

    def _favorite(self, p):
        pid, favorite = p.get("id"), p.get("favorite")
        if not isinstance(pid, str) or not re.fullmatch(r"[a-fA-F0-9]{32}", pid):
            raise ValueError("Неверный идентификатор сборки.")
        if type(favorite) is not bool:
            raise ValueError("Укажи, должна ли сборка быть в избранном.")
        with self.store.connection() as db:
            # Keep existence validation and the metadata write in one transaction:
            # another window must not remove this build between them.
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM profiles WHERE id=?", (pid,)).fetchone():
                raise ValueError("Сборка не найдена.")
            db.execute("INSERT OR IGNORE INTO build_details(profile) VALUES(?)", (pid,))
            db.execute("UPDATE build_details SET favorite=? WHERE profile=?", (int(favorite), pid))
        return {"ok": True, "id": pid, "favorite": favorite,
                "message": "Сборка добавлена в избранное." if favorite else "Сборка убрана из избранного."}

    def _save_build(self, p):
        pid = p["id"]
        profile = self.store.profile(pid)
        name, _, _ = input_profile(p.get("name", profile["name"]), profile["version"], profile["loader"])
        description, group = p.get("description", ""), p.get("group", "")
        if not isinstance(description, str) or len(description) > 1200 or not isinstance(group, str) or len(group) > 40:
            raise ValueError("Описание: до 1200 символов, группа: до 40.")
        if any(ord(c) < 32 and c not in "\n\t" for c in description + group):
            raise ValueError("В тексте есть недопустимые символы.")
        color = p.get("color", "green")
        if color not in COLORS:
            raise ValueError("Выбери цвет из списка.")
        with self.store.connection() as db:
            db.execute("UPDATE profiles SET name=? WHERE id=?", (name, pid))
            db.execute("INSERT OR IGNORE INTO build_details(profile) VALUES(?)", (pid,))
            db.execute("UPDATE build_details SET description=?,group_name=?,favorite=?,color=? WHERE profile=?", (description.strip(), group.strip(), int(p.get("favorite") is True), color, pid))
            if p.get("clearCover") is True:
                db.execute("UPDATE build_details SET cover='' WHERE profile=?", (pid,))
        return {"ok": True}

    @staticmethod
    def _wardrobe_id(value):
        if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{32}", value):
            raise ValueError("Некорректный запрос.")
        return value

    def _skin_receipt(self, p):
        sid = self._wardrobe_id(p.get("saveId"))
        with self.store.connection() as db:
            row = self.store.wardrobe_rows(db, skin_id=sid).fetchone()
        if not row or not re.fullmatch(r"[a-f0-9]{64}", row["digest"]):
            return {"ok": False}
        path = self.store.root / "skins" / (row["digest"] + ".png")
        if (not path.is_file() or path.is_symlink() or path.stat().st_size > 1024 * 1024
                or hashlib.sha256(path.read_bytes()).hexdigest() != row["digest"]):
            return {"ok": False}
        return {"ok": True, "saveId": sid, "name": row["name"]}

    def _save_skin(self, p, *, defer_sync=False):
        sid = self._wardrobe_id(p["saveId"]) if "saveId" in p else secrets.token_hex(16)
        name = p.get("name", "Мой скин")
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 60:
            raise ValueError("Название скина: от 1 до 60 символов.")
        digest = self.store.get("skinDigest")
        path = self.store.root / "skins" / (digest + ".png") if re.fullmatch(r"[a-f0-9]{64}", digest) else self.store.root / "skin.png"
        skins.validate_skin(path)
        digest = skins.save_texture(self.store.root, skins.normalized_skin(path))
        model = self.store.get("model", "classic")
        image = self._image(io.BytesIO(skins._encode_png(skins.skin_preview(path, model))), size=(192, 256))
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = self.store.wardrobe_rows(db, skin_id=sid).fetchone()
            if prior:
                if (prior["name"], prior["digest"], prior["model"]) != (name.strip(), digest, model):
                    raise ValueError("Некорректный запрос.")
                return {"ok": True, "saveId": sid, "name": name.strip(), "message": "Скин добавлен в гардероб."}
            if len(self.store.wardrobe_rows(db).fetchall()) >= 80:
                raise ValueError("В гардеробе уже 80 скинов. Удали ненужные и повтори.")
            db.execute("INSERT INTO wardrobe VALUES(?,?,?,?,?)", (sid, name.strip(), digest, model, time.time()))
            if self.store.player_slot != 1:
                db.execute("INSERT INTO wardrobe_players VALUES (?,?)", (sid, self.store.player_slot))
            db.execute("REPLACE INTO settings VALUES (?,?)", ("wardrobePreview:" + sid, image))
        if not defer_sync:
            self.sync_game_wardrobes()
        return {"ok": True, "saveId": sid, "name": name.strip(), "message": "Скин добавлен в гардероб."}

    def shortcut(self, pid):
        profile = self.store.profile(pid)
        executable = Path(os.getenv("BLOCKHARBOR_LAUNCHER_EXE", ""))
        if os.name != "nt" or not executable.is_file() or executable.suffix.lower() != ".exe":
            raise ValueError("Ярлык создаётся в установленном Windows-приложении BlockHarbor.")
        # Values are passed as environment variables, never interpolated into code.
        filename = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", profile["name"]).strip(" .")[:64] or "Сборка"
        name = product.profile().display_name
        icon_index = 0
        if product.profile().development:
            from .window_theme import ICON_INDEX, season_for
            icon_index = ICON_INDEX[season_for(self.store.get("uiSeason"))]
        env = {**os.environ, "BH_SHORTCUT_INDEX": str(icon_index), "BH_SHORTCUT_TARGET": str(executable.resolve()),
               "BH_SHORTCUT_ARGS": subprocess.list2cmdline(["--data", str(self.store.root.resolve()), "--profile", pid]),
               "BH_SHORTCUT_NAME": name + " — " + filename + "-" + pid[:6] + ".lnk",
               "BH_SHORTCUT_DESCRIPTION": "Открыть сборку в " + name}
        script = "$ErrorActionPreference='Stop'; $desktop=[Environment]::GetFolderPath('DesktopDirectory'); $s=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $desktop $env:BH_SHORTCUT_NAME)); $s.TargetPath=$env:BH_SHORTCUT_TARGET; $s.Arguments=$env:BH_SHORTCUT_ARGS; $s.WorkingDirectory=[IO.Path]::GetDirectoryName($env:BH_SHORTCUT_TARGET); $s.IconLocation=$env:BH_SHORTCUT_TARGET+','+$env:BH_SHORTCUT_INDEX; $s.Description=$env:BH_SHORTCUT_DESCRIPTION; $s.Save()"
        system = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        subprocess.run([str(system), "-NoProfile", "-NonInteractive", "-Command", script], env=env, check=True, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        from .windows_identity import mark_desktop_shortcut
        mark_desktop_shortcut(env["BH_SHORTCUT_NAME"], executable)
        return {"ok": True, "message": "Ярлык сборки добавлен на рабочий стол."}

    def _appearance_values(self, p):
        if str(p.get("scale")) not in ("85", "90", "100", "110", "120") or type(p.get("reducedMotion")) is not bool:
            raise ValueError("Неизвестные настройки интерфейса.")
        values = {"uiScale": str(p["scale"]), "reducedMotion": "1" if p["reducedMotion"] else "0"}
        # Persist the preview selection only. Calendar changes and seasonal
        # palettes must never overwrite the user's underlying colors.
        if product.profile().development and "season" in p:
            if not isinstance(p["season"], str) or p["season"] not in UI_SEASONS:
                raise ValueError("Неизвестные настройки оформления.")
            values["uiSeason"] = p["season"]
        if "fontFamily" in p:
            family = p["fontFamily"]
            if family != "" and (not ui_fonts.valid(family) or family not in ui_fonts.installed()):
                raise ValueError("Неизвестные настройки оформления.")
            values["uiFont"] = family
        # Older windows and the update preference control send only their
        # own fields. Keep the saved palette unless explicitly changed.
        for field, setting, choices in (("theme", "uiTheme", UI_THEMES), ("accent", "uiAccent", COLORS)):
            if field in p:
                if not isinstance(p[field], str) or p[field] not in choices:
                    raise ValueError("Неизвестные настройки оформления.")
                values[setting] = p[field]
                if field == "theme":
                    values["uiThemeColor"] = THEME_COLORS[p[field]]
                else:
                    theme = p.get("theme", self.preferences()["theme"])
                    values["uiAccentColor"] = (LIGHT_ACCENT_COLORS if theme == "light" else ACCENT_COLORS)[p[field]]
        for field, setting in (("themeColor", "uiThemeColor"), ("surfaceColor", "uiSurfaceColor"),
                               ("accentColor", "uiAccentColor"), ("textColor", "uiTextColor")):
            if field in p:
                if not isinstance(p[field], str) or not re.fullmatch(r"#[a-fA-F0-9]{6}", p[field]):
                    raise ValueError("Укажи цвет в формате HEX: #RRGGBB.")
                values[setting] = p[field].lower()
        if "detailColors" in p:
            details = p["detailColors"]
            if not isinstance(details, dict) or any(
                key not in DETAIL_COLORS or not isinstance(color, str)
                or not re.fullmatch(r"#[a-fA-F0-9]{6}", color)
                for key, color in details.items()
            ):
                raise ValueError("Неизвестные настройки оформления.")
            # A present map replaces overrides in one transaction. Older
            # clients omit it, so their saves preserve all individual colors.
            values.update(DEFAULT_DETAILS)
            values.update({"uiDetail:" + key: color.lower() for key, color in details.items()})
        if "checkUpdatesOnStart" in p:
            if type(p["checkUpdatesOnStart"]) is not bool:
                raise ValueError("Неизвестный режим проверки обновлений.")
            values["checkUpdatesOnStart"] = "1" if p["checkUpdatesOnStart"] else "0"
        return values

    def _save_preferences(self, action, p):
        # A closing page can send its latest keepalive write while an earlier
        # save is still in flight. Order that one page's writes at the storage
        # boundary; a late older request must not restore its previous palette.
        session, revision = p.get("appearanceSession"), p.get("appearanceRevision")
        ordered = "appearanceSession" in p or "appearanceRevision" in p
        if ordered and (
            not isinstance(session, str)
            or not re.fullmatch(r"(?:[a-f0-9]{32}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})", session)
            or type(revision) is not int or not 1 <= revision <= 2**53 - 1
        ):
            raise ValueError("Некорректный номер сохранения оформления.")
        with self._appearance_lock:
            moment = time.monotonic()
            self._appearance_sessions = {
                key: value for key, value in self._appearance_sessions.items()
                if moment - value[1] <= APPEARANCE_SESSION_TTL
            }
            if ordered:
                prior = self._appearance_sessions.get(session)
                if prior and revision <= prior[0]:
                    return {"ok": True, "ignored": True, "appearanceRevision": prior[0]}
                if prior is None and len(self._appearance_sessions) >= APPEARANCE_SESSION_LIMIT:
                    raise ValueError("Открыто слишком много сессий оформления. Перезапусти лаунчер и повтори сохранение.")
            if action == "experienceResetPreferences":
                values = dict(DEFAULT_APPEARANCE)
                if product.profile().development:
                    values["uiSeason"] = "auto"
            else:
                values = self._appearance_values(p)
            self.store.set_many(values)
            if ordered:
                # Only a successfully committed SQLite write advances revision.
                self._appearance_sessions[session] = (revision, moment)
                return {"ok": True, "appearanceRevision": revision}
            return {"ok": True}

    def handle(self, action, p, status=lambda _: None):
        if action == "buildErrors":
            return build_errors.history(self.store, p["id"])
        if action == "exportBuildErrors":
            from . import error_report
            return error_report.save(self.store, p.get("id"))
        if action == "experienceClearBuildErrors":
            return build_errors.clear(self.store, p["id"], p.get("throughId"))
        if action == "experienceFonts":
            return {"families": ui_fonts.installed()}
        if action == "experienceSkinReceipt":
            return self._skin_receipt(p)
        if action == "experienceState":
            data = self.state(p.get("id"))
            for skin in data["wardrobe"]:
                skin["preview"] = self.store.get("wardrobePreview:" + skin["id"])
            # The main state polling path never scans mods or copies textures.
            # This is read only and requested when the wardrobe is opened.
            data["gameWardrobe"] = self.game_wardrobe_state(p.get("id"))
            return data
        if action == "experienceGallery":
            return self.gallery(p["id"])
        if action == "experienceDownloadScreenshot":
            return self.download_screenshot(p["id"], p.get("name"), p.get("token"))
        if action == "experienceDeleteScreenshots":
            return self.delete_screenshots(p["id"], p.get("images"))
        if action == "experienceRestoreScreenshots":
            return self.restore_screenshots(p["id"], p.get("batch"))
        if action == "experiencePurgeScreenshots":
            return self.purge_screenshots(p["id"], p.get("batch"), p.get("token"))
        if action == "experienceNotifications":
            return self.notifications()
        if action == "experienceNotify":
            message, level, key = p.get("message"), p.get("level"), p.get("eventKey")
            if not isinstance(message, str) or not message.strip() or len(message) > 1000:
                raise ValueError("Некорректное уведомление.")
            if level not in ("info", "success", "error") or not isinstance(key, str) or not re.fullmatch(r"ui:[A-Za-z0-9:._-]{1,200}", key):
                raise ValueError("Некорректный тип уведомления.")
            self.notify(message, level, event_key=key, deduplicate_recent=True)
            notifications = self.notification_state()
            return {"ok": True, "unread": notifications["notificationUnread"], "latest": notifications["notificationLatest"]}
        if action == "experienceReadNotifications":
            return self.read_notifications(p.get("throughId"))
        if action == "experienceClearNotifications":
            with self.store.connection() as db:
                db.execute("DELETE FROM notifications")
            return {"ok": True}
        if action == "experienceSaveBuild":
            return self._save_build(p)
        if action == "experienceFavorite":
            return self._favorite(p)
        if action in {"experiencePreferences", "experienceResetPreferences"}:
            return self._save_preferences(action, p)
        if action == "experienceSaveSkin":
            return self._save_skin(p)
        if action in ("experienceUseSkin", "experienceDeleteSkin"):
            with self.store.connection() as db:
                sid = p.get("skin")
                db.execute("BEGIN IMMEDIATE")
                skin = self.store.wardrobe_rows(db, skin_id=sid).fetchone() if isinstance(sid, str) else None
                if not skin:
                    raise ValueError("Скин не найден в гардеробе.")
                if action == "experienceDeleteSkin":
                    db.execute("DELETE FROM wardrobe WHERE id=?", (skin["id"],))
                    db.execute("DELETE FROM wardrobe_players WHERE skin=?", (skin["id"],))
                    db.execute("DELETE FROM settings WHERE key=?", ("wardrobePreview:" + skin["id"],))
                else:
                    path = self.store.root / "skins" / (skin["digest"] + ".png")
                    skins.validate_skin(path)
                    db.executemany("REPLACE INTO settings VALUES (?,?)",
                                   self.store.player_items({"skinDigest": skin["digest"], "model": skin["model"]}))
            if action == "experienceUseSkin" and hasattr(self.store, "remember"):
                self.store.remember({"skinDigest": skin["digest"], "model": skin["model"]})
            if action == "experienceUseSkin" and self._on_skin_choice:
                self._on_skin_choice()
            self.sync_game_wardrobes()
            wardrobe = self.game_wardrobe_state()
            message = "Скин удалён из гардероба."
            if action == "experienceUseSkin":
                message = "Скин выбран для следующего запуска."
                if wardrobe.get("ready") and wardrobe.get("running"):
                    message = (wardrobe.get("hint", message) if wardrobe.get("interaction") == "commands"
                               else "Скин добавлен в гардероб игры. Выбери его в игровом меню.")
            return {"ok": True, "message": message, "gameWardrobe": wardrobe}
        if action == "experienceShortcut":
            return self.shortcut(p["id"])
        raise ValueError("Неизвестное действие оформления.")
