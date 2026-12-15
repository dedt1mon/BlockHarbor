"""The installed pin and captured inputs describe the same Java launch choice."""

import json
import subprocess
import tempfile
import unittest
from contextlib import contextmanager
from dataclasses import FrozenInstanceError
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import minecraft_launcher_lib as mc

from launcher import builtin_mods, cleanroom, game, lifecycle


class PreparedLaunchTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cache = self.root / "game-cache"
        self.instance = self.root / "instances" / "actual-slot"
        self.cache.mkdir()
        self.instance.mkdir(parents=True)
        self.version, self.loader, self.pin = "1.20.1", "fabric", "0.16.10"
        self.installed = "fabric-loader-0.16.10-1.20.1"
        self.record = {
            "id": self.installed, "version": self.version, "loader": self.loader,
            "loader_version": self.pin, "cache": str(self.cache),
            "java": str(self.cache / "runtime" / "java.exe"),
        }
        self.write_record(self.record)
        self.events, self.guard_depth = [], 0
        self.process = Mock(pid=None)
        self.process.wait.return_value = self.process.poll.return_value = 0
        self.extract = self.enterContext(patch.object(mc.natives, "extract_natives", side_effect=self.extract_natives))
        self.command = self.enterContext(patch.object(game, "_minecraft_command", return_value=["fixture-java", "fixture.Main"]))
        self.loader_guard = self.enterContext(patch.object(builtin_mods, "require_loader", side_effect=lambda *_: self.events.append("loader")))
        self.spawn = self.enterContext(patch.object(game.subprocess, "Popen", side_effect=self.spawn_process))
        self.enterContext(patch.object(game, "_get_json", side_effect=AssertionError("Launch preparation must not use a catalogue")))
        original_guard = lifecycle.guard

        @contextmanager
        def observe_guard():
            with original_guard():
                self.guard_depth += 1
                try:
                    yield
                finally:
                    self.guard_depth -= 1

        self.enterContext(patch.object(lifecycle, "guard", observe_guard))

    def write_record(self, record):
        (self.instance / game.STAMP).write_text(json.dumps(record), encoding="utf-8")

    def prepare(self):
        return game.prepare_launch(
            self.cache, self.instance, expected_installed=self.installed,
            expected_version=self.version, expected_loader=self.loader,
        )

    def extract_natives(self, installed, cache, natives):
        (natives / "fixture.dll").write_bytes(b"private native bytes")

    def spawn_process(self, *args, **kwargs):
        self.assertGreater(self.guard_depth, 0, "Java spawn must stay inside the short cancellation guard")
        self.events.append("spawn")
        return self.process

    def assert_no_natives(self):
        self.assertEqual(list((self.instance / ".blockharbor-natives").glob("launch-*")), [])

    def test_record_must_match_the_completed_install_not_a_plan(self):
        for field, value in (("id", "fabric-loader-0.17.0-1.20.1"), ("version", "1.21.1"),
                             ("loader", "quilt"), ("cache", str(self.root / "other-cache"))):
            with self.subTest(field=field):
                self.write_record({**self.record, field: value})
                with self.assertRaisesRegex(ValueError, "Запись подготовленной сборки изменилась"):
                    self.prepare()
        (self.instance / game.STAMP).unlink()
        with self.assertRaisesRegex(ValueError, "Запись подготовленной сборки изменилась"):
            self.prepare()
        self.extract.assert_not_called()
        self.spawn.assert_not_called()

    def test_actual_pin_is_bounded_and_missing_pin_is_not_invented(self):
        for pin in ("", "../other", "0.16\n.10", "x" * 151, 12, ["0.16.10"]):
            with self.subTest(pin=pin):
                self.write_record({**self.record, "loader_version": pin})
                with self.assertRaises(ValueError):
                    self.prepare()
        self.write_record({key: value for key, value in self.record.items() if key != "loader_version"})
        prepared = self.prepare()
        self.assertIsNone(prepared.loader_version)
        self.assertIsNone(prepared.runtime_identity()["loaderVersion"])

    def test_runtime_identity_is_an_independent_projection_without_paths_or_credentials(self):
        self.write_record({**self.record, "access_token": "private-token", "username": "PrivatePlayer",
                           "unexpected": {"token": "another-private-value"}})
        prepared = self.prepare()
        self.assertEqual(prepared.runtime_identity(), {
            "minecraft": self.version, "loader": self.loader,
            "loaderVersion": self.pin, "installedId": self.installed,
        })
        projected = prepared.runtime_identity()
        projected["loaderVersion"] = "changed"
        self.assertEqual(prepared.runtime_identity()["loaderVersion"], self.pin)
        with self.assertRaises(FrozenInstanceError):
            prepared.loader_version = "changed"
        self.assertNotIn(str(self.root), json.dumps(prepared.runtime_identity()))
        self.assertNotIn("private", json.dumps(prepared.runtime_identity()).lower())

    def test_stamp_rewrite_cannot_switch_pin_between_cosmetics_capture_and_java(self):
        prepared = self.prepare()
        self.write_record({**self.record, "id": "fabric-loader-0.17.0-1.20.1",
                           "loader_version": "0.17.0", "java": str(self.root / "different-java")})
        captured = Mock()

        def capture(value):
            self.assertIs(value, prepared)
            self.assertEqual(value.loader_version, self.pin)
            return captured

        with patch.object(game, "_record", side_effect=AssertionError("The installed choice must be read only once")):
            result = game.launch_local(self.cache, self.instance, "FixturePlayer", prepared=prepared, capture=capture)
        self.assertIs(result, self.process)
        self.assertEqual(self.extract.call_args.args[:2], (self.installed, self.cache))
        self.assertEqual(self.command.call_args.args[:2], (self.installed, self.cache))
        self.assertEqual(self.command.call_args.args[2]["executablePath"], self.record["java"])
        self.assertEqual(self.loader_guard.call_count, 2)
        self.loader_guard.assert_called_with(self.instance, self.version, self.loader, self.pin)
        captured.recheck.assert_called_once_with()

    def test_capture_sees_privacy_changes_and_rechecks_outside_spawn_guard(self):
        prepared = self.prepare()
        marker = self.instance / "privacy-result"
        privacy_guards = []

        def privacy():
            privacy_guards.append(self.guard_depth)
            marker.write_bytes(b"applied")
            self.events.append("privacy")

        def recheck():
            self.assertEqual(self.guard_depth, 0)
            self.events.append("recheck")

        def capture(value):
            self.assertEqual(self.guard_depth, 0)
            self.assertEqual(marker.read_bytes(), b"applied")
            self.assertIs(value, prepared)
            self.events.append("capture")
            return SimpleNamespace(recheck=recheck)

        game.launch_local(self.cache, self.instance, "FixturePlayer", prepared=prepared,
                          capture=capture, before_start=privacy)
        self.assertEqual(self.events, ["privacy", "loader", "capture", "privacy", "recheck", "privacy", "loader", "spawn"])
        self.assertEqual(privacy_guards, [0, 0, 1])

    def test_final_privacy_failure_after_full_recheck_blocks_spawn_and_cleans_natives(self):
        prepared = self.prepare()
        rechecked = [False]

        def privacy():
            if rechecked[0]:
                self.assertGreater(self.guard_depth, 0)
                raise ValueError("Final privacy settings could not be applied")

        def recheck():
            self.assertEqual(self.guard_depth, 0)
            rechecked[0] = True

        with self.assertRaisesRegex(ValueError, "Final privacy settings"):
            game.launch_local(self.cache, self.instance, "FixturePlayer", prepared=prepared,
                              capture=Mock(return_value=SimpleNamespace(recheck=recheck)), before_start=privacy)
        self.spawn.assert_not_called()
        self.assert_no_natives()

    def test_privacy_changed_during_capture_is_applied_before_snapshot_recheck(self):
        prepared = self.prepare()
        sharing_enabled = [True]
        receiver = self.instance / "receiver-config"
        receiver.write_bytes(b"shared receiver enabled")

        def privacy():
            if not sharing_enabled[0]:
                receiver.write_bytes(b"shared receiver disabled")

        def capture(_prepared):
            before = receiver.read_bytes()
            sharing_enabled[0] = False  # A preference changed while files were being hashed.

            def recheck():
                self.assertEqual(receiver.read_bytes(), b"shared receiver disabled")
                if receiver.read_bytes() != before:
                    raise ValueError("Captured privacy configuration changed")

            return SimpleNamespace(recheck=recheck)

        with self.assertRaisesRegex(ValueError, "privacy configuration changed"):
            game.launch_local(self.cache, self.instance, "FixturePlayer", prepared=prepared,
                              capture=capture, before_start=privacy)
        self.spawn.assert_not_called()
        self.assert_no_natives()

    def test_direct_and_local_alias_forward_the_same_preparation(self):
        prepared = self.prepare()
        account = {"name": "AccountPlayer", "id": "a" * 32, "access_token": "private-token"}
        for nickname, expected_name in (("", "AccountPlayer"), ("LocalAlias", "LocalAlias")):
            with self.subTest(nickname=nickname):
                capture = Mock(return_value=None)
                game.launch(self.cache, self.instance, account, nickname, prepared=prepared, capture=capture)
                capture.assert_called_once_with(prepared)
                options = self.command.call_args.args[2]
                self.assertEqual(options["username"], expected_name)
                self.assertEqual(options["token"], "0" if nickname else account["access_token"])

    def test_capture_rejects_missing_preparation_or_another_instance(self):
        capture = Mock()
        with self.assertRaisesRegex(ValueError, "нужна запись"):
            game.launch_local(self.cache, self.instance, "FixturePlayer", capture=capture)
        prepared = self.prepare()
        with self.assertRaisesRegex(ValueError, "другой папке"):
            game.launch_local(self.cache, self.root / "other-slot", "FixturePlayer", prepared=prepared, capture=capture)
        with self.assertRaisesRegex(ValueError, "другой папке"):
            game.launch_local(self.root / "other-cache", self.instance, "FixturePlayer", prepared=prepared, capture=capture)
        self.extract.assert_not_called()
        self.spawn.assert_not_called()
        capture.assert_not_called()

    def test_capture_and_recheck_failures_clean_natives_and_never_spawn(self):
        prepared = self.prepare()
        for phase in ("capture", "recheck"):
            for error in (ValueError("File changed"), FileNotFoundError("Captured file vanished")):
                with self.subTest(phase=phase, error=type(error).__name__):
                    captured = Mock()
                    capture = Mock(return_value=captured)
                    (capture if phase == "capture" else captured.recheck).side_effect = error
                    with self.assertRaises(type(error)) as caught:
                        game.launch_local(self.cache, self.instance, "FixturePlayer", prepared=prepared, capture=capture)
                    self.assertIs(caught.exception, error, "A vanished input must not be reported as missing Java")
                    self.assert_no_natives()
        self.spawn.assert_not_called()

    def test_cancellation_during_capture_or_recheck_prevents_spawn(self):
        prepared = self.prepare()
        for phase in ("capture", "recheck"):
            with self.subTest(phase=phase):
                scope = lifecycle.CancellationScope()

                def recheck():
                    if phase == "recheck":
                        scope.cancel()

                def capture(_prepared):
                    if phase == "capture":
                        scope.cancel()
                        lifecycle.check()
                    return SimpleNamespace(recheck=recheck)

                with lifecycle.bind(scope), self.assertRaises(lifecycle.OperationCancelled):
                    game.launch_local(self.cache, self.instance, "FixturePlayer", prepared=prepared, capture=capture)
                self.assert_no_natives()
        self.spawn.assert_not_called()

    def test_spawn_failure_or_cancelled_status_cleans_natives(self):
        prepared = self.prepare()
        capture = Mock(return_value=None)
        self.spawn.side_effect = FileNotFoundError("Java missing")
        with self.assertRaisesRegex(RuntimeError, "Исполняемый файл Java не найден"):
            game.launch_local(self.cache, self.instance, "FixturePlayer", prepared=prepared, capture=capture)
        self.assert_no_natives()
        self.spawn.reset_mock()
        with self.assertRaises(lifecycle.OperationCancelled):
            game.launch_local(self.cache, self.instance, "FixturePlayer", prepared=prepared, capture=capture,
                              status=Mock(side_effect=lifecycle.OperationCancelled("closed")))
        self.assert_no_natives()
        self.spawn.assert_not_called()

    def test_cancellation_after_successful_spawn_still_returns_process_for_tracking(self):
        prepared = self.prepare()
        scope = lifecycle.CancellationScope()
        self.process.poll.return_value = None
        self.process.wait.side_effect = subprocess.TimeoutExpired("fixture-java", 1.25)

        def spawn(*_args, **_kwargs):
            scope.cancel()
            return self.process

        self.spawn.side_effect = spawn
        with lifecycle.bind(scope):
            result = game.launch_local(self.cache, self.instance, "FixturePlayer", prepared=prepared,
                                       capture=Mock(return_value=None))
        self.assertIs(result, self.process)
        self.assertTrue(scope.event.is_set())

    def test_cleanroom_uses_the_prepared_recipe_and_java_choice(self):
        self.version, self.loader = "1.12.2", "cleanroom"
        self.pin = cleanroom.CATALOG["loaderVersion"]
        self.installed = "cleanroom-" + self.pin
        self.write_record({**self.record, "id": self.installed, "version": self.version,
                           "loader": self.loader, "loader_version": self.pin,
                           "cleanroomRecipe": cleanroom.CATALOG["recipeId"],
                           "javaVersion": cleanroom.CATALOG["java"]["version"]})
        prepared = self.prepare()
        self.write_record({"id": "changed", "cache": str(self.cache)})
        game.launch_local(self.cache, self.instance, "FixturePlayer", prepared=prepared,
                          capture=Mock(return_value=None))
        self.assertEqual(prepared.cleanroom_recipe, cleanroom.CATALOG["recipeId"])
        self.assertEqual(prepared.java_version, cleanroom.CATALOG["java"]["version"])
        options = self.command.call_args.args[2]
        self.assertEqual(options["executablePath"], self.record["java"])
        self.assertIn("--enable-native-access=ALL-UNNAMED", options["jvmArguments"])

    def test_ordinary_launch_keeps_the_existing_record_and_guard_path(self):
        def privacy():
            self.assertGreater(self.guard_depth, 0)
            self.events.append("privacy")

        with patch.object(game, "_record", wraps=game._record) as read:
            game.launch_local(self.cache, self.instance, "FixturePlayer", before_start=privacy)
        read.assert_called_once_with(self.instance)
        self.assertEqual(self.events, ["privacy", "loader", "spawn"])


if __name__ == "__main__":
    unittest.main()
