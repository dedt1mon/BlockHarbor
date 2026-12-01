"""A missing published installer is different from a network or dependency outage."""

import copy
import io
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import minecraft_launcher_lib as mc

from launcher import forge_install, game, loader_catalog, preparation


class MissingForgeArtifactsTests(unittest.TestCase):
    def setUp(self):
        self.cache = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.version = "1.20.1"
        self.first = "1.20.1-47.4.28"
        self.second = "1.20.1-47.4.27"
        self.url = forge_install.ORIGIN + self.first + "/forge-" + self.first + "-installer.jar"
        self.snapshot = loader_catalog._read_snapshot(self.cache)
        forge = self.snapshot["providers"]["forge"]
        forge.update(fetchedAt=datetime.now(timezone.utc).isoformat(), versions=[self.version],
                     releases={self.version: [self.first, self.second]}, preferred={self.version: self.first})
        loader_catalog._write_snapshot(self.cache, self.snapshot)
        self.provider = mc.mod_loader.get_mod_loader("forge")
        self.messages = []

    def install(self, *, pinned=False):
        return game._install_forge(self.provider, self.version, self.first, self.cache, "java", {}, {},
                                   self.messages.append, pinned=pinned)

    def availability(self):
        return next(row for row in loader_catalog.availability(self.cache, self.version)["loaders"] if row["id"] == "forge")

    def test_new_build_skips_exact_missing_installer_and_uses_same_minecraft_version(self):
        for status in (404, 410):
            with self.subTest(status=status):
                loader_catalog._write_snapshot(self.cache, self.snapshot)
                failure = preparation.DownloadError("missing", url=self.url, status_code=status)
                with patch.object(self.provider._base, "install", side_effect=[failure, None]) as install:
                    installed, pin = self.install()
                self.assertEqual(pin, "47.4.27")
                self.assertEqual(installed, "1.20.1-forge-47.4.27")
                self.assertEqual([call.args[0] for call in install.call_args_list], [self.version, self.version])
                self.assertEqual([call.kwargs["loader_version"] for call in install.call_args_list], ["47.4.28", "47.4.27"])
                self.assertEqual(loader_catalog.forge_coordinate(self.cache, self.version), self.second)
                self.assertTrue(self.availability()["supported"])

    def test_pinned_import_never_changes_its_loader_to_satisfy_a_missing_artifact(self):
        marker = self.cache / "import" / game.STAMP
        game._atomic_json(marker, {"version": self.version, "loader": "forge", "loader_version": "47.4.28"})
        before = marker.read_bytes()
        failure = preparation.DownloadError("missing", url=self.url, status_code=404)
        with (patch.object(self.provider._base, "install", side_effect=failure) as install,
              self.assertRaisesRegex(ValueError, "47.4.28")):
            self.install(pinned=True)
        self.assertEqual(install.call_count, 1)
        self.assertEqual(marker.read_bytes(), before)

    def test_timeouts_503_and_missing_other_inputs_do_not_hide_a_supported_release(self):
        for status, url in ((None, self.url), (503, self.url), (403, self.url),
                            (404, self.url + ".sha1"), (404, "https://libraries.minecraft.net/missing.jar")):
            with self.subTest(status=status, url=url):
                before = (self.cache / loader_catalog._CACHE_NAME).read_bytes()
                failure = preparation.DownloadError("temporary failure", url=url, status_code=status)
                with (patch.object(self.provider._base, "install", side_effect=failure) as install,
                      self.assertRaises(preparation.DownloadError) as caught):
                    self.install()
                self.assertIs(caught.exception, failure)
                self.assertEqual(install.call_count, 1)
                self.assertEqual((self.cache / loader_catalog._CACHE_NAME).read_bytes(), before)
                self.assertTrue(self.availability()["supported"])

    def test_all_definitively_missing_builds_have_specific_unavailability_and_refresh_clears_it(self):
        for coordinate in (self.first, self.second):
            loader_catalog.remember_missing_forge(self.cache, coordinate, 404)
        self.assertFalse(self.availability()["supported"])
        self.assertIn("не найдены на сервере", self.availability()["message"])
        with patch.object(loader_catalog, "_fetch_provider", side_effect=lambda name: copy.deepcopy(self.snapshot["providers"][name])):
            result = loader_catalog.availability(self.cache, self.version, refresh=True)
        self.assertTrue(next(row for row in result["loaders"] if row["id"] == "forge")["supported"])

    def test_negative_artifact_knowledge_expires_and_nonpermanent_status_is_never_recorded(self):
        path = self.cache / loader_catalog._CACHE_NAME
        before = path.read_bytes()
        loader_catalog.remember_missing_forge(self.cache, self.first, 503)
        self.assertEqual(path.read_bytes(), before)
        loader_catalog.remember_missing_forge(self.cache, self.first, 404)
        later = loader_catalog.time.time() + loader_catalog._TTL + 1
        with patch.object(loader_catalog.time, "time", return_value=later):
            self.assertEqual(loader_catalog.forge_coordinate(self.cache, self.version), self.first)

    def test_damaged_saved_release_mapping_falls_back_to_bundled_compatible_pins(self):
        snapshot = copy.deepcopy(self.snapshot)
        for broken in ("invalid", {self.version: "not-a-list"}, {self.version: ["1.21.1-52.1.20"]}):
            with self.subTest(broken=broken):
                snapshot["providers"]["forge"]["releases"] = broken
                loader_catalog._write_snapshot(self.cache, snapshot)
                with patch.object(loader_catalog, "_fetch_provider", side_effect=AssertionError("broken cache network")):
                    self.assertEqual(loader_catalog.forge_coordinate(self.cache, self.version), self.first)

    def test_missing_sidecar_only_marks_installer_missing_after_exact_head_confirmation(self):
        for status in (200, 404, 503):
            with self.subTest(status=status):
                sidecar = HTTPError(self.url + ".sha1", 404, "sidecar absent", {}, None)
                response = io.BytesIO() if status == 200 else HTTPError(self.url, status, "artifact probe", {}, None)
                with (patch.object(preparation, "_receive", side_effect=sidecar),
                      patch.object(preparation, "urlopen", **({"return_value": response} if status == 200 else {"side_effect": response})) as head,
                      self.assertRaises(preparation.DownloadError) as caught):
                    preparation._forge_checksum(self.url, deadline=preparation.time.monotonic() + 10)
                self.assertEqual(head.call_args.args[0].method, "HEAD")
                self.assertEqual(caught.exception.url, self.url if status == 404 else self.url + ".sha1")


if __name__ == "__main__":
    unittest.main()
