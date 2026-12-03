"""Source loader tags never grant file compatibility or runtime support."""

import concurrent.futures
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from launcher import catalog_filters, catalog_loaders, catalog_search, lifecycle, modrinth


class CatalogLoaderTests(unittest.TestCase):
    def setUp(self):
        catalog_loaders._CACHE.clear()
        self.addCleanup(catalog_loaders._CACHE.clear)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.profile = {"version": "1.21.1", "loader": "fabric"}
        self.cf_enabled = self.enterContext(patch.object(catalog_loaders, "_curseforge_configured", return_value=False))
        self.support = self.enterContext(patch.object(catalog_loaders.loader_catalog, "availability", return_value={
            "loaders": [{"id": "fabric", "supported": True, "message": "Доступен.", "stale": False},
                        {"id": "forge", "supported": None, "message": "Не подтверждено.", "stale": True}]}))
        self.get = self.enterContext(patch.object(modrinth, "_get", return_value=[
            {"name": "fabric", "supported_project_types": ["mod", "modpack"]},
            {"name": "forge", "supported_project_types": ["mod"]},
            {"name": "babric", "supported_project_types": ["mod"]},
            {"name": "paper", "supported_project_types": ["plugin"]}]))

    def describe(self):
        return catalog_loaders.describe(self.root, self.profile, "mods")

    def test_source_tags_are_independent_of_supported_installers_and_game(self):
        result = self.describe()
        choices = {row["id"]: row for row in result["loaderGroup"]["options"]}
        self.assertEqual(set(choices), {"fabric", "forge", "babric"})
        self.assertTrue(choices["fabric"]["installSupported"])
        self.assertTrue(choices["fabric"]["selectedBuild"])
        self.assertIsNone(choices["forge"]["installSupported"])
        self.assertTrue(choices["babric"]["catalogAvailable"])
        self.assertFalse(choices["babric"]["installSupported"])
        self.assertEqual(choices["babric"]["sourceNames"], ["Modrinth"])
        self.get.assert_called_once_with("/tag/loader")
        self.support.assert_called_once_with(self.root, "1.21.1")
        self.assertIn("Minecraft 1.21.1", result["loaderGroup"]["description"])
        self.assertEqual(result["loaderSources"][1]["status"], "not-configured")

    def test_other_categories_do_not_fetch_loader_tags_or_scan_local_state(self):
        for kind in ("resourcepacks", "shaderpacks"):
            self.assertEqual(catalog_loaders.describe(self.root, self.profile, kind), {})
        self.support.assert_not_called()
        self.get.assert_not_called()
        self.cf_enabled.assert_not_called()

    def test_provider_metadata_is_reused_between_profiles_but_support_is_game_specific(self):
        self.describe()
        profile = {"version": "1.12.2", "loader": "forge"}
        self.support.return_value = {"loaders": [{"id": "forge", "supported": True, "message": "Доступен.", "stale": False}]}
        result = catalog_loaders.describe(self.root, profile, "mods")
        self.assertEqual(result["loaderGroup"]["options"][0]["id"], "forge")
        self.assertTrue(result["loaderGroup"]["options"][0]["installSupported"])
        self.assertEqual(self.get.call_count, 1)
        self.assertEqual(self.support.call_count, 2)

    def test_unconfigured_curseforge_never_attempts_network(self):
        with patch.object(catalog_loaders, "_curseforge_loaders", side_effect=AssertionError("No key")):
            self.describe()
            self.describe()
        self.assertEqual(self.get.call_count, 1)

    def test_failure_is_negatively_cached_and_does_not_invent_loader_tags(self):
        self.get.side_effect = modrinth.CatalogError("offline")
        for _ in range(3):
            result = self.describe()
            self.assertEqual(result["loaderGroup"]["options"], [])
            self.assertEqual(result["loaderSources"][0]["status"], "unavailable")
        self.assertEqual(self.get.call_count, 1)

    def test_expired_success_is_marked_stale_on_failure_then_retried_later(self):
        clock = [10]
        with patch.object(catalog_loaders.time, "monotonic", side_effect=lambda: clock[0]):
            self.describe()
            clock[0] += catalog_loaders._TTL + 1
            self.get.side_effect = modrinth.CatalogError("offline")
            result = self.describe()
            self.assertTrue(all(option["sourceStale"] for option in result["loaderGroup"]["options"]))
            self.assertEqual(result["loaderSources"][0]["status"], "unavailable")
            self.describe()
            self.assertEqual(self.get.call_count, 2)
            clock[0] += catalog_loaders._FAILURE_TTL + 1
            self.describe()
            self.assertEqual(self.get.call_count, 3)

    def test_cancelled_metadata_is_not_converted_to_empty_success(self):
        self.get.side_effect = lifecycle.OperationCancelled("closed")
        with self.assertRaises(lifecycle.OperationCancelled):
            self.describe()
        self.assertEqual(len(catalog_loaders._CACHE), 0)

    def test_invalid_and_non_mod_source_tags_are_not_exposed(self):
        self.get.return_value += [
            {"name": "x OR true", "supported_project_types": ["mod"]},
            {"name": "a\n", "supported_project_types": ["mod"]},
            {"name": "b", "supported_project_types": "mod"},
            {"name": "../escape", "supported_project_types": ["mod"]},
            None,
        ]
        self.assertEqual(len(self.describe()["loaderGroup"]["options"]), 3)

    def test_curseforge_api_version_filter_and_enum_do_not_grant_support(self):
        api = SimpleNamespace(get=Mock(return_value={"data": [
            {"gameVersion": "1.21.1", "type": 4, "name": "fabric-1"},
            {"gameVersion": "1.21.1", "type": 6, "name": "neoforge-1"},
            {"gameVersion": "1.21.1", "type": 0, "name": "any"},
            {"gameVersion": "1.21.1", "type": 9, "name": "future-loader"},
            {"gameVersion": "1.12.2", "type": 3, "name": "wrong-game"},
        ]}))
        import launcher
        with patch.object(launcher, "curseforge", api, create=True):
            names = catalog_loaders._curseforge_loaders("1.21.1")
        api.get.assert_called_once_with("/minecraft/modloader", version="1.21.1", includeAll="true")
        self.assertEqual(names, ["curseforge-type-9", "fabric", "neoforge"])
        self.cf_enabled.return_value = True
        with patch.object(catalog_loaders, "_curseforge_loaders", return_value=names):
            rows = {r["id"]: r for r in self.describe()["loaderGroup"]["options"]}
        self.assertEqual(rows["fabric"]["sourceNames"], ["Modrinth", "CurseForge"])
        self.assertFalse(rows["curseforge-type-9"]["installSupported"])

    def test_concurrent_opening_coalesces_requests_and_returns_independent_values(self):
        ready = threading.Event()
        fetch = Mock(side_effect=lambda: (ready.wait(2), ["fabric"])[1])
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            jobs = [pool.submit(catalog_loaders._cached, ("test", ""), fetch) for _ in range(4)]
            ready.set()
            results = [job.result() for job in jobs]
        self.assertEqual(fetch.call_count, 1)
        results[0]["loaders"].append("injected")
        self.assertEqual(results[1]["loaders"], ["fabric"])
        self.assertEqual(catalog_loaders._cached(("test", ""), fetch)["loaders"], ["fabric"])


class LoaderFilterSafetyTests(unittest.TestCase):
    def setUp(self):
        catalog_search._confirmed.cache_clear()
        self.addCleanup(catalog_search._confirmed.cache_clear)
        self.profile = {"version": "1.21.1", "loader": "fabric"}

    def test_loader_facets_narrow_and_do_not_replace_profile_loader(self):
        with patch.object(modrinth, "_get", return_value={"hits": [], "total_hits": 0}) as get:
            modrinth.search(self.profile, "mods", "", 0, {"loader": ["forge", "babric"]})
        import json
        facets = json.loads(get.call_args.kwargs["facets"])
        self.assertIn(["categories:fabric"], facets)
        self.assertIn(["categories:babric", "categories:forge"], facets)

    def test_selected_loader_requires_metadata_on_the_same_confirmed_release(self):
        rows = [SimpleNamespace(version="FabricFile", channel="release", loaders=("fabric",))]
        with patch.object(modrinth, "search", return_value={"hits": [{"id": "Good", "title": "Good"}], "total": 1}), \
                patch.object(modrinth, "_releases", return_value=rows):
            self.assertEqual(catalog_search.search(self.profile, "mods", "", 0, {"loader": ["forge"]})["hits"], [])
            self.assertEqual(catalog_search.search(self.profile, "mods", "", 0, {"loader": ["unknown"]})["hits"], [])
            self.assertEqual(len(catalog_search.search(self.profile, "mods", "", 0, {"loader": ["fabric"]})["hits"]), 1)

    def test_bad_loader_selection_is_rejected_before_network(self):
        with patch.object(modrinth, "_get") as get:
            for value in ("forge", ["x OR y"], ["../escape"], ["fabric", "fabric"], [False], ["x" * 65], ["fabric"] * 17):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    modrinth.search(self.profile, "mods", "", 0, {"loader": value})
            with self.assertRaises(ValueError):
                modrinth.search(self.profile, "resourcepacks", "", 0, {"loader": []})
        get.assert_not_called()


if __name__ == "__main__":
    unittest.main()
