"""Interrupted version descriptions recover without deleting games or hiding releases."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import minecraft_launcher_lib as mc

from launcher import game, loader_catalog, preparation


class MetadataRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.version = "1.20.1"
        self.target = game._manifest_path(self.root, self.version)
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b'{"id":"1.20.1",')
        self.profile = {"id": self.version, "mainClass": "fixture.Main", "libraries": [],
                        "downloads": {"client": {"url": "https://piston-data.mojang.com/client.jar",
                                                 "sha1": "1" * 40, "size": 4}}}
        self.raw = json.dumps(self.profile).encode()
        self.digest = hashlib.sha1(self.raw).hexdigest()
        self.url = "https://piston-meta.mojang.com/v1/packages/" + self.digest + "/1.20.1.json"
        self.index = {"versions": [{"id": self.version, "type": "release", "url": self.url, "sha1": self.digest}]}
        self.messages = []
        self.enterContext(patch.object(preparation.lifecycle, "wait"))

    def receive(self, url, output, limit, notify=lambda *_: None, **kwargs):
        self.assertEqual(url, self.url)
        output.write(self.raw)
        return {}, url

    def test_corrupt_vanilla_profile_is_repaired_before_upstream_reads_existing_file(self):
        client = self.target.with_suffix(".jar")
        client.write_bytes(b"existing client is preserved")
        def vendor(version, cache, *, callback):
            self.assertEqual(json.loads(self.target.read_bytes()), self.profile)
        with (patch.object(game, "_get_json", return_value=self.index) as index,
              patch.object(preparation, "_receive", side_effect=self.receive),
              patch.object(mc.install, "install_minecraft_version", side_effect=vendor) as install):
            game._prepare_files(self.version, self.root, {}, self.messages.append)
        index.assert_called_once_with(game.MANIFEST)
        install.assert_called_once()
        self.assertEqual(self.target.read_bytes(), self.raw)
        self.assertEqual(client.read_bytes(), b"existing client is preserved")

    def test_wrong_cached_identity_and_valid_but_incomplete_json_are_repaired(self):
        for value in ([], {}, {**self.profile, "id": "1.21.1"}, {**self.profile, "libraries": None},
                      {**self.profile, "downloads": {}}, {**self.profile, "downloads": None}):
            with self.subTest(value=value):
                self.target.write_text(json.dumps(value))
                with (patch.object(game, "_get_json", return_value=self.index),
                      patch.object(preparation, "_receive", side_effect=self.receive)):
                    game._repair_game_metadata(self.root, self.version, self.messages.append)
                self.assertEqual(self.target.read_bytes(), self.raw)

    def test_incomplete_client_download_is_repaired_before_upstream_uses_it(self):
        valid_client = self.profile["downloads"]["client"]
        for client in ({}, {"url": valid_client["url"]}, {"sha1": valid_client["sha1"]},
                       {**valid_client, "sha1": "incomplete"}, {**valid_client, "size": 0}):
            with self.subTest(client=client):
                self.target.write_text(json.dumps({**self.profile, "downloads": {"client": client}}))

                def vendor(version, cache, *, callback):
                    self.assertEqual(json.loads(self.target.read_bytes()), self.profile)

                with (patch.object(game, "_get_json", return_value=self.index) as index,
                      patch.object(preparation, "_receive", side_effect=self.receive),
                      patch.object(mc.install, "install_minecraft_version", side_effect=vendor)):
                    game._prepare_files(self.version, self.root, {}, self.messages.append)
                index.assert_called_once_with(game.MANIFEST)
                self.assertEqual(self.target.read_bytes(), self.raw)

    def test_inherited_profile_repairs_its_broken_mojang_parent_without_changing_loader(self):
        installed = "fabric-loader-0.20.1-" + self.version
        path = game._manifest_path(self.root, installed)
        game._atomic_json(path, {"id": installed, "inheritsFrom": self.version,
                                "mainClass": "fixture.Loader", "libraries": []})
        before = path.read_bytes()
        with (patch.object(game, "_get_json", return_value=self.index),
              patch.object(preparation, "_receive", side_effect=self.receive)):
            game._repair_game_metadata(self.root, installed, self.messages.append)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.target.read_bytes(), self.raw)

    def test_offline_failure_keeps_existing_bytes_and_is_not_incompatibility(self):
        original = self.target.read_bytes()
        failure = preparation.DownloadError("temporary metadata outage", status_code=503)
        with (patch.object(game, "_get_json", side_effect=failure),
              self.assertRaises(preparation.DownloadError) as caught):
            game._repair_game_metadata(self.root, self.version, self.messages.append)
        self.assertIs(caught.exception, failure)
        self.assertEqual(self.target.read_bytes(), original)
        self.assertTrue(loader_catalog.availability(self.root, self.version)["loaders"][0]["supported"])

    def test_bad_remote_checksum_or_identity_does_not_replace_existing_profile(self):
        original = self.target.read_bytes()
        for mode in ("checksum", "identity"):
            with self.subTest(mode=mode):
                self.raw = json.dumps({**self.profile, "id": "1.21.1"}).encode()
                if mode == "identity":
                    self.index["versions"][0]["sha1"] = hashlib.sha1(self.raw).hexdigest()
                with (patch.object(game, "_get_json", return_value=self.index),
                      patch.object(preparation, "_receive", side_effect=self.receive),
                      self.assertRaises((preparation.DownloadError, ValueError))):
                    game._repair_game_metadata(self.root, self.version, self.messages.append)
                self.assertEqual(self.target.read_bytes(), original)
                self.assertFalse(list(self.target.parent.glob(".blockharbor-metadata-*")))

    def test_good_existing_profile_and_absent_profile_need_no_recovery_request(self):
        self.target.write_bytes(self.raw)
        with patch.object(game, "_get_json", side_effect=AssertionError("unexpected metadata")):
            game._repair_game_metadata(self.root, self.version, self.messages.append)
            game._repair_game_metadata(self.root, "1.21.1", self.messages.append)

    def test_inheritance_cycle_is_rejected_without_a_network_fallback(self):
        self.profile["inheritsFrom"] = self.version
        self.target.write_text(json.dumps(self.profile))
        with (patch.object(game, "_get_json", side_effect=AssertionError("cyclic metadata")),
              self.assertRaisesRegex(ValueError, "цикл")):
            game._repair_game_metadata(self.root, self.version, self.messages.append)

    def test_corrupt_fabric_and_quilt_profiles_are_replaced_for_the_exact_pinned_build(self):
        for loader in ("fabric", "quilt"):
            pin = loader_catalog.meta_pin(self.root, self.version, loader)
            installed = f"{loader}-loader-{pin}-{self.version}"
            path = game._manifest_path(self.root, installed)
            path.parent.mkdir(parents=True)
            profile = {"id": installed, "inheritsFrom": self.version,
                       "mainClass": "fixture.Loader", "libraries": []}
            for content in (b'{"id":', b"[]", json.dumps({**profile, "inheritsFrom": "1.21.1"}).encode()):
                with self.subTest(loader=loader, content=content):
                    path.write_bytes(content)
                    with patch.object(game, "_get_json", return_value=profile) as fetch:
                        self.assertEqual(game._meta_profile(self.root, self.version, loader, pin), (installed, pin))
                    fetch.assert_called_once_with(f"{game.META[loader]}/versions/loader/{self.version}/{pin}/profile/json")
                    self.assertEqual(json.loads(path.read_bytes()), profile)
            with patch.object(game, "_get_json", side_effect=AssertionError("verified local profile")):
                self.assertEqual(game._meta_profile(self.root, self.version, loader, pin), (installed, pin))

    def test_loader_profile_without_libraries_recovers_instead_of_repeating_keyerror(self):
        for loader in ("fabric", "quilt"):
            with self.subTest(loader=loader):
                pin = loader_catalog.meta_pin(self.root, self.version, loader)
                installed = f"{loader}-loader-{pin}-{self.version}"
                path = game._manifest_path(self.root, installed)
                incomplete = {"id": installed, "inheritsFrom": self.version, "mainClass": "fixture.Loader"}
                game._atomic_json(path, incomplete)
                profile = {**incomplete, "libraries": []}
                with patch.object(game, "_get_json", return_value=profile) as fetch:
                    self.assertEqual(game._meta_profile(self.root, self.version, loader, pin), (installed, pin))
                    game._repair_loader_files(self.root, installed, self.messages.append)
                fetch.assert_called_once_with(f"{game.META[loader]}/versions/loader/{self.version}/{pin}/profile/json")
                self.assertEqual(json.loads(path.read_bytes()), profile)

    def test_remote_profile_without_libraries_never_replaces_cached_loader(self):
        pin, loader = "0.20.1", "fabric"
        installed = f"{loader}-loader-{pin}-{self.version}"
        path = game._manifest_path(self.root, installed)
        path.parent.mkdir(parents=True)
        original = b'{"id":'
        path.write_bytes(original)
        profile = {"id": installed, "inheritsFrom": self.version, "mainClass": "fixture.Loader"}
        with (patch.object(game, "_get_json", return_value=profile),
              self.assertRaisesRegex(ValueError, "Метаданные")):
            game._meta_profile(self.root, self.version, loader, pin)
        self.assertEqual(path.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
