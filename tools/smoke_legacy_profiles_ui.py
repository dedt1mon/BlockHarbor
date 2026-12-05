"""Real production UI, local API fixtures: BTA preview and Cleanroom gate.

The positive Cleanroom UI cases deliberately simulate a future verified
capability. They do not enable the production gate or prove game compatibility.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from smoke_build_import_ui import Imports, background_import
from smoke_ui_browser import ORIGIN, TOKEN, geometry, wait_for_ui


class Legacy(Imports):
    def __init__(self):
        super().__init__(manual=False)
        self.ready = False
        catalog = json.loads((Path(__file__).resolve().parents[1] / "launcher/bta_catalog.json").read_text())
        self.profile.update(name="Forge 1.12.2 для проверки", version="1.12.2", loader="forge")
        self.pack.update(format="bta", name="Better than Adventure! 8.0.1", minecraft="b1.7.3", loader="bta",
                         loaderVersion="8.0.1", release="8.0.1", components=["Better than Adventure! 8.0.1",
                         "Minecraft Beta 1.7.3", "LWJGL 3.3.3", "Temurin Java 17.0.19+10 (64 бита)",
                         "Звуки BTA: 271 файл"],
                         warnings=["Команды и скрипты профиля не выполняются."],
                         files=[{"id": "bta:client-8.0.1", "name": "client.jar", "path": "resources/blockharbor-bta/client.jar",
                                 "required": True, "mode": "embedded", "ready": True, "size": 25788464},
                                *({"id": "sound:" + row["path"], "name": Path(row["path"]).name,
                                   "path": row["path"], "required": True, "mode": "automatic", "size": row["size"]}
                                  for row in catalog["sounds"])])

    def state(self):
        value = super().state()
        value["versions"].append("1.12.2")
        value["capabilities"]["cleanroom"] = self.ready
        return value

    def action(self, data):
        if data["action"] == "cleanroomCopy":
            self.actions.append(copy.deepcopy(data))
            assert data["fingerprint"] == "a" * 64
            assert data["id"] == self.profile["id"]
            self.job.update(id="copy-1", busy=False, ok=True, message="Тестовая копия готова")
            return {"job": "copy-1"}
        return super().action(data)

    def route(self, route):
        url = urlsplit(route.request.url)
        if url.path not in {"/api/releases", "/api/loaders", "/api/steam/compatibility", "/api/cleanroom/migration"}:
            return super().route(route)
        assert route.request.headers.get("authorization") == "Bearer " + TOKEN
        query = parse_qs(url.query)
        version = query.get("version", ["1.12.2"])[0]
        if url.path == "/api/releases":
            versions = ["1.21.1", "1.20.1", "1.12.2"]
            result = {"versions": versions, "allVersions": [{"id": version, "type": "release"} for version in versions], "stale": False}
        elif url.path == "/api/loaders":
            rows = [{"id": loader, "supported": True, "message": "Доступен"} for loader in ("forge", "fabric", "neoforge", "quilt", "vanilla")]
            if version == "1.12.2":
                rows.append({"id": "cleanroom", "supported": self.ready, "visible": self.ready, "experimental": True,
                             "message": "Тестовая связка" if self.ready else "Ожидает проверки"})
            result = {"version": version, "loaders": rows}
        elif url.path == "/api/steam/compatibility":
            result = {"supported": False, "canContinue": True}
        else:
            result = {"fingerprint": "a" * 64, "mods": [{"name": "Phosphor.jar"}], "worlds": ["Copy this world"],
                      "components": [{"name": name, "version": version} for name, version in
                                     (("Cleanroom", "0.7.17-alpha"), ("Temurin Java", "25.0.5.1+2"),
                                      ("Celeritas", "2.6.0-dev"), ("Fugue", "0.25.5"), ("Scalar Legacy", "2.11.1"))],
                      "issues": [{"file": "Phosphor.jar", "message": "В руководстве Cleanroom указан как несовместимый."}]}
        route.fulfill(json=result)


def run(output, browser_path=None):
    from playwright.sync_api import sync_playwright

    output.mkdir(parents=True, exist_ok=True)
    report = {"coverage": "Production Chromium UI with deterministic API fixtures; positive Cleanroom readiness is simulated, production gate unchanged", "cases": []}
    with sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=browser_path, headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
        try:
            for width, height in ((1366, 768), (1024, 640), (640, 360)):
                context = browser.new_context(viewport={"width": width, "height": height}, reduced_motion="reduce")
                page = context.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                api = Legacy()
                page.route("**/*", api.route)
                page.goto(ORIGIN + "/#" + TOKEN)
                wait_for_ui(page, "typeof state !== 'undefined' && state && window.ExperienceUI")
                before = page.locator("aside").bounding_box()
                assert page.locator('[data-act="play"]').count() > 0
                page.locator('aside [data-view="profile"]').click()
                wait_for_ui(page, "view === 'profile' && document.querySelector('#view h1')?.textContent === 'Профиль'")
                assert page.locator('#view [data-act="create"], #view [data-act="importBuild"]').count() == 0
                page.locator('aside [data-view="builds"]').click()
                wait_for_ui(page, "view === 'builds'")
                page.locator('#view [data-act="create"]').first.click()
                page.locator("#version").select_option("1.12.2")
                wait_for_ui(page, "document.querySelector('#loaderStatus').dataset.state !== 'loading'")
                assert page.locator('#loader option[value="bta"]').count() == 0
                assert page.locator('#loader option[value="cleanroom"]').count() == 0
                assert not page.locator('#loader option[value="forge"]').is_disabled()
                geometry(page, dialog=True)
                page.screenshot(path=str(output / f"{width}x{height}-creation-gated.png"))

                api.ready = True
                page.evaluate("loadBuildLoaders(document.querySelector('#newForm'), true)")
                page.locator("#loader").select_option("cleanroom")
                assert "экспериментально" in page.locator('#loader option:checked').inner_text()
                page.locator("#version").select_option("1.20.1")
                wait_for_ui(page, "document.querySelector('#loaderStatus').dataset.state !== 'loading'")
                assert page.locator('#loader option[value="cleanroom"]').count() == 0
                assert page.locator("#loader").input_value() == "forge"
                page.locator("#dialogClose").click()

                page.locator("#buildZipPick").set_input_files({"name": "arbitrary-name.zip", "mimeType": "application/zip", "buffer": b"fixture"})
                wait_for_ui(page, "document.querySelector('[data-download-summary]').textContent === 'Файлов: 0 из 272'")
                assert api.import_calls.count("/api/build-import/install") == 1
                background_import(page)
                page.screenshot(path=str(output / f"{width}x{height}-bta-automatic.png"))
                page.locator("[data-download-details]").click()
                page.locator("[data-import-content]").wait_for(state="visible")
                assert "Официальный профиль BTA" in page.locator("[data-import-meta]").inner_text()
                assert "Temurin Java 17.0.19+10" in page.locator("[data-import-warnings]").inner_text()
                assert "Prism устанавливать не нужно" in page.locator("[data-import-warnings]").inner_text()
                assert "Выбрано файлов: 272" in page.locator("[data-import-totals]").text_content()
                assert "Автоматически: 271" in page.locator("[data-import-totals]").text_content()
                assert page.locator(".build-import-file").count() == 50
                assert page.locator("[data-import-install]").is_hidden()
                geometry(page, dialog=True)
                page.screenshot(path=str(output / f"{width}x{height}-bta-details-requested.png"))
                page.locator("[data-import-close]").click()
                background_import(page)
                with page.expect_response(lambda response: response.url.endswith("/api/build-import/discard")):
                    api.allow_complete = True
                page.locator("#downloadProgress").wait_for(state="hidden")
                assert api.import_session is None
                assert api.import_releases == ["test-import-token"]
                assert page.locator("#buildImportHost, .build-import").count() == 0
                assert page.locator("#dialog").evaluate("el => !el.open")

                page.evaluate("refresh()")
                page.locator('[data-build-settings="profile-a"]').click()
                page.locator('[data-act="cleanroomCopy"]').click()
                wait_for_ui(page, "!document.querySelector('#cleanroomCopyForm button').disabled")
                assert "Phosphor.jar" in page.locator("#cleanroomCopyStatus").inner_text()
                assert "несовместимый" in page.locator("#cleanroomCopyStatus").inner_text()
                for component in ("Cleanroom 0.7.17-alpha", "Temurin Java 25.0.5.1+2", "Celeritas 2.6.0-dev", "Fugue 0.25.5", "Scalar Legacy 2.11.1"):
                    assert component in page.locator("#cleanroomCopyStatus").inner_text()
                geometry(page, dialog=True)
                page.screenshot(path=str(output / f"{width}x{height}-migration-preview-simulated.png"))
                page.locator('#cleanroomCopyForm button[type="submit"]').click()
                wait_for_ui(page, "!document.querySelector('#dialog').open")
                assert any(row["action"] == "cleanroomCopy" for row in api.actions)

                api.profile.update(name="Better than Adventure! 8.0.1", version="b1.7.3", loader="bta")
                page.evaluate("refresh()")
                wait_for_ui(page, "state.profiles[0].loader === 'bta'")
                wait_for_ui(page, "document.querySelector('#view')?.textContent.includes('Официальный профиль Better than Adventure')")
                assert page.locator('#view [data-act="add"], #view [data-act="openCatalog"], #view [data-act="cleanroomCopy"]').count() == 0
                assert page.locator('#view [data-kind="worlds"]').count() == 1
                geometry(page)
                page.screenshot(path=str(output / f"{width}x{height}-bta-content.png"))
                assert page.locator("aside").bounding_box() == before
                assert not api.errors, api.errors
                assert not errors, errors
                report["cases"].append({"viewport": [width, height], "status": "passed", "checks": ["profile-actions-absent", "cleanroom-hidden-until-ready", "bta-import-only", "one-version-selector", "bta-components-and-272-files", "known-mod-warning", "all-cleanroom-components-before-consent", "copy-fingerprint", "bta-addon-controls-unavailable", "layout"]})
                context.close()
        finally:
            browser.close()
    report["screenshots"] = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(output.glob("*.png"))}
    (output / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("artifacts/legacy-ui"))
    parser.add_argument("--browser", default=None)
    args = parser.parse_args()
    print(json.dumps(run(args.output, args.browser), ensure_ascii=False))
