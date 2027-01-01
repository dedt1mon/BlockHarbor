"""Offline tests for installer artwork, native layout and wizard resources."""
import ctypes
import ctypes.util
import io
import sqlite3
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import unittest

from PIL import Image

HERE = Path(__file__).resolve().parent
ART = runpy.run_path(str(HERE / "installer_artwork.py"))
BUILDER = runpy.run_path(str(HERE.parent / "build_setup.py"))


class WizardTests(unittest.TestCase):
    def test_native_translations_and_shortcuts(self):
        copies = json.loads((HERE / "languages.json").read_text(encoding="utf-8"))
        theme = (HERE / "theme.c").read_text(encoding="utf-8")
        installer = (HERE / "installer.nsi").read_text(encoding="utf-8")
        self.assertEqual(len(copies), 10)
        self.assertIn('!define NAME "BlockHarbor"', installer)
        self.assertIn('VIAddVersionKey "ProductName" "${NAME}"', installer)
        self.assertIn('WriteRegStr HKCU "${ARP}" "DisplayName" "${NAME}"', installer)
        for language, strings in copies.items():
            with self.subTest(language=language):
                self.assertEqual(strings.keys(), copies["English"].keys())
                self.assertNotIn("BlockHarbor 4", " ".join(strings.values()))
                self.assertNotIn("Development", " ".join(strings.values()))
                self.assertIn("BlockHarbor", strings["WelcomeTitle"])
                self.assertIn(r"%LOCALAPPDATA%\BlockHarbor-4", strings["DataLocation"])
                self.assertTrue(all(value.strip() for value in strings.values()))
                self.assertFalse({"Purge", "RemoveAllSummary", "ShortcutSubtitle",
                                  "ShortcutBody", "PinTitle", "PinTaskbarAction"} & strings.keys())
                self.assertTrue({"StartPin", "TaskbarPin", "DesktopShortcut", "PinBody",
                                 "FinishLabel", "RemoveApp", "RemoveAll"} <= strings.keys())
                self.assertIn(f'L"{strings["LanguagePrompt"]}"', theme)
        self.assertEqual(copies["Russian"]["StartPin"], "Закрепить на начальном экране")
        self.assertEqual(copies["Russian"]["TaskbarPin"], "Закрепить на панели задач")
        shortcut = installer[installer.index("Function ShortcutPage"):installer.index("Function LaunchBlockHarbor")]
        self.assertEqual(shortcut.count("NSD_CreateCheckbox"), 3)
        self.assertNotIn("NSD_CreateLabel", shortcut)
        self.assertIn("nsDialogs::OnBack", shortcut)
        for option in ("TaskbarPin", "StartPin"):
            self.assertIn(f"StrCpy ${option} 0", installer)
            self.assertIn(f"NSD_GetState}} ${option}Checkbox ${option}", shortcut)
            self.assertIn(f"NSD_SetState}} ${option}Checkbox ${option}", shortcut)
        self.assertNotIn("PinHelpPage", installer)
        self.assertIn('explorer.exe" \'/select,"$PinPath"\'', installer)
        shortcuts = [line.strip() for line in installer.splitlines()
                     if line.lstrip().lower().startswith("createshortcut ")]
        self.assertEqual(len(shortcuts), 2)
        for where in ("SMPROGRAMS", "DESKTOP"):
            self.assertTrue(any(line.startswith('CreateShortcut "$' + where + '\\') for line in shortcuts))
        self.assertTrue(all('$LinkIcon' in line for line in shortcuts))
        suffixes = theme.split("WCHAR *const suffixes[] = {", 1)[1].split("};", 1)[0]
        self.assertIn('L"-4.ico"', suffixes)
        for season in BUILDER["SEASONS"]:
            self.assertIn(f'StrCpy $LinkIcon "BlockHarbor-4.{season}.ico"', installer)
            self.assertIn(f'L"-4.{season}.ico"', suffixes)
        self.assertEqual(installer.count('!insertmacro CleanupShortcut "$SMPROGRAMS" "BHMenu"'), 1)
        self.assertIn('BlockHarborThemeOwnLink', installer)
        self.assertIn('preference >= 21 && preference <= 24', theme)
        self.assertIn('wizardSeason()', theme)
        self.assertEqual(installer.count('"worker.exe"'), 1)
        self.assertIn('IShellLinkW_GetPath', theme)

    def test_assign_launcher_id_before_offering_to_pin(self):
        theme = (HERE / "theme.c").read_text(encoding="utf-8")
        rust = (HERE.parents[1] / "desktop/src/system/taskbar.rs").read_text(encoding="utf-8")
        app_id = json.loads((HERE.parents[1] / "desktop/tauri.conf.json").read_text())["identifier"]
        self.assertIn(f'INSTALLED: &str = "{app_id}"', rust)
        self.assertIn(f'launcherId[] = L"{app_id}"', theme)
        self.assertIn("current.vt == VT_EMPTY", theme)
        self.assertIn("if (own && created)", theme)
        installer = (HERE / "installer.nsi").read_text(encoding="utf-8")
        install = installer.split('Section "BlockHarbor"')[1].split('SectionEnd')[0]
        for loc in ("$DESKTOP", "$SMPROGRAMS"):
            create = install.index('CreateShortcut "' + loc + '\\')
            tag = install.index('::$ThemeIdentifyProc(w "' + loc + '\\')
            self.assertLess(create, tag)
            self.assertIn('${If} $ThemeModule != 0', install[create:tag])
        self.assertNotIn('::$ThemeIdentifyProc', installer.split('Section "Uninstall"')[1])

    def test_v301_automatic_handoff(self):
        installer = (HERE / "installer.nsi").read_text(encoding="utf-8")
        init = installer.split("Function .onInit")[1].split("FunctionEnd")[0]
        self.assertIn('${GetOptions} $0 "/AUTOUPDATE" $1', init)
        self.assertLess(init.index("SetErrorLevel 1"), init.index('StrCpy $LegacyDir "$INSTDIR"'))
        self.assertLess(init.index('StrCpy $LegacyDir "$INSTDIR"'), init.index("Call BeginWizard"))
        self.assertLess(init.index("Return"), init.index("LangDLL::LangDialog"))
        install = installer.split('Section "BlockHarbor"')[1].split("SectionEnd")[0]
        sequence = ['check-301 "$LegacyDir"', 'install "$INSTDIR"', '"InstallLocation" "$INSTDIR"',
                    'activate-301 "$LegacyDir"', 'SetErrorLevel 0', 'Goto installed', 'CreateShortcut', 'installed:']
        positions = [install.index(s) for s in sequence]
        self.assertEqual(positions, sorted(positions))
        self.assertIn('"/SD IDNO IDYES web_ok"', install)
        self.assertNotIn('LaunchBlockHarbor', install)
        self.assertNotIn('activate-301', installer.split('Section "Uninstall"')[1])

    def test_deferred_worker(self):
        installer = (HERE / "installer.nsi").read_text(encoding="utf-8")
        preflight = installer.split("!macro ExtractWorker")[0]
        self.assertIn("CRCCheck force", installer)
        self.assertIn("SetCompressor lzma", installer)
        self.assertNotIn("/SOLID", installer)
        self.assertNotIn("worker.exe", preflight)
        self.assertNotIn("bh-setup.exe", preflight)
        theme = installer.split("Function ${PREFIX}LoadTheme")[1].split("FunctionEnd")[0]
        self.assertNotIn("Exec", theme)
        self.assertIn('System::Call \'::$ThemeInitProc(p 0, i -1)', theme)
        for label in ('BlockHarbor', 'Uninstall'):
            body = installer.split(f'Section "{label}"')[1].split('SectionEnd')[0]
            self.assertLess(body.index('!insertmacro ExtractWorker'), body.index('ExecWait'))
        preference = (HERE / "season_pref.h").read_text(encoding="utf-8")
        self.assertIn('LoadLibraryExW(L"winsqlite3.dll", NULL, LOAD_LIBRARY_SEARCH_SYSTEM32)', preference)
        self.assertIn("FILE_ATTRIBUTE_REPARSE_POINT", preference)

    @unittest.skipUnless(shutil.which("cc") and ctypes.util.find_library("sqlite3"),
                         "native C compiler and SQLite library required")
    def test_preference_reader(self):
        # Exercise the actual C query against SQLite with the same four entry
        # points as on Windows. The test only uses an isolated fixture.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixture = root / "theme.c"
            dll = root / "theme.so"
            fixture.write_text('#include <stddef.h>\n#include "season_pref.h"\n'
                               'int query(SeasonDb sql, const char *path) { return readSeason(sql, path); }\n')
            subprocess.run(["cc", "-std=c11", "-Werror", "-Wall", "-Wextra", "-fPIC",
                            "-shared", "-I", str(HERE), str(fixture), "-o", str(dll)], check=True)
            sqlite = ctypes.CDLL(ctypes.util.find_library("sqlite3"))
            entry_points = ("sqlite3_open_v2", "sqlite3_exec", "sqlite3_progress_handler", "sqlite3_close")

            class Interface(ctypes.Structure):
                _fields_ = [(name, ctypes.c_void_p) for name in entry_points]

            interface = Interface(*(ctypes.cast(getattr(sqlite, name), ctypes.c_void_p) for name in entry_points))
            query = ctypes.CDLL(str(dll)).query
            query.argtypes = [Interface, ctypes.c_char_p]
            query.restype = ctypes.c_int
            db_file = root / "Юзер.sqlite3"

            def preference():
                return query(interface, str(db_file).encode("utf-8"))

            self.assertEqual(preference(), 0)
            self.assertFalse(db_file.exists())
            db = sqlite3.connect(db_file)
            try:
                db.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
                self.assertEqual(preference(), 0)
                for n, value in enumerate((*BUILDER["SEASONS"], "auto", "bad", "24", "summer' OR 1=1")):
                    db.execute("REPLACE INTO settings VALUES ('uiSeason', ?)", (value,))
                    db.commit()
                    original = db_file.read_bytes()
                    self.assertEqual(preference(), 21+n if n < 4 else 0)
                    self.assertEqual(db_file.read_bytes(), original)
                db.execute("BEGIN EXCLUSIVE")
                self.assertEqual(preference(), 0)
            finally:
                db.close()
            db_file.write_bytes(b"damaged")
            self.assertEqual(preference(), 0)
            self.assertEqual(db_file.read_bytes(), b"damaged")

    def test_explicit_single_remove_page(self):
        installer = (HERE / "installer.nsi").read_text(encoding="utf-8")
        worker = (HERE.parents[1] / "core/examples/setup/windows.rs").read_text(encoding="utf-8")
        self.assertNotIn('MUI_UNPAGE_CONFIRM', installer)
        self.assertNotIn('MessageBoxW', worker)
        self.assertIn('StrCpy $RemoveData 0', installer)
        self.assertIn('NSD_Check} $RemoveAppRadio', installer)
        self.assertIn('STR:$(^UninstallBtn)', installer)
        self.assertIn('NSD_GetState} $RemoveDataRadio $RemoveData', installer)
        self.assertEqual(installer.count('purge-selected'), 1)
        self.assertIn('cmd == "purge-selected"', worker)
        self.assertIn('ReadRegStr $0 HKCU "${ARP}" "InstallLocation"', installer)

    def test_compact_panorama_replaces_oversized_sidepanel(self):
        installer = (HERE / "installer.nsi").read_text(encoding="utf-8")
        for season in BUILDER["SEASONS"]:
            self.assertIn(f'"{season}.bmp"', installer)
            with Image.open(HERE / "panoramas" / f"{season}.bmp") as image:
                self.assertEqual(image.size, (1080, 184))
                self.assertEqual(image.mode, "RGB")
                self.assertEqual(image.format, "BMP")
                self.assertIsNone(image.getcolors(512))
        self.assertNotIn('MUI_HEADERIMAGE', installer)
        self.assertNotIn('MUI_PAGE_WELCOME', installer)
        self.assertNotIn('MUI_PAGE_FINISH', installer)
        self.assertIn('Page custom WelcomeStep', installer)
        self.assertIn('Page custom FinishStep FinishLeave', installer)
        self.assertIn('UninstPage custom un.FinishStep', installer)

    @unittest.skipUnless(shutil.which("cc"), "native C compiler required")
    def test_language_and_page_geometry(self):
        # Exercise the actual integer geometry, with odd widths, line wrapping
        # and a mix of one-line and multi-line subtitles and checkbox labels.
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp) / "layout.c"
            executable = Path(tmp) / "layout.exe"
            fixture.write_text(r'''
#include <assert.h>
#include <stdlib.h>
#include "wizard_layout.h"
#define px(x) (((x)*dpi + 48) / 96)
int main(void) {
    for (int dpi = 96; dpi <= 288; dpi += 24) {
        // Both installer log and folder view, from empty to effectively unbounded.
        for (int pane = 0; pane < 2; ++pane) {
            int extent = px(pane ? 252 : 118), minimum = px(24);
            int visible = extent / px(pane ? 29 : 18);
            int counts[] = {0, 1, visible, visible + 1, 127, 128, 129, 4096, 2000000000};
            for (unsigned i = 0; i < sizeof(counts) / sizeof(counts[0]); ++i) {
                int count = counts[i];
                WizardThumb t = wizardThumb(extent, minimum, count, visible, -3);
                assert(t.top == 0);
                if (count <= visible) {
                    assert(!t.size && !t.range && !wizardScrollTo(t, extent, extent));
                    continue;
                }
                assert(t.range == count - visible && t.size >= minimum && t.size < extent);
                int previous = 0;
                for (int y = -5; y < extent + 5; ++y) {
                    int first = wizardScrollTo(t, extent, y);
                    assert(first >= previous && first <= t.range);
                    previous = first;
                    WizardThumb scrolled = wizardThumb(extent, minimum, count, visible, first);
                    assert(scrolled.top >= 0 && scrolled.top + scrolled.size <= extent);
                }
                assert(previous == t.range);
                WizardThumb end = wizardThumb(extent, minimum, count, visible, count);
                assert(end.top + end.size == extent);
            }
        }
        for (int count = 1; count <= 5; ++count)
        for (int lines = 1; lines <= 5; ++lines)
        for (int subtitleLines = 0; subtitleLines <= 3; ++subtitleLines) {
            int sizes[] = {px(28), px(19 * lines), px(28), px(19 * lines), px(38)};
            int gaps[] = {0,px(1),px(9),px(1),px(9)}, tops[5];
            int height = wizardStack(px(5), count, sizes, gaps, tops);
            assert(tops[0] == px(5));
            for (int i = 1; i < count; ++i)
                assert(tops[i] == tops[i - 1] + sizes[i - 1] + gaps[i]);
            assert(tops[count - 1] + sizes[count - 1] == height - px(5));
            int title = px(25), subtitle = px(18 * subtitleLines);
            WizardLayout p = wizardLayout(px(16), title, subtitle, px(3), height, px(56));
            assert(p.titleY == px(16));
            assert(p.subtitleY == p.titleY + title + (subtitle ? px(3) : 0));
            assert(p.pageY == p.subtitleY + subtitle + px(8));
            assert(p.footerY == p.pageY + height);
            assert(p.clientHeight == p.footerY + px(56));
            int banner = wizardStrip(px(540), px(740) - p.clientHeight);
            assert(banner == px(92));
            assert(wizardStrip(px(540), banner - 1) == 0);
            int extent = p.clientHeight + banner;
            int y = wizardCenter(px(20), px(760), extent);
            assert(y >= px(20) && y + extent <= px(760));
            assert(abs((y - px(20)) - (px(760) - y - extent)) <= 1);
            int x = wizardCenter(-px(1920), -px(1), px(577));
            assert(abs((x + px(1920)) - (-px(1) - x - px(577))) <= 1);
            assert(wizardCenter(-px(640), 0, px(900)) == -px(640));
        }
        int width = px(375), height = px(51), top = px(13), margin = px(16);
        for (int label = px(76); label <= px(425); label += px(7)) {
            int h = label > width - 2*margin ? px(39) : px(19);
            PromptLayout p = promptLayout(width, top, height, margin, label, h);
            assert(p.labelX >= margin && p.labelX + p.labelWidth <= width - margin);
            assert(abs(p.labelX * 2 + p.labelWidth - width) <= 1);
            assert(p.labelWidth > 0 && p.labelWidth <= label);
            assert(abs(2*(p.labelY - top) + h - height) <= 1);
        }
    }
}
''', encoding="ascii")
            subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror",
                            "-I", str(HERE), str(fixture), "-o", str(executable)], check=True)
            subprocess.run([str(executable)], cwd=tmp, check=True)

    def test_calendar_boundaries(self):
        actual = [ART["season_for_month"](m) for m in range(1, 13)]
        self.assertEqual(actual, ["winter"] * 2 + ["spring"] * 3 + ["summer"] * 3 +
                         ["autumn"] * 3 + ["winter"])
        for bad in (0, 13):
            with self.assertRaises(ValueError):
                ART["season_for_month"](bad)

    def test_all_ico_frames_are_transparent_and_seasonal(self):
        for season, palette in ART["PALETTES"].items():
            icon = Image.open(io.BytesIO((HERE / "icons" / f"{season}.ico").read_bytes()))
            self.assertEqual(icon.ico.sizes(), {(s, s) for s in ART["ICON_SIZES"]})
            for size in ART["ICON_SIZES"]:
                image = icon.ico.getimage((size, size))
                self.assertEqual(image.getpixel((0, 0))[3], 0)
                for key, x, y in (("cube_top", .5, .25), ("cube_left", .25, .6), ("cube_right", .75, .6)):
                    expected = bytes.fromhex(palette[key]) + b"\xff"
                    actual = image.getpixel((int(size*x), int(size*y)))
                    for a, b in zip(expected, actual, strict=True):
                        self.assertLessEqual(abs(a - b), 3)
            with Image.open(HERE / "icons" / f"{season}.png") as png:
                self.assertEqual(png.tobytes(), icon.ico.getimage((256, 256)).tobytes())

    def test_build_date_does_not_exclude_other_seasons(self):
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp)
            BUILDER["seasonal_assets"](stage, "3.1.0", "autumn")
            self.assertEqual((stage / "icon.ico").read_bytes(), (stage / "autumn.ico").read_bytes())
            self.assertEqual(len({(stage / f"{s}.bmp").read_bytes() for s in BUILDER["SEASONS"]}), 4)
            self.assertIn("0, 0, 1, 1, 1, 2, 2, 2, 3, 3, 3, 0", (stage / "wizard_palette.h").read_text())
            self.assertEqual(len({(stage / f"{s}.ico").read_bytes() for s in BUILDER["SEASONS"]}), 4)


if __name__ == "__main__":
    unittest.main()
