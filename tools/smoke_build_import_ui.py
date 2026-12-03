"""Focused production import UI checks with local API fixtures, no game launch.

Exercises lazy loading, manual verification, optional choices, short polling
snapshots and responsive geometry. This is not Windows/Minecraft acceptance.
"""
from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
from urllib.parse import urlsplit

from smoke_ui_browser import FixtureAPI, ORIGIN, TOKEN, geometry, wait_for_ui


class Imports(FixtureAPI):
    def __init__(self):
        super().__init__()
        self.import_calls = []
        self.snapshots = 0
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
            assert self.pack["files"][0]["ready"]
            assert route.request.post_data_json["revision"] == self.pack["revision"]
            assert route.request.post_data_json["optional"] == ["optional"]
            self.pack["revision"] += 1
            self.pack["state"] = "installing"
            result = {"token": self.pack["token"], "revision": self.pack["revision"], "state": "installing", "progress": {"done": 0, "total": 122}}
        elif path.endswith("/state"):
            self.snapshots += 1
            self.pack["state"] = "complete"
            result = {"token": self.pack["token"], "revision": self.pack["revision"], "state": "complete", "result": {"id": "new-profile", "name": self.pack["name"]}, "scan": {"status": "not-performed", "message": "В этой тестовой среде антивирус не подключён."}}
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
                context = browser.new_context(viewport={"width": width, "height": height}, reduced_motion="reduce")
                page = context.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                api = Imports()
                page.route("**/*", api.route)
                page.goto(ORIGIN + "/#" + TOKEN)
                wait_for_ui(page, "typeof state !== 'undefined' && state && window.ExperienceUI")
                assert not any("build-import" in request["path"] for request in api.requests)
                assert page.evaluate("typeof window.BuildImportUI") == "undefined"
                page.locator('aside [data-view="builds"]').click()
                before = page.locator("aside").bounding_box()
                page.locator("#buildZipPick").set_input_files({"name": "renamed.zip", "mimeType": "application/zip", "buffer": b"fixture"})
                page.locator("[data-import-content]").wait_for(state="visible")
                assert page.locator(".build-import-file").count() == 50
                assert page.locator("[data-import-install]").is_disabled()
                geometry(page, dialog=True)
                page.screenshot(path=str(output / f"{width}x{height}-preview.png"))
                page.locator("[data-import-file=manual]").click()
                page.locator("[data-import-manual]").set_input_files({"name": "arbitrary-name.jar", "mimeType": "application/java-archive", "buffer": b"test"})
                wait_for_ui(page, "!document.querySelector('[data-import-install]').disabled")
                page.locator("[data-import-optional=optional]").check()
                page.locator("[data-import-install]").click()
                wait_for_ui(page, "document.querySelector('[data-import-close]').textContent === 'Готово'")
                assert page.locator("[data-import-scan] strong").inner_text() == "Сканирование не выполнено"
                assert page.locator("[data-import-files]").inner_text().find("manual.jar") >= 0
                assert api.snapshots == 1
                geometry(page, dialog=True)
                page.screenshot(path=str(output / f"{width}x{height}-complete.png"))
                page.locator("[data-import-close]").click()
                assert page.locator("aside").bounding_box() == before
                assert not api.errors, api.errors
                assert not errors, errors
                report["cases"].append({"viewport": [width, height], "status": "passed", "import_requests": api.import_calls})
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
