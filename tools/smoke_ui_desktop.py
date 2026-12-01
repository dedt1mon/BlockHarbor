"""Focused 2.6.24 palettes, gallery exports, desktop controls and download dock.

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
        self.images = super().feature("experienceGallery")["images"]

    def state(self):
        data = super().state()
        if self.empty:
            data.update(profiles=[], active=None)
        return data

    def feature(self, action):
        if action == "experienceGallery":
            return {"images": copy.deepcopy(self.images), "trash": [], "total": len(self.images), "limit": 120}
        return super().feature(action)

    def action(self, data):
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
    page.locator('.appearance-theme[data-palette="' + theme + '"]').click()
    page.locator('.appearance-accent[data-color="' + accent + '"]').click()
    page.locator('[data-experience="savePreferences"]').click()
    page.wait_for_function("([theme, accent]) => document.documentElement.dataset.theme === theme && document.documentElement.dataset.accent === accent",
                           arg=[theme, accent])
    settle(page)


def check_palettes(page, api, output, label, exhaustive):
    navigate(page, "settings", ".appearance-theme")
    page.locator("#uiScale").select_option("120")
    page.locator("#reducedMotion").check()
    colors = []
    for theme, accent in (("dark", "green"), ("midnight", "blue"), ("violet", "purple"), ("light", "green")):
        save_palette(page, theme, accent)
        colors.append(colors_and_contrast(page))
        assert all(ratio >= 4.5 for ratio in colors[-1]["contrast"].values()), colors[-1]
        colors[-1]["titlebar"] = readable_surface(page, "#windowBar")
        assert page.evaluate("parseFloat(getComputedStyle(document.documentElement).fontSize)") == 18
        assert page.locator("body").evaluate("el => el.classList.contains('reduced-motion')")
        geometry(page)
        if theme in ("midnight", "light"):
            page.locator(".appearance-settings").scroll_into_view_if_needed()
            page.screenshot(path=str(output / (label + "-" + theme + "-settings.png")))
    for surface in ("body", "panel", "field"):
        assert len({json.dumps(row[surface]) for row in colors}) == 4, (surface, colors)
    if exhaustive:
        for accent in ("blue", "purple", "orange", "rose"):
            save_palette(page, "light", accent)
            result = colors_and_contrast(page)
            assert all(ratio >= 4.5 for ratio in result["contrast"].values()), result
            colors.append(result)
    expected = dict(api.preferences)
    page.reload()
    page.wait_for_function("typeof state !== 'undefined' && state && window.ExperienceUI")
    settle(page)
    assert page.locator("html").get_attribute("data-theme") == expected["theme"]
    assert page.locator("html").get_attribute("data-accent") == expected["accent"]
    navigate(page, "settings", ".appearance-theme")
    assert page.locator('[name="uiTheme"]:checked').input_value() == expected["theme"]
    assert page.locator('[name="uiAccent"]:checked').input_value() == expected["accent"]
    return colors


def check_gallery(page, api, output, label):
    navigate(page, "gallery", ".gallery-download")
    count = len(api.images)
    assert page.locator(".gallery-card").count() == page.locator(".gallery-card .gallery-download").count() == count
    assert page.locator(".gallery-card .gallery-delete").count() == count
    before = copy.deepcopy(api.images)
    page.locator(".gallery-card .gallery-download").first.click()
    settle(page)
    assert api.images == before, "Native export changed source screenshots"
    page.locator(".gallery-open").first.click()
    settle(page)
    controls = page.locator("#dialogHeaderActions .gallery-icon")
    assert controls.count() == 2
    assert [row.get_attribute("data-experience") for row in controls.all()] == ["downloadScreenshot", "deleteScreenshot"]
    assert page.locator("#dialogHeaderActions").inner_text().strip() == ""
    assert page.locator("#dialogBody button").count() == 0
    metrics = page.evaluate("""() => {
      const buttons = [...document.querySelectorAll('#dialogHeaderActions .gallery-icon'), document.querySelector('#dialogClose')];
      return buttons.map(button => {const r = button.getBoundingClientRect(); return {left:r.left, right:r.right, width:r.width, top:r.top,
        reachable: document.elementFromPoint(r.left+r.width/2, r.top+r.height/2)?.closest('button') === button};});
    }""")
    assert all(row["reachable"] and row["width"] <= 40 for row in metrics), metrics
    assert all(a["right"] <= b["left"] + 1 for a, b in zip(metrics, metrics[1:])), metrics
    page.locator('#dialogHeaderActions [data-experience="downloadScreenshot"]').click()
    settle(page)
    assert page.locator("#dialog").evaluate("el => el.open"), "Export unexpectedly closed the screenshot viewer"
    exports = [row for row in api.actions if row["action"] == "experienceDownloadScreenshot"]
    assert len(exports) == 2 and all(row["name"] == before[0]["name"] and row["token"] == before[0]["token"] for row in exports), exports
    assert api.images == before
    geometry(page, True)
    page.screenshot(path=str(output / (label + "-gallery-viewer.png")))
    page.locator('#dialogHeaderActions [data-experience="deleteScreenshot"]').click()
    settle(page)
    assert not page.locator("#dialog").evaluate("el => el.open")
    assert page.locator(".gallery-card").count() == count - 1
    api.empty = True
    page.reload()
    page.wait_for_function("typeof state !== 'undefined' && state && window.ExperienceUI")
    navigate(page, "gallery", "#view .empty")
    assert page.locator("#view .empty").inner_text() == "У вас пока нет сборок"
    assert page.locator("#view button, #view select, #view a").count() == 0
    api.empty = False
    page.reload()
    page.wait_for_function("typeof state !== 'undefined' && state && window.ExperienceUI")
    settle(page)
    return {"nativeExports": len(exports), "headerIcons": metrics, "emptyGallery": True}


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
    previous_theme = api.preferences["theme"]
    api.job.update(id="desktop-download", action="packInstall", busy=True, ok=True,
                   message="Скачиваем модпак…", contentTransfers={"tasks": [{
                       "id": "desktop-file", "category": "modpack", "state": "downloading",
                       "title": "example.jar", "bytes": 37, "total": 100, "rate": 5,
                   }]})
    panel = page.locator("#downloadProgress")
    observations = []
    for theme in ("dark", "light"):
        api.preferences["theme"] = theme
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
        assert bounds["left"] >= bounds["mainLeft"] + 17 and bounds["edge"] <= bounds["mainRight"] - 17, bounds
        assert bounds["width"] <= bounds["mainWidth"] - 35 and bounds["top"] >= 36 and bounds["popover"], bounds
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
    api.preferences["theme"] = previous_theme
    api.job.update(busy=False, message="Готово.", contentTransfers={"tasks": []})
    page.evaluate("refresh()")
    page.evaluate("tick(true)")
    panel.wait_for(state="hidden")
    settle(page)
    return observations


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
                        case["stage"] = "native-controls"
                        case["zoomPrevention"] = check_native_controls(page, api)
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
