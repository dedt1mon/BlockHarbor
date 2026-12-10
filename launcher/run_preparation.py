"""Prepare one retained local copy's Minecraft recipe without starting a game.

The caller holds coordinator.operation. The ordinary installer only receives an
owned staging instance and the product's own game-cache. Selected user inputs
are inspected before and after preparation; only the checked install record is
published, using Windows replacement that preserves the displaced record.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import platform
import re
import secrets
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

    def prepare(self, profile_id, snapshot_id, *, status=lambda _message: None, busy=lambda _profile_id: False):
        _identifiers(profile_id, snapshot_id)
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
