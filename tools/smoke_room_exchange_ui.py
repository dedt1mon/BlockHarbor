"""Bounded production M3 UI/CSP checks with an explicit local API fixture.

No Steam session, real world, GameMain, native DPI or two-PC acceptance is
claimed. The public-factory case does not start a process; native connection
states below are explicit controlled API responses, not a Steam runtime test.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys
import traceback

from smoke_ui_browser import open_archived_panel, FixtureAPI, ORIGIN, TOKEN, ROOT, geometry, settle, wait_for_ui
from launcher.room_transport import create_transport, startable, unavailable


PEER, ROOM, OFFER, OWNED, TARGET, TARGET2, PROFILE, RUN = (char * 32 for char in "abcdef12")
HASH, CONTENT, CONTENT2 = "1" * 64, "2" * 64, "3" * 64
LOCALES = ("ru", "en", "de", "es", "fr", "pt-BR", "pl", "zh-CN", "ja", "ar")
RUNTIME = {"minecraft": "1.21.1", "loader": "neoforge", "loaderVersion": "21.1.267", "installedId": "neoforge-21.1.267"}
ROOM_ACTIONS = ("roomExchangeRefresh", "roomExchangeRefresh", "roomExchangePreviewHost", "roomExchangeGrant",
                "roomExchangeRevoke", "roomExchangeGetOffer", "roomExchangeAccept", "roomExchangeReceive",
                "roomExchangeCancel", "roomExchangeAccept", "roomExchangeReceive", "roomExchangeResume",
                "roomExchangeSearch", "roomExchangePrepare", "roomExchangeSearch", "roomExchangePrepare")
NOTICE_MESSAGES = {
    "Готово.": ("success", {1, 2, 12, 13, 14, 15, 16}),
    "Передача разрешена": ("success", {4}),
    "Описание запрошено. Полученные сведения появятся в этой панели.": ("success", {6}),
    "Обмен остановлен. Проверенные файлы сохранены.": ("error", {9}),
    "Получение прервано": ("error", {11}),
}


def action_evidence(actions, *, complete=False):
    """Keep the full request history and validate ordinary completion notices.

    Production jobs also persist their outcomes through experienceNotify.
    Those requests do not start another room operation, and are never dropped
    from the original browser evidence or replaced by a disabled notice hook.
    """
    selected, notices, session, outcomes = [], [], None, set()
    for row in actions:
        assert type(row) is dict and type(row.get("action")) is str, row
        if row["action"] in ROOM_ACTIONS:
            assert len(selected) < len(ROOM_ACTIONS) and row["action"] == ROOM_ACTIONS[len(selected)], row
            selected.append(copy.deepcopy(row))
            continue
        assert set(row) == {"action", "message", "level", "eventKey"} and row["action"] == "experienceNotify", row
        assert type(row["message"]) is str and row["message"] in NOTICE_MESSAGES, row
        level, positions = NOTICE_MESSAGES[row["message"]]
        outcome = (len(selected), row["message"])
        assert row["level"] == level and len(selected) in positions and outcome not in outcomes, row
        outcomes.add(outcome)
        assert type(row["eventKey"]) is str, row
        key = re.fullmatch(r"(ui:[a-z0-9]{1,32}:[a-z0-9]{1,32}):([1-9][0-9]{0,2})", row["eventKey"])
        assert key and int(key[2]) == len(notices) + 1, row
        session = key[1] if session is None else session
        assert key[1] == session, row
        notices.append(row)
    assert len(notices) <= 11, actions
    if complete:
        assert len(selected) == len(ROOM_ACTIONS), actions
        mandatory = {(min(positions), message) for message, (_level, positions) in NOTICE_MESSAGES.items()}
        assert mandatory <= outcomes, actions
    return {"actions": selected, "rawActions": copy.deepcopy(actions)}


def composition():
    return {"status": "complete", "components": {"execution": "observed", "sharedConfigs": "observed",
        "scripts": "not-required", "serverConfig": "observed", "worldResources": "observed"}}


class RoomFixture(FixtureAPI):
    def __init__(self):
        super().__init__()
        self.racing_notification = False
        self.notifications = []
        self.profile.update(id=PROFILE, name="Controlled local instance", version="1.21.1", loader="neoforge")
        self.profiles, self.runs, self.guest_items = [], [], []
        self.language = "ru"
        self.current_target = TARGET
        transport = create_transport()
        try:
            capability = transport.capability()
        finally:
            transport.close()
        self.exchange = {"format": "BlockHarborRoomExchange/1", "capability": capability,
                         "peers": [], "rooms": [], "offers": [], "receives": []}

    def native(self, reason="not-started"):
        self.exchange = {"format": "BlockHarborRoomExchange/1",
            "capability": {"available": reason is None, "provider": "steam-native-480", "reason": reason, "liveSteam": "NOT_RUN"},
            "peers": [], "rooms": [], "offers": [], "receives": []}

    def connected(self):
        self.exchange = {"format": "BlockHarborRoomExchange/1",
            "capability": {"available": True, "provider": "authenticated-fixture", "reason": None, "liveSteam": "NOT_RUN"},
            "peers": [{"id": PEER, "name": "Controlled peer", "available": True}],
            "rooms": [{"id": ROOM, "peerId": PEER, "revision": 1, "label": "Controlled room", "status": "available",
                       "owned": False, "fileCount": 2, "byteCount": 12, "composition": composition()}],
            "offers": [], "receives": []}

    def sync(self):
        self.job["roomExchange"] = copy.deepcopy(self.exchange)
        self.job["runGuestPreparations"] = {"format": "BlockHarborGuestPreparations/1", "busy": False, "items": copy.deepcopy(self.guest_items)}
        self.job["gameRunning"] = bool(self.runs)
        self.job["runningProfiles"] = [PROFILE] if self.runs else []

    def state(self):
        self.sync()
        value = super().state()
        value.update(buildProfile="development", appVersion="M3 controlled UI", language=self.language,
                     profiles=copy.deepcopy(self.profiles), active=self.profiles[0]["id"] if self.profiles else "",
                     contents={"mods": [], "resourcepacks": [], "shaderpacks": []},
                     roomExchange=copy.deepcopy(self.exchange), gameRunning=bool(self.runs),
                     runningProfiles=[PROFILE] if self.runs else [],
                     runSnapshots={"phase": "M1a", "compatibility": "unconfirmed", "shareable": False,
                                   "runs": copy.deepcopy(self.runs), "guestPreparation": "durable-local-v1",
                                   "candidates": "local-profiles-v1", "candidateCopy": "search-bound-local-v1"},
                     runGuestPreparations=copy.deepcopy(self.job["runGuestPreparations"]))
        return value

    def route(self, route):
        self.sync()
        super().route(route)

    def offer(self, *, owned=False, revision=1):
        return {"id": OWNED if owned else OFFER, "peerId": PEER, "roomId": ROOM, "revision": revision,
                "label": "Controlled room", "status": "offered", "owned": owned, "fileCount": 2, "byteCount": 12,
                "peerFileCount": 2, "executableCount": 1, "composition": composition()}

    def start_job(self, kind, **payload):
        self.job_counter += 1
        identifier = f"{self.job_counter:010x}"
        self.job = {"id": identifier, "busy": True, "ok": True, "message": "Подготовка…", "kind": kind,
                    "gameExit": None, "localGameRunning": False, "launcherCount": 1, **payload}
        self.sync()
        return {"job": identifier}

    def action(self, data):
        action = data["action"]
        if action == "settings" and set(data) == {"action", "language"}:
            self.actions.append(copy.deepcopy(data))
            self.language = data["language"]
            return {"ok": True}
        if not action.startswith("roomExchange"):
            return super().action(data)
        self.actions.append(copy.deepcopy(data))
        item_id = None
        if action == "roomExchangeRefresh":
            assert data == {"action": action}
            reply = self.start_job("room-exchange-refresh")
            if self.exchange["capability"]["provider"] == "steam-native-480":
                assert startable(self.exchange["capability"])
                self.exchange["capability"].update(available=True, reason=None)
            self.job.update(busy=False, message="Готово.")
            return reply
        if action == "roomExchangePreviewHost":
            assert data == {"action": action, "runId": RUN, "snapshotId": HASH}
            return {"previewId": ROOM, "revision": 1, "label": "Controlled selected files", "fileCount": 2, "byteCount": 12,
                    "peerFileCount": 2, "executableCount": 1, "composition": composition(), "files": [
                        {"contentId": CONTENT, "path": "mods/controlled.jar", "kind": "mod", "size": 3},
                        {"contentId": CONTENT2, "path": "config/controlled.toml", "kind": "config", "size": 9}]}
        if action == "roomExchangeGrant":
            assert data == {"action": action, "previewId": ROOM, "revision": 1, "peerId": PEER, "contentIds": [CONTENT]}
            self.exchange["offers"].append(self.offer(owned=True))
            item_id = OWNED
        elif action == "roomExchangeRevoke":
            assert data == {"action": action, "offerId": OWNED, "revision": 1}
            next(row for row in self.exchange["offers"] if row["id"] == OWNED)["status"] = "revoked"
        elif action == "roomExchangeGetOffer":
            assert data == {"action": action, "peerId": PEER, "roomId": ROOM, "revision": 1}
            self.exchange["offers"].append(self.offer())
        elif action == "roomExchangeAccept":
            offer = next(row for row in self.exchange["offers"] if row["id"] == data["offerId"])
            assert data == {"action": action, "offerId": OFFER, "revision": offer["revision"], "allowExecutable": True, "allowCatalog": False}
            offer["status"] = "accepted"
            self.exchange["receives"].append({"id": self.current_target, "peerId": PEER, "roomId": ROOM, "offerId": OFFER,
                "revision": offer["revision"], "label": "Controlled room", "phase": "accepted", "fileCount": 2, "byteCount": 12,
                "receivedFiles": 0, "receivedBytes": 0, "allowExecutable": True, "allowCatalog": False,
                "roomAvailable": True, "canPrepare": False})
            item_id = self.current_target
        elif action in {"roomExchangeReceive", "roomExchangeResume"}:
            assert data == {"action": action, "targetId": self.current_target}
            target = next(row for row in self.exchange["receives"] if row["id"] == data["targetId"])
            assert target["phase"] in {"accepted", "interrupted"}
            target["phase"] = "receiving"
            return self.start_job("room-exchange-receive", roomTargetId=target["id"], cancellable=True)
        elif action == "roomExchangeCancel":
            assert data == {"action": action, "targetId": self.current_target}
            next(row for row in self.exchange["receives"] if row["id"] == data["targetId"])["phase"] = "cancelled"
            self.job.update(busy=False, ok=False, cancelled=True, message="Обмен остановлен. Проверенные файлы сохранены.")
        elif action == "roomExchangeSearch":
            target = next(row for row in self.exchange["receives"] if row["id"] == data["targetId"])
            assert target["canPrepare"] and data == {"action": action, "targetId": self.current_target, "revision": target["revision"]}
            accepted = self.start_job("room-exchange-search", roomTargetId=target["id"], roomRevision=target["revision"])
            rows = [{"profileId": row["id"], "name": row["name"], "runtime": RUNTIME, "compositionMatch": "exact",
                     "counts": {"missing": 0, "extra": 0, "changed": 0},
                     "differences": {"missing": [], "extra": [], "changed": []}, "detailsTruncated": False,
                     "runtimeDifferences": [], "reasons": []} for row in self.profiles]
            self.job.update(busy=False, sourceSnapshotId=HASH, guestPreparation={"available": True, "message": ""},
                roomCandidateSearch={"format": "BlockHarborLocalCandidates/1", "sourceSnapshotId": HASH,
                    "inspection": "current-profile", "scope": "selected-inputs", "compatibility": "unconfirmed",
                    "shareable": False, "complete": False, "profileCount": len(rows), "rows": rows}, message="Готово.")
            return accepted
        elif action == "roomExchangePrepare":
            assert data["searchJob"] == self.job["id"] and data["targetId"] == self.current_target and data["revision"] == 2
            assert set(data) == {"action", "searchJob", "targetId", "revision", "mode", "profileId" if data["mode"] == "existing" else "name"}
            if data["mode"] == "existing":
                assert data["profileId"] == PROFILE
                profile_id, name = PROFILE, self.profile["name"]
            else:
                assert not self.profiles and data["name"] == "Controlled received copy"
                profile_id, name = "3" * 32, data["name"]
                self.profiles = [{**self.profile, "id": profile_id, "name": name}]
            operation = f"{len(self.guest_items) + 50:032x}"
            self.guest_items.append({"operationId": operation, "profileId": profile_id, "name": name,
                "sourceSnapshotId": HASH, "runtime": RUNTIME, "mode": data["mode"], "stage": "ready", "status": "ready",
                "canResume": False, "canCancel": False, "canLaunch": True, "allowCatalog": False, "message": ""})
            reply = self.start_job("run-guest-preparation", operationId=operation)
            self.job.update(busy=False, message="Готово.")
            return {**reply, "operationId": operation, "replayed": False}
        else:
            raise AssertionError("Unexpected M3 action " + action)
        self.sync()
        return {"roomExchange": copy.deepcopy(self.exchange), "itemId": item_id}


def run_case(browser, output, width, height, dpr):
    label = f"{width}x{height}-{int(dpr * 100)}pct"
    context = browser.new_context(viewport={"width": width, "height": height}, device_scale_factor=dpr,
                                  reduced_motion="reduce", color_scheme="dark")
    page = context.new_page()
    page.set_default_timeout(12000)
    api = RoomFixture()
    checks, screenshots, errors, csp = [], [], [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: csp.append(message.text) if message.type == "error" and "Content Security Policy" in message.text else None)
    page.route("**/*", api.route)
    page.add_init_script("""window.__pendingRequests = 0; const fetchOriginal = window.fetch;
      window.fetch = async (...args) => {window.__pendingRequests++; try {return await fetchOriginal(...args);}
      finally {window.__pendingRequests--;}};""")

    def drain_notices():
        wait_for_ui(page, "!savingNotice && !pendingNotices.length")
        settle(page)

    def check(name, *, dialog=False, screenshot=False):
        settle(page)
        drain_notices()
        geometry(page, dialog)
        assert not errors and not csp and not api.errors, [errors, csp, api.errors]
        action_evidence(api.actions)
        assert not any(row.get("action") in {"play", "enableSteam", "openSteam", "joinRoom"} for row in api.actions)
        checks.append(name)
        if screenshot:
            filename = label + "-" + name + ".png"
            if not dialog:
                page.locator("#roomExchangeTitle").scroll_into_view_if_needed()
            page.screenshot(path=str(output / filename))
            screenshots.append(filename)

    def refresh():
        page.evaluate("refresh()")
        wait_for_ui(page, "!roomExchangeSubmission && !activePoll")
        settle(page)

    try:
        page.goto(ORIGIN + "/#" + TOKEN)
        wait_for_ui(page, "typeof state !== 'undefined' && state && window.ExperienceUI")
        open_archived_panel(page, "exchange")
        wait_for_ui(page, "view === 'friends' && document.querySelector('.room-exchange')")
        assert page.evaluate("state.profiles.length === 0 && !state.gameRunning")
        assert api.exchange["capability"]["available"] is False
        assert page.locator('[data-act="refreshRoomExchange"]').is_disabled() is not startable(api.exchange["capability"])
        assert page.locator('[data-room-exchange]').count() == 0
        assert page.locator('[data-room-transport-status]').inner_text()
        assert api.actions == []
        check("public-factory-no-network-no-game-no-profile", screenshot=True)

        api.native()
        refresh()
        assert page.locator('[data-act="refreshRoomExchange"]').is_enabled()
        assert "Подключить Steam" in page.locator('[data-act="refreshRoomExchange"]').inner_text()
        assert page.locator('[data-act="previewHostRoom"]').is_disabled()
        assert api.actions == []
        page.locator('[data-act="refreshRoomExchange"]').click()
        wait_for_ui(page, "state.roomExchange.capability.available && !state.job.busy && !roomExchangeSubmission && !savingNotice && !pendingNotices.length")
        assert action_evidence(api.actions)["actions"] == [{"action": "roomExchangeRefresh"}]
        assert len(api.actions) == 2 and api.actions[1]["action"] == "experienceNotify"
        assert api.actions[1]["message"] == "Готово." and api.actions[1]["level"] == "success"
        assert page.locator('[data-room-exchange]').count() == 0
        assert "Steam подключён" in page.locator('[data-room-transport-status]').inner_text()
        assert "Нет подтверждённых комнат" in page.locator(".room-exchange").inner_text()
        assert page.evaluate("state.profiles.length === 0 && !state.gameRunning")
        check("controlled-native-ready-without-participants", screenshot=True)
        for reason in ("steam-client-not-running", "login-required", "initialization-failed", "disconnected",
                       "helper-missing", "unsupported-platform", "integrity-error"):
            api.native(reason)
            refresh()
            assert page.locator('[data-act="refreshRoomExchange"]').is_disabled() is not startable(api.exchange["capability"])
            assert page.locator('[data-act="previewHostRoom"]').is_disabled()
            assert page.locator('[data-room-exchange]').count() == 0
            assert "Steam подключён" not in page.locator('[data-room-transport-status]').inner_text()
            check("controlled-native-" + reason, screenshot=reason == "login-required")

        api.connected()
        api.profiles = [copy.deepcopy(api.profile)]
        api.runs = [{"runId": RUN, "profile": PROFILE, "slot": 0, "capture": "captured-before-start", "reason": None,
                     "snapshotId": HASH, "runtime": RUNTIME, "fileCount": 2, "byteCount": 12,
                     "compatibility": "unconfirmed", "shareable": False, "copy": {"available": True, "reason": None}}]
        refresh()
        page.locator('[data-act="refreshRoomExchange"]').click()
        wait_for_ui(page, "state.job.kind === 'room-exchange-refresh' && !state.job.busy && !roomExchangeSubmission")
        check("refresh-owned-job")
        page.locator('[data-act="previewHostRoom"]').click()
        page.locator('#roomExchangeForm [type="submit"]').click()
        wait_for_ui(page, "document.querySelectorAll('[data-room-content]').length === 2")
        assert page.locator('[data-room-content]:checked').count() == 0
        assert CONTENT not in page.locator("#roomExchangeForm").inner_text()
        check("host-explicit-file-subset", dialog=True, screenshot=True)
        page.locator('[data-room-content]').first.check()
        page.locator('[data-room-grant]').click()
        wait_for_ui(page, "!document.querySelector('#dialog').open && !roomExchangeSubmission")
        drain_notices()
        page.locator('[data-room-exchange="revoke"]').click()
        wait_for_ui(page, "state.roomExchange.offers.some(row => row.owned && row.status === 'revoked')")
        check("host-revoke")

        api.runs = []
        refresh()
        assert page.evaluate("!state.gameRunning")
        page.locator('[data-room-exchange="offer"]').click()
        wait_for_ui(page, "document.querySelector('[data-room-exchange=accept]:enabled')")
        page.locator('[data-room-exchange="accept"]').click()
        assert page.locator('#roomExchangeForm [name="executable"]').is_checked() is False
        assert page.locator('#roomExchangeForm [name="catalog"]').is_checked() is False
        assert page.locator('#roomExchangeForm [type="submit"]').is_disabled()
        check("guest-consent-separate-unchecked", dialog=True, screenshot=True)
        page.locator('#roomExchangeForm [name="executable"]').check()
        page.locator('#roomExchangeForm [type="submit"]').click()
        wait_for_ui(page, "state.job.kind === 'room-exchange-receive' && state.job.busy")
        page.locator('[data-room-exchange="cancel"]').click()
        wait_for_ui(page, "state.roomExchange.receives.some(row => row.phase === 'cancelled') && !state.job.busy")
        assert page.locator('[data-room-exchange="resume"][data-room-id="' + TARGET + '"]').count() == 0
        check("cancel-terminal-no-auto-resume", screenshot=True)

        # Reconnection is a new immutable target, never a UI reassignment of
        # the cancelled one. Real epoch/content verification is a backend gate.
        api.current_target = TARGET2
        api.exchange["offers"] = [api.offer(revision=2)]
        api.exchange["rooms"][0]["revision"] = 2
        refresh()
        page.locator('[data-room-exchange="accept"]').click()
        page.locator('#roomExchangeForm [name="executable"]').check()
        page.locator('#roomExchangeForm [type="submit"]').click()
        wait_for_ui(page, "state.job.kind === 'room-exchange-receive' && state.job.busy")
        received = next(row for row in api.exchange["receives"] if row["id"] == TARGET2)
        received["phase"] = "interrupted"
        api.job.update(busy=False, ok=False, message="Получение прервано")
        refresh()
        page.evaluate("tick(true)")
        wait_for_ui(page, "!state.job.busy && document.querySelector('[data-room-exchange=resume]:enabled')")
        drain_notices()
        page.locator('[data-room-exchange="resume"]').click()
        wait_for_ui(page, "state.job.kind === 'room-exchange-receive' && state.job.busy")
        assert action_evidence(api.actions)["actions"][-1] == {"action": "roomExchangeResume", "targetId": TARGET2}
        check("resume-same-target-explicit")
        received.update(phase="ready", receivedFiles=2, receivedBytes=12, canPrepare=True)
        api.job.update(busy=False, ok=True, message="Готово.")
        api.exchange["capability"] = unavailable()
        api.exchange["peers"] = []
        for row in api.exchange["rooms"]:
            row["status"] = "closed"
        for row in api.exchange["offers"]:
            row["status"] = "unavailable"
        for row in api.exchange["receives"]:
            row["roomAvailable"] = False
        refresh()
        page.evaluate("tick(true)")
        wait_for_ui(page, "!state.job.busy && document.querySelector('[data-room-exchange=search]:enabled')")
        assert page.locator('[data-room-exchange="search"]').count() == 1
        assert page.evaluate("!state.gameRunning")
        check("new-target-ready-offline", screenshot=True)
        page.locator('[data-room-exchange="search"]').click()
        wait_for_ui(page, "document.querySelector('[data-room-prepare-existing]')")
        assert page.locator('[data-run-candidate-select], [data-run-guest-existing]').count() == 0
        check("remote-search-existing-separate-authority", dialog=True, screenshot=True)
        page.locator('[data-room-prepare-existing]').click()
        wait_for_ui(page, "!document.querySelector('#dialog').open && !pendingRunGuestPreparation")
        assert page.evaluate("state.active") == PROFILE
        check("explicit-existing-preparation-no-play")

        api.profiles = []
        refresh()
        page.locator('[data-room-exchange="search"]').click()
        wait_for_ui(page, "document.querySelector('[data-room-prepare-copy]')")
        page.locator('[data-room-prepare-copy]').click()
        page.locator('#roomExchangeForm [name="name"]').fill("Controlled received copy")
        assert page.locator('#roomExchangeForm [name="catalog"]').count() == 0
        check("copy-from-retained-files-no-new-consent", dialog=True, screenshot=True)
        page.locator('#roomExchangeForm [type="submit"]').click()
        wait_for_ui(page, "!document.querySelector('#dialog').open && !pendingRunGuestPreparation")
        assert len([row for row in api.actions if row["action"] == "roomExchangePrepare"]) == 2
        check("separate-copy-prepared-no-auto-launch")

        for locale in LOCALES:
            api.language = locale
            refresh()
            title = page.locator("#roomExchangeTitle").inner_text()
            assert title == page.evaluate("BlockHarborI18n.text('Обмен до запуска игры')")
            assert page.locator("html").get_attribute("dir") == ("rtl" if locale == "ar" else "ltr")
            check("locale-" + locale, screenshot=locale == "ar")
        api.exchange = None
        refresh()
        assert page.locator('[data-room-exchange]').count() == 0
        assert page.locator(".room-exchange").inner_text()
        check("optional-state-error-does-not-break-friends", screenshot=True)
        drain_notices()
        return {"case": label, "viewport": {"width": width, "height": height, "dpr": dpr}, "result": "PASS",
                "checks": checks, "screenshots": screenshots, **action_evidence(api.actions, complete=True),
                "liveSteam": "NOT_RUN", "gameMain": "NOT_RUN", "twoPC": "NOT_RUN"}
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
    parser.add_argument("--output", type=Path, default=Path("artifacts/room-exchange-ui"))
    parser.add_argument("--browser", default=next((shutil.which(name) for name in ("chromium", "google-chrome", "chromium-browser")
                                                 if shutil.which(name)), None))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    files = ("main.py", "ui/app.js", "ui/style.css", "ui/i18n-extra.js", "tools/smoke_room_exchange_ui.py", "tools/smoke_ui_browser.py")
    report = {"format": "BlockHarborRoomExchangeUI/1", "coverage": "Archived controls mounted in a test-only host after checking the hidden route. Production UI/CSP with controlled local API; CSS/DPR emulation.",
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
