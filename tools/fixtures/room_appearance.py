"""Actual App/M3/M4/M5 paths with owned Python IPC producers.

The producers explicitly substitute all Java/Minecraft/e4 observations. This
fixture proves the coordinator and file/wire boundaries, never live rendering.
"""
from __future__ import annotations

import hashlib
import io
import json
import multiprocessing
import os
from pathlib import Path
import secrets
import time
from types import SimpleNamespace
import uuid
from unittest.mock import patch

from PIL import Image

from launcher import room_appearance_adapter, room_appearance_protocol, room_join_adapter, room_join_protocol
from launcher import sessions
from tools.fixtures import room_join as m4

SCOPE = {**m4.SCOPE, "actualM5Coordinator": True, "actualM5Wire": True, "actualAppearanceIpc": True,
         "gameProfileAuthority": "controlled-parent-server-observation", "actualSkinRendering": False,
         "actualQuickSkinInterception": False, "sameLanLive": "NOT_RUN", "twoPcAcceptance": "NOT_RUN"}


def player(steam_id):
    return {"uuid": str(uuid.uuid5(uuid.NAMESPACE_DNS, "BlockHarbor M5 controlled " + steam_id)),
            "name": "Host" if steam_id == m4.HOST_STEAM else "Guest" + steam_id[-3:]}


def png(color):
    stream = io.BytesIO()
    Image.new("RGBA", (64, 64), color).save(stream, "PNG")
    return stream.getvalue()


def _ipc_child(directory, info, role, control):
    directory = Path(directory)
    appearance = directory.parent / "appearance"
    grants, guest, aliases, tombstones = {}, None, {}, set()
    sequence = command_sequence = appearance_sequence = appearance_command = applied = roster_applied = event_sequence = 0
    event = None
    fixed, appearance_fixed = {}, {}
    frozen = appearance_frozen = False
    try:
        while True:
            while control.poll():
                change = control.recv()
                action = change["action"]
                if action == "stop":
                    return
                if action == "fault":
                    fixed.update(change["fields"])
                elif action == "faultAppearance":
                    appearance_fixed.update(change["fields"])
                elif action == "freezeAppearance":
                    appearance_frozen = True
                elif action == "freeze":
                    frozen = True
                    if change.get("acknowledge"):
                        control.send({"action": "freeze-ack"})
                elif action == "guest" and guest is not None:
                    guest["state"] = change["state"]
                    if guest["state"] in {"transport-connected", "joined"}:
                        guest["admissionId"] = room_join_adapter.admission_id(guest["id"], aliases[guest["id"]])
                elif action == "host":
                    row = grants.get(change["id"])
                    if row is not None:
                        row["state"] = change["state"]
                        if row["state"] in {"admitted", "joined"}:
                            row["admissionId"] = room_join_adapter.admission_id(row["id"], aliases[row["id"]])
                        row["gameProfile"] = change.get("gameProfile", player(row["peerSteamId"])) if row["state"] == "joined" else None
                elif action == "skin":
                    raw = change.get("png")
                    digest = hashlib.sha256(raw).hexdigest() if raw is not None else None
                    if raw is not None:
                        target = appearance / "events" / (digest + ".png")
                        target.write_bytes(raw)
                    event_sequence += 1
                    event = {"eventId": change.get("eventId", secrets.token_hex(16)), "sequence": event_sequence,
                        "baseRevision": change.get("baseRevision", applied), "origin": "game", "sha256": digest,
                        "size": len(raw or b""), "model": change.get("model", "classic")}
            command_path = directory / "commands.json"
            if not frozen and command_path.is_file():
                command = m4._commands(command_path)
                if command["nonce"] == info["nonce"] and command["sequence"] > command_sequence:
                    for item in command["commands"]:
                        identifier, action = item["id"], item["action"]
                        if action in {"cancel", "revoke"}:
                            tombstones.add(identifier)
                            if guest is not None and action == "cancel" and guest["id"] == identifier:
                                guest["state"] = "cancelled"
                            if identifier in grants:
                                grants[identifier].update(state="revoked", gameProfile=None)
                        elif identifier not in tombstones:
                            aliases[identifier] = item["alias"]
                            if action == "allow":
                                grants[identifier] = {"id": identifier, "state": "ready", "worldSessionId": item["worldSessionId"],
                                    "peerSteamId": item["peerSteamId"], "admissionId": None, "gameProfile": None}
                            else:
                                guest = {"id": identifier, "state": "connecting", "worldSessionId": item["worldSessionId"],
                                    "hostSteamId": item["hostSteamId"], "admissionId": None}
                    command_sequence = command["sequence"]
            if not frozen:
                sequence += 1
                m4._atomic(directory / "status.json", {"format": room_join_adapter.STATUS_FORMAT,
                    **{key: info[key] for key in ("runId", "profileId", "slot", "snapshotId", "nonce")},
                    "pid": os.getpid(), "sequence": sequence, "commandSequence": command_sequence,
                    "steamId": info["expectedSteamId"], "identityPolicy": room_join_protocol.POLICY,
                    "ready": role == "host", "reason": "ready" if role == "host" else "open-lan-required",
                    "hostSession": m4.HOST_SESSION if role == "host" else None,
                    "worldSessionId": m4.WORLD if role == "host" else None,
                    "grants": list(grants.values()), "guest": guest, "localPlayer": player(info["expectedSteamId"]), **fixed})
            descriptor = appearance / "descriptor.json"
            if descriptor.is_file() and not appearance_frozen:
                identity = {key: value for key, value in json.loads(descriptor.read_text()).items() if key in room_appearance_adapter.IDENTITY}
                commands = appearance / "commands.json"
                if commands.is_file():
                    command = room_appearance_adapter.validate_command(m4._commands(commands))
                    if command["sequence"] > appearance_command and all(command[key] == value for key, value in identity.items()):
                        if command["local"] is not None:
                            applied = command["local"]["revision"]
                        if command["roster"] is not None:
                            roster_applied = command["roster"]["revision"]
                        appearance_command = command["sequence"]
                appearance_sequence += 1
                m4._atomic(appearance / "status.json", {"format": room_appearance_protocol.STATUS_FORMAT, **identity,
                    "pid": os.getpid(), "sequence": appearance_sequence, "commandSequence": appearance_command,
                    "ready": True, "reason": "ready", "appliedRevision": applied, "appliedRosterRevision": roster_applied,
                    "localPlayer": player(info["expectedSteamId"]), "localEvent": event, **appearance_fixed})
            time.sleep(.025)
    finally:
        control.close()


class OwnedGame(m4.OwnedGame):
    def __init__(self, directory, context, snapshot_id, role):
        super().__init__(directory, context, snapshot_id, role)
        self._process = multiprocessing.get_context("spawn").Process(
            target=_ipc_child, args=(str(self.directory), self.info, role, self._child), daemon=True)

    def appearance_plan(self, context):
        directory = self.directory.parent / "appearance"
        directory.mkdir()
        for name in ("blobs", "events", "received"):
            (directory / name).mkdir()
        identity = {key: self.info[key] for key in ("runId", "profileId", "slot", "snapshotId")}
        # Independent appearance nonce intentionally exercises the real route's
        # separate immutable channel; no accidental equality to M4 is assumed.
        identity.update(nonce=secrets.token_hex(32), sessionId=context.session_id)
        descriptor = directory / "descriptor.json"
        if context.png is not None:
            (directory / "blobs" / (context.sha256 + ".png")).write_bytes(context.png)
        # The controlled IPC reader can already be running. Publish the
        # descriptor last, in a single rename, after the texture is available.
        m4._atomic(descriptor, {"format": "BlockHarborRoomAppearance/1", **identity,
            "quickSkin": str(directory.parent / "controlled-quickskin.jar"), "quickSkinSha256": "1" * 64})
        digest = hashlib.sha256(descriptor.read_bytes()).hexdigest()
        def verify():
            if hashlib.sha256(descriptor.read_bytes()).hexdigest() != digest:
                raise ValueError("Controlled appearance descriptor changed")
        return SimpleNamespace(context=context, directory=directory, descriptor=descriptor, descriptor_sha256=digest,
                               info=identity, verify=verify)


class Fixture(m4.Fixture):
    def __init__(self, test, root):
        from launcher import skins
        test.enterContext(patch.object(m4, "OwnedGame", OwnedGame))
        super().__init__(test, root)
        self.process_identities = [sessions.process_identity(self.host_game.pid)]
        for app, color in ((self.host_app, (12, 180, 90, 255)), (self.guest_app, (50, 90, 220, 255))):
            app.store.set_many({"skinDigest": skins.save_texture(app.store.root, png(color)), "model": "classic"})
        self.ha, self.ga = self.host_app.room_appearance_service(), self.guest_app.room_appearance_service()
        seed = self.ha.prepare_run("a" * 32, self.host_files.original, 0, self.ha.capture_primary())
        self.ha.register(self.host_game.appearance_plan(seed))
        self.ha.attach(seed.run_id)
        self.wait(lambda: self.ha.cached_state()["sessions"][0]["canSelect"])

    def launch(self, cache, folder, nickname, **options):
        guard = options["before_start"]
        guard()
        context = options["join_context"]
        child = OwnedGame(self.root / ("guest-ipc-" + context["runId"]) / "join", context, self.source.snapshot_id, "guest")
        options["on_join_prepared"](child.plan)
        options["on_appearance_prepared"](child.appearance_plan(options["appearance_context"]))
        guard()
        guard()
        child.start()
        self.games.append(child)
        self.process_identities.append(sessions.process_identity(child.pid))
        self.launches.append({"runId": context["runId"], "guardCalls": 3, "child": child})
        return child

    def joined(self):
        identifier, child = self.ready_attempt()
        child.event("guest", state="joined")
        self.host_game.event("host", id=identifier, state="joined")
        self.wait(lambda: self.joined_row(identifier)["gameJoined"])
        self.wait(lambda: self.ga.cached_state()["sessions"] and self.ga.cached_state()["sessions"][0]["canSelect"])
        return identifier, child

    def appearance(self, *, host=False):
        return self.call(path="/api/room-appearance", host=host)

    def share(self, *, host=False, sharing="room"):
        row = self.appearance(host=host)["sessions"][0]
        return self.call("roomAppearanceSharing", host=host, runId=row["runId"], appearanceSessionId=row["appearanceSessionId"],
                         expectedRevision=row["revision"], sharing=sharing)

    def local_window(self):
        """A second owned JVM of the same profile, without another admission."""
        app = self.guest_app
        run_id = app.coordinator.claim(self.guest_files.pid, concurrent=True)
        slot = app.coordinator.run_slot(run_id)
        context = {"runId": run_id, "profileId": self.guest_files.pid, "slot": slot, "expectedSteamId": m4.GUEST_STEAM}
        child = OwnedGame(self.root / ("local-ipc-" + run_id) / "join", context, self.source.snapshot_id, "guest")
        self.gj.register(child.plan)
        seed = self.ga.prepare_run(run_id, self.guest_files.pid, slot, self.ga.capture_primary())
        self.ga.register(child.appearance_plan(seed))
        child.start()
        self.games.append(child)
        self.process_identities.append(sessions.process_identity(child.pid))
        self.gj.attach(run_id, child, sessions.process_identity(child.pid))
        self.ga.attach(run_id)
        self.wait(lambda: next(row for row in self.ga.cached_state()["sessions"] if row["runId"] == run_id)["canSelect"])
        return run_id, child

    def add_guest(self):
        """A third App connected only to the host, exercising actual star relay."""
        import main
        from launcher import room_exchange, room_join, room_transport, skins
        from test_room_transport import MemoryProvider
        from test_run_candidate_recheck import CandidateFixture
        steam_id = "76561198000000003"
        app = main.App(self.root / "third")
        self.test.addCleanup(lambda: app.close(timeout=2))
        files = CandidateFixture(app.store)
        provider = MemoryProvider("third")
        provider.local_identity = lambda: steam_id
        transport = room_transport.RoomTransport(provider)
        exchange = room_exchange.RoomExchange(app.store, transport, source_resolver=lambda *_: None)
        joins = room_join.RoomJoins(exchange, app.guest_preparations, support=m4.SUPPORT)
        app.room_exchange, app.room_join = exchange, joins
        service = app.room_appearance_service()
        app.store.set_many({"mode": "local", "nickname": "Third", "memory": "1024", "model": "classic",
                            "skinDigest": skins.save_texture(app.store.root, png((190, 90, 40, 255)))})
        self.test.enterContext(patch.object(app.experience, "prepare_game_wardrobe", return_value={}))
        self.test.enterContext(patch.object(app, "_execution_factory", return_value=lambda: None))
        exchange.refresh()
        # Publish both in-memory links before a background poll can send hello.
        with self.ht._lock, transport._lock:
            hh, gh = self.ht.authenticated("steam:" + steam_id, "Owned third"), transport.authenticated("steam:" + m4.HOST_STEAM, "Owned host")
            self.hp.links[hh], provider.links[gh] = (provider, gh), (self.hp, hh)
        self.wait(lambda: exchange.cached_state()["peers"] and len(self.host.cached_state()["peers"]) == 2)
        peer_id = self.host._public_peers["steam:" + steam_id]
        preview = self.host.preview_host("a" * 32, self.source.snapshot_id)
        offer = self.host.grant(preview["previewId"], 1, peer_id, content_ids=[row["contentId"] for row in preview["files"]])
        remote = self.wait(lambda: next(iter(exchange.cached_state()["rooms"]), None))
        exchange.fetch_offer(remote["peerId"], remote["id"], remote["revision"])
        offered = self.wait(lambda: next(iter(exchange.cached_state()["offers"]), None))
        target = exchange.accept(offered["id"], 1, allow_executable=True, allow_catalog=False)
        exchange.receive(target)
        prep = app.guest_preparations.reserve("b" * 10, self.source.snapshot_id, self.source.manifest,
                                            mode="existing", profile_id=files.pid)
        app.guest_preparations.run(prep["operationId"])
        self.hj.grant(offer, 1)
        started = app.room_join_action("roomJoinStart", {"targetId": target, "revision": 1,
            "operationId": prep["operationId"], "profileId": files.pid})
        identifier = started["itemId"]
        self.wait(lambda: next(row for row in joins.cached_state()["joins"] if row["id"] == identifier)["phase"] == "connecting")
        child = self.launches[-1]["child"]
        child.event("guest", state="joined")
        self.host_game.event("host", id=identifier, state="joined")
        self.wait(lambda: next(row for row in joins.cached_state()["joins"] if row["id"] == identifier)["gameJoined"])
        self.wait(lambda: service.cached_state()["sessions"] and service.cached_state()["sessions"][0]["canSelect"])
        return SimpleNamespace(app=app, service=service, exchange=exchange, joins=joins, provider=provider,
                               transport=transport, child=child, join_id=identifier, offer=offer, steam_id=steam_id)
