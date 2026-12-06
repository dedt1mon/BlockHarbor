import hashlib
import io
import json
import shutil
import tempfile
import unittest
import uuid
import zipfile
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from launcher import aliases, game_wardrobe, modfiles, skin_components, skin_sync, skins


def fabric_jar(mid, version, *, depends=None, breaks=None):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr(zipfile.ZipInfo("fabric.mod.json", date_time=(2020, 1, 1, 0, 0, 0)), json.dumps({"schemaVersion": 1, "id": mid,
            "version": version, "depends": depends or {}, "breaks": breaks or {}}))
    return output.getvalue()


def asset(mid, version, *, depends=None):
    raw = fabric_jar(mid, version, depends=depends)
    return aliases.ModRelease(mid, frozenset({mid}),
        f"https://cdn.modrinth.com/data/test/{mid}.jar", len(raw), hashlib.sha512(raw).hexdigest()), raw


class SkinComponentRangeTests(unittest.TestCase):
    def test_fabric_empty_prerelease_and_neoforge_beta_bounds(self):
        # Fabric's documented trailing '-' and real NeoForge/Architectury pins:
        # https://docs.fabricmc.net/develop/loader/fabric-mod-json#version-ranges
        # https://docs.minecraftforge.net/en/latest/gettingstarted/versioning/
        cases = [
            ("1.21.10", ">=1.21.10- <1.21.11-", True),
            ("1.21.11", ">=1.21.10- <1.21.11-", False),
            ("1.19.2", ">1.19-alpha.22.15.a", True),
            ("26.1", "~26.1-", True),
            ("26.2", "~26.1-", False),
            ("21.1.77", "[21.0.110-beta,)", True),
            ("21.2.1-beta", "[21.2,)", True),
            ("21.2.0-beta", "[21.2,)", False),
            ("20.6.97-beta", "[20.6.98-beta,)", False),
            ("20.6.98", "[20.6.98-beta,)", True),
            ("21.1-custom", "[21.1,)", None),
            ("unknown", ">=0.16.0", None),
        ]
        for version, bound, expected in cases:
            with self.subTest(version=version, bound=bound):
                self.assertIs(skin_components.stable_match(version, (bound,)), expected)

    def test_catalog_distinguishes_real_menus_commands_and_unsupported_loaders(self):
        targets = set(skin_components.CATALOG["quickskin"]) | set(skin_sync._CATALOG)
        self.assertEqual(len(targets), 48)
        modes = [game_wardrobe.interaction(version, loader) for loader, version in
                 (key.split("/") for key in targets)]
        self.assertEqual(modes.count("menu"), 40)
        self.assertEqual(modes.count("commands"), 8)
        self.assertEqual(game_wardrobe.provider("1.20.1", "fabric"), "quickskin")
        self.assertEqual(game_wardrobe.interaction("1.20.2", "fabric"), "menu")
        self.assertEqual(game_wardrobe.interaction("1.20.2", "forge"), "commands")
        for loader in ("vanilla", "quilt", "cleanroom", "bta"):
            self.assertIsNone(game_wardrobe.provider("1.20.1", loader))
        self.assertEqual(skin_components.CATALOG["sources"]["liveGameAcceptance"], "NOT_RUN")


class SkinComponentTransactionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.instance = self.root / "instance"
        self.mods = self.instance / "mods"
        self.mods.mkdir(parents=True)
        self.api, api_blob = asset("fabric-api", "0.92.6+1.20.1", depends={"minecraft": "~1.20.1", "fabricloader": ">=0.14.9"})
        self.arch, arch_blob = asset("architectury", "9.2.14", depends={"minecraft": "~1.20.1", "fabric-api": "*"})
        self.quick, quick_blob = asset("quickskin", "5.0.2", depends={"minecraft": "=1.20.1", "fabricloader": ">=0.17.0", "fabric-api": "*", "architectury": ">=9.2.14"})
        self.assets = (self.api, self.arch, self.quick)
        self.blobs = dict(zip(self.assets, (api_blob, arch_blob, quick_blob)))
        self.bounds = {"fabric-api": ("*",), "architectury": (">=9.2.14",)}
        self.download = self.enterContext(patch.object(aliases, "_download", side_effect=self.blobs.__getitem__))

    def ensure(self, **kwargs):
        return skin_components.ensure(self.instance, "1.20.1", "fabric", self.assets,
            install=True, loader_version="0.18.0", dependency_bounds=self.bounds,
            conflicts=frozenset({"skinss"}), **kwargs)

    def test_all_required_files_publish_and_offline_repeat_reuses_them(self):
        user = self.mods / "my-content.jar"
        user.write_bytes(fabric_jar("user_content", "1.0", depends={"architectury": ">=9.2.14"}))
        original = user.read_bytes()
        self.assertEqual(len(self.ensure()), 3)
        self.assertEqual(self.download.call_count, 3)
        self.assertEqual(user.read_bytes(), original)
        self.ensure()
        self.assertEqual(self.download.call_count, 3)

    def test_existing_fabric_api_for_other_minecraft_is_preserved_and_rejected(self):
        user = self.mods / "my-api.jar"
        user.write_bytes(fabric_jar("fabric-api", "99.0.0", depends={"minecraft": "1.21.1"}))
        original = user.read_bytes()
        with self.assertRaisesRegex(skins.SkinError, "существующий файл"):
            self.ensure()
        self.assertEqual(user.read_bytes(), original)
        self.download.assert_not_called()

    def test_newer_declared_compatible_user_api_is_reused(self):
        user = self.mods / "my-api.jar"
        user.write_bytes(fabric_jar("fabric-api", "0.99.1+1.20.1", depends={"minecraft": ">=1.20.1- <1.20.2-"}))
        original = user.read_bytes()
        self.ensure()
        self.assertEqual(user.read_bytes(), original)
        self.assertEqual(self.download.call_count, 2)
        self.assertFalse((self.mods / self.api.filename).exists())

    def test_reverse_dependency_on_older_architectury_blocks_entire_transaction(self):
        user = self.mods / "needs-older-api.jar"
        user.write_bytes(fabric_jar("user_content", "1.0", depends={"architectury": "<9.2.14"}))
        original = user.read_bytes()
        with self.assertRaisesRegex(skins.SkinError, "конфликтуют"):
            self.ensure()
        self.assertEqual({p.name for p in self.mods.glob("*.jar")}, {user.name})
        self.assertEqual(user.read_bytes(), original)

    def test_user_declared_breaks_selector_blocks_entire_transaction(self):
        user = self.mods / "another-renderer.jar"
        user.write_bytes(fabric_jar("other_renderer", "1.0", breaks={"quickskin": "*"}))
        with self.assertRaisesRegex(skins.SkinError, "конфликтуют"):
            self.ensure()
        self.assertEqual({p.name for p in self.mods.glob("*.jar")}, {user.name})

    def test_new_unknown_required_dependency_is_not_silently_ignored(self):
        broken, raw = asset("quickskin", "5.0.2", depends={"missing_runtime": "*"})
        self.blobs[broken] = raw
        self.assets = (self.api, self.arch, broken)
        with self.assertRaisesRegex(skins.SkinError, "дополнительную зависимость"):
            self.ensure()
        self.assertEqual(list(self.mods.glob("*.jar")), [])

    def test_mod_changed_during_download_prevents_publication(self):
        user = self.mods / "user.jar"
        user.write_bytes(fabric_jar("user", "1"))
        def fetch(item):
            user.write_bytes(fabric_jar("user", "2"))
            return self.blobs[item]
        self.download.side_effect = fetch
        with self.assertRaisesRegex(skins.SkinError, "изменились"):
            self.ensure()
        self.assertEqual({p.name for p in self.mods.glob("*.jar")}, {user.name})
        self.assertEqual(user.read_bytes(), fabric_jar("user", "2"))

    def test_unknown_loader_and_old_loader_do_not_download_or_install(self):
        with patch.object(game_wardrobe, "_quickskin_assets", return_value=(self.assets, self.bounds)):
            for pin in (None, "0.16.14", "unverified-build"):
                with self.subTest(loader=pin), self.assertRaises(skins.SkinError):
                    game_wardrobe.sync(self.root, self.instance, "1.20.1", "fabric", [],
                                       install=True, loader_version=pin)
        self.download.assert_not_called()
        self.assertEqual(list(self.mods.glob("*.jar")), [])


class SkinComponentMigrationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.instance = self.root / "instance"
        self.mods = self.instance / "mods"
        self.mods.mkdir(parents=True)
        self.api, api_raw = asset("fabric-api", "0.92.6+1.20.1", depends={"minecraft": "1.20.1"})
        self.arch, arch_raw = asset("architectury", "9.2.14", depends={"minecraft": "1.20.1"})
        self.quick, quick_raw = asset("quickskin", "5.0.2", depends={"minecraft": "1.20.1", "architectury": ">=9.2.14", "fabric-api": "*"})
        self.blobs = {self.api: api_raw, self.arch: arch_raw, self.quick: quick_raw}
        self.download = self.enterContext(patch.object(aliases, "_download", side_effect=self.blobs.__getitem__))
        self.enterContext(patch.object(game_wardrobe, "_quickskin_assets", return_value=(
            (self.api, self.arch, self.quick), {"fabric-api": ("*",), "architectury": (">=9.2.14",)})))
        release = skin_components.release
        self.enterContext(patch.object(skin_components, "release", side_effect=lambda key:
            self.api if key == "fabric-api/1.20.1" else release(key)))
        (self.mods / self.api.filename).write_bytes(api_raw)
        legacy = skin_sync._CATALOG["fabric/1.20.1"]
        self.legacy = self.mods / legacy["file"]
        shutil.copyfile(skin_sync._BUNDLED / legacy["file"], self.legacy)
        self.legacy_bytes = self.legacy.read_bytes()
        self.marker = self.instance / game_wardrobe._MARKER
        self.record = {"schema": 1, "provider": "skinss", "version": "1.20.1", "loader": "fabric",
            "directory": "config/skinss/skin", "receivers": [self.legacy.name], "files": {}}
        self.marker.write_text(json.dumps(self.record))

    def sync(self, **kwargs):
        return game_wardrobe.sync(self.root, self.instance, "1.20.1", "fabric", [], **kwargs)

    def snapshot(self):
        return {p.name: p.read_bytes() for p in self.mods.iterdir() if p.is_file()}

    def test_proven_owned_skinss_is_backed_up_and_only_one_selector_stays_active(self):
        world = self.instance / "saves/world/level.dat"
        world.parent.mkdir(parents=True)
        world.write_bytes(b"unchanged world")
        result = self.sync(install=True, loader_version="0.18.0")
        self.assertTrue(result["ready"])
        self.assertEqual(result["provider"], "quickskin")
        self.assertFalse(self.legacy.exists())
        self.assertEqual(self.legacy.with_name(self.legacy.name + ".disabled").read_bytes(), self.legacy_bytes)
        self.assertEqual(world.read_bytes(), b"unchanged world")
        ids = [modfiles.mod_info(p, modfiles.file_stamp(p))[0] for p in self.mods.glob("*.jar")]
        self.assertFalse(any("skinss" in row for row in ids))
        self.assertEqual(sum("quickskin" in row for row in ids), 1)

    def test_selected_user_skin_is_copied_with_its_model_without_changing_original_config(self):
        directory = self.instance / "config/skinss/skin"
        directory.mkdir(parents=True)
        png = io.BytesIO()
        Image.new("RGBA", (64, 64), "blue").save(png, "PNG")
        (directory / "my-choice.png").write_bytes(png.getvalue())
        settings = directory.parent / "settings.json"
        settings.write_text(json.dumps({"selectedSkin": "my-choice.png", "skinModel": "slim", "custom": "keep"}))
        original = settings.read_bytes()
        player = str(uuid.uuid4())
        self.sync(install=True, loader_version="0.18.0", player_name="Player", player_id=player)
        self.assertEqual(settings.read_bytes(), original)
        self.assertEqual((directory / "my-choice.png").read_bytes(), png.getvalue())
        imported = next((self.instance / "quickskin/uploads/skins").glob("*.png"))
        checksum = "sha256-" + hashlib.sha256(imported.read_bytes()).hexdigest()
        quick = json.loads((self.instance / "config/quickskin-client.json").read_text())
        models = json.loads((self.instance / "config/skin-preferences.json").read_text())
        self.assertEqual(quick["accountSkins"]["skins"][player + ":Player"], checksum)
        self.assertEqual(models["preferences"][checksum]["modelType"], "slim")

    def test_live_sync_keeps_old_receiver_and_does_not_require_loader_record(self):
        result = self.sync(running=True)
        self.assertTrue(result["ready"])
        self.assertEqual(result["provider"], "skinss")
        self.assertEqual(self.legacy.read_bytes(), self.legacy_bytes)
        self.assertFalse((self.mods / self.quick.filename).exists())
        self.download.assert_not_called()

    def test_hash_without_ownership_and_wrong_receipt_never_authorize_migration(self):
        for record in (None, {**self.record, "version": "1.20.2"}, {**self.record, "receivers": ["other.jar"]}):
            with self.subTest(record=record):
                if self.marker.exists():
                    self.marker.unlink()
                if record:
                    self.marker.write_text(json.dumps(record))
                before = self.snapshot()
                with self.assertRaisesRegex(skins.SkinError, "другой селектор"):
                    self.sync(install=True, loader_version="0.18.0")
                self.assertEqual(self.snapshot(), before)
        self.download.assert_not_called()

    def test_existing_backup_name_is_preserved_and_prevents_migration(self):
        backup = self.legacy.with_name(self.legacy.name + ".disabled")
        backup.write_bytes(b"owner backup")
        before = self.snapshot()
        with self.assertRaisesRegex(skins.SkinError, "безопасно сохранить"):
            self.sync(install=True, loader_version="0.18.0")
        self.assertEqual(self.snapshot(), before)
        self.download.assert_not_called()

    def test_publication_failure_restores_legacy_and_removes_only_new_verified_files(self):
        before = self.snapshot()
        publish = modfiles.publish_new
        def fail_last(source, target):
            if target.name == self.quick.filename:
                raise OSError("simulated storage failure")
            return publish(source, target)
        with patch.object(modfiles, "publish_new", side_effect=fail_last):
            with self.assertRaisesRegex(OSError, "storage failure"):
                self.sync(install=True, loader_version="0.18.0")
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(json.loads(self.marker.read_text()), self.record)

    def test_bad_native_selection_aborts_before_retiring_owned_jar(self):
        settings = self.instance / "config/skinss/settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({"selectedSkin": "../../elsewhere.png"}))
        before = self.snapshot()
        with self.assertRaisesRegex(skins.SkinError, "Прежний компонент"):
            self.sync(install=True, loader_version="0.18.0")
        self.assertEqual(self.snapshot(), before)
        self.download.assert_not_called()

    def test_skinss_1218_boolean_slim_field_is_preserved(self):
        directory = self.instance / "config/skinss/skin"
        directory.mkdir(parents=True)
        png = io.BytesIO()
        Image.new("RGBA", (64, 64), "blue").save(png, "PNG")
        (directory / "selected.png").write_bytes(png.getvalue())
        (directory.parent / "settings.json").write_text(json.dumps({"selectedSkin": "selected.png", "slim": True}))
        _, (_, _, model) = game_wardrobe._skinss_selection(self.instance)
        self.assertEqual(model, "slim")


if __name__ == "__main__":
    unittest.main()
