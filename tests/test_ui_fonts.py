"""The installed font list stays on the machine and off the startup path."""
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from launcher import ui_fonts
from launcher.experience import Experience
from launcher.store import Store


class FontSettingsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ui = Experience(Store(self.root))
        cache = patch.multiple(ui_fonts, _families=(), _expires=0.)
        cache.start()
        self.addCleanup(cache.stop)

    def save(self, **extra):
        self.ui.handle("experiencePreferences", {"scale": 110, "reducedMotion": True, **extra})

    def test_lazy_local_enumeration_sorts_and_skips_vertical_and_icon_faces(self):
        names = ["@Segoe", "Segoe UI", "segoe ui", "Arial", "Тест", "Wingdings", "Symbol", "Segoe MDL2 Assets"]
        with patch.object(ui_fonts, "_local", return_value=names) as read:
            self.assertEqual(self.ui.preferences()["fontFamily"], "")
            read.assert_not_called()
            for _ in range(2):
                self.assertEqual(self.ui.handle("experienceFonts", {})["families"], ("Arial", "Segoe UI", "Тест"))
            read.assert_called_once()

    def test_restart_color_only_write_and_reset(self):
        with patch.object(ui_fonts, "_local", return_value=["Тест"]):
            self.save(fontFamily="Тест")
            self.save(detailColors={"button": "#ff77aa"})
        with patch.object(ui_fonts, "_local", side_effect=AssertionError("unexpected font scan")):
            new = Experience(Store(self.root))
            p = new.preferences()
            self.assertEqual((p["fontFamily"], p["scale"], p["reducedMotion"]), ("Тест", 110, True))
            self.assertEqual(p["detailColors"]["button"], "#ff77aa")
            new.handle("experienceResetPreferences", {})
            self.assertEqual(new.preferences()["fontFamily"], "")

    def test_missing_provider_preserves_settings_and_allows_default(self):
        for exc in [FileNotFoundError(), subprocess.TimeoutExpired("fc-list", 2)]:
            with patch.object(ui_fonts, "_local", side_effect=exc), patch.object(ui_fonts, "_expires", 0):
                self.assertEqual(self.ui.handle("experienceFonts", {})["families"], ())
                self.save(fontFamily="")
                self.assertEqual(self.ui.preferences()["scale"], 110)

    def test_bad_name_or_unavailable_family_cannot_overwrite_saved_preference(self):
        with patch.object(ui_fonts, "_local", return_value=["Arial","<style>","x\ny"]):
            self.save(fontFamily="Arial")
            for name in ["Unknown", None, "x\ny", "A"*129, 'foo";', "<style>", {}, "x\u202ey"]:
                with self.subTest(name=name), self.assertRaises(ValueError):
                    self.save(fontFamily=name)
                self.assertEqual(self.ui.preferences()["fontFamily"], "Arial")
            self.ui.store.set("uiFont", "<bad>")
            self.assertEqual(self.ui.preferences()["fontFamily"], "")
