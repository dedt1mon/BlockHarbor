import copy
import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from launcher import cleanroom, game, lifecycle, pinned_runtime, transfers
from launcher.build_care import BuildCare
from launcher.store import Store


def jar(modid="example", version="1"):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("mcmod.info", json.dumps([{"modid": modid, "name": modid, "version": version,
                                                   "mcversion": "1.12.2"}]))
    return output.getvalue()


def inventory(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


class CleanroomTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = Store(self.root / "data")
        self.care = BuildCare(self.store)
        self.source = self.store.create("Original", "1.12.2", "forge")
        self.other = self.store.create("Unrelated", "1.21.1", "neoforge")
        self.original = self.store.folder(self.source)
        (self.original / "mods/example.jar").write_bytes(jar())
        (self.original / "config").mkdir()
        (self.original / "config/author.cfg").write_bytes(b"keep order\n")
        (self.original / "saves/World").mkdir(parents=True)
        (self.original / "saves/World/level.dat").write_bytes(b"world bytes")
        (self.original / game.STAMP).write_text(json.dumps({"loader": "forge", "java": "untrusted-from-original"}))

    def test_release_gate_stays_closed_even_if_settings_or_environment_request_it(self):
        self.store.set("cleanroomVerified", "true")
        with patch.dict("os.environ", {"BLOCKHARBOR_CLEANROOM_READY": "1"}):
            self.assertFalse(cleanroom.availability()["visible"])
            with self.assertRaisesRegex(ValueError, "проходит проверку"):
                cleanroom.create_profile(self.store, self.care, "Do not publish")
        self.assertEqual(len(self.store.all()), 2)

    def test_only_forge_1122_can_be_migrated(self):
        for pid in (self.other, self.store.create("Vanilla", "1.12.2", "vanilla")):
            with self.subTest(pid=pid), self.assertRaisesRegex(ValueError, "Forge 1.12.2"):
                cleanroom.migration_preview(self.store, self.care, pid)

    def test_copy_preserves_original_mods_worlds_configs_and_never_carries_launch_java(self):
        original, unrelated = inventory(self.original), inventory(self.store.folder(self.other))
        result = cleanroom.create_test_profile(self.store, self.care, "Cleanroom test", source_pid=self.source,
                                              prepare_runtime=False)
        target = self.store.folder(result["id"])
        self.assertEqual(target.joinpath("saves/World/level.dat").read_bytes(), b"world bytes")
        self.assertEqual(target.joinpath("mods/example.jar").read_bytes(), original["mods/example.jar"])
        self.assertEqual(target.joinpath("config/author.cfg").read_bytes(), original["config/author.cfg"])
        self.assertFalse((target / game.STAMP).exists())
        receipt = json.loads((target / cleanroom.RECEIPT).read_bytes())
        self.assertTrue(receipt["acceptancePreparationPending"])
        self.assertEqual(receipt["sourceProfile"], self.source)
        self.assertEqual(result["profile"]["loader"], "cleanroom")
        self.assertEqual(inventory(self.original), original)
        self.assertEqual(inventory(self.store.folder(self.other)), unrelated)

    def test_runtime_failure_does_not_publish_partial_profile_or_change_active_original(self):
        before = inventory(self.original)
        self.store.set("active", self.source)
        with patch.object(cleanroom, "prepare", side_effect=ValueError("failed verified download")):
            with self.assertRaisesRegex(ValueError, "failed verified"):
                cleanroom.create_test_profile(self.store, self.care, "Incomplete", source_pid=self.source)
        self.assertEqual(len(self.store.all()), 2)
        self.assertEqual(self.store.get("active"), self.source)
        self.assertEqual(inventory(self.original), before)
        self.assertEqual(len(list(self.store.instances.iterdir())), 2)

    def test_source_changes_during_copy_do_not_publish_stale_test_profile(self):
        original_copy = cleanroom._copy_sections

        def changing(source, target, sections):
            original_copy(source, target, sections)
            (source / "mods/new.jar").write_bytes(jar("new"))

        with patch.object(cleanroom, "_copy_sections", side_effect=changing):
            with self.assertRaisesRegex(ValueError, "изменилась"):
                cleanroom.create_test_profile(self.store, self.care, "Stale", source_pid=self.source,
                                              prepare_runtime=False)
        self.assertEqual(len(self.store.all()), 2)

    def test_cancelled_copy_preserves_original_and_does_not_publish_profile(self):
        before = inventory(self.original)
        scope = lifecycle.CancellationScope()
        original_copy = cleanroom._copy_sections

        def cancelling(source, target, sections):
            original_copy(source, target, sections)
            scope.cancel()

        with lifecycle.bind(scope), patch.object(cleanroom, "_copy_sections", side_effect=cancelling):
            with self.assertRaises(lifecycle.OperationCancelled):
                cleanroom.create_test_profile(self.store, self.care, "Cancelled", source_pid=self.source,
                                              prepare_runtime=False)
        self.assertEqual(len(self.store.all()), 2)
        self.assertEqual(inventory(self.original), before)

    def test_copy_rejects_symlinked_world_without_touching_destination(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "protected.dat").write_bytes(b"protected")
        (self.original / "saves/linked").symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "ссылка|junction"):
            cleanroom.create_test_profile(self.store, self.care, "Linked", source_pid=self.source, prepare_runtime=False)
        self.assertEqual((outside / "protected.dat").read_bytes(), b"protected")

    def test_busy_world_blocks_migration_before_any_copy(self):
        with patch.object(cleanroom, "require_idle_files", side_effect=ValueError("busy world")):
            with self.assertRaisesRegex(ValueError, "busy"):
                cleanroom.create_test_profile(self.store, self.care, "Busy", source_pid=self.source, prepare_runtime=False)
        self.assertEqual(len(self.store.all()), 2)

    def test_mod_warning_uses_metadata_and_does_not_remove_named_files(self):
        (self.original / "mods/totally-unrelated-name.jar").write_bytes(jar("phosphor-lighting"))
        (self.original / "mods/foamfix-filename-only.jar").write_bytes(jar("unrelated"))
        before = inventory(self.original)
        review = cleanroom.migration_preview(self.store, self.care, self.source)
        self.assertEqual([(x["modId"], x["file"], x["severity"]) for x in review["issues"]],
                         [("phosphor-lighting", "totally-unrelated-name.jar", "incompatible")])
        self.assertEqual(inventory(self.original), before)

    def test_celeritas_collision_never_overwrites_existing_mod(self):
        target = self.root / "target"
        (target / "mods").mkdir(parents=True)
        existing = target / "mods/author-celeritas.jar"
        existing.write_bytes(jar("celeritas", "author-version"))
        before = existing.read_bytes()
        with self.assertRaisesRegex(ValueError, "author-celeritas.jar"):
            cleanroom._celeritas(target, self.root / "unused-source")
        self.assertEqual(existing.read_bytes(), before)

    def test_disabled_celeritas_is_not_silently_reenabled(self):
        target = self.root / "target"
        (target / "mods").mkdir(parents=True)
        existing = target / "mods/celeritas.jar.disabled"
        existing.write_bytes(jar("celeritas"))
        with self.assertRaisesRegex(ValueError, "отключён"):
            cleanroom._celeritas(target, self.root / "unused-source")
        self.assertEqual(list((target / "mods").iterdir()), [existing])

    def test_removed_celeritas_is_not_silently_reinstalled_on_play(self):
        target = self.root / "target"
        target.mkdir()
        with self.assertRaisesRegex(ValueError, "удалён"):
            cleanroom._celeritas(target, self.root / "unused-source", install_new=False)
        self.assertEqual(list((target / "mods").iterdir()), [])

    def test_repeated_celeritas_install_reuses_same_digest_even_with_author_filename(self):
        raw = jar("celeritas", "2.6.0-dev")
        catalog = copy.deepcopy(cleanroom.CATALOG)
        catalog["celeritas"].update(size=len(raw), sha256=hashlib.sha256(raw).hexdigest())
        target = self.root / "target"
        (target / "mods").mkdir(parents=True)
        existing = target / "mods/author-celeritas.jar"
        existing.write_bytes(raw)
        with patch.object(cleanroom, "CATALOG", catalog):
            self.assertEqual(cleanroom._celeritas(target, self.root / "unused-source"), existing)
        self.assertEqual(list((target / "mods").iterdir()), [existing])

    def test_legacy_version_subfolder_is_checked_for_duplicate_runtime_mod(self):
        target = self.root / "target"
        (target / "mods/1.12.2").mkdir(parents=True)
        existing = target / "mods/1.12.2/author-celeritas.jar"
        existing.write_bytes(jar("celeritas", "different"))
        with self.assertRaisesRegex(ValueError, "author-celeritas.jar"):
            cleanroom._celeritas(target, self.root / "unused-source")
        self.assertFalse((target / "mods" / cleanroom.CATALOG["celeritas"]["name"]).exists())

    def test_required_compatibility_mod_uses_same_no_overwrite_rule(self):
        target = self.root / "target"
        (target / "mods").mkdir(parents=True)
        existing = target / "mods/other-scalar.jar"
        existing.write_bytes(jar("scalar", "3.4.1"))
        spec = next(x for x in cleanroom.managed_mods() if x["id"] == "scalar")
        with self.assertRaisesRegex(ValueError, "Scalar Legacy"):
            cleanroom._managed_mod(target, self.root / "unused-source", spec, check_only=True)
        self.assertEqual(list((target / "mods").iterdir()), [existing])

    def test_launch_arguments_cannot_be_supplied_by_profile_record(self):
        record = {"cleanroomRecipe": cleanroom.CATALOG["recipeId"],
                  "loader_version": cleanroom.CATALOG["loaderVersion"], "jvmArgs": ["-javaagent:evil.jar"]}
        self.assertEqual(cleanroom.launch_options(record), ["--enable-native-access=ALL-UNNAMED"])
        record["cleanroomRecipe"] = "different"
        with self.assertRaises(ValueError):
            cleanroom.launch_options(record)


class ColdPreparationTransferTests(unittest.TestCase):
    """Exercise prepare's real download root, checksums and runtime extraction.

    The small fixture publisher replaces only HTTP payloads/catalog hashes.
    Minecraft's separate library/assets preparation is outside this regression.
    """

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cache = self.root / "game-cache"
        self.instance = self.root / "instance"
        self.catalog = copy.deepcopy(cleanroom.CATALOG)
        self.payloads = {}

        def artifact(spec, payload):
            spec.update(size=len(payload), sha256=hashlib.sha256(payload).hexdigest())
            self.payloads[spec["url"]] = payload

        universal_path = ("com/cleanroommc/cleanroom/" + self.catalog["loaderVersion"]
                          + "/" + self.catalog["universal"]["name"])
        universal = jar("cleanroom", self.catalog["loaderVersion"])
        artifact(self.catalog["universal"], universal)
        profile = {
            "id": "Cleanroom-" + self.catalog["loaderVersion"],
            "mainClass": "top.outlands.foundation.boot.Foundation",
            "javaVersion": {"majorVersion": 25},
            "libraries": [{
                "name": "com.cleanroommc:cleanroom:" + self.catalog["loaderVersion"] + ":universal",
                "downloads": {"artifact": {"path": universal_path,
                    "url": self.catalog["universal"]["url"], "size": len(universal),
                    "sha1": hashlib.sha1(universal).hexdigest()}},
            }],
        }
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr("version.json", json.dumps(profile))
            archive.writestr("install_profile.json", json.dumps({
                "minecraft": "1.12.2", "cleanroomVersion": self.catalog["loaderVersion"], "processors": []}))
            archive.writestr("maven/" + universal_path, universal)
        artifact(self.catalog["installer"], output.getvalue())
        artifact(self.catalog["celeritas"], jar("celeritas", self.catalog["celeritas"]["version"]))
        for spec in self.catalog["requiredMods"]:
            artifact(spec, jar(spec["id"], spec["version"]))

        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            for name, payload in (("release", 'JAVA_VERSION="25.0.5.1"\n'),
                                  ("bin/java", "verified executable"), ("lib/modules", "verified modules")):
                info = zipfile.ZipInfo("jdk-fixture/" + name)
                info.external_attr = (0o100755 if name == "bin/java" else 0o100644) << 16
                archive.writestr(info, payload)
        runtime = self.catalog["java"]["platforms"]["linux-x64"]
        runtime.update(format="zip", root="jdk-fixture")
        artifact(runtime, output.getvalue())
        self.enterContext(patch.object(cleanroom, "CATALOG", self.catalog))
        self.enterContext(patch.object(pinned_runtime, "platform_id", return_value="linux-x64"))
        self.enterContext(patch.object(game, "_missing_install_file", return_value=None))

    def response(self, url, _hosts, **_kwargs):
        payload = self.payloads[url]
        response = io.BytesIO(payload)
        response.headers = {"Content-Length": str(len(payload))}
        response.getcode = lambda: 200
        return response

    def test_cold_prepare_downloads_every_managed_mod_and_java_through_real_manager(self):
        self.assertFalse(self.cache.exists())
        with patch.object(transfers, "open_https", side_effect=self.response) as http:
            record = cleanroom.prepare(self.cache, self.instance)
        specs = [self.catalog["installer"], *cleanroom.managed_mods()]
        expected_urls = [spec["url"] for spec in specs]
        expected_urls.append(self.catalog["java"]["platforms"]["linux-x64"]["url"])
        self.assertCountEqual([call.args[0] for call in http.call_args_list], expected_urls)
        for spec in specs:
            self.assertTrue(pinned_runtime.verified(self.cache / "cleanroom-objects" / spec["sha256"], spec))
        for spec in cleanroom.managed_mods():
            self.assertTrue(pinned_runtime.verified(self.instance / "mods" / spec["name"], spec))
        self.assertEqual(Path(record["java"]).read_text(), "verified executable")
        receipt = json.loads((self.instance / cleanroom.RECEIPT).read_bytes())
        self.assertEqual({spec["id"] for spec in receipt["components"]}, {"celeritas", "fugue", "scalar"})
        self.assertEqual(json.loads((self.instance / game.STAMP).read_bytes()), record)
        tasks = json.loads((self.cache / "download-cache/tasks.json").read_bytes())
        self.assertEqual(len(tasks), len(expected_urls))
        self.assertTrue(all(task["state"] == "completed" for task in tasks))
        with patch.object(transfers, "open_https", side_effect=AssertionError("warm cache accessed network")):
            self.assertEqual(cleanroom.prepare(self.cache, self.instance), record)

    def test_shared_cache_root_still_rejects_destinations_outside_game_cache(self):
        manager = transfers.TransferManager(self.cache)
        self.addCleanup(manager.close)
        destination = self.root / "outside.jar"
        with patch.object(transfers, "open_https") as http:
            with self.assertRaisesRegex(ValueError, "в данных BlockHarbor"):
                cleanroom._download(self.catalog["celeritas"], destination, manager, lambda _message: None)
        http.assert_not_called()
        self.assertFalse(destination.exists())

    def test_corrupt_cold_managed_mod_cannot_publish_runtime_or_install_stamp(self):
        spec = self.catalog["requiredMods"][-1]
        self.payloads[spec["url"]] = b"x" * spec["size"]
        with patch.object(transfers, "open_https", side_effect=self.response):
            with self.assertRaisesRegex(ValueError, "Контрольная сумма"):
                cleanroom.prepare(self.cache, self.instance)
        self.assertFalse((self.cache / "cleanroom-objects" / spec["sha256"]).exists())
        self.assertFalse((self.instance / cleanroom.RECEIPT).exists())
        self.assertFalse((self.instance / game.STAMP).exists())
        self.assertFalse((self.instance / "mods").exists())


class ProfileTranslationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.profile = {"id": "Cleanroom-0.7.17-alpha", "mainClass": "top.outlands.foundation.boot.Foundation",
                        "javaVersion": {"majorVersion": 25}, "libraries": []}
        for system, arch in [("windows", "x64"), ("windows", "arm64"), ("linux", "x64")]:
            classifier = "natives-" + system + ("-arm64" if arch == "arm64" else "")
            self.profile["libraries"].append({"name": "org.lwjgl:lwjgl:3.4.3", "natives": {system: classifier},
                "rules": [{"action": "allow", "os": {"name": system, "arch": arch}}],
                "downloads": {"classifiers": {classifier: {"url": "https://repo.maven.apache.org/native.jar",
                                                            "sha1": "1" * 40, "size": 100}}}})
        self.catalog = copy.deepcopy(cleanroom.CATALOG)

    def parse(self, platform):
        path = self.root / "installer.jar"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("version.json", json.dumps(self.profile))
            archive.writestr("install_profile.json", json.dumps({"minecraft": "1.12.2",
                              "cleanroomVersion": "0.7.17-alpha", "processors": []}))
        raw = path.read_bytes()
        self.catalog["installer"].update(size=len(raw), sha256=hashlib.sha256(raw).hexdigest())
        with patch.object(cleanroom, "CATALOG", self.catalog):
            return cleanroom.profile_from_installer(path, platform)

    def test_windows_x64_cannot_receive_arm64_or_linux_natives(self):
        profile = self.parse("windows-x64")
        self.assertEqual(len(profile["libraries"]), 1)
        row = profile["libraries"][0]
        self.assertEqual(row["natives"], {"windows": "natives-windows"})
        self.assertNotIn("javaVersion", profile)
        self.assertNotIn("inheritsFrom", profile)
        self.assertEqual(row["downloads"]["classifiers"]["natives-windows"]["path"],
                         "org/lwjgl/lwjgl/3.4.3/lwjgl-3.4.3-natives-windows.jar")

    def test_inherited_profile_is_rejected_instead_of_readding_vanilla_libraries(self):
        self.profile["inheritsFrom"] = "1.12.2"
        with self.assertRaisesRegex(ValueError, "неподдерживаемый компонент"):
            self.parse("linux-x64")

    def test_unknown_library_source_is_rejected_before_download(self):
        self.profile["libraries"][0]["downloads"]["classifiers"]["natives-windows"]["url"] = "https://evil.invalid/native.jar"
        with self.assertRaisesRegex(ValueError, "источник"):
            self.parse("windows-x64")

    def test_library_paths_cannot_escape_cache(self):
        self.profile["libraries"][0]["downloads"]["classifiers"]["natives-windows"]["path"] = "../../outside.jar"
        with self.assertRaisesRegex(ValueError, "путь"):
            self.parse("windows-x64")

    def test_installer_identity_is_checked_independently_of_internal_json(self):
        path = self.root / "untrusted.jar"
        path.write_bytes(b"zip-like publisher-unverified bytes")
        with self.assertRaisesRegex(ValueError, "закреплённому"):
            cleanroom.profile_from_installer(path, "windows-x64")


if __name__ == "__main__":
    unittest.main()
