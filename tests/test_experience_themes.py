import tempfile
import unittest
from pathlib import Path

from launcher.experience import ACCENT_COLORS, LIGHT_ACCENT_COLORS, THEME_COLORS, Experience
from launcher.store import Store


class InterfaceThemeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name))
        self.experience = Experience(self.store)

    def test_existing_installation_defaults_keep_colors_and_accessibility(self):
        self.store.set_many({"uiScale": "110", "reducedMotion": "1", "checkUpdatesOnStart": "0"})
        self.assertEqual(self.experience.preferences(), {
            "theme": "dark", "accent": "green", "themeColor": "#101516", "accentColor": "#c5f478",
            "scale": 110, "reducedMotion": True, "checkUpdatesOnStart": False,
        })

    def test_old_saved_palettes_migrate_to_their_actual_colors(self):
        for theme, background in THEME_COLORS.items():
            for accent, color in (LIGHT_ACCENT_COLORS if theme == "light" else ACCENT_COLORS).items():
                with self.subTest(theme=theme, accent=accent):
                    self.store.set_many({"uiTheme": theme, "uiAccent": accent})
                    preferences = Experience(self.store).preferences()
                    self.assertEqual(preferences["themeColor"], background)
                    self.assertEqual(preferences["accentColor"], color)

    def test_custom_colors_are_normalized_and_survive_service_restart(self):
        self.experience.handle("experiencePreferences", {
            "themeColor": "#4F2A3C", "accentColor": "#93D7EC", "scale": 120, "reducedMotion": True,
        })
        preferences = Experience(Store(self.store.root)).preferences()
        self.assertEqual(preferences["themeColor"], "#4f2a3c")
        self.assertEqual(preferences["accentColor"], "#93d7ec")
        self.assertEqual(preferences["scale"], 120)
        self.assertTrue(preferences["reducedMotion"])

    def test_old_window_and_update_controls_preserve_custom_palette(self):
        self.experience.handle("experiencePreferences", {
            "themeColor": "#e9f6fa", "accentColor": "#c46a3b", "scale": 100, "reducedMotion": False,
        })
        self.experience.handle("experiencePreferences", {
            "scale": 90, "reducedMotion": True, "checkUpdatesOnStart": False,
        })
        preferences = self.experience.preferences()
        self.assertEqual((preferences["themeColor"], preferences["accentColor"]), ("#e9f6fa", "#c46a3b"))
        self.assertEqual(preferences["scale"], 90)
        self.assertTrue(preferences["reducedMotion"])
        self.assertFalse(preferences["checkUpdatesOnStart"])

    def test_explicit_legacy_palette_save_still_works_for_an_older_window(self):
        self.experience.handle("experiencePreferences", {
            "theme": "light", "accent": "purple", "scale": 100, "reducedMotion": False,
        })
        preferences = self.experience.preferences()
        self.assertEqual((preferences["themeColor"], preferences["accentColor"]), ("#edf1f4", "#7146af"))

    def test_invalid_colors_are_rejected_without_partially_saving_other_fields(self):
        before = self.experience.preferences()
        for values in ({"theme": "custom"}, {"theme": None}, {"accent": "#fff"},
                       {"accent": []}, {"themeColor": "#fff"}, {"themeColor": "123456"},
                       {"themeColor": "#12345g"}, {"accentColor": None}, {"accentColor": []},
                       {"themeColor": "#123456", "accentColor": "#abcdef;"}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                self.experience.handle("experiencePreferences", {
                    "scale": 120, "reducedMotion": True, **values,
                })
            self.assertEqual(self.experience.preferences(), before)

    def test_invalid_saved_colors_fall_back_to_the_existing_palette(self):
        self.store.set_many({"uiTheme": "violet", "uiAccent": "blue", "uiThemeColor": "broken",
                             "uiAccentColor": "#123", "uiScale": "500", "reducedMotion": "1"})
        preferences = self.experience.preferences()
        self.assertEqual((preferences["themeColor"], preferences["accentColor"]), ("#191420", "#9bcaff"))
        self.assertEqual(preferences["scale"], 100)
        self.assertTrue(preferences["reducedMotion"])


if __name__ == "__main__":
    unittest.main()
