"""Focused production import UI checks with local API fixtures, no game launch.

Exercises lazy loading, automatic inline installation, manual verification,
navigation during imports and responsive geometry. Not Windows/Minecraft acceptance.
"""
from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
from urllib.parse import urlsplit

from smoke_ui_browser import FixtureAPI, ORIGIN, TOKEN, geometry, wait_for_ui


class Imports(FixtureAPI):
    def __init__(self, manual=True):
        super().__init__()
        self.import_calls = []
        self.snapshots = 0
        self.manual = manual
        self.allow_complete = False
        self.pack = {
            "token": "test-import-token", "revision": 1, "format": "curseforge",
            "name": "Сборка с очень длинным названием и обязательным ручным файлом",
            "minecraft": "1.21.1", "loader": "neoforge", "loaderVersion": "21.1.267",
            "supported": True, "state": "preview", "warnings": [],
            "scan": {"status": "pending", "message": "Проверка перед публикацией новой сборки."},
            "files": [
                {"id": "manual", "name": "manual.jar", "path": "mods/manual.jar", "required": True,
                 "mode": "manual", "ready": False, "size": 4, "sourceUrl": "https://www.curseforge.com/minecraft/mc-mods/example/files/123", "reason": "Автор разрешает получение этого выпуска вручную."},
                {"id": "optional", "name": "Необязательный файл", "path": "mods/optional.jar", "required": False, "mode": "automatic", "size": 20},
                *({"id": f"file-{number}", "name": f"Дополнение {number}", "path": f"mods/long-filename-{number}.jar", "required": True, "mode": "automatic", "size": 20} for number in range(120)),
            ],
        }
        if not manual:
            self.pack["format"] = "modrinth"
            self.pack["files"][0].update(mode="automatic", ready=False)

    def route(self, route):
        path = urlsplit(route.request.url).path
        if not path.startswith("/api/build-import/"):
            return super().route(route)
        self.import_calls.append(path)
        assert route.request.headers.get("authorization") == "Bearer " + TOKEN
        if path.endswith("/preview"):
            result = self.pack
        elif path.endswith("/manual"):
            assert route.request.post_data_buffer == b"test"
            self.pack["files"][0]["ready"] = True
            self.pack["revision"] += 1
            result = self.pack
        elif path.endswith("/install"):
            assert not self.manual or self.pack["files"][0]["ready"]
            assert route.request.post_data_json["revision"] == self.pack["revision"]
            assert route.request.post_data_json["optional"] == (["optional"] if self.manual else [])
            self.pack["revision"] += 1
            self.pack["state"] = "installing"
            chosen = set(route.request.post_data_json["optional"])
            total = sum(row.get("required", True) or row["id"] in chosen for row in self.pack["files"])
            result = {"token": self.pack["token"], "revision": self.pack["revision"], "state": "installing", "progress": {"done": 0, "total": total}}
        elif path.endswith("/state"):
            self.snapshots += 1
            self.pack["state"] = "complete" if self.allow_complete else "installing"
            result = {"token": self.pack["token"], "revision": self.pack["revision"], "state": self.pack["state"], "result": {"id": "new-profile", "name": self.pack["name"]}, "scan": {"status": "not-performed", "message": "В этой тестовой среде антивирус не подключён."}}
        elif path.endswith("/discard"):
            result = {"ok": True}
        else:
            raise AssertionError("Unexpected import request: " + path)
        route.fulfill(json=copy.deepcopy(result))


def run(output, browser_path=None):
    from playwright.sync_api import sync_playwright

    report = {"coverage": "Production UI with deterministic local fixtures; not a Windows or Minecraft launch test", "cases": []}
    output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=browser_path, headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
        try:
            for width, height in ((1366, 768), (900, 600), (640, 360)):
                for scenario, needs_manual in (("manual", True), ("automatic", False)):
                    context = browser.new_context(viewport={"width": width, "height": height}, reduced_motion="reduce")
                    page = context.new_page()
                    errors = []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    api = Imports(manual=needs_manual)
                    page.route("**/*", api.route)
                    page.goto(ORIGIN + "/#" + TOKEN)
                    wait_for_ui(page, "typeof state !== 'undefined' && state && window.ExperienceUI")
                    assert not any("build-import" in request["path"] for request in api.requests)
                    assert page.evaluate("typeof window.BuildImportUI") == "undefined"
                    page.locator('aside [data-view="builds"]').click()
                    before = page.locator("aside").bounding_box()
                    page.locator("#buildZipPick").set_input_files({"name": "renamed.zip", "mimeType": "application/zip", "buffer": b"fixture"})
                    page.locator("[data-import-content]").wait_for(state="visible")
                    assert page.locator("#dialog").evaluate("el => !el.open")
                    assert page.locator("#buildImportHost .build-import").count() == 1
                    assert page.locator(".build-import-file").count() == 50
                    if needs_manual:
                        assert "/api/build-import/install" not in api.import_calls
                        assert page.locator("[data-import-details]").evaluate("el => el.open")
                        geometry(page)
                        page.screenshot(path=str(output / f"{width}x{height}-{scenario}-waiting.png"))
                        page.locator("[data-import-optional=optional]").check()
                        page.locator("[data-import-file=manual]").click()
                        page.locator("[data-import-manual]").set_input_files({"name": "arbitrary-name.jar", "mimeType": "application/java-archive", "buffer": b"test"})
                    wait_for_ui(page, "!document.querySelector('[data-import-cancel]').hidden")
                    assert api.import_calls.count("/api/build-import/install") == 1
                    assert page.locator("[data-import-install]").is_hidden()
                    assert page.locator("#dialog").evaluate("el => !el.open")
                    with page.expect_response(lambda response: "/api/build-import/state?" in response.url):
                        page.locator('aside [data-view="home"]').click()
                        api.allow_complete = True
                    page.locator('aside [data-view="builds"]').click()
                    wait_for_ui(page, "view === 'builds' && document.querySelector('[data-import-close]')?.textContent === 'Готово'")
                    assert page.locator("[data-import-scan] strong").inner_text() == "Сканирование не выполнено"
                    assert page.locator("[data-import-files]").text_content().find("manual.jar") >= 0
                    assert api.snapshots >= 1
                    assert "/api/build-import/cancel" not in api.import_calls
                    assert "/api/build-import/discard" not in api.import_calls
                    assert page.locator("#dialog").evaluate("el => !el.open")
                    geometry(page)
                    page.screenshot(path=str(output / f"{width}x{height}-{scenario}-complete.png"))
                    page.locator("[data-import-close]").click()
                    assert page.locator("#buildImportHost .build-import").count() == 0
                    assert page.locator("aside").bounding_box() == before
                    assert not api.errors, api.errors
                    assert not errors, errors
                    report["cases"].append({"viewport": [width, height], "scenario": scenario, "status": "passed", "import_requests": api.import_calls})
                    context.close()
        finally:
            browser.close()
    (output / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("/tmp/blockharbor-import-ui"))
    parser.add_argument("--browser", default=None)
    args = parser.parse_args()
    print(json.dumps(run(args.output, args.browser), ensure_ascii=False))
