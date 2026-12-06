"""Public Steam gate, preserved legacy files and the normal GUI recovery path."""

import io
import json
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

from launcher import game, steam_release
from main import App


def mod_jar(mod_id, descriptor="fabric.mod.json"):
    data = io.BytesIO()
    if descriptor.endswith(".toml"):
        metadata = f'[[mods]]\nmodId="{mod_id}"\nversion="1"\n'
    elif descriptor == "quilt.mod.json":
        metadata = json.dumps({"quilt_loader": {"id": mod_id, "version": "1"}})
    else:
        metadata = json.dumps({"id": mod_id, "version": "1", "schemaVersion": 1})
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr(descriptor, metadata)
    return data.getvalue()


class LegacySteamDetectionTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.mods = self.folder / "mods"
        self.mods.mkdir()

    def test_renamed_legacy_mods_are_identified_across_supported_descriptors(self):
        for descriptor in ("fabric.mod.json", "quilt.mod.json", "META-INF/mods.toml", "META-INF/neoforge.mods.toml"):
            for mod_id in steam_release.LEGACY_IDS:
                with self.subTest(descriptor=descriptor, mod_id=mod_id):
                    target = self.mods / "user-renamed.jar"
                    raw = mod_jar(mod_id, descriptor)
                    target.write_bytes(raw)
                    status = steam_release.legacy_status(self.folder, "fabric")
                    self.assertTrue(status["blocked"])
                    self.assertEqual(status["files"], [target.name])
                    with self.assertRaisesRegex(ValueError, "user-renamed.jar"):
                        steam_release.require_safe_launch(self.folder, "fabric")
                    self.assertEqual(target.read_bytes(), raw)

    def test_disabled_legacy_and_unrelated_fabric_api_are_preserved_and_allowed(self):
        entries = {
            "retired.jar.disabled": mod_jar("e4steam"),
            "fabric-api.jar": mod_jar("fabric-api"),
            "e4steam-guide.jar": mod_jar("user_guide"),
            "unrelated.jar": b"unrelated user bytes",
        }
        for name, raw in entries.items():
            (self.mods / name).write_bytes(raw)
        steam_release.require_safe_launch(self.folder, "fabric")
        self.assertFalse(steam_release.legacy_status(self.folder, "fabric")["detected"])
        self.assertEqual({p.name:p.read_bytes() for p in self.mods.iterdir()}, entries)

    def test_vanilla_does_not_load_the_mods_directory(self):
        (self.mods / "old.jar").write_bytes(mod_jar("e4steam"))
        status = steam_release.legacy_status(self.folder, "vanilla")
        self.assertTrue(status["detected"])
        self.assertFalse(status["blocked"])
        steam_release.require_safe_launch(self.folder, "vanilla")

    def test_redirected_mod_is_not_read_or_modified(self):
        target = self.folder / "outside.jar"
        raw = mod_jar("e4steam")
        target.write_bytes(raw)
        try:
            (self.mods / "redirected.jar").symlink_to(target)
        except OSError:
            self.skipTest("symlink unavailable")
        with self.assertRaises(ValueError):
            steam_release.require_safe_launch(self.folder, "fabric")
        self.assertEqual(target.read_bytes(), raw)


class PublicSteamLaunchTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("launcher.aliases.ensure_skin_support"))
        self.enterContext(patch("main.skin_network.prepare_player"))
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.app = App(root)
        self.addCleanup(self.app.close)
        self.enterContext(patch.object(self.app.experience, "prepare_game_wardrobe"))

    def finish(self, response):
        if "job" not in response:
            return response
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            result = self.app.job_snapshot()
            if result["id"] == response["job"] and not result["busy"]:
                return result
            time.sleep(0.01)
        self.fail("launch job did not finish")

    def test_empty_state_always_has_public_release_gate(self):
        state = self.app.state()["steam"]
        for key in ("available", "supported", "installed", "canEnable", "productionReady"):
            self.assertIs(state[key], False)
        self.assertEqual(state["reason"], steam_release.REASON)
        self.assertEqual(state["twoClientAcceptance"], "NOT_RUN")
        self.assertTrue(state["canContinue"])
        self.assertFalse(state["legacyStatus"]["detected"])

    def test_legacy_launch_is_blocked_then_gui_disable_allows_each_launch_mode(self):
        for mode in ("local", "direct", "prism"):
            with self.subTest(mode=mode):
                pid = self.app.store.create(mode, "1.20.1", "fabric")
                folder = self.app.store.folder(pid)
                self.app.store.set("mode", mode)
                self.app.account = {"name":"Player", "id":"player-id"}
                files = {
                    "renamed-core.jar": mod_jar("e4steam"),
                    "renamed-addon.jar": mod_jar("e4steam_public_servers"),
                    "room-status.jar": mod_jar("blockharbor_room_status"),
                    "fabric-api.jar": mod_jar("fabric-api"),
                }
                for name, raw in files.items():
                    (folder / "mods" / name).write_bytes(raw)
                child = Mock()
                child.poll.return_value = 0
                with (
                    patch.object(game, "install") as install,
                    patch.object(game, "launch_local", return_value=child) as local,
                    patch.object(game, "launch", return_value=child) as direct,
                    patch("launcher.prism.launch", return_value=child) as prism,
                ):
                    blocked = self.finish(self.app.action("play", {"id":pid}))
                    self.assertFalse(blocked["ok"], blocked)
                    for name in files.keys() - {"fabric-api.jar"}:
                        self.assertIn(name, blocked["message"])
                    self.assertIn("Содержимое → Моды", blocked["message"])
                    install.assert_not_called()
                    local.assert_not_called()
                    direct.assert_not_called()
                    prism.assert_not_called()
                    self.assertEqual({p.name:p.read_bytes() for p in (folder / "mods").iterdir()}, files)
                    state = self.app.state()
                    names = state["steam"]["legacyStatus"]["files"]
                    self.assertEqual(set(names), files.keys() - {"fabric-api.jar"})
                    self.assertFalse(any(row["managed"] for row in state["contents"]["mods"]))
                    result = self.app.action("careToggle", {"id":pid, "kind":"mods", "names":names, "enabled":False})
                    self.assertTrue(result["ok"], result)
                    self.assertFalse(self.app.state()["steam"]["legacyStatus"]["blocked"])
                    played = self.finish(self.app.action("play", {"id":pid}))
                    self.assertTrue(played["ok"], played)
                    {"local":local, "direct":direct, "prism":prism}[mode].assert_called_once()
                for name, raw in files.items():
                    target = folder / "mods" / (name if name == "fabric-api.jar" else name + ".disabled")
                    self.assertEqual(target.read_bytes(), raw)

    def test_actual_isolated_run_is_checked_before_java_launch(self):
        pid = self.app.store.create("Clean source", "1.20.1", "fabric")
        copied = self.app.store.root / "extra-run"
        (copied / "mods").mkdir(parents=True)
        target = copied / "mods" / "legacy-from-extra-run.jar"
        target.write_bytes(mod_jar("e4steam"))
        with (
            patch("main.game_runs.prepare", return_value=copied),
            patch.object(game, "install") as install,
            patch.object(game, "launch_local") as launch,
        ):
            result = self.finish(self.app.action("play", {"id":pid}))
        self.assertFalse(result["ok"])
        self.assertIn(target.name, result["message"])
        install.assert_not_called()
        launch.assert_not_called()
        self.assertTrue(target.is_file())


if __name__ == "__main__":
    unittest.main()
