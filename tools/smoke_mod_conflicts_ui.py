"""Production mod-advice UI with deterministic metadata and mutation fixtures.

Exercises inline warnings, exact-revision acknowledgement, a real content toggle,
failed checks and responsive geometry. No actual Minecraft/mod code is executed.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from smoke_ui_browser import ORIGIN, TOKEN, geometry, wait_for_ui
from smoke_ui_refinements import RefinementAPI


class ModAdviceAPI(RefinementAPI):
    def __init__(self):
        super().__init__()
        self.variant = 1
        self.fail_reports = False
        self.rows = [
            {"name": "problem.jar", "title": "Проверяемый мод", "description": "Мод с заявленной несовместимостью", "version": "1.0", "size": 1024, "enabled": True},
            {"name": "base.jar", "title": "Базовый мод", "description": "Совместимый компонент", "version": "1.0", "size": 2048, "enabled": True},
        ]
        self.contents["mods"] = self.rows
        self.payload = '<img src=x onerror="globalThis.modMetadataExecuted=true">'

    def state(self):
        value = super().state()
        value["contents"] = {**self.contents, "mods": [row for row in self.rows if row["enabled"]]}
        return value

    def mod_conflicts(self, pid, refresh=False):
        value = super().mod_conflicts(pid, refresh)
        value["summary"]["disabled"] = sum(not row["enabled"] for row in self.rows)
        value["revision"] = hashlib.sha256(json.dumps([pid, self.variant, self.rows], sort_keys=True).encode()).hexdigest()
        if any(row["name"] == "problem.jar" and row["enabled"] for row in self.rows):
            value["status"] = "conflicts"
            value["conflicts"] = [f"Изменённый конфликт {self.variant}: " + self.payload]
            value["warnings"] = ["Заявленное предупреждение: " + self.payload]
            value["required"] = [{"id": "missing-library", "name": self.payload, "version": ">=2", "installed": False}]
            value["summary"].update(conflicts=1, warnings=1, missing=1)
        return value

    def action(self, data):
        if data["action"] != "careToggle":
            return super().action(data)
        assert data["id"] == self.active and data["kind"] == "mods"
        assert type(data["enabled"]) is bool and data["names"] == ["problem.jar"]
        self.actions.append(copy.deepcopy(data))
        row = next(row for row in self.rows if row["name"] == "problem.jar")
        previous = row["name"]
        row.update(name="problem.jar.disabled", enabled=False)
        return {"ok": True, "message": "Мод отключён.", "changes": [{**row, "previousName": previous}]}

    def route(self, route):
        request = route.request
        url = urlsplit(request.url)
        if self.fail_reports and url.path == "/api/mod-conflicts":
            assert request.headers.get("authorization") == "Bearer " + TOKEN
            self.requests.append({"path": url.path, "query": parse_qs(url.query)})
            route.fulfill(status=503, json={"error": "Fixture: report temporarily unavailable"})
            return
        return super().route(route)


def play_count(api):
    return sum(row["action"] == "play" for row in api.actions)


def run(output, browser_path=None):
    from playwright.sync_api import sync_playwright

    output.mkdir(parents=True, exist_ok=True)
    report = {"coverage": "Production browser UI with local metadata fixtures; no real game launch or native DPI claim", "cases": []}
    with sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=browser_path, headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
        try:
            for width, height in ((1366, 768), (900, 600), (640, 360)):
                context = browser.new_context(viewport={"width": width, "height": height}, reduced_motion="reduce")
                page = context.new_page()
                api = ModAdviceAPI()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.route("**/*", api.route)
                page.goto(ORIGIN + "/#" + TOKEN)
                wait_for_ui(page, "typeof state !== 'undefined' && state && window.ModConflictsUI && document.querySelector('[data-mod-conflicts]')?.dataset.status === 'conflicts'")
                panel = page.locator('[data-mod-conflicts="profile-a"]')
                assert panel.is_visible()
                assert page.locator("#dialog").evaluate("el => !el.open")
                assert panel.locator("img, script").count() == 0
                assert page.evaluate("globalThis.modMetadataExecuted !== true")
                assert api.payload in panel.text_content()
                page.locator('[data-act="play"]').click()
                page.locator('[data-mod-conflicts-action="continue"]').wait_for(state="visible")
                assert play_count(api) == 0
                assert page.locator("#dialog").evaluate("el => !el.open")
                geometry(page)
                page.screenshot(path=str(output / f"{width}x{height}-review.png"))

                # The warning changed between presentation and deliberate acceptance.
                api.variant = 2
                page.locator('[data-mod-conflicts-action="continue"]').click()
                wait_for_ui(page, "document.querySelector('[data-mod-conflicts]')?.textContent.includes('Изменённый конфликт 2')")
                wait_for_ui(page, "!playSubmission")
                assert play_count(api) == 0
                with page.expect_response(lambda response: urlsplit(response.url).path == "/api/action" and response.request.post_data_json.get("action") == "play"):
                    page.locator('[data-mod-conflicts-action="continue"]').click()
                assert play_count(api) == 1
                wait_for_ui(page, "job => !playSubmission && state.job.busy && state.job.id === job && state.job.kind === 'play'", arg=api.job["id"])
                api.finish_job()
                page.evaluate("tick(true)")
                wait_for_ui(page, "!pendingPlayJob && !playSubmission && !state.job.busy")

                # A real switch goes through BuildCare -> API -> app invalidation.
                page.get_by_role("button", name="Содержимое", exact=True).click()
                page.locator('[data-care-toggle="problem.jar"]').wait_for(state="visible")
                panel = page.locator('[data-mod-conflicts="profile-a"]')
                assert panel.is_visible()
                page.locator('[data-care-toggle="problem.jar"]').uncheck()
                wait_for_ui(page, "document.querySelector('[data-mod-conflicts]')?.dataset.status === 'clear'")
                assert "Отключено: 1" in panel.inner_text()
                assert panel.locator('[data-mod-conflicts-action="continue"]').count() == 0
                assert not page.locator('[data-care-toggle="problem.jar.disabled"]').is_checked()
                assert page.locator("#dialog").evaluate("el => !el.open")
                geometry(page)
                page.screenshot(path=str(output / f"{width}x{height}-disabled-clear.png"))
                page.locator('aside [data-view="home"]').click()
                wait_for_ui(page, "view === 'home' && document.querySelector('[data-mod-conflicts=\"profile-a\"]')?.dataset.status === 'clear'")
                assert page.locator('[data-mod-conflicts="profile-a"]').is_hidden()
                with page.expect_response(lambda response: urlsplit(response.url).path == "/api/action" and response.request.post_data_json.get("action") == "play"):
                    page.locator('[data-act="play"]').click()
                assert play_count(api) == 2
                wait_for_ui(page, "job => !playSubmission && state.job.busy && state.job.id === job && state.job.kind === 'play'", arg=api.job["id"])
                api.finish_job()
                page.evaluate("tick(true)")
                wait_for_ui(page, "!pendingPlayJob && !playSubmission && !state.job.busy")

                api.fail_reports = True
                page.locator('[data-act="play"]').click()
                wait_for_ui(page, "document.querySelector('[data-mod-conflicts]')?.dataset.status === 'unknown'")
                assert play_count(api) == 2
                assert "Проверка модов недоступна" in page.locator('[data-mod-conflicts="profile-a"]').inner_text()
                assert page.locator('[data-mod-conflicts-action="continue"]').is_visible()
                assert page.locator("#dialog").evaluate("el => !el.open")
                geometry(page)
                page.screenshot(path=str(output / f"{width}x{height}-unavailable.png"))
                assert not api.errors, api.errors
                assert not errors, errors
                assert sum(row["path"] == "/api/mod-conflicts" and row["query"].get("refresh") == ["1"] for row in api.requests) >= 5
                report["cases"].append({"viewport": [width, height], "status": "passed", "checks": ["inline-warning", "metadata-escaped", "no-extra-modal", "explicit-ack", "revision-recheck", "toggle-invalidates", "disabled-mods-clear", "clear-play", "failed-check-not-clear", "geometry"]})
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
