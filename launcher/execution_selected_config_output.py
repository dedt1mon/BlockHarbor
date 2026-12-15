"""Preserve bounded selected FML working results after the exact JVM exits.

This recovery never writes a player's original config. A durable private result
keeps changed bytes with their immutable seed identity even when acceptance was
unsupported or the game failed. Consumer coverage and recovery are independent.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from . import execution_config_output as common
from . import execution_selected_config_route as route
from . import game_runs
from .sessions import atomic_json

FORMAT = "BlockHarborSelectedConfigResult/1"
BACKUP_PREFIX = "m1q-config-"
RESULT = "result.json"
MAX_RESULT = 128 * 1024


def _description(directory, row):
    from . import execution_revision
    common._owner(directory, row)
    revision, raw = common._json(directory / execution_revision.MANIFEST, execution_revision.MAX_MANIFEST)
    if (row.get("revision") is None or common._sha(raw) != row["revision"]["revisionId"]
            or revision.get("format") != execution_revision.FORMAT):
        raise common._error()
    info = route.validate_info(revision["selectedConfigurationInputs"])
    if any(info[k] != row[v] for k, v in (("runId", "runId"), ("profileId", "profile"), ("slot", "slot"))):
        raise common._error()
    instance = common._instance(directory, row)
    if common._id(common._ordinary(instance, directory=True)) != info["instanceIdentity"]:
        raise common._error()
    raw, _ = common._bytes(directory / "inputs" / route.CONFIG, route.MAX_CONFIG)
    if common._sha(raw) != info["descriptorSha256"] or route.descriptor(directory, info, instance) != raw:
        raise common._error()
    inventory = {r["path"]: r for r in revision["files"]}
    if inventory.get(route.CONFIG, {}).get("sha256") != info["descriptorSha256"]:
        raise common._error()
    changed = []
    total = 0
    common._directories(directory / route.WORK)
    for entry in info["entries"]:
        source = inventory.get(entry["seed"], {})
        if (source.get("kind") != "selected-config-seed" or source.get("sourcePath") != entry["path"]
                or source.get("sha256") != entry["sha256"] or source.get("size") != entry["size"]):
            raise common._error()
        seed, _ = common._bytes(directory / "inputs" / entry["seed"], route.MAX_FILE)
        if len(seed) != entry["size"] or common._sha(seed) != entry["sha256"]:
            raise common._error()
        output, _ = common._bytes(directory / entry["working"], route.MAX_FILE)
        total += len(output)
        if total > route.MAX_TOTAL:
            raise common._error()
        if output != seed:
            changed.append((entry, output))
    common._owner(directory, row)
    return info, instance, changed


def _backup_path(instance, row):
    return instance / game_runs.BACKUPS / (BACKUP_PREFIX + hashlib.sha256(row["leaseId"].encode("ascii")).hexdigest()[:32])


def _expected(info, row, changed):
    return {"format": FORMAT, "policy": route.POLICY, "leaseId": row["leaseId"],
            "runId": row["runId"], "profileId": row["profile"], "slot": row["slot"],
            "snapshotId": info["snapshotId"], "descriptorSha256": info["descriptorSha256"],
            "state": "retained", "files": [
                {"index": entry["index"], "selectedPath": entry["path"], "seedSha256": entry["sha256"],
                 "path": f"{entry['index']:04d}.toml", "size": len(data), "sha256": common._sha(data)}
                for entry, data in changed]}


def _verified_result(backup, expected, changed):
    common._directories(backup)
    value, _ = common._json(backup / RESULT, MAX_RESULT)
    if value != expected:
        raise common._error()
    for record, (_, data) in zip(expected["files"], changed):
        saved, _ = common._bytes(backup / record["path"], route.MAX_FILE)
        if saved != data:
            raise common._error()


def finalize(directory, row):
    """Return true only when cleanup may remove these working files safely."""
    from . import execution_lifecycle
    directory = Path(directory).absolute()
    try:
        common._owner(directory, row)
        if not execution_lifecycle._child_exited(row):
            return False
        info, instance, changed = _description(directory, row)
        if not changed:
            return True
        backup = _backup_path(instance, row)
        for path in (backup.parent, backup):
            try:
                path.mkdir()
            except FileExistsError:
                pass
            common._ordinary(path, directory=True)
        common._directories(backup)
        expected = _expected(info, row, changed)
        for record, (_, data) in zip(expected["files"], changed):
            common._write_new(backup / record["path"], data)
        if common._ordinary(backup / RESULT, missing=True) is None:
            atomic_json(backup / RESULT, expected)
        _verified_result(backup, expected, changed)
        # A concurrent alteration after the durable copy must not retire a
        # different working result or an ownership tag that changed underneath.
        later = _description(directory, row)
        if later != (info, instance, changed):
            raise common._error()
        return True
    except (OSError, ValueError, KeyError, TypeError):
        return False


def outcome(directory, row):
    """Bounded notice; filenames and selected values stay in the private result."""
    directory = Path(directory).absolute()
    info, instance, changed = _description(directory, row)
    if changed:
        _verified_result(_backup_path(instance, row), _expected(info, row, changed), changed)
    return {"profile": row["profile"], "status": "retained" if changed else "unchanged",
            "kind": "selected-config", "count": len(changed)}
