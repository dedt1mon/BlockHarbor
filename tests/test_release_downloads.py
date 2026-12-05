"""The cleaner release list must preserve update discovery and verified bytes."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import prepare_release_downloads as downloads
import release_update_manifest
from launcher import updates


class ReleaseDownloadsTests(unittest.TestCase):
    VERSION = "2.7.4"
    SHA = "a" * 40

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.names = downloads.public_names(self.VERSION)
        self.platform = [f"BlockHarbor-{self.VERSION}-linux-x86_64-test.flatpak",
                         f"BlockHarbor-{self.VERSION}-platform-testing-README.txt",
                         f"BlockHarbor-{self.VERSION}-platform-evidence.zip",
                         f"BlockHarbor-{self.VERSION}-platform-SHA256SUMS.txt"]
        self.payload = b"verified Windows installer\x00\xff" * 19
        self.linux = b"verified Linux Flatpak\x00\xff" * 23
        (self.directory / self.names[0]).write_bytes(self.payload)
        (self.directory / "BlockHarbor.exe").write_bytes(b"verified portable\x00\xff")
        self.metadata = release_update_manifest.manifest(
            self.VERSION, installer=self.directory / self.names[0])
        self.write_json("BlockHarbor-update.json", self.metadata)
        self.write_json("BlockHarbor-signatures.json", {"mode": "none"})
        (self.directory / self.platform[0]).write_bytes(self.linux)
        (self.directory / self.platform[1]).write_text("Internal CI diagnostics", encoding="utf-8")
        self.provenance = {"schema": 1, "kind": "platform-release-evidence",
                           "repository": downloads.REPOSITORY, "version": self.VERSION,
                           "sourceCommit": self.SHA, "collectedAssets": self.platform,
                           "linuxPublicUpdateChannel": False, "macosPublicInstaller": False}
        self.write_evidence()
        self.write_json("platform-release-assets.json", self.platform)
        self.write_windows_sums()

    def write_json(self, name, value):
        (self.directory / name).write_text(json.dumps(value), encoding="utf-8")

    def write_sums(self, name, files):
        text = "".join(downloads.digest(self.directory / item) + "  " + item + "\n" for item in files)
        (self.directory / name).write_text(text, encoding="ascii")

    def write_windows_sums(self):
        self.write_sums("SHA256SUMS.txt", [self.names[0], *self.names[2:5]])

    def write_evidence(self):
        with zipfile.ZipFile(self.directory / self.platform[2], "w") as evidence:
            evidence.writestr("platform-provenance.json", json.dumps(self.provenance))
        self.write_sums(self.platform[3], self.platform[:3])

    def prepare(self):
        return downloads.prepare(self.directory, self.VERSION, self.SHA)

    def assert_not_publishable(self):
        self.assertFalse((self.directory / downloads.PUBLIC_MANIFEST).exists())
        self.assertFalse((self.directory / self.names[1]).exists())

    def test_public_list_is_small_and_installer_names_sort_windows_then_linux(self):
        original = {name: (self.directory / name).read_bytes()
                    for name in [self.names[0], *self.names[2:5], *self.platform]}
        names = self.prepare()
        self.assertEqual(len(names), 6)
        self.assertEqual(sorted(names)[:2], self.names[:2])
        self.assertEqual(sorted(names, key=str.casefold)[:2], self.names[:2])
        self.assertEqual(json.loads((self.directory / downloads.PUBLIC_MANIFEST).read_text()), names)
        self.assertEqual((self.directory / names[1]).read_bytes(), self.linux)
        self.assertTrue(set(names).isdisjoint(self.platform))
        for name, data in original.items():
            self.assertEqual((self.directory / name).read_bytes(), data, name)

    def test_shared_checksums_cover_all_five_public_payloads(self):
        self.prepare()
        sums = downloads.verify_sums(self.directory, "SHA256SUMS.txt", self.names[:-1])
        self.assertEqual(sums[self.names[1]], hashlib.sha256(self.linux).hexdigest())
        self.assertEqual(sums[self.names[0]], hashlib.sha256(self.payload).hexdigest())

    def test_existing_update_protocol_selects_windows_with_and_without_github_digest(self):
        self.prepare()
        assets = []
        for name in self.names:
            path = self.directory / name
            assets.append({"name": name, "size": path.stat().st_size, "state": "uploaded",
                           "digest": "sha256:" + downloads.digest(path),
                           "browser_download_url": updates.WEB + f"/releases/download/v{self.VERSION}/" + name})
        release = {"tag_name": "v" + self.VERSION, "draft": False, "prerelease": False,
                   "assets": list(reversed(assets))}
        sums = (self.directory / "SHA256SUMS.txt").read_bytes()
        with patch.object(updates, "_read_json", return_value=self.metadata), \
                patch.object(updates, "_read_bytes", return_value=sums):
            for github_digest in (True, False):
                with self.subTest(github_digest=github_digest):
                    if not github_digest:
                        for asset in assets:
                            asset.pop("digest")
                    selected = updates.release_info(release)
                    self.assertEqual(selected["filename"], self.names[0])
                    self.assertEqual(selected["version"], self.VERSION)
                    self.assertEqual(selected["size"], len(self.payload))
                    self.assertEqual(selected["sha256"], hashlib.sha256(self.payload).hexdigest())
                    self.assertTrue(selected["compatible"])
            public = updates.public_release()
            self.assertEqual(public["filename"], self.names[0])
            self.assertEqual(public["sha256"], hashlib.sha256(self.payload).hexdigest())

    def test_changed_windows_or_linux_bytes_stop_before_publication(self):
        for name in (self.names[0], self.platform[0]):
            with self.subTest(name=name):
                path = self.directory / name
                original = path.read_bytes()
                path.write_bytes(original + b" changed")
                with self.assertRaisesRegex(ValueError, "bytes changed"):
                    self.prepare()
                self.assert_not_publishable()
                path.write_bytes(original)

    def test_unexpected_platform_file_cannot_enter_public_allowlist(self):
        self.write_json("platform-release-assets.json", self.platform + ["internal.dmg"])
        with self.assertRaisesRegex(ValueError, "allowlist"):
            self.prepare()
        self.assert_not_publishable()

    def test_wrong_source_or_promoted_platform_status_is_rejected(self):
        for key, value in (("sourceCommit", "b" * 40), ("version", "2.7.3"),
                           ("repository", "other/launcher"), ("linuxPublicUpdateChannel", True),
                           ("macosPublicInstaller", True), ("collectedAssets", [])):
            with self.subTest(key=key):
                original = self.provenance[key]
                self.provenance[key] = value
                self.write_evidence()
                with self.assertRaisesRegex(ValueError, "provenance"):
                    self.prepare()
                self.assert_not_publishable()
                self.provenance[key] = original

    def test_duplicate_or_missing_checksum_fails_closed(self):
        sums = self.directory / "SHA256SUMS.txt"
        original = sums.read_text()
        for content in (original + original.splitlines()[0] + "\n", "\n".join(original.splitlines()[1:])):
            with self.subTest(content=content):
                sums.write_text(content, encoding="ascii")
                with self.assertRaisesRegex(ValueError, "checksum"):
                    self.prepare()
                self.assert_not_publishable()

    def test_update_manifest_must_refer_to_exact_installer(self):
        self.metadata["installer"]["name"] = self.names[1]
        self.write_json("BlockHarbor-update.json", self.metadata)
        self.write_windows_sums()
        with self.assertRaisesRegex(ValueError, "Update metadata"):
            self.prepare()
        self.assert_not_publishable()

    def test_existing_public_file_is_never_overwritten(self):
        path = self.directory / self.names[1]
        path.write_bytes(b"keep the previous file")
        with self.assertRaisesRegex(ValueError, "overwrite"):
            self.prepare()
        self.assertEqual(path.read_bytes(), b"keep the previous file")
        self.assertFalse((self.directory / downloads.PUBLIC_MANIFEST).exists())

    def test_symlinked_verified_file_is_rejected(self):
        original = self.directory / self.platform[0]
        target = self.directory / "outside.flatpak"
        original.rename(target)
        try:
            original.symlink_to(target)
        except OSError as error:
            self.skipTest("Symlink creation unavailable: " + str(error))
        with self.assertRaisesRegex(ValueError, "regular release file"):
            self.prepare()
        self.assert_not_publishable()

    def test_versions_and_source_ids_cannot_change_file_paths(self):
        for version in ("../2.7.4", "v2.7.4", "02.7.4", "2.7.4-rc.1"):
            with self.subTest(version=version), self.assertRaises(ValueError):
                downloads.prepare(self.directory, version, self.SHA)
        with self.assertRaises(ValueError):
            downloads.prepare(self.directory, self.VERSION, "main")
        self.assert_not_publishable()

    def test_windows_only_release_needs_no_paused_platform_artifacts(self):
        for name in [*self.platform, "platform-release-assets.json"]:
            (self.directory / name).unlink()
        names = downloads.prepare(self.directory, self.VERSION, self.SHA, include_linux=False)
        self.assertEqual(names, [self.names[0], "BlockHarbor.exe", "BlockHarbor-update.json",
                                 "BlockHarbor-signatures.json", "SHA256SUMS.txt"])
        self.assertEqual(downloads.verify_sums(self.directory, "SHA256SUMS.txt", names[:-1])[names[0]],
                         hashlib.sha256(self.payload).hexdigest())
        self.assertEqual(json.loads((self.directory / downloads.PUBLIC_MANIFEST).read_text()), names)

    def test_stale_platform_files_cannot_enter_windows_only_public_allowlist(self):
        names = downloads.prepare(self.directory, self.VERSION, self.SHA, include_linux=False)
        self.assertTrue(set(names).isdisjoint(self.platform))
        self.assertFalse((self.directory / self.names[1]).exists())
        self.assertEqual((self.directory / self.platform[0]).read_bytes(), self.linux)
        with self.assertRaisesRegex(ValueError, "overwrite"):
            downloads.prepare(self.directory, self.VERSION, self.SHA, include_linux=False)

    def test_windows_only_release_still_rejects_tampering_and_wrong_update_metadata(self):
        installer = self.directory / self.names[0]
        installer.write_bytes(self.payload + b"tampered")
        with self.assertRaisesRegex(ValueError, "bytes changed"):
            downloads.prepare(self.directory, self.VERSION, self.SHA, include_linux=False)
        self.assertFalse((self.directory / downloads.PUBLIC_MANIFEST).exists())
        installer.write_bytes(self.payload)
        self.metadata["installer"]["sha256"] = "b" * 64
        self.write_json("BlockHarbor-update.json", self.metadata)
        self.write_windows_sums()
        with self.assertRaisesRegex(ValueError, "Update metadata"):
            downloads.prepare(self.directory, self.VERSION, self.SHA, include_linux=False)
        self.assertFalse((self.directory / downloads.PUBLIC_MANIFEST).exists())


if __name__ == "__main__":
    unittest.main()
