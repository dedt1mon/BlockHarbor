"""Authenticated local M3 actions; controlled service, real App/jobs/M2 search.

The production factory is inspected without starting its native process. These
cases do not authenticate a Steam peer, start Minecraft or claim a world join.
"""
import ast
import copy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

import main
from launcher import e4steam, game, lifecycle, localization, product, room_content, room_exchange, room_source, room_transport, run_preparation, skin_network, system_messages
from test_run_candidate_recheck import CandidateFixture


BUILD = "1234567890abcdef1234567890abcdef12345678"
PEER, ROOM, OFFER, TARGET, RUN = (char * 32 for char in "abcde")
HASH = "1" * 64


def composition():
    return {"status": "complete", "components": {"execution": "observed", "sharedConfigs": "observed",
        "scripts": "not-required", "serverConfig": "observed", "worldResources": "observed"}}


class ControlledService:
    """An explicit private injection; there is no provider selection API."""
    def __init__(self, app):
        self.app, self.calls, self.manifest = app, [], None
        self.cancelled = False
        self.gate, self.entered = threading.Event(), threading.Event()
        self.block_receive = False
        self.value = {"format": room_exchange.FORMAT,
            "capability": {"available": True, "provider": "authenticated-fixture", "reason": None, "liveSteam": "NOT_RUN"},
            "peers": [{"id": PEER, "name": "Controlled peer", "available": True}],
            "rooms": [], "offers": [], "receives": []}

    def record(self, method, *args, **kwargs):
        if self.app.lock._is_owned():
            raise AssertionError("Network-capable service call was made under App.lock")
        self.calls.append((method, args, kwargs))

    def cached_state(self):
        return copy.deepcopy(self.value)

    def preview_host(self, run_id, snapshot_id):
        self.record("preview", run_id, snapshot_id)
        return {"previewId": ROOM, "revision": 1, "label": "Selected source", "fileCount": 1, "byteCount": 3,
            "peerFileCount": 1, "executableCount": 1, "composition": composition(),
            "files": [{"contentId": HASH, "path": "mods/selected.jar", "kind": "mod", "size": 3}]}

    def grant(self, preview_id, revision, peer_id, *, content_ids):
        self.record("grant", preview_id, revision, peer_id, content_ids=content_ids)
        if set(content_ids) - {HASH}:
            raise ValueError("Files were not selected")
        return OFFER

    def revoke(self, offer_id, revision):
        self.record("revoke", offer_id, revision)

    def fetch_offer(self, peer_id, room_id, revision):
        self.record("fetch", peer_id, room_id, revision)

    def accept(self, offer_id, revision, *, allow_executable, allow_catalog):
        self.record("accept", offer_id, revision, allow_executable=allow_executable, allow_catalog=allow_catalog)
        return TARGET

    def refresh(self):
        self.record("refresh")

    def receive(self, target_id, *, status):
        self.record("receive", target_id)
        self.entered.set()
        while self.block_receive and not self.gate.wait(.01):
            lifecycle.check()
        lifecycle.check()
        return target_id

    def resume(self, target_id, *, status):
        self.record("resume", target_id)
        return self.receive(target_id, status=status)

    def cancel(self, target_id):
        self.record("cancel", target_id)
        self.cancelled = True

    def resolve_received_target(self, target_id, revision):
        if target_id != TARGET or revision != 1 or self.manifest is None or self.cancelled:
            raise ValueError("Received target is unavailable")
        return copy.deepcopy(self.manifest)

    def close(self, timeout=2):
        self.gate.set()


class RoomExchangeApiTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(product, "DEVELOPMENT_FRIENDS_ENABLED", True))
        self.enterContext(patch.object(product, "_identity", product.make_identity("development", BUILD)))
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.root), "XDG_DATA_HOME": str(self.root)}))
        self.app = main.App(self.root / "development")
        self.service = ControlledService(self.app)
        self.server = main.Server(("127.0.0.1", 0), main.Handler)
        self.server.app = self.app
        self.thread = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=.01), daemon=True)
        self.thread.start()
        self.addCleanup(self.close)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.opener = build_opener(ProxyHandler({}))
        for name in ("install", "launch", "launch_local"):
            self.enterContext(patch.object(game, name, side_effect=AssertionError("M3 API cannot start the game")))

    def close(self):
        self.service.gate.set()
        self.app.close(timeout=3)
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def call(self, path="/api/action", data=None, *, auth=True, origin=None):
        headers = {"Authorization": "Bearer " + self.app.token} if auth else {}
        if origin:
            headers["Origin"] = origin
        if data is not None:
            data = json.dumps(data).encode()
            headers["Content-Type"] = "application/json"
        with self.opener.open(Request(self.base + path, data=data, headers=headers), timeout=3) as response:
            return json.loads(response.read())

    def use_service(self):
        self.app.room_exchange = self.service

    def action(self, name, **params):
        return self.call(data={"action": name, **params})

    def wait_job(self, reply):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            value = self.app.job_snapshot()
            if value["id"] == reply["job"] and not value["busy"]:
                return value
            time.sleep(.01)
        self.fail("Owned room exchange job did not finish")

    def source_fixture(self):
        self.use_service()
        fixture = CandidateFixture(self.app.store)
        self.service.manifest = fixture.manifest
        return fixture

    def search(self):
        value = self.wait_job(self.action("roomExchangeSearch", targetId=TARGET, revision=1))
        self.assertTrue(value["ok"], value)
        return value

    def test_http_guard_precedes_service_creation_and_rejects_queries(self):
        with patch.object(self.app, "room_exchange_service", side_effect=AssertionError("must not construct")) as create:
            for path, data, opts in [
                ("/api/room-exchange", None, {"auth": False}),
                ("/api/room-exchange", None, {"origin": "https://foreign.example"}),
                ("/api/action", {"action": "roomExchangeRefresh"}, {"auth": False}),
                ("/api/action", {"action": "roomExchangeRefresh"}, {"origin": "https://foreign.example"}),
                ("/api/room-exchange?provider=steam", None, {}),
            ]:
                with self.subTest(path=path, opts=opts), self.assertRaises(HTTPError) as raised:
                    self.call(path, data, **opts)
                self.assertIn(raised.exception.code, (400, 403))
            create.assert_not_called()

    def test_production_state_is_network_free_and_cannot_start_from_environment(self):
        transport = room_transport.create_transport()
        try:
            expected = transport.capability()
        finally:
            transport.close()
        with patch.object(room_transport.RoomTransport, "start", side_effect=AssertionError("No network on state")), \
                patch.object(room_transport.RoomTransport, "poll", side_effect=AssertionError("No network on state")), \
                patch.object(subprocess, "Popen", side_effect=AssertionError("No native process on state")), \
                patch.dict(os.environ, {"BLOCKHARBOR_ROOM_PROVIDER": "authenticated-fixture"}):
            result = self.call("/api/room-exchange")
            self.assertEqual(result["capability"], expected)
            self.assertIs(result["capability"]["available"], False)
            self.assertEqual(result["capability"]["liveSteam"], "NOT_RUN")
            self.assertEqual([result[name] for name in ("peers", "rooms", "offers", "receives")], [[], [], [], []])
            self.assertEqual(self.app.ui_job_snapshot(include_activity=False)["roomExchange"], result)
            self.assertEqual(self.app.state()["roomExchange"], result)
        self.assertEqual(self.app.coordinator.active_runs(), [])

    def test_native_capability_requires_explicit_job_and_never_implies_a_participant(self):
        self.use_service()
        self.service.value.update(peers=[], rooms=[], offers=[], receives=[])
        self.service.value["capability"] = {"available": False, "provider": "steam-native-480",
                                             "reason": "not-started", "liveSteam": "NOT_RUN"}
        initial = self.call("/api/room-exchange")
        self.assertEqual(initial["capability"]["reason"], "not-started")
        self.assertEqual(self.service.calls, [])

        def connect():
            self.service.record("refresh")
            self.service.value["capability"].update(available=True, reason=None)

        with patch.object(self.service, "refresh", side_effect=connect):
            result = self.wait_job(self.action("roomExchangeRefresh"))
        self.assertTrue(result["ok"])
        current = self.call("/api/room-exchange")
        self.assertEqual(current["capability"], {"available": True, "provider": "steam-native-480",
                                                 "reason": None, "liveSteam": "NOT_RUN"})
        self.assertEqual([current[name] for name in ("peers", "rooms", "offers", "receives")], [[], [], [], []])
        self.assertEqual([call[0] for call in self.service.calls], ["refresh"])
        self.assertEqual(self.app.coordinator.active_runs(), [])
        for reason in ("steam-client-not-running", "login-required", "initialization-failed", "disconnected",
                       "helper-missing", "unsupported-platform", "integrity-error"):
            self.service.value["capability"].update(available=False, reason=reason)
            self.assertEqual(self.call("/api/room-exchange")["capability"]["reason"], reason)
        self.assertEqual([call[0] for call in self.service.calls], ["refresh"])

    def test_stable_and_malformed_requests_cannot_create_the_service(self):
        with patch.object(self.app, "room_exchange_service", side_effect=AssertionError("must not construct")) as create:
            invalid = [
                ("roomExchangeRefresh", {"provider": "fixture"}),
                ("roomExchangeAccept", {"offerId": OFFER, "revision": True, "allowExecutable": True, "allowCatalog": False}),
                ("roomExchangeAccept", {"offerId": OFFER, "revision": 1, "allowExecutable": 1, "allowCatalog": False}),
                ("roomExchangeGrant", {"previewId": ROOM, "revision": 1, "peerId": "76561198000000001", "contentIds": []}),
                ("roomExchangeGrant", {"previewId": ROOM, "revision": 1, "peerId": PEER, "contentIds": [HASH, HASH]}),
                ("roomExchangeGrant", {"previewId": ROOM, "revision": 1, "peerId": PEER, "contentIds": "../private"}),
                ("roomExchangeReceive", {"targetId": TARGET, "manifest": {}}),
                ("roomExchangeSearch", {"targetId": TARGET, "revision": 2**53}),
                ("roomExchangePrepare", {"targetId": TARGET, "revision": 1, "mode": "copy", "searchJob": "1" * 10, "name": "Copy", "allowCatalog": True}),
                ("roomExchangePrepare", {"targetId": TARGET, "revision": 1, "mode": "copy", "searchJob": "1" * 10, "name": "bad\nname"}),
            ]
            for name, params in invalid:
                with self.subTest(name=name, params=params), self.assertRaises(ValueError):
                    self.app.room_exchange_action(name, params)
            with patch.object(self.app, "run_snapshots", None), self.assertRaises(ValueError):
                self.app.room_exchange_action("roomExchangeRefresh", {})
            create.assert_not_called()

    def test_actions_forward_only_bound_ids_explicit_subset_and_exact_consent_outside_app_lock(self):
        self.use_service()
        preview = self.action("roomExchangePreviewHost", runId=RUN, snapshotId=HASH)
        self.assertEqual(preview, room_exchange.validate_preview(preview))
        self.assertEqual(self.action("roomExchangeGrant", previewId=ROOM, revision=1, peerId=PEER, contentIds=[HASH])["itemId"], OFFER)
        self.action("roomExchangeGetOffer", peerId=PEER, roomId=ROOM, revision=1)
        self.assertEqual(self.action("roomExchangeAccept", offerId=OFFER, revision=1, allowExecutable=False, allowCatalog=False)["itemId"], TARGET)
        self.action("roomExchangeRevoke", offerId=OFFER, revision=1)
        self.assertEqual(self.service.calls, [
            ("preview", (RUN, HASH), {}), ("grant", (ROOM, 1, PEER), {"content_ids": (HASH,)}),
            ("fetch", (PEER, ROOM, 1), {}), ("accept", (OFFER, 1), {"allow_executable": False, "allow_catalog": False}),
            ("revoke", (OFFER, 1), {}),
        ])
        self.assertNotIn(str(self.root), json.dumps(preview))

    def test_blocked_direct_service_does_not_hold_app_lock_or_block_cached_http_state(self):
        self.use_service()
        gate, entered, result = threading.Event(), threading.Event(), []
        self.addCleanup(gate.set)
        original = self.service.preview_host
        def preview(*args):
            entered.set()
            if not gate.wait(2):
                raise AssertionError("test release timed out")
            return original(*args)
        with patch.object(self.service, "preview_host", side_effect=preview):
            worker = threading.Thread(target=lambda: result.append(self.action("roomExchangePreviewHost", runId=RUN, snapshotId=HASH)), daemon=True)
            worker.start()
            self.assertTrue(entered.wait(2))
            acquired = self.app.lock.acquire(timeout=.25)
            self.assertTrue(acquired)
            if acquired:
                self.app.lock.release()
            self.assertEqual(self.call("/api/room-exchange")["format"], room_exchange.FORMAT)
            gate.set()
            worker.join(timeout=3)
        self.assertEqual(len(result), 1)

    def test_receive_job_is_idempotently_acknowledged_and_cancel_stays_responsive(self):
        self.use_service()
        self.service.block_receive = True
        accepted = self.action("roomExchangeReceive", targetId=TARGET)
        self.assertTrue(self.service.entered.wait(2))
        self.assertEqual(self.action("roomExchangeReceive", targetId=TARGET), accepted)
        self.assertEqual(self.call("/api/room-exchange")["format"], room_exchange.FORMAT)
        self.action("roomExchangeCancel", targetId=TARGET)
        self.assertTrue(self.service.cancelled)
        result = self.wait_job(accepted)
        self.assertTrue(result["cancelled"], result)
        self.assertFalse(result["ok"])
        self.assertEqual(len([call for call in self.service.calls if call[0] == "receive"]), 1)

    def test_cancel_other_target_does_not_cancel_current_job_scope(self):
        self.use_service()
        self.service.block_receive = True
        accepted = self.action("roomExchangeReceive", targetId=TARGET)
        self.assertTrue(self.service.entered.wait(2))
        self.action("roomExchangeCancel", targetId=ROOM)
        self.assertFalse(self.app.catalog_scope.event.is_set())
        self.service.gate.set()
        self.assertTrue(self.wait_job(accepted)["ok"])

    def test_invalid_cached_or_direct_service_result_cannot_publish_public_authority(self):
        self.use_service()
        self.service.value["privateToken"] = "must not reach browser"
        with self.assertRaises(HTTPError):
            self.call("/api/room-exchange")
        del self.service.value["privateToken"]
        with patch.object(self.service, "accept", return_value="provider-secret"), self.assertRaises(HTTPError):
            self.action("roomExchangeAccept", offerId=OFFER, revision=1, allowExecutable=True, allowCatalog=False)

    def test_ready_remote_search_inspects_all_profiles_without_overwriting_local_search(self):
        fixture = self.source_fixture()
        local_binding = {"opaque": "local search authority"}
        self.app.run_candidate_search = local_binding
        current = self.app.store.get("active")
        report = self.search()
        self.assertEqual(report["roomTargetId"], TARGET)
        self.assertEqual(report["roomRevision"], 1)
        self.assertEqual(report["roomCandidateSearch"]["profileCount"], len(self.app.store.all()))
        self.assertIn(fixture.pid, {row["profileId"] for row in report["roomCandidateSearch"]["rows"] if row["compositionMatch"] == "exact"})
        self.assertIs(self.app.run_candidate_search, local_binding)
        self.assertTrue(self.app.room_candidate_search["ready"])
        self.assertEqual(self.app.store.get("active"), current)
        self.assertEqual(self.service.calls, [])

    def test_target_loss_during_search_never_authorizes_preparation(self):
        self.source_fixture()
        original = self.service.resolve_received_target
        count = 0
        def resolve(*args):
            nonlocal count
            count += 1
            if count == 2:
                raise ValueError("Target revoked while scanning")
            return original(*args)
        with patch.object(self.service, "resolve_received_target", side_effect=resolve):
            result = self.wait_job(self.action("roomExchangeSearch", targetId=TARGET, revision=1))
        self.assertFalse(result["ok"], result)
        self.assertIsNone(self.app.room_candidate_search)

    def test_existing_preparation_uses_server_manifest_and_retained_ready_target_without_network(self):
        self.enterContext(patch.object(run_preparation, "_windows_x64", return_value=True))
        fixture = self.source_fixture()
        report = self.search()
        params = {"searchJob": report["id"], "targetId": TARGET, "revision": 1, "mode": "existing", "profileId": fixture.pid}
        current = self.app.store.get("active")
        before = fixture.payload_inventory()
        with patch.object(self.app.guest_preparations, "reserve", wraps=self.app.guest_preparations.reserve) as reserve:
            accepted = self.action("roomExchangePrepare", **params)
            reserve.assert_called_once()
            self.assertIs(reserve.call_args.kwargs["allow_catalog"], False)
            self.assertEqual(reserve.call_args.args[2], fixture.manifest)
        result = self.wait_job(accepted)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["guestPreparationResult"]["scope"], "selected-inputs")
        self.assertFalse(result["guestPreparationResult"]["complete"])
        self.assertEqual(self.app.store.get("active"), current)
        self.assertEqual(fixture.payload_inventory(), before)
        self.assertEqual(self.app.coordinator.active_runs(), [])
        self.assertEqual(self.service.calls, [])

    def test_remote_preparation_rejects_local_search_foreign_target_and_client_manifest(self):
        fixture = self.source_fixture()
        report = self.search()
        params = {"searchJob": report["id"], "targetId": TARGET, "revision": 1, "mode": "existing", "profileId": fixture.pid}
        for replacement in ({"searchJob": "0" * 10}, {"targetId": ROOM}, {"revision": 2}, {"profileId": fixture.original},
                            {"manifest": fixture.manifest}, {"allowCatalog": True}):
            with self.subTest(replacement=replacement), self.assertRaises(ValueError):
                self.app.room_exchange_action("roomExchangePrepare", {**params, **replacement})
        self.app.room_candidate_search = None
        self.app.run_candidate_search = {"searchJob": report["id"], "snapshotId": fixture.snapshot.snapshot_id, "ready": True}
        with self.assertRaises(ValueError):
            self.app.room_exchange_action("roomExchangePrepare", params)
        self.assertEqual(self.app.guest_preparations.state()["items"], [])

    def test_preparation_scheduler_cancellation_is_not_swallowed_as_lost_ack(self):
        self.enterContext(patch.object(run_preparation, "_windows_x64", return_value=True))
        fixture = self.source_fixture()
        report = self.search()
        params = {"searchJob": report["id"], "targetId": TARGET, "revision": 1, "mode": "existing", "profileId": fixture.pid}
        with patch.object(self.app, "_guest_preparation_job", side_effect=lifecycle.OperationCancelled), \
                self.assertRaises(lifecycle.OperationCancelled):
            self.app.room_exchange_action("roomExchangePrepare", params)

    def test_concurrent_search_cannot_replace_authority_during_durable_prepare_acceptance(self):
        self.enterContext(patch.object(run_preparation, "_windows_x64", return_value=True))
        fixture = self.source_fixture()
        report = self.search()
        params = {"searchJob": report["id"], "targetId": TARGET, "revision": 1, "mode": "existing", "profileId": fixture.pid}
        reached, release, search_attempted, search_done = (threading.Event() for _ in range(4))
        self.addCleanup(release.set)
        result, errors = {}, []
        original = self.service.resolve_received_target
        def resolve(*args):
            if threading.current_thread().name == "m3-prepare-acceptance":
                reached.set()
                if not release.wait(3):
                    raise AssertionError("test release timed out")
            return original(*args)
        def prepare():
            try:
                result["prepare"] = self.app.room_exchange_action("roomExchangePrepare", params)
            except BaseException as error:
                errors.append(error)
        def search():
            search_attempted.set()
            try:
                result["search"] = self.app.room_exchange_action("roomExchangeSearch", {"targetId": TARGET, "revision": 1})
            except BaseException as error:
                errors.append(error)
            finally:
                search_done.set()
        with patch.object(self.service, "resolve_received_target", side_effect=resolve), \
                patch.object(self.app, "_guest_preparation_job", side_effect=ValueError("controlled scheduler rejection")):
            first = threading.Thread(target=prepare, name="m3-prepare-acceptance", daemon=True)
            second = threading.Thread(target=search, name="m3-search-acceptance", daemon=True)
            first.start()
            self.assertTrue(reached.wait(2))
            second.start()
            self.assertTrue(search_attempted.wait(2))
            self.assertFalse(search_done.wait(.1))
            self.assertEqual(self.app.room_candidate_search["searchJob"], report["id"])
            release.set()
            first.join(timeout=3)
            second.join(timeout=3)
        self.assertFalse(errors, errors)
        self.assertIsNone(result["prepare"]["job"])
        self.assertEqual(len(self.app.guest_preparations.state()["items"]), 1)
        self.assertTrue(self.wait_job(result["search"])["ok"])

    def test_corrupt_optional_history_does_not_break_state_or_ordinary_play_boundary(self):
        content = room_content.RoomContent(self.app.store)
        content._schema()
        with self.app.store.connection() as db:
            db.execute("""INSERT INTO room_receives(id,offer_key,payload,phase,root_identity,lock_identity,created)
                VALUES(?,?,'not-json','ready','{}','{}',1)""", (TARGET, "corrupt-owned-receipt"))
        retained = self.app.store.root / "room-receives" / TARGET / "preserved.part"
        retained.parent.mkdir(parents=True)
        retained.write_bytes(b"do not delete untrusted recovery files")
        fixture = CandidateFixture(self.app.store)
        self.app.store.set_many({"mode": "local", "nickname": "Fixture", "memory": "1024"})
        self.assertIsNone(self.app.state()["roomExchange"])
        self.assertIsNone(self.app.ui_job_snapshot(include_activity=False)["roomExchange"])
        with self.assertRaises(HTTPError):
            self.call("/api/room-exchange")
        with patch.object(e4steam, "ensure_if_supported", return_value=False), \
                patch.object(skin_network, "prepare_player", return_value={}), \
                patch.object(self.app.experience, "prepare_game_wardrobe", return_value={}), \
                patch.object(main.builtin_mods, "require_loader"), \
                patch.object(game, "install", return_value="neoforge-21.1.267"), \
                patch.object(game, "prepare_launch", return_value=SimpleNamespace(loader_version="21.1.267")), \
                patch.object(self.app, "_execution_factory", return_value=None), \
                patch.object(game, "launch_local", side_effect=ValueError("controlled ordinary launch boundary")) as launch:
            result = self.wait_job(self.action("play", id=fixture.pid, allowWithoutSteam=True))
        launch.assert_called_once()
        self.assertEqual(result["message"], "controlled ordinary launch boundary")
        self.assertEqual(retained.read_bytes(), b"do not delete untrusted recovery files")
        with self.app.store.connection() as db:
            self.assertEqual(tuple(db.execute("SELECT payload,phase FROM room_receives WHERE id=?", (TARGET,)).fetchone()), ("not-json", "ready"))
        self.assertEqual(self.app.coordinator.active_runs(), [])

    def test_optional_history_containment_does_not_swallow_launcher_cancellation(self):
        with patch.object(self.app, "room_exchange_state", side_effect=lifecycle.OperationCancelled), \
                self.assertRaises(lifecycle.OperationCancelled):
            self.app.ui_job_snapshot(include_activity=False)

    def test_all_owned_m3_system_messages_are_translated_without_changing_user_data(self):
        values = set()
        for module in (room_content, room_exchange, room_source):
            tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
            values.update(node.value for node in ast.walk(tree) if isinstance(node, ast.Constant)
                          and isinstance(node.value, str) and any("\u0400" <= char <= "\u04ff" for char in node.value))
        tree = ast.parse(Path(main.__file__).read_text(encoding="utf-8"))
        functions = {"room_exchange_service", "_room_exchange_parameters", "room_exchange_action",
                     "_room_exchange_search", "_room_exchange_prepare"}
        for function in ast.walk(tree):
            if isinstance(function, ast.FunctionDef) and function.name in functions:
                values.update(node.value for node in ast.walk(function) if isinstance(node, ast.Constant)
                              and isinstance(node.value, str) and any("\u0400" <= char <= "\u04ff" for char in node.value))
        values.add("Обмен остановлен. Проверенные файлы сохранены.")
        self.assertGreaterEqual(len(values), 28)
        for locale in localization.LANGUAGES:
            for value in values:
                translated = system_messages.translate(value, locale)
                self.assertEqual(translated == value, locale == "ru", (locale, value))
            private = r"C:\Личные_сборки\secret-token.txt"
            self.assertEqual(system_messages.translate(private, locale), private)

    def test_http_error_and_job_message_follow_current_locale(self):
        self.use_service()
        for locale in localization.LANGUAGES:
            self.app.store.set("language", locale)
            with self.assertRaises(HTTPError) as raised:
                self.action("roomExchangeReceive", targetId="../private")
            self.assertEqual(json.loads(raised.exception.read())["error"],
                             system_messages.translate("Некорректный идентификатор обмена.", locale))
        accepted = self.action("roomExchangeRefresh")
        self.assertTrue(self.wait_job(accepted)["ok"])
        for locale in localization.LANGUAGES:
            self.app.store.set("language", locale)
            self.assertEqual(self.app.ui_job_snapshot(include_activity=False)["message"],
                             system_messages.translate("Состояние обмена обновлено.", locale))


if __name__ == "__main__":
    unittest.main()
