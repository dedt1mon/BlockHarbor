"""Published bytes must not silently revive the development Steam path."""

import unittest

from tools.public_steam_policy import verify_public_runtime


class PublicSteamPolicyTests(unittest.TestCase):
    def test_unreleased_binaries_and_appid_files_are_rejected_at_any_depth(self):
        for name in (
            "bundled/e4steam/component.jar", "mods/custom-e4steam.jar",
            "runtime/STEAM_APPID.TXT", "runtime\\Steam_Api64.dll",
            "nested/libsteam_api.so", "nested/libsteam_api.dylib",
            "steam/blockharbor-steam-dev.exe", "steam/blockharbor-steam.exe",
            "steam/steam-build.json",
            "launcher/e4steam.py", "launcher/e4steam_catalog.json", "launcher/room_bridge.py",
            "bundled/bridge/blockharbor-room-status.jar",
        ):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "Unreleased Steam component"):
                verify_public_runtime(["main.py", name])

    def test_source_and_offline_tests_do_not_claim_a_live_steam_pass(self):
        result = verify_public_runtime(["main.py", "launcher/steam_bridge.py",
                                       "source/BlockHarbor-development.zip"])
        self.assertEqual(result["status"], "PASS")
        self.assertIsNone(result["appId"])
        self.assertEqual(result["twoClientAcceptance"], "NOT_RUN")
