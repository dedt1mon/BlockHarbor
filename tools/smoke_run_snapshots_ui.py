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
import time
import traceback
from urllib.parse import parse_qs, urlsplit

from smoke_ui_browser import open_archived_panel, FixtureAPI, ORIGIN, TOKEN, geometry, settle, wait_for_ui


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
            "copy": {"available": True, "reason": None},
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
        self.copy_error = None
        self.hold_copy = False
        self.held_copy = None
        self.copy_counter = 0
        self.copy_name = ""
        self.new_profiles = []
        self.active_copy = None
        self.pending_copies = []
        self.pending_copy_busy = False
        self.pending_copy_message = ""
        self.recovery_error = None
        self.preparation_item = None
        self.preparation_error = None
        self.preparation_counter = 0
        self.candidates_enabled = False
        self.candidate_selection_enabled = False
        self.candidate_copy_enabled = False
        self.catalog_copy_enabled = False
        self.shared_inputs_enabled = False
        self.shared_datapacks_enabled = False
        self.shared_input_language = "ru"
        self.guest_enabled = False
        self.guest_available = True
        self.guest_items = []
        self.guest_claims = {}
        self.guest_counter = 0
        self.world_enabled = False
        self.world_resources_enabled = False
        self.world_inputs_enabled = False
        self.world_config_enabled = False
        self.world_composition_enabled = False
        self.world_include = True
        self.world_payload = {"format": "BlockHarborWorldObservations/1", "items": []}
        self.world_language = "ru"
        self.world_job_error = False
        self.hold_world_job = False
        self.held_world_job = None
        self.world_job_reads = 0
        self.shared_input_choices = {}
        self.shared_input_revision = 40
        self.shared_input_files = [
            {"path": "config/pack & shared.toml", "kind": "config", "size": 3072},
            {"path": "defaultconfigs/recipes.toml", "kind": "config", "size": 1024},
            {"path": "kubejs/server_scripts/start.js", "kind": "script", "size": 512},
            {"path": "scripts/start.zs", "kind": "script", "size": 2048},
        ]
        self.shared_input_error = None
        self.hold_shared_input = False
        self.held_shared_input = None
        self.candidate_error = None
        self.candidate_counter = 0
        self.candidate_profiles = []
        self.candidate_searches = {}
        self.latest_candidate_search = None
        self.candidate_recheck_error = None
        self.candidate_recheck_counter = 0
        self.search_copy_counter = 0
        self.search_copy_claims = {}
        self.search_copy_responses = []
        self.search_copy_error = None
        self.search_copy_lost_ack = False
        self.runs = [captured(0, execution={"status": "isolated", "scope": "classpath", "revisionId": "9" * 64,
                                          "fileCount": 4, "byteCount": 8192}),
                     captured(1), captured(2, capture="unavailable", reason="unsupported-launch-mode",
                                                     snapshotId=None, runtime=None, fileCount=None, byteCount=None,
                                                     copy={"available": False, "reason": "snapshot-unavailable"})]

    def state(self):
        self.state_reads += 1
        value = super().state()
        value["profiles"] = [copy.deepcopy(self.profile), {**self.profile, "id": PROFILE_IDS[1],
                              "name": "Аврора — отдельная сборка для проверки"}, *copy.deepcopy(self.new_profiles),
                              *copy.deepcopy(self.candidate_profiles)]
        if self.active_copy:
            value["active"] = self.active_copy
        value.update(buildProfile="development" if self.development else "stable",
                     runSnapshots={"phase": "M1a", "compatibility": "unconfirmed", "shareable": False,
                                   "preparation": "local-copy-v1",
                                   "runs": copy.deepcopy(self.runs)})
        if self.candidates_enabled:
            value["runSnapshots"]["candidates"] = "local-profiles-v1"
            if self.candidate_selection_enabled:
                value["runSnapshots"]["candidateSelection"] = "rechecked-local-v1"
            if self.candidate_copy_enabled:
                value["runSnapshots"]["candidateCopy"] = "search-bound-local-v1"
        if self.catalog_copy_enabled:
            value["runSnapshots"]["catalogCopy"] = "modrinth-selected-inputs-v1"
        if self.shared_inputs_enabled:
            value["runSnapshots"]["sharedInputs"] = "explicit-shared-inputs-v1"
            if self.shared_datapacks_enabled:
                value["runSnapshots"]["sharedDatapacks"] = "explicit-global-datapack-zips-v1"
                value["language"] = self.shared_input_language
        if self.guest_enabled:
            value["runSnapshots"]["guestPreparation"] = "durable-local-v1"
        if self.world_enabled:
            value["runSnapshots"]["worldObservation"] = ("neoforge-local-world-v5" if self.world_composition_enabled
                else "neoforge-local-world-v4" if self.world_config_enabled
                else "neoforge-local-world-v3" if self.world_inputs_enabled
                else "neoforge-local-world-v2" if self.world_resources_enabled else "neoforge-local-world-v1")
            value["language"] = self.world_language
            value["gameRunning"] = bool(self.job.get("gameRunning"))
            value["runningProfiles"] = copy.deepcopy(self.job.get("runningProfiles", []))
            if self.world_include:
                value["worldObservations"] = copy.deepcopy(self.world_payload)
        value["runGuestPreparations"] = self.guest_state()
        value["runSnapshotCopies"] = self.pending_copy_state()
        value["runSnapshotPreparation"] = self.snapshot_preparation_state()
        return value

    def pending_copy_state(self):
        return {"format": "BlockHarborPendingCopies/1",
                "busy": self.pending_copy_busy or bool(self.job.get("busy") and self.job.get("kind") == "run-snapshot-copy"),
                "items": copy.deepcopy(self.pending_copies), "message": self.pending_copy_message}

    def snapshot_preparation_state(self):
        item = copy.deepcopy(self.preparation_item)
        if item and item["profileId"] != (self.active_copy or self.profile["id"]):
            item = None
        return {"format": "BlockHarborSnapshotPreparation/1", "item": item}

    def action(self, data):
        if data["action"] == "startRunGuestPreparation":
            self.actions.append(copy.deepcopy(data))
            assert self.guest_enabled and self.guest_available and self.development
            mode = data["mode"]
            assert set(data) == ({"action", "searchJob", "snapshotId", "mode", "profileId"} if mode == "existing" else
                                 {"action", "searchJob", "snapshotId", "mode", "name", "allowCatalog"})
            assert data["searchJob"] == self.latest_candidate_search
            search = self.candidate_searches[data["searchJob"]]
            assert data["snapshotId"] == search["sourceSnapshotId"]
            if data["searchJob"] in self.guest_claims:
                claim = self.guest_claims[data["searchJob"]]
                assert claim["request"] == data
                return {"operationId": claim["operationId"], "job": None, "replayed": True}
            assert not self.job["busy"] and mode in {"copy", "existing"}
            exact = [row for row in search["rows"] if row["compositionMatch"] == "exact"]
            self.guest_counter += 1
            operation_id = f"{1800 + self.guest_counter:032x}"
            if mode == "existing":
                target = next(row for row in exact if row["profileId"] == data["profileId"])
                profile_id, name, allow_catalog = target["profileId"], target["name"], False
            else:
                assert not exact and type(data["allowCatalog"]) is bool
                assert not data["allowCatalog"] or self.catalog_copy_enabled
                assert 1 <= len(data["name"]) <= 48 and data["name"] == data["name"].strip()
                profile_id, name, allow_catalog = operation_id, data["name"], data["allowCatalog"]
            item = {"operationId": operation_id, "profileId": profile_id, "name": name, "sourceSnapshotId": data["snapshotId"],
                    "runtime": {"minecraft": "1.21.1", "loader": "neoforge", "loaderVersion": "21.1.267", "installedId": "neoforge-21.1.267"},
                    "mode": mode, "stage": "copying" if mode == "copy" else "verifying", "status": "busy", "canResume": False,
                    "canCancel": True, "canLaunch": False, "allowCatalog": allow_catalog, "message": ""}
            self.guest_items.append(item)
            self.guest_claims[data["searchJob"]] = {"request": copy.deepcopy(data), "operationId": operation_id}
            self.guest_job(item, "start")
            return {"operationId": operation_id, "job": self.job["id"], "replayed": False}
        if data["action"] == "resumeRunGuestPreparation":
            self.actions.append(copy.deepcopy(data))
            assert set(data) == {"action", "operationId"} and not self.job["busy"]
            item = next(row for row in self.guest_items if row["operationId"] == data["operationId"])
            assert item["canResume"]
            item.update(status="busy", canResume=False)
            self.guest_job(item, "resume")
            return {"operationId": item["operationId"], "job": self.job["id"], "replayed": False}
        if data["action"] == "cancelRunGuestPreparation":
            self.actions.append(copy.deepcopy(data))
            assert set(data) == {"action", "operationId"}
            item = next(row for row in self.guest_items if row["operationId"] == data["operationId"])
            assert item["canCancel"] and self.job["operationId"] == item["operationId"]
            item.update(status="cancelling", canResume=False, canCancel=False)
            self.job.update(cancelRequested=True, message="Подготовка отменяется…")
            return {"ok": True, "operationId": item["operationId"], "cancelRequested": True}
        if data["action"] == "play" and "guestPreparationId" in data:
            self.actions.append(copy.deepcopy(data))
            assert set(data) == {"action", "id", "allowWithoutSteam", "guestPreparationId"}
            item = next(row for row in self.guest_items if row["operationId"] == data["guestPreparationId"])
            assert item["canLaunch"] and item["profileId"] == data["id"] and not self.job["busy"]
            self.job = {"id": f"{2100 + len(self.actions):010x}", "kind": "play", "busy": False, "ok": True,
                        "message": "Проверенный запуск принят."}
            return {"job": self.job["id"]}
        if data["action"] in {"getRunSharedInputs", "saveRunSharedInputs"}:
            self.actions.append(copy.deepcopy(data))
            assert self.shared_inputs_enabled and self.development
            saving = data["action"] == "saveRunSharedInputs"
            assert set(data) == ({"action", "profileId", "revision", "paths"} if saving else {"action", "profileId"})
            result = self.shared_input_state(data["profileId"])
            if saving:
                assert data["revision"] == result["revision"] and not self.job["busy"]
                assert data["paths"] == sorted(set(data["paths"]))
                assert all(path in {row["path"] for row in self.shared_input_files} for path in data["paths"])
                selected = [row for row in self.shared_input_files if row["path"] in data["paths"]]
                assert len(selected) <= 128
                assert sum(row["size"] for row in selected if row["kind"] != "datapack") <= 32 * 1024**2
                assert sum(row["kind"] == "datapack" for row in selected) <= 32
                assert sum(row["size"] for row in selected if row["kind"] == "datapack") <= 256 * 1024**2
                self.shared_input_choices[data["profileId"]] = list(data["paths"])
                self.shared_input_revision += 1
                result = self.shared_input_state(data["profileId"])
            return result
        if data["action"] == "select":
            self.actions.append(copy.deepcopy(data))
            assert set(data) == {"action", "id"}
            assert data["id"] in {*PROFILE_IDS, *(row["id"] for row in self.new_profiles),
                                  *(row["id"] for row in self.candidate_profiles)}
            self.active_copy = data["id"]
            return {"ok": True}
        if data["action"] == "prepareRunSnapshotCopy":
            self.actions.append(copy.deepcopy(data))
            assert set(data) == {"action", "profileId", "snapshotId"} and not self.job["busy"]
            item = self.preparation_item
            assert item and item["canPrepare"] and data["profileId"] == item["profileId"] and data["snapshotId"] == item["snapshotId"]
            self.preparation_counter += 1
            self.job = {"id": f"{700 + self.preparation_counter:010x}", "busy": True, "ok": True,
                        "kind": "run-snapshot-prepare", "profileId": item["profileId"], "sourceSnapshotId": item["snapshotId"],
                        "cancellable": True, "cancelRequested": False,
                        "message": "Подготовка файлов Minecraft и Java · 3 МБ / 12 МБ"}
            return {"job": self.job["id"]}
        if data["action"] == "cancelRunSnapshotPreparation":
            self.actions.append(copy.deepcopy(data))
            assert set(data) == {"action", "job"} and data["job"] == self.job["id"] and self.job["kind"] == "run-snapshot-prepare"
            self.job.update(cancelRequested=True, message="Отменяем подготовку Minecraft…")
            return {"ok": True, "cancelRequested": True}
        if data["action"] in {"resumeRunSnapshotCopy", "discardRunSnapshotCopy"}:
            self.actions.append(copy.deepcopy(data))
            assert set(data) == {"action", "copyId"} and not self.job["busy"]
            item = next(row for row in self.pending_copies if row["id"] == data["copyId"])
            discard = data["action"] == "discardRunSnapshotCopy"
            assert item["canCancel" if discard else "canResume"] and not self.pending_copy_busy
            self.copy_counter += 1
            self.copy_name = item["name"]
            self.job = {"id": f"{500 + self.copy_counter:010x}", "busy": True, "ok": True,
                        "kind": "run-snapshot-copy", "copyId": item["id"], "cancellable": not discard,
                        "cancelRequested": False, "sourceSnapshotId": item["snapshotId"],
                        "message": "Убираем незавершённую копию сборки…" if discard else "Продолжаем создание сборки из сохранённых файлов…"}
            if discard:
                self.job["copyOperation"] = "discard"
            return {"job": self.job["id"]}
        if data["action"] == "findRunSnapshotCandidates":
            self.actions.append(copy.deepcopy(data))
            assert set(data) == {"action", "runId", "snapshotId"}
            assert data["runId"] == RUN_IDS[0] and data["snapshotId"] == SNAPSHOT_IDS[0]
            assert not self.job["busy"]
            self.candidate_counter += 1
            self.job = {"id": f"{200 + self.candidate_counter:010x}", "busy": True, "ok": True,
                        "kind": "run-snapshot-candidates", "cancellable": True, "cancelRequested": False,
                        "sourceSnapshotId": SNAPSHOT_IDS[0], "message": "Проверяем местные сборки…"}
            self.latest_candidate_search = self.job["id"]
            return {"job": self.job["id"]}
        if data["action"] == "cancelRunSnapshotCandidates":
            self.actions.append(copy.deepcopy(data))
            assert set(data) == {"action", "job"} and data["job"] == self.job["id"]
            assert self.job["kind"] == "run-snapshot-candidates" and self.job["busy"]
            self.job.update(cancelRequested=True, message="Отменяем…")
            return {"ok": True, "cancelRequested": True}
        if data["action"] == "recheckRunSnapshotCandidate":
            self.actions.append(copy.deepcopy(data))
            self.candidate_recheck_target(data)
            self.candidate_recheck_counter += 1
            self.job = {"id": f"{900 + self.candidate_recheck_counter:010x}", "busy": True, "ok": True,
                        "kind": "run-snapshot-candidate-recheck", "cancellable": True, "cancelRequested": False,
                        "searchJob": data["searchJob"], "sourceSnapshotId": data["snapshotId"],
                        "profileId": data["profileId"], "message": "Повторно проверяем выбранную сборку…"}
            return {"job": self.job["id"]}
        if data["action"] == "cancelRunSnapshotCandidateRecheck":
            self.actions.append(copy.deepcopy(data))
            assert set(data) == {"action", "job"} and data["job"] == self.job["id"]
            assert self.job["kind"] == "run-snapshot-candidate-recheck" and self.job["busy"]
            self.job.update(cancelRequested=True, message="Отменяем проверку выбранной сборки…")
            return {"ok": True, "cancelRequested": True}
        if data["action"] == "createRunSnapshotSearchCopy":
            self.actions.append(copy.deepcopy(data))
            self.search_copy_target(data)
            claim = self.search_copy_claims.get(data["searchJob"])
            if claim:
                assert claim["name"] == data["name"] and claim["job"] == self.job["id"]
                assert claim["allowCatalog"] is data.get("allowCatalog", False)
                assert self.job["kind"] == "run-snapshot-copy" and self.job["copyOperation"] == "search"
                assert claim["copyId"] == self.job["copyId"] and data["searchJob"] == self.job["searchJob"]
                assert data["snapshotId"] == self.job["sourceSnapshotId"]
                ack = {"job": claim["job"], "copyId": claim["copyId"], "replayed": True}
            else:
                assert not self.job["busy"]
                self.search_copy_counter += 1
                copy_id = f"{1200 + self.search_copy_counter:032x}"
                self.job = {"id": f"{1200 + self.search_copy_counter:010x}", "busy": True, "ok": True,
                            "kind": "run-snapshot-copy", "copyOperation": "search", "copyId": copy_id,
                            "searchJob": data["searchJob"], "sourceSnapshotId": data["snapshotId"],
                            "cancellable": True, "cancelRequested": False,
                            "message": "Создаём отдельную сборку из сохранённых файлов…"}
                claim = {"job": self.job["id"], "copyId": copy_id, "name": data["name"],
                         "sourceSnapshotId": data["snapshotId"], "allowCatalog": data.get("allowCatalog", False)}
                self.search_copy_claims[data["searchJob"]] = claim
                ack = {"job": self.job["id"], "copyId": copy_id, "replayed": False}
            self.search_copy_responses.append({"searchJob": data["searchJob"], "name": data["name"],
                                               "ack": copy.deepcopy(ack), "delivered": True})
            return ack
        if data["action"] == "createRunSnapshotCopy":
            self.actions.append(copy.deepcopy(data))
            assert set(data) in ({"action", "runId", "snapshotId", "name"},
                                 {"action", "runId", "snapshotId", "name", "allowCatalog"})
            assert type(data.get("allowCatalog", False)) is bool
            assert not data.get("allowCatalog", False) or self.catalog_copy_enabled
            assert data["runId"] == RUN_IDS[0] and data["snapshotId"] == SNAPSHOT_IDS[0]
            assert isinstance(data["name"], str) and 1 <= len(data["name"]) <= 48
            assert not self.job["busy"]
            self.copy_counter += 1
            self.copy_name = data["name"]
            self.job = {"id": f"{self.copy_counter:010x}", "busy": True, "ok": True, "kind": "run-snapshot-copy",
                        "cancellable": True, "cancelRequested": False, "sourceSnapshotId": SNAPSHOT_IDS[0],
                        "message": "Создаём отдельную сборку из сохранённых файлов…"}
            return {"job": self.job["id"]}
        if data["action"] == "cancelRunSnapshotCopy":
            self.actions.append(copy.deepcopy(data))
            assert set(data) == {"action", "job"} and data["job"] == self.job["id"]
            assert self.job["kind"] == "run-snapshot-copy" and self.job["busy"]
            self.job.update(cancelRequested=True, message="Отменяем…")
            return {"ok": True, "cancelRequested": True}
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

    def finish_copy(self, *, cancelled=False):
        assert self.job["kind"] == "run-snapshot-copy" and self.job["busy"]
        if not cancelled:
            pid = f"{100 + self.copy_counter:032x}"
            self.new_profiles.append({**self.profile, "id": pid, "name": self.copy_name})
            self.active_copy = pid
            self.job["createdProfile"] = pid
        self.job.update(busy=False, cancellable=False, ok=not cancelled, cancelled=cancelled,
                        message="Создание отдельной сборки отменено." if cancelled else
                                "Отдельная сборка создана из сохранённых файлов.")

    def finish_recovery(self, *, retained=False):
        assert self.job["kind"] == "run-snapshot-copy" and self.job["busy"] and self.job.get("copyId")
        discard = self.job.get("copyOperation") == "discard"
        if not discard:
            pid = self.job["copyId"]
            self.new_profiles.append({**self.profile, "id": pid, "name": self.copy_name})
            self.job["createdProfile"] = pid
        self.pending_copies = [row for row in self.pending_copies if row["id"] != self.job["copyId"]]
        self.job.update(busy=False, cancellable=False, ok=True, cancelled=discard, retained=retained,
                        message="Создание сборки отменено. Неполные данные сохранены; исходная сборка не изменена."
                        if retained else "Создание отдельной сборки отменено." if discard else
                        "Отдельная сборка создана из сохранённых файлов.")

    def finish_preparation(self, *, cancelled=False):
        assert self.job["kind"] == "run-snapshot-prepare" and self.job["busy"]
        message = "Подготовка Minecraft отменена. Сборка и проверенный кэш сохранены." if cancelled else "Minecraft подготовлен. Сборку можно запустить кнопкой «Играть»."
        self.job.update(busy=False, cancellable=False, ok=not cancelled, cancelled=cancelled, message=message)
        if not cancelled:
            self.job.update(preparedProfile=self.job["profileId"], installedId="neoforge-21.1.267")

    def finish_candidates(self, *, cancelled=False, empty=False, zero_exact=False, datapacks=False):
        assert self.job["kind"] == "run-snapshot-candidates" and self.job["busy"]
        runtime = copy.deepcopy(self.runs[0]["runtime"])

        def row(index, name, **changes):
            return {"profileId": f"{300 + index:032x}", "name": name, "runtime": runtime,
                    "compositionMatch": "exact", "counts": {"missing": 0, "extra": 0, "changed": 0},
                    "differences": {"missing": [], "extra": [], "changed": []}, "detailsTruncated": False,
                    "runtimeDifferences": [], "reasons": [], **changes}

        rows = [] if empty else [
            row(0, "Аврора — совпадают выбранные файлы"),
            row(1, "Аврора — ещё одна подходящая копия"),
            row(2, '<img src=x onerror="alert(1)">', compositionMatch="different",
                counts={"missing": 2, "extra": 1, "changed": 1},
                differences={"missing": ["mods/world-generation.jar"], "extra": ["mods/client-extras.jar"],
                             "changed": ["config/neoforge-common.toml"]},
                detailsTruncated=True, runtimeDifferences=["loaderVersion"], reasons=["files-missing", "files-extra", "files-changed"]),
            row(3, "Аврора — ещё не запускалась", runtime={**runtime, "installedId": None},
                compositionMatch="unknown", reasons=["installation-unconfirmed"]),
            row(4, "Аврора — игра уже запущена", runtime=None, counts=None,
                compositionMatch="unavailable", reasons=["profile-busy"]),
        ]
        if zero_exact:
            rows = [item for item in rows if item["compositionMatch"] != "exact"]
        if datapacks and rows:
            changed = next(item for item in rows if item["compositionMatch"] == "different")
            changed["counts"]["changed"] += 1
            changed["differences"]["changed"].append("datapacks/recipes & loot.zip")
        self.job.update(busy=False, cancellable=False, ok=not cancelled, cancelled=cancelled,
                        message="Поиск местных сборок отменён." if cancelled else "Проверка местных сборок завершена.")
        if not cancelled:
            if self.guest_enabled:
                self.job["guestPreparation"] = {"available": self.guest_available, "message": ""}
            self.job["candidateSearch"] = {"format": "BlockHarborLocalCandidates/1", "sourceSnapshotId": SNAPSHOT_IDS[0],
                                          "inspection": "current-profile", "scope": "selected-inputs", "compatibility": "unconfirmed",
                                          "shareable": False, "complete": False, "profileCount": len(rows), "rows": rows}
            self.candidate_searches[self.job["id"]] = copy.deepcopy(self.job["candidateSearch"])
            if self.candidate_selection_enabled:
                self.candidate_profiles = [{**self.profile, "id": item["profileId"], "name": item["name"],
                                            "version": item["runtime"]["minecraft"], "loader": item["runtime"]["loader"]}
                                           for item in rows if item["compositionMatch"] == "exact"]

    def guest_state(self):
        return {"format": "BlockHarborGuestPreparations/1", "busy": bool(self.job.get("busy")),
                "items": copy.deepcopy(self.guest_items)}

    def guest_job(self, item, action):
        self.job = {"id": f"{1900 + len(self.actions):010x}", "kind": "run-guest-preparation", "busy": True, "ok": True,
                    "operationId": item["operationId"], "sourceSnapshotId": item["sourceSnapshotId"],
                    "guestPreparationOperation": action, "cancellable": True, "cancelRequested": False,
                    "message": "Подготавливаем гостевую сборку…"}

    def publish_guest(self):
        item = next(row for row in self.guest_items if row["operationId"] == self.job["operationId"])
        if item["mode"] == "copy" and not any(row["id"] == item["profileId"] for row in self.new_profiles):
            self.new_profiles.append({**self.profile, "id": item["profileId"], "name": item["name"], "version": "1.21.1", "loader": "neoforge"})
        item.update(stage="preparing", message="Файлы созданы. Подготовка Minecraft не завершена.")
        return item

    def finish_guest(self, *, pending=False, cancelled=False):
        assert self.job["kind"] == "run-guest-preparation" and self.job["busy"]
        item = next(row for row in self.guest_items if row["operationId"] == self.job["operationId"])
        self.job.update(busy=False, cancellable=False, ok=not (pending or cancelled), cancelled=cancelled,
                        message="Подготовка прервана." if pending else "Подготовка отменена." if cancelled else "Подготовка завершена.")
        if pending:
            item.update(status="pending", canResume=True, canCancel=True, canLaunch=False)
        elif cancelled:
            item.update(stage="cancelled", status="cancelled", canResume=False, canCancel=False, canLaunch=False,
                        message="Подготовка отменена. Созданная сборка сохранена.")
        else:
            item.update(stage="ready", status="ready", canResume=False, canCancel=False, canLaunch=True, message="")
            self.job["guestPreparationResult"] = {key: copy.deepcopy(item[key]) for key in ["operationId", "profileId", "sourceSnapshotId", "runtime"]}
            self.job["guestPreparationResult"].update(compositionMatch="exact", scope="selected-inputs", compatibility="unconfirmed", shareable=False, complete=False)

    def search_copy_target(self, data):
        assert set(data) in ({"action", "searchJob", "snapshotId", "name"},
                             {"action", "searchJob", "snapshotId", "name", "allowCatalog"})
        assert type(data.get("allowCatalog", False)) is bool
        assert not data.get("allowCatalog", False) or self.catalog_copy_enabled
        assert self.candidate_copy_enabled and data["searchJob"] == self.latest_candidate_search
        assert isinstance(data["name"], str) and data["name"] == data["name"].strip() and 1 <= len(data["name"]) <= 48
        assert all(ord(char) >= 32 and ord(char) != 127 for char in data["name"])
        search = self.candidate_searches[data["searchJob"]]
        assert data["snapshotId"] == search["sourceSnapshotId"]
        assert not any(item["compositionMatch"] == "exact" for item in search["rows"])
        return search

    def finish_search_copy(self, *, cancelled=False, error=None, source_counts=None):
        assert self.job["kind"] == "run-snapshot-copy" and self.job["copyOperation"] == "search" and self.job["busy"]
        claim = self.search_copy_claims[self.job["searchJob"]]
        assert claim["job"] == self.job["id"] and claim["copyId"] == self.job["copyId"]
        if not cancelled and not error:
            assert not any(item["id"] == claim["copyId"] for item in self.new_profiles)
            self.new_profiles.append({**self.profile, "id": claim["copyId"], "name": claim["name"]})
            self.job.update(createdProfile=claim["copyId"], fileCount=18, byteCount=123456)
            if source_counts is not None:
                catalog = claim["allowCatalog"]
                assert set(source_counts) == ({"cacheFiles", "localFiles", "catalogFiles", "existingFiles"}
                                               if catalog else {"cacheFiles", "localFiles", "existingFiles"})
                assert all(type(count) is int and count >= 0 for count in source_counts.values())
                assert sum(source_counts.values()) == self.job["fileCount"]
                self.job["inputSources"] = {"format": "BlockHarborCopyInputs/2" if catalog else "BlockHarborCopyInputs/1", **source_counts}
        self.job.update(busy=False, cancellable=False, ok=not (cancelled or error), cancelled=cancelled,
                        message=error or ("Создание отдельной сборки отменено." if cancelled else
                                          "Отдельная сборка создана из сохранённых файлов."))

    def candidate_recheck_target(self, data):
        assert set(data) == {"action", "searchJob", "snapshotId", "profileId"}
        assert self.candidate_selection_enabled and not self.job["busy"]
        search = self.candidate_searches[data["searchJob"]]
        assert data["snapshotId"] == search["sourceSnapshotId"]
        row = next(item for item in search["rows"] if item["profileId"] == data["profileId"])
        assert row["compositionMatch"] == "exact"
        assert any(item["id"] == row["profileId"] for item in self.candidate_profiles)
        return row

    def finish_candidate_recheck(self, *, cancelled=False, error=None):
        assert self.job["kind"] == "run-snapshot-candidate-recheck" and self.job["busy"]
        self.job.update(busy=False, cancellable=False, ok=not (cancelled or error), cancelled=cancelled,
                        message=error or ("Проверка выбранной сборки отменена." if cancelled else
                                          "Выбранный состав сборки проверен."))
        if not cancelled and not error:
            search = self.candidate_searches[self.job["searchJob"]]
            row = next(item for item in search["rows"] if item["profileId"] == self.job["profileId"])
            self.job["candidateRecheck"] = {"format": "BlockHarborCandidateRecheck/1",
                                            "sourceSnapshotId": self.job["sourceSnapshotId"],
                                            "profileId": row["profileId"], "name": row["name"],
                                            "runtime": copy.deepcopy(row["runtime"]), "compositionMatch": "exact",
                                            "scope": "selected-inputs", "compatibility": "unconfirmed",
                                            "shareable": False, "complete": False}

    def release_copy(self):
        route, data = self.held_copy
        self.held_copy = None
        self.hold_copy = False
        route.fulfill(status=200, json=self.action(data))

    def shared_input_state(self, profile_id):
        profile = next(row for row in self.state()["profiles"] if row["id"] == profile_id)
        return {"format": "BlockHarborSharedInputs/2" if self.shared_datapacks_enabled else "BlockHarborSharedInputs/1",
                "profileId": profile_id, "name": profile["name"],
                "revision": f"{self.shared_input_revision:064x}",
                "selected": list(self.shared_input_choices.get(profile_id, [])),
                "files": copy.deepcopy(self.shared_input_files), "truncated": False}

    def release_shared_input(self):
        route, data = self.held_shared_input
        self.held_shared_input = None
        self.hold_shared_input = False
        route.fulfill(status=200, json=self.action(data))

    def route(self, route):
        request = route.request
        if self.guest_enabled and urlsplit(request.url).path == "/api/steam/compatibility":
            profile_id = parse_qs(urlsplit(request.url).query)["id"][0]
            assert any(row["profileId"] == profile_id and row["canLaunch"] for row in self.guest_items)
            assert request.headers.get("authorization") == "Bearer " + TOKEN
            route.fulfill(json={"supported": True, "version": "1.21.1", "loader": "neoforge"})
            return
        if urlsplit(request.url).path == "/api/job":
            self.job["runGuestPreparations"] = self.guest_state()
            self.job["runSnapshotCopies"] = self.pending_copy_state()
            self.job["runSnapshotPreparation"] = self.snapshot_preparation_state()
            if self.world_enabled:
                self.world_job_reads += 1
                if self.world_include:
                    self.job["worldObservations"] = copy.deepcopy(self.world_payload)
                else:
                    self.job.pop("worldObservations", None)
                if self.hold_world_job or self.world_job_error:
                    assert request.method == "GET"
                    assert request.headers.get("authorization") == "Bearer " + TOKEN
                    self.requests.append({"path": "/api/job", "query": {}})
                    if self.world_job_error:
                        route.fulfill(status=503, json={"error": "Наблюдение временно недоступно."})
                    else:
                        assert self.held_world_job is None
                        self.held_world_job = (route, {**copy.deepcopy(self.job), "notificationUnread": self.unread,
                                                       "notificationLatest": copy.deepcopy(self.latest)})
                    return
        if urlsplit(request.url).path == "/api/action" and request.method == "POST":
            data = request.post_data_json
            if data.get("action") == "saveRunSharedInputs" and (self.shared_input_error or self.hold_shared_input):
                assert request.headers.get("authorization") == "Bearer " + TOKEN
                assert set(data) == {"action", "profileId", "revision", "paths"}
                if self.shared_input_error:
                    self.actions.append(copy.deepcopy(data))
                    self.expected_errors.append(self.shared_input_error)
                    route.fulfill(status=400, json={"error": self.shared_input_error})
                else:
                    assert self.held_shared_input is None
                    self.held_shared_input = (route, data)
                return
            if data.get("action") == "createRunSnapshotSearchCopy" and (self.search_copy_error or self.search_copy_lost_ack):
                assert request.headers.get("authorization") == "Bearer " + TOKEN
                self.search_copy_target(data)
                if self.search_copy_error:
                    self.actions.append(copy.deepcopy(data))
                    message = self.search_copy_error
                    status = 400
                else:
                    self.search_copy_lost_ack = False
                    self.action(data)
                    self.search_copy_responses[-1]["delivered"] = False
                    self.finish_search_copy()
                    message = "Ответ создания сборки не получен. Повтори запрос."
                    status = 503
                self.expected_errors.append(message)
                route.fulfill(status=status, json={"error": message})
                return
            if data.get("action") == "recheckRunSnapshotCandidate" and self.candidate_recheck_error:
                assert request.headers.get("authorization") == "Bearer " + TOKEN
                self.candidate_recheck_target(data)
                self.actions.append(copy.deepcopy(data))
                self.expected_errors.append(self.candidate_recheck_error)
                route.fulfill(status=400, json={"error": self.candidate_recheck_error})
                return
            if data.get("action") == "prepareRunSnapshotCopy" and self.preparation_error:
                assert request.headers.get("authorization") == "Bearer " + TOKEN
                assert set(data) == {"action", "profileId", "snapshotId"}
                self.actions.append(copy.deepcopy(data))
                self.expected_errors.append(self.preparation_error)
                route.fulfill(status=400, json={"error": self.preparation_error})
                return
            if data.get("action") in {"resumeRunSnapshotCopy", "discardRunSnapshotCopy"} and self.recovery_error:
                assert request.headers.get("authorization") == "Bearer " + TOKEN
                assert set(data) == {"action", "copyId"}
                self.actions.append(copy.deepcopy(data))
                self.expected_errors.append(self.recovery_error)
                route.fulfill(status=400, json={"error": self.recovery_error})
                return
            if data.get("action") == "findRunSnapshotCandidates" and self.candidate_error:
                assert request.headers.get("authorization") == "Bearer " + TOKEN
                assert set(data) == {"action", "runId", "snapshotId"}
                self.actions.append(copy.deepcopy(data))
                self.expected_errors.append(self.candidate_error)
                route.fulfill(status=400, json={"error": self.candidate_error})
                return
            if data.get("action") == "createRunSnapshotCopy" and (self.copy_error or self.hold_copy):
                assert request.headers.get("authorization") == "Bearer " + TOKEN
                assert set(data) == {"action", "runId", "snapshotId", "name"}
                if self.copy_error:
                    self.actions.append(copy.deepcopy(data))
                    self.expected_errors.append(self.copy_error)
                    route.fulfill(status=400, json={"error": self.copy_error})
                else:
                    assert self.held_copy is None
                    self.held_copy = (route, data)
                return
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

    def check(phase, *, dialog=False, pending_shared_save=False, pending_world_job=False):
        assert not (pending_shared_save and pending_world_job)
        if pending_shared_save:
            # This phase deliberately withholds the save response until after
            # a newer dialog is opened. Require exactly that outstanding
            # request; waiting for zero here would deadlock the fixture.
            assert api.hold_shared_input and api.held_shared_input is not None
            wait_for_ui(page, "window.__pendingRequests === 1 && runSharedInputsSubmission")
            page.evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
        elif pending_world_job:
            # A deliberately held heartbeat must expire its proof without
            # waiting for that request to finish. Every ordinary phase still
            # requires zero pending requests.
            assert api.hold_world_job and api.held_world_job is not None
            wait_for_ui(page, "window.__pendingRequests === 1 && activePoll")
            page.evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
        else:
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
        open_archived_panel(page, "snapshots")
        wait_for_ui(page, "document.querySelectorAll('.run-snapshot-card').length === 3")
        page.locator('.run-snapshots').scroll_into_view_if_needed()
        check("development-panel")
        assert page.locator('.run-snapshot-badge').inner_text() == "Development"
        assert page.locator('.run-snapshots').inner_text().count("Зафиксировано перед запуском") == 2
        assert "Снимок недоступен" in page.locator('.run-snapshots').inner_text()
        assert page.locator('.run-snapshots').evaluate("node => Boolean(node.nextElementSibling?.classList.contains('friends-panels'))")
        assert page.locator('[data-run-snapshot-copy]:enabled').count() == 2
        assert page.locator('[data-run-snapshot-copy]:disabled').count() == 1
        copy_button_heights = page.locator('[data-run-snapshot-copy]').evaluate_all(
            "nodes => nodes.map(node => node.getBoundingClientRect().height)")
        assert all(value >= 44 for value in copy_button_heights), copy_button_heights
        assert page.locator('[data-run-execution="isolated"]').all_inner_texts() == ["Отдельные библиотеки запуска"]
        assert page.locator('[data-run-execution="unconfirmed"]').count() == 2
        assert "Изоляция библиотек не подтверждена" in page.locator('.run-snapshots').inner_text()
        assert "Настройки и мир игры пока не закреплены." in page.locator('.run-snapshots').inner_text()
        assert "9" * 64 not in page.locator('.run-snapshots').inner_text()
        check("execution-classpath-scope")
        screenshot("panel")

        # A real state refresh must update content, while user text remains text.
        previous_reads = api.state_reads
        api.profile["name"] = 'Аврора <img src=x onerror="alert(1)">'
        api.runs[0]["fileCount"] = 27
        execution = api.runs[0]["execution"]
        api.runs[0]["execution"] = {"status": "unconfirmed"}
        page.locator('[data-act="refreshRunSnapshots"]').click()
        wait_for_ui(page, "document.querySelector('.run-snapshot-card').innerText.includes('27')")
        assert api.state_reads > previous_reads
        assert '<img src=x onerror="alert(1)">' in page.locator('.run-snapshot-card').first.inner_text()
        assert page.locator('.run-snapshots img, .run-snapshots script').count() == 0
        check("refresh-and-escaping")
        assert page.locator('[data-run-execution="isolated"]').count() == 0
        assert page.locator('[data-run-execution="unconfirmed"]').count() == 3
        check("execution-unconfirmed-on-refresh")
        api.profile["name"] = "Сборка Аврора"
        api.runs[0]["execution"] = execution
        page.locator('[data-act="refreshRunSnapshots"]').click()
        settle(page)

        # The runtime scope comes only from the new exact-process handoff.
        # It changes one receipt label, never the captured mod compatibility.
        api.runs[0]["execution"] = {**execution, "scope": "classpath-java", "fileCount": 406,
                                     "byteCount": 100497036}
        page.locator('[data-act="refreshRunSnapshots"]').click()
        wait_for_ui(page, "document.querySelector('[data-run-execution=isolated]')?.innerText === 'Отдельные Java и библиотеки'")
        assert "Настройки и мир игры пока не закреплены." in page.locator('.run-snapshots').inner_text()
        assert 'classpath-java' not in page.locator('.run-snapshots').inner_text()
        check("execution-managed-java-scope")
        screenshot("managed-java")
        api.runs[0]["execution"] = {**execution, "scope": "classpath-java-mods", "fileCount": 410,
                                     "byteCount": 123456789}
        page.locator('[data-act="refreshRunSnapshots"]').click()
        wait_for_ui(page, "document.querySelector('[data-run-execution=isolated]')?.innerText === 'Отдельные Java, библиотеки и моды'")
        assert "Настройки и мир игры пока не закреплены." in page.locator('.run-snapshots').inner_text()
        assert 'classpath-java-mods' not in page.locator('.run-snapshots').inner_text()
        assert page.locator('[data-run-initial-config]').count() == 0
        check("execution-managed-mod-scope")
        screenshot("managed-mods")

        # The optional first-read receipt describes only the initial common
        # settings. It preserves the base execution scope and world warning.
        api.runs[0]["execution"]["initialConfig"] = "neoforge-common-v1"
        page.locator('[data-act="refreshRunSnapshots"]').click()
        wait_for_ui(page, "document.querySelector('[data-run-initial-config]')?.innerText === 'Начальные общие настройки NeoForge сохранены'")
        assert page.locator('[data-run-initial-config]').count() == 1
        assert page.locator('[data-run-execution="isolated"]').all_inner_texts() == ["Отдельные Java, библиотеки и моды"]
        assert "Настройки и мир игры пока не закреплены." in page.locator('.run-snapshots').inner_text()
        assert 'neoforge-common.toml' not in page.locator('.run-snapshots').inner_text()
        check("execution-initial-common-config")
        screenshot("initial-common-config")
        api.runs[0]["execution"]["initialConfig"] = "config/private-do-not-display.toml"
        page.locator('[data-act="refreshRunSnapshots"]').click()
        wait_for_ui(page, "document.querySelectorAll('[data-run-execution=unconfirmed]').length === 3")
        assert page.locator('[data-run-initial-config]').count() == 0
        assert "private-do-not-display" not in page.locator('.run-snapshots').inner_text()
        check("execution-initial-config-unconfirmed")
        api.runs[0]["execution"] = execution
        page.locator('[data-act="refreshRunSnapshots"]').click()
        settle(page)

        # M2a inspects existing profiles without a second Minecraft process.
        # Keep a same-size before/after pair for the additional card action.
        screenshot("before-local-search")
        api.candidates_enabled = True
        page.locator('[data-act="refreshRunSnapshots"]').click()
        wait_for_ui(page, "document.querySelectorAll('[data-run-candidates]').length === 3")
        assert page.locator('[data-run-candidates]:enabled').count() == 2
        assert page.locator('[data-run-candidates]:disabled').count() == 1
        check("local-search-panel")
        screenshot("local-search-panel")
        search_selector = '[data-run-candidates="' + RUN_IDS[0] + '"]'
        page.locator(search_selector).click()
        wait_for_ui(page, "state.job?.kind === 'run-snapshot-candidates' && state.job.busy && document.querySelector('#runSnapshotCandidatesForm')")
        assert page.locator('#dialog').evaluate("node => node.open")
        assert page.locator('#runSnapshotCandidatesForm [type=submit]').is_disabled()
        assert page.locator('#downloadProgress').is_visible()
        assert page.locator('[data-download-cancel]').is_enabled()
        check("local-search-progress", dialog=True)
        screenshot("local-search-progress")
        api.finish_candidates()
        page.evaluate("tick(true)")
        wait_for_ui(page, "document.querySelectorAll('.run-candidate').length === 5")
        assert page.locator('.run-candidate[data-composition=exact]').count() == 2
        assert page.locator('.run-candidate[data-composition=unknown]').count() == 1
        assert page.locator('.run-candidate[data-composition=unavailable]').count() == 1
        assert page.locator('#runSnapshotCandidatesForm [type=submit]').is_enabled()
        assert "полная совместимость игры и мира не подтверждена" in page.locator('#runSnapshotCandidatesForm').inner_text()
        assert page.locator('#runSnapshotCandidatesForm img, #runSnapshotCandidatesForm script').count() == 0
        assert page.locator('[data-run-candidate-select]').count() == 0
        assert not any(action.get("action") == "play" for action in api.actions)
        check("local-search-results", dialog=True)
        screenshot("local-search-results")
        page.locator('.run-candidate-details summary').click()
        page.locator('.run-candidate-details').scroll_into_view_if_needed()
        assert page.locator('.run-candidate-details li').all_inner_texts() == ["mods/world-generation.jar", "mods/client-extras.jar", "config/neoforge-common.toml"]
        assert "Показана часть имён" in page.locator('.run-candidate-details').inner_text()
        check("local-search-file-differences", dialog=True)
        screenshot("local-search-file-differences")
        page.locator('#runSnapshotCandidatesForm [type=submit]').click()
        wait_for_ui(page, "state.job?.kind === 'run-snapshot-candidates' && state.job.busy")
        api.finish_candidates(empty=True)
        page.evaluate("tick(true)")
        wait_for_ui(page, "document.querySelector('[data-run-candidates-results]')?.innerText.includes('Местных сборок пока нет')")
        assert page.locator('.run-candidate').count() == 0
        check("local-search-empty", dialog=True)
        screenshot("local-search-empty")
        page.locator('#runSnapshotCandidatesForm [type=submit]').click()
        wait_for_ui(page, "state.job?.kind === 'run-snapshot-candidates' && state.job.busy")
        cancel_search_job = api.job["id"]
        page.locator('[data-download-cancel]').click()
        wait_for_ui(page, "state.job.cancelRequested && document.querySelector('[data-download-cancel]').disabled")
        api.finish_candidates(cancelled=True)
        page.evaluate("tick(true)")
        wait_for_ui(page, "document.querySelector('[data-run-candidates-status]')?.innerText === 'Поиск местных сборок отменён.'")
        assert page.locator('[data-run-candidates-results]').is_hidden()
        assert page.locator('#runSnapshotCandidatesForm [type=submit]').is_enabled()
        assert {"action": "cancelRunSnapshotCandidates", "job": cancel_search_job} in api.actions
        check("local-search-cancelled", dialog=True)

        api.candidate_error = 'Источник недоступен <script>bad</script>'
        page.locator('#runSnapshotCandidatesForm [type=submit]').click()
        wait_for_ui(page, "message => document.querySelector('[data-run-candidates-status]')?.textContent === message", arg=api.candidate_error)
        assert page.locator('#runSnapshotCandidatesForm script').count() == 0
        assert page.locator('#runSnapshotCandidatesForm [type=submit]').is_enabled()
        check("local-search-error-as-text", dialog=True)
        api.candidate_error = None
        page.locator('#runSnapshotCandidatesForm [type=submit]').click()
        wait_for_ui(page, "state.job?.kind === 'run-snapshot-candidates' && state.job.busy")
        page.locator('#dialogClose').click()
        page.locator('[data-act="compareRunSnapshotsUI"]').click()
        wait_for_ui(page, "document.querySelector('#runSnapshotCompareForm') && document.querySelector('#dialog').open")
        api.finish_candidates()
        page.evaluate("tick(true)")
        wait_for_ui(page, "!state.job.busy")
        assert page.locator('#runSnapshotCompareForm').count() == 1
        assert page.locator('#runSnapshotCandidatesForm').count() == 0
        assert page.locator('#dialog').evaluate("node => node.open")
        check("local-search-keeps-new-dialog", dialog=True)
        page.locator('#dialogClose').click()

        page.locator('[data-act="compareRunSnapshotsUI"]').click()
        wait_for_ui(page, "document.querySelector('#runSnapshotCompareForm') && document.querySelector('#dialog').open")
        page.locator('#runSnapshotCompareForm [name="requiredRunId"]').select_option(RUN_IDS[0])
        page.locator('#runSnapshotCompareForm [name="candidateRunId"]').select_option(RUN_IDS[1])
        measured = inspect_controls(page)
        check("comparison-controls", dialog=True)

        for composition in ("exact", "different", "unknown"):
            api.composition = composition
            page.locator('#runSnapshotCompareForm [type="submit"]').click()
            wait_for_ui(page, "value => document.querySelector('.run-snapshot-result[data-composition]')?.dataset.composition === value", arg=composition)
            page.locator('.run-snapshot-result[data-composition]').scroll_into_view_if_needed()
            check(composition, dialog=True)
            rendered = page.locator('.run-snapshot-result[data-composition]').inner_text()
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
        api.ended = False

        copy_selector = '[data-run-snapshot-copy="' + RUN_IDS[0] + '"]'
        page.locator(copy_selector).click()
        wait_for_ui(page, "document.querySelector('#runSnapshotCopyForm') && document.querySelector('#dialog').open")
        form = page.locator('#runSnapshotCopyForm')
        assert "Миры не переносятся" in form.inner_text()
        assert "Полная совместимость игры не подтверждена" in form.inner_text()
        copy_controls = form.evaluate("node => ({inputHeight: node.querySelector('input').getBoundingClientRect().height, "
                                      "submitHeight: node.querySelector('[type=submit]').getBoundingClientRect().height})")
        assert copy_controls["inputHeight"] >= 44 and copy_controls["submitHeight"] >= 44, copy_controls
        form.locator('[name="copyName"]').fill("Аврора — сохранённая копия")
        check("copy-form", dialog=True)
        screenshot("copy-form")
        form.locator('[type="submit"]').click()
        wait_for_ui(page, "!document.querySelector('#dialog').open && state.job?.kind === 'run-snapshot-copy' && state.job.busy")
        assert page.locator('[data-run-snapshot-copy]:enabled').count() == 0
        assert page.locator('#downloadProgress').is_visible()
        assert page.locator('[data-download-cancel]').is_enabled()
        check("copy-progress")
        screenshot("copy-progress")
        api.finish_copy()
        page.evaluate("tick(true)")
        wait_for_ui(page, "view === 'builds' && state.profiles.some(profile => profile.name === 'Аврора — сохранённая копия')")
        state_copy = api.active_copy
        assert state_copy
        assert page.locator('[data-pick="' + state_copy + '"]').count() == 1
        assert not any(action.get("action") == "play" for action in api.actions)
        check("copy-created-build")
        screenshot("copy-created")

        open_archived_panel(page, "snapshots")
        wait_for_ui(page, "view === 'friends' && document.querySelector('[data-run-snapshot-copy]')")
        page.locator(copy_selector).click()
        page.locator('#runSnapshotCopyForm [name="copyName"]').fill("Отменённая копия")
        page.locator('#runSnapshotCopyForm [type="submit"]').click()
        wait_for_ui(page, "state.job?.kind === 'run-snapshot-copy' && state.job.busy && !document.querySelector('#dialog').open")
        cancellation_job = api.job["id"]
        page.locator('[data-download-cancel]').click()
        wait_for_ui(page, "state.job.cancelRequested && document.querySelector('[data-download-cancel]').disabled")
        assert page.locator('#downloadProgress').is_visible()
        assert page.locator('[data-download-cancel]').inner_text() == "Отменяем…"
        check("copy-cancelling")
        screenshot("copy-cancelling")
        api.finish_copy(cancelled=True)
        page.evaluate("tick(true)")
        wait_for_ui(page, "state.job.cancelled && !state.job.busy && !window.DownloadProgressUI.isActive()")
        assert page.evaluate("view") == "friends"
        assert len(api.new_profiles) == 1
        assert {"action": "cancelRunSnapshotCopy", "job": cancellation_job} in api.actions
        check("copy-cancelled")

        api.copy_error = 'Сохранённый файл недоступен <script>bad</script>'
        page.locator(copy_selector).click()
        page.locator('#runSnapshotCopyForm [type="submit"]').click()
        wait_for_ui(page, "message => document.querySelector('[data-run-snapshot-copy-status]').textContent === message", arg=api.copy_error)
        assert page.locator('#runSnapshotCopyForm script').count() == 0
        assert page.locator('#runSnapshotCopyForm [type="submit"]').is_enabled()
        assert page.locator('#runSnapshotCopyForm [name="copyName"]').is_enabled()
        check("copy-error-as-text", dialog=True)
        screenshot("copy-error")
        api.copy_error = None
        page.locator('#dialogClose').click()

        # Accepting an earlier request must preserve a newer user-owned modal.
        api.hold_copy = True
        page.locator(copy_selector).click()
        page.locator('#runSnapshotCopyForm [type="submit"]').click()
        wait_for_ui(page, "document.querySelector('#runSnapshotCopyForm [type=submit]').disabled")
        deadline = time.monotonic() + 10
        while api.held_copy is None and time.monotonic() < deadline:
            # Pump Playwright's route callbacks until this specific deferred
            # request arrives; a disabled button alone precedes the network IO.
            page.wait_for_timeout(20)
        assert api.held_copy is not None
        page.locator('#dialogClose').click()
        page.locator('[data-act="compareRunSnapshotsUI"]').click()
        wait_for_ui(page, "document.querySelector('#runSnapshotCompareForm') && document.querySelector('#dialog').open")
        api.release_copy()
        wait_for_ui(page, "state.job?.kind === 'run-snapshot-copy' && state.job.busy")
        assert page.locator('#runSnapshotCompareForm').count() == 1
        assert page.locator('#dialog').evaluate("node => node.open")
        api.finish_copy()
        page.evaluate("tick(true)")
        wait_for_ui(page, "!state.job.busy && state.job.createdProfile && state.profiles.length === 4")
        assert page.evaluate("view") == "friends"
        assert page.locator('#dialog').evaluate("node => node.open")
        assert page.locator('#runSnapshotCompareForm').count() == 1
        check("copy-late-acceptance", dialog=True)
        screenshot("copy-late-acceptance")
        page.locator('#dialogClose').click()

        api.runs = [api.runs[0]]
        page.locator('[data-act="refreshRunSnapshots"]').click()
        wait_for_ui(page, "document.querySelectorAll('.run-snapshot-card').length === 1")
        assert page.locator('[data-act="compareRunSnapshotsUI"]').is_disabled()
        check("ended-run-refresh")

        # A restarted launcher offers explicit recovery even after the source
        # game has ended. Merely rendering the records never starts a worker.
        screenshot("before-copy-recovery")
        api.runs = []
        api.pending_copies = [
            {"id": "4" * 32, "name": '<img src=x onerror="bad()">', "snapshotId": SNAPSHOT_IDS[0],
             "state": "interrupted", "fileCount": 18, "byteCount": 123456, "canResume": True, "canCancel": True,
             "message": "Создание прервано. Сохранённые файлы доступны для продолжения."},
            {"id": "5" * 32, "name": "Аврора — незавершённая отмена", "snapshotId": SNAPSHOT_IDS[0],
             "state": "cancelling", "fileCount": 18, "byteCount": 123456, "canResume": False, "canCancel": True,
             "message": "Отмена не завершена."},
            {"id": "6" * 32, "name": "Аврора — требуется проверка", "snapshotId": SNAPSHOT_IDS[0],
             "state": "blocked", "fileCount": 18, "byteCount": 123456, "canResume": False, "canCancel": False,
             "message": "Нужна проверка данных."},
        ]
        page.locator('[data-act="refreshRunSnapshots"]').click()
        wait_for_ui(page, "document.querySelectorAll('.run-copy-recovery-item').length === 3 && !document.querySelector('.run-snapshot-card')")
        assert not any(row.get("action") in {"resumeRunSnapshotCopy", "discardRunSnapshotCopy"} for row in api.actions)
        assert page.locator('.run-copy-recovery img, .run-copy-recovery script').count() == 0
        assert page.locator('[data-run-copy-resume]:enabled').count() == 1
        assert page.locator('[data-run-copy-discard]:enabled').count() == 2
        assert "Завершить отмену" in page.locator('.run-copy-recovery').inner_text()
        page.locator('.run-copy-recovery').scroll_into_view_if_needed()
        check("copy-recovery-panel")
        screenshot("copy-recovery-panel")

        api.pending_copy_busy = True
        page.evaluate("tick(true)")
        wait_for_ui(page, "document.querySelectorAll('[data-run-copy-resume]:enabled, [data-run-copy-discard]:enabled').length === 0")
        wait_for_ui(page, "document.querySelector('[data-run-copy-recovery-root]').textContent.includes(bhAppText('Дождись завершения текущей операции.'))")
        assert "Создание прервано" not in page.locator('[data-run-copy-recovery-root]').inner_text()
        check("copy-recovery-busy")
        api.pending_copy_busy = False
        page.evaluate("tick(true)")
        wait_for_ui(page, "document.querySelectorAll('[data-run-copy-resume]:enabled').length === 1")

        resume_selector = '[data-run-copy-resume="' + "4" * 32 + '"]'
        api.recovery_error = 'Сохранённая копия недоступна <script>bad</script>'
        page.locator(resume_selector).click()
        wait_for_ui(page, "!runSnapshotCopySubmission && !pendingNotices.length && !savingNotice")
        page.locator('.notification-bell').click()
        wait_for_ui(page, "document.querySelectorAll('.notification-item').length > 0")
        assert api.recovery_error in page.locator('.notification-history').inner_text()
        assert page.locator('.notification-history script').count() == 0
        check("copy-recovery-error-as-text", dialog=True)
        page.locator('#dialogClose').click()
        assert page.locator(resume_selector).is_enabled()
        api.recovery_error = None

        page.locator(resume_selector).click()
        wait_for_ui(page, "state.job?.kind === 'run-snapshot-copy' && state.job.busy && state.job.copyId")
        assert page.locator('[data-download-cancel]').is_visible()
        assert page.locator('[data-run-copy-resume]:enabled, [data-run-copy-discard]:enabled').count() == 0
        check("copy-recovery-progress")
        screenshot("copy-recovery-progress")
        api.finish_recovery()
        page.evaluate("tick(true)")
        wait_for_ui(page, "!state.job.busy && state.job.createdProfile && state.profiles.length === 5 && document.querySelectorAll('.run-copy-recovery-item').length === 2")
        assert page.evaluate("view") == "friends"
        assert not page.locator('#dialog').evaluate("node => node.open")
        assert {"action": "resumeRunSnapshotCopy", "copyId": "4" * 32} in api.actions
        check("copy-recovery-created")

        page.locator('[data-run-copy-discard="' + "5" * 32 + '"]').click()
        wait_for_ui(page, "state.job?.busy && state.job.copyOperation === 'discard'")
        assert page.locator('[data-download-cancel]').is_hidden()
        check("copy-recovery-discard")
        api.finish_recovery(retained=True)
        page.evaluate("tick(true)")
        wait_for_ui(page, "!state.job.busy && state.job.retained && document.querySelectorAll('.run-copy-recovery-item').length === 1")
        wait_for_ui(page, "!pendingNotices.length && !savingNotice")
        page.locator('.notification-bell').click()
        wait_for_ui(page, "document.querySelectorAll('.notification-item').length > 0")
        assert "Неполные данные сохранены" in page.locator('.notification-history').inner_text()
        assert page.evaluate("view") == "friends"
        check("copy-recovery-retained", dialog=True)
        screenshot("copy-recovery-retained")
        page.locator('#dialogClose').click()

        api.pending_copies = []
        api.pending_copy_message = "Запись о незавершённой копии недоступна."
        page.evaluate("tick(true)")
        wait_for_ui(page, "document.querySelector('.run-copy-recovery')?.textContent.includes('Запись о незавершённой копии недоступна.')")
        assert page.locator('[data-run-copy-resume], [data-run-copy-discard]').count() == 0
        check("copy-recovery-unavailable")

        # Prepare the selected saved copy without restoring a live run or
        # changing the user's later profile selection when preparation ends.
        screenshot("before-snapshot-preparation")
        api.pending_copy_message = ""
        preparation_profile = api.new_profiles[0]
        preparation_profile.update(version="1.21.1", loader="neoforge")
        preparation_id = preparation_profile["id"]
        api.preparation_item = {"profileId": preparation_id, "name": preparation_profile["name"],
                                "snapshotId": SNAPSHOT_IDS[0],
                                "runtime": {"minecraft": "1.21.1", "loader": "neoforge", "loaderVersion": "21.1.267"},
                                "canPrepare": True, "message": "Можно подготовить Minecraft и точную версию загрузчика без запуска игры."}
        page.locator('#homeBuild').select_option(preparation_id)
        wait_for_ui(page, "document.querySelector('[data-run-snapshot-prepare]:enabled') && !selectingBuild")
        assert page.locator('.run-snapshot-card').count() == 0
        assert not any(row.get("action") == "prepareRunSnapshotCopy" for row in api.actions)
        assert "Minecraft 1.21.1 · NeoForge 21.1.267" in page.locator('.run-snapshot-preparation').inner_text()
        assert page.locator('[data-run-snapshot-prepare]').evaluate("node => node.getBoundingClientRect().height") >= 44
        page.locator('.run-snapshot-preparation').scroll_into_view_if_needed()
        check("snapshot-preparation-panel")
        screenshot("snapshot-preparation-panel")

        api.preparation_item.update(canPrepare=False, message="Для подготовки выбери встроенный режим запуска.")
        page.evaluate("tick(true)")
        wait_for_ui(page, "document.querySelector('[data-run-snapshot-prepare]')?.disabled")
        assert "Для подготовки выбери встроенный режим запуска." in page.locator('.run-snapshot-preparation').inner_text()
        check("snapshot-preparation-unavailable")
        api.preparation_item.update(canPrepare=True, message="Можно подготовить Minecraft и точную версию загрузчика без запуска игры.")
        page.evaluate("tick(true)")
        wait_for_ui(page, "document.querySelector('[data-run-snapshot-prepare]:enabled')")

        api.preparation_error = "Не удалось подготовить копию <script>bad</script>"
        page.locator('[data-run-snapshot-prepare]').click()
        wait_for_ui(page, "!runSnapshotPreparationSubmission && !pendingNotices.length && !savingNotice")
        page.locator('.notification-bell').click()
        wait_for_ui(page, "document.querySelectorAll('.notification-item').length > 0")
        assert api.preparation_error in page.locator('.notification-history').inner_text()
        assert page.locator('.notification-history script').count() == 0
        check("snapshot-preparation-error-as-text", dialog=True)
        page.locator('#dialogClose').click()
        api.preparation_error = None

        page.locator('[data-run-snapshot-prepare]').click()
        wait_for_ui(page, "state.job?.kind === 'run-snapshot-prepare' && state.job.busy")
        assert page.locator('[data-run-snapshot-prepare]').is_disabled()
        assert page.locator('[data-download-title]').inner_text() == "Подготовка Minecraft"
        assert page.locator('[data-download-percent]').inner_text() == "25%"
        assert page.locator('[data-download-cancel]').is_visible()
        check("snapshot-preparation-progress")
        screenshot("snapshot-preparation-progress")
        preparation_job = api.job["id"]
        page.locator('[data-download-cancel]').click()
        wait_for_ui(page, "state.job.cancelRequested === true")
        assert {"action": "cancelRunSnapshotPreparation", "job": preparation_job} in api.actions
        assert page.locator('[data-download-cancel]').is_disabled()
        api.finish_preparation(cancelled=True)
        page.evaluate("tick(true)")
        wait_for_ui(page, "!state.job.busy && state.job.cancelled && !pendingRunSnapshotPreparation")
        assert page.evaluate("state.active") == preparation_id
        assert page.locator('[data-run-snapshot-prepare]').is_enabled()
        check("snapshot-preparation-cancelled")

        page.locator('[data-run-snapshot-prepare]').click()
        wait_for_ui(page, "state.job?.kind === 'run-snapshot-prepare' && state.job.busy")
        page.locator('#homeBuild').select_option(PROFILE_IDS[1])
        wait_for_ui(page, "!selectingBuild && !document.querySelector('[data-run-snapshot-prepare]')")
        assert page.evaluate("state.active") == PROFILE_IDS[1]
        check("snapshot-preparation-ordinary-hidden")
        page.locator('.notification-bell').click()
        wait_for_ui(page, "document.querySelector('#dialog').open")
        api.finish_preparation()
        page.evaluate("tick(true)")
        wait_for_ui(page, "!state.job.busy && state.job.preparedProfile && !pendingRunSnapshotPreparation")
        assert page.evaluate("state.active") == PROFILE_IDS[1]
        assert page.evaluate("view") == "friends"
        assert page.locator('#dialog').evaluate("node => node.open")
        assert not any(row.get("action") == "play" for row in api.actions)
        assert len(api.new_profiles) == 3
        check("snapshot-preparation-keeps-selection", dialog=True)
        screenshot("snapshot-preparation-keeps-selection")
        page.locator('#dialogClose').click()
        page.locator('#homeBuild').select_option(preparation_id)
        wait_for_ui(page, "!selectingBuild && document.querySelector('[data-run-snapshot-prepare]:enabled')")
        assert page.evaluate("profileId => state.job.ok && state.job.preparedProfile === profileId", preparation_id)
        assert "Можно подготовить Minecraft и точную версию загрузчика без запуска игры." in page.locator('.run-snapshot-preparation').inner_text()
        check("snapshot-preparation-complete")
        screenshot("snapshot-preparation-complete")

        # M2d rechecks an exact existing candidate before the ordinary selection
        # action. Its worker never selects, creates a copy or starts Minecraft.
        # A successful earlier search remains usable after its source closes.
        api.candidates_enabled = True
        api.candidate_selection_enabled = True
        recheck_start = len(api.actions)
        recheck_copy_count = len(api.new_profiles)
        recheck_runs = [captured(0), captured(1)]
        candidate_id = f"{300:032x}"
        candidate_selector = '[data-run-candidate-select="' + candidate_id + '"]'

        def selection_requests():
            return [row for row in api.actions if row.get("action") == "select"]

        def search_for_recheck():
            if page.locator('#dialog').evaluate("node => node.open"):
                page.locator('#dialogClose').click()
            api.runs = copy.deepcopy(recheck_runs)
            if page.evaluate("view") != "friends":
                open_archived_panel(page, "snapshots")
            if page.evaluate("state.active") != PROFILE_IDS[0]:
                page.locator('#homeBuild').select_option(PROFILE_IDS[0])
                wait_for_ui(page, "profileId => state.active === profileId && !selectingBuild", arg=PROFILE_IDS[0])
            page.locator('[data-act="refreshRunSnapshots"]').click()
            wait_for_ui(page, "document.querySelectorAll('[data-run-candidates]:enabled').length === 2")
            page.locator(search_selector).click()
            wait_for_ui(page, "state.job?.kind === 'run-snapshot-candidates' && state.job.busy")
            search_job = api.job["id"]
            api.finish_candidates()
            page.evaluate("tick(true)")
            wait_for_ui(page, "job => document.querySelectorAll('[data-run-candidate-select]:enabled').length === 2 && "
                        "document.querySelector('[data-run-candidate-select]').dataset.searchJob === job", arg=search_job)
            return search_job

        def start_recheck():
            page.locator(candidate_selector).click()
            wait_for_ui(page, "state.job?.kind === 'run-snapshot-candidate-recheck' && state.job.busy")
            return api.job["id"]

        search_job = search_for_recheck()
        assert page.locator('[data-run-candidate-select]').all_inner_texts() == ["Проверить и выбрать"] * 2
        assert page.locator('.run-candidate:not([data-composition=exact]) [data-run-candidate-select]').count() == 0
        assert page.locator(candidate_selector).get_attribute("data-search-job") == search_job
        assert page.locator(candidate_selector).get_attribute("data-snapshot-id") == SNAPSHOT_IDS[0]
        candidate_heights = page.locator('[data-run-candidate-select]').evaluate_all(
            "nodes => nodes.map(node => node.getBoundingClientRect().height)")
        assert all(value >= 44 for value in candidate_heights), candidate_heights
        page.locator(candidate_selector).scroll_into_view_if_needed()
        check("candidate-recheck-actions", dialog=True)
        screenshot("candidate-recheck-actions")

        selected_before = len(selection_requests())
        api.candidate_recheck_error = "Выбранная сборка недоступна <script>bad</script>"
        page.locator(candidate_selector).click()
        wait_for_ui(page, "message => document.querySelector('[data-run-candidates-status]')?.textContent === message",
                    arg=api.candidate_recheck_error)
        assert page.locator('#runSnapshotCandidatesForm script').count() == 0
        assert page.locator(candidate_selector).is_enabled()
        assert len(selection_requests()) == selected_before
        assert page.evaluate("state.active") == PROFILE_IDS[0]
        check("candidate-recheck-error-as-text", dialog=True)
        api.candidate_recheck_error = None

        recheck_job = start_recheck()
        assert [row for row in api.actions if row.get("action") == "recheckRunSnapshotCandidate"][-1] == {
            "action": "recheckRunSnapshotCandidate", "searchJob": search_job,
            "snapshotId": SNAPSHOT_IDS[0], "profileId": candidate_id}
        assert page.locator('#runSnapshotCandidatesForm [type=submit]').is_disabled()
        assert page.locator('[data-run-candidate-select]:enabled').count() == 0
        assert page.locator('[data-download-title]').inner_text() == "Проверка выбранной сборки"
        assert page.locator('#downloadProgress progress').get_attribute("value") is None
        assert page.locator('[data-download-metric]').is_hidden()
        assert page.locator('[data-download-cancel]').is_enabled()
        assert len(selection_requests()) == selected_before
        check("candidate-recheck-progress", dialog=True)
        screenshot("candidate-recheck-progress")
        page.locator('[data-download-cancel]').click()
        wait_for_ui(page, "state.job.cancelRequested && document.querySelector('[data-download-cancel]').disabled")
        assert {"action": "cancelRunSnapshotCandidateRecheck", "job": recheck_job} in api.actions
        api.finish_candidate_recheck(cancelled=True)
        page.evaluate("tick(true)")
        wait_for_ui(page, "!state.job.busy && state.job.cancelled && document.querySelector('[data-run-candidate-select]:enabled')")
        assert "Проверка выбранной сборки отменена." in page.locator('[data-run-candidates-status]').inner_text()
        assert len(selection_requests()) == selected_before
        assert page.evaluate("state.active") == PROFILE_IDS[0]
        check("candidate-recheck-cancelled", dialog=True)

        start_recheck()
        changed_message = "Выбранные файлы изменились. Повтори поиск сборок."
        api.finish_candidate_recheck(error=changed_message)
        page.evaluate("tick(true)")
        wait_for_ui(page, "message => !state.job.busy && !state.job.ok && "
                    "document.querySelector('[data-run-candidates-status]')?.textContent === message", arg=changed_message)
        assert page.locator(candidate_selector).is_enabled()
        assert len(selection_requests()) == selected_before
        assert page.evaluate("state.active") == PROFILE_IDS[0]
        check("candidate-recheck-changed-files", dialog=True)
        screenshot("candidate-recheck-changed-files")

        search_for_recheck()
        selected_before = len(selection_requests())
        start_recheck()
        page.locator('#dialogClose').click()
        page.locator('.notification-bell').click()
        wait_for_ui(page, "document.querySelector('#dialog').open && document.querySelector('.notification-history')")
        api.finish_candidate_recheck()
        page.evaluate("tick(true)")
        wait_for_ui(page, "!state.job.busy")
        assert page.locator('.notification-history').count() == 1
        assert page.locator('#runSnapshotCandidatesForm').count() == 0
        assert page.locator('#dialog').evaluate("node => node.open")
        assert page.evaluate("state.active") == PROFILE_IDS[0]
        assert len(selection_requests()) == selected_before
        check("candidate-recheck-keeps-new-dialog", dialog=True)

        search_for_recheck()
        selected_before = len(selection_requests())
        start_recheck()
        page.locator('#dialogClose').click()
        page.locator('#homeBuild').select_option(PROFILE_IDS[1])
        wait_for_ui(page, "profileId => !selectingBuild && state.active === profileId", arg=PROFILE_IDS[1])
        api.finish_candidate_recheck()
        page.evaluate("tick(true)")
        wait_for_ui(page, "!state.job.busy && !selectingBuild")
        assert page.evaluate("state.active") == PROFILE_IDS[1]
        assert len(selection_requests()) == selected_before + 1
        assert selection_requests()[-1] == {"action": "select", "id": PROFILE_IDS[1]}
        assert not page.locator('#dialog').evaluate("node => node.open")
        assert page.evaluate("view") == "friends"
        check("candidate-recheck-keeps-selection")
        screenshot("candidate-recheck-keeps-selection")

        search_for_recheck()
        selected_before = len(selection_requests())
        start_recheck()
        page.locator('#dialogClose').click()
        page.locator('aside [data-view="home"]').click()
        wait_for_ui(page, "view === 'home'")
        api.finish_candidate_recheck()
        page.evaluate("tick(true)")
        wait_for_ui(page, "!state.job.busy")
        assert page.evaluate("view") == "home"
        assert page.evaluate("state.active") == PROFILE_IDS[0]
        assert len(selection_requests()) == selected_before
        assert not page.locator('#dialog').evaluate("node => node.open")
        check("candidate-recheck-keeps-navigation")

        search_job = search_for_recheck()
        selected_before = len(selection_requests())
        api.runs = []
        page.evaluate("refresh()")
        wait_for_ui(page, "!document.querySelector('.run-snapshot-card') && document.querySelector('#runSnapshotCandidatesForm')")
        assert page.locator(candidate_selector).is_enabled()
        check("candidate-recheck-source-closed", dialog=True)
        start_recheck()
        assert api.job["searchJob"] == search_job
        api.finish_candidate_recheck()
        page.evaluate("tick(true)")
        wait_for_ui(page, "profileId => !state.job.busy && !selectingBuild && state.active === profileId", arg=candidate_id)
        wait_for_ui(page, "document.querySelector('[data-run-candidates-status]')?.textContent === 'Сборка выбрана. Запусти её кнопкой «Играть».'")
        assert selection_requests()[selected_before:] == [{"action": "select", "id": candidate_id}]
        assert page.locator('#runSnapshotCandidatesForm').count() == 1
        assert page.locator('#dialog').evaluate("node => node.open")
        assert page.evaluate("view") == "friends"
        assert len(api.new_profiles) == recheck_copy_count
        assert not any(row.get("action") in {"play", "createRunSnapshotCopy", "resumeRunSnapshotCopy", "prepareRunSnapshotCopy"}
                       for row in api.actions[recheck_start:])
        check("candidate-recheck-selected-without-launch", dialog=True)
        screenshot("candidate-recheck-selected")
        page.locator('#dialogClose').click()

        # Even a stale diagnostic object must not expose the panel in stable.
        api.development = False
        page.locator('[data-act="refreshRunSnapshots"]').click()
        wait_for_ui(page, "state.buildProfile === 'stable' && state.runSnapshots.phase === 'M1a' && !document.querySelector('.run-snapshots')")
        assert page.locator('.friends-panels').count() == 1
        check("stable-hidden")
        screenshot("stable-hidden")

        # Preserve the previous 56 checks and their request summaries exactly.
        # M2e adds an explicit copy after a valid search with no exact match.
        legacy_end = len(api.actions)
        legacy_actions = api.actions[:legacy_end]
        legacy_expected_errors = list(api.expected_errors)
        search_copy_start = legacy_end
        search_copy_profiles_before = len(api.new_profiles)
        search_copy_selector = '[data-run-search-copy="1"]'
        search_copy_runs = [captured(0), captured(1)]

        def search_for_copy(*, enabled=True, exact=False, empty=False, cancelled=False, malformed=False):
            if page.locator('#dialog').evaluate("node => node.open"):
                page.locator('#dialogClose').click()
            api.development = True
            api.candidate_copy_enabled = enabled
            api.runs = copy.deepcopy(search_copy_runs)
            page.evaluate("refresh()")
            if page.evaluate("view") != "friends":
                open_archived_panel(page, "snapshots")
            wait_for_ui(page, "state.buildProfile === 'development' && document.querySelector('[data-run-candidates]')")
            if page.evaluate("state.active") != PROFILE_IDS[0]:
                page.locator('#homeBuild').select_option(PROFILE_IDS[0])
                wait_for_ui(page, "profileId => state.active === profileId && !selectingBuild", arg=PROFILE_IDS[0])
            wait_for_ui(page, "document.querySelectorAll('[data-run-candidates]:enabled').length === 2")
            page.locator(search_selector).click()
            wait_for_ui(page, "state.job?.kind === 'run-snapshot-candidates' && state.job.busy && !runSnapshotCandidatesSubmission")
            search_job = api.job["id"]
            if cancelled:
                page.locator('[data-download-cancel]').click()
                wait_for_ui(page, "state.job.cancelRequested")
            api.finish_candidates(cancelled=cancelled, empty=empty, zero_exact=not exact)
            if malformed:
                api.job["candidateSearch"]["complete"] = True
            page.evaluate("tick(true)")
            wait_for_ui(page, "job => state.job.id === job && !state.job.busy && !pendingRunSnapshotCandidates && "
                        "document.querySelector('#runSnapshotCandidatesForm [type=submit]:enabled')", arg=search_job)
            return search_job

        def open_search_copy(name=None):
            page.locator(search_copy_selector).click()
            wait_for_ui(page, "document.querySelector('#dialog').open && document.querySelector('#runSnapshotSearchCopyForm')")
            form = page.locator('#runSnapshotSearchCopyForm')
            if name is not None:
                form.locator('[name="copyName"]').fill(name)
            return form

        def start_search_copy(name):
            form = open_search_copy(name)
            form.locator('[type=submit]').click()
            wait_for_ui(page, "state.job?.kind === 'run-snapshot-copy' && state.job.copyOperation === 'search' && "
                        "state.job.busy && !runSnapshotCopySubmission")
            return api.job["id"], api.job["copyId"]

        search_for_copy(enabled=False)
        assert page.locator('.run-candidate').count() == 3
        assert page.locator(search_copy_selector).count() == 0
        check("search-copy-capability-gated", dialog=True)
        screenshot("before-search-copy")

        search_for_copy(exact=True)
        assert page.locator('.run-candidate[data-composition=exact]').count() == 2
        assert page.locator(search_copy_selector).count() == 0
        check("search-copy-exact-match-hidden", dialog=True)

        search_for_copy(cancelled=True)
        assert page.locator(search_copy_selector).count() == 0
        assert "отменён" in page.locator('[data-run-candidates-status]').inner_text()
        search_for_copy(malformed=True)
        assert page.locator(search_copy_selector).count() == 0
        assert page.locator('[data-run-candidates-status]').inner_text() == "Не удалось прочитать результат поиска сборок."
        check("search-copy-invalid-search-hidden", dialog=True)

        search_copy_job = search_for_copy()
        assert page.locator('.run-candidate').count() == 3
        assert page.locator('.run-candidate[data-composition=exact]').count() == 0
        assert page.locator(search_copy_selector).inner_text() == "Создать отдельную сборку"
        assert page.locator(search_copy_selector).get_attribute("data-search-job") == search_copy_job
        assert page.locator(search_copy_selector).get_attribute("data-snapshot-id") == SNAPSHOT_IDS[0]
        search_copy_height = page.locator(search_copy_selector).evaluate("node => node.getBoundingClientRect().height")
        assert search_copy_height >= 44, search_copy_height
        page.locator(search_copy_selector).scroll_into_view_if_needed()
        check("search-copy-zero-exact-action", dialog=True)
        screenshot("search-copy-action")

        requests_before = len(api.actions)
        form = open_search_copy()
        assert form.locator('[name="copyName"]').input_value() == "Сборка Аврора · Копия снимка"
        assert form.locator('[name="copyName"]').get_attribute("maxlength") == "48"
        assert form.locator('[type=submit]').inner_text() == "Создать сборку"
        assert "Миры не переносятся" in form.inner_text()
        assert "Полная совместимость игры не подтверждена" in form.inner_text()
        unsafe_copy_name = '<img src=x onerror="alert(1)">'
        form.locator('[name="copyName"]').fill(unsafe_copy_name)
        assert form.locator('[name="copyName"]').input_value() == unsafe_copy_name
        assert form.locator('img, script, [onerror]').count() == 0
        search_copy_controls = form.evaluate("node => ({inputHeight: node.querySelector('input').getBoundingClientRect().height, "
                                            "submitHeight: node.querySelector('[type=submit]').getBoundingClientRect().height})")
        assert min(search_copy_controls.values()) >= 44, search_copy_controls
        assert len(api.actions) == requests_before
        check("search-copy-name-confirmation", dialog=True)
        screenshot("search-copy-form")

        selected_before = len(selection_requests())
        profiles_before = len(api.new_profiles)
        api.search_copy_error = 'Сохранённые файлы недоступны <script>bad</script>'
        form.locator('[type=submit]').click()
        wait_for_ui(page, "message => document.querySelector('[data-run-search-copy-status]')?.textContent === message && "
                    "!runSnapshotCopySubmission", arg=api.search_copy_error)
        assert form.locator('img, script, [onerror]').count() == 0
        assert form.locator('[name="copyName"]').is_enabled()
        assert form.locator('[type=submit]').is_enabled()
        assert len(selection_requests()) == selected_before and len(api.new_profiles) == profiles_before
        assert page.evaluate("state.active") == PROFILE_IDS[0]
        check("search-copy-error-as-text", dialog=True)
        screenshot("search-copy-error")
        api.search_copy_error = None

        form.locator('[name="copyName"]').fill("Отменённая копия из поиска")
        form.locator('[type=submit]').click()
        wait_for_ui(page, "state.job?.kind === 'run-snapshot-copy' && state.job.copyOperation === 'search' && "
                    "state.job.busy && !runSnapshotCopySubmission")
        search_copy_cancel_job = api.job["id"]
        assert api.job["searchJob"] == search_copy_job
        assert page.locator('#dialog').evaluate("node => node.open")
        assert form.locator('[name="copyName"]').is_disabled() and form.locator('[type=submit]').is_disabled()
        assert page.locator('[data-download-title]').inner_text() == "Создание отдельной сборки"
        assert page.locator('#downloadProgress progress').get_attribute("value") is None
        assert page.locator('[data-download-metric]').is_hidden()
        assert page.locator('[data-download-cancel]').is_enabled()
        check("search-copy-progress", dialog=True)
        screenshot("search-copy-progress")
        page.locator('[data-download-cancel]').click()
        wait_for_ui(page, "state.job.cancelRequested && document.querySelector('[data-download-cancel]').disabled")
        assert api.actions[-1] == {"action": "cancelRunSnapshotCopy", "job": search_copy_cancel_job}
        api.finish_search_copy(cancelled=True)
        page.evaluate("tick(true)")
        wait_for_ui(page, "!state.job.busy && state.job.cancelled && !pendingRunSnapshotCopy")
        assert "отменено" in form.locator('[data-run-search-copy-status]').inner_text()
        assert form.locator('[type=submit]').is_disabled()
        assert len(selection_requests()) == selected_before and len(api.new_profiles) == profiles_before
        assert page.evaluate("state.active") == PROFILE_IDS[0]
        check("search-copy-cancelled", dialog=True)

        search_for_copy()
        selected_before = len(selection_requests())
        start_search_copy("Копия без смены нового диалога")
        page.locator('#dialogClose').click()
        page.locator('.notification-bell').click()
        wait_for_ui(page, "document.querySelector('#dialog').open && document.querySelector('.notification-history')")
        api.finish_search_copy()
        page.evaluate("tick(true)")
        wait_for_ui(page, "!state.job.busy && !pendingRunSnapshotCopy")
        assert page.locator('.notification-history').count() == 1
        assert page.locator('#runSnapshotSearchCopyForm').count() == 0
        assert page.locator('#dialog').evaluate("node => node.open")
        assert page.evaluate("state.active") == PROFILE_IDS[0]
        assert len(selection_requests()) == selected_before
        check("search-copy-keeps-new-dialog", dialog=True)

        search_for_copy()
        selected_before = len(selection_requests())
        start_search_copy("Копия без смены нового выбора")
        page.locator('#dialogClose').click()
        page.locator('#homeBuild').select_option(PROFILE_IDS[1])
        wait_for_ui(page, "profileId => state.active === profileId && !selectingBuild", arg=PROFILE_IDS[1])
        api.finish_search_copy()
        page.evaluate("tick(true)")
        wait_for_ui(page, "!state.job.busy && !pendingRunSnapshotCopy && !selectingBuild")
        assert page.evaluate("state.active") == PROFILE_IDS[1]
        assert selection_requests()[selected_before:] == [{"action": "select", "id": PROFILE_IDS[1]}]
        assert page.evaluate("view") == "friends" and not page.locator('#dialog').evaluate("node => node.open")
        check("search-copy-keeps-selection")
        screenshot("search-copy-keeps-selection")

        search_for_copy()
        selected_before = len(selection_requests())
        start_search_copy("Копия без смены нового раздела")
        page.locator('#dialogClose').click()
        page.locator('aside [data-view="home"]').click()
        wait_for_ui(page, "view === 'home'")
        api.finish_search_copy()
        page.evaluate("tick(true)")
        wait_for_ui(page, "!state.job.busy && !pendingRunSnapshotCopy")
        assert page.evaluate("view") == "home" and page.evaluate("state.active") == PROFILE_IDS[0]
        assert len(selection_requests()) == selected_before
        assert not page.locator('#dialog').evaluate("node => node.open")
        check("search-copy-keeps-navigation")

        search_copy_job = search_for_copy(empty=True)
        assert page.locator('.run-candidate').count() == 0
        assert page.locator(search_copy_selector).is_enabled()
        api.runs = []
        page.evaluate("refresh()")
        wait_for_ui(page, "!document.querySelector('.run-snapshot-card') && document.querySelector('#runSnapshotCandidatesForm')")
        assert page.locator(search_copy_selector).is_enabled()
        check("search-copy-source-closed", dialog=True)

        selected_before = len(selection_requests())
        profiles_before = len(api.new_profiles)
        _, search_copy_created_id = start_search_copy(unsafe_copy_name)
        assert api.job["searchJob"] == search_copy_job
        assert len(api.new_profiles) == profiles_before and api.active_copy == PROFILE_IDS[0]
        api.finish_search_copy(source_counts={"cacheFiles": 11, "localFiles": 7, "existingFiles": 0})
        assert len(api.new_profiles) == profiles_before + 1 and api.active_copy == PROFILE_IDS[0]
        page.evaluate("tick(true)")
        wait_for_ui(page, "profileId => !state.job.busy && !pendingRunSnapshotCopy && !selectingBuild && state.active === profileId",
                    arg=search_copy_created_id)
        wait_for_ui(page, "document.querySelector('[data-run-search-copy-status]')?.textContent === "
                    "'Сборка создана и выбрана. Запусти её кнопкой «Играть». "
                    "Файлы в этой попытке: из кэша — 11; из местных сборок — 7; уже готовые — 0.'")
        assert selection_requests()[selected_before:] == [{"action": "select", "id": search_copy_created_id}]
        assert len(api.new_profiles) == profiles_before + 1
        assert sum(row["id"] == search_copy_created_id for row in api.new_profiles) == 1
        assert page.locator('#runSnapshotSearchCopyForm').count() == 1
        assert page.locator('#runSnapshotSearchCopyForm [type=submit]').is_disabled()
        assert page.locator('#runSnapshotSearchCopyForm img, #runSnapshotSearchCopyForm script, img[src="x"], [onerror]').count() == 0
        assert unsafe_copy_name in page.locator('#homeBuild option[value="' + search_copy_created_id + '"]').inner_text()
        assert page.evaluate("view") == "friends" and page.locator('#dialog').evaluate("node => node.open")
        page.evaluate("tick(true)")
        settle(page)
        assert selection_requests()[selected_before:] == [{"action": "select", "id": search_copy_created_id}]
        check("search-copy-selected-without-launch", dialog=True)
        screenshot("search-copy-created")
        copy_summary = page.locator('[data-run-search-copy-status]')
        copy_summary.scroll_into_view_if_needed()
        assert "из местных сборок — 7" in copy_summary.inner_text()
        assert "из кэша — 11" in copy_summary.inner_text()
        assert copy_summary.locator('img, script').count() == 0
        check("search-copy-reused-inputs", dialog=True)
        screenshot("search-copy-reused-inputs")

        replay_search_job = search_for_copy(empty=True)
        selected_before = len(selection_requests())
        profiles_before = len(api.new_profiles)
        form = open_search_copy("Копия с потерянным ответом")
        api.search_copy_lost_ack = True
        form.locator('[type=submit]').click()
        lost_message = "Ответ создания сборки не получен. Повтори запрос."
        wait_for_ui(page, "message => document.querySelector('[data-run-search-copy-status]')?.textContent === message && "
                    "!runSnapshotCopySubmission", arg=lost_message)
        lost_claim = copy.deepcopy(api.search_copy_claims[replay_search_job])
        assert api.search_copy_responses[-1]["delivered"] is False
        assert api.search_copy_responses[-1]["ack"]["replayed"] is False
        page.evaluate("tick(true)")
        # A lost ACK may also miss the entire busy interval. The UI cannot
        # infer publication from that failed response; replay refreshes it.
        wait_for_ui(page, "job => state.job.id === job && !state.job.busy", arg=lost_claim["job"])
        assert len(api.new_profiles) == profiles_before + 1
        assert page.evaluate("state.active") == PROFILE_IDS[0] and len(selection_requests()) == selected_before
        assert form.locator('[type=submit]').is_enabled() and form.locator('[name="copyName"]').is_enabled()
        check("search-copy-lost-ack", dialog=True)

        form.locator('[type=submit]').click()
        wait_for_ui(page, "!runSnapshotCopySubmission && document.querySelector('#runSnapshotSearchCopyForm [type=submit]').disabled")
        wait_for_ui(page, "profileId => state.profiles.some(profile => profile.id === profileId)", arg=lost_claim["copyId"])
        assert api.search_copy_responses[-1]["ack"] == {"job": lost_claim["job"], "copyId": lost_claim["copyId"], "replayed": True}
        assert page.locator('[data-run-search-copy-status]').inner_text() == "Создание по этому поиску уже запрошено. Проверь сборки и незавершённые копии."
        page.evaluate("tick(true)")
        settle(page)
        assert len(api.new_profiles) == profiles_before + 1
        assert sum(row["id"] == lost_claim["copyId"] for row in api.new_profiles) == 1
        assert page.evaluate("state.active") == PROFILE_IDS[0] and len(selection_requests()) == selected_before
        assert page.evaluate("view") == "friends" and page.locator('#dialog').evaluate("node => node.open")
        assert not any(row.get("action") in {"play", "createRunSnapshotCopy", "resumeRunSnapshotCopy", "prepareRunSnapshotCopy"}
                       for row in api.actions[search_copy_start:])
        assert len(api.new_profiles) - search_copy_profiles_before == 5
        assert api.search_copy_counter == 6
        assert len(api.search_copy_responses) == 7
        check("search-copy-replayed-without-selection", dialog=True)
        screenshot("search-copy-replayed")

        # M2g keeps all previous checks. This fixture exercises the production
        # UI contract, not a live Modrinth transfer or a two-PC join.
        catalog_start = len(api.actions)
        api.catalog_copy_enabled = True
        search_for_copy(empty=True)
        selected_before = len(selection_requests())
        form = open_search_copy("Копия с точными файлами Modrinth")
        choice = form.locator('[name="allowCatalog"]')
        assert choice.count() == 1 and not choice.is_checked() and choice.is_enabled()
        assert "только контрольные суммы недостающих модов" in form.inner_text()
        assert not any(row.get("allowCatalog") for row in api.actions[:catalog_start])
        choice.check()
        assert choice.is_checked()
        choice.scroll_into_view_if_needed()
        check("catalog-copy-explicit-consent", dialog=True)
        screenshot("catalog-copy-consent")
        form.locator('[type=submit]').click()
        wait_for_ui(page, "state.job?.kind === 'run-snapshot-copy' && state.job.busy && !runSnapshotCopySubmission")
        assert choice.is_disabled() and choice.is_checked()
        catalog_copy_id = api.job["copyId"]
        assert api.actions[-1]["allowCatalog"] is True
        assert api.search_copy_claims[api.job["searchJob"]]["allowCatalog"] is True
        check("catalog-copy-consent-locked", dialog=True)
        api.finish_search_copy(source_counts={"cacheFiles": 8, "localFiles": 3, "catalogFiles": 7, "existingFiles": 0})
        page.evaluate("tick(true)")
        wait_for_ui(page, "profileId => !state.job.busy && !pendingRunSnapshotCopy && !selectingBuild && state.active === profileId",
                    arg=catalog_copy_id)
        summary = form.locator('[data-run-search-copy-status]')
        assert "из кэша — 8" in summary.inner_text()
        assert "из местных сборок — 3" in summary.inner_text()
        assert "из Modrinth — 7" in summary.inner_text()
        assert "уже готовые — 0" in summary.inner_text()
        assert summary.locator('img, script').count() == 0
        assert choice.is_disabled() and form.locator('[type=submit]').is_disabled()
        assert selection_requests()[selected_before:] == [{"action": "select", "id": catalog_copy_id}]
        summary.scroll_into_view_if_needed()
        check("catalog-copy-mixed-inputs", dialog=True)
        screenshot("catalog-copy-created")

        search_for_copy(empty=True)
        form = open_search_copy("Отмена загрузки из каталога")
        choice = form.locator('[name="allowCatalog"]')
        assert not choice.is_checked(), "Consent must not leak into the next operation"
        check("catalog-copy-consent-reset", dialog=True)
        choice.check()
        selected_before = len(selection_requests())
        profiles_before = len(api.new_profiles)
        form.locator('[type=submit]').click()
        wait_for_ui(page, "state.job?.kind === 'run-snapshot-copy' && state.job.busy && !runSnapshotCopySubmission")
        page.locator('[data-download-cancel]').click()
        wait_for_ui(page, "state.job.cancelRequested")
        api.finish_search_copy(cancelled=True)
        page.evaluate("tick(true)")
        wait_for_ui(page, "!state.job.busy && !pendingRunSnapshotCopy")
        assert choice.is_disabled() and choice.is_checked()
        assert len(api.new_profiles) == profiles_before
        assert len(selection_requests()) == selected_before
        assert "отменено" in form.locator('[data-run-search-copy-status]').inner_text()
        check("catalog-copy-cancelled-without-selection", dialog=True)
        screenshot("catalog-copy-cancelled")
        page.locator('#dialogClose').click()
        page.locator('[data-run-snapshot-copy]').first.click()
        wait_for_ui(page, "document.querySelector('#runSnapshotCopyForm')")
        assert not page.locator('#runSnapshotCopyForm [name="allowCatalog"]').is_checked()
        check("catalog-direct-copy-choice", dialog=True)
        assert not any(row.get("action") in {"play", "prepareRunSnapshotCopy"} for row in api.actions[catalog_start:])

        # M1i uses production controls for future-run file selection. API
        # fixtures expose bounded names/metadata only; no file body is served.
        shared_start = len(api.actions)
        earlier_expected_errors = list(api.expected_errors)
        page.locator('#dialogClose').click()
        assert page.locator('[data-act="runSharedInputsUI"]').count() == 0
        api.shared_inputs_enabled = True
        page.evaluate("refresh()")
        wait_for_ui(page, "document.querySelector('[data-act=runSharedInputsUI]')")
        if page.evaluate("state.active") != PROFILE_IDS[0]:
            page.locator('#homeBuild').select_option(PROFILE_IDS[0])
            wait_for_ui(page, "id => state.active === id && !selectingBuild", arg=PROFILE_IDS[0])
        entry = page.locator('[data-act="runSharedInputsUI"]')
        entry.scroll_into_view_if_needed()
        assert entry.evaluate("node => node.getBoundingClientRect().height") >= 44
        assert not any(row.get("action") == "getRunSharedInputs" for row in api.actions[shared_start:])
        check("shared-inputs-explicit-entry")
        screenshot("shared-inputs-entry")

        def open_shared_inputs():
            page.locator('[data-act="runSharedInputsUI"]').click()
            wait_for_ui(page, "document.querySelectorAll('#runSharedInputsForm [data-shared-input-path]').length >= 4 && "
                        "!document.querySelector('#runSharedInputsForm [data-shared-input-reload]').disabled")
            return page.locator('#runSharedInputsForm')

        def wait_for_shared_save():
            wait_for_ui(page, "runSharedInputsSubmission && window.__pendingRequests === 1 && "
                        "document.querySelector('#runSharedInputsForm [type=submit]').disabled")
            deadline = time.monotonic() + 10
            while api.held_shared_input is None and time.monotonic() < deadline:
                # A disabled button precedes route delivery. Pump callbacks
                # until this particular deferred request has arrived.
                page.wait_for_timeout(20)
            assert api.held_shared_input is not None
            assert api.held_shared_input[1]["action"] == "saveRunSharedInputs"

        form = open_shared_inputs()
        common = form.locator('input[value="config/pack & shared.toml"]')
        script = form.locator('input[value="scripts/start.zs"]')
        assert form.locator('[data-shared-input-path]:checked').count() == 0
        assert "config/pack & shared.toml" in form.inner_text()
        assert "со следующего запуска; текущие снимки не меняются" in form.inner_text()
        assert "До 128 файлов" in form.inner_text()
        assert "Выбрано файлов: 0 из 128" in form.locator('[data-shared-input-count]').inner_text()
        assert api.actions[-1] == {"action": "getRunSharedInputs", "profileId": PROFILE_IDS[0]}
        check("shared-inputs-reviewed-list", dialog=True)
        screenshot("shared-inputs-list")

        common.check()
        script.check()
        assert "Выбрано файлов: 2 из 128" in form.locator('[data-shared-input-count]').inner_text()
        assert form.locator('[type=submit]').is_enabled()
        page.locator('#dialogClose').click()
        assert not any(row.get("action") == "saveRunSharedInputs" for row in api.actions[shared_start:])
        assert api.shared_input_choices == {}
        check("shared-inputs-close-without-save")

        form = open_shared_inputs()
        form.locator('input[value="scripts/start.zs"]').check()
        error = 'Список изменился <img src=x onerror="window.fixtureInjected=true">'
        api.shared_input_error = error
        form.locator('[type=submit]').click()
        wait_for_ui(page, "message => document.querySelector('[data-shared-input-status]')?.textContent === message && "
                    "!runSharedInputsSubmission", arg=error)
        assert form.locator('input[value="scripts/start.zs"]').is_checked()
        assert form.locator('[data-shared-input-status] img').count() == 0
        assert page.evaluate("window.fixtureInjected") is None
        assert api.shared_input_choices == {}
        check("shared-inputs-stale-error-as-text", dialog=True)
        screenshot("shared-inputs-stale")

        api.shared_input_error = None
        api.shared_input_choices[PROFILE_IDS[0]] = ["config/pack & shared.toml"]
        api.shared_input_revision += 1
        form.locator('[data-shared-input-reload]').click()
        wait_for_ui(page, "document.querySelector('#runSharedInputsForm input[value=\"config/pack & shared.toml\"]')?.checked && "
                    "!document.querySelector('[data-shared-input-reload]').disabled")
        assert not form.locator('input[value="scripts/start.zs"]').is_checked()
        form.locator('input[value="scripts/start.zs"]').check()
        expected_revision = f"{api.shared_input_revision:064x}"
        form.locator('[type=submit]').click()
        wait_for_ui(page, "document.querySelector('[data-shared-input-status]')?.textContent.includes('Выбор сохранён.') && "
                    "!runSharedInputsSubmission")
        assert api.actions[-1] == {"action": "saveRunSharedInputs", "profileId": PROFILE_IDS[0],
                                  "revision": expected_revision,
                                  "paths": ["config/pack & shared.toml", "scripts/start.zs"]}
        assert page.evaluate("state.active") == PROFILE_IDS[0]
        assert form.locator('[data-shared-input-path]:checked').count() == 2
        check("shared-inputs-saved-future-launch", dialog=True)
        screenshot("shared-inputs-saved")

        api.shared_input_choices[PROFILE_IDS[0]].append("scripts/removed.zs")
        api.shared_input_revision += 1
        form.locator('[data-shared-input-reload]').click()
        wait_for_ui(page, "document.querySelector('#runSharedInputsForm input[value=\"scripts/removed.zs\"]')?.checked && "
                    "!document.querySelector('[data-shared-input-reload]').disabled")
        assert form.locator('[type=submit]').is_disabled()
        assert "Файл сейчас недоступен" in form.inner_text()
        check("shared-inputs-missing-choice-retained", dialog=True)
        screenshot("shared-inputs-missing")
        form.locator('input[value="scripts/removed.zs"]').uncheck()
        assert form.locator('[type=submit]').is_enabled()

        api.hold_shared_input = True
        form.locator('[type=submit]').click()
        wait_for_shared_save()
        assert form.locator('[data-shared-input-path]:enabled').count() == 0
        assert "Сохраняем выбор" in form.locator('[data-shared-input-status]').inner_text()
        check("shared-inputs-save-pending", dialog=True, pending_shared_save=True)
        screenshot("shared-inputs-pending")
        page.locator('#dialogClose').click()
        page.evaluate("modal('Новый диалог', '<p id=sharedNewDialog>Новый выбор пользователя</p>')")
        api.release_shared_input()
        wait_for_ui(page, "!runSharedInputsSubmission && window.__pendingRequests === 0")
        assert page.locator('#sharedNewDialog').inner_text() == "Новый выбор пользователя"
        assert page.locator('#dialog').evaluate("node => node.open")
        check("shared-inputs-late-ack-keeps-new-dialog", dialog=True)
        screenshot("shared-inputs-keeps-dialog")
        page.locator('#dialogClose').click()

        form = open_shared_inputs()
        form.locator('input[value="config/pack & shared.toml"]').uncheck()
        api.hold_shared_input = True
        form.locator('[type=submit]').click()
        wait_for_shared_save()
        page.locator('#dialogClose').click()
        page.locator('#homeBuild').select_option(PROFILE_IDS[1])
        wait_for_ui(page, "id => state.active === id && !selectingBuild", arg=PROFILE_IDS[1])
        api.release_shared_input()
        wait_for_ui(page, "!runSharedInputsSubmission && window.__pendingRequests === 0")
        assert page.evaluate("state.active") == PROFILE_IDS[1]
        assert not page.locator('#dialog').evaluate("node => node.open")
        assert api.shared_input_choices[PROFILE_IDS[0]] == ["scripts/start.zs"]
        assert PROFILE_IDS[1] not in api.shared_input_choices
        assert not any(row.get("action") in {"play", "prepareRunSnapshotCopy", "createRunSnapshotCopy", "createRunSnapshotSearchCopy"}
                       for row in api.actions[shared_start:])
        check("shared-inputs-late-ack-keeps-selection")
        screenshot("shared-inputs-keeps-selection")

        api.development = False
        page.evaluate("refresh()")
        wait_for_ui(page, "state.buildProfile === 'stable'")
        assert page.locator('[data-act="runSharedInputsUI"]').count() == 0
        check("shared-inputs-stable-hidden")


        # M1k keeps whole selected ZIPs separate from raw settings. These API
        # fixtures contain metadata only, not ZIP bodies or a real world.
        datapack_start = len(api.actions)
        api.development = True
        api.shared_datapacks_enabled = True
        api.active_copy = PROFILE_IDS[0]
        api.shared_input_choices[PROFILE_IDS[0]] = []
        raw_files = copy.deepcopy(api.shared_input_files)
        pack_files = [
            {"path": "config/paxi/datapacks/recipes & loot.zip", "kind": "datapack", "size": 64 * 1024**2},
            {"path": "datapacks/terrain.zip", "kind": "datapack", "size": 8 * 1024**2},
        ]
        api.shared_input_files = [*raw_files, *pack_files]
        api.shared_input_revision += 1
        page.evaluate("refresh()")
        wait_for_ui(page, "state.runSnapshots.sharedDatapacks === 'explicit-global-datapack-zips-v1' && "
                    "document.querySelector('[data-act=runSharedInputsUI]')")
        assert not any(row.get("action") == "getRunSharedInputs" for row in api.actions[datapack_start:])
        check("datapacks-capability-without-scan")
        form = open_shared_inputs()
        assert form.locator('[data-shared-input-path]').count() == len(api.shared_input_files)
        assert "Архивы сохраняются целиком" in form.inner_text()
        assert "Выбор ZIP не устанавливает Paxi" in form.inner_text()
        assert "64 МиБ каждый и 256 МиБ вместе" in form.inner_text()
        assert "Датапак ZIP" in form.inner_text()
        assert form.locator('img,script,[onerror]').count() == 0
        assert not any(row.get("action") == "saveRunSharedInputs" for row in api.actions[datapack_start:])
        check("datapacks-whole-zip-list", dialog=True)
        screenshot("datapacks-list")

        for item in pack_files:
            form.locator('input[value="' + item["path"] + '"]').check()
        assert form.locator('[type=submit]').is_enabled()
        assert "Датапаки: 2 из 32" in form.locator('[data-shared-input-count]').inner_text()
        assert "Выбрано файлов: 2 из 128" in form.locator('[data-shared-input-count]').inner_text()
        check("datapacks-separate-size-counter", dialog=True)
        expected_revision = f"{api.shared_input_revision:064x}"
        form.locator('[type=submit]').click()
        wait_for_ui(page, "document.querySelector('[data-shared-input-status]')?.textContent.includes('Выбор сохранён.') && "
                    "!runSharedInputsSubmission")
        assert api.actions[-1] == {"action": "saveRunSharedInputs", "profileId": PROFILE_IDS[0],
                                  "revision": expected_revision, "paths": [item["path"] for item in pack_files]}
        assert api.active_copy == PROFILE_IDS[0]
        check("datapacks-explicit-whole-zip-save", dialog=True)
        screenshot("datapacks-saved")

        # A larger ZIP allowance must not weaken the raw-file allowance.
        budget_files = [
            *[{"path": f"config/budget-{index}.toml", "kind": "config", "size": 4 * 1024**2} for index in range(9)],
            *[{"path": f"datapacks/budget-{index}.zip", "kind": "datapack", "size": 64 * 1024**2} for index in range(5)],
        ]
        api.shared_input_files = budget_files
        api.shared_input_choices[PROFILE_IDS[0]] = []
        api.shared_input_revision += 1
        form.locator('[data-shared-input-reload]').click()
        wait_for_ui(page, "document.querySelectorAll('#runSharedInputsForm [data-shared-input-path]').length === 14 && "
                    "!document.querySelector('[data-shared-input-reload]').disabled")
        saves_before_budget = sum(row.get("action") == "saveRunSharedInputs" for row in api.actions)
        for index in range(4):
            form.locator('input[value="datapacks/budget-' + str(index) + '.zip"]').check()
        for index in range(8):
            form.locator('input[value="config/budget-' + str(index) + '.toml"]').check()
        assert form.locator('[type=submit]').is_enabled()
        form.locator('input[value="datapacks/budget-4.zip"]').check()
        assert form.locator('[type=submit]').is_disabled()
        form.locator('input[value="datapacks/budget-4.zip"]').uncheck()
        form.locator('input[value="config/budget-8.toml"]').check()
        assert form.locator('[type=submit]').is_disabled()
        assert sum(row.get("action") == "saveRunSharedInputs" for row in api.actions) == saves_before_budget
        check("datapacks-independent-budget-limits", dialog=True)
        screenshot("datapacks-budgets")

        missing_packs = ["datapacks/missing.zip", "config/paxi/datapacks/old.zip.disabled",
                         "config/paxi/datapacks/loose/pack.mcmeta"]
        api.shared_input_files = [*raw_files, *pack_files]
        api.shared_input_choices[PROFILE_IDS[0]] = missing_packs
        api.shared_input_revision += 1
        form.locator('[data-shared-input-reload]').click()
        wait_for_ui(page, "document.querySelector('#runSharedInputsForm input[value=\"datapacks/missing.zip\"]')?.checked && "
                    "!document.querySelector('[data-shared-input-reload]').disabled")
        assert form.locator('[type=submit]').is_disabled()
        for path in missing_packs:
            assert form.locator('input[value="' + path + '"]').is_checked()
        assert form.inner_text().count("Файл сейчас недоступен") == 3
        check("datapacks-missing-legacy-choices-retained", dialog=True)
        screenshot("datapacks-missing")
        for path in missing_packs:
            form.locator('input[value="' + path + '"]').uncheck()
        form.locator('input[value="datapacks/terrain.zip"]').check()
        assert form.locator('[type=submit]').is_enabled()

        api.hold_shared_input = True
        form.locator('[type=submit]').click()
        wait_for_shared_save()
        assert api.held_shared_input[1]["paths"] == ["datapacks/terrain.zip"]
        check("datapacks-pending-save", dialog=True, pending_shared_save=True)
        page.locator('#dialogClose').click()
        page.evaluate("modal('Другой диалог', '<p id=datapackNewDialog>Новый выбор</p>')")
        api.release_shared_input()
        wait_for_ui(page, "!runSharedInputsSubmission && window.__pendingRequests === 0")
        assert page.locator('#datapackNewDialog').inner_text() == "Новый выбор"
        assert api.shared_input_choices[PROFILE_IDS[0]] == ["datapacks/terrain.zip"]
        assert api.active_copy == PROFILE_IDS[0]
        check("datapacks-late-save-keeps-dialog", dialog=True)
        page.locator('#dialogClose').click()

        for language, direction in (("en", "ltr"), ("ar", "rtl"), ("ru", "ltr")):
            api.shared_input_language = language
            page.evaluate("refresh()")
            assert page.locator("html").get_attribute("lang") == language
            assert page.locator("html").get_attribute("dir") == direction
            form = open_shared_inputs()
            expected_label = {"en": "ZIP datapack", "ar": "حزمة بيانات ZIP", "ru": "Датапак ZIP"}[language]
            assert expected_label in form.inner_text()
            assert "Paxi" in form.inner_text()
            assert "64" in form.inner_text() and "256" in form.inner_text()
            assert form.locator('input[value="datapacks/terrain.zip"]').is_checked()
            check("datapacks-live-language-" + language, dialog=True)
            screenshot("datapacks-" + language)
            page.locator("#dialogClose").click()

        # Exercise the new path through the existing asynchronous search UI.
        api.runs = [captured(0)]
        page.evaluate("refresh()")
        wait_for_ui(page, "document.querySelector('[data-run-candidates]:enabled')")
        page.locator('[data-run-candidates]').click()
        wait_for_ui(page, "state.job.kind === 'run-snapshot-candidates' && state.job.busy")
        api.finish_candidates(datapacks=True)
        page.evaluate("tick(true)")
        wait_for_ui(page, "!state.job.busy && !pendingRunSnapshotCandidates && "
                    "document.querySelector('.run-candidate-details')")
        page.locator(".run-candidate-details summary").click()
        assert "datapacks/recipes & loot.zip" in page.locator(".run-candidate-details").inner_text()
        assert page.locator("#runSnapshotCandidatesForm img, #runSnapshotCandidatesForm script, [onerror]").count() == 0
        check("datapacks-candidate-differences", dialog=True)
        screenshot("datapacks-differences")
        page.locator("#dialogClose").click()
        datapack_end = len(api.actions)
        datapack_mutations = [row for row in api.actions[datapack_start:datapack_end] if row.get("action") in
                              {"play", "prepareRunSnapshotCopy", "createRunSnapshotCopy", "createRunSnapshotSearchCopy",
                               "startRunGuestPreparation", "resumeRunGuestPreparation", "select"}]
        assert datapack_mutations == []


        # M2h retains the operation independently of this page, its selected
        # profile and its source game. The API fixture owns every stage.
        guest_start = len(api.actions)
        api.development = True
        api.guest_enabled = True
        api.preparation_item = None
        api.pending_copies = []
        guest_runtime = {"minecraft": "1.21.1", "loader": "neoforge", "loaderVersion": "21.1.267", "installedId": "neoforge-21.1.267"}

        def guest_search(*, empty=False):
            if page.locator('#dialog').evaluate("node => node.open"):
                page.locator('#dialogClose').click()
            api.active_copy = PROFILE_IDS[0]
            api.runs = [captured(0, runtime=guest_runtime)]
            page.evaluate("refresh()")
            wait_for_ui(page, "!state.job.busy && document.querySelector('[data-run-candidates]:enabled')")
            page.locator('[data-run-candidates]').click()
            wait_for_ui(page, "state.job.kind === 'run-snapshot-candidates' && state.job.busy")
            api.finish_candidates(empty=empty)
            page.evaluate("tick(true)")
            wait_for_ui(page, "!state.job.busy && !pendingRunSnapshotCandidates && document.querySelector('[data-run-candidates-results]:not([hidden])')")
            return api.job["id"]

        guest_search()
        existing_guest = page.locator('[data-run-guest-existing]').first
        assert existing_guest.inner_text() == "Подготовить к запуску"
        assert page.locator('[data-run-candidate-select]').count() == 0
        check("guest-existing-search-action", dialog=True)
        existing_guest.click()
        wait_for_ui(page, "state.job.kind === 'run-guest-preparation' && state.job.busy && !runGuestPreparationSubmission")
        existing_operation = api.guest_items[-1]["operationId"]
        existing_target = api.guest_items[-1]["profileId"]
        assert api.actions[-1].get("action") != "play"
        assert page.locator('[data-download-title]').inner_text() == "Подготовка гостевой сборки"
        check("guest-existing-verification-progress", dialog=True)
        page.locator('#dialogClose').click()
        page.locator('#homeBuild').select_option(PROFILE_IDS[1])
        wait_for_ui(page, "!selectingBuild && state.active === '" + PROFILE_IDS[1] + "'")
        page.locator('.notification-bell').click()
        wait_for_ui(page, "document.querySelector('#dialog').open")
        api.finish_guest()
        page.evaluate("tick(true)")
        wait_for_ui(page, "!state.job.busy && !pendingRunGuestPreparation")
        assert page.evaluate("state.active") == PROFILE_IDS[1]
        assert page.locator('#dialog').evaluate("node => node.open")
        assert not any(row.get("action") == "play" for row in api.actions[guest_start:])
        check("guest-ready-keeps-new-context", dialog=True)
        page.locator('#dialogClose').click()
        page.locator('[data-run-guest-select="' + existing_operation + '"]').click()
        wait_for_ui(page, "id => !selectingBuild && state.active === id", arg=existing_target)
        assert page.locator('[data-run-guest-play="' + existing_operation + '"]').is_enabled()
        check("guest-explicit-selection")

        guest_search(empty=True)
        page.locator('[data-run-guest-copy]').click()
        form = page.locator('#runGuestCopyForm')
        assert not form.locator('[name="allowCatalog"]').is_checked()
        form.locator('[name="copyName"]').fill('<img src=x> · Гостевая копия')
        form.locator('[name="allowCatalog"]').check()
        assert form.locator('[type="submit"]').evaluate("node => node.getBoundingClientRect().height") >= 44
        check("guest-copy-explicit-confirmation", dialog=True)
        form.locator('[type="submit"]').click()
        wait_for_ui(page, "state.job.kind === 'run-guest-preparation' && state.job.busy && !runGuestPreparationSubmission")
        assert form.locator('[name="allowCatalog"]').is_disabled()
        assert api.guest_items[-1]["allowCatalog"] is True
        interrupted_operation = api.guest_items[-1]["operationId"]
        interrupted_target = api.guest_items[-1]["profileId"]
        page.locator('#dialogClose').click()
        api.publish_guest()
        api.finish_guest(pending=True)
        api.runs = []
        page.evaluate("tick(true)")
        wait_for_ui(page, "!pendingRunGuestPreparation && document.querySelector('[data-run-guest-resume]:enabled')")
        card = page.locator('[data-run-guest-operation="' + interrupted_operation + '"]')
        assert "Файлы созданы. Подготовка Minecraft не завершена." in card.inner_text()
        assert card.locator('[data-run-guest-play]').count() == 0
        assert card.locator('img,script').count() == 0
        assert page.evaluate("state.active") == PROFILE_IDS[0]
        card.scroll_into_view_if_needed()
        check("guest-published-copy-not-ready")
        screenshot("guest-interrupted")

        mutations_before_reload = [row for row in api.actions if row.get("action") in {"startRunGuestPreparation", "resumeRunGuestPreparation", "play"}]
        page.reload()
        wait_for_ui(page, "typeof state !== 'undefined' && state && window.ExperienceUI")
        open_archived_panel(page, "snapshots")
        wait_for_ui(page, "document.querySelector('[data-run-guest-resume]:enabled')")
        assert page.locator('.run-snapshot-card').count() == 0
        assert [row for row in api.actions if row.get("action") in {"startRunGuestPreparation", "resumeRunGuestPreparation", "play"}] == mutations_before_reload
        check("guest-reload-does-not-resume")
        page.locator('[data-run-guest-resume="' + interrupted_operation + '"]').click()
        wait_for_ui(page, "state.job.busy && state.job.kind === 'run-guest-preparation' && !runGuestPreparationSubmission")
        assert {"action": "resumeRunGuestPreparation", "operationId": interrupted_operation} in api.actions
        assert api.guest_items[-1]["allowCatalog"] is True
        check("guest-explicit-resume")
        page.locator('[data-download-cancel]').click()
        wait_for_ui(page, "state.job.cancelRequested === true")
        assert {"action": "cancelRunGuestPreparation", "operationId": interrupted_operation} in api.actions
        api.finish_guest(cancelled=True)
        page.evaluate("tick(true)")
        wait_for_ui(page, "!state.job.busy && !pendingRunGuestPreparation")
        assert any(row["id"] == interrupted_target for row in api.new_profiles)
        assert page.locator('[data-run-guest-play="' + interrupted_operation + '"]').count() == 0
        check("guest-cancel-preserves-published-copy")

        guest_search(empty=True)
        page.locator('[data-run-guest-copy]').click()
        form = page.locator('#runGuestCopyForm')
        assert not form.locator('[name="allowCatalog"]').is_checked()
        form.locator('[name="copyName"]').fill("Готовая гостевая сборка")
        form.locator('[type="submit"]').click()
        wait_for_ui(page, "state.job.busy && state.job.kind === 'run-guest-preparation' && !runGuestPreparationSubmission")
        ready_item = api.publish_guest()
        ready_operation, ready_target = ready_item["operationId"], ready_item["profileId"]
        page.locator('#dialogClose').click()
        api.finish_guest()
        api.runs = []
        page.evaluate("tick(true)")
        wait_for_ui(page, "id => !pendingRunGuestPreparation && document.querySelector('[data-run-guest-play=\"' + id + '\"]:enabled')", arg=ready_operation)
        assert page.evaluate("state.active") == PROFILE_IDS[0]
        assert not any(row.get("action") == "play" for row in api.actions[guest_start:])
        check("guest-prepared-without-auto-launch")
        screenshot("guest-ready")
        page.locator('[data-run-guest-play="' + ready_operation + '"]').click()
        wait_for_ui(page, "!playSubmission && !state.job.busy && !pendingPlayJob")
        guarded_plays = [row for row in api.actions[guest_start:] if row.get("action") == "play"]
        assert guarded_plays == [{"action": "play", "id": ready_target, "allowWithoutSteam": False, "guestPreparationId": ready_operation}]
        assert page.evaluate("state.active") == PROFILE_IDS[0]
        assert page.evaluate("view") == "friends"
        check("guest-explicit-guarded-play")

        api.guest_available = False
        guest_search(empty=True)
        assert page.locator('[data-run-guest-copy]').count() == 0
        assert page.locator('[data-run-search-copy]').count() == 1
        check("guest-unsupported-keeps-legacy-copy", dialog=True)
        page.locator('#dialogClose').click()
        api.development = False
        page.evaluate("refresh()")
        wait_for_ui(page, "state.buildProfile === 'stable'")
        assert page.locator('.run-guest-preparations').count() == 0
        check("guest-stable-hidden")

        # M1j is read-only observation in the existing run cards. The fixture
        # proves UI composition and freshness; it never launches Minecraft.
        world_start = len(api.actions)
        api.development = True
        api.world_enabled = True
        api.runs = [captured(0, runtime=guest_runtime),
                    captured(1, profile=PROFILE_IDS[0], runtime=guest_runtime)]
        api.job.update(id="", kind="", busy=False, ok=True, message="", cancelRequested=False,
                       gameRunning=True, localGameRunning=True, runningProfiles=[PROFILE_IDS[0]])

        def world_item(index, state="open", session=None):
            row = api.runs[index]
            return {"runId": row["runId"], "profileId": row["profile"], "slot": row["slot"],
                    "snapshotId": row["snapshotId"], "state": state,
                    "worldSessionId": (session or str(index + 8) * 32) if state == "open" else None}

        def world_states(first="open", second="menu", session=None):
            api.world_payload = {"format": "BlockHarborWorldObservations/1",
                                 "items": [world_item(0, first, session), world_item(1, second)]}

        def world_state(index=0):
            return page.locator('[data-run-world="' + RUN_IDS[index] + '"]').get_attribute("data-world-state")

        def hold_world_poll():
            settle(page)
            wait_for_ui(page, "!activePoll")
            api.hold_world_job = True
            page.evaluate("window.__worldHeldStarted = performance.now(); void tick(true)")
            deadline = time.monotonic() + 10
            while api.held_world_job is None and time.monotonic() < deadline:
                page.wait_for_timeout(20)
            assert api.held_world_job is not None
            wait_for_ui(page, "window.__pendingRequests === 1 && activePoll")

        def release_world_poll(*, failure=False):
            route, payload = api.held_world_job
            api.held_world_job = None
            api.hold_world_job = False
            if failure:
                route.fulfill(status=503, json={"error": "Устаревший ответ наблюдения."})
            else:
                route.fulfill(json=payload)
            wait_for_ui(page, "window.__pendingRequests === 0 && !activePoll")

        world_states("menu", "open")
        page.evaluate("refresh()")
        wait_for_ui(page, "document.querySelectorAll('[data-run-world]').length === 2")
        assert world_state(0) == "menu" and world_state(1) == "open"
        assert page.locator('[data-run-world]').all_inner_texts() == ["Локальный мир: меню игры", "Локальный мир открыт"]
        assert not any(value in page.locator('.run-snapshots').inner_text() for value in ("8" * 32, "9" * 32))
        assert page.locator('[data-run-snapshot-copy]').count() == 2
        page.locator('.run-snapshot-card').first.scroll_into_view_if_needed()
        check("world-menu-and-independent-slots")
        screenshot("world-slots")

        page.locator('.notification-bell').click()
        wait_for_ui(page, "document.querySelector('#dialog').open")
        settle(page)
        page.locator('#dialogClose').focus()
        page.evaluate("window.__worldCardBefore = document.querySelector('.run-snapshot-card'); "
                      "window.__worldFocusBefore = document.activeElement; window.__worldActiveBefore = state.active")
        world_states("open", "closed")
        reads_before = api.world_job_reads
        page.evaluate("tick(true)")
        assert api.world_job_reads > reads_before
        assert world_state(0) == "open" and world_state(1) == "closed"
        assert page.evaluate("document.querySelector('.run-snapshot-card') === window.__worldCardBefore && "
                             "document.activeElement === window.__worldFocusBefore && state.active === window.__worldActiveBefore")
        assert page.evaluate("view") == "friends"
        check("world-job-poll-preserves-card-dialog-focus", dialog=True)
        page.locator('#dialogClose').click()

        world_states("closed", "unavailable")
        page.evaluate("tick(true)")
        assert world_state(0) == "closed" and world_state(1) == "unavailable"
        check("world-explicit-close-and-unavailable")
        world_states("open", "menu", session="7" * 32)
        page.evaluate("tick(true)")
        assert world_state(0) == "open"
        assert page.evaluate("runWorldObservationLease.items.get('" + RUN_IDS[0] + "').worldSessionId") == "7" * 32
        assert "7" * 32 not in page.locator('[data-run-world]').first.inner_text()
        check("world-reopened-session")

        api.world_payload["items"][0]["snapshotId"] = "0" * 64
        page.evaluate("tick(true)")
        assert world_state(0) == "unavailable" and world_state(1) == "menu"
        check("world-mismatched-snapshot-is-unavailable")
        world_states()
        api.runs[1]["runtime"] = captured(1)["runtime"]
        api.world_payload["items"][1] = world_item(1)
        page.evaluate("refresh()")
        assert world_state(1) == "unavailable"
        check("world-fabric-cannot-confirm-neoforge")
        api.runs[1]["runtime"] = guest_runtime
        world_states()
        api.world_payload["items"][0]["worldName"] = 'WORLD_SECRET_<img src=x onerror="alert(1)">'
        page.evaluate("refresh()")
        assert page.locator('[data-world-state="unavailable"]').count() == 2
        assert "WORLD_SECRET_" not in page.locator('.run-snapshots').inner_text()
        assert page.locator('[data-run-world] img, [data-run-world] script').count() == 0
        assert page.locator('[data-run-snapshot-copy]:enabled').count() == 2
        check("world-extra-private-field-is-rejected")

        world_states()
        page.evaluate("tick(true)")
        assert world_state() == "open"
        api.world_include = False
        page.evaluate("tick(true)")
        assert page.locator('[data-world-state="unavailable"]').count() == 2
        check("world-missing-current-payload-clears-proof")
        api.world_include = True
        page.evaluate("tick(true)")
        assert world_state() == "open"
        api.world_include = False
        page.evaluate("refresh()")
        assert page.locator('[data-world-state="unavailable"]').count() == 2
        check("world-missing-full-state-clears-proof")
        api.world_include = True
        page.evaluate("tick(true)")
        assert world_state() == "open"
        api.world_job_error = True
        page.evaluate("tick(true)")
        assert world_state() == "unavailable"
        check("world-current-request-failure-clears-proof")
        api.world_job_error = False

        page.evaluate("tick(true)")
        assert world_state() == "open"
        hold_world_poll()
        wait_for_ui(page, "performance.now() - window.__worldHeldStarted >= 5050 && "
                    "document.querySelector('[data-run-world]').dataset.worldState === 'unavailable'", timeout=10000)
        check("world-stalled-heartbeat-expires", pending_world_job=True)
        release_world_poll()
        assert world_state() == "unavailable"
        check("world-late-response-does-not-renew-proof")

        page.evaluate("tick(true)")
        assert world_state() == "open"
        hold_world_poll()
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        assert world_state() == "unavailable"
        check("world-focus-invalidates-in-flight-proof", pending_world_job=True)
        world_states("closed", "menu")
        page.evaluate("refresh()")
        assert world_state() == "closed"
        check("world-fresh-state-overtakes-held-job", pending_world_job=True)
        release_world_poll()
        assert world_state() == "closed"
        check("world-old-job-cannot-reopen-world")

        world_states()
        page.evaluate("tick(true)")
        hold_world_poll()
        page.evaluate("refresh()")
        assert world_state() == "open"
        release_world_poll(failure=True)
        assert world_state() == "open"
        assert "Устаревший ответ наблюдения." not in page.locator('#notice').inner_text()
        check("world-late-failure-preserves-fresh-proof")

        for language, direction in (("en", "ltr"), ("ar", "rtl"), ("ru", "ltr")):
            api.world_language = language
            page.evaluate("refresh()")
            assert page.locator('html').get_attribute('lang') == language
            assert page.locator('html').get_attribute('dir') == direction
            assert world_state() == "open"
            expected = {"en": "Local world is open", "ar": "العالم المحلي مفتوح", "ru": "Локальный мир открыт"}[language]
            assert page.locator('[data-run-world]').first.inner_text() == expected
            check("world-live-language-" + language)
        screenshot("world-observation")

        # M1n uses the same bounded world receipt and existing status line.
        # These are deterministic API fixtures, not a game/server reload.
        api.world_resources_enabled = True

        def resource_states(first="applied", second="pending", generation=1):
            items = [world_item(0), world_item(1)]
            for item, status in zip(items, (first, second)):
                item["appliedResources"] = {"status": status,
                                            "generation": None if status == "unavailable" else generation}
            api.world_payload = {"format": "BlockHarborWorldObservations/2", "items": items}

        def resource_state(index=0):
            return page.locator('[data-run-world="' + RUN_IDS[index] + '"]').get_attribute("data-resource-state")

        resource_states()
        page.evaluate("refresh()")
        assert resource_state(0) == "applied" and resource_state(1) == "pending"
        assert page.locator('[data-run-world]').first.inner_text().endswith("Ресурсы мира применены")
        check("resource-independent-slots")

        page.locator('.notification-bell').click()
        wait_for_ui(page, "document.querySelector('#dialog').open")
        page.locator('#dialogClose').focus()
        page.evaluate("window.__resourceCardBefore = document.querySelector('.run-snapshot-card'); "
                      "window.__resourceFocusBefore = document.activeElement")
        resource_states("pending", "applied", generation=2)
        page.evaluate("tick(true)")
        assert resource_state(0) == "pending" and resource_state(1) == "applied"
        assert page.evaluate("document.querySelector('.run-snapshot-card') === window.__resourceCardBefore && "
                             "document.activeElement === window.__resourceFocusBefore")
        check("resource-pending-preserves-card-dialog-focus", dialog=True)
        page.locator('#dialogClose').click()

        resource_states("applied", "pending", generation=3)
        page.evaluate("tick(true)")
        hold_world_poll()
        resource_states("failed", "unavailable", generation=4)
        page.evaluate("refresh()")
        assert resource_state() == "failed"
        check("resource-failed-replaces-applied", pending_world_job=True)
        release_world_poll()
        assert resource_state() == "failed" and resource_state(1) == "unavailable"
        check("resource-late-applied-cannot-replace-failed")

        resource_states(generation=5)
        api.world_payload["items"][0]["appliedResources"]["worldPath"] = 'SECRET_<img src=x onerror="alert(1)">'
        page.evaluate("tick(true)")
        assert world_state() == "unavailable" and resource_state() is None
        assert "SECRET_" not in page.locator('.run-snapshots').inner_text()
        assert page.locator('[data-run-world] img, [data-run-world] script').count() == 0
        check("resource-malformed-private-payload-clears-proof")

        resource_states(generation=6)
        for language, direction, expected in (
                ("en", "ltr", "World resources applied"),
                ("ar", "rtl", "تم تطبيق موارد العالم"),
                ("ru", "ltr", "Ресурсы мира применены")):
            api.world_language = language
            page.evaluate("refresh()")
            assert page.locator('html').get_attribute('lang') == language
            assert page.locator('html').get_attribute('dir') == direction
            assert resource_state() == "applied"
            assert page.locator('[data-run-world]').first.inner_text().endswith(expected)
            assert not any(token in page.locator('[data-run-world]').first.inner_text()
                           for token in ("generation", "8" * 32, "9" * 32))
            check("resource-live-language-" + language)
        screenshot("resource-observation")

        # M1o is a bounded participating-input summary, not a resource-winner
        # inventory. The real producer/consumer path has its own Java gate.
        api.world_inputs_enabled = True

        def input_states(first="applied", second="applied", generation=7, known=2, unknown=2,
                         available=True):
            items = [world_item(0), world_item(1)]
            for index, (item, status) in enumerate(zip(items, (first, second))):
                observed = index == 0 and available and status == "applied"
                item["appliedResources"] = {
                    "status": status, "generation": None if status == "unavailable" else generation,
                    "selectedInputs": {"status": "observed" if observed else "unavailable",
                                       "verifiedCount": known if observed else None,
                                       "unverifiedPackCount": unknown if observed else None,
                                       "digest": "d" * 64 if observed else None}}
            api.world_payload = {"format": "BlockHarborWorldObservations/3", "items": items}

        def input_state(index=0):
            return page.locator('[data-run-world="' + RUN_IDS[index] + '"]').get_attribute("data-selected-input-state")

        def input_text(index=0):
            return page.locator('[data-run-world="' + RUN_IDS[index] + '"]').inner_text()

        input_states()
        page.evaluate("refresh()")
        assert input_state(0) == "observed" and input_state(1) == "unavailable"
        assert resource_state(0) == resource_state(1) == "applied"
        assert "Подтверждено сохранённых ZIP: 2" in input_text()
        assert "Пакетов с неподтверждённым источником: 2" in input_text()
        assert "Источники пакетов не подтверждены" in input_text(1)
        assert "d" * 64 not in page.locator('.run-snapshots').inner_text()
        check("inputs-independent-slots-and-unknown-sources")

        page.locator('.notification-bell').click()
        wait_for_ui(page, "document.querySelector('#dialog').open")
        page.locator('#dialogClose').focus()
        page.evaluate("window.__inputCardBefore = document.querySelector('.run-snapshot-card'); "
                      "window.__inputFocusBefore = document.activeElement")
        input_states(generation=8, known=0, unknown=4)
        page.evaluate("tick(true)")
        assert "Подтверждено сохранённых ZIP: 0" in input_text()
        assert "Пакетов с неподтверждённым источником: 4" in input_text()
        assert page.evaluate("document.querySelector('.run-snapshot-card') === window.__inputCardBefore && "
                             "document.activeElement === window.__inputFocusBefore")
        check("inputs-zero-qualified-and-dialog-focus-preserved", dialog=True)
        page.locator('#dialogClose').click()

        input_states(first="pending", generation=9)
        page.evaluate("tick(true)")
        assert input_state() is None and resource_state() == "pending"
        assert "ZIP" not in input_text()
        check("inputs-pending-clears-earlier-proof")

        input_states(generation=10)
        page.evaluate("tick(true)")
        hold_world_poll()
        input_states(first="failed", generation=11)
        page.evaluate("refresh()")
        assert input_state() is None and resource_state() == "failed"
        check("inputs-failed-clears-earlier-proof", pending_world_job=True)
        release_world_poll()
        assert input_state() is None and resource_state() == "failed"
        assert "ZIP" not in input_text()
        check("inputs-late-positive-cannot-replace-failure")

        input_states(generation=12)
        api.world_payload["items"][0]["appliedResources"]["selectedInputs"]["indices"] = [1, 0]
        page.evaluate("tick(true)")
        assert world_state() == "unavailable" and input_state() is None
        assert "indices" not in input_text()
        check("inputs-private-fields-rejected")

        input_states(generation=13)
        api.world_payload["items"][0]["snapshotId"] = "0" * 64
        page.evaluate("tick(true)")
        assert input_state(0) is None and input_state(1) == "unavailable"
        assert world_state(0) == "unavailable" and world_state(1) == "open"
        check("inputs-mismatched-snapshot-cannot-borrow-proof")

        input_states(generation=14, available=False)
        page.evaluate("tick(true)")
        assert input_state() == "unavailable" and resource_state() == "applied"
        assert "Источники пакетов не подтверждены" in input_text()
        check("inputs-unavailable-preserves-applied")

        input_states(generation=15)
        page.evaluate("tick(true)")
        hold_world_poll()
        wait_for_ui(page, "performance.now() - window.__worldHeldStarted >= 5050 && "
                    "document.querySelector('[data-run-world]').dataset.worldState === 'unavailable'", timeout=10000)
        assert input_state() is None and "ZIP" not in input_text()
        check("inputs-stalled-heartbeat-expires", pending_world_job=True)
        release_world_poll()
        assert input_state() is None
        check("inputs-late-expired-proof-stays-hidden")

        input_states(generation=16)
        for language, direction, expected in (
                ("en", "ltr", "Verified retained ZIPs: 2"),
                ("ar", "rtl", "ملفات ZIP المحفوظة المؤكدة: 2"),
                ("ru", "ltr", "Подтверждено сохранённых ZIP: 2")):
            api.world_language = language
            page.evaluate("refresh()")
            assert page.locator('html').get_attribute('lang') == language
            assert page.locator('html').get_attribute('dir') == direction
            assert input_state() == "observed" and expected in input_text()
            assert not any(token in input_text() for token in ("d" * 64, "indices", "generation", "{count}"))
            check("inputs-live-language-" + language)
        screenshot("retained-input-observation")
        # SERVER consumer status shares the world lease, with an independent
        # configuration generation. This UI fixture does not execute FML.
        api.world_config_enabled = True

        def config_states(first="observed", second="unavailable", generation=2, resource="applied"):
            input_states(first=resource, second="applied", generation=18)
            api.world_payload["format"] = "BlockHarborWorldObservations/4"
            for item, status in zip(api.world_payload["items"], (first, second)):
                item["serverConfig"] = {"status": status,
                    "generation": generation if status == "observed" else None,
                    "digest": "f" * 64 if status == "observed" else None}

        def config_state(index=0):
            return page.locator('[data-run-world="' + RUN_IDS[index] + '"]').get_attribute("data-server-config-state")

        config_states()
        page.evaluate("refresh()")
        assert config_state(0) == "observed" and config_state(1) == "unavailable"
        assert "Серверные настройки NeoForge приняты" in input_text()
        assert "Серверные настройки NeoForge не подтверждены" in input_text(1)
        assert "f" * 64 not in page.locator('.run-snapshots').inner_text()
        check("server-config-independent-slots")

        page.locator('.notification-bell').click()
        wait_for_ui(page, "document.querySelector('#dialog').open")
        page.locator('#dialogClose').focus()
        page.evaluate("window.__configCardBefore = document.querySelector('.run-snapshot-card'); "
                      "window.__configFocusBefore = document.activeElement")
        config_states(generation=3, resource="pending")
        page.evaluate("tick(true)")
        assert config_state() == "observed" and resource_state() == "pending"
        assert page.evaluate("document.querySelector('.run-snapshot-card') === window.__configCardBefore && "
                             "document.activeElement === window.__configFocusBefore")
        check("server-config-resource-independence-and-focus", dialog=True)
        page.locator('#dialogClose').click()

        config_states(first="unavailable")
        page.evaluate("tick(true)")
        assert config_state() == "unavailable" and resource_state() == "applied"
        check("server-config-unavailable-preserves-resources")

        config_states(generation=4)
        page.evaluate("tick(true)")
        hold_world_poll()
        config_states(first="unavailable")
        page.evaluate("refresh()")
        assert config_state() == "unavailable"
        release_world_poll()
        assert config_state() == "unavailable"
        check("server-config-late-proof-cannot-restore")

        config_states(generation=5)
        api.world_payload["items"][0]["serverConfig"]["values"] = {"permissionHandler": "PRIVATE_SERVER_CONFIG"}
        page.evaluate("tick(true)")
        assert world_state() == "unavailable" and config_state() is None
        assert "PRIVATE_SERVER_CONFIG" not in page.locator('.run-snapshots').inner_text()
        check("server-config-private-values-rejected")

        config_states(generation=6)
        api.world_payload["items"][0]["snapshotId"] = "0" * 64
        page.evaluate("tick(true)")
        assert config_state(0) is None and config_state(1) == "unavailable"
        check("server-config-wrong-snapshot-cannot-borrow")

        config_states(generation=7)
        page.evaluate("tick(true)")
        item = api.world_payload["items"][0]
        item.update(state="closed", worldSessionId=None,
                    serverConfig={"status": "unavailable", "generation": None, "digest": None},
                    appliedResources={"status": "unavailable", "generation": None,
                        "selectedInputs": {"status": "unavailable", "verifiedCount": None,
                                           "unverifiedPackCount": None, "digest": None}})
        page.evaluate("tick(true)")
        assert world_state() == "closed" and config_state() is None
        assert "NeoForge" not in input_text()
        check("server-config-close-clears-proof")

        config_states(generation=8)
        page.evaluate("tick(true)")
        hold_world_poll()
        wait_for_ui(page, "performance.now() - window.__worldHeldStarted >= 5050 && "
                    "document.querySelector('[data-run-world]').dataset.worldState === 'unavailable'", timeout=10000)
        assert config_state() is None
        release_world_poll()
        assert config_state() is None
        check("server-config-stalled-and-expired-proof-hidden")

        config_states(generation=9)
        for language, direction, expected in (
                ("en", "ltr", "NeoForge server settings accepted"),
                ("ar", "rtl", "تم قبول إعدادات خادم NeoForge"),
                ("ru", "ltr", "Серверные настройки NeoForge приняты")):
            api.world_language = language
            page.evaluate("refresh()")
            assert page.locator('html').get_attribute('lang') == language
            assert page.locator('html').get_attribute('dir') == direction
            assert config_state() == "observed" and expected in input_text()
            assert not any(token in input_text() for token in ("f" * 64, "permissionHandler", "generation"))
            check("server-config-live-language-" + language)
        screenshot("server-config-observation")
        # Protocol-only browser fixtures. Actual consumer proofs run in the
        # separate Java gates; UI must never invent them from a prepared row.
        api.world_composition_enabled = True
        for row in api.runs:
            row["execution"] = {"status": "isolated", "scope": "classpath-java-mods",
                                "revisionId": "9" * 64, "fileCount": 410, "byteCount": 123456789}

        def composition_states(first="complete", second="partial", generation=20, partial_resources=True):
            config_states(first="observed", second="observed", generation=7)
            api.world_payload["format"] = "BlockHarborWorldObservations/5"
            for item, status in zip(api.world_payload["items"], (first, second)):
                partial = status == "partial"
                resources_partial = partial and partial_resources
                item["appliedResources"]["generation"] = generation
                item["appliedResources"]["effectiveResources"] = {
                    "status": "partial" if resources_partial else "observed", "digest": "5" * 64,
                    "resourceCount": 0 if resources_partial else 1234, "stackCount": 0 if resources_partial else 1400,
                    "providerCount": 3, "unknownProviders": 1 if resources_partial else 0}
                item["composition"] = {
                    "format": "BlockHarborRunComposition/1",
                    "policy": "minecraft-1.21.1-neoforge-21.1.267-local-v1", "status": status,
                    **{key: item[key] for key in ("runId", "profileId", "slot", "snapshotId", "worldSessionId")},
                    "revisionId": "9" * 64, "sequence": 10 + generation, "digest": "6" * 64,
                    "components": {"execution": "observed", "sharedConfigs": "unavailable" if partial else "observed",
                        "scripts": "not-required", "serverConfig": "observed",
                        "worldResources": "partial" if resources_partial else "observed"},
                    "generations": {"sharedConfigs": None if partial else 3, "scripts": 1,
                        "serverConfig": 7, "worldResources": generation},
                    "reasons": (["configs-unconfirmed"] if partial else []) +
                               (["worldResources-partial"] if resources_partial else []),
                    "shareable": False, "compatibility": "unconfirmed"}

        def composition_state(index=0):
            return page.locator('[data-run-world="' + RUN_IDS[index] + '"]').get_attribute("data-composition-state")

        def effective_state(index=0):
            return page.locator('[data-run-world="' + RUN_IDS[index] + '"]').get_attribute("data-effective-resource-state")

        def assert_current_composition_wording():
            panel_text = page.locator('.run-snapshots').inner_text()
            assert "Результат проверки относится к текущему локальному запуску." in panel_text
            assert "Передача файлов и совместимость для игры с друзьями пока не подтверждены." in panel_text
            assert not any(token in panel_text for token in (
                "Настройки и мир игры пока не закреплены.", "Подтверждено сохранённых ZIP",
                "Пакетов с неподтверждённым источником"))

        composition_states(first="partial", second="complete", generation=19, partial_resources=False)
        page.evaluate("refresh()")
        assert composition_state() == "partial" and composition_state(1) == "complete"
        assert effective_state() == "observed" and effective_state(1) == "observed"
        assert input_state() == "observed"
        assert "Итоговые ресурсы мира подтверждены: 1234" in input_text()
        assert "Состав запуска подтверждён частично: Общие настройки" in input_text()
        assert_current_composition_wording()
        check("composition-observed-resources-do-not-inherit-legacy-unknowns")

        composition_states()
        page.evaluate("refresh()")
        assert composition_state() == "complete" and composition_state(1) == "partial"
        assert effective_state() == "observed" and effective_state(1) == "partial"
        assert "Состав запуска подтверждён" in input_text()
        assert "В ресурсах мира есть неподтверждённые источники" in input_text(1)
        assert_current_composition_wording()
        assert not any(token in page.locator('.run-snapshots').inner_text() for token in
                       ("5" * 64, "6" * 64, "configs-unconfirmed", "worldResources-partial"))
        check("composition-independent-complete-partial-slots")

        page.locator('.notification-bell').click()
        wait_for_ui(page, "document.querySelector('#dialog').open")
        page.locator('#dialogClose').focus()
        page.evaluate("window.__compositionCard = document.querySelector('.run-snapshot-card'); "
                      "window.__compositionFocus = document.activeElement")
        composition_states(first="partial", second="complete", generation=21)
        page.evaluate("tick(true)")
        assert composition_state() == "partial" and composition_state(1) == "complete"
        assert page.evaluate("document.querySelector('.run-snapshot-card') === window.__compositionCard && "
                             "document.activeElement === window.__compositionFocus")
        check("composition-generation-change-preserves-focus", dialog=True)
        page.locator('#dialogClose').click()

        composition_states(generation=22)
        api.world_payload["items"][0]["composition"]["revisionId"] = "8" * 64
        page.evaluate("tick(true)")
        assert composition_state() is None and composition_state(1) == "partial"
        check("composition-wrong-revision-cannot-borrow")

        composition_states(generation=23)
        api.world_payload["items"][0]["composition"]["worldSessionId"] = "0" * 32
        page.evaluate("tick(true)")
        assert world_state() == "unavailable" and composition_state() is None
        check("composition-wrong-world-rejected")

        composition_states(generation=24)
        api.world_payload["items"][0]["composition"]["components"]["scripts"] = "unavailable"
        page.evaluate("tick(true)")
        assert composition_state() is None
        check("composition-incomplete-proof-cannot-claim-complete")

        composition_states(generation=25)
        api.world_payload["items"][0]["appliedResources"]["effectiveResources"]["resources"] = ["PRIVATE_RESOURCE_PATH"]
        page.evaluate("tick(true)")
        assert effective_state() is None and composition_state() is None
        assert "PRIVATE_RESOURCE_PATH" not in page.locator('.run-snapshots').inner_text()
        check("composition-private-catalog-rejected")

        composition_states(generation=26)
        page.evaluate("tick(true)")
        hold_world_poll()
        composition_states(first="partial", generation=27)
        page.evaluate("refresh()")
        release_world_poll()
        assert composition_state() == "partial"
        check("composition-late-complete-proof-cannot-restore")

        composition_states(generation=28)
        page.evaluate("tick(true)")
        hold_world_poll()
        wait_for_ui(page, "performance.now() - window.__worldHeldStarted >= 5050 && "
                    "document.querySelector('[data-run-world]').dataset.worldState === 'unavailable'", timeout=10000)
        assert composition_state() is None and effective_state() is None
        release_world_poll()
        assert composition_state() is None
        check("composition-stalled-and-expired-proof-hidden")

        composition_states(generation=29)
        for language, direction, expected, boundary in (
                ("en", "ltr", "Run composition verified", "File transfer and compatibility for playing with friends are not confirmed yet."),
                ("ar", "rtl", "تم تأكيد تكوين التشغيل", "لم يتم تأكيد نقل الملفات والتوافق للعب مع الأصدقاء بعد."),
                ("ru", "ltr", "Состав запуска подтверждён", "Передача файлов и совместимость для игры с друзьями пока не подтверждены.")):
            api.world_language = language
            page.evaluate("refresh()")
            assert page.locator('html').get_attribute('lang') == language
            assert page.locator('html').get_attribute('dir') == direction
            assert composition_state() == "complete" and expected in input_text()
            assert "{count}" not in input_text()
            assert boundary in page.locator('.run-snapshots').inner_text()
            check("composition-live-language-" + language)
        page.locator('[data-run-world="' + RUN_IDS[0] + '"]').scroll_into_view_if_needed()
        screenshot("current-composition-observation")
        world_mutations = [row for row in api.actions[world_start:] if row.get("action") in
                           {"play", "select", "startRunGuestPreparation", "resumeRunGuestPreparation",
                            "createRunSnapshotCopy", "createRunSnapshotSearchCopy", "prepareRunSnapshotCopy"}]
        assert world_mutations == []
        api.development = False
        page.evaluate("refresh()")
        assert page.locator('[data-run-world]').count() == 0
        check("world-stable-hidden")

        return {"case": label, "result": "PASS", "viewport": {"width": width, "height": height},
                "deviceScaleFactor": scale, "checks": checks, "controls": measured, "screenshots": screenshots,
                "copyControls": copy_controls, "copyButtonHeights": copy_button_heights,
                "copyRequests": [row for row in legacy_actions if row.get("action") in ("createRunSnapshotCopy", "cancelRunSnapshotCopy")],
                "copyRecoveryRequests": [row for row in legacy_actions if row.get("action") in ("resumeRunSnapshotCopy", "discardRunSnapshotCopy")],
                "preparationRequests": [row for row in legacy_actions if row.get("action") in ("prepareRunSnapshotCopy", "cancelRunSnapshotPreparation")],
                "candidateRequests": [row for row in legacy_actions if row.get("action") in ("findRunSnapshotCandidates", "cancelRunSnapshotCandidates")],
                "candidateRecheckRequests": [row for row in legacy_actions if row.get("action") in ("recheckRunSnapshotCandidate", "cancelRunSnapshotCandidateRecheck")],
                "candidateRecheckSelections": [row for row in api.actions[recheck_start:legacy_end] if row.get("action") == "select"],
                "candidateRecheckButtonHeights": candidate_heights,
                "compareRequests": [row for row in legacy_actions if row.get("action") == "compareRunSnapshots"],
                "catalogCopyRequests": [row for row in api.actions[catalog_start:shared_start] if row.get("action") in ("createRunSnapshotSearchCopy", "cancelRunSnapshotCopy")],
                "searchCopyRequests": [row for row in api.actions[search_copy_start:shared_start] if row.get("action") in ("createRunSnapshotSearchCopy", "cancelRunSnapshotCopy")],
                "searchCopySearchRequests": [row for row in api.actions[search_copy_start:shared_start] if row.get("action") in ("findRunSnapshotCandidates", "cancelRunSnapshotCandidates")],
                "searchCopySelections": [row for row in api.actions[search_copy_start:shared_start] if row.get("action") == "select"],
                "searchCopyAcknowledgements": copy.deepcopy(api.search_copy_responses),
                "searchCopyControls": search_copy_controls, "searchCopyButtonHeight": search_copy_height,
                "searchCopyNewProfiles": copy.deepcopy(api.new_profiles[search_copy_profiles_before:]),
                "searchCopyExpectedErrors": earlier_expected_errors[len(legacy_expected_errors):],
                "sharedInputRequests": [row for row in api.actions[shared_start:] if row.get("action") in ("getRunSharedInputs", "saveRunSharedInputs")],
                "sharedInputSelections": copy.deepcopy(api.shared_input_choices),
                "sharedInputExpectedErrors": api.expected_errors[len(earlier_expected_errors):],
                "sharedDatapackChecks": [phase for phase in checks if phase.startswith("datapacks-")],
                "sharedDatapackRequests": [row for row in api.actions[datapack_start:datapack_end] if row.get("action") in
                    {"getRunSharedInputs", "saveRunSharedInputs"}],
                "sharedDatapackMutations": datapack_mutations,
                "guestPreparationRequests": [row for row in api.actions[guest_start:] if row.get("action") in
                    {"startRunGuestPreparation", "resumeRunGuestPreparation", "cancelRunGuestPreparation", "select", "play"}],
                "guestPreparations": copy.deepcopy(api.guest_items),
                "worldObservationChecks": [phase for phase in checks if phase.startswith("world-")],
                "resourceObservationChecks": [phase for phase in checks if phase.startswith("resource-")],
                "selectedInputObservationChecks": [phase for phase in checks if phase.startswith("inputs-")],
                "serverConfigObservationChecks": [phase for phase in checks if phase.startswith("server-config-")],
                "compositionObservationChecks": [phase for phase in checks if phase.startswith("composition-")],
                "worldObservationJobReads": api.world_job_reads,
                "worldObservationMutations": world_mutations,
                "expectedErrors": legacy_expected_errors}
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
    report = {"coverage": "Archived controls mounted in a test-only host after checking the hidden route. Production Development UI and CSP with local deterministic API fixtures; "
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
