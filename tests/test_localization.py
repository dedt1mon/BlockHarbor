"""Language migration, installer handoff, and independent authenticated saves."""

import configparser
import json
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from launcher import localization
from launcher.sessions import WindowStore
from launcher.store import Store


class LanguagePreferencesTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = Store(self.root)
        self.pending = self.root / localization.PENDING

    def seed(self, language):
        self.pending.write_text(json.dumps({"format": 1, "language": language}), encoding="ascii")

    def snapshot(self):
        raw = (self.root / localization.SNAPSHOT).read_bytes()
        self.assertTrue(raw.startswith(b"\xff\xfe"))
        parsed = configparser.ConfigParser()
        parsed.read_string(raw.decode("utf-16"))
        return parsed["interface"]["language"]

    def test_first_install_consumes_every_supported_language_and_restarts(self):
        for language in localization.LANGUAGES:
            with self.subTest(language=language):
                with self.store.connection() as db:
                    db.execute("DELETE FROM settings WHERE key='language'")
                self.seed(language)
                self.assertTrue(localization.consume_installer_preferences(self.store))
                self.assertEqual(localization.current(Store(self.root)), language)
                self.assertEqual(self.snapshot(), language)
                self.assertFalse(self.pending.exists())
                self.assertFalse(localization.consume_installer_preferences(self.store))
                self.assertEqual(localization.current(self.store), language)

    def test_older_user_data_retains_russian_without_changing_other_preferences(self):
        self.store.set_many({"nickname": "Сохранить", "memory": "6144", "skinSharingEnabled": "0"})
        self.assertFalse(localization.consume_installer_preferences(self.store))
        self.assertEqual(self.snapshot(), "ru")
        self.assertEqual(self.store.get("nickname"), "Сохранить")
        self.assertEqual(self.store.get("memory"), "6144")
        self.assertEqual(self.store.get("skinSharingEnabled"), "0")

    def test_reinstall_and_unremoved_seed_cannot_override_later_user_choice(self):
        self.seed("en")
        unlink = Path.unlink

        def locked(path, *args, **kwargs):
            if path == self.pending:
                raise PermissionError("installer handoff is still locked")
            return unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", locked):
            self.assertTrue(localization.consume_installer_preferences(self.store))
            localization.save(self.store, "fr")
            self.assertFalse(localization.consume_installer_preferences(self.store))
        self.seed("zh-CN")
        self.assertFalse(localization.consume_installer_preferences(self.store))
        self.assertEqual(localization.current(self.store), "fr")
        self.assertEqual(self.snapshot(), "fr")

    def test_malformed_oversize_or_injected_seed_does_not_block_startup_or_change_saved_language(self):
        localization.save(self.store, "pl")
        payloads = [b"not json", b"x" * (localization.MAX_HANDOFF + 1),
                    json.dumps({"format": True, "language": "en"}).encode(),
                    json.dumps({"format": 1, "language": "en", "execute": "anything"}).encode(),
                    json.dumps({"format": 1, "language": "../../outside"}).encode(),
                    json.dumps({"format": 1, "language": "<script>alert(1)</script>"}).encode(),
                    json.dumps({"format": 1, "language": ["en"]}).encode()]
        for payload in payloads:
            with self.subTest(payload=payload[:100]):
                self.pending.write_bytes(payload)
                self.assertFalse(localization.consume_installer_preferences(self.store))
                self.assertEqual(localization.current(self.store), "pl")
                self.assertEqual(self.snapshot(), "pl")

    def test_existing_windows_share_language_without_changing_their_local_profile(self):
        first, second = WindowStore(self.root), WindowStore(self.root)
        first.set("nickname", "First")
        second.set("nickname", "Second")
        localization.save(first, "pt-BR")
        self.assertEqual(localization.current(second), "pt-BR")
        self.assertEqual(first.get("nickname"), "First")
        self.assertEqual(second.get("nickname"), "Second")

    def test_concurrent_windows_cannot_publish_an_older_language_snapshot(self):
        first, second = WindowStore(self.root), WindowStore(self.root)
        paused, release, second_started, second_done = (threading.Event() for _ in range(4))
        failures = []
        replace = localization.os.replace

        def delayed_replace(source, target):
            if threading.current_thread().name == "first-language-window":
                paused.set()
                if not release.wait(5):
                    raise RuntimeError("Snapshot test timed out")
            return replace(source, target)

        def save(store, language):
            try:
                if language == "fr":
                    second_started.set()
                localization.save(store, language)
            except BaseException as error:
                failures.append(error)
            finally:
                if language == "fr":
                    second_done.set()

        one = threading.Thread(target=save, args=(first, "en"), name="first-language-window")
        two = threading.Thread(target=save, args=(second, "fr"))
        with patch.object(localization.os, "replace", side_effect=delayed_replace):
            try:
                one.start()
                self.assertTrue(paused.wait(2))
                two.start()
                self.assertTrue(second_started.wait(2))
                # Publishing the first INI holds the same database write lock
                # used by the second process's language save.
                self.assertFalse(second_done.wait(0.2))
            finally:
                release.set()
                one.join(timeout=5)
                if two.ident is not None:
                    two.join(timeout=5)
        self.assertFalse(one.is_alive() or two.is_alive())
        self.assertEqual(failures, [])
        self.assertEqual(localization.current(first), "fr")
        self.assertEqual(self.snapshot(), "fr")

    def test_redirected_handoff_and_snapshot_never_read_or_overwrite_an_external_file(self):
        external = self.root / "keep.txt"
        external.write_text("untouched", encoding="ascii")
        for name in (localization.PENDING, localization.SNAPSHOT):
            path = self.root / name
            try:
                path.symlink_to(external)
            except OSError:
                self.skipTest("Symlinks unavailable")
            try:
                with self.assertRaisesRegex(ValueError, "перенаправлен"):
                    localization.consume_installer_preferences(self.store)
                self.assertEqual(external.read_text(), "untouched")
            finally:
                path.unlink()

    def test_directory_handoff_is_rejected_before_reading(self):
        self.pending.mkdir()
        with self.assertRaisesRegex(ValueError, "обычным файлом"):
            localization.consume_installer_preferences(self.store)

    def test_windows_reparse_attribute_is_rejected_on_the_checked_file(self):
        self.seed("en")
        lstat = Path.lstat

        def reparse(path, *args, **kwargs):
            info = lstat(path, *args, **kwargs)
            if path == self.pending:
                return SimpleNamespace(st_mode=info.st_mode, st_file_attributes=0x400)
            return info

        with patch.object(Path, "lstat", reparse), patch.object(localization.os, "open") as opened:
            with self.assertRaisesRegex(ValueError, "обычным файлом"):
                localization.consume_installer_preferences(self.store)
            opened.assert_not_called()

    def test_replaced_handoff_is_not_read_when_no_follow_flag_is_unavailable(self):
        localization.save(self.store, "en")
        self.seed("de")
        external = self.root / "outside-choice.json"
        external.write_text('{"format":1,"language":"fr"}', encoding="ascii")
        original_open = localization.os.open

        def redirect_during_open(path, flags, *args, **kwargs):
            if Path(path) == self.pending:
                self.pending.unlink()
                try:
                    self.pending.symlink_to(external)
                except OSError:
                    self.skipTest("Symlinks unavailable")
                # Model Windows, where the CRT has no O_NOFOLLOW flag. The
                # opened handle must still match the pre-open regular file.
                flags &= ~getattr(os, "O_NOFOLLOW", 0)
            return original_open(path, flags, *args, **kwargs)

        with patch.object(localization.os, "open", side_effect=redirect_during_open):
            with self.assertRaisesRegex(ValueError, "изменён или перенаправлен"):
                localization.consume_installer_preferences(self.store)
        self.assertEqual(localization.current(self.store), "en")
        self.assertEqual(external.read_text(), '{"format":1,"language":"fr"}')

    def test_failed_atomic_snapshot_preserves_previous_complete_file(self):
        localization.save(self.store, "en")
        before = (self.root / localization.SNAPSHOT).read_bytes()
        with patch.object(localization.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                localization.save(self.store, "de")
        self.assertEqual((self.root / localization.SNAPSHOT).read_bytes(), before)
        self.assertEqual(list(self.root.glob("language-preferences.ini.*.tmp")), [])
        # SQLite remains the source of truth; next startup repairs the snapshot.
        localization.consume_installer_preferences(self.store)
        self.assertEqual(self.snapshot(), "de")


class AppLanguageTests(unittest.TestCase):
    def setUp(self):
        from main import App
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.app = App(self.root)
        self.addCleanup(self.app.close)

    def test_language_only_save_preserves_account_memory_privacy_and_job(self):
        saved = {"memory": "6144", "clientId": "00000000-0000-0000-0000-000000000001",
                 "mode": "direct", "steamAutoStart": "1", "skinSharingEnabled": "0"}
        self.app.store.set_many(saved)
        account = self.app.account = {"access_token": "test-only", "name": "Player"}
        generation = self.app.auth_generation
        self.app.job["busy"] = True
        with patch.object(self.app.coordinator, "operation", side_effect=AssertionError("unrelated game-files lock")):
            result = self.app.action("settings", {"language": "de"})
        self.assertEqual(result, {"ok": True, "language": "de"})
        for key, value in saved.items():
            self.assertEqual(self.app.store.get(key), value)
        self.assertIs(self.app.account, account)
        self.assertEqual(self.app.auth_generation, generation)
        self.assertTrue(self.app.job["busy"])
        self.assertEqual(self.app.state()["language"], "de")

    def test_partial_non_language_settings_also_preserve_existing_authentication(self):
        client = "00000000-0000-0000-0000-000000000001"
        self.app.store.set_many({"clientId": client, "mode": "direct"})
        self.app.account = {"name": "Keep"}
        self.app.action("settings", {"memory": "4096"})
        self.assertEqual(self.app.store.get("clientId"), client)
        self.assertEqual(self.app.store.get("mode"), "direct")
        self.assertEqual(self.app.account, {"name": "Keep"})

    def test_partial_save_does_not_overwrite_another_windows_new_account_defaults(self):
        first_client = "00000000-0000-0000-0000-000000000001"
        second_client = "00000000-0000-0000-0000-000000000002"
        self.app.store.set_many({"clientId": first_client, "mode": "direct"})
        self.app.account = {"name": "Keep"}
        generation = self.app.auth_generation
        second = WindowStore(self.root)
        second.set_many({"clientId": second_client, "mode": "prism", "steamAutoStart": "1"})
        self.app.action("settings", {"memory": "4096"})
        saved = Store(self.root)
        self.assertEqual(saved.get("clientId"), second_client)
        self.assertEqual(saved.get("mode"), "prism")
        self.assertEqual(saved.get("memory"), "4096")
        self.assertEqual(saved.get("steamAutoStart"), "1")
        self.assertEqual(self.app.store.get("clientId"), first_client)
        self.assertEqual(self.app.store.get("mode"), "direct")
        self.assertEqual(self.app.account, {"name": "Keep"})
        self.assertEqual(self.app.auth_generation, generation)

    def test_invalid_language_rejects_entire_combined_settings_update(self):
        for language in (None, True, 7, [], {}, "", "en-US", "' OR 1=1 --", "<img src=x onerror=alert(1)>"):
            with self.subTest(language=language):
                before = self.app.store.settings()
                with self.assertRaises(ValueError):
                    self.app.action("settings", {"language": language, "memory": "4096"})
                self.assertEqual(self.app.store.settings(), before)

    def test_language_save_honours_shutdown_and_update_preparation(self):
        self.app.uninstall_pending = True
        with self.assertRaises(ValueError):
            self.app.action("settings", {"language": "en"})
        self.assertEqual(localization.current(self.app.store), "ru")

    def test_authenticated_http_language_save_and_restart_state(self):
        from main import Handler, Server
        server = Server(("127.0.0.1", 0), Handler)
        server.app = self.app
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        opener = build_opener(ProxyHandler({}))
        base = f"http://127.0.0.1:{server.server_port}"
        try:
            body = json.dumps({"action": "settings", "language": "es"}).encode()
            with self.assertRaises(HTTPError) as rejected:
                opener.open(Request(base + "/api/action", data=body,
                                    headers={"Content-Type": "application/json"}), timeout=5)
            self.assertEqual(rejected.exception.code, 403)
            self.assertEqual(localization.current(self.app.store), "ru")
            headers = {"Content-Type": "application/json", "Authorization": "Bearer " + self.app.token}
            with opener.open(Request(base + "/api/action", data=body, headers=headers), timeout=5) as response:
                self.assertEqual(json.load(response)["language"], "es")
            self.assertEqual(localization.current(Store(self.root)), "es")
            with opener.open(Request(base + "/api/state", headers=headers), timeout=5) as response:
                self.assertEqual(json.load(response)["language"], "es")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
