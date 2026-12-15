"""M3 local authority uses real retained-input readers and synthetic producers.

No Minecraft or Steam runs here. The inherited fixture explicitly supplies
non-executable observer binaries and process identity doubles.
"""

import copy
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from launcher import execution_lifecycle as leases, lifecycle, room_source, run_snapshots
from launcher import execution_world_route as route
from launcher import run_world_observation as worlds
from test_execution_world_route import WorldFixture


class RoomSourceTests(WorldFixture):
    def setUp(self):
        super().setUp()
        self.observations = worlds.WorldObservations(self.root)
        self.rows = []
        for index in range(2):
            if index:
                self.next_run()
            revision = self.prepare()
            active = self.bind(revision, pid=12345 + index, birth=str(54321 + index))
            self.assertTrue(self.snapshots.attach(active["runId"], active["profile"], active["slot"], active["process"]))
            self.rows.append({"revision": revision, "active": active, "world": str(index + 1) * 32,
                              "sequence": 0, "snapshot": revision.manifest["worldObservation"]["snapshotId"]})
        actual_identity = run_snapshots.sessions.process_identity
        def identity(pid):
            for row in self.rows:
                if row["active"]["process"]["pid"] == pid:
                    return copy.deepcopy(row["active"]["process"])
            return actual_identity(pid)
        self.enterContext(patch.object(run_snapshots.sessions, "process_identity", side_effect=identity))
        self.sources = room_source.LocalRoomSources(SimpleNamespace(root=self.root), self.snapshots,
                                                   self.observations, self.runs)
        self.warm()

    def runs(self):
        return [copy.deepcopy(row["active"]) for row in self.rows]

    def publish(self, index, state="open"):
        row = self.rows[index]
        row["sequence"] += 1
        self.active = row["active"]
        self.report(row["revision"], sequence=row["sequence"], state=state,
                    world=row["world"] if state == "open" else None)

    def warm(self):
        for _ in range(2):
            for index in range(len(self.rows)):
                self.publish(index)
            self.observations.state(self.runs())
            self.now += .2

    def source(self, index=0):
        row = self.rows[index]
        return self.sources.resolve(row["active"]["runId"], row["snapshot"])

    def test_fresh_source_has_defensive_manifest_and_finite_private_free_summary(self):
        source = self.source()
        self.assertEqual(source.composition["status"], "partial")
        self.assertEqual(set(source.composition), {"status", "components"})
        self.assertEqual(len(source.composition["components"]), 5)
        self.assertFalse(source.manifest["shareable"])
        self.assertEqual(source.manifest["coverage"]["world"], "not-captured")
        public = json.dumps(source.composition)
        for secret in (str(self.root), self.rows[0]["active"]["runId"], self.rows[0]["world"],
                       "digest", "revisionId", "pid", "54321", "nonce", "PrivatePlayer"):
            self.assertNotIn(secret, public)
        manifest = source.manifest
        manifest["files"].clear()
        summary = source.composition
        summary["components"].clear()
        self.assertTrue(source.manifest["files"])
        self.assertEqual(len(source.composition["components"]), 5)
        source.check()

    def test_heartbeat_does_not_change_grant_and_other_run_history_is_retained(self):
        source = self.source()
        other = worlds._key(worlds._run(self.rows[1]["active"]))
        progress = self.observations._progress[other]
        binding = source.binding
        self.now += .2
        self.publish(0)
        self.publish(1)
        source.check()
        self.assertEqual(source.binding, binding)
        self.assertIs(self.observations._progress[other], progress)
        self.assertTrue(progress.confirmed)

    def test_closed_reopened_world_cannot_revive_old_source(self):
        source = self.source()
        self.publish(0, "closed")
        with self.assertRaises(ValueError):
            source.check()
        self.rows[0]["world"] = "4" * 32
        self.warm()
        new_source = self.source()
        self.assertNotEqual(source.binding, new_source.binding)
        new_source.check()
        with self.assertRaises(ValueError):
            source.check()

    def test_changed_private_world_descriptor_revokes_source(self):
        source = self.source()
        path = self.rows[0]["revision"].directory / "inputs" / route.CONFIG
        path.unlink()
        with self.assertRaises(ValueError):
            source.check()
        with self.assertRaises(ValueError):
            self.source()

    def test_expiry_after_inventory_recheck_cannot_return_old_positive_row(self):
        original = self.observations._recheck_current
        def expire(observation, budget):
            value = original(observation, budget)
            self.now += worlds.TTL_SECONDS + .1
            return value
        row = self.rows[0]
        with patch.object(self.observations, "_recheck_current", side_effect=expire), self.assertRaises(ValueError):
            self.observations.source_for_room(self.runs(), row["active"]["runId"], row["snapshot"])
        key = worlds._key(worlds._run(row["active"]))
        self.assertFalse(self.observations._progress[key].confirmed)

    def test_process_exit_after_final_read_cannot_return_old_positive_row(self):
        original = self.observations._recheck_current
        dead = False
        first = self.rows[0]["active"]["process"]
        def finish(observation, budget):
            nonlocal dead
            value = original(observation, budget)
            dead = True
            return value
        row = self.rows[0]
        with patch.object(self.observations, "_recheck_current", side_effect=finish), \
             patch.object(leases, "_probe", side_effect=lambda identity: "dead" if dead and identity == first else "alive"), \
             self.assertRaises(ValueError):
            self.observations.source_for_room(self.runs(), row["active"]["runId"], row["snapshot"])

    def test_ambiguous_source_and_process_replacement_between_reads_are_rejected(self):
        runs = self.runs()
        with patch.object(self.sources, "active_runs", return_value=runs + [copy.deepcopy(runs[0])]), \
             self.assertRaises(ValueError):
            self.source()
        self.warm()
        changed = copy.deepcopy(runs)
        changed[0]["process"]["birth"] = "99999"
        with patch.object(self.sources, "active_runs", side_effect=[runs, changed]), self.assertRaises(ValueError):
            self.source()

    def test_request_cancellation_propagates_without_permanently_revoking_source(self):
        source = self.source()
        with patch.object(self.observations, "source_for_room", side_effect=lifecycle.OperationCancelled()), \
             self.assertRaises(lifecycle.OperationCancelled):
            source.check()
        source.check()


if __name__ == "__main__":
    unittest.main()
