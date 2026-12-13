"""Exercise genuine KubeJS lazy providers at Minecraft's actual resource read boundary.

The exact released classes run through ModLauncher, Sponge Mixins and official
NeoForge access transformers. This is a controlled provider/consumer fixture,
not GameMain, stock plugin discovery, WorldLoader, server apply or gameplay.
Ordinary dynamic bytes require genuine Resource.open. The exact stock empty
control recipe and exact empty inventories have a separate verified kind.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from launcher import execution_world_route, run_effective_resources
from tools import verify_execution_datapack_consumer as common
from tools import verify_execution_datapack_discovery as discovery
from tools import verify_execution_resource_reload as resources
from tools import verify_execution_script_consumer as scripts
from tools.smoke_execution_revision import _digest, _json, _run

FIXTURE = ROOT / "tools/fixtures/execution_script_consumer/blockharbor/scriptfixture/DynamicResourceProbe.java"
MAIN = "blockharbor.scriptfixture.DynamicResourceProbe"
KEY = "blockharbor_dynamic:function/probe.mcfunction"
FILE_KEY = "blockharbor_dynamic:function/file.mcfunction"
CONTROL_KEY = "kubejs:__internal.reload"
CONTROL_MUTATIONS = ("factory", "expiresAfter", "expires", "cachedValue", "uncachedValue", "missingControl", "replacedControl")
CONTROL_ROUTES = ("override", "filteredOverride", "filterOnly", "reverse")
BULK_SIZE = 256
MUTATIONS = ("add", "reset", "locationMap", "pathMap", "namespaces")
CHECKS = (
    "authenticated-official-client-processing", "exact-released-kubejs-and-rhino-bytes",
    "reproducible-owned-world-agent", "actual-modlauncher-sponge-and-neoforge-at",
    "exact-primary-world-authority-defined-before-provider-reads",
    "actual-virtualdatapack-and-generateddata", "actual-manager-single-resource-lookup",
    "actual-manager-resource-stack", "actual-manager-resource-and-stack-listing",
    "one-original-supplier-call-per-open", "returned-mutable-array-isolated-from-captured-stream",
    "catalog-capture-never-replays-lazy-suppliers", "private-catalog-bytes-stacks-and-winners-recomputed",
    "original-supplier-exception-identity", "original-null-and-type-failures-preserved",
    "unread-provider-remains-partial", "out-of-resource-context-read-does-not-authorize-capture",
    "side-effect-generated-stream-cannot-authorize-a-different-returned-stream",
    "virtual-add-and-reset-revoke-old-manager", "direct-provider-map-and-namespace-mutations-revoke",
    "restoring-provider-does-not-resurrect-old-manager", "fresh-manager-with-genuine-reads-recovers",
    "unrelated-manager-evidence-remains-valid", "late-resource-read-cannot-revive-revoked-manager",
    "malformed-provider-map-remains-unknown-without-supplier-call", "throwing-original-close-still-revokes-manager",
    "file-provider-captures-ordinary-and-proves-control-without-replay", "catalog-does-not-trigger-internal-reload",
    "original-file-edit-close-and-control-lookup-side-effects", "actual-resource-load-completion-captures-dynamic-bytes",
    "actual-function-consumer-compiles-generated-bytes", "manager-close-revokes-automatically-stored-load",
    "terminal-manager-releases-owned-captures-bindings-and-packs-without-gc",
    "same-guava-bytes-outside-private-source-authority-refused-with-original-consumption",
    "bulk-original-reads-and-complete-catalog-validation-have-bounded-linear-work",
    "authenticated-empty-virtual-provider-without-supplier", "empty-provider-add-and-revert-remain-terminal",
    "file-delete-and-restore-require-fresh-manager", "unread-nonempty-file-remains-partial",
    "control-lazy-factory-expiry-and-cache-mutations-refused", "missing-and-replaced-control-member-refused",
    "control-ordinary-provider-overrides-and-real-filters", "raw-control-retained-and-fallback-membership-mutation-terminal",
    "two-private-jvms-independent",
)
SCOPE = {
    "minecraftLaunched": False, "worldOpened": False, "fullServerApply": False,
    "stockPluginDiscovery": False, "manualFmlEnvironment": True,
    "manualDescriptorFixture": True, "controlledObserverCapture": True,
    "productionCaptureExercised": False, "processLeaseExercised": False,
    "liveWorldAcceptance": "NOT_RUN", "completeM1Claimed": False,
    "dynamicCoverage": "genuine-virtual-and-file-provider-reads; exact-empty-inventories-and-stock-control-recipe; unread-nonempty-remains-partial",
}


def _sources():
    return sorted(set([Path(__file__), FIXTURE, Path(scripts.__file__),
                       ROOT / "launcher/execution_script_policy.py", Path(execution_world_route.__file__),
                       Path(run_effective_resources.__file__), *resources._sources()]))


def _exact(value, expected):
    return resources._exact(value, expected)


def _receipt(value, *, status=None, resources_count=None, stacks=None, providers=None, unknown=None):
    signature = run_effective_resources.signature(value)
    if signature[0] == "invalid" or status is not None and signature[0] != status:
        raise AssertionError("Invalid dynamic provider receipt")
    if any(wanted is not None and value[key] != wanted for key, wanted in (
            ("resourceCount", resources_count), ("stackCount", stacks), ("providerCount", providers), ("unknownProviders", unknown))):
        raise AssertionError("Unexpected captured dynamic provider counts")
    return value


def _negative(value):
    _receipt(value)
    if value["status"] not in {"partial", "unavailable"}:
        raise AssertionError("Incomplete dynamic provider was promoted")
    return value


def _bytes(marker, slot):
    return f"say {marker} {slot}\n".encode("utf-8")


def _bulk_markers():
    return {f"blockharbor_dynamic:function/bulk_{index:04d}.mcfunction": (f"BULK-{index:04d}",)
            for index in range(BULK_SIZE)}


def _bulk_digest(slot):
    digest = hashlib.sha256()
    for key, markers in _bulk_markers().items():
        digest.update((key + "\n").encode("ascii")); digest.update(_bytes(markers[0], slot))
    return digest.hexdigest()


def _bulk_result(value, slot):
    fields = {"size": BULK_SIZE, "calls": BULK_SIZE, "aggregateSha256": _bulk_digest(slot),
              "lastKey": next(reversed(_bulk_markers())), "mapSizeUnchanged": True, "timingThresholdUsed": False}
    if (type(value) is not dict or set(value) != {*fields, "snapshot", "repeat", "changed", "restored", "counts"}
            or any(not _exact(value[key], expected) for key, expected in fields.items())):
        raise AssertionError("Missing actual bulk read values and exact supplier counts")
    _receipt(value["snapshot"], status="observed", resources_count=BULK_SIZE, stacks=BULK_SIZE, providers=1)
    if not _exact(value["snapshot"], value["repeat"]):
        raise AssertionError("Repeated full bulk capture changed accepted evidence")
    for phase in ("changed", "restored"):
        _receipt(value[phase], status="unavailable")
    graph = {"dynamicManagers": 1, "dynamicBindings": BULK_SIZE, "dynamicCaptures": BULK_SIZE, "dynamicPacks": 1}
    scans, comparisons, prunes = "dynamicFullInventoryScans", "dynamicInventoryEntryComparisons", "dynamicArrayPruneScans"
    counts = value["counts"]
    phases = ("before", "afterReads", "afterCapture", "afterRepeat", "afterRevoke")
    if type(counts) is not dict or set(counts) != set(phases):
        raise AssertionError("Missing complete bulk traversal phases")
    for phase in phases:
        row = counts[phase]
        if (type(row) is not dict or set(row) != {*graph, scans, comparisons, prunes}
                or any(type(number) is not int or number < 0 for number in row.values())
                or any(row[key] != (0 if phase in {"before", "afterRevoke"} else expected) for key, expected in graph.items())):
            raise AssertionError("Bulk original reads/catalog capture retained unexpected graph: " + phase)
    if (counts["afterReads"][scans] - counts["before"][scans] != 1
            or counts["afterReads"][comparisons] - counts["before"][comparisons] != BULK_SIZE):
        raise AssertionError("Bulk genuine reads repeated full inventory work")
    for before, after in (("afterReads", "afterCapture"), ("afterCapture", "afterRepeat")):
        if (not 1 <= counts[after][scans] - counts[before][scans] <= 2
                or not BULK_SIZE <= counts[after][comparisons] - counts[before][comparisons] <= 6 * BULK_SIZE):
            raise AssertionError("Bulk full catalog validation exceeded constant scans or linear comparisons")
    if any(counts[phase][prunes] != counts["before"][prunes] for phase in ("afterReads", "afterCapture", "afterRepeat")):
        raise AssertionError("Bulk steady reads/capture repeatedly swept retained arrays")
    if any(counts["afterRevoke"][key] < counts["afterRepeat"][key] for key in (scans, comparisons, prunes)):
        raise AssertionError("Bulk cumulative work counters regressed")
    return value


def _reads(slot):
    rows = [("mutableArray", KEY, "LEFT"), ("stackRight", KEY, "RIGHT"), ("winner", KEY, "RIGHT"),
            ("listedWinner", KEY, "RIGHT"), ("listedLeft", KEY, "LEFT"), ("listedRight", KEY, "RIGHT"),
            ("lateUnread", KEY, "UNREAD"), ("newUnreadManager", KEY, "UNREAD"),
            ("substitutedStream", KEY, "RETURNED"), ("substitutionRecovery", KEY, "SIDE-EFFECT")]
    for kind in MUTATIONS:
        rows.extend((phase + "-" + kind, KEY, "MUTATION-" + kind) for phase in ("before", "late", "recovered"))
    rows.extend((("isolatedFirst", KEY, "ISOLATED-FIRST"), ("isolatedSecond", KEY, "ISOLATED-SECOND"),
                 ("isolatedLate", KEY, "ISOLATED-FIRST"), ("beforeThrowingClose", KEY, "CLOSE"),
                 ("afterThrowingClose", KEY, "CLOSE"), ("newAfterThrowingClose", KEY, "CLOSE"),
                 ("fileOriginal", FILE_KEY, "FILE-ORIGINAL"), ("fileEdited", FILE_KEY, "FILE-EDITED"),
                 ("fileBeforeControl", FILE_KEY, "FILE-EDITED"), ("controlOriginal", CONTROL_KEY, None),
                 *((label, FILE_KEY, "FILE-EDITED") for label in ("fileAfterControl", "fileBeforeDelete", "fileDeleteRecovery", "fileUnreadLate", "fileUnreadRecovery"))))
    for kind in CONTROL_MUTATIONS:
        rows.extend((phase + "-" + kind, FILE_KEY, "FILE-EDITED") for phase in ("proofBefore", "proofRecovery"))
    for kind in CONTROL_ROUTES:
        rows.append(("routingFile-" + kind, FILE_KEY, "FILE-EDITED"))
        if kind != "filterOnly": rows.append(("routingWinner-" + kind, CONTROL_KEY, None if kind == "reverse" else "WORLD-CONTROL"))
    rows.extend((("routeMutationBefore", FILE_KEY, "FILE-EDITED"), ("routeMutationRecovery", FILE_KEY, "FILE-EDITED"),
                 ("retentionFirst", KEY, "RETENTION"), ("retentionLate", KEY, "RETENTION"), ("retentionFresh", KEY, "RETENTION")))
    return [{"label": label, "key": key, "size": len(data),
             "sha256": hashlib.sha256(data).hexdigest(), "text": data.decode("utf-8")}
            for label, key, marker in rows for data in (b"" if marker is None else _bytes(marker, slot),)]


def _result(value, slot):
    flags = {"status": "passed", "actualModLauncher": True, "actualSpongeMixins": True,
             "primaryWorldAuthorityDefined": True,
             "officialNeoForgeAT": True, "manualFmlEnvironment": True, "controlledObserverCapture": True,
             "stockPluginDiscovery": False, "minecraftRegistryBootstrap": True,
             "minecraftMainInvoked": False, "worldOpened": False, "fullServerApply": False,
             "processLeaseExercised": False, "liveWorldAcceptance": "NOT_RUN"}
    if (type(value) is not dict or set(value) != {*flags, "bulkScaling", "emptyVirtual", "virtualAccepted", "unread", "outOfContext", "substitutedStream", "supplierFailures",
                                               "virtualMutations", "managerIsolation", "malformedProvider", "throwingClose", "fileBoundary", "controlProof", "controlRouting", "pipelineLoad", "retention", "reads", "diagnostics"}
            or any(not _exact(value[key], expected) for key, expected in flags.items())):
        raise AssertionError("Dynamic resource fixture scope/provenance mismatch")
    _bulk_result(value["bulkScaling"], slot)
    empty = value["emptyVirtual"]
    if (type(empty) is not dict or set(empty) != {"snapshot", "repeat", "added", "restored", "recovered", "supplierCalls", "actualEmptyInventory"}
            or not _exact(empty["supplierCalls"], 0) or empty["actualEmptyInventory"] is not True
            or not _exact(empty["snapshot"], empty["repeat"])):
        raise AssertionError("Empty provider recipe or no-supplier evidence failed")
    for phase in ("snapshot", "repeat", "recovered"): _receipt(empty[phase], status="observed", resources_count=0, stacks=0, providers=1, unknown=0)
    for phase in ("added", "restored"): _receipt(empty[phase], status="unavailable")
    positive = value["virtualAccepted"]
    if (set(positive) != {"snapshot", "repeat", "leftCalls", "rightCalls", "mutableArrayIsolated", "lookupMethods"}
            or not _exact({key: positive[key] for key in ("leftCalls", "rightCalls", "mutableArrayIsolated", "lookupMethods")},
                          {"leftCalls": 2, "rightCalls": 4, "mutableArrayIsolated": True,
                           "lookupMethods": ["getResource", "getResourceStack", "listResources", "listResourceStacks"]})
            or not _exact(positive["snapshot"], positive["repeat"])):
        raise AssertionError("Supplier call/stream/lookup contract failed")
    _receipt(positive["snapshot"], status="observed", resources_count=1, stacks=2, providers=2)
    unread = value["unread"]
    if set(unread) != {"initial", "late", "recovered", "calls"} or not _exact(unread["calls"], 2):
        raise AssertionError("Unread provider call boundary failed")
    _receipt(unread["initial"], status="partial", providers=1)
    _negative(unread["late"])
    _receipt(unread["recovered"], status="observed", resources_count=1, stacks=1, providers=1)
    direct = value["outOfContext"]
    if set(direct) != {"snapshot", "calls"} or not _exact(direct["calls"], 1):
        raise AssertionError("Direct supplier was replayed")
    _receipt(direct["snapshot"], status="partial", providers=1)
    substitute = value["substitutedStream"]
    if (set(substitute) != {"snapshot", "recovered", "calls", "manualResourceSupplierSubstitution", "differentReturnedStreamPreserved"}
            or not _exact(substitute["calls"], 2) or substitute["manualResourceSupplierSubstitution"] is not True
            or substitute["differentReturnedStreamPreserved"] is not True):
        raise AssertionError("Generated side effect was confused with returned stream")
    _receipt(substitute["snapshot"], status="unavailable")
    _receipt(substitute["recovered"], status="observed", resources_count=1, stacks=1, providers=1)
    failures = value["supplierFailures"]
    if set(failures) != {"throw", "null", "wrongType"}:
        raise AssertionError("Missing original supplier failure boundary")
    for name, exception in (("throw", "java.lang.IllegalStateException"), ("null", "java.lang.NullPointerException"),
                            ("wrongType", "java.lang.ClassCastException")):
        row = failures[name]
        if (set(row) != {"snapshot", "calls", "exception", "sameException"}
                or not _exact({key: row[key] for key in ("calls", "exception", "sameException")},
                              {"calls": 1, "exception": exception, "sameException": True if name == "throw" else None})):
            raise AssertionError("Original supplier exception/count changed: " + name)
        _negative(row["snapshot"])
    if set(value["virtualMutations"]) != set(MUTATIONS):
        raise AssertionError("Missing direct provider mutation cases")
    for kind, row in value["virtualMutations"].items():
        if set(row) != {"before", "changed", "restored", "recovered", "calls"} or not _exact(row["calls"], 3):
            raise AssertionError("Mutation observer replayed a supplier: " + kind)
        _receipt(row["before"], status="observed", resources_count=1, stacks=1, providers=1)
        _receipt(row["changed"], status="unavailable")
        _receipt(row["restored"], status="unavailable")
        _receipt(row["recovered"], status="observed", resources_count=1, stacks=1, providers=1)
    isolated = value["managerIsolation"]
    if (set(isolated) != {"beforeFirst", "beforeSecond", "afterFirst", "afterSecond", "firstCalls", "secondCalls"}
            or not _exact(isolated["firstCalls"], 2) or not _exact(isolated["secondCalls"], 1)
            or not _exact(isolated["beforeSecond"], isolated["afterSecond"])):
        raise AssertionError("Foreign manager lost or borrowed accepted evidence")
    for key in ("beforeFirst", "beforeSecond", "afterSecond"):
        _receipt(isolated[key], status="observed", resources_count=1, stacks=1, providers=1)
    _receipt(isolated["afterFirst"], status="unavailable")
    malformed = value["malformedProvider"]
    if set(malformed) != {"snapshot", "calls"} or not _exact(malformed["calls"], 0):
        raise AssertionError("Malformed provider unexpectedly evaluated supplier")
    _receipt(malformed["snapshot"], status="partial", providers=1)
    close = value["throwingClose"]
    if (set(close) != {"before", "after", "late", "recovered", "supplierCalls", "closeCalls", "sameException"}
            or not _exact(close["supplierCalls"], 3) or not _exact(close["closeCalls"], 1) or close["sameException"] is not True):
        raise AssertionError("Original close exception or supplier call contract failed")
    _receipt(close["before"], status="partial", providers=2, unknown=1)
    _receipt(close["after"], status="unavailable"); _receipt(close["late"], status="unavailable")
    _receipt(close["recovered"], status="observed", resources_count=1, stacks=1, providers=1)
    file = value["fileBoundary"]
    file_flags = {"controlMemberRetained": True, "captureDidNotCloseProvider": True,
                  "genuineControlLookupClosedProvider": True, "genuineCloseClearedProvider": True,
                  "returnedFileStreamIsolated": True, "fileSupplierCalls": 8, "controlSupplierCalls": 1, "catalogSupplierCalls": 0}
    file_positive = ("first", "repeat", "beforeControl", "afterControlRecovery", "beforeDelete", "deleteRecovery", "unreadRecovery")
    file_negative = ("edited", "control", "closed", "deleted", "restoredOld", "unreadLate")
    if (set(file) != {*file_flags, *file_positive, *file_negative, "unread", "emptyFile", "controlKey"}
            or any(not _exact(file[key], expected) for key, expected in file_flags.items())
            or file["controlKey"] != CONTROL_KEY or not _exact(file["first"], file["repeat"])):
        raise AssertionError("Original mutable file/control member contract failed")
    for key in file_positive: _receipt(file[key], status="observed", resources_count=2, stacks=2, providers=1, unknown=0)
    for key in file_negative: _receipt(file[key], status="unavailable")
    _receipt(file["unread"], status="partial", resources_count=0, stacks=0, providers=1, unknown=1)
    _receipt(file["emptyFile"], status="observed", resources_count=1, stacks=1, providers=1, unknown=0)
    proof = value["controlProof"]
    if (type(proof) is not dict or set(proof) != {"cases", "forgedSupplierCalls", "exactControlIdentityAndLazyFields"}
            or not _exact(proof["forgedSupplierCalls"], 0) or proof["exactControlIdentityAndLazyFields"] is not True
            or type(proof["cases"]) is not dict or set(proof["cases"]) != set(CONTROL_MUTATIONS)):
        raise AssertionError("Missing exact control identity/factory/cache/expiry refusal")
    for row in proof["cases"].values(): _control_transition(row)
    routes = value["controlRouting"]
    if type(routes) is not dict or set(routes) != {*CONTROL_ROUTES, "membershipMutation"}:
        raise AssertionError("Missing original control routing evidence")
    for kind in CONTROL_ROUTES:
        row = routes[kind]
        if (type(row) is not dict or set(row) != {"snapshot", "repeat", "afterOriginalLookup", "actualWinnerPresent", "actualLookupClosedFile", "catalogControlSupplierCalls"}
                or not _exact(row["actualWinnerPresent"], kind != "filterOnly") or not _exact(row["actualLookupClosedFile"], kind == "reverse")
                or not _exact(row["catalogControlSupplierCalls"], 0) or not _exact(row["snapshot"], row["repeat"])):
            raise AssertionError("Control projection did not preserve original routing/close boundary")
        _receipt(row["snapshot"], status="observed", resources_count=1 if kind == "filterOnly" else 2,
                 stacks=1 if kind == "filterOnly" else 2 if kind == "filteredOverride" else 3, providers=2, unknown=0)
        if kind == "reverse": _receipt(row["afterOriginalLookup"], status="unavailable")
        elif not _exact(row["snapshot"], row["afterOriginalLookup"]): raise AssertionError("Ordinary control winner/filter revoked unchanged file provider")
    _control_transition(routes["membershipMutation"])
    pipeline = value["pipelineLoad"]
    pipeline_fields = {"supplierCalls": 1, "functionCommands": _bytes("PIPELINE", slot).decode("utf-8").splitlines(),
                       "successfulLoads": 1, "failedLoads": 0, "cancelledLoads": 0,
                       "actualResourceLoadCompletion": True, "observerAutomaticCapture": True,
                       "sameCapturedServerManager": True, "manualEmptyDynamicRegistries": True,
                       "manualEventBusStarted": True, "appliedResources": {"status": "unavailable", "generation": None}}
    if (set(pipeline) != {*pipeline_fields, "snapshot", "closed"}
            or any(not _exact(pipeline[key], expected) for key, expected in pipeline_fields.items())):
        raise AssertionError("Original resource-load callback or semantic function evidence differs")
    _receipt(pipeline["snapshot"], status="observed", resources_count=1, stacks=1, providers=1)
    _receipt(pipeline["closed"], status="unavailable")
    retention = value["retention"]
    if (set(retention) != {"snapshot", "revoked", "recovered", "calls", "counts", "strongFixtureReferencesHeld", "gcTimingAssumed"}
            or not _exact(retention["calls"], 3) or retention["strongFixtureReferencesHeld"] is not True or retention["gcTimingAssumed"] is not False):
        raise AssertionError("Missing synchronous retained-manager release evidence")
    _receipt(retention["snapshot"], status="observed", resources_count=1, stacks=1, providers=1)
    _receipt(retention["revoked"], status="unavailable")
    _receipt(retention["recovered"], status="observed", resources_count=1, stacks=1, providers=1)
    counts = retention["counts"]
    if type(counts) is not dict or set(counts) != {"baseline", "active", "closed", "afterLate", "fresh", "final"}:
        raise AssertionError("Missing exact retained graph phases")
    for phase, row in counts.items():
        if (type(row) is not dict or set(row) != {"dynamicManagers", "dynamicBindings", "dynamicCaptures", "dynamicPacks"}
                or any(type(number) is not int or number < 0 for number in row.values())
                or any(number - counts["baseline"][key] != int(phase in {"active", "fresh"}) for key, number in row.items())):
            raise AssertionError("Retained manager graph did not release synchronously: " + phase)
    if not _exact(value["reads"], _reads(slot)):
        raise AssertionError("Actual returned dynamic stream bytes differ from original supplier values")
    if (value["diagnostics"].get("disabled") is not False
            or value["diagnostics"].get("effectiveResourcesEnabled") is not True
            or value["diagnostics"].get("dynamicResourcesEnabled") is not True
            or not _exact(value["diagnostics"].get("dynamicAcceptedClasses"), 5)
            or value["diagnostics"].get("dynamicControlRecipeBound") is not True
            or not _exact(value["diagnostics"].get("dynamicFileOriginalReads"), 28)
            or not _exact(value["diagnostics"].get("dynamicControlOriginalReads"), 2)
            or value["diagnostics"].get("dynamicResourceFailure") != ""
            or any(type(value["diagnostics"].get(key)) is not int or value["diagnostics"][key] < 1
                   for key in ("dynamicResourceReads", "dynamicResourceRevocations"))):
        raise AssertionError("Exact world definition authority was disabled")
    return value


def _control_transition(row):
    if type(row) is not dict or set(row) != {"before", "changed", "restored", "recovered"}:
        raise AssertionError("Missing terminal control transition phases")
    for phase in ("before", "recovered"): _receipt(row[phase], status="observed", resources_count=2, stacks=2, providers=1, unknown=0)
    for phase in ("changed", "restored"): _receipt(row[phase], status="unavailable")


def _snapshots(result):
    for name in ("snapshot", "repeat", "changed", "restored"):
        yield "bulkScaling." + name, result["bulkScaling"][name], _bulk_markers() if name in {"snapshot", "repeat"} else None
    for name in ("snapshot", "repeat", "added", "restored", "recovered"):
        yield "emptyVirtual." + name, result["emptyVirtual"][name], _finite_plan(("empty", None)) if name in {"snapshot", "repeat", "recovered"} else None
    yield "virtualAccepted.snapshot", result["virtualAccepted"]["snapshot"], ("LEFT", "RIGHT")
    yield "virtualAccepted.repeat", result["virtualAccepted"]["repeat"], ("LEFT", "RIGHT")
    for name in ("initial", "late", "recovered"):
        yield "unread." + name, result["unread"][name], ("UNREAD",) if name == "recovered" else None
    yield "outOfContext.snapshot", result["outOfContext"]["snapshot"], None
    yield "substitutedStream.snapshot", result["substitutedStream"]["snapshot"], None
    yield "substitutedStream.recovered", result["substitutedStream"]["recovered"], ("SIDE-EFFECT",)
    for name, row in result["supplierFailures"].items():
        yield "supplierFailures." + name, row["snapshot"], None
    for kind, row in result["virtualMutations"].items():
        for name in ("before", "changed", "restored", "recovered"):
            yield "virtualMutations." + kind + "." + name, row[name], ("MUTATION-" + kind,) if name in {"before", "recovered"} else None
    for name in ("beforeFirst", "beforeSecond", "afterFirst", "afterSecond"):
        yield "managerIsolation." + name, result["managerIsolation"][name], ("ISOLATED-FIRST" if name == "beforeFirst" else "ISOLATED-SECOND",) if name != "afterFirst" else None
    yield "malformedProvider.snapshot", result["malformedProvider"]["snapshot"], None
    for name in ("before", "after", "late", "recovered"):
        yield "throwingClose." + name, result["throwingClose"][name], ("CLOSE",) if name == "recovered" else (None, "CLOSE") if name == "before" else None
    for name in ("first", "repeat", "edited", "beforeControl", "control", "afterControlRecovery", "closed", "beforeDelete", "deleted",
                 "emptyFile", "restoredOld", "deleteRecovery", "unread", "unreadLate", "unreadRecovery"):
        plan = _finite_plan(("file", "FILE-ORIGINAL" if name in {"first", "repeat"} else None if name == "emptyFile" else "FILE-EDITED"))
        yield "fileBoundary." + name, result["fileBoundary"][name], None if name in {"edited", "control", "closed", "deleted", "restoredOld", "unread", "unreadLate"} else plan
    for kind, row in result["controlProof"]["cases"].items():
        for phase in ("before", "changed", "restored", "recovered"):
            yield "controlProof." + kind + "." + phase, row[phase], _finite_plan(("file", "FILE-EDITED")) if phase in {"before", "recovered"} else None
    for kind in CONTROL_ROUTES:
        file, directory = ("file", "FILE-EDITED"), ("directory", (kind != "filterOnly", kind != "override"))
        visible = {FILE_KEY: (0,)} if kind == "filterOnly" else {FILE_KEY: (0,), CONTROL_KEY: (1,)} if kind == "filteredOverride" else None
        plan = _finite_plan(directory, file) if kind == "reverse" else _finite_plan(file, directory, visible=visible)
        for phase in ("snapshot", "repeat", "afterOriginalLookup"):
            yield "controlRouting." + kind + "." + phase, result["controlRouting"][kind][phase], plan
    for phase in ("before", "changed", "restored", "recovered"):
        yield "controlRouting.membershipMutation." + phase, result["controlRouting"]["membershipMutation"][phase], _finite_plan(("file", "FILE-EDITED")) if phase in {"before", "recovered"} else None
    yield "pipelineLoad.snapshot", result["pipelineLoad"]["snapshot"], ("PIPELINE",)
    yield "pipelineLoad.closed", result["pipelineLoad"]["closed"], None
    for name in ("snapshot", "revoked", "recovered"):
        yield "retention." + name, result["retention"][name], ("RETENTION",) if name != "revoked" else None


def _foreign_result(value, slot):
    expected = {"status": "passed", "case": "same-guava-bytes-outside-source-authority", "supplierCalls": 1,
                "carrierClass": "com.google.common.collect.Lists$RandomAccessReverseList",
                "originalLookupAndOpenSucceeded": True, "primaryWorldAuthorityDefined": True,
                "minecraftMainInvoked": False, "worldOpened": False, "liveWorldAcceptance": "NOT_RUN"}
    allowed = {"carrier-origin:com/google/common/collect/Lists" + suffix
               for suffix in ("", "$ReverseList", "$RandomAccessReverseList", "$ReverseList$1")}
    data = _bytes("FOREIGN-CARRIER", slot)
    read = {"label": "foreignCarrier", "key": KEY, "size": len(data), "sha256": hashlib.sha256(data).hexdigest(), "text": data.decode("utf-8")}
    if (type(value) is not dict or set(value) != {*expected, "carrierSource", "snapshot", "reads", "failureReason"}
            or any(not _exact(value[key], item) for key, item in expected.items())
            or not isinstance(value["carrierSource"], str) or "foreign-boot" not in value["carrierSource"]
            or value["failureReason"] not in allowed or not _exact(value["reads"], [read])):
        raise AssertionError("Missing precise original-consumer foreign-carrier refusal")
    _receipt(value["snapshot"], status="partial", resources_count=0, stacks=0, providers=1, unknown=1)
    return value


def _provider_digest(marker, slot):
    values = marker if type(marker) is dict else {KEY: marker}
    preimage = ("BlockHarborCapturedKubeJS/1\n" + scripts.KUBEJS["sha256"] + "\n"
                + "dev/latvian/mods/kubejs/script/data/VirtualDataPack\n")
    for key, value in sorted(values.items()):
        data = _bytes(value, slot)
        preimage += key + "\t" + str(len(data)) + "\t" + hashlib.sha256(data).hexdigest() + "\n"
    return hashlib.sha256(preimage.encode("ascii")).hexdigest()


def _finite_plan(*providers, visible=None):
    return {"$finite": providers, "visible": visible}


def _finite_expected(plan, slot):
    providers, contents = [], []
    for recipe, marker in plan["$finite"]:
        if recipe in {"empty", "file"}:
            values = {} if recipe == "empty" else {CONTROL_KEY: b""}
            if recipe == "file" and marker is not None: values[FILE_KEY] = _bytes(marker, slot)
            original = "VirtualDataPack" if recipe == "empty" else "KubeFileResourcePack"
            discriminator = "empty-inventory" if recipe == "empty" else "stock-internal-reload-empty-lazy/1"
            preimage = ("BlockHarborVerifiedKubeJS/1\n" + scripts.KUBEJS["sha256"] + "\ndev/latvian/mods/kubejs/script/data/"
                        + original + "\n" + discriminator + "\n")
            for key, data in sorted(values.items()):
                preimage += key + "\t" + str(len(data)) + "\t" + hashlib.sha256(data).hexdigest() + "\n"
            providers.append({"kind": "verified-kubejs", "digest": hashlib.sha256(preimage.encode("ascii")).hexdigest()})
        elif recipe == "directory":
            resource, filtered = marker
            metadata = ('{"pack":{"pack_format":48,"description":"Control routing fixture"}'
                        + (',"filter":{"block":[{"namespace":"kubejs","path":"__internal[.]reload"}]}' if filtered else '') + '}\n').encode("ascii")
            files, directories = {"pack.mcmeta": metadata}, [""]
            values = {CONTROL_KEY: _bytes("WORLD-CONTROL", slot)} if resource else {}
            if resource:
                directories.extend(("data", "data/kubejs")); files["data/kubejs/__internal.reload"] = values[CONTROL_KEY]
            preimage = "BlockHarborPackDirectory/1\n" + "".join("D\t" + path + "\n" for path in sorted(directories))
            for path, data in sorted(files.items()):
                preimage += path + "\t" + str(len(data)) + "\t" + hashlib.sha256(data).hexdigest() + "\n"
            providers.append({"kind": "copied-directory", "digest": hashlib.sha256(preimage.encode("ascii")).hexdigest()})
        else:
            raise AssertionError("Unknown independently expected finite recipe")
        contents.append(values)
    visible = plan["visible"]
    if visible is None:
        visible = {key: tuple(index for index, values in enumerate(contents) if key in values)
                   for key in sorted({key for values in contents for key in values})}
    rows, blobs = [], {}
    for key, ordinals in sorted(visible.items()):
        stack = []
        for index in ordinals:
            data = contents[index][key]; digest = hashlib.sha256(data).hexdigest(); blobs[digest] = data
            stack.append({"provider": index, "sha256": digest, "size": len(data)})
        if not stack: raise AssertionError("Empty finite visible resource stack")
        rows.append({"key": key, "stack": stack, "winner": stack[-1]})
    return providers, rows, blobs


def _catalog_data(evidence, receipt, markers, slot):
    """Recompute both physical carriers and logical slices, without Java booleans."""
    if type(evidence) is not dict or set(evidence) != {"catalog", "containers"}:
        raise AssertionError("Missing complete retained catalog bytes")
    catalog = evidence["catalog"]
    raw = (json.dumps(catalog, ensure_ascii=True, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")
    if hashlib.sha256(raw).hexdigest() != receipt["digest"] or catalog.get("format") != run_effective_resources.FORMAT:
        raise AssertionError("Catalog content does not match its original receipt")
    logical = run_effective_resources.validate(catalog, receipt)
    if type(evidence["containers"]) is not dict:
        raise AssertionError("Invalid retained container evidence")
    physical = {}
    for row in catalog["containers"]:
        encoded = evidence["containers"].get(row["sha256"])
        if not isinstance(encoded, str):
            raise AssertionError("Missing retained container")
        data = base64.b64decode(encoded, validate=True)
        if len(data) != row["size"] or hashlib.sha256(data).hexdigest() != row["sha256"]:
            raise AssertionError("Retained physical carrier changed")
        physical[row["sha256"]] = data
    if set(physical) != set(evidence["containers"]):
        raise AssertionError("Unreferenced retained carrier")
    blobs = {}
    for row in catalog["blobs"]:
        data = physical[row["containerSha256"]][row["offset"]:row["offset"] + row["size"]]
        if len(data) != row["size"] or hashlib.sha256(data).hexdigest() != row["sha256"] or logical[row["sha256"]] != len(data):
            raise AssertionError("Retained captured supplier slice changed")
        blobs[row["sha256"]] = data
    if type(markers) is dict and "$finite" in markers:
        providers, rows, expected_blobs = _finite_expected(markers, slot)
        if (receipt["status"] != "observed" or catalog["providers"] != providers or catalog["resources"] != rows or blobs != expected_blobs):
            raise AssertionError("Finite KubeJS/control source proof, raw key, filter, stack, winner or retained bytes differ")
        return evidence
    expected_keys = markers if type(markers) is dict else {KEY: markers if markers is not None else (None,) * receipt["providerCount"]}
    if any(len(values) != receipt["providerCount"] for values in expected_keys.values()):
        raise AssertionError("Expected original provider inventory differs from receipt")
    expected_providers = []
    for index in range(receipt["providerCount"]):
        values = {key: values[index] for key, values in expected_keys.items()}
        if all(marker is None for marker in values.values()):
            expected_providers.append({"kind": "unknown", "digest": None})
        elif any(marker is None for marker in values.values()):
            raise AssertionError("Incomplete expected provider values")
        else:
            expected_providers.append({"kind": "captured-kubejs", "digest": _provider_digest(values, slot)})
    if catalog["providers"] != expected_providers:
        raise AssertionError("Wrong dynamic provider authority")
    if receipt["status"] == "partial":
        if (receipt["status"] != "partial" or catalog["resources"] or catalog["blobs"] or catalog["containers"]
                or not any(row == {"kind": "unknown", "digest": None} for row in catalog["providers"])
                or any(row["kind"] not in {"unknown", "captured-kubejs"} for row in catalog["providers"])):
            raise AssertionError("Incomplete provider leaked resource rows or stored bytes")
    else:
        if markers is None or any(marker is None for values in expected_keys.values() for marker in values):
            raise AssertionError("Observed dynamic catalog is missing actual supplier values")
        expected_resources = []
        for key, values in sorted(expected_keys.items()):
            stack = [{"provider": index, "sha256": hashlib.sha256(_bytes(marker, slot)).hexdigest(), "size": len(_bytes(marker, slot))}
                     for index, marker in enumerate(values)]
            expected_resources.append({"key": key, "stack": stack, "winner": stack[-1]})
        if catalog["resources"] != expected_resources:
            raise AssertionError("Captured stack/winner differs from original manager reads")
        if blobs != {hashlib.sha256(_bytes(marker, slot)).hexdigest(): _bytes(marker, slot)
                     for values in expected_keys.values() for marker in values}:
            raise AssertionError("Catalog contains unconsumed generated bytes")
    return evidence


def _catalogs(prepared, result, slot):
    catalogs = {}
    for label, receipt, markers in _snapshots(result):
        if receipt["status"] == "unavailable":
            continue
        run_effective_resources.read(prepared["root"], receipt, None)
        directory = prepared["root"] / "resources"
        value = _json(directory / "catalogs" / (receipt["digest"] + ".json"))
        evidence = {"catalog": value, "containers": {row["sha256"]: base64.b64encode(
            (directory / "containers" / (row["sha256"] + ".bin")).read_bytes()).decode("ascii") for row in value["containers"]}}
        _catalog_data(evidence, receipt, markers, slot)
        catalogs[label] = evidence
    return catalogs


def _engines(cache, work):
    engines = {row["filename"]: common._download(row, cache) for row in (scripts.KUBEJS, scripts.RHINO)}
    nested_evidence = []
    with zipfile.ZipFile(engines[scripts.KUBEJS["filename"]]) as archive:
        for entry in json.loads(archive.read("META-INF/jarjar/metadata.json"))["jars"]:
            member = entry["path"]
            if not member.startswith("META-INF/jarjar/") or len(member.split("/")) != 3 or not member.endswith(".jar"):
                raise ValueError("Released nested dependency escaped its declared stock folder")
            data = archive.read(member)
            target = work / Path(member).name
            target.write_bytes(data); engines[target.name] = target
            nested_evidence.append({"path": member, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    return engines, nested_evidence


def _compile(java, work, upstream):
    fixtures = resources._compile(java, work, upstream)
    classes = work / "dynamic-probe-classes"
    classes.mkdir()
    modulepath = os.pathsep.join(str(work / "compiler-inputs" / name) for name in discovery.BOOT_NAMES)
    _run([java, "-m", "jdk.compiler/com.sun.tools.javac.Main", "--release", "21", "-proc:none", "-g:none", "-encoding", "UTF-8",
          "-Xlint:all,-requires-automatic", "-Werror", "--module-path", modulepath, "--add-modules", "ALL-MODULE-PATH",
          "-d", classes, FIXTURE], timeout=60)
    fixtures["probe"] = discovery._jar(classes, work / "dynamic-probe.jar")
    return fixtures


def _prepare(work, upstream, agents, fixtures, engines, instance, slot):
    prepared = resources._prepare(work, upstream, agents, fixtures, instance, slot)
    prepared["generalResources"] = True
    game = [line for line in prepared["game"].read_text("utf-8").splitlines() if not line.startswith(("paxi|", "yungsapi|"))]
    for name, origin in engines.items():
        target = common._copy(origin, prepared["inputs"] / "m" / name)
        module = "kubejs" if name == scripts.KUBEJS["filename"] else "rhino" if name == scripts.RHINO["filename"] else "-"
        game.append(module + "|" + str(target))
    prepared["game"].write_bytes(("\n".join(game) + "\n").encode("utf-8"))
    with zipfile.ZipFile(upstream["paths"][common.UNIVERSAL]) as archive:
        extras = archive.read("META-INF/jarjar/mixinextras-neoforge-0.5.5.jar")
    extra_path = prepared["inputs"] / "j/9004/mixinextras-neoforge-0.5.5.jar"
    extra_path.parent.mkdir(); extra_path.write_bytes(extras)
    prepared["mixinExtras"] = extra_path
    lines = prepared["worldConfig"].read_text("ascii").splitlines()
    lines[15:17] = ["datapackAgentSHA=none", "datapackConfigSHA=none"]
    source_rows = [{"path": path.relative_to(prepared["inputs"]).as_posix(), "size": path.stat().st_size, "sha256": _digest(path)}
                   for path in prepared["inputs"].rglob("*.jar")]
    source_path = prepared["inputs"] / execution_world_route.SOURCES
    source_path.write_bytes(execution_world_route._source_authority(source_rows))
    lines[-1] = "resourceSourcesSHA=" + _digest(source_path)
    prepared["worldConfig"].write_bytes(("\n".join(lines) + "\n").encode("ascii"))
    prepared["result"] = prepared["root"] / "dynamic-resource-result.json"
    return prepared


def _command(java, work, prepared, fixtures, slot):
    command = resources._command(java, work, prepared, fixtures)
    command[command.index("-cp") + 1] += os.pathsep + common.native._native_under(work, prepared["mixinExtras"])
    command = ["-Dtest.harness.callable=" + MAIN if value.startswith("-Dtest.harness.callable=") else value for value in command]
    command.insert(1, "-Dproof.dynamic.slot=" + str(slot))
    return [*command, "--mixin.config", "kubejs.mixins.json"]


def verify(java, output, artifact_cache, runtime_java=None, runtime_artifact_cache=None, *, upstream=None):
    output = Path(output).absolute(); output.parent.mkdir(parents=True, exist_ok=True)
    report = {"schema": 1, "status": "failed", "sourceCommit": os.environ.get("GITHUB_SHA"),
              "scope": "Original KubeJS lazy suppliers at genuine Minecraft Resource.open and resource-load completion; controlled FML environment",
              **SCOPE, "sourceSha256": {path.relative_to(ROOT).as_posix(): _digest(path) for path in _sources()},
              "releaseInputs": [scripts.KUBEJS, scripts.RHINO]}
    temporary = None
    try:
        temporary = tempfile.TemporaryDirectory(prefix="bhd-", dir=None if sys.platform == "win32" else output.parent)
        work = Path(temporary.name).resolve() / "w"; work.mkdir()
        agents, report["agents"] = resources._agents(java, work)
        if upstream is None:
            upstream = common._upstream(java, work, Path(artifact_cache).absolute(), output.parent / "official-client-processors.log")
            report["officialClientProcessing"] = "executed-in-this-verification"
        else:
            # Internal same-session seam for a completed original processor run;
            # no public CLI option treats an arbitrary manifest as authority.
            upstream = {**upstream, "paths": {name: Path(path) for name, path in upstream["paths"].items()}}
            for row in [*upstream["upstream"], *upstream["processed"]]:
                path = upstream["paths"][row.get("path", row.get("filename"))]
                raw = path.read_bytes()
                if (len(raw) != row["size"] or not any(name in row for name in ("sha256", "sha512", "sha1"))
                        or any(hashlib.new(name, raw).hexdigest() != row[name] for name in ("sha256", "sha512", "sha1") if name in row)):
                    raise AssertionError("Reused original processor input/output changed")
            report["officialClientProcessing"] = "same-session-original-output-revalidated"
        report.update({key: upstream[key] for key in ("upstream", "processed", "classes", "installer")})
        report["accessTransformers"] = resources._official_at(upstream)
        report["reloadClasses"] = resources._class_pins(upstream)
        report["discoveryClasses"] = discovery._class_pins(upstream)
        engines, report["releasedNestedDependencies"] = _engines(Path(artifact_cache).absolute(), work)
        fixtures = _compile(java, work, upstream)
        actual_java, report["runtime"] = common.native._runtime(java, work,
            Path(runtime_artifact_cache or ROOT / "artifacts/execution-runtime-inputs/java"), runtime_java)
        report["runtimeVersion"] = _run([common.native._native_java(actual_java), "-version"])
        runs, catalogs = [], []
        for slot in (5, 6):
            instance = work / ("source-instance-" + str(slot)); instance.mkdir()
            prepared = _prepare(work, upstream, agents, fixtures, engines, instance, slot)
            log = output.parent / ("dynamic-resources-" + str(slot) + ".log")
            with log.open("wb") as stream:
                finished = subprocess.run(_command(actual_java, work, prepared, fixtures, slot), cwd=instance,
                                          stdout=stream, stderr=subprocess.STDOUT, timeout=180)
            if finished.returncode or not prepared["result"].is_file():
                raise RuntimeError("Original dynamic resource JVM failed:\n" + log.read_text("utf-8", errors="replace")[-16000:])
            result = _result(_json(prepared["result"]), slot)
            runs.append(result); catalogs.append(_catalogs(prepared, result, slot))
        if runs[0]["virtualAccepted"]["snapshot"]["digest"] == runs[1]["virtualAccepted"]["snapshot"]["digest"]:
            raise AssertionError("Independent private runs borrowed generated bytes")
        instance = work / "foreign-carrier-instance"; instance.mkdir()
        prepared = _prepare(work, upstream, agents, fixtures, engines, instance, 7)
        source_authority = prepared["inputs"] / execution_world_route.SOURCES
        before = {path: _digest(path) for path in (source_authority, prepared["worldConfig"])}
        original = prepared["mapped"]["guava-32.1.2-jre.jar"]
        foreign = common._copy(original, work / "foreign-boot/guava-copy.jar")
        if _digest(original) != _digest(foreign) or foreign.is_relative_to(prepared["inputs"]):
            raise AssertionError("Foreign carrier fixture did not preserve original bytes outside its authority")
        prepared["mapped"]["guava-32.1.2-jre.jar"] = foreign
        command = _command(actual_java, work, prepared, fixtures, 7)
        command.insert(1, "-Dproof.foreign.carrier=true")
        log = output.parent / "dynamic-resources-foreign-carrier.log"
        with log.open("wb") as stream:
            finished = subprocess.run(command, cwd=instance, stdout=stream, stderr=subprocess.STDOUT, timeout=180)
        if finished.returncode or not prepared["result"].is_file():
            raise RuntimeError("Foreign-carrier original consumer failed:\n" + log.read_text("utf-8", errors="replace")[-16000:])
        foreign_result = _foreign_result(_json(prepared["result"]), 7)
        foreign_receipt = foreign_result["snapshot"]
        run_effective_resources.read(prepared["root"], foreign_receipt, None)
        foreign_catalog = {"catalog": _json(prepared["root"] / "resources/catalogs" / (foreign_receipt["digest"] + ".json")), "containers": {}}
        _catalog_data(foreign_catalog, foreign_receipt, None, 7)
        if any(_digest(path) != digest for path, digest in before.items()) or _digest(original) != _digest(foreign):
            raise AssertionError("Foreign-carrier run changed retained authority or original bytes")
        report["foreignCarrier"] = {"result": foreign_result, "effectiveCatalog": foreign_catalog,
                                    "archiveSha256": _digest(foreign), "archiveSize": foreign.stat().st_size,
                                    "sameArchiveBytes": True, "originalSourceInventoryUnchanged": True,
                                    "worldDescriptorUnchanged": True, "exitCode": finished.returncode}
        report.update(status="passed", checks=list(CHECKS), runs=runs, effectiveCatalogs=catalogs,
                      pathBounds=resources._path_bounds(work, report["runtime"], actual_java),
                      actualDynamicSupplierReadsConfirmed=True, actualCapturedCatalogBytesConfirmed=True,
                      actualResourceLoadCompletion=True, observerAutomaticCapture=True,
                      twoIndependentPrivateCopies=True, serverApplyObservation="unavailable", worldSessionId=None)
    except Exception as error:
        report["failure"] = type(error).__name__ + ": " + str(error)
        raise
    finally:
        try:
            if temporary is not None:
                temporary.cleanup()
        except Exception as error:
            report.update(status="failed", cleanupFailure=type(error).__name__ + ": " + str(error))
            report.setdefault("failure", "Owned dynamic resource cleanup did not complete")
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if report["status"] != "passed":
        raise RuntimeError(report["failure"])
    print("PASS: " + str(len(CHECKS)) + " genuine dynamic resource contracts")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--java", default=shutil.which("java"), help="JDK 21 compiler and official installer processor JVM")
    parser.add_argument("--runtime-java", help="Consumer JVM; Windows requires the complete pinned Mojang image")
    parser.add_argument("--runtime-artifact-cache", type=Path, default=ROOT / "artifacts/execution-runtime-inputs/java")
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/execution-dynamic-resources/report.json")
    parser.add_argument("--artifact-cache", type=Path, default=ROOT / "artifacts/execution-datapack-inputs")
    args = parser.parse_args()
    if not args.java:
        parser.error("A full JDK 21 is required")
    verify(args.java, args.output, args.artifact_cache, args.runtime_java, args.runtime_artifact_cache)


if __name__ == "__main__":
    main()
