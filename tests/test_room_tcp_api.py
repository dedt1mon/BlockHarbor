"""Real local HTTP/App boundaries with explicitly controlled TCP operations.

No native Steam session, Minecraft login or game process is started here.
"""
import copy
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

import main
from launcher import e4steam, execution_revision, game, lifecycle, product, room_tcp_state, skin_network, tcp_world_launch
from tests import test_execution_launch as launch_fixture


BUILD = "1234567890abcdef1234567890abcdef12345678"
RUN, PROFILE, WORLD, PEER, HOST, TARGET, CONNECTION = (value * 32 for value in "1234567")


def public_state():
    return {"format": "BlockHarborTcpRooms/1", "supported": True,
        "recipe": "minecraft-1.21.1-vanilla-tcp-v1", "identityPolicy": "minecraft-authentication-unchanged-v1",
        "liveGameAcceptance": "NOT_RUN",
        "runs": [{"runId": RUN, "profileId": PROFILE, "slot": 0, "label": "Owned window", "state": "open",
                  "worldSessionId": WORLD, "canHost": True, "canJoin": False}],
        "hosts": [{"id": HOST, "runId": RUN, "worldSessionId": WORLD, "label": "Owned world",
                   "peers": [{"id": PEER, "name": "Friend"}]}],
        "rooms": [{"id": TARGET, "peerId": PEER, "peerName": "Friend", "label": "Permitted world"}],
        "connections": [{"id": CONNECTION, "roomId": TARGET, "runId": RUN, "label": "Permitted world",
                         "address": "127.0.0.1:23456", "phase": "waiting-game"}]}


class ControlledTcp:
    def __init__(self, app):
        self.app, self.calls, self.value = app, [], public_state()
        self.gate, self.entered = threading.Event(), threading.Event()
        self.block = False
        self.closed = False

    def _record(self, name, *args):
        if self.app.lock._is_owned():
            raise AssertionError("TCP operation held App.lock")
        self.calls.append((name, args))
        if self.block and name == "connect":
            self.entered.set()
            if not self.gate.wait(3):
                raise AssertionError("Controlled TCP operation was not released")

    def cached_state(self):
        return copy.deepcopy(self.value)

    def refresh(self):
        self._record("refresh")

    def grant(self, *args):
        self._record("grant", *args)

    def revoke(self, *args):
        self._record("revoke", *args)

    def close_host(self, *args):
        self._record("close_host", *args)

    def connect(self, *args):
        self._record("connect", *args)

    def disconnect(self, *args):
        self._record("disconnect", *args)

    def close(self, timeout=1):
        self.closed = True
        self.gate.set()


class RoomTcpApiTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(product, "DEVELOPMENT_FRIENDS_ENABLED", True))
        self.enterContext(patch.object(product, "_identity", product.make_identity("development", BUILD)))
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.root), "XDG_DATA_HOME": str(self.root)}))
        self.app = main.App(self.root / "development")
        self.service = ControlledTcp(self.app)
        self.server = main.Server(("127.0.0.1", 0), main.Handler)
        self.server.app = self.app
        self.thread = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=.01), daemon=True)
        self.thread.start()
        self.addCleanup(self.close)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.opener = build_opener(ProxyHandler({}))
        for name in ("install", "launch", "launch_local"):
            self.enterContext(patch.object(game, name, side_effect=AssertionError("TCP actions cannot start the game")))
        self.enterContext(patch.object(self.app, "room_exchange_state", return_value={
            "format": "BlockHarborRoomExchange/1", "capability": {"available": False, "provider": "steam-native-480",
                "reason": "not-started", "liveSteam": "NOT_RUN"}, "peers": [], "rooms": [], "offers": [], "receives": []}))

    def close(self):
        self.service.gate.set()
        self.app.close(timeout=3)
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def use_service(self):
        self.app.room_tcp = self.service

    def call(self, path="/api/action", data=None, *, auth=True, origin=None):
        headers = {"Authorization": "Bearer " + self.app.token} if auth else {}
        if origin is not None:
            headers["Origin"] = origin
        if data is not None:
            data = json.dumps(data).encode()
            headers["Content-Type"] = "application/json"
        with self.opener.open(Request(self.base + path, data=data, headers=headers), timeout=4) as response:
            return json.loads(response.read())

    def action(self, name, **params):
        return self.call(data={"action": name, **params})

    def wait_job(self, reply):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            value = self.app.job_snapshot()
            if value["id"] == reply["job"] and not value["busy"]:
                return value
            time.sleep(.01)
        self.fail("Owned launch-boundary job did not finish")

    def test_http_auth_origin_and_query_guards_precede_service_construction(self):
        with patch.object(self.app, "room_tcp_service", side_effect=AssertionError("must not construct")) as factory:
            for path, data, options in (
                ("/api/room-tcp", None, {"auth": False}),
                ("/api/room-tcp", None, {"origin": "https://foreign.example"}),
                ("/api/room-tcp?port=25565", None, {}),
                ("/api/action", {"action": "roomTcpRefresh"}, {"auth": False}),
                ("/api/action", {"action": "roomTcpRefresh"}, {"origin": "https://foreign.example"}),
            ):
                with self.subTest(path=path, options=options), self.assertRaises(HTTPError):
                    self.call(path, data, **options)
            factory.assert_not_called()

    def test_cached_reads_do_not_construct_or_activate_tcp_service(self):
        with patch.object(self.app, "room_tcp_service", side_effect=AssertionError("must not construct")) as factory:
            value = self.call("/api/room-tcp")
            self.assertEqual(room_tcp_state.validate_state(value), value)
            self.assertEqual([value[key] for key in ("runs", "hosts", "rooms", "connections")], [[], [], [], []])
            snapshot = self.app.ui_job_snapshot(include_activity=False)
            self.assertEqual(snapshot["roomTcp"], value)
            factory.assert_not_called()
        self.assertIsNone(self.app.room_tcp)
        self.assertEqual(self.app.coordinator.active_runs(), [])

    def test_malformed_or_stable_actions_cannot_select_native_peer_port_or_provider(self):
        with patch.object(self.app, "room_tcp_service", side_effect=AssertionError("must not construct")) as factory:
            invalid = (
                ("roomTcpRefresh", {"provider": "fixture"}),
                ("roomTcpGrant", {"runId": RUN, "worldSessionId": WORLD, "peerId": "76561198000000001"}),
                ("roomTcpGrant", {"runId": RUN, "worldSessionId": WORLD, "peerId": PEER, "port": 25565}),
                ("roomTcpConnect", {"targetId": TARGET, "runId": RUN, "address": "127.0.0.1:22"}),
                ("roomTcpConnect", {"targetId": TARGET, "runId": True}),
                ("roomTcpRevoke", {"hostId": HOST, "peerId": "../secret"}),
                ("roomTcpClose", {"hostId": HOST.upper().replace("5", "G")}),
                ("roomTcpDisconnect", {"connectionId": CONNECTION, "nonce": "0" * 64}),
                ("roomTcpUnknown", {}),
            )
            for action, params in invalid:
                with self.subTest(action=action, params=params), self.assertRaises(ValueError):
                    self.app.room_tcp_action(action, params)
            with patch.object(self.app, "run_snapshots", None), self.assertRaises(HTTPError):
                self.call("/api/room-tcp")
            factory.assert_not_called()

    def test_all_actions_forward_only_opaque_ids_outside_app_lock(self):
        self.use_service()
        operations = (
            ("roomTcpRefresh", {}),
            ("roomTcpGrant", {"runId": RUN, "worldSessionId": WORLD, "peerId": PEER}),
            ("roomTcpRevoke", {"hostId": HOST, "peerId": PEER}),
            ("roomTcpClose", {"hostId": HOST}),
            ("roomTcpConnect", {"targetId": TARGET, "runId": RUN}),
            ("roomTcpDisconnect", {"connectionId": CONNECTION}),
        )
        for action, params in operations:
            result = self.action(action, **params)
            self.assertEqual(set(result), {"ok", "roomTcp", "roomExchange"})
            self.assertIs(result["ok"], True)
            self.assertEqual(result["roomTcp"], public_state())
        self.assertEqual(self.service.calls, [("refresh", ()), ("grant", (RUN, WORLD, PEER)),
            ("revoke", (HOST, PEER)), ("close_host", (HOST,)), ("connect", (TARGET, RUN)),
            ("disconnect", (CONNECTION,))])
        self.assertEqual(self.app.coordinator.active_runs(), [])

    def test_blocked_connect_does_not_block_cached_http_or_revocation(self):
        self.use_service()
        self.service.block = True
        results, errors = [], []
        def connect():
            try:
                results.append(self.action("roomTcpConnect", targetId=TARGET, runId=RUN))
            except BaseException as error:
                errors.append(error)
        worker = threading.Thread(target=connect, daemon=True)
        worker.start()
        try:
            self.assertTrue(self.service.entered.wait(2))
            self.assertTrue(self.app.lock.acquire(timeout=.25))
            self.app.lock.release()
            self.assertEqual(self.call("/api/room-tcp"), public_state())
            self.action("roomTcpDisconnect", connectionId=CONNECTION)
        finally:
            self.service.gate.set()
            worker.join(timeout=4)
        self.assertFalse(errors, errors)
        self.assertEqual(len(results), 1)

    def test_private_or_malformed_service_output_never_reaches_http_or_jobs(self):
        self.use_service()
        def private(value):
            value["nonce"] = "PRIVATE-TCP-AUTHORITY"
        def destination(value):
            value["connections"][0]["address"] = "10.0.0.1:25565"
        def native(value):
            value["hosts"][0]["peers"][0]["id"] = "76561198000000001"
        def login_claim(value):
            value["liveGameAcceptance"] = "PASS"
        for mutate in (private, destination, native, login_claim):
            self.service.value = public_state()
            mutate(self.service.value)
            for path, data in (("/api/room-tcp", None), ("/api/action", {"action": "roomTcpRefresh"})):
                with self.subTest(mutation=mutate.__name__, path=path), self.assertRaises(HTTPError) as error:
                    self.call(path, data)
                body = error.exception.read().decode()
                self.assertNotIn("PRIVATE-TCP-AUTHORITY", body)
                self.assertNotIn("10.0.0.1", body)
            self.assertIsNone(self.app.ui_job_snapshot(include_activity=False)["roomTcp"])

    def test_update_guard_preserves_terminal_controls_and_does_not_grant_new_authority(self):
        self.use_service()
        self.app.uninstall_pending = True
        for action, params in (("roomTcpRefresh", {}),
                               ("roomTcpGrant", {"runId": RUN, "worldSessionId": WORLD, "peerId": PEER}),
                               ("roomTcpConnect", {"targetId": TARGET, "runId": RUN})):
            with self.subTest(action=action), self.assertRaises(HTTPError):
                self.action(action, **params)
        self.assertEqual(self.service.calls, [])
        self.action("roomTcpRevoke", hostId=HOST, peerId=PEER)
        self.action("roomTcpClose", hostId=HOST)
        self.action("roomTcpDisconnect", connectionId=CONNECTION)
        self.assertEqual([name for name, _ in self.service.calls], ["revoke", "close_host", "disconnect"])
        self.app.uninstall_pending = False

    def test_optional_service_failure_preserves_ordinary_vanilla_launch_boundary(self):
        profile = self.app.store.create("Vanilla fixture", "1.21.1", "vanilla")
        self.app.store.set_many({"mode": "local", "nickname": "Fixture", "memory": "1024"})
        prepared = SimpleNamespace(loader="vanilla", version="1.21.1", loader_version=None, java=None)
        with patch.object(e4steam, "ensure_if_supported", return_value=False), \
                patch.object(skin_network, "prepare_player", return_value={}), \
                patch.object(self.app.experience, "prepare_game_wardrobe", return_value={}), \
                patch.object(main.builtin_mods, "require_loader"), \
                patch.object(game, "install", return_value="1.21.1"), \
                patch.object(game, "prepare_launch", return_value=prepared), \
                patch.object(self.app, "_execution_factory", return_value=lambda: None), \
                patch.object(self.app, "room_tcp_service", side_effect=ValueError("controlled unavailable optional TCP")), \
                patch.object(game, "launch_local", side_effect=ValueError("controlled ordinary launch boundary")) as launch:
            result = self.wait_job(self.action("play", id=profile, allowWithoutSteam=True))
        launch.assert_called_once()
        self.assertEqual(result["message"], "controlled ordinary launch boundary")
        self.assertNotIn("on_tcp_world_prepared", launch.call_args.kwargs)
        self.assertEqual(launch.call_args.args[2], "Fixture")
        self.assertEqual(self.app.coordinator.active_runs(), [])


class RoomTcpStateTests(unittest.TestCase):
    def test_valid_state_is_detached_and_finite_without_private_fields(self):
        value = public_state()
        detached = room_tcp_state.validate_state(value)
        detached["hosts"][0]["peers"].clear()
        self.assertEqual(value, public_state())
        for path, field, data in (((), "pid", 12), (("hosts", 0), "port", 25565),
                                  (("runs", 0), "nonce", "x"), (("rooms", 0), "permissionId", PEER),
                                  (("connections", 0), "gameJoined", True)):
            invalid = public_state()
            target = invalid
            for key in path:
                target = target[key]
            target[field] = data
            with self.subTest(path=path, field=field), self.assertRaises(ValueError):
                room_tcp_state.validate_state(invalid)

    def test_public_state_rejects_duplicate_rows_invalid_states_and_nonloopback_addresses(self):
        for key in ("runs", "hosts", "rooms", "connections"):
            value = public_state()
            value[key].append(copy.deepcopy(value[key][0]))
            with self.subTest(key=key), self.assertRaises(ValueError):
                room_tcp_state.validate_state(value)
        for address in ("localhost:1234", "0.0.0.0:1234", "[::1]:1234", "127.0.0.1:0001", "127.0.0.1:65536", True):
            value = public_state()
            value["connections"][0]["address"] = address
            with self.subTest(address=address), self.assertRaises(ValueError):
                room_tcp_state.validate_state(value)
        for replacement in ({"slot": True}, {"state": "game-joined"}, {"canHost": 1}, {"canJoin": True},
                            {"worldSessionId": None}, {"label": "private\npath"}):
            value = public_state()
            value["runs"][0].update(replacement)
            with self.subTest(replacement=replacement), self.assertRaises(ValueError):
                room_tcp_state.validate_state(value)


class RoomTcpLaunchBoundaryTests(unittest.TestCase):
    def vanilla(self):
        # Reuse the established actual command-builder/spawn-boundary fixture.
        # Published artifact validation has its own genuine observer gate.
        fixture = launch_fixture.ExecutionLaunchTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        metadata = json.loads((fixture.cache / fixture.base_json).read_text("utf-8"))
        metadata["id"] = "1.21.1"
        metadata["arguments"]["game"] += ["--uuid", "${auth_uuid}"]
        fixture.installed = "1.21.1"
        fixture.client = "versions/1.21.1/1.21.1.jar"
        fixture.base_json = "versions/1.21.1/1.21.1.json"
        fixture.put(fixture.base_json, json.dumps(metadata).encode())
        fixture.put(fixture.client, fixture.jar(b"controlled-vanilla-client"))
        (fixture.instance / game.STAMP).write_text(json.dumps({
            "id": "1.21.1", "version": "1.21.1", "loader": "vanilla", "loader_version": None,
            "cache": str(fixture.cache),
        }), encoding="utf-8")
        fixture.prepared = game.prepare_launch(fixture.cache, fixture.instance, expected_installed="1.21.1",
                                               expected_version="1.21.1", expected_loader="vanilla")
        return fixture

    def test_unavailable_observer_preserves_offline_identity_and_ordinary_command(self):
        fixture = self.vanilla()
        with patch.object(tcp_world_launch, "prepare", side_effect=execution_revision.UnsupportedExecutionRevision("controlled")), \
                patch.object(fixture, "private", side_effect=AssertionError("no observer registration")) as register:
            self.assertIs(fixture.launch(on_tcp_world_prepared=register), fixture.process)
        register.assert_not_called()
        command = fixture.spawn.call_args.args[0]
        self.assertIn(str(fixture.cache / fixture.client), command[command.index("-cp") + 1])
        self.assertEqual(command[command.index("--uuid") + 1], game._java_offline_uuid("TestPlayer"))
        self.assertEqual(command[command.index("--username") + 1], "TestPlayer")
        self.assertFalse(any(value.startswith("-javaagent:") for value in command))
        self.assertFalse(fixture.leases[0].directory.exists())

    def test_registration_refusal_discards_prepared_revision_without_changing_microsoft_credentials(self):
        fixture = self.vanilla()
        plan = object()
        revision = SimpleNamespace(tcp_world_plan=plan, command=("discarded-private-revision",))
        session = {"name": "LicensedUser", "id": "a1" * 16, "access_token": "controlled-private-access-token",
                   "client_id": "controlled-private-client"}
        with patch.object(tcp_world_launch, "prepare", return_value=revision), \
                patch.object(fixture, "private", side_effect=ValueError("controlled observer registration refusal")) as register:
            result = game.launch(fixture.cache, fixture.instance, session, prepared=fixture.prepared,
                                 execution_factory=fixture.factory, on_tcp_world_prepared=register)
        self.assertIs(result, fixture.process)
        register.assert_called_once_with(plan)
        command = fixture.spawn.call_args.args[0]
        self.assertEqual(command[command.index("--accessToken") + 1], session["access_token"])
        self.assertEqual(command[command.index("--uuid") + 1], session["id"])
        self.assertEqual(command[command.index("--username") + 1], session["name"])
        self.assertEqual(command[command.index("--clientId") + 1], session["client_id"])
        self.assertNotIn("discarded-private-revision", command)
        self.assertNotIn("env", fixture.spawn.call_args.kwargs)
        self.assertFalse(any(value.startswith("-javaagent:") for value in command))
        self.assertFalse(fixture.leases[0].directory.exists())

    def test_registration_cancellation_never_falls_back_to_starting_minecraft(self):
        fixture = self.vanilla()
        revision = SimpleNamespace(tcp_world_plan=object())
        with patch.object(tcp_world_launch, "prepare", return_value=revision), \
                patch.object(fixture, "private", side_effect=lifecycle.OperationCancelled) as register, \
                self.assertRaises(lifecycle.OperationCancelled):
            fixture.launch(on_tcp_world_prepared=register)
        fixture.assert_unstarted_clean()


if __name__ == "__main__":
    unittest.main()
