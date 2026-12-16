"""Real production-UI localization checks with deterministic local API fixtures.

Checks ten bundled languages under the production CSP, live changes during an
active download, settings drafts, persistence and source/user-text separation.
This does not claim native installer or real Steam-client coverage.
"""
from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
import shutil
import sys
import traceback

from smoke_ui_browser import FixtureAPI, ORIGIN, TOKEN, settings_panel_geometry, settle, wait_for_ui


LANGUAGES = ("ru", "en", "de", "es", "fr", "pt-BR", "pl", "zh-CN", "ja", "ar")
NAV = {"ru": "Главная", "en": "Home", "de": "Startseite", "es": "Inicio",
       "fr": "Accueil", "pt-BR": "Início", "pl": "Strona główna", "zh-CN": "主页",
       "ja": "ホーム", "ar": "الرئيسية"}
LANGUAGE_LABEL = {"ru": "Язык", "en": "Language", "de": "Sprache", "es": "Idioma",
                  "fr": "Langue", "pt-BR": "Idioma", "pl": "Język", "zh-CN": "语言",
                  "ja": "言語", "ar": "اللغة"}
CJK_FONT_FAMILIES = frozenset({"microsoft yahei", "microsoft yahei ui", "微软雅黑",
                               "noto sans cjk sc", "noto sans sc"})
SCRIPT_FONT_FAMILIES = {
    "zh-CN": CJK_FONT_FAMILIES,
    "ja": frozenset({"yu gothic", "yu gothic ui", "游ゴシック", "meiryo", "メイリオ",
                     # Windows CDP can expose a face name, including its weight.
                     # https://learn.microsoft.com/en-us/typography/font-list/yu-gothic
                     "yu gothic light", "yu gothic regular", "yu gothic medium", "yu gothic bold",
                     "yu gothic ui light", "yu gothic ui semilight", "yu gothic ui regular",
                     "yu gothic ui semibold", "yu gothic ui bold",
                     "noto sans cjk jp", "noto sans jp"}),
    "ar": frozenset({"segoe ui", "tahoma", "arial", "noto sans arabic", "noto naskh arabic",
                     # Explicit upright faces; do not admit Segoe UI Symbol/Emoji.
                     # https://learn.microsoft.com/en-us/typography/font-list/segoe-ui
                     "segoe ui light", "segoe ui semilight", "segoe ui semibold",
                     "segoe ui bold", "segoe ui black"}),
}


def verified_script_fonts(usage, language):
    fonts = [font for font in usage if font.get("glyphCount", 0) > 0]
    # Match the actual family/face, not a prefix or a claimed PostScript name.
    return bool(fonts) and all(
        not font.get("isCustomFont") and font.get("familyName", "").casefold() in SCRIPT_FONT_FAMILIES[language]
        for font in fonts
    ) and sum(font["glyphCount"] for font in fonts) >= (1 if language == "ar" else len(NAV[language]))


class LanguageAPI(FixtureAPI):
    def __init__(self, language="ru"):
        super().__init__()
        self.language = language
        self.fail_language = False
        self.racing_notification = False
        # Deliberately identical to UI message keys: these belong to the user.
        self.profile["name"] = "Настройки"
        self.profile["description"] = "Удалить"
        # The existing build list displays descriptions for cover cards. Exercise
        # that real path rather than waiting for an element the plain row omits.
        self.profile["cover"] = "a" * 64
        self.rows[0]["name"] = "Моды.jar"

    def state(self):
        result = super().state()
        result["language"] = self.language
        result["profiles"][1].update(name="Главная", cover="")
        return result

    def action(self, data):
        if data["action"] == "settings" and "language" in data:
            assert set(data) == {"action", "language"}, "Language save included unrelated settings"
            assert data["language"] in LANGUAGES
            self.actions.append(copy.deepcopy(data))
            if self.fail_language:
                self.fail_language = False
                raise AssertionError("Deliberate language save failure")
            self.language = data["language"]
            return {"ok": True, "language": self.language}
        return super().action(data)


def attach(page, api, errors):
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.route("**/*", api.route)
    page.add_init_script("""window.__pendingRequests = 0; const originalFetch = window.fetch;
      window.fetch = async (...args) => { window.__pendingRequests++; try { return await originalFetch(...args); } finally { window.__pendingRequests--; } };""")
    page.goto(ORIGIN + "/#" + TOKEN)
    wait_for_ui(page, "typeof state !== 'undefined' && state && window.ExperienceUI && window.BlockHarborI18n")
    settle(page)


def script_font_receipt(page, output, stem, language):
    """Check the installed fonts that actually drew the selected script's glyphs."""
    selector = 'aside [data-view="home"] span[data-i18n]'
    label = page.locator(selector)
    assert label.is_visible() and label.inner_text() == NAV[language]
    page.evaluate("document.fonts.ready")
    session = page.context.new_cdp_session(page)
    try:
        session.send("DOM.enable")
        session.send("CSS.enable")
        root = session.send("DOM.getDocument", {"depth": 1})["root"]["nodeId"]
        node = session.send("DOM.querySelector", {"nodeId": root, "selector": selector})["nodeId"]
        assert node, f"{language} navigation label is absent from the rendered DOM"
        usage = session.send("CSS.getPlatformFontsForNode", {"nodeId": node})["fonts"]
    finally:
        session.detach()
    verified = verified_script_fonts(usage, language)
    # Arabic shaping may combine letters; a glyph count is not a character count.
    receipt = {"schema": 1, "language": language, "platform": sys.platform, "selector": selector,
               "text": NAV[language], "fonts": usage, "verifiedScriptGlyphs": verified}
    if language == "zh-CN":
        receipt["verifiedCjkGlyphs"] = verified  # Retain the release receipt contract.
    (output / (stem + "-fonts.json")).write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    assert verified, f"{language} glyphs were not rendered by an installed script font: " + json.dumps(usage, ensure_ascii=False)
    return receipt


def chinese_font_receipt(page, output, stem):
    return script_font_receipt(page, output, stem, "zh-CN")


def check_language_picker(page):
    """The language and profile fields must lay out their arrows identically."""
    arrows = page.evaluate("""() => ['#mode', '#interfaceLanguage'].map(selector => {
      const field = document.querySelector(selector), style = getComputedStyle(field);
      if (style.appearance === 'auto' && matchMedia('(forced-colors: active)').matches)
        return {native: true};
      if (style.appearance !== 'base-select')
        return {background: style.backgroundImage, position: style.backgroundPosition};
      const icon = getComputedStyle(field, '::picker-icon');
      return {display: style.display, alignment: style.alignItems, direction: style.direction,
        clipped: field.scrollWidth > field.clientWidth + 1,
        size: icon.blockSize, basis: icon.flexBasis, transform: icon.transform};
    })""")
    profile, language = arrows
    assert profile == language, arrows
    if "background" in language:
        assert language["background"] != "none", arrows
    elif "display" in language:
        assert language["display"] == "flex" and language["alignment"] == "center", arrows
        assert not language["clipped"], arrows


def direction_receipt(page, language):
    """Verify actual mirrored layout and readable identifiers after a live switch."""
    expected = "rtl" if language == "ar" else "ltr"
    assert page.locator("html").get_attribute("dir") == expected
    layout = page.evaluate("""() => {
      const aside = document.querySelector('aside').getBoundingClientRect();
      const main = document.querySelector('main').getBoundingClientRect();
      const client = document.querySelector('#clientId');
      const progress = document.querySelector('#downloadProgress');
      const p = progress && !progress.hidden ? progress.getBoundingClientRect() : null;
      const ram = document.querySelector('#ram'), memory = ram.getBoundingClientRect();
      const stepper = document.querySelector('.memory-stepper').getBoundingClientRect();
      const memoryStyle = getComputedStyle(ram);
      return {sidebarLeft: aside.left, sidebarRight: aside.right,
        mainLeft: main.left, mainRight: main.right,
        direction: getComputedStyle(document.body).direction,
        clientDirection: getComputedStyle(client).direction,
        clientBidi: getComputedStyle(client).unicodeBidi,
        memory: {direction: memoryStyle.direction, stepperLeft: stepper.left,
          stepperRight: stepper.right, fieldRight: memory.right,
          textRight: memory.right - parseFloat(memoryStyle.borderRightWidth) - parseFloat(memoryStyle.paddingRight)},
        progress: p ? {left: p.left, right: p.right,
          center: (p.left + p.right) / 2, mainCenter: (main.left + main.right) / 2} : null};
    }""")
    assert layout["direction"] == expected
    memory = layout["memory"]
    assert memory["direction"] == "ltr", layout
    assert memory["textRight"] <= memory["stepperLeft"] and memory["stepperRight"] < memory["fieldRight"], layout
    if expected == "rtl":
        assert layout["sidebarLeft"] >= layout["mainRight"] - 1, layout
        assert layout["clientDirection"] == "ltr" and layout["clientBidi"] == "isolate", layout
    else:
        assert layout["sidebarRight"] <= layout["mainLeft"] + 1, layout
    if layout["progress"]:
        progress = layout["progress"]
        assert abs(progress["center"] - progress["mainCenter"]) <= 2, layout
        assert progress["left"] >= layout["mainLeft"] + 15 and progress["right"] <= layout["mainRight"] - 15, layout
    return {"language": language, **layout}


def capture_language_settings(page, path):
    """Show the language selector in evidence, then restore the user's scroll."""
    saved = page.evaluate("""() => ({main: document.querySelector('main').scrollTop,
      x: window.scrollX, y: window.scrollY})""")
    try:
        field = page.locator("#interfaceLanguage")
        # Always center the control for the evidence shot. The browser's
        # scroll-if-needed heuristic can leave a fractional edge outside the
        # scrollport after a localized settings remount on a small viewport.
        # Keep the strict bounds check below instead of accepting clipped pixels.
        field.evaluate("el => el.scrollIntoView({block: 'center', inline: 'nearest', behavior: 'instant'})")
        settle(page)
        bounds = field.evaluate("""el => {
          const r = el.getBoundingClientRect(), main = document.querySelector('main').getBoundingClientRect();
          return {left: r.left, top: r.top, right: r.right, bottom: r.bottom,
            visible: r.width > 0 && r.height > 0 && r.left >= Math.max(0, main.left)
              && r.right <= Math.min(innerWidth, main.right)
              && r.top >= Math.max(0, main.top) && r.bottom <= Math.min(innerHeight, main.bottom)};
        }""")
        assert bounds["visible"], "Language selector is outside the settings screenshot: " + json.dumps(bounds)
        page.screenshot(path=str(path))
    finally:
        page.evaluate("""saved => {document.querySelector('main').scrollTop = saved.main;
          window.scrollTo(saved.x, saved.y);}""", saved)
        settle(page)
        restored = page.evaluate("document.querySelector('main').scrollTop")
        assert abs(restored - saved["main"]) <= 1, "Capturing language evidence changed the saved scroll position"
    return {"file": path.name, "selectorBounds": bounds, "scrollBefore": saved["main"],
            "scrollRestored": restored}


def live_changes(browser, output, width, height):
    api = LanguageAPI()
    errors = []
    evidence = []
    cjk_fonts = None
    script_fonts = {}
    directions = []
    context = browser.new_context(viewport={"width": width, "height": height}, reduced_motion="reduce")
    page = context.new_page()
    try:
        attach(page, api, errors)
        initial_documents = len([request for request in api.requests if request["path"] == "/"])
        page.locator('aside [data-view="settings"]').click()
        page.locator("#interfaceLanguage").wait_for()
        assert page.locator("#interfaceLanguage option").evaluate_all("nodes => nodes.map(node => node.value)") == list(LANGUAGES)
        check_language_picker(page)
        page.locator("#mode").select_option("direct")
        page.locator("#ram").fill("8192")
        page.locator("#clientId").fill("unsaved-local-client-id")
        page.locator("#clientId").press("Tab")
        wait_for_ui(page, "state.memory === 8192 && state.steamAutoStart === true")
        assert api.general_settings["memory"] == "8192"
        assert api.general_settings["mode"] == "local" and api.general_settings["clientId"] == ""
        assert page.locator('[data-act="saveSettings"]').count() == 0
        api.job.update(id="language-download", kind="catalog-install", busy=True, ok=False,
                       message="User log: Настройки", items=[{"project": "mod-0", "title": "Моды", "status": "downloading"}],
                       reviews=[])
        page.evaluate("tick(true)")
        page.locator("#downloadProgress").wait_for(state="visible")
        generation = page.evaluate("acceptedJobGeneration")
        for language in LANGUAGES[1:] + ("ru",):
            page.locator("#interfaceLanguage").select_option(language)
            wait_for_ui(page, "code => !savingLanguage && state.language === code", arg=language)
            settle(page)
            assert page.locator("html").get_attribute("lang") == language
            directions.append(direction_receipt(page, language))
            assert page.locator('aside [data-view="home"]').inner_text().strip() == NAV[language]
            assert page.locator('label[for="interfaceLanguage"]').inner_text() == LANGUAGE_LABEL[language]
            assert page.locator("#interfaceLanguage").input_value() == language
            check_language_picker(page)
            assert page.locator("#mode").input_value() == "direct"
            assert page.locator("#ram").input_value() == "8192"
            assert page.locator("#clientId").input_value() == "unsaved-local-client-id"
            assert not page.locator("#steamAutoStart, #reducedMotion").count()
            assert api.steam_auto_start is True, "Changing the language altered automatic startup"
            assert api.general_settings["mode"] == "local", "An incomplete direct login replaced valid persisted settings"
            assert page.locator("#languageSaveStatus").is_hidden()
            assert page.evaluate("state.job.id") == "language-download"
            assert page.evaluate("acceptedJobGeneration") == generation
            assert page.locator("#downloadProgress").is_visible()
            settings_panel_geometry(page, [])
            if language in {"en", "de", "zh-CN", "ja", "ar"}:
                evidence.append(capture_language_settings(page, output / f"{width}x{height}-{language}-settings.png"))
            if language == "zh-CN":
                cjk_fonts = chinese_font_receipt(page, output, f"{width}x{height}-zh-CN")
            if language in {"ja", "ar"}:
                script_fonts[language] = script_font_receipt(page, output, f"{width}x{height}-{language}", language)
        assert len([request for request in api.requests if request["path"] == "/"]) == initial_documents, "Language change reloaded the page"
        locale_actions = [a for a in api.actions if a["action"] == "settings" and "language" in a]
        assert len(locale_actions) == len(LANGUAGES)
        assert all(set(a) == {"action", "language"} for a in locale_actions)

        # A failed save keeps the acknowledged language and lets the user retry.
        api.fail_language = True
        page.locator("#interfaceLanguage").select_option("en")
        wait_for_ui(page, "!savingLanguage")
        settle(page)
        assert api.language == "ru"
        assert page.locator("html").get_attribute("lang") == "ru"
        assert page.locator("#interfaceLanguage").input_value() == "ru"
        assert "Не удалось сохранить язык" in page.locator("#languageSaveStatus").inner_text()
        assert api.errors == ["Deliberate language save failure"]
        api.errors.clear()
        page.locator("#interfaceLanguage").select_option("en")
        wait_for_ui(page, "!savingLanguage && state.language === 'en'")
        settle(page)
        api.job.update(busy=False, ok=True)
        page.evaluate("tick(true)")
        settle(page)
        page.locator('aside [data-view="builds"]').click()
        settle(page)
        assert page.locator('[data-profile="profile-a"] .build-name strong').inner_text() == "Настройки"
        assert page.locator('[data-profile="profile-a"] .build-description').inner_text() == "Удалить"
        assert page.locator('[data-profile="profile-b"] .build-name strong').inner_text() == "Главная"
        assert page.locator('aside [data-view="settings"]').inner_text().strip() == "Settings"
        assert not errors, errors
        assert not api.errors, api.errors

        # A fresh document follows the server preference even without cache.
        second = context.new_page()
        second.add_init_script("localStorage.removeItem('blockharbor-language')")
        attach(second, api, errors)
        assert second.locator("html").get_attribute("lang") == "en"
        assert second.locator('aside [data-view="home"]').inner_text().strip() == "Home"
        second.locator('aside [data-view="settings"]').click()
        assert second.locator("#ram").input_value() == "8192"
        assert not second.locator("#steamAutoStart, #reducedMotion").count()
        assert second.locator("#mode").input_value() == "local"
        assert second.locator("#clientId").input_value() == ""
        assert second.locator("#settingsSaveStatus").is_hidden()
        second.close()
        return {"viewport": [width, height], "languages": list(LANGUAGES), "result": "PASS",
                "chineseFonts": cjk_fonts, "scriptFonts": script_fonts,
                "directions": directions, "screenshots": evidence,
                "checks": ["live changes", "ten language-only saves", "valid settings autosave", "invalid drafts retained", "active operation", "no reload",
                           "failed save and retry", "user text unchanged", "backend persistence", "geometry",
                           "actual installed Chinese, Japanese and Arabic glyph fonts", "RTL layout and LTR identifiers",
                           "localized language label", "language selector after launch profile inside launch card",
                           "visible language selector", "screenshot scroll restored"]}
    finally:
        context.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("artifacts/ui-language"))
    parser.add_argument("--browser", default=next((shutil.which(name) for name in ("chromium", "google-chrome", "chromium-browser") if shutil.which(name)), None))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    from playwright.sync_api import sync_playwright
    report = {"scope": __doc__, "platform": sys.platform, "cases": [], "failures": []}
    with sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=args.browser, headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
        report["browser"] = browser.version
        try:
            for width, height in ((1366, 768), (800, 600)):
                try:
                    report["cases"].append(live_changes(browser, args.output, width, height))
                    print(f"PASS: {width}x{height}, {len(LANGUAGES)} locales, operation retention and persistence", flush=True)
                except Exception as error:
                    report["failures"].append({"viewport": [width, height], "error": str(error), "traceback": traceback.format_exc()})
                    print(f"FAIL: {width}x{height}: {error}", flush=True)
        finally:
            browser.close()
            (args.output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if report["failures"]:
        raise SystemExit("Language browser checks failed; see " + str(args.output / "report.json"))


if __name__ == "__main__":
    main()
