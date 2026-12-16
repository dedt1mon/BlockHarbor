import tempfile
import unittest
from pathlib import Path

from launcher.experience import ACCENT_COLORS, DEFAULT_APPEARANCE, LIGHT_ACCENT_COLORS, THEME_COLORS, Experience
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
            "fontFamily": "", "theme": "dark", "accent": "green", "themeColor": "#101516", "accentColor": "#c5f478",
            "surfaceColor": None, "textColor": None,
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
            "themeColor": "#4F2A3C", "surfaceColor": "#25313D", "accentColor": "#93D7EC",
            "textColor": "#E5F0FF", "scale": 120, "reducedMotion": True,
        })
        preferences = Experience(Store(self.store.root)).preferences()
        self.assertEqual(preferences["themeColor"], "#4f2a3c")
        self.assertEqual(preferences["accentColor"], "#93d7ec")
        self.assertEqual(preferences["surfaceColor"], "#25313d")
        self.assertEqual(preferences["textColor"], "#e5f0ff")
        self.assertEqual(preferences["scale"], 120)
        self.assertTrue(preferences["reducedMotion"])

    def test_old_window_and_update_controls_preserve_custom_palette(self):
        self.experience.handle("experiencePreferences", {
            "themeColor": "#e9f6fa", "surfaceColor": "#f4f8fa", "accentColor": "#c46a3b",
            "textColor": "#182638", "scale": 100, "reducedMotion": False,
        })
        self.experience.handle("experiencePreferences", {
            "scale": 90, "reducedMotion": True, "checkUpdatesOnStart": False,
        })
        preferences = self.experience.preferences()
        self.assertEqual((preferences["themeColor"], preferences["accentColor"]), ("#e9f6fa", "#c46a3b"))
        self.assertEqual((preferences["surfaceColor"], preferences["textColor"]), ("#f4f8fa", "#182638"))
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
                       {"surfaceColor": "#123"}, {"surfaceColor": None}, {"textColor": "red"},
                       {"textColor": "#ffffff;"}, {"textColor": 42},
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

    def test_reset_restores_only_appearance_and_survives_restart(self):
        self.store.set_many({"uiTheme": "light", "uiAccent": "blue", "uiThemeColor": "#123456",
                             "uiSurfaceColor": "#304050", "uiTextColor": "#deeeef", "uiAccentColor": "#aabbcc",
                             "uiScale": "120", "reducedMotion": "1", "checkUpdatesOnStart": "0",
                             "steamAutoStart": "1", "nickname": "KeepPlayer", "ram": "8192"})
        self.experience.handle("experienceResetPreferences", {})
        values = Store(self.store.root).settings()
        for key, value in DEFAULT_APPEARANCE.items():
            self.assertEqual(values[key], value, key)
        self.assertEqual({key: values[key] for key in ("checkUpdatesOnStart", "steamAutoStart", "nickname", "ram")},
                         {"checkUpdatesOnStart": "0", "steamAutoStart": "1", "nickname": "KeepPlayer", "ram": "8192"})
        self.assertEqual(self.experience.preferences(), {
            "fontFamily": "", "theme": "dark", "accent": "green", "themeColor": "#101516", "surfaceColor": "#192021",
            "accentColor": "#c5f478", "textColor": "#f1f3ec", "scale": 100,
            "reducedMotion": False, "checkUpdatesOnStart": False,
        })

    def test_detail_colors_follow_theme_until_pinned_and_reset_independently(self):
        base = {"scale": 100, "reducedMotion": False}
        details = {"mainBackground": "#18172c", "panel": "#271c24", "mainText": "#FFE6F9",
                   "activeLabel": "#322121", "primaryButton": "#93c942", "deleteButton": "#8d55af", "toggle": "#af82d9",
                   "sidebar": "#112233", "activeTab": "#FEDCBA", "secondaryText": "#DDEEFF",
                   "divider": "#345678", "button": "#524577", "input": "#312071",
                   "scrollbar": "#778899", "progress": "#BCDEEF", "highlight": "#FDA243"}
        self.store.set("uiTheme", "violet")
        self.experience.handle("experiencePreferences", {**base, "detailColors": details})
        self.experience.handle("experiencePreferences", {**base, "checkUpdatesOnStart": False})
        saved = Experience(Store(self.store.root)).preferences()
        self.assertEqual(saved["detailColors"], {key: value.lower() for key, value in details.items()})
        self.assertIsNone(saved["surfaceColor"])
        self.assertEqual(saved["theme"], "violet")
        self.experience.handle("experiencePreferences", {**base, "detailColors": {"sidebar": "#112233"}})
        self.assertEqual(self.experience.preferences()["detailColors"], {"sidebar": "#112233"})
        self.experience.handle("experiencePreferences", {**base, "detailColors": {}})
        self.assertNotIn("detailColors", self.experience.preferences())
        self.experience.handle("experiencePreferences", {**base, "detailColors": details})
        self.experience.handle("experienceResetPreferences", {})
        self.assertNotIn("detailColors", self.experience.preferences())
        self.assertFalse(self.experience.preferences()["checkUpdatesOnStart"])

    def test_changing_and_resetting_selection_preserves_all_prior_theme_values(self):
        base = {"scale": 100, "reducedMotion": False}
        previous = {"themeColor": "#19152c", "surfaceColor": "#332156",
                    "accentColor": "#d381ec", "textColor": "#fffefa"}
        self.experience.handle("experiencePreferences", {**previous, **base, "detailColors": {"progress": "#fe2010"}})
        for step in ({"progress": "#fe2010", "highlight": "#ff3355"}, {"progress": "#fe2010"}, {}):
            self.experience.handle("experiencePreferences", {**base, "detailColors": step})
            saved = Experience(Store(self.store.root)).preferences()
            self.assertEqual({key: saved[key] for key in previous}, previous)
            self.assertEqual(saved.get("detailColors", {}), step)

    def test_only_known_detail_keys_and_hex_values_can_be_saved(self):
        self.store.set("uiDetail:sidebar", "invalid")
        before = self.experience.preferences()
        self.assertNotIn("detailColors", before)
        for details in (None, [], {"any": "#000000"}, {"progress": "#abc"},
                        {"input": 1}, {"button": "#123456", "sidebar": "red;"}):
            with self.subTest(details=details), self.assertRaises(ValueError):
                self.experience.handle("experiencePreferences", {
                    "detailColors": details, "scale": 120, "reducedMotion": True,
                })
            self.assertEqual(self.experience.preferences(), before)

    def test_invalid_saved_new_fields_preserve_automatic_legacy_appearance(self):
        self.store.set_many({"uiThemeColor": "#123456", "uiSurfaceColor": "not a color", "uiTextColor": "#fff"})
        preferences = self.experience.preferences()
        self.assertEqual(preferences["themeColor"], "#123456")
        self.assertIsNone(preferences["surfaceColor"])
        self.assertIsNone(preferences["textColor"])


if __name__ == "__main__":
    unittest.main()
