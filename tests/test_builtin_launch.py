"""Play repairs absent dependencies before enforcing the actual loader guard."""

import hashlib
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import minecraft_launcher_lib as mc

from launcher import aliases, builtin_mods, e4steam, game, game_wardrobe, prism, room_bridge, skin_network
from main import App
from tests.test_builtin_mods import neoforge_jar


class BuiltinLaunchTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.app = App(self.root)
        self.addCleanup(self.app.close)
        self.app.store.set_many({"mode": "local", "nickname": "FixturePlayer", "memory": "4096"})
        self.pid = self.app.store.create("Prepared wardrobe", "1.21.1", "neoforge")
        self.folder = self.app.store.folder(self.pid)
        self.assets, self.blobs = {}, {}
        for mod_id, version in (("architectury", "13.0.12"), ("quickskin", "5.0.2")):
            raw = neoforge_jar(mod_id, version, needs_architectury=mod_id == "quickskin")
            asset = aliases.ModRelease(mod_id, frozenset({mod_id}),
                f"https://cdn.modrinth.com/data/fixture/{mod_id}.jar", len(raw), hashlib.sha512(raw).hexdigest())
            self.assets[mod_id], self.blobs[asset] = asset, raw
        self.enterContext(patch.object(game_wardrobe, "_QUICKSKIN", self.assets["quickskin"]))
        self.enterContext(patch.object(game_wardrobe, "_ARCHITECTURY", self.assets["architectury"]))
        self.enterContext(patch.object(aliases, "skin_release", return_value=None))
        self.download = self.enterContext(patch.object(aliases, "_download", side_effect=self.blobs.__getitem__))
        self.enterContext(patch.object(e4steam, "ensure_if_supported", return_value=[]))
        self.enterContext(patch.object(room_bridge, "prepare"))
        self.enterContext(patch.object(skin_network, "prepare_player"))
        self.enterContext(patch.object(skin_network, "enforce_privacy"))
        with patch.object(builtin_mods.loader_catalog, "latest_neoforge", return_value="21.1.77"):
            builtin_mods.prepare(self.root, self.folder, "1.21.1", "neoforge")
        self.actual_pin = "21.1.77"
        self.enterContext(patch.object(game, "install", side_effect=self.install_metadata))
        self.enterContext(patch.object(game, "_minecraft_command", return_value=["fixture-java", "fixture.Main"]))
        self.enterContext(patch.object(mc.natives, "extract_natives"))
        self.download.reset_mock()

    def install_metadata(self, version, loader, cache, folder, status):
        installed = "neoforge-" + self.actual_pin
        game._atomic_json(folder / game.STAMP, {"id": installed, "version": version,
            "loader": loader, "loader_version": self.actual_pin, "cache": str(cache.resolve())})
        return installed

    def play(self):
        response = self.app.action("play", {"id": self.pid})
        self.assertIn("job", response)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            result = self.app.job_snapshot()
            if result["id"] == response["job"] and not result["busy"]:
                return result
            time.sleep(0.01)
        self.fail("Play job did not finish")

    def test_play_restores_missing_dependency_before_starting_java(self):
        dependency = self.folder / "mods" / self.assets["architectury"].filename
        dependency.unlink()
        child = Mock(pid=None)
        child.poll.return_value = child.wait.return_value = 0

        def spawn(command, **kwargs):
            self.assertEqual(command[0], "fixture-java")
            self.assertEqual(dependency.read_bytes(), self.blobs[self.assets["architectury"]])
            return child

        with patch.object(game.subprocess, "Popen", side_effect=spawn) as popen:
            result = self.play()
        self.assertTrue(result["ok"], result)
        popen.assert_called_once()
        self.download.assert_called_once_with(self.assets["architectury"])
        self.assertEqual((self.folder / "mods" / self.assets["quickskin"].filename).read_bytes(),
                         self.blobs[self.assets["quickskin"]])

    def test_optional_loader_warning_still_blocks_java_and_prism_processes(self):
        self.actual_pin = "21.0.90"
        original_hook = self.app.experience.prepare_game_wardrobe
        outcomes = []

        def observe_hook(*args, **kwargs):
            result = original_hook(*args, **kwargs)
            outcomes.append(result)
            return result

        for mode in ("local", "prism"):
            with self.subTest(mode=mode):
                self.app.store.set("mode", mode)
                outcomes.clear()
                with (
                    patch.object(self.app.experience, "prepare_game_wardrobe", side_effect=observe_hook) as hook,
                    patch.object(game, "launch_local", wraps=game.launch_local) as java,
                    patch.object(prism.sys, "platform", "win32"),
                    patch.object(prism, "_engine", return_value=self.root / "prism.exe"),
                    patch.object(prism, "_instance", return_value="fixture"),
                    patch.object(prism, "_prepared_loader_version", return_value=self.actual_pin),
                    patch.object(game.subprocess, "Popen") as popen,
                ):
                    result = self.play()
                self.assertFalse(result["ok"], result)
                self.assertIn("Для гардероба нужен", result["message"])
                hook.assert_called_once()
                self.assertFalse(outcomes[0]["ready"])
                self.assertIn("warning", outcomes[0])
                java.assert_not_called()
                popen.assert_not_called()
        self.download.assert_not_called()


if __name__ == "__main__":
    unittest.main()
