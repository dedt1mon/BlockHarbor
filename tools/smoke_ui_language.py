"""Real production-UI localization checks with deterministic local API fixtures.

Checks eight bundled languages under the production CSP, live changes during an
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

from smoke_ui_browser import FixtureAPI, ORIGIN, TOKEN, geometry, settle, wait_for_ui


LANGUAGES = ("ru", "en", "de", "es", "fr", "pt-BR", "pl", "zh-CN")
NAV = {"ru": "Главная", "en": "Home", "de": "Startseite", "es": "Inicio",
       "fr": "Accueil", "pt-BR": "Início", "pl": "Strona główna", "zh-CN": "主页"}
CJK_FONT_FAMILIES = frozenset({"microsoft yahei", "microsoft yahei ui", "微软雅黑",
                               "noto sans cjk sc", "noto sans sc"})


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


def chinese_font_receipt(page, output, stem):
    """Check fonts that actually drew Han glyphs, not merely CSS declarations."""
    selector = 'aside [data-view="home"] span[data-i18n]'
    label = page.locator(selector)
    assert label.is_visible() and label.inner_text() == NAV["zh-CN"]
    page.evaluate("document.fonts.ready")
    session = page.context.new_cdp_session(page)
    try:
        session.send("DOM.enable")
        session.send("CSS.enable")
        root = session.send("DOM.getDocument", {"depth": 1})["root"]["nodeId"]
        node = session.send("DOM.querySelector", {"nodeId": root, "selector": selector})["nodeId"]
        assert node, "Chinese navigation label is absent from the rendered DOM"
        usage = session.send("CSS.getPlatformFontsForNode", {"nodeId": node})["fonts"]
    finally:
        session.detach()
    fonts = [font for font in usage if font.get("glyphCount", 0) > 0]
    verified = bool(fonts) and all(
        not font.get("isCustomFont") and font.get("familyName", "").casefold() in CJK_FONT_FAMILIES
        for font in fonts
    ) and sum(font["glyphCount"] for font in fonts) >= len(NAV["zh-CN"])
    receipt = {"schema": 1, "language": "zh-CN", "platform": sys.platform, "selector": selector,
               "text": NAV["zh-CN"], "fonts": usage, "verifiedCjkGlyphs": verified}
    (output / (stem + "-fonts.json")).write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    assert verified, "Chinese glyphs were not rendered by an installed CJK font: " + json.dumps(usage, ensure_ascii=False)
    return receipt


def capture_language_settings(page, path):
    """Show the language selector in evidence, then restore the user's scroll."""
    saved = page.evaluate("""() => ({main: document.querySelector('main').scrollTop,
      x: window.scrollX, y: window.scrollY})""")
    try:
        field = page.locator("#interfaceLanguage")
        field.scroll_into_view_if_needed()
        settle(page)
        bounds = field.evaluate("""el => {
          const r = el.getBoundingClientRect(), main = document.querySelector('main').getBoundingClientRect();
          return {left: r.left, top: r.top, right: r.right, bottom: r.bottom,
            visible: r.width > 0 && r.height > 0 && r.left >= Math.max(0, main.left)
              && r.right <= Math.min(innerWidth, main.right)
              && r.top >= Math.max(0, main.top) && r.bottom <= Math.min(innerHeight, main.bottom)};
        }""")
        assert bounds["visible"], "Language selector is outside the settings screenshot"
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
    context = browser.new_context(viewport={"width": width, "height": height}, reduced_motion="reduce")
    page = context.new_page()
    try:
        attach(page, api, errors)
        initial_documents = len([request for request in api.requests if request["path"] == "/"])
        page.locator('aside [data-view="settings"]').click()
        page.locator("#interfaceLanguage").wait_for()
        assert page.locator("#interfaceLanguage option").evaluate_all("nodes => nodes.map(node => node.value)") == list(LANGUAGES)
        page.locator("#mode").select_option("direct")
        page.locator("#ram").fill("8192")
        page.locator("#clientId").fill("unsaved-local-client-id")
        page.locator("#skinSharingEnabled").uncheck()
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
            assert page.locator('aside [data-view="home"]').inner_text().strip() == NAV[language]
            assert page.locator("#interfaceLanguage").input_value() == language
            assert page.locator("#mode").input_value() == "direct"
            assert page.locator("#ram").input_value() == "8192"
            assert page.locator("#clientId").input_value() == "unsaved-local-client-id"
            assert not page.locator("#skinSharingEnabled").is_checked()
            assert api.skin_sharing_enabled is True, "Unrelated settings were persisted"
            assert page.evaluate("state.job.id") == "language-download"
            assert page.evaluate("acceptedJobGeneration") == generation
            assert page.locator("#downloadProgress").is_visible()
            geometry(page)
            if language in {"en", "de", "zh-CN"}:
                evidence.append(capture_language_settings(page, output / f"{width}x{height}-{language}-settings.png"))
            if language == "zh-CN":
                cjk_fonts = chinese_font_receipt(page, output, f"{width}x{height}-zh-CN")
        assert len([request for request in api.requests if request["path"] == "/"]) == initial_documents, "Language change reloaded the page"
        assert len([a for a in api.actions if a["action"] == "settings"]) == 8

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
        second.close()
        return {"viewport": [width, height], "languages": list(LANGUAGES), "result": "PASS",
                "chineseFonts": cjk_fonts, "screenshots": evidence,
                "checks": ["live changes", "eight language-only saves", "unsaved drafts", "active operation", "no reload",
                           "failed save and retry", "user text unchanged", "backend persistence", "geometry",
                           "actual installed CJK glyph font", "visible language selector", "screenshot scroll restored"]}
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
                    print(f"PASS: {width}x{height}, eight locales, draft/operation retention and persistence", flush=True)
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
