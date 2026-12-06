"""Optional production Steam controls under the real UI and CSP, with local fixtures.

No Steam helper, real account, invitation or Minecraft process is created.
The public release gate and two-client acceptance remain disabled/NOT_RUN.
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

from smoke_ui_browser import FixtureAPI, ORIGIN, TOKEN, UI, geometry, wait_for_ui


GENERATION = "a" * 32
FRIEND_ID = "76561198012345678"
INVITE_A = "fixture_invitation_A_123456789"
INVITE_B = "fixture_invitation_B_123456789"
NAMES = {"ru": "Комната Steam", "ja": "Steam ルーム", "ar": "غرفة Steam"}


class SteamRoomAPI(FixtureAPI):
    """An internal capability fixture, never a release-policy override."""
    def __init__(self, language):
        super().__init__()
        self.language = language
        self.runtime = True
        self.racing_notification = False
        self.profile.update(name="Vanilla · 日本語 · العربية", version="1.21.1", loader="vanilla")
        self.steam_actions = []
        self.room = {"state": "idle", "revision": 1, "sessionGeneration": GENERATION,
                     "role": "none", "profileId": "", "profileName": "", "contextReady": False,
                     "relayStatus": "unknown", "friends": [], "invites": [], "peers": [],
                     "canHost": True, "canAccept": True, "canRefreshFriends": True, "canClose": False,
                     "canReconnect": False, "error": "", "twoClientAcceptance": "NOT_RUN"}

    def state(self):
        snapshot = super().state()
        snapshot["language"] = self.language
        snapshot["steam"].update(runtimeAvailable=self.runtime, room=copy.deepcopy(self.room))
        return snapshot

    def publish(self, **changes):
        self.room.update(copy.deepcopy(changes))
        self.room["revision"] += 1
        idle = self.room["role"] == "none" and self.room["state"] in {"idle", "peer-closed", "context-blocked", "error"}
        self.room.update(canHost=idle, canAccept=idle,
                         canReconnect=self.room["state"] == "peer-closed" and bool(self.room["invites"]),
                         canClose=self.room["state"] not in {"idle", "disabled"})
        for friend in self.room["friends"]:
            friend["canInvite"] = self.room["state"] == "hosting"
        for invite in self.room["invites"]:
            invite["canAccept"] = idle
        return {"ok": True, "room": copy.deepcopy(self.room)}

    def action(self, data):
        action = data.get("action", "")
        if action not in {"steamState", "steamFriends", "steamHost", "steamInvite", "steamAccept",
                          "steamDismiss", "steamRejoin", "steamRevoke", "steamClose"}:
            return super().action(data)
        assert self.runtime, "Public release gate must not submit Steam runtime actions"
        self.steam_actions.append(copy.deepcopy(data))
        if action == "steamState":
            assert set(data) == {"action"}
            return {"ok": True, "room": copy.deepcopy(self.room)}
        assert data["expectedRevision"] == self.room["revision"]
        assert data["sessionGeneration"] == self.room["sessionGeneration"]
        required = {"steamFriends": set(), "steamHost": {"id"}, "steamInvite": {"friendId"},
                    "steamAccept": {"token", "id"}, "steamDismiss": {"token"}, "steamRejoin": {"token", "id"},
                    "steamRevoke": {"peerId"}, "steamClose": set()}[action]
        assert set(data) == {"action", "expectedRevision", "sessionGeneration"} | required
        if action == "steamFriends":
            return self.publish(contextReady=True, relayStatus="checking", state="idle",
                                friends=[{"id": FRIEND_ID, "name": "Friend 日本語 صديق <safe>", "canInvite": False}])
        if action == "steamHost":
            assert data["id"] == self.profile["id"] and self.room["contextReady"]
            return self.publish(state="waiting-lan", role="host", profileId=data["id"], profileName=self.profile["name"])
        if action == "steamInvite":
            assert self.room["state"] == "hosting" and data["friendId"] == FRIEND_ID
            return self.publish(peers=[{"id": FRIEND_ID, "name": "Friend 日本語 صديق <safe>", "state": "invited", "canRevoke": True}])
        if action == "steamRevoke":
            assert self.room["role"] == "host" and data["peerId"] == FRIEND_ID
            return self.publish(peers=[])
        if action in {"steamAccept", "steamRejoin", "steamDismiss"}:
            assert any(row["token"] == data["token"] for row in self.room["invites"])
            remaining = [row for row in self.room["invites"] if row["token"] != data["token"]]
            if action == "steamDismiss":
                return self.publish(invites=remaining)
            assert data["id"] == self.profile["id"] and self.room["role"] == "none"
            if action == "steamRejoin":
                assert self.room["state"] == "peer-closed"
            return self.publish(state="joining", role="guest", invites=[], profileId=data["id"], profileName=self.profile["name"])
        if action == "steamClose":
            return self.publish(state="idle", role="none", invites=[], peers=[], profileId="", profileName="",
                                sessionGeneration=f"{self.room['revision']:032x}")
        raise AssertionError("Unhandled Steam room fixture action")

    def route(self, route):
        if urlsplit(route.request.url).path != "/api/job":
            return super().route(route)
        try:
            assert route.request.headers.get("authorization") == "Bearer " + TOKEN
            assert route.request.method == "GET"
            self.requests.append({"path": "/api/job", "query": {}})
            route.fulfill(json={**self.job, "notificationUnread": self.unread,
                                "notificationLatest": self.latest, "steamRoom": copy.deepcopy(self.room)})
        except Exception as error:
            self.errors.append(str(error))
            route.fulfill(status=500, json={"error": "Fixture request failed"})


def room_geometry(page):
    geometry(page)
    result = page.locator("[data-steam-room]").evaluate("""el => {
      const issues = [], box = el.getBoundingClientRect();
      for (const node of el.querySelectorAll('button, select, .panel, li')) {
        const r = node.getBoundingClientRect();
        if (r.width <= 0 || r.left < box.left - 1 || r.right > box.right + 1)
          issues.push('control outside room: ' + node.tagName);
        if (node.matches('button,select') && r.height < 36) issues.push('short control');
        if (node.matches('button') && node.scrollWidth > node.clientWidth + 1) issues.push('clipped button text');
      }
      const panels = [...el.querySelectorAll(':scope > .panel')].map(node => node.getBoundingClientRect());
      for (let a=0; a<panels.length; a++) for (let b=a+1; b<panels.length; b++) {
        const p=panels[a], q=panels[b];
        if (Math.min(p.right,q.right)-Math.max(p.left,q.left)>1 && Math.min(p.bottom,q.bottom)-Math.max(p.top,q.top)>1)
          issues.push('overlapping panels');
      }
      return {issues, direction:getComputedStyle(el).direction, columns:getComputedStyle(el).gridTemplateColumns};
    }""")
    assert not result["issues"], result
    return result


def poll_room(page, fixture):
    # Use the application's existing poll path, without racing an automatic
    # heartbeat or injecting snapshots directly into the controller.
    wait_for_ui(page, "!activePoll")
    page.evaluate("() => tick()")
    wait_for_ui(page, "revision => state.steam.room.revision === revision", arg=fixture.room["revision"])


def run_cases(browser, output):
    """May be reused by the existing CI browser job without starting a second browser."""
    output.mkdir(parents=True, exist_ok=True)
    report = {"schema": 1, "coverage": "Production Steam room UI and CSP with deterministic authenticated API fixtures",
              "twoClientAcceptance": "NOT_RUN", "liveSteamTested": False, "cases": [], "failures": [],
              "uiSha256": hashlib.sha256((UI / "steam-room.js").read_bytes()).hexdigest()}
    for language in ("ru", "ja", "ar"):
        for width, height in ((1366, 768), (640, 360)):
            context = browser.new_context(viewport={"width": width, "height": height}, reduced_motion="reduce")
            page, fixture, javascript = context.new_page(), SteamRoomAPI(language), []
            page.on("pageerror", lambda error: javascript.append(str(error)))
            page.route("**/*", fixture.route)
            label = f"{language}-{width}x{height}"
            try:
                page.goto(ORIGIN + "/#" + TOKEN)
                wait_for_ui(page, "typeof state !== 'undefined' && state && window.SteamRoomUI")
                assert not fixture.steam_actions, "Startup must not connect to Steam"
                page.locator('aside [data-view="friends"]').click()
                assert page.locator("#steamRoomTitle").inner_text() == NAMES[language]
                assert not fixture.steam_actions, "Opening Friends must not connect or accept invites"
                assert page.locator('[data-steam-action="host"]').is_disabled()
                page.locator('[data-steam-action="friends"]').click()
                wait_for_ui(page, "document.querySelector('[data-steam-action=host]')?.disabled === false")
                assert [row["action"] for row in fixture.steam_actions] == ["steamFriends"]
                page.locator('[data-steam-action="host"]').click()
                wait_for_ui(page, "document.querySelector('[data-steam-action=close]')?.disabled === false")
                assert fixture.room["state"] == "waiting-lan"
                fixture.publish(state="hosting", relayStatus="available")
                poll_room(page, fixture)
                page.locator("#steamRoomFriend").wait_for(state="visible")
                assert page.locator('[data-steam-action="invite"]').is_disabled()
                page.locator("#steamRoomFriend").focus()
                page.locator("#steamRoomFriend").select_option(label="Friend 日本語 صديق <safe>")
                assert page.locator("#steamRoomFriend").evaluate("el => document.activeElement === el"), "Friend selection lost keyboard focus"
                page.locator('[data-steam-action="invite"]').click()
                wait_for_ui(page, "document.querySelector('[data-steam-action=revoke]')?.disabled === false")
                assert fixture.steam_actions[-1]["action"] == "steamInvite"
                assert fixture.steam_actions[-1]["friendId"] == FRIEND_ID
                layout = room_geometry(page)
                assert layout["direction"] == ("rtl" if language == "ar" else "ltr")
                page.screenshot(path=str(output / (label + "-host.png")), full_page=True)
                page.locator('[data-steam-action="revoke"]').click()
                wait_for_ui(page, "!document.querySelector('[data-steam-action=revoke]')")
                page.locator('[data-steam-action="close"]').click()
                wait_for_ui(page, "document.querySelector('[data-steam-action=host]')?.disabled === false")

                # Offer arrival is passive, even with an overlay join intent.
                fixture.publish(invites=[{"token": INVITE_A, "fromName": "First <friend>", "expiresInSeconds": 120, "canAccept": True, "joinRequested": True},
                                         {"token": INVITE_B, "fromName": "Second friend", "expiresInSeconds": 120, "canAccept": True}])
                before = len(fixture.steam_actions)
                poll_room(page, fixture)
                accepts = page.locator('[data-steam-action="accept"]')
                assert accepts.count() == 2
                first_key = accepts.first.get_attribute("data-steam-key")
                accepts.first.focus()
                fixture.publish(invites=list(reversed(fixture.room["invites"])))
                poll_room(page, fixture)
                assert page.evaluate("document.activeElement?.dataset.steamKey") == first_key
                assert len(fixture.steam_actions) == before
                html = page.locator("[data-steam-room]").inner_html()
                for private in (FRIEND_ID, INVITE_A, INVITE_B, fixture.room["sessionGeneration"], "127.0.0.1", "480", "AppID", "SDK"):
                    assert private not in html, "Private or developer-only value appeared in the player UI"
                room_geometry(page)
                page.screenshot(path=str(output / (label + "-invites.png")), full_page=True)
                page.locator(f'[data-steam-action="accept"][data-steam-key="{first_key}"]').press("Enter")
                wait_for_ui(page, "document.querySelector('[data-steam-action=close]')?.disabled === false")
                assert fixture.steam_actions[-1]["action"] == "steamAccept"
                assert fixture.steam_actions[-1]["token"] == INVITE_A
                assert fixture.steam_actions[-1]["id"] == fixture.profile["id"]
                fixture.publish(state="launching")
                poll_room(page, fixture)
                labels = page.evaluate("lang => lang === 'ru' ? SteamRoomUI.messages : SteamRoomUI.translations[lang]", language)
                assert page.locator('.steam-room-status [role="status"]').inner_text() == labels["launching"]
                assert labels["joined"] not in page.locator("[data-steam-room]").inner_text()
                fixture.publish(state="joined")  # A controlled positive game receipt, never a real two-PC result.
                poll_room(page, fixture)
                assert page.locator('.steam-room-status [role="status"]').inner_text() == labels["joined"]
                room_geometry(page)
                page.screenshot(path=str(output / (label + "-receipt-fixture.png")), full_page=True)
                fixture.publish(state="peer-closed", role="none", invites=[])
                poll_room(page, fixture)
                assert page.locator('[data-steam-action="rejoin"]').count() == 0
                fixture.publish(invites=[{"token": INVITE_B, "fromName": "Second friend", "expiresInSeconds": 60, "canAccept": True}])
                poll_room(page, fixture)
                page.locator('[data-steam-action="rejoin"]').click()
                wait_for_ui(page, "document.querySelector('[data-steam-action=close]')?.disabled === false")
                assert fixture.steam_actions[-1]["action"] == "steamRejoin"
                page.locator('[data-steam-action="close"]').click()
                wait_for_ui(page, "document.querySelector('[data-steam-action=host]')?.disabled === false")
                page.locator('[data-steam-action="refresh"]').click()
                wait_for_ui(page, "document.querySelector('[data-steam-room]')?.getAttribute('aria-busy') === 'false'")
                assert fixture.steam_actions[-1]["action"] == "steamState"

                fixture.runtime = False
                before = len(fixture.steam_actions)
                page.evaluate("() => refresh()")
                assert page.locator(".steam-release-blocked").is_visible()
                assert page.locator("[data-steam-room]").count() == 0
                assert len(fixture.steam_actions) == before
                assert not fixture.errors, fixture.errors
                assert not javascript, javascript
                report["cases"].append({"language": language, "viewport": [width, height], "result": "PASS", "layout": layout,
                                        "actions": [row["action"] for row in fixture.steam_actions]})
                print(f"PASS: Steam room UI {label}; local fixture only", flush=True)
            except Exception as failure:
                report["failures"].append({"case": label, "error": str(failure), "traceback": traceback.format_exc(),
                                           "javascript": javascript, "api": fixture.errors})
                page.screenshot(path=str(output / (label + "-FAIL.png")), full_page=True)
                print(f"FAIL: Steam room UI {label}: {failure}", flush=True)
            finally:
                context.close()
    (output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    assert not report["failures"], f"Steam room UI cases failed; see {output / 'report.json'}"
    return report


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("artifacts/steam-room-ui"))
    parser.add_argument("--browser", default=next((shutil.which(name) for name in ("chromium", "google-chrome", "chromium-browser") if shutil.which(name)), None))
    args = parser.parse_args()
    from playwright.sync_api import sync_playwright
    with sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=args.browser, headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
        try:
            run_cases(browser, args.output)
        finally:
            browser.close()


if __name__ == "__main__":
    main()
