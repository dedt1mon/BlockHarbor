"""Real-browser regression for the add-on selection dialog and its changing size.

Uses production UI with deterministic API responses. No mods are downloaded.
--baseline-ref can serve the three catalog UI files from an earlier git commit
to demonstrate the reported regression without changing the working tree.
"""
from __future__ import annotations

import argparse
import json
import mimetypes
from pathlib import Path
import shutil
import subprocess
import traceback
from urllib.parse import parse_qs, urlsplit

from smoke_ui_browser import FixtureAPI, ORIGIN, ROOT, TOKEN, geometry, settle

VIEWPORTS = ((1440, 900), (820, 700), (900, 500), (520, 760))


class CartAPI(FixtureAPI):
    def __init__(self, baseline=None):
        super().__init__()
        self.baseline = baseline or {}
        self.searches = 0
        self.hold_check = False
        self.pending = []
        self.preview_error = ""
        self.warning = ""
        self.profile["name"] = "Сборка для игры с друзьями"

    def route(self, route):
        request = route.request
        url = urlsplit(request.url)
        if url.path in self.baseline:
            assert url.netloc == urlsplit(ORIGIN).netloc
            route.fulfill(body=self.baseline[url.path], content_type=mimetypes.guess_type(url.path)[0])
            return
        if url.path not in {"/api/catalog/search", "/api/catalog/check"}:
            return super().route(route)
        query = parse_qs(url.query)
        self.requests.append({"path": url.path, "query": query})
        try:
            assert url.netloc == urlsplit(ORIGIN).netloc
            assert request.headers.get("authorization") == "Bearer " + TOKEN
            if url.path == "/api/catalog/search":
                self.searches += 1
                offset = int(query.get("offset", [0])[0])
                assert offset in (0, 12, 24), offset
                hits = [{"id": "mod-" + str(i), "title": "Мод " + str(i + 1),
                         "description": "Совместимое дополнение для выбранной сборки.",
                         "source": "github", "sourceTitle": "Источник", "author": "Автор",
                         "downloads": 100 + i, "recommendedVersion": "stable-1",
                         "compatibility": "release-metadata"} for i in range(offset, min(offset + 12, 32))]
                for row in hits:
                    if row["id"] == "mod-31":
                        row["title"] = "Дополнение с очень длинным названием «" + "НазваниеБезПробелов" * 12 + "»"
                route.fulfill(json={"hits": hits, "offset": offset, "limit": 12, "total": 32,
                                    "totalIsEstimate": False, "verified": True})
            else:
                if request.method == "POST":
                    items = request.post_data_json["items"]
                else:
                    items = [{key: query.get(key, [""])[0] for key in ("project", "version", "source", "kind")}]
                items = [{**row, "version": row.get("version") or "stable-1"} for row in items]
                available = [row for row in items if row["project"] != self.preview_error]
                result = {"items": available,
                          "selected": [{**row, "installed": False,
                                        "error": "Выпуск временно недоступен. Проверь выбранную версию и повтори проверку." if row["project"] == self.preview_error else ""} for row in items],
                          "blocked": not available, "partial": len(available) < len(items),
                          "required": [], "optional": [], "conflicts": [],
                          "warnings": [self.warning] if self.warning else []}
                if self.hold_check and request.method == "POST":
                    self.pending.append((route, result))
                else:
                    route.fulfill(json=result)
        except Exception as error:
            self.errors.append(str(error))
            route.fulfill(status=500, json={"error": str(error)})

    def complete_check(self):
        assert self.pending, "Expected the asynchronous compatibility check"
        self.hold_check = False
        pending, self.pending = self.pending, []
        for route, result in pending:
            route.fulfill(json=result)


def frames(page):
    page.evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")


def visible_control(locator):
    locator.scroll_into_view_if_needed()
    result = locator.evaluate("""el => {
      const r = el.getBoundingClientRect();
      let top=0, bottom=innerHeight, left=0, right=innerWidth;
      for(let p=el.parentElement;p;p=p.parentElement){
        const s=getComputedStyle(p), b=p.getBoundingClientRect();
        if(/auto|scroll|hidden|clip/.test(s.overflowY)){top=Math.max(top,b.top);bottom=Math.min(bottom,b.bottom);}
        if(/auto|scroll|hidden|clip/.test(s.overflowX)){left=Math.max(left,b.left);right=Math.min(right,b.right);}
      }
      return {top:r.top,bottom:r.bottom,left:r.left,right:r.right,clip:{top,bottom,left,right},
        reachable:document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)?.closest('button')===el};
    }""")
    clip = result["clip"]
    assert result["top"] >= clip["top"] - 1 and result["bottom"] <= clip["bottom"] + 1, result
    assert result["left"] >= clip["left"] - 1 and result["right"] <= clip["right"] + 1, result
    assert result["reachable"], result
    return result


def measure(page, count):
    frames(page)
    geometry(page, dialog=True)
    assert page.locator(".catalog-cart-items > li").count() == count
    result = page.evaluate("""() => {
      const d=document.querySelector('#dialog'), body=document.querySelector('#dialogBody');
      const panel=document.querySelector('.catalog-cart'), list=panel.querySelector('ul');
      const actions=panel.querySelector('.dialog-actions');
      const rect=el=>{const r=el.getBoundingClientRect();return{x:r.x,y:r.y,width:r.width,height:r.height,bottom:r.bottom};};
      return {dialog:rect(d),body:rect(body),panel:rect(panel),list:rect(list),actions:rect(actions),
        scrollHeight:body.scrollHeight,clientHeight:body.clientHeight,scrollTop:body.scrollTop,
        view:document.querySelector('.catalog').dataset.catalogView};
    }""")
    assert result["view"] == "cart", result
    return result


def open_cart(page, count, *, wait=True):
    page.locator("[data-cart-open]").click()
    page.wait_for_function("n => document.querySelectorAll('.catalog-cart-items > li').length === n", arg=count)
    if wait:
        settle(page)
    return measure(page, count)


def add_until(page, selected, target):
    for number in range(selected, target):
        button = page.locator('[data-mark="mod-' + str(number) + '"]')
        if not button.count():
            page.locator('[data-page="next"]').click()
            page.wait_for_selector('[data-mark="mod-' + str(number) + '"]')
            settle(page)
        button.click()
        assert button.get_attribute("aria-pressed") == "true"


def run_case(page, api, output, case, *, verify_baseline=False):
    width, height = case["viewport"]
    prefix = str(width) + "x" + str(height)
    page.route("**/*", api.route)
    page.add_init_script("""window.__pendingRequests=0;const originalFetch=window.fetch;
      window.fetch=async(...args)=>{window.__pendingRequests++;try{return await originalFetch(...args);}finally{window.__pendingRequests--;}};""")
    page.goto(ORIGIN + "/#" + TOKEN)
    page.wait_for_function("typeof state !== 'undefined' && state && window.BatchUI")
    settle(page)
    page.locator('aside [data-view="builds"]').click()
    settle(page)
    page.locator('[data-build-settings="profile-a"]').click()
    settle(page)
    page.locator('[data-act="openCatalog"]').click()
    page.wait_for_selector('.catalog-choice [data-mark="mod-0"]')
    settle(page)
    browse_height = page.locator("#dialog").bounding_box()["height"]
    case["stage"] = "single-item"
    add_until(page, 0, 1)
    single = open_cart(page, 1)
    visible_control(page.locator("[data-cart-install]"))
    page.screenshot(path=str(output / (prefix + "-cart-1.png")))
    case["single"] = single
    page.locator("[data-cart-back]").click()
    settle(page)
    restored = page.locator("#dialog").bounding_box()["height"]
    assert abs(restored - browse_height) <= 1, (restored, browse_height)
    case["stage"] = "eight-items"
    add_until(page, 1, 8)
    eight = open_cart(page, 8)
    case["eight"] = eight
    page.screenshot(path=str(output / (prefix + "-cart-8.png")))
    if verify_baseline:
        assert abs(eight["dialog"]["height"] - single["dialog"]["height"]) <= 1, "The baseline already resizes by selection count"
        assert abs(single["dialog"]["height"] - height * .89) <= 2, "The expected fixed-height baseline did not render"
        assert single["body"]["bottom"] - single["actions"]["bottom"] >= 120, "The baseline did not expose the expected excess empty height"
        assert not api.errors, api.errors
        case["baselineBrokenConfirmed"] = True
        case["stage"] = "baseline-confirmed"
        return
    if width >= 800 and height >= 700:
        assert eight["dialog"]["height"] >= single["dialog"]["height"] + 80, "Selecting 1 or 8 mods did not resize the dialog: " + json.dumps({"single":single,"eight":eight})
        assert single["body"]["bottom"] - single["actions"]["bottom"] <= 24, "A single selection leaves a large empty catalog frame"
    page.locator("[data-cart-back]").click()
    settle(page)
    case["stage"] = "thirty-two-items-and-async-errors"
    add_until(page, 8, 32)
    api.preview_error = "mod-31"
    api.warning = "Подготовка зависимостей: " + "зависимость-библиотека-" * 14
    api.hold_check = True
    pending = open_cart(page, 32, wait=False)
    assert page.locator("[data-cart-install]").is_disabled()
    for _ in range(200):
        if api.pending:
            break
        page.wait_for_timeout(10)
    api.complete_check()
    settle(page)
    full = measure(page, 32)
    case["loading"] = pending
    case["full"] = full
    assert page.locator(".catalog-selection-error").count() == 1
    assert "доступные (31)" in page.locator("[data-cart-install]").inner_text()
    assert full["scrollHeight"] > full["clientHeight"] + 1, "The long selection has no usable body scroll"
    visible_control(page.locator("[data-cart-remove]").first)
    page.screenshot(path=str(output / (prefix + "-cart-32-top.png")))
    visible_control(page.locator("[data-cart-remove]").last)
    page.locator("[data-cart-remove]").last.focus()
    page.keyboard.press("Tab")
    assert page.locator("[data-cart-install]").evaluate("el => el === document.activeElement"), "Keyboard navigation cannot reach Install"
    visible_control(page.locator("[data-cart-install]"))
    page.screenshot(path=str(output / (prefix + "-cart-32-bottom.png")))
    case["stage"] = "remove-to-one"
    api.preview_error = ""
    api.warning = ""
    for count in range(32, 1, -1):
        page.locator("[data-cart-remove]").last.click()
        page.wait_for_function("n => document.querySelectorAll('.catalog-cart-items > li').length === n", arg=count-1)
        settle(page)
    shrunk = measure(page, 1)
    case["shrunk"] = shrunk
    assert abs(shrunk["dialog"]["height"] - single["dialog"]["height"]) <= 2, "Removing mods did not restore the small dialog"
    assert shrunk["scrollTop"] <= 1, "A short remaining selection retained an out-of-range scroll position"
    visible_control(page.locator("[data-cart-back]"))
    visible_control(page.locator("[data-cart-install]"))
    page.screenshot(path=str(output / (prefix + "-cart-removed-to-1.png")))
    case["stage"] = "asynchronous-single-item-report"
    page.locator("[data-cart-back]").click()
    settle(page)
    api.warning = "Дополнительное условие установки: " + "длинное описание зависимости " * 14
    api.hold_check = True
    small_pending = open_cart(page, 1, wait=False)
    for _ in range(200):
        if api.pending:
            break
        page.wait_for_timeout(10)
    api.complete_check()
    settle(page)
    expanded = measure(page, 1)
    case["asyncSingle"] = {"pending": small_pending, "expanded": expanded}
    if width >= 800 and height >= 700:
        assert expanded["dialog"]["height"] >= small_pending["dialog"]["height"] + 20, "Late compatibility text did not resize the short selection"
    visible_control(page.locator("[data-cart-install]"))
    page.screenshot(path=str(output / (prefix + "-cart-1-warning.png")))
    api.warning = ""
    case["stage"] = "browse-detail-cart-transitions"
    previous_searches = api.searches
    page.locator("[data-cart-back]").click()
    settle(page)
    assert abs(page.locator("#dialog").bounding_box()["height"] - browse_height) <= 1
    while page.locator('[data-page="previous"]').is_enabled():
        page.locator('[data-page="previous"]').click()
        settle(page)
    assert api.searches == previous_searches, "Returning to cached search pages reissued the search"
    assert page.locator('[data-mark="mod-0"]').get_attribute("aria-pressed") == "true"
    page.locator('[data-project="mod-0"]').click()
    settle(page)
    page.locator("#catalogVersion").select_option("beta-2")
    settle(page)
    page.locator("[data-cart-add]").click()
    open_cart(page, 1)
    assert "beta-2" in page.locator(".catalog-cart-items").inner_text()
    page.locator("[data-cart-back]").click()
    page.locator('[data-project="mod-0"]').click()
    settle(page)
    assert page.locator("#catalogVersion").input_value() == "beta-2", "Selected release was lost across cart/detail transitions"
    open_cart(page, 1)
    page.locator("[data-cart-remove]").click()
    settle(page)
    assert page.locator('.catalog').get_attribute('data-catalog-view') == 'browse'
    assert page.locator("[data-cart-open]").is_hidden()
    page.locator('[data-mark="mod-0"]').click()
    open_cart(page, 1)
    visible_control(page.locator("[data-cart-install]"))
    page.locator("[data-cart-install]").click()
    settle(page)
    installs = [row for row in api.actions if row["action"] == "installModrinth"]
    assert len(installs) == 1 and len(installs[0]["items"]) == 1
    assert installs[0]["items"][0]["project"] == "mod-0"
    assert not api.errors, api.errors
    case["stage"] = "complete"


def main():
    from playwright.sync_api import sync_playwright
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("artifacts/ui-cart"))
    parser.add_argument("--browser", default=next((shutil.which(name) for name in ("google-chrome", "chromium", "chromium-browser") if shutil.which(name)), None))
    parser.add_argument("--baseline-ref", help="Serve catalog UI assets from this historical git ref to reproduce the bug")
    parser.add_argument("--verify-baseline", action="store_true", help="Require the known fixed-height 1-to-8 regression in the historical desktop UI")
    args = parser.parse_args()
    if args.verify_baseline and not args.baseline_ref:
        parser.error("--verify-baseline requires --baseline-ref")
    args.output.mkdir(parents=True, exist_ok=True)
    baseline = {}
    if args.baseline_ref:
        for name in ("catalog.js", "catalog-ux.css", "style.css"):
            baseline["/" + name] = subprocess.check_output(["git", "show", args.baseline_ref + ":ui/" + name], cwd=ROOT)
    report = {"coverage": "Production add-on cart UI with deterministic API responses; no real mod downloads", "baselineRef": args.baseline_ref, "baselineVerification": args.verify_baseline, "cases": []}
    with sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=args.browser, headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
        report["browser"] = browser.version
        try:
            for width, height in (VIEWPORTS[:1] if args.verify_baseline else VIEWPORTS):
                case = {"viewport": [width, height], "result": "FAIL", "stage": "startup", "javascriptErrors": []}
                report["cases"].append(case)
                api = CartAPI(baseline)
                context = browser.new_context(viewport={"width": width, "height": height}, reduced_motion="reduce")
                page = context.new_page()
                page.set_default_timeout(10000)
                page.on("pageerror", lambda error: case["javascriptErrors"].append(str(error)))
                try:
                    run_case(page, api, args.output, case, verify_baseline=args.verify_baseline)
                    assert not case["javascriptErrors"], case["javascriptErrors"]
                    case["result"] = "PASS"
                    title = "historical fixed-height add-on cart reproduced" if args.verify_baseline else "add-on selection 1 / 8 / 32, resizing, scrolling and removal"
                    print(f"PASS: {title} at {width}x{height}", flush=True)
                except Exception as error:
                    case["error"] = type(error).__name__ + ": " + str(error)
                    case["traceback"] = traceback.format_exc()
                    print(f"FAIL: add-on cart {width}x{height}: {error}", flush=True)
                    page.screenshot(path=str(args.output / f"{width}x{height}-FAIL.png"))
                    (args.output / f"{width}x{height}-FAIL.html").write_text(page.content(), encoding="utf-8")
                finally:
                    context.close()
        finally:
            browser.close()
            (args.output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if any(case["result"] != "PASS" for case in report["cases"]):
        raise SystemExit("Add-on selection browser checks failed; see " + str(args.output / "report.json"))


if __name__ == "__main__":
    main()
