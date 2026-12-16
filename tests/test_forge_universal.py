"""Classic Forge stores a classified remote artifact under an unclassified local name."""

import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
import zipfile

import minecraft_launcher_lib as mc

from launcher import forge_install, game, legacy_forge, lifecycle, preparation


def jar(files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for name, raw in files.items():
            archive.writestr(name, raw)
    return data.getvalue()


class ForgeUniversalTests(unittest.TestCase):
    def setUp(self):
        self.cache = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.coordinate = "1.12-14.21.1.2386"
        self.installed = "1.12-forge-14.21.1.2386"
        self.entry = {"name": "net.minecraftforge:forge:" + self.coordinate, "url": "https://maven.minecraftforge.net/"}
        self.local = Path(mc.command.get_library_path(self.entry["name"], self.cache))
        root = f"{forge_install.ORIGIN}{self.coordinate}/forge-{self.coordinate}"
        self.source = root + "-universal.jar"
        self.url = root + "-installer.jar"
        self.universal = jar({"fixture/Forge.class": b"correct"})
        self.installer = self.installer_with(self.universal)
        self.calls = []
        self.progress = preparation.Progress(lambda _: None)
        client = game._manifest_path(self.cache, "1.12")
        game._atomic_json(client, {
            "id": "1.12", "type": "release", "mainClass": "fixture.Game", "libraries": [],
            "minecraftArguments": "--username ${auth_player_name}",
            "downloads": {"client": {"url": "https://piston-data.mojang.com/client.jar",
                                     "sha1": hashlib.sha1(b"client").hexdigest(), "size": 6}},
        })
        client.with_suffix(".jar").write_bytes(b"client")
        alias = game._manifest_path(self.cache, self.installed).with_suffix(".jar")
        alias.parent.mkdir(parents=True)
        alias.write_bytes(b"client")
        self.enterContext(patch.object(preparation, "_POOLED_MOJANG", frozenset()))
        self.enterContext(patch.object(lifecycle, "wait"))

    def installer_with(self, payload):
        name = "forge-" + self.coordinate + "-universal.jar"
        return jar({name: payload, "install_profile.json": json.dumps({
            "install": {"minecraft": "1.12", "filePath": name, "path": self.entry["name"]},
            "versionInfo": {"inheritsFrom": "1.12", "jar": "1.12",
                            "mainClass": "net.minecraft.launchwrapper.Launch", "libraries": [self.entry]},
        })})

    def receive(self, url, output, *args, **kwargs):
        self.calls.append(url)
        if url == self.source + ".sha256":
            raise HTTPError(url, 404, "missing", {}, None)
        sources = {self.source: self.universal, self.url: self.installer}
        if url.endswith(".sha1"):
            output.write(hashlib.sha1(sources[url[:-5]]).hexdigest().encode())
        else:
            output.write(sources[url])
        return {}, url

    def install(self):
        with (patch.object(preparation, "_receive", side_effect=self.receive),
              preparation.environment(self.progress, cache=self.cache)):
            mc.mod_loader.get_mod_loader("forge")._base.install(
                "1.12", str(self.cache), {}, "java", "14.21.1.2386")
        self.assertEqual(self.calls, [self.url + ".sha1", self.url, self.source + ".sha256", self.source + ".sha1"])
        self.assertEqual(self.local.read_bytes(), self.universal)
        self.assertIsNone(game._missing_install_file(self.cache, "1.12", self.installed))

    def test_reported_pin_resolves_to_official_universal_while_preserving_classpath(self):
        pin = "1.12-14.21.1.2387"
        entry = {**self.entry, "name": "net.minecraftforge:forge:" + pin}
        [(path, artifact)] = game._library_files(self.cache, {"libraries": [entry]})
        self.assertEqual(path.name, "forge-" + pin + ".jar")
        self.assertEqual(artifact["url"], f"{forge_install.ORIGIN}{pin}/forge-{pin}-universal.jar")
        self.assertEqual(artifact["sha1"], "9f33fece8221e20d9165e9e1d378494511ce9d06")
        with self.assertRaises(ValueError):
            legacy_forge.library_artifact({**entry, "sha1": "0" * 40})

    def test_vendor_install_offline_reuse_and_repair_corrupt_jar_from_verified_installer(self):
        self.install()
        with (patch.object(preparation, "_receive", side_effect=AssertionError("offline")) as network,
              preparation.environment(self.progress, cache=self.cache)):
            game._prepare_files(self.installed, self.cache, {}, self.progress)
            self.local.write_bytes(jar({"fixture/Forge.class": b"wrong"}))
            self.assertEqual(game._missing_install_file(self.cache, "1.12", self.installed), self.local.name)
            game._prepare_files(self.installed, self.cache, {}, self.progress)
            self.assertEqual(self.local.read_bytes(), self.universal)
            self.assertIsNone(game._missing_install_file(self.cache, "1.12", self.installed))
            self.local.unlink()
            self.local.parent.rmdir()
            game._prepare_files(self.installed, self.cache, {}, self.progress)
            self.assertEqual(self.local.read_bytes(), self.universal)
            self.local.unlink()
            game._repair_loader_files(self.cache, self.installed, self.progress)
            self.assertEqual(self.local.read_bytes(), self.universal)
            network.assert_not_called()

    def test_tampered_installer_cannot_vouch_for_its_own_library_even_with_matching_receipt(self):
        self.install()
        self.local.unlink()
        damaged = self.installer_with(jar({"fixture/Forge.class": b"wrong"}))
        cached = next((self.cache / "installer-cache").rglob("installer.jar"))
        cached.write_bytes(damaged)
        preparation.Download._remember_installer_digest(cached.with_name("source.json"), self.url,
                                                         hashlib.sha1(damaged).hexdigest())
        self.calls.clear()
        with (patch.object(preparation, "_receive", side_effect=self.receive),
              preparation.environment(self.progress, cache=self.cache)):
            game._prepare_files(self.installed, self.cache, {}, self.progress)
        self.assertEqual(self.calls, [self.source])
        self.assertEqual(self.local.read_bytes(), self.universal)

    def test_missing_authority_rejects_even_existing_zip(self):
        self.local.parent.mkdir(parents=True)
        self.local.write_bytes(self.universal)
        def absent(url, *_args, **_kwargs):
            self.calls.append(url)
            raise HTTPError(url, 404, "missing", {}, None)
        with (patch.object(preparation, "_receive", side_effect=absent),
              preparation.environment(self.progress, cache=self.cache),
              self.assertRaises(preparation.DownloadError)):
            mc.install.install_libraries(self.installed, [self.entry], str(self.cache), {})
        self.assertEqual(self.calls, [self.source + ".sha256", self.source + ".sha1"])
        self.assertEqual(self.local.read_bytes(), self.universal)

    def test_only_exact_classic_coordinates_and_origin_are_adapted(self):
        for change in ({"name": self.entry["name"] + ":sources"}, {"name": "net.minecraftforge:forge:1.20.1-47.4.0"},
                       {"name": "net.minecraftforge:forge:1.7.2-10.12.2.1161-mc172"},
                       {"name": "net.minecraftforge:forge:1.7.10_pre4-10.12.2.1149-prerelease:universal"},
                       {"url": "https://maven.minecraftforge.net.example/"}, {"url": ""},
                       {"path": "other.jar"}, {"downloads": {"artifact": {"url": ""}}}):
            item = {**self.entry, **change}
            self.assertIs(legacy_forge.library_artifact(item), item)

    def test_scala_uses_only_exact_forge_artifacts_with_matching_manifest_hash(self):
        for name, sha in (
            ("org.scala-lang:scala-parser-combinators_2.11:1.0.1", "f05d7345bf5a58924f2837c6c1f4d73a938e1ff0"),
            ("org.scala-lang:scala-xml_2.11:1.0.2", "7a80ec00aec122fba7cd4e0d4cdd87ff7e4cb6d0"),
        ):
            item = {**self.entry, "name": name, "checksums": [sha, "0" * 40]}
            self.assertEqual(legacy_forge.library_artifact(item), {**item, "sha1": sha})
            for change in ({"url": "https://example.com/"}, {"checksums": ["f" * 40]},
                           {"checksums": sha}, {"name": name + ":sources"}):
                bad = {**item, **change}
                self.assertIs(legacy_forge.library_artifact(bad), bad)
            with self.assertRaises(ValueError):
                legacy_forge.library_artifact({**item, "sha1": "0" * 40})

    def test_classic_dependencies_pin_only_the_exact_publisher_and_coordinate(self):
        for group, origin, other in (
            (legacy_forge._FORGE_SHA1, "https://maven.minecraftforge.net/", "https://libraries.minecraft.net/"),
            (legacy_forge._MOJANG_SHA1, "https://libraries.minecraft.net/", "https://maven.minecraftforge.net/"),
        ):
            for name, digest in group.items():
                item = {"name": name, "url": origin, "serverreq": True}
                self.assertEqual(legacy_forge.library_artifact(item), {**item, "sha1": digest})
                for change in ({"name": name + "1"}, {"url": other}, {"natives": {}}, {"url": ""}):
                    unrelated = {**item, **change}
                    self.assertIs(legacy_forge.library_artifact(unrelated), unrelated)
