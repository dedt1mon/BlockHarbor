"""Development captures real launch slots; the game processes are Python stand-ins."""

import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import minecraft_launcher_lib as mc

import main
from launcher import builtin_mods, e4steam, game, lifecycle, prism, product, run_manifest, skin_network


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
        self.assertIn("job", response)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            result = app.job_snapshot()
            if result["id"] == response["job"] and not result["busy"]:
                return result
            time.sleep(0.01)
        self.fail("Development launch job did not finish")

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

    def test_compact_state_and_read_only_comparison_expose_no_private_launch_data(self):
        self.app.store.set("mode", "direct")
        self.app.account = {"name": "AccountPlayer", "id": "a" * 32, "access_token": "private-online-token"}
        result = self.play()
        self.assertTrue(result["ok"], result)
        state = self.app.state()["runSnapshots"]
        self.assertEqual(state["phase"], "M1a")
        row = state["runs"][0]
        raw = json.dumps(state)
        for private in (str(self.root), "private-online-token", "AccountPlayer", "birth", "files", "java.exe"):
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
        self.assertFalse((stable.store.root / "run-snapshots").exists())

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
