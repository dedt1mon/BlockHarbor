"""Bounded, one-time M1 diagnostics from the authenticated world service.

This module never reads a producer receipt or accepts frontend observations.
It asks the existing service for a fresh result, then exports only status and
counts for the requested profile's current windows. A saved report describes
that capture time; it grants no later freshness, comparison or copy authority.
"""

from __future__ import annotations

from datetime import datetime, timezone
import re

from . import lifecycle, product, run_composition as composition
from . import run_effective_resources as resources, run_world_observation as worlds
from .version import VERSION


FORMAT = "BlockHarborM1Diagnostics/1"
_ID = re.compile(r"[a-f0-9]{32}\Z")
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_GENERATIONS = set(composition.COMPONENTS) - {"execution"}
_COUNTS = ("resourceCount", "stackCount", "providerCount", "unknownProviders")
_MISSING = {
    "execution": "execution-unconfirmed", "sharedConfigs": "configs-unconfirmed",
    "scripts": "scripts-unconfirmed", "serverConfig": "server-config-unconfirmed",
    "worldResources": "resources-unconfirmed",
}
_COMPOSITION_FIELDS = set(composition.unavailable())
_WORLD_FIELDS = {"runId", "profileId", "slot", "snapshotId", "state", "worldSessionId",
                 "appliedResources", "serverConfig", "composition"}


def _hex(value, pattern):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _number(value, maximum=composition.MAX_SEQUENCE, *, zero=False):
    return type(value) is int and (0 if zero else 1) <= value <= maximum


def _unavailable_window(slot, reason, *, world="unavailable"):
    return {"slot": slot, "worldState": world, "status": "unavailable", "sequence": None,
            "components": dict.fromkeys(composition.COMPONENTS, "unavailable"),
            "generations": {key: None for key in composition.COMPONENTS if key != "execution"},
            "reasons": [reason], "resourceCounts": dict.fromkeys(_COUNTS)}


def _window(item, key, profile_id):
    if (not isinstance(item, dict) or set(item) != _WORLD_FIELDS
            or item["runId"] != key[0] or item["slot"] != key[1] or item["profileId"] != profile_id
            or not _hex(item["snapshotId"], _HASH)
            or not isinstance(item["state"], str)
            or item["state"] not in {"open", "menu", "closed", "unavailable"}):
        raise ValueError("Invalid public world observation")
    value = item["composition"]
    if not isinstance(value, dict) or set(value) != _COMPOSITION_FIELDS:
        raise ValueError("Invalid public composition")
    if value == composition.unavailable():
        return _unavailable_window(key[1], "world-unavailable", world=item["state"])
    if (item["state"] != "open" or not _hex(item["worldSessionId"], _ID)
            or value["format"] != composition.FORMAT or value["policy"] != composition.POLICY
            or any(value[name] != item[name] for name in ("runId", "profileId", "slot", "snapshotId", "worldSessionId"))
            or not _hex(value["revisionId"], _HASH) or not _hex(value["digest"], _HASH)
            or not _number(value["sequence"]) or value["shareable"] is not False
            or value["compatibility"] != "unconfirmed"):
        raise ValueError("Unbound public composition")
    components, generations = value["components"], value["generations"]
    if (not isinstance(components, dict) or set(components) != set(composition.COMPONENTS)
            or not isinstance(generations, dict) or set(generations) != _GENERATIONS):
        raise ValueError("Invalid public component inventory")
    reasons = []
    for name in composition.COMPONENTS:
        status = components[name]
        allowed = {"observed", "unavailable"} if name == "execution" else {"observed", "partial", "unavailable"}
        if name == "scripts":
            allowed.add("not-required")
        if not isinstance(status, str) or status not in allowed:
            raise ValueError("Unknown component status")
        if name != "execution" and (generations[name] is not None if status == "unavailable"
                                    else not _number(generations[name])):
            raise ValueError("Invalid component generation")
        if status == "unavailable":
            reasons.append(_MISSING[name])
        elif status == "partial":
            reasons.append(name + "-partial")
    reasons.sort()
    status = "partial" if reasons else "complete"
    if value["status"] != status or value["reasons"] != reasons:
        raise ValueError("Contradictory completeness claim")
    applied = item["appliedResources"]
    if not isinstance(applied, dict):
        raise ValueError("Invalid applied resource observation")
    effective = applied.get("effectiveResources")
    if (resources.signature(effective)[0] == "invalid"
            or effective["status"] != components["worldResources"]):
        raise ValueError("Contradictory resource observation")
    if components["worldResources"] != "unavailable" and (
            applied.get("status") != "applied" or applied.get("generation") != generations["worldResources"]):
        raise ValueError("Unbound resource generation")
    server = item["serverConfig"]
    if (components["serverConfig"] == "observed" and (
            not isinstance(server, dict) or server.get("status") != "observed"
            or server.get("generation") != generations["serverConfig"])):
        raise ValueError("Unbound server config generation")
    return {"slot": key[1], "worldState": "open", "status": status, "sequence": value["sequence"],
            "components": {name: components[name] for name in composition.COMPONENTS},
            "generations": {name: generations[name] for name in composition.COMPONENTS if name != "execution"},
            "reasons": reasons, "resourceCounts": {name: effective[name] for name in _COUNTS}}


def capture(observations, active_runs, profile_id):
    """Read all live leases once, then omit every identity from the summary.

    Passing all active runs is essential: WorldObservations owns freshness for
    all windows, so a diagnostic request must not prune another profile's lease.
    Errors are represented without exporting paths or exception text. Normal
    launcher shutdown cancellation still propagates to the caller.
    """
    result = {"format": FORMAT, "policy": composition.POLICY,
              "capturedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "freshness": "validated-at-capture", "build": {"version": VERSION,
                  "profile": product.profile().name, "commit": product.build_id() or None},
              "status": "unavailable", "reasons": [], "windows": [],
              "shareable": False, "compatibility": "unconfirmed"}
    if observations is None:
        result["reasons"] = ["observer-unavailable"]
        return result
    try:
        if not _hex(profile_id, _ID):
            raise ValueError("Invalid diagnostic profile")
        runs = active_runs()
        if not isinstance(runs, (list, tuple)) or len(runs) > worlds.MAX_RUNS:
            raise ValueError("Invalid active run inventory")
        expected, slots = {}, set()
        for run in runs:
            if not isinstance(run, dict):
                raise ValueError("Invalid active run")
            if run.get("profile") != profile_id or run.get("stage") != "game" or run.get("processAlive") is not True:
                continue
            key = (run.get("runId"), run.get("slot"))
            if (not _hex(key[0], _ID) or not _number(key[1], worlds.MAX_RUNS - 1, zero=True)
                    or key in expected or key[1] in slots):
                raise ValueError("Ambiguous active windows")
            expected[key] = None
            slots.add(key[1])
        state = observations.state(runs)
        if (not isinstance(state, dict) or set(state) != {"format", "items"} or state["format"] != worlds.FORMAT
                or not isinstance(state["items"], list) or len(state["items"]) > worlds.MAX_RUNS):
            raise ValueError("Invalid world service result")
        for item in state["items"]:
            if not isinstance(item, dict):
                raise ValueError("Invalid public window")
            if item.get("profileId") != profile_id:
                continue
            key = (item.get("runId"), item.get("slot"))
            if key not in expected or expected[key] is not None:
                raise ValueError("Ambiguous public window")
            try:
                expected[key] = _window(item, key, profile_id)
            except (ValueError, TypeError, KeyError, RecursionError):
                expected[key] = _unavailable_window(key[1], "invalid-observation")
        result["windows"] = [expected[key] or _unavailable_window(key[1], "observation-unavailable")
                             for key in sorted(expected, key=lambda key: key[1])]
        if not expected:
            result["reasons"] = ["no-active-runs"]
        else:
            statuses = {row["status"] for row in result["windows"]}
            result["status"] = ("complete" if statuses == {"complete"} else "unavailable"
                                if statuses == {"unavailable"} else "partial")
            result["reasons"] = sorted({reason for row in result["windows"] for reason in row["reasons"]})
    except lifecycle.OperationCancelled:
        raise
    except Exception:
        # Optional diagnostics cannot turn an observation failure into either
        # a positive claim or disclosure of arbitrary exception contents.
        result.update(status="unavailable", reasons=["observation-unavailable"], windows=[])
    return result
