"""Datapack UI acceptance against explicit local API fixtures.

Uses production HTML/CSS/JavaScript and CSP. This verifies interaction and
responsive layout, not actual Minecraft loading or Windows native execution.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from smoke_ui_browser import FixtureAPI, ORIGIN, TOKEN, geometry, wait_for_ui


class Datapacks(FixtureAPI):
    def __init__(self):
        super().__init__()
        self.profile.update(name="Первая сборка · приключения и новые миры", loader="neoforge", version="1.21.1")
        self.worlds = ["Мой первый мир", "Второй мир"]
        self.datapack_calls = []
        self.installs = []
        self.changes = []
        self.packs = {"build": [], **{name: [] for name in self.worlds}}
        self.previews = {}
        self.ready = False
        self.running = False
        self.preview_counter = 0

    def feature(self, action):
        if action == "careWorlds":
            return {"worlds": [{"name": name, "size": 1024, "lastPlayed": 1770000000} for name in self.worlds]}
        return super().feature(action)

    def datapack_state(self, query):
        pid, scope, world = query["id"], query["scope"], query.get("world", "")
        assert pid == self.profile["id"] and scope in {"world", "build"}
        assert scope != "world" or world in self.worlds
        supported = scope == "world" or self.profile["loader"] == "neoforge"
        required = [] if self.ready else [
            {"id": "paxi", "name": "Paxi", "version": "5.1.3", "filename": "Paxi.jar", "size": 88586},
            {"id": "yungsapi", "name": "YUNG's API", "version": "5.1.9", "filename": "YungsApi.jar", "size": 298000},
        ]
        rows = copy.deepcopy(self.packs[world if scope == "world" else "build"])
        if scope == "world" and self.ready:
            rows.extend({**row, "readOnly": True, "canChange": False} for row in copy.deepcopy(self.packs["build"]))
        return {"id": pid, "scope": scope, "world": world, "profile": copy.deepcopy(self.profile),
                "targetLabel": "Сборка «" + self.profile["name"] + "»" + (" → мир «" + world + "»" if world else " · Все её миры"),
                "supported": supported, "reason": "Для этой сборки доступна установка в отдельный мир. Для всех миров пока поддерживается NeoForge 1.21.1.",
                "packs": rows, "paxi": {"status": "ready" if self.ready else "missing" if supported else "unsupported", "required": required,
                "existing": [], "message": "Paxi подключает датапаки ко всем мирам этой сборки. YUNG's API нужен для работы Paxi."},
                "warnings": [], "backupChoiceRequired": True, "running": self.running,
                "runningReason": "Выйди из Minecraft этой сборки перед изменением файлов."}

    def route(self, route):
        url = urlsplit(route.request.url)
        if not url.path.startswith("/api/datapacks/"):
            return super().route(route)
        try:
            assert route.request.headers.get("authorization") == "Bearer " + TOKEN
            query = {key: values[0] for key, values in parse_qs(url.query).items()}
            self.datapack_calls.append({"path": url.path, "query": query})
            endpoint = url.path.rsplit("/", 1)[-1]
            if endpoint == "state":
                result = self.datapack_state(query)
            elif endpoint == "preview":
                result = self.datapack_state(query)
                self.preview_counter += 1
                name = query["name"]
                invalid = name == "incompatible.zip"
                conflict = any(row["name"] == name for row in result["packs"])
                result.update(token="preview-" + str(self.preview_counter), name=name, size=512, sha256="a" * 64,
                              description="Новые правила и возможности для Minecraft", worldgen="generation" in name,
                              compatibility={"status": "incompatible" if invalid else "compatible", "format": 10 if invalid else 48,
                                             "targetFormat": 48, "message": "Не подходит для Minecraft 1.21.1" if invalid else "Совместим с Minecraft 1.21.1"},
                              blocked=invalid or conflict, errors=["Пакет с таким именем уже существует. Ничего не перезаписано."] if conflict else ["Формат датапака не подходит."] if invalid else [],
                              paxiConsentRequired=query["scope"] == "build" and not self.ready)
                self.previews[result["token"]] = copy.deepcopy(result)
            elif endpoint == "discard":
                self.previews.pop(route.request.post_data_json["token"], None)
                result = {"ok": True}
            elif endpoint in {"install", "change"}:
                payload = route.request.post_data_json
                assert type(payload["backup"]) is bool
                if endpoint == "install":
                    pack = self.previews[payload["token"]]
                    assert not pack["blocked"]
                    assert not pack["paxiConsentRequired"] or payload["consentPaxi"] is True
                    assert not pack["worldgen"] or payload["acknowledgeRisk"] is True
                    self.installs.append(copy.deepcopy(payload))
                    self.ready = self.ready or pack["scope"] == "build"
                    self.packs[pack["world"] if pack["scope"] == "world" else "build"].append({
                        **{key: pack[key] for key in ("name", "size", "sha256", "description", "worldgen", "compatibility")},
                        "filename": pack["name"], "source": pack["scope"], "enabled": True, "readOnly": False, "canChange": True,
                    })
                    identity = {"profile": pack["id"], "datapackScope": pack["scope"], "datapackWorld": pack["world"], "datapackToken": pack["token"]}
                else:
                    assert payload["id"] == self.profile["id"]
                    assert payload["operation"] == "enable" or payload["acknowledgeRisk"] is True
                    self.changes.append(copy.deepcopy(payload))
                    rows = self.packs[payload["world"] if payload["scope"] == "world" else "build"]
                    row = next(item for item in rows if item["name"] == payload["name"])
                    assert row["sha256"] == payload["expectedSha256"]
                    if payload["operation"] == "remove":
                        rows.remove(row)
                    else:
                        row["enabled"] = payload["operation"] == "enable"
                    identity = {"profile": payload["id"], "datapackScope": payload["scope"], "datapackWorld": payload["world"],
                                "datapackName": payload["name"], "datapackOperation": payload["operation"]}
                self.job_counter += 1
                self.job = {**self.job, **identity, "id": "datapack-job-" + str(self.job_counter), "kind": "datapack-" + endpoint,
                            "busy": False, "ok": True, "message": "Датапаки сохранены.", "cancellable": False}
                result = self.job
            else:
                raise AssertionError("Unexpected datapack request: " + endpoint)
            route.fulfill(json=copy.deepcopy(result))
        except Exception as failure:
            self.errors.append(str(failure))
            route.fulfill(status=500, json={"error": str(failure)})


def check_control_visible(page, selector):
    control = page.locator(selector)
    control.scroll_into_view_if_needed()
    data = control.evaluate("""el => {
      const r = el.getBoundingClientRect();
      const body = document.querySelector('#dialogBody').getBoundingClientRect();
      return {x:r.x,y:r.y,right:r.right,bottom:r.bottom,width:r.width,height:r.height,
        visible:r.left>=-1&&r.right<=innerWidth+1&&r.top>=body.top-1&&r.bottom<=body.bottom+1};
    }""")
    assert data["height"] >= 36 and data["width"] > 0 and data["visible"], data


def run(output, browser_path=None):
    from playwright.sync_api import sync_playwright

    output.mkdir(parents=True, exist_ok=True)
    report = {"coverage": "Production UI/CSP with deterministic local API fixtures. No real Minecraft or native Windows execution.", "cases": [],
              "ui_sha256": hashlib.sha256((Path(__file__).resolve().parents[1] / "ui/datapacks.js").read_bytes()).hexdigest()}
    with sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=browser_path, headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
        report["browser_version"] = browser.version
        try:
            for width, height in ((1366, 768), (1024, 640), (640, 360), (360, 720)):
                context = browser.new_context(viewport={"width": width, "height": height}, reduced_motion="reduce")
                page = context.new_page()
                errors = []
                page.on("pageerror", lambda failure: errors.append(str(failure)))
                fixture = Datapacks()
                page.route("**/*", fixture.route)
                page.goto(ORIGIN + "/#" + TOKEN)
                wait_for_ui(page, "typeof state !== 'undefined' && state && window.DatapacksUI")
                assert not fixture.datapack_calls, "Home must not read datapacks or Paxi metadata"
                before_nav = page.locator("aside nav button").evaluate_all("rows => rows.map(el => [el.dataset.view, el.textContent.trim()])")
                page.locator('aside [data-view="builds"]').click()
                page.locator('[data-build-settings="profile-a"]').click()
                assert page.locator('[data-kind="datapacks"]').count() == 0
                page.locator('[data-kind="worlds"]').click()
                page.locator('[data-build-datapacks]').click()
                page.locator('[data-datapack-dialog] [data-datapack-file]').wait_for(state="attached")
                assert fixture.profile["name"] in page.locator("[data-datapack-dialog]").inner_text()
                assert "всех существующих и новых миров этой сборки" in page.locator("[data-datapack-dialog]").inner_text()
                assert page.locator('[data-datapack-action="scope-world"]').is_disabled()
                toolbar = page.locator("[data-datapack-dialog] .datapack-heading .actions")
                assert toolbar.locator("button").all_text_contents() == ["Выбрать мир", "Добавить", "Обновить"]
                world_button = toolbar.locator('[data-datapack-action="worlds"]').bounding_box()
                add_button = toolbar.locator('[data-datapack-action="pick"]').bounding_box()
                assert world_button["x"] < add_button["x"] or world_button["y"] < add_button["y"]
                geometry(page, dialog=True)
                page.screenshot(path=str(output / f"{width}x{height}-build.png"))

                def choose(name):
                    page.locator("[data-datapack-dialog] [data-datapack-file]").set_input_files({"name": name, "mimeType": "application/zip", "buffer": b"fixture"})
                    page.locator("[data-datapack-confirm]").wait_for(state="attached")

                choose("global-generation.zip")
                assert not page.locator("[data-datapack-consent]").is_checked()
                assert page.locator("[data-datapack-backup]").is_checked()
                assert not page.locator("[data-datapack-risk]").is_checked()
                assert page.locator("[data-datapack-confirm]").is_disabled()
                assert "5.1.3" in page.locator(".datapack-dependencies").inner_text()
                assert "5.1.9" in page.locator(".datapack-dependencies").inner_text()
                page.locator("[data-datapack-consent]").check()
                assert page.locator("[data-datapack-confirm]").is_disabled()
                page.locator("[data-datapack-risk]").check()
                assert page.locator("[data-datapack-confirm]").is_enabled()
                check_control_visible(page, "[data-datapack-confirm]")
                geometry(page, dialog=True)
                page.screenshot(path=str(output / f"{width}x{height}-consent.png"))
                page.locator("[data-datapack-confirm]").click()
                page.locator("[data-datapack-dialog] [data-datapack-file]").wait_for(state="attached")
                assert fixture.installs[-1]["backup"] is True
                assert fixture.installs[-1]["consentPaxi"] is True
                assert "global-generation.zip" in page.locator("[data-datapack-dialog]").inner_text()
                page.locator("#dialogClose").click()

                page.locator('[data-kind="worlds"]').click()
                page.locator('[data-world-datapacks="Мой первый мир"]').click()
                page.locator("[data-datapack-dialog] [data-datapack-file]").wait_for(state="attached")
                assert "Мой первый мир" in page.locator(".datapack-target").inner_text()
                assert page.locator(".datapack-inherited").count() == 1
                assert page.locator(".datapack-inherited [data-datapack-action=remove]").count() == 1
                choose("world-only.zip")
                assert page.locator("[data-datapack-consent]").count() == 0
                assert page.locator("[data-datapack-backup]").is_checked()
                assert page.locator("[data-datapack-confirm]").is_enabled()
                page.locator("[data-datapack-confirm]").click()
                page.locator("[data-datapack-dialog] [data-datapack-action=disable]").wait_for(state="visible")
                assert not fixture.packs["Второй мир"]
                geometry(page, dialog=True)
                page.screenshot(path=str(output / f"{width}x{height}-world.png"))

                choose("incompatible.zip")
                assert page.locator("[data-datapack-confirm]").is_disabled()
                assert "не подходит" in page.locator("[data-datapack-dialog]").inner_text()
                page.locator("[data-datapack-action=back]").click()
                page.locator("[data-datapack-file]").wait_for(state="attached")
                choose("world-only.zip")
                assert page.locator("[data-datapack-confirm]").is_disabled()
                assert "уже существует" in page.locator("[data-datapack-dialog]").inner_text()
                page.locator("[data-datapack-action=back]").click()
                page.locator("[data-datapack-action=disable]").wait_for(state="attached")

                for operation in ("disable", "enable", "remove"):
                    page.locator("[data-datapack-action=" + operation + "]").first.click()
                    assert page.locator("[data-datapack-backup]").is_checked()
                    if operation != "enable":
                        assert page.locator("[data-datapack-confirm]").is_disabled()
                        assert not page.locator("[data-datapack-risk]").is_checked()
                        assert "Мир может зависеть от этого датапака" in page.locator("[data-datapack-dialog]").inner_text()
                        page.locator("[data-datapack-risk]").check()
                    assert page.locator("[data-datapack-confirm]").is_enabled()
                    check_control_visible(page, "[data-datapack-confirm]")
                    geometry(page, dialog=True)
                    page.locator("[data-datapack-confirm]").click()
                    page.locator("[data-datapack-file]").wait_for(state="attached")
                    assert fixture.changes[-1]["world"] == fixture.worlds[0]
                assert not fixture.packs[fixture.worlds[0]]
                # Removing an inherited ZIP resolves the writable build state,
                # shows the all-world destination, and preserves world selection.
                page.locator(".datapack-inherited [data-datapack-action=remove]").click()
                page.locator("[data-datapack-confirm]").wait_for(state="attached")
                assert "Все её миры" in page.locator(".datapack-target").inner_text()
                assert "копии всех миров этой сборки" in page.locator("[data-datapack-dialog]").inner_text()
                assert page.locator("[data-datapack-confirm]").is_disabled()
                page.locator("[data-datapack-risk]").check()
                page.locator("[data-datapack-confirm]").click()
                page.locator("[data-datapack-file]").wait_for(state="attached")
                assert fixture.changes[-1]["scope"] == "build" and fixture.changes[-1]["world"] == ""
                assert not fixture.packs["build"] and not fixture.packs["Второй мир"]
                page.locator('[data-datapack-action="scope-world"]').click()
                page.locator("[data-datapack-file]").wait_for(state="attached")
                assert "Мой первый мир" in page.locator(".datapack-target").inner_text()
                assert page.locator(".datapack-inherited").count() == 0
                fixture.running = True
                page.locator("[data-datapack-action=reload]").click()
                wait_for_ui(page, "document.querySelector('[data-datapack-action=pick]').disabled")
                assert "Выйди из Minecraft" in page.locator("[data-datapack-dialog]").inner_text()
                page.locator("#dialogClose").click()
                fixture.running = False

                fixture.profile["loader"] = "vanilla"
                page.locator('[data-build-datapacks]').click()
                page.locator("[data-datapack-dialog] [data-datapack-action=worlds]").wait_for(state="visible")
                assert page.locator("[data-datapack-dialog] [data-datapack-action=pick]").is_disabled()
                page.locator("[data-datapack-dialog] [data-datapack-action=worlds]").click()
                page.locator("[data-world-datapacks]").first.wait_for(state="visible")
                fixture.worlds = []
                page.evaluate("render()")
                page.locator('[data-build-datapacks]').click()
                page.locator("[data-datapack-file]").wait_for(state="attached")
                assert page.locator('[data-datapack-action="scope-world"]').is_disabled()
                assert all(call["query"].get("scope") != "world" or call["query"].get("world") for call in fixture.datapack_calls)
                geometry(page, dialog=True)
                page.locator("#dialogClose").click()
                assert page.locator("aside nav button").evaluate_all("rows => rows.map(el => [el.dataset.view, el.textContent.trim()])") == before_nav
                assert not fixture.errors, fixture.errors
                assert not errors, errors
                report["cases"].append({"viewport": [width, height], "status": "PASS", "installations": len(fixture.installs), "changes": len(fixture.changes),
                    "checks": ["no datapack calls on Home", "single Worlds entry", "build target", "Paxi consent", "worldgen consent", "backup defaults", "per-world target", "inherited deletion uses confirmed build scope", "world selection retained", "incompatible blocked", "name conflict blocked", "disable-enable-remove", "running blocked", "vanilla individual-world alternative", "empty build entry", "responsive geometry", "navigation unchanged"]})
                context.close()
        finally:
            browser.close()
    report["status"] = "PASS"
    (output / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("artifacts/datapacks-ui"))
    parser.add_argument("--browser", default=None)
    arguments = parser.parse_args()
    print(json.dumps(run(arguments.output, arguments.browser), ensure_ascii=False))
