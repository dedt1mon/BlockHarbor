"""One versioned description of already authenticated local run evidence.

This module performs no file access and accepts no frontend manifest. The
world service authenticates each producer and its live process first, then
joins a consistent version vector here. Content fingerprints stay private;
the public digest binds this particular observation, not cross-run equality.
Existing immutable RunManifest/1 coverage and all transfer permissions remain
unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re


FORMAT = "BlockHarborRunComposition/1"
POLICY = "minecraft-1.21.1-neoforge-21.1.267-local-v1"
MAX_SEQUENCE = 2**53 - 1
MAX_COUNT = 131072
COMPONENTS = ("execution", "sharedConfigs", "scripts", "serverConfig", "worldResources")
COMPONENT_POLICIES = {
    "execution": "neoforge-independent-inputs-v1",
    "sharedConfigs": "fml-selected-ordinary-v1",
    "scripts": "kubejs-selected-scripts-v1",
    "serverConfig": "neoforge-server-five-values-v1",
    "worldResources": "minecraft-1.21.1-neoforge-21.1.267-server-data-v1",
}
_ID = re.compile(r"[a-f0-9]{32}\Z")
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_BIRTH = re.compile(r"[0-9]{1,32}\Z")
_STATES = frozenset({"observed", "partial", "not-required", "unavailable"})
_REASONS = {
    "execution": "execution-unconfirmed",
    "sharedConfigs": "configs-unconfirmed",
    "scripts": "scripts-unconfirmed",
    "serverConfig": "server-config-unconfirmed",
    "worldResources": "resources-unconfirmed",
}


def _hex(value, expression):
    return isinstance(value, str) and expression.fullmatch(value) is not None


def _number(value, maximum=MAX_SEQUENCE, *, zero=False):
    return type(value) is int and (0 if zero else 1) <= value <= maximum


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("ascii")


@dataclass(frozen=True)
class Evidence:
    """Normalized result of a producer validator, never producer JSON itself.

    A not-required result still needs an authenticated inventory fingerprint
    and generation. An absent producer must use unavailable, even when no
    files were selected in the editor.
    """

    policy: str
    status: str
    generation: int | None = None
    digest: str | None = None
    required_count: int | None = None
    observed_count: int | None = None
    unknown_count: int | None = None

    def validate(self, component):
        if (component not in COMPONENT_POLICIES or self.policy != COMPONENT_POLICIES[component]
                or not isinstance(self.status, str) or self.status not in _STATES):
            raise ValueError("Unsupported composition evidence.")
        counts = (self.required_count, self.observed_count, self.unknown_count)
        if self.status == "unavailable":
            if self.generation is not None or self.digest is not None or any(x is not None for x in counts):
                raise ValueError("Unavailable evidence contains a claim.")
            return self
        if (not _hex(self.digest, _HASH)
                or any(not _number(x, MAX_COUNT, zero=True) for x in counts)
                or self.observed_count > self.required_count
                or self.unknown_count > self.required_count):
            raise ValueError("Incomplete composition evidence.")
        if component == "execution":
            if self.status != "observed" or self.generation is not None:
                raise ValueError("Immutable execution evidence has no generation.")
        elif not _number(self.generation):
            raise ValueError("Missing producer generation.")
        if self.status == "not-required":
            if component != "scripts" or counts != (0, 0, 0):
                raise ValueError("This component cannot be omitted.")
        elif self.status == "observed":
            if self.observed_count != self.required_count or self.unknown_count:
                raise ValueError("Partial evidence cannot be called complete.")
        elif self.observed_count == self.required_count and not self.unknown_count:
            raise ValueError("Partial evidence needs an explicit gap.")
        return self

    def private(self):
        return {"policy": self.policy, "status": self.status, "generation": self.generation,
                "digest": self.digest, "requiredCount": self.required_count,
                "observedCount": self.observed_count, "unknownCount": self.unknown_count}


def unavailable_evidence(component):
    return Evidence(COMPONENT_POLICIES[component], "unavailable")


@dataclass(frozen=True)
class Binding:
    """The process/world identity verified on both sides of receipt reads."""

    run_id: str
    profile_id: str
    slot: int
    snapshot_id: str
    revision_id: str
    world_session_id: str
    sequence: int
    pid: int
    birth: str

    def validate(self):
        if (any(not _hex(value, _ID) for value in (self.run_id, self.profile_id, self.world_session_id))
                or any(not _hex(value, _HASH) for value in (self.snapshot_id, self.revision_id))
                or not _number(self.slot, 127, zero=True) or not _number(self.sequence)
                or not _number(self.pid, 2**32 - 1)
                or not isinstance(self.birth, str) or not _BIRTH.fullmatch(self.birth)):
            raise ValueError("Unverified composition binding.")
        return self

    def public(self):
        return {"runId": self.run_id, "profileId": self.profile_id, "slot": self.slot,
                "snapshotId": self.snapshot_id, "revisionId": self.revision_id,
                "worldSessionId": self.world_session_id, "sequence": self.sequence}


def unavailable():
    """No old positive identity survives an unavailable world/process lease."""
    return {"format": FORMAT, "policy": POLICY, "status": "unavailable",
            "runId": None, "profileId": None, "slot": None, "snapshotId": None,
            "revisionId": None, "worldSessionId": None, "sequence": None,
            "digest": None, "components": {name: "unavailable" for name in COMPONENTS},
            "generations": {name: None for name in COMPONENTS if name != "execution"},
            "reasons": ["world-unavailable"], "shareable": False, "compatibility": "unconfirmed"}


def assemble(binding, evidence):
    """Join one already checked version vector; unknown inputs remain partial.

    Generation numbers belong to their own consumers and need not be equal.
    A missing component is unavailable. Unknown keys/types fail closed rather
    than allowing a producer to invent a new completeness policy.
    """
    if not isinstance(binding, Binding):
        return unavailable()
    binding.validate()
    if not isinstance(evidence, dict) or set(evidence) - set(COMPONENTS):
        raise ValueError("Unsupported composition components.")
    components = {}
    for name in COMPONENTS:
        value = evidence.get(name, unavailable_evidence(name))
        if not isinstance(value, Evidence):
            raise ValueError("Composition requires validated evidence.")
        components[name] = value.validate(name)
    reasons = [_REASONS[name] if value.status == "unavailable" else name + "-partial"
               for name, value in components.items() if value.status in {"unavailable", "partial"}]
    identity = binding.public()
    # The hash binds state to this private child identity and a version vector.
    # Heartbeat sequence is a freshness marker, not a content generation, and
    # deliberately does not change an otherwise identical composition digest.
    private = {"format": FORMAT, "policy": POLICY,
               **{key: value for key, value in identity.items() if key != "sequence"},
               "process": {"pid": binding.pid, "birth": binding.birth},
               "components": {key: value.private() for key, value in components.items()}}
    return {"format": FORMAT, "policy": POLICY, "status": "partial" if reasons else "complete",
            **identity, "digest": hashlib.sha256(_canonical(private)).hexdigest(),
            "components": {key: value.status for key, value in components.items()},
            "generations": {key: value.generation for key, value in components.items() if key != "execution"},
            "reasons": sorted(reasons), "shareable": False, "compatibility": "unconfirmed"}


def semantic_match(left, right, component):
    """Private comparison only, after independently validating both live leases.

    Public observation hashes must never serve as M2 content fingerprints.
    This helper grants neither copy permission nor connection compatibility.
    """
    if component not in COMPONENT_POLICIES or not isinstance(left, Evidence) or not isinstance(right, Evidence):
        return None
    try:
        left.validate(component)
        right.validate(component)
    except ValueError:
        return None
    if left.status not in {"observed", "not-required"} or right.status != left.status:
        return None
    return left.digest == right.digest
