"""Production UI browser checks with deterministic local API fixtures.

Run with an installed Chromium and `python -m pip install playwright`.
The 24 combinations emulate usable CSS viewport size and device pixel ratio;
they do not claim native Windows DPI or actual Minecraft launch coverage.
All production HTML, scripts and styles are loaded without an external network.
"""
from __future__ import annotations

import argparse
import ast
import copy
import hashlib
import io
import json
import math
import mimetypes
from pathlib import Path
import shutil
import sys
import time
import traceback
from urllib.parse import parse_qs, urlsplit

from smoke_ui_layout import FIXTURE, ROOT, UI, production_styles

sys.path.insert(0, str(ROOT))
from launcher.catalog_sources import describe as describe_sources
from launcher import skins

RESOLUTIONS = ((1280, 720), (1366, 768), (1920, 1080), (2560, 1440), (3440, 1440), (3840, 2160))
SCALES = (1, 1.25, 1.5, 2)
ORIGIN = "http://blockharbor.test"
TOKEN = "ui-audit-fixture-token"
LONG_NAME = "Сборка с длинным названием — исследование мира и совместная игра"
SETTINGS_CASES = {(1920, 1080, 1), (1280, 720, 2)}


def production_content_security_policy():
    """Use the server's actual policy, without importing/starting the launcher."""
    tree = ast.parse((ROOT / "main.py").read_text(encoding="utf-8"))
    policies = [ast.literal_eval(node.args[1]) for node in ast.walk(tree)
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "send_header" and len(node.args) >= 2
                and isinstance(node.args[0], ast.Constant)
                and node.args[0].value == "Content-Security-Policy"]
    assert len(policies) == 1, "Expected one production HTTP content security policy"
    policy = policies[0]
    assert "style-src 'self';" in policy and "'unsafe-inline'" not in policy
    return policy


PRODUCTION_CSP = production_content_security_policy()


class FixtureAPI:
    def __init__(self, origin=ORIGIN):
        self.origin = origin
        self.errors = []
        self.actions = []
        self.requests = []
        self.reads = []
        self.window_events = []
        self.window_maximized = False
        self.racing_notification = True
        self.preview_error = ""
        self.preferences = {"theme": "dark", "accent": "green", "scale": 100, "reducedMotion": True}
        self.steam_auto_start = True
        self.skin_sharing_enabled = True
        self.general_settings = {"mode": "local", "clientId": "", "memory": "auto"}
        self.player_values = {"nickname": "Player", "realName": "", "model": "classic", "skin": False}
        self.profile_revisions = {}
        self.profile_writes = []
        self.skin_png = None
        self.settings_revisions = {}
        self.notifications = [{"id": 1, "created": 1770000000, "message": "Срок действия ссылки на сборку истёк. Сборка автоматически удалена с сервера", "level": "info", "read": False}]
        self.notification_keys = set()
        self.job = {"id": "", "busy": False, "ok": True, "message": "", "gameRunning": False, "localGameRunning": False, "runningProfiles": [], "gameExit": None, "launcherCount": 1}
        self.profile = {"id": "profile-a", "name": LONG_NAME, "version": "1.20.1", "loader": "fabric", "favorite": False, "description": "Описание " * 18}
        self.rows = [{"name": "example-long-file-name-" + str(i) + ".jar", "title": "Дополнение " + str(i), "description": "Описание установленного дополнения", "version": "1.0.0", "size": 1024, "enabled": True} for i in range(12)]
        self.contents = {"mods": self.rows, "shaderpacks": [], "resourcepacks": []}
        self.job_counter = 0

    @property
    def unread(self):
        return sum(not item["read"] for item in self.notifications)

    @property
    def latest(self):
        return copy.deepcopy(max(self.notifications, key=lambda item: item["id"], default=None))

    def state(self):
        return {"appVersion": "audit", "capabilities": {"communitySharing": False}, "profiles": [self.profile, {**self.profile, "id": "profile-b", "name": "Вторая сборка", "loader": "quilt"}],
                "deletedProfiles": [], "active": self.profile["id"], "contents": self.contents,
                "experience": {"preferences": copy.deepcopy(self.preferences), "notificationUnread": self.unread, "notificationLatest": self.latest},
                "notificationUnread": self.unread, "notificationLatest": self.latest, "steamAutoStart": self.steam_auto_start,
                "skinSharingEnabled": self.skin_sharing_enabled,
                "uninstall": {"available": False, "reason": "Мастер удаления доступен в установленной версии для Windows."},
                "steam": {"supported": True, "installed": True, "canEnable": False, "canContinue": True,
                          "twoClientAcceptance": "NOT_RUN", "message": "Готово"},
                "skinNetwork": {"supported": True}, "skinSupport": True, "canUseFabricSkin": False, **self.player_values,
                "account": "", "memory": 4096 if self.general_settings["memory"] == "auto" else int(self.general_settings["memory"]),
                "autoMemory": self.general_settings["memory"] == "auto", "distanceSettings": True, "recommendedMemory": 4096,
                "clientId": self.general_settings["clientId"], "versions": ["1.20.1", "1.21.1"],
                "job": {**self.job, "notificationUnread": self.unread}, "mode": self.general_settings["mode"], "gameRunning": False, "gameExit": None, "localGameRunning": False, "runningProfiles": [], "launcherCount": 1}

    def mod_conflicts(self, pid, refresh=False):
        """Known-compatible fixture metadata; never infer real JAR compatibility."""
        snapshot = self.state()
        profile = next(row for row in snapshot["profiles"] if row["id"] == pid)
        rows = snapshot["contents"].get("mods", []) if snapshot["active"] == pid else []
        enabled = [row for row in rows if row.get("enabled", True) and not row["name"].endswith(".disabled")]
        signature = [pid, profile["version"], profile["loader"], [(row["name"], row.get("size"), row.get("enabled", True)) for row in rows]]
        return {"profile": copy.deepcopy(profile), "revision": hashlib.sha256(json.dumps(signature).encode()).hexdigest(),
                "status": "clear", "conflicts": [], "warnings": [], "required": [],
                "summary": {"active": len(enabled), "disabled": len(rows) - len(enabled), "checked": len(enabled),
                            "described": len(enabled), "unknown": 0, "missing": 0, "conflicts": 0, "warnings": 0, "partial": False},
                "notice": "Проверка основана на метаданных включённых модов."}

    def feature(self, action):
        assert not action.startswith("community"), "Disabled sharing requested feature: " + action
        if action == "experienceFonts":
            return {"families": ["Arial", "DejaVu Sans", "Inter", "Times New Roman"]}
        if action == "experienceNotifications":
            return {"items": copy.deepcopy(list(reversed(self.notifications))), "unread": self.unread, "lastId": max((item["id"] for item in self.notifications), default=0)}
        if action == "experienceState":
            return {"wardrobe": [], "preferences": copy.deepcopy(self.preferences), "notificationUnread": self.unread, "notificationLatest": self.latest}
        if action == "experienceGallery":
            return {"images": [{"name": "Длинное-название-скриншота-" + str(i) + ".png", "image": "a" * 64, "token": "token-" + str(i), "modified": 1770000000, "size": 1024} for i in range(6)], "trash": [], "total": 6, "limit": 200}
        if action == "careState":
            return {"contents": self.contents, "snapshots": [], "history": [], "retention": {"count": 10, "budgetMiB": 1024}, "recoveryBytes": 0, "autoWorldBackup": True}
        if action == "careWorlds":
            return {"worlds": [{"name": LONG_NAME, "size": 1024, "lastPlayed": 1770000000}]}
        if action == "buildErrors":
            return {"groups": [], "lastId": 0, "limit": 50}
        if action == "packVersions":
            return {"title": "Сборка", "description": "Описание выпуска.", "versions": [
                {"id": "test-version", "type": "release", "number": "1.0", "minecraft": ["1.20.1"], "loaders": ["fabric"]}]}
        if action == "packSearch":
            return {"hits": [{"id": "pack-" + str(i), "title": "Большая сборка " + str(i), "description": "Описание " * 40, "author": "Автор", "downloads": 1000, "icon": ""} for i in range(8)], "total": 8, "limit": 20, "offset": 0}
        if action == "updateState":
            return {"current": "audit", "channel": "stable", "autoEnabled": False, "available": False, "windows": True, "checkedAt": 1770000000, "transfers": {"tasks": []}, "trust": "Проверка контрольной суммы"}
        raise AssertionError("Unexpected feature: " + action)

    def action(self, data):
        self.actions.append(copy.deepcopy(data))
        action = data["action"]
        assert not action.startswith("community"), "Disabled sharing requested action: " + action
        if action == "fitWindow":
            assert len(data["marker"]) == 24
            return {"attached": True, "customChrome": True, "maximized": self.window_maximized}
        if action == "windowControl":
            assert data["command"] in {"downloads", "minimize", "maximize", "close", "move"}
            assert len(data["marker"]) == 24
            if data["command"] == "maximize":
                self.window_maximized = not self.window_maximized
            return {"ok": True, "maximized": self.window_maximized}
        if action == "openDownloads":
            return {"ok": True}
        if action in {"saveDiagnostics", "saveSkin"}:
            if action == "saveDiagnostics":
                assert isinstance(data["text"], str)
            return {"ok": True, "saved": True, "message": "Файл сохранён в «Загрузки»."}
        if action == "experienceResetPreferences":
            self.preferences.update(theme="dark", accent="green", themeColor="#101516", surfaceColor="#192021",
                                    accentColor="#c5f478", textColor="#f1f3ec", scale=100, reducedMotion=False)
            return {"ok": True}
        if action == "experiencePreferences":
            for key in ("theme", "accent", "themeColor", "surfaceColor", "accentColor", "textColor", "detailColors", "scale", "fontFamily", "reducedMotion", "checkUpdatesOnStart"):
                if key in data:
                    self.preferences[key] = copy.deepcopy(data[key])
            return {"ok": True}
        if action == "settings":
            session, revision = data.get("settingsSession"), data.get("settingsRevision")
            assert isinstance(session, str) and type(revision) is int
            assert set(data) <= {"action", "settingsSession", "settingsRevision", "mode", "clientId", "memory", "steamAutoStart", "skinSharingEnabled"}
            saved_revision = self.settings_revisions.get(session, 0)
            if revision > saved_revision:
                if "steamAutoStart" in data:
                    assert type(data["steamAutoStart"]) is bool
                    self.steam_auto_start = data["steamAutoStart"]
                if "skinSharingEnabled" in data:
                    assert type(data["skinSharingEnabled"]) is bool
                    self.skin_sharing_enabled = data["skinSharingEnabled"]
                for key in self.general_settings:
                    if key in data:
                        self.general_settings[key] = data[key]
                self.settings_revisions[session] = revision
            saved = {**self.general_settings, "steamAutoStart": self.steam_auto_start, "skinSharingEnabled": self.skin_sharing_enabled}
            return {"ok": True, "settingsRevision": max(revision, saved_revision),
                    "settings": {key: value for key, value in saved.items() if key in data}}
        if action == "experienceDownloadScreenshot":
            assert data["id"] == self.profile["id"]
            assert any(row["name"] == data["name"] and row["token"] == data["token"]
                       for row in self.feature("experienceGallery")["images"])
            return {"ok": True, "name": data["name"],
                    "message": "Скриншот сохранён в «Загрузки»: " + data["name"]}
        if action == "experienceNotify":
            assert data["message"] and data["level"] in {"info", "success", "error"}
            assert data["eventKey"], "A UI outcome must have an idempotency key"
            if data["eventKey"] not in self.notification_keys:
                self.notification_keys.add(data["eventKey"])
                identifier = max((item["id"] for item in self.notifications), default=0) + 1
                self.notifications.append({"id": identifier, "created": 1770000000 + identifier,
                                           "message": data["message"], "level": data["level"], "read": False})
            return {"ok": True, "unread": self.unread, "latest": self.latest}
        if action == "experienceReadNotifications":
            through = data["throughId"]
            self.reads.append(through)
            if self.racing_notification:
                self.racing_notification = False
                self.notifications.append({"id": 2, "created": 1770000001, "message": "Новое событие после открытия истории", "level": "success", "read": False})
            for item in self.notifications:
                if item["id"] <= through:
                    item["read"] = True
            return {"ok": True, "unread": self.unread, "lastId": max(item["id"] for item in self.notifications)}
        if action == "experienceClearNotifications":
            self.notifications.clear()
            return {"ok": True, "unread": 0}
        if action == "installModrinth":
            self.job_counter += 1
            items = data.get("items") or [data]
            self.job = {**self.job, "id": "batch-" + str(self.job_counter), "kind": "catalog-install", "profileId": data["id"], "busy": True, "ok": True, "message": "Проверяем дополнения", "cancellable": True, "cancelRequested": False,
                        "items": [{**item, "version":item.get("version") or "stable-1", "title": "Дополнение " + item["project"], "status": "queued", "error": ""} for item in items], "reviews": []}
            # The backend starts a fresh job; earlier outcomes never carry over.
            for key in ("review", "warnings", "cancelled"):
                self.job.pop(key, None)
            return {"job": self.job["id"]}
        if action == "cancelCatalogInstall":
            assert data["job"] == self.job["id"]
            self.job["cancelRequested"] = True
            for item in self.job["items"]:
                if item["status"] not in {"installed", "already_installed"}:
                    item["status"] = "cancelled"
            self.job.update(busy=False, ok=False, message="Операция отменена")
            return {"ok": True, "cancelRequested": True}
        if action == "select":
            return {"ok": True}
        raise AssertionError("Unexpected action: " + action)

    def route(self, route):
        request = route.request
        url = urlsplit(request.url)
        path = url.path
        query = parse_qs(url.query)
        self.requests.append({"path": path, "query": query})
        first = lambda key, default="": query.get(key, [default])[0]
        try:
            if url.netloc != urlsplit(self.origin).netloc:
                raise AssertionError("Unexpected external request: " + request.url)
            if path.startswith("/api/media/"):
                route.fulfill(body=(UI / "icon.png").read_bytes(), content_type="image/png")
                return
            if not path.startswith("/api/"):
                file = UI / (path.lstrip("/") or "index.html")
                assert file.is_file() and file.parent == UI, path
                route.fulfill(body=file.read_bytes(), content_type=mimetypes.guess_type(file.name)[0] or "text/plain",
                              headers={"Content-Security-Policy": PRODUCTION_CSP})
                return
            if path.startswith("/api/window"):
                if request.method == "POST":
                    self.window_events.append(copy.deepcopy(request.post_data_json))
                result = {"ok": True}
            else:
                assert request.headers.get("authorization") == "Bearer " + TOKEN, "Missing local API authentication"
                if path == "/api/state":
                    result = self.state()
                elif path == "/api/mod-conflicts":
                    assert request.method == "GET" and first("refresh") in {"0", "1"}
                    result = self.mod_conflicts(first("id"), first("refresh") == "1")
                elif path == "/api/job":
                    result = {**self.job, "notificationUnread": self.unread, "notificationLatest": self.latest}
                elif path == "/api/feature":
                    result = self.feature(first("action"))
                elif path == "/api/action":
                    result = self.action(request.post_data_json)
                elif path in {"/api/skin-preview", "/api/preview"}:
                    raw = request.post_data_buffer if path == "/api/skin-preview" else self.skin_png
                    preview = io.BytesIO()
                    skins.skin_preview(raw, first("model", "classic")).save(preview, format="PNG")
                    route.fulfill(body=preview.getvalue(), content_type="image/png")
                    return
                elif path == "/api/profile":
                    parameters = {key: values[0] for key, values in parse_qs(url.query, keep_blank_values=True).items()}
                    assert request.method == "POST" and parameters["skinDestination"] == "profile"
                    assert set(parameters) <= {"skinDestination", "profileSession", "profileRevision", "nickname", "realName", "model"}
                    session, revision = parameters["profileSession"], int(parameters["profileRevision"])
                    previous = self.profile_revisions.get(session, 0)
                    values = {key: parameters[key] for key in ("nickname", "realName", "model") if key in parameters}
                    raw = request.post_data_buffer
                    if revision > previous:
                        for key in ("nickname", "realName"):
                            if key in values and (key == "nickname" or values[key]):
                                values[key] = skins.validate_nickname(values[key])
                        if raw:
                            values["model"] = values.get("model", self.player_values["model"])
                            self.skin_png = skins.appearance_skin(raw, values["model"])
                            values["skin"] = True
                        self.player_values.update(values)
                        self.profile_revisions[session] = revision
                        self.profile_writes.append({**values, "profileRevision": revision, "bytes": len(raw or b"")})
                    result = {"ok": True, "profileRevision": max(previous, revision),
                              "profile": {key: self.player_values[key] for key in values}, "ignored": revision <= previous}
                elif path == "/api/datapacks/worlds":
                    result = {"id": self.profile["id"], "profile": copy.deepcopy(self.profile),
                              "worlds": [], "targetLabel": "", "sharedPacks": [], "warnings": [],
                              "running": False, "runningReason": ""}
                elif path == "/api/catalog/filters":
                    result = {"sort": {"relevance": "По релевантности", "downloads": "По загрузкам"},
                              "groups": [{"id": "category", "name": "Категория", "mode": "include",
                                          "options": [{"id": "optimization", "name": "Оптимизация"},
                                                      {"id": "utility", "name": "Утилиты"}]}], "dependencies": False}
                elif path == "/api/catalog/sources":
                    result = describe_sources(self.profile, first("kind", "mods"), first("q"))
                elif path == "/api/catalog/search":
                    source = first("source", "all")
                    if source == "all":
                        source = "github"  # Search results carry their concrete origin.
                    hits = [{"id": "mod-" + str(i), "title": "Совместимое дополнение " + str(i), "description": "Очень длинное описание " * 20, "source": source, "sourceTitle": "Источник", "author": "Автор", "downloads": 100 + i, "recommendedVersion": "stable-1", "compatibility": "release-metadata"} for i in range(12)]
                    result = {"hits": [*hits, hits[0]], "offset": 0, "limit": 20, "total": 40, "totalIsEstimate": True, "verified": True}
                elif path == "/api/catalog/check":
                    data = request.post_data_json if request.method == "POST" else {"items": [{"project": first("project"), "version": first("version"), "kind": first("kind"), "source": first("source", "all")} ]}
                    items = [{**item, "version": item.get("version") or "stable-1"} for item in data["items"]]
                    available = [item for item in items if item["project"] != self.preview_error]
                    result = {"items": available, "selected": [{**item, "installed": False, "error": "Внешний каталог временно недоступен" if item["project"] == self.preview_error else ""} for item in items], "blocked": not available, "partial": len(available) < len(items), "required": [], "optional": [], "conflicts": [], "warnings": []}
                elif path == "/api/catalog/versions":
                    result = {"versions": [{"id": "beta-2", "name": "Новый тестовый выпуск", "number": "2.0-beta", "type": "beta", "published": "2026-02-01T00:00:00Z", "filename": "example-beta.jar", "size": 1024, "installed": False},
                                           {"id": "stable-1", "name": "Стабильный выпуск", "number": "1.0", "type": "release", "published": "2026-01-01T00:00:00Z", "filename": "example.jar", "size": 1024, "installed": False}]}
                else:
                    raise AssertionError("Unexpected API: " + path)
            route.fulfill(json=result)
        except Exception as error:
            self.errors.append(str(error))
            route.fulfill(status=500, json={"error": str(error)})


def open_archived_panel(page, panel):
    """Verify the shipped navigation first, then exercise retained modules in an isolated test host.

    The launcher no longer offers a Friends page. No product script or HTML is
    patched. Only these mock-transport scenarios mount the old panel functions.
    """
    assert panel in ("exchange", "join", "appearance", "snapshots", "tcp")
    assert not page.locator('[data-view="friends"]').count()
    if not page.evaluate("Boolean(window.__roomTestHost)"):
        assert not page.locator(".friends-panels, .room-tcp, .room-join, .room-exchange, .run-snapshots").count()
        assert not page.locator('script[src="/room-tcp.js"], script[src="/friend-connect.js"]').count()
        assert page.evaluate("""() => {
          const current = view, before = navigationRequest;
          navigate('friends');
          return view === current && navigationRequest === before && current !== 'friends';
        }""")
        if panel == "tcp":
            # The retired TCP client is not loaded in a normal launcher window.
            page.add_style_tag(url=ORIGIN + "/room-tcp.css")
            page.add_script_tag(url=ORIGIN + "/room-tcp.js")
            page.evaluate("""() => {
              RoomTcpUI.configure({act, notice, getExchange: () => roomExchangeValue(), schedule: schedulePoll,
                onExchange: reply => acceptRoomExchangeState(reply, performance.now())});
              acceptRoomTcpState(state, RoomTcpUI.begin());
            }""")
        page.evaluate("""panel => {
          const renderLauncher = render;
          window.__roomTestHost = panel;
          render = () => {
            if (view !== "friends") return renderLauncher();
            const body = {
              exchange: () => '<div data-room-exchange-root>' + roomExchangePanel() + '</div>',
              join: () => '<div data-room-join-root>' + roomJoinPanel() + '</div>' +
                          '<div data-room-exchange-root>' + roomExchangePanel() + '</div>',
              appearance: () => '<div data-room-appearance-root>' + roomAppearancePanel(true) + '</div>',
              snapshots: () => '',
              tcp: () => '<div data-room-tcp-root>' + RoomTcpUI.render() + '</div>' +
                         RoomCapabilitiesUI.render(state.roomCapabilities),
            }[panel]();
            const snapshots = panel === "snapshots" ? head("M1", homeBuildPicker()) + runSnapshotsPanel() : '';
            document.querySelector('#view').innerHTML = snapshots +
              '<div class="friends-panels">' + body + '</div>';
          };
        }""", panel)
    assert page.evaluate("window.__roomTestHost") == panel
    page.evaluate("""() => {
      navigationRequest++;
      view = 'friends';
      render();
      document.querySelector('main').scrollTop = 0;
    }""")


def wait_for_ui(page, expression, *, arg=None, timeout=30000):
    """Poll a trusted test predicate without Playwright's in-page eval.

    wait_for_function's injected poller evaluates its source with eval, which
    the production script-src correctly refuses. Direct CDP evaluation keeps
    that policy enabled for application code and inline styles. All callers
    need only completion, not a returned JSHandle; truthiness stays in JS so
    DOM nodes, objects and arrays retain their browser meaning.
    """
    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

    deadline = time.monotonic() + timeout / 1000
    predicate = """async arg => {
      const candidate = (""" + expression + """);
      return Boolean(await (typeof candidate === 'function' ? candidate(arg) : candidate));
    }"""
    while True:
        if page.evaluate(predicate, arg):
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise PlaywrightTimeoutError(
                f"Timed out after {timeout} ms waiting for UI predicate: {expression}")
        # This bounded poll also lets the sync API service routed HTTP requests.
        page.wait_for_timeout(min(50, remaining * 1000))


def settle(page):
    wait_for_ui(page, "window.__pendingRequests === 0")
    page.evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")


def assert_no_batch_results(page):
    assert page.locator("[data-batch-open], .batch-toggle, .batch-panel, [data-batch-hide], [data-batch-cancel]").count() == 0
    assert page.locator("[data-download-details]").is_hidden(), "Catalog progress still opens a results dialog"


def assert_catalog_progress(page, completed, total):
    assert_no_batch_results(page)
    assert not page.locator("#dialog").evaluate("el => el.open")
    progress = page.locator("#downloadProgress progress")
    assert progress.is_visible()
    assert progress.evaluate("el => [el.value, el.max]") == [completed, total]
    assert page.locator("[data-download-summary]").inner_text() == f"Обработано дополнений: {completed} из {total}"


def assert_background_install(page):
    """Accepted catalog work stays at the bottom center of the game panel."""
    wait_for_ui(page, "!document.querySelector('#dialog').open")
    page.locator("#downloadProgress").wait_for(state="visible")
    assert page.locator("[data-download-title]").inner_text() == "Установка дополнений"
    assert_no_batch_results(page)
    assert page.locator("#notice").is_hidden(), "A background job restored a popup notice"
    bounds = page.locator("#downloadProgress").evaluate("""el => {
      const rect = el.getBoundingClientRect();
      const main = document.querySelector('main').getBoundingClientRect();
      return {left: rect.left, top: rect.top, right: innerWidth - rect.right,
        bottom: innerHeight - rect.bottom, width: rect.width, height: rect.height,
        center: (rect.left + rect.right) / 2, mainCenter: (main.left + main.right) / 2,
        mainLeft: main.left, mainRight: main.right, mainWidth: main.width, edge: rect.right,
        position: getComputedStyle(el).position};
    }""")
    assert bounds["position"] == "fixed" and bounds["width"] > 0 and bounds["height"] > 0, bounds
    assert bounds["left"] >= -1 and bounds["top"] >= -1, "Download progress leaves the viewport: " + str(bounds)
    assert abs(bounds["center"] - bounds["mainCenter"]) <= 2 and -1 <= bounds["bottom"] <= 40, "Download progress is not centered at the bottom of the game panel: " + str(bounds)
    assert bounds["left"] >= bounds["mainLeft"] + 17 and bounds["edge"] <= bounds["mainRight"] - 17, "Download progress covers the sidebar or leaves its panel: " + str(bounds)
    assert bounds["width"] <= bounds["mainWidth"] - 35, bounds
    dock = page.locator("#downloadProgress")
    assert dock.evaluate("el => getComputedStyle(el).backgroundColor === 'rgba(0, 0, 0, 0)' && getComputedStyle(el).boxShadow === 'none'")
    toggle = dock.locator("[data-download-toggle]")
    def grip_position(expanded):
        dock.evaluate("""el => Promise.all(el.getAnimations({subtree:true})
            .filter(a => a instanceof CSSTransition).map(a => a.finished.catch(() => {})))""")
        position = toggle.evaluate("""el => {
          const r = el.getBoundingClientRect(), s = getComputedStyle(el, '::before');
          const body = document.getElementById(el.getAttribute('aria-controls'));
          return {center: r.x + r.width / 2, top: r.top, bottom: r.bottom, edge: innerHeight - r.bottom,
            contentTop: body.getBoundingClientRect().top, inert: body.inert,
            background: getComputedStyle(el).backgroundColor,
            mainMargin: parseFloat(getComputedStyle(document.querySelector("main")).marginBlockEnd),
            stroke: parseFloat(s.width) / parseFloat(s.height), height: r.height,
            clickable: document.elementFromPoint(r.x+r.width/2, r.y+r.height/2)?.closest('button') === el};
        }""")
        assert abs(position["center"] - bounds["mainCenter"]) <= 2, position
        assert position["clickable"] and position["height"] >= 24 and position["stroke"] > 5, position
        assert position["background"] == "rgba(0, 0, 0, 0)" and position["mainMargin"] == 0, position
        assert toggle.get_attribute("aria-expanded") == str(expanded).lower()
        assert position["inert"] != expanded and dock.locator("progress").is_visible() == expanded
        if expanded:
            assert position["bottom"] <= position["contentTop"] + 1, position
        else:
            assert 0 <= position["edge"] <= 12, position
        return position["top"]

    top = grip_position(True)
    toggle.click()
    assert grip_position(False) > top
    toggle.click()
    assert abs(grip_position(True) - top) <= 1


def sharing_disabled(page, api):
    assert page.evaluate("state.capabilities.communitySharing === false")
    assert page.locator("[data-pack-share], [data-pack-publish], [data-pack-community], [data-pack-community-retry], [data-pack-community-page], .community-results, .community-page-host, .community-file-share, [data-pack-receive]").count() == 0, "Disabled sharing still has UI controls"
    assert not [row for row in api.requests if any(value.startswith("community") for value in row["query"].get("action", []))], "Disabled sharing still reads the registry"
    assert not [row for row in api.actions if row["action"].startswith("community")], "Disabled sharing still mutates publications"


def geometry(page, dialog=False):
    errors = page.evaluate("""(dialog) => {
      const errors = [];
      const main = document.querySelector('main');
      if (main.scrollWidth > main.clientWidth + 1) errors.push('main horizontal overflow ' + main.scrollWidth + '/' + main.clientWidth);
      if (document.documentElement.scrollWidth > innerWidth + 1) errors.push('document horizontal overflow');
      if (dialog) {
        const d = document.querySelector('#dialog'), r = d.getBoundingClientRect();
        if (!d.open || r.left < -1 || r.right > innerWidth + 1 || r.top < -1 || r.bottom > innerHeight + 1) errors.push('dialog outside viewport ' + JSON.stringify(r));
        if (d.scrollWidth > d.clientWidth + 1) errors.push('dialog horizontal overflow');
        const body = document.querySelector('#dialogBody');
        if (body.scrollWidth > body.clientWidth + 1) errors.push('dialog content horizontal overflow ' + body.scrollWidth + '/' + body.clientWidth);
        const notice = d.querySelector(':scope > #notice:not([hidden])');
        if (notice) {
          const n = notice.getBoundingClientRect(), b = body.getBoundingClientRect();
          if (n.top < b.bottom - 1) errors.push('dialog notice overlaps its content');
          if (n.bottom > r.bottom + 1 || n.right > r.right + 1) errors.push('dialog notice outside dialog');
        }
        const close = document.querySelector('#dialogClose').getBoundingClientRect();
        if (close.top < r.top || close.bottom > r.bottom || close.right > r.right) errors.push('close control inaccessible');
      }
      return errors;
    }""", dialog)
    assert not errors, "; ".join(errors)


def controls_fixture(page, css):
    page.bring_to_front()
    page.set_content('<!doctype html><html lang="ru"><meta charset="utf-8"><style>' + css + '</style><body class="reduced-motion">' + FIXTURE + '</body></html>')
    wait_for_ui(page, "document.body.dataset.layoutResult")
    assert page.locator("body").get_attribute("data-layout-result") == "PASS", page.locator("body").get_attribute("data-layout-errors")


def settings_field(page, session, selector, output, stem):
    """Measure actual text fragments, including the control's UA shadow tree."""
    field = page.locator(selector)
    field.scroll_into_view_if_needed()
    field.evaluate("el => el.blur()")
    settle(page)
    field.screenshot(path=str(output / (stem + ".png")))
    expected = field.evaluate("el => el.tagName === 'SELECT' ? el.selectedOptions[0].label : (el.value || el.placeholder)")
    assert expected and field.is_enabled(), selector + " has no enabled, readable value"
    # captureSnapshot excludes UA text in current Chromium. The legacy command
    # explicitly includes it; missing fragments are a failure, not a CSS fallback.
    snapshot = session.send("DOMSnapshot.getSnapshot", {
        "computedStyleWhitelist": ["visibility", "opacity", "overflow-x", "overflow-y",
                                  "border-left-width", "border-right-width", "border-top-width", "border-bottom-width",
                                  "padding-left", "padding-right", "padding-top", "padding-bottom"],
        "includeUserAgentShadowTree": True,
    })
    nodes, layouts = snapshot["domNodes"], snapshot["layoutTreeNodes"]
    layout_by_node = {entry["domNodeIndex"]: entry for entry in layouts}
    parents = {child: index for index, node in enumerate(nodes) for child in node.get("childNodeIndexes", [])}
    host_id = field.get_attribute("id")
    host = next(index for index, node in enumerate(nodes)
                if any(attr["name"] == "id" and attr["value"] == host_id for attr in node.get("attributes", [])))

    def style(index):
        style_index = layout_by_node.get(index, {}).get("styleIndex")
        return {} if style_index is None else {p["name"]: p["value"] for p in snapshot["computedStyles"][style_index]["properties"]}

    def px(styles, name):
        return float(styles.get(name, "0px").removesuffix("px"))

    def ancestors(index):
        while index in parents:
            index = parents[index]
            yield index

    def rect(box):
        return {"left": box["x"], "top": box["y"], "right": box["x"] + box["width"], "bottom": box["y"] + box["height"]}

    control = rect(layout_by_node[host]["boundingBox"])
    css = style(host)
    content = {
        "left": control["left"] + px(css, "border-left-width") + px(css, "padding-left"),
        "right": control["right"] - px(css, "border-right-width") - px(css, "padding-right"),
        "top": control["top"] + px(css, "border-top-width") + px(css, "padding-top"),
        "bottom": control["bottom"] - px(css, "border-bottom-width") - px(css, "padding-bottom"),
    }
    candidates = []
    for index, layout in layout_by_node.items():
        if host not in set(ancestors(index)) or expected not in layout.get("layoutText", ""):
            continue
        lineage = [index, *ancestors(index)]
        if any(style(parent).get("visibility") in {"hidden", "collapse"} or style(parent).get("opacity") == "0" for parent in lineage):
            continue
        fragments = [part for part in layout.get("inlineTextNodes", [])
                     if part["boundingBox"]["width"] > 0 and part["boundingBox"]["height"] > 0]
        if not fragments:
            continue
        boxes = [rect(part["boundingBox"]) for part in fragments]
        text = {"left": min(b["left"] for b in boxes), "right": max(b["right"] for b in boxes),
                "top": min(b["top"] for b in boxes), "bottom": max(b["bottom"] for b in boxes)}
        if text["bottom"] > control["top"] and text["top"] < control["bottom"]:
            candidates.append((index, layout, fragments, text))
    metrics = {"selector": selector, "expected": expected, "control": control, "content": content, "candidates": len(candidates)}
    errors = []
    if not candidates:
        errors.append("No rendered UA text fragments for the selected value")
    else:
        index, layout, fragments, text = min(candidates, key=lambda item: abs(item[3]["top"] + item[3]["bottom"] - control["top"] - control["bottom"]))
        prefix = layout["layoutText"].split(expected, 1)[0]
        start = len(prefix.encode("utf-16-le")) // 2
        required, offset = set(), start
        for character in expected:
            length = len(character.encode("utf-16-le")) // 2
            if not character.isspace():
                required.update(range(offset, offset + length))
            offset += length
        covered = {position for part in fragments for position in range(part["startCharacterIndex"], part["startCharacterIndex"] + part["numCharacters"])}
        if not required <= covered:
            errors.append("Rendered fragments omit characters from the expected value")
        if text["left"] < content["left"] - 1 or text["right"] > content["right"] + 1 or text["top"] < content["top"] - 1 or text["bottom"] > content["bottom"] + 1:
            errors.append("Text is clipped by the field content box or the reserved arrow area")
        center_offset = (text["top"] + text["bottom"] - control["top"] - control["bottom"]) / 2
        if abs(center_offset) > 2:
            errors.append("Text is not vertically centered: " + str(round(center_offset, 3)) + " CSS px")
        clips = []
        for parent in ancestors(index):
            parent_layout = layout_by_node.get(parent)
            if not parent_layout:
                continue
            parent_css = style(parent)
            axes = [axis for axis in ("x", "y") if parent_css.get("overflow-" + axis) in {"auto", "scroll", "hidden", "clip"}]
            if not axes:
                continue
            clip = rect(parent_layout["boundingBox"])
            clip["left"] += px(parent_css, "border-left-width")
            clip["right"] -= px(parent_css, "border-right-width")
            clip["top"] += px(parent_css, "border-top-width")
            clip["bottom"] -= px(parent_css, "border-bottom-width")
            clips.append({"node": nodes[parent]["nodeName"], "axes": axes, "bounds": clip})
            if ("x" in axes and (text["left"] < clip["left"] - 1 or text["right"] > clip["right"] + 1)
                    or "y" in axes and (text["top"] < clip["top"] - 1 or text["bottom"] > clip["bottom"] + 1)):
                errors.append("Text exceeds a clipping ancestor: " + nodes[parent]["nodeName"])
        metrics.update(text=text, centerOffsetCssPx=center_offset, fragments=fragments, clips=clips)
    metrics["errors"] = errors
    (output / (stem + ".json")).write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    if errors:
        (output / (stem + "-snapshot.json")).write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
    assert not errors, selector + ": " + "; ".join(errors)
    return metrics


def settings_panel_geometry(page, descriptions, *, downloads=False):
    errors = page.evaluate("""({selectors, downloads}) => {
      // Language belongs to the launch card directly after its profile selector.
      // Downloads have two full-width stacked sections.
      const errors = [], panels = [...document.querySelectorAll(downloads
        ? '#settingsPanel #updatesScreen > .panel' : '#settingsPanel .settings-grid > .panel')];
      const bounds = el => el.getBoundingClientRect();
      if (panels.length !== 2) return ['Expected two settings cards'];
      const [a, b] = panels.map(bounds), wrapper = bounds(document.querySelector('#settingsPanel'));
      if (b.top < a.bottom - 1) errors.push('Stacked settings cards overlap');
      if (!downloads && !panels[1].matches('.appearance-settings')) errors.push('Appearance must follow the launch settings');
      for (const r of [a, b]) if (r.left < wrapper.left - 1 || r.right > wrapper.right + 1) errors.push('Settings card exceeds its container');
      if (!downloads) {
        const language = document.querySelector('#settingsPanel .language-setting');
        const mode = document.querySelector('#mode')?.closest('label');
        const memory = document.querySelector('#ram')?.closest('.memory-setting');
        if (!language || !panels[0].contains(language) || !language.contains(document.querySelector('#interfaceLanguage')) ||
            mode.parentElement !== language.parentElement || language.nextElementSibling !== memory) {
          errors.push('Language selector must follow the launch profile inside the launch card');
        } else {
          const row = (selector, n, fullAt) => {
            const box = panels[0].parentElement.querySelector(selector);
            const controls = Array.from(box.children).filter(c => !c.hidden).map(bounds);
            if (controls.length !== n) errors.push('Missing controls ' + selector);
            for (let i = 1; i < controls.length; i++) {
              const left = controls[i-1], right = controls[i];
              const inline = right.left > left.right || left.left > right.right;
              if (!inline && right.top < left.bottom) errors.push('Overlapping controls ' + selector);
              if (bounds(box).width >= fullAt && !inline) errors.push('Unexpected line break ' + selector);
            }
          };
          if (document.querySelector('#mode').value === 'direct') {
            const [profile, id, login, locale, ram] = ['#mode','#clientId','#authAction button','#interfaceLanguage','#ram']
              .map(s => bounds(document.querySelector(s)));
            if (!id.width || !login.width || !locale.width || !ram.width) errors.push('Missing direct auth control');
            const rtl = getComputedStyle(mode.parentElement).direction === 'rtl';
            const follows = (prev, next) => rtl ? next.right <= prev.left : next.left >= prev.right;
            if (bounds(mode.parentElement).width >= 590 && (!follows(profile, id) || !follows(id, login) ||
                Math.abs(profile.bottom - id.bottom) > 1 || Math.abs(login.bottom - id.bottom) > 1 ||
                locale.top < login.bottom || !follows(locale, ram) || Math.abs(locale.width - ram.width) > 1 ||
                Math.abs(locale.bottom - ram.bottom) > 1)) errors.push('Unexpected Microsoft layout');
          } else row('.launch-fields', 3, 590);
          if (document.querySelector('.launch-checks, #steamAutoStart, #reducedMotion'))
            errors.push('Unexpected startup or motion control');
          row('.appearance-options', 2, 350);
          if (!document.querySelector('.appearance-options > label:nth-child(2) #uiFont'))
            errors.push('Missing font selector next to scale');
        }
        if (document.querySelector('#settingsPanel > .panel.language-setting') || document.querySelectorAll('#interfaceLanguage').length !== 1)
          errors.push('Unexpected separate or duplicated language card');
      }
      for (const r of [a, b]) {
        if (Math.abs(r.left - wrapper.left) > 1 || Math.abs(r.right - wrapper.right) > 1)
          errors.push('Settings cards do not fill their container');
      }
      for (const selector of selectors) {
        const p = document.querySelector(selector);
        if (!p || !p.getClientRects().length) { errors.push('Missing description ' + selector); continue; }
        const card = p.closest('.panel'), r = bounds(p), c = bounds(card), s = getComputedStyle(card);
        const left = c.left + parseFloat(s.borderLeftWidth) + parseFloat(s.paddingLeft);
        const right = c.right - parseFloat(s.borderRightWidth) - parseFloat(s.paddingRight);
        if (Math.abs(r.left - left) > 1 || Math.abs(r.right - right) > 1) errors.push(selector + ' does not use the card inner width: ' + r.width + '/' + (right - left));
      }
      return errors;
    }""", {"selectors": descriptions, "downloads": downloads})
    assert not errors, "; ".join(errors)
    geometry(page)


def open_select_picker(page, selector, output, stem):
    control = page.locator(selector)
    control.scroll_into_view_if_needed()
    value = control.input_value()
    control.click()
    try:
        if page.evaluate("CSS.supports('appearance', 'base-select')"):
            wait_for_ui(page, "selector => document.querySelector(selector).matches(':open')", arg=selector)
            page.screenshot(path=str(output / (stem + "-picker.png")))
            options = control.locator("option")
            for option in (options.first, options.last):
                option.scroll_into_view_if_needed()
                assert option.is_visible(), selector + " picker has an inaccessible option"
                assert option.evaluate("""el => {
                  const r = el.getBoundingClientRect();
                  const range = document.createRange(); range.selectNodeContents(el);
                  const text = range.getBoundingClientRect();
                  return r.width > 0 && r.height > 0 && r.left >= -1 && r.right <= innerWidth + 1 &&
                    r.top >= -1 && r.bottom <= innerHeight + 1 && text.left >= r.left - 1 && text.right <= r.right + 1 &&
                    text.top >= r.top - 1 && text.bottom <= r.bottom + 1;
                }"""), selector + " option text exceeds the opened picker"
    finally:
        page.keyboard.press("Escape")
        settle(page)
    assert control.input_value() == value, selector + " changed on opening/Escape"


def settings_flows(page, api, output, label, results):
    """Focused visual coverage; preferences arrive through the real state API."""
    original_preferences, original_job = copy.deepcopy(api.preferences), copy.deepcopy(api.job)
    original_general = copy.deepcopy(api.general_settings)
    session = page.context.new_cdp_session(page)
    failures, passed = [], 0
    try:
        api.job = copy.deepcopy(FixtureAPI().job)
        for app_scale in (100, 85, 120):
            api.preferences["scale"] = app_scale
            api.general_settings = copy.deepcopy(FixtureAPI().general_settings)
            stem = label + "-settings-app" + str(app_scale)
            record = {"case": label, "appTextScale": app_scale, "failures": [], "screenshotsPrefix": stem}
            results.append(record)
            action_start = len(api.actions)

            def check(name, callback):
                try:
                    return callback()
                except Exception as error:
                    record["failures"].append(name + ": " + str(error))
                    page.screenshot(path=str(output / (stem + "-" + name + "-FAIL.png")))

            # app.js removes the token hash. Navigating back to /#token alone
            # can therefore keep the previous document, dialog and preferences.
            page.goto("about:blank")
            page.goto(ORIGIN + "/#" + TOKEN)
            wait_for_ui(page, """scale => typeof state !== 'undefined' &&
              state?.experience?.preferences?.scale === scale && window.ExperienceUI &&
              Math.abs(parseFloat(getComputedStyle(document.documentElement).fontSize) - 15 * scale / 100) < .01""",
                                   arg=app_scale)
            settle(page)
            assert abs(page.evaluate("parseFloat(getComputedStyle(document.documentElement).fontSize)") - 15 * app_scale / 100) < .01, "Production text scale was not applied"
            page.locator('aside [data-view="settings"]').click()
            page.locator("#settingsGeneralTab").click()
            settle(page)
            assert page.locator("#settingsGeneralTab").get_attribute("aria-selected") == "true"
            assert page.locator("#settingsPanel").get_attribute("aria-labelledby") == "settingsGeneralTab"
            check("ram-auto", lambda: settings_field(page, session, "#ram", output, stem + "-ram-auto"))
            assert len(api.actions) == action_start, "Opening settings unexpectedly saved values"
            page.locator("#mode").select_option("direct")
            assert page.locator("#advancedAuth").is_visible()
            page.locator("#ram").fill("8192")
            page.locator("#clientId").fill("12345678-1234-1234-1234-123456789abc")
            wait_for_ui(page, """state.mode === 'direct' && state.memory === 8192 &&
              state.clientId === '12345678-1234-1234-1234-123456789abc'""")
            assert page.locator("#modeHelp, #advancedAuth p").count() == 0
            check("general-layout", lambda: settings_panel_geometry(page, []))
            for selector in ("#mode", "#ram", "#clientId", "#uiScale"):
                check(selector[1:], lambda selector=selector: settings_field(page, session, selector, output, stem + "-" + selector[1:]))
            for selector in ("#mode", "#uiScale"):
                check(selector[1:] + "-picker", lambda selector=selector: open_select_picker(page, selector, output, stem + "-" + selector[1:]))
            page.evaluate("document.querySelector('main').scrollTop = 0")
            settle(page)
            page.screenshot(path=str(output / (stem + "-general.png")))
            general_failures = len(record["failures"])
            passed += not general_failures

            page.locator("#settingsDownloadsTab").click()
            settle(page)
            assert page.locator("#settingsDownloadsTab").get_attribute("aria-selected") == "true"
            assert page.locator("#settingsPanel").get_attribute("aria-labelledby") == "settingsDownloadsTab"
            wait_for_ui(page, "document.querySelector('#automaticUpdates') && !document.querySelector('#automaticUpdates').disabled")
            assert page.locator("#automaticUpdateHelp").count() == 0
            assert page.locator("#automaticUpdateSchedule").count() == 0
            assert page.locator("#automaticUpdates").get_attribute("aria-describedby") is None
            check("downloads-layout", lambda: settings_panel_geometry(page, [], downloads=True))
            page.evaluate("document.querySelector('main').scrollTop = 0")
            settle(page)
            page.screenshot(path=str(output / (stem + "-downloads.png")))
            passed += len(record["failures"]) == general_failures
            expected = {"mode": "direct", "memory": "8192",
                        "clientId": "12345678-1234-1234-1234-123456789abc"}
            assert api.general_settings == expected, "Edited settings were not autosaved"
            writes = api.actions[action_start:]
            assert writes, "Editing settings did not send an autosave"
            for write in writes:
                assert write["action"] == "settings", "Visual checks changed unrelated preferences"
                assert set(write) <= {"action", "settingsSession", "settingsRevision", *expected}, write
                assert all(write[key] == value for key, value in expected.items() if key in write), write
            record["result"] = "FAIL" if record["failures"] else "PASS"
            failures.extend("app " + str(app_scale) + "% " + message for message in record["failures"])
    finally:
        api.preferences, api.job, api.general_settings = original_preferences, original_job, original_general
        session.detach()
    return passed, failures


def check_rounded_selection(page):
    """Compare the painted highlight with the browser's real selected range."""
    page.evaluate("""() => {
      const box = document.createElement('dialog');
      box.id = "selectionProbe";
      box.innerHTML = '<div><p>Длинная строка текста для проверки</p><div></div></div><input class="field">';
      box.style.transform = 'translateY(3px)';  // Same containing block as the opening animation.
      const scroller = box.firstChild;
      scroller.style.overflow = 'auto';
      scroller.style.height = '80px';
      scroller.lastChild.style.height = '200px';
      document.body.append(box);
      box.showModal();
    }""")
    probe = page.locator("#selectionProbe")
    label = probe.locator("p").first
    mark = probe.locator(".bh-highlight > span").first

    def check_geometry():
        wait_for_ui(page, """() => {
          const range = getSelection();
          const mark = document.querySelector('#selectionProbe .bh-highlight > span');
          if (range.isCollapsed || !mark) return false;
          const rect = range.getRangeAt(0).getBoundingClientRect(), highlight = mark.getBoundingClientRect();
          return ['left','top','width','height'].every(key => Math.abs(rect[key] - highlight[key]) < 1);
        }""", timeout=2000)

    pos = label.bounding_box()
    start, y = pos["x"] + 1, pos["y"] + pos["height"] / 2
    page.mouse.move(start, y)
    page.mouse.down()
    try:
        for width in (125, 75):
            page.mouse.move(start + width, y, steps=4)
            check_geometry()
    finally:
        page.mouse.up()
    selected = page.evaluate("getSelection().toString()")
    assert selected and label.text_content().startswith(selected)
    assert mark.evaluate("""el => {
      const style = getComputedStyle(el);
      return parseFloat(style.borderRadius) > 0 && style.pointerEvents === 'none';
    }""")
    label.evaluate("el => el.style.paddingLeft = '26px'")
    check_geometry()
    label.evaluate("el => el.parentElement.scrollTop = 8")
    check_geometry()
    probe.evaluate("el => el.style.zoom = '125%'")
    check_geometry()
    assert page.evaluate("getSelection().toString()") == selected
    page.evaluate("getSelection().removeAllRanges()")
    mark.wait_for(state="detached", timeout=2500)
    field = probe.locator("input")
    field.evaluate("""input => {
      input.style.fontVariantNumeric = 'tabular-nums';  // Chrome returns an empty font shorthand.
      input.style.fontSize = '20px';
      input.style.fontFamily = 'monospace';
      input.value = '123456789012345';
      input.focus();
      input.setSelectionRange(5, 10);
    }""")
    mark.wait_for(state="visible", timeout=2500)
    text, paint = field.bounding_box(), mark.bounding_box()
    assert abs(text["y"] + text["height"]/2 - paint["y"] - paint["height"]/2) < 2
    # With a fixed-width font the gap before the five marked digits is also five digits.
    assert abs(paint["x"] - text["x"] - paint["width"] - 16) < 2
    field.press("ArrowRight")
    mark.wait_for(state="detached", timeout=2500)
    probe.evaluate("el => el.close()")
    probe.evaluate("el => el.remove()")


def check_nickname_selection(page):
    """Catch a stale first frame when the reduced-motion rule affects a drag."""
    field = page.locator("#nick")
    original = field.evaluate("""el => {
      const saved = {value: el.value, motion: document.body.classList.contains("reduced-motion")};
      document.body.classList.add("reduced-motion");
      el.scrollIntoView({block: "center", behavior: "instant"});
      el.value = "WWWWWWWWWWWWWWWW";
      el.focus({preventScroll: true});
      el.setSelectionRange(0, 0);
      return saved;
    }""")
    try:
        box = field.bounding_box()
        x, y = box["x"] + 13, box["y"] + box["height"] / 2
        page.mouse.move(x, y)
        page.mouse.down()
        try:
            page.mouse.move(x + 24, y)
            page.locator(".bh-highlight > span").first.wait_for(state="visible", timeout=2500)
            page.evaluate("""() => {
              document.addEventListener("pointermove", () => requestAnimationFrame(() => {
                const mark = document.querySelector(".bh-highlight > span");
                window.nickDrag = mark && {
                  target: parseFloat(mark.style.width) * (mark.currentCSSZoom || 1),
                  painted: mark.getBoundingClientRect().width
                };
              }), {once: true});
            }""")
            page.mouse.move(x + min(155, box["width"] - 32), y)
            wait_for_ui(page, "window.nickDrag", timeout=2500)
            drag = page.evaluate("window.nickDrag")
            assert drag["target"] > 55 and abs(drag["target"] - drag["painted"]) < .5, drag
        finally:
            page.mouse.up()
        field.press("Control+a")
        field.press("Shift+ArrowLeft")
        assert field.evaluate("el => el.selectionStart === 0 && el.selectionEnd === 15")
        field.press("ArrowRight")
        page.locator(".bh-highlight").wait_for(state="detached", timeout=2500)
    finally:
        field.evaluate("""(el, saved) => {
          delete window.nickDrag;
          el.value = saved.value;
          el.setSelectionRange(0, 0);
          el.blur();
          document.body.classList.toggle("reduced-motion", saved.motion);
        }""", original)


def check_catalog_paging(page):
    """Hold page two until after the old progress timer, then simulate a retry."""
    search = page.locator(".catalog-search input")
    search.evaluate("""el => {
      el.focus();
      el.value = 'Пример текста';
      el.setSelectionRange(0, 6);
    }""")
    page.locator("dialog .bh-highlight > span").first.wait_for(state="visible", timeout=2500)
    assert search.evaluate("el => el.value.slice(el.selectionStart, el.selectionEnd)") == "Пример"
    search.press("ArrowRight")
    page.locator(".bh-highlight").wait_for(state="detached", timeout=2500)
    search.evaluate("el => el.value = ''")
    page.evaluate("""() => {
      const original = addonPage;
      addonPage = () => new Promise((resolve, reject) => {
        window.failPaging = () => {
          addonPage = original;
          delete window.failPaging;
          reject(new Error('Test page unavailable'));
        };
      });
      document.querySelector('.catalog-pager [data-page="next"]').click();
    }""")
    page.wait_for_timeout(350)
    assert page.locator('.catalog-output[aria-busy="true"]').count() == 1
    assert page.locator(".catalog-feedback [role=status]").text_content() == ""
    assert page.locator(".catalog-choice").count() == 12
    page.evaluate("failPaging()")
    retry = page.locator("[data-catalog-retry]")
    retry.wait_for(state="visible")
    assert page.locator(".catalog-feedback [role=status]").text_content() == "Test page unavailable"
    retry.click()
    settle(page)
    assert retry.is_hidden() and page.locator(".catalog-choice").count() == 12


def production_views(page, api, output, label):
    detailed_capture = label in {"1366x768-100pct", "1280x720-200pct"}
    geometry_failures = []

    def check_geometry(name, dialog=False):
        try:
            geometry(page, dialog)
        except AssertionError as error:
            geometry_failures.append(name + ": " + str(error))
            page.screenshot(path=str(output / (label + "-" + name + "-geometry-FAIL.png")))

    page.route("**/*", api.route)
    page.add_init_script("""window.__pendingRequests = 0; const originalFetch = window.fetch;
      window.fetch = async (...args) => { window.__pendingRequests++; try { return await originalFetch(...args); } finally { window.__pendingRequests--; } };""")
    page.goto(ORIGIN + "/#" + TOKEN)
    wait_for_ui(page, "typeof state !== 'undefined' && state && window.ExperienceUI && window.BatchUI")
    settle(page)
    assert page.locator("aside nav [data-view]").evaluate_all("nodes => nodes.map(n => n.dataset.view)") == [
        "home", "builds", "gallery", "profile"]
    if detailed_capture:
        check_rounded_selection(page)
    for destination in ("home", "builds", "profile", "settings", "gallery", "addons"):
        if destination == "addons":
            page.evaluate("navigate('addons')")
        else:
            # On a short viewport the lower sidebar entry requires scrolling.
            # A real click checks its reachability instead of bypassing the UI.
            page.locator(f'aside [data-view="{destination}"]').click()
        settle(page)
        check_geometry(destination)
        if detailed_capture:
            page.screenshot(path=str(output / (label + "-" + destination + ".png")))
            if destination == "profile":
                check_nickname_selection(page)
    page.evaluate("showSettingsSection('downloads')")
    settle(page)
    check_geometry("downloads")
    if detailed_capture:
        page.screenshot(path=str(output / (label + "-downloads.png")))
    page.evaluate("kind='worlds';navigate('addons')")
    settle(page)
    check_geometry("worlds")
    if detailed_capture:
        page.screenshot(path=str(output / (label + "-worlds.png")))
    page.evaluate("navigate('builds')")
    settle(page)
    page.screenshot(path=str(output / (label + "-builds.png")))
    sharing_disabled(page, api)
    assert page.locator('[data-act="importBuild"]').is_visible()
    assert page.locator('[data-export-build]').count() == 2
    page.evaluate("PackHubUI.openCatalog()")
    settle(page)
    check_geometry("packs", True)
    sharing_disabled(page, api)
    assert page.locator(".pack-card").count() == 8
    assert page.locator('.pack-search [name="q"]').get_attribute("placeholder") == "Название модпака"
    assert page.locator(".pack-results").evaluate("el => el.clientHeight >= 24"), "Pack filters collapsed the results viewport"
    if detailed_capture:
        page.screenshot(path=str(output / (label + "-packs.png")))
    page.locator("#dialogClose").click()
    page.evaluate("openModrinth(active(), 'mods')")
    page.wait_for_selector(".catalog-choice")
    settle(page)
    check_geometry("catalog", True)
    assert page.locator(".catalog-context").evaluate("el => el.getBoundingClientRect().top >= document.querySelector('#dialogBody').getBoundingClientRect().top - 1"), "Catalog build context is clipped by the dialog body"
    assert page.locator(".catalog-choice").count() == 12, "Duplicate catalog cards"
    assert "Найдено: ≈40" in page.locator(".catalog-pager").inner_text()
    assert page.locator(".catalog-results").evaluate("el => el.clientHeight >= 24"), "Catalog controls collapsed the results viewport"
    page.screenshot(path=str(output / (label + "-catalog.png")))
    if detailed_capture:
        check_catalog_paging(page)
    page.locator("#dialogClose").click()
    page.evaluate("modal('Большой список', '<div class=stack>' + Array.from({length:100},(_,i)=>'<p>Очень длинное название файла '+i+' '+ 'дополнение'.repeat(20)+'</p>').join('') + '</div>')")
    settle(page)
    check_geometry("large-dialog", True)
    assert page.evaluate("document.querySelector('#dialogBody').scrollHeight > document.querySelector('#dialogBody').clientHeight"), "Large dialog must use internal scrolling"
    if detailed_capture:
        page.screenshot(path=str(output / (label + "-large-dialog.png")))
    page.locator("#dialogClose").click()
    # This is a server fixture snapshot, not a claim of 32 real mod downloads.
    api.job = {**api.job, "kind": "catalog-install", "profileId": "profile-a", "id": "large-batch", "busy": True, "cancellable": True,
               "items": [{"project": "mod-" + str(i), "kind": "mods", "version": "stable-1", "source": "github", "title": "Модификация-" + str(i) + "-" + "длинное-название-" * 8, "status": "queued", "error": ""} for i in range(32)], "reviews": []}
    page.evaluate("tick(true)")
    settle(page)
    assert_background_install(page)
    assert_catalog_progress(page, 0, 32)
    check_geometry("batch")
    page.screenshot(path=str(output / (label + "-batch.png")))
    return 13 - len(geometry_failures), geometry_failures


def interaction_flows(page, api, output, label):
    # The clipped chosen value must not clip the native top-layer option picker.
    page.evaluate("navigate('home')")
    settle(page)
    assert page.locator("#homeBuild").get_attribute("title") == LONG_NAME
    if page.evaluate("CSS.supports('appearance', 'base-select')"):
        page.locator("#homeBuild").click()
        page.locator("#homeBuild option").nth(1).wait_for(state="visible")
        assert page.locator("#homeBuild option").first.evaluate("el => el.scrollWidth <= el.clientWidth + 1"), "Long option text overflows the opened picker"
        page.keyboard.press("Escape")

    # Acknowledging a rendered snapshot must preserve a newer racing event.
    def notification_read_response(response):
        return (urlsplit(response.url).path == "/api/action"
                and response.request.method == "POST"
                and response.request.post_data_json.get("action") == "experienceReadNotifications")

    before = page.locator(".notification-bell").bounding_box()
    assert page.locator(".notification-dot").is_visible()
    with page.expect_response(notification_read_response) as first_read:
        page.locator(".notification-bell").click()
    # The generic fetch counter reaches zero at headers, before the history
    # JSON and its following read acknowledgement have necessarily completed.
    first_read.value.body()
    settle(page)
    assert api.reads == [1], {"reads": api.reads, "unread": api.unread}
    assert api.unread == 1 and page.locator(".notification-dot").is_visible(), {"reads": api.reads, "unread": api.unread}
    with page.expect_response(notification_read_response) as second_read:
        page.locator("[data-notifications-refresh]").click()
    second_read.value.body()
    settle(page)
    assert api.reads == [1, 2] and not page.locator(".notification-dot").is_visible(), {"reads": api.reads, "unread": api.unread}
    page.locator("#dialogClose").click()
    after = page.locator(".notification-bell").bounding_box()
    assert before == after, "Unread dot changed bell geometry"
    page.reload()
    settle(page)
    assert not page.locator(".notification-dot").is_visible(), "Read state lost after browser reload"
    api.notifications.append({"id": 3, "created": 1770000002, "message": "Новая загрузка", "level": "success", "read": False})
    page.evaluate("tick(true)")
    settle(page)
    assert page.locator(".notification-dot").is_visible(), "New event failed to restore indicator"

    page.evaluate("navigate('builds')")
    settle(page)
    sharing_disabled(page, api)
    page.evaluate("PackHubUI.openCatalog()")
    settle(page)
    previous_requests = len(api.requests)
    page.locator('[data-pack-filter="loader"]').select_option("quilt")
    settle(page)
    calls = [entry for entry in api.requests[previous_requests:] if entry["path"] == "/api/feature"]
    assert any(entry["query"].get("action") == ["packSearch"] and entry["query"].get("loader") == ["quilt"] for entry in calls), "Modrinth search did not receive filter"
    sharing_disabled(page, api)
    page.locator("#dialogClose").click()

    api.job.update(busy=False, ok=True)
    page.evaluate("tick(true)")
    page.evaluate("openModrinth(active(), 'mods')")
    page.wait_for_selector(".catalog-choice")
    assert page.locator("select[data-catalog-source], select[data-catalog-sort]").count() == 0
    page.locator("[data-catalog-filters]").click()
    settle(page)
    assert page.locator("#catalogFilterPanel").is_visible()
    page.locator("[data-filter-cancel]").click()
    batch = page.locator("#dialogHeaderActions [data-install-selection]")
    assert page.locator("[data-install-selection]").count() == 0
    assert page.locator("[data-cart-open], .catalog-cart-footer, .catalog-cart").count() == 0
    first = page.locator("[data-mark]").first
    first.click()
    assert first.get_attribute("aria-pressed") == "true"
    assert batch.inner_text() == "Установить выбранное (1)"
    first.click()
    assert first.get_attribute("aria-pressed") == "false"
    assert page.locator("[data-install-selection]").count() == 0
    assert not any(item["action"] == "installModrinth" for item in api.actions)
    for index in range(3):
        page.locator("[data-mark]").nth(index).click()
        assert batch.is_visible() and batch.inner_text() == f"Установить выбранное ({index + 1})"
    batch.click()
    settle(page)
    assert not any(row["path"] == "/api/catalog/check" for row in api.requests)
    assert_background_install(page)
    install = [item for item in api.actions if item["action"] == "installModrinth"][-1]
    assert len(install["items"]) == 3 and any(item["project"] == "mod-1" for item in install["items"]), "Selection missing from batch"
    assert not install.get("acknowledgement"), "Installation passed a spurious acknowledgement"
    assert all(item["source"] == "github" for item in install["items"]), "Source lost from selection"
    assert all(item["version"] is None for item in install["items"]), "Automatic selection was pinned to a single release"
    for status in ("checking", "dependencies", "downloading", "installing"):
        api.job["items"][0]["status"] = status
        page.evaluate("tick(true)")
        settle(page)
        assert_catalog_progress(page, 0, 3)
    api.job["items"][0]["status"] = "installed"
    page.evaluate("tick(true)")
    settle(page)
    assert_catalog_progress(page, 1, 3)
    geometry(page)
    page.screenshot(path=str(output / (label + "-batch-busy.png")))
    api.job["items"][1].update(status="error", error="Контрольная сумма файла не совпадает")
    api.job["items"][2]["status"] = "installed"
    api.job.update(busy=False, ok=False, message="Установлено 2 из 3")
    page.evaluate("tick(true)")
    settle(page)
    assert not page.locator("#dialog").evaluate("el => el.open"), "Installation failure opened an unsolicited result dialog"
    assert page.locator("#downloadProgress").is_hidden()
    assert_no_batch_results(page)
    page.locator(".notification-bell").click()
    settle(page)
    errors = "\n".join(page.locator(".notification-item.error").all_text_contents())
    assert "Контрольная сумма" in errors, errors
    page.screenshot(path=str(output / (label + "-batch-error-history.png")))
    page.locator("#dialogClose").click()

    # Retry a failed project from the regular catalog. Successful items
    # from the previous selection must not carry across catalog openings.
    page.evaluate("openModrinth(active(), 'mods')")
    page.wait_for_selector(".catalog-choice")
    assert page.locator("[data-install-selection]").count() == 0
    page.locator('[data-install-project="mod-1"]').click()
    settle(page)
    retry = [item for item in api.actions if item["action"] == "installModrinth"][-1]
    assert retry["project"] == "mod-1" and "items" not in retry
    assert_background_install(page)
    page.locator("[data-download-cancel]").click()
    settle(page)
    page.evaluate("tick(true)")
    settle(page)
    assert not page.locator("#dialog").evaluate("el => el.open")
    assert api.job["items"][0]["status"] == "cancelled"
    assert page.locator("#downloadProgress").is_hidden()
    assert_no_batch_results(page)

    page.evaluate("openModrinth(active(), 'mods')")
    page.wait_for_selector(".catalog-choice")
    page.locator("[data-versions]").first.click()
    settle(page)
    assert any(entry["path"] == "/api/catalog/versions" and entry["query"].get("source") == ["github"] for entry in api.requests), "Release lookup lost source"
    page.locator('[data-install-project="mod-0"][data-version="beta-2"]').click()
    settle(page)
    manual = [entry for entry in api.actions if entry["action"] == "installModrinth"][-1]
    assert manual["source"] == "github" and manual["version"] == "beta-2", "Explicit selection lost source or release"
    assert_background_install(page)
    return 21


def main():
    # Playwright diagnostics include the Russian UI text. Windows redirected
    # stdout defaults to a legacy code page; reporting a failure must not abort
    # the remaining independent cases or obscure the original browser error.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("/tmp/blockharbor-ui-audit"))
    parser.add_argument("--browser", default=next((shutil.which(name) for name in ("chromium", "google-chrome", "chromium-browser") if shutil.which(name)), None))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    from playwright.sync_api import sync_playwright
    css = production_styles()
    report = {"coverage": "Production browser UI with deterministic API fixtures; DPI emulated, native Windows DPI changes and Minecraft launches are outside this test", "platform": sys.platform, "cases": [], "settingsCases": [], "failures": [], "checks": 0}
    with sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=args.browser, headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
        report["browser"] = browser.version
        try:
            for width, height in RESOLUTIONS:
                for scale in SCALES:
                    viewport = {"width": math.floor(width / scale), "height": math.floor(height / scale)}
                    label = f"{width}x{height}-{int(scale * 100)}pct"
                    context = browser.new_context(viewport=viewport, device_scale_factor=scale, color_scheme="dark", reduced_motion="reduce")
                    page = context.new_page()
                    errors = []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    api = FixtureAPI()
                    case_failed = False
                    geometry_failures = []

                    def record_failure(phase, error):
                        nonlocal case_failed
                        case_failed = True
                        report["failures"].append({"case": label, "phase": phase, "error": str(error), "traceback": traceback.format_exc(), "geometry": list(geometry_failures), "api": list(api.errors), "javascript": list(errors)})
                        page.screenshot(path=str(args.output / (label + "-" + phase + "-FAIL.png")))
                        print(f"FAIL: {label} ({phase}): {error}", flush=True)

                    try:
                        try:
                            controls_fixture(page, css)
                            report["checks"] += 1
                        except Exception as error:
                            record_failure("controls", error)
                        # A fixture failure remains fatal, but must not suppress
                        # independent production-screen coverage and diagnostics.
                        try:
                            passed_checks, geometry_failures = production_views(page, api, args.output, label)
                            report["checks"] += passed_checks
                            if (width, height, scale) in {(1366, 768, 1), (1280, 720, 2)}:
                                report["checks"] += interaction_flows(page, api, args.output, label)
                            assert not geometry_failures, "; ".join(geometry_failures)
                            assert not api.errors, "; ".join(api.errors)
                            assert not errors, "; ".join(errors)
                            observed = page.evaluate("({width:innerWidth,height:innerHeight,dpr:devicePixelRatio})")
                            assert observed == {**viewport, "dpr": scale}, observed
                        except Exception as error:
                            record_failure("production", error)
                        if (width, height, scale) in SETTINGS_CASES:
                            try:
                                passed_checks, settings_failures = settings_flows(page, api, args.output, label, report["settingsCases"])
                                report["checks"] += passed_checks
                                assert not settings_failures, "; ".join(settings_failures)
                                assert not api.errors, "; ".join(api.errors)
                                assert not errors, "; ".join(errors)
                            except Exception as error:
                                record_failure("settings", error)
                        if not case_failed:
                            report["cases"].append({"display": [width, height], "scale": scale, "viewport": observed, "result": "PASS"})
                            print(f"PASS: {label}, CSS viewport {viewport['width']}x{viewport['height']}, production views, dialogs, 32-item batch", flush=True)
                    finally:
                        context.close()
        finally:
            browser.close()
            (args.output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if report["failures"]:
        failed_cases = len({entry["case"] for entry in report["failures"]})
        raise SystemExit(f"{failed_cases} browser cases failed; see {args.output / 'report.json'}")
    print(f"PASS: {len(report['cases'])} display/DPI combinations, {report['checks']} scenario checks; {args.output}")


if __name__ == "__main__":
    main()
