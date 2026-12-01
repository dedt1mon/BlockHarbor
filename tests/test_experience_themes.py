import tempfile
import unittest
from pathlib import Path

from launcher.experience import COLORS, UI_THEMES, Experience
from launcher.store import Store


class InterfaceThemeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name))
        self.experience = Experience(self.store)

    def test_existing_installation_defaults_keep_dark_green_and_accessibility(self):
        self.store.set_many({"uiScale": "110", "reducedMotion": "1", "checkUpdatesOnStart": "0"})
        self.assertEqual(self.experience.preferences(), {
            "theme": "dark", "accent": "green", "scale": 110,
            "reducedMotion": True, "checkUpdatesOnStart": False,
        })

    def test_all_curated_themes_and_accents_persist_across_service_restart(self):
        for theme in UI_THEMES:
            for accent in COLORS:
                with self.subTest(theme=theme, accent=accent):
                    self.experience.handle("experiencePreferences", {
                        "theme": theme, "accent": accent, "scale": 120, "reducedMotion": True,
                    })
                    self.assertEqual(Experience(self.store).preferences(), {
                        "theme": theme, "accent": accent, "scale": 120,
                        "reducedMotion": True, "checkUpdatesOnStart": True,
                    })

    def test_old_window_and_update_controls_preserve_palette(self):
        self.experience.handle("experiencePreferences", {
            "theme": "violet", "accent": "purple", "scale": 100, "reducedMotion": False,
        })
        self.experience.handle("experiencePreferences", {
            "scale": 90, "reducedMotion": True, "checkUpdatesOnStart": False,
        })
        self.assertEqual(self.experience.preferences(), {
            "theme": "violet", "accent": "purple", "scale": 90,
            "reducedMotion": True, "checkUpdatesOnStart": False,
        })

    def test_unknown_palette_values_are_rejected_atomically(self):
        before = self.experience.preferences()
        for values in ({"theme": "custom"}, {"theme": None}, {"accent": "#fff"},
                       {"accent": []}, {"theme": "light", "accent": "invalid"}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                self.experience.handle("experiencePreferences", {
                    "scale": 120, "reducedMotion": True, **values,
                })
            self.assertEqual(self.experience.preferences(), before)

    def test_invalid_saved_values_fall_back_without_removing_other_preferences(self):
        self.store.set_many({"uiTheme": "unknown", "uiAccent": "broken", "uiScale": "500", "reducedMotion": "1"})
        self.assertEqual(self.experience.preferences(), {
            "theme": "dark", "accent": "green", "scale": 100,
            "reducedMotion": True, "checkUpdatesOnStart": True,
        })


if __name__ == "__main__":
    unittest.main()
