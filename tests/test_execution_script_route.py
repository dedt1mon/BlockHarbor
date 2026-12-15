"""Launcher ownership with explicitly non-executable engine/observer fixtures.

Released bytecode, interpreter behavior and native handles have separate JVM gates.
"""

import copy
import hashlib
import json
import os
from unittest.mock import patch

from launcher import execution_datapack_route as bootstrap
from launcher import execution_script_policy as policy, execution_script_route as route
from launcher import execution_neoforge as neo, run_manifest
from test_execution_neoforge import LOADER_JSON, jar
from test_execution_script_policy import archive, declaration
from test_execution_world_route import WorldFixture


def pin(raw):
    return {"size": len(raw), "sha256": hashlib.sha256(raw).hexdigest(), "sha512": hashlib.sha512(raw).hexdigest()}


class ScriptRouteTests(WorldFixture):
    def setUp(self):
        super().setUp()
        for target in ("socket.create_connection", "socket.socket.connect"):
            self.enterContext(patch(target, side_effect=AssertionError("No network in route ownership fixtures")))
        for symbol, identity, name in (("KUBEJS", "kubejs", "OwnedKubeJS.jar"), ("RHINO", "rhino", "OwnedRhino.jar")):
            raw = archive({"META-INF/neoforge.mods.toml": declaration(identity), "owned-fixture.txt": b"non-executable"})
            (self.instance / "mods" / name).write_bytes(raw)
            self.enterContext(patch.object(policy, symbol, pin(raw)))
        for source, symbol in ((bootstrap.SECURE, "SECURE_SHA256"), (bootstrap.MODLAUNCHER, "MODLAUNCHER_SHA256")):
            path = self.cache / source
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(jar(b"non-executable bootstrap fixture"))
                metadata = self.cache / LOADER_JSON
                value = json.loads(metadata.read_bytes())
                value["libraries"].append({"name": "cpw.mods:modlauncher:11.0.5",
                    "downloads": {"artifact": {"path": source.removeprefix("libraries/")}}})
                metadata.write_text(json.dumps(value), encoding="utf-8")
            self.enterContext(patch.object(bootstrap, symbol, hashlib.sha256(path.read_bytes()).hexdigest()))
        self.script_agent = b"non-executable owned script observer fixture"
        self.enterContext(patch.object(route, "_owned_agent", return_value=self.script_agent))
        self.selected = tuple(f"kubejs/{scope}_scripts/selected.js" for scope in policy.SCOPES)
        for name in self.selected:
            path = self.instance / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"var privateMarker = 'PRIVATE SCRIPT VALUE';\n")

    def capture(self):
        self.capture_calls += 1
        attempt = self.snapshots.capture(self.run, self.profile, 0, self.prepared, shared_paths=self.selected)
        self.capability = attempt.require_mod_inputs(self.prepared)
        return self.capability

    def write_receipt(self, revision, *, sequence=1, generation=2, scope_generation=1, **changes):
        info = revision.manifest["selectedScriptInputs"]
        counts = {name: 0 for name in policy.SCOPES}
        for row in revision.manifest["files"]:
            if row["kind"] == "selected-kubejs-script":
                counts[policy.scope(row["sourcePath"]) ] += 1
        value = {"format": route.RECEIPT_FORMAT, "policy": policy.POLICY,
                 **{key: info[key] for key in ("descriptorSha256", "runId", "profileId", "slot", "snapshotId", "nonce", "unsupportedCount")},
                 "pid": 12345, "sequence": sequence, "generation": generation,
                 "scopes": {name: {"status": "observed", "generation": scope_generation, "selectedCount": count,
                                   "readCount": count, "evaluatedCount": count, "ignoredCount": 0,
                                   "unknownCount": 0, "failedCount": 0, "digest": str(index + 1) * 64}
                            for index, (name, count) in enumerate(counts.items())},
                 "worldBinding": {"status": "unavailable", "worldSessionId": None, "resourceGeneration": None, "serverGeneration": None}}
        value.update(changes)
        (revision.directory / route.RECEIPT).write_text(json.dumps(value), encoding="utf-8")
        return value

    def script_binding(self, revision):
        result = route.bind(revision.directory, revision=revision.manifest, revision_id=revision.revision_id, pid=12345)
        self.assertIsNotNone(result)
        return result

    def test_selected_sources_are_independent_and_world_origin_is_bound(self):
        revision = self.prepare()
        info = revision.manifest["selectedScriptInputs"]
        self.assertEqual(info["selectedCount"], 3)
        self.assertEqual(info["worldAgent"], "a/world-observer.jar")
        self.assertEqual(info["worldAgentSha256"], hashlib.sha256(self.agent).hexdigest())
        self.assertEqual(info["runtimeConsumption"], "unconfirmed")
        self.assertEqual(info["worldAssociation"], "unconfirmed")
        self.assertFalse(revision.manifest["coverage"]["complete"])
        for row in revision.manifest["files"]:
            if row["kind"] != "selected-kubejs-script":
                continue
            source, private = self.instance / row["sourcePath"], revision.directory / "inputs" / row["path"]
            self.assertEqual(source.read_bytes(), private.read_bytes())
            self.assertFalse(os.path.samestat(source.stat(), private.stat()))
            source.unlink()
            self.assertIn(b"PRIVATE SCRIPT VALUE", private.read_bytes())
        self.assertIsNotNone(self.script_binding(revision))
        revision.verify()
        public = json.dumps(revision.manifest["selectedScriptPolicy"])
        self.assertNotIn("PRIVATE SCRIPT VALUE", public)
        self.assertNotIn(str(self.root), public)

    def test_zero_selected_sources_still_requires_installed_engine_discovery(self):
        self.selected = ()
        revision = self.prepare()
        self.assertEqual(revision.manifest["selectedScriptInputs"]["selectedCount"], 0)
        self.assertEqual(revision.manifest["selectedScriptPolicy"]["status"], "partial")
        self.assertIn("script-consumer-unconfirmed", revision.manifest["selectedScriptPolicy"]["reasons"])

    def test_unsupported_selected_path_is_retained_as_explicit_unknown(self):
        path = self.instance / "scripts/selected.zs"
        path.parent.mkdir()
        path.write_text("// explicit unsupported selected source", encoding="utf-8")
        self.selected += ("scripts/selected.zs",)
        revision = self.prepare()
        self.assertEqual(revision.manifest["selectedScriptInputs"]["unsupportedCount"], 1)
        self.assertEqual(revision.manifest["selectedScriptPolicy"]["selectedCount"], 4)

    def test_receipt_requires_post_reader_heartbeat_and_reacquires_after_expiry(self):
        revision = self.prepare()
        binding = self.script_binding(revision)
        self.write_receipt(revision)
        self.assertIsNone(binding.poll(now=10))
        self.write_receipt(revision, sequence=2)
        evidence = binding.poll(now=11)
        self.assertIsNotNone(evidence)
        self.now = 11
        self.assertTrue(binding.unchanged(evidence["readToken"]))
        self.now = 17
        self.assertFalse(binding.unchanged(evidence["readToken"]))
        self.assertIsNone(binding.poll(now=17))
        self.write_receipt(revision, sequence=3)
        self.assertIsNotNone(binding.poll(now=18))
        self.assertFalse(binding.unchanged(evidence["readToken"]))
        restarted = self.script_binding(revision)
        self.assertIsNone(restarted.poll(now=19))

    def test_observed_generation_cannot_rewrite_or_revive_without_scope_advance(self):
        revision = self.prepare()
        binding = self.script_binding(revision)
        self.write_receipt(revision)
        binding.poll(now=10)
        value = self.write_receipt(revision, sequence=2)
        self.assertIsNotNone(binding.poll(now=11))
        changed = copy.deepcopy(value["scopes"])
        changed["server"]["digest"] = "a" * 64
        self.write_receipt(revision, sequence=3, generation=3, scopes=changed)
        self.assertIsNone(binding.poll(now=12))
        self.write_receipt(revision, sequence=4, generation=4)
        self.assertIsNone(binding.poll(now=13))
        self.write_receipt(revision, sequence=5, generation=5, scope_generation=2)
        self.assertIsNotNone(binding.poll(now=14))

    def test_global_rollback_and_private_seed_mutation_revoke_binding(self):
        revision = self.prepare()
        binding = self.script_binding(revision)
        self.write_receipt(revision, sequence=3)
        binding.poll(now=10)
        self.write_receipt(revision, sequence=2)
        self.assertIsNone(binding.poll(now=11))
        self.write_receipt(revision, sequence=4, generation=4, scope_generation=2)
        self.assertIsNone(binding.poll(now=12))
        another = self.script_binding(revision)
        (revision.directory / "inputs/s/0000.script").write_bytes(b"changed private source")
        self.assertIsNone(another.poll(now=13))
        self.assertIsNone(route.bind(revision.directory, revision=revision.manifest, revision_id=revision.revision_id, pid=12345))

    def test_receipt_shape_binding_and_world_generation_are_strict(self):
        revision = self.prepare()
        for changes in ({"nonce": "0" * 32}, {"pid": True}, {"sequence": True}, {"extra": 1},
                        {"worldBinding": {"status": "applied", "worldSessionId": "f" * 32, "resourceGeneration": 4, "serverGeneration": 2}}):
            with self.subTest(changes=changes):
                self.write_receipt(revision, **changes)
                self.assertIsNone(route.receipt(revision.directory, revision=revision.manifest, pid=12345))
        self.write_receipt(revision, worldBinding={"status": "applied", "worldSessionId": "f" * 32, "resourceGeneration": 4, "serverGeneration": 1})
        self.assertEqual(route.receipt(revision.directory, revision=revision.manifest, pid=12345)["worldBinding"]["resourceGeneration"], 4)

    def test_pending_scope_completion_uses_own_generation(self):
        revision = self.prepare()
        binding = self.script_binding(revision)
        scopes = self.write_receipt(revision)["scopes"]
        scopes["server"].update(status="pending", readCount=0, evaluatedCount=0, digest=None)
        self.write_receipt(revision, scopes=scopes)
        binding.poll(now=10)
        self.write_receipt(revision, sequence=2, generation=3)
        result = binding.poll(now=11)
        self.assertIsNotNone(result)
        self.assertEqual(result["scopes"]["server"]["generation"], 1)

    def test_stable_route_does_not_activate_script_observer(self):
        revision = self.prepare(observe_world=False)
        self.assertNotIn("selectedScriptInputs", revision.manifest)
        self.assertFalse((revision.directory / "inputs" / route.AGENT).exists())

    def test_world_agent_changes_revoke_script_association_authority(self):
        revision = self.prepare()
        binding = self.script_binding(revision)
        (revision.directory / "inputs/a/world-observer.jar").write_bytes(b"foreign observer")
        self.assertIsNone(binding.poll(now=10))
        self.assertIsNone(route.bind(revision.directory, revision=revision.manifest, revision_id=revision.revision_id, pid=12345))
