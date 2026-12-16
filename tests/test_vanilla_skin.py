import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import zipfile

import minecraft_launcher_lib as mc
from PIL import Image

from launcher import game, product, skin_network, skins, vanilla_skin as vanilla
from launcher.store import Store


class LocalVanillaSkinTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(temporary).resolve()
        self.store = Store(self.root)
        self.cache = self.root / "cache"
        self.instance = self.root / "Сборка = 1"
        self.instance.mkdir()
        self.profile = self.enterContext(patch.object(product, "profile",
            return_value=product.make_identity("development", "4" * 40).profile))
        self.png = skins._encode_png(Image.new("RGBA", (64, 64), (1, 2, 3, 255)))
        self.player_id = game._java_offline_uuid("Steve")

    def test_only_pinned_releases_in_local_development_vanilla(self):
        for version in ("1.0", "1.7.5", "1.7.6", "1.8", "1.16.2", "1.20.2", "1.21.11", "26.4"):
            self.assertTrue(vanilla.supported(version, "vanilla"))
        for version in ("b1.7.3", "a1.2.5", "26.4.1-rc-3", "25w05a", "1.7.11", None):
            self.assertFalse(vanilla.supported(version, "vanilla"))
        for loader in ("fabric", "forge", "quilt", "neoforge", "bta", "cleanroom"):
            self.assertFalse(vanilla.supported("1.16.2", loader))
        self.profile.return_value = product.make_identity("stable").profile
        self.assertFalse(vanilla.supported("1.16.2", "vanilla"))

    def test_local_selection_is_immutable_and_does_not_publish_or_require_mods(self):
        path = self.root / "профиль.png"
        path.write_bytes(self.png)
        with patch.object(skin_network, "synchronize") as publish, patch.object(skin_network.aliases, "ensure_skin_support") as load:
            for mode in ("local", "direct", "prism"):
                reply = skin_network.prepare_player(self.store, self.instance, "1.16.2", "vanilla", "Steve",
                                                    path, "slim", mode=mode)
                if mode == "local":
                    self.assertFalse(reply["shared"])
                    selected = reply["vanilla"]
                else:
                    self.assertNotIn("vanilla", reply)
            path.unlink()
            self.assertEqual((selected.pixels, selected.model), (self.png, "slim"))
            empty = skin_network.prepare_player(self.store, self.instance, "1.16.2", "vanilla", "Steve")
            self.assertNotIn("vanilla", empty)
            self.assertEqual(list(self.instance.iterdir()), [])
            publish.assert_not_called()
            load.assert_not_called()

    def test_game_uses_relative_per_run_agent_and_exact_stable_texture(self):
        record = {"id": "1.16.2", "version": "1.16.2", "loader": "vanilla", "cache": str(self.cache)}
        with (patch.object(game, "_record", return_value=record), patch.object(mc.natives, "extract_natives"),
              patch.object(game, "_minecraft_command", return_value=["java", "-Xmx2G", "test.Game"]),
              patch.object(subprocess, "Popen") as launch):
            def verify_before_spawn(command, **kwargs):
                if command[1].startswith("-javaagent:"):
                    native = self.instance / command[1].split("=", 1)[0].removeprefix("-javaagent:")
                    self.assertEqual(native.read_bytes(), vanilla._AGENT.read_bytes())
                return launch.return_value
            launch.side_effect = verify_before_spawn
            local = vanilla.capture(self.png, "slim")
            game.launch_local(self.cache, self.instance, "Steve", vanilla_skin=local)
            game.launch_local(self.cache, self.instance, "Alex", vanilla_skin=local)
            first, second = [call.args[0][1] for call in launch.call_args_list]
            self.assertNotEqual(first, second)
            self.assertTrue(first.startswith("-javaagent:.blockharbor-natives"))
            self.assertTrue(first.isascii())
            self.assertIn(str(game.UUID(self.player_id)), first)
            self.assertNotIn(str(game.UUID(self.player_id)), second)
            self.assertIn(":slim:", first)
            self.assertIn(":ekk:", first)
            key = first.split("=")[1].split(":")[2]
            slot = hashlib.sha1(key.encode("utf-16le")).hexdigest()
            self.assertEqual((self.cache / "assets/skins" / slot[:2] / slot).read_bytes(), self.png)
            self.assertNotEqual(first.split("=")[0], second.split("=")[0])
            game.launch_local(self.cache, self.instance, "Steve")
            self.assertEqual(launch.call_args.args[0], ["java", "-Xmx2G", "test.Game"])
            record["loader"] = "fabric"
            game.launch_local(self.cache, self.instance, "Steve", vanilla_skin=local)
            self.assertEqual(launch.call_args.args[0], ["java", "-Xmx2G", "test.Game"])

    def test_language_switch_without_steam_or_personal_skin_does_not_enable_skin_exchange(self):
        for version in ("1.12", "1.16.2"):
            client = self.cache / "versions" / version / (version + ".jar")
            client.parent.mkdir(parents=True)
            client.write_bytes(b"client")
            record = {"id": version, "version": version, "loader": "vanilla", "cache": str(self.cache)}
            with (patch.object(game, "_record", return_value=record), patch.object(mc.natives, "extract_natives"),
                  patch.object(game, "_minecraft_command", return_value=["java", "test.Game"]),
                  patch("launcher.steam_lan.eligible", return_value=False), patch.object(subprocess, "Popen") as launch):
                game.launch_local(self.cache, self.instance, "Steve")
                game.launch(self.cache, self.instance, {"name": "Steve", "id": "a"*32, "access_token": "sample"})
                for call in launch.call_args_list:
                    args = call.args[0]
                    self.assertEqual(len(args), 3)
                    self.assertTrue(args[1].endswith("bh-skin.jar=language-" + version))
                    self.assertNotIn("sample", args[1])
                    self.assertNotIn("Steve", args[1])

    def test_per_name_era_has_an_isolated_64x32_copy_and_no_shared_cache(self):
        native = self.instance / ".blockharbor-natives/launch-classic"
        native.mkdir(parents=True)
        option = vanilla.argument(self.cache, self.instance, native, "1.0", self.player_id,
                                  vanilla.capture(self.png, "slim"))
        self.assertTrue(option.startswith("-javaagent:"))
        png = (native / "bh-skin.png").read_bytes()
        self.assertEqual(skins._load_skin(png).size, (64, 32))
        self.assertIn(hashlib.sha256(png).hexdigest(), option)
        self.assertFalse(self.cache.exists())

    def test_1_21_1_with_execution_factory_and_paused_friends(self):
        lease = MagicMock()
        prepared = game.PreparedLaunch(self.cache, self.instance, "1.21.1", "1.21.1", "vanilla", None)
        with (patch.object(mc.natives, "extract_natives"),
              patch.object(game, "_minecraft_command", return_value=["java", "-Xmx2G", "test.Game"]),
              patch.object(subprocess, "Popen") as launch):
            game.launch_local(self.cache, self.instance, "Steve", prepared=prepared, execution_factory=lambda: lease,
                              vanilla_skin=vanilla.capture(self.png, "classic"))
            lease.abort_before_spawn.assert_called_once()
            self.assertTrue(launch.call_args.args[0][1].startswith("-javaagent:"))

    def test_old_forge_uses_the_minecraft_release_for_the_worker_name(self):
        self.assertEqual(vanilla.LEGACY_FORGE, {"1.5.2", "1.6.1", "1.6.2", "1.6.4", "1.7.2", "1.7.10"})
        for v in ("1.5.1", "1.6.3", "1.7.10-pre4", "1.8", "26.4"):
            self.assertFalse(vanilla.supported(v, "forge"))
        for v in vanilla.LEGACY_FORGE:
            with self.subTest(v=v):
                selected = skin_network.prepare_player(self.store, self.instance, v, "forge",
                                                       "Steve", self.png, "classic", mode="local")
                self.assertFalse(selected["shared"])
                record = {"id": v + "-forge", "version": v, "loader": "forge", "cache": str(self.cache)}
                with (patch.object(game, "_record", return_value=record), patch.object(mc.natives, "extract_natives"),
                      patch.object(game, "_minecraft_command", return_value=["java", "-Xmx2G", "test.Game"]),
                      patch.object(subprocess, "Popen") as launch):
                    game.launch_local(self.cache, self.instance, "Steve", vanilla_skin=selected["vanilla"])
                option = launch.call_args.args[0][1]
                self.assertTrue(option.endswith(":" + vanilla._CATALOG["releases"][v]["sha256"] + ":forge"))
                self.assertTrue(option.startswith("-javaagent:"))
        self.profile.return_value = product.get_profile("stable")
        self.assertFalse(vanilla.supported("1.7.10", "forge"))

    def test_cache_format_and_user_files(self):
        key = vanilla._cache_texture(self.cache, "1.7.10", self.png)
        path = self.cache / "assets/skins" / key[:2] / key
        self.assertEqual(skins._load_skin(path).size, (64, 32))
        path.write_bytes(b"other")
        with self.assertRaises(skins.SkinError):
            vanilla._cache_texture(self.cache, "1.7.10", self.png)
        self.assertEqual(path.read_bytes(), b"other")

    def test_redirected_cache_and_corrupt_agent_are_not_used(self):
        self.cache.mkdir()
        try:
            (self.cache / "assets").symlink_to(self.instance, target_is_directory=True)
        except OSError:
            self.skipTest("symlinks not permitted")
        with self.assertRaises(skins.SkinError):
            vanilla._cache_texture(self.cache, "1.16.2", self.png)
        self.assertEqual(list(self.instance.iterdir()), [])
        run = self.instance / ".blockharbor-natives/launch-test"
        run.mkdir(parents=True)
        fake = self.root / "other.jar"
        fake.write_bytes(b"X" * vanilla._CATALOG["size"])
        with patch.object(vanilla, "_AGENT", fake), self.assertRaises(skins.SkinError):
            vanilla.argument(self.cache, self.instance, run, "1.16.2", self.player_id, vanilla.capture(self.png, "classic"))
        self.assertEqual(list(run.iterdir()), [])

    def test_bundled_agent_contains_only_the_adapter_and_private_asm(self):
        record = vanilla._CATALOG
        self.assertEqual(vanilla._AGENT.stat().st_size, record["size"])
        self.assertEqual(hashlib.sha256(vanilla._AGENT.read_bytes()).hexdigest(), record["sha256"])
        for file, pin in record["sourceSha256"].items():
            self.assertEqual(hashlib.sha256((Path(__file__).resolve().parents[1] / file).read_bytes()).hexdigest(), pin)
        stable = json.loads((Path(vanilla.__file__).with_name("minecraft_releases.json")).read_bytes())
        self.assertEqual(set(record["releases"]), set(stable))
        for version, pin in record["releases"].items():
            self.assertRegex(version, r"^\d+\.\d+(?:\.\d+)?$")
            self.assertRegex(pin["sha256"], r"^[0-9a-f]{64}$")
            self.assertRegex(pin["class"], r"^(?:[a-z]{2,4}(?:\$3)?|net/minecraft/client/resources/SkinManager)$")
        with zipfile.ZipFile(vanilla._AGENT) as jar:
            self.assertIn("META-INF/ASM-LICENSE.txt", jar.namelist())
            for member in jar.namelist():
                self.assertTrue(member.startswith(("bhv/skinpatch/asm/", "blockharbor/skin/", "META-INF/")))
