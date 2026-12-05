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


class LanguageAPI(FixtureAPI):
    def __init__(self, language="ru"):
        super().__init__()
        self.language = language
        self.fail_language = False
        self.racing_notification = False
        # Deliberately identical to UI message keys: these belong to the user.
        self.profile["name"] = "Настройки"
        self.profile["description"] = "Удалить"
        self.rows[0]["name"] = "Моды.jar"

    def state(self):
        result = super().state()
        result["language"] = self.language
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


def live_changes(browser, output, width, height):
    api = LanguageAPI()
    errors = []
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
                page.screenshot(path=str(output / f"{width}x{height}-{language}-settings.png"))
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
        assert page.locator(".build-name strong").first.inner_text() == "Настройки"
        assert page.locator(".build-description").first.inner_text() == "Удалить"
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
                "checks": ["live changes", "eight language-only saves", "unsaved drafts", "active operation", "no reload",
                           "failed save and retry", "user text unchanged", "backend persistence", "geometry"]}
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
