"""Production M5 UI/CSP with a finite controlled local API.

Revision, membership and game acknowledgements are explicit test inputs. This
checks actual browser behavior and CSS/DPR emulation, never Steam, GameMain,
rendered Minecraft pixels, native Windows DPI or two-PC acceptance.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
from pathlib import Path
import shutil
import sys
import traceback
from urllib.parse import urlsplit

from PIL import Image

from smoke_ui_browser import open_archived_panel, FixtureAPI, ORIGIN, TOKEN, ROOT, geometry, settle, skins, wait_for_ui


def identifier(number):
    return f"{number:032x}"


PROFILE, RUN, RUN2, SESSION, SESSION2, SKIN, SKIN2, RUN3, SESSION3 = map(identifier, range(1, 10))
MAIN, DIGEST, OTHER, REVISION = (character * 64 for character in "abcd")
LOCALES = ("ru", "en", "de", "es", "fr", "pt-BR", "pl", "zh-CN", "ja", "ar")
APPEARANCE_ACTIONS = ("roomAppearanceRefresh", "roomAppearanceSelect", "roomAppearanceSelect",
                      "roomAppearanceSharing", "roomAppearanceMakeMain", "roomAppearanceSelect")


def session(**changes):
    return {"runId": RUN, "profileId": PROFILE, "slot": 0, "appearanceSessionId": SESSION,
            "revision": 1, "appliedRevision": 1, "source": "main-at-start", "skinId": "main",
            "digest": MAIN, "model": "classic", "sharing": "local", "phase": "ready-local", "reason": "ready",
            "roomJoined": False, "canSelect": True, "canMakeMain": True, **changes}


def action_evidence(actions, *, complete=False):
    """Keep the complete action history; unrelated writes are test failures."""
    assert len(actions) <= len(APPEARANCE_ACTIONS), actions
    for index, row in enumerate(actions):
        assert type(row) is dict and row.get("action") == APPEARANCE_ACTIONS[index], row
    if complete:
        assert len(actions) == len(APPEARANCE_ACTIONS), actions
    return {"actions": copy.deepcopy(actions), "rawActions": copy.deepcopy(actions)}


class AppearanceFixture(FixtureAPI):
    def __init__(self):
        super().__init__()
        self.racing_notification = False
        self.notifications = []
        self.language = "ru"
        self.skin_sharing_enabled = False
        self.player_values.update(skin=True)
        self.skin_png = skins._encode_png(Image.new("RGBA", (64, 64), (90, 140, 180, 255)))
        self.profile.update(id=PROFILE, name="Одна сборка — независимые игровые окна", version="1.21.1", loader="neoforge")
        self.appearance = {"format": "BlockHarborRoomAppearance/1", "capability": {"supported": True, "reason": "ready",
            "recipe": "minecraft-1.21.1-neoforge-21.1.267", "adapter": "e4steam-0.3.8", "liveGameAcceptance": "NOT_RUN"},
            "main": {"revision": REVISION, "digest": MAIN, "model": "classic", "publicSharingEnabled": False},
            "sessions": [session(), session(runId=RUN2, appearanceSessionId=SESSION2, slot=1)],
            "wardrobe": [{"id": SKIN, "name": "Harbor blue", "digest": DIGEST, "model": "slim"},
                         {"id": SKIN2, "name": "Forest green", "digest": OTHER, "model": "classic"}]}
        self.defer_action = None
        self.deferred = []

    def sync(self):
        self.job["roomAppearance"] = copy.deepcopy(self.appearance)
        running = [row for row in (self.appearance or {}).get("sessions", []) if row["phase"] != "ended"]
        self.job.update(gameRunning=bool(running), runningProfiles=[PROFILE] if running else [], runningCounts={PROFILE: len(running)})

    def state(self):
        self.sync()
        value = super().state()
        value.update(buildProfile="development", appVersion="M5 controlled UI", language=self.language,
                     profiles=[copy.deepcopy(self.profile)], active=PROFILE, contents={"mods": [], "resourcepacks": [], "shaderpacks": []},
                     roomAppearance=copy.deepcopy(self.appearance), gameRunning=self.job["gameRunning"],
                     runningProfiles=copy.deepcopy(self.job["runningProfiles"]), runningCounts=copy.deepcopy(self.job["runningCounts"]))
        return value

    def feature(self, action):
        value = super().feature(action)
        if action == "experienceState":
            value["wardrobe"] = copy.deepcopy((self.appearance or {}).get("wardrobe", []))
        return value

    def route(self, route):
        self.sync()
        request = route.request
        if urlsplit(request.url).path == "/api/action" and request.post_data_json.get("action") == self.defer_action:
            assert request.headers.get("authorization") == "Bearer " + TOKEN
            self.defer_action = None
            self.deferred.append((route, self.action(request.post_data_json)))
            return
        super().route(route)

    def release(self):
        assert len(self.deferred) == 1
        route, result = self.deferred.pop()
        route.fulfill(json=result)

    def action(self, data):
        action = data["action"]
        if not action.startswith("roomAppearance"):
            return super().action(data)
        before = copy.deepcopy(self.appearance)
        if action == "roomAppearanceRefresh":
            assert set(data) == {"action"}
        else:
            base = {"action", "runId", "appearanceSessionId", "expectedRevision"}
            extra = {"roomAppearanceSelect": {"skinId", "expectedMainRevision"},
                     "roomAppearanceSharing": {"sharing"}, "roomAppearanceMakeMain": {"expectedMainRevision"}}
            assert action in extra and set(data) == base | extra[action], data
            row = next(row for row in self.appearance["sessions"] if row["runId"] == data["runId"] and
                       row["appearanceSessionId"] == data["appearanceSessionId"] and row["revision"] == data["expectedRevision"])
            assert row["phase"] not in {"ended", "unavailable"}
            if action == "roomAppearanceSelect":
                assert row["canSelect"]
                if data["skinId"] == "main":
                    assert data["expectedMainRevision"] == self.appearance["main"]["revision"]
                    selected = self.appearance["main"]
                else:
                    selected = next(skin for skin in self.appearance["wardrobe"] if skin["id"] == data["skinId"])
                row.update(revision=row["revision"] + 1, source="launcher", skinId=selected.get("id"),
                           digest=selected["digest"], model=selected["model"])
            elif action == "roomAppearanceSharing":
                assert data["sharing"] in {"local", "room"}
                row.update(sharing=data["sharing"], revision=row["revision"] + 1,
                           phase="waiting-membership" if data["sharing"] == "room" else "ready-local",
                           reason="permission-required" if data["sharing"] == "room" else "ready")
            else:
                assert row["canMakeMain"] and data["expectedMainRevision"] == self.appearance["main"]["revision"]
                self.appearance["main"].update(revision=hashlib.sha256((row["digest"] + row["model"]).encode()).hexdigest(),
                                                digest=row["digest"], model=row["model"])
                self.player_values.update(skin=row["digest"] is not None, model=row["model"])
        assert self.appearance["main"]["publicSharingEnabled"] == before["main"]["publicSharingEnabled"]
        self.actions.append(copy.deepcopy(data))
        self.sync()
        return {"ok": True, "roomAppearance": copy.deepcopy(self.appearance)}

    def game_event(self, run_id, *, digest=None, model="classic", membership=False):
        row = next(row for row in self.appearance["sessions"] if row["runId"] == run_id)
        if digest is not None:
            row.update(revision=row["revision"] + 1, source="game", digest=digest, model=model, skinId=None)
        row["appliedRevision"] = row["revision"]
        if membership:
            row.update(roomJoined=True, phase="room-active", reason="ready")
        self.sync()


def run_case(browser, output, width, height, dpr):
    label = f"{width}x{height}-{int(dpr * 100)}pct"
    context = browser.new_context(viewport={"width": width, "height": height}, device_scale_factor=dpr,
                                  reduced_motion="reduce", color_scheme="dark")
    page = context.new_page()
    page.set_default_timeout(12000)
    api = AppearanceFixture()
    checks, screenshots, errors, csp = [], [], [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: csp.append(message.text) if message.type == "error" and "Content Security Policy" in message.text else None)
    page.route("**/*", api.route)
    page.add_init_script("""window.__pendingRequests = 0; const fetchOriginal = window.fetch;
      window.fetch = async (...args) => {window.__pendingRequests++; try {return await fetchOriginal(...args);}
      finally {window.__pendingRequests--;}};""")

    def check(name, *, dialog=False, screenshot=False, focus=None):
        settle(page)
        geometry(page, dialog)
        sizes = page.locator(".room-appearance .btn, .room-appearance-form .btn, .room-appearance-sharing").evaluate_all(
            "nodes => nodes.filter(el => el.getClientRects().length).map(el => el.getBoundingClientRect().height)")
        assert all(size >= 43.5 for size in sizes), sizes
        assert not errors and not csp and not api.errors, [errors, csp, api.errors]
        action_evidence(api.actions)
        checks.append(name)
        if screenshot:
            if not dialog:
                page.locator(focus or ("#roomAppearanceTitle" if page.evaluate("view") == "friends" else "#nick")).scroll_into_view_if_needed()
            filename = label + "-" + name + ".png"
            page.screenshot(path=str(output / filename))
            screenshots.append(filename)

    def refresh():
        page.evaluate("refresh()")
        wait_for_ui(page, "!roomAppearanceSubmission && !activePoll")
        settle(page)

    def poll():
        page.evaluate("tick(true)")
        wait_for_ui(page, "!activePoll")
        settle(page)

    def navigate(view):
        if view == "friends":
            open_archived_panel(page, "appearance")
        else:
            page.locator('aside [data-view="' + view + '"]').click()
        wait_for_ui(page, "view === '" + view + "' && !activePoll")
        if view == "profile":
            assert page.locator(".room-appearance, [data-room-appearance-root], [data-room-appearance]").count() == 0
            assert page.locator(".profile-heading").is_visible()
            assert page.locator("#wardrobe").count() == 1
        else:
            assert page.locator(".room-appearance").count() == 1

    def exercise_internal_dialog(action, run):
        # The profile page has no per-window editor. Exercise the retained
        # internal protocol separately, without inserting any test controls.
        page.evaluate("""([action, run]) => {
            const row = roomAppearanceValue().sessions.find(item => item.runId === run);
            showRoomAppearanceDialog(action, row.runId, row.appearanceSessionId, row.revision);
        }""", [action, run])

    def card(run):
        return page.locator('[data-appearance-window="' + run + '"]')

    try:
        page.goto(ORIGIN + "/#" + TOKEN)
        wait_for_ui(page, "typeof state !== 'undefined' && state && window.ExperienceUI")
        navigate("profile")
        assert page.locator("[data-appearance-sharing]").count() == 2
        assert api.actions == [] and page.locator('[data-appearance-sharing]:checked').count() == 0
        assert page.locator('.profile-heading').is_visible()
        check("simple-profile-with-per-session-consent", screenshot=True)
        navigate("friends")
        page.locator('[data-act="refreshRoomAppearance"]').click()
        wait_for_ui(page, "!roomAppearanceSubmission && roomAppearanceLive()")
        assert api.job_counter == 0 and api.appearance["main"]["digest"] == MAIN
        check("refresh-has-no-launch-or-public-write")

        for run, skin, expected in ((RUN, SKIN, DIGEST), (RUN2, SKIN2, OTHER)):
            navigate("profile")
            exercise_internal_dialog("select", run)
            page.locator('#roomAppearanceForm [name="skin"]').select_option(skin)
            check("internal-window-protocol-" + run[-1:], dialog=True, screenshot=True)
            page.locator('#roomAppearanceForm [type="submit"]').click()
            wait_for_ui(page, "!document.querySelector('#dialog').open && !roomAppearanceSubmission")
            navigate("friends")
            assert "Ожидаем подтверждения скина" in card(run).inner_text()
            assert api.appearance["main"]["digest"] == MAIN and not api.skin_sharing_enabled
            check("accepted-command-is-not-game-ack-" + run[-1:], screenshot=True, focus='[data-appearance-window="' + run + '"]')
            api.game_event(run)
            poll()
            assert "Игра подтвердила скин" in card(run).inner_text()
            assert next(row for row in api.appearance["sessions"] if row["runId"] == run)["digest"] == expected
            check("controlled-game-ack-" + run[-1:])

        navigate("profile")
        page.locator('[data-appearance-sharing][data-appearance-run="' + RUN + '"]').check()
        wait_for_ui(page, "!roomAppearanceSubmission && roomAppearanceValue()?.sessions[0].sharing === 'room'")
        navigate("friends")
        assert "Передача ожидает подтверждения комнаты" in card(RUN).inner_text()
        assert not api.skin_sharing_enabled and api.appearance["sessions"][1]["sharing"] == "local"
        check("room-sharing-separate-from-public", screenshot=True, focus='[data-appearance-window="' + RUN + '"]')
        api.game_event(RUN, membership=True)
        poll()
        assert "Передача участникам комнаты включена" in card(RUN).inner_text()
        check("controlled-membership-enables-room-status")

        api.game_event(RUN, digest=OTHER, model="slim")
        poll()
        assert api.appearance["main"]["digest"] == MAIN
        assert page.evaluate("state.model") == "classic"
        check("game-choice-keeps-main-and-other-window", screenshot=True, focus='[data-appearance-window="' + RUN + '"]')
        navigate("profile")
        exercise_internal_dialog("make-main", RUN)
        assert "Публикация по нику выключена" in page.locator("#roomAppearanceForm").inner_text()
        check("explicit-main-promotion-opt-out", dialog=True, screenshot=True)
        page.locator('#roomAppearanceForm [type="submit"]').click()
        wait_for_ui(page, "!document.querySelector('#dialog').open && !roomAppearanceSubmission")
        assert api.appearance["main"]["digest"] == OTHER and page.evaluate("state.model") == "slim"
        assert not api.skin_sharing_enabled and api.appearance["sessions"][1]["model"] == "classic"
        check("promotion-preserves-other-window-and-privacy")

        exercise_internal_dialog("select", RUN2)
        api.game_event(RUN2, digest=DIGEST)
        poll()
        assert page.locator('#roomAppearanceForm [type="submit"]').is_disabled()
        check("game-revision-invalidates-open-picker", dialog=True, screenshot=True)
        page.locator("#dialogClose").click()

        api.defer_action = "roomAppearanceSelect"
        exercise_internal_dialog("select", RUN2)
        page.locator('#roomAppearanceForm [name="skin"]').select_option(SKIN)
        page.locator('#roomAppearanceForm [type="submit"]').click()
        wait_for_ui(page, "roomAppearanceSubmission")
        page.locator("#dialogClose").click()
        open_archived_panel(page, "appearance")
        wait_for_ui(page, "view === 'friends'")
        api.release()
        wait_for_ui(page, "!roomAppearanceSubmission")
        assert page.evaluate("view") == "friends" and not page.locator("#dialog").evaluate("el => el.open")
        assert page.locator('[data-room-appearance="select"]').count() == 0
        check("late-ack-keeps-navigation-and-friends-summary", screenshot=True)

        api.appearance["sessions"] = [api.appearance["sessions"][1], session(runId=RUN3, appearanceSessionId=SESSION3, digest=OTHER, model="slim")]
        refresh()
        assert card(RUN).count() == 0 and card(RUN2).count() == 1 and card(RUN3).count() == 1
        check("closed-window-replaced-by-new-session", screenshot=True)

        navigate("profile")
        api.appearance["main"].update(publicSharingEnabled=True, revision="e" * 64)
        api.skin_sharing_enabled = True
        for locale in LOCALES:
            api.language = locale
            refresh()
            assert page.locator("#roomAppearanceTitle").count() == 0
            assert page.evaluate("BlockHarborI18n.text('Передавать скин участникам комнаты')") in page.locator("[data-room-skin-consent]").inner_text()
            assert page.locator("html").get_attribute("dir") == ("rtl" if locale == "ar" else "ltr")
            exercise_internal_dialog("make-main", RUN3)
            assert page.locator('[data-appearance-public]').inner_text() == page.evaluate(
                "BlockHarborI18n.text('Публикация по нику включена: выбранный основной скин будет доступен через публичный сервис.')")
            check("locale-" + locale, dialog=True, screenshot=locale in {"en", "de", "ar"})
            page.locator("#dialogClose").click()
        assert len(api.actions) == len(APPEARANCE_ACTIONS)
        api.appearance = None
        refresh()
        assert page.locator('[data-room-appearance]').count() == 0
        assert page.locator("#nick").is_visible() and page.locator("#wardrobe").count() == 1
        check("invalid-optional-dto-preserves-profile", screenshot=True)
        return {"case": label, "viewport": {"width": width, "height": height, "dpr": dpr}, "result": "PASS",
                "checks": checks, "screenshots": screenshots, **action_evidence(api.actions, complete=True),
                "liveSteam": "NOT_RUN", "gameMain": "NOT_RUN", "twoPC": "NOT_RUN", "nativeDPI": "NOT_RUN"}
    except Exception as error:
        filename = label + "-failure.png"
        page.screenshot(path=str(output / filename))
        return {"case": label, "result": "FAIL", "checks": checks, "screenshots": screenshots + [filename],
                "error": str(error), "traceback": traceback.format_exc(), "pageErrors": errors, "cspErrors": csp,
                "apiErrors": api.errors, "rawActions": copy.deepcopy(api.actions)}
    finally:
        context.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("artifacts/room-appearance-ui"))
    parser.add_argument("--browser", default=next((shutil.which(name) for name in ("chromium", "google-chrome", "chromium-browser")
                                                 if shutil.which(name)), None))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    files = ("main.py", "ui/app.js", "ui/style.css", "ui/i18n-extra.js", "tools/smoke_room_appearance_ui.py", "tools/smoke_ui_browser.py")
    report = {"format": "BlockHarborRoomAppearanceUI/1", "coverage": "Profile UI and CSP with a local API fixture. Archived appearance controls mounted in a test-only host after checking the hidden route. CSS/DPR emulation.",
              "liveSteam": "NOT_RUN", "gameMain": "NOT_RUN", "twoPC": "NOT_RUN", "nativeDPI": "NOT_RUN",
              "platform": sys.platform, "sourceHashes": {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in files}, "cases": []}
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as driver:
            browser = driver.chromium.launch(executable_path=args.browser, headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
            report["browser"] = browser.version
            try:
                for width, height, dpr in ((1280, 720, 1), (640, 360, 2)):
                    result = run_case(browser, args.output, width, height, dpr)
                    report["cases"].append(result)
                    print(result["result"] + ": " + result["case"], flush=True)
            finally:
                browser.close()
    except Exception as error:
        report["failure"] = {"error": str(error), "traceback": traceback.format_exc()}
    report["result"] = "PASS" if len(report["cases"]) == 2 and all(case["result"] == "PASS" for case in report["cases"]) else "FAIL"
    (args.output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    raise SystemExit(0 if report["result"] == "PASS" else 1)


if __name__ == "__main__":
    main()
