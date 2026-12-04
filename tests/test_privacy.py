"""Installer opt-outs reach the app once and stop only optional skin sharing."""

import configparser
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

from launcher import game, privacy, prism, skin_network, skins
from launcher.store import Store


class InstallerPrivacyTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = Store(self.root)
        self.pending = self.root / privacy.PENDING

    def handoff(self, skin=None, updates=None):
        self.pending.write_text(json.dumps({"format": 1, "skinSharingEnabled": skin, "autoUpdate": updates}), encoding="ascii")

    def snapshot(self):
        result = configparser.ConfigParser()
        result.read(self.root / privacy.SNAPSHOT, encoding="ascii")
        return dict(result["privacy"])

    def test_absent_handoff_preserves_both_saved_opt_outs(self):
        self.store.set_many({"skinSharingEnabled": "0", "autoUpdate": "0"})
        self.assertFalse(privacy.consume_installer_preferences(self.store))
        self.assertFalse(privacy.skin_sharing_enabled(self.store))
        self.assertEqual(self.snapshot(), {"skinsharingenabled": "0", "autoupdate": "0"})
        self.assertEqual(self.store.get("installerPrivacyReceipt"), "")

    def test_legacy_refusal_is_not_overwritten_by_untouched_installer_controls(self):
        self.store.set("checkUpdatesOnStart", "0")
        self.handoff()
        self.assertTrue(privacy.consume_installer_preferences(self.store))
        self.assertEqual(self.store.get("autoUpdate"), "")
        self.assertEqual(self.snapshot()["autoupdate"], "0")
        self.assertTrue(privacy.skin_sharing_enabled(self.store))

    def test_explicit_choices_are_committed_and_consumed(self):
        self.handoff(0, 0)
        self.assertTrue(privacy.consume_installer_preferences(self.store))
        self.assertFalse(self.pending.exists())
        self.assertEqual(self.store.get("skinSharingEnabled"), "0")
        self.assertEqual(self.store.get("autoUpdate"), "0")
        self.assertEqual(len(self.store.get("installerPrivacyReceipt")), 64)
        self.store.set("skinSharingEnabled", "1")
        self.assertFalse(privacy.consume_installer_preferences(self.store))
        self.assertTrue(privacy.skin_sharing_enabled(self.store))

    def test_unchanged_skin_choice_preserves_existing_refusal(self):
        self.store.set("skinSharingEnabled", "0")
        self.handoff(None, 0)
        privacy.consume_installer_preferences(self.store)
        self.assertFalse(privacy.skin_sharing_enabled(self.store))
        self.assertEqual(self.store.get("autoUpdate"), "0")

    def test_failed_handoff_deletion_cannot_reapply_old_choice(self):
        self.handoff(0, 0)
        unlink = Path.unlink
        def locked(path, *args, **kwargs):
            if path == self.pending:
                raise PermissionError("temporary lock")
            return unlink(path, *args, **kwargs)
        with patch.object(Path, "unlink", locked):
            privacy.consume_installer_preferences(self.store)
            self.store.set_many({"skinSharingEnabled": "1", "autoUpdate": "1"})
            self.assertFalse(privacy.consume_installer_preferences(self.store))
        self.assertEqual(self.store.get("skinSharingEnabled"), "1")
        self.assertEqual(self.store.get("autoUpdate"), "1")

    def test_new_explicit_install_choice_is_not_mistaken_for_consumed_receipt(self):
        self.handoff(0, None)
        stamp = self.pending.stat().st_mtime_ns
        privacy.consume_installer_preferences(self.store)
        self.store.set("skinSharingEnabled", "1")
        self.handoff(0, None)
        os.utime(self.pending, ns=(stamp + 10_000_000, stamp + 10_000_000))
        self.assertTrue(privacy.consume_installer_preferences(self.store))
        self.assertFalse(privacy.skin_sharing_enabled(self.store))

    def test_invalid_handoff_never_partially_changes_preferences(self):
        for value in ([], {"format": 1}, {"format": True, "skinSharingEnabled": 0, "autoUpdate": 0},
                      {"format": 1, "skinSharingEnabled": 0, "autoUpdate": "false"},
                      {"format": 1, "skinSharingEnabled": 0, "autoUpdate": 2},
                      {"format": 1, "skinSharingEnabled": 0, "autoUpdate": 0, "execute": "bad"}):
            with self.subTest(value=value):
                self.pending.write_text(json.dumps(value), encoding="ascii")
                with self.assertRaisesRegex(ValueError, "выбор приватности"):
                    privacy.consume_installer_preferences(self.store)
                self.assertEqual(self.store.get("skinSharingEnabled"), "")
                self.assertEqual(self.store.get("autoUpdate"), "")
                self.assertTrue(self.pending.exists())

    def test_redirected_handoff_or_snapshot_is_rejected(self):
        external = self.root / "unrelated.txt"
        external.write_text("preserve", encoding="ascii")
        for name in (privacy.PENDING, privacy.SNAPSHOT):
            path = self.root / name
            try:
                path.symlink_to(external)
            except OSError:
                self.skipTest("Symlinks unavailable")
            try:
                with self.assertRaisesRegex(ValueError, "перенаправлен"):
                    privacy.consume_installer_preferences(self.store)
                self.assertEqual(external.read_text(), "preserve")
            finally:
                path.unlink()


class SkinPrivacyTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = Store(self.root)
        self.store.set("skinSharingEnabled", "0")
        self.instance = self.root / "game"
        self.instance.mkdir()
        image = io.BytesIO()
        Image.new("RGBA", (64, 64), (32, 48, 64, 255)).save(image, format="PNG")
        self.png = image.getvalue()

    def test_disabled_sharing_sends_no_requests_and_keeps_local_skin_and_author_sources(self):
        skins.install_local_skin(self.png, self.instance, "Player", "classic")
        config = skin_network.configure_receiver(self.instance, "Player", has_skin=True)
        data = json.loads(config.read_text())
        imported = {"name": skin_network._SOURCE, "type": "CustomSkinAPI", "root": "https://authors.example/skins/"}
        data["loadlist"].append(imported)
        data["authorSetting"] = "preserve"
        config.write_text(json.dumps(data))
        local_files = {path.relative_to(self.instance): path.read_bytes() for path in self.instance.rglob("*.png")}
        self.assertTrue(local_files)
        with patch.object(skin_network.aliases, "ensure_skin_support"), patch.object(skin_network.SkinAPI, "request") as request:
            result = skin_network.prepare_player(self.store, self.instance, "1.21.1", "neoforge", "Player", self.png)
        self.assertTrue(result["disabled"])
        request.assert_not_called()
        after = json.loads(config.read_text())
        self.assertFalse(any(skin_network._managed_shared(row) for row in after["loadlist"]))
        self.assertIn(imported, after["loadlist"])
        self.assertIn({"name": "Mojang", "type": "MojangAPI"}, after["loadlist"])
        self.assertEqual(after["authorSetting"], "preserve")
        self.assertEqual({path.relative_to(self.instance): path.read_bytes() for path in self.instance.rglob("*.png")}, local_files)

    def test_disabled_observer_does_not_download_a_receiver_or_contact_skin_service(self):
        with patch.object(skin_network.aliases, "ensure_skin_support") as download, patch.object(skin_network, "synchronize") as publish:
            result = skin_network.prepare_player(self.store, self.instance, "1.21.1", "neoforge", "Player")
        self.assertTrue(result["disabled"])
        download.assert_not_called()
        publish.assert_not_called()
        self.assertFalse((self.instance / "CustomSkinLoader").exists())

    def test_direct_synchronization_honours_the_same_opt_out_before_identity_or_network(self):
        with patch.object(skin_network, "_identity") as identity, patch.object(skin_network, "SkinAPI") as api:
            self.assertEqual(skin_network.synchronize(self.store, "Player", self.png), {"shared": False, "disabled": True})
        identity.assert_not_called()
        api.assert_not_called()
        self.assertEqual(skin_network.sharing_status(self.store, "Player")["state"], "disabled")

    def test_imported_receiver_is_removed_even_for_an_unsupported_game_pair(self):
        config = skin_network.configure_receiver(self.instance, "Player")
        result = skin_network.prepare_player(self.store, self.instance, "1.12.2", "vanilla", "Player")
        self.assertFalse(result["supported"])
        self.assertFalse(any(skin_network._managed_shared(row) for row in json.loads(config.read_text())["loadlist"]))

    def test_unreadable_configuration_cannot_silently_keep_sharing_enabled(self):
        config = skin_network.configure_receiver(self.instance, "Player")
        config.write_text("broken JSON")
        with patch.object(skin_network.SkinAPI, "request") as request:
            with self.assertRaises(skins.SkinError):
                skin_network.prepare_player(self.store, self.instance, "1.21.1", "neoforge", "Player")
        request.assert_not_called()

    def test_opt_out_during_skin_download_never_leaves_a_network_receiver(self):
        self.store.set("skinSharingEnabled", "1")
        with patch.object(skin_network.aliases, "ensure_skin_support", side_effect=lambda *_: self.store.set("skinSharingEnabled", "0")), \
                patch.object(skin_network.SkinAPI, "request") as request:
            result = skin_network.prepare_player(self.store, self.instance, "1.21.1", "neoforge", "Player", self.png)
        self.assertTrue(result["disabled"])
        request.assert_not_called()
        config = json.loads((self.instance / "CustomSkinLoader/CustomSkinLoader.json").read_text())
        self.assertFalse(any(skin_network._managed_shared(row) for row in config["loadlist"]))
        self.assertTrue(any(skin_network._managed_local(row) for row in config["loadlist"]))

    def test_opt_out_during_failed_download_also_cleans_the_previous_receiver(self):
        self.store.set("skinSharingEnabled", "1")
        config = skin_network.configure_receiver(self.instance, "Player")
        def fail(*_args):
            self.store.set("skinSharingEnabled", "0")
            raise OSError("download interrupted")
        with patch.object(skin_network.aliases, "ensure_skin_support", side_effect=fail), patch.object(skin_network.SkinAPI, "request") as request:
            result = skin_network.prepare_player(self.store, self.instance, "1.21.1", "neoforge", "Player", self.png)
        self.assertTrue(result["disabled"])
        self.assertFalse(any(skin_network._managed_shared(row) for row in json.loads(config.read_text())["loadlist"]))
        request.assert_not_called()

    def test_opt_out_during_conflict_fallback_does_not_readd_the_source(self):
        for raises in (False, True):
            self.store.set("skinSharingEnabled", "1")
            def publish(*_args):
                self.store.set("skinSharingEnabled", "0")
                if raises:
                    raise skin_network.SkinNetworkError("claimed", code="conflict")
                return {"shared": False, "conflict": True}
            with self.subTest(raises=raises), patch.object(skin_network.aliases, "ensure_skin_support"), patch.object(skin_network, "synchronize", side_effect=publish):
                result = skin_network.prepare_player(self.store, self.instance, "1.21.1", "neoforge", "Player")
            self.assertTrue(result["disabled"])
            config = json.loads((self.instance / "CustomSkinLoader/CustomSkinLoader.json").read_text())
            self.assertFalse(any(skin_network._managed_shared(row) for row in config["loadlist"]))
            self.assertTrue(any(skin_network._managed_local(row) for row in config["loadlist"]))


class LaunchPrivacyBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = Store(self.root)
        self.instance = self.root / "game"
        self.instance.mkdir()
        self.cache = self.root / "cache"
        self.cache.mkdir()
        self.config = skin_network.configure_receiver(self.instance, "Player")
        self.process = Mock()
        self.process.poll.return_value = 0
        self.process.wait.return_value = 0

    def enforce(self):
        skin_network.enforce_privacy(self.store, self.instance)

    def spawn(self, *_args, **_kwargs):
        data = json.loads(self.config.read_text())
        self.assertFalse(any(skin_network._managed_shared(row) for row in data["loadlist"]))
        return self.process

    def test_java_launch_rechecks_after_command_and_native_preparation(self):
        import minecraft_launcher_lib as mc
        for mode in ("local", "direct"):
            self.store.set("skinSharingEnabled", "1")
            skin_network.configure_receiver(self.instance, "Player")
            def command(*_args):
                self.store.set("skinSharingEnabled", "0")
                return ["fixture-java", "fixture-main"]
            with self.subTest(mode=mode), patch.object(game, "_record", return_value={"cache": str(self.cache), "id": "1.20.1"}), \
                    patch.object(mc.natives, "extract_natives"), patch.object(game, "_minecraft_command", side_effect=command), \
                    patch.object(game.subprocess, "Popen", side_effect=self.spawn) as spawn:
                if mode == "local":
                    game.launch_local(self.cache, self.instance, "Player", before_start=self.enforce)
                else:
                    game.launch(self.cache, self.instance, {"name": "Player", "id": "0" * 32, "access_token": "test-only"}, before_start=self.enforce)
                spawn.assert_called_once()

    def test_prism_launch_rechecks_after_engine_and_profile_preparation(self):
        def instance(*_args):
            self.store.set("skinSharingEnabled", "0")
            return "fixture-profile"
        with patch.object(prism.sys, "platform", "win32"), patch.object(prism, "_engine", return_value=self.root / "Prism.exe"), \
                patch.object(prism, "_instance", side_effect=instance), patch.object(prism.subprocess, "Popen", side_effect=self.spawn) as spawn:
            self.assertIs(prism.launch(self.root, self.instance, "Test", "1.20.1", "vanilla", 2048, before_start=self.enforce), self.process)
        spawn.assert_called_once()

    def test_failed_final_privacy_check_blocks_java_and_cleans_temporary_natives(self):
        import minecraft_launcher_lib as mc
        self.store.set("skinSharingEnabled", "0")
        self.config.write_text("broken JSON")
        with patch.object(game, "_record", return_value={"cache": str(self.cache), "id": "1.20.1"}), \
                patch.object(mc.natives, "extract_natives"), patch.object(game, "_minecraft_command", return_value=["fixture-java"]), \
                patch.object(game.subprocess, "Popen") as spawn:
            with self.assertRaises(skins.SkinError):
                game.launch_local(self.cache, self.instance, "Player", before_start=self.enforce)
        spawn.assert_not_called()
        self.assertEqual(list((self.instance / ".blockharbor-natives").iterdir()), [])


class AppPrivacyTests(unittest.TestCase):
    def setUp(self):
        from main import App
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.app = App(self.root)
        self.addCleanup(self.app.close)

    def test_boolean_settings_choice_is_saved_and_wrong_types_are_rejected(self):
        self.app.action("settings", {"skinSharingEnabled": False})
        self.assertFalse(privacy.skin_sharing_enabled(self.app.store))
        self.assertFalse(self.app.state()["skinSharingEnabled"])
        for value in ("false", "0", 0, 1, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.app.action("settings", {"skinSharingEnabled": value})
        self.assertFalse(privacy.skin_sharing_enabled(self.app.store))

    def test_explicit_microsoft_skin_upload_and_rename_remain_available(self):
        self.app.store.set_many({"skinSharingEnabled": "0", "nickname": "Player"})
        self.app.account = {"access_token": "test-only-not-a-real-token", "name": "Player"}
        self.app.start_job = lambda work, **_kwargs: work(lambda _message: None)
        with patch("main.skins.upload_skin") as upload, patch("main.skins.change_name") as rename:
            self.app.action("uploadSkin", {})
            self.app.action("renameOnline", {})
        upload.assert_called_once()
        rename.assert_called_once_with("Player", "test-only-not-a-real-token")

    def test_snapshot_write_failure_does_not_leave_old_authentication_active(self):
        generation = self.app.auth_generation
        self.app.account = {"access_token": "test-only", "name": "Player"}
        client = "00000000-0000-0000-0000-000000000001"
        with patch.object(privacy, "save_snapshot", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.app.action("settings", {"clientId": client, "skinSharingEnabled": False})
        self.assertEqual(self.app.store.get("clientId"), client)
        self.assertIsNone(self.app.account)
        self.assertEqual(self.app.auth_generation, generation + 1)
        self.assertFalse(privacy.skin_sharing_enabled(self.app.store))

    def test_snapshot_write_failure_does_not_skip_cancelling_automatic_updates(self):
        with patch("launcher.updates.save_privacy_snapshot", side_effect=OSError("disk full")), \
                patch.object(self.app.updates, "_cancel_automatic", wraps=self.app.updates._cancel_automatic) as cancel:
            with self.assertRaises(OSError):
                self.app.updates.set_automatic(False)
        cancel.assert_called_once()
        self.assertFalse(self.app.updates.automatic_enabled())
