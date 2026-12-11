"""Validate the bounded private catalog written by the pinned world observer.

Only fixed, hash-addressed children of an already authenticated execution
revision are read. The catalog contains no world directory/name and is never
returned to the UI. All included bytes are checked before accepting a new
catalog. The producer retains native read guards for its immutable files on
the supported Windows recipe; other platforms recheck file identities too.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re

from . import execution_mods, execution_revision as revisions
from . import execution_world_route as route, run_composition, run_manifest


FORMAT = "BlockHarborEffectiveResources/1"
POLICY = run_composition.COMPONENT_POLICIES["worldResources"]
MAX_PROVIDERS = 256
MAX_RESOURCES = 32768
MAX_STACKS = 131072
MAX_BLOBS = 65536
MAX_BLOB = 8 * 1024**2
MAX_BYTES = 256 * 1024**2
MAX_CATALOG = 16 * 1024**2
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_KEY = re.compile(r"[a-z0-9_.-]+:[a-z0-9/._-]+\Z")
_FIELDS = {"status", "digest", "resourceCount", "stackCount", "providerCount", "unknownProviders"}
_KINDS = {"vanilla", "retained-archive", "retained-global", "copied-zip", "copied-directory", "empty", "unknown"}


def unavailable():
    return {"status": "unavailable", "digest": None, "resourceCount": None,
            "stackCount": None, "providerCount": None, "unknownProviders": None}


def _number(value, maximum):
    return type(value) is int and 0 <= value <= maximum


def signature(value):
    """Invalid optional evidence degrades only this new resource component."""
    if not isinstance(value, dict) or set(value) != _FIELDS:
        return ("invalid",)
    if value == unavailable():
        return ("unavailable",)
    if (not isinstance(value.get("status"), str) or value["status"] not in {"observed", "partial"}
            or not isinstance(value.get("digest"), str) or not _HASH.fullmatch(value["digest"])
            or not _number(value.get("resourceCount"), MAX_RESOURCES)
            or not _number(value.get("stackCount"), MAX_STACKS)
            or not _number(value.get("providerCount"), MAX_PROVIDERS)
            or not _number(value.get("unknownProviders"), value.get("providerCount", -1))
            or value["stackCount"] < value["resourceCount"]
            or (value["status"] == "observed") != (value["unknownProviders"] == 0)
            or value["status"] == "partial" and (value["resourceCount"] or value["stackCount"])):
        return ("invalid",)
    return tuple(value[key] for key in ("status", "digest", "resourceCount", "stackCount", "providerCount", "unknownProviders"))


def _fingerprint(path):
    before = run_manifest._ordinary(path, private=True)
    result = execution_mods._source_stamp(path, before)
    if run_manifest._stamp(before) != run_manifest._stamp(run_manifest._ordinary(path, private=True)):
        raise route._error()
    return result


def _resource(value, providers, blobs):
    if (not isinstance(value, dict) or set(value) != {"provider", "sha256", "size"}
            or not _number(value.get("provider"), len(providers) - 1)
            or providers[value["provider"]]["kind"] == "unknown"
            or not isinstance(value.get("sha256"), str) or not _HASH.fullmatch(value["sha256"])
            or not _number(value.get("size"), MAX_BLOB)):
        raise route._error()
    digest, size = value["sha256"], value["size"]
    previous = blobs.setdefault(digest, size)
    if previous != size or len(blobs) > MAX_BLOBS:
        raise route._error()


def validate(value, expected):
    """Strict schema/limits plus an exact inventory of referenced CAS blobs."""
    sig = signature(expected)
    if (sig[0] not in {"observed", "partial"}
            or not isinstance(value, dict) or set(value) != {"format", "policy", "providers", "resources"}
            or value.get("format") != FORMAT or value.get("policy") != POLICY
            or not isinstance(value.get("providers"), list) or not isinstance(value.get("resources"), list)
            or len(value["providers"]) != expected["providerCount"]
            or len(value["resources"]) != expected["resourceCount"]):
        raise route._error()
    providers, unknown = value["providers"], 0
    for row in providers:
        if (not isinstance(row, dict) or set(row) != {"kind", "digest"}
                or not isinstance(row["kind"], str) or row["kind"] not in _KINDS
                or (row["digest"] is not None if row["kind"] == "unknown"
                    else not isinstance(row["digest"], str) or not _HASH.fullmatch(row["digest"]))):
            raise route._error()
        unknown += row["kind"] == "unknown"
    if unknown != expected["unknownProviders"]:
        raise route._error()
    blobs, previous, stacks = {}, None, 0
    for row in value["resources"]:
        if (not isinstance(row, dict) or set(row) != {"key", "stack", "winner"}
                or not isinstance(row["key"], str) or not 1 <= len(row["key"]) <= 2048
                or not _KEY.fullmatch(row["key"]) or previous is not None and row["key"] <= previous
                or not isinstance(row["stack"], list) or not 1 <= len(row["stack"]) <= MAX_STACKS):
            raise route._error()
        previous = row["key"]
        stacks += len(row["stack"])
        if stacks > MAX_STACKS:
            raise route._error()
        for item in row["stack"]:
            _resource(item, providers, blobs)
        _resource(row["winner"], providers, blobs)
    if stacks != expected["stackCount"] or sum(blobs.values()) > MAX_BYTES:
        raise route._error()
    return blobs


@dataclass(frozen=True)
class Catalog:
    signature: tuple
    files: tuple
    parents: tuple

    def check(self):
        route._check_parents(self.parents)
        # Native producer guards deny overwrite/delete for all retained blobs.
        # The catalog identity and all parents are still checked on every poll.
        # On fixture platforms without that OS guarantee, check all members.
        selected = self.files[:1] if os.name == "nt" else self.files
        if any(_fingerprint(path) != stamp for path, stamp in selected):
            raise route._error()


def read(directory, expected, budget, cached=None):
    sig = signature(expected)
    if sig[0] not in {"observed", "partial"}:
        raise route._error()
    if isinstance(cached, Catalog) and cached.signature == sig:
        cached.check()
        return cached
    directory = Path(directory)
    path = directory / "resources" / "catalogs" / (expected["digest"] + ".json")
    before = _fingerprint(path)
    raw, hashes = route._bytes(path, MAX_CATALOG, budget=budget)
    if hashes["sha256"] != expected["digest"] or _fingerprint(path) != before:
        raise route._error()
    value = revisions._json(raw)
    if revisions._canonical(value) + b"\n" != raw:
        raise route._error()
    blobs = validate(value, expected)
    files, parents = [(path, before)], dict(route._parents(path))
    for digest, size in sorted(blobs.items()):
        blob = directory / "resources" / "blobs" / digest
        stamp = _fingerprint(blob)
        info = run_manifest._ordinary(blob, private=True)
        if info.st_size != size:
            raise route._error()
        _, actual = route._bytes(blob, size, budget=budget)
        if actual["sha256"] != digest or _fingerprint(blob) != stamp:
            raise route._error()
        files.append((blob, stamp))
        parents.update(route._parents(blob))
    result = Catalog(sig, tuple(files), tuple(parents.items()))
    result.check()
    return result


def project(expected, *, revision_id, snapshot_id, world_session_id, generation):
    """Return a bound public hash and a separate private content fingerprint."""
    if (signature(expected)[0] not in {"observed", "partial"}
            or type(generation) is not int or not 1 <= generation <= run_composition.MAX_SEQUENCE):
        raise route._error()
    identity = {"format": "BlockHarborAppliedEffectiveResources/1", "policy": POLICY,
                "revisionId": revision_id, "snapshotId": snapshot_id,
                "worldSessionId": world_session_id, "generation": generation,
                "catalogDigest": expected["digest"]}
    result = {**expected, "digest": hashlib.sha256(revisions._canonical(identity)).hexdigest()}
    count, unknown = expected["providerCount"], expected["unknownProviders"]
    evidence = run_composition.Evidence(POLICY, expected["status"], generation, expected["digest"],
                                       count, count - unknown, unknown)
    evidence.validate("worldResources")
    return result, evidence
