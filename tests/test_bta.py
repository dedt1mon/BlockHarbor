"""Pinned BTA archive and transaction tests; no external game code is executed."""

import copy
import hashlib
import io
import json
import stat
import tempfile
import unittest
import warnings
import zipfile
from pathlib import Path
from unittest.mock import patch
from urllib.response import addinfourl

from launcher import bta, build_import, game, lifecycle, local_scan, pack_sources, transfers
from launcher.store import Store
from launcher.transfers import TransferManager


def jar_bytes(entries):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return stream.getvalue()


def archive_bytes(files, wrapper=""):
    stream = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(stream, "w") as archive:
            for name, data in files:
                if isinstance(name, zipfile.ZipInfo):
                    archive.writestr(name, data)
                else:
                    archive.writestr(wrapper + name, data)
    return stream.getvalue()


class BTATests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.client = jar_bytes({"assets/": b"", "assets/minecraft/": b"",
                                 "assets/minecraft/lang/": b"", "assets/minecraft/lang/en_US.json": b"{}",
                                 "net/minecraft/client/Minecraft.class": b"never executed",
                                 "terrain.png": b"bta terrain", "META-INF/client.SF": b"discard"})
        self.base = jar_bytes({"net/minecraft/client/Minecraft.class": b"base class",
                              "base-only.txt": b"retained", "META-INF/base.SF": b"discard"})
        self.files = {
            "mmc-pack.json": json.dumps({"formatVersion": 1, "components": [
                {"uid": "net.minecraft", "version": "b1.7.3"},
                {"uid": "org.lwjgl", "version": "3.3.3"},
                {"uid": "custom.jarmod.bta"}]}).encode(),
            "patches/net.minecraft.json": json.dumps({"version": "b1.7.3", "mainJar": "pinned"}).encode(),
            "patches/org.lwjgl.json": json.dumps({"version": "3.3.3", "libraries": []}).encode(),
            "patches/custom.jarmod.bta.json": json.dumps({"version": "8_0_1", "jarMods": ["pinned"]}).encode(),
            "instance.cfg": b"name=BTA fixture\nJvmArgs=-XX:+UseG1GC\n",
            "pathmap.json": b'{"icon.png":"../../icons/icon.png"}',
            "jarmods/bta.jar": self.client,
        }
        self.catalog = copy.deepcopy(bta._catalog())
        self.catalog["members"] = {}
        for name, payload in self.files.items():
            row = {"size": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}
            if name.endswith(".json"):
                row["canonicalSha256"] = bta._canonical(json.loads(payload))
            self.catalog["members"][name] = row
        self.catalog["libraries"] = []
        self.catalog["sounds"] = []
        self.catalog["base"].update(size=len(self.base), sha256=hashlib.sha256(self.base).hexdigest())
        base, client, merged = (self.root / name for name in ("base.jar", "client.jar", "merged.jar"))
        base.write_bytes(self.base)
        client.write_bytes(self.client)
        bta._merge_client(base, client, merged)
        self.catalog["merged"] = {"size": merged.stat().st_size, "sha256": bta._file_digest(merged)}
        fixture = patch.object(bta, "_catalog", return_value=self.catalog)
        fixture.start()
        self.addCleanup(fixture.stop)

    def inspect(self, files=None, wrapper=""):
        payload = archive_bytes((self.files if files is None else files).items(), wrapper)
        path = self.root / "untrusted.extension"
        path.write_bytes(payload)
        return pack_sources.inspect_archive(path)

    def store_import(self, files=None):
        store = Store(self.root / "data")
        original = store.create("Обычная сборка", "1.21.1", "vanilla")
        (store.folder(original) / "keep.txt").write_bytes(b"original bytes")
        transfers = TransferManager(store.root)
        self.addCleanup(transfers.close)
        service = build_import.ImportService(store, transfers)
        self.addCleanup(service.close)
        payload = archive_bytes((files or self.files).items())
        preview = service.stage(io.BytesIO(payload), len(payload))
        service.reserve(preview["token"], [], revision=preview["revision"])
        return store, original, service, preview

    def prepare_cache(self, cache):
        base = cache / self.catalog["base"]["path"]
        base.parent.mkdir(parents=True, exist_ok=True)
        base.write_bytes(self.base)

    def test_official_components_detected_by_content_and_pin(self):
        result = self.inspect()
        self.assertEqual((result["format"], result["minecraft"], result["loader"], result["loaderVersion"]),
                         ("bta", "b1.7.3", "bta", "8.0.1"))
        self.assertEqual(result["files"][0]["path"], bta.CLIENT)
        self.assertTrue(all(row["required"] for row in result["files"]))
        self.assertIn("Temurin Java 17.0.19+10 (64 бита)", result["components"])

    def test_single_wrapper_directory_supported_without_using_archive_title(self):
        result = self.inspect(wrapper="arbitrary-title/")
        self.assertEqual(result["files"][0]["archivePath"], "arbitrary-title/jarmods/bta.jar")
        self.assertEqual(result["name"], "Better than Adventure! 8.0.1")

    def test_json_whitespace_and_key_order_do_not_change_component_identity(self):
        files = dict(self.files)
        files["patches/net.minecraft.json"] = json.dumps(json.loads(files["patches/net.minecraft.json"]),
                                                        indent=4, sort_keys=True).encode()
        self.assertEqual(self.inspect(files)["loader"], "bta")

    def test_unknown_component_named_and_rejected(self):
        files = dict(self.files)
        value = json.loads(files["mmc-pack.json"])
        value["components"].append({"uid": "org.example.script-loader", "version": "1"})
        files["mmc-pack.json"] = json.dumps(value).encode()
        with self.assertRaisesRegex(ValueError, "org.example.script-loader"):
            self.inspect(files)

    def test_updater_and_general_prism_archives_are_not_supported(self):
        files = dict(self.files)
        files["mmc-pack.json"] = b'{"formatVersion":1,"components":[{"uid":"custom.jarmod.updater"}]}'
        with self.assertRaisesRegex(ValueError, "custom.jarmod.updater"):
            self.inspect(files)

    def test_duplicate_components_and_missing_component_rejected(self):
        for components in ([{"uid": "net.minecraft"}, {"uid": "net.minecraft"}],
                           [{"uid": "net.minecraft"}]):
            with self.subTest(components=components):
                files = dict(self.files)
                files["mmc-pack.json"] = json.dumps({"components": components}).encode()
                with self.assertRaises(ValueError):
                    self.inspect(files)

    def test_different_bta_release_is_explicit(self):
        files = dict(self.files)
        files["patches/custom.jarmod.bta.json"] = b'{"version":"8_0_2","jarMods":["pinned"]}'
        with self.assertRaisesRegex(ValueError, "8_0_2"):
            self.inspect(files)

    def test_added_launch_arguments_or_library_url_are_rejected(self):
        for key, value in (("mainClass", "untrusted.Main"), ("jvmArgs", ["-javaagent:evil.jar"]),
                           ("libraries", [{"url": "https://untrusted.example/code.jar"}])):
            with self.subTest(key=key):
                files = dict(self.files)
                data = json.loads(files["patches/net.minecraft.json"])
                data[key] = value
                files["patches/net.minecraft.json"] = json.dumps(data).encode()
                with self.assertRaisesRegex(ValueError, "patches/net.minecraft.json"):
                    self.inspect(files)

    def test_launcher_commands_java_path_pathmap_are_never_installed(self):
        files = dict(self.files)
        files["instance.cfg"] += (b"PreLaunchCommand=touch /tmp/never-run\n"
                                  b"WrapperCommand=evil.cmd\nJavaPath=evil.exe\nJvmArgs=-javaagent:evil.jar\n")
        plan = self.inspect(files)
        self.assertTrue(any("команды" in warning for warning in plan["warnings"]))
        self.assertEqual([row["path"] for row in plan["files"]], [bta.CLIENT])
        self.assertNotIn("-javaagent", json.dumps(bta._metadata("linux")))

    def test_unreviewed_extra_payload_including_shell_scripts_rejected(self):
        for name in ("evil.sh", "commands/run.cmd", ".minecraft/mods/example.jar", "patches/extra.json"):
            with self.subTest(name=name):
                files = dict(self.files)
                files[name] = b"untrusted"
                with self.assertRaises(ValueError):
                    self.inspect(files)

    def test_changed_client_bytes_or_size_rejected(self):
        for data in (self.client + b"extra", b"x" * len(self.client)):
            files = dict(self.files)
            files["jarmods/bta.jar"] = data
            with self.assertRaisesRegex(ValueError, "клиент|Клиент"):
                self.inspect(files)

    def test_path_aliases_duplicates_and_reparse_are_rejected(self):
        for name in ("../outside", "patches/../outside", "jarmods/BTA.jar", "mmc-pack.json"):
            with self.subTest(name=name):
                data = archive_bytes([*self.files.items(), (name, b"ignored")])
                with zipfile.ZipFile(io.BytesIO(data)) as archive, self.assertRaises(ValueError):
                    bta.inspect_archive(archive)
        link = zipfile.ZipInfo("evil")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        with zipfile.ZipFile(io.BytesIO(archive_bytes([*self.files.items(), (link, b"/tmp")])) ) as archive:
            with self.assertRaisesRegex(ValueError, "ссылка"):
                bta.inspect_archive(archive)

    def test_duplicate_json_fields_rejected(self):
        files = dict(self.files)
        files["patches/net.minecraft.json"] = b'{"version":"b1.7.3","version":"evil"}'
        with self.assertRaisesRegex(ValueError, "повторяется"):
            self.inspect(files)

    def test_jarmod_overlay_preserves_base_and_removes_signatures(self):
        with zipfile.ZipFile(self.root / "merged.jar") as merged:
            self.assertEqual(merged.read("base-only.txt"), b"retained")
            self.assertEqual(merged.read("terrain.png"), b"bta terrain")
            self.assertTrue(merged.getinfo("assets/minecraft/lang/").is_dir())
            self.assertEqual(merged.read("net/minecraft/client/Minecraft.class"), b"never executed")
            self.assertFalse(any(name.upper().startswith("META-INF/") for name in merged.namelist()))
        second = self.root / "second.jar"
        bta._merge_client(self.root / "base.jar", self.root / "client.jar", second)
        self.assertEqual(second.read_bytes(), (self.root / "merged.jar").read_bytes())

    def test_prepare_before_publish_preserves_original_and_launch_stamp(self):
        store, original, service, preview = self.store_import()
        self.prepare_cache(store.root / "game-cache")
        fake_java = self.root / "java"
        with patch("launcher.pinned_runtime.ensure", return_value=fake_java), patch.object(local_scan, "scan", return_value={
                "status": "clean", "message": "fixture", "blocked": False}):
            result = service.install(preview["token"])
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(store.all()), 2)
        self.assertEqual((store.folder(original) / "keep.txt").read_bytes(), b"original bytes")
        folder = store.folder(result["importResult"]["id"])
        self.assertEqual((folder / bta.CLIENT).read_bytes(), self.client)
        self.assertTrue((folder / bta.RECEIPT).is_file())
        self.assertEqual(game._record(folder)["java"], str(fake_java))
        self.assertFalse((folder / "instance.cfg").exists())
        self.assertFalse((folder / "pathmap.json").exists())

    def test_prepare_failure_never_publishes_profile(self):
        store, original, service, preview = self.store_import()
        with patch.object(bta, "prepare", side_effect=ValueError("Не найден обязательный LWJGL")):
            result = service.install(preview["token"])
        self.assertFalse(result["ok"])
        self.assertIn("LWJGL", result["message"])
        self.assertEqual([row["id"] for row in store.all()], [original])
        self.assertEqual((store.folder(original) / "keep.txt").read_bytes(), b"original bytes")
        self.assertFalse((service.previews[preview["token"]]["path"].parent / "content").exists())

    def test_cancelled_component_preparation_never_publishes_profile(self):
        store, original, service, preview = self.store_import()
        with patch.object(bta, "prepare", side_effect=lifecycle.OperationCancelled("cancel")):
            result = service.install(preview["token"])
        self.assertTrue(result["cancelled"])
        self.assertEqual([row["id"] for row in store.all()], [original])

    def test_corrupted_client_rejected_before_download_or_existing_stamp_change(self):
        instance, cache = self.root / "instance", self.root / "cache"
        target = instance / bta.CLIENT
        target.parent.mkdir(parents=True)
        target.write_bytes(b"changed")
        (instance / bta.RECEIPT).write_text(json.dumps(bta._receipt()))
        (instance / game.STAMP).write_bytes(b"existing stamp")
        with patch("launcher.transfers.TransferManager") as transfer, self.assertRaisesRegex(ValueError, "повреждён"):
            bta.prepare(cache, instance)
        transfer.assert_not_called()
        self.assertEqual((instance / game.STAMP).read_bytes(), b"existing stamp")

    def test_cache_library_symlink_rejected_without_overwriting_destination(self):
        instance, cache = self.root / "instance", self.root / "cache"
        target = instance / bta.CLIENT
        target.parent.mkdir(parents=True)
        target.write_bytes(self.client)
        (instance / bta.RECEIPT).write_text(json.dumps(bta._receipt()))
        base = cache / self.catalog["base"]["path"]
        base.parent.mkdir(parents=True)
        outside = self.root / "outside"
        outside.write_bytes(b"unchanged")
        base.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "перенаправлена|ссылка"):
            bta.prepare(cache, instance)
        self.assertEqual(outside.read_bytes(), b"unchanged")

    def test_native_command_uses_private_game_directory_and_exact_java(self):
        cache, instance = self.root / "cache", self.root / "instance"
        instance.mkdir()
        installed = self.catalog["installed"]
        directory = cache / "versions" / installed
        directory.mkdir(parents=True)
        (directory / (installed + ".json")).write_text(json.dumps(bta._metadata("linux")))
        (directory / (installed + ".jar")).write_bytes((self.root / "merged.jar").read_bytes())
        command = game._minecraft_command(installed, cache, {
            "username": "BTAPlayer", "uuid": "f" * 32, "token": "0", "gameDirectory": str(instance),
            "nativesDirectory": str(instance / "natives"), "executablePath": "/exact/17/bin/java"})
        self.assertEqual(command[0], "/exact/17/bin/java")
        self.assertEqual(command[command.index("--gameDir") + 1], str(instance))
        self.assertEqual(command[command.index("--session") + 1], "0")
        self.assertIn("net.minecraft.client.Minecraft", command)
        self.assertFalse(any("${" in arg for arg in command))

    def test_repeat_prepare_repairs_modified_jar_and_generated_launch_metadata(self):
        cache, instance = self.root / "cache", self.root / "instance"
        target = instance / bta.CLIENT
        target.parent.mkdir(parents=True)
        target.write_bytes(self.client)
        self.prepare_cache(cache)
        with patch("launcher.pinned_runtime.ensure", return_value=self.root / "java"):
            record = bta.prepare_import(instance, self.inspect(), cache)
            version_dir = cache / "versions" / record["id"]
            merged = version_dir / (record["id"] + ".jar")
            metadata = version_dir / (record["id"] + ".json")
            merged.write_bytes(b"damaged")
            metadata.write_bytes(b'{"mainClass":"untrusted.Main"}')
            repeated = bta.prepare(cache, instance)
        self.assertEqual(repeated, record)
        self.assertEqual(bta._file_digest(merged), self.catalog["merged"]["sha256"])
        self.assertEqual(json.loads(metadata.read_bytes())["mainClass"], "net.minecraft.client.Minecraft")

    def test_cold_cache_downloads_base_library_and_java_through_real_transfer_manager(self):
        cache, instance = self.root / "cold-cache", self.root / "instance"
        client = instance / bta.CLIENT
        client.parent.mkdir(parents=True)
        client.write_bytes(self.client)
        library = b"verified library fixture"
        library_row = {"name": "fixture:library:1", "path": "libraries/fixture/library-1.jar",
                       "platform": "any", "url": "https://libraries.minecraft.net/fixture/library-1.jar",
                       "size": len(library), "sha256": hashlib.sha256(library).hexdigest(),
                       "sha1": hashlib.sha1(library).hexdigest()}
        java = jar_bytes({"fixture-jre/release": b'JAVA_VERSION="17.0.19"\n',
                          "fixture-jre/bin/java": b"verified java fixture"})
        java_row = {"name": "fixture-jre.zip", "url": "https://github.com/fixture/java.zip",
                    "size": len(java), "sha256": hashlib.sha256(java).hexdigest(),
                    "format": "zip", "root": "fixture-jre"}
        self.catalog["libraries"] = [library_row]
        self.catalog["java"] = {"id": "fixture-java-17", "version": "17.0.19", "major": 17,
                                "platforms": {"linux-x64": java_row}}
        payloads = {self.catalog["base"]["url"]: self.base,
                    library_row["url"]: library, java_row["url"]: java}
        requested = []

        def response(url, hosts, **kwargs):
            # Only the external HTTP response is substituted. The production
            # manager still checks destination containment, hashes and publish.
            transfers.allowed_url(url, hosts)
            requested.append(url)
            payload = payloads[url]
            return addinfourl(io.BytesIO(payload), {"Content-Length": str(len(payload))}, url, 200)

        self.assertFalse(cache.exists())
        with patch.object(transfers, "open_https", side_effect=response), \
                patch.object(bta, "_platform", return_value="linux"), \
                patch("launcher.pinned_runtime.platform_id", return_value="linux-x64"):
            record = bta.prepare_import(instance, self.inspect(), cache)
        self.assertCountEqual(requested, payloads)
        self.assertEqual((cache / self.catalog["base"]["path"]).read_bytes(), self.base)
        self.assertEqual((cache / library_row["path"]).read_bytes(), library)
        self.assertEqual(Path(record["java"]).read_bytes(), b"verified java fixture")
        java_archive = cache / "runtime-pinned" / "fixture-java-17" / (java_row["sha256"] + ".zip")
        self.assertEqual(java_archive.read_bytes(), java)
        self.assertEqual(json.loads((instance / game.STAMP).read_bytes()), record)

    def test_transfer_cache_redirect_rejected_before_external_write(self):
        cache, instance = self.root / "cache", self.root / "instance"
        target = instance / bta.CLIENT
        target.parent.mkdir(parents=True)
        target.write_bytes(self.client)
        (instance / bta.RECEIPT).write_text(json.dumps(bta._receipt()))
        cache.mkdir()
        outside = self.root / "outside"
        outside.mkdir()
        (cache / "download-cache").symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "перенаправлена|ссылка"):
            bta.prepare(cache, instance)
        self.assertEqual(list(outside.iterdir()), [])

    def test_official_sound_mapping_and_aliases(self):
        pairs = {"newsound/step/grass1.ogg": "step/grass1.ogg", "sound/step/grass1.ogg": "step/grass1.ogg",
                 "streaming/cat.ogg": "record/cat.ogg", "newmusic/hal1.ogg": "music/hal1.ogg",
                 "music/calm1.ogg": "music/calm1.ogg", "btamusic/nether/nether1.ogg": "btamusic/nether/nether1.ogg"}
        for source, target in pairs.items():
            self.assertEqual(bta.sound_path(source), "resources/minecraft/sounds/" + target)
        for source in ("newsound/../outside", "../outside", "/sound/absolute", "sound/C:outside", "sound/CON"):
            with self.assertRaises(ValueError):
                bta.sound_path(source)

    def sound_fixture(self):
        payload = b"verified sound fixture"
        source = "newsound/step/grass1.ogg"
        row = {"sourcePath": source, "path": bta.sound_path(source), "size": len(payload),
               "sha256": hashlib.sha256(payload).hexdigest(),
               "url": "https://api.betterthanadventure.net/MinecraftResources/" + source}
        self.catalog["sounds"] = [row]
        return row, payload

    def test_sounds_are_mandatory_visible_verified_import_downloads(self):
        row, payload = self.sound_fixture()
        result = self.inspect()
        entry = result["files"][1]
        self.assertEqual(entry["path"], row["path"])
        self.assertTrue(entry["required"])
        self.assertEqual(entry["mode"], "automatic")
        self.assertEqual(entry["hashes"], {"sha256": row["sha256"]})
        self.assertEqual(entry["hosts"], ["api.betterthanadventure.net"])

    def test_only_complete_new_import_disables_redundant_sound_downloader(self):
        row, payload = self.sound_fixture()
        cache, content = self.root / "cache", self.root / "content"
        content.mkdir()
        plan = self.inspect()
        with patch.object(bta, "prepare", return_value={"id": "fixture"}) as prepare:
            with self.assertRaisesRegex(ValueError, "Звуковой ресурс"):
                bta.prepare_import(content, plan, cache)
            prepare.assert_not_called()
            self.assertFalse((content / "options.txt").exists())
            sound = content / row["path"]
            sound.parent.mkdir(parents=True)
            sound.write_bytes(payload)
            bta.prepare_import(content, plan, cache)
            self.assertEqual((content / "options.txt").read_bytes(), b"downloadSoundfiles:false\n")

    def test_existing_options_preserved_during_prepare_and_repeated_play(self):
        row, payload = self.sound_fixture()
        cache, instance = self.root / "cache", self.root / "instance"
        client = instance / bta.CLIENT
        client.parent.mkdir(parents=True)
        client.write_bytes(self.client)
        sound = instance / row["path"]
        sound.parent.mkdir(parents=True)
        sound.write_bytes(payload)
        original = b"downloadSoundfiles:true\nallowSoundOverrides:true\ncustomSetting:keep\n"
        (instance / "options.txt").write_bytes(original)
        self.prepare_cache(cache)
        with patch("launcher.pinned_runtime.ensure", return_value=self.root / "java"):
            bta.prepare_import(instance, self.inspect(), cache)
            self.assertEqual((instance / "options.txt").read_bytes(), original)
            bta.prepare(cache, instance)
        self.assertEqual((instance / "options.txt").read_bytes(), original)

    def test_pinned_sound_catalog_rejects_duplicate_destination(self):
        row, _ = self.sound_fixture()
        self.catalog["sounds"].append({**row, "sourcePath": "sound/step/grass1.ogg"})
        with self.assertRaisesRegex(ValueError, "конфликтуют пути"):
            self.inspect()


if __name__ == "__main__":
    unittest.main()
