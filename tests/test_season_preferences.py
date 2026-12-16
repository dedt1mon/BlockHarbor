"""The season preview belongs to the Development appearance settings only."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from launcher import product
from launcher.experience import Experience
from launcher.store import Store


class SeasonPreferencesTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(product, "_identity", product.make_identity("development", "a" * 40)))
        self.store = Store(root)
        self.ui = Experience(self.store)

    def save(self, **values):
        return self.ui.handle("experiencePreferences", {"scale": 100, "reducedMotion": False, **values})

    def test_default_all_choices_and_invalid_stored_value(self):
        self.assertEqual(self.ui.preferences()["season"], "auto")
        self.assertNotIn("uiSeason", self.store.settings())
        for season in ("winter", "spring", "summer", "autumn", "auto"):
            with self.subTest(season=season):
                self.save(season=season)
                reopened = Experience(Store(self.store.root))
                self.assertEqual(reopened.state()["preferences"]["season"], season)
        self.store.set("uiSeason", "unknown")
        self.assertEqual(self.ui.preferences()["season"], "auto")
        self.assertEqual(self.store.get("uiSeason"), "unknown")

    def test_partial_writes_and_reset_are_independent_of_palette(self):
        self.save(themeColor="#abcdef", detailColors={"primaryButton": "#cbf8e1"}, checkUpdatesOnStart=False)
        before = self.ui.preferences()
        self.save(season="winter")
        self.assertEqual(self.ui.preferences(), {**before, "season": "winter"})
        self.save(scale=110, detailColors={"sidebar": "#102030"})
        self.assertEqual(self.ui.preferences()["season"], "winter")
        self.ui.handle("experienceResetPreferences", {})
        prefs = self.ui.preferences()
        self.assertEqual(prefs["season"], "auto")
        self.assertFalse(prefs["checkUpdatesOnStart"])

    def test_invalid_input_is_atomic_and_keeps_revision_available(self):
        ordered = {"appearanceSession": "f" * 32, "appearanceRevision": 4}
        before = self.store.settings()
        for bad in ("", "Winter", "fall", "auto ", None, True, 1, ["spring"], {"season": "winter"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.save(**ordered, scale=120, season=bad)
            self.assertEqual(self.store.settings(), before)
        self.save(**ordered, season="autumn")
        self.assertEqual(self.ui.preferences()["season"], "autumn")
        self.assertTrue(self.save(**ordered, season="summer")["ignored"])
        self.assertEqual(self.ui.preferences()["season"], "autumn")

    def test_stable_ignores_browser_value_and_does_not_touch_preview_on_reset(self):
        with patch.object(product, "_identity", product.make_identity("stable", "b" * 40)):
            self.save(season="summer", scale=90)
            self.assertNotIn("uiSeason", self.store.settings())
            self.assertEqual(self.ui.preferences()["scale"], 90)
            self.store.set("uiSeason", "spring")
            self.assertNotIn("season", self.ui.state()["preferences"])
            self.save(season="winter")
            self.ui.handle("experienceResetPreferences", {})
            self.assertEqual(self.store.get("uiSeason"), "spring")
            self.assertNotIn("season", self.ui.preferences())


if __name__ == "__main__":
    unittest.main()
