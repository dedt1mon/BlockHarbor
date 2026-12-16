"""Product/API wiring only; these tests do not execute Minecraft or a JVM."""

import os
import hashlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

import main
from launcher import game, product, run_composition, run_effective_resources
import test_execution_world_route as world_fixture


BUILD_ID = "1234567890abcdef1234567890abcdef12345678"


class WorldObservationApiTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {
            "LOCALAPPDATA": str(self.root), "XDG_DATA_HOME": str(self.root),
        }))
        for target in ("socket.create_connection", "socket.getaddrinfo",
                       "socket.socket.connect", "socket.socket.connect_ex"):
            self.enterContext(patch(target, side_effect=AssertionError("No network in observation API fixtures")))

    def app(self, channel):
        self.enterContext(patch.object(product, "DEVELOPMENT_FRIENDS_ENABLED", True))
        self.enterContext(patch.object(product, "_identity", product.make_identity(channel, BUILD_ID if channel == "development" else "")))
        app = main.App(self.root / channel)
        self.addCleanup(lambda: app.close(timeout=3))
        return app

    def test_development_full_state_and_poll_expose_the_same_bounded_envelope(self):
        app = self.app("development")
        envelope = {"format": "BlockHarborWorldObservations/5", "items": [{
            "runId": "a" * 32, "profileId": "b" * 32, "slot": 1,
            "snapshotId": "c" * 64, "state": "open", "worldSessionId": "d" * 32,
            "composition": run_composition.unavailable(),
            "serverConfig": {"status": "observed", "generation": 1, "digest": "f" * 64},
            "appliedResources": {"status": "applied", "generation": 2,
                                 "effectiveResources": run_effective_resources.unavailable(),
                                 "selectedInputs": {"status": "observed", "verifiedCount": 1,
                                                    "unverifiedPackCount": 2, "digest": "e" * 64}},
        }]}
        before_profiles, before_active = app.store.all(), app.store.get("active")

        def observed(runs):
            # A bounded metadata read must not run while either UI/job lock is
            # held. Future slow filesystem reads must not hold those locks.
            for lock in (app.jobs_lock, app.process_lock):
                self.assertTrue(lock.acquire(blocking=False))
                lock.release()
            self.assertEqual(runs, [])
            return envelope

        with patch.object(app.world_observations, "state", side_effect=observed) as observe:
            poll = app.ui_job_snapshot(include_activity=False)
            full = app.state()
        self.assertEqual(observe.call_count, 2)
        self.assertEqual(poll["worldObservations"], envelope)
        self.assertEqual(full["worldObservations"], envelope)
        self.assertEqual(full["runSnapshots"]["worldObservation"], "neoforge-local-world-v5")
        self.assertFalse(full["runSnapshots"]["shareable"])
        self.assertEqual(full["runSnapshots"]["compatibility"], "unconfirmed")
        self.assertEqual(app.store.all(), before_profiles)
        self.assertEqual(app.store.get("active"), before_active)
        self.assertEqual(app.coordinator.active_runs(), [])

    def test_empty_poll_clears_a_previous_observation_instead_of_reusing_it(self):
        app = self.app("development")
        first = {"format": "BlockHarborWorldObservations/5", "items": [{
            "runId": "a" * 32, "profileId": "b" * 32, "slot": 0,
            "snapshotId": "c" * 64, "state": "closed", "worldSessionId": None,
            "composition": run_composition.unavailable(),
            "serverConfig": {"status": "unavailable", "generation": None, "digest": None},
            "appliedResources": {"status": "unavailable", "generation": None,
                                 "selectedInputs": world_fixture.unavailable_inputs(),
                                 "effectiveResources": run_effective_resources.unavailable()},
        }]}
        empty = {"format": "BlockHarborWorldObservations/5", "items": []}
        with patch.object(app.world_observations, "state", side_effect=[first, empty]):
            self.assertEqual(app.ui_job_snapshot(include_activity=False)["worldObservations"], first)
            self.assertEqual(app.ui_job_snapshot(include_activity=False)["worldObservations"], empty)

    def test_stable_does_not_construct_or_publish_the_observer(self):
        with patch.object(main, "WorldObservations", side_effect=AssertionError("Stable observer")):
            app = self.app("stable")
        self.assertIsNone(app.world_observations)
        self.assertNotIn("worldObservations", app.ui_job_snapshot(include_activity=False))
        full = app.state()
        self.assertNotIn("worldObservations", full)
        self.assertNotIn("runSnapshots", full)


class WorldObservationLaunchWiringTests(unittest.TestCase):
    def test_local_and_authenticated_launch_forward_the_explicit_choice(self):
        prepared, capture, factory, process = object(), Mock(), Mock(), object()
        common = {"prepared": prepared, "capture": capture,
                  "execution_factory": factory, "observe_world": True}
        account = {"name": "WorldFixture", "id": "a" * 32, "access_token": "owned-opaque-token"}
        with patch.object(game, "_start_java", return_value=process) as start:
            self.assertIs(game.launch_local(Path("cache"), Path("instance"), "WorldFixture", **common), process)
            self.assertIs(game.launch(Path("cache"), Path("instance"), account, **common), process)
            self.assertIs(game.launch(Path("cache"), Path("instance"), account,
                                      nickname="LocalFixture", **common), process)
        self.assertEqual(start.call_count, 3)
        for call in start.call_args_list:
            self.assertIs(call.kwargs["prepared"], prepared)
            self.assertIs(call.kwargs["capture"], capture)
            self.assertIs(call.kwargs["execution_factory"], factory)
            self.assertIs(call.kwargs["observe_world"], True)
        self.assertEqual(start.call_args_list[-1].args[2], "LocalFixture")

    def test_observation_requires_prepared_launch_before_any_source_read_or_spawn(self):
        with patch.object(game, "_record") as record, patch.object(game.subprocess, "Popen") as spawn:
            with self.assertRaisesRegex(ValueError, "завершённой подготовки"):
                game.launch_local(Path("cache"), Path("instance"), "WorldFixture", observe_world=True)
        record.assert_not_called()
        spawn.assert_not_called()

    def test_non_boolean_observation_choice_is_rejected_before_any_source_read(self):
        for value in (None, 1, "true", {}, []):
            with self.subTest(value=value), patch.object(game, "_record") as record:
                with self.assertRaisesRegex(ValueError, "наблюдения"):
                    game.launch_local(Path("cache"), Path("instance"), "WorldFixture", observe_world=value)
                record.assert_not_called()


class WorldObservationCompanionRevisionTests(world_fixture.WorldFixture):
    """Real revision/capture integration; fixture JAR contents are not executable."""

    def test_all_three_owned_agents_share_one_revision_and_snapshot(self):
        from launcher import execution_config_route as configs, execution_configs
        from launcher import execution_mod_route as mods, execution_world_route as worlds
        from test_execution_configs import SEED

        instance = self.root / "instances" / self.profile
        instance.parent.mkdir()
        self.instance.rename(instance)
        self.instance = self.prepared.instance = instance
        self.mod = instance / "mods/Example.jar"
        source = instance / execution_configs.CONFIG_PATH
        source.parent.mkdir()
        source.write_bytes(SEED)
        producer = self.cache / worlds.PRODUCER
        with zipfile.ZipFile(producer) as archive:
            classes = {name: archive.read(name) for name in archive.namelist()}
        config_classes = {name: b"non-executable configuration fixture:" + name.encode("ascii")
                          for name in configs.CLASSES}
        classes.update(config_classes)
        raw = io.BytesIO()
        with zipfile.ZipFile(raw, "w") as archive:
            for name, data in classes.items():
                archive.writestr(name, data)
        producer.write_bytes(raw.getvalue())
        self.enterContext(patch.object(worlds, "PRODUCER_SHA256", hashlib.sha256(raw.getvalue()).hexdigest()))
        self.enterContext(patch.object(worlds, "PRODUCER_SIZE", len(raw.getvalue())))
        self.enterContext(patch.object(configs, "CLASSES", {
            name: hashlib.sha256(data).hexdigest() for name, data in config_classes.items()}))
        self.enterContext(patch.object(configs, "_owned_agent", return_value=(
            b"non-executable configuration agent fixture", "bundled/execution/blockharbor-config-route.jar")))

        revision = self.prepare()
        self.assertTrue(revision.mod_inputs)
        self.assertTrue(revision.config_inputs)
        self.assertEqual(self.capture_calls, 1)
        rows = {row["path"]: row for row in revision.manifest["files"]}
        arguments = [arg for arg in revision.command if arg.startswith("-javaagent:")]
        self.assertEqual(len(arguments), 3)
        for argument, route in zip(arguments, (worlds, configs, mods)):
            self.assertTrue(argument.startswith("-javaagent:" + str(revision.directory / "inputs" / route.AGENT) + "="))
            self.assertIn(route.AGENT, rows)
            self.assertIn(route.CONFIG, rows)
        snapshot = revision.manifest["modInputs"]["snapshotId"]
        self.assertEqual(revision.manifest["configurationInputs"]["snapshotId"], snapshot)
        self.assertEqual(revision.manifest["worldObservation"]["snapshotId"], snapshot)
        self.assertFalse(revision.manifest["coverage"]["complete"])
        self.assertFalse(revision.manifest["shareable"])
        self.assertEqual(source.read_bytes(), SEED)
        revision.verify()


if __name__ == "__main__":
    unittest.main()
