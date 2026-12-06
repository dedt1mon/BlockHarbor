"""The authorized author mod must not bundle the separate native experiment."""

import unittest

from tools.public_steam_policy import verify_public_runtime


class PublicSteamPolicyTests(unittest.TestCase):
    def test_unreleased_binaries_and_appid_files_are_rejected_at_any_depth(self):
        for name in (
            "runtime/STEAM_APPID.TXT", "runtime\\Steam_Api64.dll",
            "nested/libsteam_api.so", "nested/libsteam_api.dylib",
            "steam/blockharbor-steam-dev.exe", "steam/blockharbor-steam.exe",
            "steam/steam-build.json",
        ):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "Unreleased Steam component"):
                verify_public_runtime(["main.py", name])

    def test_source_and_offline_tests_do_not_claim_a_live_steam_pass(self):
        result = verify_public_runtime(["main.py", "launcher/e4steam.py",
                                       "launcher/e4steam_catalog.json", "launcher/room_bridge.py",
                                       "bundled/e4steam/e4steam-public-servers.jar",
                                       "bundled/bridge/blockharbor-room-status.jar",
                                       "source/BlockHarbor-development.zip"])
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["steamComponent"], "e4steam-mod")
        self.assertEqual(result["appId"], 480)
        self.assertEqual(result["nativeHelper"], "not-released")
        self.assertEqual(result["twoClientAcceptance"], "NOT_RUN")

    def test_absent_catalog_is_not_reported_as_an_installed_mod_integration(self):
        result = verify_public_runtime(["main.py"])
        self.assertEqual(result["steamComponent"], "none")
        self.assertIsNone(result["appId"])
