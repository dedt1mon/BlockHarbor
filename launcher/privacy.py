"""Optional network preferences and a one-time Windows installer handoff.

The installer never edits a live SQLite database. It atomically leaves explicit
changes in the data folder; startup commits those changes and a receipt in one
transaction. Automatic/silent updates do not create a handoff.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
from pathlib import Path

from . import product

PENDING = "installer-privacy.json"
SNAPSHOT = "privacy-preferences.ini"
_KEYS = ("skinSharingEnabled", "autoUpdate")


def fixed_shared_skins():
    """Development's installer discloses the public registry before installation."""
    return product.profile().development


def skin_sharing_enabled(store):
    # An old per-player preference stays in the DB for older clients. New
    # Development windows use one policy at all launch and receiver boundaries.
    return fixed_shared_skins() or store.get("skinSharingEnabled", "1") == "1"


# "1" in older previews allowed a prompt, never automatic transfer. Do not
# silently carry that permission over, including after a downgrade.
PRIVATE_AUTO = "auto-v1"


def private_mods_enabled(store):
    # Shared across windows. Check again before each transfer and publication.
    return product.profile().development and store.get("allowPrivateMods", "0") == PRIVATE_AUTO


def _safe(root, name):
    root = Path(root).resolve()
    path = root / name
    if path.is_symlink() or path.resolve().parent != root:
        raise ValueError("Файл настроек приватности перенаправлен.")
    return path


def save_snapshot(store):
    """Let the wizard display current choices without opening the database."""
    path = _safe(store.root, SNAPSHOT)
    default_updates = "0" if store.get("checkUpdatesOnStart", "1") == "0" else "1"
    settings = {"skinSharingEnabled": "1" if skin_sharing_enabled(store) else "0",
                "autoUpdate": "1" if store.get("autoUpdate", default_updates) == "1" else "0"}
    content = "[privacy]\r\n" + "".join(key + "=" + value + "\r\n" for key, value in settings.items())
    temporary = path.with_name(path.name + "." + secrets.token_hex(8) + ".tmp")
    try:
        with temporary.open("x", encoding="ascii", newline="") as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def consume_installer_preferences(store):
    """Apply only explicit choices, once, before any optional network startup."""
    pending = _safe(store.root, PENDING)
    try:
        with pending.open("rb") as source:
            stamp = os.fstat(source.fileno())
            raw = source.read(2049)
    except FileNotFoundError:
        save_snapshot(store)
        return False
    try:
        value = json.loads(raw) if len(raw) <= 2048 else None
        if not isinstance(value, dict) or set(value) != {"format", *_KEYS} or type(value["format"]) is not int or value["format"] != 1:
            raise ValueError()
        changes = {}
        for key in _KEYS:
            choice = value[key]
            if choice is None:
                continue
            if type(choice) is not int or choice not in (0, 1):
                raise ValueError()
            if key != "skinSharingEnabled" or not fixed_shared_skins():
                changes[key] = str(choice)
    except (ValueError, TypeError, UnicodeError) as exc:
        raise ValueError("Не удалось прочитать выбор приватности из установщика. Повтори установку или измени файл installer-privacy.json в папке данных.") from exc
    # A receipt also protects against a failed deletion after a successful
    # transaction: the old installer choice cannot override later settings.
    receipt = hashlib.sha256(raw + str(stamp.st_mtime_ns).encode("ascii")).hexdigest()
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT value FROM settings WHERE key='installerPrivacyReceipt'").fetchone()
        applied = not row or row[0] != receipt
        if applied:
            db.executemany("REPLACE INTO settings VALUES (?,?)", {**changes, "installerPrivacyReceipt": receipt}.items())
    try:
        # Do not delete a new handoff concurrently replaced by another setup.
        if pending.stat().st_mtime_ns == stamp.st_mtime_ns:
            pending.unlink()
    except OSError:
        pass
    save_snapshot(store)
    return applied
