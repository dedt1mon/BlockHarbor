"""Production preparation with explicit fake runtime/consumer pins, without JVM."""

import hashlib
import io
import json
import os
import unittest
from unittest.mock import patch
import zipfile

from launcher import execution_config_route as route, execution_configs as configs
from launcher import execution_config_output as output, execution_lifecycle as leases
from launcher import execution_neoforge as neo, execution_revision as revisions, run_snapshots, sessions
import test_execution_mod_revision as mod_revision_tests
from test_execution_configs import SEED


class ConfigRevisionTests(unittest.TestCase):
    fixture = mod_revision_tests.ExecutionModRevisionTests.fixture
    begin = mod_revision_tests.ExecutionModRevisionTests.begin
    command = mod_revision_tests.ExecutionModRevisionTests.command
    capture = mod_revision_tests.ExecutionModRevisionTests.capture
    prepare = mod_revision_tests.ExecutionModRevisionTests.prepare

    def setUp(self):
        mod_revision_tests.ExecutionModRevisionTests.setUp(self)
        actual = self.root / "instances" / self.profile
        actual.parent.mkdir()
        self.instance.rename(actual)
        self.instance = actual
        self.prepared.instance = actual
        self.mod = actual / "mods/Example.jar"
        self.source = actual / configs.CONFIG_PATH
        self.source.parent.mkdir()
        self.source.write_bytes(b"# PRIVATE_SOURCE_COMMENT\n" + SEED)
        self.consumer_name = "libraries/net/neoforged/neoforge/21.1.267/neoforge-21.1.267-universal.jar"
        classes = {name: b"explicit non-executable fixture:" + name.encode() for name in route.CLASSES}
        self.enterContext(patch.object(route, "CLASSES", {name: hashlib.sha256(data).hexdigest()
                                                        for name, data in classes.items()}))
        raw = io.BytesIO()
        with zipfile.ZipFile(raw, "w") as archive:
            for name, data in classes.items():
                archive.writestr(name, data)
        consumer = self.cache / self.consumer_name
        consumer.parent.mkdir(parents=True, exist_ok=True)
        consumer.write_bytes(raw.getvalue())
        self.enterContext(patch.object(route, "_owned_agent", return_value=(
            b"non-executable owned unit fixture", "bundled/execution/blockharbor-config-route.jar")))

    def receipt(self):
        revision = json.loads((self.lease.directory / "revision.json").read_text())
        info = revision["configurationInputs"]
        descriptor = (self.lease.directory / "inputs" / route.CONFIG).read_bytes()
        raw = (route.RECEIPT_FORMAT + "\npolicy=" + configs.POLICY
               + "\nconfig=" + hashlib.sha256(descriptor).hexdigest()
               + "\nseed=" + hashlib.sha256(SEED).hexdigest()
               + "\nconsumer=" + info["consumerSha256"] + "\n").encode()
        (self.lease.directory / route.RECEIPT).write_bytes(raw)

    def test_one_revision_contains_seed_and_both_independent_owned_agents(self):
        revision = self.prepare()
        self.assertTrue(revision.mod_inputs)
        self.assertTrue(revision.config_inputs)
        self.assertTrue(revision.runtime_image)
        self.assertEqual(self.capture_calls, 1)
        self.assertEqual(revision.manifest["scope"], "independent-classpath-java-and-mods")
        info = revision.manifest["configurationInputs"]
        self.assertTrue(info["initialValuesOnly"])
        self.assertEqual(info["consumer"], "l/" + self.consumer_name.removeprefix("libraries/"))
        self.assertEqual(info["policy"], configs.POLICY)
        self.assertEqual(info["working"], output.WORKING)
        self.assertEqual(len([arg for arg in revision.command if arg.startswith("-javaagent:")]), 2)
        seed = self.lease.directory / "inputs" / configs.SEED_PATH
        working = self.lease.directory / output.WORKING
        self.assertEqual(seed.read_bytes(), SEED)
        self.assertEqual(working.read_bytes(), SEED)
        self.assertFalse(os.path.samestat(seed.stat(), working.stat()))
        self.assertFalse(os.path.samestat(seed.stat(), self.source.stat()))
        self.assertNotIn(b"PRIVATE_SOURCE_COMMENT", (self.lease.directory / "revision.json").read_bytes())
        self.assertNotIn(b"PRIVATE_SOURCE_COMMENT", (self.lease.directory / output.DESCRIPTOR).read_bytes())
        self.assertNotIn(str(self.root), json.dumps(revision.manifest))
        revision.verify()

    def test_missing_config_or_unreviewed_consumer_retains_m1g(self):
        self.source.unlink()
        revision = self.prepare()
        self.assertTrue(revision.mod_inputs)
        self.assertFalse(revision.config_inputs)
        self.assertNotIn("configurationInputs", revision.manifest)

    def test_consumer_class_mismatch_does_not_grant_initial_config_scope(self):
        with patch.object(route, "CLASSES", {**route.CLASSES,
                    next(iter(route.CLASSES)): "0" * 64}):
            revision = self.prepare()
        self.assertTrue(revision.mod_inputs)
        self.assertFalse(revision.config_inputs)
        self.assertFalse((self.lease.directory / "config-work").exists())

    def test_two_jars_with_the_consumer_are_ambiguous_and_retain_m1g(self):
        client = self.cache / self.consumer_name.replace("-universal.jar", "-client.jar")
        client.write_bytes((self.cache / self.consumer_name).read_bytes())
        revision = self.prepare()
        self.assertTrue(revision.mod_inputs)
        self.assertFalse(revision.config_inputs)

    def test_consumer_classes_only_in_minecraft_client_do_not_grant_scope(self):
        universal = self.cache / self.consumer_name
        client = self.cache / self.consumer_name.replace("-universal.jar", "-client.jar")
        before = client.read_bytes()
        client.write_bytes(universal.read_bytes())
        universal.write_bytes(before)
        revision = self.prepare()
        self.assertTrue(revision.mod_inputs)
        self.assertFalse(revision.config_inputs)

    def test_output_paths_are_qualified_before_mandatory_selection(self):
        original = revisions._windows_file
        def reject_backup(path):
            if ".blockharbor-config-backups" in str(path):
                raise revisions.UnsupportedExecutionRevision("windows-path-length")
            return original(path)
        with patch.object(revisions, "_windows_file", side_effect=reject_backup):
            revision = self.prepare()
        self.assertTrue(revision.mod_inputs)
        self.assertFalse(revision.config_inputs)

    def test_initial_receipt_is_required_and_bound_to_descriptor_and_seed(self):
        revision = self.prepare()
        self.assertFalse(route.confirmed(self.lease.directory))
        self.receipt()
        self.assertTrue(route.confirmed(self.lease.directory))
        working = self.lease.directory / output.WORKING
        working.write_bytes(SEED.replace(b"128", b"256"))
        self.assertTrue(route.confirmed(self.lease.directory))  # Initial, not current values.
        with self.assertRaises(ValueError):
            revision.verify()  # Pre-spawn verification rejects a changed working seed.
        descriptor = self.lease.directory / output.DESCRIPTOR
        descriptor.write_bytes(descriptor.read_bytes() + b"\n")
        self.assertFalse(route.confirmed(self.lease.directory))

    def test_source_edit_after_preparation_is_not_hidden_by_the_safe_projection(self):
        revision = self.prepare()
        self.source.write_bytes(b"# CHANGED_PRIVATE_NOTE\n" + SEED)
        with self.assertRaises(ValueError):
            revision.recheck_mod_sources()

    def test_working_file_cannot_be_an_alias_of_the_immutable_seed(self):
        revision = self.prepare()
        working = self.lease.directory / output.WORKING
        working.unlink()
        try:
            os.link(self.lease.directory / "inputs" / configs.SEED_PATH, working)
        except OSError:
            self.skipTest("Hardlinks are not supported")
        with self.assertRaises(ValueError):
            revision.verify()

    def test_config_preparation_arms_the_conservative_new_owner_tag(self):
        revision = self.prepare()
        self.lease._row["owner"] = {"pid": os.getpid(), "birth": "100"}
        leases.atomic_json(self.lease.directory / leases.MARKER, self.lease._row)
        self.lease.arm_suspended(revision, runtime_image=True, mod_inputs=True, config_inputs=True)
        row = leases._read(self.lease.directory)
        self.assertEqual(row["handoff"], leases.CONFIGS_RUNTIME_SUSPENDED_HANDOFF)
        with patch.object(leases, "_probe", return_value="dead"):
            self.assertFalse(leases._idle(row))
            self.assertEqual(leases.prune(self.root), 0)

    def test_public_execution_marker_requires_confirmed_mod_scope(self):
        base = {"status": "isolated", "scope": "classpath-java-mods", "revisionId": "a" * 64,
                "fileCount": 10, "byteCount": 100, "initialConfig": "neoforge-common-v1"}
        self.assertEqual(run_snapshots._execution(base), base)
        for override in ({"initialConfig": None}, {"initialConfig": "all-configs"},
                         {"scope": "classpath-java"}, {"localPath": str(self.root)}):
            self.assertEqual(run_snapshots._execution({**base, **override}), {"status": "unconfirmed"})


if __name__ == "__main__":
    unittest.main()
