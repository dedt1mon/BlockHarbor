"""Reject invented scope, world transitions and resource bytes in M1 evidence."""

import base64
import copy
import hashlib
import unittest

from launcher import execution_revision, run_composition, run_effective_resources
from tools import verify_execution_m1_composition as verifier


def phases(slot=0, pid=12345):
    result = []
    for index, name in enumerate(verifier.PHASES, 1):
        command = "say M1_" + verifier.LABELS[index - 1] + "_" + str(slot)
        closed = index == 6
        result.append({"schema": 1, "index": index, "phase": name, "pid": pid,
            "worldSessionId": None if closed else ("b" if index == 7 else "a") * 32,
            "appliedGeneration": verifier.GENERATIONS[index - 1],
            "worldState": "closed" if closed else "open", "appliedStatus": "unavailable" if closed else "applied",
            "effectiveStatus": "observed" if index in (1, 2, 5, 7) else "unavailable",
            "serverConfigStatus": "unavailable" if closed else "observed",
            "functionCommands": [command], "sourceSha256": hashlib.sha256((command + "\n").encode("ascii")).hexdigest(),
            "supplierCalls": 1, "successfulLoads": verifier.LOADS[index - 1], "scope": dict(verifier.JAVA_SCOPE)})
    return result


def result(slot=0, pid=12345):
    return {"schema": 1, "status": "passed", "scope": dict(verifier.JAVA_SCOPE), "phase": "finished", "pid": pid,
        "phases": phases(slot, pid), "successfulLoads": 4, "originalSupplierCalls": 4, "earlyCandidates": 0,
        "discoveredMods": 2, "officialNeoForgeAT": True, "actualResourceLoadCompletion": True,
        "automaticEffectiveCapture": True,
        "actualCompiledFunctions": [["say M1_" + name + "_" + str(slot)] for name in ("INITIAL", "RELOAD", "RECOVERED", "REOPENED")],
        "sameCapturedServerManagers": True, "productionReceiptWriters": True, "supportsControlledHeartbeatPause": True,
        "liveWorldAcceptance": "NOT_RUN",
        "diagnostics": {"world": {"started": True, "producerBound": True, "resourcesEnabled": True,
                                  "effectiveResourcesEnabled": True, "dynamicResourcesEnabled": True, "disabled": False,
                                  "successfulLoads": 4, "failedLoads": 0, "cancelledLoads": 0},
                        "scripts": {"started": True, "disabled": False, "authenticatedWorldCallbacks": 12, "selected": 3}}}


def catalog(phase):
    payload = (phase["functionCommands"][0] + "\n").encode("ascii")
    digest, size = hashlib.sha256(payload).hexdigest(), len(payload)
    key = "blockharbor_m1:function/probe.mcfunction"
    preimage = ("BlockHarborCapturedKubeJS/1\n" + verifier.script_consumer.KUBEJS["sha256"]
                + "\ndev/latvian/mods/kubejs/script/data/VirtualDataPack\n"
                + key + "\t" + str(size) + "\t" + digest + "\n")
    member = {"provider": 0, "sha256": digest, "size": size}
    value = {"format": run_effective_resources.FORMAT, "policy": run_effective_resources.POLICY,
        "providers": [{"kind": "captured-kubejs", "digest": hashlib.sha256(preimage.encode("ascii")).hexdigest()}],
        "resources": [{"key": key, "stack": [member], "winner": member}],
        "containers": [{"sha256": digest, "size": size}],
        "blobs": [{"sha256": digest, "size": size, "containerSha256": digest, "offset": 0}]}
    receipt = {"status": "observed", "digest": hashlib.sha256(execution_revision._canonical(value) + b"\n").hexdigest(),
               "resourceCount": 1, "stackCount": 1, "providerCount": 1, "unknownProviders": 0}
    return {"catalog": value, "containers": {digest: base64.b64encode(payload).decode("ascii")}}, receipt


def heartbeat_samples():
    composition = {"status": "complete", "sequence": 10, "digest": "a" * 64,
        "generations": {"scripts": 7, "sharedConfigs": 6, "serverConfig": 1, "worldResources": 1},
        "components": {name: "observed" for name in run_composition.COMPONENTS}, "reasons": []}
    before = {"state": "open", "worldSessionId": "a" * 32, "composition": composition,
              "appliedResources": {"generation": 1, "effectiveResources": {"status": "observed", "digest": "c" * 64}},
              "serverConfig": {"status": "observed", "generation": 1, "digest": "d" * 64}}
    after = copy.deepcopy(before)
    after["composition"].update(sequence=12, digest="b" * 64)
    after["composition"]["generations"]["scripts"] = 9
    expired = {"state": "unavailable", "worldSessionId": None, "composition": run_composition.unavailable()}
    scripts_before = {"generation": 7, "sequence": 22, "scopes": {"server": {"generation": 1, "digest": "e" * 64}},
                      "worldBinding": {"worldSessionId": "a" * 32, "resourceGeneration": 1}}
    scripts_after = {**copy.deepcopy(scripts_before), "generation": 9, "sequence": 30}
    return before, expired, after, scripts_before, scripts_after


class M1CompositionEvidenceTests(unittest.TestCase):
    def test_exact_live_phase_sequence_and_clean_final_result(self):
        for slot in (0, 1):
            value = result(slot)
            for index, phase in enumerate(value["phases"], 1):
                self.assertIs(verifier._phase(phase, index, slot, 12345, value["phases"][:index - 1]), phase)
            self.assertIs(verifier._result(value, slot, 12345, value["phases"]), value)

    def test_boolean_cannot_stand_in_for_checkpoint_integer(self):
        for name in ("schema", "index", "pid", "appliedGeneration", "supplierCalls", "successfulLoads"):
            with self.subTest(field=name):
                value = phases(pid=1)[0]
                value[name] = True
                with self.assertRaises(AssertionError):
                    verifier._phase(value, 1, 0, 1, [])

    def test_integer_cannot_stand_in_for_scope_boolean(self):
        for name, flag in verifier.JAVA_SCOPE.items():
            with self.subTest(field=name):
                value = phases()[0]
                value["scope"][name] = int(flag)
                with self.assertRaises(AssertionError):
                    verifier._phase(value, 1, 0, 12345, [])

    def test_scope_and_phase_fields_cannot_expand_gameplay_claim(self):
        for change in (lambda value: value["scope"].update(worldOpened=True),
                       lambda value: value["scope"].update(stockPluginDiscovery=True),
                       lambda value: value.update(gameplayPassed=True)):
            value = phases()[0]
            change(value)
            with self.assertRaises(AssertionError):
                verifier._phase(value, 1, 0, 12345, [])

    def test_mutation_and_revert_cannot_recover_without_new_manager(self):
        values = phases()
        for index in (3, 4):
            with self.subTest(phase=index):
                value = copy.deepcopy(values[index - 1])
                value["effectiveStatus"] = "observed"
                with self.assertRaises(AssertionError):
                    verifier._phase(value, index, 0, 12345, values[:index - 1])

    def test_closed_and_reopened_worlds_cannot_reuse_old_binding(self):
        values = phases()
        for index in (2, 6, 7):
            with self.subTest(phase=index):
                value = copy.deepcopy(values[index - 1])
                value["worldSessionId"] = "c" * 32 if index == 2 else "a" * 32
                with self.assertRaises(AssertionError):
                    verifier._phase(value, index, 0, 12345, values[:index - 1])

    def test_wrong_process_slot_and_missing_predecessor_fail(self):
        values = phases()
        for index, slot, pid, previous in ((1, 1, 12345, []), (1, 0, 12346, []), (2, 0, 12345, [])):
            with self.subTest(index=index, slot=slot, pid=pid):
                with self.assertRaises(AssertionError):
                    verifier._phase(values[index - 1], index, slot, pid, previous)

    def test_final_result_requires_exact_fields_and_typed_flags(self):
        for change in (lambda value: value.update(schema=True),
                       lambda value: value.update(officialNeoForgeAT=1),
                       lambda value: value.update(supportsControlledHeartbeatPause=1),
                       lambda value: value.pop("supportsControlledHeartbeatPause"),
                       lambda value: value.update(earlyCandidates=False),
                       lambda value: value.update(gameplayPassed=True)):
            value = result()
            change(value)
            with self.assertRaises(AssertionError):
                verifier._result(value, 0, 12345, phases())

    def test_final_result_cannot_replace_observed_phases_or_commands(self):
        for change in (lambda value: value["phases"][3].update(appliedGeneration=3),
                       lambda value: value["actualCompiledFunctions"][0].append("say EXTRA"),
                       lambda value: value.update(originalSupplierCalls=5)):
            value = result()
            change(value)
            with self.assertRaises(AssertionError):
                verifier._result(value, 0, 12345, phases())

    def test_final_result_rejects_disabled_or_missing_original_authority(self):
        for group, name, changed in (("world", "dynamicResourcesEnabled", False),
                                     ("world", "failedLoads", False),
                                     ("scripts", "authenticatedWorldCallbacks", 0),
                                     ("scripts", "selected", 2)):
            with self.subTest(group=group, field=name):
                value = result()
                value["diagnostics"][group][name] = changed
                with self.assertRaises(AssertionError):
                    verifier._result(value, 0, 12345, phases())

    def test_catalog_recomputes_actual_semantic_bytes_and_provider(self):
        for index in (1, 2, 5, 7):
            phase = phases()[index - 1]
            value, receipt = catalog(phase)
            self.assertIs(verifier._catalog_data(value, receipt, phase), value)

    def test_different_consumer_bytes_or_rebased_provider_are_rejected(self):
        phase = phases()[0]
        value, receipt = catalog(phase)
        with self.assertRaises(AssertionError):
            verifier._catalog_data(value, receipt, phases(1)[0])
        value["catalog"]["providers"][0]["digest"] = "c" * 64
        receipt["digest"] = hashlib.sha256(execution_revision._canonical(value["catalog"]) + b"\n").hexdigest()
        with self.assertRaises(AssertionError):
            verifier._catalog_data(value, receipt, phase)

    def test_missing_corrupt_or_unreferenced_carrier_is_rejected(self):
        phase = phases()[0]
        for change in (lambda value: value["containers"].clear(),
                       lambda value: value["containers"].update({phase["sourceSha256"]: base64.b64encode(b"CHANGED").decode("ascii")}),
                       lambda value: value["containers"].update({"b" * 64: ""})):
            value, receipt = catalog(phase)
            change(value)
            with self.assertRaises(AssertionError):
                verifier._catalog_data(value, receipt, phase)

    def test_ttl_recovery_records_exact_generation_change_and_unchanged_consumers(self):
        samples = heartbeat_samples()
        value = verifier._resume_evidence(*samples)
        self.assertIs(value["before"], samples[0])
        self.assertIs(value["after"], samples[2])
        self.assertEqual(value["before"]["composition"]["generations"]["scripts"], 7)
        self.assertEqual(value["after"]["composition"]["generations"]["scripts"], 9)

    def test_ttl_recovery_cannot_hide_world_resource_or_other_component_changes(self):
        for change in (lambda values: values[2].update(worldSessionId="f" * 32),
                       lambda values: values[2]["appliedResources"]["effectiveResources"].update(digest="f" * 64),
                       lambda values: values[2]["composition"]["generations"].update(sharedConfigs=7),
                       lambda values: values[2]["composition"].update(sequence=10),
                       lambda values: values[1].update(state="open")):
            values = heartbeat_samples()
            change(values)
            with self.assertRaises(AssertionError):
                verifier._resume_evidence(*values)

    def test_ttl_recovery_cannot_hide_script_content_or_generation_drift(self):
        for change in (lambda values: values[4]["scopes"]["server"].update(digest="f" * 64),
                       lambda values: values[4]["worldBinding"].update(resourceGeneration=2),
                       lambda values: values[2]["composition"]["generations"].update(scripts=True),
                       lambda values: values[2]["composition"].update(digest="a" * 64),
                       lambda values: values[4].update(generation=7)):
            values = heartbeat_samples()
            change(values)
            with self.assertRaises(AssertionError):
                verifier._resume_evidence(*values)


if __name__ == "__main__":
    unittest.main()
