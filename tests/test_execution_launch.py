"""Actual command builder integration and the before/after-Popen boundary."""

import io
import json
import os
import platform
import subprocess
import tempfile
import unittest
import zipfile
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import minecraft_launcher_lib as mc

from launcher import builtin_mods, diagnostics, execution_lifecycle, execution_revision, game, lifecycle, sessions


class ExecutionLaunchTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cache, self.instance = self.root / "game-cache", self.root / "instance"
        self.cache.mkdir()
        self.instance.mkdir()
        self.installed = "fabric-loader-0.16.10-1.20.1"
        self.java = str(self.cache / "runtime" / "fixture-java")
        self.library = "libraries/fixture/late/1/late-1.jar"
        self.client = "versions/1.20.1/1.20.1.jar"
        self.base_json = "versions/1.20.1/1.20.1.json"
        self.fabric_json = f"versions/{self.installed}/{self.installed}.json"
        self.put(self.base_json, json.dumps({
            "id": "1.20.1", "type": "release", "mainClass": "net.minecraft.client.main.Main",
            "javaVersion": {"component": "fixture-runtime"}, "assets": "5",
            "assetIndex": {"id": "5"},
            "libraries": [{"name": "fixture:late:1", "downloads": {
                "artifact": {"path": self.library.removeprefix("libraries/")}}}],
            "arguments": {
                "jvm": ["-Djava.library.path=${natives_directory}", "-cp", "${classpath}"],
                "game": ["--username", "${auth_player_name}", "--gameDir", "${game_directory}",
                         "--assetsDir", "${assets_root}", "--accessToken", "${auth_access_token}",
                         "--clientId", "${clientid}", "--xuid", "${auth_xuid}"]},
            "logging": {"client": {"argument": "-Dlog4j.configurationFile=${path}",
                                   "file": {"id": "fixture.xml"}}},
        }).encode())
        self.put(self.fabric_json, json.dumps({
            "id": self.installed, "inheritsFrom": "1.20.1", "jar": "1.20.1",
            "mainClass": "net.fabricmc.loader.impl.launch.knot.KnotClient", "libraries": [],
        }).encode())
        self.original_jar = self.jar(b"original-library")
        self.put(self.library, self.original_jar)
        self.put(self.client, self.jar(b"original-client"))
        self.put("assets/log_configs/fixture.xml", b"<Configuration/>")
        (self.instance / game.STAMP).write_text(json.dumps({
            "id": self.installed, "version": "1.20.1", "loader": "fabric",
            "loader_version": "0.16.10", "cache": str(self.cache),
        }), encoding="utf-8")
        self.prepared = game.prepare_launch(self.cache, self.instance,
                                            expected_installed=self.installed,
                                            expected_version="1.20.1", expected_loader="fabric")
        self.leases, self.messages = [], []
        self.process = Mock(pid=os.getpid())
        self.process.poll.return_value = None
        self.process.wait.side_effect = subprocess.TimeoutExpired("fixture", 1.25)
        # minecraft-launcher-lib asks platform.architecture(), which otherwise
        # invokes the host's `file` executable through the shared Popen module.
        self.enterContext(patch.object(platform, "architecture", return_value=("64bit", "")))
        self.spawn = self.enterContext(patch.object(game.subprocess, "Popen", return_value=self.process))
        # This class exercises the retained /1 Popen path on both platforms.
        # The native /2 boundary has separate integration and Windows smoke.
        self.native_prepare = self.enterContext(patch.object(game, "_execution_spawner", return_value=None))
        self.enterContext(patch.object(game.threading, "Thread", return_value=SimpleNamespace(start=lambda: None)))
        self.enterContext(patch.object(mc.natives, "extract_natives", side_effect=self.extract))
        self.java_path = self.enterContext(patch.object(mc.runtime, "get_executable_path", return_value=self.java))
        self.enterContext(patch.object(builtin_mods, "require_loader"))
        self.enterContext(patch.dict(os.environ, {key: "" for key in
            ("JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS", "CLASSPATH")}))

    @staticmethod
    def jar(content):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr("fixture.txt", content)
        return output.getvalue()

    def put(self, relative, raw):
        path = self.cache / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)

    def extract(self, installed, cache, natives):
        (natives / "fixture.dll").write_bytes(b"native")

    def factory(self):
        lease = execution_lifecycle.begin(
            self.root, profile_id="a" * 32, run_id="b" * 32, slot=0,
            session="c" * 24, owner=sessions.process_identity(os.getpid()),
        )
        self.leases.append(lease)
        return lease

    def launch(self, **kwargs):
        return game.launch_local(self.cache, self.instance, "TestPlayer", status=self.messages.append,
                                 prepared=self.prepared, execution_factory=self.factory, **kwargs)

    def private(self, source_path):
        directory = self.leases[0].directory
        manifest = json.loads((directory / "revision.json").read_text())
        row = next(row for row in manifest["files"] if row["sourcePath"] == source_path)
        return directory / "inputs" / row["path"]

    def assert_unstarted_clean(self):
        self.spawn.assert_not_called()
        for lease in self.leases:
            self.assertFalse(lease.directory.exists())
        self.assertEqual(list((self.instance / ".blockharbor-natives").glob("launch-*")), [])

    def use_native(self, action, *, close_error=False):
        self.process.identity = sessions.process_identity(self.process.pid)
        class Starter:
            def __enter__(inner):
                return inner
            def __exit__(inner, *args):
                if close_error:
                    raise OSError("native context close")
            def start(inner, *, bind):
                return action(bind)
        self.native_prepare.return_value = Starter()

    def test_native_handoff_binds_before_start_and_never_reopens_child_pid(self):
        def start(bind):
            lease = self.leases[0]
            pending = execution_lifecycle._read(lease.directory)
            self.assertEqual(pending["format"], execution_lifecycle.SUSPENDED_FORMAT)
            self.assertEqual(pending["state"], "spawn-pending")
            self.enterContext(patch.object(execution_lifecycle, "process_identity",
                                          side_effect=AssertionError("Do not reopen owned child PID")))
            self.assertIs(bind(self.process), True)
            self.assertEqual(execution_lifecycle._read(lease.directory)["state"], "bound")
            return self.process
        self.use_native(start)
        self.assertIs(self.launch(), self.process)
        self.spawn.assert_not_called()
        self.assertEqual(execution_lifecycle._read(self.leases[0].directory)["state"], "running")
        args = self.native_prepare.call_args.args
        self.assertEqual(args[1], self.instance)
        self.assertEqual(args[2]["JAVA_TOOL_OPTIONS"], "")
        self.assertIn(str(self.private(self.library)), args[0][args[0].index("-cp") + 1])

    def test_native_create_failure_with_no_child_cleans_but_never_falls_back(self):
        from launcher.windows_spawn import SpawnFailure
        self.use_native(lambda bind: (_ for _ in ()).throw(SpawnFailure("create", cleanup_safe=True)))
        with self.assertRaises(SpawnFailure):
            self.launch()
        self.assert_unstarted_clean()

    def test_native_confirmed_rollback_cleans_both_jars_and_natives(self):
        from launcher.windows_spawn import SpawnFailure
        def start(bind):
            bind(self.process)
            self.process.poll.return_value = 1
            raise SpawnFailure("resume", cleanup_safe=True, process=self.process)
        self.use_native(start)
        with self.assertRaises(SpawnFailure):
            self.launch()
        self.assert_unstarted_clean()

    def test_native_missing_executable_keeps_existing_recovery_message(self):
        from launcher.windows_spawn import SpawnFailure
        for code in (2, 3):
            with self.subTest(winerror=code):
                cause = OSError("native executable missing")
                cause.winerror = code
                def start(bind):
                    raise SpawnFailure("before-create", cleanup_safe=True, cause=cause)
                self.use_native(start)
                with self.assertRaisesRegex(RuntimeError, "Java не найден") as caught:
                    self.launch()
                self.assertNotIn(str(self.cache), str(caught.exception))
                self.assert_unstarted_clean()

    def test_native_uncertain_rollback_retains_jars_natives_and_binding(self):
        from launcher.windows_spawn import SpawnFailure
        def start(bind):
            bind(self.process)
            raise SpawnFailure("release", cleanup_safe=False, process=self.process)
        self.use_native(start)
        with self.assertRaises(SpawnFailure):
            self.launch()
        self.spawn.assert_not_called()
        self.assertTrue(self.private(self.library).exists())
        self.assertTrue(list((self.instance / ".blockharbor-natives").glob("launch-*")))
        self.assertEqual(execution_lifecycle._read(self.leases[0].directory)["process"], self.process.identity)

    def test_unclassified_native_creation_exception_does_not_authorize_cleanup(self):
        self.use_native(lambda bind: (_ for _ in ()).throw(RuntimeError("unknown native outcome")))
        with self.assertRaisesRegex(RuntimeError, "unknown native outcome"):
            self.launch()
        self.spawn.assert_not_called()
        self.assertTrue(self.private(self.library).exists())
        self.assertTrue(list((self.instance / ".blockharbor-natives").glob("launch-*")))
        self.assertEqual(execution_lifecycle._read(self.leases[0].directory)["state"], "spawn-pending")

    def test_published_bound_then_write_error_retains_data_even_after_known_rollback(self):
        from launcher.windows_spawn import SpawnFailure
        write = execution_lifecycle.atomic_json
        def ambiguous(path, row):
            write(path, row)
            if row["state"] == "bound":
                raise OSError("published before finalizer failed")
        def start(bind):
            try:
                bind(self.process)
            except OSError as error:
                self.process.poll.return_value = 1
                raise SpawnFailure("bound", cleanup_safe=True, process=self.process, cause=error)
            self.fail("Binding should not have returned")
        self.use_native(start)
        with patch.object(execution_lifecycle, "atomic_json", side_effect=ambiguous), self.assertRaises(SpawnFailure):
            self.launch()
        self.spawn.assert_not_called()
        self.assertTrue(self.private(self.library).exists())
        self.assertTrue(list((self.instance / ".blockharbor-natives").glob("launch-*")))
        self.assertEqual(execution_lifecycle._read(self.leases[0].directory)["state"], "bound")

    def test_native_success_survives_cancellation_and_context_close_failure(self):
        scope = lifecycle.CancellationScope()
        def start(bind):
            bind(self.process)
            scope.cancel()
            return self.process
        self.use_native(start, close_error=True)
        with lifecycle.bind(scope):
            self.assertIs(self.launch(), self.process)
        self.spawn.assert_not_called()
        # The context finalizer prevented the optional attach. Durable bound is
        # enough to preserve this exact child and recover it on the next open.
        self.assertEqual(execution_lifecycle._read(self.leases[0].directory)["state"], "bound")
        self.assertTrue(self.private(self.library).exists())
        self.assertTrue(list((self.instance / ".blockharbor-natives").glob("launch-*")))

    def test_failed_precreate_abort_also_retains_native_dlls(self):
        def capture(_):
            raise OSError("precreate capture failed")
        with patch.object(execution_lifecycle.RevisionLease, "abort_before_spawn", return_value=False):
            with self.assertRaisesRegex(OSError, "precreate capture failed"):
                self.launch(capture=capture)
        self.spawn.assert_not_called()
        self.assertTrue(self.private(self.library).exists())
        self.assertTrue(list((self.instance / ".blockharbor-natives").glob("launch-*")))

    def test_legacy_exception_after_child_creation_retains_unknown_pending_and_natives(self):
        created = []
        def spawn(*args, **kwargs):
            pending = execution_lifecycle._read(self.leases[0].directory)
            self.assertEqual(pending["format"], execution_lifecycle.FORMAT)
            self.assertEqual(pending["state"], "spawn-pending")
            # Model the stdlib Windows boundary: CreateProcess succeeds, then
            # closing the parent's stdio/thread handles raises before Popen
            # returns. There is a live child but no returned owned handle.
            created.append(self.process)
            raise OSError("post-create handle cleanup failed")
        self.spawn.side_effect = spawn
        with patch.object(execution_lifecycle.RevisionLease, "abort_before_spawn") as abort:
            with self.assertRaisesRegex(OSError, "post-create handle cleanup failed"):
                self.launch()
        abort.assert_not_called()
        self.assertEqual(created, [self.process])
        self.assertIsNone(created[0].poll())
        self.assertTrue(self.private(self.library).exists())
        self.assertTrue(list((self.instance / ".blockharbor-natives").glob("launch-*")))
        pending = execution_lifecycle._read(self.leases[0].directory)
        self.assertEqual(pending["state"], "spawn-pending")
        self.assertIsNone(pending["process"])
        # Neither a dead parent nor absence of a returned process converts
        # this old-format unknown outcome into a proof safe for pruning.
        with patch.object(execution_lifecycle, "process_identity", return_value=None):
            self.assertEqual(execution_lifecycle.prune(self.root), 0)
            with self.assertRaises(ValueError):
                execution_lifecycle.require_idle(self.root)

    def test_actual_builder_binds_classpath_and_log_but_keeps_java_world_and_assets(self):
        self.assertIs(self.launch(), self.process)
        command = self.spawn.call_args.args[0]
        inputs = self.leases[0].directory / "inputs"
        self.assertEqual(command[0], self.java)
        self.java_path.assert_called_once_with("fixture-runtime", self.cache)
        self.assertEqual(command[command.index("-cp") + 1].split(os.pathsep),
                         [str(self.private(self.library)), str(self.private(self.client))])
        self.assertEqual(self.private(self.library), inputs / "c/0000.jar")
        self.assertIn("-Dlog4j.configurationFile=" + str(inputs / "log.xml"), command)
        self.assertEqual(command[command.index("--gameDir") + 1], str(self.instance))
        self.assertEqual(command[command.index("--assetsDir") + 1], str(self.cache / "assets"))
        self.assertEqual(self.spawn.call_args.kwargs["cwd"], self.instance)
        self.assertIn("-Djava.library.path=", " ".join(command))
        owner = json.loads((self.leases[0].directory / "owner.json").read_text())
        self.assertEqual(owner["state"], "running")
        self.assertEqual(owner["process"], sessions.process_identity(os.getpid()))
        self.assertGreater(owner["revision"]["fileCount"], 0)

    def test_revision_preparation_holds_managed_cache_lock_and_enables_default_java(self):
        prepare = execution_revision.prepare
        observed = []
        def locked(*args, **kwargs):
            observed.append(kwargs["managed_java"])
            with self.assertRaisesRegex(RuntimeError, "подготовка сборки"):
                with game._install_lock(self.cache):
                    self.fail("Managed runtime updater lock was not held")
            return prepare(*args, **kwargs)
        with patch.object(execution_revision, "prepare", side_effect=locked):
            self.assertIs(self.launch(), self.process)
        self.assertEqual(observed, [True])
        with game._install_lock(self.cache):
            pass

    def test_explicit_java_override_cannot_opt_in_by_pointing_at_managed_path(self):
        self.prepared = replace(self.prepared, java=self.java)
        with patch.object(execution_revision, "prepare", wraps=execution_revision.prepare) as prepare:
            self.assertIs(self.launch(), self.process)
        self.assertIs(prepare.call_args.kwargs["managed_java"], False)

    def test_runtime_image_decision_reaches_native_journal_before_create(self):
        def start(bind):
            row = execution_lifecycle._read(self.leases[0].directory)
            self.assertEqual(row["handoff"], execution_lifecycle.RUNTIME_SUSPENDED_HANDOFF)
            self.assertEqual(row["state"], "spawn-pending")
            self.assertIs(bind(self.process), True)
            return self.process
        self.use_native(start)
        # This test isolates forwarding the preparer's decision. Actual image
        # copying and the resulting decision are covered by runtime tests.
        with patch.object(execution_revision.PreparedRevision, "runtime_image", property(lambda self: True)):
            self.assertIs(self.launch(), self.process)
        self.assertEqual(execution_lifecycle._read(self.leases[0].directory)["state"], "running")
        self.assertEqual(execution_lifecycle.active_runs(self.root)[0]["execution"]["scope"], "classpath-java")

    def test_command_metadata_stays_frozen_when_original_changes_during_build(self):
        original = game._execution_command

        def rewrite(installed, cache, frozen, options):
            self.put(self.fabric_json, b"now invalid original metadata")
            self.put(self.base_json, b"now invalid base metadata")
            return original(installed, cache, frozen, options)

        with patch.object(game, "_execution_command", side_effect=rewrite):
            self.assertIs(self.launch(), self.process)
        self.assertIn("net.fabricmc.loader.impl.launch.knot.KnotClient", self.spawn.call_args.args[0])

    def test_capture_can_change_original_library_without_affecting_private_command(self):
        def capture(_):
            self.put(self.library, self.jar(b"changed-source!!"))
        self.launch(capture=capture)
        self.assertEqual(self.private(self.library).read_bytes(), self.original_jar)

    def test_private_change_during_capture_stops_before_spawn_and_cleans_only_revision(self):
        def capture(_):
            self.private(self.library).write_bytes(self.jar(b"changed-private!"))
        with self.assertRaisesRegex(ValueError, "ревизии изменил"):
            self.launch(capture=capture)
        self.assert_unstarted_clean()
        self.assertEqual((self.cache / self.library).read_bytes(), self.original_jar)

    def test_unsupported_environment_uses_ordinary_launch_without_claiming_a_revision(self):
        with patch.dict(os.environ, {"JAVA_TOOL_OPTIONS": "-Xmx1234M"}):
            self.assertIs(self.launch(), self.process)
        command = self.spawn.call_args.args[0]
        self.assertIn(str(self.cache / self.library), command[command.index("-cp") + 1])
        self.assertNotIn("env", self.spawn.call_args.kwargs)
        self.assertFalse(self.leases[0].directory.exists())
        self.assertIn("Этот способ запуска использует обычные библиотеки.", self.messages)

    def test_corrupt_input_is_an_error_and_not_an_ordinary_launch_fallback(self):
        self.put(self.library, b"not a valid jar")
        with self.assertRaises(ValueError):
            self.launch()
        self.assert_unstarted_clean()

    def test_cancellation_before_spawn_cleans_private_inputs(self):
        scope = lifecycle.CancellationScope()
        with lifecycle.bind(scope), self.assertRaises(lifecycle.OperationCancelled):
            self.launch(capture=lambda _: scope.cancel())
        self.assert_unstarted_clean()

    def test_cancellation_after_spawn_still_attaches_and_returns_the_live_child(self):
        scope = lifecycle.CancellationScope()

        def spawn(*args, **kwargs):
            owner = json.loads((self.leases[0].directory / "owner.json").read_text())
            self.assertEqual(owner["state"], "spawn-pending")
            scope.cancel()
            return self.process

        self.spawn.side_effect = spawn
        with lifecycle.bind(scope):
            self.assertIs(self.launch(), self.process)
        owner = json.loads((self.leases[0].directory / "owner.json").read_text())
        self.assertEqual(owner["state"], "running")
        self.assertTrue(self.private(self.library).exists())
        self.assertTrue(list((self.instance / ".blockharbor-natives").glob("launch-*")))

    def test_child_environment_is_the_same_snapshot_that_was_checked(self):
        def capture(_):
            os.environ["JAVA_TOOL_OPTIONS"] = "-javaagent:added-after-prepare.jar"
        self.launch(capture=capture)
        self.assertEqual(self.spawn.call_args.kwargs["env"]["JAVA_TOOL_OPTIONS"], "")

    def test_attach_io_failure_keeps_pending_payload_and_returns_popen(self):
        original = execution_lifecycle.atomic_json

        def write(path, value):
            if value["state"] == "running":
                raise OSError("simulated journal disk failure")
            return original(path, value)

        with patch.object(execution_lifecycle, "atomic_json", side_effect=write):
            self.assertIs(self.launch(), self.process)
        marker = json.loads((self.leases[0].directory / "owner.json").read_text())
        self.assertEqual(marker["state"], "spawn-pending")
        self.assertTrue(self.private(self.library).exists())

    def test_failed_popen_keeps_armed_revision_and_natives_without_no_child_proof(self):
        self.spawn.side_effect = FileNotFoundError("missing fixture Java")
        with self.assertRaisesRegex(RuntimeError, "Запуск Java не подтверждён.*файлы сохранены") as caught:
            self.launch()
        self.assertNotIn(str(self.cache), str(caught.exception))
        self.assertTrue(self.private(self.library).exists())
        self.assertEqual(execution_lifecycle._read(self.leases[0].directory)["state"], "spawn-pending")
        self.assertTrue(list((self.instance / ".blockharbor-natives").glob("launch-*")))

    def test_post_spawn_context_failure_never_deletes_live_inputs_or_loses_popen(self):
        @contextmanager
        def stderr(_):
            yield subprocess.DEVNULL
            raise OSError("simulated close failure after Popen")
        with patch.object(diagnostics, "game_stderr", stderr):
            self.assertIs(self.launch(), self.process)
        self.assertTrue(self.private(self.library).exists())
        self.assertTrue(list((self.instance / ".blockharbor-natives").glob("launch-*")))

    def test_cleanup_thread_failure_still_returns_and_retains_the_child(self):
        with patch.object(game.threading, "Thread", side_effect=RuntimeError("no thread available")):
            self.assertIs(self.launch(), self.process)
        self.assertTrue(self.private(self.library).exists())

    def test_fast_child_exit_resolves_pending_even_if_birth_was_unavailable(self):
        original = execution_lifecycle.process_identity

        def identity(pid):
            if self.spawn.called:
                return None
            return original(pid)

        def wait(*args, **kwargs):
            self.process.poll.return_value = 0
            return 0

        self.process.wait.side_effect = wait
        with patch.object(execution_lifecycle, "process_identity", side_effect=identity):
            self.assertIs(self.launch(), self.process)
        self.assertEqual(json.loads((self.leases[0].directory / "owner.json").read_text())["state"], "finished")
        self.assertEqual(execution_lifecycle.prune(self.root), 1)

    def test_authenticated_placeholders_are_resolved_without_persisting_credentials(self):
        token = "private-access-token"
        result = game.launch(self.cache, self.instance, {
            "name": "PrivateUser", "id": "1" * 32, "access_token": token, "client_id": "private-client",
        }, prepared=self.prepared, execution_factory=self.factory)
        self.assertIs(result, self.process)
        command = self.spawn.call_args.args[0]
        self.assertEqual(command[command.index("--accessToken") + 1], token)
        self.assertEqual(command[command.index("--clientId") + 1], "private-client")
        for name in ("revision.json", "owner.json"):
            raw = (self.leases[0].directory / name).read_text()
            for value in (token, "private-client", "PrivateUser", str(self.instance)):
                self.assertNotIn(value, raw)


class ExecutionProductBoundaryTests(unittest.TestCase):
    def test_only_precreate_capability_failure_allows_legacy_spawner(self):
        from launcher import windows_spawn
        with patch.object(windows_spawn, "prepare", side_effect=windows_spawn.UnsupportedHandoff()):
            self.assertIsNone(game._execution_spawner(["java"], Path("."), {}, subprocess.DEVNULL))
        with patch.object(windows_spawn, "prepare", side_effect=OSError("preparation failed")):
            with self.assertRaisesRegex(OSError, "preparation failed"):
                game._execution_spawner(["java"], Path("."), {}, subprocess.DEVNULL)

    def test_automatic_factory_requires_development_windows_x64_and_reviewed_recipe(self):
        import main
        app = main.App.__new__(main.App)
        app.execution_snapshots = object()
        app.coordinator = Mock()
        prepared = SimpleNamespace(loader="fabric")
        neoforge_runtime = {"minecraft": "1.21.1", "loader": "neoforge",
                            "loaderVersion": "21.1.267", "installedId": "neoforge-21.1.267"}
        neoforge = SimpleNamespace(loader="neoforge", runtime_identity=lambda: dict(neoforge_runtime))
        with patch.object(main.sys, "platform", "win32"), patch.object(main.platform, "machine", return_value="AMD64"):
            self.assertIsNotNone(app._execution_factory(prepared, "b" * 32, "a" * 32, 0))
            self.assertIsNotNone(app._execution_factory(neoforge, "b" * 32, "a" * 32, 0))
            for key, value in (("loaderVersion", "21.1.266"), ("minecraft", "1.21"),
                               ("installedId", "neoforge-21.1.266")):
                with self.subTest(key=key):
                    unsupported = SimpleNamespace(loader="neoforge", runtime_identity=lambda: {
                        **neoforge_runtime, key: value,
                    })
                    self.assertIsNone(app._execution_factory(unsupported, "b" * 32, "a" * 32, 0))
            app.execution_snapshots = None
            self.assertIsNone(app._execution_factory(prepared, "b" * 32, "a" * 32, 0))
            self.assertIsNone(app._execution_factory(neoforge, "b" * 32, "a" * 32, 0))
            app.execution_snapshots = object()
            self.assertIsNone(app._execution_factory(SimpleNamespace(loader="forge"), "b" * 32, "a" * 32, 0))
            with patch.object(main.platform, "machine", return_value="ARM64"):
                self.assertIsNone(app._execution_factory(prepared, "b" * 32, "a" * 32, 0))
                self.assertIsNone(app._execution_factory(neoforge, "b" * 32, "a" * 32, 0))
        with patch.object(main.sys, "platform", "linux"):
            self.assertIsNone(app._execution_factory(prepared, "b" * 32, "a" * 32, 0))
            self.assertIsNone(app._execution_factory(neoforge, "b" * 32, "a" * 32, 0))


if __name__ == "__main__":
    unittest.main()
