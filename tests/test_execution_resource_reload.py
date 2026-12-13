"""Reject misleading pipeline evidence and preserve private Windows runtime ownership."""

import copy
import base64
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from launcher import execution_java
from tools import smoke_execution_runtime as runtime
from tools import verify_execution_resource_reload as reload


class ResourceReloadEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    @staticmethod
    def evidence():
        # A complete one-run receipt. Tampering retains aggregate success/counts
        # so rejection depends on semantic, origin, type and scope evidence.
        return {"status": "passed", "genuineWorldLoader": True, "genuineReloadableServerResources": True,
                "genuineFunctionLibrary": True, "genuineServerDataEvent": True, "genuineAccessorMixin": True,
                "genuineRepositoryMixin": True, "mixinsBootstrapped": True, "sameTransformingLoader": True,
                "preCompletionObserved": True, "cancelledAfterDrain": True,
                "minecraftModule": "minecraft", "paxiModule": "paxi", "worldLoaderOuterFuture": "completed",
                "genuineServerReloadWrapperDefined": True, "serverReloadWrapperInvoked": False,
                "successOuterFutures": 5, "failureOuterFutures": 1, "cancelledOuterFutures": 1, "ownedReloadEvents": 7,
                "directLoadSpoofsRefused": 3, "directSpoofReceiptUnchanged": True,
                "failedListenerCause": "owned-M1N-listener-failure", "selectedOrder": ["beta.zip", "alpha.zip"], "winnerPack": "alpha.zip",
                "repositorySelectedOrder": ["vanilla", "mod_data", "beta.zip", "alpha.zip"],
                "retainedFunctionCommands": ["say BLOCKHARBOR-M1N-0-ALPHA"],
                "shadowFunctionCommands": ["say BLOCKHARBOR-M1N-0-SHADOW"] * 3,
                "overlayFunctionCommands": ["say BLOCKHARBOR-M1N-0-OVERLAY-ALPHA"] * 4,
                "mixedFunctionCommands": ["say BLOCKHARBOR-M1N-0-BETA"] * 2,
                "retainedManagerInputSnapshots": {
                    "baseline": {"status": "observed", "indices": [-1, -1, 1, 0]},
                    "shadow": {"status": "observed", "indices": [-1, -1, 1, -1]},
                    "overlay": {"status": "observed", "indices": [-1, -1, 1, 0]},
                    "mixed": {"status": "observed", "indices": [-1, -1, 1, -1, 1, -1, -1, -1]},
                    "closed": {"status": "observed", "indices": [-1, -1, -1, -1]}},
                "effectiveResourceSnapshots": ResourceReloadEvidenceTests.effective_evidence(),
                "genuineOverlayComposite": True, "directoryOriginUnverified": True, "wrapperOriginUnverified": True,
                "mixedCompositeOriginUnverified": True, "closedZipOriginUnverified": True,
                "duplicateOccurrencesPreserved": True, "failedAndCancelledOriginsUnchanged": True, "readOnlyOriginQueriesDoNotPublish": True,
                "originCollision": {"samePackId": True, "distinctResourceBytes": True, "selectedRootShadow": True, "coveredRetainedOrigin": False},
                "producerObservation": {"resourcesEnabled": True, "successfulLoads": 5, "failedLoads": 1, "cancelledLoads": 1,
                                        "reloadStarts": 0, "appliedReloads": 0, "failedReloads": 0, "initialCandidates": 0,
                                        "appliedResources": {"status": "unavailable", "generation": None},
                                        "lastSuccessfulLoadSelectedInputs": {"status": "observed", "indices": [-1, -1, -1, -1]}},
                "serverConfigConsumer": ResourceReloadEvidenceTests.server_evidence(),
                "minecraftMainInvoked": False, "worldOpened": False, "fullServerApply": False,
                "fullFmlLifecycle": False, "emptyMinecraftStubs": False}

    @staticmethod
    def effective_evidence():
        value = {mode: {"status": "partial" if mode == "mixed" else "observed", "digest": str(index + 1) * 64,
                        "resourceCount": 0 if mode == "mixed" else 1001, "stackCount": 0 if mode == "mixed" else 1002,
                        "providerCount": 8 if mode == "mixed" else 4, "unknownProviders": int(mode == "mixed")}
                 for index, mode in enumerate(("baseline", "shadow", "overlay", "mixed"))}
        value["closed"] = dict(value["shadow"])
        return value

    @staticmethod
    def server_evidence():
        value = {"status": "passed", "policy": "neoforge-server-accepted-values-v1", "settingCount": 5,
                 "fmlModule": "fml_loader", "consumerModule": "neoforge",
                 "serverIdentityClass": "net.minecraft.client.server.IntegratedServer",
                 "baseDigest": reload._server_digest((False, False, False, "neoforge:default_handler", False)),
                 "correctedDigest": reload._server_digest((True, False, False, "neoforge:default_handler", True)),
                 "reloadedDigest": reload._server_digest((False, True, True, "fixture:custom_handler", False)),
                 "generations": [1, 3, 4, 6], "minecraftMainInvoked": False, "worldOpened": False, "serverThreadStarted": False,
                 "snapshotWait": {"lockHeldNullObserved": True, "completedBeforeRelease": False, "nonNullSamples": 1,
                                  "generationBefore": 4, "generationAfter": 4},
                 "snapshotWaitContract": {"nullSamplesBeforeResult": 2, "unavailableAttempts": 1, "digestMismatchAttempts": 1,
                                          "generationMismatchAttempts": 1, "unexpectedObservedAttempts": 1,
                                          "nullTimeoutAttempts": 1, "failurePhasePreserved": True},
                 "manualAcceptanceLock": {"currentLoadedFetchedUnderLock": True, "contenderQueuedDuringAcceptance": True,
                                          "firstSnapshotUnderLock": True, "contenderAcquiredAfterObservation": True,
                                          "nonNullSamples": 1, "generation": 6},
                 "watcherQuiescence": {"scope": "owned-server-watch-after-genuine-reload", "actualWatcherReloadBeforeRemoval": True,
                                       "freshBarrierDirectory": True, "sameFileSystem": True, "serverWatchRemovedBeforeBarrierWrite": True,
                                       "barrierCallbacksBeforeWrite": 0, "actualBarrierCallbackCompleted": True,
                                       "barrierWatchRemoved": True, "waitedOutsideSharedModLock": True,
                                       "reloadEventsAtBoundary": 1, "manualReloadEvents": 5,
                                       "reloadEventsAfterManualPhases": 6, "unexpectedReloadEvents": 0}}
        value.update(dict.fromkeys(("exactServerSpec", "actualFmlPathSelection", "existingWorldOverride", "actualDefaultCorrection",
                                   "actualWatcherReload", "originalLoadingReloadingUnloadingEvents", "sameOriginalExceptionPreserved",
                                   "directCallbackRefused", "wrongWorldRejected", "closedWorldCannotRevive", "silentMutationInvalidates",
                                   "independentFromCommon", "worldRestartEffectsNotClaimed", "controlledConstructorFreeIdentity",
                                   "manualWorldBinding", "officialAccessTransformersApplied", "levelResourceConstructorPublic",
                                   "clearedServerAcceptanceRefused", "genuineSharedModLock", "busySnapshotDeferred",
                                   "busyWorldHeartbeatUnchanged", "sameGenerationAfterLockRelease", "closureDuringContentionRevokes",
                                   "mutationDuringContentionInvalidates"), True))
        return value

    def test_strict_descriptors_and_function_inputs_survive_windows_text_translation(self):
        source = self.root / "owned-input.bin"
        with zipfile.ZipFile(source, "w") as archive:
            archive.writestr("META-INF/accesstransformer.cfg", b"public owned.nonexecuted.Fixture field\n")
        names = {*reload.discovery.BOOT_NAMES, *reload.discovery.GAME_NAMES,
                 *reload.AT_NAMES,
                 reload.consumer.UNIVERSAL, reload.consumer.SRG, reload.consumer.EXTRA,
                 reload.consumer.PATCHED, reload.consumer.PAXI, reload.consumer.YUNG}
        upstream = {"paths": dict.fromkeys(names, source)}
        instance = self.root / "instance"
        instance.mkdir()

        def translated(path, data, encoding=None, errors=None, newline=None):
            with path.open("w", encoding=encoding, errors=errors, newline="\r\n" if newline is None else newline) as stream:
                return stream.write(data)

        with patch.object(Path, "write_text", translated):
            control = self.root / "control.txt"
            control.write_text("control\n", encoding="ascii")
            self.assertEqual(control.read_bytes(), b"control\r\n")
            prepared = reload._prepare(self.root / "work", upstream, {"datapack": source, "world": source},
                                       {"service": source, "probe": source}, instance, 0)
        for field in ("config", "worldConfig", "order"):
            self.assertNotIn(b"\r", prepared[field].read_bytes())
        self.assertTrue(prepared["config"].read_bytes().startswith(b"BlockHarborExecutionDatapacks/2\n"))
        self.assertTrue(prepared["worldConfig"].read_bytes().startswith(b"BlockHarborExecutionWorld/5\n"))
        world_rows = prepared["worldConfig"].read_bytes().split(b"\n")
        self.assertEqual(len(world_rows), 22)
        self.assertEqual(world_rows[15], ("datapackAgentSHA=" + hashlib.sha256(prepared["agent"].read_bytes()).hexdigest()).encode("ascii"))
        self.assertEqual(world_rows[16], ("datapackConfigSHA=" + hashlib.sha256(prepared["config"].read_bytes()).hexdigest()).encode("ascii"))
        fml = prepared["mapped"]["loader-4.0.45.jar"]
        self.assertEqual(base64.b64decode(world_rows[17].removeprefix(b"fml=")), str(fml).encode("utf-8"))
        self.assertEqual(world_rows[18], ("fmlSHA=" + hashlib.sha256(fml.read_bytes()).hexdigest()).encode("ascii"))
        self.assertEqual(fml.relative_to(prepared["inputs"]).parts[0], "j")
        authority = Path(base64.b64decode(world_rows[19].removeprefix(b"resourceSources=")).decode("utf-8"))
        self.assertEqual(authority, prepared["inputs"] / "a/resource-sources.conf")
        self.assertEqual(world_rows[20], ("resourceSourcesSHA=" + hashlib.sha256(authority.read_bytes()).hexdigest()).encode("ascii"))
        self.assertNotIn(b"\r", authority.read_bytes())
        rows = prepared["config"].read_bytes().decode("ascii").splitlines()
        for index, (path, name, count) in enumerate(zip(prepared["packs"], ("alpha", "beta"), (1, 2))):
            with zipfile.ZipFile(path) as archive:
                member = archive.read(reload.MEMBER)
                overlay = archive.read("o/" + reload.MEMBER)
            self.assertEqual(member, ("say BLOCKHARBOR-M1N-0-" + name.upper() + "\n").encode("ascii") * count)
            self.assertEqual(member, (prepared["root"] / ("expected-" + name + ".txt")).read_bytes())
            self.assertEqual(overlay, (prepared["root"] / ("expected-overlay-" + name + ".txt")).read_bytes())
            self.assertEqual(overlay, ("say BLOCKHARBOR-M1N-0-OVERLAY-" + name.upper() + "\n").encode("ascii") * 4)
            self.assertEqual(rows[11 + index].split("|")[1:], [str(path.stat().st_size), hashlib.sha256(path.read_bytes()).hexdigest()])
        self.assertEqual((prepared["root"] / "expected-shadow.txt").read_bytes(), b"say BLOCKHARBOR-M1N-0-SHADOW\n" * 3)
        self.assertEqual(json.loads(prepared["order"].read_bytes()), {"loadOrder": ["beta.zip", "alpha.zip"]})

    def test_success_and_counts_cannot_replace_actual_semantic_or_outer_future_evidence(self):
        complete = self.evidence()
        self.assertEqual(reload._result(complete, ["beta.zip", "alpha.zip"], 0), complete)
        for field, altered in (("retainedFunctionCommands", ["say AUTHOR-0-ALPHA"]),
                               ("shadowFunctionCommands", ["say BLOCKHARBOR-M1N-0-ALPHA"] * 3),
                               ("worldLoaderOuterFuture", "pending"), ("preCompletionObserved", False),
                               ("cancelledAfterDrain", False), ("failedListenerCause", "unrelated-error"),
                               ("directSpoofReceiptUnchanged", False), ("genuineServerReloadWrapperDefined", False),
                               ("serverReloadWrapperInvoked", True)):
            with self.subTest(field=field):
                value = copy.deepcopy(complete)
                value[field] = altered
                with self.assertRaisesRegex(AssertionError, "exact semantic"):
                    reload._result(value, ["beta.zip", "alpha.zip"], 0)

    def test_same_pack_id_does_not_authorize_coverage_or_world_application(self):
        complete = self.evidence()
        mutations = (
            lambda value: value["originCollision"].update(coveredRetainedOrigin=True),
            lambda value: value["originCollision"].update(distinctResourceBytes=False),
            lambda value: value["producerObservation"].update(cancelledLoads=True),
            lambda value: value["producerObservation"].update(appliedResources={"status": "applied", "generation": 1}),
            lambda value: value.update(worldOpened=True),
            lambda value: value.update(fullServerApply=True),
        )
        for index, mutate in enumerate(mutations):
            with self.subTest(index=index):
                value = copy.deepcopy(complete)
                mutate(value)
                with self.assertRaisesRegex(AssertionError, "non-world evidence"):
                    reload._result(value, ["beta.zip", "alpha.zip"], 0)

    def test_retained_input_evidence_requires_actual_order_occurrences_and_unknown_positions(self):
        complete = self.evidence()
        mutations = (
            lambda value: value["retainedManagerInputSnapshots"]["shadow"].update(indices=[-1, -1, 1, 0]),
            lambda value: value["retainedManagerInputSnapshots"]["baseline"].update(indices=[-1, -1, 0, 1]),
            lambda value: value["retainedManagerInputSnapshots"]["baseline"].update(indices=[-1, -1, True, 0]),
            lambda value: value["retainedManagerInputSnapshots"]["overlay"].update(indices=[-1, -1, 1, -1]),
            lambda value: value["retainedManagerInputSnapshots"]["mixed"].update(indices=[-1, -1, 1, -1, 1, -1, 0, 1]),
            lambda value: value["retainedManagerInputSnapshots"]["mixed"].update(indices=[-1, 1]),
            lambda value: value["retainedManagerInputSnapshots"]["closed"].update(indices=[-1, -1, 1, -1]),
            lambda value: value["producerObservation"].update(lastSuccessfulLoadSelectedInputs={"status": "unavailable", "indices": None}),
            lambda value: value.update(readOnlyOriginQueriesDoNotPublish=False),
            lambda value: value.update(overlayFunctionCommands=value["retainedFunctionCommands"]),
            lambda value: value.update(mixedFunctionCommands=value["retainedFunctionCommands"]),
        )
        for index, mutate in enumerate(mutations):
            with self.subTest(index=index):
                value = copy.deepcopy(complete)
                mutate(value)
                with self.assertRaisesRegex(AssertionError, "exact semantic"):
                    reload._result(value, ["beta.zip", "alpha.zip"], 0)

    def test_published_world_report_requires_exact_run_and_unavailable_generation(self):
        binding = {"runId": "a" * 32, "profileId": "b" * 32, "slot": 0, "snapshotId": "c" * 64, "nonce": "d" * 64}
        complete = {"format": "BlockHarborWorldObservation/5", **binding, "pid": 42, "sequence": 1,
                    "state": "unavailable", "worldSessionId": None, "appliedResources": {"status": "unavailable", "generation": None,
                        "selectedInputs": {"status": "unavailable", "indices": None},
                        "effectiveResources": {"status": "unavailable", "digest": None, "resourceCount": None,
                                               "stackCount": None, "providerCount": None, "unknownProviders": None}},
                    "serverConfig": {"status": "unavailable", "generation": None, "digest": None}}
        self.assertEqual(reload._world_result(complete, binding), complete)
        for field, altered in (("nonce", "e" * 64), ("pid", True), ("format", "BlockHarborWorldObservation/1"),
                               ("worldSessionId", "f" * 32), ("appliedResources", {"status": "applied", "generation": 1})):
            with self.subTest(field=field):
                value = copy.deepcopy(complete)
                value[field] = altered
                with self.assertRaisesRegex(AssertionError, "invalid run binding"):
                    reload._world_result(value, binding)
        complete["appliedResources"]["selectedInputs"] = {"status": "observed", "indices": [-1, -1, 1, 0]}
        with self.assertRaisesRegex(AssertionError, "world/application claim"):
            reload._world_result(complete, binding)

    def test_effective_receipts_require_nonempty_real_resources_and_explicit_unknowns(self):
        complete = self.effective_evidence()
        self.assertEqual(reload._effective_snapshots(complete), complete)
        for mode, field, altered in (("baseline", "resourceCount", 0), ("baseline", "resourceCount", True),
                                     ("shadow", "unknownProviders", 1), ("mixed", "status", "observed"),
                                     ("mixed", "resourceCount", 1), ("overlay", "digest", "../bad"),
                                     ("closed", "digest", "e" * 64), ("baseline", "digest", "2" * 64)):
            with self.subTest(mode=mode, field=field):
                value = copy.deepcopy(complete)
                value[mode][field] = altered
                with self.assertRaises(AssertionError):
                    reload._effective_snapshots(value)

    def test_independent_catalog_validation_hashes_actual_bytes_and_unknown_policy(self):
        directory = self.root / "resources"
        (directory / "catalogs").mkdir(parents=True)
        (directory / "containers").mkdir()
        content = b"say ACTUAL\n"
        digest = hashlib.sha256(content).hexdigest()
        blob = directory / "containers" / (digest + ".bin")
        blob.write_bytes(content)
        source = {"provider": 0, "sha256": digest, "size": len(content)}
        value = {"format": "BlockHarborEffectiveResources/2", "policy": "minecraft-1.21.1-neoforge-21.1.267-server-data-v1",
                 "containers": [{"sha256": digest, "size": len(content)}],
                 "blobs": [{"sha256": digest, "size": len(content), "containerSha256": digest, "offset": 0}],
                 "providers": [{"kind": "copied-zip", "digest": "b" * 64}],
                 "resources": [{"key": "owned:function/probe.mcfunction", "stack": [source], "winner": dict(source)}]}

        def publish(catalog):
            raw = (json.dumps(catalog, ensure_ascii=True, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")
            hash_value = hashlib.sha256(raw).hexdigest()
            (directory / "catalogs" / (hash_value + ".json")).write_bytes(raw)
            return {"status": "observed", "digest": hash_value, "resourceCount": 1, "stackCount": 1, "providerCount": 1, "unknownProviders": 0}

        receipt = publish(value)
        self.assertEqual(reload._catalog({"root": self.root}, receipt)[2], {digest: content})
        blob.write_bytes(b"say FORGED\n")
        with self.assertRaisesRegex(AssertionError, "carrier hash/size"):
            reload._catalog({"root": self.root}, receipt)
        blob.write_bytes(content)
        value["providers"][0] = {"kind": "unknown", "digest": None}
        receipt = publish(value)
        receipt.update(status="partial", unknownProviders=1)
        with self.assertRaisesRegex(AssertionError, "Unknown providers"):
            reload._catalog({"root": self.root}, receipt)

    def test_packed_catalog_validates_each_slice_with_overlap_gaps_and_empty_carrier(self):
        directory = self.root / "resources"
        (directory / "catalogs").mkdir(parents=True)
        (directory / "containers").mkdir()
        raw = b"ab"
        carrier = hashlib.sha256(raw).hexdigest()
        (directory / "containers" / (carrier + ".bin")).write_bytes(raw)
        value = {"format": "BlockHarborEffectiveResources/2", "policy": "minecraft-1.21.1-neoforge-21.1.267-server-data-v1",
                 "containers": [{"sha256": carrier, "size": len(raw)}], "blobs": [],
                 "providers": [{"kind": "copied-zip", "digest": "b" * 64}], "resources": []}
        expected = {}
        for index, (data, offset) in enumerate(((b"", 2), (b"a", 0), (b"b", 1), (b"ab", 0))):
            digest = hashlib.sha256(data).hexdigest()
            expected[digest] = data
            value["blobs"].append({"sha256": digest, "size": len(data), "containerSha256": carrier, "offset": offset})
            source = {"provider": 0, "sha256": digest, "size": len(data)}
            value["resources"].append({"key": f"owned:{index}", "stack": [source], "winner": dict(source)})
        value["blobs"].sort(key=lambda row: row["sha256"])

        def verify(catalog):
            encoded = (json.dumps(catalog, ensure_ascii=True, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")
            digest = hashlib.sha256(encoded).hexdigest()
            (directory / "catalogs" / (digest + ".json")).write_bytes(encoded)
            receipt = {"status": "observed", "digest": digest, "resourceCount": len(catalog["resources"]),
                       "stackCount": sum(len(row["stack"]) for row in catalog["resources"]), "providerCount": 1, "unknownProviders": 0}
            return reload._catalog({"root": self.root}, receipt)[2]

        self.assertEqual(verify(value), expected)
        gapped = copy.deepcopy(value)
        gapped["resources"] = gapped["resources"][2:3]
        gapped["blobs"] = [row for row in gapped["blobs"] if row["sha256"] == hashlib.sha256(b"b").hexdigest()]
        self.assertEqual(verify(gapped), {hashlib.sha256(b"b").hexdigest(): b"b"})
        mutations = (
            lambda item: item["blobs"][0].update(offset=True),
            lambda item: item["blobs"][0].update(size=True),
            lambda item: item["blobs"][0].update(offset=3),
            lambda item: item["blobs"][0].update(containerSha256="../escape"),
            lambda item: item["containers"][0].update(size=True),
            lambda item: item["containers"][0].update(size=8 * 1024 * 1024 + 1),
            lambda item: item["containers"][0].update(extra=True),
            lambda item: item["blobs"].reverse(),
            lambda item: item["blobs"].append(dict(item["blobs"][0])),
            lambda item: item["resources"].pop(),
            lambda item: item["blobs"].pop(),
            lambda item: item.update(blobs=item["blobs"] * 16385),
        )
        for index, mutate in enumerate(mutations):
            with self.subTest(mutation=index):
                changed = copy.deepcopy(value)
                mutate(changed)
                with self.assertRaises(AssertionError):
                    verify(changed)
        wrong_slice = copy.deepcopy(value)
        next(row for row in wrong_slice["blobs"] if row["sha256"] == hashlib.sha256(b"a").hexdigest())["offset"] = 1
        with self.assertRaisesRegex(AssertionError, "blob hash/size"):
            verify(wrong_slice)
        empty = hashlib.sha256(b"").hexdigest()
        (directory / "containers" / (empty + ".bin")).write_bytes(b"")
        extra = copy.deepcopy(value)
        extra["containers"].append({"sha256": empty, "size": 0})
        extra["containers"].sort(key=lambda row: row["sha256"])
        with self.assertRaisesRegex(AssertionError, "inventory ordering/reference"):
            verify(extra)
        empty_only = copy.deepcopy(value)
        empty_only["containers"] = [{"sha256": empty, "size": 0}]
        empty_only["blobs"] = [{"sha256": empty, "size": 0, "containerSha256": empty, "offset": 0}]
        empty_only["resources"] = empty_only["resources"][:1]
        self.assertEqual(verify(empty_only), {empty: b""})

    def test_server_consumer_receipt_requires_actual_values_generations_and_explicit_fixture_scope(self):
        complete = self.server_evidence()
        self.assertEqual(reload._server_result(complete), complete)
        mutations = (
            lambda value: value.update(generations=[True, 3, 4, 6]),
            lambda value: value.update(generations=[1, 3, 3, 6]),
            lambda value: value.update(generations=[1, 3, 4, 9_007_199_254_740_992]),
            lambda value: value.update(baseDigest=value["correctedDigest"]),
            lambda value: value.update(actualWatcherReload=False),
            lambda value: value.update(sameOriginalExceptionPreserved=False),
            lambda value: value.update(worldRestartEffectsNotClaimed=False),
            lambda value: value.update(manualWorldBinding=False),
            lambda value: value.update(serverThreadStarted=True),
            lambda value: value.update(worldOpened=True),
            lambda value: value.update(consumerModule="owned-fake-spec"),
            lambda value: value.update(settingCount=True),
            lambda value: value.update(genuineSharedModLock=False),
            lambda value: value.update(busySnapshotDeferred=False),
            lambda value: value.update(busyWorldHeartbeatUnchanged=False),
            lambda value: value.update(sameGenerationAfterLockRelease=False),
            lambda value: value.update(closureDuringContentionRevokes=False),
            lambda value: value.update(mutationDuringContentionInvalidates=False),
        )
        for index, mutate in enumerate(mutations):
            with self.subTest(index=index):
                invalid = copy.deepcopy(complete)
                mutate(invalid)
                with self.assertRaisesRegex(AssertionError, "SERVER consumer"):
                    reload._server_result(invalid)

    def test_server_wait_requires_real_null_deferral_and_unchanged_first_non_null_generation(self):
        complete = self.server_evidence()
        for field, altered in (("lockHeldNullObserved", False), ("completedBeforeRelease", True),
                               ("nonNullSamples", 2), ("nonNullSamples", True),
                               ("generationBefore", 3), ("generationAfter", 6)):
            with self.subTest(field=field, altered=altered):
                value = copy.deepcopy(complete)
                value["snapshotWait"][field] = altered
                with self.assertRaisesRegex(AssertionError, "SERVER consumer"):
                    reload._server_result(value)
        complete.pop("snapshotWait")
        with self.assertRaisesRegex(AssertionError, "SERVER consumer"):
            reload._server_result(complete)

    def test_server_wait_contract_cannot_retry_non_null_states_or_omit_bounded_phase_failure(self):
        complete = self.server_evidence()
        for field, altered in (("nullSamplesBeforeResult", 0), ("unavailableAttempts", 2),
                               ("digestMismatchAttempts", 2), ("generationMismatchAttempts", 2),
                               ("unexpectedObservedAttempts", 2), ("nullTimeoutAttempts", 0),
                               ("nullTimeoutAttempts", True), ("failurePhasePreserved", False)):
            with self.subTest(field=field, altered=altered):
                value = copy.deepcopy(complete)
                value["snapshotWaitContract"][field] = altered
                with self.assertRaisesRegex(AssertionError, "SERVER consumer"):
                    reload._server_result(value)
        complete.pop("snapshotWaitContract")
        with self.assertRaisesRegex(AssertionError, "SERVER consumer"):
            reload._server_result(complete)

    def test_manual_server_acceptance_retains_real_lock_through_first_snapshot(self):
        complete = self.server_evidence()
        for field, altered in (("currentLoadedFetchedUnderLock", False), ("contenderQueuedDuringAcceptance", False),
                               ("firstSnapshotUnderLock", False), ("contenderAcquiredAfterObservation", False),
                               ("nonNullSamples", 2), ("nonNullSamples", True), ("generation", 4), ("generation", 7)):
            with self.subTest(field=field, altered=altered):
                value = copy.deepcopy(complete)
                value["manualAcceptanceLock"][field] = altered
                with self.assertRaisesRegex(AssertionError, "SERVER consumer"):
                    reload._server_result(value)
        complete.pop("manualAcceptanceLock")
        with self.assertRaisesRegex(AssertionError, "SERVER consumer"):
            reload._server_result(complete)

    def test_server_watcher_quiescence_requires_real_post_removal_callback(self):
        complete = self.server_evidence()
        for field, altered in (("scope", "all-file-watchers"), ("actualWatcherReloadBeforeRemoval", False),
                               ("freshBarrierDirectory", False), ("sameFileSystem", False),
                               ("serverWatchRemovedBeforeBarrierWrite", False), ("barrierCallbacksBeforeWrite", 1),
                               ("barrierCallbacksBeforeWrite", False), ("actualBarrierCallbackCompleted", False),
                               ("barrierWatchRemoved", False), ("waitedOutsideSharedModLock", False)):
            with self.subTest(field=field, altered=altered):
                value = copy.deepcopy(complete)
                value["watcherQuiescence"][field] = altered
                with self.assertRaisesRegex(AssertionError, "SERVER consumer"):
                    reload._server_result(value)
        complete.pop("watcherQuiescence")
        with self.assertRaisesRegex(AssertionError, "SERVER consumer"):
            reload._server_result(complete)

    def test_server_manual_negative_phases_reject_any_extra_reload_acceptance(self):
        complete = self.server_evidence()
        drained_duplicate = copy.deepcopy(complete)
        drained_duplicate["watcherQuiescence"].update(reloadEventsAtBoundary=2, reloadEventsAfterManualPhases=7)
        self.assertEqual(reload._server_result(drained_duplicate), drained_duplicate)
        for field, altered in (("reloadEventsAtBoundary", 0), ("reloadEventsAtBoundary", True),
                               ("reloadEventsAtBoundary", 9_007_199_254_740_987), ("manualReloadEvents", 4),
                               ("manualReloadEvents", 6), ("reloadEventsAfterManualPhases", 7),
                               ("unexpectedReloadEvents", 1), ("unexpectedReloadEvents", False)):
            with self.subTest(field=field, altered=altered):
                value = copy.deepcopy(complete)
                value["watcherQuiescence"][field] = altered
                with self.assertRaisesRegex(AssertionError, "SERVER consumer"):
                    reload._server_result(value)

    def test_sequential_windows_reload_helpers_preserve_existing_shared_runtime_image(self):
        # Exercise the actual eager-mkdir managed-image implementation, not a
        # fake runtime factory. Reusing TEMP/runtime-cache reproduces Win183 on
        # any host; each invocation must instead own a separate container/w.
        parent = self.root / "TEMP"
        parent.mkdir()
        artifacts = self.root / "runtime-artifacts"
        artifacts.mkdir()
        raw = b"owned non-executable runtime fixture"
        sha1 = hashlib.sha1(raw, usedforsecurity=False).hexdigest()
        sha256 = hashlib.sha256(raw).hexdigest()
        (artifacts / sha256).write_bytes(raw)
        catalog = {"root": "runtime/java-runtime-delta/windows-x64/java-runtime-delta", "version": "owned-fixture",
                   "platform": "windows-x64", "manifest": "owned-fixture", "executable": "bin/java.exe",
                   "directories": ["bin"], "files": [{"path": "bin/java.exe", "size": len(raw), "sha1": sha1,
                      "sha256": sha256, "url": "https://piston-data.mojang.com/v1/objects/" + sha1 + "/java.exe"}]}
        previous = runtime._managed_image(parent / "runtime-cache", artifacts, catalog)
        marker = previous / "earlier-helper.txt"
        marker.write_bytes(b"preserve earlier helper")
        original_temporary = tempfile.TemporaryDirectory
        original_runtime = reload.native._runtime
        containers, images = [], []

        def temporary(*args, **kwargs):
            kwargs["dir"] = parent
            value = original_temporary(*args, **kwargs)
            containers.append(Path(value.name).resolve())
            return value

        def prepare(java, work, cache, supplied):
            executable, _details = original_runtime(java, work, cache, supplied)
            image = Path(executable).parent.parent
            self.assertEqual(work, containers[-1] / "w")
            self.assertEqual(image, containers[-1] / "runtime-cache" / catalog["root"])
            images.append(image)
            raise RuntimeError("stop after actual owned runtime preparation")

        upstream = {key: [] for key in ("upstream", "processed", "classes", "installer")}
        with patch.object(reload.tempfile, "TemporaryDirectory", side_effect=temporary), \
                patch.object(reload.sys, "platform", "win32"), \
                patch.object(execution_java, "catalog", return_value=catalog), \
                patch.object(reload.consumer, "_upstream", return_value=upstream), \
                patch.object(reload, "_official_at", return_value={}), \
                patch.object(reload, "_class_pins", return_value=[]), \
                patch.object(reload.discovery, "_class_pins", return_value=[]), \
                patch.object(reload, "_compile", return_value={}), \
                patch.object(reload, "_agents", return_value=({}, {})), \
                patch.object(reload.native, "_runtime", side_effect=prepare):
            for index in range(2):
                with self.assertRaisesRegex(RuntimeError, "actual owned runtime preparation"):
                    reload.verify("unused-compiler", self.root / f"report-{index}.json", self.root / "unused-inputs",
                                  runtime_artifact_cache=artifacts)
                self.assertEqual(marker.read_bytes(), b"preserve earlier helper")
                self.assertFalse(containers[-1].exists())
        self.assertEqual(len(images), 2)
        self.assertNotEqual(images[0], images[1])
        self.assertFalse(any(path.exists() for path in images))
        self.assertEqual((previous / "bin/java.exe").read_bytes(), raw)

    def test_supplied_runtime_is_measured_separately_and_never_reported_as_private_cache(self):
        work = self.root / "container/w"
        work.mkdir(parents=True)
        external = self.root / "supplied-image"
        executable = external / "bin/java.exe"
        executable.parent.mkdir(parents=True)
        executable.write_bytes(b"non-executable path fixture")
        placement = {"kind": "supplied-ascii-root", "canonicalImageRoot": str(external), "canonicalExecutable": str(executable)}
        evidence = reload._path_bounds(work, {"kind": "pinned-managed-image", "placement": placement}, executable)
        self.assertFalse(evidence["privateRuntimeCacheParent"])
        self.assertTrue(evidence["runtime"]["boundsChecked"])
        self.assertEqual(evidence["runtime"]["placement"], "supplied-ascii-root")
        self.assertEqual(evidence["runtime"]["maximumFileUtf16"], len(str(executable).encode("utf-16-le")) // 2)
        self.assertEqual(evidence["workspace"]["maximumFileUtf16"], 0)
        (work.parent / "runtime-cache").mkdir()
        placement["kind"] = "ascii-sibling-temporary-root"
        with self.assertRaisesRegex(AssertionError, "actual verified image"):
            reload._path_bounds(work, {"kind": "pinned-managed-image", "placement": placement}, executable)

    @staticmethod
    def mod_evidence():
        def content(raw):
            return {"size": len(raw), "sha256": hashlib.sha256(raw).hexdigest(), "bytesBase64": base64.b64encode(raw).decode("ascii")}
        original, overlay = content(reload.MOD_ORIGINAL), content(reload.MOD_OVERLAY)
        value = {"status": "passed", "key": reload.MOD_KEY, "archive": dict(reload.MOD_ARCHIVE),
                 "snapshots": {mode: {"status": "partial" if mode == "foreign" else "observed", "digest": str(index + 1) * 64,
                     "resourceCount": 0 if mode == "foreign" else 720, "stackCount": 0 if mode == "foreign" else 721 if mode == "overlay" else 720,
                     "providerCount": 2 if mode == "overlay" else 1, "unknownProviders": int(mode == "foreign")}
                     for index, mode in enumerate(("retained", "overlay", "foreign"))},
                 "reads": {"retained": {"stack": [original], "winner": original},
                           "overlay": {"stack": [original, overlay], "winner": overlay},
                           "foreign": {"stack": [original], "winner": original}}}
        value.update(dict.fromkeys(("actualJarContents", "actualUnionPath", "actualPathPackResources", "actualResourceLookups",
                                   "copiedOverlayZip", "identicalForeignArchive", "foreignConsumerReadPreserved", "controlledProviderConstruction",
                                   "controlledCapture", "successfulLoadObservationUnchanged", "worldReportUnchanged"), True))
        value.update(dict.fromkeys(("stockModDiscovery", "minecraftMainInvoked", "worldOpened", "fullServerApply"), False))
        return value

    def test_retained_mod_receipt_requires_actual_bytes_foreign_refusal_and_controlled_scope(self):
        complete = self.mod_evidence()
        self.assertEqual(reload._retained_mod_result(complete), complete)
        changes = (
            lambda v: v.update(stockModDiscovery=True),
            lambda v: v.update(controlledCapture=False),
            lambda v: v.update(successfulLoadObservationUnchanged=False),
            lambda v: v["archive"].update(sha256="f" * 64),
            lambda v: v["reads"]["foreign"]["winner"].update(bytesBase64=base64.b64encode(b"forged").decode()),
            lambda v: v["reads"]["overlay"]["stack"].reverse(),
            lambda v: v["snapshots"]["foreign"].update(status="observed"),
            lambda v: v["snapshots"]["retained"].update(providerCount=True),
            lambda v: v["snapshots"]["overlay"].update(stackCount=720),
        )
        for change in changes:
            value = copy.deepcopy(complete)
            change(value)
            with self.subTest(change=change), self.assertRaises(AssertionError):
                reload._retained_mod_result(value)

    def owned_mod_catalogs(self, *, changed_tail=False, changed_provider=False):
        # A tiny owned archive replaces only the external pin in this unit
        # fixture. All archive reads, real JSON/catalog/container hashes and
        # source-byte comparisons use the production verifier implementation.
        source = {reload.MOD_KEY: reload.MOD_ORIGINAL}
        source.update({f"owned:tags/block/item_{i:03}.json": ('{"values":["owned:item_' + str(i) + '"]}\n').encode()
                       for i in range(719)})
        archive = self.root / "owned-mod.jar"
        with zipfile.ZipFile(archive, "w") as output:
            for key, raw in source.items():
                output.writestr("data/" + key.replace(":", "/", 1), raw)
        pin = {"size": archive.stat().st_size, "sha256": hashlib.sha256(archive.read_bytes()).hexdigest()}
        inventory = [{"key": key, "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()} for key, raw in sorted(source.items())]
        self.enterContext(patch.object(reload, "MOD_ARCHIVE", pin))
        self.enterContext(patch.object(reload, "MOD_INVENTORY_SHA256", reload._mod_inventory(inventory)))
        overlay_file = self.root / "mod-overlay.zip"
        overlay_file.write_bytes(reload._mod_overlay_bytes())
        provider_digest = hashlib.sha256(("BlockHarborResourceArchivePaths/1\n/\n" + str(pin["size"])
                                          + ":" + pin["sha256"] + "\n").encode()).hexdigest()
        directory = self.root / "resources"
        (directory / "catalogs").mkdir(parents=True)
        (directory / "containers").mkdir()
        result = self.mod_evidence()
        for mode, receipt in result["snapshots"].items():
            providers = [{"kind": "unknown", "digest": None}] if mode == "foreign" else [
                {"kind": "retained-archive", "digest": "f" * 64 if changed_provider else provider_digest}]
            if mode == "overlay":
                providers.append({"kind": "copied-zip", "digest": hashlib.sha256(overlay_file.read_bytes()).hexdigest()})
            rows, content, offsets, logical = [], bytearray(), {}, {}
            if mode != "foreign":
                for key, raw in sorted(source.items()):
                    if changed_tail and key == "owned:tags/block/item_718.json":
                        raw = b'{"values":["owned:forged_tail"]}\n'
                    stack = []
                    values = [raw, reload.MOD_OVERLAY] if mode == "overlay" and key == reload.MOD_KEY else [raw]
                    for index, data in enumerate(values):
                        digest = hashlib.sha256(data).hexdigest()
                        if digest not in offsets:
                            offsets[digest] = len(content)
                            content.extend(data)
                            logical[digest] = data
                        stack.append({"provider": index, "sha256": digest, "size": len(data)})
                    rows.append({"key": key, "stack": stack, "winner": dict(stack[-1])})
            carrier = hashlib.sha256(content).hexdigest()
            catalog = {"format": "BlockHarborEffectiveResources/2", "policy": "minecraft-1.21.1-neoforge-21.1.267-server-data-v1",
                       "providers": providers, "resources": rows,
                       "containers": [{"sha256": carrier, "size": len(content)}] if content else [],
                       "blobs": [{"sha256": digest, "size": len(data), "containerSha256": carrier, "offset": offsets[digest]}
                                 for digest, data in sorted(logical.items())]}
            raw = (json.dumps(catalog, sort_keys=True, separators=(",", ":")) + "\n").encode()
            receipt["digest"] = hashlib.sha256(raw).hexdigest()
            (directory / "catalogs" / (receipt["digest"] + ".json")).write_bytes(raw)
            if content:
                (directory / "containers" / (carrier + ".bin")).write_bytes(content)
        return {"root": self.root, "mapped": {reload.consumer.UNIVERSAL: archive}}, result

    def test_retained_mod_catalog_checks_every_source_byte_and_keeps_raw_evidence(self):
        prepared, result = self.owned_mod_catalogs()
        verified = reload._retained_mod_catalogs(prepared, result)
        self.assertEqual(verified["snapshots"]["retained"]["resourceCount"], 720)
        self.assertEqual(verified["snapshots"]["overlay"]["stackCount"], 721)
        self.assertEqual(verified["snapshots"]["foreign"]["providerKinds"], ["unknown"])
        self.assertEqual(hashlib.sha256(base64.b64decode(verified["snapshots"]["retained"]["catalogBase64"], validate=True)).hexdigest(),
                         result["snapshots"]["retained"]["digest"])
        carriers = {entry["sha256"] for mode in verified["snapshots"].values()
                    for entry in json.loads(base64.b64decode(mode["catalogBase64"]))["containers"]}
        self.assertEqual(carriers, verified["containersBase64"].keys())
        with patch.object(Path, "open", side_effect=AssertionError("Offline verification must not read any original source")):
            self.assertEqual(reload._retained_mod_payload(result, verified), verified)

    def test_correct_hashes_cannot_hide_a_changed_late_mod_resource_or_forged_provider_digest(self):
        for field in ("changed_tail", "changed_provider"):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as temporary:
                self.root = Path(temporary)
                prepared, result = self.owned_mod_catalogs(**{field: True})
                with self.assertRaisesRegex(AssertionError, "source bytes|provider order/digests"):
                    reload._retained_mod_catalogs(prepared, result)

    def test_offline_mod_payload_refuses_corrupt_missing_and_unused_carriers_or_summary_only_claims(self):
        prepared, result = self.owned_mod_catalogs()
        payload = reload._retained_mod_catalogs(prepared, result)
        digest = next(iter(payload["containersBase64"]))
        extra = b"unreferenced retained bytes"
        changes = (
            lambda v: v["containersBase64"].update({digest: base64.b64encode(b"corrupt").decode()}),
            lambda v: v["containersBase64"].pop(digest),
            lambda v: v.update(containersBase64=dict(sorted({**v["containersBase64"], hashlib.sha256(extra).hexdigest(): base64.b64encode(extra).decode()}.items()))),
            lambda v: v["snapshots"]["retained"].update(resourceCount=719),
            lambda v: v["snapshots"]["retained"].update(allCatalogAndBlobHashesVerified=1),
            lambda v: v["snapshots"]["foreign"].update(providerKinds=["retained-archive"]),
        )
        for change in changes:
            value = copy.deepcopy(payload)
            change(value)
            with self.subTest(change=change), self.assertRaises(AssertionError):
                reload._retained_mod_payload(result, value)

    def test_offline_mod_payload_rejects_rehashed_tail_resource_even_when_target_json_is_correct(self):
        prepared, result = self.owned_mod_catalogs(changed_tail=True)
        directory = prepared["root"] / "resources"
        payload = {"snapshots": {}, "containersBase64": {}}
        for mode, receipt in result["snapshots"].items():
            raw = (directory / "catalogs" / (receipt["digest"] + ".json")).read_bytes()
            catalog = json.loads(raw)
            payload["snapshots"][mode] = {
                "catalogSha256": receipt["digest"], "providerKinds": [p["kind"] for p in catalog["providers"]],
                "resourceCount": receipt["resourceCount"], "stackCount": receipt["stackCount"],
                "pinnedModInventorySha256": reload.MOD_INVENTORY_SHA256 if mode != "foreign" else None,
                "allCatalogAndBlobHashesVerified": True, "originalConsumerBytesVerified": True,
                "catalogBase64": base64.b64encode(raw).decode()}
            for entry in catalog["containers"]:
                payload["containersBase64"][entry["sha256"]] = base64.b64encode((directory / "containers" / (entry["sha256"] + ".bin")).read_bytes()).decode()
        payload["containersBase64"] = dict(sorted(payload["containersBase64"].items()))
        with self.assertRaisesRegex(AssertionError, "720-key source inventory"):
            reload._retained_mod_payload(result, payload)


if __name__ == "__main__":
    unittest.main()
