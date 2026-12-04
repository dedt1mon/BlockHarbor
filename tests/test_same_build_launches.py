"""App integration: real isolated process stand-ins, never Minecraft or Java."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from launcher import prism
from main import App
from tools.smoke_multilaunch import OfflineRuntime, attach_frame, counts, launch, run_scenario


class SameBuildIntegrationTests(unittest.TestCase):
    def test_offline_standin_honours_the_final_callback_before_spawning(self):
        with tempfile.TemporaryDirectory() as tmp, OfflineRuntime(Path(tmp) / "children") as runtime:
            before_start = Mock(side_effect=ValueError("Privacy change could not be applied"))
            with patch("tools.smoke_multilaunch.subprocess.Popen") as spawn:
                with self.assertRaisesRegex(ValueError, "Privacy change"):
                    runtime.spawn(Path(tmp), Path(tmp), "Player", memory_mb=1024,
                                  status=lambda _message: None, before_start=before_start)
            before_start.assert_called_once_with()
            spawn.assert_not_called()
            self.assertEqual(runtime.children, [])

    def test_real_processes_isolated_directories_failed_spawn_and_launcher_reopen(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = run_scenario(Path(tmp), timeout=45)
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["networkDeniedAttempts"], 0)
        self.assertFalse(report["javaLaunched"])
        self.assertFalse(report["minecraftLaunched"])
        self.assertEqual(len(report["processes"]), 5)
        self.assertEqual(report["phases"][1]["observedCounts"], [2, 1, 0])
        self.assertEqual(report["phases"][2]["observedCounts"], [2, 3, 2, 1, 0])
        self.assertTrue(report["phases"][2]["savedWorldAndScreenshot"])

    def test_automatic_heap_is_measured_after_each_preparation_with_another_window_open(self):
        with tempfile.TemporaryDirectory() as tmp, OfflineRuntime(Path(tmp) / "children") as runtime:
            app = App(Path(tmp) / "data")
            try:
                attach_frame(app)
                pid = app.store.create("Heap timing", "1.21.1", "vanilla")
                app.store.set_many({"memory": "auto", "nickname": "HeapPlayer"})
                available = [512]
                after_install = iter([12288, 4096])
                runtime.install_hook = lambda: available.__setitem__(0, next(after_install))
                with patch("launcher.memory.physical_memory", side_effect=lambda: (16384, available[0])):
                    first = launch(app, pid, runtime)
                    available[0] = 512  # A value sampled before preparation would give 1024 MiB.
                    second = launch(app, pid, runtime)
                self.assertEqual([first["memoryMiB"], second["memoryMiB"]], [6144, 2048])
                counts(app, pid, 2)
                self.assertIsNone(first["process"].poll())
                self.assertIsNone(second["process"].poll())
            finally:
                app.close(timeout=3)

    def test_prism_done_before_return_and_repeated_done_do_not_release_another_run(self):
        with tempfile.TemporaryDirectory() as tmp, OfflineRuntime(Path(tmp) / "children") as runtime:
            app = App(Path(tmp) / "data")
            try:
                frame = attach_frame(app)
                pid = app.store.create("Prism callback ordering", "1.21.1", "vanilla")
                app.store.set_many({"mode": "prism", "realName": "PrismPlayer", "memory": "1024"})
                callbacks = []

                def prism_launch(root, folder, name, version, loader, memory, status, *, on_game, on_waiting, on_done, before_start=None):
                    process = runtime.spawn(root, folder, name, memory_mb=memory, status=status,
                                            before_start=before_start)
                    callbacks.append({"game": on_game, "waiting": on_waiting, "done": on_done})
                    on_waiting(process)
                    if len(callbacks) == 1:
                        on_game(process)
                    else:
                        runtime.stop(runtime.children[-1])
                    # The watcher can finish before prism.launch returns. On
                    # the second request its CLI already exited without a game;
                    # the first request's game remains alive.
                    on_done()
                    on_done()
                    return process

                with patch.object(prism, "launch", side_effect=prism_launch):
                    first = launch(app, pid, runtime)
                    first_runs = set(app.launch_runs)
                    counts(app, pid, 1)
                    second = launch(app, pid, runtime)
                counts(app, pid, 1)
                self.assertEqual(set(app.launch_runs), first_runs)
                self.assertEqual(set(app.prism_games), first_runs)
                self.assertEqual(set(app.prism_launches), first_runs)
                self.assertEqual(set(app.coordinator.claims), first_runs)
                self.assertEqual(app.prism_waiting, {})
                self.assertEqual(frame.restores, 0)
                callbacks[1]["done"]()
                callbacks[0]["done"]()
                counts(app, pid, 1)
                self.assertEqual(app.metrics.state(pid)["activeCount"], 1)
                runtime.stop(first)
                counts(app, pid, 0)
                self.assertEqual(frame.restores, 1)
                callbacks[0]["done"]()
                callbacks[1]["done"]()
                self.assertEqual(app.coordinator.claims, {})
                self.assertEqual(app.launch_runs, {})
                runtime.stop(second)
            finally:
                app.close(timeout=3)


if __name__ == "__main__":
    unittest.main()
