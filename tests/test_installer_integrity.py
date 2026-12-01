"""Official Forge artifacts must be complete and match the selected client."""

import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from launcher import forge_install, preparation


def installer(version="1.20.1", *, legacy=False):
    output = io.BytesIO()
    profile = {"id": version + "-forge-fixture", "inheritsFrom": version,
               "mainClass": "fixture.Forge", "libraries": []}
    data = {"minecraft": version}
    if legacy:
        data = {"install": {"minecraft": version, "filePath": "universal.jar"}, "versionInfo": profile}
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("install_profile.json", json.dumps(data))
        if legacy:
            archive.writestr("universal.jar", b"embedded library")
        else:
            archive.writestr("version.json", json.dumps(profile))
        archive.writestr("fixture.class", b"must pass crc verification")
    return output.getvalue()


class ForgeInstallerIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cache = self.root / "game-cache"
        self.target = self.root / "vendor/installer.jar"
        self.url = forge_install.ORIGIN + "1.20.1-47.4.28/forge-1.20.1-47.4.28-installer.jar"
        self.payload = installer()
        self.digest = hashlib.sha1(self.payload).hexdigest()
        self.calls = []
        self.enterContext(patch.object(preparation.lifecycle, "wait"))

    def receive(self, url, output, limit, notify=lambda *_: None, *, deadline=None):
        self.calls.append(url)
        output.write(self.digest.encode() if url.endswith(".sha1") else self.payload)
        return {}, url

    def downloader(self):
        return preparation.Download(preparation.Progress(lambda _: None), cache=self.cache)

    def test_original_sidecar_authorizes_installer_and_verified_cache_survives_retry_offline(self):
        with patch.object(preparation, "_receive", side_effect=self.receive):
            self.assertTrue(self.downloader()(self.url, self.target))
        self.assertEqual(self.calls, [self.url + ".sha1", self.url])
        self.target.unlink()
        with patch.object(preparation, "_receive", side_effect=AssertionError("offline retry")):
            self.assertTrue(self.downloader()(self.url, self.target))
            self.assertFalse(self.downloader()(self.url, self.target))
        self.assertEqual(self.target.read_bytes(), self.payload)

    def test_corrupt_cache_and_foreign_valid_zip_are_replaced_with_official_bytes(self):
        with patch.object(preparation, "_receive", side_effect=self.receive):
            self.downloader()(self.url, self.target)
        cached = next(self.cache.rglob("installer.jar"))
        cached.write_bytes(installer("1.21.1"))
        self.target.write_bytes(installer("1.16.5"))
        self.calls.clear()
        with patch.object(preparation, "_receive", side_effect=self.receive):
            self.downloader()(self.url, self.target)
        self.assertEqual(self.calls, [self.url])
        self.assertEqual(cached.read_bytes(), self.payload)
        self.assertEqual(self.target.read_bytes(), self.payload)

    def test_missing_or_timed_out_sidecar_does_not_publish_unverified_installer(self):
        for status in (404, 503, None):
            with self.subTest(status=status):
                failure = preparation.DownloadError("unavailable checksum", url=self.url + ".sha1", status_code=status)
                with (patch.object(preparation, "_forge_checksum", side_effect=failure),
                      patch.object(preparation, "_receive", side_effect=AssertionError("unverified bytes")),
                      self.assertRaises(preparation.DownloadError) as caught):
                    self.downloader()(self.url, self.target)
                self.assertIs(caught.exception, failure)
                self.assertFalse(self.target.exists())
                self.assertFalse(list(self.cache.rglob("installer.jar")))
                self.assertFalse(list(self.cache.rglob("source.json")))

    def test_wrong_minecraft_and_zip_crc_damage_never_become_successful_cache_entries(self):
        broken_crc = installer().replace(b"must pass crc verification", b"must fail crc verification")
        for content in (installer("1.21.1"), broken_crc):
            with self.subTest(content=hashlib.sha1(content).hexdigest()):
                self.payload, self.digest = content, hashlib.sha1(content).hexdigest()
                with (patch.object(preparation, "_receive", side_effect=self.receive),
                      self.assertRaises(preparation.DownloadError)):
                    self.downloader()(self.url, self.target)
                self.assertFalse(self.target.exists())
                self.assertFalse(list(self.cache.rglob("installer.jar")))
                self.assertFalse(list(self.cache.rglob("source.json")))

    def test_checksum_mismatch_is_retried_without_replacing_existing_target(self):
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b"previous target")
        self.digest = "0" * 40
        with (patch.object(preparation, "_receive", side_effect=self.receive),
              self.assertRaises(preparation.DownloadError)):
            self.downloader()(self.url, self.target)
        self.assertEqual(self.calls.count(self.url), preparation.ATTEMPTS)
        self.assertEqual(self.target.read_bytes(), b"previous target")

    def test_legacy_versioninfo_and_embedded_library_are_validated(self):
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(installer("1.5.2", legacy=True))
        forge_install.validate(self.target, forge_install.ORIGIN + "1.5.2-7.8.1.738/forge-1.5.2-7.8.1.738-installer.jar")
        self.target.write_bytes(installer("1.5.2"))
        with self.assertRaisesRegex(ValueError, "1.20.1"):
            forge_install.validate(self.target, self.url)

    def test_only_exact_official_installer_coordinates_enter_forge_path(self):
        self.assertEqual(forge_install.coordinate(self.url), "1.20.1-47.4.28")
        for url in (
            self.url.replace("https://", "http://"),
            self.url.replace("maven.minecraftforge.net", "maven.minecraftforge.net.example.org"),
            self.url + "?mirror=1", self.url.replace("-installer.jar", "-universal.jar"),
            self.url.replace("forge-1.20.1-47.4.28", "forge-1.21.1-52.0.0"),
        ):
            self.assertIsNone(forge_install.coordinate(url))


if __name__ == "__main__":
    unittest.main()
