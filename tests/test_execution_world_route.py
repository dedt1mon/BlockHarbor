"""Real revision preparation with explicitly non-executable observer fixtures."""

import base64
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

from launcher import execution_lifecycle as leases, execution_neoforge as neo
from launcher import execution_revision as revisions, execution_world_route as route
from launcher import run_manifest, run_world_observation as observations
import test_execution_mod_revision as mod_tests


def unavailable_inputs():
    return {"status": "unavailable", "verifiedCount": None, "unverifiedPackCount": None, "digest": None}


class WorldFixture(unittest.TestCase):
    fixture = mod_tests.ExecutionModRevisionTests.fixture
    begin = mod_tests.ExecutionModRevisionTests.begin
    command = mod_tests.ExecutionModRevisionTests.command

    def capture(self):
        self.capture_calls += 1
        self.assertTrue(list((self.lease.directory / "inputs/j").rglob("*.jar")))
        attempt = self.snapshots.capture(self.run, self.profile, 0, self.prepared,
            datapack_paths=getattr(self, "datapack_paths", ()), shared_paths=getattr(self, "datapack_shared_paths", ()))
        return attempt.require_mod_inputs(self.prepared)

    def enable_datapacks(self, count=2, *, ordered=False):
        from launcher import execution_datapack_route as datapacks
        from test_execution_neoforge import LOADER_JSON, jar
        from test_run_datapack_integration import pack_bytes
        for symbol, name in (("PAXI", "OwnedPaxi.jar"), ("YUNG", "OwnedYung.jar")):
            raw = jar(("non-executable provider fixture " + symbol).encode())
            (self.instance / "mods" / name).write_bytes(raw)
            self.enterContext(patch.object(datapacks, symbol, {"size": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(), "sha512": hashlib.sha512(raw).hexdigest()}))
        for source, symbol in ((datapacks.SECURE, "SECURE_SHA256"), (datapacks.MODLAUNCHER, "MODLAUNCHER_SHA256")):
            path = self.cache / source
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(jar(b"non-executable modlauncher fixture"))
                metadata = self.cache / LOADER_JSON
                value = json.loads(metadata.read_text())
                value["libraries"].append({"name": "cpw.mods:modlauncher:11.0.5",
                    "downloads": {"artifact": {"path": source.removeprefix("libraries/")}}})
                metadata.write_text(json.dumps(value), encoding="utf-8")
            self.enterContext(patch.object(datapacks, symbol, hashlib.sha256(path.read_bytes()).hexdigest()))
        self.datapack_agent = b"owned non-executable datapack provenance fixture"
        self.datapack_catalog = self.root / "owned-datapack-fixture"
        agent = self.datapack_catalog / datapacks.AGENT_SOURCE
        agent.parent.mkdir(parents=True, exist_ok=True)
        agent.write_bytes(self.datapack_agent)
        metadata = self.datapack_catalog / "launcher/execution_datapack_agent.json"
        metadata.parent.mkdir(parents=True, exist_ok=True)
        metadata.write_text(json.dumps({"format": "BlockHarborExecutionDatapackAgent/1", "javaRelease": 21,
            "file": datapacks.AGENT_SOURCE, "size": len(self.datapack_agent),
            "sha256": hashlib.sha256(self.datapack_agent).hexdigest(),
            "sha512": hashlib.sha512(self.datapack_agent).hexdigest(),
            "sourceSha256": {"non-executable-fixture.java": "0" * 64}}), encoding="utf-8")
        self.enterContext(patch.object(datapacks, "__file__", str(self.datapack_catalog / "launcher/execution_datapack_route.py")))
        self.datapack_paths = tuple(f"config/paxi/datapacks/input-{index:02d}.zip" for index in range(count))
        for name in self.datapack_paths:
            path = self.instance / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(pack_bytes(name))
        if ordered:
            self.datapack_shared_paths = (datapacks.ORDER_SOURCE,)
            (self.instance / datapacks.ORDER_SOURCE).write_text(json.dumps({
                "loadOrder": [name.rsplit("/", 1)[1] for name in reversed(self.datapack_paths)]}), encoding="utf-8")

    def setUp(self):
        mod_tests.ExecutionModRevisionTests.setUp(self)
        self.agent = b"owned non-executable world observer unit fixture"
        data = b"explicit non-executable ClientHooks unit fixture"
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr(route.PRODUCER_CLASS, data)
        producer = output.getvalue()
        (self.cache / route.PRODUCER).write_bytes(producer)
        self.enterContext(patch.object(route, "PRODUCER_SHA256", hashlib.sha256(producer).hexdigest()))
        self.enterContext(patch.object(route, "PRODUCER_SIZE", len(producer)))
        self.enterContext(patch.object(route, "PRODUCER_CLASS_SHA256", hashlib.sha256(data).hexdigest()))
        self.enterContext(patch.object(route, "_owned_agent", return_value=(self.agent, route.AGENT_SOURCE)))
        self.enterContext(patch.object(observations.WorldObservations, "_owned_agent", return_value=self.agent))
        self.now = 100.0
        self.enterContext(patch.object(observations.time, "monotonic", side_effect=lambda: self.now))

    def prepare(self, *, observe_world=True):
        return revisions.prepare(self.lease.directory, self.cache, self.command,
                                 runtime=dict(neo.RUNTIME), environment={}, managed_java=True,
                                 mod_capture=self.capture, observe_world=observe_world)

    def next_run(self):
        self.run = secrets.token_hex(16)
        self.lease = self.begin(self.run)

    def bind(self, revision, *, pid=12345, birth="54321"):
        # The production native handoff is exercised; no second process journal.
        self.lease._row["owner"] = {"pid": os.getpid(), "birth": "100"}
        leases.atomic_json(self.lease.directory / leases.MARKER, self.lease._row)
        self.lease.arm_suspended(revision, runtime_image=True, mod_inputs=True)
        process = SimpleNamespace(pid=pid, identity={"pid": pid, "birth": birth}, poll=lambda: None)
        self.lease.bind_suspended(process)
        self.active = {"runId": self.run, "profile": self.profile, "slot": 0, "session": "c" * 24,
                       "stage": "game", "process": process.identity, "processAlive": True,
                       "ownerLive": True}
        self.enterContext(patch.object(leases, "_probe", return_value="alive"))
        return self.active

    def report(self, revision, *, sequence=1, state="menu", world=None, **changes):
        info = revision.manifest["worldObservation"]
        config = (revision.directory / "inputs" / route.CONFIG).read_bytes()
        value = {"format": route._REPORT_FORMATS[info["policy"]], "runId": info["runId"], "profileId": info["profileId"],
                 "slot": info["slot"], "snapshotId": info["snapshotId"],
                 "nonce": route.decode_config(revision.directory, config, info),
                 "pid": self.active["process"]["pid"], "sequence": sequence,
                 "state": state, "worldSessionId": world}
        if info["policy"] != route.LEGACY_POLICY:
            value["appliedResources"] = {"status": "unavailable", "generation": None}
        if info["policy"] in route.SERVER_CONFIG_POLICIES:
            value["serverConfig"] = {"status": "unavailable", "generation": None, "digest": None}
        value.update(changes)
        resource = value.get("appliedResources")
        if (info["policy"] in route.PROVENANCE_POLICIES and isinstance(resource, dict)
                and set(resource) == {"status", "generation"}):
            value["appliedResources"] = {**resource, "selectedInputs": {"status": "unavailable", "indices": None}}
        resource = value.get("appliedResources")
        if info["policy"] == route.EFFECTIVE_POLICY and isinstance(resource, dict) and "effectiveResources" not in resource:
            value["appliedResources"] = {**resource, "effectiveResources": {"status": "unavailable", "digest": None,
                "resourceCount": None, "stackCount": None, "providerCount": None, "unknownProviders": None}}
        path = revision.directory / route.REPORT
        temporary = path.with_name(path.name + ".test-tmp")
        temporary.write_text(json.dumps(value), encoding="utf-8")
        os.replace(temporary, path)
        return value


class WorldRouteTests(WorldFixture):
    def test_v5_descriptor_explicitly_disables_unavailable_datapack_authority(self):
        revision = self.prepare()
        info = revision.manifest["worldObservation"]
        self.assertEqual(info["policy"], route.EFFECTIVE_POLICY)
        self.assertIsNone(info["datapackAgentSha256"])
        self.assertIsNone(info["datapackConfigSha256"])
        lines = (revision.directory / "inputs" / route.CONFIG).read_bytes().split(b"\n")
        self.assertEqual(len(lines), 22)
        self.assertEqual(lines[0], route.EFFECTIVE_FORMAT.encode("ascii"))
        self.assertTrue(lines[14].startswith(b"report="))
        self.assertEqual(lines[15:17], [b"datapackAgentSHA=none", b"datapackConfigSHA=none"])
        self.assertEqual(lines[17], b"fml=" + base64.b64encode(str(revision.directory / "inputs" / info["fmlLoader"]).encode("utf-8")))
        self.assertEqual(lines[18], b"fmlSHA=" + info["fmlLoaderSha256"].encode("ascii"))
        self.assertEqual(lines[19], b"resourceSources=" + base64.b64encode(str(revision.directory / "inputs" / route.SOURCES).encode("utf-8")))
        self.assertEqual(lines[20], b"resourceSourcesSHA=" + info["resourceSourcesSha256"].encode("ascii"))
        self.assertEqual(lines[21], b"")

    def test_real_revision_contains_observer_and_canonical_descriptor(self):
        revision = self.prepare()
        self.assertTrue(revision.mod_inputs)
        self.assertTrue(revision.runtime_image)
        info = revision.manifest["worldObservation"]
        self.assertEqual(info["runId"], self.run)
        self.assertEqual(info["profileId"], self.profile)
        self.assertEqual(info["policy"], route.POLICY)
        self.assertEqual(info["client"], "l/" + route.CLIENT.removeprefix("libraries/"))
        rows = {row["path"]: row for row in revision.manifest["files"]}
        self.assertEqual(rows[route.AGENT]["sha256"], hashlib.sha256(self.agent).hexdigest())
        self.assertEqual(rows[route.CONFIG]["kind"], "world-observer-config")
        self.assertEqual(len([arg for arg in revision.command if arg.startswith("-javaagent:")]), 2)
        argument = revision.command[1]
        self.assertTrue(argument.startswith("-javaagent:" + str(revision.directory / "inputs" / route.AGENT) + "="))
        self.assertEqual(base64.b64decode(argument.split("config64/1:")[1]).decode(),
                         str(revision.directory / "inputs" / route.CONFIG))
        revision.verify()

    def test_observer_does_not_change_captured_world_coverage_or_shareability(self):
        revision = self.prepare()
        snapshot = run_manifest.read_manifest(self.root, revision.manifest["worldObservation"]["snapshotId"])
        self.assertEqual(snapshot["coverage"]["world"], "not-captured")
        self.assertFalse(snapshot["coverage"]["complete"])
        self.assertFalse(snapshot["shareable"])
        self.assertFalse(revision.manifest["shareable"])
        self.assertEqual(revision.manifest["compatibility"], "unconfirmed")
        for secret in (str(self.root), "PrivatePlayer", "PrivateToken", "nonce"):
            self.assertNotIn(secret, json.dumps(revision.manifest))
            self.assertNotIn(secret, repr(revision))

    def test_all_three_minecraft_union_inputs_have_exact_private_hash_bindings(self):
        revision = self.prepare()
        info = revision.manifest["worldObservation"]
        rows = {row["path"]: row for row in revision.manifest["files"]}
        for name, digest, source in route._CLIENTS:
            with self.subTest(name=name):
                self.assertEqual(info[name], "l/" + source.removeprefix("libraries/"))
                self.assertEqual(rows[info[name]]["sourcePath"], source)
                self.assertEqual(info[digest], rows[info[name]]["sha256"])
        config = (revision.directory / "inputs" / route.CONFIG).read_bytes()
        self.assertEqual(len(config.decode("ascii").split("\n")), 22)
        self.assertEqual(config.splitlines()[0], route.EFFECTIVE_FORMAT.encode("ascii"))
        self.assertEqual(config.splitlines()[14].split(b"=", 1)[0], b"report")

    def test_legacy_and_current_policy_require_their_exact_descriptor_version(self):
        revision = self.prepare()
        info = revision.manifest["worldObservation"]
        current = (revision.directory / "inputs" / route.CONFIG).read_bytes()
        nonce = route.decode_config(revision.directory, current, info)
        versions = []
        for policy in (route.LEGACY_POLICY, route.RESOURCE_POLICY, route.PROVENANCE_POLICY, route.SERVER_CONFIG_POLICY, route.EFFECTIVE_POLICY):
            selected = {key: value for key, value in info.items()
                        if (policy in route.PROVENANCE_POLICIES or key not in route._DATAPACK_FIELDS)
                        and (policy in route.SERVER_CONFIG_POLICIES or key not in route._SERVER_CONFIG_FIELDS)
                        and (policy == route.EFFECTIVE_POLICY or key not in route._EFFECTIVE_FIELDS)}
            selected["policy"] = policy
            raw = route._config(revision.directory, selected, nonce)
            versions.append((raw, selected))
            self.assertEqual(route.decode_config(revision.directory, raw, selected), nonce)
        for raw, selected in versions:
            for other, _ in versions:
                if raw != other:
                    with self.subTest(policy=selected["policy"]), self.assertRaises(ValueError):
                        route.decode_config(revision.directory, other, selected)
        for policy in ("neoforge-local-world-v6", None, [], 2):
            with self.subTest(policy=policy), self.assertRaises(ValueError):
                route._info({**info, "policy": policy})

    def test_current_descriptor_hashes_the_same_private_datapack_agent_and_descriptor(self):
        from launcher import execution_datapack_route as datapacks
        self.enable_datapacks(ordered=True)
        revision = self.prepare()
        info = revision.manifest["worldObservation"]
        config = (revision.directory / "inputs" / route.CONFIG).read_bytes().split(b"\n")
        for index, field, name in ((15, "datapackAgentSha256", datapacks.AGENT),
                                   (16, "datapackConfigSha256", datapacks.CONFIG)):
            digest = hashlib.sha256((revision.directory / "inputs" / name).read_bytes()).hexdigest()
            self.assertEqual(info[field], digest)
            self.assertTrue(config[index].endswith(digest.encode("ascii")))
        arguments = [arg for arg in revision.command if arg.startswith("-javaagent:")]
        for index, agent in enumerate((route.AGENT, datapacks.AGENT)):
            expected = "-javaagent:" + str(revision.directory / "inputs" / agent) + "="
            self.assertTrue(arguments[index].startswith(expected))
        self.assertEqual(info["snapshotId"], revision.manifest["datapackInputs"]["snapshotId"])
        revision.verify()

    def test_datapack_hash_pair_cannot_be_partial_noncanonical_or_legacy(self):
        revision = self.prepare()
        info = revision.manifest["worldObservation"]
        for change in ({"datapackAgentSha256": "a" * 64}, {"datapackConfigSha256": "b" * 64},
                       {"datapackAgentSha256": "A" * 64, "datapackConfigSha256": "b" * 64},
                       {"datapackAgentSha256": True, "datapackConfigSha256": True},
                       {"policy": route.LEGACY_POLICY}, {"policy": route.RESOURCE_POLICY}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                route._info({**info, **change})

    def test_effective_source_authority_exactly_lists_retained_archive_inputs(self):
        revision = self.prepare()
        rows = revision.manifest["files"]
        info = revision.manifest["worldObservation"]
        raw = (revision.directory / "inputs" / route.SOURCES).read_bytes()
        self.assertEqual(raw, route._source_authority(rows))
        self.assertEqual(hashlib.sha256(raw).hexdigest(), info["resourceSourcesSha256"])
        entry = next(row for row in rows if row["path"] == route.SOURCES)
        self.assertEqual(entry["kind"], "world-resource-sources")
        names = [base64.b64decode(line.split(b"|", 1)[0]).decode("utf-8") for line in raw.splitlines()[1:]]
        self.assertEqual(names, sorted(names))
        self.assertTrue(all(name.startswith(("m/", "j/", "l/")) and name.endswith(".jar") for name in names))
        self.assertNotIn(str(self.instance), raw.decode("ascii"))

    def test_effective_source_authority_tampering_invalidates_before_spawn(self):
        revision = self.prepare()
        path = revision.directory / "inputs" / route.SOURCES
        original = path.read_bytes()
        path.write_bytes(original.replace(b"BlockHarborResourceSources/1", b"BlockHarborResourceSources/2"))
        with self.assertRaises(ValueError):
            revision.verify()

    def test_optional_source_inventory_bounds_preserve_legacy_world_route(self):
        for bound in ("MAX_SOURCE_ARCHIVE", "MAX_SOURCE_COUNT", "MAX_SOURCES"):
            with self.subTest(bound=bound), patch.object(route, bound, 1):
                revision = self.prepare()
                info = revision.manifest["worldObservation"]
                self.assertEqual(info["policy"], route.SERVER_CONFIG_POLICY)
                self.assertNotIn("resourceSources", info)
                self.assertFalse((revision.directory / "inputs" / route.SOURCES).exists())
                self.assertTrue((revision.directory / "inputs" / route.CONFIG).read_bytes().startswith(b"BlockHarborExecutionWorld/4\n"))
                revision.verify()
            self.next_run()

    def test_source_inventory_malformed_rows_never_become_capacity_fallback(self):
        good = {"path": "m/owned.jar", "size": route.MAX_SOURCE_ARCHIVE + 1, "sha256": "a" * 64}
        for malformed in ({**good, "sha256": "A" * 64}, {**good, "size": True}, {**good, "path": "m/../bad.jar"}):
            with self.subTest(malformed=malformed), self.assertRaises(ValueError) as raised:
                route._source_authority([good, malformed])
            self.assertNotIsInstance(raised.exception, route._SourceInventoryLimit)
        original = route._source_authority

        def malformed(rows):
            return original([*rows, {"path": "m/invalid.jar", "size": 1, "sha256": "wrong"}])

        with patch.object(route, "_source_authority", side_effect=malformed), self.assertRaises(ValueError):
            self.prepare()

    def test_default_revision_does_not_add_observer(self):
        revision = self.prepare(observe_world=False)
        self.assertNotIn("worldObservation", revision.manifest)
        self.assertFalse((revision.directory / "inputs" / route.AGENT).exists())

    def test_unreviewed_whole_producer_keeps_existing_mod_isolation(self):
        with patch.object(route, "PRODUCER_SHA256", "0" * 64):
            revision = self.prepare()
        self.assertTrue(revision.mod_inputs)
        self.assertNotIn("worldObservation", revision.manifest)

    def test_unreviewed_hook_class_does_not_add_observer(self):
        with patch.object(route, "PRODUCER_CLASS_SHA256", "0" * 64):
            revision = self.prepare()
        self.assertTrue(revision.mod_inputs)
        self.assertNotIn("worldObservation", revision.manifest)

    def test_unsupported_private_report_path_keeps_existing_route(self):
        original = revisions._windows_file
        def check(path):
            if path.name == route.REPORT:
                raise revisions.UnsupportedExecutionRevision("fixture-path-limit")
            return original(path)
        with patch.object(revisions, "_windows_file", side_effect=check):
            revision = self.prepare()
        self.assertNotIn("worldObservation", revision.manifest)

    def test_preexisting_mutable_status_is_never_overwritten(self):
        report = self.lease.directory / route.REPORT
        report.write_bytes(b"unknown earlier owner")
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertEqual(report.read_bytes(), b"unknown earlier owner")

    def test_status_before_spawn_invalidates_prestart_verification(self):
        revision = self.prepare()
        (revision.directory / route.REPORT).write_bytes(b"not a started process")
        with self.assertRaises(ValueError):
            revision.verify()

    def test_changed_immutable_observer_agent_is_rejected(self):
        revision = self.prepare()
        path = revision.directory / "inputs" / route.AGENT
        before = path.stat()
        path.write_bytes(b"!" * before.st_size)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        with self.assertRaises(ValueError):
            revision.verify()

    def test_changed_private_descriptor_is_rejected(self):
        revision = self.prepare()
        path = revision.directory / "inputs" / route.CONFIG
        path.write_bytes(path.read_bytes().replace(b"slot=0", b"slot=1"))
        with self.assertRaises(ValueError):
            revision.verify()

    def test_descriptor_hardlink_is_rejected(self):
        revision = self.prepare()
        path = revision.directory / "inputs" / route.CONFIG
        try:
            os.link(path, self.root / "alias.conf")
        except OSError:
            self.skipTest("Hardlinks are not supported")
        with self.assertRaises(ValueError):
            revision.verify()

    def test_observer_files_are_charged_to_revision_file_budget(self):
        revision = self.prepare()
        limit = len(revision.manifest["files"]) - 1
        self.next_run()
        with patch.object(revisions, "MAX_FILES", limit):
            with self.assertRaisesRegex(ValueError, "наблюдатель мира"):
                self.prepare()
        self.assertEqual({p.name for p in self.lease.directory.iterdir()}, {"owner.json"})

    def test_observer_bytes_are_charged_to_revision_total_budget(self):
        revision = self.prepare()
        limit = sum(row["size"] for row in revision.manifest["files"]) - 1
        self.next_run()
        with patch.object(revisions, "MAX_TOTAL", limit):
            with self.assertRaisesRegex(ValueError, "наблюдатель мира"):
                self.prepare()
        self.assertEqual({p.name for p in self.lease.directory.iterdir()}, {"owner.json"})

    def test_two_runs_have_independent_private_nonces(self):
        first = self.prepare()
        first_raw = (first.directory / "inputs" / route.CONFIG).read_bytes()
        self.next_run()
        second = self.prepare()
        second_raw = (second.directory / "inputs" / route.CONFIG).read_bytes()
        self.assertNotEqual(route.decode_config(first.directory, first_raw, first.manifest["worldObservation"]),
                            route.decode_config(second.directory, second_raw, second.manifest["worldObservation"]))
        self.assertNotEqual(first.directory, second.directory)

    def test_client_size_limit_does_not_inject_an_unreviewed_observer(self):
        with patch.object(route, "MAX_CLIENT", 1):
            revision = self.prepare()
        self.assertNotIn("worldObservation", revision.manifest)


class WorldAgentInventoryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (self.root / "launcher").mkdir()
        self.path = self.root / route.AGENT_SOURCE
        self.path.parent.mkdir(parents=True)
        self.metadata = self.root / "launcher/execution_world_agent.json"
        self.enterContext(patch.object(route, "__file__", str(self.root / "launcher/execution_world_route.py")))
        self.write_agent(b"non-executable owned inventory fixture")

    def write_agent(self, data):
        self.path.write_bytes(data)
        self.value = {"format": "BlockHarborExecutionWorldAgent/1", "javaRelease": 21,
                      "file": route.AGENT_SOURCE, "size": len(data),
                      "sha256": hashlib.sha256(data).hexdigest(), "sha512": hashlib.sha512(data).hexdigest(),
                      "sourceSha256": {"tools/agents/WorldObserverAgent.java": "a" * 64}}
        self.metadata.write_text(json.dumps(self.value), encoding="utf-8")

    def test_owned_inventory_requires_actual_bytes_and_both_hashes(self):
        self.assertEqual(route._owned_agent(), (self.path.read_bytes(), route.AGENT_SOURCE))
        self.path.write_bytes(b"x" * self.value["size"])
        with self.assertRaises(ValueError):
            route._owned_agent()

    def test_owned_inventory_is_strict_and_never_follows_arbitrary_artifact_path(self):
        for changed in ({"size": True}, {"javaRelease": 17}, {"format": "other"},
                        {"file": "../external.jar"}, {"sha512": "f" * 128}, {"sourceSha256": {}},
                        {"extra": "unsupported"}):
            with self.subTest(changed=changed):
                self.metadata.write_text(json.dumps({**self.value, **changed}), encoding="utf-8")
                with self.assertRaises(ValueError):
                    route._owned_agent()

    def test_owned_inventory_change_invalidates_all_cached_binding_authority(self):
        service = observations.WorldObservations(self.root)
        old = service._owned_agent(observations._Budget())
        service._bindings["old"] = object()
        history = observations._Progress(2, ("open", "d" * 32, "failed", 7, ("unavailable", None)), 100.0, 100.0,
                                         confirmed=True, revision_id="f" * 64)
        service._progress["old"] = history
        self.write_agent(b"new independently checked owned observer")
        new = service._owned_agent(observations._Budget())
        self.assertNotEqual(new, old)
        self.assertEqual(service._bindings, {})
        self.assertIs(service._progress["old"], history)
        self.assertFalse(history.confirmed)
        self.assertTrue(history.needs_baseline)
        self.assertEqual((history.resource_generation, history.resource_status), (7, "failed"))

    def test_read_growth_cannot_exceed_the_initial_budget_reservation(self):
        path = self.root / "growing-file"
        path.write_bytes(b"small")
        original = route.mods._bytes
        maximums, opened = [], []
        actual_open = os.open
        def grow(selected, maximum):
            maximums.append(maximum)
            path.write_bytes(b"x" * (128 * 1024))
            return original(selected, maximum)
        def track(selected, flags, *args, **kwargs):
            if Path(selected) == path:
                opened.append(selected)
            return actual_open(selected, flags, *args, **kwargs)
        budget = observations._Budget()
        with patch.object(route.mods, "_bytes", side_effect=grow), patch.object(os, "open", side_effect=track):
            with self.assertRaises(ValueError):
                route._bytes(path, 256 * 1024, budget=budget)
        self.assertEqual(maximums, [len(b"small")])
        self.assertEqual(opened, [])
        self.assertEqual(budget.remaining, observations.MAX_POLL_BYTES
                         - (2 if run_manifest._WINDOWS else 1) * (len(b"small") + 1))


if __name__ == "__main__":
    unittest.main()
