"""Check the Development launch-capture UI in Chromium with local API fixtures.

Production HTML, scripts, styles and CSP remain enabled. The small viewport
emulates usable CSS space at 200% scaling; this is not native Windows DPI,
Minecraft launch, Steam transport or two-PC multiplayer acceptance.
"""

from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
import shutil
import sys
import traceback
from urllib.parse import urlsplit

from smoke_ui_browser import FixtureAPI, ORIGIN, TOKEN, geometry, settle, wait_for_ui


PROFILE_IDS = ("d" * 32, "e" * 32)
RUN_IDS = ("a" * 32, "b" * 32, "c" * 32)
SNAPSHOT_IDS = ("1" * 64, "2" * 64)
ENDED = "Этот игровой запуск уже завершён или недоступен."


def captured(index, **changes):
    return {"runId": RUN_IDS[index], "profile": PROFILE_IDS[index % 2], "slot": index,
            "capture": "captured-before-start", "reason": None, "snapshotId": SNAPSHOT_IDS[index % 2],
            "runtime": {"minecraft": "1.20.1", "loader": "fabric", "loaderVersion": "0.16.10",
                        "installedId": "fabric-loader-0.16.10-1.20.1"},
            "fileCount": 18 + index, "byteCount": 123456, "compatibility": "unconfirmed", "shareable": False,
            **changes}


class RunSnapshotFixture(FixtureAPI):
    def __init__(self):
        super().__init__()
        self.profile.update(id=PROFILE_IDS[0], name="Сборка Аврора")
        self.racing_notification = False
        self.notifications = []
        self.development = True
        self.state_reads = 0
        self.composition = "exact"
        self.ended = False
        self.expected_errors = []
        self.runs = [captured(0), captured(1), captured(2, capture="unavailable", reason="unsupported-launch-mode",
                                                     snapshotId=None, runtime=None, fileCount=None, byteCount=None)]

    def state(self):
        self.state_reads += 1
        value = super().state()
        value["profiles"] = [copy.deepcopy(self.profile), {**self.profile, "id": PROFILE_IDS[1],
                              "name": "Аврора — отдельная сборка для проверки"}]
        value.update(buildProfile="development" if self.development else "stable",
                     runSnapshots={"phase": "M1a", "compatibility": "unconfirmed", "shareable": False,
                                   "runs": copy.deepcopy(self.runs)})
        return value

    def action(self, data):
        if data["action"] != "compareRunSnapshots":
            return super().action(data)
        self.actions.append(copy.deepcopy(data))
        assert set(data) == {"action", "requiredRunId", "candidateRunId"}
        assert data["requiredRunId"] == RUN_IDS[0] and data["candidateRunId"] == RUN_IDS[1]
        result = {"requiredSnapshotId": SNAPSHOT_IDS[0], "candidateSnapshotId": SNAPSHOT_IDS[1],
                  "compositionMatch": self.composition, "compatibility": "unconfirmed", "shareable": False,
                  "missing": [], "extra": [], "changed": [], "runtimeDifferences": [], "reasons": []}
        if self.composition == "different":
            result.update(missing=[{"path": "mods/private-do-not-display-a.jar"}, {"path": "mods/private-do-not-display-b.jar"}],
                          extra=[{"path": "mods/private-do-not-display-c.jar"}], changed=[{"path": "config/private-do-not-display.cfg"}],
                          runtimeDifferences=[{"field": "loaderVersion", "required": "0.16.10", "candidate": "0.16.11"}],
                          reasons=["files-missing", "files-extra", "files-changed", "runtime-loaderVersion-different"])
        elif self.composition == "unknown":
            result["reasons"] = ["candidate:coverage:nested-mod-inputs"]
        return result

    def route(self, route):
        request = route.request
        if self.ended and urlsplit(request.url).path == "/api/action" and request.method == "POST":
            data = request.post_data_json
            if data.get("action") == "compareRunSnapshots":
                assert request.headers.get("authorization") == "Bearer " + TOKEN
                assert set(data) == {"action", "requiredRunId", "candidateRunId"}
                self.actions.append(copy.deepcopy(data))
                self.expected_errors.append(ENDED)
                route.fulfill(status=400, json={"error": ENDED})
                return
        super().route(route)


def inspect_controls(page):
    """Measure the actual fields and scrollable surfaces, without injecting CSS."""
    measurement = page.evaluate("""() => {
      const form = document.querySelector('#runSnapshotCompareForm');
      return {
        selectColumns: getComputedStyle(form.querySelector('.run-snapshot-selects')).gridTemplateColumns,
        fields: [...form.querySelectorAll('select')].map(field => {
          const rect = field.getBoundingClientRect(), style = getComputedStyle(field);
          return {height: rect.height, width: rect.width, border: style.borderTopWidth,
                  radius: style.borderRadius, background: style.backgroundColor, color: style.color};
        }),
        submitHeight: form.querySelector('[type=submit]').getBoundingClientRect().height,
        injectedElements: document.querySelectorAll('.run-snapshots img, .run-snapshots script, #runSnapshotCompareForm img, #runSnapshotCompareForm script').length
      };
    }""")
    assert measurement["injectedElements"] == 0, measurement
    assert all(field["height"] >= 40 and field["width"] > 100 and field["border"] == "1px"
               and field["background"] != field["color"] for field in measurement["fields"]), measurement
    assert measurement["submitHeight"] >= 40, measurement
    return measurement


def run_case(browser, output, width, height, scale):
    label = f"{width}x{height}-{int(scale * 100)}pct"
    context = browser.new_context(viewport={"width": width, "height": height}, device_scale_factor=scale,
                                  color_scheme="dark", reduced_motion="reduce")
    page = context.new_page()
    page.set_default_timeout(10000)
    api = RunSnapshotFixture()
    errors, csp_errors, checks, screenshots = [], [], [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: csp_errors.append(message.text)
            if message.type == "error" and "Content Security Policy" in message.text else None)
    page.route("**/*", api.route)
    page.add_init_script("""window.__pendingRequests = 0; const originalFetch = window.fetch;
      window.fetch = async (...args) => { window.__pendingRequests++; try { return await originalFetch(...args); }
      finally { window.__pendingRequests--; } };""")

    def screenshot(phase):
        target = output / (label + "-" + phase + ".png")
        page.screenshot(path=str(target))
        screenshots.append(target.name)

    def check(phase, *, dialog=False):
        settle(page)
        geometry(page, dialog)
        assert not errors, errors
        assert not csp_errors, csp_errors
        assert not api.errors, api.errors
        checks.append(phase)

    try:
        page.goto(ORIGIN + "/#" + TOKEN)
        wait_for_ui(page, "typeof state !== 'undefined' && state && window.ExperienceUI")
        settle(page)
        page.locator('aside [data-view="friends"]').click()
        wait_for_ui(page, "document.querySelectorAll('.run-snapshot-card').length === 3")
        page.locator('.run-snapshots').scroll_into_view_if_needed()
        check("development-panel")
        assert page.locator('.run-snapshot-badge').inner_text() == "Development"
        assert page.locator('.run-snapshots').inner_text().count("Зафиксировано перед запуском") == 2
        assert "Снимок недоступен" in page.locator('.run-snapshots').inner_text()
        assert page.locator('.run-snapshots').evaluate("node => Boolean(node.nextElementSibling?.classList.contains('friends-panels'))")
        screenshot("panel")

        # A real state refresh must update content, while user text remains text.
        previous_reads = api.state_reads
        api.profile["name"] = 'Аврора <img src=x onerror="alert(1)">'
        api.runs[0]["fileCount"] = 27
        page.locator('[data-act="refreshRunSnapshots"]').click()
        wait_for_ui(page, "document.querySelector('.run-snapshot-card').innerText.includes('27')")
        assert api.state_reads > previous_reads
        assert '<img src=x onerror="alert(1)">' in page.locator('.run-snapshot-card').first.inner_text()
        assert page.locator('.run-snapshots img, .run-snapshots script').count() == 0
        check("refresh-and-escaping")
        api.profile["name"] = "Сборка Аврора"
        page.locator('[data-act="refreshRunSnapshots"]').click()
        settle(page)

        page.locator('[data-act="compareRunSnapshotsUI"]').click()
        wait_for_ui(page, "document.querySelector('#runSnapshotCompareForm') && document.querySelector('#dialog').open")
        page.locator('#runSnapshotCompareForm [name="requiredRunId"]').select_option(RUN_IDS[0])
        page.locator('#runSnapshotCompareForm [name="candidateRunId"]').select_option(RUN_IDS[1])
        measured = inspect_controls(page)
        check("comparison-controls", dialog=True)

        for composition in ("exact", "different", "unknown"):
            api.composition = composition
            page.locator('#runSnapshotCompareForm [type="submit"]').click()
            wait_for_ui(page, "value => document.querySelector('.run-snapshot-result')?.dataset.composition === value", arg=composition)
            page.locator('.run-snapshot-result').scroll_into_view_if_needed()
            check(composition, dialog=True)
            rendered = page.locator('.run-snapshot-result').inner_text()
            assert "не подтверждает совместимость" in rendered
            assert "private-do-not-display" not in rendered
            assert "nested-mod-inputs" not in rendered
            if composition == "different":
                assert page.locator('.run-snapshot-counts dd').all_inner_texts() == ["2", "1", "1"]
                assert "0.16.10 → 0.16.11" in rendered
            if composition == "unknown":
                assert "Сравнение неполное" in rendered
            screenshot(composition)

        api.ended = True
        page.locator('#runSnapshotCompareForm [type="submit"]').click()
        wait_for_ui(page, "message => document.querySelector('[data-run-snapshot-result]').textContent === message", arg=ENDED)
        page.locator('[data-run-snapshot-result]').scroll_into_view_if_needed()
        assert page.locator('[data-run-snapshot-result] .run-snapshot-result').count() == 0
        assert page.locator('#runSnapshotCompareForm [type="submit"]').is_enabled()
        check("ended-run-message", dialog=True)
        screenshot("ended-run")
        page.locator('#dialogClose').click()

        api.runs = [api.runs[0]]
        page.locator('[data-act="refreshRunSnapshots"]').click()
        wait_for_ui(page, "document.querySelectorAll('.run-snapshot-card').length === 1")
        assert page.locator('[data-act="compareRunSnapshotsUI"]').is_disabled()
        check("ended-run-refresh")

        # Even a stale diagnostic object must not expose the panel in stable.
        api.development = False
        page.locator('[data-act="refreshRunSnapshots"]').click()
        wait_for_ui(page, "state.buildProfile === 'stable' && state.runSnapshots.phase === 'M1a' && !document.querySelector('.run-snapshots')")
        assert page.locator('.friends-panels').count() == 1
        check("stable-hidden")
        screenshot("stable-hidden")
        return {"case": label, "result": "PASS", "viewport": {"width": width, "height": height},
                "deviceScaleFactor": scale, "checks": checks, "controls": measured, "screenshots": screenshots,
                "compareRequests": [row for row in api.actions if row.get("action") == "compareRunSnapshots"],
                "expectedErrors": api.expected_errors}
    except Exception as error:
        failure = {"case": label, "result": "FAIL", "error": str(error), "traceback": traceback.format_exc(),
                   "checks": checks, "screenshots": screenshots, "apiErrors": api.errors,
                   "javascriptErrors": errors, "cspErrors": csp_errors}
        try:
            screenshot("FAIL")
        except Exception as screenshot_error:
            failure["screenshotError"] = str(screenshot_error)
        return failure
    finally:
        context.close()


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("artifacts/run-snapshots-ui"))
    parser.add_argument("--browser", default=next((shutil.which(name) for name in
                        ("chromium", "google-chrome", "chromium-browser") if shutil.which(name)), None))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    report = {"coverage": "Production Development UI and CSP with local deterministic API fixtures; "
              "CSS/DPR emulation only, no native DPI, Minecraft launch, Steam transport or two-PC acceptance.",
              "platform": sys.platform, "cases": [], "browserExecutable": args.browser}
    phase = "browser-startup"
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as driver:
            browser = driver.chromium.launch(executable_path=args.browser, headless=True,
                                             args=["--no-sandbox", "--disable-dev-shm-usage"])
            report["browser"] = browser.version
            phase = "browser-session"
            try:
                for width, height, scale in ((1280, 720, 1), (640, 360, 2)):
                    case = run_case(browser, args.output, width, height, scale)
                    report["cases"].append(case)
                    print(case["result"] + ": " + case["case"] + (" — " + case["error"] if case["result"] == "FAIL" else ""), flush=True)
            finally:
                browser.close()
    except Exception as error:
        report["failure"] = {"phase": phase, "error": str(error), "traceback": traceback.format_exc()}
        print("FAIL: " + phase + " — " + str(error).splitlines()[0], flush=True)
    report["result"] = "PASS" if len(report["cases"]) == 2 and "failure" not in report and all(
        case["result"] == "PASS" for case in report["cases"]) else "FAIL"
    (args.output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    raise SystemExit(0 if report["result"] == "PASS" else 1)


if __name__ == "__main__":
    main()
