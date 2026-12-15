"""Bounded M4 App/IPC acceptance with precise controlled-process scope.

The report is source-bound and has a pure strict reader. Python IPC receipts
are controlled stimuli, never evidence of a live Steam/Minecraft world join.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import io
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
for directory in (ROOT, ROOT / "tests"):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))

from launcher import room_wire
from tools.fixtures import room_join as fixture
from tests.test_room_join import RoomJoinTests, RoomJoinAdapterTests

FORMAT = "BlockHarborM4RoomJoin/1"
CASES = (
    (RoomJoinTests, "test_explicit_permission_and_independent_actual_game_receipts", {
        "guardCalls": 3, "missingPermissionDenied": True, "extraFallbackDenied": True,
        "unauthenticatedDenied": True, "launchJobIsNotJoin": True, "transportIsNotJoin": True,
        "guestReceiptAloneIsNotJoin": True, "bothReceipts": "joined"}),
    (RoomJoinTests, "test_source_loss_revokes_and_keeps_received_and_prepared_files", {
        "oldGuardDenied": True, "receivedFilesRetained": True, "preparedProfileRetained": True, "childNotKilled": True}),
    (RoomJoinTests, "test_permission_regrant_does_not_revive_old_intent", {
        "rotatedPermission": True, "oldGenerationDenied": True, "noAliasIssued": True}),
    (RoomJoinTests, "test_cancel_survives_full_inspection_queue_and_never_reconnects", {
        "queueWasSaturated": True, "cancelAcknowledged": True, "oldGuardDenied": True,
        "childNotKilled": True, "receivedFilesRetained": True}),
    (RoomJoinTests, "test_reconnect_cannot_reuse_old_peer_context", {
        "newPeerHandle": True, "oldContextDenied": True, "receivedFilesRetained": True}),
    (RoomJoinTests, "test_final_guard_prevents_spawn_after_cancel_during_launch", {
        "finalGuardDenied": True, "spawnCount": 0, "phase": "cancelled"}),
    (RoomJoinTests, "test_cancel_before_admission_reply_blocks_late_connect_publication", {
        "cancelBeforeReply": True, "lateConnectDenied": True, "guestCommandState": None}),
    (RoomJoinTests, "test_local_ipc_failure_does_not_suppress_remote_admission_revoke", {
        "remoteRevokedWhileLocalUnavailable": True, "localRetryRetained": True,
        "localRetryCompleted": True, "childNotKilled": True}),
    (RoomJoinTests, "test_retired_admissions_are_pruned_without_replay_or_lifetime_exhaustion", {
        "completedAttempts": 65, "activeAttempts": 0, "consumedAttemptReplayDenied": True}),
    (RoomJoinTests, "test_custom_java_preserves_ordinary_play_but_rejects_required_join", {
        "ordinaryBoundaryReached": True, "optionalAgentOmitted": True, "requiredJoinDeniedBeforeSpawn": True}),
    (RoomJoinTests, "test_wire_and_public_dtos_refuse_ambiguous_authority", {
        "peerIdentityRefused": True, "freeEndpointRefused": True, "unknownOperationRefused": True,
        "falseJoinedRefused": True, "strictIntegerRevision": True}),
    (RoomJoinAdapterTests, "test_replaced_directory_cannot_adopt_copied_descriptor_and_report", {
        "replacedDirectoryDenied": True, "copiedDescriptorDenied": True}),
    (RoomJoinAdapterTests, "test_wrong_nonce_and_pid_and_identity_do_not_become_ready", {
        "wrongIdentityDenied": True, "wrongNonceAndPidDenied": True}),
    (RoomJoinAdapterTests, "test_report_regression_and_expired_progress_are_rejected", {
        "sequenceRegressionDenied": True, "expiredProgressDenied": True}),
    (RoomJoinAdapterTests, "test_discard_closes_retained_bridge_reference", {"retainedReferenceClosed": True}),
    (RoomJoinAdapterTests, "test_command_atomic_replace_retries_transient_sharing_but_is_bounded", {
        "transientSharingRetried": True, "persistentSharingBounded": True,
        "unpublishedSequenceNotAcknowledged": True, "temporaryFileRemoved": True}),
    (RoomJoinAdapterTests, "test_identity_change_and_sequence_regression_never_revive_same_bridge", {
        "identityReversionDenied": True, "sequenceRecoveryDenied": True}),
    (RoomJoinAdapterTests, "test_atomic_status_replacement_during_open_and_read_retries_old_inode", {
        "replaceAfterOpenRetried": True, "replaceDuringReadRetried": True,
        "newWholeReportAccepted": True, "oldUnlinkedInodeDiscarded": True,
        "finalPathCheckKeepsSnapshotOpen": True}),
    (RoomJoinAdapterTests, "test_java_fatal_reasons_are_terminal_but_guest_startup_is_recoverable", {
        "fatalReasonsTerminal": True, "fatalReportCannotRecover": True,
        "guestMenuAndSteamStartupRemainRecoverable": True}),
    (RoomJoinTests, "test_cancel_retries_non_ack_and_revokes_without_a_fresh_ipc_grant", {
        "nonAckRetried": True, "existingCancelNeedsNoFreshGrant": True,
        "nativeRevokeAcknowledged": True, "oldAckPreservesNewGeneration": True,
        "childNotKilled": True}),
    (RoomJoinTests, "test_cancel_before_admit_tombstones_the_exact_permission_generation", {
        "cancelBeforeAdmit": True, "generationTombstone": True, "lateAllowDenied": True,
        "guestConnectAbsent": True, "duplicateCancelIdempotent": True,
        "wrongGenerationDenied": True, "tombstoneCapacityBounded": True}),
    (RoomJoinAdapterTests, "test_preopen_stamp_mismatch_retries_only_a_proven_regular_replacement", {
        "provenReplacementRetried": True, "sameInodeMutationDenied": True,
        "hardlinkReplacementDenied": True, "immutableDescriptorDenied": True,
        "oldReceiptDiscarded": True}),
    (RoomJoinAdapterTests, "test_stale_unlinked_path_stat_requires_a_different_regular_target", {
        "beforeOpenUnlinkedReceiptRetried": True, "afterReadUnlinkedReceiptRetried": True,
        "sameTargetCannotProveReplacement": True, "newWholeReportAccepted": True}),
)
CHECKS = tuple(name.removeprefix("test_").replace("_", "-") for _case, name, _expected in CASES)


def _sources():
    return sorted({Path(__file__).resolve(), ROOT / "main.py", ROOT / "requirements.txt",
        ROOT / "tools/fixtures/room_join.py", ROOT / "tests/test_room_join.py",
        ROOT / "tests/test_room_exchange.py", ROOT / "tests/test_room_transport.py",
        ROOT / "tests/test_run_candidate_recheck.py", ROOT / "tests/test_run_preparation.py", ROOT / "tests/test_run_manifest.py",
        *ROOT.joinpath("launcher").rglob("*.py"), *ROOT.joinpath("launcher").rglob("*.json")})


def _source_hashes():
    return {path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in _sources()}


def _require(value, message):
    if not value:
        raise ValueError(message)


def _completed(report):
    """Pure finite validation; no processes, networking or evidence rewriting."""
    _require(type(report) is dict and set(report) == {"format", "scope", "status", "checks", "evidence", "sources"}, "Invalid M4 report fields")
    _require(report["format"] == FORMAT and report["status"] == "PASS", "M4 report is not complete")
    _require(type(report["scope"]) is dict and set(report["scope"]) == set(fixture.SCOPE) | {"nativeWindowsFilePolicy"}
             and type(report["scope"]["nativeWindowsFilePolicy"]) is bool, "Invalid M4 scope")
    for key, value in fixture.SCOPE.items():
        _require(type(report["scope"][key]) is type(value) and report["scope"][key] == value, "M4 report overclaims live acceptance")
    _require(report["checks"] == [{"name": name, "status": "PASS"} for name in CHECKS], "M4 checks are missing, reordered or unsuccessful")
    _require(type(report["evidence"]) is dict and set(report["evidence"]) == set(CHECKS), "Invalid M4 case evidence")
    for index, (_case, _method, expected) in enumerate(CASES):
        value = report["evidence"][CHECKS[index]]
        extra = {"processes"} if index == 0 else {"phase"} if index == 1 else set()
        _require(type(value) is dict and set(value) == set(expected) | extra, "Invalid M4 evidence fields")
        for key, wanted in expected.items():
            _require(type(value[key]) is type(wanted) and value[key] == wanted, "M4 evidence does not establish its check")
        if index == 0:
            processes = value["processes"]
            _require(type(processes) is list and len(processes) == 2, "Missing independent child processes")
            identities = []
            for process in processes:
                _require(type(process) is dict and set(process) == {"pid", "birth"}
                    and type(process["pid"]) is int and 0 < process["pid"] < 2**31
                    and type(process["birth"]) is str and 0 < len(process["birth"]) <= 128
                    and process["birth"] != "unknown", "Unbound child process")
                identities.append((process["pid"], process["birth"]))
            _require(identities[0] != identities[1] and identities[0][0] != identities[1][0], "Child processes are not independent")
        elif index == 1:
            _require(value["phase"] in {"revoked", "failed", "disconnected"}, "Source loss did not revoke the attempt")
    _require(type(report["sources"]) is dict and report["sources"] == _source_hashes(), "M4 report is bound to different source bytes")
    return report


def read_report(path):
    path = Path(path)
    _require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= 2 * 1024 * 1024, "Invalid M4 report file")
    return _completed(room_wire.loads(path.read_bytes(), maximum=2 * 1024 * 1024))


def verify():
    report = {"format": FORMAT, "scope": {**fixture.SCOPE, "nativeWindowsFilePolicy": sys.platform == "win32"},
              "status": "FAIL", "checks": [], "evidence": {}, "sources": _source_hashes()}
    for index, (case_class, method, _expected) in enumerate(CASES):
        instance = case_class(method)
        output = io.StringIO()
        result = unittest.TextTestRunner(stream=output, verbosity=0).run(unittest.TestSuite([instance]))
        success = result.wasSuccessful() and result.testsRun == 1 and not result.skipped
        report["checks"].append({"name": CHECKS[index], "status": "PASS" if success else "FAIL"})
        report["evidence"][CHECKS[index]] = copy.deepcopy(instance.evidence)
        if not success:
            print(output.getvalue(), file=sys.stderr)
            return report
    report["status"] = "PASS"
    return _completed(report)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    arguments = parser.parse_args(argv)
    report = verify()
    arguments.output.parent.mkdir(parents=True, exist_ok=True)
    arguments.output.write_bytes(room_wire.json_bytes(report))
    print("M4 owned-process room join:", report["status"], "(live Steam/Minecraft NOT_RUN)")
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
