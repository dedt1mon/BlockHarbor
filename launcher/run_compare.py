"""Strict comparison of captured launch inputs, without claiming game admission.

M1 captures selected bytes before Java starts. Equality here describes those
inputs only: it does not establish immutable runtime files, a world, transport
support or multiplayer compatibility. Client-side hints never exempt a file.
"""

from __future__ import annotations

from . import run_manifest


_POLICY = "explicit-inputs-v1"
_SCOPES = {
    "mods": "top-level-archives",
    "configs": "explicit",
    "scripts": "explicit",
    "runtime": "identity-only",
    "world": "not-captured",
}
_RUNTIME_FIELDS = ("minecraft", "loader", "loaderVersion", "installedId")
_CONTENT_FIELDS = ("size", "sha256", "sha512")


def _unknown_reasons(manifest, side):
    reasons = set()
    from . import execution_configs, run_shared_inputs
    projected = execution_configs.projected_manifest(manifest)
    shared = run_shared_inputs.known_manifest(manifest)
    if manifest["policy"] != _POLICY and not projected and not shared:
        reasons.add(side + ":unsupported-policy")
    coverage = manifest["coverage"]
    for scope, expected in _SCOPES.items():
        if coverage[scope] != expected and not ((projected or shared) and scope == "configs"):
            reasons.add(side + ":unsupported-" + scope + "-scope")
    for issue in coverage["issues"]:
        reasons.add(side + ":coverage:" + issue)
    runtime = manifest["runtime"]
    if runtime["loader"] != "vanilla" and runtime["loaderVersion"] is None:
        reasons.add(side + ":loader-version-unknown")
    return reasons


def compare(required, candidate):
    """Compare validated manifests; malformed/unknown schemas raise ValueError.

    ``exact`` means identical paths and captured bytes with known runtime
    identities under a policy understood here. Incomplete config/world/runtime
    closure still leaves compatibility unconfirmed. A known difference takes
    precedence over unknown coverage; all unknown reasons remain in the result.
    The result is detached from both inputs and does not mutate either manifest.
    """
    required = run_manifest.validate_manifest(required)
    candidate = run_manifest.validate_manifest(candidate)
    reasons = _unknown_reasons(required, "required") | _unknown_reasons(candidate, "candidate")
    return {
        "requiredSnapshotId": run_manifest.manifest_id(required),
        "candidateSnapshotId": run_manifest.manifest_id(candidate),
        **_compare_inputs(required["runtime"], required["files"], candidate["runtime"], candidate["files"], reasons),
    }


def _compare_inputs(wanted_runtime, wanted_files, local_runtime, local_files, reasons):
    """Compare already validated inputs without inventing a launch/snapshot.

    The read-only profile inspector uses this core with an explicitly unknown
    installed ID for an uninstalled profile. It has its own bounded selection
    and validation; neither caller grants file access through this function.
    """
    reasons = set(reasons)
    unknown = bool(reasons)

    wanted = {row["path"]: row for row in wanted_files}
    local = {row["path"]: row for row in local_files}
    missing = [dict(wanted[path]) for path in sorted(wanted.keys() - local.keys())]
    extra = [dict(local[path]) for path in sorted(local.keys() - wanted.keys())]
    changed = []
    for path in sorted(wanted.keys() & local.keys()):
        if any(wanted[path][key] != local[path][key] for key in _CONTENT_FIELDS):
            changed.append({"path": path, "required": dict(wanted[path]), "candidate": dict(local[path])})

    runtime_differences = []
    for field in _RUNTIME_FIELDS:
        wanted_value, local_value = wanted_runtime[field], local_runtime[field]
        if wanted_value == local_value:
            continue
        # No guessed upgrade/downgrade when a modded loader pin is unknown.
        # Differences of Minecraft, loader family or installed ID remain known.
        if field in {"loaderVersion", "installedId"} and (wanted_value is None or local_value is None):
            continue
        runtime_differences.append({"field": field, "required": wanted_value, "candidate": local_value})

    for key, entries in (("missing", missing), ("extra", extra), ("changed", changed)):
        if entries:
            reasons.add("files-" + key)
    for difference in runtime_differences:
        reasons.add("runtime-" + difference["field"] + "-different")

    different = bool(missing or extra or changed or runtime_differences)
    return {
        "compositionMatch": "different" if different else "unknown" if unknown else "exact",
        "compatibility": "unconfirmed",
        "shareable": False,
        "missing": missing,
        "extra": extra,
        "changed": changed,
        "runtimeDifferences": sorted(runtime_differences, key=lambda row: row["field"]),
        "reasons": sorted(reasons),
    }
