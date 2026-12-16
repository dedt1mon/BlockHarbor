"""Owned M4 IPC children, real App/API, M3 framing and M2 guarded launch.

Python children deliberately substitute Minecraft/e4 callbacks. No Steam client,
Minecraft entrypoint, game authentication or live join is exercised here.
"""
from __future__ import annotations

import copy
import errno
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import secrets
import stat
import sys
import threading
import time
import traceback
from types import SimpleNamespace
from unittest.mock import patch
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[2]
for directory in (ROOT, ROOT / "tests"):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))

from launcher import room_join_adapter, room_join_protocol, sessions

HOST_STEAM = "76561198000000001"
GUEST_STEAM = "76561198000000002"
WORLD = "e" * 32
HOST_SESSION = "f" * 32
SUPPORT = {"supported": True, "recipe": room_join_protocol.RECIPE, "adapter": room_join_protocol.ADAPTER,
           "liveGameAcceptance": "NOT_RUN", "reason": "ready"}
_WINDOWS = sys.platform == "win32"
SCOPE = {"carrier": "controlled-authenticated-memory", "identityAuthority": "trusted-parent-fixture",
         "sourceAuthority": "controlled-revocable-source", "ipcProducer": "owned-python-children",
         "actualAppRoutes": True, "actualM3Protocol": True, "actualM2ReadyGuard": True,
         "actualM4Coordinator": True, "actualPidBirthReader": True, "actualExecutionFreeze": False,
         "actualJavaAdapter": False, "steamClientUsed": False, "minecraftMainInvoked": False,
         "liveSteam": "NOT_RUN", "liveGameAcceptance": "NOT_RUN", "twoPcAcceptance": "NOT_RUN"}


def _atomic(path, value):
    temporary = path.with_suffix(".tmp")
    try:
        temporary.write_text(json.dumps(value), encoding="utf-8")
        deadline = time.monotonic() + 1.0
        while True:
            try:
                os.replace(temporary, path)
                return
            except PermissionError as error:
                # Match the real Java producer's bounded Windows publication
                # retry. The old complete report stays visible until rename;
                # persistent denial still terminates this controlled producer.
                if (not _WINDOWS or getattr(error, "winerror", None) not in {5, 32, 33}
                        or time.monotonic() >= deadline):
                    raise
                time.sleep(.01)
    finally:
        temporary.unlink(missing_ok=True)


def _commands(path):
    # Follow JoinFiles.commands: at most eight reads with seven 5 ms pauses.
    # The Windows CRT can report an open denial as errno 13 without a
    # WinError, so do not invent one. Other failures and JSON parsing stay fatal.
    def ordinary(info):
        return (stat.S_ISREG(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400
                and 0 < info.st_size <= 32768)

    for attempt in range(8):
        before = path.lstat()
        try:
            raw = path.read_text("utf-8")
        except PermissionError as error:
            if not _WINDOWS or error.errno != errno.EACCES or attempt >= 7:
                raise
            if not ordinary(before) or not ordinary(path.lstat()):
                raise
            time.sleep(.005)
        else:
            return json.loads(raw)


def _ipc_child(directory, info, role, control):
    directory = Path(directory)
    grants, guest, aliases, tombstones = {}, None, {}, set()
    sequence = command_sequence = 0
    fixed = {}
    frozen = False
    paused = False
    try:
        while True:
            ack_fault = False
            while control.poll():
                event = control.recv()
                if event["action"] == "stop":
                    return
                if event["action"] == "fault":
                    fixed.update(event["fields"])
                    ack_fault = ack_fault or event.get("acknowledge") is True
                elif event["action"] == "freeze":
                    frozen = True
                    if event.get("acknowledge") is True:
                        # This ACK fences both command reads and status writes;
                        # control messages (including stop) remain available.
                        paused = True
                        control.send({"action": "freeze-ack"})
                elif event["action"] == "guest" and guest is not None:
                    guest["state"] = event["state"]
                    if event["state"] in {"transport-connected", "joined"}:
                        guest["admissionId"] = room_join_adapter.admission_id(guest["id"], aliases[guest["id"]])
                elif event["action"] == "host":
                    row = grants.get(event["id"])
                    if row is not None:
                        row["state"] = event["state"]
                        if event["state"] in {"admitted", "joined"}:
                            row["admissionId"] = room_join_adapter.admission_id(row["id"], aliases[row["id"]])
            commands = directory / "commands.json"
            if not paused and commands.is_file():
                value = _commands(commands)
                if value["nonce"] == info["nonce"] and value["sequence"] > command_sequence:
                    for cmd in value["commands"]:
                        identifier, action = cmd["id"], cmd["action"]
                        if action in {"cancel", "revoke"}:
                            tombstones.add(identifier)
                            if action == "cancel" and guest and guest["id"] == identifier:
                                guest["state"] = "cancelled"
                            if identifier in grants:
                                grants[identifier]["state"] = "revoked"
                        elif identifier not in tombstones:
                            aliases[identifier] = cmd["alias"]
                            if action == "allow":
                                if len(grants) >= 64:
                                    retired = next((key for key, row in grants.items() if row["state"] in {"revoked", "expired", "failed"}), None)
                                    if retired is not None:
                                        grants.pop(retired)
                                grants[identifier] = {"id": identifier, "state": "ready", "worldSessionId": cmd["worldSessionId"],
                                                      "peerSteamId": cmd["peerSteamId"], "admissionId": None}
                            else:
                                guest = {"id": identifier, "state": "connecting", "worldSessionId": cmd["worldSessionId"],
                                         "hostSteamId": cmd["hostSteamId"], "admissionId": None}
                    command_sequence = value["sequence"]
            if not frozen:
                sequence += 1
                # This M4 fixture proves admissions only. It deliberately has
                # no M5 server-observed GameProfile authority.
                value = {"format": room_join_adapter.LEGACY_STATUS_FORMAT,
                    **{key: info[key] for key in ("runId", "profileId", "slot", "snapshotId", "nonce")},
                    "pid": os.getpid(), "sequence": sequence, "commandSequence": command_sequence,
                    "steamId": info["expectedSteamId"], "identityPolicy": room_join_protocol.POLICY,
                    "ready": role == "host", "reason": "ready" if role == "host" else "open-lan-required",
                    "hostSession": HOST_SESSION if role == "host" else None, "worldSessionId": WORLD if role == "host" else None,
                    "grants": list(grants.values()), "guest": guest, **fixed}
                _atomic(directory / "status.json", value)
                # Do not let the parent inspect a pre-fault snapshot when the
                # child is descheduled between receiving and publishing.
                if ack_fault:
                    control.send({"action": "fault-ack"})
            time.sleep(.025)
    finally:
        control.close()


class OwnedGame:
    def __init__(self, directory, context, snapshot_id, role):
        self.directory = Path(directory).resolve()
        self.directory.mkdir(parents=True)
        self.info = {**context, "snapshotId": snapshot_id, "nonce": secrets.token_hex(32)}
        self.descriptor = self.directory / "descriptor.json"
        data = json.dumps({"format": "BlockHarborWorldJoin/1", **self.info}, sort_keys=True).encode()
        self.descriptor.write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        def verify():
            if hashlib.sha256(self.descriptor.read_bytes()).hexdigest() != digest:
                raise ValueError("Controlled descriptor changed")
        self.plan = SimpleNamespace(directory=self.directory, descriptor=self.descriptor,
                                    descriptor_sha256=digest, info=self.info, verify=verify)
        spawn = multiprocessing.get_context("spawn")
        self.control, child = spawn.Pipe()
        self._process = spawn.Process(target=_ipc_child, args=(str(self.directory), self.info, role, child), daemon=True)
        self._child = child

    def start(self):
        self._process.start()
        self._child.close()
        return self

    @property
    def pid(self):
        return self._process.pid

    def poll(self):
        return self._process.exitcode

    def event(self, action, *, acknowledge=False, **fields):
        if acknowledge and action not in {"freeze", "fault"}:
            raise ValueError("Unsupported publisher acknowledgement")
        message = {"action": action, **fields}
        if acknowledge:
            message["acknowledge"] = True
        self.control.send(message)
        if acknowledge:
            if not self.control.poll(3):
                raise TimeoutError("Owned publisher did not acknowledge " + action)
            if self.control.recv() != {"action": action + "-ack"}:
                raise ValueError("Unexpected owned publisher acknowledgement")

    def close(self):
        if self._process.pid is None:
            return
        try:
            if self._process.is_alive():
                try:
                    self.event("stop")
                except BrokenPipeError:
                    # The child can close its pipe between is_alive and send.
                    # Still reap this owned process; do not retry the message.
                    pass
                finally:
                    self._process.join(3)
                    if self._process.is_alive():
                        self._process.terminate()
                        self._process.join(3)
        finally:
            self.control.close()


class Fixture:
    """Use a unittest case as the explicit cleanup/patch owner."""
    def __init__(self, test, root):
        import main
        from launcher import e4steam, game, product, room_exchange, room_join, room_transport, run_preparation, skin_network
        from test_room_exchange import Source
        from test_room_transport import MemoryProvider
        from test_run_candidate_recheck import CandidateFixture

        self.test, self.root = test, Path(root).resolve()
        self.games = []
        self.launches = []
        self.ipc_failures = []
        original_read = room_join_adapter.RunBridge.read
        def observed_read(bridge):
            try:
                return original_read(bridge)
            except room_join_adapter.AdapterUnavailable as error:
                if error.reason == "adapter-unavailable" and error.__context__ is not None:
                    # Exception class and source locations only; no private
                    # descriptor, nonce, packet body or arbitrary report value.
                    cause = error.__context__
                    self.ipc_failures.append(type(cause).__name__ + ": " + "; ".join(
                        frame.name + ":" + str(frame.lineno) for frame in traceback.extract_tb(cause.__traceback__)))
                raise
        test.enterContext(patch.object(room_join_adapter.RunBridge, "read", new=observed_read))
        test.enterContext(patch.object(product, "DEVELOPMENT_FRIENDS_ENABLED", True))
        test.enterContext(patch.object(product, "_identity", product.make_identity("development", "1234567890abcdef1234567890abcdef12345678")))
        test.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.root), "XDG_DATA_HOME": str(self.root)}))
        test.enterContext(patch.object(run_preparation, "_windows_x64", return_value=True))
        self.host_app, self.guest_app = main.App(self.root / "host"), main.App(self.root / "guest")
        test.addCleanup(self.close)
        self.host_files, self.guest_files = CandidateFixture(self.host_app.store), CandidateFixture(self.guest_app.store)
        test.assertEqual(self.host_files.manifest, self.guest_files.manifest)
        self.source = Source(self.host_files.snapshot)
        self.source._manifest = self.host_files.manifest
        self.hp, self.gp = MemoryProvider("host"), MemoryProvider("guest")
        self.hp.local_identity = lambda: HOST_STEAM
        self.gp.local_identity = lambda: GUEST_STEAM
        self.ht, self.gt = room_transport.RoomTransport(self.hp), room_transport.RoomTransport(self.gp)
        self.host = room_exchange.RoomExchange(self.host_app.store, self.ht, source_resolver=lambda *_: self.source)
        self.guest = room_exchange.RoomExchange(self.guest_app.store, self.gt, source_resolver=lambda *_: None)
        self.host_app.room_exchange, self.guest_app.room_exchange = self.host, self.guest
        self.hj = room_join.RoomJoins(self.host, self.host_app.guest_preparations, support=SUPPORT)
        self.gj = room_join.RoomJoins(self.guest, self.guest_app.guest_preparations, support=SUPPORT)
        self.host_app.room_join, self.guest_app.room_join = self.hj, self.gj
        # Exact byte-selected production recipes are covered by execution route
        # tests. This boundary fixture uses tiny owned inputs, never downloads.
        test.enterContext(patch.object(room_join, "supports_manifest", side_effect=lambda value: value == self.source.manifest))
        context = {"runId": "a" * 32, "profileId": self.host_files.original, "slot": 0, "expectedSteamId": HOST_STEAM}
        self.host_game = OwnedGame(self.root / "host-ipc" / "join", context, self.source.snapshot_id, "host")
        self.hj.register(self.host_game.plan)
        self.host_game.start()
        self.games.append(self.host_game)
        process = sessions.process_identity(self.host_game.pid)
        self.source.binding = (context["runId"], context["profileId"], 0, "b" * 32, process["pid"], process["birth"],
                               self.source.snapshot_id, WORLD, "c" * 32, "d" * 64)
        self.hj.attach(context["runId"], self.host_game, process)
        self.host.refresh()
        self.guest.refresh()
        # Publish both in-memory links before a background poll can send hello.
        with self.ht._lock, self.gt._lock:
            hh = self.ht.authenticated("steam:" + GUEST_STEAM, "Owned guest")
            gh = self.gt.authenticated("steam:" + HOST_STEAM, "Owned host")
            self.hp.links[hh], self.gp.links[gh] = (self.gp, gh), (self.hp, hh)
        self.wait(lambda: self.host.cached_state()["peers"] and self.guest.cached_state()["peers"])
        preview = self.host.preview_host(context["runId"], self.source.snapshot_id)
        self.offer = self.host.grant(preview["previewId"], 1, self.host.cached_state()["peers"][0]["id"],
                                    content_ids=[row["contentId"] for row in preview["files"]])
        remote = self.wait(lambda: next(iter(self.guest.cached_state()["rooms"]), None))
        self.guest.fetch_offer(remote["peerId"], remote["id"], remote["revision"])
        offered = self.wait(lambda: next(iter(self.guest.cached_state()["offers"]), None))
        self.target = self.guest.accept(offered["id"], 1, allow_executable=True, allow_catalog=False)
        self.guest.receive(self.target)
        prep = self.guest_app.guest_preparations.reserve("a" * 10, self.source.snapshot_id, self.source.manifest,
                                                       mode="existing", profile_id=self.guest_files.pid)
        self.operation = prep["operationId"]
        self.guest_app.guest_preparations.run(self.operation)
        self.guest_app.store.set_many({"mode": "local", "nickname": "Fixture", "memory": "1024"})
        self.servers = []
        for app in (self.host_app, self.guest_app):
            server = main.Server(("127.0.0.1", 0), main.Handler)
            server.app = app
            thread = threading.Thread(target=lambda server=server: server.serve_forever(poll_interval=.01), daemon=True)
            thread.start()
            self.servers.append((server, thread))
        self.opener = build_opener(ProxyHandler({}))
        self.gj.refresh()
        self.wait(lambda: self.hj.cached_state()["hosts"] and self.hj.cached_state()["hosts"][0]["canGrant"])
        test.enterContext(patch.object(e4steam, "ensure_if_supported", return_value=False))
        test.enterContext(patch.object(e4steam, "installed", return_value=True))
        test.enterContext(patch.object(skin_network, "prepare_player", return_value={}))
        test.enterContext(patch.object(skin_network, "enforce_privacy"))
        test.enterContext(patch.object(self.guest_app.experience, "prepare_game_wardrobe", return_value={}))
        test.enterContext(patch.object(main.builtin_mods, "require_loader"))
        test.enterContext(patch.object(game, "install", return_value="neoforge-21.1.267"))
        test.enterContext(patch.object(game, "prepare_launch", return_value=SimpleNamespace(
            version="1.21.1", loader="neoforge", loader_version="21.1.267", java=None)))
        test.enterContext(patch.object(self.guest_app, "_execution_factory", return_value=lambda: None))
        test.enterContext(patch.object(game, "launch_local", side_effect=self.launch))

    def launch(self, cache, folder, nickname, **options):
        guard = options["before_start"]
        guard()
        context = options["join_context"]
        child = OwnedGame(self.root / ("guest-ipc-" + context["runId"]) / "join", context, self.source.snapshot_id, "guest")
        options["on_join_prepared"](child.plan)
        guard()
        guard()
        child.start()
        self.games.append(child)
        self.launches.append({"runId": context["runId"], "guardCalls": 3, "child": child})
        return child

    def call(self, action=None, *, host=False, path=None, auth=True, **params):
        app = self.host_app if host else self.guest_app
        server = self.servers[0 if host else 1][0]
        headers = {"Authorization": "Bearer " + app.token} if auth else {}
        data = None
        if action is not None:
            data = json.dumps({"action": action, **params}).encode()
            headers["Content-Type"] = "application/json"
        request = Request(f"http://127.0.0.1:{server.server_port}" + (path or "/api/action"), data=data, headers=headers)
        with self.opener.open(request, timeout=12) as result:
            return json.loads(result.read())

    def start(self):
        return self.call("roomJoinStart", targetId=self.target, revision=1,
                         operationId=self.operation, profileId=self.guest_files.pid)

    def grant(self):
        return self.call("roomJoinGrant", host=True, offerId=self.offer, revision=1)

    def joined_row(self, join_id):
        return next(row for row in self.gj.cached_state()["joins"] if row["id"] == join_id)

    def wait(self, condition, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = condition()
            if value:
                return value
            time.sleep(.025)
        raise AssertionError("Owned M4 fixture did not reach its bounded condition")

    def ready_attempt(self):
        self.grant()
        ack = self.start()
        identifier = ack["itemId"]
        def ready():
            row = self.joined_row(identifier)
            if row["phase"] in room_join_protocol.TERMINAL:
                raise AssertionError("Owned attempt terminated before connect: " + repr(row) + " / " + repr(self.guest_app.job_snapshot().get("message"))
                                     + " / IPC checks: " + repr(self.ipc_failures[-3:]))
            return row["phase"] == "connecting"
        self.wait(ready)
        return identifier, self.launches[-1]["child"]

    def close(self):
        for app in (getattr(self, "guest_app", None), getattr(self, "host_app", None)):
            if app is not None:
                app.close(timeout=2)
        for server, thread in getattr(self, "servers", []):
            server.shutdown()
            server.server_close()
            thread.join(2)
        for process in self.games:
            process.close()
