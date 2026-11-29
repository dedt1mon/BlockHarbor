"""Production-browser checks for acknowledged add-on installation completion.

The real catalog, batch UI, polling and modal lifecycle use deterministic API
fixtures. No mods are downloaded and no Minecraft process is launched.
"""
from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
import shutil
import traceback
from urllib.parse import parse_qs, urlsplit

from smoke_ui_browser import FixtureAPI, ORIGIN, TOKEN, geometry, settle

VIEWPORTS = ((1440, 900), (820, 700))
WARNING = "Автор не подтвердил совместимость этой зависимости с выбранным выпуском Minecraft."


class WarningAPI(FixtureAPI):
    def __init__(self):
        super().__init__()
        self.preview_token = ""
        self.reject_next_ack = False
        self.finish_on_accept = False
        self.profile["name"] = "Сборка для проверки предупреждения"

    def action(self, data):
        result = super().action(data)
        if data["action"] == "installModrinth":
            if self.finish_on_accept:
                self.finish_on_accept = False
                self.finish()
        return result

    def route(self, route):
        request = route.request
        url = urlsplit(request.url)
        if url.path == "/api/action" and self.reject_next_ack:
            data = request.post_data_json
            if data.get("action") == "installModrinth" and data.get("acknowledgement"):
                assert url.netloc == urlsplit(ORIGIN).netloc
                assert request.headers.get("authorization") == "Bearer " + TOKEN
                self.reject_next_ack = False
                self.actions.append(copy.deepcopy(data))
                route.fulfill(status=503, json={"error": "Не удалось начать установку. Повтори подтверждение."})
                return
        if url.path != "/api/catalog/check" or not self.preview_token:
            return super().route(route)
        query = parse_qs(url.query)
        self.requests.append({"path": url.path, "query": query})
        try:
            assert url.netloc == urlsplit(ORIGIN).netloc
            assert request.headers.get("authorization") == "Bearer " + TOKEN
            if request.method == "POST":
                items = request.post_data_json["items"]
            else:
                items = [{key: query.get(key, [""])[0] for key in ("project", "version", "kind", "source")}]
            items = [{**item, "version": item.get("version") or "stable-1"} for item in items]
            route.fulfill(json={"items": items, "selected": [{**item, "installed": False, "error": ""} for item in items],
                                "blocked": False, "partial": False, "required": [], "optional": [], "conflicts": [],
                                "warnings": [WARNING], "reviewToken": self.preview_token})
        except Exception as error:
            self.errors.append(str(error))
            route.fulfill(status=500, json={"error": str(error)})

    def require_review(self, token):
        items = [{key: item[key] for key in ("project", "kind", "version", "source")} for item in self.job["items"]]
        review = {"request": {"id": self.profile["id"], "items": items}, "token": token, "warnings": [WARNING]}
        for item in self.job["items"]:
            item.update(status="needs_review", error="Перед установкой проверь предупреждения.", warning="")
        self.job.update(busy=False, ok=False, cancellable=False, message="Нужно подтверждение совместимости", reviews=[review], review=review)

    def finish(self, *, failed=False, already_installed=False):
        for number, item in enumerate(self.job["items"]):
            item.update(status="already_installed" if already_installed and number else "installed", error="", warning="")
        if failed:
            self.job["items"][-1].update(status="error", error="Контрольная сумма файла не совпадает")
        self.job.update(busy=False, ok=not failed, cancellable=False, cancelRequested=False,
                        message="Не удалось установить дополнение" if failed else "Дополнения установлены", reviews=[])
        self.job.pop("review", None)
        self.job.pop("warnings", None)

    def installs(self):
        return [item for item in self.actions if item["action"] == "installModrinth"]


def poll(page):
    settle(page)
    page.evaluate("tick(true)")
    settle(page)


def assert_open(page):
    assert page.locator("#dialog").evaluate("el => el.open"), "Installation dialog closed before a successful completion"
    assert page.locator(".batch-panel").is_visible(), "The installation panel is missing"
    geometry(page, dialog=True)


def assert_closed(page):
    page.wait_for_function("!document.querySelector('#dialog').open")
    assert page.locator("#downloadProgress").is_hidden(), "Completed install retained active download progress"


def start_ui(page, api):
    page.route("**/*", api.route)
    page.add_init_script("""window.__pendingRequests=0;const originalFetch=window.fetch;
      window.fetch=async(...args)=>{window.__pendingRequests++;try{return await originalFetch(...args);}finally{window.__pendingRequests--;}};""")
    page.goto(ORIGIN + "/#" + TOKEN)
    page.wait_for_function("typeof state !== 'undefined' && state && window.BatchUI")
    settle(page)
    page.locator('aside [data-view="builds"]').click()
    settle(page)
    page.locator('[data-build-settings="profile-a"]').click()
    settle(page)
    page.locator('[data-act="openCatalog"]').click()
    page.wait_for_selector('[data-mark="mod-0"]')
    settle(page)


def install(page, api, *, cart=False):
    if cart:
        for project in ("mod-0", "mod-1"):
            page.locator('[data-mark="' + project + '"]').click()
        page.locator("[data-cart-open]").click()
        settle(page)
        button = page.locator("[data-cart-install]")
    else:
        page.locator('[data-project="mod-0"]').click()
        settle(page)
        button = page.locator("[data-install-project]")
    if api.preview_token:
        assert button.inner_text().strip() == "Установить с предупреждением"
    assert not button.is_disabled()
    button.click()
    settle(page)
    assert len(api.installs()) == 1, "One install click sent multiple requests"
    sent = api.installs()[0]
    items = sent.get("items") or [sent]
    assert len(items) == (2 if cart else 1)
    assert all(item["version"] == "stable-1" and item["source"] == "github" and item["kind"] == "mods" for item in items)
    if api.preview_token:
        assert sent["acknowledgement"] == api.preview_token
    else:
        assert not sent.get("acknowledgement")


def assert_review(page, api, token):
    assert_open(page)
    assert page.locator(".batch-review h3").inner_text() == "Подтверждение совместимости"
    assert page.locator("[data-batch-review]").inner_text() == "Установить с предупреждением"
    assert not page.locator("[data-batch-review]").is_disabled()
    assert page.locator("[data-batch-hide]:visible").count() == 0, "The warning still has its redundant footer Close button"
    assert page.locator("#dialogClose").is_visible(), "Header dismissal must remain available"
    assert api.job["reviews"][0]["token"] == token


def reopen_completed(page):
    page.locator("[data-batch-open]").click()
    settle(page)
    assert_open(page)
    assert page.locator(".batch-item[data-status='installed'], .batch-item[data-status='already_installed']").count() > 0
    poll(page)
    poll(page)
    assert_open(page)


def staged_success(page, api, output, label, case):
    install(page, api)
    assert_open(page)
    api.require_review("staged-review-token")
    poll(page)
    assert_review(page, api, "staged-review-token")
    poll(page)
    assert len(api.installs()) == 1, "The compatibility warning was accepted without a click"
    page.screenshot(path=str(output / (label + "-review.png")))
    case["stage"] = "acknowledged-install"
    page.locator("[data-batch-review]").click()
    settle(page)
    assert len(api.installs()) == 2
    acknowledgement = api.installs()[-1]
    assert acknowledgement["acknowledgement"] == "staged-review-token"
    assert [item["project"] for item in acknowledgement["items"]] == ["mod-0"]
    for status in ("downloading", "installing"):
        api.job["items"][0]["status"] = status
        poll(page)
        assert_open(page)
    page.screenshot(path=str(output / (label + "-installing.png")))
    case["stage"] = "successful-completion"
    api.finish()
    poll(page)
    assert_closed(page)
    assert len(api.installs()) == 2, "Completion or polling duplicated the acknowledged install"
    page.screenshot(path=str(output / (label + "-auto-closed.png")))
    poll(page)
    assert_closed(page)
    case["stage"] = "manual-result-reopen"
    reopen_completed(page)
    page.screenshot(path=str(output / (label + "-reopened-result.png")))


def preview_success(page, api, output, label, case, *, cart=False, immediate=False):
    api.finish_on_accept = immediate
    install(page, api, cart=cart)
    if not immediate:
        assert_open(page)
        api.finish(already_installed=cart)
        poll(page)
    case["stage"] = "successful-completion"
    assert_closed(page)
    assert len(api.installs()) == 1
    page.screenshot(path=str(output / (label + "-auto-closed.png")))
    reopen_completed(page)


def errors_and_new_review(page, api, output, label, case):
    install(page, api, cart=True)
    api.require_review("first-review-token")
    poll(page)
    assert_review(page, api, "first-review-token")
    original_job = api.job["id"]
    api.reject_next_ack = True
    case["stage"] = "acknowledgement-request-failure"
    page.locator("[data-batch-review]").click()
    settle(page)
    assert api.job["id"] == original_job
    assert_open(page)
    assert "Не удалось начать установку" in page.locator(".batch-request-error:visible").inner_text()
    assert_review(page, api, "first-review-token")
    assert len(api.installs()) == 2
    page.screenshot(path=str(output / (label + "-request-error.png")))
    page.locator("[data-batch-review]").click()
    settle(page)
    assert len(api.installs()) == 3 and api.installs()[-1]["acknowledgement"] == "first-review-token"
    assert_open(page)
    case["stage"] = "new-warning-after-acknowledgement"
    api.require_review("changed-dependency-token")
    poll(page)
    assert_review(page, api, "changed-dependency-token")
    poll(page)
    assert len(api.installs()) == 3, "A new dependency warning was accepted automatically"
    page.locator("[data-batch-review]").click()
    settle(page)
    assert len(api.installs()) == 4 and api.installs()[-1]["acknowledgement"] == "changed-dependency-token"
    case["stage"] = "partial-installation-failure"
    api.finish(failed=True)
    poll(page)
    assert_open(page)
    assert page.locator(".batch-item[data-status='installed']").count() == 1
    assert page.locator(".batch-item[data-status='error']").count() == 1
    assert "Контрольная сумма" in page.locator(".batch-item-error:visible").inner_text()
    assert page.locator('[data-batch-retry="mod-1"]').is_visible()
    page.screenshot(path=str(output / (label + "-partial-error.png")))
    case["stage"] = "ordinary-retry-retains-result"
    page.locator('[data-batch-retry="mod-1"]').click()
    settle(page)
    assert len(api.installs()) == 5 and not api.installs()[-1].get("acknowledgement")
    assert [item["project"] for item in api.installs()[-1]["items"]] == ["mod-1"]
    api.finish()
    poll(page)
    assert_open(page)
    poll(page)
    assert_open(page)


def unrelated_dialog(page, api, output, label, case):
    install(page, api)
    assert_open(page)
    page.locator("[data-batch-hide]").click()
    settle(page)
    assert not page.locator("#dialog").evaluate("el => el.open")
    page.locator(".notification-bell").click()
    settle(page)
    assert page.locator("#dialogTitle").inner_text() == "История уведомлений"
    page.evaluate("window.__warningUnrelatedPanel = document.querySelector('.notification-panel')")
    case["stage"] = "background-completion"
    api.finish()
    poll(page)
    assert page.locator("#dialog").evaluate("el => el.open"), "Background installation closed another dialog"
    assert page.locator("#dialogTitle").inner_text() == "История уведомлений"
    assert page.evaluate("window.__warningUnrelatedPanel.isConnected && document.querySelector('.notification-panel') === window.__warningUnrelatedPanel")
    geometry(page, dialog=True)
    page.screenshot(path=str(output / (label + "-unrelated-dialog.png")))
    page.locator("#dialogClose").click()
    poll(page)
    assert_closed(page)
    reopen_completed(page)


def main():
    from playwright.sync_api import sync_playwright
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("artifacts/ui-warning-install"))
    parser.add_argument("--browser", default=next((shutil.which(name) for name in ("google-chrome", "chromium", "chromium-browser") if shutil.which(name)), None))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    report = {"coverage": "Real production browser UI and deterministic API: explicit warning acceptance, completion, error and modal ownership; no real mod downloads", "cases": []}
    scenarios = (
        ("staged-warning", "", staged_success),
        ("single-preview-warning", "single-preview-token", preview_success),
        ("cart-preview-warning", "cart-preview-token", lambda *args: preview_success(*args, cart=True)),
        ("immediate-warning-completion", "immediate-preview-token", lambda *args: preview_success(*args, immediate=True)),
        ("errors-and-new-warning", "", errors_and_new_review),
        ("unrelated-dialog", "background-preview-token", unrelated_dialog),
    )
    with sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=args.browser, headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
        report["browser"] = browser.version
        try:
            for width, height in VIEWPORTS:
                for name, token, scenario in scenarios:
                    label = f"{width}x{height}-{name}"
                    case = {"scenario": name, "viewport": [width, height], "result": "FAIL", "stage": "startup", "javascriptErrors": []}
                    report["cases"].append(case)
                    api = WarningAPI()
                    api.preview_token = token
                    context = browser.new_context(viewport={"width": width, "height": height}, reduced_motion="reduce")
                    page = context.new_page()
                    page.set_default_timeout(10000)
                    page.on("pageerror", lambda error: case["javascriptErrors"].append(str(error)))
                    try:
                        start_ui(page, api)
                        scenario(page, api, args.output, label, case)
                        assert not api.errors, api.errors
                        assert not case["javascriptErrors"], case["javascriptErrors"]
                        case["installRequests"] = api.installs()
                        case["stage"] = "complete"
                        case["result"] = "PASS"
                        print(f"PASS: warning installation / {name} at {width}x{height}", flush=True)
                    except Exception as error:
                        case["error"] = type(error).__name__ + ": " + str(error)
                        case["traceback"] = traceback.format_exc()
                        case["installRequests"] = api.installs()
                        print(f"FAIL: warning installation / {name} at {width}x{height}: {error}", flush=True)
                        page.screenshot(path=str(args.output / (label + "-FAIL.png")))
                        (args.output / (label + "-FAIL.html")).write_text(page.content(), encoding="utf-8")
                    finally:
                        context.close()
        finally:
            browser.close()
            (args.output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if any(case["result"] != "PASS" for case in report["cases"]):
        raise SystemExit("Warning installation browser checks failed; see " + str(args.output / "report.json"))


if __name__ == "__main__":
    main()
