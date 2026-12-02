"""Production Home activity rendering and polling with deterministic API history.

Checks responsive 20/10/5-column geometry, all five flame thresholds, selected
build markers versus a global streak, midnight and launch updates without a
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
        self.streak = 100
        self.available = True
        self.empty = False
        self.poll_profile = None
        self.history = {
            "profile-a": {self.today - timedelta(days=offset) for offset in range(0, 100, 2)},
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
            "streakDays": self.streak, "playedToday": self.today in all_days,
            "totalDays": len(all_days),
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


def layout(page, expected_columns):
    result = page.evaluate("""() => {
      const get = selector => document.querySelector(selector);
      const rect = el => {const r=el.getBoundingClientRect(); return {left:r.left,top:r.top,right:r.right,bottom:r.bottom,width:r.width,height:r.height};};
      const widget=get('.play-activity'), days=get('.play-activity__days');
      const squares=[...days.children].map(el=>({date:el.dataset.date,played:el.dataset.played,
        label:el.getAttribute('aria-label'),title:el.title,current:el.getAttribute('aria-current'),...rect(el)}));
      const rows={}; for(const square of squares) {const key=Math.round(square.top*10)/10; rows[key]=(rows[key]||0)+1;}
      return {hero:rect(get('.hero')),actions:rect(get('.hero-body > .actions')),widget:rect(widget),
        calendar:rect(get('.play-activity__calendar')),counter:rect(get('.play-activity__streak')),
        rows:Object.values(rows),squares,overflow:widget.scrollWidth>widget.clientWidth+1};
    }""")
    assert len(result["squares"]) == 20, result
    assert result["rows"] == [expected_columns] * (20 // expected_columns), result
    assert result["widget"]["top"] >= result["actions"]["bottom"] + 12, result
    assert not result["overflow"], result
    for square in result["squares"]:
        assert square["title"] == square["label"] and "2026" in square["label"], square
        assert abs(square["width"] - square["height"]) <= 1 and square["width"] >= 8, square
        assert square["left"] >= result["hero"]["left"] and square["right"] <= result["hero"]["right"], square
        assert square["top"] >= result["hero"]["top"] and square["bottom"] <= result["hero"]["bottom"], square
    assert result["counter"]["right"] <= result["widget"]["right"] + 1, result
    assert sum(square["current"] == "date" for square in result["squares"]) == 1, result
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
        poll(page, api)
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
    # A real launch poll changes just the read-only calendar. Preserve the
    # scene, focused action and other page nodes, without /api/state traffic.
    api.history[api.active].discard(api.today)
    api.streak = 99
    poll(page, api)
    assert page.locator('.play-activity__day[aria-current="date"]').get_attribute("data-played") == "false"
    page.locator('[data-act="play"]').focus()
    page.evaluate("window.__activityHero=document.querySelector('.hero'); window.__activityScene=document.querySelector('#harborScene'); window.__activityFocus=document.activeElement")
    reads = sum(row["path"] == "/api/state" for row in api.requests)
    api.history[api.active].add(api.today)
    api.streak = 100
    poll(page, api)
    assert page.locator('.play-activity__day[aria-current="date"]').get_attribute("data-played") == "true"
    assert page.locator(".play-activity__count").get_attribute("data-streak") == "100"
    assert page.evaluate("window.__activityHero===document.querySelector('.hero') && window.__activityScene===document.querySelector('#harborScene') && window.__activityFocus===document.activeElement")
    assert sum(row["path"] == "/api/state" for row in api.requests) == reads
    yesterday = api.today
    api.today += timedelta(days=1)
    poll(page, api)
    current = page.locator('.play-activity__day[aria-current="date"]')
    assert current.get_attribute("data-date") == api.today.isoformat()
    assert current.get_attribute("data-played") == "false"
    assert page.locator('.play-activity__day[data-date="' + yesterday.isoformat() + '"]').get_attribute("data-played") == "true"
    assert page.locator(".play-activity__count").get_attribute("data-streak") == "100", "A partial current day must not reset yesterday's series"
    assert sum(row["path"] == "/api/state" for row in api.requests) == reads
    api.history[api.active].add(api.today)
    api.streak = 101
    poll(page, api)
    assert current.get_attribute("data-played") == "true"
    assert page.locator(".play-activity__count").get_attribute("data-streak") == "101"
    return {"launchPoll": True, "midnightPoll": True, "heroPreserved": True, "stateReads": 0}


def check_build_switch(page, api):
    original = page.locator(".play-activity__days").inner_html()
    streak = page.locator(".play-activity__count").get_attribute("data-streak")
    page.locator('aside [data-view="builds"]').click()
    page.locator('[data-pick="profile-b"]').click()
    settle(page)
    assert api.active == "profile-b"
    page.locator('aside [data-view="home"]').click()
    page.locator(".play-activity__days").wait_for()
    settle(page)
    assert page.locator(".play-activity__days").inner_html() != original
    assert page.locator(".play-activity__count").get_attribute("data-streak") == streak
    assert "играл в другой сборке" in page.locator('.play-activity__day[aria-current="date"]').get_attribute("title")
    # A job response for the former active build must not overwrite the new
    # build's calendar when windows change the selected profile concurrently.
    previous = page.locator(".play-activity").inner_html()
    api.poll_profile, api.streak = "profile-a", 200
    poll(page, api)
    assert page.locator(".play-activity").inner_html() == previous
    api.poll_profile, api.streak = None, int(streak)
    return {"selectedBuildChanged": True, "globalSeriesRetained": True, "staleProfileIgnored": True}


def check_unavailable_and_theme(page, api, output, label):
    before = len(notifications(api))
    api.available = False
    poll(page, api)
    assert page.locator(".play-activity--unavailable").inner_text() == "История дней временно недоступна"
    assert page.locator(".play-activity__count, .play-activity__day").count() == 0
    api.available = True
    poll(page, api)
    assert page.locator(".play-activity__day").count() == 20
    api.preferences.update(themeColor="#eef2f3", surfaceColor="#dce6eb", textColor="#24333a", accentColor="#287f71")
    page.evaluate("refresh()")
    settle(page)
    result = page.evaluate("""() => ({
      text:getComputedStyle(document.querySelector('.play-activity__count')).color,
      body:getComputedStyle(document.body).color,
      played:getComputedStyle(document.querySelector('.play-activity__day.is-played')).backgroundColor,
      unplayed:getComputedStyle(document.querySelector('.play-activity__day:not(.is-played)')).backgroundColor,
      inlineStyles:document.querySelectorAll('.play-activity [style]').length,
    })""")
    assert result["text"] == result["body"] and result["played"] != result["unplayed"], result
    assert result["inlineStyles"] == 0, result
    page.locator(".play-activity").scroll_into_view_if_needed()
    page.screenshot(path=str(output / (label + "-light.png")))
    api.empty = True
    page.evaluate("refresh()")
    settle(page)
    assert page.locator(".play-activity").count() == 0, "A welcome screen without builds must not invent a build calendar"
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
                for width, height, scale, columns in ((1440, 900, 1, 20), (900, 720, 1, 10), (620, 760, 1, 5), (1280, 720, 2, 5), (360, 720, 1, 5)):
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
                        page.locator(".play-activity__days").wait_for()
                        settle(page)
                        assert not notifications(api), notifications(api)
                        case["stage"] = "layout"
                        case["layout"] = layout(page, columns)
                        assert len(page.locator(".play-activity__day.is-played").all()) == 10
                        if width == 360:
                            assert case["layout"]["counter"]["top"] >= case["layout"]["calendar"]["bottom"], case["layout"]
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
