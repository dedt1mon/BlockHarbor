"""One manifest/lease binds the selected mods and the mandatory owned adapter.

These unit tests use a tiny explicitly mocked loader/runtime pin. The separate
real-JVM acceptance checks the unpatched upstream binaries and both FML routes.
"""

import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from execution_java_fixture import mock_image, write_image
from test_execution_neoforge import LOADER_JSON, jar, write_fixture
from launcher import execution_java as java, execution_lifecycle as leases
from launcher import execution_mod_route as route, execution_neoforge as neo
from launcher import execution_revision as revisions, game, run_manifest, run_snapshots, sessions


class ExecutionModRevisionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.profile, self.run = "a" * 32, "b" * 32
        self.cache, self.instance = self.root / "cache", self.root / "instance"
        self.instance.mkdir()
        write_fixture(self.cache)
        self.spec = write_image(self.cache)
        self.enterContext(mock_image(self.spec))
        loader = self.cache / route.LOADER
        loader.parent.mkdir(parents=True, exist_ok=True)
        loader.write_bytes(jar(b"owned FML fixture, not executable Java"))
        self.enterContext(patch.object(route, "LOADER_SHA256", hashlib.sha256(loader.read_bytes()).hexdigest()))
        metadata = json.loads((self.cache / LOADER_JSON).read_text())
        metadata["libraries"].append({"name": "net.neoforged.fancymodloader:loader:4.0.45",
                                     "downloads": {"artifact": {"path": route.LOADER.removeprefix("libraries/")}}})
        (self.cache / LOADER_JSON).write_text(json.dumps(metadata), encoding="utf-8")
        self.snapshots = run_snapshots.RunSnapshots(self.root)
        self.prepared = SimpleNamespace(instance=self.instance, runtime_identity=lambda: dict(neo.RUNTIME))
        self.lease = self.begin(self.run)
        self.mod = self.instance / "mods" / "Example.jar"
        self.mod.parent.mkdir()
        self.mod.write_bytes(jar(b"first mod generation"))
        self.capture_calls = 0

    def begin(self, run):
        return leases.begin(self.root, profile_id=self.profile, run_id=run,
                            session="c" * 24, owner=sessions.process_identity(os.getpid()))

    def command(self, frozen):
        return game._execution_command(neo.RUNTIME["installedId"], self.cache, frozen, {
            "username": "PrivatePlayer", "uuid": "0" * 32, "token": "PrivateToken",
            "executablePath": str(self.cache / java.ROOT / java.EXECUTABLE),
            "gameDirectory": str(self.instance), "nativesDirectory": str(self.instance / "native-launch"),
            "jvmArguments": ["-Xmx256M"], "enableLoggingConfig": True})

    def capture(self):
        self.capture_calls += 1
        # The preceding library freeze must remain before the capture callback.
        self.assertTrue(list((self.lease.directory / "inputs/j").rglob("*.jar")))
        attempt = self.snapshots.capture(self.run, self.profile, 0, self.prepared)
        return attempt.require_mod_inputs(self.prepared)

    def prepare(self, *, command=None, capture=None, managed=True):
        return revisions.prepare(self.lease.directory, self.cache, command or self.command,
                                 runtime=dict(neo.RUNTIME), environment={}, managed_java=managed,
                                 mod_capture=capture or self.capture)

    def receipt(self):
        config = (self.lease.directory / "inputs" / route.CONFIG).read_bytes().split(b"\n")
        raw = route.RECEIPT_FORMAT.encode() + b"\n" + config[1] + b"\n" + config[2] + b"\n"
        (self.lease.directory / route.RECEIPT).write_bytes(raw)
        return raw

    def assert_rollback(self):
        self.assertEqual({p.name for p in self.lease.directory.iterdir()}, {"owner.json"})

    def test_single_manifest_includes_mods_adapter_and_config_without_private_paths(self):
        original = self.mod.read_bytes()
        revision = self.prepare()
        self.assertEqual(self.capture_calls, 1)
        self.assertTrue(revision.mod_inputs)
        self.assertTrue(revision.runtime_image)
        body = revision.manifest
        self.assertEqual(body["scope"], "independent-classpath-java-and-mods")
        self.assertEqual(body["coverage"]["mods"], "independent-neoforge-folder")
        self.assertFalse(body["coverage"]["complete"])
        self.assertFalse(body["shareable"])
        self.assertEqual(body["compatibility"], "unconfirmed")
        self.assertEqual(body["modInputs"]["directory"], "m")
        private = self.lease.directory / "inputs/m/Example.jar"
        self.assertEqual(private.read_bytes(), original)
        self.assertFalse(os.path.samestat(private.stat(), self.mod.stat()))
        self.assertTrue(revision.command[1].startswith("-javaagent:"))
        self.assertEqual(revision.command[revision.command.index("--gameDir") + 1], str(self.instance))
        for secret in (str(self.root), "PrivatePlayer", "PrivateToken"):
            self.assertNotIn(secret, json.dumps(body))
            self.assertNotIn(secret, repr(revision))
        self.assertFalse(route.confirmed(self.lease.directory))
        self.receipt()
        self.assertTrue(route.confirmed(self.lease.directory))
        revision.verify()

    def test_private_mods_survive_removed_sources_and_modified_cas(self):
        revision = self.prepare()
        original = (self.lease.directory / "inputs/m/Example.jar").read_bytes()
        shutil.rmtree(self.instance / "mods")
        shutil.rmtree(self.root / "run-snapshots")
        revision.verify()
        self.assertEqual((self.lease.directory / "inputs/m/Example.jar").read_bytes(), original)

    def test_empty_selection_keeps_exact_required_directory(self):
        self.mod.unlink()
        revision = self.prepare()
        private = self.lease.directory / "inputs/m"
        self.assertEqual(list(private.iterdir()), [])
        revision.verify()
        private.rmdir()
        with self.assertRaises(ValueError):
            revision.verify()

    def test_unlisted_empty_directory_does_not_widen_inventory(self):
        revision = self.prepare()
        (self.lease.directory / "inputs/extra").mkdir()
        with self.assertRaisesRegex(ValueError, "посторонние папки"):
            revision.verify()

    def test_changed_private_mod_or_config_is_fatal(self):
        revision = self.prepare()
        target = self.lease.directory / "inputs/m/Example.jar"
        before = target.stat()
        target.write_bytes(b"!" * before.st_size)
        os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
        with self.assertRaises(ValueError):
            revision.verify()

    def test_corrupt_selected_loader_is_not_downgraded_to_library_only(self):
        (self.cache / route.LOADER).write_bytes(jar(b"changed loader"))
        with self.assertRaisesRegex(ValueError, "загрузчик") as caught:
            self.prepare()
        self.assertNotIsInstance(caught.exception, revisions.UnsupportedExecutionRevision)
        self.assert_rollback()

    def test_capture_failure_after_selection_is_not_optional(self):
        with patch.object(run_manifest, "capture", side_effect=OSError("capture failure")):
            with self.assertRaises(ValueError):
                self.prepare()
        self.assert_rollback()

    def test_unsupported_archive_keeps_managed_java_without_agent(self):
        self.mod.rename(self.mod.with_suffix(".zip"))
        revision = self.prepare()
        self.assertTrue(revision.runtime_image)
        self.assertFalse(revision.mod_inputs)
        self.assertNotIn("modInputs", revision.manifest)
        self.assertFalse(any(arg.startswith("-javaagent:") for arg in revision.command))
        revision.verify()

    def test_external_java_does_not_require_mod_capability(self):
        def forbidden():
            self.fail("External Java must not opt in to M1g")
        revision = self.prepare(managed=False, capture=forbidden)
        self.assertFalse(revision.runtime_image)
        self.assertFalse(revision.mod_inputs)

    def test_duplicate_game_directory_cannot_opt_in(self):
        def command(frozen):
            return [*self.command(frozen), "--gameDir", str(self.instance)]
        revision = self.prepare(command=command)
        self.assertFalse(revision.mod_inputs)
        self.assertEqual(self.capture_calls, 0)

    def test_game_directory_must_match_capture_instance(self):
        def command(frozen):
            result = self.command(frozen)
            result[result.index("--gameDir") + 1] = str(self.root / "other-instance")
            return result
        with self.assertRaisesRegex(ValueError, "другой папке"):
            self.prepare(command=command)
        self.assert_rollback()

    def test_all_added_files_count_towards_the_revision_limit(self):
        with patch.object(revisions, "MAX_FILES", 29):
            with self.assertRaisesRegex(ValueError, "много файлов"):
                self.prepare()
        self.assert_rollback()

    def test_final_check_detects_source_change_after_full_revision_check(self):
        revision = self.prepare()
        revision.recheck_mod_sources()
        self.mod.write_bytes(jar(b"next generation"))
        with self.assertRaises(ValueError):
            revision.check_mod_sources_unchanged()

    def test_native_scope_requires_run_bound_agent_receipt(self):
        revision = self.prepare()
        identity = {"pid": 4294000000, "birth": "123456789"}
        process = SimpleNamespace(pid=identity["pid"], identity=identity, poll=lambda: None)
        self.lease.arm_suspended(revision, runtime_image=True, mod_inputs=True)
        self.assertEqual(leases._read(self.lease.directory)["handoff"], leases.MODS_RUNTIME_SUSPENDED_HANDOFF)
        with patch.object(leases, "process_identity", side_effect=lambda pid: identity if pid == identity["pid"] else None):
            self.lease.bind_suspended(process)
            self.lease.attach(process)
            self.assertEqual(leases.active_runs(self.root)[0]["execution"]["scope"], "classpath-java")
            raw = self.receipt()
            self.assertEqual(leases.active_runs(self.root)[0]["execution"]["scope"], "classpath-java-mods")
            (self.lease.directory / route.RECEIPT).write_bytes(raw + b"extra")
            self.assertEqual(leases.active_runs(self.root)[0]["execution"]["scope"], "classpath-java")
            self.assertEqual(leases.prune(self.root), 0)
        with patch.object(leases, "process_identity", return_value=None):
            self.assertEqual(leases.prune(self.root), 1)

    def test_mod_runtime_pending_retains_all_inputs_without_owner_death_inference(self):
        revision = self.prepare()
        self.lease.arm_suspended(revision, runtime_image=True, mod_inputs=True)
        with patch.object(leases, "process_identity") as probe:
            self.assertEqual(leases.prune(self.root), 0)
            probe.assert_not_called()
        self.assertTrue((self.lease.directory / "inputs/m/Example.jar").exists())

    def test_receipt_from_another_run_cannot_confirm_this_run(self):
        self.prepare()
        first = self.lease
        raw = self.receipt()
        self.run = secrets.token_hex(16)
        self.lease = self.begin(self.run)
        self.prepare()
        (self.lease.directory / route.RECEIPT).write_bytes(raw)
        self.assertFalse(route.confirmed(self.lease.directory))
        self.assertTrue(route.confirmed(first.directory))


if __name__ == "__main__":
    unittest.main()
