"""Verify one bounded M2 application preparation/recovery/guarded-launch flow.

Actual App routes, source ownership, content reads, copy journals, preparation,
native Windows publication and capture are exercised. Tiny vendor responses,
runtime discovery and the owned Python game child are controlled fixture seams;
this evidence never claims Minecraft.main, a world or two-PC acceptance.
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

from launcher import execution_configs, run_candidates, run_copy_recovery, run_manifest, run_materialize, run_preparation
from tools.fixtures import run_guest_preparation as fixture

FORMAT = "BlockHarborM2GuestPreparation/1"
CHECKS = (
    "actual-source-capture-and-owned-live-search-authority",
    "search-inspects-multiple-independent-profiles",
    "existing-ready-profile-keeps-empty-personal-selection",
    "existing-guarded-launch-captures-required-raw-and-paxi-inputs",
    "missing-catalogue-consent-never-contacts-catalogue",
    "durable-cancellation-from-another-window-survives-restart",
    "changing-selected-donor-never-falls-back-to-catalogue",
    "accepted-intent-survives-worker-scheduling-failure",
    "one-copy-combines-verified-cas-local-and-consented-catalogue-files",
    "real-install-pipeline-prepares-owned-staging-with-exact-pin",
    "real-worker-exit-after-stamp-publication-before-journal-commit",
    "fresh-process-recovers-same-target-without-reinstall-or-redownload",
    "changed-ready-target-blocks-install-and-spawn",
    "restored-target-requires-new-exact-capture",
    "source-and-personal-inputs-remain-independent-and-unchanged",
    "selected-input-proof-never-grants-gameplay-or-transfer-compatibility",
)
SCOPE = {"actualAppRoutes": True, "actualSourceProcessIdentity": True,
         "actualIndependentWorkerProcesses": True, "actualCaptureAndRecheck": True,
         "actualGameInstallPipeline": True, "vendorProcessors": "controlled-owned-fixture",
         "runtimeDiscovery": "controlled-owned-non-executable-fixture",
         "catalogueTransport": "controlled-fixed-origin-response", "gameSpawn": "owned-Python-child",
         "minecraftMainInvoked": False, "worldOpened": False, "twoPcAcceptance": "NOT_RUN",
         "personalInventoryExcludedLaunchOutput": ["logs/launcher-stderr.log"]}


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _fields(value, fields, label):
    _require(isinstance(value, dict) and set(value) == set(fields.split()), "Invalid " + label + " fields")
    return value


def _integer(value, minimum=0):
    return type(value) is int and value >= minimum


def _identifier(value, length):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{" + str(length) + "}", value) is not None


def _sources():
    """Finite executable closure, including all dynamically imported backends."""
    return sorted({Path(__file__).resolve(), ROOT / "tools/fixtures/run_guest_preparation.py",
                   ROOT / "tests/test_run_preparation.py", ROOT / "main.py", ROOT / "requirements.txt",
                   *ROOT.joinpath("launcher").rglob("*.py"), *ROOT.joinpath("launcher").rglob("*.json")})


def _source_hashes():
    return {path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in _sources()}


def _expected_files():
    result = []
    for path, body in sorted(fixture.payloads().items()):
        if path == execution_configs.CONFIG_PATH:
            body = execution_configs.project(body)
        result.append({"path": path, "kind": "mod" if path.startswith("mods/") else "script" if path == fixture.SCRIPT else "config",
                       "role": "unknown", "size": len(body), "sha256": fixture.sha(body),
                       "sha512": hashlib.sha512(body).hexdigest()})
    return result


def _inventory(value):
    _require(isinstance(value, dict) and 1 <= len(value) <= 64, "Invalid bounded payload inventory")
    for path, entry in value.items():
        _require(isinstance(path, str) and not path.startswith(("/", "\\"))
                 and not any(part in ("", ".", "..") for part in path.split("/")) and "\\" not in path,
                 "Invalid inventory relative path")
        _fields(entry, "size sha256", "inventory entry")
        _require(_integer(entry["size"]) and _identifier(entry["sha256"], 64), "Invalid inventory bytes")
    return value


def _process(value):
    _fields(value, "pid birth", "actual process")
    _require(_integer(value["pid"], 1) and isinstance(value["birth"], str)
             and value["birth"] not in ("", "unknown") and len(value["birth"]) <= 128,
             "Unproven process identity")
    return value


def _ready(value, snapshot, operation, profile):
    _fields(value, "operationId profileId sourceSnapshotId runtime compositionMatch scope compatibility shareable complete", "ready result")
    _require(value == {"operationId": operation, "profileId": profile, "sourceSnapshotId": snapshot,
        "runtime": dict(run_preparation.RUNTIME), "compositionMatch": "exact", "scope": "selected-inputs",
        "compatibility": "unconfirmed", "shareable": False, "complete": False}, "Ready result exceeded selected-input proof")
    _require(value["shareable"] is False and value["complete"] is False, "Ready boolean policy differs")


def _search(value, snapshot, *, matching=None):
    _fields(value, "format sourceSnapshotId inspection scope compatibility shareable complete profileCount rows", "candidate search")
    _require(value["format"] == run_candidates.FORMAT and value["sourceSnapshotId"] == snapshot
             and value["inspection"] == "current-profile" and value["scope"] == "selected-inputs"
             and value["compatibility"] == "unconfirmed" and value["shareable"] is False and value["complete"] is False,
             "Candidate search authority differs")
    rows = value["rows"]
    _require(isinstance(rows, list) and _integer(value["profileCount"], 2)
             and len(rows) == value["profileCount"] and value["profileCount"] <= run_candidates.MAX_PROFILES,
             "Search did not inspect multiple profiles")
    identities = [row.get("profileId") for row in rows if isinstance(row, dict)]
    _require(len(identities) == len(rows) and all(_identifier(pid, 32) for pid in identities)
             and len(set(identities)) == len(rows), "Search profile identities differ")
    exact = [row["profileId"] for row in rows if row.get("compositionMatch") == "exact"]
    _require(exact == ([] if matching is None else [matching]), "Candidate availability differs from actual scenario")


def _result(value):
    """Pure strict audit of original combined evidence; never runs a fixture."""
    _fields(value, "source existing withoutConsent changedDonor copy scope", "M2 result")
    scope = value["scope"]
    _require(isinstance(scope, dict) and set(scope) == {*SCOPE, "nativeWindowsPublication", "nonWindowsPlatformAndPublicationSeams"},
             "Invalid controlled fixture scope")
    _require(all(type(scope[key]) is type(expected) and scope[key] == expected for key, expected in SCOPE.items())
             and type(scope["nativeWindowsPublication"]) is bool
             and scope["nonWindowsPlatformAndPublicationSeams"] is (not scope["nativeWindowsPublication"]),
             "Fixture scope overclaims or omits external seams")
    source = _fields(value["source"], "row manifest snapshotId process installerCalls vendorProcessorCalls originalInventory", "source")
    manifest = run_manifest.validate_manifest(source["manifest"])
    _require(run_materialize.capability(manifest)["supported"], "Source materialization policy unsupported")
    snapshot = run_manifest.manifest_id(manifest)
    _require(source["snapshotId"] == snapshot and manifest["runtime"] == run_preparation.RUNTIME, "Source snapshot identity differs")
    _require(isinstance(source["row"], dict) and source["row"].get("snapshotId") == snapshot
             and source["row"].get("capture") == "captured-before-start" and _identifier(source["row"].get("runId"), 32),
             "Source lacks actual pre-start capture")
    _process(source["process"])
    _require(type(source["installerCalls"]) is int and source["installerCalls"] == 1
             and type(source["vendorProcessorCalls"]) is int and source["vendorProcessorCalls"] == 1,
             "Controlled source did not traverse real installation")
    source_inventory = _inventory(source["originalInventory"])
    expected_inputs = fixture.payloads()
    _require(manifest["files"] == _expected_files(), "Selected fixture byte inventory differs")
    for name, body in expected_inputs.items():
        _require(source_inventory.get(name) == {"size": len(body), "sha256": fixture.sha(body)}, "Source fixture bytes differ")
    existing = _fields(value["existing"], "search operationId result capturedSnapshotId selectionBefore selectionAfter beforeInventory afterInventory", "existing")
    _require(_identifier(existing["operationId"], 32), "Invalid existing operation identity")
    profile = existing["result"].get("profileId") if isinstance(existing["result"], dict) else None
    _require(_identifier(profile, 32), "Invalid existing profile identity")
    _search(existing["search"], snapshot, matching=profile)
    _ready(existing["result"], snapshot, existing["operationId"], profile)
    _require(existing["capturedSnapshotId"] == snapshot, "Required existing capture differs")
    _require(existing["selectionBefore"] in ((None, ()), [None, []])
             and existing["selectionAfter"] == existing["selectionBefore"], "Personal empty selection was changed")
    _require(_inventory(existing["beforeInventory"]) == _inventory(existing["afterInventory"]), "Existing profile inputs changed")
    for name, body in expected_inputs.items():
        _require(existing["afterInventory"].get(name) == {"size": len(body), "sha256": fixture.sha(body)}, "Existing selected bytes differ")
    denied = _fields(value["withoutConsent"], "resultOk profilePublished operationId catalogueRequests cancelledFromSecondWindow item", "no consent")
    _require(denied["resultOk"] is False and denied["profilePublished"] is False
             and _identifier(denied["operationId"], 32) and type(denied["catalogueRequests"]) is int
             and denied["catalogueRequests"] == 0 and denied["cancelledFromSecondWindow"] is True,
             "No-consent boundary failed")
    item = denied["item"]
    _require(isinstance(item, dict) and item.get("operationId") == denied["operationId"]
             and item.get("sourceSnapshotId") == snapshot and item.get("stage") == "cancelled"
             and item.get("status") == "cancelled" and item.get("allowCatalog") is False
             and item.get("canResume") is False and item.get("canLaunch") is False, "Cancellation was not durable")
    changed = _fields(value["changedDonor"], "resultOk profilePublished catalogueRequests writerBytesPreserved changedSha256", "changed donor")
    _require(changed == {"resultOk": False, "profilePublished": False, "catalogueRequests": 0,
                         "writerBytesPreserved": True, "changedSha256": fixture.sha(b"X" * len(expected_inputs[fixture.MOD_LOCAL]))}
             and changed["resultOk"] is False and changed["profilePublished"] is False
             and changed["writerBytesPreserved"] is True and type(changed["catalogueRequests"]) is int,
             "Changed donor fell back or lost writer bytes")
    copied = _fields(value["copy"], "search acknowledgement publicationExitCode publication resumeExitCode recovered sameProfileCount sourceExitedBeforeResume cancellationsSurviveRestart changedTargetRejectedBeforeInstallAndSpawn changedTargetWriterBytesPreserved finalCapturedSnapshotId finalCapturedManifest independentFiles personalInputsUnchanged activeUnchanged", "copy")
    _search(copied["search"], snapshot)
    acknowledgement = _fields(copied["acknowledgement"], "operationId job replayed", "durable ACK")
    operation = acknowledgement["operationId"]
    _require(_identifier(operation, 32) and operation != existing["operationId"]
             and acknowledgement["job"] is None and acknowledgement["replayed"] is False, "Intent did not precede scheduler ACK")
    publication = _fields(copied["publication"], "boundary process operationId profileId inputSources requests installerCalls vendorProcessorCalls installerInstances copyIntent copyReceipt directoryIdentity stamp payloadInventory", "publication")
    recovered = _fields(copied["recovered"], "operationId profileId process copyReceipt result item requests installerCalls vendorProcessorCalls attemptPhase attemptCleaned directoryIdentity payloadInventory", "recovery")
    profile = publication["profileId"]
    _require(_identifier(profile, 32) and profile != existing["result"]["profileId"], "Copy did not use an independent profile")
    _require(publication["operationId"] == recovered["operationId"] == operation
             and recovered["profileId"] == profile, "Recovery changed durable operation/target")
    intent = _fields(publication["copyIntent"], "format snapshotId name manifest selectOnCommit allowCatalog ownerId", "durable child intent")
    _require(intent == {"format": run_copy_recovery.WORKFLOW_FORMAT, "snapshotId": snapshot,
        "name": "M2 prepared copy", "manifest": manifest, "selectOnCommit": False, "allowCatalog": True, "ownerId": operation}
        and intent["selectOnCommit"] is False and intent["allowCatalog"] is True, "Child /4 intent lost parent authority")
    receipt = _fields(publication["copyReceipt"], "copy_id operation_id snapshot_id name allow_catalog phase directory_identity lock_identity retained", "child workflow receipt")
    _require(receipt == recovered["copyReceipt"] and receipt["copy_id"] == profile and receipt["operation_id"] == operation
             and receipt["snapshot_id"] == snapshot and receipt["name"] == intent["name"] and receipt["phase"] == "committed"
             and type(receipt["allow_catalog"]) is int and receipt["allow_catalog"] == 1
             and type(receipt["retained"]) is int and receipt["retained"] == 0, "Committed child receipt changed across recovery")
    run_copy_recovery._decode_identity(receipt["lock_identity"])
    _require(type(copied["publicationExitCode"]) is int and copied["publicationExitCode"] == fixture.EXIT_AFTER_PUBLICATION
             and type(copied["resumeExitCode"]) is int and copied["resumeExitCode"] == 0
             and publication["boundary"] == "native-stamp-published-before-journal-commit", "Wrong interruption boundary")
    _require(_process(publication["process"]) != _process(recovered["process"]), "Recovery reused old worker")
    sources = _fields(publication["inputSources"], "format cacheFiles localFiles catalogFiles existingFiles", "copy sources")
    _require(sources["format"] == "BlockHarborCopyInputs/2"
             and all(_integer(sources[key]) for key in ("cacheFiles", "localFiles", "catalogFiles", "existingFiles"))
             and sources["cacheFiles"] == len(manifest["files"]) - 2
             and sources["localFiles"] == sources["catalogFiles"] == 1 and sources["existingFiles"] == 0,
             "Copy did not combine exact cache/local/catalogue sources")
    catalogue = expected_inputs[fixture.MOD_CATALOG]
    expected_requests = [{"url": fixture.catalog.API + "/version_file/" + hashlib.sha512(catalogue).hexdigest() + "?algorithm=sha512",
                          "hosts": sorted(fixture.catalog.API_HOSTS)},
                         {"url": "https://cdn.modrinth.com/data/owned-fixture/versions/1/input.jar", "hosts": sorted(fixture.catalog.CDN_HOSTS)}]
    _require(publication["requests"] == expected_requests and recovered["requests"] == [], "Catalogue boundary or recovery requests differ")
    _require(type(publication["installerCalls"]) is int and publication["installerCalls"] == 1
             and type(publication["vendorProcessorCalls"]) is int and publication["vendorProcessorCalls"] == 0
             and type(recovered["installerCalls"]) is int and recovered["installerCalls"] == 0
             and type(recovered["vendorProcessorCalls"]) is int and recovered["vendorProcessorCalls"] == 0,
             "Preparation did not reuse verified runtime or recovery reinstalled")
    instances = publication["installerInstances"]
    _require(isinstance(instances, list) and len(instances) == 1 and isinstance(instances[0], str)
             and profile not in instances[0].replace("\\", "/").split("/"), "Install did not use separate staging")
    stamp = _fields(publication["stamp"], "version loader loader_version id cache java", "prepared stamp")
    _require(stamp["version"] == "1.21.1" and stamp["loader"] == "neoforge" and stamp["loader_version"] == "21.1.267"
             and stamp["id"] == "neoforge-21.1.267" and stamp["java"] is None
             and isinstance(stamp["cache"], str) and stamp["cache"].replace("\\", "/").endswith("/development/game-cache"),
             "Prepared runtime stamp differs")
    directory = publication["directoryIdentity"]
    _require(isinstance(directory, list) and len(directory) == 3 and _integer(directory[0]) and _integer(directory[1], 1)
             and (directory[2] is None or _integer(directory[2])) and recovered["directoryIdentity"] == directory,
             "Recovery replaced directory identity")
    _require(run_copy_recovery._decode_identity(receipt["directory_identity"]) == directory,
             "Committed child directory is not the prepared target")
    inventory = _inventory(publication["payloadInventory"])
    _require(inventory == _inventory(recovered["payloadInventory"])
             and set(inventory) == {*expected_inputs, fixture.game.STAMP, run_materialize.RECEIPT}, "Recovery changed target inventory")
    for entry in _expected_files():
        _require(inventory[entry["path"]] == {"size": entry["size"], "sha256": entry["sha256"]}, "Copied selected bytes differ")
    _ready(recovered["result"], snapshot, operation, profile)
    item = recovered["item"]
    _require(isinstance(item, dict) and item.get("operationId") == operation and item.get("profileId") == profile
             and item.get("sourceSnapshotId") == snapshot and item.get("stage") == item.get("status") == "ready"
             and item.get("allowCatalog") is True and item.get("canLaunch") is True and item.get("mode") == "copy",
             "Recovered readiness differs")
    _require(recovered["attemptPhase"] == "published" and recovered["attemptCleaned"] is True, "Published transaction was not reconciled")
    for key in ("sameProfileCount", "sourceExitedBeforeResume", "cancellationsSurviveRestart", "changedTargetRejectedBeforeInstallAndSpawn",
                "changedTargetWriterBytesPreserved", "personalInputsUnchanged", "activeUnchanged"):
        _require(copied[key] is True, "Failed copy contract: " + key)
    _require(type(copied["independentFiles"]) is int and copied["independentFiles"] == len(expected_inputs)
             and copied["finalCapturedSnapshotId"] == snapshot and copied["finalCapturedManifest"] == manifest,
             "Restored target lacks a new exact independent capture")
    return value


def _completed(report):
    _fields(report, "schema format status sourceCommit sourceSha256 platform pythonVersion scope checks result", "M2 report")
    _require(type(report["schema"]) is int and report["schema"] == 1 and report["format"] == FORMAT
             and report["status"] == "passed" and _identifier(report["sourceCommit"], 40), "Invalid successful report identity")
    hashes = report["sourceSha256"]
    _require(isinstance(hashes, dict) and bool(hashes) and all(isinstance(path, str) and _identifier(digest, 64)
             for path, digest in hashes.items()), "Invalid exact source inventory")
    _require(report["checks"] == [{"name": name, "status": "passed"} for name in CHECKS], "Missing M2 contracts")
    _require(report["platform"] in ("win32", "linux", "darwin") and isinstance(report["pythonVersion"], str)
             and re.fullmatch(r"3\.[0-9]+\.[0-9]+", report["pythonVersion"]) is not None, "Missing actual interpreter/platform")
    _result(report["result"])
    _require(report["scope"] == report["result"]["scope"]
             and report["scope"]["nativeWindowsPublication"] is (report["platform"] == "win32"), "Native publication scope differs")
    return report


def verify(output):
    output = Path(output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    source = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    hashes = _source_hashes()
    report = {"schema": 1, "format": FORMAT, "status": "running", "sourceCommit": source,
              "sourceSha256": hashes, "platform": sys.platform, "pythonVersion": sys.version.split()[0]}
    try:
        with tempfile.TemporaryDirectory(prefix="m2-guest-", dir=output.parent) as temp:
            value = _result(fixture.exercise(Path(temp), source))
        _require(_source_hashes() == hashes, "Fixture source changed while running")
        report.update(status="passed", scope=value["scope"], checks=[{"name": name, "status": "passed"} for name in CHECKS], result=value)
        _completed(report)
    except Exception as error:
        report.update(status="failed", error=type(error).__name__ + ": " + str(error), traceback=traceback.format_exc())
    output.write_text(json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/run-guest-preparation/report.json")
    args = parser.parse_args()
    report = verify(args.output)
    print(json.dumps({"status": report["status"], "checks": len(report.get("checks", [])), "output": str(args.output),
                      **({"error": report["error"]} if "error" in report else {})}))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
