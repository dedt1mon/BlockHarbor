"""Production Home activity rendering and polling with deterministic API history.

Checks responsive counter layout, all five flame thresholds, selected
build totals and independent streaks, midnight and launch updates without a
page refresh, unavailable recovery and theme colors under the production CSP.
Real Minecraft observation and durable day semantics have backend unit tests.
"""
from __future__ import annotations

import argparse
import copy
from datetime import date, timedelta
import json
import math
from pathlib import Path
import shutil
import sys
import traceback
from urllib.parse import urlsplit

from smoke_ui_browser import FixtureAPI, ORIGIN, TOKEN, geometry, settle, wait_for_ui


class ActivityAPI(FixtureAPI):
    def __init__(self):
        super().__init__()
        self.today = date(2026, 12, 2)
        self.active = self.profile["id"]
        self.streak = 10
        self.available = True
        self.empty = False
        self.poll_profile = None
        self.earlier = {self.today - timedelta(days=offset) for offset in range(120, 200, 2)}
        self.history = {
            "profile-a": {self.today - timedelta(days=offset) for offset in range(self.streak)} | self.earlier,
            "profile-b": {self.today - timedelta(days=offset) for offset in range(1, 100, 2)},
        }

    def activity(self, profile=None):
        if not self.available:
            return {"available": False}
        selected = profile or self.active
        all_days = set().union(*self.history.values())
        dates = [self.today - timedelta(days=offset) for offset in range(19, -1, -1)]
        return {
            "available": True, "today": self.today.isoformat(), "profileId": selected,
            "days": [{"date": day.isoformat(), "played": day in self.history[selected],
                      "anyPlayed": day in all_days} for day in dates],
            "streakDays": self.streak if selected == "profile-a" else 0,
            "playedToday": self.today in self.history[selected],
            "totalDays": len(self.history[selected]),
        }

    def state(self):
        result = super().state()
        result.update(active=self.active, playActivity=self.activity())
        if self.empty:
            result.update(profiles=[], active="", contents={})
        return result

    def action(self, data):
        if data["action"] == "select":
            assert data["id"] in self.history
            self.actions.append(copy.deepcopy(data))
            self.active = data["id"]
            return {"ok": True}
        return super().action(data)

    def route(self, route):
        if urlsplit(route.request.url).path == "/api/job":
            self.job["playActivity"] = self.activity(self.poll_profile)
        super().route(route)


def notifications(api):
    return [row for row in api.actions if row["action"] == "experienceNotify"]


def poll(page, api):
    wait_for_ui(page, "!activePoll")
    before = len(notifications(api))
    page.evaluate("tick(true)")
    settle(page)
    assert len(notifications(api)) == before, {
        "message": "An automatic activity poll must not emit a notification",
        "notifications": notifications(api)[before:],
    }


def layout(page, stacked):
    result = page.evaluate("""() => {
      const rect = selector => {
        const r=document.querySelector(selector).getBoundingClientRect();
        return {left:r.left,top:r.top,right:r.right,bottom:r.bottom,width:r.width,height:r.height};
      };
      const widget=document.querySelector('.play-activity');
      return {hero:rect('.hero'),play:rect('.play-controls'),widget:rect('.play-activity'),
        total:rect('.play-activity__total'),counter:rect('.play-activity__streak'),
        overflow:widget.scrollWidth>widget.clientWidth+1};
    }""")
    assert not page.locator('.play-activity__days, .play-activity__day, .hero .tag em, .hero [data-act="addons"]').count()
    assert page.locator('.hero .tag [aria-hidden=true]').inner_text() == "·"
    assert not result["overflow"], result
    hero, widget, play = (result[key] for key in ("hero", "widget", "play"))
    if stacked:
        assert widget["top"] >= play["bottom"] + 12 and abs(widget["left"]-play["left"]) <= 1, result
    else:
        assert widget["left"] >= play["right"] + 12, result
        assert abs((widget["top"]+widget["bottom"]) - (play["top"]+play["bottom"])) <= 2, result
    for box in (widget, result["total"], result["counter"]):
        assert box["left"] >= hero["left"] and box["right"] <= hero["right"], result
        assert box["top"] >= hero["top"] and box["bottom"] <= hero["bottom"], result
    assert result["counter"]["right"] <= widget["right"] + 1, result
    assert result["total"]["right"] <= result["counter"]["left"] or result["total"]["bottom"] <= result["counter"]["top"], result
    geometry(page)
    return result


def check_flames(page, api):
    observations = []
    for streak, color, rgb in (
        (9, None, None), (10, "orange", "rgb(245, 158, 11)"),
        (25, "red", "rgb(239, 68, 68)"), (50, "blue", "rgb(59, 130, 246)"),
        (75, "purple", "rgb(168, 85, 247)"), (100, "green", "rgb(34, 197, 94)"),
    ):
        api.streak = streak
        api.history[api.active] = {api.today - timedelta(days=offset) for offset in range(streak)} | api.earlier
        poll(page, api)
        assert page.locator(".play-activity__total [data-total]").inner_text() == str(len(api.history[api.active]))
        assert page.locator(".play-activity__count").get_attribute("data-streak") == str(streak)
        flame = page.locator(".play-activity__flame")
        if color:
            assert flame.count() == 1
            assert flame.get_attribute("class").endswith("--" + color)
            assert flame.evaluate("el=>getComputedStyle(el).color") == rgb
            assert "пламя" in flame.get_attribute("aria-label")
        else:
            assert flame.count() == 0
        observations.append({"days": streak, "color": color, "rgb": rgb})
    return observations


def check_live_days(page, api):
    # A real launch poll changes just the two counters. Preserve the
    # scene, focused action and other page nodes, without /api/state traffic.
    api.history[api.active].discard(api.today)
    api.streak = 99
    poll(page, api)
    total = page.locator(".play-activity__total [data-total]")
    initial = int(total.inner_text())
    assert page.locator(".play-activity__flame--purple").count() == 1
    page.locator('[data-act="play"]').focus()
    page.evaluate("window.__activityHero=document.querySelector('.hero'); window.__activityScene=document.querySelector('#harborScene'); window.__activityFocus=document.activeElement")
    reads = sum(row["path"] == "/api/state" for row in api.requests)
    api.history[api.active].add(api.today)
    api.streak = 100
    poll(page, api)
    assert int(total.inner_text()) == initial + 1
    assert page.locator(".play-activity__flame--green").count() == 1
    assert page.locator(".play-activity__count").get_attribute("data-streak") == "100"
    assert page.evaluate("window.__activityHero===document.querySelector('.hero') && window.__activityScene===document.querySelector('#harborScene') && window.__activityFocus===document.activeElement")
    assert sum(row["path"] == "/api/state" for row in api.requests) == reads
    api.today += timedelta(days=1)
    poll(page, api)
    assert int(total.inner_text()) == initial + 1
    assert page.locator(".play-activity__count").get_attribute("data-streak") == "100", "A partial current day must not reset yesterday's series"
    assert sum(row["path"] == "/api/state" for row in api.requests) == reads
    api.history[api.active].add(api.today)
    api.streak = 101
    poll(page, api)
    assert int(total.inner_text()) == initial + 2
    assert page.locator(".play-activity__count").get_attribute("data-streak") == "101"
    return {"launchPoll": True, "midnightPoll": True, "heroPreserved": True, "stateReads": 0}


def check_build_switch(page, api):
    original = page.locator(".play-activity__stats").inner_html()
    previous_total = page.locator(".play-activity__total [data-total]").inner_text()
    streak = page.locator(".play-activity__count").get_attribute("data-streak")
    page.locator('aside [data-view="builds"]').click()
    page.locator('[data-pick="profile-b"]').click()
    # A narrow row's center may be over the editable name. Allow its
    # single-click delay to elapse before checking the selected build.
    wait_for_ui(page, "state.active === 'profile-b'")
    settle(page)
    assert api.active == "profile-b"
    page.locator('aside [data-view="home"]').click()
    page.locator(".play-activity__stats").wait_for()
    settle(page)
    assert page.locator(".play-activity__stats").inner_html() != original
    assert page.locator(".play-activity__total [data-total]").inner_text() == str(len(api.history[api.active])) != previous_total
    assert streak == "101" and page.locator(".play-activity__count").get_attribute("data-streak") == "0"
    assert page.locator(".play-activity__flame").count() == 0
    # A job response for the former active build must not overwrite the new
    # build's counters when windows change the selected profile concurrently.
    previous = page.locator(".play-activity").inner_html()
    api.poll_profile, api.streak = "profile-a", 200
    poll(page, api)
    assert page.locator(".play-activity").inner_html() == previous
    api.poll_profile, api.streak = None, int(streak)
    return {"selectedBuildChanged": True, "perBuildSeries": True, "staleProfileIgnored": True}


def check_unavailable_and_theme(page, api, output, label):
    before = len(notifications(api))
    api.available = False
    poll(page, api)
    assert page.locator(".play-activity--unavailable").inner_text() == "История дней временно недоступна"
    assert page.locator(".play-activity__count, .play-activity__day").count() == 0
    api.available = True
    poll(page, api)
    assert page.locator(".play-activity__total [data-total]").inner_text() == str(len(api.history[api.active]))
    api.preferences.update(themeColor="#eef2f3", surfaceColor="#dce6eb", textColor="#24333a", accentColor="#287f71")
    page.evaluate("refresh()")
    settle(page)
    result = page.evaluate("""() => ({
      text:getComputedStyle(document.querySelector('.play-activity__count')).color,
      hero:getComputedStyle(document.querySelector('.hero h2')).color,
      transparent:[...document.querySelectorAll('.play-activity, .play-activity__stats, .play-activity__total, .play-activity__streak')].every(el=>{
        const css=getComputedStyle(el);
        return css.backgroundColor==='rgba(0, 0, 0, 0)' && css.borderWidth==='0px' && css.boxShadow==='none';
      }),
      inlineStyles:document.querySelectorAll('.play-activity [style]').length,
    })""")
    assert result["transparent"], result
    assert result["text"] == result["hero"], result
    assert result["inlineStyles"] == 0, result
    page.locator(".play-activity").scroll_into_view_if_needed()
    page.screenshot(path=str(output / (label + "-light.png")))
    api.empty = True
    page.evaluate("refresh()")
    settle(page)
    assert page.locator(".play-activity").count() == 0, "A welcome screen without builds must not invent counters"
    assert len(notifications(api)) == before, notifications(api)[before:]
    return {"unavailableRecovery": True, "theme": result, "emptyWelcome": True}


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("/tmp/blockharbor-ui-activity"))
    parser.add_argument("--browser", default=next((shutil.which(name) for name in ("google-chrome", "chromium", "chromium-browser") if shutil.which(name)), None))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    from playwright.sync_api import sync_playwright
    report = {"coverage": __doc__, "cases": []}
    try:
        with sync_playwright() as driver:
            browser = driver.chromium.launch(executable_path=args.browser, headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
            report["browser"] = browser.version
            try:
                for width, height, scale, stacked in ((1440, 900, 1, False), (900, 720, 1, False), (620, 760, 1, False), (1280, 720, 2, False), (360, 720, 1, True)):
                    label = f"{width}x{height}-{int(scale * 100)}pct"
                    case = {"label": label, "result": "FAIL", "stage": "start"}
                    report["cases"].append(case)
                    context = browser.new_context(viewport={"width": math.floor(width / scale), "height": math.floor(height / scale)}, device_scale_factor=scale, reduced_motion="reduce")
                    page, api = context.new_page(), ActivityAPI()
                    errors = []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.route("**/*", api.route)
                    page.add_init_script("""window.__pendingRequests=0; window.__activityPolicy=[];
                      addEventListener('securitypolicyviolation', e=>window.__activityPolicy.push(e.violatedDirective));
                      const original=fetch; window.fetch=async (...args)=>{window.__pendingRequests++;
                      try{return await original(...args);}finally{window.__pendingRequests--;}};""")
                    try:
                        page.goto(ORIGIN + "/#" + TOKEN)
                        page.locator(".play-activity__stats").wait_for()
                        settle(page)
                        assert not notifications(api), notifications(api)
                        case["stage"] = "layout"
                        case["layout"] = layout(page, stacked)
                        assert page.locator(".play-activity__label").all_inner_texts() == ["Дни в этой сборке", "Всего", "Подряд"]
                        assert page.locator(".play-activity__total [data-total]").inner_text() == "50"
                        page.locator(".play-activity").scroll_into_view_if_needed()
                        page.screenshot(path=str(args.output / (label + "-home.png")))
                        case["stage"] = "flames"
                        case["flames"] = check_flames(page, api)
                        case["stage"] = "live-days"
                        case["live"] = check_live_days(page, api)
                        case["stage"] = "build-switch"
                        case["builds"] = check_build_switch(page, api)
                        case["stage"] = "unavailable-and-theme"
                        case["states"] = check_unavailable_and_theme(page, api, args.output, label)
                        assert not page.evaluate("window.__activityPolicy"), page.evaluate("window.__activityPolicy")
                        assert not errors and not api.errors, {"javascript": errors, "api": api.errors}
                        case["result"] = "PASS"
                        print("PASS: play activity " + label, flush=True)
                    except Exception as error:
                        case.update(error=str(error), traceback=traceback.format_exc())
                        page.screenshot(path=str(args.output / (label + "-FAIL.png")))
                        print("FAIL: play activity " + label + " / " + case["stage"] + ": " + str(error), flush=True)
                    finally:
                        case.update(javascriptErrors=errors, apiErrors=api.errors)
                        context.close()
            finally:
                browser.close()
    finally:
        (args.output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if not report["cases"] or any(case["result"] != "PASS" for case in report["cases"]):
        raise SystemExit("Play activity browser checks failed; see " + str(args.output / "report.json"))


if __name__ == "__main__":
    main()
