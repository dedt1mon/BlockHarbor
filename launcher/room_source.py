"""Read-only local authority for an explicitly granted pregame offer.

A source is one current run, snapshot, world and composition version. It is not
a network grant. Its private binding must never become a portable fingerprint or
be sent to a peer. The exchange service separately chooses the recipient and
the exact objects the owner permits it to serve.
"""

from __future__ import annotations

import copy
from pathlib import Path
import re
import threading

from . import lifecycle, run_composition, run_manifest, run_world_observation


_ID = re.compile(r"[a-f0-9]{32}\Z")
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_COMPONENT_STATES = frozenset({"observed", "partial", "unavailable"})


def _unavailable():
    return ValueError("Мир или состав выбранного запуска изменился либо больше не подтверждён. Обнови список и разрешение передачи.")


def _text_id(value, pattern):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


class LocalRoomSource:
    """An in-memory, terminally revocable local observation; not a serializable grant."""

    def __init__(self, resolver, run_id, snapshot_id, manifest, binding, composition):
        self._resolver = resolver
        self._run_id = run_id
        self.snapshot_id = snapshot_id
        self._manifest = copy.deepcopy(manifest)
        self._binding = binding
        self._composition = copy.deepcopy(composition)
        self._lock = threading.RLock()
        self._revoked = False

    @property
    def manifest(self):
        return copy.deepcopy(self._manifest)

    @property
    def composition(self):
        return copy.deepcopy(self._composition)

    @property
    def binding(self):
        return self._binding

    def check(self):
        """Re-read live authority. A lost proof cannot revive this source object."""
        with self._lock:
            if self._revoked:
                raise _unavailable()
            try:
                manifest, binding, composition = self._resolver._read(self._run_id, self.snapshot_id)
                if (manifest != self._manifest or binding != self._binding
                        or composition != self._composition):
                    raise _unavailable()
            except lifecycle.OperationCancelled:
                raise
            except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError):
                self._revoked = True
                raise _unavailable() from None


class LocalRoomSources:
    """Resolve only local, live M1 authority using the complete coordinator inventory.

    Neither a browser manifest nor a received target is accepted here. Reads use
    the existing snapshot and world services, including their process birth,
    producer, revision, freshness and retained-input checks. No directory is
    copied and no file or current fingerprint is exported by this resolver.
    """

    def __init__(self, store, snapshots, worlds, active_runs):
        self.store = store
        self.snapshots = snapshots
        self.worlds = worlds
        self.active_runs = active_runs
        self._lock = threading.RLock()

    def _inventory(self):
        root = Path(self.store.root).absolute()
        if (self.snapshots is None or self.worlds is None
                or Path(self.snapshots.root).absolute() != root
                or Path(self.worlds.root).absolute() != root):
            raise _unavailable()
        runs = self.active_runs()
        if not isinstance(runs, (list, tuple)) or len(runs) > run_world_observation.MAX_RUNS:
            raise _unavailable()
        # A concurrent coordinator update must not mutate our first read in
        # place. Do not select only the requested run before calling state():
        # that would erase freshness/revocation history of the other worlds.
        return copy.deepcopy(runs)

    def _observation(self, runs, run_id, snapshot_id):
        matching = [row for row in runs if isinstance(row, dict) and row.get("runId") == run_id]
        if len(matching) != 1:
            raise _unavailable()
        run = run_world_observation._run(matching[0])
        row = self.worlds.source_for_room(runs, run_id, snapshot_id)
        if not isinstance(row, dict) or row.get("runId") != run_id:
            raise _unavailable()
        if (row.get("state") != "open" or row.get("snapshotId") != snapshot_id
                or row.get("profileId") != run["profile"] or type(row.get("slot")) is not int
                or row["slot"] != run["slot"] or not _text_id(row.get("worldSessionId"), _ID)):
            raise _unavailable()
        composition = row.get("composition")
        if (not isinstance(composition, dict) or composition.get("format") != run_composition.FORMAT
                or composition.get("policy") != run_composition.POLICY
                or composition.get("status") not in {"complete", "partial"}
                or composition.get("shareable") is not False
                or composition.get("compatibility") != "unconfirmed"
                or not _text_id(composition.get("revisionId"), _HASH)
                or not _text_id(composition.get("digest"), _HASH)):
            raise _unavailable()
        for key in ("runId", "profileId", "slot", "snapshotId", "worldSessionId"):
            if composition.get(key) != row.get(key):
                raise _unavailable()
        if type(composition.get("slot")) is not int:
            raise _unavailable()
        sequence = composition.get("sequence")
        if type(sequence) is not int or not 1 <= sequence <= run_composition.MAX_SEQUENCE:
            raise _unavailable()
        components = composition.get("components")
        if not isinstance(components, dict) or set(components) != set(run_composition.COMPONENTS):
            raise _unavailable()
        for name, value in components.items():
            allowed = _COMPONENT_STATES | ({"not-required"} if name == "scripts" else set())
            if not isinstance(value, str) or value not in allowed:
                raise _unavailable()
        partial = any(value in {"partial", "unavailable"} for value in components.values())
        if (composition["status"] == "partial") != partial:
            raise _unavailable()
        # This existing M1 digest binds ONE local process/world/version. It is
        # used only to revoke this local authority after a change, never as
        # cross-machine content equality or as a wire identifier.
        binding = (run["runId"], run["profile"], run["slot"], run["session"],
                   run["process"]["pid"], run["process"]["birth"], snapshot_id,
                   row["worldSessionId"], composition["revisionId"], composition["digest"])
        summary = {"status": composition["status"], "components": dict(components)}
        return binding, summary

    def _read(self, run_id, snapshot_id):
        if not _text_id(run_id, _ID) or not _text_id(snapshot_id, _HASH):
            raise _unavailable()
        with self._lock:
            lifecycle.check()
            first_runs = self._inventory()
            manifest = run_manifest.validate_manifest(
                self.snapshots.resolve_for_copy(run_id, snapshot_id, first_runs))
            if run_manifest.manifest_id(manifest) != snapshot_id:
                raise _unavailable()
            binding, composition = self._observation(first_runs, run_id, snapshot_id)
            lifecycle.check()
            second_runs = self._inventory()
            second_manifest = run_manifest.validate_manifest(
                self.snapshots.resolve_for_copy(run_id, snapshot_id, second_runs))
            second_binding, second_composition = self._observation(second_runs, run_id, snapshot_id)
            if (second_manifest != manifest or second_binding != binding
                    or second_composition != composition):
                raise _unavailable()
            lifecycle.check()
            return manifest, binding, composition

    def resolve(self, run_id, snapshot_id):
        try:
            manifest, binding, composition = self._read(run_id, snapshot_id)
            return LocalRoomSource(self, run_id, snapshot_id, manifest, binding, composition)
        except lifecycle.OperationCancelled:
            raise
        except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError):
            raise _unavailable() from None
