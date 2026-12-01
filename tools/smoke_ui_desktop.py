"""Custom colors, gallery actions, settings, notifications and the compact download dock.

Loads production UI against a deterministic local API fixture. The native frame
and filesystem actions are represented by their real HTTP contracts; their OS
implementations have separate unit and Windows release checks.
"""
from __future__ import annotations

import argparse
import copy
import json
import math
from pathlib import Path
import shutil
import sys
import traceback

from smoke_ui_browser import FixtureAPI, ORIGIN, TOKEN, geometry, settle

MARKER = "a" * 24
DISPLAY_CASES = ((1280, 720, 1), (1366, 768, 1.25), (1920, 1080, 1.5), (1280, 720, 2))


class DesktopAPI(FixtureAPI):
    def __init__(self):
        super().__init__()
        self.empty = False
        self.uninstall_available = False
        self.racing_notification = False
        self.images = super().feature("experienceGallery")["images"]

    def state(self):
        data = super().state()
        if self.empty:
            data.update(profiles=[], active=None)
        data["uninstall"]["available"] = self.uninstall_available
        return data

    def feature(self, action):
        if action == "experienceGallery":
            return {"images": copy.deepcopy(self.images), "trash": [], "total": len(self.images), "limit": 120}
        return super().feature(action)

    def action(self, data):
        if data["action"] == "uninstallLauncher":
            assert self.uninstall_available
            self.actions.append(copy.deepcopy(data))
            return {"ok": True, "closing": True, "message": "Открываем мастер удаления…"}
        if data["action"] == "experienceDeleteScreenshots":
            self.actions.append(copy.deepcopy(data))
            assert data["id"] == self.profile["id"]
            for selected in data["images"]:
                assert any(image["name"] == selected["name"] and image["token"] == selected["token"] for image in self.images)
            removed = {row["name"] for row in data["images"]}
            self.images = [row for row in self.images if row["name"] not in removed]
            return {"ok": True, "deleted": len(removed), "message": "Скриншоты удалены."}
        return super().action(data)


def navigate(page, destination, selector):
    page.locator('aside [data-view="' + destination + '"]').click()
    page.locator(selector).first.wait_for()
    settle(page)


def colors_and_contrast(page):
    return page.evaluate("""() => {
      const read = (selector, backgroundSelector = selector) => {
        const style = getComputedStyle(document.querySelector(selector));
        const surface = getComputedStyle(document.querySelector(backgroundSelector));
        return {text: style.color, background: surface.backgroundColor, border: style.borderTopColor};
      };
      const luminance = value => {
        const parts = value.match(/[\\d.]+/g).slice(0, 3).map(Number).map(v => v / 255);
        const linear = parts.map(v => v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4);
        return .2126 * linear[0] + .7152 * linear[1] + .0722 * linear[2];
      };
      const contrast = pair => {
        const a = luminance(pair.text), b = luminance(pair.background);
        return (Math.max(a, b) + .05) / (Math.min(a, b) + .05);
      };
      const result = {theme: document.documentElement.dataset.theme, accent: document.documentElement.dataset.accent,
        body: read('body'), panel: read('.appearance-settings'), field: read('#uiScale'),
        heading: read('.appearance-settings > h3', '.appearance-settings'),
        primary: read('[data-act="saveSettings"]'), neutral: read('[data-experience="savePreferences"]')};
      result.contrast = Object.fromEntries(['body', 'panel', 'field', 'heading', 'primary', 'neutral'].map(key => [key, contrast(result[key])]));
      return result;
    }""")


def readable_surface(page, selector):
    result = page.locator(selector).evaluate("""el => {
      const style=getComputedStyle(el), r=el.getBoundingClientRect();
      const luminance=color=>{const linear=color.match(/[\\d.]+/g).slice(0,3).map(Number).map(n=>n/255).map(n=>n<=.04045?n/12.92:((n+.055)/1.055)**2.4);
        return .2126*linear[0]+.7152*linear[1]+.0722*linear[2];};
      const a=luminance(style.color),b=luminance(style.backgroundColor);
      return {text:style.color,background:style.backgroundColor,contrast:(Math.max(a,b)+.05)/(Math.min(a,b)+.05),
        left:r.left,right:r.right,top:r.top,bottom:r.bottom,width:r.width,height:r.height};
    }""")
    assert result["contrast"] >= 4.5, (selector, result)
    return result


def save_palette(page, theme, accent):
    page.locator("#themeColorHex").fill(theme)
    page.locator("#accentColorHex").fill(accent)
    page.locator('[data-experience="savePreferences"]').click()
    page.wait_for_function("([theme, accent]) => state.experience.preferences.themeColor === theme && state.experience.preferences.accentColor === accent",
                           arg=[theme.lower(), accent.lower()])
    settle(page)


def check_palettes(page, api, output, label, exhaustive):
    navigate(page, "settings", ".appearance-color")
    assert page.locator('.appearance-theme, .appearance-accent, [name="uiTheme"], [name="uiAccent"]').count() == 0
    assert page.locator('.appearance-settings input[type="color"]').count() == 2
    page.locator("#uiScale").select_option("120")
    page.locator("#reducedMotion").check()
    colors = []
    choices = (("#182b2d", "#efc977"), ("#151b32", "#7bbaf7"), ("#2e2038", "#e0a4db"), ("#edf2f5", "#296cd3"))
    for index, (theme, accent) in enumerate(choices):
        save_palette(page, theme, accent)
        colors.append(colors_and_contrast(page))
        assert all(ratio >= 4.5 for ratio in colors[-1]["contrast"].values()), colors[-1]
        colors[-1]["titlebar"] = readable_surface(page, "#windowBar")
        assert page.evaluate("parseFloat(getComputedStyle(document.documentElement).fontSize)") == 18
        assert page.locator("body").evaluate("el => el.classList.contains('reduced-motion')")
        geometry(page)
        if index in (1, 3):
            page.locator(".appearance-settings").scroll_into_view_if_needed()
            page.screenshot(path=str(output / (label + "-custom-" + str(index) + "-settings.png")))
    for surface in ("body", "panel", "field"):
        assert len({json.dumps(row[surface]) for row in colors}) == 4, (surface, colors)
    if exhaustive:
        for theme, accent in (("#666666", "#ffffff"), ("#ffffff", "#ffffff"), ("#00ff00", "#0033ff")):
            save_palette(page, theme, accent)
            result = colors_and_contrast(page)
            assert all(ratio >= 4.5 for ratio in result["contrast"].values()), result
            colors.append(result)
    # Exercise the color field as well as typed HEX, without an OS picker popup.
    page.locator("#themeColorPicker").evaluate("el => { el.value='#182b2d'; el.dispatchEvent(new Event('input', {bubbles:true})); }")
    assert page.locator("#themeColorHex").input_value() == "#182B2D"
    page.locator("#accentColorHex").fill("#abc")
    page.locator('[data-experience="savePreferences"]').click()
    settle(page)
    assert api.preferences["accentColor"] == "#aabbcc"
    expected = dict(api.preferences)
    saved = sum(row["action"] == "experiencePreferences" for row in api.actions)
    page.locator("#themeColorHex").fill("#12GGGG")
    page.locator('[data-experience="savePreferences"]').click()
    settle(page)
    assert page.locator("#themeColorHex").get_attribute("aria-invalid") == "true"
    assert sum(row["action"] == "experiencePreferences" for row in api.actions) == saved
    page.reload()
    page.wait_for_function("typeof state !== 'undefined' && state && window.ExperienceUI")
    settle(page)
    navigate(page, "settings", ".appearance-color")
    assert page.locator("#themeColorHex").input_value().lower() == expected["themeColor"]
    assert page.locator("#accentColorHex").input_value().lower() == expected["accentColor"]
    return colors


def check_gallery(page, api, output, label):
    navigate(page, "gallery", ".gallery-download")
    count = len(api.images)
    assert page.locator(".gallery-card").count() == page.locator(".gallery-card .gallery-download").count() == count
    assert page.locator(".gallery-card .gallery-delete").count() == count
    before = copy.deepcopy(api.images)
    page.locator(".gallery-photo").first.click()
    settle(page)
    assert not page.locator("#dialog").evaluate("el => el.open"), "Clicking a photo opened the retired viewer"
    assert page.locator('[data-experience="image"], .gallery-open').count() == 0
    page.locator(".gallery-card input[type=checkbox]").first.check()
    assert page.locator(".gallery-card").first.get_attribute("class").endswith("selected")
    page.locator(".gallery-card .gallery-download").first.click()
    settle(page)
    assert api.images == before, "Native export changed source screenshots"
    exports = [row for row in api.actions if row["action"] == "experienceDownloadScreenshot"]
    assert len(exports) == 1 and exports[0]["name"] == before[0]["name"] and exports[0]["token"] == before[0]["token"]
    metrics = page.locator(".gallery-card").first.evaluate("""el => [...el.querySelectorAll('.gallery-icon')].map(button => {
      const r = button.getBoundingClientRect(); return {left:r.left, right:r.right, width:r.width, top:r.top,
        reachable: document.elementFromPoint(r.left+r.width/2, r.top+r.height/2)?.closest('button') === button};});""")
    assert all(row["reachable"] and row["width"] <= 40 for row in metrics), metrics
    assert metrics[0]["right"] <= metrics[1]["left"] + 1, metrics
    geometry(page)
    page.screenshot(path=str(output / (label + "-gallery-actions.png")))
    page.locator(".gallery-card .gallery-delete").first.click()
    settle(page)
    assert not page.locator("#dialog").evaluate("el => el.open")
    assert page.locator(".gallery-card").count() == count - 1
    api.empty = True
    page.reload()
    page.wait_for_function("typeof state !== 'undefined' && state && window.ExperienceUI")
    page.locator(".welcome-panel").wait_for()
    assert "Привет, Мироходец!" in page.locator("#view").inner_text()
    assert page.locator("#view button, #view select, #view a").count() == 0
    geometry(page)
    page.screenshot(path=str(output / (label + "-empty-home.png")))
    navigate(page, "gallery", "#view .empty")
    assert page.locator("#view .empty").inner_text() == "У вас пока нет сборок"
    assert page.locator("#view button, #view select, #view a").count() == 0
    api.empty = False
    page.reload()
    page.wait_for_function("typeof state !== 'undefined' && state && window.ExperienceUI")
    settle(page)
    return {"nativeExports": len(exports), "cardIcons": metrics, "emptyGallery": True, "welcomeHome": True}


def check_native_controls(page, api):
    page.locator("#windowBar").wait_for(state="visible")
    geometry = readable_surface(page, "#windowBar")
    assert abs(geometry["top"]) <= 1 and abs(geometry["left"]) <= 1
    assert geometry["height"] == 36 and abs(geometry["width"] - page.viewport_size["width"]) <= 1, geometry
    assert page.locator(".header-downloads").is_hidden()
    for command in ("downloads", "minimize", "maximize", "maximize"):
        page.locator('#windowBar [data-native-window="' + command + '"]').click()
        settle(page)
        last = [row for row in api.actions if row["action"] == "windowControl"][-1]
        assert last["command"] == command and last["marker"] == MARKER, last
        if command == "maximize":
            assert page.locator('#windowBar [data-native-window="maximize"]').get_attribute("aria-label") == ("Восстановить окно" if api.window_maximized else "Развернуть")
    assert not api.window_maximized, "Maximize did not toggle back to normal state"
    prevention = page.evaluate("""() => {
      const keyboard = ['+', '-', '0', '='].map(key => {const e = new KeyboardEvent('keydown', {key, ctrlKey:true, bubbles:true, cancelable:true}); document.dispatchEvent(e); return e.defaultPrevented;});
      const zoom = new WheelEvent('wheel', {ctrlKey:true, deltaY:-100, bubbles:true, cancelable:true}); document.dispatchEvent(zoom);
      const scroll = new WheelEvent('wheel', {deltaY:100, bubbles:true, cancelable:true}); document.dispatchEvent(scroll);
      return {keyboard, zoom:zoom.defaultPrevented, scroll:scroll.defaultPrevented};
    }""")
    assert all(prevention["keyboard"]) and prevention["zoom"] and not prevention["scroll"], prevention
    page.locator('#windowBar [data-native-window="close"]').click()
    settle(page)
    assert [row for row in api.actions if row["action"] == "windowControl"][-1]["command"] == "close"
    # A genuine browser fallback keeps Downloads available, without claiming
    # that it can minimize or close a native application frame.
    native_registrations = sum(row["action"] == "fitWindow" for row in api.actions)
    page.evaluate("sessionStorage.removeItem('blockharbor-window')")
    page.goto(ORIGIN + "/#" + TOKEN)
    # Startup removes its query/hash with replaceState. Navigating to this hash
    # alone therefore reuses the attached document; reload to open browser mode.
    page.reload()
    page.wait_for_function("typeof state !== 'undefined' && state && window.ExperienceUI")
    settle(page)
    assert page.locator("#windowBar").is_hidden(), "A fresh browser document displayed native window controls"
    assert sum(row["action"] == "fitWindow" for row in api.actions) == native_registrations, "Browser fallback registered a native window"
    page.locator('[data-act="openDownloads"]').click()
    settle(page)
    assert any(row["action"] == "openDownloads" for row in api.actions)
    return {**prevention, "geometry": geometry, "browserFallbackDownloads": True}


def check_download_dock(page, api, output, label):
    previous_colors = dict(api.preferences)
    api.job.update(id="desktop-download", action="packInstall", busy=True, ok=True,
                   message="Скачиваем модпак…", contentTransfers={"tasks": [{
                       "id": "desktop-file", "category": "modpack", "state": "downloading",
                       "title": "example.jar", "bytes": 37, "total": 100, "rate": 5,
                   }]})
    panel = page.locator("#downloadProgress")
    observations = []
    for theme in ("#101516", "#edf1f4"):
        api.preferences["themeColor"] = theme
        page.evaluate("refresh()")
        page.evaluate("tick(true)")
        panel.wait_for(state="visible")
        assert panel.locator("progress").evaluate("el => el.value === 37 && el.max === 100")
        assert panel.locator("[data-download-percent]").inner_text() == "37%"
        page.evaluate("modal('Проверка загрузки', '<p>Панель остаётся доступной поверх окна.</p>')")
        settle(page)
        bounds = panel.evaluate("""el => {const r=el.getBoundingClientRect(),m=document.querySelector('main').getBoundingClientRect();
          return {left:r.left,edge:r.right,center:(r.left+r.right)/2,width:r.width,top:r.top,bottom:innerHeight-r.bottom,height:r.height,
          mainCenter:(m.left+m.right)/2,mainLeft:m.left,mainRight:m.right,mainWidth:m.width,popover:el.matches(':popover-open')};}""")
        assert abs(bounds["center"] - bounds["mainCenter"]) <= 2 and 0 <= bounds["bottom"] <= 40, bounds
        assert bounds["left"] >= bounds["mainLeft"] + 15 and bounds["edge"] <= bounds["mainRight"] - 15, bounds
        assert bounds["width"] <= min(480, bounds["mainWidth"] - 31) and bounds["top"] >= 36 and bounds["popover"], bounds
        assert bounds["height"] <= 84, bounds
        assert panel.evaluate("el => getComputedStyle(el).borderTopWidth") == "0px"
        assert panel.locator("[data-download-cancel]").evaluate("""el => {const r=el.getBoundingClientRect();
          return document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)?.closest('button') === el;}""")
        assert page.locator("#windowBar").evaluate("el => el.parentElement.id === 'dialog' && el.matches(':popover-open')")
        assert page.locator('#windowBar [data-native-window="close"]').evaluate("""el => {const r=el.getBoundingClientRect();
          return document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)?.closest('button') === el;}""")
        observations.append({"theme": theme, "bounds": bounds, "surface": readable_surface(page, "#downloadProgress"),
                             "titlebar": readable_surface(page, "#windowBar")})
        page.screenshot(path=str(output / (label + "-" + theme + "-download-dock.png")))
        page.locator("#dialogClose").click()
        settle(page)
    api.preferences = previous_colors
    api.job.update(busy=False, message="Готово.", contentTransfers={"tasks": []})
    page.evaluate("refresh()")
    page.evaluate("tick(true)")
    panel.wait_for(state="hidden")
    settle(page)
    return observations


def check_notification_arrival(page, api, output, label, animated):
    # The preceding download deliberately emits a new completion event. Start
    # a fresh document so this assertion tests history, not that live arrival.
    historical_ids = [item["id"] for item in api.notifications]
    page.reload()
    page.wait_for_function("typeof state !== 'undefined' && state && window.ExperienceUI")
    settle(page)
    navigate(page, "home", ".hero")
    page.emulate_media(reduced_motion="no-preference" if animated else "reduce")
    page.evaluate("state.experience.preferences.reducedMotion=false; ExperienceUI.preferences()")
    assert [item["id"] for item in api.notifications] == historical_ids, "Reload created duplicate history events"
    assert page.locator("#notificationArrival").is_hidden(), "History replayed after refresh"
    identifier = max((item["id"] for item in api.notifications), default=0) + 1
    api.notifications.append({"id": identifier, "created": 1770000200, "message": "Сборка готова к путешествию!", "level": "success", "read": False})
    page.evaluate("tick(true)")
    pill = page.locator("#notificationArrival")
    pill.wait_for(state="visible")
    # Finish only the arrival animation so geometry is measured at its resting place.
    pill.evaluate("el => el.getAnimations().filter(a => a.constructor.name === 'CSSAnimation').forEach(a => a.finish())")
    a, b = pill.bounding_box(), page.locator(".notification-bell").bounding_box()
    assert a["x"] >= 12 and a["x"] + a["width"] <= b["x"] - 4, (a, b)
    assert abs(a["y"] + a["height"] / 2 - b["y"] - b["height"] / 2) <= 2, (a, b)
    assert page.locator(".notification-dot").is_visible()
    readable_surface(page, "#notificationArrival")
    page.screenshot(path=str(output / (label + "-notification-arrival.png")))
    if animated:
        page.wait_for_function("document.querySelector('#notificationArrival').classList.contains('is-leaving')", timeout=6000)
        transition = pill.evaluate("el => getComputedStyle(el).transitionProperty")
        assert "transform" in transition, transition
        pill.wait_for(state="hidden")
    page.reload()
    page.wait_for_function("typeof state !== 'undefined' && state && window.ExperienceUI")
    settle(page)
    assert [item["id"] for item in api.notifications] == historical_ids + [identifier], "Reload duplicated the observed arrival"
    assert pill.is_hidden(), "Reload replayed a previously observed event"
    assert page.locator(".notification-dot").is_visible(), "Reload lost unread history"
    page.locator(".notification-bell").click()
    settle(page)
    assert "Сборка готова к путешествию!" in page.locator(".notification-history").inner_text()
    page.locator("#dialogClose").click()
    page.emulate_media(reduced_motion="reduce")
    return {"leftOfBell": True, "historyPreserved": True, "replayedOnReload": False, "animation": animated}


def check_settings_actions(page, api, output, label):
    navigate(page, "settings", "#steamAutoStart")
    consent = page.locator("#steamAutoStart")
    assert not consent.is_checked(), "Steam started enabled without consent"
    consent.check()
    page.locator('[data-act="saveSettings"]').click()
    settle(page)
    assert api.steam_auto_start is True
    page.reload()
    page.wait_for_function("typeof state !== 'undefined' && state && window.ExperienceUI")
    navigate(page, "settings", "#steamAutoStart")
    assert consent.is_checked(), "Saved Steam consent was lost on reload"
    consent.uncheck()
    page.locator('[data-act="saveSettings"]').click()
    settle(page)
    assert api.steam_auto_start is False
    page.locator('[data-settings-section="uninstall"]').click()
    page.locator(".uninstall-settings").wait_for()
    assert page.locator('[data-act="uninstallLauncher"]').is_disabled()
    assert page.locator("#settingsPanel").get_attribute("aria-labelledby") == "settingsUninstallTab"
    api.uninstall_available = True
    page.evaluate("refresh()")
    settle(page)
    button = page.locator('[data-act="uninstallLauncher"]')
    assert button.is_enabled()
    readable_surface(page, '[data-act="uninstallLauncher"]')
    geometry(page)
    page.screenshot(path=str(output / (label + "-uninstall-settings.png")))
    button.click()
    settle(page)
    assert sum(row["action"] == "uninstallLauncher" for row in api.actions) == 1
    assert page.evaluate("window.BlockHarborClosing === true")
    assert button.is_disabled() and page.locator("#uninstallStatus").is_visible()
    return {"consentDefaultOff": True, "consentPersisted": True, "nativeUninstallRequested": True}


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("/tmp/blockharbor-ui-desktop"))
    parser.add_argument("--browser", default=next((shutil.which(name) for name in ("google-chrome", "chromium", "chromium-browser") if shutil.which(name)), None))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    from playwright.sync_api import sync_playwright
    report = {"coverage": __doc__, "cases": []}
    try:
        with sync_playwright() as driver:
            browser = driver.chromium.launch(executable_path=args.browser, headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
            report["browser"] = browser.version
            try:
                for index, (width, height, scale) in enumerate(DISPLAY_CASES):
                    label = f"{width}x{height}-{int(scale * 100)}pct"
                    case = {"label": label, "result": "FAIL", "stage": "start"}
                    report["cases"].append(case)
                    context = browser.new_context(viewport={"width": math.floor(width / scale), "height": math.floor(height / scale)}, device_scale_factor=scale, reduced_motion="reduce")
                    page, api = context.new_page(), DesktopAPI()
                    errors, popups, downloads = [], [], []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.on("download", lambda download: downloads.append(download.suggested_filename))
                    context.on("page", lambda popup: popups.append(popup.url))
                    page.route("**/*", api.route)
                    page.add_init_script("""window.__pendingRequests=0; const original=fetch;
                      window.fetch=async (...args)=>{window.__pendingRequests++; try{return await original(...args);}finally{window.__pendingRequests--;}};""")
                    try:
                        page.goto(ORIGIN + "/?window=" + MARKER + "#" + TOKEN)
                        page.wait_for_function("typeof state !== 'undefined' && state && window.ExperienceUI")
                        settle(page)
                        case["stage"] = "palettes"
                        case["palettes"] = check_palettes(page, api, args.output, label, index == 0)
                        case["stage"] = "gallery"
                        case["gallery"] = check_gallery(page, api, args.output, label)
                        case["stage"] = "download-dock"
                        case["dock"] = check_download_dock(page, api, args.output, label)
                        case["stage"] = "notification-arrival"
                        case["notificationArrival"] = check_notification_arrival(page, api, args.output, label, index == 0)
                        case["stage"] = "native-controls"
                        case["zoomPrevention"] = check_native_controls(page, api)
                        case["stage"] = "settings-actions"
                        case["settingsActions"] = check_settings_actions(page, api, args.output, label)
                        assert not popups and not downloads, {"popups": popups, "downloads": downloads}
                        assert not errors and not api.errors, {"javascript": errors, "api": api.errors}
                        case["result"] = "PASS"
                        print("PASS: desktop UX " + label, flush=True)
                    except Exception as error:
                        case.update(error=str(error), traceback=traceback.format_exc())
                        page.screenshot(path=str(args.output / (label + "-FAIL.png")))
                        print("FAIL: desktop UX " + label + " / " + case["stage"] + ": " + str(error), flush=True)
                    finally:
                        case.update(javascriptErrors=errors, apiErrors=api.errors, actions=api.actions)
                        context.close()
            finally:
                browser.close()
    finally:
        (args.output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if not report["cases"] or any(case["result"] != "PASS" for case in report["cases"]):
        raise SystemExit("Desktop UI checks failed; see " + str(args.output / "report.json"))


if __name__ == "__main__":
    main()
