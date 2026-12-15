"""Reject false lazy-supplier, terminal-manager and retained-byte evidence."""

import base64
import copy
import hashlib
import json
import unittest

from launcher import run_effective_resources as effective
from tools import verify_execution_dynamic_resources as verifier


def receipt(status="observed", resources=1, stacks=1, providers=1, unknown=0):
    if status == "unavailable":
        return effective.unavailable()
    return {"status": status, "digest": "a" * 64, "resourceCount": resources, "stackCount": stacks,
            "providerCount": providers, "unknownProviders": unknown}


def result(slot=5):
    observed, partial, missing = receipt(), receipt("partial", 0, 0, 1, 1), receipt("unavailable")
    return {
        "status": "passed", "actualModLauncher": True, "actualSpongeMixins": True, "officialNeoForgeAT": True,
        "primaryWorldAuthorityDefined": True,
        "manualFmlEnvironment": True, "controlledObserverCapture": True, "stockPluginDiscovery": False,
        "minecraftRegistryBootstrap": True, "minecraftMainInvoked": False, "worldOpened": False,
        "fullServerApply": False, "processLeaseExercised": False, "liveWorldAcceptance": "NOT_RUN",
        "bulkScaling": bulk_result(slot),
        "emptyVirtual": {**{phase: receipt(resources=0, stacks=0) for phase in ("snapshot", "repeat", "recovered")},
                         "added": copy.deepcopy(missing), "restored": copy.deepcopy(missing), "supplierCalls": 0, "actualEmptyInventory": True},
        "virtualAccepted": {"snapshot": receipt(stacks=2, providers=2), "repeat": receipt(stacks=2, providers=2),
                            "leftCalls": 2, "rightCalls": 4, "mutableArrayIsolated": True,
                            "lookupMethods": ["getResource", "getResourceStack", "listResources", "listResourceStacks"]},
        "unread": {"initial": copy.deepcopy(partial), "late": copy.deepcopy(partial), "recovered": copy.deepcopy(observed), "calls": 2},
        "outOfContext": {"snapshot": copy.deepcopy(partial), "calls": 1},
        "substitutedStream": {"snapshot": copy.deepcopy(missing), "recovered": copy.deepcopy(observed), "calls": 2,
                              "manualResourceSupplierSubstitution": True, "differentReturnedStreamPreserved": True},
        "supplierFailures": {name: {"snapshot": copy.deepcopy(partial), "calls": 1, "exception": exception, "sameException": True if name == "throw" else None}
                             for name, exception in (("throw", "java.lang.IllegalStateException"), ("null", "java.lang.NullPointerException"),
                                                     ("wrongType", "java.lang.ClassCastException"))},
        "virtualMutations": {kind: {"before": copy.deepcopy(observed), "changed": copy.deepcopy(missing),
                                    "restored": copy.deepcopy(missing), "recovered": copy.deepcopy(observed), "calls": 3}
                             for kind in verifier.MUTATIONS},
        "managerIsolation": {"beforeFirst": copy.deepcopy(observed), "beforeSecond": copy.deepcopy(observed),
                             "afterFirst": copy.deepcopy(missing), "afterSecond": copy.deepcopy(observed), "firstCalls": 2, "secondCalls": 1},
        "malformedProvider": {"snapshot": copy.deepcopy(partial), "calls": 0},
        "throwingClose": {"before": receipt("partial", 0, 0, 2, 1), "after": copy.deepcopy(missing), "late": copy.deepcopy(missing),
                          "recovered": copy.deepcopy(observed), "supplierCalls": 3, "closeCalls": 1, "sameException": True},
        "fileBoundary": {**{name: receipt(resources=2, stacks=2) for name in ("first", "repeat", "beforeControl", "afterControlRecovery", "beforeDelete", "deleteRecovery", "unreadRecovery")},
                         **{name: copy.deepcopy(missing) for name in ("edited", "control", "closed", "deleted", "restoredOld", "unreadLate")},
                         "unread": copy.deepcopy(partial), "emptyFile": receipt(),
                         "controlKey": "kubejs:__internal.reload", "controlMemberRetained": True,
                         "captureDidNotCloseProvider": True, "genuineControlLookupClosedProvider": True,
                         "genuineCloseClearedProvider": True, "returnedFileStreamIsolated": True,
                         "fileSupplierCalls": 8, "controlSupplierCalls": 1, "catalogSupplierCalls": 0},
        "controlProof": {"cases": {kind: control_transition() for kind in verifier.CONTROL_MUTATIONS},
                         "forgedSupplierCalls": 0, "exactControlIdentityAndLazyFields": True},
        "controlRouting": {**{kind: {"snapshot": receipt(resources=1 if kind == "filterOnly" else 2,
                                                          stacks=1 if kind == "filterOnly" else 2 if kind == "filteredOverride" else 3, providers=2),
                                     "repeat": receipt(resources=1 if kind == "filterOnly" else 2,
                                                        stacks=1 if kind == "filterOnly" else 2 if kind == "filteredOverride" else 3, providers=2),
                                     "afterOriginalLookup": receipt("unavailable") if kind == "reverse" else receipt(
                                         resources=1 if kind == "filterOnly" else 2, stacks=1 if kind == "filterOnly" else 2 if kind == "filteredOverride" else 3, providers=2),
                                     "actualWinnerPresent": kind != "filterOnly", "actualLookupClosedFile": kind == "reverse", "catalogControlSupplierCalls": 0}
                               for kind in verifier.CONTROL_ROUTES}, "membershipMutation": control_transition()},
        "pipelineLoad": {"snapshot": copy.deepcopy(observed), "closed": copy.deepcopy(missing),
                         "supplierCalls": 1, "functionCommands": verifier._bytes("PIPELINE", slot).decode("utf-8").splitlines(),
                         "successfulLoads": 1, "failedLoads": 0, "cancelledLoads": 0,
                         "actualResourceLoadCompletion": True, "observerAutomaticCapture": True,
                         "sameCapturedServerManager": True, "manualEmptyDynamicRegistries": True, "manualEventBusStarted": True,
                         "appliedResources": {"status": "unavailable", "generation": None}},
        "retention": {"snapshot": copy.deepcopy(observed), "revoked": copy.deepcopy(missing), "recovered": copy.deepcopy(observed),
                      "calls": 3, "strongFixtureReferencesHeld": True, "gcTimingAssumed": False,
                      "counts": {phase: {key: 10 + int(phase in {"active", "fresh"})
                                         for key in ("dynamicManagers", "dynamicBindings", "dynamicCaptures", "dynamicPacks")}
                                 for phase in ("baseline", "active", "closed", "afterLate", "fresh", "final")}},
        "reads": verifier._reads(slot), "diagnostics": {"disabled": False, "effectiveResourcesEnabled": True,
            "dynamicResourcesEnabled": True, "dynamicAcceptedClasses": 5, "dynamicResourceFailure": "",
            "dynamicControlRecipeBound": True, "dynamicFileOriginalReads": 28, "dynamicControlOriginalReads": 2,
            "dynamicResourceReads": 20, "dynamicResourceRevocations": 10},
    }


def control_transition():
    return {phase: receipt(resources=2, stacks=2) if phase in {"before", "recovered"} else receipt("unavailable")
            for phase in ("before", "changed", "restored", "recovered")}


def bulk_result(slot=5):
    n = verifier.BULK_SIZE
    counts = {}
    for phase, scans, comparisons in (("before", 0, 0), ("afterReads", 1, n), ("afterCapture", 3, 7 * n),
                                      ("afterRepeat", 5, 13 * n), ("afterRevoke", 7, 14 * n)):
        active = phase not in {"before", "afterRevoke"}
        counts[phase] = {"dynamicManagers": int(active), "dynamicPacks": int(active),
                         "dynamicBindings": n if active else 0, "dynamicCaptures": n if active else 0,
                         "dynamicFullInventoryScans": scans, "dynamicInventoryEntryComparisons": comparisons,
                         "dynamicArrayPruneScans": int(phase == "afterRevoke")}
    return {"size": n, "calls": n, "aggregateSha256": verifier._bulk_digest(slot),
            "lastKey": next(reversed(verifier._bulk_markers())), "mapSizeUnchanged": True, "timingThresholdUsed": False,
            "snapshot": receipt(resources=n, stacks=n), "repeat": receipt(resources=n, stacks=n),
            "changed": receipt("unavailable"), "restored": receipt("unavailable"), "counts": counts}


def catalog(markers=("LEFT", "RIGHT"), slot=5):
    keys = markers if type(markers) is dict else {verifier.KEY: markers}
    count = len(next(iter(keys.values())))
    payloads = {hashlib.sha256(verifier._bytes(marker, slot)).hexdigest(): verifier._bytes(marker, slot)
                for values in keys.values() for marker in values}
    raw = b"".join(data for digest, data in sorted(payloads.items()))
    carrier = hashlib.sha256(raw).hexdigest()
    blobs, rows, offset = [], [], 0
    for digest, data in sorted(payloads.items()):
        blobs.append({"containerSha256": carrier, "offset": offset, "sha256": digest, "size": len(data)})
        offset += len(data)
    for key, values in sorted(keys.items()):
        stack = [{"provider": index, "sha256": hashlib.sha256(verifier._bytes(marker, slot)).hexdigest(),
                  "size": len(verifier._bytes(marker, slot))} for index, marker in enumerate(values)]
        rows.append({"key": key, "stack": stack, "winner": stack[-1]})
    value = {"format": effective.FORMAT, "policy": effective.POLICY,
             "providers": [{"kind": "captured-kubejs", "digest": verifier._provider_digest({key: values[index] for key, values in keys.items()}, slot)}
                           for index in range(count)],
             "resources": rows,
             "containers": [{"sha256": carrier, "size": len(raw)}], "blobs": sorted(blobs, key=lambda row: row["sha256"])}
    expected = receipt(resources=len(keys), stacks=sum(len(values) for values in keys.values()), providers=count)
    bind(value, expected)
    return {"catalog": value, "containers": {carrier: base64.b64encode(raw).decode("ascii")}}, expected


def bind(value, expected):
    expected["digest"] = hashlib.sha256((json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")).hexdigest()


def finite_catalog(plan, slot=5):
    providers, rows, payloads = verifier._finite_expected(plan, slot)
    raw = b"".join(data for digest, data in sorted(payloads.items()))
    carrier = hashlib.sha256(raw).hexdigest(); offset = 0; blobs = []
    for digest, data in sorted(payloads.items()):
        blobs.append({"containerSha256": carrier, "offset": offset, "sha256": digest, "size": len(data)})
        offset += len(data)
    value = {"format": effective.FORMAT, "policy": effective.POLICY, "providers": providers, "resources": rows,
             "containers": [{"sha256": carrier, "size": len(raw)}] if payloads else [], "blobs": blobs}
    expected = receipt(resources=len(rows), stacks=sum(len(row["stack"]) for row in rows), providers=len(providers))
    bind(value, expected)
    return {"catalog": value, "containers": {carrier: base64.b64encode(raw).decode("ascii")} if payloads else {}}, expected


class DynamicResourceEvidenceTests(unittest.TestCase):
    def test_verified_control_rows_bind_full_recipe_and_cannot_drop_raw_key(self):
        plan = verifier._finite_plan(("file", "FILE-EDITED"))
        for mutation in ("none", "drop-control", "ordinary-kind", "wrong-class-recipe", "nonempty-control"):
            evidence, expected = finite_catalog(plan)
            if mutation == "none":
                self.assertIs(verifier._catalog_data(evidence, expected, plan, 5), evidence); continue
            if mutation == "drop-control":
                evidence["catalog"]["resources"] = [row for row in evidence["catalog"]["resources"] if row["key"] != verifier.CONTROL_KEY]
                expected["resourceCount"] = expected["stackCount"] = 1
                control_hash = hashlib.sha256(b"").hexdigest()
                evidence["catalog"]["blobs"] = [row for row in evidence["catalog"]["blobs"] if row["sha256"] != control_hash]
            elif mutation == "ordinary-kind": evidence["catalog"]["providers"][0]["kind"] = "captured-kubejs"
            elif mutation == "wrong-class-recipe": evidence["catalog"]["providers"][0] = verifier._finite_expected(verifier._finite_plan(("empty", None)), 5)[0][0]
            else:
                control = next(row for row in evidence["catalog"]["resources"] if row["key"] == verifier.CONTROL_KEY)
                control["stack"][0]["size"] = 1
            bind(evidence["catalog"], expected)
            with self.subTest(mutation=mutation), self.assertRaises((AssertionError, ValueError)):
                verifier._catalog_data(evidence, expected, plan, 5)

    def test_control_filters_and_ordinary_winner_are_checked_against_independent_plan(self):
        plan = verifier._finite_plan(("file", "FILE-EDITED"), ("directory", (True, True)),
                                     visible={verifier.FILE_KEY: (0,), verifier.CONTROL_KEY: (1,)})
        evidence, expected = finite_catalog(plan)
        self.assertIs(verifier._catalog_data(evidence, expected, plan, 5), evidence)
        reversed_plan = verifier._finite_plan(("directory", (True, True)), ("file", "FILE-EDITED"))
        for wrong in (reversed_plan, verifier._finite_plan(("file", "FILE-EDITED"), ("directory", (True, False)))):
            with self.assertRaises(AssertionError): verifier._catalog_data(evidence, expected, wrong, 5)
        evidence["catalog"]["providers"][1]["digest"] = "f" * 64; bind(evidence["catalog"], expected)
        with self.assertRaises(AssertionError): verifier._catalog_data(evidence, expected, plan, 5)

    def test_empty_verified_inventory_is_not_unknown_or_captured_nonempty_data(self):
        for plan in (verifier._finite_plan(("empty", None)), verifier._finite_plan(("file", None))):
            evidence, expected = finite_catalog(plan)
            self.assertIs(verifier._catalog_data(evidence, expected, plan, 5), evidence)
            evidence["catalog"]["providers"][0]["kind"] = "captured-kubejs"; bind(evidence["catalog"], expected)
            with self.assertRaises(AssertionError): verifier._catalog_data(evidence, expected, plan, 5)
        value = result(); value["emptyVirtual"]["supplierCalls"] = True
        with self.assertRaises(AssertionError): verifier._result(value, 5)
        value = result(); value["emptyVirtual"]["restored"] = receipt(resources=0, stacks=0)
        with self.assertRaises(AssertionError): verifier._result(value, 5)

    def test_control_and_file_negative_phases_are_terminal_and_have_zero_replay(self):
        for kind in verifier.CONTROL_MUTATIONS:
            for phase in ("changed", "restored"):
                value = result(); value["controlProof"]["cases"][kind][phase] = receipt("partial", 0, 0, 1, 1)
                with self.subTest(kind=kind, phase=phase), self.assertRaises(AssertionError): verifier._result(value, 5)
        for field in ("catalogSupplierCalls", "fileSupplierCalls", "controlSupplierCalls"):
            value = result(); value["fileBoundary"][field] += 1
            with self.assertRaises(AssertionError): verifier._result(value, 5)
        for phase in ("deleted", "restoredOld", "unreadLate"):
            value = result(); value["fileBoundary"][phase] = receipt(resources=2, stacks=2)
            with self.assertRaises(AssertionError): verifier._result(value, 5)
        value = result(); value["controlRouting"]["membershipMutation"]["restored"] = receipt(resources=2, stacks=2)
        with self.assertRaises(AssertionError): verifier._result(value, 5)

    def test_bulk_catalog_passes_cannot_hide_supplier_replay_or_quadratic_work(self):
        for field, replacement in (("calls", 2 * verifier.BULK_SIZE), ("aggregateSha256", "b" * 64),
                                   ("lastKey", verifier.KEY), ("restored", receipt()), ("timingThresholdUsed", True)):
            value = bulk_result(); value[field] = replacement
            with self.subTest(field=field), self.assertRaises(AssertionError): verifier._bulk_result(value, 5)
        for phase, counter, replacement in (("afterReads", "dynamicFullInventoryScans", verifier.BULK_SIZE),
                                             ("afterCapture", "dynamicInventoryEntryComparisons", verifier.BULK_SIZE ** 2),
                                             ("afterRepeat", "dynamicBindings", 5 * verifier.BULK_SIZE),
                                             ("afterCapture", "dynamicArrayPruneScans", 1),
                                             ("afterRevoke", "dynamicCaptures", 1)):
            value = bulk_result(); value["counts"][phase][counter] = replacement
            with self.subTest(phase=phase, counter=counter), self.assertRaises(AssertionError): verifier._bulk_result(value, 5)

    def test_bulk_provider_digest_and_every_resource_bind_actual_unique_key_bytes(self):
        markers = verifier._bulk_markers()
        evidence, expected = catalog(markers)
        self.assertIs(verifier._catalog_data(evidence, expected, markers, 5), evidence)
        evidence["catalog"]["resources"][-1]["key"] = "blockharbor_dynamic:function/bulk_0256.mcfunction"
        bind(evidence["catalog"], expected)
        with self.assertRaises(AssertionError): verifier._catalog_data(evidence, expected, markers, 5)
        evidence, expected = catalog(markers)
        evidence["catalog"]["providers"][0]["digest"] = verifier._provider_digest("BULK-0000", 5)
        bind(evidence["catalog"], expected)
        with self.assertRaises(AssertionError): verifier._catalog_data(evidence, expected, markers, 5)

    def test_foreign_carrier_requires_original_consumption_and_precise_origin_refusal(self):
        data = verifier._bytes("FOREIGN-CARRIER", 7)
        value = {"status": "passed", "case": "same-guava-bytes-outside-source-authority", "supplierCalls": 1,
                 "carrierClass": "com.google.common.collect.Lists$RandomAccessReverseList",
                 "carrierSource": "file:/owned/foreign-boot/guava-copy.jar", "snapshot": receipt("partial", 0, 0, 1, 1),
                 "reads": [{"label": "foreignCarrier", "key": verifier.KEY, "size": len(data),
                            "sha256": hashlib.sha256(data).hexdigest(), "text": data.decode("utf-8")}],
                 "failureReason": "carrier-origin:com/google/common/collect/Lists",
                 "originalLookupAndOpenSucceeded": True, "primaryWorldAuthorityDefined": True,
                 "minecraftMainInvoked": False, "worldOpened": False, "liveWorldAcceptance": "NOT_RUN"}
        self.assertIs(verifier._foreign_result(value, 7), value)
        for field, replacement in (("failureReason", "late-class"), ("originalLookupAndOpenSucceeded", False),
                                   ("supplierCalls", 0), ("supplierCalls", True), ("carrierSource", "file:/retained/guava.jar"),
                                   ("snapshot", receipt()), ("reads", [])):
            changed = copy.deepcopy(value); changed[field] = replacement
            with self.subTest(field=field), self.assertRaises(AssertionError): verifier._foreign_result(changed, 7)

    def test_complete_scoped_evidence_is_accepted_for_both_private_slots(self):
        for slot in (5, 6):
            value = result(slot)
            self.assertIs(verifier._result(value, slot), value)

    def test_supplier_replay_or_missing_actual_call_is_refused(self):
        for path, replacement in ((("virtualAccepted", "leftCalls"), 3), (("virtualAccepted", "rightCalls"), 3),
                                  (("outOfContext", "calls"), 2), (("unread", "calls"), 1),
                                  (("malformedProvider", "calls"), 1), (("throwingClose", "supplierCalls"), 4)):
            with self.subTest(path=path):
                value = result(); value[path[0]][path[1]] = replacement
                with self.assertRaises(AssertionError):
                    verifier._result(value, 5)

    def test_original_exception_identity_and_type_are_required(self):
        for kind in ("throw", "null", "wrongType"):
            with self.subTest(kind=kind):
                value = result(); value["supplierFailures"][kind]["sameException"] = False
                with self.assertRaises(AssertionError): verifier._result(value, 5)
                value = result(); value["supplierFailures"][kind]["exception"] = "java.lang.RuntimeException"
                with self.assertRaises(AssertionError): verifier._result(value, 5)
                value = result(); value["supplierFailures"][kind]["calls"] = 2
                with self.assertRaises(AssertionError): verifier._result(value, 5)

    def test_restoration_and_late_reads_cannot_resurrect_old_manager(self):
        for kind in verifier.MUTATIONS:
            for phase in ("changed", "restored"):
                with self.subTest(kind=kind, phase=phase):
                    value = result(); value["virtualMutations"][kind][phase] = receipt()
                    with self.assertRaises(AssertionError): verifier._result(value, 5)
        for phase in ("after", "late"):
            value = result(); value["throwingClose"][phase] = receipt()
            with self.assertRaises(AssertionError): verifier._result(value, 5)

    def test_unread_partial_cannot_be_promoted_by_late_read(self):
        value = result(); value["unread"]["late"] = receipt()
        with self.assertRaises(AssertionError): verifier._result(value, 5)

    def test_substituted_returned_stream_never_authorizes_generated_side_effect(self):
        value = result(); value["substitutedStream"]["snapshot"] = receipt()
        with self.assertRaises(AssertionError): verifier._result(value, 5)
        value = result(); value["substitutedStream"]["differentReturnedStreamPreserved"] = False
        with self.assertRaises(AssertionError): verifier._result(value, 5)

    def test_automatic_load_completion_is_bound_to_actual_function_and_close(self):
        for field, replacement in (("supplierCalls", 2), ("successfulLoads", 0), ("observerAutomaticCapture", False),
                                   ("functionCommands", ["say fabricated"]), ("closed", receipt()),
                                   ("appliedResources", {"status": "applied", "generation": 1})):
            with self.subTest(field=field):
                value = result(); value["pipelineLoad"][field] = replacement
                with self.assertRaises(AssertionError): verifier._result(value, 5)

    def test_other_manager_must_keep_identical_evidence(self):
        value = result(); value["managerIsolation"]["afterSecond"]["digest"] = "b" * 64
        with self.assertRaises(AssertionError): verifier._result(value, 5)

    def test_global_adapter_disable_cannot_make_negative_cases_pass(self):
        for field, replacement in (("dynamicResourcesEnabled", False), ("dynamicAcceptedClasses", 3),
                                   ("dynamicResourceReads", 0), ("dynamicResourceRevocations", True),
                                   ("dynamicResourceFailure", "malformed-provider")):
            value = result(); value["diagnostics"][field] = replacement
            with self.assertRaises(AssertionError): verifier._result(value, 5)

    def test_terminal_manager_must_release_every_strong_graph_without_gc(self):
        for phase in ("closed", "afterLate", "final"):
            for key in ("dynamicManagers", "dynamicBindings", "dynamicCaptures", "dynamicPacks"):
                with self.subTest(phase=phase, key=key):
                    value = result(); value["retention"]["counts"][phase][key] += 1
                    with self.assertRaises(AssertionError): verifier._result(value, 5)
        value = result(); value["retention"]["gcTimingAssumed"] = True
        with self.assertRaises(AssertionError): verifier._result(value, 5)

    def test_file_control_member_cannot_be_omitted_or_reclassified(self):
        for name in ("controlMemberRetained", "captureDidNotCloseProvider", "genuineControlLookupClosedProvider", "returnedFileStreamIsolated"):
            value = result(); value["fileBoundary"][name] = False
            with self.assertRaises(AssertionError): verifier._result(value, 5)
        value = result(); value["fileBoundary"]["controlKey"] = "owned:marker"
        with self.assertRaises(AssertionError): verifier._result(value, 5)
        value = result(); value["fileBoundary"]["first"] = receipt()
        with self.assertRaises(AssertionError): verifier._result(value, 5)

    def test_actual_stream_hash_and_private_slot_are_bound(self):
        value = result(); value["reads"][0]["sha256"] = "b" * 64
        with self.assertRaises(AssertionError): verifier._result(value, 5)
        with self.assertRaises(AssertionError): verifier._result(result(5), 6)

    def test_boolean_counts_and_expanded_gameplay_claims_are_refused(self):
        for path in (("outOfContext", "calls"), ("throwingClose", "closeCalls")):
            value = result(); value[path[0]][path[1]] = True
            with self.assertRaises(AssertionError): verifier._result(value, 5)
        value = result(); value["virtualAccepted"]["snapshot"]["resourceCount"] = True
        value["virtualAccepted"]["repeat"]["resourceCount"] = True
        with self.assertRaises(AssertionError): verifier._result(value, 5)
        for key in ("worldOpened", "minecraftMainInvoked", "stockPluginDiscovery", "fullServerApply", "processLeaseExercised"):
            value = result(); value[key] = True
            with self.assertRaises(AssertionError): verifier._result(value, 5)

    def test_all_genuine_snapshots_remain_in_catalog_audit_inventory(self):
        rows = list(verifier._snapshots(result()))
        labels = [row[0] for row in rows]
        self.assertEqual(len(labels), len(set(labels)))
        self.assertIn("throwingClose.late", labels)
        for kind in verifier.MUTATIONS:
            for phase in ("before", "changed", "restored", "recovered"):
                self.assertIn(f"virtualMutations.{kind}.{phase}", labels)

    def test_retained_carriers_and_actual_logical_slices_are_recomputed(self):
        evidence, expected = catalog()
        self.assertIs(verifier._catalog_data(evidence, expected, ("LEFT", "RIGHT"), 5), evidence)
        digest = next(iter(evidence["containers"]))
        evidence["containers"][digest] = base64.b64encode(b"tampered").decode("ascii")
        with self.assertRaises(AssertionError): verifier._catalog_data(evidence, expected, ("LEFT", "RIGHT"), 5)

    def test_correct_physical_bytes_do_not_authorize_wrong_slice(self):
        evidence, expected = catalog()
        evidence["catalog"]["blobs"][0]["offset"] += 1
        bind(evidence["catalog"], expected)
        with self.assertRaises((AssertionError, ValueError)):
            verifier._catalog_data(evidence, expected, ("LEFT", "RIGHT"), 5)

    def test_original_stack_order_and_winner_are_checked_independently(self):
        for mutation in ("reverse", "winner", "extra"):
            with self.subTest(mutation=mutation):
                evidence, expected = catalog()
                row = evidence["catalog"]["resources"][0]
                if mutation == "reverse": row["stack"].reverse()
                elif mutation == "winner": row["winner"] = copy.deepcopy(row["stack"][0])
                else:
                    evidence["catalog"]["resources"].append(copy.deepcopy(row))
                    expected["resourceCount"], expected["stackCount"] = 2, 4
                bind(evidence["catalog"], expected)
                with self.assertRaises((AssertionError, ValueError)):
                    verifier._catalog_data(evidence, expected, ("LEFT", "RIGHT"), 5)

    def test_unknown_provider_has_no_resource_or_byte_fallback(self):
        value = {"format": effective.FORMAT, "policy": effective.POLICY,
                 "providers": [{"kind": "unknown", "digest": None}], "resources": [], "containers": [], "blobs": []}
        expected = receipt("partial", 0, 0, 1, 1); bind(value, expected)
        evidence = {"catalog": value, "containers": {}}
        verifier._catalog_data(evidence, expected, None, 5)
        evidence["containers"]["b" * 64] = ""
        with self.assertRaises(AssertionError): verifier._catalog_data(evidence, expected, None, 5)

    def test_legacy_or_forged_provider_kind_cannot_claim_dynamic_capture(self):
        for mutation in ("legacy", "otherKind"):
            evidence, expected = catalog()
            if mutation == "legacy": evidence["catalog"]["format"] = effective.LEGACY_FORMAT
            else: evidence["catalog"]["providers"][0]["kind"] = "copied-directory"
            bind(evidence["catalog"], expected)
            with self.assertRaises(AssertionError): verifier._catalog_data(evidence, expected, ("LEFT", "RIGHT"), 5)

    def test_captured_provider_digest_is_bound_to_exact_engine_class_key_and_bytes(self):
        evidence, expected = catalog()
        evidence["catalog"]["providers"][0]["digest"] = "f" * 64
        bind(evidence["catalog"], expected)
        with self.assertRaises(AssertionError): verifier._catalog_data(evidence, expected, ("LEFT", "RIGHT"), 5)

    def test_partial_catalog_still_binds_known_provider_identity(self):
        value = {"format": effective.FORMAT, "policy": effective.POLICY,
                 "providers": [{"kind": "unknown", "digest": None},
                               {"kind": "captured-kubejs", "digest": verifier._provider_digest("CLOSE", 5)}],
                 "resources": [], "containers": [], "blobs": []}
        expected = receipt("partial", 0, 0, 2, 1); bind(value, expected)
        evidence = {"catalog": value, "containers": {}}
        verifier._catalog_data(evidence, expected, (None, "CLOSE"), 5)
        value["providers"][1]["digest"] = "e" * 64; bind(value, expected)
        with self.assertRaises(AssertionError): verifier._catalog_data(evidence, expected, (None, "CLOSE"), 5)


if __name__ == "__main__":
    unittest.main()
