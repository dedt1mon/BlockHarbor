"""Owned-process M3 protocol fixture, with no Steam client or Minecraft.

The parent prebinds identities to private pipe endpoints. Source observation is
an explicitly controlled revocable fixture. Stores, captures, exchange service,
binary framing, receive journals, verified imports and M2 copying are real.
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import multiprocessing
import os
from pathlib import Path
import threading
import time
import traceback
import zipfile

from launcher import room_content, room_exchange, room_transport, run_candidates
from launcher import run_manifest, run_materialize, run_preparation, sessions
from launcher.store import Store
from tools.fixtures.room_transport.pipe_provider import PipeProvider


RUNTIME = dict(run_preparation.RUNTIME)
RUN_ID = "1" * 32
SCOPE = {"carrier": "owned-process-pipe", "identityAuthority": "trusted-parent-fixture",
         "sourceAuthority": "controlled-revocable-fixture", "actualExchangeService": True,
         "actualContentJournals": True, "actualVerifiedImport": True, "actualM2Copy": True,
         "steamClientUsed": False, "liveSteam": "NOT_RUN", "minecraftMainInvoked": False,
         "worldOpened": False, "gameInstalled": False, "twoPcAcceptance": "NOT_RUN"}


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def payloads():
    values = {}
    for index, size in enumerate((4096, 180_000, 350_000)):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
            descriptor = 'modLoader="javafml"\nloaderVersion="[4,)"\nlicense="MIT"\n[[mods]]\nmodId="owned%d"\nversion="1.0"\n' % index
            for name, data in (("META-INF/neoforge.mods.toml", descriptor.encode()),
                               ("owned/non-executable-data.bin", hashlib.shake_256(f"owned-data-{index}".encode()).digest(size))):
                info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                info.create_system = 3
                archive.writestr(info, data)
        values[f"mods/{index:02d}-owned.jar"] = output.getvalue()
    return values


def inventory():
    return {path: {"size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                   "sha512": hashlib.sha512(data).hexdigest()}
            for path, data in sorted(payloads().items())}


class _Source:
    def __init__(self, captured, generation):
        self._manifest = copy.deepcopy(captured.manifest)
        self.snapshot_id = captured.snapshot_id
        self.binding = ("explicit-controlled-source", generation)
        self.composition = {"status": "partial", "components": {
            "execution": "unavailable", "sharedConfigs": "unavailable", "scripts": "not-required",
            "serverConfig": "unavailable", "worldResources": "unavailable"}}
        self.active = True
        self.checks = 0

    @property
    def manifest(self):
        return copy.deepcopy(self._manifest)

    def check(self):
        self.checks += 1
        if not self.active:
            raise ValueError("Controlled source was revoked")


def _worker(role, root, transport_connection, control):
    root = Path(root)
    provider = service = None
    try:
        store = Store(root)
        data = payloads()
        sources, captured = [], None
        if role == "host":
            folder = root / "owned-source"
            for name, body in data.items():
                path = folder / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(body)
            private = folder / "saves/private/level.dat"
            private.parent.mkdir(parents=True)
            private.write_bytes(b"private fixture world must not be selected")
            captured = run_manifest.capture(root, folder, RUNTIME)
            sources.append(_Source(captured, 1))
        elif role == "guest":
            folder = root / "owned-local-seed"
            name = sorted(data)[0]
            path = folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data[name])
            run_manifest.capture(root, folder, RUNTIME)

        def resolve(run_id, snapshot_id):
            if (role != "host" or run_id != RUN_ID or snapshot_id != captured.snapshot_id):
                raise ValueError("No controlled local source")
            sources[-1].check()
            return sources[-1]

        if transport_connection is None:
            transport = room_transport.create_transport()
        else:
            provider = PipeProvider(transport_connection, peer_id="owned-guest" if role == "host" else "owned-host",
                                    display_name="Owned guest fixture" if role == "host" else "Owned host fixture")
            transport = room_transport.RoomTransport(provider)
        requests = []
        original_send = transport.send

        def record_send(peer, header, payload=b""):
            if isinstance(header, dict) and header.get("type") == "object-request":
                requests.append({key: header[key] for key in ("objectId", "offset", "length")})
            return original_send(peer, header, payload)

        transport.send = record_send
        service = room_exchange.RoomExchange(store, transport, source_resolver=resolve)
        interruption = {"armed": False, "hit": False}

        def checkpoint(name, target_id):
            if name != "append-committed" or not interruption["armed"]:
                return
            with store.connection() as db:
                rows = list(db.execute("SELECT received,complete FROM room_receive_objects WHERE target_id=?", (target_id,)))
            if any(row["complete"] == 1 for row in rows) and any(row["complete"] == 0 and row["received"] > 0 for row in rows):
                interruption.update(armed=False, hit=True)
                raise OSError("Owned fixture interruption after committed partial bytes")

        room_content._checkpoint = checkpoint

        def local_evidence(target_id):
            entries = inventory()
            cached = {}
            for name, entry in entries.items():
                value = {"path": name, "kind": "mod", "role": "unknown", **entry}
                try:
                    run_manifest.verified_object(root, value)
                    cached[name] = True
                except (OSError, ValueError):
                    cached[name] = False
            with store.connection() as db:
                partial = [dict(row) for row in db.execute(
                    "SELECT object_id,received,complete FROM room_receive_objects WHERE target_id=? ORDER BY object_id", (target_id,))]
            return {"cached": cached, "objects": partial, "interruptionHit": interruption["hit"]}

        identity = sessions.process_identity(os.getpid())
        control.send({"ready": True, "role": role, "process": identity,
                      "snapshotId": None if captured is None else captured.snapshot_id,
                      "manifest": None if captured is None else captured.manifest})
        while True:
            if not control.poll(30):
                raise TimeoutError("Owned fixture command deadline")
            request = control.recv()
            command, arguments = request["command"], request["arguments"]
            try:
                if command == "refresh":
                    service.refresh()
                    value = service.cached_state()
                elif command == "state":
                    value = service.cached_state()
                elif command == "preview":
                    value = service.preview_host(RUN_ID, captured.snapshot_id)
                elif command == "grant":
                    value = service.grant(arguments["previewId"], arguments["revision"], arguments["peerId"],
                                          content_ids=arguments["contentIds"])
                elif command == "fetch":
                    service.fetch_offer(arguments["peerId"], arguments["roomId"], arguments["revision"])
                    value = None
                elif command == "accept":
                    value = service.accept(arguments["offerId"], arguments["revision"],
                                           allow_executable=arguments["allowExecutable"], allow_catalog=False)
                elif command == "receive":
                    interruption["armed"] = arguments.get("interrupt", False)
                    value = service.receive(arguments["targetId"])
                elif command == "resume":
                    value = service.resume(arguments["targetId"])
                elif command == "cancel":
                    service.cancel(arguments["targetId"])
                    value = None
                elif command == "source-change":
                    sources[-1].active = False
                    sources.append(_Source(captured, len(sources) + 1))
                    value = {"generation": len(sources)}
                elif command == "evidence":
                    value = {"state": service.cached_state(), "local": local_evidence(arguments["targetId"]),
                             "objectRequests": copy.deepcopy(requests)}
                elif command == "resolve":
                    value = service.resolve_received_target(arguments["targetId"], arguments["revision"])
                elif command == "accepted-proof":
                    # This fixture owns both identities and all bytes. This is
                    # a private receipt read, never a production/browser API.
                    value = service.content._row(arguments["targetId"])["payload"]
                elif command == "copy":
                    manifest = service.resolve_received_target(arguments["targetId"], arguments["revision"])
                    before = store.get("active")
                    copied = run_materialize.create_profile(store, run_manifest.manifest_id(manifest),
                        name="Owned M3 received copy", select_on_commit=False, allow_catalog=False)
                    folder = store.folder(copied["id"])
                    files = {entry["path"]: run_manifest._read_file(folder / entry["path"], maximum=entry["size"], private=True)
                             for entry in manifest["files"]}
                    distinct = all(not os.path.samestat((folder / entry["path"]).stat(),
                                       run_manifest.verified_object(root, entry).stat()) for entry in manifest["files"])
                    value = {"copy": copied, "files": files, "independentFiles": distinct,
                             "activeUnchanged": before == store.get("active"),
                             "candidates": run_candidates.find(store, manifest, busy=lambda _pid: False)}
                elif command == "close":
                    service.close(timeout=2)
                    value = {"state": service.cached_state(), "provider": None if provider is None else provider.evidence()}
                    control.send({"request": request["request"], "ok": True, "value": value})
                    break
                else:
                    raise ValueError("Unknown owned fixture command")
                control.send({"request": request["request"], "ok": True, "value": value})
            except Exception as error:
                control.send({"request": request["request"], "ok": False, "errorType": type(error).__name__,
                              "error": str(error)})
    except BaseException as error:
        try:
            control.send({"fatal": type(error).__name__, "error": str(error), "traceback": traceback.format_exc()})
        except (OSError, EOFError):
            pass
    finally:
        if service is not None:
            try:
                service.close(timeout=2)
            except Exception:
                pass
        control.close()


class _Child:
    def __init__(self, context, role, root, endpoint):
        self._parent, child = context.Pipe(duplex=True)
        self.process = context.Process(target=_worker, args=(role, str(root), endpoint, child), name="owned-m3-" + role)
        self._sequence = 0
        self._stopped = False
        try:
            self.process.start()
            self.ready = self._read(30)
            _require(self.ready.get("ready") is True, "Owned worker failed: " + repr(self.ready))
        except BaseException:
            # Construction has not returned, so exercise() cannot yet own
            # this child in its cleanup list. Reap it at this boundary too.
            if self.process.pid is not None:
                self.stop()
            else:
                self._parent.close()
            raise
        finally:
            child.close()
            if endpoint is not None:
                endpoint.close()

    def _read(self, timeout):
        if not self._parent.poll(timeout):
            raise TimeoutError("Owned M3 process response deadline")
        return self._parent.recv()

    def call(self, command, *, allow_error=False, **arguments):
        self._sequence += 1
        self._parent.send({"request": self._sequence, "command": command, "arguments": arguments})
        result = self._read(30)
        _require(result.get("request") == self._sequence, "Owned process response binding differs: " + repr(result))
        if allow_error:
            return result
        _require(result.get("ok") is True, "Owned command failed: " + repr(result))
        return result["value"]

    def stop(self):
        if self._stopped:
            return
        if self.process.is_alive():
            self.process.terminate()
        self.process.join(5)
        if self.process.is_alive():
            self.process.kill()
            self.process.join(5)
        self._parent.close()
        _require(not self.process.is_alive(), "Owned child could not be stopped")
        self.process.close()
        self._stopped = True

    def finish(self):
        result = self.call("close")
        self.process.join(5)
        _require(not self.process.is_alive() and self.process.exitcode == 0, "Owned worker did not stop cleanly")
        return result


def _wait(child, predicate):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        state = child.call("state")
        if predicate(state):
            return state
        threading.Event().wait(.025)
    raise TimeoutError("Owned M3 state deadline: " + json.dumps(state, sort_keys=True))


def exercise(folder):
    context = multiprocessing.get_context("spawn")
    endpoint_host, endpoint_guest = context.Pipe(duplex=True)
    children = []
    try:
        host = _Child(context, "host", folder / "host", endpoint_host)
        children.append(host)
        guest = _Child(context, "guest", folder / "guest", endpoint_guest)
        children.append(guest)
        host.call("refresh")
        guest.call("refresh")
        host_state = _wait(host, lambda state: any(row["available"] for row in state["peers"]))
        _wait(guest, lambda state: any(row["available"] for row in state["peers"]))
        peer = next(row["id"] for row in host_state["peers"] if row["available"])
        manifest = host.ready["manifest"]
        allowed = sorted(entry["sha256"] for entry in manifest["files"] if entry["path"] != "mods/00-owned.jar")

        def offer():
            preview = host.call("preview")
            grant = host.call("grant", previewId=preview["previewId"], revision=preview["revision"], peerId=peer, contentIds=allowed)
            host_grant = next(row for row in host.call("state")["offers"] if row["id"] == grant)
            guest.call("refresh")
            state = _wait(guest, lambda value: any(not row["owned"] and row["status"] == "available" for row in value["rooms"]))
            room = next(row for row in state["rooms"] if not row["owned"] and row["status"] == "available")
            guest.call("fetch", peerId=room["peerId"], roomId=room["id"], revision=room["revision"])
            state = _wait(guest, lambda value: any(not row["owned"] and row["roomId"] == room["id"]
                                                 and row["status"] == "offered" for row in value["offers"]))
            received = next(row for row in state["offers"] if not row["owned"] and row["roomId"] == room["id"]
                            and row["status"] == "offered")
            return preview, grant, host_grant, room, received

        preview, grant, host_grant, room, received = offer()
        denied = guest.call("accept", allow_error=True, offerId=received["id"], revision=received["revision"], allowExecutable=False)
        _require(denied["ok"] is False, "Executable consent was bypassed")
        _require(not guest.call("state")["receives"], "Denied consent created a durable target")
        target = guest.call("accept", offerId=received["id"], revision=received["revision"], allowExecutable=True)
        accepted = guest.call("accepted-proof", targetId=target)
        interrupted = guest.call("receive", allow_error=True, targetId=target, interrupt=True)
        _require(interrupted["ok"] is False, "Owned interruption did not occur")
        before_resume = guest.call("evidence", targetId=target)
        _require(before_resume["local"]["interruptionHit"], "No committed-prefix interruption")
        _require(guest.call("resume", targetId=target) == target, "Resume changed accepted target")
        ready = guest.call("evidence", targetId=target)
        _require(guest.call("resolve", targetId=target, revision=received["revision"]) == manifest, "Accepted recipe changed")
        host.call("source-change")
        revoked = _wait(guest, lambda value: not any(row["status"] == "available" for row in value["rooms"]))
        _require(guest.call("resolve", targetId=target, revision=received["revision"]) == manifest, "Revocation removed verified recipe")

        _, _, _, _, second = offer()
        cancelled = guest.call("accept", offerId=second["id"], revision=second["revision"], allowExecutable=True)
        guest.call("cancel", targetId=cancelled)
        cancellation = guest.call("resume", allow_error=True, targetId=cancelled)
        _require(cancellation["ok"] is False, "Cancellation revived the old target")
        cancelled_state = guest.call("state")
        guest_end = guest.finish()
        host_end = host.finish()
        fresh = _Child(context, "offline", folder / "guest", None)
        children.append(fresh)
        offline_state = fresh.call("state")
        offline_accepted = fresh.call("accepted-proof", targetId=target)
        _require(offline_accepted == accepted, "Fresh process changed the accepted private grant receipt")
        _require(fresh.call("resolve", targetId=target, revision=received["revision"]) == manifest, "Fresh process lost verified recipe")
        copied = fresh.call("copy", targetId=target, revision=received["revision"])
        offline_end = fresh.finish()
        return {"scope": {**SCOPE, "nativeWindowsFilePolicy": run_manifest._WINDOWS},
                "processes": {"host": host.ready["process"], "guest": guest.ready["process"],
                "restartedGuest": fresh.ready["process"]}, "manifest": manifest, "snapshotId": host.ready["snapshotId"],
                "preview": preview, "grantId": grant, "hostGrant": host_grant, "room": room, "offer": received, "targetId": target,
                "accepted": accepted, "offlineAccepted": offline_accepted,
                "deniedConsent": denied["ok"] is False, "beforeResume": before_resume, "ready": ready,
                "revoked": revoked, "cancelledTargetId": cancelled, "cancelledState": cancelled_state,
                "cancelledResumeDenied": cancellation["ok"] is False, "offline": offline_state, "copied": copied,
                "teardown": {"host": host_end, "guest": guest_end, "restartedGuest": offline_end}}
    finally:
        endpoint_host.close()
        endpoint_guest.close()
        for child in reversed(children):
            child.stop()
