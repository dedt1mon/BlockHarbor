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
        self.install_targets = []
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
                "targetLabel": "Мир «" + world + "» · «" + self.profile["name"] + "»" if world else "Все миры сборки «" + self.profile["name"] + "»",
                "supported": supported, "reason": "Для этой сборки доступна установка в отдельный мир. Для всех миров пока поддерживается NeoForge 1.21.1.",
                "packs": rows, "paxi": {"status": "ready" if self.ready else "missing" if supported else "unsupported", "required": required,
                "existing": [], "message": "Paxi подключает датапаки ко всем мирам этой сборки. YUNG's API нужен для работы Paxi."},
                "warnings": [], "backupChoiceRequired": True, "running": self.running,
                "runningReason": "Выйди из Minecraft этой сборки перед изменением файлов."}

    def datapack_worlds(self, query):
        assert query["id"] == self.profile["id"]
        worlds = []
        for name in self.worlds:
            data = self.datapack_state({"id": self.profile["id"], "scope": "world", "world": name})
            worlds.append({"name": name, "lastPlayed": 1770000000, "supported": True, "reason": "", "warnings": [],
                           "packs": [row for row in data["packs"] if row["source"] == "world"]})
        shared = [{**copy.deepcopy(row), "readOnly": True, "canChange": False,
                   "canRemoveFromBuild": row.get("canChange", True) and not row.get("readOnly", False),
                   "providerReady": self.ready, "applicationStatus": "disabled" if row.get("enabled") is False else "available" if self.ready else "unconfirmed"}
                  for row in self.packs["build"]]
        return {"id": self.profile["id"], "profile": copy.deepcopy(self.profile), "worlds": worlds,
                "targetLabel": "Все миры сборки «" + self.profile["name"] + "»", "sharedPacks": shared, "warnings": [],
                "running": self.running, "runningReason": "Выйди из Minecraft этой сборки перед изменением файлов."}

    def route(self, route):
        url = urlsplit(route.request.url)
        if not url.path.startswith("/api/datapacks/"):
            return super().route(route)
        try:
            assert route.request.headers.get("authorization") == "Bearer " + TOKEN
            query = {key: values[0] for key, values in parse_qs(url.query).items()}
            self.datapack_calls.append({"path": url.path, "query": query})
            endpoint = url.path.rsplit("/", 1)[-1]
            if endpoint == "worlds":
                result = self.datapack_worlds(query)
            elif endpoint == "state":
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
                              paxiConsentRequired=False)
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
                    assert not pack["worldgen"] or payload["acknowledgeRisk"] is True
                    self.installs.append(copy.deepcopy(payload))
                    self.install_targets.append({key: pack[key] for key in ("id", "scope", "world", "name")})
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
                        if row["enabled"]:
                            row["name"] = row["name"].removesuffix(".disabled")
                            if payload["scope"] == "build":
                                self.ready = True
                        elif not row["name"].endswith(".disabled"):
                            row["name"] += ".disabled"
                        row["filename"] = row["name"]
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
                assert page.locator('[data-kind="worlds"]').inner_text().strip() == "Датапаки"
                assert not page.locator('[data-build-datapacks], [data-care-backup-world], [data-care-world-history]').count()
                cards = page.locator("#view .datapack-world")
                cards.nth(1).wait_for()
                for index, name in enumerate(fixture.worlds):
                    card = cards.nth(index)
                    assert name in card.inner_text()
                    assert card.locator("button").all_inner_texts() == ["Добавить датапак", "Удалить датапак"]
                    assert card.locator('[data-datapack-action="remove"]').is_disabled()
                for step, filename in enumerate(("alpha.zip", "beta.zip")):
                    with page.expect_file_chooser(timeout=3000) as chosen:
                        cards.nth(1).locator('[data-datapack-action="pick"]').click()
                    chosen.value.set_files({"name":filename, "mimeType":"application/zip", "buffer":b"fixture"})
                    wait_for_ui(page, "document.querySelectorAll('#view .datapack-world')[1]?.textContent.includes('" + filename + "')")
                    assert not page.locator("dialog[open]").count()
                    assert fixture.install_targets[step]["world"] == fixture.worlds[1]
                    assert fixture.installs[step]["acknowledgeRisk"] is False
                page.screenshot(path=str(output / f"{width}x{height}-inline.png"))
                cards.nth(1).locator("[data-world-pack]").select_option(label="beta.zip")
                cards.nth(1).locator('[data-datapack-action="remove"]').click()
                page.locator("[data-datapack-risk]").check()
                page.locator("[data-datapack-confirm]").click()
                wait_for_ui(page, "document.querySelectorAll('#view .datapack-world')[1]?.textContent.includes('alpha.zip') && !document.querySelector('#view [data-world-pack]')")
                assert fixture.changes[-1]["world"] == fixture.worlds[1] and fixture.changes[-1]["name"] == "beta.zip"
                assert not fixture.packs[fixture.worlds[0]] and len(fixture.packs[fixture.worlds[1]]) == 1
                assert not page.locator("#dialog[open]").count()
                # Reset only the test fixtures and verify the dedicated dialog API separately.
                fixture.packs[fixture.worlds[1]].clear()
                fixture.install_targets.clear()
                fixture.changes.clear()
                fixture.installs.clear()
                fixture.previews.clear()
                fixture.preview_counter = 0
                page.locator('[data-kind="mods"]').click()
                page.evaluate("window.DatapacksUI.openBuild(active().id)")
                page.locator('[data-datapack-dialog] [data-datapack-file]').wait_for(state="attached")
                assert fixture.profile["name"] in page.locator("[data-datapack-dialog]").inner_text()
                assert page.locator('[data-world-datapacks]').count() == 0
                assert page.locator('#dialogTitle').inner_text() == "Датапаки сборки"
                assert page.locator('[data-datapack-dialog] .datapack-heading h2').count() == 0
                assert page.locator('[data-datapack-action="scope-world"], [data-datapack-action="scope-build"], [data-datapack-action="worlds"]').count() == 0
                assert "Для работы нужен Paxi" not in page.locator('[data-datapack-dialog]').inner_text()
                assert "всех существующих и новых" not in page.locator('[data-datapack-dialog]').inner_text()
                toolbar = page.locator("[data-datapack-dialog] .datapack-heading .actions")
                assert toolbar.locator("button").all_text_contents() == ["Добавить", "Обновить"]
                assert page.locator('[data-datapack-action="pick"]').is_disabled()
                assert page.locator('.datapack-world').count() == 2
                assert page.locator('.datapack-world.selected').count() == 0
                geometry(page, dialog=True)
                page.screenshot(path=str(output / f"{width}x{height}-world-picker.png"))

                def choose_world(index, key=None):
                    selector = f'.datapack-world-select[data-datapack-world-index="{index}"]'
                    if key:
                        page.locator(selector).focus()
                        page.locator(selector).press(key)
                        assert page.locator(selector).evaluate("el => document.activeElement===el"), "Selection must retain keyboard focus"
                    else:
                        page.locator(selector).click()
                    assert page.locator(selector).get_attribute('aria-pressed') == 'true'
                    assert page.locator('.datapack-world.selected').count() == 1
                    assert page.locator('[data-datapack-action="pick"]').is_enabled()

                def choose(name):
                    page.locator("[data-datapack-dialog] [data-datapack-file]").set_input_files({"name": name, "mimeType": "application/zip", "buffer": b"fixture"})
                    page.locator("[data-datapack-confirm]").wait_for(state="attached")

                def installed():
                    page.locator('[data-datapack-confirm]').click()
                    page.locator('[data-datapack-file]').wait_for(state='attached')

                choose_world(0, key="Enter")
                choose("world-generation.zip")
                assert page.locator('[data-datapack-consent]').count() == 0
                assert page.locator('.datapack-dependencies').count() == 0
                assert page.locator("[data-datapack-backup]").is_checked()
                assert not page.locator("[data-datapack-risk]").is_checked()
                assert page.locator("[data-datapack-confirm]").is_disabled()
                assert fixture.worlds[0] in page.locator('.datapack-target').inner_text()
                page.locator("[data-datapack-risk]").check()
                check_control_visible(page, "[data-datapack-confirm]")
                geometry(page, dialog=True)
                page.screenshot(path=str(output / f"{width}x{height}-worldgen-review.png"))
                installed()
                assert fixture.installs[-1]["backup"] is True
                assert 'consentPaxi' not in fixture.installs[-1]
                assert fixture.install_targets[-1]['scope'] == 'world'
                assert fixture.install_targets[-1]['world'] == fixture.worlds[0]
                assert not fixture.ready, 'A world datapack must not install a global provider'

                choose("world-only.zip")
                assert page.locator("[data-datapack-confirm]").is_enabled()
                installed()
                assert len(fixture.packs[fixture.worlds[0]]) == 2
                assert not fixture.packs[fixture.worlds[1]]
                choose_world(1, key="Space")
                choose("world-only.zip")
                installed()
                assert len(fixture.packs[fixture.worlds[1]]) == 1
                assert fixture.install_targets[-1]['world'] == fixture.worlds[1]
                geometry(page, dialog=True)
                page.screenshot(path=str(output / f"{width}x{height}-world-packages.png"))

                # The same filename in another world must bind its own Delete
                # action, independently of the currently selected Add target.
                choose_world(0)
                second = page.locator('.datapack-world[data-datapack-world-index="1"]')
                second.locator('[data-datapack-action="remove"]').click()
                assert fixture.worlds[1] in page.locator('.datapack-target').inner_text()
                assert page.locator('[data-datapack-confirm]').is_disabled()
                assert page.locator('[data-datapack-backup]').is_checked()
                page.locator('[data-datapack-risk]').check()
                check_control_visible(page, '[data-datapack-confirm]')
                installed()
                assert fixture.changes[-1]['scope'] == 'world'
                assert fixture.changes[-1]['world'] == fixture.worlds[1]
                assert fixture.changes[-1]['name'] == 'world-only.zip'
                assert not fixture.packs[fixture.worlds[1]]
                assert len(fixture.packs[fixture.worlds[0]]) == 2
                assert page.locator('.datapack-world-select[data-datapack-world-index="1"]').get_attribute('aria-pressed') == 'true'

                choose("incompatible.zip")
                assert page.locator("[data-datapack-confirm]").is_disabled()
                assert "не подходит" in page.locator("[data-datapack-dialog]").inner_text()
                page.locator("[data-datapack-action=back]").click()
                page.locator("[data-datapack-file]").wait_for(state="attached")
                choose_world(0)
                choose("world-only.zip")
                assert page.locator("[data-datapack-confirm]").is_disabled()
                assert "уже существует" in page.locator("[data-datapack-dialog]").inner_text()
                page.locator("[data-datapack-action=back]").click()
                page.locator("[data-datapack-file]").wait_for(state="attached")

                # Existing shared files remain visible and have an explicitly
                # global action, never a Delete under an individual world.
                fixture.packs['build'] = [{**copy.deepcopy(fixture.packs[fixture.worlds[0]][0]), 'name': 'existing-global.zip.disabled', 'filename': 'existing-global.zip.disabled', 'source': 'build', 'enabled': False}]
                fixture.ready = False
                page.locator('[data-datapack-action="reload"]').click()
                page.locator('.datapack-shared [data-datapack-action="remove-shared"]').wait_for(state='visible')
                assert 'Файл отключён' in page.locator('.datapack-shared').inner_text()
                assert page.locator('.datapack-shared [data-datapack-action="enable-shared"]').inner_text() == 'Включить для всех миров'
                page.locator('.datapack-shared [data-datapack-action="enable-shared"]').click()
                page.locator('[data-datapack-confirm]').wait_for(state='attached')
                assert 'Включить датапак для всех миров' in page.locator('[data-datapack-dialog]').inner_text()
                assert page.locator('[data-datapack-consent]').count() == 0
                assert page.locator('[data-datapack-backup]').is_checked()
                assert page.locator('[data-datapack-confirm]').is_disabled()
                page.locator('[data-datapack-risk]').check()
                installed()
                assert fixture.ready, 'Enabling an existing shared pack prepares its required provider automatically'
                assert fixture.changes[-1]['scope'] == 'build' and fixture.changes[-1]['operation'] == 'enable'
                assert fixture.changes[-1]['name'] == 'existing-global.zip.disabled'
                assert fixture.packs['build'][0]['name'] == 'existing-global.zip'
                assert page.locator('.datapack-shared [data-datapack-action="enable-shared"]').count() == 0
                assert page.locator('.datapack-world [data-datapack-action="remove-shared"]').count() == 0
                assert page.locator('.datapack-shared [data-datapack-action="remove"]').count() == 0
                assert page.locator('.datapack-shared [data-datapack-action="remove-shared"]').inner_text() == 'Удалить из всех миров'
                page.locator('.datapack-shared [data-datapack-action="remove-shared"]').click()
                page.locator('[data-datapack-confirm]').wait_for(state='attached')
                assert 'Все миры сборки' in page.locator('.datapack-target').inner_text()
                assert 'Создать копии всех миров' in page.locator('[data-datapack-dialog]').inner_text()
                assert page.locator('[data-datapack-confirm]').is_disabled()
                page.locator('[data-datapack-risk]').check()
                installed()
                assert fixture.changes[-1]['scope'] == 'build' and fixture.changes[-1]['world'] == ''
                assert not fixture.packs['build']
                assert len(fixture.packs[fixture.worlds[0]]) == 2
                assert page.locator('.datapack-shared').count() == 0
                assert page.locator('.datapack-world-select[data-datapack-world-index="0"]').get_attribute('aria-pressed') == 'true'

                fixture.running = True
                page.locator("[data-datapack-action=reload]").click()
                wait_for_ui(page, "document.querySelector('[data-datapack-action=pick]').disabled")
                assert "Выйди из Minecraft" in page.locator("[data-datapack-dialog]").inner_text()
                assert all(control.is_disabled() for control in page.locator('[data-datapack-action="remove"]').all())
                page.locator("#dialogClose").click()
                fixture.running = False

                fixture.profile["loader"] = "vanilla"
                page.evaluate("window.DatapacksUI.openBuild(active().id)")
                page.locator('[data-datapack-file]').wait_for(state='attached')
                choose_world(1)
                assert page.locator('[data-datapack-action="pick"]').is_enabled(), 'Vanilla world installation must not depend on Paxi support'
                assert "Для работы нужен Paxi" not in page.locator('[data-datapack-dialog]').inner_text()
                fixture.worlds = [fixture.worlds[0]]
                page.locator('[data-datapack-action="reload"]').click()
                wait_for_ui(page, "document.querySelectorAll('.datapack-world').length===1")
                assert page.locator('[data-datapack-action="pick"]').is_disabled()
                assert page.locator('.datapack-world.selected').count() == 0
                fixture.worlds = []
                page.locator('[data-datapack-action="reload"]').click()
                wait_for_ui(page, "document.querySelectorAll('.datapack-world').length===0")
                assert page.locator('[data-datapack-action="pick"]').is_disabled()
                assert "пока нет сохранённых миров" in page.locator('[data-datapack-dialog]').inner_text()
                assert all(call["query"].get("scope") != "world" or call["query"].get("world") for call in fixture.datapack_calls)
                assert all(target['scope'] == 'world' for target in fixture.install_targets)
                geometry(page, dialog=True)
                page.locator("#dialogClose").click()
                assert page.locator("aside nav button").evaluate_all("rows => rows.map(el => [el.dataset.view, el.textContent.trim()])") == before_nav
                assert not fixture.errors, fixture.errors
                assert not errors, errors
                report["cases"].append({"viewport": [width, height], "status": "PASS", "installations": len(fixture.installs), "changes": len(fixture.changes),
                    "checks": ["no datapack calls on Home", "inline world selection, two direct installs and exact removal", "one title and two toolbar actions", "world cards without implicit selection", "Enter/Space selection retains focus", "no provider consent checkbox", "worldgen consent", "backup defaults", "multiple packs per world", "same filename in different worlds", "delete binds its world independently of selected card", "legacy shared enable prepares dependencies", "shared deletion explicitly confirms global scope", "world selection retained", "incompatible blocked", "name conflict blocked", "running blocked", "vanilla world installation", "removed selection is cleared", "empty build entry", "responsive geometry", "navigation unchanged"]})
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
