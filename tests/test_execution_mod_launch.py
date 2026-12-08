"""Actual game.launch_local wiring for the selected private-mod route.

The command builder, snapshot capability, revision copies and lease journal
are production code. The small owned loader/runtime catalog is explicitly
mocked, as is native process creation; these tests never execute a JVM or
claim native Windows acceptance.
"""

import base64
import hashlib
import json
import os
import platform
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import minecraft_launcher_lib as mc

from execution_java_fixture import mock_image, write_image
from test_execution_neoforge import FIXTURE_LIBRARY, LOADER_JSON, jar, write_fixture
from launcher import builtin_mods, execution_java as java, execution_lifecycle as leases
from launcher import execution_mod_route as route, execution_neoforge as neo
from launcher import execution_mods
from launcher import execution_revision as revisions, game, lifecycle, run_manifest, run_snapshots, sessions


class ExecutionModLaunchTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.profile, self.run, self.slot = "a" * 32, "b" * 32, 1
        self.cache = self.root / "cache"
        self.instance = self.root / "game-runs" / self.profile / "slot-1"
        self.instance.mkdir(parents=True)
        write_fixture(self.cache)
        self.enterContext(mock_image(write_image(self.cache)))
        # Every owned fixture JAR must pass the ordinary archive policy. None
        # needs an exception for the upstream named modules or discovery SPI.
        self.enterContext(patch.object(execution_mods, "_library_allowlist", return_value={}))
        self.java = str(self.cache / java.ROOT / java.EXECUTABLE)
        loader = self.cache / route.LOADER
        loader.parent.mkdir(parents=True, exist_ok=True)
        loader.write_bytes(jar(b"owned loader fixture, never executed"))
        self.enterContext(patch.object(route, "LOADER_SHA256", hashlib.sha256(loader.read_bytes()).hexdigest()))
        metadata = json.loads((self.cache / LOADER_JSON).read_text(encoding="utf-8"))
        metadata["libraries"].append({"name": "net.neoforged.fancymodloader:loader:4.0.45",
                                     "downloads": {"artifact": {"path": route.LOADER.removeprefix("libraries/")}}})
        (self.cache / LOADER_JSON).write_text(json.dumps(metadata), encoding="utf-8")
        (self.instance / game.STAMP).write_text(json.dumps({
            "id": neo.RUNTIME["installedId"], "version": neo.RUNTIME["minecraft"],
            "loader": "neoforge", "loader_version": neo.RUNTIME["loaderVersion"], "cache": str(self.cache),
        }), encoding="utf-8")
        self.mod = self.instance / "mods/Example.jar"
        self.mod.parent.mkdir()
        self.mod.write_bytes(jar(b"selected slot mod"))
        self.original_mod = self.mod.read_bytes()
        self.world = self.instance / "saves/World/level.dat"
        self.world.parent.mkdir(parents=True)
        self.world.write_bytes(b"existing world")
        self.options = self.instance / "options.txt"
        self.options.write_bytes(b"existing player settings")
        self.privacy = self.instance / "config/skin-privacy.json"
        self.privacy.parent.mkdir()
        self.privacy.write_bytes(b"allowed")
        self.prepared = game.prepare_launch(
            self.cache, self.instance, expected_installed=neo.RUNTIME["installedId"],
            expected_version="1.21.1", expected_loader="neoforge")
        self.snapshots = run_snapshots.RunSnapshots(self.root)
        self.leases, self.attempts, self.events, self.messages = [], [], [], []
        self.on_capture = None
        self.skins_allowed = True
        self.command = self.spawn_cwd = self.spawn_environment = self.privacy_at_spawn = None
        identity = {"pid": 4294000000, "birth": "123456789"}
        self.process = Mock(pid=identity["pid"], identity=identity)
        self.process.poll.return_value = None
        self.process.wait.side_effect = subprocess.TimeoutExpired("owned process fixture", 1.25)
        # Only the Windows image eligibility/catalog is mocked. Global os.name
        # stays untouched, so pathlib and other tests keep their real host.
        self.enterContext(patch.object(platform, "architecture", return_value=("64bit", "")))
        self.enterContext(patch.object(mc.runtime, "get_executable_path", return_value=self.java))
        self.enterContext(patch.object(mc.natives, "extract_natives", side_effect=self.extract))
        self.enterContext(patch.object(builtin_mods, "require_loader"))
        self.enterContext(patch.object(game.threading, "Thread", return_value=SimpleNamespace(start=lambda: None)))
        self.native = self.enterContext(patch.object(game, "_execution_spawner", side_effect=self.native_starter))
        self.popen = self.enterContext(patch.object(game.subprocess, "Popen",
                                                   side_effect=AssertionError("Unexpected Popen fallback")))
        self.enterContext(patch.dict(os.environ, {key: "" for key in
            ("JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS", "CLASSPATH", "MOD_CLASSES")}))
        self.capture = Mock(side_effect=self.capture_inputs)

    @staticmethod
    def extract(installed, cache, natives):
        (natives / "owned.dll").write_bytes(b"owned native fixture")

    def begin(self):
        lease = leases.begin(self.root, profile_id=self.profile, run_id=self.run, slot=self.slot,
                             session="c" * 24, owner=sessions.process_identity(os.getpid()))
        self.leases.append(lease)
        return lease

    def capture_inputs(self, prepared):
        self.events.append("capture")
        self.assertIs(prepared, self.prepared)
        private = self.leases[0].directory / "inputs"
        # The newly moved callback must preserve the earlier library freeze.
        self.assertTrue(list((private / "j").rglob("*.jar")))
        self.assertTrue((private / "r/bin/java.exe").is_file())
        self.assertFalse((self.leases[0].directory / revisions.MANIFEST).exists())
        attempt = self.snapshots.capture(self.run, self.profile, self.slot, prepared)
        self.attempts.append(attempt)
        if self.on_capture is not None:
            self.on_capture(attempt)
        return attempt

    def apply_privacy(self):
        state = "allowed" if self.skins_allowed else "denied"
        self.events.append("privacy:" + state)
        self.privacy.write_bytes(state.encode("ascii"))

    def native_starter(self, command, instance, environment, stderr):
        self.command, self.spawn_cwd, self.spawn_environment = tuple(command), instance, dict(environment)
        test = self

        class Starter:
            def __enter__(self):
                return self

            def __exit__(self, *arguments):
                return False

            def start(self, *, bind):
                test.events.append("spawn")
                test.privacy_at_spawn = test.privacy.read_bytes()
                row = leases._read(test.leases[0].directory)
                test.assertEqual(row["state"], "spawn-pending")
                test.assertEqual(row["handoff"], leases.MODS_RUNTIME_SUSPENDED_HANDOFF)
                test.assertIs(bind(test.process), True)
                test.assertEqual(leases._read(test.leases[0].directory)["state"], "bound")
                return test.process

        return Starter()

    def launch(self):
        return game.launch_local(self.cache, self.instance, "FixturePlayer", prepared=self.prepared,
                                 before_start=self.apply_privacy, capture=self.capture,
                                 execution_factory=self.begin, status=self.messages.append)

    def manifest(self):
        return json.loads((self.leases[0].directory / revisions.MANIFEST).read_text(encoding="utf-8"))

    def assert_unstarted_clean(self):
        self.native.assert_not_called()
        self.popen.assert_not_called()
        self.assertEqual(len(self.leases), 1)
        self.assertFalse(self.leases[0].directory.exists())
        self.assertEqual(list((self.instance / ".blockharbor-natives").glob("launch-*")), [])
        self.assertEqual(self.world.read_bytes(), b"existing world")
        self.assertEqual(self.options.read_bytes(), b"existing player settings")

    def test_actual_launch_uses_one_strict_capture_and_native_mod_handoff(self):
        self.assertIs(self.launch(), self.process)
        self.capture.assert_called_once_with(self.prepared)
        self.native.assert_called_once()
        self.popen.assert_not_called()
        directory = self.leases[0].directory
        body = self.manifest()
        self.assertEqual(body["scope"], "independent-classpath-java-and-mods")
        self.assertEqual(body["modInputs"]["snapshotId"], self.attempts[0].captured.snapshot_id)
        self.assertFalse(body["shareable"])
        self.assertFalse(body["coverage"]["complete"])
        self.assertEqual(body["compatibility"], "unconfirmed")
        self.assertEqual([row["path"] for row in self.attempts[0].captured.manifest["files"]], ["mods/Example.jar"])
        private = directory / "inputs/m/Example.jar"
        self.assertEqual(private.read_bytes(), self.original_mod)
        self.assertFalse(os.path.samestat(private.stat(), self.mod.stat()))
        self.assertEqual(self.command[0], str(directory / "inputs/r/bin/java.exe"))
        self.assertEqual(self.command[1], "-javaagent:" + str(directory / "inputs" / route.AGENT)
                         + "=config64/1:" + base64.b64encode(
                             str(directory / "inputs" / route.CONFIG).encode("utf-8")).decode("ascii"))
        self.assertEqual(self.command[self.command.index("--gameDir") + 1], str(self.instance))
        self.assertEqual(self.spawn_cwd, self.instance)
        self.assertEqual(self.spawn_environment["JAVA_TOOL_OPTIONS"], "")
        row = leases._read(directory)
        self.assertEqual(row["state"], "running")
        self.assertEqual(row["slot"], self.slot)
        self.assertEqual(row["process"], self.process.identity)
        # A native mock did not execute premain and cannot confirm its receipt.
        self.assertFalse(route.confirmed(directory))
        self.assertEqual(self.world.read_bytes(), b"existing world")
        self.assertEqual(self.options.read_bytes(), b"existing player settings")
        self.assertNotIn(str(self.instance), json.dumps(body))
        self.assertNotIn("FixturePlayer", json.dumps(body))

    def test_shared_library_change_during_capture_keeps_the_earlier_private_freeze(self):
        source = self.cache / FIXTURE_LIBRARY
        original = source.read_bytes()
        self.on_capture = lambda attempt: source.write_bytes(jar(b"new shared generation"))
        self.assertIs(self.launch(), self.process)
        row = next(row for row in self.manifest()["files"] if row["sourcePath"] == FIXTURE_LIBRARY)
        private = self.leases[0].directory / "inputs" / row["path"]
        self.assertEqual(private.read_bytes(), original)
        self.assertNotEqual(source.read_bytes(), original)
        self.assertIn(str(private), self.command[self.command.index("-cp") + 1].split(os.pathsep))
        self.capture.assert_called_once_with(self.prepared)

    def test_required_capture_failure_does_not_fall_back_to_ordinary_play(self):
        with patch.object(run_manifest, "capture", side_effect=OSError("owned capture failure")):
            with self.assertRaises(ValueError) as caught:
                self.launch()
        self.assertNotIsInstance(caught.exception, revisions.UnsupportedExecutionRevision)
        self.assertIsNone(self.attempts[0].captured)
        self.assert_unstarted_clean()
        self.assertEqual(self.mod.read_bytes(), self.original_mod)

    def test_cancellation_during_capture_removes_only_unstarted_execution_files(self):
        scope = lifecycle.CancellationScope()
        self.on_capture = lambda attempt: scope.cancel()
        with lifecycle.bind(scope), self.assertRaises(lifecycle.OperationCancelled):
            self.launch()
        self.assert_unstarted_clean()
        self.assertEqual(self.mod.read_bytes(), self.original_mod)

    def test_cancellation_after_full_mod_recheck_cannot_reach_native_start(self):
        scope = lifecycle.CancellationScope()
        original = revisions.PreparedRevision.recheck_mod_sources

        def cancel_after_check(revision):
            original(revision)
            scope.cancel()

        with patch.object(revisions.PreparedRevision, "recheck_mod_sources", cancel_after_check), \
                lifecycle.bind(scope), self.assertRaises(lifecycle.OperationCancelled):
            self.launch()
        self.assert_unstarted_clean()
        self.assertEqual(self.mod.read_bytes(), self.original_mod)

    def test_privacy_revoked_during_final_recheck_is_applied_before_spawn(self):
        original = revisions.PreparedRevision.recheck_mod_sources

        def revoke_after_check(revision):
            original(revision)
            self.skins_allowed = False
            self.events.append("privacy-revoked")

        with patch.object(revisions.PreparedRevision, "recheck_mod_sources", revoke_after_check):
            self.assertIs(self.launch(), self.process)
        self.assertEqual(self.privacy_at_spawn, b"denied")
        self.assertLess(self.events.index("capture"), self.events.index("privacy-revoked"))
        self.assertLess(self.events.index("privacy-revoked"), self.events.index("privacy:denied"))
        self.assertLess(self.events.index("privacy:denied"), self.events.index("spawn"))
        self.assertEqual((self.leases[0].directory / "inputs/m/Example.jar").read_bytes(), self.original_mod)
        self.capture.assert_called_once_with(self.prepared)

    def test_source_changed_after_full_recheck_is_rejected_at_final_spawn_guard(self):
        original = revisions.PreparedRevision.recheck_mod_sources
        changed = jar(b"later source mod generation")

        def change_after_check(revision):
            original(revision)
            self.mod.write_bytes(changed)

        with patch.object(revisions.PreparedRevision, "recheck_mod_sources", change_after_check), \
                self.assertRaises(ValueError) as caught:
            self.launch()
        self.assertNotIsInstance(caught.exception, revisions.UnsupportedExecutionRevision)
        self.assert_unstarted_clean()
        self.assertEqual(self.mod.read_bytes(), changed)


if __name__ == "__main__":
    unittest.main()
