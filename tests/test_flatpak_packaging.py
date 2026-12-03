"""Distribution boundary checks, independent of a host Flatpak installation."""
from __future__ import annotations

import base64
import configparser
import copy
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import build_flatpak as packaging


class FlatpakPackagingTests(unittest.TestCase):
    def test_repository_descriptor_has_same_identity_and_signing_key(self):
        key = b"public-test-key"
        values = packaging.descriptors("https://example.org/blockharbor/", key)
        for extension, section in (("flatpakref", "Flatpak Ref"), ("flatpakrepo", "Flatpak Repo")):
            parser = configparser.ConfigParser(interpolation=None)
            parser.read_string(values[extension])
            self.assertEqual(parser[section]["Url"], "https://example.org/blockharbor/")
            self.assertEqual(base64.b64decode(parser[section]["GPGKey"]), key)
        parser.read_string(values["flatpakref"])
        self.assertEqual(parser["Flatpak Ref"]["Name"], packaging.APP_ID)
        self.assertEqual(parser["Flatpak Ref"]["Branch"], "test")

    def test_public_channel_requires_https_without_credentials(self):
        for url in ("http://example.org/repo", "https://a:b@example.org/repo", "file:///tmp/repo", "https://example.org/repo?token=secret", "https://example.org/repo#part"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                packaging.repository_url(url)
        self.assertEqual(packaging.repository_url("https://example.org/repo"), "https://example.org/repo/")

    def test_local_channel_cannot_be_misrepresented_as_public(self):
        self.assertEqual(packaging.repository_url("http://127.0.0.1:1234", local_test=True), "http://127.0.0.1:1234/")
        for url in ("https://example.org/repo", "http://example.org/repo", "http://127.0.0.1.example.org/repo"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                packaging.repository_url(url, local_test=True)

    def test_manifest_has_no_home_host_bus_or_full_device_grants(self):
        manifest = json.loads((packaging.PACKAGE / (packaging.APP_ID + ".json")).read_text())
        packaging.validate_manifest(manifest)
        for permission in ("--filesystem=home", "--filesystem=host:ro", "--socket=session-bus", "--device=all", "--talk-name=org.freedesktop.Flatpak"):
            altered = copy.deepcopy(manifest)
            altered["finish-args"].append(permission)
            with self.subTest(permission=permission), self.assertRaises(ValueError):
                packaging.validate_manifest(altered)

    def test_runtime_or_application_id_cannot_silently_change(self):
        original = json.loads((packaging.PACKAGE / (packaging.APP_ID + ".json")).read_text())
        for field in ("app-id", "branch", "runtime", "runtime-version"):
            altered = copy.deepcopy(original)
            altered[field] = "other"
            with self.subTest(field=field), self.assertRaises(ValueError):
                packaging.validate_manifest(altered)

    def test_dependencies_are_exactly_the_launcher_requirements_and_hashed_https(self):
        module = json.loads((packaging.PACKAGE / "python-dependencies.json").read_text())
        requirements = (packaging.PROJECT / "requirements.txt").read_text().splitlines()
        command = module["build-commands"][0]
        for requirement in requirements:
            if requirement:
                self.assertIn(requirement, command.split())
        self.assertIn("--no-index", command.split())
        self.assertIn("--no-deps", command.split())
        self.assertEqual(len(module["sources"]), len([x for x in requirements if x]))
        for source in module["sources"]:
            self.assertTrue(source["url"].startswith("https://files.pythonhosted.org/"))
            self.assertRegex(source["sha256"], r"^[0-9a-f]{64}$")
            self.assertEqual(Path(source["url"]).name, source["dest-filename"])

    def test_repository_restore_rejects_path_traversal_and_links(self):
        for name, kind, link in (("../outside", tarfile.REGTYPE, ""), ("/outside", tarfile.REGTYPE, ""), ("link", tarfile.SYMTYPE, "/tmp/elsewhere"), ("link", tarfile.LNKTYPE, "config")):
            with self.subTest(name=name, kind=kind), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                archive = root / "repo.tar.gz"
                with tarfile.open(archive, "w:gz") as stream:
                    entry = tarfile.TarInfo(name); entry.type = kind; entry.linkname = link
                    stream.addfile(entry, io.BytesIO())
                with self.assertRaises(ValueError):
                    packaging.restore_repository(archive, root / "output")
                self.assertFalse((root / "outside").exists())

    def test_repository_round_trip_preserves_ostree_objects_and_channel(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repository = root / "repository"
            repository.mkdir()
            expected = {"config": b"[core]\nmode=archive-z2\n", "blockharbor-channel.json": b"{}\n", "objects/ab/test.filez": bytes(range(256))}
            for name, contents in expected.items():
                path = repository / name; path.parent.mkdir(exist_ok=True, parents=True); path.write_bytes(contents)
            archive = root / "repo.tar.gz"
            packaging.archive_repository(repository, archive)
            packaging.restore_repository(archive, root / "restored")
            self.assertEqual({name: (root / "restored" / name).read_bytes() for name in expected}, expected)
            with self.assertRaises(ValueError):
                packaging.restore_repository(archive, root / "restored")


if __name__ == "__main__":
    unittest.main()
