"""Production UI regression for the incident-only tab and in-place build names.

Exercises deterministic local API fixtures. No mods are downloaded or executed.
"""
from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path

from smoke_ui_browser import ORIGIN, TOKEN, geometry, wait_for_ui
from smoke_ui_refinements import RefinementAPI


class IncidentAPI(RefinementAPI):
    def __init__(self):
        super().__init__()
        self.build_error_rows["profile-a"] = []
        self.evidence = 'example.jar <img src=x onerror="globalThis.metadataExecuted=true">'

    def action(self, data):
        if data["action"] != "renameBuild":
            return super().action(data)
        self.actions.append(copy.deepcopy(data))
        row = next(profile for profile in self.profiles if profile["id"] == data["id"])
        assert data["expected"] == row["name"] and data["name"].strip()
        row["name"] = data["name"]
        return {"ok": True, "name": row["name"]}

    def feature(self, action, query=None):
        data = super().feature(action, query)
        if action == "buildErrors":
            # Never render an additional metadata object returned by an older server.
            data.update(warnings=["Версия зависимости не подтверждена"], summary={"checked": 5}, json="JSON")
        return data


def check_titles(page, api):
    page.locator('aside [data-view="builds"]').click()
    row = page.locator('.build-row[data-profile="profile-a"] .build-name strong')
    name = "Мой мир <test> & 2"
    assert not page.locator('[data-act="renameBuild"], #renameBuildForm').count()
    row.dblclick()
    edit = page.locator(".build-title-input")
    edit.fill(name)
    edit.press("Enter")
    wait_for_ui(page, 'name => document.querySelector(\'.build-row[data-profile="profile-a"] .build-name strong\')?.textContent === name', arg=name)
    assert row.locator("test").count() == 0
    assert not page.locator("dialog[open]").count()
    page.locator('[data-build-settings="profile-a"]').click()
    head = page.locator('[data-rename-title="profile-a"]')
    head.focus()
    head.press("F2")
    edit.fill("Не сохранять")
    edit.press("Escape")
    assert head.inner_text() == name
    head.dblclick()
    edit.fill("Переименовано 42")
    edit.press("Enter")
    wait_for_ui(page, 'document.querySelector("[data-rename-title]")?.textContent === "Переименовано 42"')
    assert not page.locator('dialog[open], [data-act="renameBuild"]').count()
    assert [row["name"] for row in api.actions if row["action"] == "renameBuild"] == [name, "Переименовано 42"]
    assert api.profiles[1]["name"] == "Вторая сборка"


def check_history(page, api, screenshot):
    page.locator('[data-kind="errors"]').click()
    panel = page.locator("#buildErrorsPanel")
    clear = panel.locator('[data-experience="clearBuildErrors"]')
    export = panel.locator('[data-experience="exportBuildErrors"]')
    listing = panel.locator("[data-error-list]")
    wait_for_ui(page, "document.querySelector('[data-error-list]')?.textContent.includes('Пока нет записанных ошибок.')")
    assert clear.is_disabled()
    assert export.is_hidden() and export.is_disabled()
    assert panel.locator("button:visible").all_inner_texts() == ["Очистить"]
    assert not panel.locator("[data-mod-conflicts-panel], [data-experience=diagnostics]").count()
    assert not any(word in panel.text_content() for word in ("JSON", "Проверить", "Повторить проверку", "Версия зависимости", "JAR"))
    page.locator('aside [data-view="home"]').click()
    wait_for_ui(page, "view === 'home'")
    api.build_error_rows["profile-a"] = [{"id": 1, "evidence": api.evidence}]
    api.job.update(gameExit={"id": "exit-7", "code": 7, "profile": "profile-a", "message": "Test"})
    page.evaluate("tick(true)")
    wait_for_ui(page, "view === 'addons' && kind === 'errors' && !!document.querySelector('[data-error-list] details')")
    assert page.locator("#gameExit").count() == 0
    listing.locator("summary").click()
    assert panel.locator("button:visible").all_inner_texts() == ["Выгрузить", "Очистить"]
    assert export.is_enabled()
    export.click()
    wait_for_ui(page, "document.querySelector('[data-experience=exportBuildErrors]')?.disabled === false")
    assert [a for a in api.actions if a["action"] == "exportBuildErrors"] == [
        {"action": "exportBuildErrors", "id": "profile-a"}]
    assert listing.locator("details[open]").count() == 1
    assert api.evidence in listing.text_content()
    assert not listing.locator("img").count()
    assert not page.evaluate("globalThis.metadataExecuted")
    assert "Ошибка другой сборки" not in listing.text_content()
    assert not page.locator("dialog[open]").count()
    geometry(page, dialog=False)
    page.screenshot(path=str(screenshot))

    # An incident recorded while clearing must survive the first click.
    clear.click()
    wait_for_ui(page, "document.querySelector('[data-error-list]')?.textContent.includes('Новая ошибка после открытия истории')")
    assert api.evidence not in listing.text_content()
    clear.click()
    wait_for_ui(page, "document.querySelector('[data-error-list]')?.textContent.includes('Пока нет записанных ошибок.')")
    assert clear.is_disabled()
    assert export.is_hidden() and export.is_disabled()
    assert [a["throughId"] for a in api.actions if a["action"] == "experienceClearBuildErrors"] == [1, 3]
    assert len(api.build_error_rows["profile-b"]) == 1

    page.locator('aside [data-view="home"]').click()
    page.evaluate("tick(true)")
    assert page.evaluate("view === 'home'"), "Duplicate crash notification stole focus"
    api.job.update(gameExit=None, id="failed-1", action="play", profileId="profile-a", busy=False, ok=False)
    page.evaluate("tick(true)")
    wait_for_ui(page, "view === 'addons' && kind === 'errors'")
    assert not any(r["path"] == "/api/mod-conflicts" or r.get("query", {}).get("action") == ["diagnostics"] for r in api.requests)


def run(output, browser_path=None):
    from playwright.sync_api import sync_playwright

    output.mkdir(parents=True, exist_ok=True)
    report = {"coverage": "Recorded build errors and inline rename with local fixtures", "cases": []}
    with sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=browser_path, headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
        try:
            for width, height in ((1366, 768), (900, 600), (640, 360)):
                context = browser.new_context(viewport={"width": width, "height": height}, reduced_motion="reduce")
                page = context.new_page()
                api, errors = IncidentAPI(), []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.route("**/*", api.route)
                page.goto(ORIGIN + "/#" + TOKEN)
                wait_for_ui(page, "typeof state !== 'undefined' && state && window.BuildTitle && view === 'home'")
                try:
                    check_titles(page, api)
                    check_history(page, api, output / f"{width}x{height}-incident.png")
                    assert not api.errors, api.errors
                    assert not errors, errors
                except Exception:
                    page.screenshot(path=str(output / f"{width}x{height}-failure.png"))
                    raise
                report["cases"].append({"viewport": [width, height], "status": "passed",
                    "checks": ["double-click", "keyboard", "escape", "history-only", "crash-navigation", "launch-failure",
                               "escaped-evidence", "export-snapshot", "clear-snapshot", "build-isolation", "no-scans", "geometry"]})
                context.close()
        finally:
            browser.close()
    (output / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("artifacts/mod-conflicts-ui"))
    parser.add_argument("--browser", default=None)
    args = parser.parse_args()
    print(json.dumps(run(args.output, args.browser), ensure_ascii=False))
