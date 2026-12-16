"""Production catalog filters after removal of the loader sections.

Checks all three categories, preserved dependency selection and filter reset.
Uses the authenticated local fixture and the real filter schema. No
external requests, user profiles, game installations or Windows claims.
"""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from smoke_ui_browser import FixtureAPI, ORIGIN, TOKEN, geometry, settle, wait_for_ui
from launcher import catalog_filters


REMOVED_GROUPS = {"mods": {"loader"}, "shaderpacks": {"renderer", "license", "exclude"}, "resourcepacks": set()}
DEPENDENCY = {"id": "fixture-dependency", "types": ["required"], "exclude": False}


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


class FilterFixture(FixtureAPI):
    def route(self, route):
        url = urlsplit(route.request.url)
        query = parse_qs(url.query)
        if url.path == "/api/catalog/search" and json.loads(query.get("filters", ["{}"])[0]):
            assert url.netloc == urlsplit(ORIGIN).netloc
            assert route.request.headers.get("authorization") == "Bearer " + TOKEN
            assert json.loads(query["filters"][0]) == {"dependencies": [DEPENDENCY]}
            assert query["id"] == [self.profile["id"]]
            self.requests.append({"path": url.path, "query": query})
            # Distinct results make reset observable, including the production
            # page-history path which intentionally sends no second HTTP request.
            route.fulfill(json={"hits": [], "offset": 0, "limit": 20, "total": 0,
                                "totalIsEstimate": False, "verified": True,
                                "partial": True, "message": "Old partial search notice"})
            return
        if url.path != "/api/catalog/filters":
            return super().route(route)
        assert url.netloc == urlsplit(ORIGIN).netloc
        assert route.request.headers.get("authorization") == "Bearer " + TOKEN
        self.requests.append({"path": url.path, "query": query})
        assert "id" not in query, "The removed loader panel must not trigger source-loader discovery"
        if "q" in query:
            route.fulfill(json={"hits": [{"id": DEPENDENCY["id"], "title": "Проект-зависимость", "author": "Fixture"}]})
            return
        result = catalog_filters.schema(query["kind"][0])
        # An older server/cache may still provide this extra panel; it must
        # remain absent from the player UI together with its source statuses.
        if query["kind"] == ["mods"]:
            result["loaderGroup"] = {"id": "loader", "name": "Загрузчик", "mode": "include",
                                     "description": "Old loader support explanation", "messages": ["Old source status"],
                                     "options": [{"id": "babric", "name": "Babric", "installSupported": False}]}
        route.fulfill(json=result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("artifacts/catalog-loaders"))
    parser.add_argument("--browser", default=next((shutil.which(name) for name in ("chromium", "google-chrome", "chromium-browser") if shutil.which(name)), None))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    from playwright.sync_api import sync_playwright

    report = {"coverage": "Production UI with deterministic local fixtures; not a Windows or Minecraft launch test", "cases": []}
    with sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=args.browser, headless=True,
                                        args=["--no-sandbox", "--disable-dev-shm-usage"])
        try:
            for kind, width, height in ((kind, width, height)
                                        for kind in ("mods", "shaderpacks", "resourcepacks")
                                        for width, height in ((1366, 768), (640, 480))):
                context = browser.new_context(viewport={"width": width, "height": height}, reduced_motion="reduce")
                page = context.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                fixture = FilterFixture()
                original_profile = dict(fixture.profile)
                page.route("**/*", fixture.route)
                page.add_init_script("""window.__pendingRequests = 0; const oldFetch = window.fetch;
                    window.fetch = async (...args) => { window.__pendingRequests++; try { return await oldFetch(...args); }
                    finally { window.__pendingRequests--; } };""")
                page.goto(ORIGIN + "/#" + TOKEN)
                wait_for_ui(page, "typeof state !== 'undefined' && state && window.ExperienceUI")
                settle(page)
                page.evaluate("kind => openModrinth(active(), kind)", kind)
                page.locator(".catalog-choice").first.wait_for(state="visible")
                settle(page)
                initial_projects = page.locator(".catalog-result").evaluate_all("elements => elements.map(item => item.dataset.project)")
                assert initial_projects
                filters = lambda: [r for r in fixture.requests if r["path"] == "/api/catalog/filters" and "q" not in r["query"]]
                assert len(filters()) == 0, "Opening the catalog must not prefetch the filter schema"
                page.locator("[data-catalog-filters]").click()
                page.locator("[data-group]").first.wait_for(state="attached")
                expected = {group["id"] for group in catalog_filters.schema(kind)["groups"]} - REMOVED_GROUPS[kind]
                groups = set(page.locator("[data-group]").evaluate_all("rows => rows.map(el => el.dataset.group)"))
                assert groups == expected, (kind, groups, expected)
                assert "Old loader" not in page.locator(".catalog-filter-scroll").inner_text()
                assert "Old source status" not in page.locator(".catalog-filter-scroll").inner_text()
                dependency = page.locator(".catalog-dep-group")
                dependency.scroll_into_view_if_needed()
                assert dependency.locator("legend").inner_text() == "Зависит от проекта"
                geometry(page, dialog=True)
                assert_filter_footer_visible(page)
                page.screenshot(path=str(args.output / f"{kind}-filters-{width}x{height}.png"))
                page.locator("[data-dep-query]").fill("Fixture")
                page.locator('[data-add-dep="fixture-dependency"]').click()
                assert page.locator('[data-dep-id="fixture-dependency"] [data-dep-type="required"]').is_checked()
                page.locator("[data-filter-apply]").click()
                settle(page)
                searches = [r for r in fixture.requests if r["path"] == "/api/catalog/search"]
                assert json.loads(searches[-1]["query"]["filters"][0]) == {"dependencies": [DEPENDENCY]}
                assert page.locator(".catalog-choice").count() == 0
                assert "не найдено" in page.locator(".catalog-results").inner_text()
                assert page.locator(".catalog-feedback").is_hidden(), "Partial metadata must not add a banner"
                assert fixture.profile == original_profile, "Filtering must not change the current build"
                assert not fixture.actions, "Filtering must not mutate the current build"
                searches_before_reset = len(searches)
                page.locator("[data-catalog-filters]").click()
                assert page.locator('[data-dep-id="fixture-dependency"]').count() == 1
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
                assert page.locator("[data-dep-id]").count() == 0
                assert len(filters()) == 1
                page.locator("[data-filter-cancel]").click()
                geometry(page, dialog=True)
                page.screenshot(path=str(args.output / f"{kind}-reset-{width}x{height}.png"))
                assert page.locator(".catalog-icon").first.evaluate("el => Math.min(el.offsetWidth, el.offsetHeight) >= 56")
                page.locator("[data-versions]").first.click()
                row = page.locator(".catalog-release").first
                text = row.locator(".catalog-version")
                assert "2.0-beta" in text.inner_text() and text.evaluate("el => !el.closest('button, [role=button]')")
                text.click()
                assert not fixture.actions and page.locator("[data-install-selection]").count() == 0
                install = row.locator("button[data-install-project]")
                assert install.inner_text().strip() == "Установить"
                assert install.get_attribute("data-version") == "beta-2"
                marker = row.locator("button[data-mark-version]")
                assert marker.get_attribute("data-version") == "beta-2"
                assert marker.bounding_box()["x"] > install.bounding_box()["x"]
                marker.click()
                assert marker.get_attribute("aria-pressed") == "true"
                assert "Новый тестовый выпуск" in marker.get_attribute("aria-label")
                assert not fixture.actions
                geometry(page, dialog=True)
                page.screenshot(path=str(args.output / f"{kind}-versions-{width}x{height}.png"))
                github = page.locator("[data-catalog-github]")
                assert github.get_attribute("aria-pressed") == "false"
                github.click()
                settle(page)
                assert github.get_attribute("aria-pressed") == "true"
                geometry(page, dialog=True)
                page.screenshot(path=str(args.output / f"{kind}-github-{width}x{height}.png"))
                page.locator("[data-page=next]").click()
                settle(page)
                pages = [r["query"]["offset"][0] for r in fixture.requests
                         if r["path"] == "/api/catalog/search" and r["query"].get("source") == ["github"]]
                assert set(pages) == {"0", "20"}, pages
                github.click()
                settle(page)
                assert github.get_attribute("aria-pressed") == "false"
                assert page.locator("[data-install-selection]").is_visible(), "Changing source cleared the cart"
                assert len([r for r in fixture.requests if r["path"] == "/api/catalog/search"
                            and r["query"].get("source") == ["all"]]) == len(searches)
                assert not fixture.errors, fixture.errors
                assert not errors, errors
                report["cases"].append({"category": kind, "viewport": [width, height], "status": "passed",
                                        "visible_groups": sorted(groups), "dependency_preserved": True,
                                        "initial_results": len(initial_projects), "filtered_results": 0,
                                        "restored_results": len(initial_projects), "search_requests": len(searches),
                                        "reset_new_requests": 0, "filter_metadata_requests": len(filters()),
                                        "footer_fully_visible": True})
                context.close()
                print(f"PASS: {kind} {width}x{height}; visible groups, dependency selection/reset, cached reopen, geometry")
        finally:
            browser.close()
    (args.output / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
