"""Production conflict dialog with deterministic metadata and mutation fixtures.

Exercises an explicit Errors-tab action, explanatory cards, guided navigation,
a real content toggle, unknown checks and responsive geometry. No mod code runs.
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
            {"name": "problem.jar", "title": "Одинаковое название", "description": "Мод с заявленной несовместимостью", "version": "1.0", "size": 1024, "enabled": True},
            {"name": "base.jar", "title": "Одинаковое название", "description": "Базовый компонент", "version": "1.0", "size": 2048, "enabled": True},
        ]
        self.contents["mods"] = self.rows
        self.payload = '<img src=x onerror="globalThis.modMetadataExecuted=true">'

    def state(self):
        value = super().state()
        value["contents"] = {**self.contents, "mods": [row for row in self.rows if row["enabled"]]}
        return value

    @staticmethod
    def identity(file, mid, name="Одинаковое название"):
        return {"file": file, "id": mid, "name": name, "version": "1.0", "ids": [mid] if file else []}

    def mod_conflicts(self, pid, refresh=False):
        value = super().mod_conflicts(pid, refresh)
        value["summary"]["disabled"] = sum(not row["enabled"] for row in self.rows)
        value["revision"] = hashlib.sha256(json.dumps([pid, self.variant, self.rows], sort_keys=True).encode()).hexdigest()
        value["findings"] = []
        if any(row["name"] == "problem.jar" and row["enabled"] for row in self.rows):
            reason = f"Изменённый конфликт {self.variant}: problem.jar объявляет несовместимость с base.jar. " + self.payload
            value["status"] = "conflicts"
            value["conflicts"] = [reason]
            value["required"] = [{"id": "missing-library", "name": self.payload, "version": ">=2", "installed": False}]
            value["summary"].update(conflicts=1, missing=1)
            value["findings"] = [
                {"code": "declared-conflict", "severity": "conflict", "confidence": "confirmed",
                 "source": self.identity("problem.jar", "problem"), "target": self.identity("base.jar", "base"),
                 "related": [], "relatedTotal": 0, "constraint": ">=1", "reason": reason,
                 "recommendation": "Сравни выпуски обоих модов. Если подходящего сочетания нет, открой выбранный файл и отключи его обычным переключателем с проверкой зависимостей.",
                 "search": {"query": "base", "label": "Найти версии в каталоге"}},
                {"code": "missing-dependency", "severity": "conflict", "confidence": "confirmed",
                 "source": self.identity("problem.jar", "problem"), "target": self.identity("", "missing-library", self.payload),
                 "related": [], "relatedTotal": 0, "constraint": ">=2", "reason": "Обязательная зависимость не найдена.",
                 "recommendation": "Найди зависимость для версии Minecraft и загрузчика сборки, проверь диапазон версии.",
                 "search": {"query": "missing-library", "label": "Найти зависимость"}},
            ]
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


def advice_reads(api):
    return [row for row in api.requests if row["path"] == "/api/mod-conflicts"]


def open_conflicts(page, expected="issues"):
    page.locator('[data-kind="errors"]').click()
    button = page.locator('[data-mod-conflicts-open="profile-a"]')
    button.wait_for(state="visible")
    assert page.locator(".build-error-actions > button").all_text_contents() == [
        "Конфликты модов", "Проверить сборку", "Очистить"]
    assert button.evaluate("""el => Boolean(el.compareDocumentPosition(
      document.querySelector('[data-experience="diagnostics"]')) & Node.DOCUMENT_POSITION_FOLLOWING)""")
    button.click()
    wait_for_ui(page, "status => document.querySelector('[data-mod-conflicts-dialog]')?.dataset.status === status", arg=expected)
    return page.locator("[data-mod-conflicts-dialog]")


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
                wait_for_ui(page, "typeof state !== 'undefined' && state && window.ModConflictsUI && view === 'home'")
                assert page.locator("[data-mod-conflicts], [data-mod-conflicts-open]").count() == 0
                assert "Возможны конфликты модов" not in page.locator("main").inner_text()
                assert not advice_reads(api)

                # Launch has its ordinary path; the advisory is an explicit tool.
                with page.expect_response(lambda response: urlsplit(response.url).path == "/api/action" and response.request.post_data_json.get("action") == "play"):
                    page.locator('[data-act="play"]').click()
                wait_for_ui(page, "job => !playSubmission && state.job.busy && state.job.id === job && state.job.kind === 'play'", arg=api.job["id"])
                assert sum(row["action"] == "play" for row in api.actions) == 1
                assert page.locator("#dialog").evaluate("el => !el.open")
                assert not advice_reads(api)
                api.finish_job()
                api.job.update(runningCounts={}, runningProfiles=[], preparingProfiles=[], gameRunning=False, localGameRunning=False)
                page.evaluate("tick(true)")
                wait_for_ui(page, "!pendingPlayJob && !playSubmission && !state.job.busy")

                page.get_by_role("button", name="Содержимое", exact=True).click()
                page.locator('[data-care-toggle="problem.jar"]').wait_for(state="visible")
                assert page.locator("[data-mod-conflicts], [data-mod-conflicts-open]").count() == 0
                assert "Возможны конфликты модов" not in page.locator("main").inner_text()
                assert not advice_reads(api)
                panel = open_conflicts(page)
                assert page.locator("#dialog").evaluate("el => el.open")
                assert panel.locator("img, script").count() == 0
                assert page.evaluate("globalThis.modMetadataExecuted !== true")
                assert api.payload in panel.text_content()
                assert "problem.jar" in panel.inner_text() and "base.jar" in panel.inner_text()
                assert "Что можно сделать" in panel.inner_text()
                assert panel.locator('[data-mod-conflicts-action="continue"], [data-mod-conflicts-action="disable"]').count() == 0
                geometry(page, True)
                page.screenshot(path=str(output / f"{width}x{height}-conflict-dialog.png"))

                api.variant = 2
                panel.locator('[data-mod-conflicts-action="refresh"]').click()
                wait_for_ui(page, "document.querySelector('[data-mod-conflicts-dialog]')?.textContent.includes('Изменённый конфликт 2')")
                assert all(row["query"].get("refresh") == ["1"] for row in advice_reads(api))

                # Guided catalog lookup preserves the active profile and mod ID.
                panel.get_by_role("button", name="Найти зависимость", exact=True).click()
                wait_for_ui(page, "document.querySelector('.catalog-search input')?.value === 'missing-library'")
                page.locator(".catalog-choice").first.wait_for(state="visible")
                searches = [row for row in api.requests if row["path"] == "/api/catalog/search"]
                assert any(row["query"].get("q") == ["missing-library"] and row["query"].get("kind") == ["mods"] for row in searches)
                assert not any(row["action"] in {"catalogInstall", "catalogBatchInstall", "careToggle"} for row in api.actions)
                page.locator("#dialogClose").click()

                # Exact-file navigation delegates mutation to the existing content UI.
                panel = open_conflicts(page)
                panel.get_by_role("button", name="Показать problem.jar", exact=True).first.click()
                wait_for_ui(page, "view === 'addons' && kind === 'mods' && document.querySelector('[data-care-search]')?.value === 'problem.jar'")
                assert page.locator("#dialog").evaluate("el => !el.open")
                assert page.locator('[data-care-row="base.jar"]').is_hidden()
                page.locator('[data-care-toggle="problem.jar"]').uncheck()
                wait_for_ui(page, "document.querySelector('[data-care-toggle=\"problem.jar.disabled\"]')?.checked === false")
                assert sum(row["action"] == "careToggle" for row in api.actions) == 1
                previous_reads = len(advice_reads(api))
                page.evaluate("ModConflictsUI.mount()")
                assert len(advice_reads(api)) == previous_reads
                panel = open_conflicts(page, "clear")
                assert "Отключено: 1" in panel.inner_text()
                assert "Заявленных конфликтов не найдено" in panel.inner_text()
                geometry(page, True)
                page.screenshot(path=str(output / f"{width}x{height}-disabled-clear.png"))
                page.locator("#dialogClose").click()

                api.fail_reports = True
                panel = open_conflicts(page, "unknown")
                assert "Проверка модов недоступна" in panel.inner_text()
                assert "Заявленных конфликтов не найдено" not in panel.inner_text()
                assert panel.locator('[data-mod-conflicts-action="refresh"]').is_visible()
                geometry(page, True)
                page.screenshot(path=str(output / f"{width}x{height}-unavailable.png"))
                page.locator("#dialogClose").click()
                page.locator('aside [data-view="home"]').click()
                wait_for_ui(page, "view === 'home'")
                assert page.locator("[data-mod-conflicts], [data-mod-conflicts-open]").count() == 0
                assert "Возможны конфликты модов" not in page.locator("main").inner_text()
                assert not api.errors, api.errors
                assert not errors, errors
                assert len(advice_reads(api)) >= 5
                report["cases"].append({"viewport": [width, height], "status": "passed",
                    "checks": ["no-inline-hosts", "no-automatic-checks", "normal-play", "errors-button-order", "explicit-modal",
                               "exact-files-and-advice", "metadata-escaped", "forced-refresh", "guided-dependency-search",
                               "guided-file-navigation", "ordinary-toggle", "disabled-mods-clear", "failed-check-not-clear", "geometry"]})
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
