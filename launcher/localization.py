"""Persistent interface language and the bounded Windows installer handoff.

Only locale identifiers cross this boundary. Catalogs are bundled with the
launcher; a preference cannot load a path, URL, or executable translation.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import stat

LANGUAGES = ("ru", "en", "de", "es", "fr", "pt-BR", "pl", "zh-CN", "ja", "ar")
DEFAULT = "ru"
PENDING = "installer-language.json"
SNAPSHOT = "language-preferences.ini"
MAX_HANDOFF = 4096


def validate(value):
    if not isinstance(value, str) or value not in LANGUAGES:
        raise ValueError("Выбери язык из списка.")
    return value


def current(store):
    value = store.get("language", DEFAULT)
    return value if isinstance(value, str) and value in LANGUAGES else DEFAULT


def _regular(stamp):
    return stat.S_ISREG(stamp.st_mode) and not getattr(stamp, "st_file_attributes", 0) & 0x400


def _safe(root, name):
    root = Path(root).resolve()
    path = root / name
    if path.is_symlink() or path.resolve().parent != root:
        raise ValueError("Файл выбора языка перенаправлен.")
    try:
        stamp = path.lstat()
    except FileNotFoundError:
        return path
    if not _regular(stamp):
        raise ValueError("Файл выбора языка должен быть обычным файлом.")
    return path


def save_snapshot(store):
    """NSIS reads a Unicode INI without opening a running SQLite database."""
    path = _safe(store.root, SNAPSHOT)
    # Different launcher windows share this setting. Keep the committed value
    # stable until its snapshot is published, so an older reader cannot replace
    # a newer window's INI after that window has saved its selection.
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT value FROM settings WHERE key='language'").fetchone()
        language = row[0] if row and row[0] in LANGUAGES else DEFAULT
        content = "[interface]\r\nlanguage=" + language + "\r\n"
        temporary = path.with_name(path.name + "." + secrets.token_hex(8) + ".tmp")
        try:
            # A BOM makes Win32 GetPrivateProfileStringW use its Unicode path.
            with temporary.open("xb") as output:
                output.write(b"\xff\xfe" + content.encode("utf-16-le"))
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def save(store, language):
    language = validate(language)
    store.set("language", language)
    save_snapshot(store)
    return language


def _identity(stamp):
    return stamp.st_dev, stamp.st_ino, stamp.st_size, stamp.st_mtime_ns


def consume_installer_preferences(store):
    """Seed an unset language once; upgrades cannot replace an explicit choice.

    Invalid language contents are ignored, so a damaged optional handoff cannot
    prevent the launcher from opening. Redirected or non-regular files are
    rejected before reading or writing anything outside the data directory.
    """
    pending = _safe(store.root, PENDING)
    stamp = None
    selected = None
    try:
        before = pending.lstat()
        if not _regular(before):
            raise ValueError("Файл выбора языка должен быть обычным файлом.")
        descriptor = os.open(pending, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
                             | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        pass
    else:
        with os.fdopen(descriptor, "rb") as source:
            stamp = os.fstat(source.fileno())
            # O_NOFOLLOW is unavailable on Windows. Verify the opened handle
            # against the checked file before reading even one byte; a last-
            # component link/reparse swap must not redirect the handoff read.
            if not _regular(stamp) or not os.path.samestat(before, stamp):
                raise ValueError("Файл выбора языка изменён или перенаправлен.")
            raw = source.read(MAX_HANDOFF + 1)
        try:
            value = json.loads(raw) if len(raw) <= MAX_HANDOFF else None
            if (not isinstance(value, dict) or set(value) != {"format", "language"}
                    or type(value["format"]) is not int or value["format"] != 1):
                raise ValueError()
            selected = validate(value["language"])
        except (ValueError, TypeError, UnicodeError):
            selected = None
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT value FROM settings WHERE key='language'").fetchone()
        apply = not row or row[0] not in LANGUAGES
        if apply:
            db.execute("REPLACE INTO settings VALUES ('language', ?)", (selected or DEFAULT,))
    if stamp is not None:
        try:
            # Retain a newer handoff if setup replaced it while we were reading.
            if _identity(pending.lstat()) == _identity(stamp):
                pending.unlink()
        except OSError:
            pass
    save_snapshot(store)
    return bool(apply and selected is not None)
