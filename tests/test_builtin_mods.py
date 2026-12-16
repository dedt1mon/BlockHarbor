"""Original JAR preparation, real loader pins and conservative ownership."""

import hashlib
import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from launcher import aliases, builtin_mods, game, game_wardrobe, lifecycle, modfiles, prism
from launcher import skins


def neoforge_jar(mod_id, version, *, needs_architectury=False):
    descriptor = f'''modLoader="javafml"
loaderVersion="[4,)"
[[mods]]
modId="{mod_id}"
version="{version}"
[[dependencies.{mod_id}]]
modId="minecraft"
type="required"
versionRange="[1.21.1,1.21.2)"
[[dependencies.{mod_id}]]
modId="neoforge"
type="required"
versionRange="[21.1.77,)"
'''
    if needs_architectury:
        descriptor += f'''[[dependencies.{mod_id}]]
modId="architectury"
type="required"
versionRange="[13.0.6,14)"
'''
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("META-INF/neoforge.mods.toml", descriptor)
        if mod_id == "customskinloader":
            archive.writestr("customskinloader/CustomSkinLoader.class", b"fixture")
    return stream.getvalue()


class BuiltinModsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.instance = self.root / "new build"
        self.instance.mkdir()
        self.mods = self.instance / "mods"
        self.mods.mkdir()
        self.blobs = {}
        self.assets = {}
        for mod_id, version in (("architectury", "13.0.12"), ("quickskin", "5.0.2"),
                                ("customskinloader", "15.1")):
            blob = neoforge_jar(mod_id, version, needs_architectury=mod_id == "quickskin")
            asset = aliases.ModRelease(mod_id, frozenset({mod_id}),
                f"https://cdn.modrinth.com/data/fixture/{mod_id}.jar", len(blob), hashlib.sha512(blob).hexdigest())
            self.blobs[asset] = blob
            self.assets[mod_id] = asset
        self.enterContext(patch.object(game_wardrobe, "_QUICKSKIN", self.assets["quickskin"]))
        self.enterContext(patch.object(game_wardrobe, "_ARCHITECTURY", self.assets["architectury"]))
        self.enterContext(patch.object(aliases, "skin_release", return_value=self.assets["customskinloader"]))
        self.download = self.enterContext(patch.object(aliases, "_download", side_effect=self.blobs.__getitem__))
        self.steam = self.enterContext(patch.object(builtin_mods.e4steam, "ensure_if_supported", return_value=[]))
        self.bridge = self.enterContext(patch.object(builtin_mods.room_bridge, "prepare"))
        self.select_pin = self.enterContext(patch.object(builtin_mods.loader_catalog, "latest_neoforge", return_value="21.1.77"))
        self.enterContext(patch.object(game, "install", side_effect=AssertionError("No Minecraft installation during create")))
        self.enterContext(patch.object(game, "_prepare_files", side_effect=AssertionError("No game files during create")))

    def prepare(self):
        return builtin_mods.prepare(self.root, self.instance, "1.21.1", "neoforge")

    def write_asset(self, mod_id, filename=None):
        asset = self.assets[mod_id]
        path = self.mods / (filename or asset.filename)
        path.write_bytes(self.blobs[asset])
        return path

    def read(self, name):
        return json.loads((self.instance / name).read_text("utf-8"))

    def test_prepare_publishes_originals_and_honest_plan_without_game_install(self):
        world = self.instance / "saves/my world/level.dat"
        world.parent.mkdir(parents=True)
        world.write_bytes(b"world must survive")
        result = self.prepare()
        self.assertTrue(result["prepared"])
        self.assertEqual(result["loaderVersion"], "21.1.77")
        self.assertEqual(set(result["files"]), {asset.filename for asset in self.assets.values()})
        self.assertEqual(self.read(builtin_mods.PLAN)["loaderVersion"], "21.1.77")
        self.assertFalse((self.instance / game.STAMP).exists())
        self.assertFalse((self.root / "game-cache/versions").exists())
        self.assertEqual(world.read_bytes(), b"world must survive")
        self.assertFalse((self.instance / "quickskin/uploads").exists(), "preparation must not clear or sync saved skins")
        for asset, blob in self.blobs.items():
            self.assertEqual((self.mods / asset.filename).read_bytes(), blob)
        self.steam.assert_called_once()
        self.bridge.assert_called_once_with(self.instance, "1.21.1", "neoforge")
        self.prepare()
        self.assertEqual(self.download.call_count, 3, "repeat reuses originals")
        self.assertEqual(self.select_pin.call_count, 1, "a new catalog must not silently repin the build")

    def test_existing_user_originals_are_reused_without_claiming_ownership(self):
        user = self.write_asset("customskinloader", "my-csl.jar")
        quickskin = self.write_asset("quickskin", "my-quickskin.jar")
        before = {path.name: path.read_bytes() for path in (user, quickskin)}
        self.prepare()
        self.assertEqual(builtin_mods.managed_files(self.instance, "1.21.1", "neoforge"), {"architectury.jar"})
        self.assertEqual({name: (self.mods / name).read_bytes() for name in before}, before)
        self.download.assert_called_once_with(self.assets["architectury"])

    def test_existing_same_name_modified_file_is_preserved(self):
        path = self.mods / "customskinloader.jar"
        path.write_bytes(b"user contents")
        with self.assertRaisesRegex(skins.SkinError, "занят"):
            self.prepare()
        self.assertEqual(path.read_bytes(), b"user contents")
        self.download.assert_not_called()
        self.assertFalse((self.mods / "quickskin.jar").exists())

    def test_disabled_csl_is_not_reenabled(self):
        disabled = self.write_asset("customskinloader", "my-csl.jar.disabled")
        before = disabled.read_bytes()
        self.assertTrue(self.prepare()["prepared"])
        self.assertEqual(disabled.read_bytes(), before)
        self.assertFalse((self.mods / "customskinloader.jar").exists())
        self.assertTrue((self.mods / "quickskin.jar").exists())
        self.assertNotIn(self.assets["customskinloader"], [call.args[0] for call in self.download.call_args_list])

    def test_disabled_wardrobe_dependency_is_not_reenabled(self):
        disabled = self.write_asset("architectury", "my-api.jar.disabled")
        self.assertTrue(self.prepare()["prepared"])
        self.assertTrue(disabled.is_file())
        self.assertFalse((self.mods / "quickskin.jar").exists())
        self.assertFalse((self.mods / "architectury.jar").exists())
        self.download.assert_called_once_with(self.assets["customskinloader"])

    def test_incompatible_planned_loader_cannot_publish_quickskin(self):
        self.select_pin.return_value = "21.0.90"
        with self.assertRaisesRegex(skins.SkinError, "Для гардероба нужен"):
            self.prepare()
        self.download.assert_not_called()
        self.assertEqual(list(self.mods.iterdir()), [])
        self.assertFalse((self.instance / builtin_mods.PLAN).exists())

    def test_preflight_checks_declared_loader_before_quickskin_publication(self):
        # The top-level catalog accepts 21.1, but these test JARs declare 21.1.77.
        self.select_pin.return_value = "21.1.1"
        with self.assertRaisesRegex(skins.SkinError, "конфликтуют"):
            self.prepare()
        self.assertFalse((self.mods / "quickskin.jar").exists())
        self.assertFalse((self.mods / "architectury.jar").exists())

    def test_actual_loader_checked_again_including_declared_dependency_bound(self):
        self.prepare()
        for pin in (None, "21.0.90", "21.1.1"):
            with self.subTest(pin=pin), self.assertRaises(skins.SkinError):
                builtin_mods.require_loader(self.instance, "1.21.1", "neoforge", pin)
        builtin_mods.require_loader(self.instance, "1.21.1", "neoforge", "21.1.90")
        self.assertTrue((self.mods / "quickskin.jar").is_file(), "guard is read-only and fails the launch")

    def test_plan_alone_guards_interrupted_receipt_write(self):
        self.prepare()
        (self.instance / builtin_mods.RECEIPT).unlink()
        self.assertEqual(builtin_mods.managed_files(self.instance, "1.21.1", "neoforge"), set())
        with self.assertRaises(skins.SkinError):
            builtin_mods.require_loader(self.instance, "1.21.1", "neoforge", "21.0.90")

    def test_installed_pin_has_priority_and_preparation_does_not_rewrite_it(self):
        self.prepare()
        stamp = {"version": "1.21.1", "loader": "neoforge", "loader_version": "21.1.91", "cache": "original"}
        path = self.instance / game.STAMP
        path.write_text(json.dumps(stamp), encoding="utf-8")
        before = path.read_bytes()
        result = self.prepare()
        self.assertEqual(result["loaderVersion"], "21.1.91")
        self.assertEqual(path.read_bytes(), before)

    def test_managed_files_reject_changed_bytes_and_wrong_profile(self):
        self.prepare()
        path = self.mods / "quickskin.jar"
        stamp = path.stat()
        # Preserve size and mtime to exercise change identity rather than size.
        path.write_bytes(bytes(b ^ 1 for b in path.read_bytes()))
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        managed = builtin_mods.managed_files(self.instance, "1.21.1", "neoforge")
        self.assertEqual(managed, {"architectury.jar", "customskinloader.jar"})
        self.assertEqual(builtin_mods.managed_files(self.instance, "1.20.1", "neoforge"), set())

    def test_repeated_badge_checks_reuse_stamp_hash_cache(self):
        self.prepare()
        modfiles.file_hash.cache_clear()
        with patch.object(modfiles.hashlib, "file_digest", wraps=hashlib.file_digest) as digest:
            expected = builtin_mods.managed_files(self.instance, "1.21.1", "neoforge")
            first = digest.call_count
            self.assertEqual(builtin_mods.managed_files(self.instance, "1.21.1", "neoforge"), expected)
            self.assertEqual(digest.call_count, first)
            self.assertEqual(first, 3)

    def test_different_receipt_profile_fails_without_modifying_prior_plan(self):
        self.prepare()
        path = self.instance / builtin_mods.RECEIPT
        record = self.read(builtin_mods.RECEIPT)
        record["version"] = "1.20.1"
        path.write_text(json.dumps(record), encoding="utf-8")
        before = (self.instance / builtin_mods.PLAN).read_bytes()
        with self.assertRaisesRegex(ValueError, "другой сборки"):
            self.prepare()
        self.assertEqual((self.instance / builtin_mods.PLAN).read_bytes(), before)

    def test_cancelled_preparation_does_not_write_any_plan_or_jar(self):
        scope = lifecycle.CancellationScope()
        with lifecycle.bind(scope):
            scope.cancel()
            with self.assertRaises(lifecycle.OperationCancelled):
                self.prepare()
        self.assertEqual(list(self.mods.iterdir()), [])
        self.assertFalse((self.instance / builtin_mods.PLAN).exists())
        self.download.assert_not_called()


class BuiltinPinTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.instance = self.root / "instance"
        self.instance.mkdir()

    def plan(self, loader, pin):
        path = self.instance / builtin_mods.PLAN
        path.write_text(json.dumps({"format": "BlockHarborLoaderPlan/1", "version": "1.20.1",
                                    "loader": loader, "loaderVersion": pin}), encoding="utf-8")
        return path

    def test_direct_installer_uses_planned_fabric_pin(self):
        self.plan("fabric", "0.18.0")
        cache = self.root / "game-cache"
        class ReachedMetadata(Exception):
            pass
        with patch.object(game, "_meta_profile", side_effect=ReachedMetadata) as metadata:
            with self.assertRaises(ReachedMetadata):
                game._install("1.20.1", "fabric", cache, self.instance, lambda _: None, official=True)
        metadata.assert_called_once_with(cache, "1.20.1", "fabric", "0.18.0")

    def test_prism_respects_planned_pin_and_installed_pin_wins(self):
        self.plan("forge", "47.4.28")
        rows = {"net.minecraft": [{"version": "1.20.1"}], prism.LOADER["forge"]: [
            {"version": "47.4.29", "recommended": True}, {"version": "47.4.28"}]}
        with patch.object(prism, "_rows", side_effect=rows.__getitem__):
            self.assertEqual(prism._components(self.instance, "1.20.1", "forge")[-1]["version"], "47.4.28")
            (self.instance / game.STAMP).write_text(json.dumps({"version": "1.20.1", "loader": "forge",
                "loader_version": "1.20.1-47.4.29"}), encoding="utf-8")
            self.assertEqual(prism._components(self.instance, "1.20.1", "forge")[-1]["version"], "47.4.29")

    def test_prism_cannot_silently_substitute_a_different_pin(self):
        self.plan("forge", "47.4.28")
        rows = {"net.minecraft": [{"version": "1.20.1"}], prism.LOADER["forge"]: [{"version": "47.4.29"}]}
        with patch.object(prism, "_rows", side_effect=rows.__getitem__), self.assertRaisesRegex(ValueError, "47.4.28"):
            prism._components(self.instance, "1.20.1", "forge")

    def test_corrupt_plan_is_not_used_as_an_install_success_or_ignored(self):
        path = self.plan("fabric", "0.18.0")
        path.write_text('{"loader": []}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "план"):
            builtin_mods.planned_pin(self.instance, "1.20.1", "fabric")
        self.assertFalse((self.instance / game.STAMP).exists())

    def test_unsupported_pair_leaves_no_new_records_or_network_work(self):
        with patch.object(game, "_meta_profile", side_effect=AssertionError("unexpected resolver")):
            result = builtin_mods.prepare(self.root, self.instance, "1.20.1", "vanilla")
        self.assertFalse(result["supported"])
        self.assertEqual(list(self.instance.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
