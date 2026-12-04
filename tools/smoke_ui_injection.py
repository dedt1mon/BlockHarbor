"""Check hostile metadata in the production DOM under the production CSP."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil

from smoke_ui_browser import FixtureAPI, ORIGIN, TOKEN, settle


TEXT = '<img src=x onerror="window.__bhInjected=1">'
ATTRIBUTE = '\"><img src=x onerror="window.__bhInjected=2">'


class InjectionAPI(FixtureAPI):
    def __init__(self):
        super().__init__()
        self.racing_notification = False
        self.profile.update(name=TEXT, description=TEXT, group_name=TEXT, cover="a" * 64)
        self.rows[:] = [{"name": TEXT + ".jar", "title": TEXT, "description": TEXT,
                        "version": TEXT, "size": 1024, "enabled": True}]
        self.notifications[0]["message"] = TEXT

    def feature(self, action):
        if action == "experienceState":
            data = super().feature(action)
            data["wardrobe"] = [{"id": ATTRIBUTE, "name": TEXT, "preview": "a" * 64,
                                 "model": "classic", "created": 1770000000}]
            return data
        if action == "experienceGallery":
            return {"images": [{"name": TEXT + ".png", "image": "a" * 64,
                                "token": ATTRIBUTE, "modified": 1770000000, "size": 1024}],
                    "trash": [{"id": ATTRIBUTE, "token": ATTRIBUTE, "created": 1770000000,
                               "count": 1, "size": 1024, "names": [TEXT + ".png"]}],
                    "total": 1, "limit": 200}
        return super().feature(action)


def run_injection_checks(browser, output):
    """One independent browser context; callable by the desktop release gate."""
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    api = InjectionAPI()
    context = browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce")
    page = context.new_page()
    errors, dialogs, checks = [], [], []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def dialog_handler(dialog):
        dialogs.append(dialog.message)
        dialog.dismiss()

    page.on("dialog", dialog_handler)
    page.route("**/*", api.route)
    page.add_init_script("""window.__pendingRequests=0; const original=fetch;
      window.fetch=async (...args)=>{window.__pendingRequests++; try{return await original(...args);}finally{window.__pendingRequests--;}};""")

    def inert(label):
        assert page.locator('[onerror], [onload], img[src="x"], svg[onload]').count() == 0, label
        assert page.evaluate("window.__bhInjected === undefined"), label
        assert not dialogs, dialogs
        assert not errors, errors
        assert not api.errors, api.errors
        checks.append(label)

    try:
        page.goto(ORIGIN + "/#" + TOKEN)
        page.locator(".hero h2").wait_for()
        assert page.locator(".hero h2").inner_text() == TEXT
        inert("home text remains literal")

        page.locator('.hero [data-act="addons"]').click()
        page.locator(".care-row").first.wait_for()
        assert page.locator(".care-title strong").first.inner_text() in (TEXT, TEXT + ".jar")
        assert page.locator("[data-care-toggle]").first.get_attribute("data-care-toggle") == TEXT + ".jar"
        inert("mod text and action attributes remain literal")

        page.locator('aside [data-view="builds"]').click()
        page.locator(".build-row").first.wait_for()
        assert TEXT in page.locator("#view").inner_text()
        inert("build names and descriptions remain literal")

        page.locator('aside [data-view="profile"]').click()
        page.locator(".wardrobe-card").wait_for()
        assert page.locator(".wardrobe-card strong").inner_text() == TEXT
        assert page.locator('[data-experience="useSkin"]').get_attribute("data-skin") == ATTRIBUTE
        assert page.locator('[data-experience="deleteSkin"]').get_attribute("data-skin") == ATTRIBUTE
        inert("wardrobe IDs cannot create markup")

        page.locator('aside [data-view="gallery"]').click()
        page.locator(".gallery-card").wait_for()
        assert page.locator("[data-gallery-select]").get_attribute("data-gallery-token") == ATTRIBUTE
        assert page.locator(".gallery-photo").get_attribute("alt") == TEXT + ".png"
        inert("gallery tokens and filenames cannot create markup")

        page.locator('[data-experience="screenshotTrash"]').click()
        page.locator(".gallery-trash-batch").wait_for()
        assert page.locator('[data-experience="restoreScreenshots"]').get_attribute("data-gallery-batch") == ATTRIBUTE
        assert page.locator('[data-experience="purgeScreenshots"]').get_attribute("data-gallery-batch") == ATTRIBUTE
        assert page.locator(".gallery-file-list li").text_content() == TEXT + ".png"
        inert("deleted screenshot batch IDs cannot create markup")
        page.locator("#dialogClose").click()

        page.locator(".notification-bell").click()
        page.locator(".notification-item").first.wait_for()
        assert page.locator(".notification-item p").first.inner_text() == TEXT
        inert("notification messages remain literal")
        settle(page)
        page.screenshot(path=str(output / "literal-notification.png"))
        report = {"ok": True, "browser": browser.version, "checks": checks,
                  "coverage": "Production DOM with hostile metadata and actual production CSP; deterministic local API fixtures"}
        (output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return report
    except Exception:
        page.screenshot(path=str(output / "failure.png"))
        raise
    finally:
        context.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", default=shutil.which("chromium") or shutil.which("google-chrome"))
    parser.add_argument("--output", type=Path, default=Path("artifacts/ui-injection"))
    args = parser.parse_args()
    from playwright.sync_api import sync_playwright
    with sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=args.browser, headless=True,
                                         args=["--no-sandbox", "--disable-dev-shm-usage"])
        try:
            print(json.dumps(run_injection_checks(browser, args.output), ensure_ascii=False))
        finally:
            browser.close()


if __name__ == "__main__":
    main()
