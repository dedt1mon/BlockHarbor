"""A reopened Development window observes exit without owning the old Popen."""

import hashlib
import secrets
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from main import App
from launcher import execution_config_output as output, execution_configs as configs
from launcher import execution_lifecycle as execution, execution_revision, product, sessions


SOURCE = (b"attributeAdvancedTooltipDebugInfo = true\n"
          b'logLegacyTagWarnings = "DEV_SHORT"\n'
          b'logUntranslatedItemTagWarnings = "SILENCED"\n'
          b"maxAdhocChannelLimit = 2048\n"
          b"splitPacketMaxSizeLimitMb = 128\n")


class ReopenedConfigRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(product, "_identity", product.make_identity("development", "1" * 40)))
        self.app = App(self.root)
        self.addCleanup(lambda: self.app.close())
        self.profile = self.app.store.create("Recovery fixture", "1.21.1", "neoforge")
        instance = self.app.store.folder(self.profile)
        source = instance / configs.CONFIG_PATH
        source.parent.mkdir(exist_ok=True)
        source.write_bytes(SOURCE)
        self.lease = execution.begin(self.root, profile_id=self.profile, run_id=secrets.token_hex(16),
                                     session=self.app.coordinator.session, owner=self.app.coordinator.owner)
        seed = self.lease.directory / output.SEED
        seed.parent.mkdir(parents=True)
        seed.write_bytes(SOURCE)
        self.working = output.prepare(self.lease.directory, instance=instance,
                                      source_bytes=SOURCE, source_info=source.stat())
        digest = output.verify_prepared(self.lease.directory)
        manifest = {"format": execution_revision.FORMAT,
                    "files": [{"path": configs.SEED_PATH, "size": len(SOURCE),
                               "sha256": hashlib.sha256(SOURCE).hexdigest(),
                               "sha512": hashlib.sha512(SOURCE).hexdigest()}],
                    "configurationInputs": {"policy": configs.POLICY, "outputDescriptorSha256": digest}}
        raw = execution_revision._canonical(manifest)
        (self.lease.directory / execution_revision.MANIFEST).write_bytes(raw)
        revision = SimpleNamespace(directory=self.lease.directory,
                                   revision_id=hashlib.sha256(raw).hexdigest(), manifest=manifest,
                                   mod_inputs=True, config_inputs=True)
        self.identity = {"pid": 4294000000, "birth": "123456789"}
        self.child = SimpleNamespace(pid=self.identity["pid"], identity=self.identity, poll=Mock(return_value=None))
        self.lease.arm_suspended(revision, runtime_image=True, mod_inputs=True, config_inputs=True)
        self.lease.bind_suspended(self.child)
        self.lease.attach(self.child)

    def probe(self, state):
        def identity(pid):
            if pid != self.identity["pid"]:
                return sessions.process_identity(pid)
            return (self.identity if state == "alive" else
                    {**self.identity, "birth": "unknown"} if state == "unknown" else None)
        return patch.object(execution, "process_identity", side_effect=identity)

    def reopen(self):
        self.app.close()
        with self.probe("alive"):
            self.app = App(self.root)  # Actual startup recovery sees the surviving child.
        for owner, name in ((self.app.play_activity, "observe"),
                            (self.app.community, "tick_notifications"),
                            (self.app.updates, "tick_auto"), (self.app.updates, "monitor_pending"),
                            (self.app.experience, "notify")):
            self.enterContext(patch.object(owner, name))
        self.assertIsNone(self.app.child)
        self.assertEqual(self.app.games, {})
        self.assertFalse(self.app.pending_execution_recovery)
        self.assertTrue(self.lease.directory.exists())

    def wait_job(self):
        deadline = time.monotonic() + 5
        while self.app.job_snapshot()["busy"] and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertFalse(self.app.job_snapshot()["busy"])

    def test_reopened_window_schedules_real_recovery_after_the_surviving_child_exits(self):
        self.reopen()
        detector = execution.recoverable_config_outputs
        def read_only(root):
            self.assertFalse(self.app.process_lock.locked())
            return detector(root)
        with patch.object(execution, "recoverable_config_outputs", side_effect=read_only), \
                patch.object(self.app, "start_job", wraps=self.app.start_job) as start:
            with self.probe("alive"):
                self.app.background_maintenance()
            start.assert_not_called()
            self.app._next_execution_recovery_check = 0.0
            with self.probe("dead"):
                self.assertTrue(self.app.profile_running(self.profile))  # The output still reserves this profile.
                self.app.background_maintenance()
                self.wait_job()
                self.assertFalse(self.lease.directory.exists())
                self.assertFalse(self.app.profile_running(self.profile))
                self.app._next_execution_recovery_check = 0.0
                self.app.background_maintenance()
            start.assert_called_once()
            self.assertNotIn("profile", start.call_args.kwargs)

    def test_retained_output_is_not_an_automatic_job_loop(self):
        self.reopen()
        with self.probe("dead"), patch.object(output, "finalize", return_value=False) as finalize, \
                patch.object(self.app, "start_job", wraps=self.app.start_job) as start:
            self.app.background_maintenance()
            self.wait_job()
            for _ in range(3):
                self.app._next_execution_recovery_check = 0.0
                self.app.background_maintenance()
            start.assert_called_once()
            finalize.assert_called_once()
            self.assertTrue(self.lease.directory.exists())
            # Normal user operations retain their existing recovery retry.
            with self.app.coordinator.operation():
                pass
            self.assertEqual(finalize.call_count, 2)

    def test_failed_scheduling_keeps_the_pending_request_for_the_existing_worker(self):
        self.reopen()
        real_start = self.app.start_job
        calls = []
        def schedule(*args, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                raise ValueError("another operation won the queue")
            return real_start(*args, **kwargs)
        with self.probe("dead"), patch.object(self.app, "start_job", side_effect=schedule):
            self.app.background_maintenance()
            self.assertTrue(self.app.pending_execution_recovery)
            self.app.background_maintenance()
            self.wait_job()
        self.assertEqual(len(calls), 2)
        self.assertFalse(self.app.pending_execution_recovery)
        self.assertFalse(self.lease.directory.exists())

    def test_periodic_probe_is_throttled_and_skipped_for_busy_or_stable_windows(self):
        self.reopen()
        with patch.object(execution, "recoverable_config_outputs", return_value=frozenset()) as detector, \
                patch("main.time.monotonic", return_value=100.0), patch.object(self.app, "start_job") as start:
            self.app.background_maintenance()
            self.app.background_maintenance()
            detector.assert_called_once_with(self.root)
            self.app._next_execution_recovery_check = 0.0
            self.app.job["busy"] = True
            self.app.background_maintenance()
            self.app.job["busy"] = False
            with patch.object(self.app, "execution_snapshots", None):
                self.app.background_maintenance()
            detector.assert_called_once()
            start.assert_not_called()

    def test_detector_is_read_only_and_does_not_treat_unknown_birth_as_exit(self):
        before = {name: (self.lease.directory / name).read_bytes()
                  for name in (execution.MARKER, output.DESCRIPTOR, output.WORKING)}
        with patch.object(output, "finalize") as finalize, patch.object(execution, "_remove") as remove:
            for state in ("alive", "unknown"):
                with self.probe(state):
                    self.assertEqual(execution.recoverable_config_outputs(self.root), frozenset())
            with self.probe("dead"):
                self.assertEqual(execution.recoverable_config_outputs(self.root), frozenset({self.lease.directory.name}))
            finalize.assert_not_called()
            remove.assert_not_called()
        self.assertEqual({name: (self.lease.directory / name).read_bytes() for name in before}, before)

    def test_unavailable_process_probe_does_not_schedule_speculative_recovery(self):
        self.reopen()
        with patch.object(execution, "process_identity", side_effect=PermissionError("query denied")), \
                patch.object(self.app, "start_job") as start:
            self.app.background_maintenance()
            self.app._next_execution_recovery_check = 0.0
            self.app.background_maintenance()
        start.assert_not_called()
        self.assertFalse(self.app.pending_execution_recovery)
        self.assertTrue(self.lease.directory.exists())

    def test_detector_recovers_a_committed_config_tombstone_without_a_process_probe(self):
        self.child.poll.return_value = 0
        self.lease.attach(self.child)
        row = execution._read(self.lease.directory)
        sessions.atomic_json(self.lease.directory / execution.MARKER,
                             {**row, "handoff": execution.MODS_RUNTIME_SUSPENDED_HANDOFF})
        with patch.object(execution, "process_identity", side_effect=AssertionError("already finished")):
            self.assertEqual(execution.recoverable_config_outputs(self.root), frozenset({self.lease.directory.name}))


if __name__ == "__main__":
    unittest.main()
