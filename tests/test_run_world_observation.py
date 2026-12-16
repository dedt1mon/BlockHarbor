"""Process-bound observations: freshness, recovery and bounded private reads."""

import copy
from dataclasses import replace
import hashlib
import io
import json
import os
from pathlib import Path
from unittest.mock import patch
import unittest
import zipfile

from launcher import execution_lifecycle as leases, execution_revision as revisions
from launcher import execution_world_route as route, run_manifest, run_world_observation as worlds
from launcher import execution_datapack_route as datapacks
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
            self.assertEqual(item["appliedResources"], {"status": "unavailable", "generation": None, "selectedInputs": fixture.unavailable_inputs(), "effectiveResources": worlds.run_effective_resources.unavailable()})

    def live(self, *, state="open", world="d" * 32, resources=None):
        values = {"appliedResources": resources} if resources is not None else {}
        self.report(self.revision, sequence=1, state=state, world=world, **values)
        self.assertUnavailable(self.state())
        self.now += .2
        self.report(self.revision, sequence=2, state=state, world=world, **values)
        result = self.state()
        self.assertEqual(result["items"][0]["state"], state)
        return result

    def resource_report(self, sequence, status, generation, *, world="d" * 32):
        return self.report(self.revision, sequence=sequence, state="open", world=world,
                           appliedResources={"status": status, "generation": generation})

    def test_initial_report_is_only_baseline_then_fresh_tick_confirms_menu(self):
        self.report(self.revision)
        self.assertUnavailable(self.state())
        self.assertUnavailable(self.state())
        self.now += .1
        self.report(self.revision, sequence=2)
        self.assertEqual(self.state()["items"][0]["state"], "menu")

    def test_applied_resources_require_a_bound_fresh_open_world_session(self):
        resource = {"status": "applied", "generation": 1}
        self.report(self.revision, state="open", world="d" * 32,
                    format=route._REPORT_FORMATS[route.POLICY], appliedResources=resource)
        self.assertUnavailable(self.state())
        self.now += .2
        self.report(self.revision, sequence=2, state="open", world="d" * 32,
                    format=route._REPORT_FORMATS[route.POLICY], appliedResources=resource)
        result = self.state()
        self.assertEqual(result["format"], worlds.FORMAT)
        self.assertEqual(result["items"][0]["state"], "open")
        self.assertEqual(result["items"][0]["appliedResources"], {**resource, "selectedInputs": fixture.unavailable_inputs(), "effectiveResources": worlds.run_effective_resources.unavailable()})
        self.assertEqual(result["items"][0]["worldSessionId"], "d" * 32)
        self.assertFalse(self.revision.manifest["coverage"]["complete"])
        self.assertFalse(self.revision.manifest["shareable"])
        self.assertEqual(self.revision.manifest["compatibility"], "unconfirmed")

    def test_reload_status_replaces_prior_success_without_changing_world_session(self):
        self.live(resources={"status": "applied", "generation": 1})
        for sequence, status, generation in ((3, "pending", 2), (4, "failed", 2),
                                              (5, "pending", 3), (6, "applied", 3)):
            with self.subTest(status=status, generation=generation):
                self.resource_report(sequence, status, generation)
                item = self.state()["items"][0]
                self.assertEqual(item["state"], "open")
                self.assertEqual(item["worldSessionId"], "d" * 32)
                self.assertEqual(item["appliedResources"], {"status": status, "generation": generation, "selectedInputs": fixture.unavailable_inputs(), "effectiveResources": worlds.run_effective_resources.unavailable()})

    def test_poll_can_skip_generations_but_accepts_only_safe_integer_generation(self):
        self.live(resources={"status": "pending", "generation": 1})
        self.resource_report(3, "applied", worlds.MAX_SEQUENCE)
        self.assertEqual(self.state()["items"][0]["appliedResources"],
                         {"status": "applied", "generation": worlds.MAX_SEQUENCE, "selectedInputs": fixture.unavailable_inputs(), "effectiveResources": worlds.run_effective_resources.unavailable()})

    def test_legacy_private_report_has_no_resource_authority_in_public_v3(self):
        self.next_run()
        with patch.object(route, "POLICY", route.LEGACY_POLICY):
            self.revision = self.prepare()
        self.bind(self.revision)
        item = self.live()["items"][0]
        self.assertEqual(item["appliedResources"], {"status": "unavailable", "generation": None, "selectedInputs": fixture.unavailable_inputs(), "effectiveResources": worlds.run_effective_resources.unavailable()})
        raw = json.loads((self.revision.directory / route.REPORT).read_bytes())
        self.assertEqual(raw["format"], route.LEGACY_REPORT_FORMAT)
        self.assertNotIn("appliedResources", raw)
        for report_format in (route.LEGACY_REPORT_FORMAT, route.REPORT_FORMAT):
            with self.subTest(report_format=report_format):
                self.report(self.revision, sequence=3, state="open", world="d" * 32,
                            format=report_format, appliedResources={"status": "applied", "generation": 1})
                self.assertUnavailable(self.state())
                self.assertTrue(all(not progress.confirmed and progress.needs_baseline
                                    for progress in self.service._progress.values()))

    def test_v3_descriptor_rejects_a_downgraded_or_incomplete_report(self):
        for report_format in (route.LEGACY_REPORT_FORMAT, route.RESOURCE_REPORT_FORMAT, route.REPORT_FORMAT):
            with self.subTest(report_format=report_format):
                value = self.report(self.revision, state="open", world="d" * 32, format=report_format)
                value.pop("appliedResources")
                leases.atomic_json(self.revision.directory / route.REPORT, value)
                self.assertUnavailable(self.state())
                self.assertFalse(self.service._progress)

    def test_v2_applied_report_normalizes_without_inheriting_selected_provenance(self):
        self.next_run()
        with patch.object(route, "POLICY", route.RESOURCE_POLICY):
            self.revision = self.prepare()
        self.bind(self.revision)
        item = self.live(resources={"status": "applied", "generation": 3})["items"][0]
        self.assertEqual(item["appliedResources"], {"status": "applied", "generation": 3,
                                                   "selectedInputs": fixture.unavailable_inputs(), "effectiveResources": worlds.run_effective_resources.unavailable()})
        raw = json.loads((self.revision.directory / route.REPORT).read_bytes())
        self.assertEqual(raw["format"], route.RESOURCE_REPORT_FORMAT)
        self.assertEqual(set(raw["appliedResources"]), {"status", "generation"})
        raw["appliedResources"]["selectedInputs"] = {"status": "observed", "indices": [0]}
        leases.atomic_json(self.revision.directory / route.REPORT, raw)
        self.assertUnavailable(self.state())

    def test_resource_schema_rejects_unproven_claims_types_and_extra_fields(self):
        invalid = [None, [], {}, {"status": "applied"}, {"generation": 1},
                   {"status": "pipeline-complete", "generation": 1},
                   {"status": True, "generation": 1},
                   *({"status": "applied", "generation": value}
                     for value in (None, True, 0, -1, 1.0, "1", worlds.MAX_SEQUENCE + 1)),
                   {"status": "unavailable", "generation": 1},
                   {"status": "applied", "generation": 1, "packCount": 3},
                   {"status": "applied", "generation": 1, "originDigest": "a" * 64}]
        for resource in invalid:
            with self.subTest(resource=resource):
                self.report(self.revision, state="open", world="d" * 32, appliedResources=resource)
                self.assertUnavailable(self.state())
                self.assertFalse(self.service._progress)

    def test_resource_status_requires_open_world_even_when_other_binding_is_valid(self):
        for state in ("menu", "closed", "unavailable"):
            for status in ("pending", "applied", "failed"):
                with self.subTest(state=state, status=status):
                    self.report(self.revision, state=state,
                                appliedResources={"status": status, "generation": 1})
                    self.assertUnavailable(self.state())
                    self.assertFalse(self.service._progress)

    def test_duplicate_nested_generation_is_rejected(self):
        value = self.resource_report(1, "applied", 1)
        raw = json.dumps(value).replace('"generation": 1', '"generation": 1, "generation": 2')
        (self.revision.directory / route.REPORT).write_text(raw, encoding="utf-8")
        self.assertUnavailable(self.state())
        self.assertFalse(self.service._progress)

    def test_same_sequence_cannot_change_resource_state_or_generation(self):
        for status, generation in (("pending", 2), ("failed", 1), ("applied", 2), ("unavailable", None)):
            with self.subTest(status=status, generation=generation):
                self.service = worlds.WorldObservations(self.root)
                self.live(resources={"status": "applied", "generation": 1})
                self.resource_report(2, status, generation)
                self.assertUnavailable(self.state())
                self.resource_report(3, "applied", 2)
                self.assertUnavailable(self.state())

    def test_later_sequence_cannot_replay_superseded_or_failed_generation(self):
        for previous, status, generation in (("pending", "applied", 2), ("failed", "applied", 3),
                                             ("applied", "pending", 3), ("applied", "failed", 3)):
            with self.subTest(previous=previous, status=status, generation=generation):
                self.service = worlds.WorldObservations(self.root)
                self.live(resources={"status": previous, "generation": 3})
                self.resource_report(3, status, generation)
                self.assertUnavailable(self.state())
                self.resource_report(4, "applied", 4)
                self.assertUnavailable(self.state())

    def test_unavailable_does_not_erase_failed_or_superseded_generation(self):
        for previous, state, generation in (("failed", "open", 3), ("failed", "unavailable", 3),
                                            ("pending", "open", 2)):
            with self.subTest(previous=previous, state=state, generation=generation):
                self.service = worlds.WorldObservations(self.root)
                self.live(resources={"status": previous, "generation": 3})
                self.report(self.revision, sequence=3, state=state,
                            world="d" * 32 if state == "open" else None)
                item = self.state()["items"][0]
                self.assertEqual(item["state"], state)
                self.assertEqual(item["appliedResources"], {"status": "unavailable", "generation": None, "selectedInputs": fixture.unavailable_inputs(), "effectiveResources": worlds.run_effective_resources.unavailable()})
                self.resource_report(4, "applied", generation)
                self.assertUnavailable(self.state())

    def test_malformed_gap_cannot_replay_failed_or_superseded_resource_generation(self):
        for generation in (6, 7):
            with self.subTest(generation=generation):
                self.service = worlds.WorldObservations(self.root)
                self.live(resources={"status": "failed", "generation": 7})
                (self.revision.directory / route.REPORT).write_bytes(b"not a report")
                self.assertUnavailable(self.state())
                self.resource_report(3, "applied", generation)
                self.assertUnavailable(self.state())
                self.resource_report(4, "applied", generation)
                self.assertUnavailable(self.state())

    def test_duplicate_coordinator_gap_cannot_resurrect_failed_resource_generation(self):
        self.live(resources={"status": "failed", "generation": 7})
        self.assertEqual(self.state([self.active, copy.deepcopy(self.active)])["items"], [])
        self.resource_report(3, "applied", 7)
        self.assertUnavailable(self.state())
        self.resource_report(4, "applied", 7)
        self.assertUnavailable(self.state())

    def test_foreign_duplicate_processes_cannot_erase_the_known_failed_child_history(self):
        self.live(resources={"status": "failed", "generation": 7})
        key = next(iter(self.service._progress))
        foreign = [{**self.active, "process": {"pid": pid, "birth": str(pid)}}
                   for pid in (23456, 34567)]
        self.assertEqual(self.state(foreign)["items"], [])
        self.assertIn(key, self.service._progress)
        self.resource_report(3, "applied", 7)
        self.assertUnavailable(self.state())
        self.resource_report(4, "applied", 7)
        self.assertUnavailable(self.state())

    def test_recognizable_invalid_coordinator_gap_keeps_existing_resource_history(self):
        for change in ({"process": {"pid": 12345, "birth": "unknown"}},
                       {"stage": "preparing"}, {"session": None}):
            with self.subTest(change=change):
                self.service = worlds.WorldObservations(self.root)
                self.live(resources={"status": "failed", "generation": 7})
                self.assertEqual(self.state([{**self.active, **change}])["items"], [])
                self.resource_report(3, "applied", 6)
                self.assertUnavailable(self.state())
                self.resource_report(4, "applied", 6)
                self.assertUnavailable(self.state())

    def test_coordinator_ambiguity_requires_new_baseline_but_allows_new_generation(self):
        for rows in ([self.active, copy.deepcopy(self.active)],
                     [self.active, {**self.active, "process": {"pid": 12345, "birth": "unknown"}}]):
            with self.subTest(rows=rows):
                self.service = worlds.WorldObservations(self.root)
                self.live(resources={"status": "failed", "generation": 7})
                self.assertEqual(self.state(rows)["items"], [])
                self.resource_report(3, "pending", 8)
                self.assertUnavailable(self.state())
                self.assertUnavailable(self.state())
                self.resource_report(4, "applied", 8)
                self.assertEqual(self.state()["items"][0]["appliedResources"], {"status": "applied", "generation": 8, "selectedInputs": fixture.unavailable_inputs(), "effectiveResources": worlds.run_effective_resources.unavailable()})

    def test_unrelated_unsupported_coordinator_rows_do_not_hide_live_resources_or_create_history(self):
        self.live(resources={"status": "applied", "generation": 7})
        foreign = {**self.active, "runId": "f" * 32, "profile": "e" * 32, "slot": 1,
                   "process": {"pid": 23456, "birth": "unknown"}}
        rows = [self.active, *[copy.deepcopy(foreign) for _ in range(worlds.MAX_RUNS - 1)]]
        item = self.state(rows)["items"][0]
        self.assertEqual(item["runId"], self.active["runId"])
        self.assertEqual(item["appliedResources"], {"status": "applied", "generation": 7, "selectedInputs": fixture.unavailable_inputs(), "effectiveResources": worlds.run_effective_resources.unavailable()})
        self.assertEqual(len(self.service._progress), 1)

    def test_temporary_binding_or_catalog_failure_keeps_resource_terminal_history(self):
        altered_owner = copy.deepcopy(leases._read(self.revision.directory))
        altered_owner["revision"]["revisionId"] = "f" * 64
        failures = (
            (worlds, "_report_bytes", {"side_effect": OSError("temporary report read")}),
            (worlds, "_owner", {"side_effect": OSError("temporary owner read")}),
            (worlds, "_owner", {"return_value": altered_owner}),
            (worlds._Binding, "check", {"side_effect": OSError("temporary immutable read")}),
            (self.service, "_directories", {"side_effect": OSError("temporary directory read")}),
            (self.service, "_directories", {"return_value": {}}),
            (self.service, "_owned_agent", {"side_effect": OSError("temporary agent catalog read")}),
        )
        for target, name, change in failures:
            with self.subTest(target=type(target).__name__, name=name, change=change):
                # Reset only the independent test case, never the live service
                # between its failure and attempted replay.
                self.service._bindings.clear()
                self.service._progress.clear()
                self.live(resources={"status": "failed", "generation": 7})
                with patch.object(target, name, **change):
                    self.assertUnavailable(self.state())
                self.resource_report(3, "applied", 7)
                self.assertUnavailable(self.state())
                self.resource_report(4, "applied", 7)
                self.assertUnavailable(self.state())

    def test_malformed_gap_keeps_existing_sequence_and_resource_rollback_taint(self):
        for sequence, generation in ((1, 7), (3, 6)):
            with self.subTest(sequence=sequence, generation=generation):
                self.service = worlds.WorldObservations(self.root)
                self.live(resources={"status": "applied", "generation": 7})
                self.resource_report(sequence, "applied", generation)
                self.assertUnavailable(self.state())
                (self.revision.directory / route.REPORT).write_bytes(b"not a report")
                self.assertUnavailable(self.state())
                self.resource_report(4, "applied", 8)
                self.assertUnavailable(self.state())
                self.resource_report(5, "applied", 8)
                self.assertUnavailable(self.state())

    def test_valid_new_generation_after_unreadable_report_needs_baseline_and_progress(self):
        self.live(resources={"status": "failed", "generation": 7})
        (self.revision.directory / route.REPORT).unlink()
        self.assertUnavailable(self.state())
        self.resource_report(3, "pending", 8)
        self.assertUnavailable(self.state())
        self.assertUnavailable(self.state())
        self.resource_report(4, "pending", 8)
        self.assertEqual(self.state()["items"][0]["appliedResources"], {"status": "pending", "generation": 8, "selectedInputs": fixture.unavailable_inputs(), "effectiveResources": worlds.run_effective_resources.unavailable()})
        self.resource_report(5, "applied", 8)
        self.assertEqual(self.state()["items"][0]["appliedResources"], {"status": "applied", "generation": 8, "selectedInputs": fixture.unavailable_inputs(), "effectiveResources": worlds.run_effective_resources.unavailable()})

    def test_new_world_after_read_failure_has_its_own_resource_generation(self):
        self.live(resources={"status": "failed", "generation": 7})
        self.assertUnavailable(self.service.state(None))
        self.resource_report(3, "pending", 1, world="e" * 32)
        self.assertUnavailable(self.state())
        self.resource_report(4, "applied", 1, world="e" * 32)
        item = self.state()["items"][0]
        self.assertEqual(item["worldSessionId"], "e" * 32)
        self.assertEqual(item["appliedResources"], {"status": "applied", "generation": 1, "selectedInputs": fixture.unavailable_inputs(), "effectiveResources": worlds.run_effective_resources.unavailable()})

    def test_new_world_session_can_start_generation_one_after_close(self):
        self.live(resources={"status": "applied", "generation": 7})
        self.report(self.revision, sequence=3, state="closed")
        item = self.state()["items"][0]
        self.assertEqual(item["state"], "closed")
        self.assertEqual(item["appliedResources"], {"status": "unavailable", "generation": None, "selectedInputs": fixture.unavailable_inputs(), "effectiveResources": worlds.run_effective_resources.unavailable()})
        self.resource_report(4, "pending", 1, world="e" * 32)
        self.assertEqual(self.state()["items"][0]["appliedResources"], {"status": "pending", "generation": 1, "selectedInputs": fixture.unavailable_inputs(), "effectiveResources": worlds.run_effective_resources.unavailable()})
        self.resource_report(5, "applied", 1, world="e" * 32)
        item = self.state()["items"][0]
        self.assertEqual(item["worldSessionId"], "e" * 32)
        self.assertEqual(item["appliedResources"], {"status": "applied", "generation": 1, "selectedInputs": fixture.unavailable_inputs(), "effectiveResources": worlds.run_effective_resources.unavailable()})

    def test_resource_success_expires_and_restart_needs_new_report_progress(self):
        self.live(resources={"status": "applied", "generation": 2})
        self.now += worlds.TTL_SECONDS + .1
        self.assertUnavailable(self.state())
        self.service = worlds.WorldObservations(self.root)
        self.assertUnavailable(self.state())
        self.assertUnavailable(self.state())
        self.now += .1
        self.resource_report(3, "applied", 2)
        self.assertEqual(self.state()["items"][0]["appliedResources"], {"status": "applied", "generation": 2, "selectedInputs": fixture.unavailable_inputs(), "effectiveResources": worlds.run_effective_resources.unavailable()})

    def test_public_schema_has_only_bound_world_and_resource_status_fields(self):
        result = self.live()
        item = result["items"][0]
        self.assertEqual(set(item), {"runId", "profileId", "slot", "snapshotId", "state", "worldSessionId", "appliedResources", "serverConfig", "composition"})
        self.assertEqual(item["serverConfig"], {"status": "unavailable", "generation": None, "digest": None})
        self.assertEqual(item["appliedResources"], {"status": "unavailable", "generation": None, "selectedInputs": fixture.unavailable_inputs(), "effectiveResources": worlds.run_effective_resources.unavailable()})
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
        self.live(resources={"status": "applied", "generation": 1})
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
        self.live(resources={"status": "applied", "generation": 1})
        with patch.object(leases, "_probe", return_value="dead"):
            self.assertUnavailable(self.state())
        self.report(self.revision, sequence=3, state="open", world="d" * 32)
        self.assertUnavailable(self.state())
        with patch.object(leases, "_probe", side_effect=["alive", "dead"]):
            self.report(self.revision, sequence=4, state="open", world="d" * 32)
            self.assertUnavailable(self.state())

    def test_reused_pid_with_different_birth_has_no_authority(self):
        self.live(resources={"status": "applied", "generation": 1})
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
            self.assertTrue(self.service._progress)
            self.assertTrue(all(not progress.confirmed and progress.needs_baseline
                                for progress in self.service._progress.values()))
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
        self.assertTrue(self.service._progress)
        self.assertTrue(all(not progress.confirmed and progress.needs_baseline
                            for progress in self.service._progress.values()))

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
        self.live(resources={"status": "applied", "generation": 1})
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
        self.live(resources={"status": "applied", "generation": 7})
        self.next_run()
        second_revision = self.prepare()
        second_active = self.bind(second_revision, pid=23456, birth="65432")
        self.report(second_revision, state="open", world="e" * 32,
                    appliedResources={"status": "pending", "generation": 1})
        result = self.state([first_active, second_active])
        self.assertEqual({row["runId"]: row["state"] for row in result["items"]},
                         {first_active["runId"]: "open", second_active["runId"]: "unavailable"})
        self.report(second_revision, sequence=2, state="open", world="e" * 32,
                    appliedResources={"status": "pending", "generation": 1})
        result = self.state([first_active, second_active])
        self.assertEqual({row["worldSessionId"] for row in result["items"]}, {"d" * 32, "e" * 32})
        self.assertEqual({row["runId"]: row["appliedResources"] for row in result["items"]},
                         {first_active["runId"]: {"status": "applied", "generation": 7,
                                                 "selectedInputs": fixture.unavailable_inputs(), "effectiveResources": worlds.run_effective_resources.unavailable()},
                          second_active["runId"]: {"status": "pending", "generation": 1,
                                                  "selectedInputs": fixture.unavailable_inputs(), "effectiveResources": worlds.run_effective_resources.unavailable()}})
        self.now += 6
        self.report(second_revision, sequence=3, state="open", world="e" * 32,
                    appliedResources={"status": "applied", "generation": 1})
        result = self.state([first_active, second_active])
        self.assertEqual({row["runId"]: row["state"] for row in result["items"]},
                         {first_active["runId"]: "unavailable", second_active["runId"]: "unavailable"})
        self.report(second_revision, sequence=4, state="open", world="e" * 32,
                    appliedResources={"status": "applied", "generation": 1})
        result = self.state([first_active, second_active])
        self.assertEqual({row["runId"]: row["state"] for row in result["items"]},
                         {first_active["runId"]: "unavailable", second_active["runId"]: "open"})
        self.assertEqual({row["runId"]: row["appliedResources"] for row in result["items"]},
                         {first_active["runId"]: {"status": "unavailable", "generation": None,
                                                 "selectedInputs": fixture.unavailable_inputs(), "effectiveResources": worlds.run_effective_resources.unavailable()},
                          second_active["runId"]: {"status": "applied", "generation": 1,
                                                  "selectedInputs": fixture.unavailable_inputs(), "effectiveResources": worlds.run_effective_resources.unavailable()}})

    def test_empty_active_set_drops_cached_identity_and_freshness(self):
        self.live(resources={"status": "failed", "generation": 7})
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

    def test_oversized_coordinator_poll_preserves_failed_generation_history(self):
        self.live(resources={"status": "failed", "generation": 7})
        key = next(iter(self.service._progress))
        self.assertEqual(self.state([None] * worlds.MAX_RUNS + [self.active])["items"], [])
        self.assertIn(key, self.service._progress)
        self.assertTrue(self.service._progress[key].needs_baseline)
        self.resource_report(3, "applied", 7)
        self.assertUnavailable(self.state())
        self.resource_report(4, "applied", 7)
        self.assertUnavailable(self.state())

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
        self.assertEqual(reports.call_count, 2)  # Two bounded reads fence the composition vector.
        self.assertEqual(reports.call_args.args[0], self.revision.directory / route.REPORT)


class SelectedInputObservationTests(fixture.WorldFixture):
    state = WorldObservationTests.state
    assertUnavailable = WorldObservationTests.assertUnavailable

    def setUp(self):
        super().setUp()
        self.enable_datapacks(ordered=True)
        self.revision = self.prepare()
        self.bind(self.revision)
        self.service = worlds.WorldObservations(self.root)

    def source_report(self, sequence, indices=(-1, 1, 0, 1), *, generation=7, status="applied", world="d" * 32):
        selected = {"status": "unavailable", "indices": None} if indices is None else {
            "status": "observed", "indices": list(indices)}
        return self.report(self.revision, sequence=sequence, state="open", world=world,
                           appliedResources={"status": status, "generation": generation, "selectedInputs": selected})

    def live_sources(self, indices=(-1, 1, 0, 1), *, generation=7):
        self.source_report(1, indices, generation=generation)
        self.assertUnavailable(self.state())
        self.now += .1
        self.source_report(2, indices, generation=generation)
        return self.state()["items"][0]

    def assertAppliedWithoutSources(self, result, generation=7):
        item = result["items"][0]
        self.assertEqual(item["state"], "open")
        self.assertEqual(item["appliedResources"], {"status": "applied", "generation": generation,
                                                   "selectedInputs": fixture.unavailable_inputs(), "effectiveResources": worlds.run_effective_resources.unavailable()})

    def reprepare_config(self, transform):
        original = datapacks.plan
        def altered(*args, **kwargs):
            result = original(*args, **kwargs)
            return replace(result, config=transform(result.config))
        self.next_run()
        with patch.object(datapacks, "plan", side_effect=altered):
            self.revision = self.prepare()
        self.bind(self.revision)
        self.service = worlds.WorldObservations(self.root)

    def test_ordered_occurrences_bind_exact_retained_rows_without_public_paths(self):
        item = self.live_sources()
        selected = item["appliedResources"]["selectedInputs"]
        rows = {row["path"]: row for row in self.revision.manifest["files"]}
        source = [None]
        for ordinal in (1, 0, 1):
            row = rows[f"p/{ordinal:04d}.zip"]
            source.append({"ordinal": ordinal, **{key: row[key] for key in ("size", "sha256", "sha512")}})
        raw = json.dumps({"format": "BlockHarborRetainedManagerInputs/1", "revisionId": self.revision.revision_id,
            "snapshotId": item["snapshotId"], "inputs": source}, ensure_ascii=False,
            sort_keys=True, separators=(",", ":")).encode("utf-8")
        self.assertEqual(selected, {"status": "observed", "verifiedCount": 2, "unverifiedPackCount": 1,
                                    "digest": hashlib.sha256(raw).hexdigest()})
        for secret in ("indices", "input-00.zip", str(self.instance), "p/0000.zip", "nonce", "producerSha256"):
            self.assertNotIn(secret, json.dumps(item))
        self.assertFalse(self.revision.manifest["coverage"]["complete"])
        self.assertFalse(self.revision.manifest["shareable"])
        self.assertEqual(self.revision.manifest["compatibility"], "unconfirmed")

    def test_unknown_positions_duplicates_and_order_change_the_next_generation_digest(self):
        previous = self.live_sources([0, -1, 1])["appliedResources"]["selectedInputs"]["digest"]
        for sequence, indices in enumerate(([1, -1, 0], [1, 0, -1], [1, 0, 0, -1]), 3):
            self.source_report(sequence, indices, generation=sequence + 5)
            current = self.state()["items"][0]["appliedResources"]["selectedInputs"]
            self.assertEqual(current["verifiedCount"], 2)
            self.assertEqual(current["unverifiedPackCount"], 1)
            self.assertNotEqual(current["digest"], previous)
            previous = current["digest"]

    def test_same_applied_generation_cannot_change_provenance_even_after_hidden_gap(self):
        for gap in (False, True):
            with self.subTest(gap=gap):
                self.service = worlds.WorldObservations(self.root)
                self.live_sources([0])
                if gap:
                    (self.revision.directory / route.REPORT).write_bytes(b"not a report")
                    self.assertUnavailable(self.state())
                self.source_report(3, [1])
                first = self.state()
                if gap:
                    self.assertUnavailable(first)
                else:
                    self.assertAppliedWithoutSources(first)
                self.source_report(4, [1])
                self.assertAppliedWithoutSources(self.state())
                self.source_report(5, [0])
                self.assertAppliedWithoutSources(self.state())

    def test_explicit_private_downgrade_is_terminal_but_new_generation_can_confirm(self):
        self.live_sources([0])
        self.source_report(3, None)
        self.assertAppliedWithoutSources(self.state())
        self.source_report(4, [0])
        self.assertAppliedWithoutSources(self.state())
        self.source_report(5, [1], generation=8)
        self.assertEqual(self.state()["items"][0]["appliedResources"]["selectedInputs"]["status"], "observed")

    def test_initial_applied_unavailable_cannot_upgrade_same_generation(self):
        self.live_sources(None)
        self.source_report(3, [0])
        self.assertAppliedWithoutSources(self.state())
        self.source_report(4, [0])
        self.assertAppliedWithoutSources(self.state())

    def test_same_sequence_cannot_change_only_the_source_proof(self):
        self.live_sources([0])
        self.source_report(2, [1])
        self.assertAppliedWithoutSources(self.state())
        self.source_report(3, [0])
        self.assertAppliedWithoutSources(self.state())

    def test_temporary_report_gap_can_recover_only_identical_proof_after_progress(self):
        selected = self.live_sources()["appliedResources"]["selectedInputs"]
        (self.revision.directory / route.REPORT).unlink()
        self.assertUnavailable(self.state())
        self.source_report(3)
        self.assertUnavailable(self.state())
        self.source_report(4)
        self.assertEqual(self.state()["items"][0]["appliedResources"]["selectedInputs"], selected)

    def test_optional_authority_read_failure_preserves_applied_and_requires_new_proof_baseline(self):
        selected = self.live_sources()["appliedResources"]["selectedInputs"]
        with patch.object(worlds._SelectedBinding, "check", side_effect=OSError("temporary optional read")):
            self.source_report(3)
            self.assertAppliedWithoutSources(self.state())
        self.source_report(4)
        self.assertAppliedWithoutSources(self.state())
        self.source_report(5)
        self.assertEqual(self.state()["items"][0]["appliedResources"]["selectedInputs"], selected)

    def test_selected_shape_and_indices_cannot_invalidate_base_applied_observation(self):
        cases = [None, {}, {"status": "observed", "indices": None},
                 {"status": "observed", "indices": [True]}, {"status": "observed", "indices": [1.0]},
                 {"status": "observed", "indices": [-2]}, {"status": "observed", "indices": [32]},
                 {"status": "observed", "indices": [2]}, {"status": "observed", "indices": [0] * 129},
                 {"status": "unavailable", "indices": []},
                 {"status": "observed", "indices": [0], "path": "SECRET_path"}]
        for selected in cases:
            with self.subTest(selected=selected):
                self.service = worlds.WorldObservations(self.root)
                for sequence in (1, 2):
                    self.report(self.revision, sequence=sequence, state="open", world="d" * 32,
                        appliedResources={"status": "applied", "generation": 7, "selectedInputs": selected})
                    result = self.state()
                self.assertAppliedWithoutSources(result)
                self.assertNotIn("SECRET_path", json.dumps(result))

    def test_datapack_descriptor_instance_has_strict_lexical_paths_without_source_scan(self):
        import base64
        for instance in ("relative", str(self.instance / ".." / "other"), str(self.instance) + "/./",
                         str(self.instance) + "\x00", str(self.instance) + "\nprivate"):
            with self.subTest(instance=instance):
                def transform(raw):
                    lines = raw.decode("ascii").split("\n")
                    lines[5] = "instance=" + base64.b64encode(instance.encode("utf-8")).decode("ascii")
                    return "\n".join(lines).encode("ascii")
                self.reprepare_config(transform)
                self.live_sources()
                self.assertAppliedWithoutSources(self.state())

    def test_foreign_descriptor_binding_or_swapped_input_hash_never_grants_selected_proof(self):
        for field in ("run", "snapshot", "pack"):
            with self.subTest(field=field):
                def transform(raw):
                    lines = raw.decode("ascii").split("\n")
                    if field == "pack":
                        parts = lines[11].split("|")
                        parts[-1] = "f" * 64
                        lines[11] = "|".join(parts)
                    else:
                        index = 1 if field == "run" else 4
                        lines[index] = field + "=" + "f" * (32 if field == "run" else 64)
                    return "\n".join(lines).encode("ascii")
                self.reprepare_config(transform)
                self.live_sources()
                self.assertAppliedWithoutSources(self.state())

    def test_retained_identity_does_not_read_or_require_mutable_author_packs(self):
        for name in (*self.datapack_paths, *self.datapack_shared_paths):
            (self.instance / name).unlink()
        item = self.live_sources()
        self.assertEqual(item["appliedResources"]["selectedInputs"]["verifiedCount"], 2)

    def test_owned_datapack_catalog_changes_only_hide_optional_provenance(self):
        for name in (datapacks.AGENT_SOURCE, "launcher/execution_datapack_agent.json"):
            with self.subTest(name=name):
                path = self.datapack_catalog / name
                raw = path.read_bytes()
                self.service = worlds.WorldObservations(self.root)
                self.live_sources()
                path.write_bytes(raw + b" ")
                self.source_report(3)
                self.assertAppliedWithoutSources(self.state())
                path.write_bytes(raw)
                # Restoration must not silently adopt new immutable fingerprints.
                self.source_report(4)
                self.assertAppliedWithoutSources(self.state())

    def test_changed_private_zip_fingerprint_is_not_rebased_into_authority(self):
        self.live_sources()
        path = self.revision.directory / "inputs/p/0000.zip"
        before = path.stat()
        path.write_bytes(b"!" * before.st_size)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        for sequence in (3, 4, 5):
            self.source_report(sequence)
            self.assertAppliedWithoutSources(self.state())

    def test_optional_budget_failure_preserves_base_and_zip_bytes_are_never_rehashed_by_poll(self):
        self.report(self.revision)
        self.state()
        self.report(self.revision, sequence=2, state="open", world="d" * 32,
                    appliedResources={"status": "pending", "generation": 7})
        self.state()
        self.source_report(3)
        with patch.object(worlds, "MAX_POLL_BYTES", 32 * 1024):
            self.assertAppliedWithoutSources(self.state())
        original = run_manifest._read_file
        def read(path, **kwargs):
            if Path(path).parent == self.revision.directory / "inputs/p":
                raise AssertionError("Polling must not rehash selected ZIP payload bytes")
            return original(path, **kwargs)
        with patch.object(run_manifest, "_read_file", side_effect=read):
            self.source_report(4)
            self.assertAppliedWithoutSources(self.state())
            self.source_report(5)
            self.assertEqual(self.state()["items"][0]["appliedResources"]["selectedInputs"]["status"], "observed")

    def test_coordinator_ambiguity_and_overflow_do_not_erase_provenance_floor(self):
        polls = ([self.active, copy.deepcopy(self.active)],
                 [{**self.active, "process": {"pid": 12345, "birth": "unknown"}}],
                 [None] * worlds.MAX_RUNS + [self.active])
        for rows in polls:
            with self.subTest(rows=len(rows)):
                self.service = worlds.WorldObservations(self.root)
                self.live_sources([0])
                self.assertEqual(self.state(rows)["items"], [])
                self.source_report(3, [1])
                self.assertUnavailable(self.state())
                self.source_report(4, [1])
                self.assertAppliedWithoutSources(self.state())
                self.assertLessEqual(len(self.service._progress), worlds.MAX_RUNS)

    def test_foreign_duplicate_processes_cannot_rebaseline_changed_selected_proof(self):
        self.live_sources([0])
        key = next(iter(self.service._progress))
        foreign = [{**self.active, "process": {"pid": pid, "birth": str(pid)}}
                   for pid in (23456, 34567)]
        self.assertEqual(self.state(foreign)["items"], [])
        self.assertIn(key, self.service._progress)
        self.source_report(3, [1])
        self.assertUnavailable(self.state())
        self.source_report(4, [1])
        self.assertAppliedWithoutSources(self.state())

    def test_expired_proof_needs_progress_and_cannot_return_as_changed_subset(self):
        for indices in ([0], [1]):
            with self.subTest(indices=indices):
                self.service = worlds.WorldObservations(self.root)
                original = self.live_sources([0])["appliedResources"]["selectedInputs"]
                self.now += worlds.TTL_SECONDS + .1
                self.assertUnavailable(self.state())
                self.source_report(3, indices)
                selected = self.state()["items"][0]["appliedResources"]["selectedInputs"]
                self.assertEqual(selected, original if indices == [0] else fixture.unavailable_inputs())

    def test_pending_failed_and_new_world_do_not_inherit_the_previous_selected_proof(self):
        self.live_sources([0])
        for sequence, status in ((3, "pending"), (4, "failed")):
            self.source_report(sequence, None, generation=8, status=status)
            self.assertEqual(self.state()["items"][0]["appliedResources"]["selectedInputs"], fixture.unavailable_inputs())
        self.source_report(5, [1], generation=1, world="e" * 32)
        item = self.state()["items"][0]
        self.assertEqual(item["worldSessionId"], "e" * 32)
        self.assertEqual(item["appliedResources"]["selectedInputs"]["verifiedCount"], 1)

    def test_same_bytes_at_different_ordinals_and_new_revision_have_distinct_digests(self):
        (self.instance / self.datapack_paths[1]).write_bytes((self.instance / self.datapack_paths[0]).read_bytes())
        self.next_run()
        self.revision = self.prepare()
        self.bind(self.revision)
        self.service = worlds.WorldObservations(self.root)
        first = self.live_sources([0])["appliedResources"]["selectedInputs"]["digest"]
        self.source_report(3, [1], generation=8)
        second = self.state()["items"][0]["appliedResources"]["selectedInputs"]["digest"]
        self.assertNotEqual(first, second)
        snapshot = self.revision.manifest["worldObservation"]["snapshotId"]
        self.next_run()
        self.revision = self.prepare()
        self.bind(self.revision, pid=23456, birth="65432")
        self.assertEqual(self.revision.manifest["worldObservation"]["snapshotId"], snapshot)
        self.assertNotEqual(first, self.live_sources([0])["appliedResources"]["selectedInputs"]["digest"])

    def test_public_mutation_cannot_alias_cached_rows_or_provenance_history(self):
        item = self.live_sources()
        expected = dict(item["appliedResources"]["selectedInputs"])
        item["appliedResources"]["selectedInputs"].update(digest="f" * 64, verifiedCount=99)
        binding = next(iter(self.service._bindings.values()))
        with self.assertRaises(TypeError):
            binding.selected.rows[0]["size"] = 0
        self.source_report(3)
        self.assertEqual(self.state()["items"][0]["appliedResources"]["selectedInputs"], expected)

    def test_maximum_manager_occurrences_and_all_32_selected_ordinals_are_bounded(self):
        self.enable_datapacks(32, ordered=True)
        self.next_run()
        self.revision = self.prepare()
        self.bind(self.revision)
        self.service = worlds.WorldObservations(self.root)
        item = self.live_sources([*range(32), *([-1] * 96)])
        self.assertEqual(item["appliedResources"]["selectedInputs"]["verifiedCount"], 32)
        self.assertEqual(item["appliedResources"]["selectedInputs"]["unverifiedPackCount"], 96)
        self.source_report(3, [0] * 128, generation=8)
        selected = self.state()["items"][0]["appliedResources"]["selectedInputs"]
        self.assertEqual((selected["verifiedCount"], selected["unverifiedPackCount"]), (1, 0))
        self.source_report(4, [-1] * 128, generation=9)
        selected = self.state()["items"][0]["appliedResources"]["selectedInputs"]
        self.assertEqual((selected["verifiedCount"], selected["unverifiedPackCount"]), (0, 128))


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
        self.assertEqual(reports.call_count, 2)  # Two bounded reads fence the composition vector.


if __name__ == "__main__":
    unittest.main()
