"""App integration: real isolated process stand-ins, never Minecraft or Java."""

import tempfile
import threading
from types import SimpleNamespace
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import main
from launcher import execution_lifecycle, game, game_runs, prism, product, run_manifest, run_snapshots, skin_network, version
from launcher.room_tcp_service import TcpRooms
from main import App
from tools.smoke_multilaunch import OfflineRuntime, attach_frame, counts, launch, run_scenario, wait_job


class SameBuildIntegrationTests(unittest.TestCase):
    def test_reverse_game_order_then_reopen_peer_keeps_player_and_shared_saves(self):
        from PIL import Image
        from launcher import skins
        with tempfile.TemporaryDirectory() as tmp, OfflineRuntime(Path(tmp) / "children") as runtime:
            data = Path(tmp).resolve() / "data"
            first = App(data)
            peer = App(data)
            try:
                pid = first.store.create("Shared", "1.21.1", "vanilla")
                later = first.store.create("Another", "1.21.1", "vanilla")
                for app, nick, color, model in ((first, "OwnerA", "green", "classic"), (peer, "OwnerB", "blue", "slim")):
                    attach_frame(app)
                    image = skins._encode_png(Image.new("RGBA", (64, 64), color))
                    app.store.set_many({"active": pid, "nickname": nick, "model": model, "memory": "1024",
                                        "skinDigest": skins.save_texture(data, image)})
                a, b = first.skin_path(), peer.skin_path()
                # The second launcher owns game slot zero. Player identity
                # must follow the launcher, never the temporary game slot.
                base = launch(peer, pid, runtime)
                self.assertEqual(skin_network.prepare_player.call_args.args[4:7], ("OwnerB", b, "slim"))
                extra = launch(first, pid, runtime)
                self.assertEqual(skin_network.prepare_player.call_args.args[4:7], ("OwnerA", a, "classic"))
                self.assertEqual(extra["folder"].name, "slot-1")
                self.assertTrue((base["folder"] / extra["receipt"]["world"]).samefile(
                    extra["folder"] / extra["receipt"]["world"]))
                first.action("select", {"id": later})
                self.assertEqual(peer.store.get("active"), pid)
                runtime.stop(base)
                counts(peer, pid, 1)
                peer.close(timeout=3)
                peer = App(data)
                attach_frame(peer)
                self.assertEqual((peer.store.get("nickname"), peer.skin_path()), ("OwnerB", b))
                self.assertEqual((first.store.get("nickname"), first.skin_path()), ("OwnerA", a))
                # The remaining process still owns a lock in the shared
                # world tree. Never unlock its world to reopen Minecraft.
                with self.assertRaises(ValueError):
                    game_runs.require_idle_files(base["folder"])
                again = launch(peer, pid, runtime)
                self.assertEqual(skin_network.prepare_player.call_args.args[4:7], ("OwnerB", b, "slim"))
                self.assertEqual(again["folder"].name, "slot-2")
                self.assertTrue((again["folder"] / "saves").samefile(base["folder"] / "saves"))
                with self.assertRaises(ValueError):
                    game_runs.require_idle_files(base["folder"])
                self.assertIsNone(extra["process"].poll())
                counts(peer, pid, 2)
                runtime.stop(extra)
                counts(first, pid, 1)
                runtime.stop(again)
                counts(peer, pid, 0)
                self.assertEqual(launch(peer, pid, runtime)["folder"], base["folder"])
            finally:
                peer.close(timeout=3)
                first.close(timeout=3)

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

    def active_product_scenario(self, profile):
        build = "1234567890abcdef1234567890abcdef12345678"
        # Simulate only the product/main eligibility predicates. Process birth
        # identities, file ownership and child execution keep the actual host OS.
        windows = SimpleNamespace(platform="win32", maxsize=2**63 - 1)
        machine = SimpleNamespace(machine=lambda: "AMD64")
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(product, "_identity", product.make_identity(profile, build)), \
                patch.object(version, "VERSION", "3.0.0"), \
                patch.object(product, "sys", windows), patch.object(product, "platform", machine), \
                patch.object(main, "sys", windows), patch.object(main, "platform", machine), \
                patch.object(execution_lifecycle, "begin", side_effect=AssertionError("A Python stand-in must not prepare a JVM")) as factory, \
                patch.object(TcpRooms, "register", side_effect=AssertionError("No fabricated Minecraft world observer")) as observer:
            self.assertIs(product.room_features_enabled(), False)
            # Windows TEMP can use an 8.3 alias. Use the same canonical parent
            # as run_scenario, leaving the data directory itself checked.
            root = Path(tmp).resolve(strict=True)
            data = root / "data"
            report = run_scenario(root, timeout=45)
            records = [run_snapshots._read_record(data, path.stem)
                       for path in run_manifest.run_directory(data).glob("*.json")]
            self.assertEqual(len(records), 5)
            self.assertEqual(sorted(row["slot"] for row in records), [0, 0, 1, 1, 2])
            self.assertEqual({row["process"]["pid"] for row in records}, {row["pid"] for row in report["processes"]})
            for row in records:
                self.assertEqual(row["capture"], "captured-before-start")
                self.assertIsNone(row["reason"])
                self.assertEqual(row["runtime"], {"minecraft": "1.21.1", "loader": "vanilla", "loaderVersion": None, "installedId": "1.21.1"})
            factory.assert_not_called()
            observer.assert_not_called()
        self.assertTrue(report["ok"], report)
        self.assertEqual((report["buildProfile"], report["buildId"], report["roomFeaturesEnabled"]), (profile, build, False))
        self.assertEqual((report["preparedLaunches"], report["captureRechecks"]), (6, 6))
        self.assertEqual((report["jvmFactoryRequests"], report["worldObserverRequests"]), (6, 0))
        self.assertEqual(report["networkDeniedAttempts"], 0)
        self.assertEqual(report["phases"][1]["observedCounts"], [2, 1, 0])
        self.assertEqual(report["phases"][2]["observedCounts"], [2, 3, 2, 1, 0])
        self.assertTrue(report["phases"][2]["savedWorldAndScreenshot"])
        self.assertFalse(report["javaLaunched"])
        self.assertFalse(report["minecraftLaunched"])
        self.assertEqual((report["jvmFactoryExecution"], report["worldObserverExecution"], report["liveSteam"]), ("NOT_RUN",) * 3)

    def test_stable_300_windows_identity_keeps_real_prepare_capture_and_reopen(self):
        self.active_product_scenario("stable")

    def test_development_keeps_real_prepare_capture_and_reopen(self):
        self.active_product_scenario("development")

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

    def test_direct_preparation_keeps_accepted_identity_after_mode_and_account_change(self):
        with tempfile.TemporaryDirectory() as tmp, OfflineRuntime(Path(tmp) / "children") as runtime:
            app = App(Path(tmp) / "data")
            entered, resume = threading.Event(), threading.Event()
            try:
                attach_frame(app)
                pid = app.store.create("Captured direct identity", "1.21.1", "vanilla")
                app.store.set_many({"mode": "direct", "memory": "1024", "nickname": "LaterLocal",
                                    "clientId": "11111111-2222-3333-8444-555555555555"})
                account = {"name": "AcceptedPlayer", "id": "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
                           "access_token": "offline-fixture-token"}
                accepted_account = dict(account)
                app.account = account
                prepare = game_runs.prepare

                def paused_prepare(*args, **kwargs):
                    entered.set()
                    if not resume.wait(5):
                        raise AssertionError("Test did not resume the accepted preparation")
                    return prepare(*args, **kwargs)

                with patch.object(game_runs, "prepare", side_effect=paused_prepare), \
                        patch.object(app.experience, "prepare_game_wardrobe", return_value={}) as wardrobe:
                    accepted = app.action("play", {"id": pid, "allowWithoutSteam": True})
                    self.assertTrue(entered.wait(5), "The accepted play did not reach preparation")
                    # These UI actions are intentionally available while a
                    # launch prepares. Neither may change its captured account.
                    app.action("settings", {"mode": "local"})
                    app.action("logout", {})
                    account.update(name="LaterAccount", id="bbbbbbbb-cccc-4ddd-8eee-ffffffffffff",
                                   access_token="later-fixture-token")
                    resume.set()
                    result = wait_job(app, accepted, runtime.deadline)

                self.assertTrue(result["ok"], result)
                self.assertEqual(skin_network.prepare_player.call_args.args[4], accepted_account["name"])
                self.assertEqual(skin_network.prepare_player.call_args.kwargs["mode"], "direct")
                self.assertEqual(wardrobe.call_args.kwargs["player_name"], accepted_account["name"])
                self.assertEqual(wardrobe.call_args.kwargs["player_id"], accepted_account["id"])
                self.assertEqual(game.launch.call_count, 1)
                self.assertEqual(game.launch.call_args.args[2], accepted_account)
                self.assertIsNot(game.launch.call_args.args[2], account)
                game.launch_local.assert_not_called()
                self.assertEqual(len(runtime.children), 1)
                self.assertEqual(runtime.denied_network, [])
            finally:
                resume.set()
                app.close(timeout=3)

    def test_prism_done_before_return_and_repeated_done_do_not_release_another_run(self):
        with tempfile.TemporaryDirectory() as tmp, OfflineRuntime(Path(tmp) / "children") as runtime:
            app = App(Path(tmp) / "data")
            try:
                frame = attach_frame(app)
                pid = app.store.create("Prism callback ordering", "1.21.1", "vanilla")
                app.store.set_many({"mode": "prism", "realName": "PrismPlayer", "memory": "1024"})
                callbacks = []

                def prism_launch(root, folder, name, version, loader, memory, status, *, on_game, on_waiting, on_done, before_start=None, on_prepared=None):
                    if on_prepared is not None:
                        on_prepared(None)  # This fixture uses Vanilla, which has no loader version.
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
