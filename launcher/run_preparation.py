"""Prepare one retained local copy's Minecraft recipe without starting a game.

The caller holds coordinator.operation. The ordinary installer only receives an
owned staging instance and the product's own game-cache. Selected user inputs
are inspected before and after preparation; only the checked install record is
published, using Windows replacement that preserves the displaced record.
"""

from __future__ import annotations

from dataclasses import dataclass
import base64
import json
import os
from pathlib import Path
import platform
import re
import secrets
import sqlite3
import sys
import time

from . import execution_configs, lifecycle, run_candidates, run_manifest, run_materialize, run_shared_inputs, version_ids

FORMAT = "BlockHarborSnapshotPreparation/1"
RUNTIME = {"minecraft": "1.21.1", "loader": "neoforge", "loaderVersion": "21.1.267",
           "installedId": "neoforge-21.1.267"}
MAX_RECEIPT = 4096
MAX_RECORD = 64 * 1024
_ID = re.compile(r"[a-f0-9]{32}\Z")
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_STAMP = ".blockharbor-install.json"
_ROOT = ".snapshot-preparations"
_RECORD_KEYS = {"version", "loader", "loader_version", "id", "cache", "java"}
_MINIMAL_KEYS = {"version", "loader", "loader_version"}
_RECEIPT_KEYS = {"format", "snapshotId", "scope", "compatibility", "shareable"}
_ATTEMPT_FORMAT = "BlockHarborPreparationAttempt/1"
_ATTEMPT_LIMIT = 1024 * 1024
_ATTEMPT_MAX = 512
_ATTEMPT_PHASES = {"reserved", "staged", "installing", "installed", "publishing", "published", "discarded"}
_BACKUP = "previous-install.json"

INVALID = "Для подготовки нужна отдельная сборка с сохранённым составом запуска."
CHANGED = "Сведения о копии изменились. Обнови список сборок и повтори подготовку."
INPUTS = "Выбранные файлы копии отличаются от сохранённого состава. Подготовка остановлена; файлы сохранены."
UNAVAILABLE = "Сохранённый состав или файлы копии недоступны для проверки."
UNSUPPORTED = "Подготовка копии пока поддерживает Minecraft 1.21.1 и NeoForge 21.1.267."
PLATFORM = "Подготовка копии пока доступна на Windows x64."
ENGINE = "Эта подготовка предназначена для встроенного запуска. Выбери локальный или прямой режим."
BUSY = "Сборка занята игрой или другой операцией. Дождись её завершения."
AVAILABLE = "Можно подготовить Minecraft и точную версию загрузчика без запуска игры."
INSTALLATION = "Установщик не подтвердил требуемую версию Minecraft и загрузчика. Копия сохранена."
CONFLICT = "Во время сохранения изменились сведения о сборке. Обе версии сохранены; подготовка не подтверждена."
LIMIT = "Объём проверки копии превышает лимит. Подготовка не завершена."


def _checkpoint(_name, _context):
    """Deterministic process/race boundary used by isolated regression fixtures."""


def _windows_x64():
    return os.name == "nt" and platform.machine().lower() in {"amd64", "x86_64"} and sys.maxsize > 2**32


def _identity(info):
    return info.st_dev, info.st_ino, getattr(info, "st_birthtime_ns", None)


def _ordinary(path, *, directory=False, missing=False):
    return run_manifest._ordinary(path, directory=directory, missing=missing, private=not directory)


def _identifiers(profile_id, snapshot_id=None):
    if (not isinstance(profile_id, str) or not _ID.fullmatch(profile_id)
            or snapshot_id is not None and (not isinstance(snapshot_id, str) or not _HASH.fullmatch(snapshot_id))):
        raise ValueError(INVALID)


def _json(binding):
    if binding.data is None:
        raise ValueError(INVALID)
    try:
        return run_candidates._json(binding)
    except (ValueError, UnicodeError, RecursionError) as error:
        raise ValueError(INVALID) from error


def _stamp_value(binding, profile):
    value = _json(binding)
    if (set(value) not in (_MINIMAL_KEYS, _RECORD_KEYS)
            or value.get("version") != profile["version"] or value.get("loader") != profile["loader"]
            or value.get("loader_version") is not None and not version_ids.valid(value["loader_version"])):
        raise ValueError(CHANGED)
    if set(value) == _RECORD_KEYS and (not version_ids.valid(value["id"])
            or not isinstance(value["cache"], str) or not 0 < len(value["cache"]) <= 4096
            or value["java"] is not None and (not isinstance(value["java"], str) or not 0 < len(value["java"]) <= 4096)):
        raise ValueError(CHANGED)
    return value


@dataclass(frozen=True)
class _Target:
    profile: dict
    folder: Path
    identities: tuple
    receipt: object
    stamp: object
    snapshot_id: str
    record: dict


class _Budget(run_candidates._Budget):
    def consume(self, size):
        lifecycle.check()
        passes = 2 if run_manifest._WINDOWS else 1
        self.files += passes
        self.size += passes * size
        # Two complete selected-area inspections, each containing two verified
        # passes. Windows may need an additional handle pass. Small metadata is
        # budgeted separately within the same finite allowance.
        limit = 4 * passes * run_manifest.MAX_BYTES + 64 * 1024**2
        if self.files > run_candidates.MAX_SCAN_FILES or self.size > limit:
            raise ValueError(LIMIT)


class _Cleanup(lifecycle.CancellationScope):
    def __init__(self):
        super().__init__()
        self.deadline = time.monotonic() + 1

    def check(self):
        super().check()
        if time.monotonic() > self.deadline:
            raise lifecycle.OperationCancelled()


def _encoded(data):
    return None if data is None else base64.b64encode(data).decode("ascii")


def _decoded(data, maximum=MAX_RECORD):
    if not isinstance(data, str) or len(data) > 4 * ((maximum + 2) // 3):
        raise ValueError(CONFLICT)
    try:
        result = base64.b64decode(data, validate=True)
    except (ValueError, UnicodeError):
        raise ValueError(CONFLICT) from None
    if len(result) > maximum:
        raise ValueError(CONFLICT)
    return result


def _bound_value(binding):
    # Paths are implied by the fixed target/record name, never persisted as
    # authority. Parent identities include the product root and every ancestor.
    return {"data": _encoded(binding.data), "stamp": list(binding.stamp) if binding.stamp else None,
            "parents": [list(identity) if identity is not None else None for _, identity in binding.parents]}


def _proof(binding):
    if binding.data is None or binding.stamp is None:
        raise ValueError(CONFLICT)
    return {"data": _encoded(binding.data), "identity": [binding.stamp[0], binding.stamp[1], binding.stamp[4]]}


def _canonical(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _valid_identity(value):
    return (isinstance(value, list) and len(value) == 3
            and all(type(number) is int and number >= 0 for number in value[:2])
            and (value[2] is None or type(value[2]) is int and value[2] >= 0))


class _Attempt:
    """One bounded journal for a fixed staging directory, not an installer job.

    The caller owns coordinator.operation. SQLite transactions remain short,
    except the deliberately serialized native stamp publication. Unknown files
    and unbound mkdir results are never adopted or removed on a later attempt.
    """

    def __init__(self, service, operation_id, value, saved):
        self.service, self.operation_id, self.value, self.saved = service, operation_id, value, saved
        self.folder = service.root / _ROOT / operation_id

    @staticmethod
    def _exists(db):
        return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='snapshot_preparation_attempts'").fetchone() is not None

    @classmethod
    def read(cls, service, operation_id):
        _identifiers(operation_id)
        with service.store.connection() as db:
            if not cls._exists(db):
                return None
            row = db.execute("""SELECT CASE WHEN length(CAST(payload AS BLOB))<=? THEN payload ELSE NULL END AS payload
                FROM snapshot_preparation_attempts WHERE id=?""", (_ATTEMPT_LIMIT, operation_id)).fetchone()
        if row is None:
            return None
        raw = row["payload"]
        try:
            value = json.loads(raw, object_pairs_hook=run_candidates._pairs)
            fields = {"format", "operationId", "profile", "snapshotId", "target", "selection",
                      "parentIdentity", "directoryIdentity", "cacheIdentity", "phase", "files", "candidate", "cleaned", "retained"}
            if (not isinstance(value, dict) or set(value) != fields or value["format"] != _ATTEMPT_FORMAT
                    or value["operationId"] != operation_id or value["phase"] not in _ATTEMPT_PHASES
                    or type(value["cleaned"]) is not bool or type(value["retained"]) is not bool
                    or set(value["profile"]) != {"id", "name", "version", "loader"}
                    or run_candidates._profile(value["profile"]) != value["profile"]
                    or not isinstance(value["snapshotId"], str) or not _HASH.fullmatch(value["snapshotId"])
                    or not isinstance(value["parentIdentity"], list) or len(value["parentIdentity"]) != 2
                    or not all(_valid_identity(item) for item in value["parentIdentity"])
                    or value["directoryIdentity"] is not None and not _valid_identity(value["directoryIdentity"])
                    or value["cacheIdentity"] is not None and not _valid_identity(value["cacheIdentity"])
                    or not isinstance(value["files"], dict) or set(value["files"]) - {_STAMP, _BACKUP}
                    or not isinstance(value["target"], dict) or set(value["target"]) != {"identities", "receipt", "stamp"}
                    or not isinstance(value["selection"], list) or len(value["selection"]) != 2):
                raise ValueError(CONFLICT)
            identities = value["target"]["identities"]
            if not isinstance(identities, list) or len(identities) != 3 or not all(_valid_identity(item) for item in identities):
                raise ValueError(CONFLICT)
            for name, maximum in (("receipt", MAX_RECEIPT), ("stamp", MAX_RECORD)):
                binding = value["target"][name]
                if (not isinstance(binding, dict) or set(binding) != {"data", "stamp", "parents"}
                        or not isinstance(binding["stamp"], list) or len(binding["stamp"]) not in (5, 6)
                        or not isinstance(binding["parents"], list) or len(binding["parents"]) != 3):
                    raise ValueError(CONFLICT)
                _decoded(binding["data"], maximum)
                if (any(type(item) is not int or item < 0 for index, item in enumerate(binding["stamp"]) if index != 4)
                        or binding["stamp"][4] is not None and (type(binding["stamp"][4]) is not int or binding["stamp"][4] < 0)
                        or any(not isinstance(item, list) or len(item) != 2
                               or any(type(number) is not int or number < 0 for number in item)
                               for item in binding["parents"])):
                    raise ValueError(CONFLICT)
            for proof in [*value["files"].values(), *([value["candidate"]] if value["candidate"] is not None else [])]:
                if (not isinstance(proof, dict) or set(proof) != {"data", "identity"}
                        or not _valid_identity(proof["identity"])):
                    raise ValueError(CONFLICT)
                _decoded(proof["data"])
            if value["phase"] in {"installed", "publishing", "published"} and value["candidate"] is None:
                raise ValueError(CONFLICT)
            if value["cleaned"] and value["phase"] not in {"published", "discarded"}:
                raise ValueError(CONFLICT)
            if len(_canonical(value).encode("ascii")) > _ATTEMPT_LIMIT:
                raise ValueError(CONFLICT)
        except (ValueError, TypeError, KeyError, RecursionError, UnicodeError):
            raise ValueError(CONFLICT) from None
        return cls(service, operation_id, value, raw)

    @classmethod
    def reserve(cls, service, operation_id, target, selection):
        parent = service.root / _ROOT
        try:
            parent.mkdir(mode=0o700)
        except FileExistsError:
            pass
        parent_identity = [_identity(_ordinary(path, directory=True)) for path in (service.root, parent)]
        folder = parent / operation_id
        if os.path.lexists(folder):
            raise ValueError(CONFLICT)
        value = {"format": _ATTEMPT_FORMAT, "operationId": operation_id, "profile": target.profile,
                 "snapshotId": target.snapshot_id,
                 "target": {"identities": target.identities, "receipt": _bound_value(target.receipt),
                            "stamp": _bound_value(target.stamp)},
                 "selection": selection, "parentIdentity": parent_identity, "directoryIdentity": None, "cacheIdentity": None,
                 "phase": "reserved", "files": {}, "candidate": None, "cleaned": False, "retained": False}
        raw = _canonical(value)
        if len(raw.encode("ascii")) > _ATTEMPT_LIMIT:
            raise ValueError(LIMIT)
        with lifecycle.guard(), service.store.connection() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS snapshot_preparation_attempts(
                id TEXT PRIMARY KEY, payload TEXT NOT NULL, created REAL NOT NULL, terminal INTEGER NOT NULL DEFAULT 0)""")
            db.execute("BEGIN IMMEDIATE")
            # Keep every retained/uncertain directory tracked. Only fully cleaned
            # terminal records can leave the bounded receipt history.
            db.execute("""DELETE FROM snapshot_preparation_attempts WHERE terminal=1 AND id NOT IN
                (SELECT id FROM snapshot_preparation_attempts WHERE terminal=1 ORDER BY created DESC,id DESC LIMIT 256)""")
            if db.execute("SELECT COUNT(*) FROM snapshot_preparation_attempts").fetchone()[0] >= _ATTEMPT_MAX:
                raise ValueError(LIMIT)
            db.execute("INSERT INTO snapshot_preparation_attempts(id,payload,created) VALUES(?,?,?)",
                       (operation_id, raw, time.time()))
        return cls(service, operation_id, json.loads(raw), raw)

    def save(self, *, db=None):
        raw = _canonical(self.value)
        if len(raw.encode("ascii")) > _ATTEMPT_LIMIT:
            raise ValueError(LIMIT)
        terminal = int(self.value["cleaned"] and self.value["phase"] in {"published", "discarded"})

        def write(connection):
            if connection.execute("UPDATE snapshot_preparation_attempts SET payload=?,terminal=? WHERE id=? AND payload=?",
                                  (raw, terminal, self.operation_id, self.saved)).rowcount != 1:
                raise ValueError(CONFLICT)
        if db is None:
            with self.service.store.connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                write(connection)
        else:
            write(db)
        self.saved = raw

    def bound(self, *, missing=False):
        expected = self.value["parentIdentity"]
        for path, identity in zip((self.service.root, self.folder.parent), expected):
            if list(_identity(_ordinary(path, directory=True))) != identity:
                raise ValueError(CONFLICT)
        info = _ordinary(self.folder, directory=True, missing=missing)
        identity = self.value["directoryIdentity"]
        if info is None:
            return None
        if identity is None or list(_identity(info)) != identity:
            raise ValueError(CONFLICT)
        return info

    def record(self, name):
        self.bound()
        result = run_candidates._read_bound(self.service.root, self.folder / name, MAX_RECORD, run_candidates._Budget())
        self.bound()
        return result

    def owned(self, name, *, partial=False):
        proof = self.value["files"].get(name)
        result = self.record(name)
        if result.data is None:
            return result
        if proof is None or [result.stamp[0], result.stamp[1], result.stamp[4]] != proof["identity"]:
            raise ValueError(CONFLICT)
        expected = _decoded(proof["data"])
        if result.data != expected and (not partial or not expected.startswith(result.data)):
            raise ValueError(CONFLICT)
        return result

    def contents(self):
        self.bound()
        with os.scandir(self.folder) as entries:
            names = []
            for entry in entries:
                if entry.name not in self.value["files"] or len(names) >= 2:
                    raise ValueError(CONFLICT)
                names.append(entry.name)
        self.bound()
        return names


def _replace_stamp_with_backup(source, candidate, backup):
    """ReplaceFileW preserves the actual displaced file, not a prior copy."""
    import ctypes
    from ctypes import wintypes
    api = ctypes.WinDLL("kernel32", use_last_error=True).ReplaceFileW
    api.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
                    wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p]
    api.restype = wintypes.BOOL
    if not api(str(source), str(candidate), str(backup), 0, None, None):
        raise ctypes.WinError(ctypes.get_last_error())


class SnapshotPreparation:
    def __init__(self, store):
        self.store = store
        self.root = Path(store.root).absolute()
        self.instances = self.root / "instances"

    def _header(self, profile_id, snapshot_id=None):
        _identifiers(profile_id, snapshot_id)
        if Path(self.store.instances).absolute() != self.instances:
            raise ValueError(INVALID)
        profile = run_candidates._profile(self.store.profile(profile_id))
        folder = self.instances / profile_id
        identities = tuple(_identity(_ordinary(p, directory=True)) for p in (self.root, self.instances, folder))
        budget = run_candidates._Budget()
        receipt = run_candidates._read_bound(self.root, folder / run_materialize.RECEIPT, MAX_RECEIPT, budget)
        value = _json(receipt)
        if (set(value) != _RECEIPT_KEYS or value.get("format") != run_materialize.FORMAT
                or value.get("scope") != "selected-inputs" or value.get("compatibility") != "unconfirmed"
                or value.get("shareable") is not False or not isinstance(value.get("snapshotId"), str)
                or not _HASH.fullmatch(value["snapshotId"])):
            raise ValueError(INVALID)
        if snapshot_id is not None and value["snapshotId"] != snapshot_id:
            raise ValueError(CHANGED)
        stamp = run_candidates._read_bound(self.root, folder / _STAMP, MAX_RECORD, budget)
        record = _stamp_value(stamp, profile)
        return _Target(profile, folder, identities, receipt, stamp, value["snapshotId"], record)

    def state(self, profile_id, *, busy=False, mode="local"):
        result = {"format": FORMAT, "item": None}
        if not profile_id:
            return result
        try:
            target = self._header(profile_id)
            profile, record = target.profile, target.record
            runtime = {"minecraft": profile["version"], "loader": profile["loader"],
                       "loaderVersion": record["loader_version"]}
            reason = None
            if any(runtime[key] != RUNTIME[key] for key in runtime):
                reason = UNSUPPORTED
            elif not _windows_x64():
                reason = PLATFORM
            elif mode not in {"local", "direct"}:
                reason = ENGINE
            elif busy:
                reason = BUSY
            result["item"] = {"profileId": profile_id, "name": profile["name"],
                              "snapshotId": target.snapshot_id, "runtime": runtime,
                              "canPrepare": reason is None, "message": reason or AVAILABLE}
        except lifecycle.OperationCancelled:
            raise
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            pass  # No guessed identity for a missing/invalid copy provenance.
        return result

    def _same_target(self, target, *, stamp=True):
        current = self._header(target.profile["id"], target.snapshot_id)
        if (current.profile != target.profile or current.identities != target.identities
                or current.receipt != target.receipt or stamp and current.stamp != target.stamp):
            raise ValueError(CHANGED)
        return current

    def _publication_target(self, target):
        # The native replacement retains the actual displaced stamp, including
        # a last writer's bytes. Recheck its directory/provenance boundary here
        # without treating that mutable stamp as authority for the recipe.
        identities = tuple(_identity(_ordinary(path, directory=True))
                           for path in (self.root, self.instances, target.folder))
        receipt = run_candidates._read_bound(self.root, target.folder / run_materialize.RECEIPT,
                                            MAX_RECEIPT, run_candidates._Budget())
        if (identities != target.identities or receipt != target.receipt
                or run_candidates._profile(self.store.profile(target.profile["id"])) != target.profile):
            raise ValueError(CHANGED)
        _ordinary(target.folder / _STAMP)

    def _manifest(self, target):
        manifest = run_manifest.read_manifest(self.root, target.snapshot_id)
        required, projected = run_candidates._required(manifest)
        if required["runtime"] != RUNTIME:
            raise ValueError(UNSUPPORTED)
        if (target.profile["version"] != RUNTIME["minecraft"] or target.profile["loader"] != RUNTIME["loader"]
                or target.record["loader_version"] != RUNTIME["loaderVersion"]):
            raise ValueError(CHANGED)
        return required, projected

    def _selected(self, target, manifest, projected, busy, budget):
        inventory = run_candidates._inventory(target.folder)
        config = (run_candidates._read_bound(self.root, target.folder / execution_configs.CONFIG_PATH,
                                            execution_configs.MAX_SOURCE_BYTES, budget) if projected else None)
        shared_selection, shared_paths = run_candidates._shared_selection(self.store, target.profile["id"], manifest)
        shared, shared_bytes = [], 0
        for relative in shared_paths:
            remaining = 2 * run_shared_inputs.MAX_TOTAL_BYTES - shared_bytes
            binding = run_candidates._read_bound(self.root, target.folder.joinpath(*relative.split("/")),
                                                min(run_shared_inputs.MAX_FILE_BYTES, remaining), budget)
            shared_bytes += len(binding.data or b"")
            shared.append(binding)
        shared = tuple(shared)
        row, compared = run_candidates._inspect(self.store, self.root, target.profile, manifest, projected, busy, budget)
        if compared is None:
            raise ValueError(BUSY if "profile-busy" in row["reasons"] else UNAVAILABLE)
        if (any(compared[key] for key in ("missing", "extra", "changed", "runtimeDifferences"))
                or set(compared["reasons"]) - {"installation-unconfirmed"}):
            raise ValueError(INPUTS)
        selection = (inventory, config, shared_selection, shared)
        self._selected_unchanged(target, selection, budget)
        return selection

    def _selected_unchanged(self, target, selection, budget):
        inventory, config, shared_selection, shared = selection
        if not run_candidates._same_inventory(inventory, run_candidates._inventory(target.folder)):
            raise ValueError(INPUTS)
        if config is not None and config != run_candidates._read_bound(
                self.root, config.path, execution_configs.MAX_SOURCE_BYTES, budget):
            raise ValueError(INPUTS)
        for binding in shared:
            if binding != run_candidates._read_bound(self.root, binding.path, run_shared_inputs.MAX_FILE_BYTES, budget):
                raise ValueError(INPUTS)
        if run_shared_inputs.selection_binding(self.store, target.profile["id"]) != shared_selection:
            raise ValueError(INPUTS)

    def _stage(self, target):
        self._same_target(target)
        parent = self.root / _ROOT
        try:
            parent.mkdir(mode=0o700)
        except FileExistsError:
            pass
        parent_id = (_identity(_ordinary(self.root, directory=True)), _identity(_ordinary(parent, directory=True)))
        folder = parent / secrets.token_hex(16)
        folder.mkdir(mode=0o700)
        identity = _identity(_ordinary(folder, directory=True))
        return folder, parent_id, identity

    def _stage_bound(self, folder, parent_id, identity):
        if (_identity(_ordinary(self.root, directory=True)) != parent_id[0]
                or _identity(_ordinary(folder.parent, directory=True)) != parent_id[1]
                or _identity(_ordinary(folder, directory=True)) != identity):
            raise ValueError(CHANGED)

    def _stage_record(self, folder):
        binding = run_candidates._read_bound(self.root, folder / _STAMP, MAX_RECORD, run_candidates._Budget())
        if binding.data is None:
            raise ValueError(INSTALLATION)
        value = _json(binding)
        cache = self.root / "game-cache"
        if (set(value) != _RECORD_KEYS or value.get("version") != RUNTIME["minecraft"]
                or value.get("loader") != RUNTIME["loader"] or value.get("loader_version") != RUNTIME["loaderVersion"]
                or value.get("id") != RUNTIME["installedId"] or value.get("cache") != str(cache)
                or value.get("java") is not None):
            raise ValueError(INSTALLATION)
        return binding

    def _cleanup(self, folder, parent_id, identity, owned):
        try:
            with lifecycle.bind(_Cleanup()):
                self._stage_bound(folder, parent_id, identity)
                for name, proof in owned.items():
                    path = folder / name
                    if _ordinary(path, missing=True) is None:
                        continue
                    actual = run_candidates._read_bound(self.root, path, MAX_RECORD, run_candidates._Budget())
                    if actual != proof:
                        continue
                    self._stage_bound(folder, parent_id, identity)
                    path.unlink()
                self._stage_bound(folder, parent_id, identity)
                folder.rmdir()  # Unknown or changed contents always remain.
        except (OSError, ValueError, lifecycle.OperationCancelled):
            pass

    def _attempt_target(self, attempt, *, stamp=True):
        value = attempt.value
        target = self._header(value["profile"]["id"], value["snapshotId"])
        if (target.profile != value["profile"]
                or [list(item) for item in target.identities] != value["target"]["identities"]
                or _bound_value(target.receipt) != value["target"]["receipt"]
                or stamp and _bound_value(target.stamp) != value["target"]["stamp"]):
            raise ValueError(CHANGED)
        return target

    def _attempt_selection(self, attempt, target, manifest, projected, busy, budget):
        selected = self._selected(target, manifest, projected, busy, budget)
        if _canonical(selected[2]) != _canonical(attempt.value["selection"]):
            raise ValueError(INPUTS)
        return selected

    def _attempt_cleanup(self, attempt):
        if attempt.value["cleaned"]:
            return False
        try:
            with lifecycle.bind(_Cleanup()):
                if attempt.bound(missing=True) is None:
                    attempt.value["cleaned"] = True
                    return False
                names = attempt.contents()
                proofs = {name: attempt.owned(name, partial=attempt.value["phase"] in {"staged", "installing", "discarded"})
                          for name in names}
                for name, binding in proofs.items():
                    lifecycle.check()
                    attempt.bound()
                    current = attempt.record(name)
                    if current != binding:
                        raise ValueError(CONFLICT)
                    (attempt.folder / name).unlink()
                attempt.bound()
                attempt.folder.rmdir()
                attempt.value["cleaned"] = True
                return False
        except (OSError, ValueError, lifecycle.OperationCancelled):
            return True

    def _attempt_reconcile(self, attempt):
        """Observe a possibly completed ReplaceFileW; never roll a stamp back."""
        if attempt.value["phase"] != "publishing":
            return attempt.value["phase"] == "published"
        target = self._attempt_target(attempt, stamp=False)
        attempt.contents()
        candidate = attempt.owned(_STAMP)
        backup = attempt.owned(_BACKUP)
        original = attempt.value["target"]["stamp"]
        if candidate.data is not None and backup.data is None and _bound_value(target.stamp) == original:
            # The durable boundary preceded the native call. Its exact candidate
            # is still staged, so another explicit attempt may publish it.
            attempt.value["files"].pop(_BACKUP, None)
            attempt.value["phase"] = "installed"
            attempt.save()
            return False
        if (candidate.data is None and backup.data is not None
                and backup.data == _decoded(original["data"])
                and list(backup.stamp[:2]) == original["stamp"][:2]
                and target.stamp.data == _decoded(attempt.value["candidate"]["data"])):
            attempt.value["files"] = {_BACKUP: _proof(backup)}
            attempt.value["phase"] = "published"
            attempt.save()
            return True
        raise ValueError(CONFLICT)

    def discard_attempt(self, operation_id):
        """Offline, conservative staging cleanup; never remove a profile/stamp.

        The caller holds coordinator.operation and persists its cancellation
        before this call. Unknown rows/directories are retained, not adopted.
        """
        _identifiers(operation_id)
        try:
            attempt = _Attempt.read(self, operation_id)
            if attempt is None:
                return {"retained": False, "published": False}
            published = self._attempt_reconcile(attempt)
            retained = self._attempt_cleanup(attempt)
            attempt.value["retained"] = retained
            if not published:
                attempt.value["phase"] = "discarded"
            attempt.save()
            return {"retained": retained, "published": published}
        except (OSError, ValueError, sqlite3.Error, TypeError):
            return {"retained": True, "published": False}

    def _prepare_durable(self, profile_id, snapshot_id, operation_id, status, busy, publication_check):
        _identifiers(operation_id)
        lifecycle.check()
        if not _windows_x64():
            raise ValueError(PLATFORM)
        if self.store.get("mode", "local") not in {"local", "direct"}:
            raise ValueError(ENGINE)
        if busy(profile_id):
            raise ValueError(BUSY)
        try:
            attempt = _Attempt.read(self, operation_id)
            budget = _Budget()
            if attempt is None:
                target = self._header(profile_id, snapshot_id)
                manifest, projected = self._manifest(target)
                initial = self._selected(target, manifest, projected, busy, budget)
                self._same_target(target)
                attempt = _Attempt.reserve(self, operation_id, target, initial[2])
                _checkpoint("attempt-reserved", {"operationId": operation_id, "profileId": profile_id,
                                                 "snapshotId": snapshot_id, "staging": attempt.folder})
            else:
                if attempt.value["profile"]["id"] != profile_id or attempt.value["snapshotId"] != snapshot_id:
                    raise ValueError(CHANGED)
                if attempt.value["phase"] == "discarded":
                    raise ValueError(CONFLICT)
                self._attempt_reconcile(attempt)
                target = self._attempt_target(attempt, stamp=attempt.value["phase"] != "published")
                manifest, projected = self._manifest(target)
                initial = self._attempt_selection(attempt, target, manifest, projected, busy, budget)
            context = {"operationId": operation_id, "profileId": profile_id, "snapshotId": snapshot_id,
                       "staging": attempt.folder}
            value = attempt.value
            if value["phase"] == "reserved":
                if os.path.lexists(attempt.folder):
                    raise ValueError(CONFLICT)  # mkdir without a durable identity is not adoptable.
                for path, identity in zip((self.root, attempt.folder.parent), value["parentIdentity"]):
                    if list(_identity(_ordinary(path, directory=True))) != identity:
                        raise ValueError(CONFLICT)
                attempt.folder.mkdir(mode=0o700)
                _checkpoint("attempt-directory-created", context)
                value["directoryIdentity"] = list(_identity(_ordinary(attempt.folder, directory=True)))
                value["phase"] = "staged"
                attempt.save()
                _checkpoint("attempt-directory-bound", context)
            cache = self.root / "game-cache"
            if value["cacheIdentity"] is None:
                cache.mkdir(exist_ok=True)
                value["cacheIdentity"] = list(_identity(_ordinary(cache, directory=True)))
                attempt.save()
            if list(_identity(_ordinary(cache, directory=True))) != value["cacheIdentity"]:
                raise ValueError(INSTALLATION)
            from . import game
            if value["phase"] == "published":
                # A prior terminal fact is not fresh readiness. Recheck the
                # actual profile and selected bytes; never resurrect a target.
                if target.stamp.data != _decoded(value["candidate"]["data"]):
                    raise ValueError(CONFLICT)
                self._stage_record(target.folder)
                prepared = game.prepare_launch(cache, target.folder, expected_installed=RUNTIME["installedId"],
                                               expected_version=RUNTIME["minecraft"], expected_loader=RUNTIME["loader"])
                if prepared.runtime_identity() != RUNTIME:
                    raise ValueError(INSTALLATION)
                self._selected_unchanged(target, initial, budget)
                self._same_target(target)
                if busy(profile_id):
                    raise ValueError(BUSY)
                value["retained"] = self._attempt_cleanup(attempt)
                attempt.save()
                return {"preparedProfile": profile_id, "sourceSnapshotId": snapshot_id, "installedId": RUNTIME["installedId"]}

            attempt.contents()
            minimal = {"version": RUNTIME["minecraft"], "loader": RUNTIME["loader"], "loader_version": RUNTIME["loaderVersion"]}
            minimal_bytes = run_materialize._record_bytes(minimal)
            if value["phase"] == "staged":
                existing = attempt.owned(_STAMP, partial=True)
                if existing.data is not None and existing.data != minimal_bytes:
                    if attempt.record(_STAMP) != existing:
                        raise ValueError(CONFLICT)
                    (attempt.folder / _STAMP).unlink()
                    value["files"].pop(_STAMP, None)
                    attempt.save()
                if not os.path.lexists(attempt.folder / _STAMP):
                    def opened(_path, info):
                        attempt.bound()
                        value["files"][_STAMP] = {"data": _encoded(minimal_bytes), "identity": list(_identity(info))}
                        attempt.save()
                        _checkpoint("attempt-record-opened", context)
                    run_materialize._write_record(attempt.folder / _STAMP, minimal, on_open=opened)
                if attempt.owned(_STAMP).data != minimal_bytes:
                    raise ValueError(CONFLICT)
            if value["phase"] in {"staged", "installing"}:
                # A changed/unbound output from an interrupted installer remains
                # uncertain. Only the still-owned original recipe may be retried.
                if attempt.owned(_STAMP).data != minimal_bytes:
                    raise ValueError(CONFLICT)
                self._attempt_target(attempt)
                self._selected_unchanged(target, initial, budget)
                attempt.contents()
                value["phase"] = "installing"
                attempt.save()
                _checkpoint("before-install", context)
                lifecycle.check()
                self._attempt_target(attempt)
                attempt.bound()
                if list(_identity(_ordinary(cache, directory=True))) != value["cacheIdentity"] or busy(profile_id):
                    raise ValueError(BUSY if busy(profile_id) else INSTALLATION)
                status("Подготавливаем Minecraft без запуска игры…")
                installed = game.install(RUNTIME["minecraft"], RUNTIME["loader"], cache, attempt.folder, status,
                                         required_loader_version=RUNTIME["loaderVersion"])
                attempt.bound()
                if installed != RUNTIME["installedId"]:
                    raise ValueError(INSTALLATION)
                candidate = self._stage_record(attempt.folder)
                attempt.bound()
                value["files"][_STAMP] = _proof(candidate)
                value["candidate"] = _proof(candidate)
                value["phase"] = "installed"
                attempt.save()
                _checkpoint("installed", context)
            if value["phase"] != "installed":
                raise ValueError(CONFLICT)
            attempt.contents()
            candidate = attempt.owned(_STAMP)
            if candidate.data is None or _proof(candidate) != value["candidate"] or candidate != self._stage_record(attempt.folder):
                raise ValueError(INSTALLATION)
            prepared = game.prepare_launch(cache, attempt.folder, expected_installed=RUNTIME["installedId"],
                                           expected_version=RUNTIME["minecraft"], expected_loader=RUNTIME["loader"])
            if prepared.runtime_identity() != RUNTIME:
                raise ValueError(INSTALLATION)
            status("Повторно проверяем выбранные файлы копии…")
            self._attempt_target(attempt)
            final = self._attempt_selection(attempt, target, manifest, projected, busy, budget)
            self._same_target(target)
            _checkpoint("verified", context)
            if candidate != attempt.owned(_STAMP) or candidate != self._stage_record(attempt.folder):
                raise ValueError(INSTALLATION)
            self._selected_unchanged(target, final, budget)
            if os.path.lexists(attempt.folder / _BACKUP):
                raise ValueError(CONFLICT)
            # Both sides of a possible native replacement are described before
            # it runs. An exception/exit cannot erase this reconciliation proof.
            value["files"][_BACKUP] = _proof(target.stamp)
            value["phase"] = "publishing"
            attempt.save()
            _checkpoint("attempt-publishing", context)
            with lifecycle.guard():
                self._attempt_target(attempt)
                attempt.contents()
                self._selected_unchanged(target, final, budget)
                if busy(profile_id):
                    raise ValueError(BUSY)
                _checkpoint("before-publish", context)
                lifecycle.check()
                self._publication_target(target)
                if candidate != attempt.owned(_STAMP) or candidate != self._stage_record(attempt.folder):
                    raise ValueError(INSTALLATION)
                if list(_identity(_ordinary(cache, directory=True))) != value["cacheIdentity"]:
                    raise ValueError(INSTALLATION)
                self._selected_unchanged(target, final, budget)
                if busy(profile_id) or os.path.lexists(attempt.folder / _BACKUP):
                    raise ValueError(CONFLICT)
                with self.store.connection() as db:
                    db.execute("BEGIN IMMEDIATE")
                    if publication_check is not None:
                        publication_check(db)
                    lifecycle.check()
                    _replace_stamp_with_backup(target.folder / _STAMP, attempt.folder / _STAMP, attempt.folder / _BACKUP)
                    # Cancellation after the native write cannot hide that write.
                    with lifecycle.bind(None):
                        _checkpoint("published", context)
                        attempt.bound()
                        previous = attempt.owned(_BACKUP)
                        current = self._attempt_target(attempt, stamp=False)
                        if (previous.data != target.stamp.data or previous.stamp[:2] != target.stamp.stamp[:2]
                                or current.stamp.data != candidate.data):
                            raise ValueError(CONFLICT)
                        value["files"] = {_BACKUP: _proof(previous)}
                        value["phase"] = "published"
                        attempt.save(db=db)
                with lifecycle.bind(None):
                    _checkpoint("attempt-publication-recorded", context)
                    value["retained"] = self._attempt_cleanup(attempt)
                    attempt.save()
            return {"preparedProfile": profile_id, "sourceSnapshotId": snapshot_id, "installedId": RUNTIME["installedId"]}
        except run_candidates._Changed:
            raise ValueError(CHANGED) from None
        except (OSError, KeyError, sqlite3.Error):
            raise ValueError(UNAVAILABLE) from None

    def prepare(self, profile_id, snapshot_id, *, status=lambda _message: None, busy=lambda _profile_id: False,
                operation_id=None, publication_check=None):
        _identifiers(profile_id, snapshot_id)
        if operation_id is not None:
            return self._prepare_durable(profile_id, snapshot_id, operation_id, status, busy, publication_check)
        if publication_check is not None:
            raise ValueError(INVALID)
        lifecycle.check()
        if not _windows_x64():
            raise ValueError(PLATFORM)
        if self.store.get("mode", "local") not in {"local", "direct"}:
            raise ValueError(ENGINE)
        if busy(profile_id):
            raise ValueError(BUSY)
        try:
            target = self._header(profile_id, snapshot_id)
            manifest, projected = self._manifest(target)
            budget = _Budget()
            status("Проверяем выбранные файлы копии…")
            initial_selection = self._selected(target, manifest, projected, busy, budget)
            self._same_target(target)
            folder, parent_id, identity = self._stage(target)
        except run_candidates._Changed as error:
            raise ValueError(CHANGED) from error
        except (OSError, KeyError) as error:
            raise ValueError(UNAVAILABLE) from error
        owned = {}
        context = {"profileId": profile_id, "snapshotId": snapshot_id, "staging": folder}
        try:
            minimal = {"version": RUNTIME["minecraft"], "loader": RUNTIME["loader"], "loader_version": RUNTIME["loaderVersion"]}
            run_materialize._write_record(folder / _STAMP, minimal)
            owned[_STAMP] = run_candidates._read_bound(self.root, folder / _STAMP, MAX_RECORD, run_candidates._Budget())
            cache = self.root / "game-cache"
            cache.mkdir(exist_ok=True)
            cache_id = _identity(_ordinary(cache, directory=True))
            self._same_target(target)
            self._stage_bound(folder, parent_id, identity)
            _checkpoint("before-install", context)
            lifecycle.check()
            self._same_target(target)
            self._stage_bound(folder, parent_id, identity)
            if _identity(_ordinary(cache, directory=True)) != cache_id:
                raise ValueError(INSTALLATION)
            if busy(profile_id):
                raise ValueError(BUSY)
            from . import game
            status("Подготавливаем Minecraft без запуска игры…")
            installed = game.install(RUNTIME["minecraft"], RUNTIME["loader"], cache, folder, status,
                                     required_loader_version=RUNTIME["loaderVersion"])
            _checkpoint("installed", context)
            lifecycle.check()
            self._stage_bound(folder, parent_id, identity)
            if installed != RUNTIME["installedId"] or _identity(_ordinary(cache, directory=True)) != cache_id:
                raise ValueError(INSTALLATION)
            candidate = self._stage_record(folder)
            owned[_STAMP] = candidate
            # Verify the prepared record's runtime identity without reserving a
            # game slot, configuring player identity, or starting Minecraft.
            prepared = game.prepare_launch(cache, folder, expected_installed=installed,
                                           expected_version=RUNTIME["minecraft"], expected_loader=RUNTIME["loader"])
            if prepared.runtime_identity() != RUNTIME:
                raise ValueError(INSTALLATION)
            status("Повторно проверяем выбранные файлы копии…")
            self._same_target(target)
            final_selection = self._selected(target, manifest, projected, busy, budget)
            if final_selection[2] != initial_selection[2]:
                raise ValueError(INPUTS)
            self._same_target(target)
            _checkpoint("verified", context)
            self._stage_bound(folder, parent_id, identity)
            if candidate != self._stage_record(folder):
                raise ValueError(INSTALLATION)
            self._selected_unchanged(target, final_selection, budget)
            backup = folder / "previous-install.json"
            if os.path.lexists(backup):
                raise ValueError(CONFLICT)
            with lifecycle.guard():
                self._same_target(target)
                self._stage_bound(folder, parent_id, identity)
                if busy(profile_id):
                    raise ValueError(BUSY)
                _checkpoint("before-publish", context)
                lifecycle.check()
                self._publication_target(target)
                self._stage_bound(folder, parent_id, identity)
                if (candidate != self._stage_record(folder)
                        or _identity(_ordinary(cache, directory=True)) != cache_id):
                    raise ValueError(INSTALLATION)
                self._selected_unchanged(target, final_selection, budget)
                if busy(profile_id):
                    raise ValueError(BUSY)
                if os.path.lexists(backup):
                    raise ValueError(CONFLICT)
                lifecycle.check()
                _replace_stamp_with_backup(target.folder / _STAMP, folder / _STAMP, backup)
                # Once native publication happened, observe its actual result
                # even if a late cancellation became visible in this thread.
                with lifecycle.bind(lifecycle.CancellationScope()):
                    _checkpoint("published", context)
                    self._stage_bound(folder, parent_id, identity)
                    previous = run_candidates._read_bound(self.root, backup, MAX_RECORD, run_candidates._Budget())
                    current = self._same_target(target, stamp=False)
                    if (previous.data != target.stamp.data or previous.stamp[:2] != target.stamp.stamp[:2]
                            or current.stamp.data != candidate.data):
                        owned.clear()  # Both sides of an uncertain publication survive.
                        raise ValueError(CONFLICT)
                    owned.pop(_STAMP, None)
                    owned[backup.name] = previous
            return {"preparedProfile": profile_id, "sourceSnapshotId": snapshot_id, "installedId": installed}
        except run_candidates._Changed as error:
            raise ValueError(CHANGED) from error
        except (OSError, KeyError) as error:
            raise ValueError(UNAVAILABLE) from error
        finally:
            self._cleanup(folder, parent_id, identity, owned)
