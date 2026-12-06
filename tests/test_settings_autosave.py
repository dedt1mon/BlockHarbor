"""Ordered, partial preferences writes preserve live sessions and newest edits."""
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from main import App
from launcher.store import Store
from launcher.sessions import WindowStore


class SettingsAutosaveTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.app = App(self.root)
        self.addCleanup(self.app.close)
        self.session = "0123456789abcdef0123456789abcdef"

    def save(self, revision, **values):
        return self.app.action("settings", {"settingsSession": self.session,
                                           "settingsRevision": revision, **values})

    def test_newest_write_and_duplicate_retry_return_current_values(self):
        result = self.save(2, memory="8192", steamAutoStart=True)
        self.assertEqual(result["settings"], {"memory": "8192", "steamAutoStart": True})
        for revision in (1, 2):
            result = self.save(revision, memory="4096", steamAutoStart=False)
            self.assertTrue(result["ignored"])
            self.assertEqual(result["settingsRevision"], 2)
            self.assertEqual(result["settings"], {"memory": "8192", "steamAutoStart": True})
        self.assertEqual(self.app.store.get("memory"), "8192")

    def test_revisions_do_not_advance_on_validation_or_disk_failure(self):
        with self.assertRaises(ValueError):
            self.save(4, memory="100")
        self.assertNotIn(self.session, self.app.settings_save_sessions)
        with patch.object(self.app.store, "set_many", side_effect=OSError("Disk full")):
            with self.assertRaises(OSError):
                self.save(4, memory="8192")
        self.assertNotIn(self.session, self.app.settings_save_sessions)
        self.assertEqual(self.save(4, memory="8192")["settingsRevision"], 4)

    def test_partial_updates_preserve_other_window_defaults_account_and_running_job(self):
        first = "00000000-0000-0000-0000-000000000001"
        second = "00000000-0000-0000-0000-000000000002"
        self.app.store.set_many({"mode": "direct", "clientId": first})
        self.app.account = account = {"name": "Keep"}
        generation = self.app.auth_generation
        self.app.job["busy"] = True
        WindowStore(self.root).set_many({"mode": "prism", "clientId": second})
        with patch.object(self.app.coordinator, "operation", side_effect=AssertionError("Game files lock")):
            self.save(1, memory="8192", skinSharingEnabled=False)
        persisted = Store(self.root)
        self.assertEqual(persisted.get("clientId"), second)
        self.assertEqual(persisted.get("mode"), "prism")
        self.assertEqual(self.app.store.get("clientId"), first)
        self.assertEqual(persisted.get("skinSharingEnabled"), "0")
        self.assertIs(self.app.account, account)
        self.assertEqual(self.app.auth_generation, generation)
        self.assertTrue(self.app.job["busy"])

    def test_snapshot_failure_cannot_allow_an_older_request_to_replace_committed_data(self):
        with patch("main.privacy.save_snapshot", side_effect=OSError("INI disk failure")):
            with self.assertRaises(OSError):
                self.save(2, memory="12288", skinSharingEnabled=False)
            self.assertEqual(self.app.store.get("memory"), "12288")
            older = self.save(1, memory="8192", skinSharingEnabled=True)
            self.assertTrue(older["ignored"])
            self.assertEqual(older["settings"]["memory"], "12288")
        with patch("main.privacy.save_snapshot") as snapshot, patch.object(self.app.store, "set_many") as write:
            retry = self.save(2, memory="12288", skinSharingEnabled=False)
            snapshot.assert_called_once_with(self.app.store)
            write.assert_not_called()
            self.assertEqual(retry["settings"], {"memory": "12288", "skinSharingEnabled": False})

    def test_revision_validation_is_bounded_and_never_writes(self):
        before = self.app.store.settings()
        for session, revision in [(None, 1), ("bad", 1), ("a" * 33, 1), (self.session, True),
                                  (self.session, 0), (self.session, -1), (self.session, 2**53),
                                  (self.session, 1.5), (self.session, "1")]:
            with self.subTest(session=session, revision=revision), self.assertRaises(ValueError):
                self.app.action("settings", {"settingsSession": session, "settingsRevision": revision,
                                             "steamAutoStart": True})
        self.assertEqual(self.app.store.settings(), before)

    def test_unexpired_sessions_are_not_evicted_and_expired_entries_are_pruned(self):
        with patch("main.time.monotonic", return_value=10000):
            self.app.settings_save_sessions = {f"{i:032x}": (1, 9999) for i in range(256)}
            with self.assertRaises(ValueError):
                self.save(1, memory="8192")
            self.assertEqual(len(self.app.settings_save_sessions), 256)
            self.app.settings_save_sessions["0" * 32] = (1, 6000)
            self.save(1, memory="8192")
            self.assertEqual(len(self.app.settings_save_sessions), 256)
            self.assertNotIn("0" * 32, self.app.settings_save_sessions)

    def test_concurrent_writes_hold_ordering_guard_through_persistence(self):
        entered, release = threading.Event(), threading.Event()
        original = self.app.store.set_many
        errors = []
        def delayed(values):
            if values.get("memory") == "8192":
                entered.set()
                if not release.wait(5):
                    raise AssertionError("Timed out waiting for newer write")
            return original(values)
        def save(revision, value):
            try:
                self.save(revision, memory=value)
            except BaseException as error:
                errors.append(error)
        with patch.object(self.app.store, "set_many", side_effect=delayed):
            first = threading.Thread(target=save, args=(1, "8192"))
            second = threading.Thread(target=save, args=(2, "12288"))
            first.start()
            try:
                self.assertTrue(entered.wait(3))
                second.start()
            finally:
                release.set()
                first.join(5)
                if second.ident:
                    second.join(5)
            self.assertFalse(first.is_alive() or second.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(self.app.store.get("memory"), "12288")
        self.assertEqual(self.app.settings_save_sessions[self.session][0], 2)

    def test_shutdown_and_update_preparation_still_block_preferences(self):
        self.app.uninstall_pending = True
        with self.assertRaises(ValueError):
            self.save(1, memory="8192")
        self.assertNotIn(self.session, self.app.settings_save_sessions)


if __name__ == "__main__":
    unittest.main()
