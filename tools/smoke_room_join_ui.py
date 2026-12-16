"""Production M4 UI/CSP under an explicit controlled local API.

Every game, host permission and connection event below is test input. This
checks UI behavior and CSS/DPR emulation, never live Steam, GameMain, native
Windows DPI or two-PC acceptance. No elapsed timer manufactures a joined event.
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


def identifier(number):
    return f"{number:032x}"


PEER, ROOM, OFFER, TARGET, OPERATION, PROFILE, PEER2, ROOM2, OFFER2, TARGET2, OPERATION2, PROFILE2, OWNED = map(identifier, range(1, 14))
JOIN1, JOIN2, JOIN3 = map(identifier, (101, 102, 103))
HASH = "a" * 64
RUNTIME = {"minecraft": "1.21.1", "loader": "neoforge", "loaderVersion": "21.1.267", "installedId": "neoforge-21.1.267"}
LOCALES = ("ru", "en", "de", "es", "fr", "pt-BR", "pl", "zh-CN", "ja", "ar")
JOIN_ACTIONS = ("roomJoinRefresh", "roomJoinGrant", "roomJoinRevoke", "roomExchangeSearch", "roomExchangePrepare",
                "roomExchangeSearch", "roomExchangePrepare", "roomJoinStart", "roomJoinCancel", "roomJoinStart", "roomJoinStart")
JOB_MESSAGES = {("roomExchangeSearch", TARGET): "Поиск сборки участника 1 завершён.",
                ("roomExchangePrepare", TARGET): "Сборка участника 1 подготовлена.",
                ("roomExchangeSearch", TARGET2): "Поиск сборки участника 2 завершён.",
                ("roomExchangePrepare", TARGET2): "Сборка участника 2 подготовлена."}
# These controlled jobs complete immediately. Their distinct outcomes preserve
# every required history entry under the production four-second notice dedup.
NOTICE_MESSAGES = {message: ("success", {position}) for position, message in enumerate(JOB_MESSAGES.values(), 4)}
NOTICE_MESSAGES.update({"Готово.": ("success", {10}),
                        "Подключение отменено": ("error", {9}), "Не удалось подключиться": ("error", {11})})


def action_evidence(actions, *, complete=False):
    """Retain full browser action history, including ordinary job notices."""
    selected, notices, outcomes, session = [], [], set(), None
    for row in actions:
        assert type(row) is dict and type(row.get("action")) is str, row
        if row["action"] in JOIN_ACTIONS:
            assert len(selected) < len(JOIN_ACTIONS) and row["action"] == JOIN_ACTIONS[len(selected)], row
            selected.append(copy.deepcopy(row))
            continue
        assert set(row) == {"action", "message", "level", "eventKey"} and row["action"] == "experienceNotify", row
        assert type(row["message"]) is str and row["message"] in NOTICE_MESSAGES, row
        level, positions = NOTICE_MESSAGES[row["message"]]
        outcome = (len(selected), row["message"])
        assert row["level"] == level and len(selected) in positions and outcome not in outcomes, row
        assert type(row["eventKey"]) is str, row
        key = re.fullmatch(r"(ui:[a-z0-9]{1,32}:[a-z0-9]{1,32}):([1-9][0-9]{0,2})", row["eventKey"])
        assert key and int(key[2]) == len(notices) + 1, row
        session = key[1] if session is None else session
        assert key[1] == session, row
        notices.append(row)
        outcomes.add(outcome)
    assert len(notices) <= 7, actions
    if complete:
        assert len(selected) == len(JOIN_ACTIONS), actions
        required = {(position, message) for message, (_level, positions) in NOTICE_MESSAGES.items() for position in positions}
        assert outcomes == required, actions
    return {"actions": selected, "rawActions": copy.deepcopy(actions)}


class JoinFixture(FixtureAPI):
    """Finite public DTOs; production Python/native behavior has separate gates."""
    def __init__(self):
        super().__init__()
        self.racing_notification = False
        self.notifications = []
        self.language = "ru"
        self.profile.update(id=PROFILE, name="Подготовленная сборка участника 1", version="1.21.1", loader="neoforge")
        self.profiles = [copy.deepcopy(self.profile), {**self.profile, "id": PROFILE2, "name": "Подготовленная сборка участника 2"}]
        self.guest_items = []
        self.join_state = {"format": "BlockHarborRoomJoin/1", "capability": {"supported": True,
            "recipe": "minecraft-1.21.1-neoforge-21.1.267", "adapter": "e4steam-0.3.8", "liveGameAcceptance": "NOT_RUN", "reason": "ready"},
            "hosts": [{"offerId": OWNED, "revision": 1, "peerId": PEER, "label": "Мой мир — отдельное разрешение участнику 1",
                       "phase": "unavailable", "reason": "open-lan-required", "canGrant": False, "canRevoke": False}],
            "rooms": [], "joins": []}
        self.exchange = {"format": "BlockHarborRoomExchange/1", "capability": {"available": True,
            "provider": "authenticated-fixture", "reason": None, "liveSteam": "NOT_RUN"}, "rooms": [], "offers": [],
            "peers": [{"id": PEER, "name": "Контролируемый участник 1", "available": True},
                      {"id": PEER2, "name": "Контролируемый участник 2", "available": True}], "receives": []}
        for target, room, offer, peer in ((TARGET, ROOM, OFFER, PEER), (TARGET2, ROOM2, OFFER2, PEER2)):
            self.join_state["rooms"].append({"targetId": target, "roomId": room, "offerId": offer, "peerId": peer,
                "revision": 1, "label": "Одинаковое название мира — разные участники", "snapshotId": HASH,
                "phase": "permission-required", "reason": "permission-required", "canJoin": False, "preparations": []})
            self.exchange["receives"].append({"id": target, "peerId": peer, "roomId": room, "offerId": offer,
                "revision": 1, "label": "Одинаковое название мира — разные участники", "phase": "ready", "fileCount": 1,
                "byteCount": 3, "receivedFiles": 1, "receivedBytes": 3, "allowExecutable": True, "allowCatalog": False,
                "roomAvailable": True, "canPrepare": True})

    def sync(self):
        self.job["roomJoin"] = copy.deepcopy(self.join_state)
        self.job["roomExchange"] = copy.deepcopy(self.exchange)
        self.job["runGuestPreparations"] = {"format": "BlockHarborGuestPreparations/1", "busy": False, "items": copy.deepcopy(self.guest_items)}
        running = [row["profileId"] for row in (self.join_state or {}).get("joins", [])
                   if row["runId"] and row["phase"] not in {"cancelled", "failed", "revoked", "disconnected"}]
        self.job["gameRunning"], self.job["runningProfiles"] = bool(running), running

    def state(self):
        self.sync()
        value = super().state()
        value.update(buildProfile="development", appVersion="M4 controlled UI", language=self.language,
            profiles=copy.deepcopy(self.profiles), active=PROFILE, contents={"mods": [], "resourcepacks": [], "shaderpacks": []},
            roomJoin=copy.deepcopy(self.join_state), roomExchange=copy.deepcopy(self.exchange),
            gameRunning=self.job["gameRunning"], runningProfiles=copy.deepcopy(self.job["runningProfiles"]),
            runSnapshots={"phase": "M1a", "compatibility": "unconfirmed", "shareable": False, "runs": [],
                          "guestPreparation": "durable-local-v1", "candidates": "local-profiles-v1", "candidateCopy": "search-bound-local-v1"},
            runGuestPreparations=copy.deepcopy(self.job["runGuestPreparations"]))
        return value

    def route(self, route):
        self.sync()
        super().route(route)

    def start_job(self, kind, **payload):
        self.job_counter += 1
        self.job = {"id": f"{self.job_counter:010x}", "kind": kind, "busy": True, "ok": True, "message": "Подготовка…",
                    "gameExit": None, "localGameRunning": False, "launcherCount": 1, **payload}
        self.sync()
        return {"job": self.job["id"]}

    def action(self, data):
        action = data["action"]
        if not action.startswith(("roomJoin", "roomExchange")):
            return super().action(data)
        self.actions.append(copy.deepcopy(data))
        item = None
        if action == "roomJoinRefresh":
            assert data == {"action": action}
        elif action in {"roomJoinGrant", "roomJoinRevoke"}:
            assert data == {"action": action, "offerId": OWNED, "revision": 1}
            host = self.join_state["hosts"][0]
            assert host["canGrant" if action == "roomJoinGrant" else "canRevoke"]
            granted = action == "roomJoinGrant"
            host.update(phase="granted" if granted else "available", reason="ready", canGrant=not granted, canRevoke=granted)
            item = OWNED
        elif action == "roomExchangeSearch":
            target = next(row for row in self.exchange["receives"] if row["id"] == data["targetId"])
            assert target["canPrepare"] and data == {"action": action, "targetId": target["id"], "revision": target["revision"]}
            profile = self.profiles[0 if target["id"] == TARGET else 1]
            accepted = self.start_job("room-exchange-search", roomTargetId=target["id"], roomRevision=target["revision"])
            self.job.update(busy=False, message=JOB_MESSAGES[(action, target["id"])], sourceSnapshotId=HASH, guestPreparation={"available": True, "message": ""},
                roomCandidateSearch={"format": "BlockHarborLocalCandidates/1", "sourceSnapshotId": HASH,
                    "inspection": "current-profile", "scope": "selected-inputs", "compatibility": "unconfirmed", "shareable": False,
                    "complete": False, "profileCount": 1, "rows": [{"profileId": profile["id"], "name": profile["name"],
                    "runtime": RUNTIME, "compositionMatch": "exact", "counts": {"missing": 0, "extra": 0, "changed": 0},
                    "differences": {"missing": [], "extra": [], "changed": []}, "detailsTruncated": False, "runtimeDifferences": [], "reasons": []}]})
            return accepted
        elif action == "roomExchangePrepare":
            room = next(row for row in self.join_state["rooms"] if row["targetId"] == data["targetId"])
            index = 0 if room["targetId"] == TARGET else 1
            profile, operation = self.profiles[index], (OPERATION, OPERATION2)[index]
            assert data == {"action": action, "targetId": room["targetId"], "revision": room["revision"],
                            "searchJob": self.job["id"], "mode": "existing", "profileId": profile["id"]}
            assert self.job["kind"] == "room-exchange-search" and self.job["roomTargetId"] == room["targetId"]
            room.update(phase="ready", reason="ready", canJoin=True,
                        preparations=[{"operationId": operation, "profileId": profile["id"], "label": profile["name"]}])
            self.guest_items.append({"operationId": operation, "profileId": profile["id"], "name": profile["name"],
                "sourceSnapshotId": HASH, "runtime": RUNTIME, "mode": "existing", "stage": "ready", "status": "ready",
                "canResume": False, "canCancel": False, "canLaunch": True, "allowCatalog": False, "message": ""})
            accepted = self.start_job("run-guest-preparation", operationId=operation)
            self.job.update(busy=False, message=JOB_MESSAGES[(action, room["targetId"])])
            return {**accepted, "operationId": operation, "replayed": False}
        elif action == "roomJoinStart":
            room = next(row for row in self.join_state["rooms"] if row["targetId"] == data["targetId"])
            assert room["canJoin"] and room["phase"] == "ready"
            prepared = next(row for row in room["preparations"] if row["operationId"] == data["operationId"])
            assert data == {"action": action, "targetId": room["targetId"], "revision": room["revision"],
                            "operationId": prepared["operationId"], "profileId": prepared["profileId"]}
            item = identifier(101 + len(self.join_state["joins"]))
            self.join_state["joins"].append({"id": item, "targetId": room["targetId"], "roomId": room["roomId"],
                "revision": room["revision"], "operationId": prepared["operationId"], "profileId": prepared["profileId"],
                "label": room["label"], "runId": None, "slot": None, "phase": "requested", "reason": "waiting",
                "canCancel": True, "transportConnected": False, "gameJoined": False})
            accepted = self.start_job("room-join", roomJoinId=item)
            return {**accepted, "roomJoin": copy.deepcopy(self.join_state), "itemId": item}
        elif action == "roomJoinCancel":
            assert set(data) == {"action", "joinId"}
            row = next(row for row in self.join_state["joins"] if row["id"] == data["joinId"])
            assert row["canCancel"]
            item = row["id"]
            self.game_event(item, "cancelled", reason="cancelled")
            if self.job.get("roomJoinId") == item:
                self.job.update(busy=False, ok=False, cancelled=True, message="Подключение отменено")
        else:
            raise AssertionError("Unexpected join fixture action " + action)
        self.sync()
        return {"roomJoin": copy.deepcopy(self.join_state), "itemId": item}

    def game_event(self, join_id, phase, *, reason="waiting", transport=False):
        """An explicit controlled event; never scheduled by elapsed time."""
        row = next(row for row in self.join_state["joins"] if row["id"] == join_id)
        terminal = phase in {"joined", "cancelled", "failed", "revoked", "disconnected"}
        if phase in {"launching", "awaiting-game", "authorizing", "connecting", "joined"}:
            row.update(runId=identifier(1000 + self.join_state["joins"].index(row)), slot=self.join_state["joins"].index(row))
        row.update(phase=phase, reason="joined" if phase == "joined" else reason,
                   canCancel=not terminal, transportConnected=phase == "joined" or transport,
                   gameJoined=phase == "joined")
        self.sync()


def run_case(browser, output, width, height, dpr):
    label = f"{width}x{height}-{int(dpr * 100)}pct"
    context = browser.new_context(viewport={"width": width, "height": height}, device_scale_factor=dpr,
                                  reduced_motion="reduce", color_scheme="dark")
    page = context.new_page()
    page.set_default_timeout(12000)
    api = JoinFixture()
    checks, screenshots, errors, csp = [], [], [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: csp.append(message.text) if message.type == "error" and "Content Security Policy" in message.text else None)
    page.route("**/*", api.route)
    page.add_init_script("""window.__pendingRequests = 0; const fetchOriginal = window.fetch;
      window.fetch = async (...args) => {window.__pendingRequests++; try {return await fetchOriginal(...args);}
      finally {window.__pendingRequests--;}};""")

    def check(name, *, dialog=False, screenshot=False, focus=None):
        wait_for_ui(page, "!savingNotice && !pendingNotices.length")
        settle(page)
        geometry(page, dialog)
        sizes = page.locator(".room-join .btn, .room-join-form .btn").evaluate_all(
            "nodes => nodes.filter(el => el.getClientRects().length).map(el => el.getBoundingClientRect().height)")
        assert all(size >= 43.5 for size in sizes), sizes
        assert not errors and not csp and not api.errors, [errors, csp, api.errors]
        action_evidence(api.actions)
        checks.append(name)
        if screenshot:
            if not dialog:
                page.locator(focus or "#roomJoinTitle").scroll_into_view_if_needed()
            filename = label + "-" + name + ".png"
            page.screenshot(path=str(output / filename))
            screenshots.append(filename)

    def refresh():
        page.evaluate("refresh()")
        wait_for_ui(page, "!roomJoinSubmission && !activePoll")
        settle(page)

    def poll():
        page.evaluate("tick(true)")
        wait_for_ui(page, "!activePoll && !savingNotice && !pendingNotices.length")
        settle(page)

    def button(action, target):
        return page.locator('[data-room-join="' + action + '"][data-room-join-id="' + target + '"]')

    def start(target, expected_join):
        button("start", target).click()
        assert page.locator('#roomJoinForm [name="preparation"] option').count() == 1
        check("explicit-start-" + expected_join[-3:], dialog=True, screenshot=True)
        page.locator('#roomJoinForm [type="submit"]').click()
        wait_for_ui(page, "id => !document.querySelector('#dialog').open && !roomJoinSubmission && roomJoinValue()?.joins.some(row => row.id === id)", arg=expected_join)

    try:
        page.goto(ORIGIN + "/#" + TOKEN)
        wait_for_ui(page, "typeof state !== 'undefined' && state && window.ExperienceUI")
        open_archived_panel(page, "join")
        wait_for_ui(page, "view === 'friends' && document.querySelector('.room-join')")
        assert api.actions == []
        assert button("grant", OWNED).is_disabled()
        assert button("start", TARGET).is_disabled() and button("start", TARGET2).is_disabled()
        assert "Для друзей" in page.locator(".room-join-hosts").inner_text()
        check("separate-host-permission-and-open-lan", screenshot=True)
        page.locator('[data-act="refreshRoomJoin"]').click()
        wait_for_ui(page, "!roomJoinSubmission && roomJoinLive()")
        assert api.job_counter == 0 and not api.join_state["joins"]
        assert button("grant", OWNED).is_disabled()
        check("refresh-does-not-open-steam-or-world")

        api.join_state["hosts"][0].update(phase="available", reason="ready", canGrant=True)
        refresh()
        button("grant", OWNED).click()
        wait_for_ui(page, "roomJoinValue()?.hosts[0].canRevoke && !roomJoinSubmission")
        assert button("start", TARGET).is_disabled() and not api.join_state["joins"]
        check("host-grant-exact-offer", screenshot=True)
        button("revoke", OWNED).click()
        wait_for_ui(page, "roomJoinValue()?.hosts[0].canGrant && !roomJoinSubmission")
        check("host-revoke-independent-of-file-consent")

        # Controlled remote host grants arrive as data, independently of our
        # own host offer above. Neither grant prepares files or launches a JVM.
        for room in api.join_state["rooms"]:
            room.update(phase="preparation-required", reason="preparation-required")
        refresh()
        for target in (TARGET, TARGET2):
            button("prepare", target).click()
            wait_for_ui(page, "document.querySelector('[data-room-prepare-existing]')")
            check("prepare-selected-room-" + target[-1:], dialog=True, screenshot=True)
            page.locator('[data-room-prepare-existing]').click()
            wait_for_ui(page, "!document.querySelector('#dialog').open && !pendingRunGuestPreparation && !roomExchangeSubmission")
            assert not api.join_state["joins"] and not page.evaluate("state.gameRunning")
            assert page.evaluate("state.active") == PROFILE
            check("preparation-never-auto-launches-" + target[-1:])

        button("start", TARGET).click()
        api.join_state["rooms"][0].update(phase="permission-required", reason="session-changed", canJoin=False)
        refresh()
        assert page.locator('#roomJoinForm [type="submit"]').is_disabled()
        assert len(action_evidence(api.actions)["actions"]) == 7
        check("permission-change-invalidates-open-dialog", dialog=True, screenshot=True)
        page.locator("#dialogClose").click()
        api.join_state["rooms"][0].update(phase="ready", reason="ready", canJoin=True)
        refresh()

        start(TARGET, JOIN1)
        api.game_event(JOIN1, "awaiting-game")
        poll()
        assert "Вход в мир подтверждён" not in page.locator(".room-join-operations").inner_text()
        button("cancel", JOIN1).click()
        wait_for_ui(page, "roomJoinValue()?.joins[0].phase === 'cancelled' && !roomJoinSubmission")
        poll()
        assert not api.join_state["joins"][0]["gameJoined"]
        check("cancel-only-selected-launch", screenshot=True, focus='[data-room-join-operation="' + JOIN1 + '"]')

        start(TARGET2, JOIN2)
        for phase in ("launching", "awaiting-game", "authorizing", "connecting"):
            api.game_event(JOIN2, phase)
            poll()
            assert "Вход в мир подтверждён" not in page.locator(".room-join-operations").inner_text()
            check("controlled-" + phase, screenshot=phase == "awaiting-game", focus='[data-room-join-operation="' + JOIN2 + '"]')
        api.game_event(JOIN2, "connecting", transport=True)
        api.job.update(busy=False, ok=True, message="Готово.")
        poll()
        assert "Соединение установлено. Ожидаем входа в мир" in page.locator(".room-join-operations").inner_text()
        assert "Вход в мир подтверждён" not in page.locator(".room-join-operations").inner_text()
        check("transport-and-job-success-are-not-joined", screenshot=True, focus='[data-room-join-operation="' + JOIN2 + '"]')
        api.game_event(JOIN2, "joined")
        poll()
        assert "Вход в мир подтверждён" in page.locator(".room-join-operations").inner_text()
        check("controlled-actual-world-receipt", screenshot=True, focus='[data-room-join-operation="' + JOIN2 + '"]')

        start(TARGET, JOIN3)
        api.game_event(JOIN3, "failed", reason="world-changed")
        api.join_state["rooms"][0].update(phase="unavailable", reason="world-changed", canJoin=False)
        api.job.update(busy=False, ok=False, message="Не удалось подключиться")
        poll()
        assert api.join_state["joins"][1]["phase"] == "joined"
        assert "Мир был закрыт или заменён" in page.locator(".room-join-operations").inner_text()
        assert button("start", TARGET).is_disabled()
        assert button("prepare", TARGET).is_enabled()
        check("selected-window-world-change", screenshot=True, focus='[data-room-join-operation="' + JOIN3 + '"]')
        check("other-window-survives-world-change", screenshot=True, focus='[data-room-join-operation="' + JOIN2 + '"]')
        api.game_event(JOIN2, "disconnected", reason="process-ended")
        poll()
        assert "Вход в мир подтверждён" not in page.locator(".room-join-operations").inner_text()
        check("disconnect-clears-joined-with-prepared-files-retained")

        for reason in ("steam-starting", "steam-unavailable", "restart-required", "adapter-unavailable", "open-lan-required"):
            api.join_state["hosts"][0].update(phase="unavailable", reason=reason, canGrant=False, canRevoke=False)
            refresh()
            assert button("grant", OWNED).is_disabled()
            check("host-reason-" + reason)
        for locale in LOCALES:
            api.language = locale
            refresh()
            assert page.locator("#roomJoinTitle").inner_text() == page.evaluate("BlockHarborI18n.text('Миры друзей')")
            assert page.locator("html").get_attribute("dir") == ("rtl" if locale == "ar" else "ltr")
            check("locale-" + locale, screenshot=locale in {"en", "de", "ar"})
        api.join_state = None
        refresh()
        assert page.locator('[data-room-join]').count() == 0
        assert page.locator(".room-exchange").is_visible()
        check("optional-join-state-error-preserves-main-ui", screenshot=True)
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
    parser.add_argument("--output", type=Path, default=Path("artifacts/room-join-ui"))
    parser.add_argument("--browser", default=next((shutil.which(name) for name in ("chromium", "google-chrome", "chromium-browser")
                                                 if shutil.which(name)), None))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    files = ("main.py", "ui/app.js", "ui/style.css", "ui/i18n-extra.js", "tools/smoke_room_join_ui.py", "tools/smoke_ui_browser.py")
    report = {"format": "BlockHarborRoomJoinUI/1", "coverage": "Archived controls mounted in a test-only host after checking the hidden route. Production UI/CSP with controlled local API; CSS/DPR emulation.",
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
