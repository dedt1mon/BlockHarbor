"""Own private launch inputs across launcher and game process lifetimes.

The caller serializes preparation, pruning and destructive checks with the
session coordinator's operation lock. No Python-held handle is a lease on a
surviving JVM. Legacy pending records remain conservative. The Windows suspended
handoff records a child's exact handle identity before permitting execution.
Only the original JAR-only pending protocol proves non-use after spawner exit;
a private executable can already be mapped before its identity is published.
These records describe ownership, not filesystem immutability or shareability.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import secrets
import shutil
import stat
import threading
from pathlib import Path

from . import lifecycle
from .sessions import MAX_RUNS, _PROFILE_ID as _ID, _record_reader, atomic_json, process_identity

DIRECTORY = "execution-revisions"
MARKER = "owner.json"
FORMAT = "BlockHarborExecutionLease/1"
SUSPENDED_FORMAT = "BlockHarborExecutionLease/2"
SUSPENDED_HANDOFF = "win32-suspended-job/1"
RUNTIME_SUSPENDED_HANDOFF = "win32-suspended-runtime/1"
MODS_RUNTIME_SUSPENDED_HANDOFF = "win32-suspended-runtime-mods/1"
CONFIGS_RUNTIME_SUSPENDED_HANDOFF = "win32-suspended-runtime-mods-config/1"
MAX_REVISIONS = 2048
MAX_RECORD = 8192
MAX_TREE_ENTRIES = 100_000
# The receipt is bounded by the same payload policy as execution_revision.
MAX_REVISION_FILES = 4096
MAX_REVISION_BYTES = 8 * 1024**3
_SESSION = re.compile(r"[a-f0-9]{24}\Z")
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_NAME = re.compile(r"([a-f0-9]{32})\.(0|[1-9][0-9]{0,2})\.([a-f0-9]{32})\.([a-f0-9]{16})\Z")
_BIRTH = re.compile(r"(?:[1-9][0-9]{0,19}|darwin:[1-9][0-9]*:[0-9]{1,6})\Z")
_FIELDS = {"format", "leaseId", "profile", "runId", "slot", "session", "owner", "state", "process", "revision"}
_BUSY = "Не удалось подтвердить завершение запуска Minecraft. Файлы его ревизии сохранены."
_UNAVAILABLE = "Папка ревизий запуска недоступна или перенаправлена."


def _ordinary(path, *, directory=False):
    info = path.lstat()
    if (getattr(info, "st_file_attributes", 0) & 0x400
            or not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
            or path.resolve() != path):
        raise ValueError(_UNAVAILABLE)
    return info


def _same_file(first, second):
    return (first.st_dev, first.st_ino) == (second.st_dev, second.st_ino)


def _parent(root, *, create=False):
    root = Path(root).absolute()
    _ordinary(root, directory=True)
    parent = root / DIRECTORY
    if create:
        parent.mkdir(exist_ok=True)
    try:
        _ordinary(parent, directory=True)
    except FileNotFoundError:
        if not create:
            return None
        raise
    return parent


def _binding(name):
    match = _NAME.fullmatch(name)
    if match and int(match[2]) < MAX_RUNS:
        return {"profile": match[1], "slot": int(match[2]), "runId": match[3]}
    return None


def _identity(value):
    return (isinstance(value, dict) and set(value) == {"pid", "birth"}
            and type(value.get("pid")) is int and 0 < value["pid"] < 2**32
            and isinstance(value.get("birth"), str)
            and (value["birth"] == "unknown" or bool(_BIRTH.fullmatch(value["birth"])))
            and (not value["birth"].isdecimal() or int(value["birth"]) < 2**64))


def _windows_identity(value):
    return (_identity(value) and bool(re.fullmatch(r"[1-9][0-9]{0,19}", value["birth"]))
            and int(value["birth"]) < 2**64)


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(_BUSY)
        result[key] = value
    return result


def _summary(value):
    if value is None:
        return None
    if (not isinstance(value, dict) or set(value) != {"revisionId", "fileCount", "byteCount"}
            or not isinstance(value.get("revisionId"), str) or not _HASH.fullmatch(value["revisionId"])
            or type(value.get("fileCount")) is not int or not 1 <= value["fileCount"] <= MAX_REVISION_FILES
            or type(value.get("byteCount")) is not int or not 0 <= value["byteCount"] <= MAX_REVISION_BYTES):
        raise ValueError(_BUSY)
    return dict(value)


def _read(directory):
    _ordinary(directory, directory=True)
    binding = _binding(directory.name)
    if binding is None:
        raise ValueError(_BUSY)
    path = directory / MARKER
    info = _ordinary(path)
    if info.st_size > MAX_RECORD:
        raise ValueError(_BUSY)
    with _record_reader(path) as reader:
        raw = reader.read(MAX_RECORD + 1)
    if len(raw) > MAX_RECORD:
        raise ValueError(_BUSY)
    try:
        row = json.loads(raw.decode("utf-8"), object_pairs_hook=_object)
    except RecursionError as error:
        raise ValueError(_BUSY) from error
    if not isinstance(row, dict):
        raise ValueError(_BUSY)
    suspended = row.get("format") == SUSPENDED_FORMAT
    fields = _FIELDS | {"handoff"} if suspended else _FIELDS
    states = {"spawn-pending", "bound", "running", "finished"} if suspended else {
        "preparing", "spawn-pending", "running", "finished"}
    if (set(row) != fields or not isinstance(row.get("format"), str)
            or row.get("format") not in {FORMAT, SUSPENDED_FORMAT}
            or (suspended and (row.get("handoff") not in (SUSPENDED_HANDOFF, RUNTIME_SUSPENDED_HANDOFF,
                                                         MODS_RUNTIME_SUSPENDED_HANDOFF,
                                                         CONFIGS_RUNTIME_SUSPENDED_HANDOFF)
                               or not _windows_identity(row.get("owner"))))
            or row.get("leaseId") != directory.name
            or any(row.get(key) != value for key, value in binding.items())
            or type(row.get("slot")) is not int
            or not isinstance(row.get("session"), str) or not _SESSION.fullmatch(row["session"])
            or not _identity(row.get("owner"))
            or not isinstance(row.get("state"), str)
            or row.get("state") not in states):
        raise ValueError(_BUSY)
    if row["state"] in {"running", "bound"}:
        if not (_windows_identity if suspended else _identity)(row.get("process")):
            raise ValueError(_BUSY)
    elif row.get("process") is not None:
        raise ValueError(_BUSY)
    if row["state"] == "preparing" and row.get("revision") is not None:
        raise ValueError(_BUSY)
    _summary(row.get("revision"))
    return row


def _probe(identity):
    """A denied probe or unknown birth never proves that an owner has exited."""
    if not _identity(identity) or identity["birth"] == "unknown":
        return "unknown"
    try:
        current = process_identity(identity["pid"])
    except Exception:
        return "unknown"
    if current is None:
        return "dead"
    if not _identity(current) or current["birth"] == "unknown":
        return "unknown"
    return "alive" if current == identity else "dead"


def _child_exited(row):
    """Exact exit authorizes config reconciliation, not deletion of its output."""
    if row["state"] == "finished":
        return True
    return row["state"] in {"running", "bound"} and _probe(row["process"]) == "dead"


def _idle(row):
    if row.get("handoff") == CONFIGS_RUNTIME_SUSPENDED_HANDOFF:
        # Old readers also retain this unknown tag. Only Python reconciliation
        # may publish the established, disposable mods/finished tombstone.
        return False
    if row["owner"]["birth"] == "unknown":
        return False
    if row["state"] == "finished":
        return True
    if row["state"] in {"running", "bound"}:
        return _probe(row["process"]) == "dead"
    if row["state"] == "preparing":
        return _probe(row["owner"]) == "dead"
    if (row["state"] == "spawn-pending" and row["format"] == SUSPENDED_FORMAT
            and row["handoff"] == SUSPENDED_HANDOFF):
        # This exact protocol never resumes a child before durable bound. Its
        # direct spawner is the owner; no independent resume-helper can survive
        # it. This proves non-use of private JARs, not the absence of a suspended
        # kernel object. A private runtime image may have been mapped during
        # CreateProcessW itself; its distinct pending tag never uses this proof.
        return _probe(row["owner"]) == "dead"
    return False


def _entries(parent):
    rows = list(itertools.islice(parent.iterdir(), MAX_REVISIONS + 1))
    return rows[:MAX_REVISIONS], len(rows) > MAX_REVISIONS


def _validate_tree(directory):
    pending = [directory]
    count = 0
    while pending:
        current = pending.pop()
        _ordinary(current, directory=True)
        for path in current.iterdir():
            count += 1
            if count > MAX_TREE_ENTRIES:
                raise ValueError(_BUSY)
            info = path.lstat()
            is_directory = stat.S_ISDIR(info.st_mode)
            _ordinary(path, directory=is_directory)
            if is_directory:
                pending.append(path)


def _remove(directory, expected, directory_info=None):
    """Keep the ownership marker until the entire validated payload is gone."""
    _ordinary(directory.parent.parent, directory=True)
    _ordinary(directory.parent, directory=True)
    actual = _ordinary(directory, directory=True)
    if directory_info is not None and not _same_file(actual, directory_info):
        raise ValueError(_BUSY)
    if _read(directory) != expected:
        raise ValueError(_BUSY)
    _validate_tree(directory)
    if _read(directory) != expected or not _same_file(actual, _ordinary(directory, directory=True)):
        raise ValueError(_BUSY)
    for path in directory.iterdir():
        if path.name == MARKER:
            continue
        info = path.lstat()
        is_directory = stat.S_ISDIR(info.st_mode)
        _ordinary(path, directory=is_directory)
        if is_directory:
            shutil.rmtree(path)
        else:
            path.unlink()
    if _read(directory) != expected:
        raise ValueError(_BUSY)
    (directory / MARKER).unlink()
    directory.rmdir()


class RevisionLease:
    """Explicit spawn handoff; destruction/launcher shutdown never removes files."""

    def __init__(self, directory, row):
        self.directory = directory
        self._row = row
        self._directory_info = _ordinary(directory, directory=True)
        self._parent_info = _ordinary(directory.parent, directory=True)
        self._root_info = _ordinary(directory.parent.parent, directory=True)
        self._spawned = False
        self._removed = False
        self._lock = threading.RLock()

    def _owned(self):
        for path, info in ((self.directory, self._directory_info),
                           (self.directory.parent, self._parent_info),
                           (self.directory.parent.parent, self._root_info)):
            if not _same_file(info, _ordinary(path, directory=True)):
                raise ValueError(_BUSY)
        if _read(self.directory) != self._row:
            raise ValueError(_BUSY)

    def arm(self, revision=None):
        """Durably record the possibility of spawn before entering Popen."""
        self._arm(revision, suspended=False)

    def arm_suspended(self, revision=None, *, runtime_image=False, mod_inputs=False, config_inputs=False):
        """Arm only the direct, never-resumed-until-bound Windows protocol.

        Native preparation must already have succeeded. No ordinary Popen or
        fallback may use this record after it is published. A private runtime
        image requires a distinct tag whose unknown pending state is retained:
        suspension does not prove that Windows has not mapped its executable.
        """
        if (type(runtime_image) is not bool or type(mod_inputs) is not bool or type(config_inputs) is not bool
                or mod_inputs and (not runtime_image or revision is None
                                   or getattr(revision, "mod_inputs", False) is not True)
                or config_inputs and (not mod_inputs or revision is None
                                      or getattr(revision, "config_inputs", False) is not True)):
            raise ValueError(_BUSY)
        self._arm(revision, suspended=True, runtime_image=runtime_image, mod_inputs=mod_inputs,
                  config_inputs=config_inputs)

    def _arm(self, revision, *, suspended, runtime_image=False, mod_inputs=False, config_inputs=False):
        with self._lock, lifecycle.guard():
            if self._removed or self._spawned or self._row["state"] != "preparing":
                raise ValueError(_BUSY)
            self._owned()
            if suspended and not _windows_identity(self._row["owner"]):
                raise ValueError(_BUSY)
            summary = None
            if revision is not None:
                if Path(revision.directory) != self.directory:
                    raise ValueError(_BUSY)
                files = revision.manifest["files"]
                if not isinstance(files, list) or any(not isinstance(row, dict) or type(row.get("size")) is not int or row["size"] < 0 for row in files):
                    raise ValueError(_BUSY)
                summary = _summary({"revisionId": revision.revision_id,
                                    "fileCount": len(files), "byteCount": sum(row["size"] for row in files)})
            row = {**self._row, "state": "spawn-pending", "revision": summary}
            if suspended:
                handoff = (CONFIGS_RUNTIME_SUSPENDED_HANDOFF if config_inputs else
                           MODS_RUNTIME_SUSPENDED_HANDOFF if mod_inputs else
                           RUNTIME_SUSPENDED_HANDOFF if runtime_image else SUSPENDED_HANDOFF)
                row.update(format=SUSPENDED_FORMAT, handoff=handoff)
            atomic_json(self.directory / MARKER, row)
            self._row = row
            self._owned()

    def bind_suspended(self, process):
        """Commit the identity obtained from the owned handle before resume.

        A publication error must abort native startup, even when replacement
        may already have happened. Never rewrite an uncertain bound to pending.
        """
        with self._lock:
            self._spawned = True
            if (self._removed or self._row["format"] != SUSPENDED_FORMAT
                    or self._row["state"] != "spawn-pending"):
                raise ValueError(_BUSY)
            self._owned()
            identity = getattr(process, "identity", None)
            if (type(getattr(process, "pid", None)) is not int
                    or not _windows_identity(identity) or identity["pid"] != process.pid
                    or type(process.poll()) is int):
                raise ValueError(_BUSY)
            row = {**self._row, "state": "bound", "process": dict(identity)}
            atomic_json(self.directory / MARKER, row)
            self._row = row
            self._owned()
            return True

    def attach(self, process):
        """Retain Popen even if its durable binding fails; never check cancellation.

        The exact Popen handle can prove a very early exit before a birth time
        was observed. Otherwise a missing/unknown child identity leaves the
        spawn-pending marker intact for conservative recovery.
        """
        with self._lock:
            self._spawned = True
            try:
                suspended = self._row["format"] == SUSPENDED_FORMAT
                states = {"spawn-pending", "bound", "running"} if suspended else {"spawn-pending"}
                if self._removed or self._row["state"] not in states:
                    return False
                self._owned()
                if type(getattr(process, "pid", None)) is not int or not 0 < process.pid < 2**32:
                    return False
                code = process.poll()
                try:
                    identity = (getattr(process, "identity", None) if suspended
                                else None if type(code) is int else process_identity(process.pid))
                except Exception:
                    identity = None
                ended = type(code) is int or type(process.poll()) is int
                if suspended:
                    if self._row["state"] == "spawn-pending" and not ended:
                        return False  # An unbound live child was never permitted to execute.
                    if self._row["state"] in {"bound", "running"} and identity != self._row["process"]:
                        return False
                if not ended and (not _identity(identity) or identity["pid"] != process.pid or identity["birth"] == "unknown"):
                    return False
                row = {**self._row, "state": "finished" if ended else "running",
                       "process": None if ended else dict(identity)}
                atomic_json(self.directory / MARKER, row)
                self._row = row
                return True
            except Exception:
                # The pending marker was persisted before Popen. Its payload
                # belongs to a possibly live game even after this window exits.
                return False

    def abort_before_spawn(self):
        """Caller proves no child was created; usable after cancellation.

        Merely failing to return a child is insufficient. Native startup must
        explicitly prove no child, or use attach/discard_finished after its
        owned process handle proves exit. Unknown creation retains the payload.
        """
        with self._lock:
            if self._removed:
                return True
            if self._spawned or self._row["state"] not in {"preparing", "spawn-pending"}:
                return False
            try:
                self._owned()
                _remove(self.directory, self._row, self._directory_info)
                self._removed = True
                return True
            except (OSError, ValueError):
                return False

    def discard_finished(self):
        """Remove only this owned journal after attach proved exact child exit."""
        with self._lock:
            if self._removed:
                return True
            if self._row["state"] != "finished":
                return False
            if (self._row.get("handoff") == CONFIGS_RUNTIME_SUSPENDED_HANDOFF
                    or _selected_output_present(self.directory)):
                # Finalization performs bounded I/O under coordinator.operation,
                # never in the process-handle attachment or rollback callback.
                return False
            try:
                self._owned()
                _remove(self.directory, self._row, self._directory_info)
                self._removed = True
                return True
            except (OSError, ValueError):
                return False


def begin(root, *, profile_id, run_id, session, owner, slot=0):
    """Create a new owned parent; this does not prepare or launch Minecraft."""
    if (not isinstance(profile_id, str) or not _ID.fullmatch(profile_id)
            or not isinstance(run_id, str) or not _ID.fullmatch(run_id)
            or not isinstance(session, str) or not _SESSION.fullmatch(session)
            or type(slot) is not int or not 0 <= slot < MAX_RUNS
            or not _identity(owner) or owner["birth"] == "unknown"
            or owner != process_identity(os.getpid())):
        raise ValueError("Не удалось подтвердить владельца ревизии запуска.")
    with lifecycle.guard():
        parent = _parent(root, create=True)
        entries, overflow = _entries(parent)
        if overflow or len(entries) >= MAX_REVISIONS:
            raise ValueError("Слишком много сохранённых ревизий запуска.")
        directory = parent / (profile_id + "." + str(slot) + "." + run_id + "." + secrets.token_hex(8))
        directory.mkdir()
        directory_info = _ordinary(directory, directory=True)
        row = {"format": FORMAT, "leaseId": directory.name, "profile": profile_id,
               "runId": run_id, "slot": slot, "session": session, "owner": dict(owner),
               "state": "preparing", "process": None, "revision": None}
        try:
            atomic_json(directory / MARKER, row)
            return RevisionLease(directory, row)
        except BaseException:
            # This call has not exposed the directory or entered Popen.
            try:
                if _same_file(directory_info, _ordinary(directory, directory=True)):
                    shutil.rmtree(directory)
            except (OSError, ValueError):
                pass
            raise


def _profile(profile_id):
    if profile_id is not None and (not isinstance(profile_id, str) or not _ID.fullmatch(profile_id)):
        raise ValueError("Недопустимый идентификатор сборки.")


def _retire_config_output(directory, row):
    """Publish the old terminal protocol only after the new output is durable."""
    from . import execution_config_output
    identity = _ordinary(directory, directory=True)
    if not _child_exited(row) or not execution_config_output.finalize(directory, row):
        return None
    if (_read(directory) != row
            or not _same_file(identity, _ordinary(directory, directory=True))):
        raise ValueError(_BUSY)
    terminal = {**row, "handoff": MODS_RUNTIME_SUSPENDED_HANDOFF,
                "state": "finished", "process": None}
    atomic_json(directory / MARKER, terminal)
    if (_read(directory) != terminal
            or not _same_file(identity, _ordinary(directory, directory=True))):
        raise ValueError(_BUSY)
    return terminal


def _selected_output_present(directory):
    # This is only a conservative cleanup hint. The finalizer authenticates the
    # descriptor, immutable seeds, revision, owner and exact child exit again.
    return (os.path.lexists(directory / "inputs/a/selected-configs.conf")
            or os.path.lexists(directory / "selected-config-work"))


def recoverable_config_outputs(root):
    """Bounded read-only hints for a reopened launcher's maintenance worker.

    An exact exit can occur after startup recovery observed a surviving JVM.
    No local Popen callback exists in that window. Only validated journal names
    are returned; the operation-locked finalizer repeats every ownership check.
    This function never reads working values, finalizes, or removes anything.
    """
    parent = _parent(root)
    if parent is None:
        return frozenset()
    entries, overflow = _entries(parent)
    if overflow:
        raise ValueError(_BUSY)
    ready = set()
    for directory in entries:
        try:
            row = _read(directory)
            if _selected_output_present(directory) and _child_exited(row):
                ready.add(row["leaseId"])
            elif row.get("handoff") == CONFIGS_RUNTIME_SUSPENDED_HANDOFF:
                if _child_exited(row):
                    ready.add(row["leaseId"])
            elif (row.get("handoff") == MODS_RUNTIME_SUSPENDED_HANDOFF
                    and row["state"] == "finished"
                    and os.path.lexists(directory / "config-output.json")):
                # A previous finalizer can have committed the disposable marker
                # immediately before its launcher exited. Recover its notice
                # and cleanup through the same normal operation worker.
                ready.add(row["leaseId"])
        except (OSError, ValueError):
            continue
    return frozenset(ready)


def prune(root, profile_id=None, *, on_config_outcome=None):
    """Best-effort recovery under coordinator.operation; ambiguity retains data."""
    _profile(profile_id)
    removed = 0
    try:
        parent = _parent(root)
        if parent is None:
            return 0
        entries, _ = _entries(parent)
    except (OSError, ValueError):
        return 0
    for directory in entries:
        try:
            row = _read(directory)
            if profile_id is not None and row["profile"] != profile_id:
                continue
            selected_outcome = None
            if _selected_output_present(directory) and _child_exited(row):
                from . import execution_selected_config_output
                if not execution_selected_config_output.finalize(directory, row):
                    continue
                if on_config_outcome is not None:
                    try:
                        selected_outcome = execution_selected_config_output.outcome(directory, row)
                    except (OSError, ValueError, KeyError, TypeError):
                        # The durable result is the cleanup authority; a
                        # missing presentation hint must not revoke it.
                        pass
            if row.get("handoff") == CONFIGS_RUNTIME_SUSPENDED_HANDOFF:
                row = _retire_config_output(directory, row)
                if row is None:
                    continue
            if _idle(row):
                if selected_outcome is not None:
                    try:
                        on_config_outcome(selected_outcome)
                    except Exception:
                        pass
                if (on_config_outcome is not None and row["state"] == "finished"
                        and row.get("handoff") == MODS_RUNTIME_SUSPENDED_HANDOFF
                        and os.path.lexists(directory / "config-output.json")):
                    try:
                        from . import execution_config_output
                        on_config_outcome(execution_config_output.outcome(directory, row))
                    except Exception:
                        # A presentation failure cannot revoke the durable
                        # result or make safe cleanup depend on the UI service.
                        pass
                _remove(directory, row)
                removed += 1
        except (OSError, ValueError):
            continue
    return removed


def require_idle(root, profile_id=None):
    """Destructive operations require every relevant launch to be known idle."""
    _profile(profile_id)
    try:
        parent = _parent(root)
        if parent is None:
            return
        entries, overflow = _entries(parent)
        if overflow:
            raise ValueError(_BUSY)
        for directory in entries:
            binding = _binding(directory.name)
            if binding is None:
                raise ValueError(_BUSY)
            if profile_id is not None and binding["profile"] != profile_id:
                continue
            row = _read(directory)
            if not _idle(row):
                raise ValueError(_BUSY)
    except (OSError, ValueError) as error:
        raise ValueError(_BUSY) from error


def active_runs(root):
    """Supplement missing session records with bounded, conservatively held slots.

    The directory name keeps the profile/slot/run reservation recoverable even
    when its journal is corrupt. It never supplies a guessed process identity.
    Unknown names remain untouched and prevent destructive cleanup.
    """
    try:
        parent = _parent(root)
        if parent is None:
            return []
        entries, overflow = _entries(parent)
        if overflow:
            raise ValueError(_BUSY)
    except FileNotFoundError:
        return []
    runs = []
    for directory in entries:
        binding = _binding(directory.name)
        if binding is None:
            continue
        base = {**binding, "stage": "preparing", "session": None,
                "process": None, "ownerLive": False, "processAlive": False}
        try:
            row = _read(directory)
            if _idle(row):
                continue
            bound = row["state"] in {"running", "bound"}
            process_state = _probe(row["process"]) if bound else "unknown"
            base.update({"session": row["session"], "ownerLive": _probe(row["owner"]) != "dead",
                         "process": row["process"], "processAlive": process_state == "alive",
                         "stage": "game" if bound else "preparing"})
            if process_state == "alive" and row["revision"] is not None:
                runtime = row.get("handoff") in (RUNTIME_SUSPENDED_HANDOFF, MODS_RUNTIME_SUSPENDED_HANDOFF,
                                                CONFIGS_RUNTIME_SUSPENDED_HANDOFF)
                scope = "classpath-java" if runtime else "classpath"
                if row.get("handoff") in (MODS_RUNTIME_SUSPENDED_HANDOFF, CONFIGS_RUNTIME_SUSPENDED_HANDOFF):
                    from . import execution_mod_route
                    if execution_mod_route.confirmed(directory):
                        scope = "classpath-java-mods"
                base["execution"] = {"status": "isolated", "scope": scope, **row["revision"]}
                if scope == "classpath-java-mods" and row.get("handoff") == CONFIGS_RUNTIME_SUSPENDED_HANDOFF:
                    from . import execution_config_route
                    if execution_config_route.confirmed(directory):
                        base["execution"]["initialConfig"] = "neoforge-common-v1"
        except (OSError, ValueError):
            pass
        runs.append(base)
    return runs
