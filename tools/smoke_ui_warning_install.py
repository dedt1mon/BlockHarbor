"""Production-browser checks for background add-on installation and warnings.

The real catalog, download dock, polling and modal lifecycle use deterministic API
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

from smoke_ui_browser import (
    FixtureAPI, ORIGIN, TOKEN, assert_background_install, assert_catalog_progress,
    assert_no_batch_results, geometry, settle, wait_for_ui,
)

VIEWPORTS = ((1440, 900), (820, 700))
WARNING = "Автор не подтвердил совместимость этой зависимости с выбранным выпуском Minecraft."


def installed_filename(item):
    return item["project"] + (".jar" if item["kind"] == "mods" else ".zip")


class WarningAPI(FixtureAPI):
    def __init__(self):
        super().__init__()
        self.post_install_warning = False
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
            rejected = self.reject_next_install
            if install and (rejected or self.hold_next_install):
                assert url.netloc == urlsplit(ORIGIN).netloc
                assert request.headers.get("authorization") == "Bearer " + TOKEN
                self.requests.append({"path": url.path, "query": parse_qs(url.query)})
                if rejected:
                    self.reject_next_install = False
                    self.actions.append(copy.deepcopy(data))
                    route.fulfill(status=503, json={"error": "Не удалось начать установку. Повтори подтверждение."})
                else:
                    self.hold_next_install = False
                    self.pending_install = (route, copy.deepcopy(data))
                return
        return super().route(route)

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
        if self.post_install_warning:
            self.job["warnings"] = ["Не удалось сохранить сведения о выпуске"]
            self.job["message"] += " Дополнительные сведения сохранены не полностью."
        else:
            self.job.pop("warnings", None)
        for item in self.job["items"]:
            if item["status"] not in {"installed", "already_installed"}:
                continue
            rows = self.contents[item["kind"]]
            filename = installed_filename(item)
            if not any(row["name"] == filename for row in rows):
                rows.append({"name": filename, "title": "Установленное дополнение " + item["project"],
                             "description": "Добавлено фоновой установкой", "version": item["version"], "size": 2048, "enabled": True})

    def installs(self):
        return [item for item in self.actions if item["action"] == "installModrinth"]


def poll(page):
    settle(page)
    page.evaluate("tick(true)")
    settle(page)


def assert_closed(page):
    wait_for_ui(page, "!document.querySelector('#dialog').open")
    assert page.locator("#downloadProgress").is_hidden(), "Completed install retained active download progress"
    assert_no_batch_results(page)


def assert_installed_rows(page, api):
    assert api.completion_request_index is not None
    assert any(entry["path"] == "/api/state" for entry in api.requests[api.completion_request_index:]), "Completion never refreshed the build state"
    for item in api.job["items"]:
        if item["status"] in {"installed", "already_installed"}:
            row = page.locator('[data-care-row="' + installed_filename(item) + '"]')
            row.wait_for(state="visible")
            assert item["version"] in row.inner_text(), "Installed add-on metadata did not refresh"


def start_ui(page, api):
    page.route("**/*", api.route)
    page.add_init_script("""window.__pendingRequests=0;const originalFetch=window.fetch;
      window.fetch=async(...args)=>{window.__pendingRequests++;try{return await originalFetch(...args);}finally{window.__pendingRequests--;}};""")
    page.goto(ORIGIN + "/#" + TOKEN)
    wait_for_ui(page, "typeof state !== 'undefined' && state && window.BatchUI")
    settle(page)
    page.locator('aside [data-view="builds"]').click()
    settle(page)
    page.locator('[data-build-settings="profile-a"]').click()
    settle(page)
    page.locator('[data-act="openCatalog"]').click()
    page.wait_for_selector('[data-mark="mod-0"]')
    settle(page)


def select_install(page, api, *, cart=False):
    assert_no_batch_results(page)
    assert page.locator(".catalog-cart, .catalog-cart-footer, [data-cart-open]").count() == 0
    batch = page.locator("#dialogHeaderActions [data-install-selection]")
    assert page.locator("[data-install-selection]").count() == 0
    if cart:
        button = batch
        for count, project in enumerate(("mod-0", "mod-1"), start=1):
            page.locator('[data-mark="' + project + '"]').click()
            assert page.locator("[data-install-selection]").count() == 1
            assert button.is_visible() and button.inner_text().strip() == f"Установить выбранное ({count})"
            assert page.locator("#dialogClose").is_visible()
            assert button.evaluate("""el => {
                const rect = el.getBoundingClientRect();
                const close = document.querySelector('#dialogClose').getBoundingClientRect();
                return rect.right <= close.left && rect.top < close.bottom && rect.bottom > close.top;
            }"""), "The selected-items action must fit directly beside the close control"
        assert page.locator(".catalog-browse").is_visible()
    else:
        button = page.locator('[data-install-project="mod-0"]')
        assert button.inner_text().strip() == "Установить"
    assert WARNING not in page.locator(".catalog").inner_text()
    assert not api.installs(), "Installation started before an explicit click"
    assert not button.is_disabled()
    return button


def install(page, api, *, cart=False, category="mods"):
    button = select_install(page, api, cart=cart)
    button.click()
    settle(page)
    assert len(api.installs()) == 1, "One install click sent multiple requests"
    sent = api.installs()[0]
    items = sent.get("items") or [sent]
    assert len(items) == (2 if cart else 1)
    assert all(item["version"] is None and item["source"] == "github" and item["kind"] == category for item in items)
    assert not sent.get("acknowledgement"), "Desktop install must not simulate acknowledgement"


def legacy_review(page, api, output, label, case, *, immediate=False):
    # Current desktop jobs are advisory. Even a stale explicit review from
    # an older backend must not revive the results view or resubmit items.
    if immediate:
        api.review_on_accept = "legacy-token"
    install(page, api, cart=True)
    if not immediate:
        assert_background_install(page)
        api.require_review("legacy-token")
    case["stage"] = "no-stale-results-or-implicit-acceptance"
    poll(page)
    poll(page)
    assert_closed(page)
    assert len(api.installs()) == 1 and not api.installs()[0].get("acknowledgement")


def background_success(page, api, output, label, case, *, cart=False, immediate=False):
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
    if api.post_install_warning:
        notices = [item for item in api.notifications if "Дополнительные сведения" in item["message"]]
        assert len(notices) == 1, "Post-installation warning must remain in the notification history"
    page.screenshot(path=str(output / (label + "-auto-closed.png")))
    poll(page)
    assert_closed(page)


def partial_error(page, api, output, label, case):
    install(page, api, cart=True)
    assert_background_install(page)
    assert_catalog_progress(page, 0, 2)
    api.job["items"][0]["status"] = "installed"
    api.job["items"][1]["status"] = "downloading"
    poll(page)
    assert_catalog_progress(page, 1, 2)
    case["stage"] = "partial-installation-failure"
    api.finish(failed=True)
    poll(page)
    poll(page)
    assert_closed(page)
    assert_installed_rows(page, api)
    assert page.locator('[data-care-row="mod-1.jar"]').count() == 0
    assert len(api.installs()) == 1
    errors = [item for item in api.notifications if item["level"] == "error" and "Контрольная сумма" in item["message"]]
    assert len(errors) == 1, "The failed file must be reported once in the notification history"
    page.locator(".notification-bell").click()
    settle(page)
    assert "Контрольная сумма" in "\n".join(page.locator(".notification-item.error").all_text_contents())
    page.screenshot(path=str(output / (label + "-failure-history.png")))
    page.locator("#dialogClose").click()
    poll(page)
    assert_closed(page)


def switch_category(page, api, output, label, case, category):
    select_install(page, api, cart=True)
    page.locator("#dialogClose").click()
    page.locator(f'.tabs [data-kind="{category}"]').click()
    settle(page)
    page.locator('[data-act="openCatalog"]').click()
    page.wait_for_selector('[data-mark="mod-0"]')
    settle(page)
    case["stage"] = "isolated-addon-category"
    assert page.locator('[data-mark][aria-pressed="true"]').count() == 0
    install(page, api, cart=True, category=category)
    assert_background_install(page)
    assert_catalog_progress(page, 0, 2)
    api.finish()
    poll(page)
    assert_closed(page)
    assert_installed_rows(page, api)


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
    poll(page)
    assert_closed(page)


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
    assert_closed(page)
    assert len(api.installs()) == 1, "A delayed warning was accepted without a request"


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
    assert_closed(page)
    assert len(api.installs()) == 1, "A deferred warning was accepted without a request"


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
    assert page.locator(".catalog-browse").is_visible()
    assert page.locator('[data-mark][aria-pressed="true"]').count() == 2
    assert button.is_visible() and button.inner_text() == "Установить выбранное (2)"
    assert not button.is_disabled(), "Rejected installation cannot be retried"
    assert page.locator("#downloadProgress").is_hidden()
    assert_no_batch_results(page)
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
    wait_for_ui(page, "window.__pendingRequests > 0")
    assert api.pending_install is not None and not api.installs()
    assert button.is_disabled(), "The pending action must reject duplicate submissions"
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
    assert_no_batch_results(page)
    page.screenshot(path=str(output / (label + "-accepted.png")))
    api.finish()
    poll(page)
    assert_notification_dialog(page)
    assert page.locator("#downloadProgress").is_hidden()
    page.locator("#dialogClose").click()
    poll(page)
    assert_closed(page)
    assert_installed_rows(page, api)
    poll(page)
    assert_closed(page)


def main():
    from playwright.sync_api import sync_playwright
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("artifacts/ui-warning-install"))
    parser.add_argument("--browser", default=next((shutil.which(name) for name in ("google-chrome", "chromium", "chromium-browser") if shutil.which(name)), None))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    report = {"coverage": "Catalog selection, background progress, installed content, notifications, stale reviews and dialog ownership with a deterministic API", "cases": []}
    scenarios = (
        ("single-background", False, background_success),
        ("cart-background", False, lambda *args: background_success(*args, cart=True)),
        ("immediate-completion", False, lambda *args: background_success(*args, cart=True, immediate=True)),
        ("shader-selection", False, lambda *args: switch_category(*args, "shaderpacks")),
        ("resource-selection", False, lambda *args: switch_category(*args, "resourcepacks")),
        ("staged-warning", False, legacy_review),
        ("single-completion-warning", True, background_success),
        ("cart-completion-warning", True, lambda *args: background_success(*args, cart=True)),
        ("immediate-warning-completion", True, lambda *args: background_success(*args, immediate=True)),
        ("first-poll-warning", False, lambda *args: legacy_review(*args, immediate=True)),
        ("partial-error", False, partial_error),
        ("unrelated-dialog", True, unrelated_dialog),
        ("deferred-warning", False, deferred_review),
        ("deferred-native-warning", False, deferred_native_review),
        ("rejected-start", False, rejected_start),
        ("single-acceptance-race", False, accepted_after_dialog_change),
        ("cart-acceptance-race", False, lambda *args: accepted_after_dialog_change(*args, cart=True)),
    )
    with sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=args.browser, headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
        report["browser"] = browser.version
        try:
            for width, height in VIEWPORTS:
                for name, warning, scenario in scenarios:
                    label = f"{width}x{height}-{name}"
                    case = {"scenario": name, "viewport": [width, height], "result": "FAIL", "stage": "startup", "javascriptErrors": []}
                    report["cases"].append(case)
                    api = WarningAPI()
                    api.post_install_warning = warning
                    context = browser.new_context(viewport={"width": width, "height": height}, reduced_motion="reduce")
                    page = context.new_page()
                    page.set_default_timeout(10000)
                    page.on("pageerror", lambda error: case["javascriptErrors"].append(str(error)))
                    try:
                        start_ui(page, api)
                        scenario(page, api, args.output, label, case)
                        assert not any(row["path"] == "/api/catalog/check" for row in api.requests)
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
