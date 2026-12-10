"""Process-bound observations: freshness, recovery and bounded private reads."""

import copy
import io
import json
import os
from pathlib import Path
from unittest.mock import patch
import unittest
import zipfile

from launcher import execution_lifecycle as leases, execution_revision as revisions
from launcher import execution_world_route as route, run_manifest, run_world_observation as worlds
import test_execution_world_route as fixture


class WorldObservationTests(fixture.WorldFixture):
    def setUp(self):
        super().setUp()
        self.revision = self.prepare()
        self.bind(self.revision)
        self.service = worlds.WorldObservations(self.root)

    def state(self, runs=None):
        return self.service.state([self.active] if runs is None else runs)

    def assertUnavailable(self, result):
        self.assertEqual(result["format"], worlds.FORMAT)
        for item in result["items"]:
            self.assertEqual(item["state"], "unavailable")
            self.assertIsNone(item["worldSessionId"])

    def live(self, *, state="open", world="d" * 32):
        self.report(self.revision, sequence=1, state=state, world=world)
        self.assertUnavailable(self.state())
        self.now += .2
        self.report(self.revision, sequence=2, state=state, world=world)
        result = self.state()
        self.assertEqual(result["items"][0]["state"], state)
        return result

    def test_initial_report_is_only_baseline_then_fresh_tick_confirms_menu(self):
        self.report(self.revision)
        self.assertUnavailable(self.state())
        self.assertUnavailable(self.state())
        self.now += .1
        self.report(self.revision, sequence=2)
        self.assertEqual(self.state()["items"][0]["state"], "menu")

    def test_public_schema_has_only_bound_six_fields(self):
        result = self.live()
        item = result["items"][0]
        self.assertEqual(set(item), {"runId", "profileId", "slot", "snapshotId", "state", "worldSessionId"})
        self.assertEqual(item["snapshotId"], self.revision.manifest["modInputs"]["snapshotId"])
        self.assertEqual(item["profileId"], self.profile)
        for secret in (str(self.root), '"nonce"', '"pid"', '"birth"', "PrivatePlayer", "PrivateToken"):
            self.assertNotIn(secret, json.dumps(result))

    def test_duplicates_never_extend_five_second_monotonic_freshness(self):
        self.live()
        self.now += 4.9
        self.assertEqual(self.state()["items"][0]["state"], "open")
        self.now += .2
        self.assertUnavailable(self.state())
        self.now += 20
        self.assertUnavailable(self.state())
        self.report(self.revision, sequence=3, state="open", world="d" * 32)
        self.assertEqual(self.state()["items"][0]["state"], "open")

    def test_launcher_restart_requires_new_sequence_even_for_live_native_child(self):
        self.live()
        self.service = worlds.WorldObservations(self.root)
        self.assertUnavailable(self.state())
        self.assertUnavailable(self.state())
        self.report(self.revision, sequence=3, state="open", world="d" * 32)
        self.assertEqual(self.state()["items"][0]["state"], "open")

    def test_long_poll_gap_does_not_make_an_old_unread_sequence_fresh(self):
        self.report(self.revision, sequence=1, state="open", world="d" * 32)
        self.assertUnavailable(self.state())
        self.report(self.revision, sequence=2, state="open", world="d" * 32)
        self.now += 60
        self.assertUnavailable(self.state())
        self.now += 1
        self.assertUnavailable(self.state())
        self.report(self.revision, sequence=3, state="open", world="d" * 32)
        self.assertEqual(self.state()["items"][0]["state"], "open")

    def test_steady_then_hidden_stalled_client_needs_another_real_tick(self):
        self.live()
        self.report(self.revision, sequence=3, state="open", world="d" * 32)
        self.now += 60
        self.assertUnavailable(self.state())
        self.now += 1
        self.assertUnavailable(self.state())
        self.report(self.revision, sequence=4, state="open", world="d" * 32)
        self.assertEqual(self.state()["items"][0]["state"], "open")

    def test_monotonic_backwards_rebases_without_claiming_liveness(self):
        self.live()
        self.now -= 1
        self.report(self.revision, sequence=3, state="open", world="d" * 32)
        self.assertUnavailable(self.state())
        self.assertUnavailable(self.state())
        self.now += .1
        self.report(self.revision, sequence=4, state="open", world="d" * 32)
        self.assertEqual(self.state()["items"][0]["state"], "open")

    def test_long_gap_without_progress_or_with_rollback_stays_unavailable(self):
        self.live()
        self.now += 60
        self.assertUnavailable(self.state())
        self.report(self.revision, sequence=1, state="open", world="d" * 32)
        self.assertUnavailable(self.state())
        self.now += 60
        self.report(self.revision, sequence=10, state="open", world="d" * 32)
        self.assertUnavailable(self.state())

    def test_native_bound_child_can_be_observed_before_late_launcher_attach(self):
        self.assertEqual(leases._read(self.lease.directory)["state"], "bound")
        self.assertFalse((self.root / "sessions").exists())
        self.live()

    def test_world_close_clears_session_and_reopen_uses_new_session(self):
        self.live()
        self.report(self.revision, sequence=3, state="closed")
        closed = self.state()["items"][0]
        self.assertEqual(closed["state"], "closed")
        self.assertIsNone(closed["worldSessionId"])
        self.report(self.revision, sequence=4, state="open", world="e" * 32)
        self.assertEqual(self.state()["items"][0]["worldSessionId"], "e" * 32)

    def test_sequence_rollback_invalidates_this_binding(self):
        self.live()
        self.report(self.revision, sequence=1, state="open", world="d" * 32)
        self.assertUnavailable(self.state())
        self.report(self.revision, sequence=3, state="open", world="d" * 32)
        self.assertUnavailable(self.state())

    def test_same_sequence_cannot_change_world_or_state(self):
        self.live()
        self.report(self.revision, sequence=2, state="open", world="e" * 32)
        self.assertUnavailable(self.state())

    def test_missing_report_clears_warm_claim_and_requires_new_baseline(self):
        self.live()
        (self.revision.directory / route.REPORT).unlink()
        self.assertUnavailable(self.state())
        self.report(self.revision, sequence=3, state="open", world="d" * 32)
        self.assertUnavailable(self.state())
        self.report(self.revision, sequence=4, state="open", world="d" * 32)
        self.assertEqual(self.state()["items"][0]["state"], "open")

    def test_malformed_report_never_leaks_raw_values(self):
        self.live()
        (self.revision.directory / route.REPORT).write_text('{"SECRET_PATH":"' + str(self.root) + '"}')
        self.assertUnavailable(self.state())
        self.assertNotIn("SECRET_PATH", json.dumps(self.state()))

    def test_duplicate_report_keys_are_rejected(self):
        value = self.report(self.revision)
        raw = json.dumps(value)
        (self.revision.directory / route.REPORT).write_text(raw[:-1] + ',"sequence":2}')
        self.assertUnavailable(self.state())
        self.assertFalse(self.service._progress)

    def test_report_type_and_binding_fields_are_strict(self):
        changes = ({"sequence": True}, {"sequence": 0}, {"sequence": worlds.MAX_SEQUENCE + 1},
                   {"pid": True}, {"pid": 54321}, {"slot": False}, {"slot": 1},
                   {"runId": "f" * 32}, {"profileId": "f" * 32}, {"snapshotId": "f" * 64},
                   {"nonce": "f" * 64}, {"state": "MENU"}, {"format": "unknown"},
                   {"worldSessionId": "f" * 32}, {"state": "open", "worldSessionId": None},
                   {"extra": "not accepted"})
        for change in changes:
            with self.subTest(change=change):
                self.report(self.revision, **change)
                self.assertUnavailable(self.state())
                self.assertFalse(self.service._progress)

    def test_process_death_before_or_after_report_clears_claim(self):
        self.live()
        with patch.object(leases, "_probe", return_value="dead"):
            self.assertUnavailable(self.state())
        self.report(self.revision, sequence=3, state="open", world="d" * 32)
        self.assertUnavailable(self.state())
        with patch.object(leases, "_probe", side_effect=["alive", "dead"]):
            self.report(self.revision, sequence=4, state="open", world="d" * 32)
            self.assertUnavailable(self.state())

    def test_reused_pid_with_different_birth_has_no_authority(self):
        self.live()
        altered = {**self.active, "process": {**self.active["process"], "birth": "98765"}}
        self.assertUnavailable(self.state([altered]))
        self.assertFalse(self.service._progress)

    def test_unknown_birth_or_unconfirmed_liveness_never_grants_world(self):
        for changed in ({"process": {"pid": 12345, "birth": "unknown"}},
                        {"processAlive": False}, {"stage": "preparing"}, {"session": None}):
            with self.subTest(changed=changed):
                self.assertEqual(self.state([{**self.active, **changed}])["items"], [])

    def test_legacy_and_unbound_owner_records_do_not_grant_observation(self):
        owner = leases._read(self.lease.directory)
        for row in ({**owner, "state": "spawn-pending", "process": None},
                    {key: value for key, value in {**owner, "format": leases.FORMAT, "state": "running"}.items()
                     if key != "handoff"}):
            with self.subTest(row=row):
                leases.atomic_json(self.lease.directory / leases.MARKER, row)
                self.assertEqual(self.state()["items"], [])

    def test_duplicate_lease_for_one_run_is_ambiguous(self):
        self.live()
        other = self.lease.directory.with_name(self.lease.directory.name[:-16] + "f" * 16)
        other.mkdir()
        self.assertEqual(self.state()["items"], [])

    def test_duplicate_coordinator_tuple_is_ambiguous(self):
        self.live()
        self.assertEqual(self.state([self.active, copy.deepcopy(self.active)])["items"], [])

    def test_active_run_without_matching_lease_does_not_open_observer_inputs(self):
        unrelated_slot = {**self.active, "slot": 1}
        with patch.object(self.service, "_owned_agent", side_effect=AssertionError("No matching lease needs an observer")) as agent, \
                patch.object(run_manifest, "_read_file", side_effect=AssertionError("Polling must not hash inputs")) as inputs, \
                patch.object(worlds, "_report_bytes", side_effect=AssertionError("No matching lease has a report")) as report:
            self.assertEqual(self.state([unrelated_slot]), {"format": worlds.FORMAT, "items": []})
        agent.assert_not_called()
        inputs.assert_not_called()
        report.assert_not_called()

    def test_missing_lease_clears_warm_proof_and_return_requires_new_progress(self):
        self.live()
        directory = self.revision.directory
        detached = self.root / "detached-world-revision"
        directory.rename(detached)
        try:
            with patch.object(self.service, "_owned_agent", side_effect=AssertionError("A missing lease needs no observer")) as agent, \
                    patch.object(run_manifest, "_read_file", side_effect=AssertionError("Polling must not hash inputs")) as inputs, \
                    patch.object(worlds, "_report_bytes", side_effect=AssertionError("A missing lease has no report")) as report:
                self.assertEqual(self.state(), {"format": worlds.FORMAT, "items": []})
            agent.assert_not_called()
            inputs.assert_not_called()
            report.assert_not_called()
            self.assertFalse(self.service._bindings)
            self.assertFalse(self.service._progress)
        finally:
            detached.rename(directory)
        self.assertUnavailable(self.state())
        self.assertUnavailable(self.state())
        self.report(self.revision, sequence=3, state="open", world="d" * 32)
        self.assertEqual(self.state()["items"][0]["state"], "open")

    def test_mutated_revision_descriptor_invalidates_cached_binding(self):
        self.live()
        path = self.revision.directory / revisions.MANIFEST
        value = json.loads(path.read_bytes())
        value["worldObservation"]["snapshotId"] = "f" * 64
        path.write_bytes(revisions._canonical(value))
        self.assertUnavailable(self.state())
        self.assertFalse(self.service._progress)

    def test_mutated_immutable_agent_client_or_producer_is_rejected(self):
        self.live()
        targets = [route.AGENT, self.revision.manifest["worldObservation"]["producer"],
                   *(self.revision.manifest["worldObservation"][name] for name, _, _ in route._CLIENTS)]
        for name in targets:
            with self.subTest(name=name):
                path = self.revision.directory / "inputs" / name
                raw = path.read_bytes()
                path.write_bytes(b"!" * len(raw))
                self.assertUnavailable(self.state())
                path.write_bytes(raw)

    def test_report_aliases_and_parent_redirection_are_rejected(self):
        self.live()
        path = self.revision.directory / route.REPORT
        raw = path.read_bytes()
        alias = self.root / "report-hardlink"
        try:
            os.link(path, alias)
        except OSError:
            self.skipTest("Hardlinks are not supported")
        self.assertUnavailable(self.state())
        alias.unlink()
        path.unlink()
        target = self.root / "external-report"
        target.write_bytes(raw)
        try:
            path.symlink_to(target)
        except OSError:
            self.skipTest("Symlinks are not supported")
        self.assertUnavailable(self.state())

    def test_oversized_status_is_rejected_before_open(self):
        path = self.revision.directory / route.REPORT
        path.write_bytes(b"x" * (route.MAX_REPORT + 1))
        with patch.object(worlds, "_report_reader") as opened:
            self.assertUnavailable(self.state())
        opened.assert_not_called()

    def test_report_replacement_during_read_is_unavailable(self):
        self.live()
        path = self.revision.directory / route.REPORT
        original = worlds._report_bytes
        def read(selected, budget):
            value = original(selected, budget)
            if selected == path:
                leases.atomic_json(self.lease.directory / leases.MARKER,
                                   {**leases._read(self.lease.directory), "process": {"pid": 12345, "birth": "777"}})
            return value
        with patch.object(worlds, "_report_bytes", side_effect=read):
            self.assertUnavailable(self.state())

    def test_two_windows_keep_independent_freshness_and_sessions(self):
        first_revision, first_active = self.revision, self.active
        self.live()
        self.next_run()
        second_revision = self.prepare()
        second_active = self.bind(second_revision, pid=23456, birth="65432")
        self.report(second_revision, state="open", world="e" * 32)
        result = self.state([first_active, second_active])
        self.assertEqual({row["runId"]: row["state"] for row in result["items"]},
                         {first_active["runId"]: "open", second_active["runId"]: "unavailable"})
        self.report(second_revision, sequence=2, state="open", world="e" * 32)
        result = self.state([first_active, second_active])
        self.assertEqual({row["worldSessionId"] for row in result["items"]}, {"d" * 32, "e" * 32})
        self.now += 6
        self.report(second_revision, sequence=3, state="open", world="e" * 32)
        result = self.state([first_active, second_active])
        self.assertEqual({row["runId"]: row["state"] for row in result["items"]},
                         {first_active["runId"]: "unavailable", second_active["runId"]: "unavailable"})
        self.report(second_revision, sequence=4, state="open", world="e" * 32)
        result = self.state([first_active, second_active])
        self.assertEqual({row["runId"]: row["state"] for row in result["items"]},
                         {first_active["runId"]: "unavailable", second_active["runId"]: "open"})

    def test_empty_active_set_drops_cached_identity_and_freshness(self):
        self.live()
        self.assertEqual(self.state([]), {"format": worlds.FORMAT, "items": []})
        self.assertFalse(self.service._bindings)
        self.assertFalse(self.service._progress)
        self.assertUnavailable(self.state())

    def test_global_read_budget_prevents_cold_unbounded_validation(self):
        self.report(self.revision)
        with patch.object(worlds, "MAX_POLL_BYTES", 1):
            self.assertEqual(self.state()["items"], [])
        self.assertUnavailable(self.state())
        self.report(self.revision, sequence=2)
        self.assertEqual(self.state()["items"][0]["state"], "menu")

    def test_lease_enumeration_has_finite_limit(self):
        self.report(self.revision)
        for i in range(4):
            (self.lease.directory.parent / ("unrelated-" + str(i))).mkdir()
        with patch.object(leases, "MAX_REVISIONS", 3):
            self.assertEqual(self.state()["items"], [])

    def test_active_run_enumeration_stops_at_128(self):
        self.report(self.revision)
        runs = [None] * worlds.MAX_RUNS + [self.active]
        self.assertEqual(self.state(runs)["items"], [])

    def test_poll_does_not_read_worlds_or_rehash_warm_client(self):
        self.live()
        original = run_manifest._read_file
        paths = []
        def read(path, **kwargs):
            paths.append(Path(path))
            return original(path, **kwargs)
        self.report(self.revision, sequence=3, state="open", world="d" * 32)
        with patch.object(run_manifest, "_read_file", side_effect=read), \
                patch.object(worlds, "_report_bytes", wraps=worlds._report_bytes) as reports:
            self.assertEqual(self.state()["items"][0]["state"], "open")
        self.assertEqual(paths, [])
        self.assertEqual(reports.call_count, 1)
        self.assertEqual(reports.call_args.args[0], self.revision.directory / route.REPORT)


class LargeWorldClientTests(fixture.WorldFixture):
    def test_large_client_is_budgeted_once_and_warm_polls_only_read_report(self):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
            archive.writestr("fixture/large-client.bin", b"x" * (32 * 1024**2))
        (self.cache / route.CLIENT).write_bytes(output.getvalue())
        revision = self.prepare()
        self.bind(revision)
        service = worlds.WorldObservations(self.root)
        self.report(revision, state="open", world="d" * 32)
        client = revision.directory / "inputs" / revision.manifest["worldObservation"]["client"]
        original = run_manifest._read_file
        paths = []
        def read(path, **kwargs):
            paths.append(Path(path))
            return original(path, **kwargs)
        with patch.object(worlds, "MAX_POLL_BYTES", 2 * 1024**2), \
                patch.object(run_manifest, "_read_file", side_effect=read):
            self.assertEqual(service.state([self.active])["items"], [])
        self.assertNotIn(client, paths)
        paths.clear()
        with patch.object(run_manifest, "_read_file", side_effect=read):
            self.assertEqual(service.state([self.active])["items"][0]["state"], "unavailable")
        self.assertEqual(paths.count(client), 1)
        paths.clear()
        self.report(revision, sequence=2, state="open", world="d" * 32)
        with patch.object(worlds, "MAX_POLL_BYTES", 32 * 1024), \
                patch.object(run_manifest, "_read_file", side_effect=read), \
                patch.object(worlds, "_report_bytes", wraps=worlds._report_bytes) as reports:
            self.assertEqual(service.state([self.active])["items"][0]["state"], "open")
        self.assertEqual(paths, [])
        self.assertEqual(reports.call_count, 1)


if __name__ == "__main__":
    unittest.main()
