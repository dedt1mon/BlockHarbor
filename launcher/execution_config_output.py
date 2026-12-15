"""Reconcile one reviewed writable config only after its exact JVM has exited.

The immutable seed and this descriptor belong to an execution revision. Runtime
writes live outside its immutable inventory. A changed result is saved locally
before an optimistic writeback; only a durable result lets lifecycle retire the
new ownership tag. The caller holds the coordinator's cross-process operation
lock. Neither launcher shutdown nor an unknown process authorizes finalization.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import secrets
from pathlib import Path

from . import game_runs, lifecycle, run_manifest
from .sessions import _replace_record, atomic_json

FORMAT = "BlockHarborExecutionConfigOutput/1"
RESULT_FORMAT = "BlockHarborExecutionConfigResult/1"
DESCRIPTOR = "config-output.json"
SEED = "inputs/q/neoforge-common.toml"
WORKING = "config-work/neoforge-common.toml"
RECEIPT = "config-route.receipt"
RESULT = "result.json"
PROJECTION = "neoforge-common.toml"
ORIGINAL = "original.toml"
CANDIDATE = "config-commit.toml"
MAX_DESCRIPTOR = 8192
MAX_RESULT = 8192
_WINDOWS = os.name == "nt"
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_FIELDS = {"format", "policy", "leaseId", "profile", "runId", "slot", "instance",
           "configParent", "source", "seed", "working"}
_RESULT_FIELDS = {"format", "policy", "leaseId", "descriptorSha256", "seedSha256",
                  "outputSha256", "baselineSha256", "candidateSha256", "state", "reason"}


def _error():
    return ValueError("Не удалось безопасно сохранить настройки завершённого запуска. Его файлы сохранены.")


def _consumer():
    from . import execution_configs
    return execution_configs


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _id(info):
    return [info.st_dev, info.st_ino]


def _identity(value):
    return (isinstance(value, list) and len(value) == 2
            and all(type(item) is int and item >= 0 for item in value))


def _ordinary(path, *, directory=False, missing=False):
    return run_manifest._ordinary(path, directory=directory, missing=missing, private=not directory)


def _directories(path):
    for current in (*reversed(path.parents), path):
        _ordinary(current, directory=True)


def _bytes(path, maximum):
    before = _ordinary(path)
    output = io.BytesIO()
    run_manifest._read_file(path, output=output, maximum=maximum, private=True)
    after = _ordinary(path)
    if run_manifest._stamp(before) != run_manifest._stamp(after):
        raise _error()
    return output.getvalue(), after


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise _error()
        result[key] = value
    return result


def _json(path, maximum):
    raw, _ = _bytes(path, maximum)
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_object), raw
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise _error() from error


def _owner(directory, expected=None):
    from . import execution_lifecycle
    _directories(directory)
    row = execution_lifecycle._read(directory)
    if expected is not None and row != expected:
        raise _error()
    return row


def _instance(directory, row):
    root = directory.parent.parent
    instance = game_runs.folder(root, row["profile"], row["slot"])
    _directories(instance)
    return instance


def _source(instance):
    consumer = _consumer()
    if consumer.CONFIG_PATH != "config/neoforge-common.toml":
        raise _error()
    return instance / consumer.CONFIG_PATH


def _seed(directory, description):
    consumer = _consumer()
    _directories((directory / SEED).parent)
    raw, _ = _bytes(directory / SEED, consumer.MAX_PROJECTED_BYTES)
    if (len(raw) != description["size"] or _sha(raw) != description["sha256"]
            or consumer.project(raw) != raw):
        raise _error()
    return raw


def _read_descriptor(directory, row):
    consumer = _consumer()
    value, raw = _json(directory / DESCRIPTOR, MAX_DESCRIPTOR)
    if (not isinstance(value, dict) or set(value) != _FIELDS
            or value["format"] != FORMAT or value["policy"] != consumer.POLICY
            or any(value[key] != row[key] for key in ("leaseId", "profile", "runId", "slot"))
            or type(value["slot"]) is not int
            or not _identity(value["instance"]) or not _identity(value["configParent"])
            or value["working"] != WORKING):
        raise _error()
    for name, maximum, fields in (("source", consumer.MAX_SOURCE_BYTES, {"size", "sha256", "identity"}),
                                   ("seed", consumer.MAX_PROJECTED_BYTES, {"size", "sha256"})):
        item = value[name]
        if (not isinstance(item, dict) or set(item) != fields
                or type(item["size"]) is not int or not 0 < item["size"] <= maximum
                or not isinstance(item["sha256"], str) or not _HASH.fullmatch(item["sha256"])
                or name == "source" and not _identity(item["identity"])):
            raise _error()
    instance = _instance(directory, row)
    if _id(_ordinary(instance, directory=True)) != value["instance"]:
        raise _error()
    return value, _sha(raw), instance, _seed(directory, value["seed"])


def _current_source(instance, description):
    source = _source(instance)
    parent = _ordinary(source.parent, directory=True, missing=True)
    if parent is None or _id(parent) != description["configParent"]:
        return None, None
    _directories(source.parent)
    info = _ordinary(source, missing=True)
    if info is None:
        return None, None
    return _bytes(source, _consumer().MAX_SOURCE_BYTES)


def _baseline(raw, info, description):
    return (raw is not None and info is not None
            and _id(info) == description["source"]["identity"]
            and len(raw) == description["source"]["size"]
            and _sha(raw) == description["source"]["sha256"])


def _write_new(path, data):
    """Publish complete owned bytes; an existing different file is never replaced."""
    parent_info = _ordinary(path.parent, directory=True)
    existing = _ordinary(path, missing=True)
    if existing is not None:
        current, _ = _bytes(path, len(data))
        if current != data:
            raise _error()
        return
    temporary = path.with_name(path.name + "." + secrets.token_hex(8) + ".tmp")
    own = None
    try:
        with temporary.open("xb") as stream:
            own = os.fstat(stream.fileno())
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if (not os.path.samestat(parent_info, _ordinary(path.parent, directory=True))
                or _ordinary(path, missing=True) is not None
                or not os.path.samestat(own, _ordinary(temporary))):
            raise _error()
        _replace_record(temporary, path)
        current, _ = _bytes(path, len(data))
        if current != data:
            raise _error()
    finally:
        if own is not None:
            try:
                if os.path.samestat(own, _ordinary(temporary)):
                    temporary.unlink()
            except FileNotFoundError:
                pass


def prepare(directory, *, instance, source_bytes, source_info):
    """Bind the already copied canonical seed and create its private writable copy."""
    directory, instance = Path(directory).absolute(), Path(instance).absolute()
    row = _owner(directory)
    if row["state"] != "preparing" or instance != _instance(directory, row):
        raise _error()
    consumer = _consumer()
    if not isinstance(source_bytes, bytes) or not 0 < len(source_bytes) <= consumer.MAX_SOURCE_BYTES:
        raise _error()
    source = _source(instance)
    _directories(source.parent)
    actual, info = _bytes(source, consumer.MAX_SOURCE_BYTES)
    if (actual != source_bytes or run_manifest._stamp(info) != run_manifest._stamp(source_info)
            or source_info.st_nlink != 1):
        raise _error()
    projection = consumer.project(source_bytes)
    description = {"format": FORMAT, "policy": consumer.POLICY,
                   **{key: row[key] for key in ("leaseId", "profile", "runId", "slot")},
                   "instance": _id(_ordinary(instance, directory=True)),
                   "configParent": _id(_ordinary(source.parent, directory=True)),
                   "source": {"size": len(source_bytes), "sha256": _sha(source_bytes), "identity": _id(info)},
                   "seed": {"size": len(projection), "sha256": _sha(projection)}, "working": WORKING}
    if _seed(directory, description["seed"]) != projection:
        raise _error()
    if os.path.lexists(directory / DESCRIPTOR) or os.path.lexists(directory / "config-work"):
        raise _error()
    lifecycle.check()
    (directory / "config-work").mkdir()
    _write_new(directory / WORKING, projection)
    _owner(directory, row)
    atomic_json(directory / DESCRIPTOR, description)
    verify_prepared(directory)
    return directory / WORKING


def verify_prepared(directory, *, expected_sha256=None):
    """Return the descriptor hash after checking its seed, working copy and source."""
    directory = Path(directory).absolute()
    row = _owner(directory)
    description, digest, instance, seed = _read_descriptor(directory, row)
    if expected_sha256 is not None and digest != expected_sha256:
        raise _error()
    _directories((directory / WORKING).parent)
    working, _ = _bytes(directory / WORKING, _consumer().MAX_SOURCE_BYTES)
    raw, info = _current_source(instance, description)
    if working != seed or not _baseline(raw, info, description):
        raise _error()
    _owner(directory, row)
    return digest


def _revision(directory, row, description, digest, seed):
    from . import execution_revision
    value, raw = _json(directory / execution_revision.MANIFEST, execution_revision.MAX_MANIFEST)
    if (not isinstance(value, dict) or value.get("format") != execution_revision.FORMAT
            or row["revision"] is None or _sha(raw) != row["revision"]["revisionId"]):
        raise _error()
    config = value.get("configurationInputs")
    if (not isinstance(config, dict) or config.get("policy") != description["policy"]
            or config.get("outputDescriptorSha256") != digest):
        raise _error()
    rows = value.get("files")
    if not isinstance(rows, list) or len(rows) > execution_revision.MAX_FILES:
        raise _error()
    matches = [item for item in rows if isinstance(item, dict) and item.get("path") == SEED.removeprefix("inputs/")]
    if (len(matches) != 1 or matches[0].get("size") != len(seed)
            or matches[0].get("sha256") != _sha(seed)
            or matches[0].get("sha512") != hashlib.sha512(seed).hexdigest()):
        raise _error()


def _backup_path(instance, row):
    name = "m1h-" + _sha(row["leaseId"].encode("ascii"))[:32]
    return instance / game_runs.BACKUPS / name


def _backup(instance, row):
    result = _backup_path(instance, row)
    for path in (result.parent, result):
        try:
            path.mkdir()
        except FileExistsError:
            pass
        _ordinary(path, directory=True)
    _directories(result)
    return result


def _result(backup, expected):
    if _ordinary(backup / RESULT, missing=True) is None:
        return None
    value, _ = _json(backup / RESULT, MAX_RESULT)
    if (not isinstance(value, dict) or set(value) != _RESULT_FIELDS
            or any(value.get(key) != item for key, item in expected.items())
            or value["state"] not in {"pending", "applied", "conflict"}
            or value["reason"] not in {"replace-pending", "written", "source-changed", "displaced-changed", "unsupported-platform"}
            or value["candidateSha256"] is not None
            and (not isinstance(value["candidateSha256"], str) or not _HASH.fullmatch(value["candidateSha256"]))):
        raise _error()
    if ((value["state"] == "pending") != (value["reason"] == "replace-pending")
            or value["state"] == "applied" and (value["reason"] != "written" or value["candidateSha256"] is None)
            or value["state"] == "conflict" and value["reason"] in {"replace-pending", "written"}):
        raise _error()
    return value


def _complete(backup, record, state, reason):
    value = {**record, "state": state, "reason": reason}
    _ordinary(backup, directory=True)
    atomic_json(backup / RESULT, value)
    if _result(backup, {key: value[key] for key in value if key not in {"state", "reason", "candidateSha256"}}) != value:
        raise _error()
    return True


def _replace_with_backup(source, candidate, backup):
    """Keep the exact file displaced by the native operation, including a race."""
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    replace = kernel.ReplaceFileW
    replace.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
                        wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p]
    replace.restype = wintypes.BOOL
    if not replace(str(source), str(candidate), str(backup), 0, None, None):
        raise ctypes.WinError(ctypes.get_last_error())


def _finish_changed(directory, row, description, digest, instance, seed, projection):
    consumer = _consumer()
    _owner(directory, row)
    if _id(_ordinary(instance, directory=True)) != description["instance"]:
        raise _error()
    backup = _backup(instance, row)
    _write_new(backup / PROJECTION, projection)
    expected = {"format": RESULT_FORMAT, "policy": consumer.POLICY, "leaseId": row["leaseId"],
                "descriptorSha256": digest, "seedSha256": _sha(seed), "outputSha256": _sha(projection),
                "baselineSha256": description["source"]["sha256"]}
    result = _result(backup, expected)
    if result is not None and result["state"] in {"applied", "conflict"}:
        if result["state"] == "applied" or result["reason"] == "displaced-changed":
            displaced, _ = _bytes(backup / ORIGINAL, consumer.MAX_SOURCE_BYTES)
            if result["state"] == "applied" and _sha(displaced) != expected["baselineSha256"]:
                raise _error()
        return True  # A later player edit never causes an already saved result to be applied again.
    raw, info = _current_source(instance, description)
    original = _ordinary(backup / ORIGINAL, missing=True)
    if original is not None:
        # A previous native call may have succeeded before its caller crashed.
        # Never pass this backup name to ReplaceFileW for a second publication.
        if result is None or result["candidateSha256"] is None or raw is None:
            raise _error()
        displaced, _ = _bytes(backup / ORIGINAL, consumer.MAX_SOURCE_BYTES)
        if _sha(raw) == result["candidateSha256"] and _sha(displaced) == expected["baselineSha256"]:
            return _complete(backup, result, "applied", "written")
        return _complete(backup, result, "conflict", "displaced-changed")
    if result is None:
        result = {**expected, "candidateSha256": None, "state": "pending", "reason": "replace-pending"}
    if not _baseline(raw, info, description):
        return _complete(backup, result, "conflict", "source-changed")
    if not _WINDOWS:
        # This consumer ships only for the reviewed Windows route. A portable
        # recovery still saves the result without promising a native atomic CAS.
        return _complete(backup, result, "conflict", "unsupported-platform")
    candidate_bytes = consumer.merge_projection(raw, projection)
    if (not isinstance(candidate_bytes, bytes) or len(candidate_bytes) > consumer.MAX_SOURCE_BYTES
            or consumer.project(candidate_bytes) != projection):
        raise _error()
    candidate_hash = _sha(candidate_bytes)
    if result["candidateSha256"] not in {None, candidate_hash}:
        raise _error()
    result = {**result, "candidateSha256": candidate_hash}
    atomic_json(backup / RESULT, result)
    _write_new(directory / CANDIDATE, candidate_bytes)
    _owner(directory, row)
    if _id(_ordinary(instance, directory=True)) != description["instance"]:
        raise _error()
    current, current_info = _current_source(instance, description)
    if not _baseline(current, current_info, description):
        return _complete(backup, result, "conflict", "source-changed")
    _directories(backup)
    if _ordinary(backup / ORIGINAL, missing=True) is not None:
        raise _error()
    lifecycle.check()
    _replace_with_backup(_source(instance), directory / CANDIDATE, backup / ORIGINAL)
    # Re-enter the same recovery path. It verifies the actual displaced source,
    # rather than assuming that the pre-call comparison was a filesystem CAS.
    return _finish_changed(directory, row, description, digest, instance, seed, projection)


def _route_confirmed(directory):
    from . import execution_config_route
    return execution_config_route.confirmed(directory)


def outcome(directory, row):
    """Return only an identifier and a bounded durable result for the UI notice."""
    directory = Path(directory).absolute()
    _owner(directory, row)
    description, digest, instance, seed = _read_descriptor(directory, row)
    _revision(directory, row, description, digest, seed)
    _directories((directory / WORKING).parent)
    working, _ = _bytes(directory / WORKING, _consumer().MAX_SOURCE_BYTES)
    projection = _consumer().project(working)
    status = "unchanged"
    if projection != seed:
        backup = _backup_path(instance, row)
        _directories(backup)
        retained, _ = _bytes(backup / PROJECTION, _consumer().MAX_PROJECTED_BYTES)
        expected = {"format": RESULT_FORMAT, "policy": _consumer().POLICY, "leaseId": row["leaseId"],
                    "descriptorSha256": digest, "seedSha256": _sha(seed), "outputSha256": _sha(projection),
                    "baselineSha256": description["source"]["sha256"]}
        result = _result(backup, expected)
        if retained != projection or result is None or result["state"] not in {"applied", "conflict"}:
            raise _error()
        status = result["state"]
    _owner(directory, row)
    return {"profile": row["profile"], "status": status}


def finalize(directory, row):
    """Save a known exited child's result; ambiguity retains its ownership lease."""
    from . import execution_lifecycle
    directory = Path(directory).absolute()
    try:
        _owner(directory, row)
        if (row.get("handoff") != execution_lifecycle.CONFIGS_RUNTIME_SUSPENDED_HANDOFF
                or not execution_lifecycle._child_exited(row)):
            return False
        description, digest, instance, seed = _read_descriptor(directory, row)
        _revision(directory, row, description, digest, seed)
        _directories((directory / WORKING).parent)
        working, _ = _bytes(directory / WORKING, _consumer().MAX_SOURCE_BYTES)
        projection = _consumer().project(working)
        if projection == seed:
            _owner(directory, row)
            return True
        if not _route_confirmed(directory):
            return False
        result = _finish_changed(directory, row, description, digest, instance, seed, projection)
        _owner(directory, row)
        return result
    except (OSError, ValueError):
        return False
