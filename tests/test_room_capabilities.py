import copy
import unittest
from unittest.mock import patch

from launcher import room_capabilities as matrix


def describe(version="1.21.1", loader="neoforge", pin="21.1.267", **kwargs):
    return matrix.describe({"version": version, "loader": loader, "loaderVersion": pin},
                           system="win32", machine="AMD64", **kwargs)


def route(value, name):
    return next(row for row in value["routes"] if row["id"] == name)


class RoomCapabilityTests(unittest.TestCase):
    def test_exact_recipe_is_conditional_and_never_proves_a_live_session(self):
        value = describe()
        row = route(value, "room")
        self.assertEqual(value["liveAcceptance"], "NOT_RUN")
        self.assertEqual(row["recipe"], matrix.ROOM_RECIPE)
        self.assertEqual(set(row["capabilities"]), set(matrix.FEATURES))
        for feature in matrix.FEATURES[:-1]:
            self.assertEqual(row["capabilities"][feature]["status"], "recipe")
        self.assertEqual(row["capabilities"]["voice"]["status"], "unavailable")
        self.assertFalse(any(key in str(value) for key in ("gameJoined", "canJoin", "permissionId", "steamId")))

    def test_missing_or_different_loader_pin_never_inherits_room_support(self):
        for pin in ("", "21.1.266", "21.1.267.1", "21.1.267-next", "21.1.267 "):
            with self.subTest(pin=pin):
                value = describe(pin=pin)
                row = route(value, "room")
                self.assertTrue(all(item["status"] == "unavailable" for item in row["capabilities"].values()))
                self.assertEqual(route(value, "e4steam")["capabilities"]["transport"]["status"], "catalog")
        value = matrix.describe({"version": "1.21.1", "loader": "neoforge", "loader_version": "21.1.267"},
                                system="win32", machine="x86_64")
        self.assertEqual(route(value, "room")["capabilities"]["transport"]["reason"], "loader-pin-required")

    def test_other_catalog_families_do_not_acquire_private_appearance_or_auto_join(self):
        for version, loader, expected_family in (("1.21.1", "fabric", "modern"),
                                                  ("1.20.1", "forge", "modern"),
                                                  ("1.12.2", "forge", "retro")):
            with self.subTest(version=version, loader=loader):
                value = describe(version, loader, "")
                ordinary = route(value, "e4steam")
                self.assertEqual(ordinary["family"], expected_family)
                self.assertEqual(ordinary["capabilities"]["transport"]["status"], "catalog")
                self.assertEqual(ordinary["capabilities"]["automaticJoin"]["status"], "manual")
                private = route(value, "room")["capabilities"]
                self.assertEqual(private["automaticJoin"]["status"], "unavailable")
                self.assertEqual(private["skinDisplay"]["status"], "unavailable")

    def test_fabric_read_only_status_does_not_imply_world_admission(self):
        value = describe("1.21.1", "fabric", "0.18.0")
        ordinary = route(value, "e4steam")["capabilities"]
        self.assertEqual(ordinary["worldDetection"], {"status": "component", "reason": "read-only-status"})
        self.assertEqual(ordinary["automaticJoin"]["status"], "manual")
        retro = describe("1.16.5", "fabric", "0.18.0")
        self.assertEqual(route(retro, "e4steam")["capabilities"]["worldDetection"]["status"], "unavailable")

    def test_ordinary_wardrobe_does_not_become_the_room_skin_channel(self):
        value = describe("1.21.1", "fabric", "0.18.0")
        ordinary, private = (route(value, name)["capabilities"] for name in ("e4steam", "room"))
        self.assertEqual(ordinary["skinDisplay"]["status"], "catalog")
        self.assertEqual(ordinary["liveSkinChange"]["status"], "catalog")
        self.assertEqual(ordinary["liveSkinChange"]["reason"], "quickskin-menu")
        self.assertEqual(private["skinDisplay"]["status"], "unavailable")
        self.assertEqual(private["liveSkinChange"]["status"], "unavailable")

    def test_tcp_component_is_explicit_finite_manual_and_separate(self):
        pending = route(describe("1.21.1", "vanilla", ""), "tcp")["capabilities"]
        self.assertEqual(pending["transport"]["reason"], "tcp-component-pending")
        value = describe("1.21.1", "vanilla", "", tcp_component=True)
        tcp = route(value, "tcp")["capabilities"]
        self.assertEqual(tcp["transport"]["status"], "component")
        self.assertEqual(tcp["worldDetection"]["status"], "manual")
        self.assertEqual(tcp["automaticJoin"]["status"], "manual")
        self.assertEqual(tcp["skinDisplay"]["reason"], "no-private-appearance")
        self.assertEqual(tcp["liveSkinChange"]["status"], "unavailable")
        self.assertEqual(tcp["voice"]["reason"], "tcp-no-udp")
        self.assertEqual(value["liveAcceptance"], "NOT_RUN")
        self.assertEqual(route(value, "room")["capabilities"]["transport"]["status"], "unavailable")
        for version, loader, pin in (("1.21.2", "vanilla", ""), ("1.21.1", "fabric", ""),
                                    ("1.21.1", "vanilla", "21.1.267")):
            with self.subTest(version=version, loader=loader, pin=pin):
                tcp = route(describe(version, loader, pin, tcp_component=True), "tcp")["capabilities"]
                self.assertTrue(all(item["status"] == "unavailable" for item in tcp.values()))
        self.assertEqual(route(describe("1.21.1", "vanilla", "", tcp_component=1), "tcp")
                         ["capabilities"]["transport"]["status"], "unavailable")

    def test_unknown_versions_and_loaders_do_not_inherit_a_nearby_recipe(self):
        for version, loader in (("1.21.1-next", "neoforge"), ("1.21.1", "NeoForge"),
                                ("1.21.1", "bedrock"), ("26.3.99", "forge")):
            with self.subTest(version=version, loader=loader):
                value = describe(version, loader)
                for row in value["routes"]:
                    self.assertTrue(all(item["status"] == "unavailable" for item in row["capabilities"].values()))

    def test_platform_is_not_inferred_from_the_minecraft_recipe(self):
        profile = {"version": "1.21.1", "loader": "neoforge", "loaderVersion": "21.1.267"}
        for system, machine in (("linux", "x86_64"), ("darwin", "arm64"), ("win32", "arm64"), ("win32", "x86")):
            with self.subTest(system=system, machine=machine):
                value = matrix.describe(profile, system=system, machine=machine, tcp_component=True)
                self.assertEqual(value["platform"], "unsupported")
                for row in value["routes"]:
                    self.assertTrue(all(item == {"status": "unavailable", "reason": "platform-unavailable"}
                                        for item in row["capabilities"].values()))

    def test_results_are_independent_of_input_and_cached_output_mutation(self):
        profile = {"version": "1.21.1", "loader": "neoforge", "loaderVersion": "21.1.267"}
        before = copy.deepcopy(profile)
        value = matrix.describe(profile, system="win32", machine="amd64")
        value["selection"]["loaderVersion"] = "changed"
        value["routes"][0]["capabilities"].clear()
        self.assertEqual(profile, before)
        fresh = matrix.describe(profile, system="win32", machine="amd64")
        self.assertEqual(fresh["selection"], before)
        self.assertEqual(set(fresh["routes"][0]["capabilities"]), set(matrix.FEATURES))

    def test_malformed_profile_is_bounded_and_never_coerced(self):
        class NoString:
            def __str__(self):
                raise AssertionError("Foreign profile object was coerced")
        for profile in (None, [], NoString(), {"version": NoString(), "loader": "<img>", "loaderVersion": "x" * 5000}):
            with self.subTest(profile_type=type(profile)):
                value = matrix.describe(profile, system="win32", machine="amd64")
                self.assertEqual(value["selection"], {"version": "", "loader": "", "loaderVersion": ""})
                self.assertLess(len(str(value)), 4000)

    def test_state_description_does_not_scan_files_start_processes_or_download(self):
        # Even a cold advisory cache uses only already imported metadata.
        matrix._describe.cache_clear()
        with patch("pathlib.Path.open", side_effect=AssertionError("file read")), \
                patch("pathlib.Path.stat", side_effect=AssertionError("file scan")), \
                patch("subprocess.Popen", side_effect=AssertionError("process start")), \
                patch.object(matrix.e4steam, "ensure", side_effect=AssertionError("download")), \
                patch.object(matrix.room_bridge, "installed", side_effect=AssertionError("runtime inspection")):
            self.assertEqual(describe()["platform"], "windows-x64")
            self.assertEqual(describe("1.21.1", "vanilla", "", tcp_component=True)["liveAcceptance"], "NOT_RUN")


if __name__ == "__main__":
    unittest.main()
