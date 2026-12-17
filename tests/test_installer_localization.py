"""Installer language data must stay complete and cannot inject NSIS code."""

import codecs
import copy
import ctypes
import json
import os
import re
import shutil
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tools import installer_localization as localization
from tools import verify_installer_languages as resource_check


def version_block(key, value=b"", *, text=False, children=()):
    """Build the documented aligned binary form emitted by NSIS."""
    data = bytearray(struct.pack("<HHH", 0, len(value) // 2 if text else len(value), int(text)))
    data.extend((key + "\0").encode("utf-16-le"))
    data.extend(b"\0" * (-len(data) % 4))
    data.extend(value)
    for child in children:
        data.extend(b"\0" * (-len(data) % 4))
        data.extend(child)
    struct.pack_into("<H", data, 0, len(data))
    return bytes(data)


def nsis_version_resource(language, descriptions, *, string_language=None, advertised=None,
                          include_description=True):
    # NSIS ExportToStream(Index) stores only Index's strings but advertises all
    # languages (selected first), then AddVersionInfo emits a PE leaf per Index.
    codepages = {1049: 1251, 1045: 1250, 2052: 936, 1041: 932, 1025: 1256}
    pairs = [(value, codepages.get(value, 1252)) for value in descriptions]
    pairs.sort(key=lambda pair: pair[0] != language)
    if advertised is not None:
        pairs = advertised
    selected = language if string_language is None else string_language
    description = version_block("FileDescription", (descriptions[language] + "\0").encode("utf-16-le"), text=True)
    strings = version_block(f"{selected:04x}{codepages.get(selected, 1252):04x}",
                            children=[description] if include_description else [])
    translation = version_block("Translation", b"".join(struct.pack("<HH", *pair) for pair in pairs))
    fixed = struct.pack("<13I", 0xfeef04bd, 0x10000, *([0] * 11))
    return version_block("VS_VERSION_INFO", fixed, children=[
        version_block("StringFileInfo", children=[strings]),
        version_block("VarFileInfo", children=[translation]),
    ])


class InstallerLocalizationTests(unittest.TestCase):
    def test_all_supported_languages_cover_runtime_messages_and_file_resources(self):
        catalog = localization.read_catalog()
        self.assertEqual(set(catalog), {"ru", "en", "de", "es", "fr", "pt-BR", "pl", "zh-CN", "ja", "ar"})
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
            self.assertIn("インストールと BlockHarbor", staged)
            self.assertIn("اختر لغة التثبيت", staged)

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

    def test_directory_modal_and_shortcut_options_are_localized_for_both_channels(self):
        # Native buffers count UTF-16 code units, including a terminating NUL.
        limits = {"FolderTitle": 128, "FolderSearch": 128, "FolderDrives": 64, "FolderUp": 64,
                  "FolderChoose": 64, "FolderEmpty": 128, "FolderUnavailable": 128}
        for profile in ("stable", "development"):
            for locale, messages in localization.read_catalog(profile=profile).items():
                with self.subTest(profile=profile, locale=locale):
                    self.assertEqual(len({messages[k] for k in (
                        "DesktopShortcut", "StartPin", "TaskbarPin")}), 3)
                    self.assertNotIn("FinishShortcut", messages)
                    for key, limit in limits.items():
                        self.assertLess(len(messages[key].encode("utf-16-le")) // 2, limit, key)
                        self.assertNotIn("\n", messages[key])

    def test_native_directory_callback_never_interpolates_translations_into_a_system_call(self):
        script = Path(localization.__file__).with_name("installer_windows.nsi").read_text(encoding="utf-8")
        body = script.split("Function ApplyDirectoryTheme", 1)[1].split("FunctionEnd", 1)[0]
        call = next(line for line in body.splitlines() if "::$ThemeFoldersProc(" in line)
        self.assertNotIn("$(", call)
        self.assertEqual(re.findall(r"w r(\d)", call), list("012345678"))
        self.assertEqual(re.findall(r"Push \$(\d)", body), re.findall(r"Pop \$(\d)", body)[::-1])

    def test_development_copy_identifies_its_data_shortcuts_and_resources(self):
        stable = localization.read_catalog()
        development = localization.read_catalog(profile="development")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            default = localization.stage_include(root / "default.nsh").read_bytes()
            explicit = localization.stage_include(root / "stable.nsh", profile="stable").read_bytes()
            self.assertEqual(default, explicit)
            staged = localization.stage_include(root / "dev.nsh", profile="development").read_text(encoding="utf-8-sig")
        self.assertIn('"ProductName" "BlockHarbor Development"', staged)
        self.assertIn('Delete "$SMPROGRAMS\\BlockHarbor Development\\', staged)
        self.assertNotIn('Delete "$SMPROGRAMS\\BlockHarbor\\', staged)
        for locale in localization.LANGUAGES:
            self.assertIn("BlockHarbor-Dev", development[locale]["DataLocation"])
            self.assertNotIn("BlockHarbor Development", development[locale]["DataLocation"])
            self.assertIn("BlockHarbor Development", development[locale]["FileDescription"])
        descriptions = {language_id: development[locale]["FileDescription"]
                        for locale, (_, language_id) in localization.LANGUAGES.items()}
        with mock.patch.object(resource_check, "read_descriptions", return_value=descriptions):
            self.assertEqual(resource_check.verify(Path("dev.exe"), profile="development")["verifiedLanguages"], 10)
            with self.assertRaisesRegex(ValueError, "description differs"):
                resource_check.verify(Path("dev.exe"))
        self.assertEqual(localization.read_catalog(), stable)

    def test_resource_verification_requires_every_language_and_exact_unicode(self):
        catalog = localization.read_catalog()
        descriptions = {language_id: catalog[locale]["FileDescription"]
                        for locale, (_, language_id) in localization.LANGUAGES.items()}
        with mock.patch.object(resource_check, "read_descriptions", return_value=descriptions):
            self.assertEqual(resource_check.verify(Path("setup.exe"))["verifiedLanguages"], 10)
        for language_id in descriptions:
            damaged = dict(descriptions)
            damaged[language_id] += "\ufffd"
            with self.subTest(language=language_id), mock.patch.object(resource_check, "read_descriptions", return_value=damaged):
                with self.assertRaisesRegex(ValueError, "description differs"):
                    resource_check.verify(Path("setup.exe"))
        with mock.patch.object(resource_check, "read_descriptions", return_value={1033: descriptions[1033]}):
            with self.assertRaisesRegex(ValueError, "ten"):
                resource_check.verify(Path("setup.exe"))


class CompiledInstallerResourceTests(unittest.TestCase):
    def setUp(self):
        catalog = localization.read_catalog()
        self.descriptions = {language_id: catalog[locale]["FileDescription"]
                             for locale, (_, language_id) in localization.LANGUAGES.items()}
        self.resources = [(1, language, nsis_version_resource(language, self.descriptions))
                          for language in self.descriptions]

    def verify_resources(self, resources):
        with mock.patch.object(resource_check, "read_version_resources", return_value=resources):
            return resource_check.verify(Path("setup.exe"))

    def test_separate_nsis_resources_verify_all_ten_languages(self):
        report = self.verify_resources(self.resources)
        self.assertEqual(report["verifiedLanguages"], 10)
        self.assertEqual(report["descriptions"], {locale: self.descriptions[language]
                                                for locale, (_, language) in localization.LANGUAGES.items()})

    def test_advertising_a_missing_language_does_not_supply_its_resource(self):
        for missing in self.descriptions:
            with self.subTest(missing=missing), self.assertRaisesRegex(ValueError, "compiled language resources"):
                self.verify_resources([resource for resource in self.resources if resource[1] != missing])

    def test_resource_leaf_must_contain_its_own_language_strings(self):
        damaged = list(self.resources)
        damaged[0] = (1, 1033, nsis_version_resource(1033, self.descriptions, string_language=1031))
        with self.assertRaisesRegex(ValueError, "own StringFileInfo/040904e4"):
            self.verify_resources(damaged)

    def test_repeated_language_under_another_resource_name_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Repeated installer language"):
            self.verify_resources([*self.resources, (2, 1033, self.resources[0][2])])

    def test_missing_description_cannot_be_replaced_by_another_language(self):
        damaged = list(self.resources)
        damaged[0] = (1, 1033, nsis_version_resource(1033, self.descriptions, include_description=False))
        with self.assertRaisesRegex(ValueError, "Missing compiled installer resource"):
            self.verify_resources(damaged)

    def test_duplicate_or_inconsistent_advertised_pairs_are_rejected(self):
        for advertised, error in [
            ([(1033, 1252), (1033, 1200)], "Repeated installer language/code-page"),
            ([(1031, 1252)], "absent from its Translation table"),
            ([(1033, 1252)], "differs from its compiled language resources"),
        ]:
            damaged = list(self.resources)
            damaged[0] = (1, 1033, nsis_version_resource(1033, self.descriptions, advertised=advertised))
            with self.subTest(advertised=advertised), self.assertRaisesRegex(ValueError, error):
                self.verify_resources(damaged)

    def test_corrupted_raw_unicode_is_rejected(self):
        damaged = list(self.resources)
        raw = damaged[0][2]
        needle = (self.descriptions[1033] + "\0").encode("utf-16-le")
        raw = raw.replace(needle, b"\x00\xd8" + needle[2:], 1)
        damaged[0] = (1, 1033, raw)
        with self.assertRaises(UnicodeDecodeError):
            self.verify_resources(damaged)

    def test_resource_block_lengths_cannot_escape_their_parent(self):
        raw = self.resources[0][2]
        bad_child = bytearray(raw)
        child_start = raw.index("StringFileInfo\0".encode("utf-16-le")) - 6
        struct.pack_into("<H", bad_child, child_start, len(raw))
        for damaged in [raw[:-1], bytes(bad_child), b"\0" * 6]:
            with self.subTest(size=len(damaged)), self.assertRaises(ValueError):
                resource_check.parse_version_block(damaged)

    @unittest.skipUnless(os.name == "nt", "Actual PE resource enumeration requires Windows")
    def test_native_pe_enumerates_separate_nsis_translation_resources(self):
        # Replace resources on a temporary copy of the interpreter's PE. It is
        # loaded only as data, never executed; no compiler/NSIS install needed.
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True, winmode=0x800)
        kernel.BeginUpdateResourceW.argtypes = [wintypes.LPCWSTR, wintypes.BOOL]
        kernel.BeginUpdateResourceW.restype = wintypes.HANDLE
        kernel.UpdateResourceW.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
                                          wintypes.WORD, ctypes.c_void_p, wintypes.DWORD]
        kernel.UpdateResourceW.restype = wintypes.BOOL
        kernel.EndUpdateResourceW.argtypes = [wintypes.HANDLE, wintypes.BOOL]
        kernel.EndUpdateResourceW.restype = wintypes.BOOL
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "separate-version-resources.exe"
            shutil.copyfile(sys.executable, path)
            update = kernel.BeginUpdateResourceW(str(path), True)
            if not update:
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                for name, language, data in self.resources:
                    buffer = ctypes.create_string_buffer(data)
                    if not kernel.UpdateResourceW(update, 16, name, language, buffer, len(data)):
                        raise ctypes.WinError(ctypes.get_last_error())
            except BaseException:
                kernel.EndUpdateResourceW(update, True)
                raise
            if not kernel.EndUpdateResourceW(update, False):
                raise ctypes.WinError(ctypes.get_last_error())
            actual = resource_check.read_version_resources(path)
            self.assertEqual({(name, language) for name, language, _ in actual},
                             {(name, language) for name, language, _ in self.resources})
            self.assertEqual(resource_check.read_descriptions(path), self.descriptions)
            self.assertEqual(resource_check.verify(path)["verifiedLanguages"], 10)


if __name__ == "__main__":
    unittest.main()
