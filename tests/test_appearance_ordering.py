"""A last keepalive save wins over older requests without changing other settings."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from launcher.experience import Experience, DEFAULT_APPEARANCE
from launcher.store import Store


class AppearanceOrderingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = Store(Path(temporary.name))
        self.experience = Experience(self.store)
        self.session = "01234567-89ab-4cde-8fab-0123456789ab"

    def save(self, revision, color, session=None, **extra):
        return self.experience.handle("experiencePreferences", {
            "appearanceSession": session or self.session, "appearanceRevision": revision,
            "accentColor": color, "scale": 100, "reducedMotion": False, **extra,
        })

    def test_latest_arriving_first_blocks_older_and_duplicate_mutations(self):
        self.save(2, "#123456")
        before = self.store.settings()
        for revision in (1, 2):
            result = self.save(revision, "#abcdef", scale=120, reducedMotion=True)
            self.assertTrue(result["ignored"])
            self.assertEqual(result["appearanceRevision"], 2)
            self.assertEqual(self.store.settings(), before)
        self.save(3, "#345678")
        self.assertEqual(self.experience.preferences()["accentColor"], "#345678")

    def test_other_pages_and_legacy_update_controls_remain_independent(self):
        self.store.set_many({"nickname": "KeepPlayer", "steamAutoStart": "1"})
        self.save(50, "#123456")
        self.save(1, "#abcdef", session="b" * 32)
        self.experience.handle("experiencePreferences", {
            "scale": 110, "reducedMotion": True, "checkUpdatesOnStart": False,
        })
        preferences = self.experience.preferences()
        self.assertEqual(preferences["accentColor"], "#abcdef")
        self.assertEqual(preferences["scale"], 110)
        self.assertTrue(preferences["reducedMotion"])
        self.assertFalse(preferences["checkUpdatesOnStart"])
        self.assertEqual(self.store.get("nickname"), "KeepPlayer")
        self.assertEqual(self.store.get("steamAutoStart"), "1")

    def test_failed_database_write_does_not_consume_revision(self):
        with patch.object(self.store, "set_many", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                self.save(7, "#123456")
        result = self.save(7, "#abcdef")
        self.assertNotIn("ignored", result)
        self.assertEqual(self.experience.preferences()["accentColor"], "#abcdef")

    def test_revision_guard_and_database_commit_share_one_lock(self):
        entered, release = threading.Event(), threading.Event()
        original = self.store.set_many

        def delayed(values):
            if values.get("uiAccentColor") == "#123456":
                entered.set()
                if not release.wait(3):
                    raise TimeoutError("Test did not release the write")
            return original(values)

        with patch.object(self.store, "set_many", side_effect=delayed), ThreadPoolExecutor(max_workers=2) as pool:
            newest = pool.submit(self.save, 2, "#123456")
            self.assertTrue(entered.wait(2))
            older = pool.submit(self.save, 1, "#abcdef")
            release.set()
            self.assertNotIn("ignored", newest.result(timeout=3))
            self.assertTrue(older.result(timeout=3)["ignored"])
        self.assertEqual(self.experience.preferences()["accentColor"], "#123456")

    def test_invalid_ordering_metadata_cannot_partially_change_preferences(self):
        before = self.store.settings()
        invalid = (
            {"appearanceSession": self.session}, {"appearanceRevision": 1},
            {"appearanceSession": "bad", "appearanceRevision": 1},
            {"appearanceSession": self.session, "appearanceRevision": True},
            {"appearanceSession": self.session, "appearanceRevision": 0},
            {"appearanceSession": self.session, "appearanceRevision": -1},
            {"appearanceSession": self.session, "appearanceRevision": 2**53},
            {"appearanceSession": self.session, "appearanceRevision": "1"},
        )
        for metadata in invalid:
            with self.subTest(metadata=metadata), self.assertRaises(ValueError):
                self.experience.handle("experiencePreferences", {
                    "accentColor": "#123456", "scale": 120, "reducedMotion": True, **metadata,
                })
            self.assertEqual(self.store.settings(), before)

    def test_ordered_reset_cannot_be_reverted_by_older_save(self):
        self.save(1, "#123456")
        self.store.set("checkUpdatesOnStart", "0")
        self.experience.handle("experienceResetPreferences", {
            "appearanceSession": self.session, "appearanceRevision": 3,
        })
        self.assertTrue(self.save(2, "#abcdef")["ignored"])
        values = self.store.settings()
        self.assertTrue(all(values[key] == value for key, value in DEFAULT_APPEARANCE.items()))
        self.assertEqual(values["checkUpdatesOnStart"], "0")

    def test_session_limit_does_not_evict_active_ordering_and_expired_entries_are_pruned(self):
        with patch("launcher.experience.APPEARANCE_SESSION_LIMIT", 2), \
             patch("launcher.experience.time.monotonic", return_value=100):
            self.save(10, "#123456")
            self.save(1, "#abcdef", session="b" * 32)
            with self.assertRaisesRegex(ValueError, "сессий"):
                self.save(1, "#000000", session="c" * 32)
            self.assertTrue(self.save(9, "#ffffff")["ignored"])
            self.assertEqual(self.experience.preferences()["accentColor"], "#abcdef")
        with patch("launcher.experience.time.monotonic", return_value=4000):
            self.save(1, "#234567", session="c" * 32)
        self.assertEqual(set(self.experience._appearance_sessions), {"c" * 32})


if __name__ == "__main__":
    unittest.main()
