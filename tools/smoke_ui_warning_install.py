"""Production-browser checks for background add-on installation and warnings.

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

from smoke_ui_browser import FixtureAPI, ORIGIN, TOKEN, assert_background_install, geometry, settle

VIEWPORTS = ((1440, 900), (820, 700))
WARNING = "Автор не подтвердил совместимость этой зависимости с выбранным выпуском Minecraft."


class WarningAPI(FixtureAPI):
    def __init__(self):
        super().__init__()
        self.preview_token = ""
        self.reject_next_ack = False
        self.reject_next_install = False
        self.hold_next_install = False
        self.pending_install = None
        self.finish_on_accept = False
        self.review_on_accept = ""
        self.completion_request_index = None
        self.profile["name"] = "Сборка для проверки предупреждения"

    def action(self, data):
        result = super().action(data)
        if data["action"] == "installModrinth":
            if self.finish_on_accept:
                self.finish_on_accept = False
                self.finish()
            elif self.review_on_accept:
                token, self.review_on_accept = self.review_on_accept, ""
                self.require_review(token)
        return result

    def route(self, route):
        request = route.request
        url = urlsplit(request.url)
        if url.path == "/api/action":
            data = request.post_data_json
            install = data.get("action") == "installModrinth"
            rejected = self.reject_next_install or self.reject_next_ack and data.get("acknowledgement")
            if install and (rejected or self.hold_next_install):
                assert url.netloc == urlsplit(ORIGIN).netloc
                assert request.headers.get("authorization") == "Bearer " + TOKEN
                self.requests.append({"path": url.path, "query": parse_qs(url.query)})
                if rejected:
                    self.reject_next_ack = self.reject_next_install = False
                    self.actions.append(copy.deepcopy(data))
                    route.fulfill(status=503, json={"error": "Не удалось начать установку. Повтори подтверждение."})
                else:
                    self.hold_next_install = False
                    self.pending_install = (route, copy.deepcopy(data))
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

    def accept_pending_install(self):
        assert self.pending_install, "No installation request is awaiting acceptance"
        route, data = self.pending_install
        self.pending_install = None
        route.fulfill(json=self.action(data))

    def require_review(self, token):
        items = [{key: item[key] for key in ("project", "kind", "version", "source")} for item in self.job["items"]]
        review = {"request": {"id": self.profile["id"], "items": items}, "token": token, "warnings": [WARNING]}
        for item in self.job["items"]:
            item.update(status="needs_review", error="Перед установкой проверь предупреждения.", warning="")
        self.job.update(busy=False, ok=False, cancellable=False, message="Нужно подтверждение совместимости", reviews=[review], review=review)

    def finish(self, *, failed=False, already_installed=False):
        self.completion_request_index = len(self.requests)
        for number, item in enumerate(self.job["items"]):
            item.update(status="already_installed" if already_installed and number else "installed", error="", warning="")
        if failed:
            self.job["items"][-1].update(status="error", error="Контрольная сумма файла не совпадает")
        self.job.update(busy=False, ok=not failed, cancellable=False, cancelRequested=False,
                        message="Не удалось установить дополнение" if failed else "Дополнения установлены", reviews=[])
        self.job.pop("review", None)
        self.job.pop("warnings", None)
        for item in self.job["items"]:
            if item["status"] not in {"installed", "already_installed"}:
                continue
            rows = self.contents[item["kind"]]
            filename = item["project"] + ".jar"
            if not any(row["name"] == filename for row in rows):
                rows.append({"name": filename, "title": "Установленное дополнение " + item["project"],
                             "description": "Добавлено фоновой установкой", "version": item["version"], "size": 2048, "enabled": True})

    def installs(self):
        return [item for item in self.actions if item["action"] == "installModrinth"]


def poll(page):
    settle(page)
    page.evaluate("tick(true)")
    settle(page)


def assert_open(page):
    assert page.locator("#dialog").evaluate("el => el.open"), "Explicit review or manually opened installation result disappeared"
    assert page.locator(".batch-panel").is_visible(), "The installation panel is missing"
    assert page.locator("[data-batch-hide], [data-batch-cancel]").count() == 0, "Removed batch footer controls remain"
    geometry(page, dialog=True)


def assert_closed(page):
    page.wait_for_function("!document.querySelector('#dialog').open")
    assert page.locator("#downloadProgress").is_hidden(), "Completed install retained active download progress"
    assert page.locator("[data-batch-hide], [data-batch-cancel]").count() == 0


def assert_installed_rows(page, api):
    assert api.completion_request_index is not None
    assert any(entry["path"] == "/api/state" for entry in api.requests[api.completion_request_index:]), "Completion never refreshed the build state"
    for item in api.job["items"]:
        if item["status"] in {"installed", "already_installed"}:
            row = page.locator('[data-care-row="' + item["project"] + '.jar"]')
            row.wait_for(state="visible")
            assert item["version"] in row.inner_text(), "Installed mod metadata did not refresh"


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


def select_install(page, api, *, cart=False):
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
        assert WARNING in page.locator(".compatibility-report:visible").inner_text()
        assert not api.installs(), "Preview warnings were accepted before an explicit install click"
    assert not button.is_disabled()
    return button


def install(page, api, *, cart=False):
    button = select_install(page, api, cart=cart)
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
    assert page.locator("#dialogTitle").inner_text() == "Подтверждение совместимости"
    assert WARNING in page.locator(".batch-review").inner_text()
    assert page.locator("[data-batch-hide], [data-batch-cancel]").count() == 0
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
    assert_background_install(page)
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
    assert_background_install(page)
    for status in ("downloading", "installing"):
        api.job["items"][0]["status"] = status
        poll(page)
        assert_background_install(page)
    page.screenshot(path=str(output / (label + "-installing.png")))
    case["stage"] = "successful-completion"
    api.finish()
    poll(page)
    assert_closed(page)
    assert_installed_rows(page, api)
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
        assert_background_install(page)
        api.finish(already_installed=cart)
        poll(page)
    case["stage"] = "successful-completion"
    assert_closed(page)
    assert_installed_rows(page, api)
    assert len(api.installs()) == 1
    page.screenshot(path=str(output / (label + "-auto-closed.png")))
    reopen_completed(page)


def errors_and_new_review(page, api, output, label, case):
    install(page, api, cart=True)
    assert_background_install(page)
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
    assert_background_install(page)
    case["stage"] = "new-warning-after-acknowledgement"
    api.require_review("changed-dependency-token")
    poll(page)
    assert_review(page, api, "changed-dependency-token")
    poll(page)
    assert len(api.installs()) == 3, "A new dependency warning was accepted automatically"
    page.locator("[data-batch-review]").click()
    settle(page)
    assert len(api.installs()) == 4 and api.installs()[-1]["acknowledgement"] == "changed-dependency-token"
    assert_background_install(page)
    case["stage"] = "partial-installation-failure"
    api.finish(failed=True)
    poll(page)
    assert_closed(page)
    assert_installed_rows(page, api)
    assert any(item["level"] == "error" and "Не удалось установить" in item["message"] for item in api.notifications), "Background failure was not recorded in notification history"
    page.locator(".notification-bell").click()
    settle(page)
    assert "Не удалось установить" in "\n".join(page.locator(".notification-item.error").all_text_contents())
    page.screenshot(path=str(output / (label + "-failure-history.png")))
    page.locator("#dialogClose").click()
    page.locator("[data-batch-open]").click()
    settle(page)
    assert_open(page)
    assert page.locator(".batch-item[data-status='installed']").count() == 1
    assert page.locator(".batch-item[data-status='error']").count() == 1
    assert "Контрольная сумма" in page.locator(".batch-item-error:visible").inner_text()
    assert page.locator('[data-batch-retry="mod-1"]').is_visible()
    page.screenshot(path=str(output / (label + "-partial-error.png")))
    case["stage"] = "ordinary-retry-runs-in-background"
    page.locator('[data-batch-retry="mod-1"]').click()
    settle(page)
    assert len(api.installs()) == 5 and not api.installs()[-1].get("acknowledgement")
    assert [item["project"] for item in api.installs()[-1]["items"]] == ["mod-1"]
    assert_background_install(page)
    api.finish()
    poll(page)
    assert_closed(page)
    assert_installed_rows(page, api)
    poll(page)
    assert_closed(page)
    reopen_completed(page)


def unrelated_dialog(page, api, output, label, case):
    install(page, api)
    assert_background_install(page)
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
    assert_installed_rows(page, api)
    reopen_completed(page)


def first_poll_review(page, api, output, label, case):
    api.review_on_accept = "first-poll-review-token"
    install(page, api, cart=True)
    case["stage"] = "review-on-first-job-snapshot"
    assert_review(page, api, "first-poll-review-token")
    assert page.locator("#downloadProgress").is_hidden()
    poll(page)
    assert len(api.installs()) == 1, "The first terminal snapshot bypassed explicit compatibility review"
    page.screenshot(path=str(output / (label + "-review.png")))
    page.locator("[data-batch-review]").click()
    settle(page)
    assert len(api.installs()) == 2 and api.installs()[-1]["acknowledgement"] == "first-poll-review-token"
    assert_background_install(page)
    api.finish()
    poll(page)
    assert_closed(page)
    assert_installed_rows(page, api)


def assert_notification_dialog(page):
    assert page.locator("#dialog").evaluate("el => el.open"), "Background installation closed a foreign dialog"
    assert page.locator("#dialogTitle").inner_text() == "История уведомлений"
    assert page.evaluate("window.__preservedNotificationPanel.isConnected && document.querySelector('.notification-panel') === window.__preservedNotificationPanel"), "Background installation replaced a foreign dialog"
    geometry(page, dialog=True)


def deferred_review(page, api, output, label, case):
    install(page, api)
    assert_background_install(page)
    page.locator(".notification-bell").click()
    settle(page)
    page.evaluate("window.__preservedNotificationPanel = document.querySelector('.notification-panel')")
    case["stage"] = "review-deferred-by-foreign-dialog"
    api.require_review("deferred-review-token")
    poll(page)
    poll(page)
    assert_notification_dialog(page)
    assert page.locator(".batch-review:visible").count() == 0
    assert len(api.installs()) == 1
    page.screenshot(path=str(output / (label + "-deferred.png")))
    page.locator("#dialogClose").click()
    poll(page)
    assert_review(page, api, "deferred-review-token")
    case["stage"] = "dismissed-review-does-not-reopen"
    page.locator("#dialogClose").click()
    poll(page)
    poll(page)
    assert_closed(page)
    assert len(api.installs()) == 1, "Dismissing a warning accepted it"
    page.locator("[data-batch-open]").click()
    settle(page)
    assert_review(page, api, "deferred-review-token")
    page.evaluate("window.__manualReviewPanel = document.querySelector('.batch-panel')")
    poll(page)
    assert page.evaluate("document.querySelector('.batch-panel') === window.__manualReviewPanel"), "Polling replaced a manually opened review"
    page.locator("[data-batch-review]").click()
    settle(page)
    assert len(api.installs()) == 2 and api.installs()[-1]["acknowledgement"] == "deferred-review-token"
    assert_background_install(page)
    api.finish()
    poll(page)
    assert_closed(page)
    assert_installed_rows(page, api)


def deferred_native_review(page, api, output, label, case):
    install(page, api)
    assert_background_install(page)
    # A separate native dialog models the launcher's Steam compatibility
    # dialog without introducing unrelated Steam/network fixture behavior.
    page.evaluate("""() => {
      const dialog = document.createElement('dialog');
      dialog.id = 'fixtureNativeDialog';
      dialog.innerHTML = '<h2>Проверка игры по сети</h2><p>Отдельное окно настройки</p><button type="button" class="btn" data-native-dialog-close>Закрыть</button>';
      dialog.querySelector('button').addEventListener('click', () => dialog.close());
      document.body.append(dialog);
      dialog.showModal();
    }""")
    case["stage"] = "review-deferred-by-separate-native-dialog"
    api.require_review("native-dialog-review-token")
    poll(page)
    poll(page)
    assert page.locator("#fixtureNativeDialog").evaluate("el => el.open")
    assert not page.locator("#dialog").evaluate("el => el.open"), "Compatibility review stacked above a separate native dialog"
    assert page.locator(".batch-review:visible").count() == 0
    assert len(api.installs()) == 1
    page.screenshot(path=str(output / (label + "-deferred.png")))
    page.locator("[data-native-dialog-close]").click()
    poll(page)
    assert_review(page, api, "native-dialog-review-token")
    page.locator("#dialogClose").click()
    poll(page)
    poll(page)
    assert_closed(page)
    assert len(api.installs()) == 1, "Dismissed native-dialog-deferred review was accepted"
    page.locator("[data-batch-open]").click()
    settle(page)
    assert_review(page, api, "native-dialog-review-token")
    page.locator("[data-batch-review]").click()
    settle(page)
    assert len(api.installs()) == 2 and api.installs()[-1]["acknowledgement"] == "native-dialog-review-token"
    assert_background_install(page)
    api.finish()
    poll(page)
    assert_closed(page)
    assert_installed_rows(page, api)


def rejected_start(page, api, output, label, case):
    button = select_install(page, api, cart=True)
    page.evaluate("window.__rejectedCatalog = document.querySelector('.catalog')")
    api.reject_next_install = True
    case["stage"] = "rejected-start-preserves-origin"
    button.click()
    settle(page)
    assert len(api.installs()) == 1 and not api.job.get("id")
    assert page.locator("#dialog").evaluate("el => el.open")
    assert page.evaluate("window.__rejectedCatalog.isConnected && document.querySelector('.catalog') === window.__rejectedCatalog")
    assert page.locator(".catalog-cart").is_visible()
    assert not button.is_disabled(), "Rejected installation cannot be retried"
    assert page.locator("#downloadProgress").is_hidden()
    assert page.locator(".batch-panel:visible").count() == 0
    assert any("Не удалось начать установку" in item["message"] for item in api.notifications), "Rejected start has no discoverable error"
    page.screenshot(path=str(output / (label + "-rejected.png")))
    case["stage"] = "retried-start-accepted"
    button.click()
    settle(page)
    assert len(api.installs()) == 2
    assert_background_install(page)
    api.finish()
    poll(page)
    assert_closed(page)
    assert_installed_rows(page, api)


def accepted_after_dialog_change(page, api, output, label, case, *, cart=False):
    button = select_install(page, api, cart=cart)
    api.hold_next_install = True
    case["stage"] = "request-pending"
    button.click()
    page.wait_for_function("window.__pendingRequests > 0")
    assert api.pending_install is not None and not api.installs()
    assert page.locator("#dialog").evaluate("el => el.open"), "The catalog closed before the server accepted installation"
    page.locator("#dialogClose").click()
    page.locator(".notification-bell").click()
    page.wait_for_selector(".notification-history")
    page.evaluate("window.__preservedNotificationPanel = document.querySelector('.notification-panel')")
    case["stage"] = "acceptance-preserves-replacement-dialog"
    api.accept_pending_install()
    settle(page)
    assert_notification_dialog(page)
    assert len(api.installs()) == 1
    request = api.installs()[0]
    assert len(request.get("items") or [request]) == (2 if cart else 1)
    assert page.locator("#downloadProgress").is_visible()
    assert page.locator("[data-batch-hide], [data-batch-cancel]").count() == 0
    assert page.locator(".batch-panel:visible").count() == 0
    page.screenshot(path=str(output / (label + "-accepted.png")))
    api.finish()
    poll(page)
    assert_notification_dialog(page)
    assert page.locator("#downloadProgress").is_hidden()
    page.locator("#dialogClose").click()
    poll(page)
    assert_closed(page)
    assert_installed_rows(page, api)
    reopen_completed(page)


def main():
    from playwright.sync_api import sync_playwright
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("artifacts/ui-warning-install"))
    parser.add_argument("--browser", default=next((shutil.which(name) for name in ("google-chrome", "chromium", "chromium-browser") if shutil.which(name)), None))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    report = {"coverage": "Real production browser UI and deterministic API: background single/cart installs, centered bottom progress, installed-content refresh, explicit warnings, manual results/history, request failure and dialog ownership races; no real mod downloads", "cases": []}
    scenarios = (
        ("single-background", "", preview_success),
        ("cart-background", "", lambda *args: preview_success(*args, cart=True)),
        ("immediate-completion", "", lambda *args: preview_success(*args, cart=True, immediate=True)),
        ("staged-warning", "", staged_success),
        ("single-preview-warning", "single-preview-token", preview_success),
        ("cart-preview-warning", "cart-preview-token", lambda *args: preview_success(*args, cart=True)),
        ("immediate-warning-completion", "immediate-preview-token", lambda *args: preview_success(*args, immediate=True)),
        ("first-poll-warning", "", first_poll_review),
        ("errors-and-new-warning", "", errors_and_new_review),
        ("unrelated-dialog", "background-preview-token", unrelated_dialog),
        ("deferred-warning", "", deferred_review),
        ("deferred-native-warning", "", deferred_native_review),
        ("rejected-start", "", rejected_start),
        ("single-acceptance-race", "", accepted_after_dialog_change),
        ("cart-acceptance-race", "", lambda *args: accepted_after_dialog_change(*args, cart=True)),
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
