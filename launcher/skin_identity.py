"""Recover shared-skin ownership without treating a nickname as authentication.

On the installed Windows data root, owner keys are backed up in the current
user's Credential Manager. The private SQLite keeps its existing key format so
older launcher releases remain compatible. App-only uninstall preserves the
backup; explicit full removal clears it along with the app's local data.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import sqlite3
import stat
import time
from contextlib import closing
from pathlib import Path

from . import product

_TOKEN = re.compile(r"[a-f0-9]{64}\Z")
_MAX_KEYS = 8
_MAX_BACKUPS = 24


def valid_key(value):
    return isinstance(value, str) and _TOKEN.fullmatch(value) is not None


class _Credential(ctypes.Structure):
    # Fixed Windows widths also keep the structure inspectable on POSIX.
    _fields_ = [("Flags", ctypes.c_uint32), ("Type", ctypes.c_uint32),
                ("TargetName", ctypes.c_wchar_p), ("Comment", ctypes.c_wchar_p),
                ("LastWritten", ctypes.c_uint32 * 2),
                ("CredentialBlobSize", ctypes.c_uint32),
                ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                ("Persist", ctypes.c_uint32), ("AttributeCount", ctypes.c_uint32),
                ("Attributes", ctypes.c_void_p), ("TargetAlias", ctypes.c_wchar_p),
                ("UserName", ctypes.c_wchar_p)]


class WindowsCredentials:
    """Small, user-scoped WinCred adapter; no keys in filenames or diagnostics."""

    def __init__(self):
        self.api = ctypes.WinDLL("advapi32", use_last_error=True)
        pointer = ctypes.POINTER(_Credential)
        self.api.CredReadW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32,
                                      ctypes.c_uint32, ctypes.POINTER(pointer)]
        self.api.CredReadW.restype = ctypes.c_int
        self.api.CredWriteW.argtypes = [pointer, ctypes.c_uint32]
        self.api.CredWriteW.restype = ctypes.c_int
        self.api.CredFree.argtypes = [ctypes.c_void_p]
        self.api.CredFree.restype = None
        self.api.CredDeleteW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32]
        self.api.CredDeleteW.restype = ctypes.c_int

    @staticmethod
    def target(origin, name):
        if not isinstance(origin, str) or not origin.startswith("https://"):
            raise ValueError("Неверный адрес сервиса скинов.")
        if not re.fullmatch(r"[a-z0-9_]{3,16}", name):
            raise ValueError("Неверное имя ключа скина.")
        return product.profile().credential_prefix + hashlib.sha256(origin.encode()).hexdigest() + "/" + name

    def read(self, origin, name):
        target = self.target(origin, name)
        pointer = ctypes.POINTER(_Credential)()
        if not self.api.CredReadW(target, 1, 0, ctypes.byref(pointer)):
            if ctypes.get_last_error() == 1168:  # ERROR_NOT_FOUND
                return []
            raise OSError("Windows не разрешила прочитать ключ восстановления скина.")
        try:
            record = pointer.contents
            if (record.Type != 1 or record.TargetName != target
                    or not 0 < record.CredentialBlobSize <= 2048 or not record.CredentialBlob):
                raise ValueError("Повреждена запись ключа восстановления скина.")
            raw = ctypes.string_at(record.CredentialBlob, record.CredentialBlobSize)
            data = json.loads(raw)
            keys = data.get("keys") if isinstance(data, dict) and data.get("format") == 1 else None
            if (not isinstance(keys, list) or not 0 < len(keys) <= _MAX_KEYS
                    or not all(valid_key(key) for key in keys) or len(set(keys)) != len(keys)):
                raise ValueError("Повреждена запись ключа восстановления скина.")
            return keys
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError("Повреждена запись ключа восстановления скина.") from exc
        finally:
            self.api.CredFree(pointer)

    def remember(self, origin, name, key, *, preferred=False):
        if not valid_key(key):
            raise ValueError("Неверный формат ключа общего скина.")
        keys = self.read(origin, name)
        if preferred:
            updated = [key] + [item for item in keys if item != key]
        else:
            updated = keys if key in keys else [*keys, key]
        # Do not silently discard a potentially valid old recovery key.
        if len(updated) > _MAX_KEYS:
            raise ValueError("Слишком много ключей восстановления для одного ника.")
        if updated == keys:
            return
        raw = json.dumps({"format": 1, "keys": updated}, separators=(",", ":")).encode("ascii")
        buffer = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
        record = _Credential()
        record.Type = 1  # CRED_TYPE_GENERIC; Windows protects the secret blob.
        record.TargetName = self.target(origin, name)
        record.Comment = "Ключ восстановления общего скина BlockHarbor"
        record.CredentialBlobSize = len(raw)
        record.CredentialBlob = buffer
        record.Persist = 2  # CRED_PERSIST_LOCAL_MACHINE: same Windows user/device.
        record.UserName = name
        if not self.api.CredWriteW(ctypes.byref(record), 0):
            raise OSError("Windows не разрешила сохранить ключ восстановления скина.")

    def delete(self, origin, name):
        """Explicit credential removal; app-only uninstall preserves the key."""
        if not self.api.CredDeleteW(self.target(origin, name), 1, 0) and ctypes.get_last_error() != 1168:
            raise OSError("Windows не разрешила удалить ключ восстановления скина.")


def vault_for(store):
    # Only the packaged product's own data directory may use its WinCred
    # namespace. The target prefix is also taken from the packaged identity.
    # Custom roots can still recover from their own SQLite backups.
    if os.name != "nt" or not os.environ.get("LOCALAPPDATA"):
        return None
    parent = Path(os.environ["LOCALAPPDATA"])
    if not parent.is_absolute():
        return None
    default = parent.resolve() / product.profile().data_directory
    root = Path(store.root)
    if (root.absolute() != default or root.resolve() != default or root.is_symlink()
            or (root.exists() and getattr(root.lstat(), "st_file_attributes", 0) & 0x400)):
        return None
    return WindowsCredentials()


def store_key(store, origin, name, key, *, preferred=False):
    """Back up a key without changing the private database's compatible format."""
    try:
        vault = vault_for(store)
        if vault is not None:
            vault.remember(origin, name, key, preferred=preferred)
            return key, True
    except (OSError, ValueError, AttributeError):
        pass  # A cosmetic credential failure must not remove a working key.
    return key, False


def read_key(saved):
    if valid_key(saved):
        return saved
    raise ValueError("Повреждён ключ общего скина. Ник и локальный скин доступны для игры.")


def _regular(path, root, limit):
    try:
        info = path.lstat()
        return (stat.S_ISREG(info.st_mode) and not path.is_symlink()
                and not getattr(info, "st_file_attributes", 0) & 0x400
                and path.resolve().parent == root.resolve() and 0 < info.st_size <= limit)
    except OSError:
        return False


def _snapshot_stamp(path, root):
    """Only completed, stable standalone backup images are read as immutable."""
    if not _regular(path, root, 64 * 1024**2):
        return None
    if any(os.path.lexists(str(path) + suffix) for suffix in ("-journal", "-wal", "-shm")):
        return None
    try:
        info = path.lstat()
        return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    except OSError:
        return None


def recovery_keys(store, origin, name):
    """Only locally possessed secrets, scoped to the exact server and nickname."""
    keys = []
    try:
        vault = vault_for(store)
        if vault is not None:
            keys.extend(vault.read(origin, name))
    except (OSError, ValueError, AttributeError):
        pass
    folder = Path(store.root) / "rollback"
    try:
        if folder.is_symlink() or folder.resolve() != Path(store.root).resolve() / "rollback":
            return keys
        candidates = sorted(folder.glob("settings-before-*.sqlite3"),
                            key=lambda path: path.name, reverse=True)[:_MAX_BACKUPS]
    except OSError:
        return keys
    for path in candidates:
        before = _snapshot_stamp(path, folder)
        if before is None:
            continue
        try:
            # Completed sqlite3.backup images may retain a WAL header after
            # checkpoint/close. mode=ro alone would create -wal/-shm beside
            # them. Immutable mode avoids any sidecar; active journals and a
            # snapshot changing during the read are rejected explicitly.
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True, timeout=.15)) as db:
                db.execute("PRAGMA query_only=ON")
                db.execute("PRAGMA trusted_schema=OFF")
                deadline = time.monotonic() + .15
                db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
                schema = db.execute("SELECT type,sql FROM sqlite_master WHERE name='skin_network_identity'").fetchone()
                if not schema or schema[0] != "table" or "VIRTUAL TABLE" in str(schema[1]).upper():
                    continue
                row = db.execute("SELECT token FROM skin_network_identity WHERE origin=? AND profile=? AND lower(username)=?",
                                 (origin, name, name)).fetchone()
                key = read_key(row[0]) if row else None
            if _snapshot_stamp(path, folder) == before and key and key not in keys:
                keys.append(key)
        except (OSError, ValueError, sqlite3.Error, AttributeError):
            continue
        if len(keys) >= _MAX_KEYS:
            break
    return keys[:_MAX_KEYS]


def migrate(store):
    """Back up existing keys at launcher startup, before a later uninstall."""
    try:
        with store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("SELECT origin,profile,token FROM skin_network_identity").fetchall()
            for row in rows:
                if valid_key(row["token"]):
                    _, protected = store_key(store, row["origin"], row["profile"], row["token"])
                    if protected:
                        db.execute("UPDATE skin_network_identity SET recovery_saved=1 WHERE origin=? AND profile=?",
                                   (row["origin"], row["profile"]))
    except (OSError, ValueError, sqlite3.Error, AttributeError):
        pass
