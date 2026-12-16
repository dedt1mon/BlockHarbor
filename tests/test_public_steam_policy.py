"""The authorized author mod must not bundle the separate native experiment."""

import unittest

from launcher import product
from tools.public_steam_policy import STEAM_ROOM_RUNTIME_FILES, verify_public_runtime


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

    def test_only_complete_exact_development_room_component_is_allowed(self):
        names = ["main.py", "launcher/e4steam_catalog.json", *sorted(STEAM_ROOM_RUNTIME_FILES)]
        result = verify_public_runtime(names, profile="development")
        self.assertEqual(result["nativeHelper"], "steam-room-development-480")
        self.assertEqual(result["twoClientAcceptance"], "NOT_RUN")
        with self.assertRaises(ValueError):
            verify_public_runtime(names)
        for member in STEAM_ROOM_RUNTIME_FILES:
            with self.subTest(member=member), self.assertRaises(ValueError):
                verify_public_runtime([name for name in names if name != member], profile="development")
        for bad in (names + [names[-1]], names + ["bundled/steam-room/windows-x64/extra.dll"],
                    [name.upper() if name in STEAM_ROOM_RUNTIME_FILES else name for name in names],
                    names + ["runtime/steam_api64.dll"]):
            with self.subTest(names=bad), self.assertRaises(ValueError):
                verify_public_runtime(bad, profile="development")

    def test_stable_carrier_requires_exact_candidate_version_and_sealed_identity(self):
        names = ["main.py", *sorted(STEAM_ROOM_RUNTIME_FILES)]
        identity = product.make_identity("stable", "1" * 40)
        result = verify_public_runtime(names, identity=identity, version="3.0.1")
        self.assertEqual(result["nativeHelper"], "steam-room-stable-480")
        self.assertEqual(result["appId"], 480)
        self.assertEqual(result["twoClientAcceptance"], "NOT_RUN")
        for release in ("2.7.14", "3.0.2", "3.0.1-rc.1"):
            with self.subTest(release=release), self.assertRaises(ValueError):
                verify_public_runtime(names, identity=identity, version=release)
        for absent in (None, product.make_identity("stable")):
            with self.subTest(identity=absent), self.assertRaises(ValueError):
                verify_public_runtime(names, identity=absent, version="3.0.1")
        with self.assertRaisesRegex(ValueError, "does not match"):
            verify_public_runtime(names, profile="development", identity=identity, version="3.0.1")

    def test_stable_candidate_still_rejects_incomplete_duplicate_and_extra_sdk_members(self):
        names = ["main.py", *sorted(STEAM_ROOM_RUNTIME_FILES)]
        identity = product.make_identity("stable", "1" * 40)
        invalid = [names + [names[-1]], names + ["bundled/steam-room/windows-x64/extra.dll"],
                   names + ["runtime/steam_api64.dll"], names + ["steam/blockharbor-steam.exe"],
                   [name.upper() if name in STEAM_ROOM_RUNTIME_FILES else name for name in names]]
        invalid.extend([name for name in names if name != member] for member in STEAM_ROOM_RUNTIME_FILES)
        for value in invalid:
            with self.subTest(names=value), self.assertRaises(ValueError):
                verify_public_runtime(value, identity=identity, version="3.0.1")
