"""Owned, explicitly non-executable fixtures for frozen M4 launch inputs.

Real e4steam class and player hooks are exercised by verify_world_join_agent;
these tests make no claim that a Steam session or a game was started.
"""

import copy
import hashlib
import io
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch
import zipfile

from launcher import execution_join_route as joins, execution_revision as revisions
from launcher import execution_world_route as world, execution_neoforge as neo
from launcher import run_current_comparison as comparison
from test_execution_world_route import WorldFixture


STEAM = "76561198000000001"


class JoinRouteTests(WorldFixture):
    def setUp(self):
        super().setUp()
        data = b"explicitly non-executable owned e4 runtime fixture"
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(zipfile.ZipInfo(joins.E4_RUNTIME_CLASS, (1980, 1, 1, 0, 0, 0)), data)
        self.e4 = buffer.getvalue()
        self.e4_path = self.instance / "mods/OwnedE4.jar"
        self.e4_path.write_bytes(self.e4)
        self.join_agent = b"explicitly non-executable owned join agent fixture"
        self.enterContext(patch.object(joins, "E4_SHA256", hashlib.sha256(self.e4).hexdigest()))
        self.enterContext(patch.object(joins, "E4_SIZE", len(self.e4)))
        self.enterContext(patch.object(joins, "E4_RUNTIME_SHA256", hashlib.sha256(data).hexdigest()))
        self.enterContext(patch.object(joins, "_owned_agent", side_effect=lambda: self.join_agent))

    def context(self, **changes):
        return {"runId": self.run, "profileId": self.profile, "slot": 0, "expectedSteamId": STEAM, **changes}

    def prepare_join(self, *, context=None, observe_world=True, join_required=True, managed_java=True):
        return revisions.prepare(self.lease.directory, self.cache, self.command,
            runtime=dict(neo.RUNTIME), environment={}, managed_java=managed_java, mod_capture=self.capture,
            observe_world=observe_world, join_context=self.context() if context is None else context,
            join_required=join_required)

    def assert_no_join_inputs(self):
        self.assertFalse((self.lease.directory / joins.DIRECTORY).exists())
        self.assertFalse((self.lease.directory / revisions.INPUTS).exists())
        self.assertFalse((self.lease.directory / revisions.MANIFEST).exists())
        self.assertTrue((self.lease.directory / "owner.json").is_file())

    def test_exact_owned_descriptor_is_frozen_before_spawn_and_world_agent_is_first(self):
        revision = self.prepare_join()
        plan = revision.join_inputs
        self.assertIsInstance(plan, joins.JoinPlan)
        self.assertEqual(plan.descriptor.read_bytes(), (revision.directory / "inputs" / joins.CONFIG).read_bytes())
        descriptor = json.loads(plan.descriptor.read_bytes())
        self.assertEqual(descriptor["expectedSteamId"], STEAM)
        self.assertEqual(descriptor["runId"], self.run)
        self.assertEqual(descriptor["snapshotId"], revision.manifest["modInputs"]["snapshotId"])
        self.assertEqual(descriptor["e4steam"], str(revision.directory / "inputs/m/OwnedE4.jar"))
        self.assertEqual(plan.descriptor_sha256, hashlib.sha256(plan.descriptor.read_bytes()).hexdigest())
        arguments = [arg for arg in revision.command if arg.startswith("-javaagent:")]
        observer = next(index for index, value in enumerate(arguments) if "world-observer.jar=" in value)
        join = next(index for index, value in enumerate(arguments) if "world-join.jar=" in value)
        self.assertEqual(join, observer + 1)
        self.assertEqual(arguments[join].split("=", 1)[1], str(plan.descriptor))
        self.assertEqual({row["kind"] for row in revision.manifest["files"] if row["path"] in {joins.AGENT, joins.CONFIG}},
                         {"world-join-agent", "world-join-config"})
        self.assertNotIn(str(self.root), json.dumps(revision.manifest))
        self.assertNotIn(STEAM, repr(plan))
        self.assertNotIn(plan.info["nonce"], repr(plan))
        plan.info["expectedSteamId"] = "changed by caller"
        self.assertEqual(plan.info["expectedSteamId"], STEAM)
        revision.verify()

    def test_existing_launch_without_context_keeps_original_shape_and_no_channel(self):
        revision = self.prepare()
        self.assertIsNone(revision.join_inputs)
        self.assertNotIn("worldJoin", revision.manifest)
        self.assertFalse((revision.directory / joins.DIRECTORY).exists())
        comparison.execution_fingerprint(revision.manifest)

    def test_descriptor_argv_uses_lease_native_alias_but_frozen_paths_remain_canonical(self):
        # Native-root validity itself is tested by the existing Windows alias
        # contract; this portable boundary fixture supplies that result.
        original = joins.mods.native_root
        alias = self.lease.directory.parent / "JOINLE~1"

        def native(path):
            return alias if Path(path) == self.lease.directory else original(path)

        with patch.object(joins.mods, "native_root", side_effect=native):
            revision = self.prepare_join()
        argument = next(arg for arg in revision.command if "world-join.jar=" in arg)
        self.assertEqual(argument.split("=", 1)[1], str(alias / joins.DIRECTORY / joins.DESCRIPTOR))
        self.assertEqual(revision.join_inputs.descriptor, self.lease.directory / joins.DIRECTORY / joins.DESCRIPTOR)
        descriptor = json.loads(revision.join_inputs.config)
        self.assertEqual(descriptor["worldAgent"], str(self.lease.directory / "inputs" / world.AGENT))
        revision.verify()

    def test_missing_native_lease_alias_rejects_join_without_falling_back(self):
        original = joins.mods.native_root

        def native(path):
            return None if Path(path) == self.lease.directory else original(path)

        with patch.object(joins.mods, "native_root", side_effect=native), self.assertRaises(ValueError):
            self.prepare_join()
        self.assert_no_join_inputs()

    def test_explicit_optional_host_keeps_unsupported_ordinary_recipe_without_join(self):
        for options in ({"observe_world": False}, {"managed_java": False}):
            with self.subTest(options=options):
                revision = self.prepare_join(join_required=False, **options)
                self.assertIsNone(revision.join_inputs)
                self.assertNotIn("worldJoin", revision.manifest)
                self.assertFalse((revision.directory / joins.DIRECTORY).exists())
                self.assertFalse(any("world-join.jar=" in arg for arg in revision.command))
                revision.verify()
                self.next_run()

    def test_optional_host_does_not_ignore_changed_producer_or_adapter_bytes(self):
        for failure in (ValueError("changed owned adapter"), OSError("private I/O failure")):
            with patch.object(joins, "_owned_agent", side_effect=failure), self.assertRaises(type(failure)):
                self.prepare_join(join_required=False)
            self.assert_no_join_inputs()
            self.next_run()

    def test_same_content_compares_equal_across_runs_accounts_paths_and_nonces(self):
        first = self.prepare_join()
        self.next_run()
        second = self.prepare_join(context=self.context(expectedSteamId="76561198000000002"))
        self.assertNotEqual(first.revision_id, second.revision_id)
        self.assertNotEqual(first.join_inputs.info["nonce"], second.join_inputs.info["nonce"])
        self.assertNotEqual(first.join_inputs.descriptor_sha256, second.join_inputs.descriptor_sha256)
        self.assertEqual(comparison.execution_fingerprint(first.manifest), comparison.execution_fingerprint(second.manifest))
        normalized = comparison._execution_content(first.manifest)
        self.assertNotIn(STEAM, json.dumps(normalized))

    def test_adapter_bytes_remain_part_of_content_comparison(self):
        first = self.prepare_join()
        self.next_run()
        self.join_agent += b" changed reviewed owned adapter"
        second = self.prepare_join()
        self.assertNotEqual(comparison.execution_fingerprint(first.manifest), comparison.execution_fingerprint(second.manifest))

    def test_unrelated_or_missing_producer_and_observer_never_fall_back_to_ordinary_spawn(self):
        for mode in ("absent", "changed", "no-observer"):
            with self.subTest(mode=mode):
                if mode == "absent":
                    self.e4_path.unlink()
                elif mode == "changed":
                    self.e4_path.write_bytes(self.e4 + b" changed producer")
                else:
                    self.e4_path.write_bytes(self.e4)
                with self.assertRaises(ValueError):
                    self.prepare_join(observe_world=mode != "no-observer")
                self.assert_no_join_inputs()
                self.next_run()

    def test_context_must_belong_to_this_exact_run_and_individual_steam_user(self):
        for changes in ({"runId": "e" * 32}, {"profileId": "f" * 32}, {"slot": 1},
                        {"slot": True}, {"expectedSteamId": 76561198000000001},
                        {"expectedSteamId": "00076561198000000001"}, {"expectedSteamId": "1"},
                        {"expectedSteamId": str(2**64)}, {"foreign": True}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.prepare_join(context=self.context(**changes))
            self.assert_no_join_inputs()
            self.next_run()

    def test_private_descriptor_rewrite_is_rejected_even_when_frozen_copy_is_intact(self):
        revision = self.prepare_join()
        descriptor = json.loads(revision.join_inputs.descriptor.read_bytes())
        descriptor["expectedSteamId"] = "76561198000000002"
        revision.join_inputs.descriptor.write_text(json.dumps(descriptor), encoding="utf-8")
        with self.assertRaises(ValueError):
            revision.verify()

    def test_external_commands_can_exist_before_spawn_but_redirected_files_cannot(self):
        revision = self.prepare_join()
        commands = revision.join_inputs.directory / "commands.json"
        commands.write_text("{}", encoding="utf-8")
        revision.verify()
        commands.unlink()
        target = self.root / "unrelated-private.json"
        target.write_text("{}", encoding="utf-8")
        try:
            os.link(target, commands)
        except OSError as error:
            self.skipTest("hardlink unavailable: " + type(error).__name__)
        with self.assertRaises(ValueError):
            revision.verify()
        self.assertEqual(target.read_text(), "{}")

    def test_spurious_channel_files_and_frozen_agent_rewrites_are_rejected(self):
        revision = self.prepare_join()
        extra = revision.join_inputs.directory / "foreign.json"
        extra.write_text("{}", encoding="utf-8")
        with self.assertRaises(ValueError):
            revision.verify()
        extra.unlink()
        (revision.directory / "inputs" / joins.AGENT).write_bytes(b"replaced")
        with self.assertRaises(ValueError):
            revision.verify()

    def test_failure_after_descriptor_creation_rolls_back_only_owned_new_inputs(self):
        original = revisions._write

        def fail_manifest(path, data):
            if Path(path).name == revisions.MANIFEST:
                raise OSError("owned test failure after descriptor copy")
            return original(path, data)

        with patch.object(revisions, "_write", side_effect=fail_manifest), self.assertRaises(OSError):
            self.prepare_join()
        self.assert_no_join_inputs()
        self.assertEqual(self.e4_path.read_bytes(), self.e4)

    def test_existing_private_channel_is_never_overwritten_or_removed(self):
        directory = self.lease.directory / joins.DIRECTORY
        directory.mkdir()
        foreign = directory / "foreign.json"
        foreign.write_bytes(b"unrelated owner")
        with self.assertRaises(ValueError):
            self.prepare_join()
        self.assertEqual(foreign.read_bytes(), b"unrelated owner")
        self.assertFalse((self.lease.directory / "inputs").exists())

    def test_normalization_rejects_unbound_unknown_or_inconsistent_join_recipe(self):
        original = self.prepare_join().manifest
        changes = []
        value = copy.deepcopy(original); value["worldJoin"]["identityPolicy"] = "fallback-policy"; changes.append(value)
        value = copy.deepcopy(original); value["worldJoin"]["foreign"] = True; changes.append(value)
        value = copy.deepcopy(original); value["worldJoin"]["runId"] = "e" * 32; changes.append(value)
        value = copy.deepcopy(original); value["worldJoin"]["worldAgentSha256"] = "f" * 64; changes.append(value)
        value = copy.deepcopy(original); value["worldJoin"]["expectedSteamId"] = "invalid"; changes.append(value)
        value = copy.deepcopy(original); value["worldJoin"]["descriptorSha256"] = "f" * 64; changes.append(value)
        value = copy.deepcopy(original); value.pop("worldJoin"); changes.append(value)
        value = copy.deepcopy(original); next(row for row in value["files"] if row["path"] == joins.CONFIG)["sourcePath"] = "generated/alias.json"; changes.append(value)
        for value in changes:
            with self.subTest(recipe=value.get("worldJoin")), self.assertRaises(ValueError):
                comparison.execution_fingerprint(value)


if __name__ == "__main__":
    unittest.main()
