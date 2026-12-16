"""Real-browser regression for selection and installation in the catalog header.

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

from smoke_ui_browser import FixtureAPI, ORIGIN, ROOT, TOKEN, geometry, settle, wait_for_ui

VIEWPORTS = ((1440, 900), (820, 700), (900, 500), (520, 760))


class CartAPI(FixtureAPI):
    def __init__(self, baseline=None):
        super().__init__()
        self.baseline = baseline or {}
        self.searches = 0
        self.profile["name"] = "Сборка для игры с друзьями"

    def route(self, route):
        request = route.request
        url = urlsplit(request.url)
        if url.path in self.baseline:
            assert url.netloc == urlsplit(ORIGIN).netloc
            route.fulfill(body=self.baseline[url.path], content_type=mimetypes.guess_type(url.path)[0])
            return
        if url.path != "/api/catalog/search":
            return super().route(route)
        query = parse_qs(url.query)
        self.requests.append({"path": url.path, "query": query})
        try:
            assert url.netloc == urlsplit(ORIGIN).netloc
            assert request.headers.get("authorization") == "Bearer " + TOKEN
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
        except Exception as error:
            self.errors.append(str(error))
            route.fulfill(status=500, json={"error": str(error)})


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
    assert not page.locator("[data-cart-open], .catalog-cart, .catalog-cart-footer, [data-batch-open], .batch-panel").count()
    install = page.locator("#dialogHeaderActions [data-install-selection]")
    assert install.count() == int(count > 0)
    if not count:
        return
    assert install.is_enabled()
    assert install.inner_text() == f"Установить выбранное ({count})"
    button = visible_control(install)
    close = visible_control(page.locator("#dialogClose"))
    assert button["right"] <= close["left"], (button, close)
    assert abs(button["top"] + button["bottom"] - close["top"] - close["bottom"]) < 2, (button, close)
    title = page.locator("#dialogTitle").bounding_box()
    assert title["x"] + title["width"] <= button["left"] + 1 or title["y"] + title["height"] <= button["top"] + 1
    assert install.evaluate("el => el.scrollWidth <= el.clientWidth + 1 && el.scrollHeight <= el.clientHeight + 1")
    return {"button": button, "close": close, "title": title}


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
    wait_for_ui(page, "typeof state !== 'undefined' && state && window.BatchUI")
    settle(page)
    page.locator('aside [data-view="builds"]').click()
    settle(page)
    page.locator('[data-build-settings="profile-a"]').click()
    settle(page)
    page.locator('[data-act="openCatalog"]').click()
    page.wait_for_selector('.catalog-choice [data-mark="mod-0"]')
    settle(page)
    if verify_baseline:
        add_until(page, 0, 1)
        page.locator("[data-cart-open]").click()
        settle(page)
        single = page.locator("#dialog").bounding_box()["height"]
        page.locator("[data-cart-back]").click()
        add_until(page, 1, 8)
        page.locator("[data-cart-open]").click()
        settle(page)
        eight = page.locator("#dialog").bounding_box()["height"]
        assert abs(eight - single) <= 1 and abs(single - height * .89) <= 2
        case["baselineBrokenConfirmed"] = True
        case["stage"] = "baseline-confirmed"
        return

    case["stage"] = "closed-catalog-clears-selection"
    measure(page, 0)
    add_until(page, 0, 1)
    measure(page, 1)
    page.locator("#dialogClose").click()
    page.locator('[data-act="openCatalog"]').click()
    page.wait_for_selector('[data-mark="mod-0"]')
    settle(page)
    measure(page, 0)
    for previous, count in ((0, 1), (1, 8), (8, 32)):
        case["stage"] = f"select-{count}"
        add_until(page, previous, count)
        case[str(count)] = measure(page, count)
        page.screenshot(path=str(output / f"{prefix}-selected-{count}.png"))
    assert not any(row["path"] == "/api/catalog/check" for row in api.requests)
    page.locator("#dialogClose").focus()
    page.keyboard.press("Shift+Tab")
    assert page.locator("[data-install-selection]").evaluate("el => el === document.activeElement")
    case["stage"] = "deselect-across-pages"
    previous_searches = api.searches
    for index in range(31, 0, -1):
        button = page.locator(f'[data-mark="mod-{index}"]')
        if not button.count():
            page.locator('[data-page="previous"]').click()
            button.wait_for()
            settle(page)
        assert button.get_attribute("aria-pressed") == "true"
        button.click()
        assert button.get_attribute("aria-pressed") == "false"
        assert page.locator("[data-install-selection]").inner_text() == f"Установить выбранное ({index})"
    assert api.searches == previous_searches, "Returning to cached search pages reissued the search"
    case["stage"] = "change-query-and-pin-version"
    search = page.locator('.catalog input[type="search"]')
    search.fill("мод")
    search.press("Enter")
    settle(page)
    measure(page, 1)
    assert page.locator('[data-mark="mod-0"]').get_attribute("aria-pressed") == "true"
    page.locator('[data-versions="mod-0"]').click()
    beta = page.locator('[data-mark-version="mod-0"][data-version="beta-2"]')
    beta.click()
    assert beta.get_attribute("aria-pressed") == "true"
    measure(page, 1)
    page.locator('[data-versions="mod-0"]').click()
    page.locator('[data-versions="mod-0"]').click()
    assert beta.get_attribute("aria-pressed") == "true", "Explicit version must persist"
    assert sum(row["path"] == "/api/catalog/versions" for row in api.requests) == 1
    beta.click()
    measure(page, 0)
    beta.click()
    page.locator('[data-mark="mod-1"]').click()
    case["stage"] = "submit-pinned-and-automatic"
    measure(page, 2)
    page.locator("[data-install-selection]").click()
    settle(page)
    assert not page.locator("#dialog[open], [data-install-selection], [data-batch-open]").count()
    assert not any(row["path"] == "/api/catalog/check" for row in api.requests)
    installs = [row for row in api.actions if row["action"] == "installModrinth"]
    assert len(installs) == 1 and len(installs[0]["items"]) == 2
    assert [(row["project"], row["version"]) for row in installs[0]["items"]] == [("mod-0", "beta-2"), ("mod-1", None)]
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
                    title = "historical fixed-height add-on cart reproduced" if args.verify_baseline else "header selection 0 / 1 / 8 / 32, pagination, removal and installation"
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
