"""Verify actual M3 receive/recovery and M2 handoff in owned Python processes.

The controlled pipe identities and revocable source are explicit fixture
boundaries. This report cannot grant production Steam capability or gameplay
acceptance. Pure validators also audit the untouched report delivered by CI.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import traceback

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from launcher import room_content, room_exchange, room_transport, room_wire, run_manifest, run_materialize
from tools.fixtures import room_exchange as fixture

FORMAT = "BlockHarborM3RoomExchange/1"
CHECKS = (
    "two-independent-owned-processes-with-prebound-identities",
    "binary-room-description-and-explicit-owner-content-subset",
    "executable-consent-before-durable-acceptance",
    "one-recipe-combines-local-cas-and-authorized-peer-objects",
    "real-interruption-after-durable-partial-append",
    "completed-object-import-survives-incomplete-recipe",
    "same-session-resume-requests-only-remaining-peer-ranges",
    "full-size-sha256-and-sha512-before-ready",
    "changed-source-terminally-revokes-old-room",
    "verified-recipe-remains-usable-after-source-revocation",
    "explicit-cancellation-never-revives-target",
    "fresh-guest-process-keeps-ready-and-cancelled-intents",
    "production-factory-unavailable-without-steam-context",
    "received-target-hands-off-to-real-independent-m2-copy",
    "uninstalled-runtime-remains-unconfirmed",
    "owned-transport-threads-stop-within-bound",
)


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _fields(value, names, label):
    _require(type(value) is dict and set(value) == set(names.split()), "Invalid " + label + " fields")
    return value


def _id(value, size=32):
    return type(value) is str and re.fullmatch(r"[a-f0-9]{" + str(size) + "}", value) is not None


def _integer(value, low=0, high=2**53 - 1):
    return type(value) is int and low <= value <= high


def _sources():
    return sorted({Path(__file__).resolve(), ROOT / "tools/fixtures/room_exchange.py",
                   ROOT / "tools/fixtures/room_transport/pipe_provider.py", ROOT / "requirements.txt",
                   *ROOT.joinpath("launcher").rglob("*.py"), *ROOT.joinpath("launcher").rglob("*.json")})


def _source_hashes():
    return {path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in _sources()}


def _process(value):
    _fields(value, "pid birth", "process identity")
    _require(_integer(value["pid"], 1) and type(value["birth"]) is str
             and 1 <= len(value["birth"]) <= 128 and value["birth"] != "unknown", "Unproven process identity")
    return value["pid"], value["birth"]


def _target(state, target, phase):
    room_exchange.validate_public_state(state)
    rows = [row for row in state["receives"] if row["id"] == target]
    _require(len(rows) == 1 and rows[0]["phase"] == phase, "Receive phase differs from observed scenario")
    return rows[0]


def _requests(values, entries, allowed):
    _require(type(values) is list and 1 <= len(values) <= 32, "Missing bounded object requests")
    offsets = dict.fromkeys(allowed, 0)
    for row in values:
        _fields(row, "objectId offset length", "object request evidence")
        entry = entries.get(row["objectId"])
        _require(entry is not None and row["objectId"] in allowed and _integer(row["offset"])
                 and row["offset"] == offsets[row["objectId"]] and _integer(row["length"], 1, 128 * 1024)
                 and row["offset"] + row["length"] <= entry["size"], "Invalid requested object range")
        offsets[row["objectId"]] += row["length"]
    return offsets


def _result(value):
    _fields(value, "scope processes manifest snapshotId preview grantId hostGrant room offer targetId accepted offlineAccepted deniedConsent beforeResume ready "
            "revoked cancelledTargetId cancelledState cancelledResumeDenied offline copied teardown", "M3 result")
    scope = value["scope"]
    _require(type(scope) is dict and set(scope) == {*fixture.SCOPE, "nativeWindowsFilePolicy"}
             and type(scope["nativeWindowsFilePolicy"]) is bool
             and all(type(scope[key]) is type(expected) and scope[key] == expected
                     for key, expected in fixture.SCOPE.items()), "Fixture scope overclaims Steam or Minecraft")
    processes = _fields(value["processes"], "host guest restartedGuest", "processes")
    identities = [_process(processes[name]) for name in ("host", "guest", "restartedGuest")]
    _require(identities[0][0] != identities[1][0] and len(set(identities)) == 3, "Independent process evidence missing")
    manifest = run_manifest.validate_manifest(value["manifest"])
    expected = fixture.inventory()
    entries = {row["sha256"]: row for row in manifest["files"]}
    _require(run_materialize.capability(manifest)["supported"] and manifest["runtime"] == fixture.RUNTIME
             and value["snapshotId"] == run_manifest.manifest_id(manifest)
             and {row["path"]: {key: row[key] for key in ("size", "sha256", "sha512")} for row in manifest["files"]} == expected,
             "Captured selected byte inventory differs")
    _require(manifest["shareable"] is False and manifest["coverage"]["complete"] is False
             and manifest["coverage"]["world"] == "not-captured", "Legacy manifest scope was promoted")
    room_exchange.validate_preview(value["preview"])
    wanted_preview = [{"contentId": row["sha256"], "path": row["path"], "kind": row["kind"], "size": row["size"]}
                      for row in manifest["files"]]
    _require(value["preview"]["files"] == wanted_preview and value["preview"]["executableCount"] == 3,
             "Preview is not the exact selected manifest projection")
    _require(_id(value["grantId"]) and _id(value["targetId"]) and _id(value["cancelledTargetId"])
             and value["targetId"] != value["cancelledTargetId"], "Target/offer identity differs")
    _require(value["deniedConsent"] is True and value["cancelledResumeDenied"] is True, "Explicit consent/cancel boundary missing")
    room, offer = value["room"], value["offer"]
    room_exchange.validate_public_state({"format": room_exchange.FORMAT,
        "capability": {"available": True, "provider": "authenticated-fixture", "reason": None, "liveSteam": "NOT_RUN"},
        "peers": [], "rooms": [room], "offers": [offer], "receives": []})
    _require(type(room) is dict and type(offer) is dict and room.get("owned") is False and offer.get("owned") is False
             and room.get("status") == "available" and offer.get("status") == "offered"
             and offer.get("roomId") == room.get("id") and offer.get("revision") == room.get("revision")
             and offer["peerId"] == room["peerId"] and offer["revision"] == value["preview"]["revision"]
             and all(item["label"] == value["preview"]["label"] and item["fileCount"] == len(manifest["files"])
                     and item["byteCount"] == sum(row["size"] for row in manifest["files"])
                     and item["composition"] == value["preview"]["composition"] for item in (room, offer))
             and offer.get("peerFileCount") == 2 and offer.get("executableCount") == 3,
             "Received offer did not bind exact owner-selected subset")
    allowed = {row["sha256"] for row in manifest["files"] if row["path"] != "mods/00-owned.jar"}
    host_grant = value["hostGrant"]
    room_exchange.validate_public_state({"format": room_exchange.FORMAT,
        "capability": {"available": True, "provider": "authenticated-fixture", "reason": None, "liveSteam": "NOT_RUN"},
        "peers": [], "rooms": [], "offers": [host_grant], "receives": []})
    _require(host_grant["id"] == value["grantId"] and host_grant["owned"] is True
             and host_grant["status"] == "offered" and host_grant["revision"] == offer["revision"]
             and all(host_grant[key] == offer[key] for key in
                     ("label", "fileCount", "byteCount", "peerFileCount", "executableCount", "composition")),
             "Host grant differs from the received owner-selected description")
    accepted = room_content._payload(value["accepted"])
    _require(accepted == value["accepted"] and value["offlineAccepted"] == accepted
             and accepted["authenticatedPeerId"] == "owned-host" and accepted["peerId"] == room["peerId"]
             and accepted["remoteOfferId"] == value["grantId"] and accepted["offerId"] == offer["id"]
             and accepted["remoteRoomId"] == host_grant["roomId"]
             and accepted["roomId"] == room["id"] and accepted["revision"] == room["revision"]
             and accepted["label"] == room["label"] and accepted["manifest"] == manifest
             and accepted["snapshotId"] == value["snapshotId"] and accepted["peerContentIds"] == sorted(allowed)
             and accepted["allowExecutable"] is True and accepted["allowCatalog"] is False,
             "Durable accepted intent does not bind the exact authenticated owner grant")
    for section, phase in (("beforeResume", "interrupted"), ("ready", "ready")):
        item = _fields(value[section], "state local objectRequests", section)
        row = _target(item["state"], value["targetId"], phase)
        _require(row["allowExecutable"] is True and row["allowCatalog"] is False
                 and row["revision"] == offer["revision"] and row["offerId"] == offer["id"]
                 and row["roomId"] == room["id"] and row["peerId"] == room["peerId"], "Accepted intent changed")
        _require([candidate for candidate in item["state"]["rooms"] if candidate["id"] == room["id"]] == [room]
                 and [candidate for candidate in item["state"]["offers"] if candidate["id"] == offer["id"]]
                 == [{**offer, "status": "accepted"}], "Initial description differs from live accepted description")
        local = _fields(item["local"], "cached objects interruptionHit", "local receive evidence")
        _require(local["interruptionHit"] is True, "Real durable boundary was not interrupted")
        wanted_cache = {name: section == "ready" or name != "mods/02-owned.jar" for name in expected}
        _require(local["cached"] == wanted_cache and all(type(x) is bool for x in local["cached"].values()),
                 "Verified object publication did not preserve only complete objects")
        _require(type(local["objects"]) is list and len(local["objects"]) == 2, "Missing real receive object journals")
        seen = set()
        for obj in local["objects"]:
            _fields(obj, "object_id received complete", "receive object journal")
            entry = entries.get(obj["object_id"])
            _require(entry is not None and obj["object_id"] not in seen and _integer(obj["received"], 1, entry["size"])
                     and type(obj["complete"]) is int and obj["complete"] in (0, 1), "Invalid committed object prefix")
            seen.add(obj["object_id"])
            complete = section == "ready" or entry["path"] == "mods/01-owned.jar"
            _require(obj["complete"] == int(complete) and (obj["received"] == entry["size"]) is complete,
                     "Partial receive was marked complete")
        _require(seen == allowed, "Receive journal includes a non-permitted peer object")
        coverage = _requests(item["objectRequests"], entries, allowed)
        _require(coverage == {row["object_id"]: row["received"] for row in local["objects"]},
                 "Peer requests do not cover the exact committed prefix")
    before = value["beforeResume"]["objectRequests"]
    after = value["ready"]["objectRequests"]
    _require(after[:len(before)] == before and len(after) > len(before), "Resume lost earlier request history")
    partial, = [row for row in value["beforeResume"]["local"]["objects"] if not row["complete"]]
    remaining = after[len(before):]
    offset = partial["received"]
    for request in remaining:
        _require(request["objectId"] == partial["object_id"] and request["offset"] == offset,
                 "Resume redownloaded complete objects or skipped its committed prefix")
        offset += request["length"]
    _require(offset == entries[partial["object_id"]]["size"], "Resume did not finish exact object size")
    for section in ("revoked", "cancelledState", "offline"):
        row = _target(value[section], value["targetId"], "ready")
        _require(row["canPrepare"] is True, "Verified target lost preparation authority")
    _require(not any(row["status"] == "available" for row in value["revoked"]["rooms"]), "Changed source left old room live")
    _target(value["cancelledState"], value["cancelledTargetId"], "cancelled")
    _target(value["offline"], value["cancelledTargetId"], "cancelled")
    _require(value["offline"]["capability"] == room_transport.unavailable()
             and not any(row["available"] for row in value["offline"]["peers"])
             and not any(row["roomAvailable"] for row in value["offline"]["receives"]), "Restart revived network authority")
    copied = _fields(value["copied"], "copy files independentFiles activeUnchanged candidates", "M2 handoff")
    _require(copied["files"] == expected and copied["independentFiles"] is True and copied["activeUnchanged"] is True,
             "M2 copy changed bytes, shared file identities or active selection")
    _require(type(copied["copy"]) is dict and copied["copy"].get("snapshotId") == value["snapshotId"]
             and copied["copy"].get("inputSources") == {"format": "BlockHarborCopyInputs/1", "cacheFiles": 3,
                 "localFiles": 0, "existingFiles": 0}, "M2 did not reuse verified received objects")
    candidates = copied["candidates"]
    _require(type(candidates) is dict and candidates.get("sourceSnapshotId") == value["snapshotId"]
             and candidates.get("shareable") is False and candidates.get("complete") is False
             and candidates.get("compatibility") == "unconfirmed" and candidates.get("profileCount") == 1,
             "M2 handoff promoted compatibility or changed candidate scope")
    candidate, = candidates["rows"]
    _require(candidate["profileId"] == copied["copy"]["id"] and candidate["compositionMatch"] == "unknown"
             and candidate["counts"] == {"missing": 0, "extra": 0, "changed": 0}
             and "installation-unconfirmed" in candidate["reasons"], "Uninstalled runtime was claimed ready")
    teardown = _fields(value["teardown"], "host guest restartedGuest", "teardown")
    for name in ("host", "guest", "restartedGuest"):
        row = _fields(teardown[name], "state provider", "worker teardown")
        room_exchange.validate_public_state(row["state"])
        if name == "restartedGuest":
            _require(row["provider"] is None, "Offline restart opened a fixture transport")
            continue
        provider = _fields(row["provider"], "scope liveSteam identitySource identityFromFrame steamClientUsed networkSocketsCreated "
                           "framesSent framesReceived bytesSent bytesReceived maximumFrameBytes transportFailed threadsStopped", "provider evidence")
        _require(provider["scope"] == "two-owned-process-pipe" and provider["liveSteam"] == "NOT_RUN"
                 and provider["identitySource"] == "trusted-parent-fixture" and provider["identityFromFrame"] is False
                 and provider["steamClientUsed"] is False and provider["networkSocketsCreated"] is False
                 and provider["threadsStopped"] is True and type(provider["transportFailed"]) is bool
                 and all(_integer(provider[key], 1) for key in ("framesSent", "framesReceived", "bytesSent", "bytesReceived"))
                 and _integer(provider["maximumFrameBytes"], 1, room_wire.MAX_FRAME), "Incomplete bounded provider evidence")
    return value


def _completed(report):
    _fields(report, "schema format status sourceCommit sourceSha256 platform pythonVersion scope checks result", "M3 report")
    _require(type(report["schema"]) is int and report["schema"] == 1 and report["format"] == FORMAT
             and report["status"] == "passed" and _id(report["sourceCommit"], 40), "Invalid successful report identity")
    hashes = report["sourceSha256"]
    _require(type(hashes) is dict and hashes and all(type(path) is str and _id(digest, 64) for path, digest in hashes.items()),
             "Missing exact source inventory")
    _require(report["checks"] == [{"name": name, "status": "passed"} for name in CHECKS], "Missing M3 contracts")
    _require(report["platform"] in ("win32", "linux", "darwin") and type(report["pythonVersion"]) is str
             and re.fullmatch(r"3\.[0-9]+\.[0-9]+", report["pythonVersion"]) is not None, "Missing real platform/interpreter")
    _result(report["result"])
    _require(report["scope"] == report["result"]["scope"]
             and report["scope"]["nativeWindowsFilePolicy"] is (report["platform"] == "win32"),
             "Report scope differs from original process evidence")
    return report


def verify(output):
    output = Path(output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    source = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    hashes = _source_hashes()
    report = {"schema": 1, "format": FORMAT, "status": "running", "sourceCommit": source,
              "sourceSha256": hashes, "platform": sys.platform, "pythonVersion": sys.version.split()[0]}
    try:
        with tempfile.TemporaryDirectory(prefix="m3-exchange-", dir=output.parent) as work:
            result = _result(fixture.exercise(Path(work)))
        _require(_source_hashes() == hashes, "Source changed while the verifier ran")
        report.update(status="passed", scope=result["scope"], checks=[{"name": name, "status": "passed"} for name in CHECKS], result=result)
        _completed(report)
    except Exception as error:
        report.update(status="failed", error=type(error).__name__ + ": " + str(error), traceback=traceback.format_exc())
    output.write_text(json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/room-exchange/report.json")
    args = parser.parse_args()
    report = verify(args.output)
    print(json.dumps({"status": report["status"], "checks": len(report.get("checks", [])), "output": str(args.output),
                      **({"error": report["error"]} if "error" in report else {})}))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
