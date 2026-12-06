import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from launcher import game, skins
from launcher.store import Store
from main import App


class PlayTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        networking = patch("launcher.e4steam.ensure")
        networking.start()
        self.addCleanup(networking.stop)
        self.enterContext(patch("launcher.aliases.ensure_skin_support"))
        # Match the launch paths after Windows expands a short TEMP alias.
        self.root = Path(directory.name).resolve()
        self.app = App(self.root)
        self.addCleanup(self.app.close)
        self.pid = self.app.store.create("Остров друзей", "1.20.1", "fabric")

    def wait_for_job(self):
        for _ in range(300):
            state = self.app.job_snapshot()
            if not state["busy"]:
                return state
            time.sleep(0.01)
        self.fail("Launcher job did not finish")

    def test_existing_official_installation_upgrades_in_place(self):
        existing = Store(self.root)
        existing.set("mode", "official")
        existing.set("nickname", "WorldKeeper")
        world = existing.folder(self.pid) / "saves" / "My World" / "level.dat"
        world.parent.mkdir(parents=True)
        world.write_bytes(b"save fixture")
        updated = App(self.root)
        self.addCleanup(updated.close)
        self.assertEqual(updated.state()["active"], self.pid)
        self.assertEqual(updated.state()["mode"], "local")
        self.assertEqual(updated.state()["nickname"], "WorldKeeper")
        self.assertEqual(world.read_bytes(), b"save fixture")

    def test_legacy_alias_preserves_offline_name(self):
        self.app.store.set("mode", "alias")
        self.app.store.set("nickname", "AliasAfterUpdate")
        self.app.store.set("realName", "OfficialName")
        reopened = App(self.root)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.player_name(), "AliasAfterUpdate")

    def test_one_click_launches_selected_native_java_and_reports_exit(self):
        native = Mock()
        native.poll.return_value = None
        with (
            patch.object(game, "install") as install,
            patch.object(game, "launch_local", return_value=native) as launch,
            patch.object(
                game, "open_official", side_effect=AssertionError("unexpected handoff")
            ),
        ):
            self.app.action("play", {"id": self.pid, "nickname": "DedTimon"})
            result = self.wait_for_job()
            self.assertTrue(result["ok"], result)
            self.assertTrue(result["gameRunning"])
            cache = self.root / "game-cache"
            folder = self.app.store.folder(self.pid)
            self.assertEqual(
                install.call_args.args[:4], ("1.20.1", "fabric", cache, folder)
            )
            self.assertEqual(launch.call_args.args, (cache, folder, "DedTimon"))
            self.assertEqual(self.app.store.get("nickname"), "DedTimon")
            with self.assertRaises(ValueError):
                self.app.require_profile_idle(self.pid)
            native.poll.return_value = 0
            self.assertFalse(self.app.state()["gameRunning"])
            self.assertFalse(self.app.job_snapshot()["gameRunning"])
            self.app.action(
                "create", {"name": "Чистая", "version": "1.21.1", "loader": "vanilla"}
            )
            second = self.app.store.get("active")
            self.app.action("play", {"id": second})
            self.assertTrue(self.wait_for_job()["ok"])
            self.assertEqual(
                install.call_args.args[:4],
                ("1.21.1", "vanilla", cache, self.app.store.folder(second)),
            )
            self.assertEqual(launch.call_args.args[2], "DedTimon")

    def test_failed_download_leaves_play_available(self):
        with (
            patch.object(
                game, "install", side_effect=ValueError("Скачивание прервано")
            ),
            patch.object(game, "launch_local") as launch,
        ):
            self.app.action("play", {"id": self.pid, "nickname": "SavedBeforeLoad"})
            state = self.wait_for_job()
            self.assertFalse(state["ok"])
            self.assertFalse(state["gameRunning"])
            self.assertEqual(state["message"], "Скачивание прервано")
            launch.assert_not_called()
        self.assertEqual(self.app.store.get("nickname"), "SavedBeforeLoad")

    def test_invalid_explicit_launch_name_is_not_replaced_with_saved_default(self):
        self.app.action("saveNickname", {"nickname": "SavedPlayer"})
        for invalid in ("", " ", "!", None):
            with self.subTest(nickname=invalid), self.assertRaises(ValueError):
                self.app.action("play", {"id": self.pid, "nickname": invalid})
        self.assertEqual(self.app.store.get("nickname"), "SavedPlayer")
        self.assertFalse(self.app.job_snapshot()["busy"])

    def test_skin_download_failure_keeps_nickname_and_does_not_block_game(self):
        from PIL import Image

        image = self.root / "test-skin.png"
        Image.new("RGBA", (64, 64), (20, 40, 60, 255)).save(image)
        child = Mock()
        child.poll.return_value = None
        with (
            patch.object(self.app, "skin_path", return_value=image),
            patch("launcher.aliases.ensure_skin_support", side_effect=skins.SkinError("Не удалось загрузить скин")),
            patch.object(game, "install") as install,
            patch.object(game, "launch_local", return_value=child) as launch,
        ):
            self.app.action("play", {"id": self.pid, "nickname": "RememberMe"})
            result = self.wait_for_job()
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.app.store.get("nickname"), "RememberMe")
        install.assert_called_once()
        launch.assert_called_once()
        with self.app.store.connection() as db:
            error = db.execute("SELECT message FROM notifications WHERE level='error'").fetchone()
        self.assertEqual(error["message"], "Не удалось загрузить скин")

    def test_reinstalled_nickname_conflict_keeps_saved_profile_and_launches_local_game(self):
        import hashlib
        import io
        import json
        import zipfile

        from PIL import Image
        from launcher import aliases, game_wardrobe, skin_network

        image = self.root / "saved-skin.png"
        Image.new("RGBA", (64, 64), (48, 64, 80, 255)).save(image)
        child = Mock()
        child.poll.return_value = None
        conflict = skin_network.SkinNetworkError(skin_network._CONFLICT, code="conflict")
        # A successful install now supplies the exact verified loader identity
        # to the optional wardrobe hook. Keep this unrelated skin-network
        # regression offline while allowing the real hook to succeed.
        components = []
        component_bytes = {}
        for mid, version in (("fabric-api", "0.92.6+1.20.1"), ("architectury", "9.2.14"), ("quickskin", "5.0.2")):
            out = io.BytesIO()
            with zipfile.ZipFile(out, "w") as jar:
                jar.writestr("fabric.mod.json", json.dumps({"schemaVersion": 1, "id": mid,
                    "version": version, "depends": {"minecraft": "1.20.1", "fabricloader": ">=0.17.0"}}))
            raw = out.getvalue()
            asset = aliases.ModRelease(mid, frozenset({mid}),
                f"https://cdn.modrinth.com/data/test/{mid}.jar", len(raw), hashlib.sha512(raw).hexdigest())
            components.append(asset)
            component_bytes[asset] = raw

        def installed(version, loader, cache, folder, _status):
            identifier = "fabric-loader-0.18.0-" + version
            (folder / game.STAMP).write_text(json.dumps({"format": 1, "version": version,
                "loader": loader, "id": identifier, "loader_version": "0.18.0", "cache": str(cache.resolve())}))
            for asset, raw in component_bytes.items():
                (folder / "mods" / asset.filename).write_bytes(raw)
            return identifier

        with (
            patch.object(self.app, "skin_path", return_value=image),
            patch.object(skin_network.SkinAPI, "request", side_effect=conflict),
            patch.object(game, "install", side_effect=installed),
            patch.object(game_wardrobe, "_quickskin_assets", return_value=(tuple(components), {})),
            patch.object(aliases, "_download", side_effect=AssertionError("unexpected wardrobe download")) as download,
            patch.object(game, "launch_local", return_value=child) as launch,
        ):
            self.app.action("play", {"id": self.pid, "nickname": "MyOldNickname"})
            result = self.wait_for_job()
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["gameRunning"])
        download.assert_not_called()
        receipt = json.loads((self.app.store.folder(self.pid) / game_wardrobe._MARKER).read_text())
        self.assertEqual(receipt["provider"], "quickskin")
        self.assertEqual(receipt["loaderVersion"], "0.18.0")
        self.assertEqual(launch.call_args.args[2], "MyOldNickname")
        self.assertEqual(self.app.store.get("nickname"), "MyOldNickname")
        status = self.app.state()["skinSharing"]
        self.assertEqual(status["state"], "conflict")
        self.assertTrue(status["canPlay"])
        self.assertIn("Ник и локальный скин доступны для игры", status["message"])
        with self.app.store.connection() as db:
            errors = db.execute("SELECT message FROM notifications WHERE level='error'").fetchall()
            skin_events = db.execute("SELECT event_key FROM notification_events WHERE event_key LIKE 'skin-network:%'").fetchall()
        self.assertEqual(errors, [], "A harmless shared-skin conflict created an error notification during local launch")
        self.assertEqual(skin_events, [])

    def test_crash_after_startup_is_reported_once_per_process(self):
        child = Mock()
        child.poll.return_value = None
        with (
            patch.object(game, "install"),
            patch.object(game, "launch_local", return_value=child),
        ):
            self.app.action("play", {"id": self.pid})
            self.assertTrue(self.wait_for_job()["gameRunning"])
        child.poll.return_value = 7
        event = self.app.job_snapshot()["gameExit"]
        self.assertEqual(event["code"], 7)
        self.assertIn("Остров друзей", event["message"])
        self.assertEqual(self.app.state()["gameExit"]["id"], event["id"])
        self.assertFalse(self.app.game_running())
