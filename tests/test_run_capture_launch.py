"""Development captures real launch slots; the game processes are Python stand-ins."""

import hashlib
import io
import json
import os
import platform
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import minecraft_launcher_lib as mc

import main
from launcher import builtin_mods, e4steam, execution_lifecycle, game, lifecycle, prism, product, run_manifest, skin_network


BUILD_ID = "1234567890abcdef1234567890abcdef12345678"
REAL_POPEN = subprocess.Popen


def mod_bytes(marker):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        metadata = {"schemaVersion": 1, "id": "fixture", "version": "1.0.0", "environment": "*"}
        for name, value in (("fabric.mod.json", json.dumps(metadata)), ("fixture-data.txt", marker)):
            archive.writestr(zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0)), value)
    return output.getvalue()


class RunCaptureLaunchTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(product, "DEVELOPMENT_FRIENDS_ENABLED", True))
        self.enterContext(patch.object(product, "_identity", product.make_identity("development", BUILD_ID)))
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.root), "XDG_DATA_HOME": str(self.root)}))
        for target in ("socket.create_connection", "socket.getaddrinfo", "socket.socket.connect", "socket.socket.connect_ex"):
            self.enterContext(patch(target, side_effect=AssertionError("Run capture must not use the network")))
        self.enterContext(patch.object(e4steam, "ensure_if_supported", return_value=False))
        self.enterContext(patch.object(skin_network, "prepare_player", return_value={}))
        self.actual_enforce_privacy = skin_network.enforce_privacy
        self.privacy = self.enterContext(patch.object(skin_network, "enforce_privacy", return_value=False))
        self.loader_guard = self.enterContext(patch.object(builtin_mods, "require_loader"))
        self.enterContext(patch.object(mc.natives, "extract_natives"))
        self.actual_minecraft_command = game._minecraft_command
        self.actual_execution_factory = main.App._execution_factory
        self.enterContext(patch.object(game, "_execution_spawner", return_value=None))
        # These M1a fixtures intentionally install only an identity stamp and
        # exercise selected-input capture, not a complete runtime installation.
        # Keep that boundary explicit on Windows, where M1c is automatic. The
        # dedicated test below restores the real factory and command builder.
        self.enterContext(patch.object(main.App, "_execution_factory", return_value=None))
        self.enterContext(patch.object(game, "_minecraft_command", return_value=["fixture-java", "fixture.Main"]))
        self.installs = self.enterContext(patch.object(game, "install", side_effect=self.install))
        self.children = []
        self.spawn = self.enterContext(patch.object(game.subprocess, "Popen", side_effect=self.spawn_child))
        self.apps = []
        self.addCleanup(self.stop_all)
        self.app = self.new_app(self.root / "development")
        self.pid = self.app.store.create("Captured launch", "1.20.1", "fabric")
        self.folder = self.app.store.folder(self.pid)
        self.base_bytes = mod_bytes("original mod")
        (self.folder / "mods" / "base.jar").write_bytes(self.base_bytes)
        self.wardrobe_by_slot = False

    def new_app(self, root):
        app = main.App(root)
        self.apps.append(app)
        app.store.set_many({"mode": "local", "nickname": "FixturePlayer", "memory": "1024"})
        self.enterContext(patch.object(app.window, "game_started"))
        self.enterContext(patch.object(app.window, "game_ended"))
        self.enterContext(patch.object(app.experience, "prepare_game_wardrobe", side_effect=self.wardrobe))
        return app

    def stop_all(self):
        for process in self.children:
            if process.poll() is None:
                process.terminate()
            process.communicate(timeout=5)
        for app in reversed(self.apps):
            app.close(timeout=3)

    def install(self, version, loader, cache, folder, status):
        installed = "fabric-loader-0.16.10-" + version
        game._atomic_json(folder / game.STAMP, {
            "version": version, "loader": loader, "loader_version": "0.16.10",
            "id": installed, "cache": str(cache.resolve()),
            "java": str(cache / "runtime" / "java.exe"),
        })
        return installed

    def wardrobe(self, _profile, *, instance_dir, loader_version, **_kwargs):
        self.assertEqual(loader_version, "0.16.10")
        marker = instance_dir.name if self.wardrobe_by_slot else "prepared wardrobe"
        (instance_dir / "mods" / "wardrobe.jar").write_bytes(mod_bytes(marker))
        return {"ready": True}

    def spawn_child(self, command, **kwargs):
        self.assertEqual(command, ["fixture-java", "fixture.Main"])
        process = REAL_POPEN([sys.executable, "-c", "import time; time.sleep(120)"], **kwargs)
        self.children.append(process)
        return process

    def play(self, app=None, pid=None):
        app, pid = app or self.app, pid or self.pid
        response = app.action("play", {"id": pid, "allowWithoutSteam": True})
        return self.wait_job(response, app)

    def wait_job(self, response, app=None):
        app = app or self.app
        self.assertIn("job", response)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            result = app.job_snapshot()
            if result["id"] == response["job"] and not result["busy"]:
                return result
            time.sleep(0.01)
        self.fail("Development operation did not finish")

    def rows(self, app=None):
        return (app or self.app).state()["runSnapshots"]["runs"]

    def test_each_actual_slot_captures_wardrobe_files_and_the_completed_loader(self):
        self.wardrobe_by_slot = True
        private = self.folder / "config" / "accounts.json"
        private.parent.mkdir(exist_ok=True)
        private.write_text('{"token":"private-config-token"}', encoding="utf-8")
        for _ in range(2):
            result = self.play()
            self.assertTrue(result["ok"], result)
        rows = self.rows()
        self.assertEqual([row["slot"] for row in rows], [0, 1])
        self.assertNotEqual(rows[0]["runId"], rows[1]["runId"])
        self.assertNotEqual(rows[0]["snapshotId"], rows[1]["snapshotId"])
        for row in rows:
            self.assertEqual(row["capture"], "captured-before-start")
            self.assertFalse(row["shareable"])
            self.assertEqual(row["compatibility"], "unconfirmed")
            self.assertEqual(row["runtime"], {
                "minecraft": "1.20.1", "loader": "fabric", "loaderVersion": "0.16.10",
                "installedId": "fabric-loader-0.16.10-1.20.1",
            })
            run = self.app.launch_runs[row["runId"]]
            folder = run["folder"]
            manifest = run_manifest.read_manifest(self.app.store.root, row["snapshotId"])
            self.assertEqual([entry["path"] for entry in manifest["files"]], ["mods/base.jar", "mods/wardrobe.jar"])
            entries = {entry["path"]: entry for entry in manifest["files"]}
            self.assertEqual(entries["mods/base.jar"]["sha256"], hashlib.sha256(self.base_bytes).hexdigest())
            self.assertEqual(entries["mods/wardrobe.jar"]["sha256"],
                             hashlib.sha256((folder / "mods" / "wardrobe.jar").read_bytes()).hexdigest())
            self.assertEqual(row["fileCount"], 2)
            self.assertEqual(row["byteCount"], sum(entry["size"] for entry in manifest["files"]))
        self.assertEqual((self.folder / "mods" / "wardrobe.jar").read_bytes(), mod_bytes(self.folder.name))
        self.assertEqual(private.read_text("utf-8"), '{"token":"private-config-token"}')

    def test_capture_failure_allows_ordinary_launch_without_claiming_a_snapshot(self):
        with patch.object(run_manifest, "capture", side_effect=OSError("private-config-token: capture disk unavailable")):
            result = self.play()
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(self.children), 1)
        row = self.rows()[0]
        self.assertEqual(row["capture"], "unavailable")
        self.assertEqual(row["reason"], "capture-unavailable")
        self.assertIsNone(row["snapshotId"])
        self.assertIsNone(row["runtime"])
        self.assertFalse(row["shareable"])
        self.assertNotIn("private-config-token", json.dumps(self.app.state()))

    def test_changed_inputs_at_recheck_allow_launch_with_unavailable_capture(self):
        original_capture = run_manifest.capture

        def capture_then_change(*args, **kwargs):
            captured = original_capture(*args, **kwargs)
            (self.folder / "mods" / "base.jar").write_bytes(mod_bytes("changed after capture"))
            return captured

        with patch.object(run_manifest, "capture", side_effect=capture_then_change):
            result = self.play()
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(self.children), 1)
        row = self.rows()[0]
        self.assertEqual(row["capture"], "unavailable")
        self.assertEqual(row["reason"], "inputs-changed")
        self.assertIsNone(row["snapshotId"])

    def test_capture_fallback_cannot_bypass_final_builtin_compatibility_guard(self):
        original_capture = run_manifest.capture

        def capture_then_change(*args, **kwargs):
            captured = original_capture(*args, **kwargs)
            (self.folder / "mods" / "wardrobe.jar").write_bytes(mod_bytes("incompatible replacement"))
            return captured

        def require_compatible(folder, _version, _loader, _pin):
            if (folder / "mods" / "wardrobe.jar").read_bytes() != mod_bytes("prepared wardrobe"):
                raise ValueError("Built-in mod no longer supports the prepared loader")

        self.loader_guard.side_effect = require_compatible
        with patch.object(run_manifest, "capture", side_effect=capture_then_change):
            result = self.play()
        self.assertFalse(result["ok"], result)
        self.assertIn("no longer supports", result["message"])
        self.spawn.assert_not_called()
        self.assertEqual(self.app.coordinator.claims, {})
        self.assertEqual(self.rows(), [])

    def privacy_revoked_during_recheck(self, *, corrupt_receiver=False):
        # Exercise the optional-sharing launch path still used by stable builds.
        self.enterContext(patch.object(skin_network.privacy, "fixed_shared_skins", return_value=False))
        self.app.store.set("skinSharingEnabled", "1")
        config = skin_network.configure_receiver(self.folder, "FixturePlayer")
        self.privacy.side_effect = self.actual_enforce_privacy
        original_recheck = run_manifest.CapturedManifest.recheck
        checks = []

        def recheck(captured):
            checks.append(captured.snapshot_id)
            # capture() validates once before publishing. The next full read
            # happens after the middle privacy hook, immediately before spawn.
            if len(checks) > 1:
                self.app.store.set("skinSharingEnabled", "0")
                if corrupt_receiver:
                    config.write_text("invalid receiver JSON", encoding="utf-8")
            original_recheck(captured)

        self.enterContext(patch.object(run_manifest.CapturedManifest, "recheck", new=recheck))
        return config, checks

    def test_privacy_revoked_during_full_recheck_disables_receiver_before_spawn(self):
        config, checks = self.privacy_revoked_during_recheck()

        def spawn_after_privacy_check(command, **kwargs):
            sources = json.loads(config.read_text("utf-8"))["loadlist"]
            self.assertTrue(sources, "Unrelated skin sources must be preserved")
            self.assertFalse(any(source.get("root") == skin_network.ROOT for source in sources))
            return self.spawn_child(command, **kwargs)

        self.spawn.side_effect = spawn_after_privacy_check
        result = self.play()
        self.assertTrue(result["ok"], result)
        self.assertGreaterEqual(len(checks), 2)
        self.assertEqual(self.rows()[0]["capture"], "captured-before-start")

    def test_failed_final_privacy_after_full_recheck_prevents_spawn(self):
        _config, checks = self.privacy_revoked_during_recheck(corrupt_receiver=True)
        result = self.play()
        self.assertFalse(result["ok"], result)
        self.assertGreaterEqual(len(checks), 2)
        self.assertIn("настройки загрузчика скинов", result["message"])
        self.spawn.assert_not_called()
        self.assertEqual(self.app.coordinator.claims, {})
        self.assertEqual(self.rows(), [])
        self.assertEqual(list((self.folder / ".blockharbor-natives").glob("launch-*")), [])

    def test_cancelled_capture_never_spawns_and_releases_its_attempt(self):
        def cancel(*_args, **_kwargs):
            lifecycle.current_scope().cancel()
            lifecycle.check()

        with patch.object(run_manifest, "capture", side_effect=cancel):
            result = self.play()
        self.assertFalse(result["ok"], result)
        self.assertTrue(result["cancelled"], result)
        self.spawn.assert_not_called()
        self.assertEqual(self.app.coordinator.claims, {})
        self.assertEqual(self.app.launch_runs, {})
        self.assertEqual(self.app.run_snapshots.state(self.app.coordinator.active_runs())["runs"], [])
        self.assertEqual(list((self.folder / ".blockharbor-natives").glob("launch-*")), [])

    def test_failed_spawn_does_not_create_an_active_capture_record(self):
        self.spawn.side_effect = PermissionError("fixture Java spawn denied")
        result = self.play()
        self.assertFalse(result["ok"], result)
        self.assertEqual(self.children, [])
        self.assertEqual(self.app.coordinator.claims, {})
        self.assertEqual(self.rows(), [])
        self.assertEqual(list((self.app.store.root / "run-snapshots" / "runs").glob("*.json")), [])

    def test_live_capture_is_retained_when_the_launcher_closes_and_reopens(self):
        result = self.play()
        self.assertTrue(result["ok"], result)
        before = self.rows()[0]
        self.app.close(timeout=3)
        self.assertIsNone(self.children[0].poll())
        reopened = self.new_app(self.app.store.root)
        after = self.rows(reopened)[0]
        self.assertEqual(after, before)

    def test_main_play_uses_private_classpath_and_reopening_keeps_live_revision_slot(self):
        cache = self.app.store.root / "game-cache"
        installed = "fabric-loader-0.16.10-1.20.1"
        library = "libraries/fixture/loader/1/loader-1.jar"
        client = "versions/1.20.1/1.20.1.jar"
        library_bytes, client_bytes = mod_bytes("runtime library"), mod_bytes("runtime client")
        seen = {}
        factory_calls = []

        def put(relative, raw):
            target = cache / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)

        def install_runtime(version, loader, actual_cache, folder, status):
            self.assertEqual(actual_cache, cache)
            result = self.install(version, loader, actual_cache, folder, status)
            put("versions/1.20.1/1.20.1.json", json.dumps({
                "id": "1.20.1", "type": "release", "mainClass": "net.minecraft.client.main.Main",
                "assets": "5", "assetIndex": {"id": "5"},
                "libraries": [{"name": "fixture:loader:1", "downloads": {
                    "artifact": {"path": library.removeprefix("libraries/")}}}],
                "arguments": {
                    "jvm": ["-Djava.library.path=${natives_directory}", "-cp", "${classpath}"],
                    "game": ["--username", "${auth_player_name}", "--gameDir", "${game_directory}",
                             "--assetsDir", "${assets_root}"]},
            }).encode("utf-8"))
            put(f"versions/{installed}/{installed}.json", json.dumps({
                "id": installed, "inheritsFrom": "1.20.1", "jar": "1.20.1",
                "mainClass": "net.fabricmc.loader.impl.launch.knot.KnotClient", "libraries": [],
            }).encode("utf-8"))
            put(library, library_bytes)
            put(client, client_bytes)
            return result

        def force_supported_factory(app, prepared, run_id, profile_id, slot):
            # Exercise the actual product factory on both CI hosts. Restore
            # the real platform before preparation/command/process I/O; never
            # change os.name or replace the lifecycle service with a stand-in.
            with patch.object(main.sys, "platform", "win32"), \
                    patch.object(main.platform, "machine", return_value="AMD64"):
                factory = self.actual_execution_factory(app, prepared, run_id, profile_id, slot)
            self.assertIsNotNone(factory)
            factory_calls.append((run_id, profile_id, slot))
            return factory

        def spawn_private_command(command, **kwargs):
            # This test covers App -> game -> real command preparation. The
            # separate JVM smoke verifies Java's actual late class/resource reads.
            self.assertIn("net.fabricmc.loader.impl.launch.knot.KnotClient", command)
            directories = list((self.app.store.root / execution_lifecycle.DIRECTORY).iterdir())
            self.assertEqual(len(directories), 1)
            directory = directories[0]
            inputs = directory / "inputs"
            classpath = [Path(value) for value in command[command.index("-cp") + 1].split(os.pathsep)]
            self.assertEqual(len(classpath), 2)
            for path in classpath:
                self.assertTrue(path.is_relative_to(inputs))
                self.assertTrue(path.is_file())
            self.assertEqual([path.read_bytes() for path in classpath], [library_bytes, client_bytes])
            self.assertEqual(command[0], str(cache / "runtime" / "java.exe"))
            self.assertEqual(command[command.index("--gameDir") + 1], str(self.folder))
            self.assertEqual(command[command.index("--assetsDir") + 1], str(cache / "assets"))
            self.assertEqual(kwargs["cwd"], self.folder)
            owner = json.loads((directory / execution_lifecycle.MARKER).read_text("utf-8"))
            self.assertEqual(owner["state"], "spawn-pending")
            self.assertIsNone(owner["process"])
            self.assertEqual((owner["profile"], owner["slot"]), (self.pid, 0))
            manifest = json.loads((directory / "revision.json").read_text("utf-8"))
            self.assertFalse(manifest["coverage"]["complete"])
            self.assertFalse(manifest["shareable"])
            self.assertEqual(owner["revision"]["fileCount"], len(manifest["files"]))
            seen.update(directory=directory, classpath=classpath, revision=owner["revision"])
            process = REAL_POPEN([sys.executable, "-c", "import time; time.sleep(120)"], **kwargs)
            self.children.append(process)
            return process

        self.installs.side_effect = install_runtime
        self.spawn.side_effect = spawn_private_command
        with patch.object(main.App, "_execution_factory", new=force_supported_factory), \
                patch.object(game, "_minecraft_command", new=self.actual_minecraft_command), \
                patch.object(platform, "architecture", return_value=("64bit", "")), \
                patch.dict(os.environ, {key: "" for key in ("JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS", "CLASSPATH")}):
            result = self.play()
            self.assertTrue(result["ok"], result)
            self.spawn.assert_called_once()
            self.assertEqual(len(factory_calls), 1)
            row = self.rows()[0]
            self.assertEqual(factory_calls[0], (row["runId"], self.pid, 0))
            expected_execution = {"status": "isolated", "scope": "classpath", **seen["revision"]}
            self.assertEqual(row["execution"], expected_execution)
            self.assertEqual(row["capture"], "captured-before-start")
            self.assertFalse(row["shareable"])
            owner = json.loads((seen["directory"] / execution_lifecycle.MARKER).read_text("utf-8"))
            self.assertEqual(owner["state"], "running")
            self.assertEqual(owner["process"]["pid"], self.children[0].pid)
            self.assertNotEqual(owner["process"]["birth"], "unknown")

            put(library, mod_bytes("later cache change"))
            self.app.close(timeout=3)
            self.assertIsNone(self.children[0].poll())
            reopened = self.new_app(self.app.store.root)
            self.assertTrue(seen["directory"].is_dir())
            self.assertEqual([path.read_bytes() for path in seen["classpath"]], [library_bytes, client_bytes])
            after = self.rows(reopened)[0]
            self.assertEqual((after["runId"], after["snapshotId"]), (row["runId"], row["snapshotId"]))
            self.assertEqual(after["execution"], expected_execution)
            runs = reopened.coordinator.active_runs(self.pid)
            self.assertEqual(len(runs), 1)
            self.assertEqual((runs[0]["runId"], runs[0]["slot"]), (row["runId"], 0))
            self.assertTrue(runs[0]["processAlive"])
            with reopened.coordinator.operation():
                next_run = reopened.coordinator.claim(self.pid, concurrent=True)
                try:
                    self.assertEqual(reopened.coordinator.run_slot(next_run), 1)
                finally:
                    reopened.coordinator.release(next_run)

    def test_main_neoforge_play_retains_modules_and_maven_inputs_after_reopening(self):
        from launcher import execution_neoforge
        from test_execution_neoforge import CLIENT, FIXTURE_LIBRARY, write_fixture

        # Keep this integration fixture below ordinary Windows path limits.
        # The separate JVM smoke exercises upstream bootstrap and FML lookup.
        self.app = self.new_app(self.root / "n")
        self.pid = self.app.store.create("NeoForge launch", "1.21.1", "neoforge")
        self.folder = self.app.store.folder(self.pid)
        cache = self.app.store.root / "game-cache"
        installed = execution_neoforge.RUNTIME["installedId"]
        self.enterContext(patch.object(self.app.experience, "prepare_game_wardrobe", return_value={"ready": True}))
        seen = {}

        def install_runtime(version, loader, actual_cache, folder, status):
            self.assertEqual((version, loader, actual_cache), ("1.21.1", "neoforge", cache))
            write_fixture(cache)
            game._atomic_json(folder / game.STAMP, {
                "version": version, "loader": loader, "loader_version": "21.1.267",
                "id": installed, "cache": str(cache.resolve()),
                "java": str(cache / "runtime" / "java.exe"),
            })
            return installed

        def supported_factory(app, prepared, run_id, profile_id, slot):
            with patch.object(main.sys, "platform", "win32"), \
                    patch.object(main.platform, "machine", return_value="AMD64"):
                factory = self.actual_execution_factory(app, prepared, run_id, profile_id, slot)
            self.assertIsNotNone(factory)
            return factory

        def spawn_private_command(command, **kwargs):
            self.assertIn(execution_neoforge.MAIN_CLASS, command)
            directory, = (self.app.store.root / execution_lifecycle.DIRECTORY).iterdir()
            inputs = directory / "inputs"
            manifest = json.loads((directory / "revision.json").read_text("utf-8"))
            rows = {row["sourcePath"]: row for row in manifest["files"]}
            classpath = [Path(p) for p in command[command.index("-cp") + 1].split(os.pathsep)]
            modules = [Path(p) for p in command[command.index("-p") + 1].split(os.pathsep)]
            self.assertEqual(len(modules), 8)
            self.assertTrue(set(modules) <= set(classpath))
            self.assertIn("-DlibraryDirectory=" + str(inputs / "l"), command)
            for source in (CLIENT, FIXTURE_LIBRARY, *execution_neoforge.MODULE_SOURCES,
                           *execution_neoforge.LOADER_SOURCES):
                private = inputs / rows[source]["path"]
                self.assertEqual(private.name, Path(source).name)
                self.assertEqual(private.read_bytes(), (cache / source).read_bytes())
            for source, target in zip(execution_neoforge.MODULE_SOURCES, modules):
                self.assertEqual(target, inputs / rows[source]["path"])
                self.assertEqual(classpath.count(target), 1)
            for source in execution_neoforge.LOADER_SOURCES:
                self.assertEqual(rows[source]["path"], "l/" + source.removeprefix("libraries/"))
            self.assertEqual(command[0], str(cache / "runtime" / "java.exe"))
            self.assertEqual(command[command.index("--gameDir") + 1], str(self.folder))
            self.assertEqual(command[command.index("--assetsDir") + 1], str(cache / "assets"))
            owner = json.loads((directory / "owner.json").read_text("utf-8"))
            self.assertEqual(owner["state"], "spawn-pending")
            self.assertIsNone(owner["process"])
            self.assertFalse(manifest["shareable"])
            self.assertFalse(manifest["coverage"]["complete"])
            source = execution_neoforge.LOADER_SOURCES[0]
            private = inputs / rows[source]["path"]
            seen.update(directory=directory, source=source, private=private, raw=private.read_bytes())
            process = REAL_POPEN([sys.executable, "-c", "import time; time.sleep(120)"], **kwargs)
            self.children.append(process)
            return process

        self.installs.side_effect = install_runtime
        self.spawn.side_effect = spawn_private_command
        with patch.object(game, "_minecraft_command", new=self.actual_minecraft_command), \
                patch.object(main.App, "_execution_factory", new=supported_factory), \
                patch.object(platform, "architecture", return_value=("64bit", "")), \
                patch.dict(os.environ, {key: "" for key in (
                    "JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS", "CLASSPATH", "MOD_CLASSES")}):
            result = self.play()
            self.assertTrue(result["ok"], result)
            row, = self.rows()
            self.assertEqual(row["runtime"], execution_neoforge.RUNTIME)
            self.assertEqual(row["execution"]["status"], "isolated")
            self.assertEqual(row["compatibility"], "unconfirmed")
            (cache / seen["source"]).write_bytes(b"shared processor output changed after launch")
            self.app.close(timeout=3)
            self.assertIsNone(self.children[0].poll())
            reopened = self.new_app(self.app.store.root)
            restored, = self.rows(reopened)
            self.assertEqual(restored["execution"], row["execution"])
            self.assertEqual(restored["runId"], row["runId"])
            self.assertEqual(seen["private"].read_bytes(), seen["raw"])
            with reopened.coordinator.operation():
                next_run = reopened.coordinator.claim(self.pid, concurrent=True)
                try:
                    self.assertEqual(reopened.coordinator.run_slot(next_run), 1)
                finally:
                    reopened.coordinator.release(next_run)

    def test_compact_state_and_read_only_comparison_expose_no_private_launch_data(self):
        self.app.store.set("mode", "direct")
        self.app.account = {"name": "AccountPlayer", "id": "a" * 32, "access_token": "private-online-token"}
        result = self.play()
        self.assertTrue(result["ok"], result)
        state = self.app.state()["runSnapshots"]
        self.assertEqual(state["phase"], "M1a")
        row = state["runs"][0]
        raw = json.dumps(state)
        for private in (str(self.root), "private-online-token", "AccountPlayer", "birth", '"files":', "java.exe"):
            self.assertNotIn(private, raw)
        self.assertNotIn("pid", row)
        self.assertNotIn("process", row)
        self.app.uninstall_pending = True  # This read must not start a file mutation.
        params = {"requiredRunId": row["runId"], "candidateRunId": row["runId"]}
        with patch.object(self.app.coordinator, "operation", side_effect=AssertionError("Comparison must remain read-only")):
            compared = self.app.action("compareRunSnapshots", params)
            self.assertEqual(compared["compositionMatch"], "exact")
            self.assertEqual(compared["compatibility"], "unconfirmed")
            self.assertFalse(compared["shareable"])
            for invalid in ({}, {**params, "path": str(self.folder)},
                            {**params, "snapshotId": row["snapshotId"]},
                            {**params, "requiredRunId": "../outside"}):
                with self.subTest(params=invalid), self.assertRaises(ValueError):
                    self.app.action("compareRunSnapshots", invalid)

    def test_snapshot_copy_is_independent_and_uses_the_normal_managed_launch(self):
        from launcher import run_materialize

        self.assertTrue(self.play()["ok"])
        source = self.rows()[0]
        self.assertTrue(source["copy"]["available"])
        changed = mod_bytes("edited original after capture")
        (self.folder / "mods" / "base.jar").write_bytes(changed)
        (self.folder / "saves" / "Private world").mkdir(parents=True)
        (self.folder / "options.txt").write_text("private-options", encoding="utf-8")
        (self.folder / "config").mkdir(exist_ok=True)
        (self.folder / "config" / "accounts.json").write_text('{"token":"private-token"}', encoding="utf-8")

        response = self.app.action("createRunSnapshotCopy", {
            "runId": source["runId"], "snapshotId": source["snapshotId"], "name": "  Saved copy  ",
        })
        copied = self.wait_job(response)
        self.assertTrue(copied["ok"], copied)
        self.assertEqual(copied["id"], response["job"])
        self.assertEqual(copied["kind"], "run-snapshot-copy")
        self.assertEqual(copied["sourceSnapshotId"], source["snapshotId"])
        self.assertEqual(copied["fileCount"], 2)
        pid = copied["createdProfile"]
        self.assertNotEqual(pid, self.pid)
        profile = self.app.store.profile(pid)
        self.assertEqual((profile["name"], profile["version"], profile["loader"]),
                         ("Saved copy", "1.20.1", "fabric"))
        target = self.app.store.folder(pid)
        self.assertEqual(self.app.state()["active"], pid)
        self.assertEqual((target / "mods" / "base.jar").read_bytes(), self.base_bytes)
        self.assertEqual((self.folder / "mods" / "base.jar").read_bytes(), changed)
        for private in ("saves", "options.txt", "config"):
            self.assertFalse((target / private).exists())
        self.assertEqual(json.loads((target / game.STAMP).read_text("utf-8")),
                         {"version": "1.20.1", "loader": "fabric", "loader_version": "0.16.10"})
        receipt = json.loads((target / run_materialize.RECEIPT).read_text("utf-8"))
        self.assertEqual(receipt["snapshotId"], source["snapshotId"])
        self.assertFalse(receipt["shareable"])
        self.assertIsNone(self.children[0].poll())

        launched = self.play(pid=pid)
        self.assertTrue(launched["ok"], launched)
        new_run = next(row for row in self.rows() if row["profile"] == pid)
        self.assertEqual(self.app.launch_runs[new_run["runId"]]["folder"], target)
        compared = self.app.action("compareRunSnapshots", {
            "requiredRunId": source["runId"], "candidateRunId": new_run["runId"],
        })
        self.assertEqual(compared["compositionMatch"], "exact")
        self.assertEqual(compared["compatibility"], "unconfirmed")
        self.assertFalse(compared["shareable"])

        # A later independent reader still obtains retained bytes after the
        # source file disappears. This is not a real Minecraft/JVM test.
        (self.folder / "mods" / "base.jar").unlink()
        reader = REAL_POPEN([sys.executable, "-c",
                            "import hashlib,pathlib,sys;print(hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest())",
                            str(target / "mods" / "base.jar")], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        stdout, stderr = reader.communicate(timeout=5)
        self.assertEqual(reader.returncode, 0, stderr)
        self.assertEqual(stdout.decode().strip(), hashlib.sha256(self.base_bytes).hexdigest())
        (target / "mods" / "base.jar").write_bytes(b"editable independent copy")
        entry = next(row for row in run_manifest.read_manifest(self.app.store.root, source["snapshotId"])["files"]
                     if row["path"] == "mods/base.jar")
        self.assertEqual(run_manifest.verified_object(self.app.store.root, entry).read_bytes(), self.base_bytes)

    def test_copy_action_rejects_client_paths_invalid_names_and_replaced_snapshot(self):
        self.assertTrue(self.play()["ok"])
        source = self.rows()[0]
        params = {"runId": source["runId"], "snapshotId": source["snapshotId"], "name": "Copy"}
        original = self.app.store.all()
        for invalid in (None, [], {}, {**params, "path": str(self.folder)},
                        {**params, "manifest": {}}, {**params, "runId": "../outside"},
                        {**params, "snapshotId": True}, {**params, "name": "  "},
                        {**params, "name": "x" * 49}, {**params, "name": "x\n"}):
            with self.subTest(params=invalid), self.assertRaises(ValueError):
                self.app.action("createRunSnapshotCopy", invalid)
        wrong = "0" * 64 if source["snapshotId"] != "0" * 64 else "1" * 64
        result = self.wait_job(self.app.action("createRunSnapshotCopy", {**params, "snapshotId": wrong}))
        self.assertFalse(result["ok"], result)
        self.assertNotIn("createdProfile", result)
        self.assertEqual(self.app.store.all(), original)

    def test_copy_resolves_the_source_after_waiting_for_the_operation_lock(self):
        self.assertTrue(self.play()["ok"])
        source = self.rows()[0]
        original = self.app.store.all()
        with self.app.coordinator.operation():
            response = self.app.action("createRunSnapshotCopy", {
                "runId": source["runId"], "snapshotId": source["snapshotId"], "name": "Stale copy",
            })
            self.children[0].terminate()
            self.children[0].communicate(timeout=5)
        result = self.wait_job(response)
        self.assertFalse(result["ok"], result)
        self.assertNotIn("createdProfile", result)
        self.assertEqual(self.app.store.all(), original)

    def test_copy_cancellation_while_waiting_keeps_the_launcher_and_source_running(self):
        self.assertTrue(self.play()["ok"])
        source = self.rows()[0]
        original = self.app.store.all()
        with self.app.coordinator.operation(), \
                patch.object(self.app.run_snapshots, "resolve_for_copy", side_effect=AssertionError("Cancelled job must not resolve")):
            response = self.app.action("createRunSnapshotCopy", {
                "runId": source["runId"], "snapshotId": source["snapshotId"], "name": "Cancelled copy",
            })
            for invalid in ({"job": "stale"}, {"job": response["job"], "path": "bad"}, []):
                with self.subTest(params=invalid), self.assertRaises(ValueError):
                    self.app.action("cancelRunSnapshotCopy", invalid)
            self.assertTrue(self.app.action("cancelRunSnapshotCopy", {"job": response["job"]})["cancelRequested"])
            result = self.wait_job(response)
            copy_id = result["copyId"]
            self.assertRegex(copy_id, r"^[a-f0-9]{32}$")
            # The worker never entered materialization. Cancellation must still
            # survive a restart and reject a late reservation with this ID.
            from launcher.run_copy_recovery import SnapshotCopies
            restarted = SnapshotCopies(self.app.store)
            with self.assertRaises((lifecycle.OperationCancelled, ValueError)):
                restarted.create(source["snapshotId"], name="Late cancelled copy", copy_id=copy_id)
        self.assertTrue(result["cancelled"], result)
        self.assertEqual(result["message"], "Создание отдельной сборки отменено.")
        self.assertFalse(self.app.scope.event.is_set())
        self.assertIsNone(self.app.catalog_scope)
        self.assertIsNone(self.children[0].poll())
        self.assertEqual(self.app.store.all(), original)
        other = self.app.start_job(lambda status: "still usable")
        self.assertTrue(self.wait_job(other)["ok"])
        with self.assertRaises(ValueError):
            self.app.action("cancelRunSnapshotCopy", {"job": other["job"]})

    def interrupted_copy(self, boundary="file-copied"):
        from test_run_copy_recovery import EXIT_CODE, crash_copy

        self.assertTrue(self.play()["ok"])
        source = self.rows()[0]
        copy_id = secrets.token_hex(16)
        child = crash_copy(self.app.store.root, source["snapshotId"], copy_id, boundary, popen=REAL_POPEN)
        self.assertEqual(child.returncode, EXIT_CODE, child.stderr.decode("utf-8", errors="replace"))
        return copy_id, source

    def test_resume_copy_uses_retained_intent_after_source_exits_and_remembers_window_selection(self):
        copy_id, source = self.interrupted_copy()
        previous_job = self.app.job_snapshot()["id"]
        original_profiles = self.app.store.all()
        self.children[0].terminate()
        self.children[0].communicate(timeout=5)
        (self.folder / "mods/base.jar").write_bytes(b"different current source")
        pending = self.app.state()["runSnapshotCopies"]["items"]
        self.assertEqual([row["id"] for row in pending], [copy_id])
        self.assertEqual(self.app.store.all(), original_profiles)
        with patch.object(self.app.run_snapshots, "resolve_for_copy", side_effect=AssertionError("Resume has its own retained intent")), \
                patch.object(game, "install", side_effect=AssertionError("Resume must not install Minecraft")), \
                patch.object(game.subprocess, "Popen", side_effect=AssertionError("Resume must not launch Java")):
            response = self.app.action("resumeRunSnapshotCopy", {"copyId": copy_id})
            result = self.wait_job(response)
        self.assertTrue(result["ok"], result)
        self.assertNotEqual(response["job"], previous_job)
        self.assertEqual(result["copyId"], copy_id)
        self.assertEqual(result["createdProfile"], copy_id)
        self.assertEqual(result["sourceSnapshotId"], source["snapshotId"])
        self.assertEqual((self.app.store.folder(copy_id) / "mods/base.jar").read_bytes(), self.base_bytes)
        self.assertEqual((self.folder / "mods/base.jar").read_bytes(), b"different current source")
        self.assertEqual(self.app.state()["active"], copy_id)
        self.assertEqual(self.app.ui_job_snapshot(include_activity=False)["runSnapshotCopies"]["items"], [])

    def test_recovery_actions_reject_client_paths_unknown_ids_and_stale_fields(self):
        copy_id, source = self.interrupted_copy()
        before = self.app.store.all()
        for action in ("resumeRunSnapshotCopy", "discardRunSnapshotCopy"):
            for params in (None, [], {}, {"copyId": "../outside"}, {"copyId": True},
                           {"copyId": copy_id, "path": str(self.folder)},
                           {"copyId": copy_id, "snapshotId": source["snapshotId"]},
                           {"copyId": copy_id, "runId": source["runId"]}):
                with self.subTest(action=action, params=params), self.assertRaises(ValueError):
                    self.app.action(action, params)
            result = self.wait_job(self.app.action(action, {"copyId": "f" * 32}))
            self.assertFalse(result["ok"], result)
            self.assertNotIn("createdProfile", result)
        self.assertEqual(self.app.store.all(), before)
        self.assertEqual([row["id"] for row in self.app.state()["runSnapshotCopies"]["items"]], [copy_id])

    def test_discard_interrupted_copy_preserves_source_and_reports_retained_user_file(self):
        copy_id, _ = self.interrupted_copy()
        before = self.app.store.all()
        folder = self.app.store.instances / copy_id
        manual = folder / "my-note.txt"
        manual.write_bytes(b"user content after interruption")
        response = self.app.action("discardRunSnapshotCopy", {"copyId": copy_id})
        result = self.wait_job(response)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["cancelled"], result)
        self.assertTrue(result["retained"], result)
        self.assertEqual(result["copyOperation"], "discard")
        self.assertFalse(result["cancellable"])
        self.assertNotIn("createdProfile", result)
        self.assertEqual(manual.read_bytes(), b"user content after interruption")
        self.assertEqual((self.folder / "mods/base.jar").read_bytes(), self.base_bytes)
        self.assertEqual(self.app.store.all(), before)
        self.assertEqual(self.app.state()["runSnapshotCopies"]["items"], [])
        self.assertIsNone(self.children[0].poll())

    def test_resume_waits_for_shared_operation_and_can_be_cancelled_before_reading_payload(self):
        copy_id, _ = self.interrupted_copy()
        with self.app.coordinator.operation(), \
                patch.object(self.app.snapshot_copies, "resume", side_effect=AssertionError("Cancelled queued resume must not read payload")):
            response = self.app.action("resumeRunSnapshotCopy", {"copyId": copy_id})
            self.app.action("cancelRunSnapshotCopy", {"job": response["job"]})
            result = self.wait_job(response)
        self.assertTrue(result["cancelled"], result)
        self.assertFalse(self.app.scope.event.is_set())
        with self.assertRaises((lifecycle.OperationCancelled, ValueError)):
            self.app.snapshot_copies.resume(copy_id)
        discarded = self.wait_job(self.app.action("discardRunSnapshotCopy", {"copyId": copy_id}))
        self.assertTrue(discarded["ok"], discarded)
        self.assertTrue(discarded["cancelled"])
        self.assertFalse(discarded["retained"])
        self.assertIsNone(self.children[0].poll())

    def test_cancel_durable_write_does_not_hold_job_lock_or_cancel_replacement_job(self):
        old_job, old_scope = self.app.job, self.app.catalog_scope
        scope, replacement = lifecycle.CancellationScope(), lifecycle.CancellationScope()
        copy_id, replacement_id = secrets.token_hex(16), secrets.token_hex(16)
        self.app.job = {"id": "copy-before", "kind": "run-snapshot-copy", "copyId": copy_id, "busy": True}
        self.app.catalog_scope = scope
        persist = self.app.snapshot_copies.request_cancel
        calls = []

        def persist_then_replace(selected):
            self.assertFalse(self.app.jobs_lock.locked())
            calls.append(selected)
            persist(selected)
            with self.app.jobs_lock:
                self.app.job = {"id": "copy-after", "kind": "run-snapshot-copy", "copyId": replacement_id, "busy": True}
                self.app.catalog_scope = replacement

        try:
            with patch.object(self.app.snapshot_copies, "request_cancel", side_effect=persist_then_replace):
                result = self.app.action("cancelRunSnapshotCopy", {"job": "copy-before"})
            self.assertEqual(calls, [copy_id])
            self.assertFalse(result["cancelRequested"])
            self.assertFalse(scope.event.is_set())
            self.assertFalse(replacement.event.is_set())
            self.assertNotIn("cancelRequested", self.app.job)
        finally:
            self.app.job, self.app.catalog_scope = old_job, old_scope

    def test_failed_durable_cancel_does_not_acknowledge_or_signal_worker(self):
        old_job, old_scope = self.app.job, self.app.catalog_scope
        scope = lifecycle.CancellationScope()
        self.app.job = {"id": "copy-cancel", "kind": "run-snapshot-copy", "copyId": secrets.token_hex(16), "busy": True}
        self.app.catalog_scope = scope
        try:
            with patch.object(self.app.snapshot_copies, "request_cancel", side_effect=OSError("intent write unavailable")), \
                    self.assertRaises(OSError):
                self.app.action("cancelRunSnapshotCopy", {"job": "copy-cancel"})
            self.assertFalse(scope.event.is_set())
            self.assertNotIn("cancelRequested", self.app.job)
        finally:
            self.app.job, self.app.catalog_scope = old_job, old_scope

    def assert_new_window_defers_copy_recovery(self, *, require_owned_capability=False):
        from launcher import execution_join_route, run_copy_recovery

        application = Path(execution_join_route.__file__).absolute().parent.parent
        owned_files = {application / execution_join_route.METADATA_SOURCE,
                       application / execution_join_route.AGENT_SOURCE}
        actual_read = run_manifest._read_file
        owned_reads = []

        def read_owned_application_file(path, **kwargs):
            # The first M4 poll verifies its own immutable bundle on Windows.
            # Only these two exact application files may use the real reader;
            # profile, pending-copy and CAS payloads must remain unread.
            if Path(path) not in owned_files:
                raise AssertionError("Polling must not hash copy data")
            owned_reads.append(Path(path))
            return actual_read(path, **kwargs)

        copy_id, _ = self.interrupted_copy()
        with self.app.coordinator.operation():
            with patch.object(run_copy_recovery.SnapshotCopies, "recover_pending", side_effect=AssertionError("Peer still owns the operation")):
                second = self.new_app(self.app.store.root)
                self.assertFalse(second.initial_recovery)
                self.assertIsNone(second.room_join)
                with patch.object(run_manifest, "_read_file", side_effect=read_owned_application_file):
                    snapshot = second.ui_job_snapshot(include_activity=False)
                    for payload in (self.folder / "mods/base.jar", second.store.instances / copy_id / "mods/base.jar"):
                        with self.subTest(payload=payload), self.assertRaisesRegex(AssertionError, "Polling must not hash copy data"):
                            run_manifest._read_file(payload)
                pending = snapshot["runSnapshotCopies"]
                self.assertFalse(second.initial_recovery)
                self.assertEqual([row["id"] for row in pending["items"]], [copy_id])
                self.assertEqual(len(second.store.all()), 1)
                if require_owned_capability:
                    self.assertTrue(snapshot["roomJoin"]["capability"]["supported"])
                    self.assertEqual(snapshot["roomJoin"]["capability"]["reason"], "ready")
                    self.assertCountEqual(owned_reads, owned_files)
        resumed = self.wait_job(second.action("resumeRunSnapshotCopy", {"copyId": copy_id}), second)
        self.assertTrue(resumed["ok"], resumed)
        self.assertTrue(second.initial_recovery)
        self.assertEqual(second.state()["active"], copy_id)

    def test_new_window_defers_copy_recovery_while_peer_has_shared_operation(self):
        self.assert_new_window_defers_copy_recovery()

    def test_first_poll_verifies_owned_join_bundle_without_reading_pending_copy_payload(self):
        from types import SimpleNamespace
        from launcher import room_join

        # Select the actual capability branch on either CI host. Replace only
        # this module's selector objects, preserving the host's real file and
        # process APIs and the new window's first, unprimed UI poll.
        with patch.object(room_join, "sys", SimpleNamespace(platform="win32", maxsize=2**63 - 1)), \
                patch.object(room_join, "platform", SimpleNamespace(machine=lambda: "AMD64")):
            self.assert_new_window_defers_copy_recovery(require_owned_capability=True)

    def test_recovery_notices_wait_until_pending_copy_worker_is_no_longer_busy(self):
        copy_ids = [secrets.token_hex(16), secrets.token_hex(16)]
        pending = {"format": "BlockHarborPendingCopies/1", "busy": True, "items": [
            {"id": copy_id, "state": state}
            for copy_id, state in zip(copy_ids, ("interrupted", "cancelling"))
        ]}
        with self.app.coordinator.operation(), \
                patch.object(self.app.snapshot_copies, "recover_pending", return_value=pending), \
                patch.object(self.app.experience, "notify") as notify:
            self.app._recover_shared_state()
            notify.assert_not_called()
            pending["busy"] = False
            self.app._recover_shared_state()
        self.assertEqual([call.kwargs.get("event_key") for call in notify.call_args_list],
                         ["run-snapshot-copy-recovery:" + copy_id for copy_id in copy_ids])

    def test_copy_can_finish_when_source_closes_after_selection(self):
        self.assertTrue(self.play()["ok"])
        source = self.rows()[0]
        real_copy = run_manifest.copy_verified_object
        closed = False

        def close_source_then_copy(*args, **kwargs):
            nonlocal closed
            if not closed:
                closed = True
                self.children[0].terminate()
                self.children[0].communicate(timeout=5)
            return real_copy(*args, **kwargs)

        with patch.object(run_manifest, "copy_verified_object", side_effect=close_source_then_copy):
            result = self.wait_job(self.app.action("createRunSnapshotCopy", {
                "runId": source["runId"], "snapshotId": source["snapshotId"], "name": "Saved after exit",
            }))
        self.assertTrue(closed)
        self.assertTrue(result["ok"], result)
        self.assertEqual((self.app.store.folder(result["createdProfile"]) / "mods" / "base.jar").read_bytes(), self.base_bytes)

    def test_cancel_during_copy_removes_unpublished_profile(self):
        self.assertTrue(self.play()["ok"])
        source = self.rows()[0]
        original = self.app.store.all()
        started = threading.Event()

        def pause_copy(*_args, **_kwargs):
            started.set()
            lifecycle.wait(20)
            self.fail("Copy cancellation did not interrupt the worker")

        with patch.object(run_manifest, "copy_verified_object", side_effect=pause_copy):
            response = self.app.action("createRunSnapshotCopy", {
                "runId": source["runId"], "snapshotId": source["snapshotId"], "name": "Partial copy",
            })
            self.assertTrue(started.wait(3))
            self.app.action("cancelRunSnapshotCopy", {"job": response["job"]})
            result = self.wait_job(response)
        self.assertTrue(result["cancelled"], result)
        self.assertEqual(self.app.store.all(), original)
        self.assertEqual({path.name for path in self.app.store.instances.iterdir()}, {self.pid})
        self.assertIsNone(self.children[0].poll())

    def local_candidate(self, source, name="Idle local candidate"):
        from launcher import run_materialize
        copied = run_materialize.create_profile(self.app.store, source["snapshotId"], name=name)
        folder = self.app.store.folder(copied["id"])
        runtime = source["runtime"]
        cache = self.app.store.root / "game-cache"
        game._atomic_json(folder / game.STAMP, {
            "version": runtime["minecraft"], "loader": runtime["loader"],
            "loader_version": runtime["loaderVersion"], "id": runtime["installedId"], "cache": str(cache),
        })
        metadata = cache / "versions" / runtime["installedId"] / (runtime["installedId"] + ".json")
        metadata.parent.mkdir(parents=True, exist_ok=True)
        metadata.write_text(json.dumps({"id": runtime["installedId"], "inheritsFrom": runtime["minecraft"],
                                        "mainClass": "fixture.Main", "libraries": []}), encoding="utf-8")
        return copied["id"]

    def test_candidates_find_all_idle_profiles_without_launching_or_installing(self):
        self.assertTrue(self.play()["ok"])
        source = self.rows()[0]
        self.assertEqual(self.app.state()["runSnapshots"]["candidates"], "local-profiles-v1")
        first, second = self.local_candidate(source), self.local_candidate(source, "Another candidate")
        original = self.app.store.all()
        with patch.object(game, "install", side_effect=AssertionError("Search must not install")), \
                patch.object(game.subprocess, "Popen", side_effect=AssertionError("Search must not spawn")), \
                patch.object(run_manifest, "capture", side_effect=AssertionError("Search must not capture")):
            result = self.wait_job(self.app.action("findRunSnapshotCandidates", {
                "runId": source["runId"], "snapshotId": source["snapshotId"],
            }))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["kind"], "run-snapshot-candidates")
        report = result["candidateSearch"]
        self.assertEqual(report["profileCount"], 3)
        self.assertEqual(report["inspection"], "current-profile")
        self.assertEqual({row["profileId"] for row in report["rows"] if row["compositionMatch"] == "exact"},
                         {first, second})
        active = next(row for row in report["rows"] if row["profileId"] == self.pid)
        self.assertEqual(active["reasons"], ["profile-busy"])
        self.assertEqual(self.app.store.all(), original)
        self.assertEqual(len(self.children), 1)
        self.assertIsNone(self.children[0].poll())
        self.assertNotIn(str(self.app.store.root), json.dumps(report))

    def test_candidate_requests_reject_paths_and_stale_source_before_scanning(self):
        from launcher import run_candidates
        self.assertTrue(self.play()["ok"])
        source = self.rows()[0]
        params = {"runId": source["runId"], "snapshotId": source["snapshotId"]}
        with patch.object(run_candidates, "find", side_effect=AssertionError("Invalid source must not scan")):
            for invalid in (None, [], {}, {**params, "path": str(self.folder)}, {**params, "manifest": {}},
                            {**params, "runId": "../outside"}, {**params, "snapshotId": True}):
                with self.subTest(params=invalid), self.assertRaises(ValueError):
                    self.app.action("findRunSnapshotCandidates", invalid)
            result = self.wait_job(self.app.action("findRunSnapshotCandidates", {**params, "snapshotId": "0" * 64}))
        self.assertFalse(result["ok"], result)
        self.assertNotIn("candidateSearch", result)

    def test_candidate_source_is_resolved_after_waiting_for_operation_lock(self):
        from launcher import run_candidates
        self.assertTrue(self.play()["ok"])
        source = self.rows()[0]
        with patch.object(run_candidates, "find", side_effect=AssertionError("Dead source must not scan")):
            with self.app.coordinator.operation():
                response = self.app.action("findRunSnapshotCandidates", {
                    "runId": source["runId"], "snapshotId": source["snapshotId"],
                })
                self.children[0].terminate()
                self.children[0].communicate(timeout=5)
            result = self.wait_job(response)
        self.assertFalse(result["ok"], result)
        self.assertNotIn("candidateSearch", result)

    def test_candidate_cancel_waiting_targets_only_that_job(self):
        self.assertTrue(self.play()["ok"])
        source = self.rows()[0]
        with self.app.coordinator.operation(), \
                patch.object(self.app.run_snapshots, "resolve_for_copy", side_effect=AssertionError("Cancelled search must not resolve")):
            response = self.app.action("findRunSnapshotCandidates", {
                "runId": source["runId"], "snapshotId": source["snapshotId"],
            })
            for invalid in ({"job": "stale"}, {"job": response["job"], "path": "bad"}, []):
                with self.subTest(params=invalid), self.assertRaises(ValueError):
                    self.app.action("cancelRunSnapshotCandidates", invalid)
            with self.assertRaises(ValueError):
                self.app.action("cancelRunSnapshotCopy", {"job": response["job"]})
            self.assertTrue(self.app.action("cancelRunSnapshotCandidates", {"job": response["job"]})["cancelRequested"])
            result = self.wait_job(response)
        self.assertTrue(result["cancelled"], result)
        self.assertEqual(result["message"], "Поиск местных сборок отменён.")
        self.assertNotIn("candidateSearch", result)
        self.assertFalse(self.app.scope.event.is_set())
        self.assertIsNone(self.children[0].poll())
        other = self.app.start_job(lambda status: "still usable")
        self.assertTrue(self.wait_job(other)["ok"])
        with self.assertRaises(ValueError):
            self.app.action("cancelRunSnapshotCandidates", {"job": other["job"]})

    def test_candidate_search_can_finish_after_selected_source_exits(self):
        from launcher import run_candidates
        self.assertTrue(self.play()["ok"])
        source = self.rows()[0]
        candidate = self.local_candidate(source)
        actual = run_candidates.find

        def after_exit(*args, **kwargs):
            self.children[0].terminate()
            self.children[0].communicate(timeout=5)
            return actual(*args, **kwargs)

        with patch.object(run_candidates, "find", side_effect=after_exit):
            result = self.wait_job(self.app.action("findRunSnapshotCandidates", {
                "runId": source["runId"], "snapshotId": source["snapshotId"],
            }))
        self.assertTrue(result["ok"], result)
        report = result["candidateSearch"]
        self.assertEqual(report["sourceSnapshotId"], source["snapshotId"])
        self.assertEqual(next(row for row in report["rows"] if row["profileId"] == candidate)["compositionMatch"], "exact")

    def test_candidate_cancel_while_hashing_publishes_no_partial_report(self):
        self.assertTrue(self.play()["ok"])
        source = self.rows()[0]
        candidate = self.local_candidate(source)
        original = self.app.store.all()
        actual = run_manifest._read_file
        started = threading.Event()

        def wait_during_candidate(path, **kwargs):
            if path.parent == self.app.store.folder(candidate) / "mods":
                started.set()
                lifecycle.wait(20)
                self.fail("Search cancellation did not interrupt the worker")
            return actual(path, **kwargs)

        with patch.object(run_manifest, "_read_file", side_effect=wait_during_candidate):
            response = self.app.action("findRunSnapshotCandidates", {
                "runId": source["runId"], "snapshotId": source["snapshotId"],
            })
            self.assertTrue(started.wait(3))
            self.app.action("cancelRunSnapshotCandidates", {"job": response["job"]})
            result = self.wait_job(response)
        self.assertTrue(result["cancelled"], result)
        self.assertNotIn("candidateSearch", result)
        self.assertEqual(self.app.store.all(), original)
        self.assertIsNone(self.children[0].poll())

    def test_stable_launch_keeps_existing_kwargs_and_creates_no_snapshot_storage(self):
        with patch.object(product, "_identity", product.make_identity("stable")), \
                patch.object(main, "RunSnapshots", side_effect=AssertionError("Stable must not instantiate snapshot service")), \
                patch.object(game, "prepare_launch", side_effect=AssertionError("Stable must keep its existing launch path")), \
                patch.object(game, "launch_local", wraps=game.launch_local) as launch:
            stable = self.new_app(self.root / "stable-fixture")
            pid = stable.store.create("Stable fixture", "1.20.1", "fabric")
            result = self.play(stable, pid)
            self.assertTrue(result["ok"], result)
            self.assertIsNone(stable.run_snapshots)
            self.assertNotIn("runSnapshots", stable.state())
            self.assertNotIn("prepared", launch.call_args.kwargs)
            self.assertNotIn("capture", launch.call_args.kwargs)
            with self.assertRaisesRegex(ValueError, "development"):
                stable.action("compareRunSnapshots", {"requiredRunId": "a" * 32, "candidateRunId": "b" * 32})
            self.assertIsNone(stable.snapshot_copies)
            self.assertNotIn("runSnapshotCopies", stable.state())
            for action in ("createRunSnapshotCopy", "cancelRunSnapshotCopy", "findRunSnapshotCandidates", "cancelRunSnapshotCandidates",
                           "resumeRunSnapshotCopy", "discardRunSnapshotCopy"):
                with self.subTest(action=action), self.assertRaisesRegex(ValueError, "development"):
                    stable.action(action, {})
        self.assertFalse((stable.store.root / "run-snapshots").exists())
        self.assertFalse((stable.store.root / ".snapshot-copy.lock").exists())

    def test_prism_is_explicitly_unavailable_and_does_not_call_capture(self):
        self.app.store.set("mode", "prism")

        def launch_prism(root, folder, name, version, loader, memory, status,
                         *, on_game, on_waiting, on_done, on_prepared, before_start):
            on_prepared("0.16.10")
            before_start()
            process = self.spawn_child(["fixture-java", "fixture.Main"], cwd=folder,
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            on_game(process)
            return process

        with patch.object(prism, "launch", side_effect=launch_prism), \
                patch.object(run_manifest, "capture", side_effect=AssertionError("Prism has no pre-start capture")):
            result = self.play()
        self.assertTrue(result["ok"], result)
        self.installs.assert_not_called()
        row = self.rows()[0]
        self.assertEqual(row["capture"], "unavailable")
        self.assertEqual(row["reason"], "unsupported-launch-mode")
        self.assertIsNone(row["snapshotId"])


if __name__ == "__main__":
    unittest.main()
