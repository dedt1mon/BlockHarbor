"""Production IPC contracts with a real local fixture child, never Steam."""
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from launcher import lifecycle, steam_component
from launcher.sessions import process_identity
from launcher.steam_bridge_endpoint import GameEndpoint
from launcher.steam_bridge_session import ProductionSession
from launcher.steam_bridge import ProtocolError
from tests.fixtures.steam_production_bundle import bundle, FIXTURE_APP_ID
from tests.test_steam_bridge import wait_until
from tools.steam_bridge_smoke import EchoService, probe

ROOT = Path(__file__).resolve().parents[1]
SELF = 0x0110000100000000 + 101
FRIEND = 0x0110000100000000 + 202
OWNER = 0x0110000100000000 + 303


class SteamProductionSessionTests(unittest.TestCase):
    def setUp(self):
        self.children = []
        self.seen_app_environment = []
        self.original_popen = subprocess.Popen
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.package = Path(self.temporary.name).resolve()
        self.root, _, _ = bundle(self.package, enabled=True)
        self.addCleanup(self.cleanup_children)

    def cleanup_children(self):
        for process in self.children:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill(); process.wait(timeout=3)

    def fixture_session(self, mode="normal", *, inherited=None):
        inherited = ({"sTeAmApPiD": str(FIXTURE_APP_ID), "SteamGameId": str(FIXTURE_APP_ID),
                      "STEAMOVERLAYGAMEID": str(FIXTURE_APP_ID)} if inherited is None else inherited)
        keys = {"steamappid", "steamgameid", "steamoverlaygameid", "steam_appid", "steam_gameid", "steam_overlay_gameid"}
        environment = {key: value for key, value in os.environ.items() if key.casefold() not in keys}
        environment.update(inherited)
        environment.update(SteamUserId="fixture-user-id", BH_KEEP_ORDINARY_ENV="kept")
        def launch(args, **kwargs):
            self.assertEqual(args, [str(self.root / steam_component.EXECUTABLE), "--production"])
            self.assertEqual(kwargs["cwd"], self.root)
            self.assertEqual(kwargs["creationflags"] & 0x08000000, 0x08000000)
            self.assertTrue(kwargs["close_fds"])
            self.assertNotIn("shell", kwargs)
            self.assertEqual(kwargs["env"]["BH_KEEP_ORDINARY_ENV"], "kept")
            actual = {key.casefold(): value for key, value in kwargs["env"].items() if key.casefold() in keys}
            self.assertEqual(actual, {key.casefold(): value for key, value in inherited.items()})
            self.seen_app_environment.append(actual)
            kwargs.pop("creationflags"); kwargs.pop("startupinfo", None)
            process = self.original_popen([sys.executable, str(ROOT / "tests/fixtures/steam_production_helper_fixture.py"), mode], **kwargs)
            self.children.append(process)
            return process
        with patch.object(steam_component, "PACKAGE_ROOT", self.package), \
                patch.object(steam_component, "sys", SimpleNamespace(platform="win32")), \
                patch.dict(os.environ, environment, clear=True), \
                patch("launcher.steam_bridge_session.subprocess.Popen", side_effect=launch):
            session = ProductionSession()
        self.addCleanup(session.close)
        return session

    def invitation(self, session):
        session.friends()
        wait_until(lambda: bool(session.snapshot()["invitations"]))
        return session.snapshot()["invitations"][0]["token"]

    def test_fixed_hidden_child_verified_handshake_and_single_use_invitation_echo(self):
        session = self.fixture_session()
        snapshot = session.snapshot()
        self.assertEqual((snapshot["mode"], snapshot["appId"], snapshot["selfId"]),
                         ("production", FIXTURE_APP_ID, str(SELF)))
        self.assertFalse(snapshot["productionReady"])
        self.assertEqual(snapshot["twoClientAcceptance"], "NOT_RUN")
        self.assertNotIn("lobbyId", snapshot)
        token = self.invitation(session)
        with self.assertRaises(ValueError):
            session.join(999)
        self.assertGreaterEqual(len(token), 32)
        session.join(token)
        with self.assertRaises(ValueError):
            session.join(token)
        wait_until(lambda: session.snapshot()["state"] == "joined")
        self.assertEqual(probe(session.snapshot()["address"], 512 * 1024)["verifiedBytes"], 512 * 1024)
        self.assertEqual(session.snapshot()["invitations"], [])
        self.assertTrue(all("lobbyId" not in row and "nonce" not in row for row in session.events()))
        session.close_room()
        wait_until(lambda: session.snapshot()["state"] == "idle")
        session.close()
        self.assertEqual(session._process.wait(timeout=3), 0)
        self.assertTrue(all(not thread.is_alive() for thread in (session._writer, session._reader, session._timer)))

    def test_wrong_hello_never_initializes_and_does_not_leave_a_child(self):
        for mode in ("development-hello", "wrong-app-id", "wrong-version", "invalid-self", "pre-hello-offer"):
            with self.subTest(mode=mode), self.assertRaises(RuntimeError):
                self.fixture_session(mode)
            self.assertIsNotNone(self.children[-1].wait(timeout=5))

    def test_wrong_join_owner_closes_before_a_local_listener_is_exposed(self):
        session = self.fixture_session("wrong-owner")
        session.join(self.invitation(session))
        wait_until(lambda: session.snapshot()["state"] == "closed")
        self.assertIsNone(session.snapshot()["address"])
        self.assertNotIn("local-listener-ready", [event["kind"] for event in session.events()])

    def test_dismiss_expiry_close_and_accepted_callback_rotate_tokens(self):
        session = self.fixture_session()
        token = self.invitation(session)
        session.dismiss(token)
        with self.assertRaises(ValueError):
            session.join(token)
        wait_until(lambda: not session._pending)
        self.assertIn("invitation-dismissed", [row["kind"] for row in session.events()])
        token = self.invitation(session)
        session._dispatch(131, 0, struct.pack("!QQ", OWNER, 999))
        offer = session.snapshot()["invitations"][0]
        self.assertNotEqual(offer["token"], token)
        self.assertTrue(offer["joinRequested"])
        with self.assertRaises(ValueError):
            session.join(token)
        with session._lock:
            sender, lobby, _, requested = session._offers[offer["token"]]
            session._offers[offer["token"]] = (sender, lobby, time.monotonic() - 1, requested)
        with self.assertRaises(ValueError):
            session.join(offer["token"])
        token = self.invitation(session)
        with session._lock:
            session.close_room()
            session._dispatch(139, 0, struct.pack("!QQ", OWNER, 999))
            self.assertEqual(session.snapshot()["invitations"], [])
        wait_until(lambda: session.snapshot()["state"] == "idle")
        with self.assertRaises(ValueError):
            session.join(token)

    def test_offers_events_and_grants_are_bounded_and_gui_safe(self):
        session = self.fixture_session()
        for number in range(80):
            session._dispatch(139, 0, struct.pack("!QQ", OWNER, 1000 + number))
        snapshot = session.snapshot()
        self.assertEqual(len(snapshot["invitations"]), 8)
        events = session.events()
        self.assertEqual(len(events), 8)
        self.assertTrue(all(set(row) == {"kind", "token", "senderId", "joinRequested"} for row in events))
        self.assertTrue(all(set(row) == {"token", "senderId", "expiresInSeconds", "joinRequested"}
                            for row in snapshot["invitations"]))
        session.close_room(); wait_until(lambda: session.snapshot()["state"] == "idle")
        self.assertEqual(session.snapshot()["invitations"], [])

    @unittest.skipUnless(sys.platform in ("linux", "win32"), "OS-owned endpoint platforms")
    def test_only_owned_endpoint_can_host_and_grant_events_are_not_world_player_claims(self):
        session = self.fixture_session()
        with self.assertRaises(ValueError):
            session.host(12345, lambda: True)
        with self.assertRaises(ValueError):
            session.host_game(SimpleNamespace(port=12345, valid=lambda: True))
        echo = EchoService(); self.addCleanup(echo.close)
        coordinator = SimpleNamespace(record_lock=threading.RLock(), closed=False,
            claims={"fixture-run": {"stage": "game", "process": process_identity(os.getpid())}})
        class OwnedEndpoint(GameEndpoint):
            pass
        endpoint = OwnedEndpoint(coordinator, "fixture-run", echo.port)
        session.host_game(endpoint); wait_until(lambda: session.snapshot()["state"] == "hosting")
        session.invite(FRIEND)
        wait_until(lambda: session.snapshot()["grantedPeers"] == [str(FRIEND)])
        self.assertIn({"kind": "invitation-sent", "peerId": str(FRIEND)}, session.events())
        session.revoke(FRIEND); wait_until(lambda: session.snapshot()["grantedPeers"] == [])
        coordinator.claims.clear()
        wait_until(lambda: session.snapshot()["state"] == "idle")

    def test_window_cancellation_interrupts_initialization_wait(self):
        scope = lifecycle.CancellationScope()
        failures = []
        def initialize():
            try:
                with lifecycle.bind(scope):
                    self.fixture_session("silent")
            except BaseException as error:
                failures.append(error)
        worker = threading.Thread(target=initialize)
        worker.start()
        try:
            wait_until(lambda: bool(self.children))
            started = time.monotonic(); scope.cancel(); worker.join(4)
            self.assertFalse(worker.is_alive())
            self.assertLess(time.monotonic() - started, 4)
            self.assertEqual(len(failures), 1)
            self.assertIsInstance(failures[0], lifecycle.OperationCancelled)
            self.assertIsNotNone(self.children[-1].wait(timeout=3))
        finally:
            scope.cancel(); worker.join(4)

    def test_constructor_accepts_no_browser_path_or_app_id_override(self):
        with patch("launcher.steam_bridge_session.subprocess.Popen") as launch:
            with self.assertRaises(TypeError):
                ProductionSession(directory=self.root, app_id=480)
            launch.assert_not_called()

    def test_inherited_context_is_preserved_but_never_created_or_corrected(self):
        session = self.fixture_session()
        self.assertEqual(set(self.seen_app_environment[-1].values()), {str(FIXTURE_APP_ID)})
        session.close()
        session = self.fixture_session(inherited={})
        self.assertEqual(self.seen_app_environment[-1], {})
        session.close()
        for key, value in (("SteamAppId", "480"), ("SteamGameId", "1"),
                           ("SteamOverlayGameId", "480"), ("STEAM_APPID", "0")):
            before = len(self.children)
            with self.subTest(key=key), self.assertRaisesRegex(steam_component.ComponentUnavailable, "inherited-identity-conflict"):
                self.fixture_session(inherited={key: value})
            self.assertEqual(len(self.children), before)

    def test_steam_context_relay_availability_and_live_acceptance_are_distinct(self):
        session = self.fixture_session()
        self.assertTrue(session.snapshot()["steamContextReady"])
        self.assertEqual(session.snapshot()["relayStatus"], "unknown")
        for number, status in enumerate(("unknown", "checking", "available", "unavailable")):
            session._dispatch(141, 0, bytes([number]))
            self.assertEqual(session.snapshot()["relayStatus"], status)
            self.assertEqual(session.snapshot()["twoClientAcceptance"], "NOT_RUN")
        self.assertEqual([row["status"] for row in session.events()],
                         ["unknown", "checking", "available", "unavailable"])
        for kind, request, payload in ((141, 1, b"\x02"), (141, 0, b"\x04"),
                                       (139, 1, struct.pack("!QQ", OWNER, 999)),
                                       (134, 0, struct.pack("!Q", FRIEND)), (133, 0, b"short"),
                                       (128, 0, struct.pack("!Q", SELF)), (77, 0, b"")):
            with self.subTest(kind=kind, request=request), self.assertRaises(ProtocolError):
                session._dispatch(kind, request, payload)
        session.close()
        self.assertFalse(session.snapshot()["steamContextReady"])
        self.assertEqual(session.snapshot()["relayStatus"], "unknown")
