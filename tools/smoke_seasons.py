"""Offline Chromium checks for Development's seasonal home and settings.

Uses the production UI and CSP with a synthetic API and local clock. No real
launcher profile, Microsoft account, game, or WebView2 is involved.
"""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import shutil

from smoke_ui_browser import FixtureAPI, ORIGIN, TOKEN, settle, wait_for_ui

SEASONS = ("winter", "spring", "summer", "autumn")
DEFAULTS = dict(themeColor="#101516", accentColor="#c5f478", surfaceColor="#192021", textColor="#f1f3ec")
CHOICES = "[data-season-choice]"


class SeasonsAPI(FixtureAPI):
    def __init__(self, profile="development", language="ru"):
        super().__init__()
        self.build_profile, self.language = profile, language
        self.profile.update(name="Моя сборка", loader="forge", description="")
        self.preferences.update(DEFAULTS)
        if profile == "development":
            self.preferences["season"] = "auto"
        self.notifications.clear()
        self.racing_notification = False

    def state(self):
        return {**super().state(), "appVersion": "3.0.1", "buildProfile": self.build_profile,
                "language": self.language, "playActivity": {"streakDays": 5, "totalDays": 18}}

    def action(self, data):
        if data["action"] == "experiencePreferences" and "season" in data:
            assert self.build_profile == "development" and data["season"] in (*SEASONS, "auto")
            self.preferences["season"] = data["season"]
        return super().action(data)


def open_page(browser, api, *, width=1280):
    page = browser.new_page(viewport={"width": width, "height": 720},
                            reduced_motion="reduce", timezone_id="Europe/Moscow")
    page.set_default_timeout(6000)
    page.on("pageerror", lambda error: api.errors.append(str(error)))
    page.route("**/*", api.route)
    page.add_init_script("""window.__pendingRequests = 0;
      const fetchRequest = window.fetch;
      window.fetch = async (...args) => {
        window.__pendingRequests++;
        try { return await fetchRequest(...args); } finally { window.__pendingRequests--; }
      };""")
    return page


def launch(page, time="2026-12-17T12:00:00+03:00"):
    # The launcher consumes the hash. Force a fresh document on a second launch.
    page.goto("about:blank")
    if time:
        page.clock.set_fixed_time(time)
    page.goto(ORIGIN + "/#" + TOKEN)
    page.locator("#harborScene").wait_for()
    settle(page)


def settings(page):
    page.locator('aside [data-view="settings"]').click()
    page.locator("#settingsGeneralTab").click()
    settle(page)
    assert page.locator("#settingsGeneralTab").get_attribute("aria-selected") == "true"
    assert page.locator(".appearance-settings").is_visible()


def active(page, season):
    wait_for_ui(page, "value => document.documentElement.dataset.season === value", arg=season, timeout=3000)


def choose(page, key):
    page.locator(f'[data-season-choice="{key}"]').click()
    page.evaluate("() => ExperienceUI.flushPreferences()")
    settle(page)
    selected = page.locator(CHOICES + '[aria-pressed="true"]')
    assert selected.count() == 1 and selected.get_attribute("data-season-choice") == key


def check_settings(page):
    card = page.locator(".appearance-settings + .season-settings")
    assert card.count() == 1 and card.is_visible()
    card.scroll_into_view_if_needed()
    settle(page)
    assert card.evaluate("""el => {
      const {left, right} = el.getBoundingClientRect();
      return left >= -1 && right <= innerWidth + 1 && el.scrollWidth <= el.clientWidth + 1;
    }"""), page.viewport_size
    keys = card.locator(CHOICES).evaluate_all("""buttons => buttons.map(b => {
      const {left, right, width, height} = b.getBoundingClientRect();
      if (!width || !height || left < -1 || right > innerWidth + 1 ||
          b.scrollWidth > b.clientWidth + 1 || !b.matches('button') || b.disabled ||
          !b.matches('[aria-pressed]')) throw Error('Unusable season option: ' + b.dataset.seasonChoice);
      return b.dataset.seasonChoice;
    })""")
    assert sorted(keys) == sorted((*SEASONS, "auto"))


def desktop(browser, output):
    api = SeasonsAPI()
    page = open_page(browser, api)
    launch(page)
    active(page, "winter")
    settings(page)
    check_settings(page)
    assert page.locator('[data-season-choice="auto"]').get_attribute("aria-pressed") == "true"
    assert not api.actions, api.actions
    if output:
        page.screenshot(path=output / "settings.png")
    assert "Зима" in page.locator(".season-settings").inner_text()
    scenes, accents = set(), set()
    for season in SEASONS:
        choose(page, season)
        active(page, season)
        assert api.preferences["season"] == season and not api.errors, api.errors
        page.locator('aside [data-view="home"]').click()
        page.locator("#harborScene").wait_for()
        settle(page)
        active(page, season)
        frame = page.locator("#harborScene").evaluate("c => c.toDataURL()")
        scenes.add(hashlib.sha256(frame.encode()).hexdigest())
        accents.add(page.evaluate("document.documentElement.style.getPropertyValue('--primary-fill')"))
        if output:
            page.screenshot(path=output / f"home-{season}.png")
        settings(page)
        assert page.locator(f'[data-season-choice="{season}"]').get_attribute("aria-pressed") == "true"
    assert len(scenes) == 4 and len(accents) == 4, (len(scenes), accents)
    # Season switching must never pin automatically computed colors in the profile.
    assert all(api.preferences[key] == value for key, value in DEFAULTS.items())
    assert not api.preferences.get("detailColors")
    launch(page)
    active(page, "autumn")
    settings(page)
    choose(page, "auto")
    active(page, "winter")
    assert api.preferences["season"] == "auto" and not api.errors, api.errors
    page.close()


def calendar(browser):
    api = SeasonsAPI()
    page = open_page(browser, api)
    # Midnight Moscow time is still the previous UTC day. Include a leap day.
    for date, expected in (("2024-02-29", "winter"), ("2024-03-01", "spring"),
                           ("2024-05-31", "spring"), ("2024-06-01", "summer"),
                           ("2024-08-31", "summer"), ("2024-09-01", "autumn"),
                           ("2024-11-30", "autumn"), ("2024-12-01", "winter"),
                           ("2025-01-01", "winter")):
        launch(page, date + "T00:00:00+03:00")
        active(page, expected)
    assert not api.actions and not api.errors, (api.actions, api.errors)
    page.close()


def live_change(browser):
    api = SeasonsAPI()
    page = open_page(browser, api)
    page.clock.install(time="2024-02-29T23:59:00+03:00")
    launch(page, time=None)
    active(page, "winter")
    page.clock.fast_forward(61000)
    active(page, "spring")
    assert page.locator("#harborScene").get_attribute("data-season") == "spring"
    assert not api.actions and not api.errors, (api.actions, api.errors)
    page.close()


def custom_and_compact(browser):
    api = SeasonsAPI(language="en")
    colors = {"sidebar": "#202537", "primaryButton": "#efb761", "highlight": "#9dcafe"}
    api.preferences.update(scale=120, detailColors=colors.copy())
    page = open_page(browser, api, width=640)
    launch(page)
    settings(page)
    assert "Winter" in page.locator(".season-settings").inner_text()
    for width, key in ((640, "spring"), (360, "autumn"), (860, "winter")):
        page.set_viewport_size({"width": width, "height": 720})
        check_settings(page)
        choose(page, key)
        active(page, key)
        assert api.preferences["detailColors"] == colors
        assert page.evaluate("""() => ['--sidebar-fill','--primary-fill','--text-highlight']
             .map(name => document.documentElement.style.getPropertyValue(name).trim())""") == list(colors.values())
    page.clock.set_fixed_time("2027-06-01T12:00:00+03:00")
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    active(page, "winter")  # The manual choice survives a calendar change.
    page.locator('[data-experience="resetPreferences"]').click()
    page.evaluate("() => ExperienceUI.flushPreferences()")
    active(page, "summer")
    assert api.preferences["season"] == "auto" and api.preferences["detailColors"] == {}
    assert not api.errors, api.errors
    page.close()


def stable(browser):
    api = SeasonsAPI("stable")
    # A stale or forged value must never opt a stable product into the preview.
    api.preferences["season"] = "spring"
    page = open_page(browser, api)
    launch(page)
    assert page.locator("html").get_attribute("data-season") is None
    assert page.evaluate("document.documentElement.style.getPropertyValue('--primary-fill')") == "#c5f478"
    settings(page)
    assert not page.locator(".season-settings, [data-season-choice], .season-shore").count()
    assert not api.actions and not api.errors, (api.actions, api.errors)
    page.close()


if __name__ == "__main__":
    from playwright.sync_api import sync_playwright

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", default=shutil.which("chromium") or shutil.which("google-chrome"))
    parser.add_argument("--output", type=Path, help="Optional directory for synthetic 1280x720 screenshots")
    args = parser.parse_args()
    if args.output:
        args.output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as driver:
        chromium = driver.chromium.launch(executable_path=args.browser, headless=True)
        try:
            stable(chromium)
            calendar(chromium)
            live_change(chromium)
            desktop(chromium, args.output)
            custom_and_compact(chromium)
        finally:
            chromium.close()
    print("PASS: stable isolation, calendar, four scenes, manual overrides, autosave and compact layouts")
