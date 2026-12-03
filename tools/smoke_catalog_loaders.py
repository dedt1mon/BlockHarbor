"""Focused production UI check for lazy, explicit source-loader filters.

Uses the existing authenticated local fixture and the real filter schema. No
external requests, user profiles, game installations or Windows claims.
"""

from __future__ import annotations

import argparse
import json
import shutil
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from smoke_ui_browser import FixtureAPI, ORIGIN, TOKEN, geometry, settle, wait_for_ui
from launcher import catalog_filters, catalog_loaders, modrinth


def assert_filter_footer_visible(page):
    """Check painted controls against every clipping ancestor, not just the viewport."""
    buttons = page.locator(".catalog-filter-footer > button")
    assert buttons.count() == 3
    for button in buttons.all():
        bounds = button.evaluate("""element => {
          const rect = element.getBoundingClientRect();
          let left = 0, top = 0, right = innerWidth, bottom = innerHeight;
          for (let parent = element.parentElement; parent; parent = parent.parentElement) {
            const box = parent.getBoundingClientRect(), style = getComputedStyle(parent);
            if (style.overflowX !== 'visible') {
              left = Math.max(left, box.left + parent.clientLeft);
              right = Math.min(right, box.left + parent.clientLeft + parent.clientWidth);
            }
            if (style.overflowY !== 'visible') {
              top = Math.max(top, box.top + parent.clientTop);
              bottom = Math.min(bottom, box.top + parent.clientTop + parent.clientHeight);
            }
          }
          return {label: element.innerText, width: rect.width, height: rect.height,
            fullyVisible: rect.left >= left - 1 && rect.right <= right + 1 &&
                          rect.top >= top - 1 && rect.bottom <= bottom + 1};
        }""")
        assert bounds["width"] > 0 and bounds["height"] >= 44 and bounds["fullyVisible"], bounds


class LoaderFixture(FixtureAPI):
    def __init__(self, cache):
        super().__init__()
        self.cache = cache

    def route(self, route):
        url = urlsplit(route.request.url)
        query = parse_qs(url.query)
        if url.path == "/api/catalog/search" and json.loads(query.get("filters", ["{}"])[0]):
            assert url.netloc == urlsplit(ORIGIN).netloc
            assert route.request.headers.get("authorization") == "Bearer " + TOKEN
            assert json.loads(query["filters"][0]) == {"loader": ["babric"]}
            self.requests.append({"path": url.path, "query": query})
            # Distinct results make reset observable, including the production
            # page-history path which intentionally sends no second HTTP request.
            route.fulfill(json={"hits": [], "offset": 0, "limit": 20, "total": 0,
                                "totalIsEstimate": False, "verified": True})
            return
        if url.path != "/api/catalog/filters":
            return super().route(route)
        assert url.netloc == urlsplit(ORIGIN).netloc
        assert route.request.headers.get("authorization") == "Bearer " + TOKEN
        self.requests.append({"path": url.path, "query": query})
        assert query["id"] == [self.profile["id"]]
        result = catalog_filters.schema("mods")
        with patch.object(modrinth, "_get", return_value=[
            {"name": "fabric", "supported_project_types": ["mod"]},
            {"name": "babric", "supported_project_types": ["mod"]},
            {"name": "future-loader-with-a-long-name", "supported_project_types": ["mod"]},
        ]), patch.object(catalog_loaders, "_curseforge_configured", return_value=False):
            result.update(catalog_loaders.describe(self.cache, self.profile, "mods"))
        route.fulfill(json=result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("artifacts/catalog-loaders"))
    parser.add_argument("--browser", default=next((shutil.which(name) for name in ("chromium", "google-chrome", "chromium-browser") if shutil.which(name)), None))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    from playwright.sync_api import sync_playwright

    report = {"coverage": "Production UI with deterministic local fixtures; not a Windows or Minecraft launch test", "cases": []}
    with tempfile.TemporaryDirectory() as cache, sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=args.browser, headless=True,
                                        args=["--no-sandbox", "--disable-dev-shm-usage"])
        try:
            for width, height in ((1366, 768), (640, 480)):
                context = browser.new_context(viewport={"width": width, "height": height}, reduced_motion="reduce")
                page = context.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                fixture = LoaderFixture(Path(cache))
                page.route("**/*", fixture.route)
                page.add_init_script("""window.__pendingRequests = 0; const oldFetch = window.fetch;
                    window.fetch = async (...args) => { window.__pendingRequests++; try { return await oldFetch(...args); }
                    finally { window.__pendingRequests--; } };""")
                page.goto(ORIGIN + "/#" + TOKEN)
                wait_for_ui(page, "typeof state !== 'undefined' && state && window.ExperienceUI")
                settle(page)
                page.evaluate("openModrinth(active(), 'mods')")
                page.locator(".catalog-choice").first.wait_for(state="visible")
                settle(page)
                initial_projects = page.locator(".catalog-result").evaluate_all("elements => elements.map(item => item.dataset.project)")
                assert initial_projects
                filters = lambda: [r for r in fixture.requests if r["path"] == "/api/catalog/filters"]
                assert len(filters()) == 0, "Opening the catalog must not prefetch loader metadata"
                page.locator("[data-catalog-filters]").click()
                unknown = page.locator('[data-group="loader"][data-value="babric"]')
                unknown.wait_for(state="visible")
                assert "Есть в каталоге: Modrinth" in unknown.inner_text()
                assert "не поддерживаются" in unknown.inner_text()
                assert "ключ" in page.locator(".catalog-filter-scroll").inner_text()
                unknown.scroll_into_view_if_needed()
                geometry(page, dialog=True)
                assert_filter_footer_visible(page)
                page.screenshot(path=str(args.output / f"loaders-{width}x{height}.png"))
                unknown.click()
                page.locator("[data-filter-apply]").click()
                settle(page)
                searches = [r for r in fixture.requests if r["path"] == "/api/catalog/search"]
                assert json.loads(searches[-1]["query"]["filters"][0]) == {"loader": ["babric"]}
                assert page.locator(".catalog-choice").count() == 0
                assert "не найдено" in page.locator(".catalog-results").inner_text()
                assert fixture.profile["loader"] == "fabric"
                searches_before_reset = len(searches)
                page.locator("[data-catalog-filters]").click()
                assert unknown.get_attribute("data-state") == "include"
                assert len(filters()) == 1, "Reopening the same filter must reuse metadata"
                page.locator("[data-filter-reset]").click()
                assert_filter_footer_visible(page)
                page.locator("[data-filter-apply]").click()
                settle(page)
                searches = [r for r in fixture.requests if r["path"] == "/api/catalog/search"]
                assert len(searches) == searches_before_reset, "Reset must reuse the already loaded unfiltered page"
                assert page.locator(".catalog-result").evaluate_all("elements => elements.map(item => item.dataset.project)") == initial_projects
                assert page.locator("[data-catalog-filters]").inner_text() == "Фильтры"
                page.locator("[data-catalog-filters]").click()
                assert unknown.get_attribute("data-state") == ""
                assert len(filters()) == 1
                page.locator("[data-filter-cancel]").click()
                geometry(page, dialog=True)
                page.screenshot(path=str(args.output / f"reset-{width}x{height}.png"))
                assert not fixture.errors, fixture.errors
                assert not errors, errors
                report["cases"].append({"viewport": [width, height], "status": "passed",
                                        "initial_results": len(initial_projects), "filtered_results": 0,
                                        "restored_results": len(initial_projects), "search_requests": len(searches),
                                        "reset_new_requests": 0, "filter_metadata_requests": len(filters()),
                                        "footer_fully_visible": True})
                context.close()
                print(f"PASS: {width}x{height}; lazy metadata, distinct statuses, narrowing/reset, cached reopen, geometry")
        finally:
            browser.close()
    (args.output / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
