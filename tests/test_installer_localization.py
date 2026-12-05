"""Installer language data must stay complete and cannot inject NSIS code."""

import codecs
import copy
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tools import installer_localization as localization
from tools import verify_installer_languages as resource_check


class InstallerLocalizationTests(unittest.TestCase):
    def test_all_supported_languages_cover_runtime_messages_and_file_resources(self):
        catalog = localization.read_catalog()
        self.assertEqual(set(catalog), {"ru", "en", "de", "es", "fr", "pt-BR", "pl", "zh-CN"})
        source = Path(localization.__file__).with_name("installer_windows.nsi").read_text(encoding="utf-8")
        runtime_keys = set(re.findall(r"\$\(BH_([A-Za-z0-9]+)\)", source))
        self.assertEqual(runtime_keys | {"FileDescription"}, set(catalog["en"]))
        with tempfile.TemporaryDirectory() as temporary:
            target = localization.stage_include(Path(temporary) / "locales.nsh")
            self.assertTrue(target.read_bytes().startswith(codecs.BOM_UTF8))
            staged = target.read_text(encoding="utf-8-sig")
            for locale, (nsis_name, language_id) in localization.LANGUAGES.items():
                self.assertIn(f'!insertmacro MUI_LANGUAGE "{nsis_name}"', staged)
                self.assertEqual(len(re.findall(rf"^LangString BH_\w+ {language_id} ", staged, re.M)), len(catalog[locale]))
                self.assertIn(f'VIAddVersionKey /LANG={language_id} "FileDescription"', staged)
            self.assertIn("Выбери язык", staged)
            self.assertIn("选择安装程序", staged)

    def test_dollars_quotes_and_newlines_are_data_inside_a_single_nsis_string(self):
        catalog = localization.read_catalog()
        catalog["fr"]["WelcomeBody"] = 'Literal $(^Name) "quoted"\n!system dangerous'
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "catalog.json"
            path.write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
            staged = localization.stage_include(root / "locales.nsh", catalog=path).read_text(encoding="utf-8-sig")
            row = next(line for line in staged.splitlines() if line.startswith("LangString BH_WelcomeBody 1036 "))
            self.assertIn("$$(^Name)", row)
            self.assertIn('$\\"quoted$\\"', row)
            self.assertIn("$\\r$\\n!system dangerous", row)
            self.assertNotRegex(staged, r"(?m)^!system")

    def test_missing_or_unsafe_translation_blocks_the_build(self):
        original = localization.read_catalog()
        mutations = [
            lambda data: data.pop("zh-CN"),
            lambda data: data["de"].pop("CancelSetup"),
            lambda data: data["en"].update(UnknownExtra="unused"),
            lambda data: data["es"].update(WelcomeTitle=""),
            lambda data: data["fr"].update(WelcomeTitle="bad\0value"),
            lambda data: data["fr"].update(WelcomeTitle="${APP_VERSION}"),
            lambda data: data["fr"].update(WelcomeTitle="$%PATH%"),
            lambda data: data["pl"].update(UninstallShortcut="../outside"),
            lambda data: data["pt-BR"].update(UninstallShortcut="other\\file"),
        ]
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "catalog.json"
            for mutate in mutations:
                changed = copy.deepcopy(original)
                mutate(changed)
                path.write_text(json.dumps(changed), encoding="utf-8")
                with self.subTest(change=mutate), self.assertRaises(ValueError):
                    localization.read_catalog(path)

    def test_resource_verification_requires_every_language_and_exact_unicode(self):
        catalog = localization.read_catalog()
        descriptions = {language_id: catalog[locale]["FileDescription"]
                        for locale, (_, language_id) in localization.LANGUAGES.items()}
        with mock.patch.object(resource_check, "read_descriptions", return_value=descriptions):
            self.assertEqual(resource_check.verify(Path("setup.exe"))["verifiedLanguages"], 8)
        for language_id in descriptions:
            damaged = dict(descriptions)
            damaged[language_id] += "\ufffd"
            with self.subTest(language=language_id), mock.patch.object(resource_check, "read_descriptions", return_value=damaged):
                with self.assertRaisesRegex(ValueError, "description differs"):
                    resource_check.verify(Path("setup.exe"))
        with mock.patch.object(resource_check, "read_descriptions", return_value={1033: descriptions[1033]}):
            with self.assertRaisesRegex(ValueError, "eight"):
                resource_check.verify(Path("setup.exe"))


if __name__ == "__main__":
    unittest.main()
