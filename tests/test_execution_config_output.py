"""Private COMMON output, exact-child retention, and interrupted writeback."""

import hashlib
import json
import os
import secrets
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from launcher import execution_config_output as output
from launcher import execution_configs as configs
from launcher import execution_lifecycle as execution
from launcher import execution_revision, game_runs, sessions


SOURCE = (b"# private player note: do not capture this comment\r\n"
          b"attributeAdvancedTooltipDebugInfo = true # keep my note\r\n"
          b"logLegacyTagWarnings = 'dev_short'\r\n"
          b'logUntranslatedItemTagWarnings = "SILENCED"\r\n'
          b"maxAdhocChannelLimit = 2_048\r\n"
          b"splitPacketMaxSizeLimitMb = 128\r\n")


class ConfigOutputTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.profile = "a" * 32
        self.instance = self.root / "instances" / self.profile
        self.source = self.instance / configs.CONFIG_PATH
        self.source.parent.mkdir(parents=True)
        self.source.write_bytes(SOURCE)
        self.owner = sessions.process_identity(os.getpid())
        self.identity = {"pid": 4294000000, "birth": "123456789"}
        self.child = SimpleNamespace(pid=self.identity["pid"], identity=self.identity,
                                     poll=Mock(return_value=None))
        # This suite tests the output/lifecycle boundary. The route suite owns
        # actual receipt validation; an explicit negative case below proves the
        # boundary is required before accepting changed values.
        self.route = self.enterContext(patch.object(output, "_route_confirmed", return_value=True))

    def prepare(self, *, slot=0, instance=None):
        instance = instance or self.instance
        source = instance / configs.CONFIG_PATH
        lease = execution.begin(self.root, profile_id=self.profile, run_id=secrets.token_hex(16),
                                slot=slot, session="b" * 24, owner=self.owner)
        seed = lease.directory / output.SEED
        seed.parent.mkdir(parents=True)
        seed.write_bytes(configs.project(source.read_bytes()))
        working = output.prepare(lease.directory, instance=instance,
                                 source_bytes=source.read_bytes(), source_info=source.stat())
        digest = output.verify_prepared(lease.directory)
        raw_seed = seed.read_bytes()
        manifest = {"format": execution_revision.FORMAT,
                    "files": [{"path": configs.SEED_PATH, "size": len(raw_seed),
                               "sha256": hashlib.sha256(raw_seed).hexdigest(),
                               "sha512": hashlib.sha512(raw_seed).hexdigest()}],
                    "configurationInputs": {"policy": configs.POLICY, "outputDescriptorSha256": digest}}
        raw = execution_revision._canonical(manifest)
        (lease.directory / execution_revision.MANIFEST).write_bytes(raw)
        revision = SimpleNamespace(directory=lease.directory, revision_id=hashlib.sha256(raw).hexdigest(),
                                   manifest=manifest, mod_inputs=True, config_inputs=True)
        return lease, revision, working

    def arm(self, lease, revision):
        lease.arm_suspended(revision, runtime_image=True, mod_inputs=True, config_inputs=True)

    def finish(self, lease, revision):
        self.arm(lease, revision)
        lease.bind_suspended(self.child)
        self.child.poll.return_value = 0
        self.assertTrue(lease.attach(self.child))
        return execution._read(lease.directory)

    def change(self, working):
        changed = configs.project(SOURCE).replace(b"splitPacketMaxSizeLimitMb = 128", b"splitPacketMaxSizeLimitMb = 256")
        working.write_bytes(b"# NightConfig regenerated comments\n" + changed)
        return changed

    def backup(self, lease, instance=None):
        name = "m1h-" + hashlib.sha256(lease.directory.name.encode("ascii")).hexdigest()[:32]
        return (instance or self.instance) / game_runs.BACKUPS / name

    @staticmethod
    def replace_fixture(source, candidate, backup):
        # Test-only stand-in for the Windows native operation. Production on
        # other systems deliberately selects backup-only recovery.
        os.replace(source, backup)
        os.replace(candidate, source)

    def native_fixture(self, function=None):
        self.enterContext(patch.object(output, "_WINDOWS", True))
        return self.enterContext(patch.object(output, "_replace_with_backup", side_effect=function or self.replace_fixture))

    def test_preparation_binds_only_hashes_and_copies_an_independent_seed(self):
        lease, _, working = self.prepare()
        seed = lease.directory / output.SEED
        self.assertEqual(working.read_bytes(), configs.project(SOURCE))
        self.assertFalse(os.path.samefile(seed, working))
        description = (lease.directory / output.DESCRIPTOR).read_bytes()
        self.assertNotIn(b"private player", description)
        self.assertNotIn(str(self.instance).encode(), description)
        self.assertEqual(output.verify_prepared(lease.directory), hashlib.sha256(description).hexdigest())
        self.assertEqual(self.source.read_bytes(), SOURCE)
        self.assertTrue(lease.abort_before_spawn())

    def test_config_handoff_requires_exact_selected_runtime_mod_capability(self):
        lease, revision, _ = self.prepare()
        for options in ({"config_inputs": 1}, {"config_inputs": True},
                        {"config_inputs": True, "runtime_image": True},
                        {"config_inputs": True, "runtime_image": False, "mod_inputs": True}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                lease.arm_suspended(revision, **options)
        revision.config_inputs = False
        with self.assertRaises(ValueError):
            self.arm(lease, revision)
        self.assertEqual(execution._read(lease.directory)["state"], "preparing")
        self.assertTrue(lease.abort_before_spawn())

    def test_pre_spawn_checks_working_seed_descriptor_and_source(self):
        for path, mutation in ((output.WORKING, b"bad"), (output.SEED, b"bad"),
                               (output.DESCRIPTOR, b"{}"), (None, SOURCE + b"# later edit\n")):
            with self.subTest(path=path):
                self.source.write_bytes(SOURCE)
                lease, _, _ = self.prepare()
                target = lease.directory / path if path else self.source
                target.write_bytes(mutation)
                with self.assertRaises(ValueError):
                    output.verify_prepared(lease.directory)
                self.assertTrue(lease.abort_before_spawn())

    def test_preparation_rejects_a_stale_source_and_a_foreign_instance(self):
        lease = execution.begin(self.root, profile_id=self.profile, run_id=secrets.token_hex(16),
                                session="b" * 24, owner=self.owner)
        seed = lease.directory / output.SEED
        seed.parent.mkdir(parents=True)
        seed.write_bytes(configs.project(SOURCE))
        info = self.source.stat()
        self.source.write_bytes(SOURCE + b"# changed\n")
        with self.assertRaises(ValueError):
            output.prepare(lease.directory, instance=self.instance, source_bytes=SOURCE, source_info=info)
        with self.assertRaises(ValueError):
            output.prepare(lease.directory, instance=self.root, source_bytes=SOURCE, source_info=info)
        self.assertFalse((lease.directory / output.DESCRIPTOR).exists())

    def test_semantically_unchanged_working_never_rewrites_original_notes(self):
        lease, revision, working = self.prepare()
        working.write_bytes(b"# generated by FML\n" + configs.project(SOURCE))
        self.finish(lease, revision)
        self.route.return_value = False
        self.assertFalse(lease.discard_finished())
        self.assertEqual(execution.prune(self.root), 1)
        self.assertEqual(self.source.read_bytes(), SOURCE)
        self.assertFalse((self.instance / game_runs.BACKUPS).exists())

    def test_changed_working_without_confirmed_consumer_receipt_remains_retained(self):
        lease, revision, working = self.prepare()
        self.change(working)
        self.finish(lease, revision)
        self.route.return_value = False
        self.assertEqual(execution.prune(self.root), 0)
        self.assertEqual(self.source.read_bytes(), SOURCE)
        self.assertFalse((self.instance / game_runs.BACKUPS).exists())

    def test_changed_values_are_saved_and_replaced_only_after_exact_exit(self):
        lease, revision, working = self.prepare()
        projection = self.change(working)
        self.arm(lease, revision)
        lease.bind_suspended(self.child)
        native = self.native_fixture()
        with patch.object(execution, "process_identity", return_value=self.identity):
            self.assertEqual(execution.prune(self.root), 0)
            native.assert_not_called()
        self.child.poll.return_value = 0
        self.assertTrue(lease.attach(self.child))
        original_atomic = execution.atomic_json
        def terminal(path, value):
            if value.get("handoff") == execution.MODS_RUNTIME_SUSPENDED_HANDOFF:
                result = json.loads((self.backup(lease) / output.RESULT).read_bytes())
                self.assertEqual(result["state"], "applied")
                self.assertEqual(value["state"], "finished")
            return original_atomic(path, value)
        with patch.object(execution, "atomic_json", side_effect=terminal):
            self.assertEqual(execution.prune(self.root), 1)
        native.assert_called_once()
        self.assertEqual(self.source.read_bytes(), configs.merge_projection(SOURCE, projection))
        self.assertIn(b"private player note", self.source.read_bytes())
        self.assertEqual((self.backup(lease) / output.ORIGINAL).read_bytes(), SOURCE)
        self.assertEqual((self.backup(lease) / output.PROJECTION).read_bytes(), projection)

    def test_restart_probes_exact_child_not_spawner_and_preserves_pending_unknown(self):
        lease, revision, working = self.prepare()
        self.change(working)
        self.arm(lease, revision)
        self.native_fixture()
        with patch.object(execution, "process_identity", return_value=None):
            self.assertEqual(execution.prune(self.root), 0)
        lease.bind_suspended(self.child)
        for identity in (self.identity, {**self.identity, "birth": "unknown"}):
            with patch.object(execution, "process_identity", return_value=identity):
                self.assertEqual(execution.prune(self.root), 0)
        with patch.object(execution, "process_identity", return_value=None):
            self.assertEqual(execution.prune(self.root), 1)

    def test_live_scope_adds_initial_values_only_after_both_consumer_receipts(self):
        lease, revision, _ = self.prepare()
        self.arm(lease, revision)
        lease.bind_suspended(self.child)
        for mods, config, scope, initial in ((False, True, "classpath-java", False),
                                             (True, False, "classpath-java-mods", False),
                                             (True, True, "classpath-java-mods", True)):
            with self.subTest(mods=mods, config=config), \
                    patch.object(execution, "process_identity", return_value=self.identity), \
                    patch("launcher.execution_mod_route.confirmed", return_value=mods), \
                    patch("launcher.execution_config_route.confirmed", return_value=config):
                summary = execution.active_runs(self.root)[0]["execution"]
                self.assertEqual(summary["scope"], scope)
                self.assertEqual(summary.get("initialConfig"), "neoforge-common-v1" if initial else None)
        with patch.object(execution, "process_identity", return_value=None):
            self.assertNotIn("execution", execution.active_runs(self.root)[0])

    def test_source_edit_delete_or_same_bytes_replacement_saves_a_conflict(self):
        for change in ("edit", "delete", "replace"):
            with self.subTest(change=change):
                self.source.write_bytes(SOURCE)
                self.child.poll.return_value = None
                lease, revision, working = self.prepare()
                projection = self.change(working)
                self.finish(lease, revision)
                if change == "edit":
                    self.source.write_bytes(SOURCE + b"# editor changed this\n")
                elif change == "delete":
                    self.source.unlink()
                else:
                    other = self.source.with_suffix(".new")
                    other.write_bytes(SOURCE)
                    os.replace(other, self.source)
                before = self.source.read_bytes() if self.source.exists() else None
                with patch.object(output, "_replace_with_backup") as native:
                    self.assertEqual(execution.prune(self.root), 1)
                    native.assert_not_called()
                self.assertEqual(self.source.read_bytes() if self.source.exists() else None, before)
                self.assertEqual((self.backup(lease) / output.PROJECTION).read_bytes(), projection)
                result = json.loads((self.backup(lease) / output.RESULT).read_bytes())
                self.assertEqual((result["state"], result["reason"]), ("conflict", "source-changed"))

    def test_failed_backup_publication_retains_lease_and_retries_without_source_loss(self):
        lease, revision, working = self.prepare()
        self.change(working)
        self.finish(lease, revision)
        native = self.native_fixture()
        with patch.object(output, "atomic_json", side_effect=OSError("disk full")):
            self.assertEqual(execution.prune(self.root), 0)
        self.assertEqual(self.source.read_bytes(), SOURCE)
        native.assert_not_called()
        self.assertEqual(execution.prune(self.root), 1)
        native.assert_called_once()

    def test_restart_after_native_success_never_replaces_backup_twice(self):
        lease, revision, working = self.prepare()
        projection = self.change(working)
        self.finish(lease, revision)
        def committed_then_failed(*args):
            self.replace_fixture(*args)
            raise OSError("interrupted after native publication")
        native = self.native_fixture(committed_then_failed)
        self.assertEqual(execution.prune(self.root), 0)
        self.assertEqual(self.source.read_bytes(), configs.merge_projection(SOURCE, projection))
        self.assertEqual(execution.prune(self.root), 1)
        native.assert_called_once()
        self.assertEqual((self.backup(lease) / output.ORIGINAL).read_bytes(), SOURCE)

    def test_later_edit_after_interrupted_publication_is_never_overwritten(self):
        lease, revision, working = self.prepare()
        self.change(working)
        self.finish(lease, revision)
        def committed_then_failed(*args):
            self.replace_fixture(*args)
            raise OSError("interrupted")
        native = self.native_fixture(committed_then_failed)
        self.assertEqual(execution.prune(self.root), 0)
        later = SOURCE + b"# a later edit must win\n"
        self.source.write_bytes(later)
        self.assertEqual(execution.prune(self.root), 1)
        self.assertEqual(self.source.read_bytes(), later)
        native.assert_called_once()

    def test_race_inside_native_replacement_keeps_the_actual_displaced_bytes(self):
        lease, revision, working = self.prepare()
        self.change(working)
        self.finish(lease, revision)
        raced = SOURCE + b"# arrived after the last comparison\n"
        def racing_replace(source, candidate, backup):
            source.write_bytes(raced)
            self.replace_fixture(source, candidate, backup)
        self.native_fixture(racing_replace)
        self.assertEqual(execution.prune(self.root), 1)
        self.assertEqual((self.backup(lease) / output.ORIGINAL).read_bytes(), raced)
        result = json.loads((self.backup(lease) / output.RESULT).read_bytes())
        self.assertEqual((result["state"], result["reason"]), ("conflict", "displaced-changed"))

    def test_source_edit_after_staging_is_observed_before_native_replacement(self):
        lease, revision, working = self.prepare()
        self.change(working)
        self.finish(lease, revision)
        native = self.native_fixture()
        original_write = output._write_new
        later = SOURCE + b"# edited while the candidate was being staged\n"
        def edit_after_staging(path, raw):
            original_write(path, raw)
            if path == lease.directory / output.CANDIDATE:
                self.source.write_bytes(later)
        with patch.object(output, "_write_new", side_effect=edit_after_staging):
            self.assertEqual(execution.prune(self.root), 1)
        self.assertEqual(self.source.read_bytes(), later)
        native.assert_not_called()

    def test_failed_native_partial_move_without_a_source_remains_retained(self):
        lease, revision, working = self.prepare()
        self.change(working)
        self.finish(lease, revision)
        def partial(source, candidate, backup):
            os.replace(source, backup)
            raise OSError("ambiguous native partial failure")
        native = self.native_fixture(partial)
        self.assertEqual(execution.prune(self.root), 0)
        self.assertEqual(execution.prune(self.root), 0)
        native.assert_called_once()
        self.assertEqual((self.backup(lease) / output.ORIGINAL).read_bytes(), SOURCE)
        self.assertTrue((lease.directory / output.CANDIDATE).exists())
        self.assertTrue(working.exists())

    def test_marker_failure_before_or_after_publication_has_an_idempotent_recovery(self):
        for committed in (False, True):
            with self.subTest(committed=committed):
                self.source.write_bytes(SOURCE)
                self.child.poll.return_value = None
                lease, revision, working = self.prepare()
                self.change(working)
                self.finish(lease, revision)
                original = execution.atomic_json
                native = self.native_fixture()
                def fail(path, value):
                    if committed:
                        original(path, value)
                    raise OSError("owner marker unavailable")
                with patch.object(execution, "atomic_json", side_effect=fail):
                    self.assertEqual(execution.prune(self.root), 0)
                self.assertTrue(lease.directory.exists())
                self.assertEqual(execution.prune(self.root), 1)
                native.assert_called_once()

    def test_invalid_working_or_revision_binding_never_downgrades_the_tag(self):
        for kind in ("working", "descriptor", "revision"):
            with self.subTest(kind=kind):
                self.child.poll.return_value = None
                lease, revision, working = self.prepare()
                self.change(working)
                self.finish(lease, revision)
                if kind == "working":
                    working.write_bytes(b"credential = 'never read this as a supported config'\n")
                elif kind == "descriptor":
                    path = lease.directory / output.DESCRIPTOR
                    value = json.loads(path.read_bytes())
                    value["source"]["sha256"] = "f" * 64
                    sessions.atomic_json(path, value)
                else:
                    path = lease.directory / execution_revision.MANIFEST
                    path.write_bytes(path.read_bytes() + b" ")
                with patch.object(output, "_replace_with_backup") as native:
                    self.assertEqual(execution.prune(self.root), 0)
                    native.assert_not_called()
                self.assertEqual(execution._read(lease.directory)["handoff"], execution.CONFIGS_RUNTIME_SUSPENDED_HANDOFF)
                self.assertEqual(self.source.read_bytes(), SOURCE)

    def test_a_replaced_instance_is_not_written(self):
        lease, revision, working = self.prepare()
        self.change(working)
        self.finish(lease, revision)
        previous = self.instance.with_name("previous")
        self.instance.rename(previous)
        self.source.parent.mkdir(parents=True)
        self.source.write_bytes(SOURCE)
        self.assertEqual(execution.prune(self.root), 0)
        self.assertFalse((self.instance / game_runs.BACKUPS).exists())

    def test_working_projection_and_original_backup_are_not_shareable_inputs(self):
        lease, revision, working = self.prepare()
        self.change(working)
        self.finish(lease, revision)
        self.native_fixture()
        self.assertEqual(execution.prune(self.root), 1)
        projection = (self.backup(lease) / output.PROJECTION).read_bytes()
        self.assertNotIn(b"private player", projection)
        self.assertNotIn(b"NightConfig", projection)
        self.assertEqual([row["path"] for row in revision.manifest["files"]], [configs.SEED_PATH])
        self.assertFalse((self.root / "run-snapshots").exists())

    def test_positive_slot_updates_its_persistent_config_without_touching_slot_zero(self):
        slot = game_runs.prepare(self.root, self.profile, self.instance, 1)
        lease, revision, working = self.prepare(slot=1, instance=slot)
        projection = self.change(working)
        self.finish(lease, revision)
        self.native_fixture()
        self.assertEqual(execution.prune(self.root), 1)
        self.assertEqual(self.source.read_bytes(), SOURCE)
        self.assertEqual((slot / configs.CONFIG_PATH).read_bytes(), configs.merge_projection(SOURCE, projection))
        self.assertTrue((self.backup(lease, slot) / output.PROJECTION).exists())

    def test_non_windows_recovery_saves_result_without_replacing_source(self):
        lease, revision, working = self.prepare()
        projection = self.change(working)
        self.finish(lease, revision)
        with patch.object(output, "_WINDOWS", False), patch.object(output, "_replace_with_backup") as native:
            self.assertEqual(execution.prune(self.root), 1)
            native.assert_not_called()
        self.assertEqual(self.source.read_bytes(), SOURCE)
        self.assertEqual((self.backup(lease) / output.PROJECTION).read_bytes(), projection)
        result = json.loads((self.backup(lease) / output.RESULT).read_bytes())
        self.assertEqual(result["reason"], "unsupported-platform")

    def test_outcome_callback_sees_only_sanitized_durable_results_before_cleanup(self):
        for expected in ("unchanged", "applied", "conflict"):
            with self.subTest(expected=expected):
                self.source.write_bytes(SOURCE)
                self.child.poll.return_value = None
                lease, revision, working = self.prepare()
                if expected != "unchanged":
                    self.change(working)
                self.finish(lease, revision)
                if expected == "conflict":
                    self.source.write_bytes(SOURCE + b"# external change\n")
                self.native_fixture()
                observed = []
                def notify(value):
                    self.assertTrue(lease.directory.exists())
                    self.assertEqual(execution._read(lease.directory)["handoff"], execution.MODS_RUNTIME_SUSPENDED_HANDOFF)
                    observed.append(value)
                self.assertEqual(execution.prune(self.root, on_config_outcome=notify), 1)
                self.assertEqual(observed, [{"profile": self.profile, "status": expected}])

    def test_notification_failure_does_not_block_durable_result_cleanup(self):
        lease, revision, working = self.prepare()
        self.change(working)
        self.finish(lease, revision)
        self.source.write_bytes(SOURCE + b"# conflict\n")
        notice = Mock(side_effect=RuntimeError("UI is closing"))
        self.assertEqual(execution.prune(self.root, on_config_outcome=notice), 1)
        notice.assert_called_once_with({"profile": self.profile, "status": "conflict"})
        self.assertTrue((self.backup(lease) / output.PROJECTION).exists())

    def test_conflict_notice_is_recovered_after_terminal_marker_was_already_committed(self):
        lease, revision, working = self.prepare()
        self.change(working)
        self.finish(lease, revision)
        self.source.write_bytes(SOURCE + b"# another editor\n")
        original = execution.atomic_json
        def committed(path, value):
            original(path, value)
            raise OSError("interrupted before notification")
        notice = Mock()
        with patch.object(execution, "atomic_json", side_effect=committed):
            self.assertEqual(execution.prune(self.root, on_config_outcome=notice), 0)
        notice.assert_not_called()
        self.assertEqual(execution.prune(self.root, on_config_outcome=notice), 1)
        notice.assert_called_once_with({"profile": self.profile, "status": "conflict"})

    def test_shared_working_file_is_never_accepted_for_writeback(self):
        lease, revision, working = self.prepare()
        self.change(working)
        self.finish(lease, revision)
        other = self.root / "another-owner.toml"
        os.link(working, other)
        self.assertEqual(execution.prune(self.root), 0)
        self.assertEqual(self.source.read_bytes(), SOURCE)
        self.assertTrue(working.exists())

    @unittest.skipUnless(os.name == "nt", "real ReplaceFileW requires Windows")
    def test_native_windows_replacement_preserves_displaced_original(self):
        self.root = self.root / "Д x"
        self.instance = self.root / "instances" / self.profile
        self.source = self.instance / configs.CONFIG_PATH
        self.source.parent.mkdir(parents=True)
        self.source.write_bytes(SOURCE)
        lease, revision, working = self.prepare()
        projection = self.change(working)
        self.finish(lease, revision)
        self.assertEqual(execution.prune(self.root), 1)
        self.assertEqual(self.source.read_bytes(), configs.merge_projection(SOURCE, projection))
        self.assertEqual((self.backup(lease) / output.ORIGINAL).read_bytes(), SOURCE)
        result = json.loads((self.backup(lease) / output.RESULT).read_bytes())
        self.assertEqual(result["state"], "applied")


if __name__ == "__main__":
    unittest.main()
