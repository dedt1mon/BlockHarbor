"""Seasonal wizard artwork and native controls must match the launcher."""
from pathlib import Path
import io
import re
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from tools import installer_artwork as art

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
SCRIPT = (TOOLS / "installer_windows.nsi").read_text(encoding="utf-8")
THEME = (TOOLS / "installer_theme/theme.c").read_text(encoding="utf-8")


class InstallerSeasonTests(unittest.TestCase):
    def test_native_and_art_shades_match_the_four_launcher_palettes(self):
        source = (ROOT / "ui/seasons.js").read_text(encoding="utf-8")
        colors = re.findall(r"\{RGB\((\d+,\d+,\d+)\), RGB\((\d+,\d+,\d+)\), "
                            r"RGB\((\d+,\d+,\d+)\), RGB\((\d+,\d+,\d+)\), RGB\((\d+,\d+,\d+)\)", THEME)
        self.assertEqual(len(colors), 4)
        for key, native in zip(("winter", "spring", "summer", "autumn"), colors, strict=True):
            vals = re.search(rf"{key}: \[([^\]]+)\]", source)[1]
            launcher = re.findall(r"#([a-fA-F0-9]{6})", vals.upper())
            artwork = [art.SEASONS[key][name] for name in ("background", "panel", "accent", "text", "muted")]
            with self.subTest(season=key):
                self.assertEqual(launcher, artwork[:4])
                self.assertEqual([bytes(map(int, c.split(","))).hex().upper() for c in native], artwork)

    def test_all_pages_get_distinct_in_package_art_with_valid_nsis_names(self):
        fixture = {season: Image.new("RGB", (201, 184), "#934233") for season in art.SEASONS}
        with tempfile.TemporaryDirectory() as tmp, patch.object(art, "seasonal_scenes", return_value=fixture):
            paths = art.generate(tmp, "3.0.1", seasonal=True)
            self.assertEqual(len(paths), 12)
            self.assertEqual(len({p.read_bytes() for p in paths.values()}), 12)
            for name, path in paths.items():
                season, kind = ("summer", name) if name.count("_") == 1 else name.lower().split("_", 1)
                kind = kind.split("_")[0].lower()
                with self.subTest(name=name):
                    self.assertIn("${" + name + "}", SCRIPT)
                    with Image.open(io.BytesIO(path.read_bytes())) as image:
                        self.assertEqual(image.format, "BMP")
                        self.assertEqual(image.size, tuple(c * art.SCALE for c in art.SIZES[kind]))
                        self.assertEqual(image.getpixel((0, 0)), tuple(bytes.fromhex(art.SEASONS[season]["background"])))
                        if kind != "header":
                            self.assertEqual(image.getpixel((220, 525)), (147, 66, 51))

    def test_wizards_apply_the_same_choice_before_first_dialog_and_keep_pin_help_separate(self):
        start = SCRIPT.split("!macro BrandTheme PREFIX", 1)[1].split("!macroend", 1)[0]
        self.assertLess(start.index("--read-season"), start.index("BlockHarborThemeSeason"))
        self.assertLess(start.index("BlockHarborThemeSeason"), start.index("::$ThemeInitProc(p 0)"))
        self.assertIn('!insertmacro BrandTheme ""', SCRIPT)
        self.assertIn('!insertmacro BrandTheme "un."', SCRIPT)
        self.assertIn("GetLocalTime(&now)", THEME)
        self.assertIn("81 + (now.wMonth % 12) / 3", THEME)
        self.assertNotIn("MUI_FINISHPAGE_SHOWREADME", SCRIPT)
        self.assertNotIn("BH_FinishShortcut", SCRIPT)
        self.assertIn("BH_ShowShortcut", SCRIPT)
        self.assertIn("MUI_FINISHPAGE_RUN_FUNCTION LaunchBlockHarbor", SCRIPT)
        self.assertIn("/blob/development/friend-mod-sync/PRIVACY.md", SCRIPT)
        self.assertIn("/blob/main/PRIVACY.md", SCRIPT)


if __name__ == "__main__":
    unittest.main()
