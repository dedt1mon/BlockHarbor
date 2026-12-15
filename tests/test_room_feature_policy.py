"""Feature eligibility must not change product identity or initialize Steam."""

from dataclasses import replace
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import main
from launcher import product, steam_room_provider, version


BUILD = "1234567890abcdef1234567890abcdef12345678"


class RoomFeaturePolicyTests(unittest.TestCase):
    def environment(self, identity, *, release="3.0.0", system="win32", machine="AMD64", bits=64):
        self.enterContext(patch.object(product, "_identity", identity))
        self.enterContext(patch.object(version, "VERSION", release))
        self.enterContext(patch.object(product, "sys", SimpleNamespace(
            platform=system, maxsize=2 ** (bits - 1) - 1)))
        self.enterContext(patch.object(product, "platform", SimpleNamespace(machine=lambda: machine)))

    def test_only_exact_stable_candidate_and_platform_enable_the_runtime(self):
        stable = product.make_identity("stable", BUILD)
        for release, system, machine, bits, expected in (
            ("3.0.0", "win32", "AMD64", 64, True),
            ("3.0.0", "win32", "x86_64", 64, True),
            ("2.7.14", "win32", "AMD64", 64, False),
            ("3.0.1", "win32", "AMD64", 64, False),
            ("3.0.0-rc.1", "win32", "AMD64", 64, False),
            ("3.0.0", "linux", "x86_64", 64, False),
            ("3.0.0", "darwin", "arm64", 64, False),
            ("3.0.0", "win32", "arm64", 64, False),
            ("3.0.0", "win32", "AMD64", 32, False),
        ):
            with self.subTest(release=release, system=system, machine=machine, bits=bits):
                self.environment(stable, release=release, system=system, machine=machine, bits=bits)
                self.assertIs(product.room_features_enabled(), expected)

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
            self.assertIs(product.room_feature_build_eligible(invalid, version="3.0.0"), False)

    def test_development_primitives_and_identity_stay_separate(self):
        identity = product.make_identity("development", BUILD)
        self.environment(identity, release="2.7.14", system="linux", machine="aarch64")
        self.assertIs(product.room_features_enabled(), True)
        self.assertEqual(product.profile().data_directory, "BlockHarbor-Dev")
        self.assertEqual(product.profile().credential_prefix, "BlockHarbor-Dev/SharedSkin/v1/")
        self.assertEqual(product.display_version("3.0.0"), "3.0.0 · Development " + BUILD[:12])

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

    def test_candidate_app_exposes_real_services_and_idle_carrier_without_changing_stable_identity(self):
        self.environment(product.make_identity("stable", BUILD))
        app, started = self.app()
        for _ in range(2):
            state = app.state()
            self.assertIs(state["roomFeaturesEnabled"], True)
            self.assertEqual(state["buildProfile"], "stable")
            self.assertEqual(state["buildId"], BUILD)
            self.assertEqual(state["appDisplayName"], "BlockHarbor")
            self.assertEqual(state["runSnapshots"]["phase"], "M1a")
            self.assertEqual(state["roomExchange"]["capability"], {
                "available": False, "provider": "steam-native-480", "reason": "not-started", "liveSteam": "NOT_RUN"})
            self.assertEqual(state["roomExchange"]["rooms"], [])
            self.assertEqual(state["roomExchange"]["peers"], [])
            for field in ("worldObservations", "runGuestPreparations", "roomJoin", "roomAppearance", "roomTcp", "roomCapabilities"):
                self.assertIn(field, state)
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
