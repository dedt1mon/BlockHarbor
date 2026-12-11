"""Independent adversarial checks for current-world SERVER observations.

These are real filesystem/protocol checks using owned non-executable fixtures.
They do not stand in for NeoForge's actual consumer or a live Minecraft world.
"""

import copy
import json
from unittest.mock import patch

from launcher import execution_lifecycle as leases
from launcher import execution_world_route as route
from launcher import run_world_observation as worlds
import test_execution_world_route as fixture


UNAVAILABLE = {"status": "unavailable", "generation": None, "digest": None}
RAW_DIGEST = "a" * 64
OTHER_DIGEST = "b" * 64
WORLD = "d" * 32
OTHER_WORLD = "e" * 32
_DEFAULT = object()


def observed(generation=7, digest=RAW_DIGEST):
    return {"status": "observed", "generation": generation, "digest": digest}


class ServerConfigurationObservationTests(fixture.WorldFixture):
    def setUp(self):
        super().setUp()
        self.revision = self.prepare()
        self.bind(self.revision)
        self.service = worlds.WorldObservations(self.root)

    def state(self, runs=None):
        return self.service.state([self.active] if runs is None else runs)

    def publish(self, sequence, config, *, state="open", world=WORLD,
                resources=None):
        if resources is None:
            resources = {"status": "applied", "generation": 3}
        if state != "open":
            world = None
            resources = {"status": "unavailable", "generation": None}
        self.report(self.revision, sequence=sequence, state=state, world=world,
                    serverConfig=copy.deepcopy(config), appliedResources=resources)
        return self.state()["items"][0]

    def live(self, config=_DEFAULT, *, world=WORLD, resources=None):
        config = observed() if config is _DEFAULT else config
        first = self.publish(1, config, world=world, resources=resources)
        self.assertEqual(first["state"], "unavailable")
        self.assertEqual(first["serverConfig"], UNAVAILABLE)
        self.now += .2
        item = self.publish(2, config, world=world, resources=resources)
        self.assertEqual(item["state"], "open")
        return item

    def assertObserved(self, item, generation=7):
        value = item["serverConfig"]
        self.assertEqual(set(value), {"status", "generation", "digest"})
        self.assertEqual(value["status"], "observed")
        self.assertEqual(value["generation"], generation)
        self.assertIs(type(value["generation"]), int)
        self.assertRegex(value["digest"], r"\A[a-f0-9]{64}\Z")
        return value["digest"]

    def assertConfigUnavailable(self, item, *, state="open", resources="applied"):
        self.assertEqual(item["state"], state)
        self.assertEqual(item["serverConfig"], UNAVAILABLE)
        self.assertEqual(item["appliedResources"]["status"], resources)

    def test_server_proof_needs_fresh_tick_and_exposes_only_derived_digest(self):
        item = self.live()
        self.assertEqual(self.state()["format"], "BlockHarborWorldObservations/4")
        digest = self.assertObserved(item)
        self.assertNotEqual(digest, RAW_DIGEST)
        self.assertEqual(self.assertObserved(self.publish(3, observed())), digest)
        for secret in (str(self.root), "permissionHandler", "neoforge-server.toml",
                       "removeErroringEntities", "nonce", "birth"):
            self.assertNotIn(secret, json.dumps(item))
        self.assertFalse(self.revision.manifest["coverage"]["complete"])
        self.assertFalse(self.revision.manifest["shareable"])
        self.assertEqual(self.revision.manifest["compatibility"], "unconfirmed")

    def test_resource_reload_and_server_configuration_have_independent_generations(self):
        original = self.assertObserved(self.live())
        for sequence, status, generation in ((3, "pending", 4), (4, "failed", 4),
                                              (5, "pending", 5), (6, "applied", 5)):
            with self.subTest(status=status, generation=generation):
                item = self.publish(sequence, observed(), resources={"status": status, "generation": generation})
                self.assertEqual(self.assertObserved(item), original)
                self.assertEqual(item["appliedResources"]["status"], status)
                self.assertEqual(item["appliedResources"]["generation"], generation)
        item = self.publish(7, observed(8), resources={"status": "applied", "generation": 5})
        self.assertNotEqual(self.assertObserved(item, 8), original)
        self.assertEqual(item["appliedResources"]["generation"], 5)

    def test_configuration_can_be_confirmed_while_resources_are_unavailable(self):
        item = self.live(resources={"status": "unavailable", "generation": None})
        self.assertObserved(item)
        self.assertEqual(item["appliedResources"]["status"], "unavailable")

    def test_invalid_optional_config_preserves_world_and_applied_resources(self):
        invalid = [None, [], {}, True, "observed",
                   {"status": "observed", "generation": 7},
                   {"status": "applied", "generation": 7, "digest": RAW_DIGEST},
                   {"status": "observed", "generation": 7, "digest": RAW_DIGEST,
                    "path": "C:/PrivateSavedWorld/serverconfig/secret.toml"},
                   {"status": "unavailable", "generation": 7, "digest": None},
                   {"status": "unavailable", "generation": None, "digest": RAW_DIGEST},
                   *(observed(value) for value in (None, True, 0, -1, 1.0, "7", worlds.MAX_SEQUENCE + 1)),
                   *(observed(digest=value) for value in (None, True, [], "", "a" * 63, "A" * 64, "x" * 64))]
        for value in invalid:
            with self.subTest(config=value):
                self.service = worlds.WorldObservations(self.root)
                item = self.live(config=value)
                self.assertConfigUnavailable(item)
                self.assertNotIn("PrivateSavedWorld", json.dumps(item))
                self.assertObserved(self.publish(3, observed(8)), 8)

    def test_safe_maximum_configuration_generation_is_accepted(self):
        self.assertObserved(self.live(observed(worlds.MAX_SEQUENCE)), worlds.MAX_SEQUENCE)

    def test_same_generation_digest_change_cannot_reuse_old_proof(self):
        self.live()
        self.assertConfigUnavailable(self.publish(3, observed(digest=OTHER_DIGEST)))
        self.assertConfigUnavailable(self.publish(4, observed()))
        self.assertObserved(self.publish(5, observed(8, OTHER_DIGEST)), 8)

    def test_same_sequence_config_mutation_invalidates_only_that_configuration_generation(self):
        self.live()
        self.assertConfigUnavailable(self.publish(2, observed(digest=OTHER_DIGEST)))
        self.assertConfigUnavailable(self.publish(3, observed()))
        self.assertObserved(self.publish(4, observed(8)), 8)

    def test_regressed_configuration_generation_stays_unavailable_until_newer_acceptance(self):
        self.live()
        self.assertConfigUnavailable(self.publish(3, observed(6)))
        self.assertConfigUnavailable(self.publish(4, observed(7)))
        self.assertObserved(self.publish(5, observed(8)), 8)

    def test_explicit_downgrade_and_malformed_config_cannot_replay_same_generation(self):
        for downgrade in (UNAVAILABLE, {"status": "observed", "generation": 7, "digest": "broken"}):
            with self.subTest(downgrade=downgrade):
                self.service = worlds.WorldObservations(self.root)
                self.live()
                self.assertConfigUnavailable(self.publish(3, downgrade))
                self.assertConfigUnavailable(self.publish(4, observed()))
                self.assertObserved(self.publish(5, observed(8)), 8)

    def test_unreadable_report_requires_new_baseline_and_advance_to_recover(self):
        original = self.assertObserved(self.live())
        (self.revision.directory / route.REPORT).write_bytes(b"not a report")
        item = self.state()["items"][0]
        self.assertConfigUnavailable(item, state="unavailable", resources="unavailable")
        first = self.publish(3, observed())
        self.assertConfigUnavailable(first, state="unavailable", resources="unavailable")
        self.now += .1
        self.assertEqual(self.assertObserved(self.publish(4, observed())), original)

    def test_unreadable_report_does_not_forget_explicit_config_downgrade(self):
        self.live()
        self.assertConfigUnavailable(self.publish(3, UNAVAILABLE))
        (self.revision.directory / route.REPORT).write_bytes(b"not a report")
        self.state()
        self.publish(4, observed())
        self.assertConfigUnavailable(self.publish(5, observed()))
        self.assertConfigUnavailable(self.publish(6, observed(8)))
        self.assertObserved(self.publish(7, observed(8)), 8)

    def test_long_polling_gap_needs_two_fresh_reports_and_never_uses_old_success(self):
        original = self.assertObserved(self.live())
        self.now += worlds.TTL_SECONDS + .1
        self.assertConfigUnavailable(self.publish(3, observed()), state="unavailable", resources="unavailable")
        self.now += .1
        self.assertEqual(self.assertObserved(self.publish(4, observed())), original)

    def test_coordinator_ambiguity_cannot_erase_server_replay_history(self):
        self.live()
        self.assertConfigUnavailable(self.publish(3, UNAVAILABLE))
        self.assertEqual(self.state([self.active, copy.deepcopy(self.active)])["items"], [])
        self.publish(4, observed())
        self.assertConfigUnavailable(self.publish(5, observed()))
        self.assertConfigUnavailable(self.publish(6, observed(8)))
        self.assertObserved(self.publish(7, observed(8)), 8)

    def test_oversized_coordinator_input_cannot_erase_server_replay_history(self):
        self.live()
        self.assertConfigUnavailable(self.publish(3, UNAVAILABLE))
        self.assertEqual(self.state([self.active] * (worlds.MAX_RUNS + 1))["items"], [])
        self.publish(4, observed())
        self.assertConfigUnavailable(self.publish(5, observed()))
        self.assertConfigUnavailable(self.publish(6, observed(8)))
        self.assertObserved(self.publish(7, observed(8)), 8)

    def test_missing_v4_server_field_is_not_a_valid_complete_protocol_envelope(self):
        self.live()
        path = self.revision.directory / route.REPORT
        raw = json.loads(path.read_bytes())
        raw.pop("serverConfig")
        raw["sequence"] = 3
        leases.atomic_json(path, raw)
        self.assertConfigUnavailable(self.state()["items"][0],
                                     state="unavailable", resources="unavailable")
        self.assertConfigUnavailable(self.publish(4, observed()),
                                     state="unavailable", resources="unavailable")
        self.assertObserved(self.publish(5, observed()))

    def test_cold_missing_optional_fml_input_does_not_destroy_world_resource_proof(self):
        info = self.revision.manifest["worldObservation"]
        path = self.revision.directory / "inputs" / info["fmlLoader"]
        path.unlink()
        self.assertConfigUnavailable(self.live())

    def test_changed_optional_fml_is_not_rebaselined_even_if_bytes_are_restored(self):
        self.live()
        info = self.revision.manifest["worldObservation"]
        path = self.revision.directory / "inputs" / info["fmlLoader"]
        original = path.read_bytes()
        path.write_bytes(original + b" changed")
        self.assertConfigUnavailable(self.publish(3, observed()))
        path.write_bytes(original)
        for sequence in (4, 5, 6):
            self.assertConfigUnavailable(self.publish(sequence, observed(8)))

    def test_transient_optional_fml_read_failure_needs_its_own_fresh_progress(self):
        original_digest = self.assertObserved(self.live())
        info = self.revision.manifest["worldObservation"]
        path = self.revision.directory / "inputs" / info["fmlLoader"]
        fingerprint = worlds._fingerprint

        def temporarily_unreadable(candidate):
            if candidate == path:
                raise PermissionError("controlled transient optional authority failure")
            return fingerprint(candidate)

        with patch.object(worlds, "_fingerprint", side_effect=temporarily_unreadable):
            self.assertConfigUnavailable(self.state()["items"][0])
        # A readable file with unchanged identity is only a fresh baseline.
        self.assertConfigUnavailable(self.state()["items"][0])
        self.assertEqual(self.assertObserved(self.publish(3, observed())), original_digest)

    def test_restart_requires_progress_and_does_not_publish_stale_config_file(self):
        original = self.assertObserved(self.live())
        self.service = worlds.WorldObservations(self.root)
        item = self.state()["items"][0]
        self.assertConfigUnavailable(item, state="unavailable", resources="unavailable")
        self.assertConfigUnavailable(self.state()["items"][0], state="unavailable", resources="unavailable")
        self.assertEqual(self.assertObserved(self.publish(3, observed())), original)

    def test_non_open_worlds_never_publish_configuration_even_when_report_claims_it(self):
        for state in ("menu", "closed", "unavailable"):
            with self.subTest(state=state):
                self.service = worlds.WorldObservations(self.root)
                self.live()
                self.assertConfigUnavailable(self.publish(3, observed(), state=state),
                                             state=state, resources="unavailable")

    def test_closed_session_cannot_resurrect_its_previous_configuration_generation(self):
        self.live()
        self.publish(3, UNAVAILABLE, state="closed")
        self.assertConfigUnavailable(self.publish(4, observed()))
        self.assertObserved(self.publish(5, observed(8)), 8)

    def test_new_world_has_independent_generation_and_bound_public_digest(self):
        original = self.assertObserved(self.live())
        self.publish(3, UNAVAILABLE, state="closed")
        item = self.publish(4, observed(), world=OTHER_WORLD)
        self.assertEqual(item["worldSessionId"], OTHER_WORLD)
        self.assertNotEqual(self.assertObserved(item), original)

    def test_second_run_cannot_inherit_or_share_the_first_runs_configuration_digest(self):
        first = self.assertObserved(self.live())
        old_active = self.active
        self.next_run()
        self.revision = self.prepare()
        self.bind(self.revision, pid=23456, birth="65432")
        self.report(self.revision, sequence=1, state="open", world=WORLD,
                    serverConfig=observed(), appliedResources={"status": "applied", "generation": 3})
        rows = self.state([old_active, self.active])["items"]
        by_run = {row["runId"]: row for row in rows}
        self.assertEqual(self.assertObserved(by_run[old_active["runId"]]), first)
        self.assertEqual(by_run[self.active["runId"]]["serverConfig"], UNAVAILABLE)
        self.now += .1
        self.report(self.revision, sequence=2, state="open", world=WORLD,
                    serverConfig=observed(), appliedResources={"status": "applied", "generation": 3})
        by_run = {row["runId"]: row for row in self.state([old_active, self.active])["items"]}
        self.assertNotEqual(self.assertObserved(by_run[self.active["runId"]]), first)
        self.assertEqual(self.assertObserved(by_run[old_active["runId"]]), first)

    def test_legacy_observers_do_not_inherit_v4_configuration_authority(self):
        for policy in (route.LEGACY_POLICY, route.RESOURCE_POLICY, route.PROVENANCE_POLICY):
            with self.subTest(policy=policy):
                self.next_run()
                with patch.object(route, "POLICY", policy):
                    self.revision = self.prepare()
                self.bind(self.revision)
                self.service = worlds.WorldObservations(self.root)
                self.report(self.revision, sequence=1, state="open", world=WORLD)
                self.state()
                self.report(self.revision, sequence=2, state="open", world=WORLD)
                item = self.state()["items"][0]
                self.assertEqual(item["state"], "open")
                self.assertEqual(item["serverConfig"], UNAVAILABLE)
                raw = json.loads((self.revision.directory / route.REPORT).read_bytes())
                self.assertNotIn("serverConfig", raw)
                raw["serverConfig"] = observed()
                raw["sequence"] = 3
                leases.atomic_json(self.revision.directory / route.REPORT, raw)
                self.assertConfigUnavailable(self.state()["items"][0],
                                             state="unavailable", resources="unavailable")
