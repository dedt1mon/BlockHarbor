"""Authenticated App routes and owned launch lifecycle; no live Steam claim."""
import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from launcher import game, steam_game
from launcher.steam_service import SteamService
from main import App, Handler, Server
from tests.test_steam_game import receipt

PEER = "76561198000000001"
TOKEN = "current_invitation_token_12345678"
CAPABILITY = {"available":True, "appId":123456, "productionReady":False, "twoClientAcceptance":"NOT_RUN"}


class NativeFixture:
    def __init__(self):
        self.lock = threading.RLock()
        self.calls = []
        self.closed = False
        self.data = {"state":"idle", "friends":[{"id":PEER, "name":"Friend"}], "invitations":[],
                     "grantedPeers":[], "address":None, "relayStatus":"checking",
                     "bridge":{"streams":0, "connectionEpoch":0, "closed":False}}

    def snapshot(self):
        with self.lock:
            return copy.deepcopy(self.data)

    def events(self):
        return []

    def friends(self):
        self.calls.append(("friends",))

    def offer(self, token=TOKEN):
        with self.lock:
            self.data["invitations"] = [{"token":token, "senderId":PEER, "expiresInSeconds":300}]

    def host_game(self, endpoint):
        assert isinstance(endpoint, steam_game.OwnedGameEndpoint) and endpoint.valid()
        self.calls.append(("host", endpoint))
        self.data["state"] = "hosting"

    def invite(self, peer):
        self.calls.append(("invite", peer))
        self.data["grantedPeers"] = [str(peer)]

    def revoke(self, peer):
        self.calls.append(("revoke", peer))
        self.data["grantedPeers"] = []

    def join(self, token):
        self.calls.append(("join", token))
        self.data.update(state="joined", address="127.0.0.1:12345", invitations=[])
        self.data["bridge"] = {"streams":1, "connectionEpoch":1, "closed":False}

    def dismiss(self, token):
        self.calls.append(("dismiss", token))
        self.data["invitations"] = []

    def close_room(self):
        self.calls.append(("close_room",))
        self.data.update(state="idle", address=None, invitations=[], grantedPeers=[])
        self.data["bridge"] = {"streams":0, "connectionEpoch":0, "closed":True}

    def close(self):
        self.closed = True
        self.data["state"] = "closed"


class SteamServiceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.app = App(self.root)
        self.addCleanup(self.app.close)
        self.pid = self.app.store.create("Vanilla guest", "1.21.1", "vanilla")
        self.folder = self.app.store.folder(self.pid).resolve()
        self.native = NativeFixture()
        self.factory_calls = 0
        def factory():
            self.factory_calls += 1
            return self.native
        previous = self.app.steam
        previous.close()
        self.service = self.app.steam = SteamService(self.app, session_factory=factory,
                                                   capability_provider=lambda: CAPABILITY)
        self.app.features = tuple(self.service if item is previous else item for item in self.app.features)
        self.server = Server(("127.0.0.1", 0), Handler)
        self.server.app = self.app
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()
        def stop_server():
            self.server.shutdown()
            self.server.server_close()
            self.worker.join(timeout=2)
        self.addCleanup(stop_server)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.opener = build_opener(ProxyHandler({}))

    def http(self, path, payload=None, *, auth=True, origin=None):
        headers = {"Authorization":"Bearer " + self.app.token} if auth else {}
        if origin:
            headers["Origin"] = origin
        if payload is not None:
            headers["Content-Type"] = "application/json"
        request = Request(self.base + path, data=json.dumps(payload).encode() if payload is not None else None,
                          headers=headers)
        with self.opener.open(request, timeout=5) as response:
            return json.load(response)

    def action(self, name, **fields):
        state = self.service.snapshot()
        return self.http("/api/action", {"action":name, "expectedRevision":state["revision"],
                                         "sessionGeneration":state["sessionGeneration"], **fields})

    def wait_for(self, predicate, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            state = self.service.snapshot()
            if predicate(state):
                return state
            time.sleep(0.01)
        self.fail("Steam state did not reach expected condition: " + repr(self.service.snapshot()))

    def connect(self):
        self.action("steamFriends")
        return self.wait_for(lambda s:s["contextReady"] and s["state"] == "idle" and bool(s["friends"]))

    def offer(self, token=TOKEN):
        self.native.offer(token)
        return self.wait_for(lambda s:any(row["token"] == token for row in s["invites"]))

    def test_reads_never_start_helper_and_mutations_require_auth_current_revision_and_no_raw_target(self):
        self.assertTrue(self.http("/api/state")["steam"]["runtimeAvailable"])
        self.assertEqual(self.http("/api/feature?action=steamState")["room"]["state"], "idle")
        self.assertIn("steamRoom", self.app.ui_job_snapshot())
        self.assertEqual(self.factory_calls, 0)
        state = self.service.snapshot()
        for auth, origin, payload, status in (
            (False, None, {}, 403), (True, "https://untrusted.example", {}, 403),
            (True, None, {"expectedRevision":0,"sessionGeneration":"old"}, 400),
            (True, None, {"expectedRevision":state["revision"],"sessionGeneration":state["sessionGeneration"],"port":12345}, 400),
        ):
            with self.subTest(auth=auth, origin=origin, payload=payload), self.assertRaises(HTTPError) as error:
                self.http("/api/action", {"action":"steamFriends", **payload}, auth=auth, origin=origin)
            self.assertEqual(error.exception.code, status)
        self.assertEqual(self.factory_calls, 0)
        self.connect()
        self.assertEqual(self.factory_calls, 1)
        self.assertEqual(self.service.snapshot()["relayStatus"], "checking")
        self.assertEqual(self.service.snapshot()["twoClientAcceptance"], "NOT_RUN")

    def test_wrong_profile_and_used_invitation_do_not_launch_any_game(self):
        self.connect()
        self.offer()
        wrong = self.app.store.create("Fabric", "1.21.1", "fabric")
        with patch.object(self.app, "play_steam_guest") as launch:
            self.action("steamAccept", id=wrong, token=TOKEN)
            self.wait_for(lambda s:s["error"] == "steam-game-version")
            launch.assert_not_called()
        self.assertFalse(any(row[0] == "join" for row in self.native.calls))
        self.action("steamDismiss", token=TOKEN)
        self.wait_for(lambda s:not s["invites"] and s["canRefreshFriends"])
        with self.assertRaises(HTTPError) as error:
            self.action("steamAccept", id=self.pid, token=TOKEN)
        self.assertEqual(error.exception.code, 400)

    def test_native_exception_is_not_exposed_as_ui_text(self):
        with patch.object(self.service, "_factory", side_effect=RuntimeError("raw-sdk-secret-lobby-token")):
            self.action("steamFriends")
            state = self.wait_for(lambda s:s["state"] == "context-blocked")
        self.assertEqual(state["error"], "steam-context-unavailable")
        self.assertNotIn("raw-sdk", json.dumps(state))
        self.assertFalse(state["contextReady"])

    def test_host_invite_revoke_and_loss_of_ownership_close_only_transport(self):
        self.connect()
        (self.folder / "logs").mkdir()
        mark = steam_game.LanLogMark.capture(self.folder)
        child = subprocess.Popen([sys.executable, "-u", "-c",
            "import socket,time; s=socket.socket(); s.bind(('127.0.0.1',0)); s.listen(); print(s.getsockname()[1],flush=True); time.sleep(60)"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        def cleanup_child():
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=5)
            child.stdout.close()
        self.addCleanup(cleanup_child)
        port = int(child.stdout.readline())
        run_id = self.app.coordinator.claim(self.pid, concurrent=True)
        slot = self.app.coordinator.run_slot(run_id)
        self.app.launch_runs[run_id] = {"profile":self.pid, "folder":self.folder, "slot":slot, "steamLogMark":mark}
        self.app._track_game(child, self.app.store.profile(self.pid), run_id=run_id, folder=self.folder, slot=slot)
        self.action("steamHost", id=self.pid)
        self.wait_for(lambda s:s["state"] == "waiting-lan")
        self.assertFalse(any(call[0] == "host" for call in self.native.calls))
        (self.folder / "logs/latest.log").write_text(f"[12:00:00] [Render thread/INFO]: Started serving on {port}\n")
        self.wait_for(lambda s:s["state"] == "hosting")
        self.action("steamInvite", friendId=PEER)
        self.wait_for(lambda s:bool(s["peers"]) and s["peers"][0]["canRevoke"])
        self.assertEqual(self.service.snapshot()["peers"][0]["state"], "invited")
        self.action("steamRevoke", peerId=PEER)
        self.wait_for(lambda s:not s["peers"] and s["canRefreshFriends"])
        self.assertIn(("revoke", int(PEER)), self.native.calls)
        with self.app.coordinator.record_lock:
            self.app.coordinator.claims[run_id]["stage"] = "prism"
        self.wait_for(lambda s:s["state"] == "peer-closed")
        self.assertIn(("close_room",), self.native.calls)
        self.assertIsNone(child.poll())

    def test_cancel_during_native_join_never_reaches_guest_launch(self):
        self.connect()
        self.offer()
        entered, release = threading.Event(), threading.Event()
        original = self.native.join
        def joining(token):
            entered.set()
            if not release.wait(4):
                raise RuntimeError("test join timed out")
            original(token)
        with patch.object(self.native, "join", side_effect=joining), patch.object(self.app, "play_steam_guest") as launch:
            self.action("steamAccept", id=self.pid, token=TOKEN)
            self.assertTrue(entered.wait(2))
            self.action("steamClose")
            release.set()
            self.wait_for(lambda s:s["state"] == "idle" and s["canRefreshFriends"])
            launch.assert_not_called()

    def test_close_during_helper_initialization_prevents_late_state_and_commands(self):
        entered, release = threading.Event(), threading.Event()
        def starting():
            entered.set()
            if not release.wait(4):
                raise RuntimeError("test init timed out")
            return self.native
        with patch.object(self.service, "_factory", side_effect=starting):
            self.action("steamFriends")
            self.assertTrue(entered.wait(2))
            self.action("steamClose")
            self.assertEqual(self.service.snapshot()["state"], "closing")
            release.set()
            state = self.wait_for(lambda s:s["state"] == "idle" and s["canRefreshFriends"])
        self.assertTrue(self.native.closed)
        self.assertFalse(state["contextReady"])
        self.assertIsNone(self.service._session)
        self.assertEqual(self.native.calls, [])

    def test_close_during_owned_endpoint_lookup_prevents_late_host_request(self):
        self.connect()
        entered, release = threading.Event(), threading.Event()
        owned = Mock(profile_id=self.pid, profile_name="Host")
        owned.valid.return_value = True
        def endpoint():
            entered.set()
            if not release.wait(4):
                raise RuntimeError("test endpoint lookup timed out")
            return object()
        owned.endpoint.side_effect = endpoint
        with patch.object(steam_game, "selected_game", return_value=owned), patch.object(self.native, "host_game") as host:
            self.action("steamHost", id=self.pid)
            self.assertTrue(entered.wait(2))
            self.assertTrue(self.service.snapshot()["canClose"])
            self.action("steamClose")
            self.assertEqual(self.service.snapshot()["state"], "closing")
            release.set()
            self.wait_for(lambda s:s["state"] == "idle" and s["canRefreshFriends"])
            host.assert_not_called()

    def test_close_during_game_preparation_cancels_before_java(self):
        self.connect()
        self.offer()
        entered, release = threading.Event(), threading.Event()
        def installing(*args, **kwargs):
            entered.set()
            if not release.wait(4):
                raise RuntimeError("test install timed out")
        with (
            patch.object(game, "install", side_effect=installing), patch.object(game, "launch_local") as launch,
            patch("main.skin_network.prepare_player"), patch.object(self.app.experience, "prepare_game_wardrobe"),
        ):
            self.action("steamAccept", id=self.pid, token=TOKEN)
            self.assertTrue(entered.wait(2))
            self.action("steamClose")
            release.set()
            self.wait_for(lambda s:s["state"] == "idle" and s["canRefreshFriends"])
            deadline = time.monotonic() + 3
            while self.app.job_snapshot()["busy"] and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertFalse(self.app.job_snapshot()["busy"])
            launch.assert_not_called()
            self.assertEqual(self.app.games, {})

    def test_cleanup_detaches_cancellation_even_if_native_close_raises(self):
        self.connect()
        remove = self.service._remove_cancel
        with patch.object(self.service, "_remove_cancel", wraps=remove) as removed, \
                patch.object(self.native, "close", side_effect=RuntimeError("native cleanup failed")):
            self.service.close(timeout=2)
            self.assertFalse(self.service._thread.is_alive())
            removed.assert_called_once()
        self.assertIsNone(self.service._session)

    def test_game_preparation_checks_native_loss_even_before_service_observer_catches_up(self):
        self.connect()
        self.offer()
        entered, release = threading.Event(), threading.Event()
        def installing(*args, **kwargs):
            entered.set()
            if not release.wait(4):
                raise RuntimeError("test install timed out")
        with (
            patch.object(game, "install", side_effect=installing), patch.object(game, "launch_local") as launch,
            patch("main.skin_network.prepare_player"), patch.object(self.app.experience, "prepare_game_wardrobe"),
        ):
            self.action("steamAccept", id=self.pid, token=TOKEN)
            self.assertTrue(entered.wait(2))
            with patch.object(self.service, "_tick"):
                self.native.data["bridge"]["closed"] = True
                release.set()
                deadline = time.monotonic() + 3
                while self.app.job_snapshot()["busy"] and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertFalse(self.app.job_snapshot()["busy"])
                launch.assert_not_called()
                self.assertFalse(self.app.job_snapshot()["ok"])
                self.assertEqual(self.app.games, {})

    def test_http_accept_routes_real_app_before_java_quickplay_and_owned_login_receipt(self):
        self._exercise_guest_lifecycle("no-streams")

    def test_confirmed_receipt_is_not_reused_for_another_proxy_connection(self):
        self._exercise_guest_lifecycle("new-epoch")

    def test_first_tcp_attempt_closed_before_login_receipt_does_not_stay_launching(self):
        self._exercise_guest_lifecycle("before-login-disconnect")

    def test_no_tcp_attempt_yet_waits_for_game_but_login_deadline_is_bounded(self):
        self._exercise_guest_lifecycle("login-deadline")

    @unittest.skipUnless(importlib.util.find_spec("minecraft_launcher_lib"), "pinned launcher dependency not installed")
    def _exercise_guest_lifecycle(self, disconnect):
        import minecraft_launcher_lib as mc
        self.connect()
        self.offer()
        cache = self.root / "game-cache"
        manifest = cache / "versions/1.21.1/1.21.1.json"
        manifest.parent.mkdir(parents=True)
        arguments = json.loads((Path(__file__).parent / "fixtures/minecraft-1.21.1-quickplay.json").read_text())["gameArguments"]
        manifest.write_text(json.dumps({"id":"1.21.1", "type":"release", "mainClass":"net.minecraft.client.main.Main",
                                        "libraries":[], "assets":"17", "assetIndex":{"id":"17"},
                                        "arguments":{"jvm":["-cp", "${classpath}"], "game":arguments}}))
        children, commands = [], []
        def spawn(command, **kwargs):
            self.assertIn("steamLogMark", next(iter(self.app.launch_runs.values())))
            commands.append(command)
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            children.append(child)
            return child
        def cleanup_children():
            for child in children:
                if child.poll() is None:
                    child.terminate()
                child.wait(timeout=5)
        self.addCleanup(cleanup_children)
        process_api = SimpleNamespace(Popen=spawn, DEVNULL=subprocess.DEVNULL,
                                      CREATE_NO_WINDOW=getattr(subprocess, "CREATE_NO_WINDOW", 0), TimeoutExpired=subprocess.TimeoutExpired)
        record = {"cache":str(cache), "id":"1.21.1", "version":"1.21.1", "loader":"vanilla"}
        with (
            patch.object(game, "install"), patch.object(game, "_record", return_value=record),
            patch.object(mc.natives, "extract_natives"), patch.object(game, "subprocess", process_api),
            patch("main.skin_network.prepare_player"), patch("main.skin_network.enforce_privacy"),
            patch.object(self.app.experience, "prepare_game_wardrobe"),
        ):
            self.action("steamAccept", id=self.pid, token=TOKEN)
            self.wait_for(lambda s:s["state"] == "launching" and self.service._guest is not None
                          and self.service._guest.game is not None, timeout=5)
            self.assertEqual(len(commands), 1)
            command = commands[0]
            self.assertEqual(command[command.index("--quickPlayMultiplayer") + 1], "127.0.0.1:12345")
            relative = command[command.index("--quickPlayPath") + 1]
            self.assertFalse((self.folder / relative).exists())
            self.assertEqual(self.service.snapshot()["state"], "launching")
            if disconnect == "before-login-disconnect":
                self.native.data["bridge"]["streams"] = 0
                self.wait_for(lambda s:s["state"] == "peer-closed")
                self.assertFalse((self.folder / relative).exists())
                self.assertIsNone(children[0].poll())
                return
            if disconnect == "login-deadline":
                self.native.data["bridge"].update(streams=0, connectionEpoch=0)
                time.sleep(0.3)  # One observer tick: absence of an attempt is not immediate failure.
                self.assertEqual(self.service.snapshot()["state"], "launching")
                self.service._guest.started_at = time.monotonic() - 181
                self.wait_for(lambda s:s["error"] == "steam-game-login-timeout")
                self.assertFalse((self.folder / relative).exists())
                self.assertIsNone(children[0].poll())
                return
            (self.folder / relative).write_text(json.dumps(receipt("127.0.0.1:12345")))
            state = self.wait_for(lambda s:s["state"] == "joined")
            self.assertEqual(state["twoClientAcceptance"], "NOT_RUN")
            self.assertFalse(self.app.state()["steam"]["productionReady"])
            if disconnect == "new-epoch":
                self.native.data["bridge"]["connectionEpoch"] += 1
            else:
                self.native.data["bridge"]["streams"] = 0
            self.wait_for(lambda s:s["state"] == "peer-closed")
            self.assertIsNone(children[0].poll(), "disconnecting Steam must leave the owned game alive")
            self.assertTrue((self.folder / relative).exists(), "historical receipt stays but cannot keep joined state")
            new_token = "new_current_invitation_1234567890"
            self.offer(new_token)
            self.action("steamRejoin", id=self.pid, token=new_token)
            self.wait_for(lambda s:s["error"] == "steam-guest-already-running")
            self.assertEqual(sum(call[0] == "join" for call in self.native.calls), 1)
            self.assertIsNone(children[0].poll())
            self.action("steamClose")
            self.wait_for(lambda s:s["state"] == "idle" and s["canRefreshFriends"])
        self.assertEqual(sum(call[0] == "join" for call in self.native.calls), 1)


class PublicSteamServiceTests(unittest.TestCase):
    def test_real_app_gate_cannot_be_enabled_by_http_like_parameters(self):
        with tempfile.TemporaryDirectory() as directory:
            app = App(Path(directory))
            try:
                self.assertFalse(app.state()["steam"]["runtimeAvailable"])
                self.assertEqual(app.steam.snapshot()["state"], "disabled")
                for action in SteamService.ACTIONS - SteamService.READ_ACTIONS:
                    with self.subTest(action=action), self.assertRaisesRegex(ValueError, "Steam"):
                        app.action(action, {"appId":480, "production":True, "enabled":True})
                self.assertIsNone(app.steam._thread)
            finally:
                app.close()


if __name__ == "__main__":
    unittest.main()
