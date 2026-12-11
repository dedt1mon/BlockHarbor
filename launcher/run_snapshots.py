"""Local association of pre-start input captures with tracked game processes.

The portable manifest contains no launcher/process/account identity. This small
local journal associates it with a coordinator run and its PID creation time.
An association is never evidence of an immutable JVM or a shareable world.
Closing a launcher does not remove retained objects or surviving game records.
"""

from __future__ import annotations

from collections import OrderedDict
import json
import os
from pathlib import Path
import re
import stat
import threading

from . import execution_revision, lifecycle, run_compare, run_manifest, run_materialize, sessions


_FORMAT = "BlockHarborRunRecord/1"
_ID = re.compile(r"[a-f0-9]{32}\Z")
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_BIRTH = re.compile(r"(?:[0-9]{1,32}|darwin:[0-9]{1,24}:[0-9]{1,12}|unknown)\Z")
_MAX_RECORD = 16384
_MAX_CAPABILITIES = sessions.MAX_RUNS
_REASONS = {
    "capture-unavailable", "inputs-changed", "inputs-unreadable",
    "inputs-not-rechecked", "unsupported-launch-mode", "unverified-process",
}
_KEYS = {"format", "runId", "profile", "slot", "process", "capture", "reason",
         "snapshotId", "runtime", "fileCount", "byteCount"}


def _identifiers(run_id, profile_id, slot):
    if (not isinstance(run_id, str) or not _ID.fullmatch(run_id)
            or not isinstance(profile_id, str) or not _ID.fullmatch(profile_id)
            or type(slot) is not int or not 0 <= slot < sessions.MAX_RUNS):
        raise ValueError("Недопустимый идентификатор игрового запуска.")


def _identity(value):
    if value is None:
        return None
    if (not isinstance(value, dict) or set(value) != {"pid", "birth"}
            or type(value["pid"]) is not int or not 0 < value["pid"] < 2**32
            or not isinstance(value["birth"], str) or not _BIRTH.fullmatch(value["birth"])):
        raise ValueError("Не удалось подтвердить идентичность игрового процесса.")
    return dict(value)


def _known(identity):
    return identity is not None and identity["birth"] != "unknown"


def _execution(value):
    """Project only reviewed, bounded execution scopes, never their paths."""
    base = {"status", "scope", "revisionId", "fileCount", "byteCount"}
    if (not isinstance(value, dict)
            or set(value) not in (base, base | {"initialConfig"})
            or value["status"] != "isolated" or value["scope"] not in ("classpath", "classpath-java", "classpath-java-mods")
            or ("initialConfig" in value and
                (value["initialConfig"] != "neoforge-common-v1" or value["scope"] != "classpath-java-mods"))
            or not isinstance(value["revisionId"], str) or not _HASH.fullmatch(value["revisionId"])
            or type(value["fileCount"]) is not int or not 1 <= value["fileCount"] <= execution_revision.MAX_FILES
            or type(value["byteCount"]) is not int or not 0 <= value["byteCount"] <= execution_revision.MAX_TOTAL):
        return {"status": "unconfirmed"}
    return dict(value)


def _ordinary(info):
    return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and not getattr(info, "st_file_attributes", 0) & 0x400)


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Повторяющееся поле записи запуска.")
        result[key] = value
    return result


def _validate_record(value):
    if not isinstance(value, dict) or set(value) != _KEYS or value["format"] != _FORMAT:
        raise ValueError("Неизвестный формат записи запуска.")
    _identifiers(value["runId"], value["profile"], value["slot"])
    identity = _identity(value["process"])
    if value["capture"] == run_manifest.CAPTURE:
        if (not _known(identity) or value["reason"] is not None
                or not isinstance(value["snapshotId"], str) or not _HASH.fullmatch(value["snapshotId"])):
            raise ValueError("Неполная запись снимка запуска.")
        # Use the public schema validator for the runtime projection as well.
        body = {
            "format": run_manifest.FORMAT, "capture": run_manifest.CAPTURE,
            "shareable": False, "policy": run_manifest.POLICY,
            "runtime": value["runtime"],
            "coverage": {"mods": "top-level-archives", "configs": "explicit", "scripts": "explicit",
                         "runtime": "identity-only", "world": "not-captured", "complete": False, "issues": []},
            "files": [],
        }
        run_manifest.validate_manifest(body)
        if (type(value["fileCount"]) is not int or not 0 <= value["fileCount"] <= run_manifest.MAX_FILES
                or type(value["byteCount"]) is not int or not 0 <= value["byteCount"] <= run_manifest.MAX_BYTES):
            raise ValueError("Недопустимый размер снимка запуска.")
    elif value["capture"] == "unavailable":
        if (not isinstance(value["reason"], str) or value["reason"] not in _REASONS
                or any(value[key] is not None for key in ("snapshotId", "runtime", "fileCount", "byteCount"))):
            raise ValueError("Недопустимое состояние снимка запуска.")
    else:
        raise ValueError("Недопустимое состояние снимка запуска.")
    return value


def _read_record(root, run_id):
    if not isinstance(run_id, str) or not _ID.fullmatch(run_id):
        raise ValueError("Недопустимый идентификатор игрового запуска.")
    path = run_manifest.run_directory(root) / (run_id + ".json")
    before = path.lstat()
    if not _ordinary(before) or path.resolve() != path or before.st_size > _MAX_RECORD:
        raise ValueError("Запись снимка запуска перенаправлена или повреждена.")
    with sessions._record_reader(path) as reader:
        opened = os.fstat(reader.fileno())
        if (not _ordinary(opened) or opened.st_size > _MAX_RECORD
                or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)):
            raise ValueError("Запись снимка запуска была заменена.")
        raw = reader.read(_MAX_RECORD + 1)
        after = os.fstat(reader.fileno())
    if (len(raw) > _MAX_RECORD or len(raw) != opened.st_size
            or (opened.st_size, opened.st_mtime_ns, opened.st_ctime_ns)
            != (after.st_size, after.st_mtime_ns, after.st_ctime_ns)):
        raise ValueError("Запись снимка запуска изменилась при чтении.")
    value = _validate_record(json.loads(raw, object_pairs_hook=_unique_pairs))
    if value["runId"] != run_id:
        raise ValueError("Запись относится к другому игровому запуску.")
    return value


GUEST_INPUTS_CHANGED = "Состав игрового запуска не совпадает с сохранённой подготовкой. Java не запущена. Повтори подготовку или используй обычный запуск сборки."


class _Attempt:
    def __init__(self, root, run_id, profile_id, slot, *, shared_required=False, required_manifest=None):
        self._root = Path(root).absolute()
        self.run_id, self.profile_id, self.slot = run_id, profile_id, slot
        self.captured = None
        self.checked = False
        self.reason = "capture-unavailable"
        self.shared_required = shared_required
        self.required_manifest = required_manifest

    def _require_composition(self):
        if self.required_manifest is not None:
            from . import run_compare
            if (self.captured is None
                    or run_compare.compare(self.required_manifest, self.captured.manifest)["compositionMatch"] != "exact"):
                raise ValueError(GUEST_INPUTS_CHANGED)

    def recheck(self):
        lifecycle.check()
        if self.captured is None:
            self._require_composition()
            if self.shared_required:
                from .run_shared_inputs import CAPTURE
                raise ValueError(CAPTURE)
            return
        try:
            self.captured.recheck()
        except lifecycle.OperationCancelled:
            raise
        except (OSError, ValueError) as error:
            self.captured = None
            self.checked = False
            self.reason = "inputs-unreadable" if isinstance(error, OSError) else "inputs-changed"
            if self.required_manifest is not None:
                raise ValueError(GUEST_INPUTS_CHANGED) from error
            if self.shared_required:
                from .run_shared_inputs import CAPTURE
                raise ValueError(CAPTURE) from error
        else:
            self.checked = True
            self._require_composition()

    def require_mod_inputs(self, prepared):
        """Select mandatory inputs only for the already chosen M1g recipe.

        The legacy recheck deliberately degrades optional M1a evidence. This
        operation cannot do so: a missing/changed capture stops the selected
        private-mod launch before any process is created.
        """
        from . import execution_mods
        lifecycle.check()
        try:
            selected = execution_mods.select(
                self._root, self.captured, run_id=self.run_id, profile_id=self.profile_id,
                slot=self.slot, instance=prepared.instance, runtime=prepared.runtime_identity(),
            )
        except lifecycle.OperationCancelled:
            raise
        except (OSError, ValueError) as error:
            self.captured = None
            self.checked = False
            self.reason = "inputs-unreadable" if isinstance(error, OSError) else "inputs-changed"
            raise
        self.checked = True
        return selected


class RunSnapshots:
    def __init__(self, root):
        self.root = Path(root)
        self._pending = {}
        self._copy_capabilities = OrderedDict()
        self._lock = threading.Lock()

    def capture(self, run_id, profile_id, slot, prepared, *, shared_paths=(), datapack_paths=(), status=lambda _message: None,
                required_manifest=None):
        """Capture the actual prepared directory; optional capture errors allow play.

        Cancellation always propagates before spawning Java. No record becomes
        an active run until attach() receives the coordinator's process identity.
        """
        _identifiers(run_id, profile_id, slot)
        from . import run_shared_inputs, run_datapack_inputs
        shared_paths = run_shared_inputs.validate_paths(shared_paths)
        datapack_paths = run_datapack_inputs.validate_paths(datapack_paths)
        run_shared_inputs.validate_paths([*shared_paths, *datapack_paths], datapacks=datapack_paths)
        if required_manifest is not None:
            required_manifest = run_manifest.validate_manifest(required_manifest)
        attempt = _Attempt(self.root, run_id, profile_id, slot, shared_required=bool(shared_paths or datapack_paths),
                           required_manifest=required_manifest)
        with self._lock:
            self._pending[run_id] = attempt
        try:
            from . import execution_configs
            configuration = execution_configs.select(prepared.instance, prepared.runtime_identity())
            attempt.captured = run_manifest.capture(
                self.root, prepared.instance, prepared.runtime_identity(), configuration=configuration, status=status,
                shared_paths=shared_paths, datapack_paths=datapack_paths,
            )
        except lifecycle.OperationCancelled:
            raise
        except (OSError, ValueError) as error:
            if required_manifest is not None:
                raise ValueError(GUEST_INPUTS_CHANGED) from error
            if shared_paths or datapack_paths:
                raise ValueError(run_shared_inputs.CAPTURE) from error
            status("Снимок состава недоступен. Продолжаем обычный запуск Minecraft…")
        attempt._require_composition()
        return attempt

    def discard(self, run_id):
        """Release only an in-memory preparation; retained bytes are never pruned."""
        with self._lock:
            self._pending.pop(run_id, None)

    def attach(self, run_id, profile_id, slot, identity, *, supported=True):
        """Best-effort journal after spawn: failure must not orphan a running JVM."""
        with self._lock:
            attempt = self._pending.pop(run_id, None)
        try:
            _identifiers(run_id, profile_id, slot)
            identity = _identity(identity)
            captured = None
            reason = "capture-unavailable" if supported else "unsupported-launch-mode"
            if supported and attempt is not None and (attempt.profile_id, attempt.slot) == (profile_id, slot):
                reason = attempt.reason
                if attempt.captured is not None:
                    if attempt.checked:
                        captured = attempt.captured
                    else:
                        reason = "inputs-not-rechecked"
            if not _known(identity):
                captured, reason = None, "unverified-process"
            manifest = captured.manifest if captured is not None else None
            value = {
                "format": _FORMAT, "runId": run_id, "profile": profile_id, "slot": slot,
                "process": identity, "capture": run_manifest.CAPTURE if captured is not None else "unavailable",
                "reason": None if captured is not None else reason,
                "snapshotId": captured.snapshot_id if captured is not None else None,
                "runtime": manifest["runtime"] if manifest is not None else None,
                "fileCount": len(manifest["files"]) if manifest is not None else None,
                "byteCount": sum(row["size"] for row in manifest["files"]) if manifest is not None else None,
            }
            _validate_record(value)
            # Java has already started. A cancellation must still allow its
            # compact association to be retained for the next launcher window.
            with lifecycle.bind(None):
                directory = run_manifest.run_directory(self.root, create=True)
                path = directory / (run_id + ".json")
                if path.exists() and not _ordinary(path.lstat()):
                    raise ValueError("Запись снимка запуска перенаправлена.")
                sessions.atomic_json(path, value)
            return True
        except (OSError, ValueError):
            return False

    @staticmethod
    def _base(run):
        _identifiers(run["runId"], run["profile"], run["slot"])
        return {key: run[key] for key in ("runId", "profile", "slot")}

    def _row(self, run):
        result = {**self._base(run), "capture": "unavailable", "reason": "record-unavailable",
                  "snapshotId": None, "runtime": None, "fileCount": None, "byteCount": None,
                  "compatibility": "unconfirmed", "shareable": False, "execution": {"status": "unconfirmed"}}
        if run.get("stage") != "game":
            result.update(capture="preparing", reason=None)
            return result
        identity = _identity(run.get("process"))
        if not _known(identity) or run.get("processAlive") is not True:
            result["reason"] = "unverified-process"
            return result
        result["execution"] = _execution(run.get("execution"))
        try:
            record = _read_record(self.root, run["runId"])
        except (OSError, ValueError, RecursionError):
            return result
        if any(record[key] != run[key] for key in ("profile", "slot")) or record["process"] != identity:
            result["reason"] = "run-identity-mismatch"
            return result
        result.update({key: record[key] for key in ("capture", "reason", "snapshotId", "runtime", "fileCount", "byteCount")})
        return result

    def state(self, active_runs):
        """Compact local diagnostics, derived from coordinator liveness, without PIDs."""
        rows = []
        for run in active_runs[:sessions.MAX_RUNS]:
            try:
                row = self._row(run)
                row["copy"] = self._copy_state(row)
                rows.append(row)
            except lifecycle.OperationCancelled:
                raise
            except (KeyError, TypeError, ValueError):
                continue  # A malformed/stale external coordinator record grants nothing.
        return {"phase": "M1a", "preparation": "local-copy-v1", "candidates": "local-profiles-v1",
                "candidateSelection": "rechecked-local-v1",
                "candidateCopy": "search-bound-local-v1",
                "catalogCopy": "modrinth-selected-inputs-v1",
                "sharedInputs": "explicit-shared-inputs-v1",
                "sharedDatapacks": "explicit-global-datapack-zips-v1",
                "guestPreparation": "durable-local-v1",
                "worldObservation": "neoforge-local-world-v3",
                "shareable": False, "compatibility": "unconfirmed",
                "runs": sorted(rows, key=lambda row: (row["profile"], row["slot"], row["runId"]))}

    def _copy_state(self, row):
        """Cache only advisory manifest eligibility, never object/launch authority.

        A state poll must not hash every retained JAR. Content-addressed manifest
        capabilities are small and bounded; resolve_for_copy() rereads the
        manifest and checks the live run when the queued operation really starts.
        The materializer separately verifies every copied object's actual bytes.
        """
        unavailable = {"available": False, "reason": "snapshot-unavailable"}
        if row["capture"] != run_manifest.CAPTURE:
            return unavailable
        snapshot_id = row["snapshotId"]
        with self._lock:
            cached = self._copy_capabilities.get(snapshot_id)
            if cached is not None:
                self._copy_capabilities.move_to_end(snapshot_id)
                return dict(cached)
        try:
            manifest = run_manifest.read_manifest(self.root, snapshot_id)
            capability = run_materialize.capability(manifest)
        except lifecycle.OperationCancelled:
            raise
        except (OSError, ValueError, RecursionError):
            return unavailable
        result = {"available": capability["supported"], "reason": capability["reason"]}
        with self._lock:
            self._copy_capabilities[snapshot_id] = result
            self._copy_capabilities.move_to_end(snapshot_id)
            while len(self._copy_capabilities) > _MAX_CAPABILITIES:
                self._copy_capabilities.popitem(last=False)
        return dict(result)

    def resolve_for_copy(self, run_id, expected_snapshot_id, active_runs):
        """Bind a requested local copy to the selected live run's saved bytes.

        Call inside the job after waiting for the coordinator's operation lock.
        A successful return is a point-in-time selection: the source process
        need not remain alive while retained objects are copied into a new
        profile. No source folder, arbitrary path or client manifest is accepted.
        """
        lifecycle.check()
        if not isinstance(run_id, str) or not _ID.fullmatch(run_id):
            raise ValueError("Недопустимый идентификатор игрового запуска.")
        if not isinstance(expected_snapshot_id, str) or not _HASH.fullmatch(expected_snapshot_id):
            raise ValueError("Недопустимый идентификатор снимка запуска.")
        matching = [run for run in active_runs if isinstance(run, dict) and run.get("runId") == run_id]
        if len(matching) != 1:
            raise ValueError("Этот игровой запуск уже завершён или недоступен. Обнови список запусков.")
        run = matching[0]
        try:
            row = self._row(run)
            identity = _identity(run.get("process"))
        except lifecycle.OperationCancelled:
            raise
        except (KeyError, TypeError, ValueError):
            raise ValueError("Для этого запуска нет подтверждённого снимка состава.") from None
        if (row["capture"] != run_manifest.CAPTURE or not _known(identity)
                or sessions.process_identity(identity["pid"]) != identity):
            raise ValueError("Для этого запуска нет подтверждённого снимка состава.")
        if row["snapshotId"] != expected_snapshot_id:
            raise ValueError("Выбранный снимок запуска изменился. Обнови список запусков.")
        try:
            manifest = run_manifest.read_manifest(self.root, expected_snapshot_id)
        except lifecycle.OperationCancelled:
            raise
        except (OSError, ValueError, RecursionError):
            raise ValueError("Сохранённый снимок недоступен. Обнови список запусков.") from None
        if (manifest["runtime"] != row["runtime"] or len(manifest["files"]) != row["fileCount"]
                or sum(entry["size"] for entry in manifest["files"]) != row["byteCount"]):
            raise ValueError("Запись запуска не соответствует сохранённому снимку.")
        capability = run_materialize.capability(manifest)
        if not capability["supported"]:
            raise ValueError("Этот снимок пока нельзя использовать для создания отдельной сборки.")
        lifecycle.check()
        if sessions.process_identity(identity["pid"]) != identity:
            raise ValueError("Игровой запуск завершился или изменился во время выбора снимка.")
        return manifest

    def compare(self, required_run_id, candidate_run_id, active_runs):
        """Compare two captured local runs; never read a client-supplied path/JSON."""
        manifests, identities = [], []
        for run_id in (required_run_id, candidate_run_id):
            if not isinstance(run_id, str) or not _ID.fullmatch(run_id):
                raise ValueError("Недопустимый идентификатор игрового запуска.")
            matching = [run for run in active_runs if run.get("runId") == run_id]
            if len(matching) != 1:
                raise ValueError("Этот игровой запуск уже завершён или недоступен.")
            run = matching[0]
            row = self._row(run)
            identity = _identity(run.get("process"))
            if (row["capture"] != run_manifest.CAPTURE or not _known(identity)
                    or sessions.process_identity(identity["pid"]) != identity):
                raise ValueError("Для этого запуска нет подтверждённого снимка состава.")
            manifests.append(run_manifest.read_manifest(self.root, row["snapshotId"]))
            identities.append(identity)
        result = run_compare.compare(*manifests)
        if any(sessions.process_identity(identity["pid"]) != identity for identity in identities):
            raise ValueError("Игровой запуск завершился во время сравнения.")
        return result
