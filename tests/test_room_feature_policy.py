"""Feature eligibility must not change product identity or initialize Steam."""

from dataclasses import replace
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import main
from launcher import friends, product, room_bridge, room_transport, steam_room_provider, version


BUILD = "1234567890abcdef1234567890abcdef12345678"


class RoomFeaturePolicyTests(unittest.TestCase):
    def environment(self, identity, *, release="3.0.1", system="win32", machine="AMD64", bits=64):
        self.enterContext(patch.object(product, "_identity", identity))
        self.enterContext(patch.object(version, "VERSION", release))
        self.enterContext(patch.object(product, "sys", SimpleNamespace(
            platform=system, maxsize=2 ** (bits - 1) - 1)))
        self.enterContext(patch.object(product, "platform", SimpleNamespace(machine=lambda: machine)))

    def test_only_exact_stable_candidate_and_platform_enable_the_runtime(self):
        stable = product.make_identity("stable", BUILD)
        for release, system, machine, bits, expected in (
            ("3.0.1", "win32", "AMD64", 64, True),
            ("3.0.1", "win32", "x86_64", 64, True),
            ("2.7.14", "win32", "AMD64", 64, False),
            ("3.0.2", "win32", "AMD64", 64, False),
            ("3.0.1-rc.1", "win32", "AMD64", 64, False),
            ("3.0.1", "linux", "x86_64", 64, False),
            ("3.0.1", "darwin", "arm64", 64, False),
            ("3.0.1", "win32", "arm64", 64, False),
            ("3.0.1", "win32", "AMD64", 32, False),
        ):
            with self.subTest(release=release, system=system, machine=machine, bits=bits):
                self.environment(stable, release=release, system=system, machine=machine, bits=bits)
                self.assertIs(product.local_execution_enabled(), expected)
                self.assertIs(product.game_features_enabled(), expected)
                self.assertIs(product.room_features_enabled(), False)

    def test_source_metadata_fallback_and_environment_cannot_activate_stable(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with patch.dict(os.environ, {"BLOCKHARBOR_BUILD_PROFILE": "development",
                                     "BLOCKHARBOR_BUILD_ID": BUILD, "BLOCKHARBOR_ROOM_FEATURES": "1"}):
            self.environment(product._load_identity(root / "missing.json"))
            self.assertIs(product.room_feature_build_eligible(product._identity), False)
            self.assertIs(product.room_features_enabled(), False)
            self.assertEqual(product.profile().name, "stable")
            self.assertEqual(product.build_id(), "")

    def test_packaging_predicate_is_independent_of_the_cross_build_host(self):
        identity = product.make_identity("stable", BUILD)
        self.environment(identity, system="linux", machine="aarch64")
        self.assertIs(product.room_feature_build_eligible(identity), True)
        self.assertIs(product.room_features_enabled(), False)
        self.assertIs(product.room_feature_build_eligible(identity, version="2.7.14"), False)
        for invalid in (None, product.BuildIdentity(identity.profile, "HEAD"),
                        product.BuildIdentity(replace(identity.profile, data_directory="BlockHarbor-Dev"), BUILD)):
            self.assertIs(product.room_feature_build_eligible(invalid, version="3.0.1"), False)

    def test_development_primitives_and_identity_stay_separate(self):
        identity = product.make_identity("development", BUILD)
        self.environment(identity, release="2.7.14", system="linux", machine="aarch64")
        self.assertIs(product.local_execution_enabled(), True)
        self.assertIs(product.room_features_enabled(), False)
        self.assertEqual(product.profile().data_directory, "BlockHarbor-Dev")
        self.assertEqual(product.profile().credential_prefix, "BlockHarbor-Dev/SharedSkin/v1/")
        self.assertEqual(product.display_version("3.0.1"), "3.0.1 · Development " + BUILD[:12])

    def app(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(root), "XDG_DATA_HOME": str(root)}))
        self.enterContext(patch("launcher.aliases.ensure_skin_support"))
        self.enterContext(patch.object(steam_room_provider, "_supported", return_value=True))
        started = self.enterContext(patch.object(steam_room_provider.subprocess, "Popen",
                                               side_effect=AssertionError("State must not start a process")))
        app = main.App(root / product.profile().data_directory)
        self.addCleanup(app.close, timeout=3)
        return app, started

    def test_paused_development_never_opens_a_room_or_advertises_user_data(self):
        self.environment(product.make_identity("development", BUILD))
        self.enterContext(patch.dict(os.environ, {"BLOCKHARBOR_ROOM_FEATURES": "1"}))
        app, started = self.app()
        self.assertIsNotNone(app.execution_snapshots)
        self.assertIsNone(app.run_snapshots)
        self.assertIsNone(app.world_observations)
        self.assertIsNone(app.guest_preparations)
        self.assertIsNone(app.snapshot_copies)
        for response in (app.state(), app.job_snapshot()):
            for field in ("runSnapshots", "worldObservations", "runGuestPreparations", "friendWorlds",
                          "roomExchange", "roomJoin", "roomAppearance", "roomTcp", "roomCapabilities"):
                self.assertNotIn(field, response)
        self.assertIs(app.state()["roomFeaturesEnabled"], False)
        for action in ("roomExchangeRefresh", "roomJoinRefresh", "roomAppearanceRefresh", "roomTcpRefresh"):
            with self.subTest(action=action), self.assertRaises(ValueError):
                app.action(action, {})
        with self.assertRaises(ValueError):
            app.action("friendInviteRequest", {"peerId": "a" * 32, "token": "b" * 32})
        for action in app.sharing.ACTIONS:
            with self.subTest(action=action), self.assertRaisesRegex(ValueError, "временно отключён"):
                app.feature_action(action, {}, read=action in app.sharing.READ_ACTIONS)
        for service in (app.room_exchange, app.room_join, app.room_appearance, app.room_tcp):
            self.assertIsNone(service)
        link = room_transport.create_transport()
        self.addCleanup(link.close)
        self.assertEqual(link.capability(), room_transport.unavailable())
        self.assertFalse(link.refresh())
        with patch.object(room_bridge.e4steam, "installed", return_value=True):
            self.assertFalse(room_bridge.prepare(app.store.root, "1.21.1", "fabric"))
            self.assertFalse((app.store.root / "mods" / room_bridge.FILENAME).exists())
            self.assertFalse((app.store.root / ".blockharbor-room").exists())
        started.assert_not_called()

    def test_paused_development_keeps_local_neoforge_launch_without_world_or_join_agents(self):
        from launcher import e4steam, game, skin_network
        from tools.smoke_multilaunch import wait_job

        self.environment(product.make_identity("development", BUILD))
        app, started = self.app()
        pid = app.store.create("NeoForge", "1.21.1", "neoforge")
        app.store.set_many({"mode": "local", "nickname": "SoloPlayer", "memory": "2048"})
        def install(version, loader, cache, folder, status):
            game._atomic_json(folder / game.STAMP, {
                "id": "neoforge-21.1.267", "version": version, "loader": loader,
                "loader_version": "21.1.267", "cache": str(cache.resolve()),
            })
            return "neoforge-21.1.267"

        with patch.object(game, "install", side_effect=install), \
                patch.object(skin_network, "prepare_player"), \
                patch.object(e4steam, "installed", return_value=True), \
                patch.object(e4steam, "ensure_if_supported", return_value=["steam"]) as steam, \
                patch.object(app.experience, "prepare_game_wardrobe", return_value={}), \
                patch.object(app, "_execution_factory", return_value=lambda: None), \
                patch.object(app, "room_join_service", side_effect=AssertionError("unexpected room join")), \
                patch.object(app, "room_appearance_service", side_effect=AssertionError("unexpected room appearance")), \
                patch.object(game, "launch_local") as launch:
            launch.return_value = Mock(pid=None, poll=Mock(return_value=0))
            result = wait_job(app, app.action("play", {"id": pid}), time.monotonic() + 5)
            self.assertTrue(result["ok"], result)
            launch.assert_called_once()
            steam.assert_called_once()
            options = launch.call_args.kwargs
            self.assertIn("execution_factory", options)
            for field in ("observe_world", "on_tcp_world_prepared", "join_context", "on_join_prepared",
                          "appearance_context", "on_appearance_prepared"):
                self.assertNotIn(field, options)
        started.assert_not_called()

    def test_paused_friends_keep_independent_steam_start_and_shared_skins(self):
        self.environment(product.make_identity("development", BUILD))
        app, started = self.app()
        with patch.object(friends, "start_background") as launch:
            app.action("settings", {"steamAutoStart": True, "skinSharingEnabled": True})
            app.start_steam()
            launch.assert_called_once()
            state = app.state()
            self.assertTrue(state["steamAutoStart"])
            self.assertTrue(state["skinSharingEnabled"])
            self.assertFalse(state["roomFeaturesEnabled"])
            app.action("settings", {"steamAutoStart": False, "skinSharingEnabled": False})
            app.start_steam()
            self.assertEqual(launch.call_count, 2)
            self.assertTrue(app.state()["steamAutoStart"])
            self.assertTrue(app.state()["skinSharingEnabled"])
            app.store.set("skinSharingEnabled", "0")
            self.assertTrue(main.privacy.skin_sharing_enabled(app.store))
            ack = app.action("settings", {"settingsSession": "b" * 32, "settingsRevision": 1,
                                          "skinSharingEnabled": False})
            self.assertIs(ack["settings"]["skinSharingEnabled"], True)
            self.assertEqual(app.store.get("skinSharingEnabled"), "0")
            self.assertTrue(app.state()["skinSharingEnabled"])
        started.assert_not_called()

    def test_candidate_preserves_stable_identity_and_only_game_carrier(self):
        self.environment(product.make_identity("stable", BUILD))
        app, started = self.app()
        for _ in range(2):
            state = app.state()
            self.assertIs(state["roomFeaturesEnabled"], False)
            self.assertIs(state["gameLanEnabled"], True)
            self.assertIs(state["localExecutionEnabled"], True)
            self.assertIs(state["privacyControls"], True)
            self.assertTrue(state["steamAutoStart"])
            self.assertTrue(state["skinSharingEnabled"])
            self.assertEqual(state["buildProfile"], "stable")
            self.assertEqual(state["buildId"], BUILD)
            self.assertEqual(state["appDisplayName"], "BlockHarbor")
            self.assertIsNotNone(app.execution_snapshots)
            self.assertIsNone(app.run_snapshots)
            for field in ("runSnapshots", "worldObservations", "runGuestPreparations", "roomExchange", "roomJoin",
                          "roomAppearance", "roomTcp", "roomCapabilities"):
                self.assertNotIn(field, state)
        app.action("settings", {"steamAutoStart": False, "skinSharingEnabled": False})
        self.assertFalse(app.state()["steamAutoStart"])
        self.assertFalse(app.state()["skinSharingEnabled"])
        with patch.object(friends, "start_background") as start:
            app.start_steam()
            start.assert_not_called()
        self.assertEqual(app.store.root.name, "BlockHarbor")
        self.assertNotEqual((app.updates.managed_update or {}).get("kind"), "development")
        self.assertEqual(product.profile().credential_prefix, "BlockHarbor/SharedSkin/v1/")
        source = (main.HERE / "ui/index.html").read_bytes()
        self.assertEqual(main.launcher_html(source), source)
        started.assert_not_called()

    def test_source_stable_app_keeps_routes_unavailable_and_emits_explicit_false(self):
        self.environment(product.make_identity("stable"))
        app, started = self.app()
        state = app.state()
        self.assertIs(state["roomFeaturesEnabled"], False)
        self.assertIsNone(app.run_snapshots)
        for field in ("runSnapshots", "worldObservations", "roomExchange", "roomJoin", "roomAppearance", "roomTcp", "roomCapabilities"):
            self.assertNotIn(field, state)
        for action in ("roomExchangeRefresh", "roomJoinRefresh", "roomAppearanceRefresh", "roomTcpRefresh"):
            with self.subTest(action=action), self.assertRaises(ValueError):
                app.action(action, {})
        started.assert_not_called()


if __name__ == "__main__":
    unittest.main()
