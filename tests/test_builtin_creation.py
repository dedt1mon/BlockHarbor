"""Creation prepares owned components without blocking startup or changing old builds."""

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import main
from launcher import builtin_mods, game, game_runs


class BuiltinCreationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "data"
        self.app = self.open_app()
        self.enterContext(patch.object(game, "install", side_effect=AssertionError("creation must not download Minecraft")))

    def open_app(self):
        app = main.App(self.root)
        self.addCleanup(app.close)
        return app

    def finish(self, app=None):
        app = app or self.app
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            result = (app.builds.snapshot() or [app.job_snapshot()])[-1]
            if not result["busy"]:
                return result
            time.sleep(0.01)
        self.fail("Built-in preparation did not finish")

    def start(self, app=None):
        app = app or self.app
        timer = app.start_starter_components_in_background()
        timer.join(timeout=5)
        self.assertFalse(timer.is_alive())
        return self.finish(app)

    def test_first_metadata_does_not_download_and_background_success_keeps_selection(self):
        with patch.object(builtin_mods, "prepare") as prepare:
            self.app.initialize_first_run()
            starter = self.app.store.all()[0]["id"]
            self.assertEqual(self.app.store.get("starterComponentsPending"), starter)
            prepare.assert_not_called()
            other = self.app.store.create("Мой выбор", "1.21.1", "vanilla")
            result = self.start()
        self.assertTrue(result["ok"], result)
        self.assertEqual(prepare.call_args.args,
                         (self.root, self.app.store.folder(starter), "1.20.1", "forge"))
        self.assertEqual(self.app.store.get("starterComponentsPending"), "")
        self.assertEqual(self.app.store.get("active"), other)
        self.assertFalse((self.root / "game-cache/versions").exists())
        self.assertFalse((self.app.store.folder(starter) / game.STAMP).exists())

    def test_failure_preserves_retry_and_player_files_then_reopening_retries_once(self):
        self.app.initialize_first_run()
        starter = self.app.store.all()[0]["id"]
        world = self.app.store.folder(starter) / "saves" / "mine" / "level.dat"
        world.parent.mkdir(parents=True)
        world.write_bytes(b"my world")
        with patch.object(builtin_mods, "prepare", side_effect=OSError("CDN unavailable")):
            result = self.start()
        self.assertFalse(result["ok"])
        self.assertIn("CDN unavailable", result["message"])
        self.assertEqual(self.app.store.get("starterComponentsPending"), starter)
        self.assertEqual(world.read_bytes(), b"my world")
        self.app.close()
        reopened = self.open_app()
        reopened.initialize_first_run()
        with patch.object(builtin_mods, "prepare") as prepare:
            self.assertTrue(self.start(reopened)["ok"])
            self.start(reopened)
            prepare.assert_called_once()
        self.assertEqual(world.read_bytes(), b"my world")
        self.assertEqual(len(reopened.store.all()), 1)

    def test_pending_first_run_does_not_add_components_to_existing_user_build(self):
        existing = self.app.store.create("Импортированная", "1.21.1", "neoforge")
        self.app.initialize_first_run()
        with patch.object(builtin_mods, "prepare") as prepare:
            self.start()
            prepare.assert_not_called()
        self.assertEqual(self.app.store.get("starterComponentsPending"), "")
        self.assertEqual(self.app.store.get("active"), existing)

    def test_deleted_starter_clears_pending_without_recreating_files(self):
        self.app.initialize_first_run()
        starter = self.app.store.all()[0]["id"]
        self.app.store.move_profile(starter)
        self.app.store.purge_profile(starter)
        with patch.object(builtin_mods, "prepare") as prepare:
            self.start()
            prepare.assert_not_called()
        self.assertEqual(self.app.store.all(), [])
        self.assertEqual(self.app.store.get("starterComponentsPending"), "")

    def test_running_starter_is_not_mutated_and_retry_is_retained(self):
        self.app.initialize_first_run()
        starter = self.app.store.all()[0]["id"]
        with patch.object(self.app, "profile_running", return_value=True), \
                patch.object(builtin_mods, "prepare") as prepare:
            self.start()
            prepare.assert_not_called()
        self.assertEqual(self.app.store.get("starterComponentsPending"), starter)

    def test_deleted_starter_cleanup_respects_update_handoff(self):
        missing = "a" * 32
        self.app.store.set("starterComponentsPending", missing)
        with patch.object(builtin_mods, "prepare") as prepare:
            with self.app.coordinator.update_guard():
                self.start()
                self.assertEqual(self.app.store.get("starterComponentsPending"), missing)
            self.start()
            prepare.assert_not_called()
        self.assertEqual(self.app.store.get("starterComponentsPending"), "")

    def test_shared_pending_is_consumed_by_only_one_window(self):
        self.app.initialize_first_run()
        peer = self.open_app()
        with patch.object(builtin_mods, "prepare") as prepare:
            self.start(peer)
            self.start(self.app)
            prepare.assert_called_once()

    def test_skin_only_pair_uses_same_creation_transaction_without_changing_loader(self):
        with patch.object(builtin_mods, "prepare") as prepare:
            response = self.app.action("create", {"name": "Скины", "version": "1.16.4", "loader": "fabric"})
            self.assertIn("creation", response)
            result = self.finish()
        self.assertTrue(result["ok"], result)
        profile = self.app.store.profile(result["profileId"])
        self.assertEqual((profile["version"], profile["loader"]), ("1.16.4", "fabric"))
        self.assertEqual(prepare.call_args.args[2:], ("1.16.4", "fabric"))

    def test_additional_game_window_copies_plan_and_receipt_with_active_mods(self):
        pid = self.app.store.create("Два окна", "1.20.1", "forge")
        source = self.app.store.folder(pid)
        payloads = {".blockharbor-loader-plan.json": b'{"format":1}',
                    ".blockharbor-builtins.json": b'{"format":1}',
                    "mods/selector.jar": b"owned component"}
        for name, data in payloads.items():
            (source / name).write_bytes(data)
        extra = game_runs.prepare(self.root, pid, source, 1)
        for name, data in payloads.items():
            self.assertEqual((extra / name).read_bytes(), data)


if __name__ == "__main__":
    unittest.main()
