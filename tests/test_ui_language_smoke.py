"""The browser receipt requires actual glyphs from known installed script faces."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "tools"), *sys.path]):
    import smoke_ui_language as smoke


class ScriptFontReceiptTests(unittest.TestCase):
    @staticmethod
    def font(family, count=3, **extra):
        return {"familyName": family, "postScriptName": "", "isCustomFont": False,
                "glyphCount": count, **extra}

    def test_observed_windows_japanese_semibold_is_a_valid_installed_face(self):
        usage = [self.font("Yu Gothic UI Semibold", postScriptName="YuGothicUI-Semibold")]
        self.assertTrue(smoke.verified_script_fonts(usage, "ja"))

    def test_only_documented_windows_upright_faces_are_accepted(self):
        families = {
            "ja": ("Yu Gothic", "Yu Gothic Light", "Yu Gothic Regular", "Yu Gothic Medium", "Yu Gothic Bold",
                   "Yu Gothic UI", "Yu Gothic UI Light", "Yu Gothic UI Semilight", "Yu Gothic UI Regular",
                   "Yu Gothic UI Semibold", "Yu Gothic UI Bold"),
            "ar": ("Segoe UI", "Segoe UI Light", "Segoe UI Semilight", "Segoe UI Semibold",
                   "Segoe UI Bold", "Segoe UI Black"),
        }
        for language, names in families.items():
            for family in names:
                with self.subTest(language=language, family=family):
                    self.assertTrue(smoke.verified_script_fonts([self.font(family)], language))
                    self.assertTrue(smoke.verified_script_fonts([self.font(family.upper())], language))

    def test_known_linux_and_existing_fallback_faces_still_require_glyphs(self):
        for language, family, count in (("zh-CN", "Microsoft YaHei UI", 2), ("zh-CN", "Noto Sans CJK SC", 2),
                                        ("ja", "Noto Sans CJK JP", 3), ("ja", "Meiryo", 3),
                                        ("ar", "Noto Sans Arabic", 1), ("ar", "Tahoma", 1), ("ar", "Arial", 1)):
            with self.subTest(language=language, family=family):
                self.assertTrue(smoke.verified_script_fonts([self.font(family, count)], language))
                self.assertFalse(smoke.verified_script_fonts([self.font(family, 0)], language))

    def test_prefixes_wrong_script_and_postscript_claims_do_not_admit_fallbacks(self):
        for language, names in {
            "ja": ("Arial", "Segoe UI", "Yu Gothic UI Symbol", "Yu Gothic UI Semibold Fallback", "YuGothicUI-Semibold", ""),
            "ar": ("Inter", "Arial Black", "Segoe UI Symbol", "Segoe UI Emoji", "Segoe UI Semibold Fallback", "SegoeUI-Semibold", ""),
            "zh-CN": ("Arial", "Segoe UI", "Microsoft YaHei UI Fallback"),
        }.items():
            for family in names:
                with self.subTest(language=language, family=family):
                    # An approved-looking PostScript name cannot override the real family.
                    font = self.font(family, postScriptName="YuGothicUI-Semibold" if language == "ja" else "SegoeUI-Semibold")
                    self.assertFalse(smoke.verified_script_fonts([font], language))

    def test_missing_partial_custom_or_mixed_glyph_usage_is_rejected(self):
        for language, family, required in (("ja", "Yu Gothic UI Semibold", 3), ("zh-CN", "Microsoft YaHei UI", 2),
                                            ("ar", "Segoe UI Semibold", 1)):
            invalid = ([], [self.font(family, 0)], [self.font(family, required - 1)],
                       [self.font(family, required, isCustomFont=True)],
                       [self.font(family, required), self.font("Fallback", 1)])
            for usage in invalid:
                with self.subTest(language=language, usage=usage):
                    self.assertFalse(smoke.verified_script_fonts(usage, language))


if __name__ == "__main__":
    unittest.main()
