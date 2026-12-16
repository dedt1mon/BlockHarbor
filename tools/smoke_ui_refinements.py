"""Focused 2.6.24 UX checks, using production UI and a stateful local API fixture."""
from __future__ import annotations

import argparse
import copy
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import re
import shutil
import sys
import threading
import time
import traceback
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
import zipfile

from smoke_ui_browser import FixtureAPI, TOKEN, geometry, settle, sharing_disabled, wait_for_ui


class RefinementAPI(FixtureAPI):
    def __init__(self):
        super().__init__()
        self.job.update(runningCounts={}, preparingProfiles=[])
        self.racing_notification = False
        self.profile["name"] = "Экспедиция друзей — Minecraft"
        self.profile["description"] = "Совместная игра и исследование мира."
        self.profiles = [copy.deepcopy(self.profile),
                         {**self.profile, "id": "profile-b", "name": "Вторая сборка"}]
        self.deleted = []
        self.active = "profile-a"
        self.images = super().feature("experienceGallery")["images"][:3]
        self.trash = []
        self.trash_images = {}
        self.trash_counter = 0
        self.exports = []
        self.imports = []
        self.import_session = None
        self.import_payload = None
        self.native_exports = {}
        self.native_export_receipts = []
        self.pending_job = None
        self.steam_supported = True
        self.steam_state = {}
        self.snapshots = [
            {"id": "copy-a", "label": "Перед изменением модов", "scope": "build", "world": "", "created": 1770000000, "size": 2048},
            {"id": "copy-b", "label": "Копия мира после игры", "scope": "world", "world": "Мой мир", "created": 1770000001, "size": 4096},
        ]
        self.snapshot_delete_fail_once = True
        self.build_error_rows = {"profile-a": [{"id": 1, "evidence": "Старая ошибка сборки"}],
                                 "profile-b": [{"id": 2, "evidence": "Ошибка другой сборки"}]}
        self.racing_build_error = True
        self.publications = {"profile-b": [
            {"build": "BH-0123456789AB", "name": "Вторая сборка", "expiresAt": 9999999999}]}

    def state(self):
        data = super().state()
        data.update(appVersion="2.6.24", profiles=copy.deepcopy(self.profiles),
                    deletedProfiles=copy.deepcopy(self.deleted), active=self.active)
        for key in ("runningCounts", "preparingProfiles", "runningProfiles", "gameRunning", "localGameRunning"):
            data[key] = copy.deepcopy(self.job[key])
        data["steam"].update(self.steam_state)
        return data

    def feature(self, action, query=None):
        if action == "buildErrors":
            pid = (query or {}).get("id", [""])[0]
            rows = self.build_error_rows.get(pid, [])
            return {"lastId": max((row["id"] for row in rows), default=0), "limit": 50,
                    "groups": [{"title": "Не удалось получить файл", "advice": "Повтори загрузку.",
                                "events": [{"created": 1770000000 + row["id"], "stage": "Скачивание", "evidence": row["evidence"]}
                                           for row in reversed(rows)]}] if rows else []}
        if action == "packVersions":
            return {"title": "Небольшая сборка", "description": "Короткое описание выпуска.",
                    "versions": [
                        {"id": "pack-beta", "number": "2.0", "name": "2.0", "type": "beta",
                         "minecraft": ["1.21"], "loaders": ["neoforge"]},
                        {"id": "pack-release", "number": "1.0", "name": "1.0", "type": "release",
                         "minecraft": ["1.20.1"], "loaders": ["fabric"]}]}
        if action == "experienceGallery":
            return {"images": copy.deepcopy(self.images), "trash": copy.deepcopy(self.trash),
                    "total": len(self.images), "limit": 200}
        result = super().feature(action)
        if action == "experienceState":
            result["wardrobe"] = [{"id": "skin-a", "name": "Исследователь", "model": "classic", "preview": "a" * 64},
                                  {"id": "skin-b", "name": "Строитель", "model": "slim", "preview": "b" * 64}]
            result["gameWardrobe"] = {"supported": True, "ready": True, "interaction": "menu", "hint": "В игре нажми Esc → «Сменить скин» (Change Skin)."}
        if action == "careState":
            result["snapshots"] = copy.deepcopy(self.snapshots)
        if action == "updateState":
            result.update(current="2.6.24", rollback={"version": "2.6.23"})
        return result

    def start_job(self, action, data):
        assert not self.job["busy"], "Fixture received a second background job while busy"
        self.job_counter += 1
        self.pending_job = (action, copy.deepcopy(data))
        self.job = {**self.job, "id": "ux-job-" + str(self.job_counter), "kind": action,
                    "busy": True, "ok": False, "message": "Выполняется операция…"}
        if action == "play":
            self.job.update(preparingProfiles=[data["id"]],
                            runningProfiles=sorted(set(self.job["runningCounts"]) | {data["id"]}))
        return {"job": self.job["id"]}

    def finish_job(self):
        assert self.pending_job, "No pending fixture job"
        action, data = self.pending_job
        if action == "purgeBuild":
            self.deleted = [row for row in self.deleted if row["id"] != data["id"]]
        elif action == "packInstall":
            self.profiles.append({**self.profile, "id": "pack-installed", "name": data["name"]})
        elif action == "play":
            counts = self.job["runningCounts"]
            counts[data["id"]] = counts.get(data["id"], 0) + 1
            self.job.update(runningProfiles=list(counts), preparingProfiles=[],
                            gameRunning=True, localGameRunning=True)
            if counts[data["id"]] > 1:
                next(row for row in self.profiles if row["id"] == data["id"])["extraGameFolders"] = True
        self.pending_job = None
        self.job.update(busy=False, ok=True,
                        message="Запущен Minecraft" if action == "play" else "Операция завершена.")

    def finish_import(self):
        """Publish only after the new preview/install protocol completes."""
        assert self.import_session and self.import_session["state"] == "installing"
        result = {**self.profile, "id": "profile-imported", "name": "Сборка из ZIP"}
        self.profiles.append(result)
        self.imports.append(copy.deepcopy(self.import_payload))
        self.import_session.update(state="complete", revision=3, result=result,
                                   message="Сборка добавлена.", scan={"status": "not-performed", "message": "Тест интерфейса: антивирус не запускается."})

    def action(self, data):
        action = data["action"]
        custom = {"play", "gameRunsFolder", "create", "deleteBuild", "restoreBuild", "purgeBuild", "careDeleteSnapshot",
                  "packPreview", "packInstall", "experienceClearBuildErrors", "exportBuildErrors",
                  "experienceDeleteScreenshots", "experienceRestoreScreenshots", "experiencePurgeScreenshots"}
        if action not in custom:
            return super().action(data)
        self.actions.append(copy.deepcopy(data))
        if action == "play":
            assert data["id"] == self.active and data["allowWithoutSteam"] is False
            return self.start_job(action, data)
        if action == "gameRunsFolder":
            assert any(row["id"] == data["id"] and row.get("extraGameFolders") for row in self.profiles)
            return {"ok": True}
        if action == "exportBuildErrors":
            assert data["id"] == self.active and self.build_error_rows[self.active]
            return {"ok": True, "name": "BlockHarbor-build-errors.json"}
        if action == "experienceClearBuildErrors":
            assert data["id"] == self.active and type(data["throughId"]) is int
            if self.racing_build_error:
                self.racing_build_error = False
                self.build_error_rows[data["id"]].append({"id": 3, "evidence": "Новая ошибка после открытия истории"})
            rows = self.build_error_rows[data["id"]]
            remaining = [row for row in rows if row["id"] > data["throughId"]]
            self.build_error_rows[data["id"]] = remaining
            return {"ok": True, "cleared": len(rows) - len(remaining), "message": "История ошибок сборки очищена."}
        if action == "packPreview":
            assert data["project"].startswith("pack-") and data["version"] == "pack-release"
            return {"token": "preview-token", "name": "Небольшая сборка"}
        if action == "packInstall":
            assert data["token"] == "preview-token" and data["name"] == "Небольшая сборка"
            assert data["allowWithoutSteam"] is True and not data.get("optional")
            return self.start_job(action, data)
        if action == "create":
            assert data["allowWithoutSteam"] is True, "Creation must use the visible inline Steam notice"
            self.active = "profile-created"
            self.profiles.append({**self.profile, "id": self.active, "name": data["name"],
                                  "version": data["version"], "loader": data["loader"]})
        elif action == "careDeleteSnapshot":
            assert data["id"] == self.active
            row = next(row for row in self.snapshots if row["id"] == data["snapshot"])
            self.snapshots.remove(row)
            return {"ok": True, "message": "Резервная копия удалена."}
        elif action == "deleteBuild":
            row = next(row for row in self.profiles if row["id"] == data["id"])
            self.profiles.remove(row)
            self.deleted.append({**row, "purging": False})
            if self.active == row["id"]:
                self.active = self.profiles[0]["id"] if self.profiles else ""
        elif action == "restoreBuild":
            row = next(row for row in self.deleted if row["id"] == data["id"])
            assert not row["purging"], "Restored a build while its files were being removed"
            self.deleted.remove(row)
            row = {key: value for key, value in row.items() if key != "purging"}
            self.profiles.append(row)
        elif action == "purgeBuild":
            row = next(row for row in self.deleted if row["id"] == data["id"])
            row["purging"] = True
            return self.start_job(action, data)
        elif action == "experienceDeleteScreenshots":
            assert data["id"] == self.active and data["images"]
            selected = []
            for image in data["images"]:
                row = next(row for row in self.images if row["name"] == image["name"])
                assert image["token"] == row["token"], "Deletion lost the visible screenshot token"
                selected.append(row)
            for row in selected:
                self.images.remove(row)
            self.trash_counter += 1
            batch = "trash-" + str(self.trash_counter)
            self.trash.append({"id": batch, "token": batch + "-token", "created": 1770000000,
                               "count": len(selected), "size": sum(row["size"] for row in selected),
                               "names": [row["name"] for row in selected]})
            self.trash_images[batch] = selected
        else:
            assert data["id"] == self.active
            batch = next(row for row in self.trash if row["id"] == data["batch"])
            if action == "experiencePurgeScreenshots":
                assert data["token"] == batch["token"], "Purge lost the visible trash-row token"
            else:
                self.images.extend({**row, "token": row["token"] + "-restored"}
                                   for row in self.trash_images[batch["id"]])
            self.trash.remove(batch)
            del self.trash_images[batch["id"]]
        return {"ok": True, "message": "Изменения сохранены.", "skipped": []}

    def route(self, route):
        request = route.request
        url = urlsplit(request.url)
        query = parse_qs(url.query)
        if url.path == "/api/action" and request.post_data_json.get("action") == "careDeleteSnapshot" and self.snapshot_delete_fail_once:
            assert request.headers.get("authorization") == "Bearer " + TOKEN
            self.snapshot_delete_fail_once = False
            self.actions.append(copy.deepcopy(request.post_data_json))
            self.requests.append({"path": url.path, "query": query})
            route.fulfill(status=409, json={"error": "Копия используется другой операцией."})
            return
        custom = {"/api/feature", "/api/releases", "/api/loaders",
                  "/api/steam/compatibility", "/api/build-export", "/api/build-import/preview",
                  "/api/build-import/install", "/api/build-import/state", "/api/build-import/discard"}
        if url.path not in custom:
            return super().route(route)
        self.requests.append({"path": url.path, "query": query})
        try:
            assert url.netloc == urlsplit(self.origin).netloc, "Unexpected external request: " + request.url
            assert request.headers.get("authorization") == "Bearer " + TOKEN
            if url.path == "/api/feature":
                result = self.feature(query["action"][0], query)
            elif url.path == "/api/releases":
                versions = ["1.20.1", *(f"1.{i}" for i in range(20, 0, -1))]
                result = {"versions": versions, "allVersions": [
                    {"id": "25w16a", "type": "snapshot"},
                    *({"id": version, "type": "release"} for version in versions),
                    *({"id": f"25w{i:02d}a", "type": "snapshot"} for i in range(15, 0, -1)),
                    {"id": "b1.7.3", "type": "old_beta"}, {"id": "a1.2.6", "type": "old_alpha"}]}
            elif url.path == "/api/loaders":
                result = {"version": query["version"][0],
                          "loaders": [{"id": name, "supported": True, "message": "Готово"}
                                      for name in ("vanilla", "fabric", "forge", "neoforge", "quilt")]}
            elif url.path == "/api/steam/compatibility":
                result = {"supported": self.steam_supported, "acknowledged": self.steam_supported, "variants": [],
                          "version": query.get("version", [""])[0], "loader": query.get("loader", [""])[0]}
            elif url.path == "/api/build-import/preview":
                assert request.method == "POST" and request.headers.get("content-type") == "application/octet-stream"
                assert self.import_session is None, "Fixture received an overlapping import preview"
                contents = request.post_data_buffer
                with zipfile.ZipFile(io.BytesIO(contents)) as archive:
                    payload = json.loads(archive.read("fixture.json"))
                assert payload == {"id": "profile-a", "worlds": False}, "Import lost the exported ZIP contents"
                assert contents in self.native_exports.values(), "Import bytes differ from the native export receipt"
                self.import_payload = {"bytes": len(contents), "sha256": hashlib.sha256(contents).hexdigest(), "exportPayload": payload}
                self.import_session = {"token": "native-export-preview", "revision": 1, "state": "preview",
                                       "format": "blockharbor", "name": "Сборка из ZIP", "minecraft": "1.20.1",
                                       "loader": "fabric", "supported": True, "warnings": [],
                                       "files": [{"id": "fixture", "name": "fixture.json", "path": "fixture.json",
                                                  "mode": "embedded", "required": True, "size": len(contents)}],
                                       "scan": {"status": "pending"}}
                result = copy.deepcopy(self.import_session)
            elif url.path == "/api/build-import/install":
                assert request.method == "POST" and request.headers.get("content-type") == "application/json"
                assert self.import_session and self.import_session["state"] == "preview", "Import installed without its preview"
                assert request.post_data_json == {"token": self.import_session["token"], "revision": self.import_session["revision"], "optional": []}
                self.import_session.update(state="installing", revision=2, message="Готовим сборку…")
                result = copy.deepcopy(self.import_session)
            elif url.path == "/api/build-import/state":
                assert request.method == "GET" and query["token"] == [self.import_session["token"]]
                result = copy.deepcopy(self.import_session)
            elif url.path == "/api/build-import/discard":
                assert request.method == "POST" and request.post_data_json == {"token": self.import_session["token"]}
                assert self.import_session["state"] == "complete", "Discard interrupted an owned installation"
                self.import_session = None
                result = {"ok": True}
            else:
                assert request.method == "POST"
                payload = request.post_data_json
                assert payload["worlds"] is False and any(row["id"] == payload["id"] for row in self.profiles)
                assert payload.get("saveToDownloads") is True, "The UI must request native ZIP saving"
                self.exports.append(copy.deepcopy(payload))
                name = "blockharbor-" + payload["id"] + ".zip"
                contents = io.BytesIO()
                archive_payload = {"id": payload["id"], "worlds": payload["worlds"]}
                with zipfile.ZipFile(contents, "w") as archive:
                    archive.writestr("fixture.json", json.dumps(archive_payload))
                # Simulate only the native-save receipt. These bytes are kept
                # in the fixture; real OS Downloads writes have API coverage.
                raw = contents.getvalue()
                self.native_exports[name] = raw
                self.native_export_receipts.append({"name": name, "bytes": len(raw),
                                                    "sha256": hashlib.sha256(raw).hexdigest()})
                result = {"saved": True, "name": name, "loaderFiles": False, "loaderFileCount": 0}
            route.fulfill(json=result)
        except Exception as error:
            self.errors.append(str(error))
            route.fulfill(status=500, json={"error": str(error)})


class LoopbackFixture:
    """Serve real loopback HTTP requests with simulated native export receipts.

    Native archive bytes stay in this fixture and test output, never in the
    user's Downloads folder. Imports send those bytes through production UI.
    """
    def __init__(self, api):
        encode_json = json.dumps

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def handle_fixture(self):
                if self.headers.get("Host") != urlsplit(api.origin).netloc:
                    self.send_error(403)
                    return
                body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                request = SimpleNamespace(url=api.origin + self.path, method=self.command,
                                          headers={key.lower(): value for key, value in self.headers.items()},
                                          post_data_buffer=body,
                                          post_data_json=json.loads(body) if body and self.headers.get_content_type() == "application/json" else None)
                handler = self

                class Response:
                    def fulfill(self, *, status=200, body=b"", json=None, content_type=None, headers=None):
                        if json is not None:
                            body = encode_json(json, ensure_ascii=False).encode("utf-8")
                            content_type = "application/json; charset=utf-8"
                        elif isinstance(body, str):
                            body = body.encode("utf-8")
                        handler.send_response(status)
                        handler.send_header("Content-Type", content_type or "application/octet-stream")
                        handler.send_header("Content-Length", str(len(body)))
                        for key, value in (headers or {}).items():
                            handler.send_header(key, value)
                        handler.end_headers()
                        handler.wfile.write(body)

                response = Response()
                response.request = request
                api.route(response)

            do_GET = handle_fixture
            do_POST = handle_fixture

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.origin = "http://127.0.0.1:" + str(self.server.server_port)
        api.origin = self.origin
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=1)


def check_layout(page, *, dialog=False):
    settle(page)
    geometry(page, dialog)


def navigate(page, view, ready):
    page.locator('aside [data-view="' + view + '"]').click()
    page.locator(ready).first.wait_for(state="visible")
    settle(page)


def last_action(api, action, **expected):
    rows = [row for row in api.actions if row["action"] == action]
    assert rows, "No recorded action: " + action
    row = rows[-1]
    for key, value in expected.items():
        assert row.get(key) == value, (key, row)
    return row


def no_confirmation(page):
    assert not page.locator("#dialog").evaluate("el => el.open"), "Direct action opened a confirmation dialog"


def complete_job(page, api):
    wait_for_ui(page, "!activePoll")
    api.finish_job()
    page.evaluate("tick(true)")
    settle(page)
    wait_for_ui(page, "state.job && !state.job.busy")


def open_archive(page):
    box = page.locator(".deleted-builds")
    box.wait_for(state="visible")
    if not box.evaluate("el => el.open"):
        box.locator("summary").click()


def header_metrics(page, dialog="#dialog"):
    top = page.locator(dialog + " > .dialog-top")
    top.wait_for(state="visible")
    settle(page)
    result = top.evaluate("""top => {
      const title = top.querySelector('h2'), close = top.querySelector(':scope > .icon-button');
      const controls = [...top.querySelectorAll('.dialog-header-actions .btn')].filter(el => !el.hidden);
      const row = [title, ...controls, close].map(el => {
        const r = el.getBoundingClientRect();
        return {text: el.textContent.trim(), y: r.y, height: r.height, centerY: r.y + r.height / 2};
      });
      const centers = row.map(item => item.centerY), c = close.getBoundingClientRect(), t = top.getBoundingClientRect();
      const hit = document.elementFromPoint(c.x + c.width / 2, c.y + c.height / 2);
      return {row, maxCenterOffset: Math.max(...centers) - Math.min(...centers),
        scrollWidth: top.scrollWidth, clientWidth: top.clientWidth,
        closeAccessible: c.left >= t.left - 1 && c.right <= t.right + 1 && hit?.closest('button') === close};
    }""")
    assert result["maxCenterOffset"] <= 1, result
    assert result["closeAccessible"], result
    return result


def row_metrics(container, selector):
    result = container.evaluate("""(host, selector) => {
      const elements = [...host.querySelectorAll(selector)].filter(el => el.getClientRects().length);
      return elements.map(el => { const r = el.getBoundingClientRect();
        return {text:el.textContent.trim(), x:r.x, y:r.y, width:r.width, height:r.height, centerY:r.y+r.height/2}; });
    }""", selector)
    assert len(result) >= 2, result
    assert max(item["centerY"] for item in result) - min(item["centerY"] for item in result) <= 1, result
    assert all(a["x"] + a["width"] <= b["x"] + 1 for a, b in zip(result, result[1:])), result
    return result


def effective_background(locator):
    return locator.evaluate("""el => {
      for (let node=el; node; node=node.parentElement) {
        const value=getComputedStyle(node).backgroundColor;
        if(value !== 'rgba(0, 0, 0, 0)' && value !== 'transparent') return value;
      }
      return 'transparent';
    }""")


def pagination_position(page, catalog):
    """Compare real control positions against the 2.6.14 spacing on the same DOM."""
    result = page.evaluate("""async kind => {
      const dialog = document.querySelector('#dialog');
      const footer = dialog.querySelector(kind === 'addons' ? '.catalog-pager' : '.pack-pagination');
      const row = kind === 'addons' ? footer : footer.querySelector('.pack-page-host .pack-pager');
      const buttons = [...row.querySelectorAll(':scope > button')];
      const read = () => {
        const d = dialog.getBoundingClientRect(), f = footer.getBoundingClientRect(), r = row.getBoundingClientRect();
        const a = buttons[0].getBoundingClientRect(), b = buttons.at(-1).getBoundingClientRect(), s = getComputedStyle(row);
        const ds = getComputedStyle(dialog), fs = getComputedStyle(footer);
        const contentCenter = (r.top + parseFloat(s.paddingTop) + r.bottom - parseFloat(s.paddingBottom)) / 2;
        return {centerY: (a.top + a.bottom) / 2, dialogBottom: d.bottom, footerTop: f.top,
          bottomGap: d.bottom - Math.max(a.bottom, b.bottom), topGap: Math.min(a.top, b.top) - f.top,
          dialogPaddingBottom: parseFloat(ds.paddingBottom), footerPaddingTop: parseFloat(fs.paddingTop),
          footerPaddingBottom: parseFloat(fs.paddingBottom), footerMinHeight: parseFloat(fs.minHeight) || 0,
          horizontalOffset: Math.abs((a.left + b.right) / 2 - (r.left + r.right) / 2),
          verticalOffset: Math.abs((a.top + a.bottom) / 2 - contentCenter),
          reachable: buttons.every(el => {const p=el.getBoundingClientRect();
            return document.elementFromPoint(p.x+p.width/2, p.y+p.height/2)?.closest('button') === el;})};
      };
      const current = read();
      const sheet = [...document.styleSheets].find(item => item.href?.endsWith('/catalog-ux.css'));
      if (!sheet) throw new Error('The production catalog stylesheet is not loaded');
      const attribute = 'data-pagination-baseline', oldAttribute = dialog.getAttribute(attribute), inserted = [];
      const scope = '#dialog[' + attribute + '="' + kind + '"]';
      const addon = kind === 'addons';
      const oldBottom = addon && matchMedia('(max-width: 480px), (max-height: 560px)').matches ? 16 : 24;
      const frames = () => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      try {
        // Use the loaded same-origin stylesheet, not transient inline styles.
        // Measure after layout frames and explicitly verify that the baseline
        // took effect before treating any coordinate as a 2.6.14 comparison.
        const rules = [
          scope + ' { padding-bottom: ' + oldBottom + 'px !important; transition: none !important; animation: none !important; }',
          scope + (addon ? ' .catalog-pager' : ' .pack-pagination') + ' { padding: ' + (addon ? '12px 0' : '10px 0 0') + ' !important; min-height: ' + (addon ? '60px' : '0px') + ' !important; transition: none !important; animation: none !important; }',
          scope + ' .pack-pager { min-height: 0 !important; transition: none !important; animation: none !important; }',
        ];
        dialog.setAttribute(attribute, kind);
        for (const rule of rules) {
          const index = sheet.insertRule(rule, sheet.cssRules.length);
          inserted.push(sheet.cssRules[index]);
        }
        await frames();
        const previous = read();
        if (previous.dialogPaddingBottom !== oldBottom || previous.footerPaddingTop !== (addon ? 12 : 10)
            || previous.footerPaddingBottom !== (addon ? 12 : 0)) {
          throw new Error('The 2.6.14 pagination baseline was not applied: ' + JSON.stringify(previous));
        }
        return {current, previous, movedDown: current.centerY - previous.centerY};
      } finally {
        for (const rule of inserted.reverse()) {
          const index = [...sheet.cssRules].indexOf(rule);
          if (index >= 0) sheet.deleteRule(index);
        }
        if (oldAttribute === null) dialog.removeAttribute(attribute);
        else dialog.setAttribute(attribute, oldAttribute);
        await frames();
      }
    }""", catalog)
    current, previous = result["current"], result["previous"]
    assert abs(current["dialogBottom"] - previous["dialogBottom"]) <= 1, result
    assert result["movedDown"] >= (16 if catalog == "addons" else 8), result
    assert 12 <= current["bottomGap"] <= 18, result
    assert current["topGap"] >= 18, result
    assert current["horizontalOffset"] <= 1 and current["verticalOffset"] <= 1, result
    assert current["reachable"], result
    return result


def notice_in_history(page, api, message, level):
    wait_for_ui(page, "!savingNotice && pendingNotices.length === 0")
    assert any(row["message"] == message and row["level"] == level for row in api.notifications), api.notifications
    assert page.locator("#notice").is_hidden(), "Operation outcome appeared as a popup"


def begin_download_arrival(page, api):
    """Observe a real save click without replacing its completion handler."""
    wait_for_ui(page, "!savingNotice && pendingNotices.length === 0")
    page.locator(".notification-bell").click()
    page.locator(".notification-history").wait_for(state="visible")
    wait_for_ui(page, "state.notificationUnread === 0")
    page.locator("#dialogClose").click()
    assert page.locator("#notificationArrival").is_hidden()
    previous = {"notifications": copy.deepcopy(api.notifications),
                "reducedMotion": api.preferences["reducedMotion"]}
    api.preferences["reducedMotion"] = False
    page.emulate_media(reduced_motion="no-preference")
    page.evaluate("""() => {
      state.experience.preferences.reducedMotion = false;
      window.ExperienceUI.preferences();
      window.__downloadReceiptObserver?.disconnect();
      window.__downloadReceipts = [];
      window.__downloadReceiptObserver = new MutationObserver(records => {
        for (const mutation of records) for (const node of mutation.addedNodes) {
          if (!node.matches?.('.download-arrival')) continue;
          const receipt = {samples: [], hidden: node.getAttribute('aria-hidden'), done: false};
          window.__downloadReceipts.push(receipt);
          const sample = () => {
            if (!node.isConnected) {
              const folder = [...document.querySelectorAll('.header-downloads, [data-native-window="downloads"]')]
                .find(el => el.getBoundingClientRect().width > 0);
              const r = folder.getBoundingClientRect();
              receipt.target = {x: Math.max(18, Math.min(innerWidth - 18, r.x + r.width/2)),
                                y: Math.max(18, Math.min(innerHeight - 18, r.y + r.height/2))};
              receipt.received = folder.classList.contains('download-arrival-received');
              receipt.done = true;
              return;
            }
            const r = node.getBoundingClientRect();
            receipt.samples.push({x:r.x + r.width/2, y:r.y + r.height/2,
              pointerEvents:getComputedStyle(node).pointerEvents});
            requestAnimationFrame(sample);
          };
          sample();
        }
      });
      window.__downloadReceiptObserver.observe(document.body, {childList:true});
    }""")
    return previous


def check_download_arrival(page, api, previous, output, label):
    wait_for_ui(page, "window.__downloadReceipts.length === 1 && window.__downloadReceipts[0].samples.length >= 5")
    page.screenshot(path=str(output / (label + "-arrival.png")))
    wait_for_ui(page, "window.__downloadReceipts[0].done")
    receipt = page.evaluate("window.__downloadReceipts[0]")
    assert receipt["received"] and receipt["hidden"] == "true", receipt
    assert all(row["pointerEvents"] == "none" for row in receipt["samples"]), receipt
    first, last, target = receipt["samples"][0], receipt["samples"][-1], receipt["target"]
    distance = lambda a, b: ((a["x"] - b["x"]) ** 2 + (a["y"] - b["y"]) ** 2) ** 0.5
    assert distance(first, target) > 30, receipt
    assert distance(first, last) > 20, "The envelope did not move"
    assert distance(last, target) < max(16, distance(first, target) * 0.12), receipt
    # Poll the real fixture receipt too: no success event may appear later in
    # history, its arrival pill, or the red badge through notification syncing.
    page.evaluate("tick(true)")
    wait_for_ui(page, "!savingNotice && pendingNotices.length === 0")
    assert api.notifications == previous["notifications"], "A file save created a notification"
    assert page.locator(".notification-dot").is_hidden()
    assert page.locator("#notificationArrival").is_hidden()
    assert page.locator("#notice").is_hidden()
    assert page.locator(".download-arrival").count() == 0
    page.evaluate("window.__downloadReceiptObserver.disconnect()")
    api.preferences["reducedMotion"] = previous["reducedMotion"]
    page.evaluate("""reduced => {
      state.experience.preferences.reducedMotion = reduced;
      window.ExperienceUI.preferences();
    }""", previous["reducedMotion"])
    page.emulate_media(reduced_motion="reduce")
    return {"frames": len(receipt["samples"]), "startDistance": distance(first, target),
            "endDistance": distance(last, target), "received": True, "notificationCreated": False}


def check_multiple_windows(page, api, output, width, case):
    """Exercise repeated Play and authoritative counts without visible counters."""
    case["stage"] = "multiple-windows"
    play = page.locator('[data-act="play"]')
    counters = page.locator('[data-running-profile]')
    folders = page.locator('[data-act="gameRunsFolder"]')
    assert play.is_enabled() and play.inner_text() == "Играть"
    assert counters.count() == 0 and folders.is_hidden()
    observed = []
    for count in (1, 2):
        play.click()
        wait_for_ui(page, "state.job && state.job.busy")
        assert play.is_disabled(), "Another launch was accepted while preparation was busy"
        assert sum(row["action"] == "play" for row in api.actions) == count
        no_confirmation(page)
        complete_job(page, api)
        assert play.is_enabled() and play.inner_text() == "Запустить ещё"
        assert page.evaluate("state.runningCounts['profile-a']") == count
        assert counters.count() == 0
        observed.append(count)
    assert folders.is_visible() and folders.is_enabled()
    folders.click()
    settle(page)
    last_action(api, "gameRunsFolder", id="profile-a")
    no_confirmation(page)
    check_layout(page)
    page.screenshot(path=str(output / f"{width}-multiple-windows.png"))

    navigate(page, "builds", '[data-profile="profile-a"]')
    assert counters.count() == 0, "Builds still display a removed window counter"
    assert page.evaluate("state.runningCounts['profile-a']") == 2
    api.job["runningCounts"] = {"profile-a": 1}
    page.evaluate("tick(true)")
    wait_for_ui(page, "state.runningCounts['profile-a'] === 1")
    assert counters.count() == 0
    observed.append(1)
    navigate(page, "home", '[data-act="play"]')
    assert play.is_enabled() and play.inner_text() == "Запустить ещё"
    assert counters.count() == 0

    api.job.update(runningCounts={}, preparingProfiles=[], runningProfiles=[],
                   gameRunning=False, localGameRunning=False)
    page.evaluate("tick(true)")
    wait_for_ui(page, "!state.gameRunning && !activePoll")
    assert play.is_enabled() and play.inner_text() == "Играть"
    assert counters.count() == 0
    # Full-state refresh also retains access to the separate worlds after the
    # final Minecraft window exits; availability is not tied to a live count.
    page.evaluate("refresh()")
    assert folders.is_visible() and folders.is_enabled()
    observed.append(0)
    assert sum(row["action"] == "play" for row in api.actions) == 2
    assert page.locator("#notice").is_hidden()
    no_confirmation(page)
    case["multipleWindows"] = {"acceptedLaunches": 2, "observedCounts": observed,
                               "separateFoldersAvailableAfterExit": True}


def check_dialog_picker(page, selector, *, already_open=False):
    control = page.locator(selector)
    if not already_open:
        control.click()
    settle(page)
    observed = control.evaluate("""el => {
      const d = el.closest('dialog').getBoundingClientRect(), s = getComputedStyle(el, '::picker(select)');
      const x = parseFloat(s.left), y = parseFloat(s.top), w = parseFloat(s.width), h = parseFloat(s.height);
      const first = document.activeElement.getBoundingClientRect();
      return {open: el.matches(':open'), width: w, height: h,
        contained: x > d.left && x+w < d.right && y > d.top && y+h < d.bottom,
        readable: w >= 180 && h >= Math.min(150, el.options.length * 34),
        focused: first.left >= x-1 && first.right <= x+w+1 && first.top >= y-1 && first.bottom <= y+h+1,
        inset: parseFloat(s.borderTopWidth) >= 5 && parseFloat(s.borderBottomWidth) >= 5};
    }""")
    assert all(observed.values()), (selector, observed)


def check_build_version_list(page, api, output, label):
    field = page.locator("#version")
    assert page.locator('#allBuildVersions, #newForm input[type="checkbox"]').count() == 0
    assert field.input_value() == "1.20.1"
    assert field.locator("option").count() == 39
    assert field.locator("optgroup").count() == 0
    types = field.evaluate("el => Array.from(el.options, o => o.dataset.type)")
    assert types == ["release"] * 21 + ["snapshot"] * 16 + ["old_beta", "old_alpha"]
    for kind, name in (("release", "Релиз"), ("snapshot", "Снапшот"), ("old_beta", "Бета"), ("old_alpha", "Альфа")):
        assert field.locator(f'option[data-type="{kind}"]').first.get_attribute("data-label") == name
    if page.evaluate("CSS.supports('appearance', 'base-select') && CSS.supports('width', 'anchor-size(width)')"):
        for selector in ("#version", "#loader"):
            check_dialog_picker(page, selector)
            margins = page.locator("#dialog").evaluate("""el => {
                const r = el.getBoundingClientRect();
                return [r.top, innerHeight - r.bottom, r.left, innerWidth - r.right];
            }""")
            top, bottom, left, right = margins
            assert abs(top - bottom) <= 1 and abs(left - right) <= 1, (selector, margins)
            if selector == "#version":
                page.screenshot(path=str(output / f"{label}-new-build-versions.png"))
            page.keyboard.press("Escape")
            settle(page)
    assert field.input_value() == "1.20.1"
    before = len(api.requests)
    for value in ("25w16a", "b1.7.3", "a1.2.6"):
        field.select_option(value)
        settle(page)
        assert field.input_value() == value and page.locator("#buildSteamStatus").is_hidden()
    page.locator('#newForm [data-act="versions"]').click()
    settle(page)
    assert field.input_value() == "a1.2.6"
    assert not any(row["path"] == "/api/steam/compatibility" for row in api.requests[before:])
    field.select_option("1.20.1")
    settle(page)
    assert page.locator("#buildSteamStatus").is_visible()


def check_screens(page, api, output, width, height, case):
    check_multiple_windows(page, api, output, width, case)
    case["stage"] = "download-progress"
    previous_job = copy.deepcopy(api.job)
    api.job.update(id="progress-check", action="packInstall", busy=True, ok=True,
                   message="Скачиваем модпак…", contentTransfers={"tasks": [{
                       "id": "progress-file", "category": "modpack", "state": "downloading",
                       "title": "example.jar", "bytes": 25, "total": 100, "rate": 5,
                   }]})
    page.evaluate("tick(true)")
    progress = page.locator("#downloadProgress")
    progress.wait_for(state="visible")
    assert progress.locator("progress").evaluate("el => el.value === 25 && el.max === 100")
    assert "25%" in progress.locator("[data-download-metric]").inner_text()
    assert progress.locator("[data-download-details]").is_hidden(), "Pack progress still offers a downloads shortcut"
    assert progress.locator("button:visible").count() == 2
    assert progress.locator("[data-download-toggle]").is_visible() and progress.locator("[data-download-cancel]").is_visible()
    assert progress.evaluate("el => getComputedStyle(el).backgroundColor === 'rgba(0, 0, 0, 0)'")
    assert page.locator("#notice").is_hidden()
    page.evaluate("modal('Ход установки', '<p>Проверяем постоянную панель загрузки.</p>')")
    settle(page)
    assert progress.evaluate("el => el.parentElement.id === 'dialog' && el.matches(':popover-open')"), "Download panel is hidden behind a modal"
    rect = progress.bounding_box()
    main = page.locator("main").bounding_box()
    assert abs(rect["x"] + rect["width"] / 2 - main["x"] - main["width"] / 2) <= 1, (rect, main)
    assert rect["x"] >= main["x"] + 17 and rect["width"] <= main["width"] - 35, (rect, main)
    assert abs(height - rect["y"] - rect["height"] - 12) <= 1, rect
    assert abs(rect["width"] - min(480, main["width"] - 36)) <= 1 and rect["height"] <= 84, rect
    assert progress.evaluate("el => getComputedStyle(el).borderTopWidth") == "0px"
    assert progress.locator("[data-download-cancel]").evaluate("""el => {
      const r=el.getBoundingClientRect();
      return document.elementFromPoint(r.x+r.width/2, r.y+r.height/2)?.closest('button') === el;
    }"""), "Download cancellation is not reachable over the modal"
    page.evaluate("notice('Параметры сохранены во время загрузки.')")
    notice_in_history(page, api, "Параметры сохранены во время загрузки.", "success")
    assert progress.is_visible(), "An ordinary notification hid ongoing download progress"
    page.screenshot(path=str(output / f"{width}-download-progress.png"))
    api.job.update(busy=False, message="Проверочные файлы установлены.", contentTransfers={"tasks": []})
    page.evaluate("tick(true)")
    progress.wait_for(state="hidden")
    notice_in_history(page, api, "Проверочные файлы установлены.", "success")
    page.evaluate("closeDialog()")
    api.job = previous_job
    page.evaluate("tick(true)")

    case["stage"] = "updates"
    navigate(page, "settings", "#settingsDownloadsTab")
    page.locator("#settingsDownloadsTab").click()
    wait_for_ui(page, "document.querySelector('#automaticUpdates') && !document.querySelector('#automaticUpdates').disabled")
    check_layout(page)
    assert page.locator("#updatesScreen > .panel:not(.transfer-panel)").count() == 1
    assert page.locator("#updateChannel, .updater-channel, .updater-current").count() == 0
    assert "Установлена" not in page.locator("#updatesScreen").inner_text()
    assert page.locator('[data-updates-action="rollbackDialog"]').count() == 0
    assert page.locator(".updater-automatic #updateRelease").count() == 1
    assert page.locator('[data-updates-action="updateCheck"]').is_visible()
    assert "SHA-256" not in page.locator("#updatesScreen").inner_text()
    assert "Подписи издателя" not in page.locator("#updatesScreen").inner_text()
    page.screenshot(path=str(output / f"{width}-updates.png"))

    case["stage"] = "support"
    tabs = page.locator(".settings-tabs [data-settings-section]")
    assert tabs.evaluate_all("els => els.map(el => el.dataset.settingsSection)") == ["general", "downloads", "support"]
    page.locator('[data-settings-section="support"]').click()
    page.locator(".support-card").first.wait_for(state="visible")
    assert page.locator("#settingsPanel").get_attribute("aria-labelledby") == "settingsSupportTab"
    assert page.locator("#settingsSupportTab").get_attribute("aria-selected") == "true"
    support_text = page.locator("#settingsPanel").inner_text()
    assert "По желанию" not in support_text and "Закинь минуточку" not in support_text
    assert page.locator(".support-donation, #supportAmount, #supportCard, [data-act='copySupportCard']").count() == 0
    for href in ("https://t.me/Ded_Timon", "https://dedt1mon.github.io/"):
        assert page.locator('#settingsPanel a[href="' + href + '"]').is_visible()
    case["supportCards"] = page.locator(".support-card").count()
    check_layout(page)
    page.screenshot(path=str(output / f"{width}-support.png"))
    page.locator('[data-settings-section="general"]').click()
    page.locator("#mode").wait_for(state="visible")
    assert page.locator("#supportAmount").count() == 0

    case["stage"] = "profile-navigation"
    navigate(page, "profile", ".profile-panels")
    panels = page.locator(".profile-panels > .panel")
    assert panels.count() == 2
    assert page.locator('.account-entry, [data-act="officialAccount"]').count() == 0
    character, wardrobe = (panels.nth(i).bounding_box() for i in range(2))
    assert wardrobe["y"] >= character["y"] + character["height"], (character, wardrobe)
    assert abs(wardrobe["x"] - character["x"]) <= 1
    page.locator(".wardrobe-card").first.wait_for(state="visible")
    # A ready wardrobe no longer repeats game-menu instructions in the UI.
    wardrobe_hint = page.locator("#gameWardrobeHint")
    assert wardrobe_hint.is_hidden() and not wardrobe_hint.inner_text()
    assert page.locator('[data-act="officialSkin"]').count() == 0
    heading = page.locator(".wardrobe-heading")
    case["wardrobeHeading"] = row_metrics(heading, ":scope > h3, :scope > button")
    assert heading.evaluate("""el => {const card=el.closest('.panel'), c=card.getBoundingClientRect(), s=getComputedStyle(card);
      return Math.abs(el.getBoundingClientRect().top - c.top - parseFloat(s.paddingTop) - parseFloat(s.borderTopWidth)) <= 1;}"""), "Wardrobe heading has extra top spacing"
    for buttons in page.locator(".wardrobe-actions").all():
        metrics = row_metrics(buttons, ":scope > button")
        assert [row["text"] for row in metrics] == ["Надеть", "Удалить"], metrics
        assert abs(metrics[0]["height"] - metrics[1]["height"]) <= 1, metrics
    check_layout(page)
    page.locator(".profile-panels").screenshot(path=str(output / f"{width}-profile.png"))
    expected_settings = {**api.general_settings, "mode": "prism"}
    saved_settings = sum(row["action"] == "settings" for row in api.actions)
    # Microsoft entry remains in Settings after removal of the profile promo.
    # A valid mode selection is persisted immediately without a Save button.
    navigate(page, "settings", "#mode")
    page.locator("#mode").select_option("prism")
    wait_for_ui(page, "state.mode === 'prism'")
    assert page.locator("#mode").input_value() == "prism"
    assert page.locator("#settingsGeneralTab").get_attribute("aria-selected") == "true"
    assert api.general_settings == expected_settings, "Mode autosave changed other settings"
    writes = [row for row in api.actions if row["action"] == "settings"][saved_settings:]
    assert len(writes) == 1 and writes[0]["mode"] == "prism", writes
    assert set(writes[0]) == {"action", "mode", "settingsSession", "settingsRevision"}, writes
    assert page.locator('[data-act="saveSettings"]').count() == 0
    check_layout(page)
    case["microsoftModeSelection"] = {"selectedMode": "prism", "persistedMode": "prism", "automaticallySaved": True, "profilePromotionAbsent": True}
    assert not page.locator('aside [data-view="friends"], [data-friend-root], .friends-panels').count()
    page.evaluate("navigate('friends')")
    assert page.evaluate("view") == "settings"
    assert not page.locator("#steamAutoStart, #skinSharingEnabled, #reducedMotion").count()
    check_layout(page)

    case["stage"] = "screenshots"
    navigate(page, "gallery", ".gallery-delete")
    bell, folder = (page.locator(selector).bounding_box() for selector in (".notification-bell", ".header-downloads"))
    assert bell["x"] + bell["width"] <= folder["x"], "The folder must follow the bell"
    assert abs(bell["y"] - folder["y"]) <= 1, (bell, folder)
    previous = begin_download_arrival(page, api)
    screenshot = copy.deepcopy(api.images[0])
    page.locator(".gallery-download").first.click()
    case["screenshotArrival"] = check_download_arrival(page, api, previous, output, f"{width}-screenshot")
    last_action(api, "experienceDownloadScreenshot", id=api.active, name=screenshot["name"], token=screenshot["token"])
    for cycle in range(2):
        first_image = copy.deepcopy(api.images[0])
        page.locator(".gallery-delete").first.click()
        settle(page)
        last_action(api, "experienceDeleteScreenshots", id=api.active,
                    images=[{"name": first_image["name"], "token": first_image["token"]}])
        no_confirmation(page)
        assert page.locator(".gallery-card").count() == 2 and len(api.images) == 2
        page.locator('[data-experience="screenshotTrash"]').click()
        row = page.locator(".gallery-trash-batch")
        row.wait_for(state="visible")
        controls = row.locator(".gallery-trash-actions > .btn")
        restore, remove = (controls.nth(i).bounding_box() for i in range(2))
        assert abs(restore["y"] - remove["y"]) <= 1 and abs(restore["height"] - remove["height"]) <= 1
        assert controls.nth(1).inner_text().strip() == "Удалить"
        check_layout(page, dialog=True)
        batch = copy.deepcopy(api.trash[0])
        if cycle == 0:
            page.screenshot(path=str(output / f"{width}-screenshot-trash.png"))
            row.locator('[data-experience="restoreScreenshots"]').click()
            settle(page)
            last_action(api, "experienceRestoreScreenshots", id=api.active, batch=batch["id"])
            no_confirmation(page)
            assert page.locator(".gallery-card").count() == 3 and not api.trash
        else:
            token = row.locator('[data-experience="purgeScreenshots"]').get_attribute("data-gallery-token")
            assert token == batch["token"]
            row.locator('[data-experience="purgeScreenshots"]').click()
            settle(page)
            last_action(api, "experiencePurgeScreenshots", id=api.active, batch=batch["id"], token=token)
            assert not api.trash and len(api.images) == 2
            assert not page.locator("#dialog").evaluate("el => el.open"), "Deleting a trash batch reopened a modal"
            # Closing the shared dialog retains its hidden body until the next
            # modal. Verify the user-facing state and refreshed trash controls.
            assert page.locator(".gallery-trash-batch").is_hidden()
            trash_button = page.locator('[data-experience="screenshotTrash"]')
            assert trash_button.is_disabled() and trash_button.inner_text().strip() == "Удалённые"
            assert page.locator("#confirmScreenshotPurge, #confirmScreenshotDelete").count() == 0
            page.screenshot(path=str(output / f"{width}-screenshot-purged.png"))

    case["stage"] = "addon-filters-and-pagination"
    page.evaluate("navigate('addons')")
    page.locator("[data-care-content]").wait_for(state="visible")
    page.evaluate("openModrinth(active(), 'mods')")
    page.locator(".catalog-choice").first.wait_for(state="visible")
    assert page.locator(".catalog-external-sources").count() == 0
    query = "оптимизация & свет"
    page.locator(".catalog-search input").fill(query)
    page.locator(".catalog-search input").press("Enter")
    settle(page)
    searches = [row for row in api.requests if row["path"] == "/api/catalog/search"]
    assert searches[-1]["query"]["q"] == [query]
    assert page.locator('.catalog a[href*="curseforge.com"], .catalog a[href*="planetminecraft.com"]').count() == 0
    pager = page.locator(".catalog-pager")
    case["addonPagerBackground"] = effective_background(pager)
    case["addonPager"] = row_metrics(pager, ":scope > button, :scope > span")
    case["addonPagerPosition"] = pagination_position(page, "addons")
    page.locator("[data-catalog-filters]").click()
    footer = page.locator(".catalog-filter-footer")
    footer.wait_for(state="visible")
    metrics = row_metrics(footer, ":scope > button")
    assert [row["text"] for row in metrics] == ["К каталогу", "Сбросить фильтр", "Применить"], metrics
    assert max(row["width"] for row in metrics) - min(row["width"] for row in metrics) <= 1, metrics
    check_layout(page, dialog=True)
    page.screenshot(path=str(output / f"{width}-addon-filters.png"))
    page.locator('[data-group="category"][data-value="optimization"]').click()
    page.locator("[data-filter-apply]").click()
    settle(page)
    searches = [row for row in api.requests if row["path"] == "/api/catalog/search"]
    assert json.loads(searches[-1]["query"]["filters"][0]) == {"category": ["optimization"]}
    page.locator("[data-catalog-filters]").click()
    page.locator("[data-filter-reset]").click()
    page.locator("[data-filter-apply]").click()
    settle(page)
    assert page.evaluate("catalogPreferences.get(active().id + '/mods').preset.filters") == "{}"
    previous_searches = sum(row["path"] == "/api/catalog/search" for row in api.requests)
    page.locator("[data-catalog-filters]").click()
    page.locator('[data-group="category"][data-value="utility"]').click()
    page.locator("[data-filter-cancel]").click()
    settle(page)
    assert page.locator("#catalogFilterPanel").is_hidden()
    assert page.evaluate("catalogPreferences.get(active().id + '/mods').preset.filters") == "{}"
    assert sum(row["path"] == "/api/catalog/search" for row in api.requests) == previous_searches
    page.locator("#dialogClose").click()

    case["stage"] = "build-error-clear"
    page.evaluate("kind='errors';navigate('addons')")
    clear_errors = page.locator('[data-experience="clearBuildErrors"]')
    wait_for_ui(page, "document.querySelector('[data-experience=clearBuildErrors]')?.disabled === false")
    export_errors = page.locator('[data-experience="exportBuildErrors"]')
    assert page.locator(".build-error-actions > button:visible").all_inner_texts() == ["Выгрузить", "Очистить"]
    assert export_errors.is_visible() and export_errors.is_enabled()
    assert clear_errors.is_visible() and clear_errors.is_enabled()
    case["errorActions"] = [{"text": button.inner_text(), **button.bounding_box()} for button in (export_errors, clear_errors)]
    clear_errors.click()
    settle(page)
    last_action(api, "experienceClearBuildErrors", id="profile-a", throughId=1)
    no_confirmation(page)
    assert "Новая ошибка после открытия истории" in page.locator("[data-error-list]").text_content()
    assert "Старая ошибка сборки" not in page.locator("[data-error-list]").text_content()
    assert clear_errors.is_enabled()
    clear_errors.click()
    settle(page)
    last_action(api, "experienceClearBuildErrors", id="profile-a", throughId=3)
    assert clear_errors.is_disabled() and "Пока нет записанных ошибок." in page.locator("[data-error-list]").inner_text()
    assert export_errors.is_hidden() and export_errors.is_disabled()
    assert len(api.build_error_rows["profile-b"]) == 1, "Clear affected another build"
    check_layout(page)

    case["stage"] = "backup-delete-and-notification-history"
    # History is no longer an action on the per-world datapacks screen.
    # Exercise retained backup data through the legacy view API separately.
    assert page.locator('[data-kind="worlds"]').inner_text().strip() == "Датапаки"
    assert not page.locator('[data-care="history"]').count()
    page.evaluate("document.querySelector('#view').innerHTML=BuildCareUI.worlds(active())")
    page.locator('[data-care="history"]').first.click()
    delete_copy = page.locator('[data-care-delete-snapshot="copy-a"]')
    delete_copy.wait_for(state="visible")
    assert delete_copy.locator("svg").count() == 1, "Backup removal needs a trash icon"
    assert delete_copy.get_attribute("aria-label"), "Backup removal needs an accessible name"
    check_layout(page, dialog=True)
    page.screenshot(path=str(output / f"{width}-world-copies.png"))
    delete_copy.click()
    settle(page)
    last_action(api, "careDeleteSnapshot", id=api.active, snapshot="copy-a")
    assert len(api.snapshots) == 2 and delete_copy.is_enabled(), "Failed deletion removed a copy or left its button locked"
    notice_in_history(page, api, "Копия используется другой операцией.", "error")
    delete_copy.click()
    wait_for_ui(page, "!document.querySelector('[data-care-delete-snapshot=\"copy-a\"]')")
    settle(page)
    assert len(api.snapshots) == 1 and page.locator(".care-point").count() == 1
    notice_in_history(page, api, "Резервная копия удалена.", "success")
    page.locator("#dialogClose").click()
    page.locator(".notification-bell").click()
    page.locator(".notification-history").wait_for(state="visible")
    settle(page)
    assert "Копия используется другой операцией." in page.locator(".notification-history .error").inner_text()
    assert "Резервная копия удалена." in page.locator(".notification-history").inner_text()
    assert not page.locator(".notification-dot").is_visible()
    assert page.locator("#notice").is_hidden()
    page.screenshot(path=str(output / f"{width}-notification-history.png"))
    page.locator("#dialogClose").click()

    case["stage"] = "build-actions"
    navigate(page, "builds", '[data-export-build="profile-a"]')
    publications_before = copy.deepcopy(api.publications)
    sharing_disabled(page, api)
    previous = begin_download_arrival(page, api)
    case["nativeExport"] = {"expectedFilename": "blockharbor-profile-a.zip", "status": "waiting-for-native-receipt",
                            "coverage": "UI receipt and exact ZIP roundtrip; real OS saving is covered by API tests"}
    with page.expect_response(lambda reply: urlsplit(reply.url).path == "/api/build-export" and reply.request.method == "POST") as export_event:
        page.locator('[data-export-build="profile-a"]').click()
    reply = export_event.value
    receipt = reply.json()
    assert reply.status == 200 and receipt.get("saved") is True, receipt
    assert receipt["name"] == "blockharbor-profile-a.zip" and "download" not in receipt, receipt
    case["exportArrival"] = check_download_arrival(page, api, previous, output, f"{width}-export")
    raw = api.native_exports[receipt["name"]]
    artifact = output / f"{width}-native-export.zip"
    artifact.write_bytes(raw)
    assert artifact.read_bytes() == raw
    with zipfile.ZipFile(artifact) as archive:
        assert archive.testzip() is None, "Native export fixture ZIP is corrupt"
        case["nativeExport"]["zipEntries"] = archive.namelist()
        case["nativeExport"]["exportPayload"] = json.loads(archive.read("fixture.json"))
        assert case["nativeExport"]["exportPayload"] == {"id": "profile-a", "worlds": False}, case["nativeExport"]
    digest = hashlib.sha256(raw).hexdigest()
    case["nativeExport"].update(name=receipt["name"], bytes=len(raw), sha256=digest,
                               artifact=artifact.name, status="native-receipt-verified")
    settle(page)
    assert api.exports == [{"id": "profile-a", "worlds": False, "saveToDownloads": True}]
    assert not case["browserDownloads"] and not case["popups"], case["nativeExport"]
    assert not any(row["path"].startswith("/api/build-download/") for row in api.requests)
    assert not any(cookie["name"] == "bh_export" for cookie in page.context.cookies())
    assert api.notifications == previous["notifications"], "Export created a delayed success notification"
    no_confirmation(page)
    with page.expect_file_chooser() as chooser_event:
        page.locator('[data-act="importBuild"]').click()
    with page.expect_response(lambda reply: urlsplit(reply.url).path == "/api/build-import/install" and reply.request.method == "POST") as install_event:
        chooser_event.value.set_files({"name": receipt["name"], "mimeType": "application/zip", "buffer": artifact.read_bytes()})
    settle(page)
    assert install_event.value.status == 200 and install_event.value.json()["state"] == "installing"
    assert page.locator("[data-import-install]").is_hidden(), "A ready archive still requires an extra install click"
    assert api.import_payload["sha256"] == digest and api.import_payload["bytes"] == len(raw), "Preview changed the exported ZIP bytes"
    assert page.locator("#buildImportHost").count() == 0, "Import added a persistent panel to the build list"
    assert page.locator(".build-import").count() == 0, "Import details opened without a user request"
    page.locator("#downloadProgress:not([hidden])").wait_for(state="visible")
    assert page.locator("[data-download-title]").inner_text() == "Импорт сборки"
    no_confirmation(page)
    check_layout(page)
    page.screenshot(path=str(output / f"{width}-import-automatic.png"))
    assert page.locator("#downloadProgress").is_visible(), "Automatic import has no bottom progress indicator"
    assert not api.imports and not any(row["id"] == "profile-imported" for row in api.profiles), "Installation published an unfinished build"
    api.finish_import()
    page.locator('[data-profile="profile-imported"]').wait_for(state="visible")
    settle(page)
    assert len(api.imports) == 1 and api.imports[0]["exportPayload"] == {"id": "profile-a", "worlds": False}
    assert api.imports[0]["sha256"] == digest and api.imports[0]["bytes"] == len(raw), "UI import changed exported ZIP bytes"
    assert page.locator("#buildZipPick").is_enabled()
    case["import"] = copy.deepcopy(api.imports[0])
    assert not any(row["path"] == "/api/build-import" for row in api.requests), "UI used the retired one-step import endpoint"
    page.locator("#downloadProgress").wait_for(state="hidden")
    assert page.locator(".build-import").count() == 0, "Completed import left a result panel on screen"
    deadline = time.monotonic() + 5
    while api.import_session is not None and time.monotonic() < deadline:
        page.wait_for_timeout(50)
    assert api.import_session is None, "Completed import did not automatically discard its preview token"
    no_confirmation(page)
    sharing_disabled(page, api)
    for cycle in range(2):
        page.locator('[data-remove-build="profile-a"]').click()
        settle(page)
        last_action(api, "deleteBuild", id="profile-a")
        no_confirmation(page)
        assert page.locator('[data-profile="profile-a"]').count() == 0
        open_archive(page)
        restore = page.locator('[data-restore-build="profile-a"]')
        purge = page.locator('[data-purge-build="profile-a"]')
        a, b = restore.bounding_box(), purge.bounding_box()
        assert abs(a["height"] - b["height"]) <= 1, (a, b)
        check_layout(page)
        if cycle == 0:
            page.screenshot(path=str(output / f"{width}-deleted-builds.png"))
            restore.click()
            settle(page)
            last_action(api, "restoreBuild", id="profile-a")
            no_confirmation(page)
            assert page.locator('[data-profile="profile-a"]').count() == 1 and not api.deleted
        else:
            purge.click()
            settle(page)
            last_action(api, "purgeBuild", id="profile-a")
            wait_for_ui(page, "state.job && state.job.busy")
            assert purge.is_disabled() and restore.is_disabled(), "Purge unlocked before the job completed"
            page.evaluate("render()")
            settle(page)
            open_archive(page)
            assert purge.is_disabled() and restore.is_disabled(), "Re-render lost the purge lock"
            no_confirmation(page)
            complete_job(page, api)
            assert not api.deleted and page.locator('[data-purge-build="profile-a"]').count() == 0

    case["stage"] = "create-and-headers"
    api.steam_supported = False
    page.locator('[data-act="create"]').click()
    wait_for_ui(page, "document.querySelector('[name=createBuildSubmit]') && !document.querySelector('[name=createBuildSubmit]').disabled")
    assert page.locator("#newForm #loader").input_value() == "forge", "A new build must initially select Forge"
    assert page.locator("#newForm #loader option").evaluate_all("options => options.map(option => option.value)") == ["forge", "fabric", "neoforge", "quilt", "vanilla"]
    assert page.locator("#loaderStatus").get_attribute("data-state") == "supported"
    assert page.locator("[name=createBuildSubmit]").evaluate("el => el.form.id") == "newForm"
    wait_for_ui(page, "document.querySelector('#buildSteamStatus')?.textContent.includes('пока не реализовано')")
    check_build_version_list(page, api, output, width)
    case["createActions"] = row_metrics(page.locator("#newForm .new-build-actions"), ":scope > button")
    case["initialLoader"] = "forge"
    case["loaderOrder"] = ["forge", "fabric", "neoforge", "quilt", "vanilla"]
    assert [row["text"] for row in case["createActions"]] == ["Создать сборку", "Обновить список версий"]
    assert page.locator("#dialogHeaderActions [name=createBuildSubmit]").count() == 0
    requests_before_refresh = len(api.requests)
    page.locator('#newForm [data-act="versions"]').click()
    wait_for_ui(page, "!document.querySelector('[name=createBuildSubmit]').disabled")
    settle(page)
    assert any(row["path"] == "/api/releases" for row in api.requests[requests_before_refresh:]), "Refresh versions did not reload its catalog"
    case["headers"]["new-build"] = header_metrics(page)
    page.screenshot(path=str(output / f"{width}-new-build.png"))
    assert page.locator("#buildName").evaluate("el => el.autocomplete === 'off' && !el.spellcheck && el.form.autocomplete === 'off' && !el.list")
    page.locator("#buildName").fill("Сборка без лишних подтверждений")
    page.locator("#newForm [name=createBuildSubmit]").click()
    wait_for_ui(page, "!document.querySelector('#dialog').open")
    settle(page)
    last_action(api, "create", name="Сборка без лишних подтверждений", loader="forge", allowWithoutSteam=True)
    assert sum(row["action"] == "create" for row in api.actions) == 1
    assert any(row["id"] == "profile-created" for row in api.profiles)
    assert page.locator("#steamCompatibilityDialog").count() == 0
    notice_in_history(page, api, "Сборка создана.", "success")
    api.steam_supported = True
    navigate(page, "builds", '[data-export-build="profile-b"]')
    sharing_disabled(page, api)

    case["stage"] = "catalog-and-compact-header"
    page.locator('[data-act="packCatalog"]').click()
    page.locator("[data-pack-project]").first.wait_for(state="visible")
    settle(page)
    sharing_disabled(page, api)
    assert page.locator('.pack-search [name="q"]').get_attribute("placeholder") == "Название модпака"
    assert page.locator("[data-pack-project]").count() == 8
    if page.evaluate("CSS.supports('appearance', 'base-select') && CSS.supports('width', 'anchor-size(width)')"):
        for key in ("version", "loader", "category", "sort"):
            check_dialog_picker(page, f'[data-pack-filter="{key}"]')
            page.keyboard.press("Escape")
    pager = page.locator(".pack-pagination")
    pager_top = pager.bounding_box()["y"]
    case["packPagerPosition"] = pagination_position(page, "packs")
    for row in pager.locator(".pack-pager").all():
        assert row.evaluate("""el => {const r=el.getBoundingClientRect(), a=el.firstElementChild.getBoundingClientRect(), b=el.lastElementChild.getBoundingClientRect();
          return Math.abs((a.left+b.right)/2-(r.left+r.right)/2)<=1 && Math.abs((a.top+a.bottom)/2-(r.top+r.bottom)/2)<=1; }"""), "Pack pagination is not centered"
    assert effective_background(pager) == case["addonPagerBackground"], "Pack pager background differs from the add-on catalog"
    results = page.locator(".pack-results")
    assert results.bounding_box()["y"] + results.bounding_box()["height"] <= pager_top + 1, "Pack results overlap pagination"
    results.evaluate("el => el.scrollTop = el.scrollHeight")
    settle(page)
    assert abs(pager.bounding_box()["y"] - pager_top) <= 1, "Scrolling moved pack pagination"
    page.screenshot(path=str(output / f"{width}-pack-catalog.png"))
    github = page.locator("[data-pack-github]")
    assert github.get_attribute("aria-pressed") == "false"
    github.click()
    settle(page)
    assert github.get_attribute("aria-pressed") == "true"
    assert any(row["query"].get("action") == ["packSearch"] and row["query"].get("source") == ["github"]
               for row in api.requests)
    assert github.evaluate("el => el.form.scrollWidth <= el.form.clientWidth + 1")
    page.screenshot(path=str(output / f"{width}-pack-github.png"))
    github.click()
    settle(page)
    assert github.get_attribute("aria-pressed") == "false"
    trigger = page.locator("[data-pack-project]").first
    assert trigger.inner_text().strip() == "Установить"
    trigger.click()
    releases = page.locator(".pack-card").first.locator("[data-pack-version]")
    releases.first.wait_for(state="visible")
    assert releases.count() == 2
    descriptions = page.locator(".pack-card").first.locator(".catalog-version")
    assert "NeoForge" in descriptions.first.inner_text() and "Бета" in descriptions.first.inner_text()
    assert "Minecraft 1.20.1" in descriptions.last.inner_text() and "Fabric" in descriptions.last.inner_text()
    assert descriptions.first.evaluate("el => !el.closest('button, a, [role=button]')")
    assert releases.first.inner_text().strip() == "Установить"
    assert page.locator(".pack-art").first.evaluate("el => Math.min(el.offsetWidth, el.offsetHeight) >= 56")
    descriptions.first.click()
    assert page.locator('.pack-dialog[data-pack-view="catalog"] .pack-search').is_visible()
    assert trigger.get_attribute("aria-expanded") == "true"
    assert abs(pager.bounding_box()["y"] - pager_top) <= 1
    assert not any(row["action"] in ("packPreview", "packInstall") for row in api.actions)
    page.keyboard.press("Escape")
    assert page.locator("#dialog").is_visible() and trigger.get_attribute("aria-expanded") == "false"
    trigger.locator("svg").click()
    releases.last.wait_for(state="visible")
    check_layout(page, dialog=True)
    case["headers"]["release"] = header_metrics(page)
    page.screenshot(path=str(output / f"{width}-pack-releases.png"))
    page.set_viewport_size({"width": 640, "height": height})
    check_layout(page, dialog=True)
    case["headers"]["release-640"] = header_metrics(page)
    release = releases.last
    release.scroll_into_view_if_needed()
    assert release.evaluate("""el => { const r = el.getBoundingClientRect();
      return document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)?.closest('button') === el;
    }"""), "The selected inline release is not reachable at narrow widths"
    page.screenshot(path=str(output / f"{width}-header-640.png"))
    release.click()
    wait_for_ui(page, "state.job && state.job.busy")
    settle(page)
    last_action(api, "packPreview", project="pack-0", version="pack-release")
    last_action(api, "packInstall", token="preview-token", name="Небольшая сборка", allowWithoutSteam=True)
    assert sum(row["action"] == "packInstall" for row in api.actions) == 1
    assert page.locator(".pack-preview, #steamCompatibilityDialog").count() == 0
    no_confirmation(page)
    complete_job(page, api)
    assert any(row["id"] == "pack-installed" for row in api.profiles)
    page.evaluate("""() => { window.__steamHeaderPrompt = showSteamCompatibilityWarning(
      {unknown:true}, [{version:'1.20.1', loader:'quilt'}]); }""")
    page.locator("#steamCompatibilityDialog").wait_for(state="visible")
    case["headers"]["steam-640"] = header_metrics(page, "#steamCompatibilityDialog")
    page.locator("#steamCompatibilityDialog > .dialog-top [data-steam-cancel]").click()
    assert page.evaluate("window.__steamHeaderPrompt") is False
    page.set_viewport_size({"width": width, "height": height})
    page.locator('[data-act="packCatalog"]').click()
    page.locator("[data-pack-project]").first.wait_for(state="visible")
    settle(page)
    sharing_disabled(page, api)
    assert api.publications == publications_before, "Disabling the UI changed an existing publication"
    page.locator("#dialogClose").click()
    assert not api.errors, api.errors
    case["stage"] = "complete"


def main():
    from playwright.sync_api import sync_playwright

    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("artifacts/ui-refinements"))
    parser.add_argument("--browser", default=next((shutil.which(name) for name in ("google-chrome", "chromium", "chromium-browser") if shutil.which(name)), None))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    executable = args.browser
    assert executable, "Chromium is required"
    report = []
    with sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=executable, headless=True,
                                         args=["--no-sandbox", "--disable-dev-shm-usage"])
        try:
            for width, height in ((1440, 900), (820, 700)):
                api = RefinementAPI()
                case = {"viewport": [width, height], "result": "FAIL", "stage": "startup", "headers": {},
                        "browserDownloads": [], "popups": []}
                report.append(case)
                context = browser.new_context(viewport={"width": width, "height": height},
                                              reduced_motion="reduce", accept_downloads=True)
                page = context.new_page()
                server = LoopbackFixture(api)
                case["origin"] = server.origin
                errors = []
                case["requestFailures"] = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.on("download", lambda download: case["browserDownloads"].append(
                    {"url": download.url, "filename": download.suggested_filename}))
                context.on("page", lambda popup: case["popups"].append(popup.url))
                page.on("requestfailed", lambda request: case["requestFailures"].append(
                    {"url": request.url, "method": request.method, "failure": request.failure}))
                page.add_init_script("""window.__pendingRequests = 0;
                  const originalFetch = window.fetch;
                  window.fetch = async (...args) => { window.__pendingRequests++;
                    try { return await originalFetch(...args); } finally { window.__pendingRequests--; } };""")
                def block_external(route):
                    api.errors.append("Unexpected external request: " + route.request.url)
                    route.abort()
                # API requests and ZIP import bytes reach the real loopback
                # fixture. Native saving is modeled by its JSON receipt.
                page.route(re.compile(r"^(?!" + re.escape(server.origin + "/") + r")"), block_external)
                try:
                    page.goto(server.origin + "/#" + TOKEN)
                    wait_for_ui(page, "typeof state !== 'undefined' && state && window.ExperienceUI")
                    check_screens(page, api, args.output, width, height, case)
                    assert not errors, "; ".join(errors)
                    assert not case["browserDownloads"] and not case["popups"], "Export opened a browser download or another page"
                    case["result"] = "PASS"
                    print(f"PASS: 2.6.24 UX at {width}x{height}", flush=True)
                except Exception as error:
                    case["error"] = type(error).__name__ + ": " + str(error)
                    case["traceback"] = traceback.format_exc()
                    try:
                        page.screenshot(path=str(args.output / f"{width}-failure.png"))
                        (args.output / f"{width}-failure.html").write_text(page.content(), encoding="utf-8")
                    except Exception as capture_error:
                        case["captureError"] = repr(capture_error)
                    print(f"FAIL: {width}x{height}, {case['stage']}: {error}", flush=True)
                    print(case["traceback"], flush=True)
                finally:
                    case["pageErrors"], case["apiErrors"] = errors, api.errors
                    case["actions"], case["exports"], case["imports"] = api.actions, api.exports, api.imports
                    case["requests"], case["nativeExportReceipts"] = api.requests, api.native_export_receipts
                    context.close()
                    server.close()
        finally:
            browser.close()
            (args.output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    raise SystemExit(0 if all(case["result"] == "PASS" for case in report) else 1)


if __name__ == "__main__":
    main()
