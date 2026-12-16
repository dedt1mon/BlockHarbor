"""Owned non-executable fixtures for M5 launch, privacy and content boundaries.

The genuine Quick Skin transformation/consumer verifier is a separate gate.
These tests do not claim Minecraft, Steam or a GPU were started.
"""

import copy
from dataclasses import replace
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import unittest
from unittest.mock import patch
import zipfile

from PIL import Image

from launcher import execution_appearance_route as appearance
from launcher import execution_revision as revisions, execution_neoforge as neo
from launcher import run_current_comparison as comparison, skins
from launcher.room_appearance_protocol import AppearanceLaunch
import test_execution_join_route as join_fixtures


def jar(identifier, version="1"):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name, data in (
            ("META-INF/neoforge.mods.toml", '[[mods]]\nmodId="' + identifier + '"\nversion="' + version + '"\n'),
            ("OWNED-FIXTURE.txt", b"Non-executable boundary fixture, no upstream class bytes."),
        ):
            archive.writestr(zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0)), data)
    return output.getvalue()


def png(color):
    output = io.BytesIO()
    Image.new("RGBA", (64, 64), color).save(output, "PNG")
    return skins.normalized_skin(output.getvalue())


class AppearanceRouteTests(unittest.TestCase):
    def setUp(self):
        self.fx = join_fixtures.JoinRouteTests("runTest")
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        for prefix, identifier, name in (("QUICKSKIN", "quickskin", "OwnedQuickSkin.jar"),
                                         ("ARCHITECTURY", "architectury", "OwnedArchitectury.jar")):
            raw = jar(identifier)
            (self.fx.instance / "mods" / name).write_bytes(raw)
            self.enterContext(patch.object(appearance, prefix + "_SIZE", len(raw)))
            self.enterContext(patch.object(appearance, prefix + "_SHA256", hashlib.sha256(raw).hexdigest()))
        self.image = png((27, 73, 109, 255))

    def context(self, image=None):
        raw = self.image if image is None else image
        return AppearanceLaunch(self.fx.run, self.fx.profile, 0, secrets.token_hex(16), "d" * 64,
                                hashlib.sha256(raw).hexdigest(), "classic", raw, secrets.token_hex(16))

    def prepare(self, context=None, **kwargs):
        return revisions.prepare(self.fx.lease.directory, self.fx.cache, self.fx.command,
            runtime=dict(neo.RUNTIME), environment={}, managed_java=True, mod_capture=self.fx.capture,
            observe_world=True, join_context=self.fx.context(), appearance_context=context or self.context(), **kwargs)

    def test_second_slot_shared_world_keeps_snapshot_world_join_and_appearance_private(self):
        from launcher import execution_lifecycle, game_runs, run_manifest, run_world_observation, sessions
        fx = self.fx
        source = fx.root / "instances" / fx.profile
        source.parent.mkdir()
        fx.instance.rename(source)
        private = source / "saves" / "Private World" / "level.dat"
        private.parent.mkdir(parents=True)
        private.write_bytes(b"private test world")
        fx.instance = game_runs.prepare(fx.root, fx.profile, source, 1, share_worlds=True)
        fx.prepared.instance = fx.instance
        fx.run = secrets.token_hex(16)
        fx.lease = execution_lifecycle.begin(fx.root, profile_id=fx.profile, run_id=fx.run, slot=1,
                                             session="c" * 24, owner=sessions.process_identity(os.getpid()))

        def capture():
            return fx.snapshots.capture(fx.run, fx.profile, 1, fx.prepared).require_mod_inputs(fx.prepared)

        revision = revisions.prepare(fx.lease.directory, fx.cache, fx.command, runtime=dict(neo.RUNTIME),
            environment={}, managed_java=True, mod_capture=capture, observe_world=True,
            join_context=fx.context(slot=1), appearance_context=replace(self.context(), slot=1))
        revision.verify()
        observer = revision.manifest["worldObservation"]
        self.assertEqual(observer["slot"], 1)
        self.assertEqual(revision.join_inputs.info["slot"], 1)
        self.assertEqual(revision.appearance_inputs.info["slot"], 1)
        self.assertTrue((fx.instance / "saves/Private World/level.dat").samefile(private))
        snapshot = run_manifest.read_manifest(fx.root, observer["snapshotId"])
        self.assertEqual(snapshot["coverage"]["world"], "not-captured")
        self.assertNotIn("Private World", json.dumps(snapshot))
        fx.bind(revision)
        fx.active["slot"] = 1
        service = run_world_observation.WorldObservations(fx.root)
        for n in (1, 2):
            fx.now += .2
            fx.report(revision, state="open", world="d" * 32, sequence=n)
            current = service.state([fx.active])["items"][0]
        self.assertEqual(current["state"], "open")
        self.assertEqual(current["worldSessionId"], "d" * 32)

    def test_one_frozen_descriptor_owns_private_seed_without_changing_instance_or_uuid(self):
        context = self.context()
        before = sorted(p.relative_to(self.fx.instance).as_posix() for p in self.fx.instance.rglob("*") if p.is_file())
        revision = self.prepare(context)
        plan = revision.appearance_inputs
        self.assertIsInstance(plan, appearance.AppearancePlan)
        self.assertIs(plan.context, context)
        value = json.loads(plan.config)
        self.assertEqual(set(value), {"format", "runId", "profileId", "slot", "snapshotId", "nonce", "sessionId",
                                     "quickSkin", "quickSkinSha256"})
        self.assertEqual(value["sessionId"], context.session_id)
        self.assertEqual(plan.descriptor.read_bytes(), (plan.inputs / appearance.CONFIG).read_bytes())
        self.assertEqual((plan.directory / "blobs" / (context.sha256 + ".png")).read_bytes(), context.png)
        self.assertEqual(list((plan.directory / "received").iterdir()), [])
        self.assertEqual(list((plan.directory / "events").iterdir()), [])
        self.assertEqual([row["kind"] for row in revision.manifest["files"] if "appearance" in row["kind"]],
                         ["room-appearance-config"])
        self.assertNotIn(context.sha256, json.dumps(revision.manifest))
        self.assertNotIn(context.main_revision, json.dumps(revision.manifest))
        self.assertNotIn("uuid", json.dumps(value).lower())
        self.assertEqual(before, sorted(p.relative_to(self.fx.instance).as_posix()
                                      for p in self.fx.instance.rglob("*") if p.is_file()))
        self.assertNotIn(context.png.hex(), repr(plan))
        self.assertNotIn(value["nonce"], repr(plan))
        revision.verify()

    def test_absent_primary_is_explicit_empty_seed_not_previous_mod_selection(self):
        context = replace(self.context(), png=None, sha256=None)
        revision = self.prepare(context)
        self.assertIsNone(revision.appearance_inputs.context.png)
        self.assertEqual(list((revision.appearance_inputs.directory / "blobs").iterdir()), [])
        revision.verify()

    def test_two_runs_with_different_skins_have_separate_private_channels_and_equal_build_content(self):
        first = self.prepare()
        self.fx.next_run()
        second = self.prepare(self.context(png((91, 13, 204, 255))))
        self.assertNotEqual(first.appearance_inputs.directory, second.appearance_inputs.directory)
        self.assertNotEqual(first.appearance_inputs.info["sessionId"], second.appearance_inputs.info["sessionId"])
        self.assertNotEqual(first.appearance_inputs.info["nonce"], second.appearance_inputs.info["nonce"])
        self.assertNotEqual(first.revision_id, second.revision_id)
        self.assertEqual(comparison.execution_fingerprint(first.manifest), comparison.execution_fingerprint(second.manifest))
        normalized = json.dumps(comparison._execution_content(first.manifest))
        self.assertNotIn(first.appearance_inputs.context.sha256, normalized)

    def test_no_appearance_context_preserves_old_m4_shape(self):
        revision = self.fx.prepare_join()
        self.assertIsNone(revision.appearance_inputs)
        self.assertNotIn("roomAppearance", revision.manifest)
        self.assertFalse((revision.directory / appearance.DIRECTORY).exists())
        comparison.execution_fingerprint(revision.manifest)

    def test_required_appearance_without_context_cannot_reach_preparation_or_spawn(self):
        builder = unittest.mock.Mock(side_effect=AssertionError("builder must not run"))
        with self.assertRaises(ValueError):
            revisions.prepare(self.fx.lease.directory, self.fx.cache, builder, runtime=dict(neo.RUNTIME),
                              environment={}, appearance_required=True)
        builder.assert_not_called()
        self.assertFalse((self.fx.lease.directory / "inputs").exists())

    def test_missing_dependency_is_optional_but_explicit_required_m5_refuses(self):
        (self.fx.instance / "mods/OwnedArchitectury.jar").unlink()
        revision = self.prepare()
        self.assertIsNone(revision.appearance_inputs)
        self.assertIsNotNone(revision.join_inputs)
        self.fx.next_run()
        with self.assertRaises(ValueError):
            self.prepare(appearance_required=True)
        self.assertFalse((self.fx.lease.directory / "inputs").exists())

    def test_known_render_replacement_or_second_selector_disables_only_optional_feature(self):
        path = self.fx.instance / "mods/unrelated-name.jar"
        for identifier in ("cpm", "skinss", "figura", "essential", "quickskin", "architectury", "customskinloader"):
            with self.subTest(identifier=identifier):
                # A different release is outside the optional recipe. Exact
                # duplicate pinned bytes are an ambiguity, tested separately.
                raw = jar(identifier, version="2")
                self.assertNotIn(hashlib.sha256(raw).hexdigest(),
                                 (appearance.QUICKSKIN_SHA256, appearance.ARCHITECTURY_SHA256))
                path.write_bytes(raw)
                revision = self.prepare()
                self.assertIsNone(revision.appearance_inputs)
                self.assertIsNotNone(revision.join_inputs)
                revision.verify()
                self.fx.next_run()

    def test_exact_duplicate_pinned_producer_refuses_and_rolls_back_even_when_optional(self):
        path = self.fx.instance / "mods/unrelated-name.jar"
        for name in ("OwnedQuickSkin.jar", "OwnedArchitectury.jar"):
            with self.subTest(name=name):
                raw = (self.fx.instance / "mods" / name).read_bytes()
                path.write_bytes(raw)
                with self.assertRaises(ValueError):
                    self.prepare()
                self.fx.assert_no_join_inputs()
                self.assertFalse((self.fx.lease.directory / appearance.DIRECTORY).exists())
                self.assertEqual(path.read_bytes(), raw)
                self.fx.next_run()

    def test_launch_seed_must_match_claimed_run_and_valid_normalized_png(self):
        for change in ({"run_id": "e" * 32}, {"profile_id": "f" * 32}, {"slot": 1}, {"slot": True},
                       {"sha256": "f" * 64}, {"png": bytearray(self.image)}, {"png": None},
                       {"session_id": "foreign"}, {"model": "other"}):
            with self.subTest(change=tuple(change)), self.assertRaises(ValueError):
                self.prepare(replace(self.context(), **change))
            self.assertFalse((self.fx.lease.directory / "inputs").exists())
            self.fx.next_run()
        bad = b"not an image"
        with self.assertRaises(ValueError):
            self.prepare(replace(self.context(), png=bad, sha256=hashlib.sha256(bad).hexdigest()))

    def test_seed_descriptor_or_producer_mutation_never_silently_enters_optional_fallback(self):
        for target in ("seed", "descriptor", "producer"):
            with self.subTest(target=target):
                revision = self.prepare()
                plan = revision.appearance_inputs
                path = {"seed": plan.directory / "blobs" / (plan.context.sha256 + ".png"),
                        "descriptor": plan.descriptor, "producer": plan.inputs / plan.info["quickSkin"]}[target]
                path.write_bytes(b"changed after freeze")
                with self.assertRaises(ValueError):
                    revision.verify()
                self.fx.next_run()

    def test_bounded_commands_can_exist_before_spawn_but_hardlink_and_unknown_files_fail(self):
        revision = self.prepare()
        plan = revision.appearance_inputs
        command = plan.directory / "commands.json"
        command.write_bytes(b"{}")
        revision.verify()
        command.unlink()
        foreign = plan.directory / "foreign.json"
        foreign.write_bytes(b"{}")
        with self.assertRaises(ValueError):
            revision.verify()
        foreign.unlink()
        target = self.fx.root / "unrelated.json"
        target.write_bytes(b"{}")
        try:
            os.link(target, command)
        except OSError as error:
            self.skipTest("hardlinks unavailable: " + type(error).__name__)
        with self.assertRaises(ValueError):
            revision.verify()
        self.assertEqual(target.read_bytes(), b"{}")

    def test_received_cache_cannot_redirect_or_erase_another_directory(self):
        revision = self.prepare()
        plan = revision.appearance_inputs
        received = plan.directory / "received"
        received.rmdir()
        target = self.fx.root / "unrelated-received"
        target.mkdir()
        marker = target / "do-not-delete"
        marker.write_bytes(b"retained")
        try:
            received.symlink_to(target, target_is_directory=True)
        except OSError as error:
            self.skipTest("directory symlink unavailable: " + type(error).__name__)
        with self.assertRaises(ValueError):
            revision.verify()
        plan.abort()
        self.assertEqual(marker.read_bytes(), b"retained")

    def test_replaced_ordinary_subdirectory_is_not_adopted_on_abort(self):
        revision = self.prepare()
        plan = revision.appearance_inputs
        received = plan.directory / "received"
        previous = self.fx.root / "previous-received"
        received.rename(previous)
        received.mkdir()
        marker = received / "replacement.png"
        marker.write_bytes(b"different owner")
        with self.assertRaises(ValueError):
            revision.verify()
        plan.abort()
        self.assertEqual(marker.read_bytes(), b"different owner")

    def test_failure_after_private_copy_removes_only_created_inputs_and_channel(self):
        write = revisions._write
        def fail(path, raw):
            if Path(path).name == revisions.MANIFEST:
                raise OSError("owned failure after all copies")
            return write(path, raw)
        with patch.object(revisions, "_write", side_effect=fail), self.assertRaises(OSError):
            self.prepare()
        self.assertFalse((self.fx.lease.directory / appearance.DIRECTORY).exists())
        self.assertFalse((self.fx.lease.directory / "inputs").exists())
        self.assertTrue((self.fx.lease.directory / "owner.json").exists())

    def test_existing_foreign_channel_is_never_overwritten_or_removed(self):
        directory = self.fx.lease.directory / appearance.DIRECTORY
        directory.mkdir()
        marker = directory / "foreign.json"
        marker.write_bytes(b"another owner")
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertEqual(marker.read_bytes(), b"another owner")

    def test_fingerprint_rejects_unknown_unbound_or_unpinned_recipe(self):
        original = self.prepare().manifest
        variants = []
        for field, value in (("runId", "a" * 32), ("quickSkinSha256", "b" * 64),
                             ("descriptorSha256", "c" * 64), ("unknown", True), ("sessionId", "invalid")):
            altered = copy.deepcopy(original)
            altered["roomAppearance"][field] = value
            variants.append(altered)
        missing = copy.deepcopy(original); missing.pop("roomAppearance"); variants.append(missing)
        missing_join = copy.deepcopy(original); missing_join.pop("worldJoin"); variants.append(missing_join)
        for altered in variants:
            with self.subTest(recipe=altered.get("roomAppearance")), self.assertRaises(ValueError):
                comparison.execution_fingerprint(altered)


if __name__ == "__main__":
    unittest.main()
