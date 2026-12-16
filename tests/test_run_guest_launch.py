"""Explicit guest Play checks the actual slot; Java is a controlled Python child."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import minecraft_launcher_lib as mc

import main
import test_run_candidate_recheck as fixtures
from launcher import builtin_mods, e4steam, game, lifecycle, product, run_manifest, run_preparation, skin_network


BUILD_ID = "1234567890abcdef1234567890abcdef12345678"
REAL_POPEN = subprocess.Popen


class GuestLaunchTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(product, "DEVELOPMENT_FRIENDS_ENABLED", True))
        self.enterContext(patch.object(product, "_identity", product.make_identity("development", BUILD_ID)))
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.root), "XDG_DATA_HOME": str(self.root)}))
        self.enterContext(patch.object(run_preparation, "_windows_x64", return_value=True))
        for target in ("socket.create_connection", "socket.getaddrinfo", "socket.socket.connect", "socket.socket.connect_ex"):
            self.enterContext(patch(target, side_effect=AssertionError("No live network in guest launch fixtures")))
        self.enterContext(patch.object(e4steam, "ensure_if_supported", return_value=False))
        self.enterContext(patch.object(skin_network, "prepare_player", return_value={}))
        self.enterContext(patch.object(skin_network, "enforce_privacy", return_value=False))
        self.enterContext(patch.object(builtin_mods, "require_loader"))
        self.enterContext(patch.object(mc.natives, "extract_natives"))
        # This suite isolates the guest guard at the actual game._start capture
        # boundary. Existing execution suites cover Windows private revisions.
        self.enterContext(patch.object(main.App, "_execution_factory", return_value=None))
        self.enterContext(patch.object(game, "_execution_spawner", return_value=None))
        self.enterContext(patch.object(game, "_minecraft_command", return_value=["fixture-java", "FixtureMain"]))
        self.children = []
        self.app = main.App(self.root / "development")
        self.addCleanup(self.stop_all)
        self.fixture = fixtures.CandidateFixture(self.app.store)
        self.app.store.set_many({"mode": "local", "nickname": "GuestFixture", "memory": "1024"})
        self.enterContext(patch.object(self.app.window, "game_started"))
        self.enterContext(patch.object(self.app.window, "game_ended"))
        self.wardrobe = self.enterContext(patch.object(self.app.experience, "prepare_game_wardrobe", return_value={}))
        self.installer = self.enterContext(patch.object(game, "install", side_effect=self.install))
        self.spawn = self.enterContext(patch.object(game.subprocess, "Popen", side_effect=self.spawn_child))
        with patch.object(self.app.run_snapshots, "resolve_for_copy", return_value=self.fixture.manifest):
            search = self.wait_job(self.app.action("findRunSnapshotCandidates", {
                "runId": "a" * 32, "snapshotId": self.fixture.snapshot.snapshot_id,
            }))
        self.assertTrue(search["ok"], search)
        accepted = self.app.action("startRunGuestPreparation", {"searchJob": search["id"],
            "snapshotId": self.fixture.snapshot.snapshot_id, "mode": "existing", "profileId": self.fixture.pid})
        prepared = self.wait_job(accepted)
        self.assertTrue(prepared["ok"], prepared)
        self.operation_id = accepted["operationId"]
        self.assertEqual(self.installer.call_count, 0)
        self.returned_pin = fixtures.RUNTIME["loaderVersion"]
        self.received_pins = []

    def stop_all(self):
        for child in self.children:
            if child.poll() is None:
                child.terminate()
            child.communicate(timeout=5)
        self.app.close(timeout=3)

    def install(self, version, loader, cache, folder, status=lambda _message: None, *, required_loader_version=None):
        lifecycle.check()
        self.received_pins.append(required_loader_version)
        installed = "neoforge-" + self.returned_pin
        game._atomic_json(folder / game.STAMP, {"version": version, "loader": loader,
            "loader_version": self.returned_pin, "id": installed, "cache": str(cache.resolve()), "java": None})
        return installed

    def spawn_child(self, command, **kwargs):
        self.assertEqual(command, ["fixture-java", "FixtureMain"])
        child = REAL_POPEN([sys.executable, "-c", "import time; time.sleep(120)"], **kwargs)
        self.children.append(child)
        return child

    def wait_job(self, acknowledgement):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            result = self.app.job_snapshot()
            if result["id"] == acknowledgement["job"] and not result["busy"]:
                return result
            time.sleep(.01)
        self.fail("Guest launch operation did not finish")

    def play(self, *, guarded=True, **kwargs):
        return self.wait_job(self.app.action("play", {"id": self.fixture.pid, "allowWithoutSteam": True,
            **({"guestPreparationId": self.operation_id} if guarded else {}), **kwargs}))

    def assert_not_started(self, result):
        self.assertFalse(result["ok"], result)
        self.spawn.assert_not_called()
        self.assertEqual(self.app.coordinator.active_runs(), [])
        self.assertEqual(self.app.coordinator.claims, {})
        self.assertEqual(self.app.launch_runs, {})

    def test_guarded_play_uses_exact_pin_and_actual_captured_slot(self):
        original_active = self.app.store.get("active")
        result = self.play()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["guestPreparationId"], self.operation_id)
        self.assertEqual(self.received_pins, ["21.1.267"])
        self.assertEqual(len(self.children), 1)
        self.assertEqual(self.app.store.get("active"), original_active)
        rows = self.app.state()["runSnapshots"]["runs"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["snapshotId"], self.fixture.snapshot.snapshot_id)
        self.assertEqual(rows[0]["capture"], "captured-before-start")
        self.assertFalse(rows[0]["shareable"])
        self.assertEqual(rows[0]["compatibility"], "unconfirmed")

    def test_ready_is_rechecked_after_user_changes_selected_source_bytes(self):
        path = self.fixture.folder / "mods/selected.jar"
        info = path.stat()
        path.write_bytes(b"x" * len(fixtures.MOD))
        os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
        result = self.play()
        self.assert_not_started(result)
        self.installer.assert_not_called()
        self.assertEqual(path.read_bytes(), b"x" * len(fixtures.MOD))

    def test_queued_launch_reloads_ready_authority_and_checks_source_again(self):
        with self.app.coordinator.operation():
            acknowledgement = self.app.action("play", {"id": self.fixture.pid, "allowWithoutSteam": True,
                "guestPreparationId": self.operation_id})
            (self.fixture.folder / "mods/selected.jar").write_bytes(b"changed after queue")
        result = self.wait_job(acknowledgement)
        self.assert_not_started(result)
        self.installer.assert_not_called()

    def test_actual_slot_change_after_source_recheck_blocks_java(self):
        def prepare_wardrobe(_profile, *, instance_dir, **_kwargs):
            (instance_dir / "mods/late.jar").write_bytes(b"a late game component")
            return {}

        self.wardrobe.side_effect = prepare_wardrobe
        result = self.play()
        self.assert_not_started(result)
        self.assertEqual(self.received_pins, ["21.1.267"])
        self.assertIn("не совпадает", result["message"])

    def test_capture_error_cannot_fall_back_to_ordinary_launch(self):
        with patch.object(run_manifest, "capture", side_effect=OSError("private-path-do-not-show")):
            result = self.play()
        self.assert_not_started(result)
        self.assertNotIn("private-path", result["message"])
        self.assertIn("Java не запущена", result["message"])

    def test_change_after_capture_is_mandatory_failure_on_final_recheck(self):
        original = run_manifest.capture

        def capture_and_change(*args, **kwargs):
            captured = original(*args, **kwargs)
            (self.fixture.folder / "mods/selected.jar").write_bytes(b"changed between capture and recheck")
            return captured

        with patch.object(run_manifest, "capture", side_effect=capture_and_change):
            result = self.play()
        self.assert_not_started(result)
        self.assertIn("Java не запущена", result["message"])

    def test_installer_cannot_change_the_accepted_loader_pin(self):
        self.returned_pin = "21.1.999"
        result = self.play()
        self.assert_not_started(result)
        self.assertEqual(self.received_pins, ["21.1.267"])

    def test_regular_play_retains_optional_capture_contract(self):
        with patch.object(run_manifest, "capture", side_effect=OSError("controlled unavailable capture")):
            result = self.play(guarded=False)
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.received_pins, [None])
        self.assertNotIn("guestPreparationId", result)
        self.assertEqual(len(self.children), 1)
        self.assertEqual(self.app.state()["runSnapshots"]["runs"][0]["capture"], "unavailable")

    def test_operation_cannot_launch_another_profile_or_prism(self):
        for request in ({"id": self.fixture.original, "guestPreparationId": self.operation_id},
                        {"id": self.fixture.pid, "guestPreparationId": "f" * 32}):
            with self.subTest(request=request), self.assertRaises(ValueError):
                self.app.action("play", {**request, "allowWithoutSteam": True})
        self.app.store.set("mode", "prism")
        with self.assertRaises(ValueError):
            self.play()
        self.installer.assert_not_called()
        self.spawn.assert_not_called()

    def test_deleted_profile_is_not_restored_from_ready_history(self):
        self.app.store.move_profile(self.fixture.pid)
        with self.assertRaises(ValueError):
            self.play()
        self.assertFalse(self.fixture.folder.exists())
        self.installer.assert_not_called()
        self.spawn.assert_not_called()

    def test_stamp_replacement_does_not_inherit_ready_authority(self):
        stamp = self.fixture.folder / game.STAMP
        record = json.loads(stamp.read_text())
        record["loader_version"] = "21.1.999"
        stamp.write_text(json.dumps(record), encoding="utf-8")
        self.assert_not_started(self.play())
        self.installer.assert_not_called()
        self.spawn.assert_not_called()
