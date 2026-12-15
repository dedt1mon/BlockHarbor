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


FORMAT = "BlockHarborEffectiveResources/2"
LEGACY_FORMAT = "BlockHarborEffectiveResources/1"
POLICY = run_composition.COMPONENT_POLICIES["worldResources"]
MAX_PROVIDERS = 256
MAX_RESOURCES = 32768
MAX_STACKS = 131072
MAX_BLOBS = 65536
MAX_BLOB = 8 * 1024**2
MAX_CONTAINER = MAX_BLOB
MAX_BYTES = 256 * 1024**2
MAX_CATALOG = 16 * 1024**2
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_KEY = re.compile(r"[a-z0-9_.-]+:[a-z0-9/._-]+\Z")
_FIELDS = {"status", "digest", "resourceCount", "stackCount", "providerCount", "unknownProviders"}
_KINDS = {"vanilla", "retained-archive", "retained-global", "copied-zip", "copied-directory", "empty", "unknown",
          "captured-kubejs", "verified-kubejs"}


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


def _storage(value, blobs):
    """Bound every logical blob to an immutable hash-addressed byte carrier.

    Different logical segmentation may reuse the same carrier bytes. Each
    referenced slice is independently hashed, and both physical and logical
    byte totals are bounded. Gaps can contain older resources from this same
    private lease; carriers are never permission to share those extra bytes.
    """
    if (not isinstance(value.get("containers"), list) or not isinstance(value.get("blobs"), list)
            or len(value["containers"]) > MAX_BLOBS or len(value["blobs"]) != len(blobs)):
        raise route._error()
    containers, previous = {}, None
    for row in value["containers"]:
        if (not isinstance(row, dict) or set(row) != {"sha256", "size"}
                or not isinstance(row["sha256"], str) or not _HASH.fullmatch(row["sha256"])
                or previous is not None and row["sha256"] <= previous
                or not _number(row["size"], MAX_CONTAINER)):
            raise route._error()
        previous = row["sha256"]
        containers[previous] = row["size"]
    if sum(containers.values()) > MAX_BYTES:
        raise route._error()
    locations, used, previous = {}, set(), None
    for row in value["blobs"]:
        if (not isinstance(row, dict) or set(row) != {"sha256", "size", "containerSha256", "offset"}
                or not isinstance(row["sha256"], str) or not _HASH.fullmatch(row["sha256"])
                or previous is not None and row["sha256"] <= previous
                or not _number(row["size"], MAX_BLOB) or blobs.get(row["sha256"]) != row["size"]
                or not isinstance(row["containerSha256"], str) or not _HASH.fullmatch(row["containerSha256"])
                or row["containerSha256"] not in containers or not _number(row["offset"], MAX_CONTAINER)
                or row["offset"] + row["size"] > containers[row["containerSha256"]]):
            raise route._error()
        previous = row["sha256"]
        locations[previous] = (row["containerSha256"], row["offset"], row["size"])
        used.add(row["containerSha256"])
    if set(locations) != set(blobs) or used != set(containers):
        raise route._error()
    return containers, locations


def _validate(value, expected):
    """Strict content and physical storage inventories, with finite limits."""
    sig = signature(expected)
    fields = {"format", "policy", "providers", "resources"}
    if isinstance(value, dict) and value.get("format") == FORMAT:
        fields |= {"containers", "blobs"}
    if (sig[0] not in {"observed", "partial"}
            or not isinstance(value, dict) or set(value) != fields
            or value.get("format") not in (FORMAT, LEGACY_FORMAT) or value.get("policy") != POLICY
            or not isinstance(value.get("providers"), list) or not isinstance(value.get("resources"), list)
            or len(value["providers"]) != expected["providerCount"]
            or len(value["resources"]) != expected["resourceCount"]):
        raise route._error()
    providers, unknown = value["providers"], 0
    for row in providers:
        if (not isinstance(row, dict) or set(row) != {"kind", "digest"}
                or not isinstance(row["kind"], str) or row["kind"] not in _KINDS
                or row["kind"] in {"captured-kubejs", "verified-kubejs"} and value["format"] != FORMAT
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
    return blobs, _storage(value, blobs) if value["format"] == FORMAT else None


def validate(value, expected):
    """Return the exact logical blob inventory after validating all storage."""
    return _validate(value, expected)[0]


@dataclass(frozen=True)
class Catalog:
    signature: tuple
    files: tuple
    parents: tuple
    # Private content identity, populated only after every physical carrier and
    # logical slice has passed the existing read/byte/ownership checks below.
    content_digest: str | None = None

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
    blobs, storage = _validate(value, expected)
    files, parents = [(path, before)], dict(route._parents(path))
    if storage is None:
        members = [(directory / "resources" / "blobs" / digest, digest, size, None)
                   for digest, size in sorted(blobs.items())]
    else:
        containers, locations = storage
        grouped = {digest: [] for digest in containers}
        for digest, (container, offset, size) in locations.items():
            grouped[container].append((digest, offset, size))
        members = [(directory / "resources" / "containers" / (digest + ".bin"), digest, size, grouped[digest])
                   for digest, size in containers.items()]
    for member, digest, size, slices in members:
        stamp = _fingerprint(member)
        info = run_manifest._ordinary(member, private=True)
        if info.st_size != size:
            raise route._error()
        data, actual = route._bytes(member, size, budget=budget)
        if actual["sha256"] != digest or _fingerprint(member) != stamp:
            raise route._error()
        if slices is not None:
            view = memoryview(data)
            for logical, offset, length in slices:
                if hashlib.sha256(view[offset:offset + length]).hexdigest() != logical:
                    raise route._error()
        files.append((member, stamp))
        parents.update(route._parents(member))
    # Physical container boundaries/offsets are storage details. Provider
    # order, kinds/digests, all stacks and winners remain part of comparison;
    # in particular a verified KubeJS control is never flattened to file bytes.
    content_digest = (hashlib.sha256(revisions._canonical({
        "format": "BlockHarborEffectiveResourceContent/1", "policy": POLICY,
        "providers": value["providers"], "resources": value["resources"],
    })).hexdigest() if sig[0] == "observed" else None)
    result = Catalog(sig, tuple(files), tuple(parents.items()), content_digest)
    result.check()
    return result


def project(expected, *, revision_id, snapshot_id, world_session_id, generation):
    """Return a bound public hash and a separate private catalog fingerprint."""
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
