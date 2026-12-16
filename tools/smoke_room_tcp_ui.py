"""Production M6 interface and CSP with a controlled API, never a live game."""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
from pathlib import Path
import shutil
import sys
import traceback

from smoke_ui_browser import open_archived_panel, FixtureAPI, ORIGIN, TOKEN, ROOT, geometry, settle, wait_for_ui

sys.path.insert(0, str(ROOT))
from launcher.room_capabilities import describe


def identifier(number):
    return f"{number:032x}"


RUN, PROFILE, WORLD, GUEST, PEER, TARGET, HOST, CONNECTION = map(identifier, range(1, 9))


class TcpFixture(FixtureAPI):
    def __init__(self, product_profile="development"):
        super().__init__()
        if product_profile not in ("development", "stable"):
            raise ValueError("Unknown TCP UI product profile")
        self.product_profile = product_profile
        self.racing_notification = False
        self.notifications = []
        self.language = "ru"
        self.profile.update(id=PROFILE, name="Vanilla · мой мир", version="1.21.1", loader="vanilla")
        self.tcp = {"format": "BlockHarborTcpRooms/1", "supported": True, "recipe": "minecraft-1.21.1-vanilla-tcp-v1",
                    "identityPolicy": "minecraft-authentication-unchanged-v1", "liveGameAcceptance": "NOT_RUN",
                    "runs": [{"runId": RUN, "profileId": PROFILE, "slot": 0, "label": "Vanilla · мой мир", "state": "open",
                              "worldSessionId": WORLD, "canHost": True, "canJoin": False},
                             {"runId": GUEST, "profileId": PROFILE, "slot": 1, "label": "Окно для подключения", "state": "menu",
                              "worldSessionId": None, "canHost": False, "canJoin": True}],
                    "hosts": [], "rooms": [{"id": TARGET, "peerId": PEER, "peerName": "Друг", "label": "Мир друга"}], "connections": []}
        self.exchange = {"format": "BlockHarborRoomExchange/1", "capability": {"available": True,
                         "provider": "authenticated-fixture", "reason": None, "liveSteam": "NOT_RUN"},
                         "peers": [{"id": PEER, "name": "Друг", "available": True}], "rooms": [], "offers": [], "receives": []}

    def sync(self):
        self.job.update(roomTcp=copy.deepcopy(self.tcp), roomExchange=copy.deepcopy(self.exchange),
                        gameRunning=True, runningProfiles=[PROFILE])

    def state(self):
        self.sync()
        value = super().state()
        value.update(language=self.language, buildProfile=self.product_profile, roomFeaturesEnabled=True,
                     profiles=[self.profile], active=PROFILE,
                     roomTcp=copy.deepcopy(self.tcp), roomExchange=copy.deepcopy(self.exchange),
                     roomCapabilities=describe(self.profile, system="win32", machine="AMD64", tcp_component=True))
        return value

    def route(self, route):
        self.sync()
        super().route(route)

    def action(self, data):
        name = data.get("action")
        if not name.startswith("roomTcp"):
            return super().action(data)
        self.actions.append(copy.deepcopy(data))
        if name == "roomTcpGrant":
            assert data == {"action": name, "runId": RUN, "worldSessionId": WORLD, "peerId": PEER}
            self.tcp["hosts"] = [{"id": HOST, "runId": RUN, "worldSessionId": WORLD, "label": "Vanilla · мой мир",
                                  "peers": [{"id": PEER, "name": "Друг"}]}]
        elif name == "roomTcpConnect":
            assert data == {"action": name, "targetId": TARGET, "runId": GUEST}
            self.tcp["connections"] = [{"id": CONNECTION, "roomId": TARGET, "runId": GUEST, "label": "Мир друга",
                                        "address": "127.0.0.1:35432", "phase": "waiting-game"}]
        elif name == "roomTcpDisconnect":
            assert data == {"action": name, "connectionId": CONNECTION}
            self.tcp["connections"][0].update(address=None, phase="closed")
        elif name == "roomTcpRevoke":
            assert data == {"action": name, "hostId": HOST, "peerId": PEER}
            self.tcp["hosts"][0]["peers"] = []
        elif name == "roomTcpClose":
            assert data == {"action": name, "hostId": HOST}
            self.tcp["hosts"] = []
        else:
            assert data == {"action": "roomTcpRefresh"}
        self.sync()
        return {"ok": True, "roomTcp": copy.deepcopy(self.tcp), "roomExchange": copy.deepcopy(self.exchange)}


def run_case(browser, output, width, height, dpr, *, product_profile="development"):
    label = f"{width}x{height}-{int(dpr * 100)}pct"
    context = browser.new_context(viewport={"width": width, "height": height}, device_scale_factor=dpr,
                                  reduced_motion="reduce", color_scheme="dark")
    page = context.new_page()
    page.set_default_timeout(12000)
    api = TcpFixture(product_profile)
    errors, csp, checks, screenshots = [], [], [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: csp.append(message.text) if message.type == "error" and "Content Security Policy" in message.text else None)
    page.route("**/*", api.route)
    page.add_init_script("""window.__pendingRequests = 0; const fetchOriginal = window.fetch;
      window.fetch = async (...args) => {window.__pendingRequests++; try {return await fetchOriginal(...args);}
      finally {window.__pendingRequests--;}};""")

    def check(name, screenshot=True):
        settle(page)
        geometry(page)
        assert not errors and not csp and not api.errors, [errors, csp, api.errors]
        assert page.locator(".friends-panels .steam-steps, .friends-panels .friends-join").count() == 0, "Vanilla TCP must not show e4steam invitation steps"
        controls = page.locator(".room-tcp .btn, .room-tcp select").evaluate_all(
            "els => els.filter(el => el.getClientRects().length).map(el => el.getBoundingClientRect().height)")
        assert all(size >= 43.5 for size in controls), controls
        checks.append(name)
        if screenshot:
            page.locator(".room-tcp").scroll_into_view_if_needed()
            filename = label + "-" + name + ".png"
            page.screenshot(path=str(output / filename))
            screenshots.append(filename)

    def poll():
        page.evaluate("tick(true)")
        wait_for_ui(page, "!activePoll")

    try:
        page.goto(ORIGIN + "/#" + TOKEN)
        wait_for_ui(page, "typeof state !== 'undefined' && state && window.ExperienceUI")
        open_archived_panel(page, "tcp")
        wait_for_ui(page, "view === 'friends' && document.querySelector('.room-tcp')")
        guidance = page.locator(".friends-panels").text_content()
        assert "Vanilla через Steam" in guidance and "Правила входа Minecraft сохраняются" in guidance, guidance
        assert not any(text in guidance for text in ("Для друзей Steam", "Пригласить друзей", "Shift + Tab", "s-…-….steam")), guidance
        assert page.evaluate("""peer => {
          const value = roomExchangeValue();
          return value?.capability.provider === 'authenticated-fixture' && value.capability.available === true &&
            value.peers.length === 1 && value.peers[0].id === peer && value.peers[0].available === true;
        }""", PEER), "Controlled M3 peer did not survive the production decoder and freshness checks"
        assert not page.locator(".room-tcp").evaluate("el => el.open") and not api.actions
        check("collapsed-no-side-effects")
        page.locator(".room-tcp > summary").click()
        page.locator('[data-tcp-peer="' + RUN + '"]').select_option(PEER)
        page.locator('[data-tcp-action="grant"]').click()
        wait_for_ui(page, "document.querySelector('[data-tcp-action=revoke]') && !document.querySelector('[data-tcp-action=revoke]').disabled")
        check("explicit-peer-grant")
        page.locator('[data-tcp-action="connect"]').click()
        wait_for_ui(page, "document.querySelector('.room-tcp code') && !document.querySelector('[data-tcp-action=disconnect]').disabled")
        assert page.locator(".room-tcp code").inner_text() == "127.0.0.1:35432"
        assert "Сетевая игра → Прямое подключение" in page.locator(".room-tcp").inner_text()
        assert not any(row["action"] == "play" for row in api.actions)
        check("manual-address-no-launch")
        api.tcp["connections"][0]["phase"] = "tcp-connected"
        poll()
        assert page.locator(".room-tcp").evaluate("el => el.open"), "Polling collapsed an open TCP panel"
        assert page.locator('[data-tcp-peer="' + RUN + '"]').input_value() == PEER
        assert page.locator('[data-tcp-guest="' + TARGET + '"]').input_value() == GUEST
        check("tcp-state-not-game-acceptance")
        for language in ("de", "ar"):
            api.language = language
            page.evaluate("refresh()")
            wait_for_ui(page, "!activePoll")
            if not page.locator(".room-tcp").evaluate("el => el.open"):
                page.locator(".room-tcp > summary").click()
            if not page.locator(".room-capabilities").evaluate("el => el.open"):
                page.locator(".room-capabilities > summary").click()
            assert page.locator("html").get_attribute("dir") == ("rtl" if language == "ar" else "ltr")
            if language == "ar":
                assert page.locator(".room-tcp code").evaluate("el => getComputedStyle(el).direction") == "ltr"
            check("language-" + language)
        page.locator('[data-tcp-action="disconnect"]').click()
        wait_for_ui(page, "!document.querySelector('[data-tcp-action=disconnect]')")
        check("explicit-disconnect")
        page.locator('[data-tcp-action="revoke"]').click()
        wait_for_ui(page, "!document.querySelector('[data-tcp-action=revoke]')")
        page.locator('[data-tcp-action="close"]').click()
        wait_for_ui(page, "!document.querySelector('[data-tcp-action=close]')")
        check("revoke-and-close")
        assert [row["action"] for row in api.actions] == ["roomTcpGrant", "roomTcpConnect", "roomTcpDisconnect", "roomTcpRevoke", "roomTcpClose"], api.actions
        return {"case": label, "result": "PASS", "checks": checks, "screenshots": screenshots, "actions": api.actions}
    except Exception as error:
        page.screenshot(path=str(output / (label + "-failure.png")))
        return {"case": label, "result": "FAIL", "checks": checks, "screenshots": screenshots,
                "error": str(error), "traceback": traceback.format_exc(), "pageErrors": errors, "cspErrors": csp, "apiErrors": api.errors}
    finally:
        context.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("artifacts/room-tcp-ui"))
    parser.add_argument("--profile", choices=("development", "stable"), default="development")
    parser.add_argument("--browser", default=next((shutil.which(name) for name in ("chromium", "google-chrome", "chromium-browser") if shutil.which(name)), None))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    files = ("main.py", "ui/index.html", "ui/app.js", "ui/style.css", "ui/room-tcp.js", "ui/room-tcp.css",
             "ui/room-capabilities.js", "ui/i18n-extra.js", "tools/smoke_room_tcp_ui.py", "tools/smoke_ui_browser.py")
    report = {"format": "BlockHarborRoomTcpUI/1", "coverage": "Archived controls mounted in a test-only host after checking the hidden route. Production HTML/CSS/JS/CSP with controlled API; CSS/DPR emulation.",
              "liveSteam": "NOT_RUN", "gameMain": "NOT_RUN", "twoPC": "NOT_RUN", "nativeDPI": "NOT_RUN", "platform": sys.platform,
              "productProfile": args.profile, "roomFeaturesEnabled": True,
              "sourceHashes": {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in files}, "cases": []}
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as driver:
            browser = driver.chromium.launch(executable_path=args.browser, headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
            report["browser"] = browser.version
            try:
                for width, height, dpr in ((1280, 720, 1), (640, 360, 2)):
                    result = run_case(browser, args.output, width, height, dpr, product_profile=args.profile)
                    report["cases"].append(result)
                    print(result["result"] + ": " + result["case"], flush=True)
            finally:
                browser.close()
    except Exception as error:
        report["failure"] = {"error": str(error), "traceback": traceback.format_exc()}
    report["result"] = "PASS" if len(report["cases"]) == 2 and all(row["result"] == "PASS" for row in report["cases"]) else "FAIL"
    (args.output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    raise SystemExit(0 if report["result"] == "PASS" else 1)


if __name__ == "__main__":
    main()
