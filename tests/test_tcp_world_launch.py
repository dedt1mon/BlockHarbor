"""Controlled byte copies prove lifecycle/provenance boundaries, never GameMain."""
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from launcher import execution_lifecycle, execution_revision, sessions, tcp_world_launch as launch


def jar(label):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr(zipfile.ZipInfo("fixture.txt", (1980, 1, 1, 0, 0, 0)), label)
    return out.getvalue()


class TcpWorldLaunchTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cache = self.root / "shared-cache"; self.cache.mkdir()
        self.store = self.root / "store"; self.store.mkdir()
        self.lease = execution_lifecycle.begin(self.store, profile_id="a" * 32, run_id="b" * 32,
                                               session="c" * 24, owner=sessions.process_identity(os.getpid()), slot=0)
        self.client = jar(b"controlled client")
        self.library = jar(b"controlled library")
        self.library_source = "libraries/example/fixture/1/fixture-1.jar"
        self.put(launch.CLIENT, self.client); self.put(self.library_source, self.library)
        self.metadata = {"id": "1.21.1", "type": "release", "mainClass": launch.MAIN, "arguments": {},
                         "libraries": [{"downloads": {"artifact": {"path": self.library_source.removeprefix("libraries/"),
                                                                    "sha1": hashlib.sha1(self.library).hexdigest(), "size": len(self.library)}}}],
                         "javaVersion": {"majorVersion": 21}, "downloads": {"client": {"size": len(self.client), "sha1": hashlib.sha1(self.client).hexdigest()}},
                         "logging": {"client": {"file": {"id": "fixture.xml", "size": 3, "sha1": hashlib.sha1(b"log").hexdigest()}}},
                         "assets": "17", "assetIndex": {"id": "17"}}
        self.put(launch.METADATA, json.dumps(self.metadata).encode())
        projection = {key: self.metadata[key] for key in launch.METADATA_FIELDS}
        self.enterContext(patch.object(launch, "METADATA_PROJECTION_SHA256", hashlib.sha256(execution_revision._canonical(projection)).hexdigest()))
        self.enterContext(patch.object(launch, "CLIENT_SIZE", len(self.client)))
        self.enterContext(patch.object(launch, "CLIENT_SHA256", hashlib.sha256(self.client).hexdigest()))
        self.enterContext(patch.object(launch, "CLASS_HASHES", {}))
        self.enterContext(patch.object(launch, "_agent", return_value=b"controlled owned agent"))

    def put(self, relative, raw):
        path = self.cache / relative; path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(raw)
        return path

    def command(self, frozen):
        return [str(self.cache / "runtime/java"), "-Xmx1024M", "-cp",
                os.pathsep.join(str(frozen / item) for item in (self.library_source, launch.CLIENT)),
                launch.MAIN, "--gameDir", str(self.root / "instance"), "--assetsDir", str(frozen / "assets"),
                "--username", "PrivatePlayer", "--accessToken", "PrivateToken"]

    def prepare(self, builder=None, **kwargs):
        return launch.prepare(self.lease.directory, self.cache, builder or self.command,
                              runtime=kwargs.pop("runtime", launch.RUNTIME), environment=kwargs.pop("environment", {}), **kwargs)

    def rolled_back(self):
        self.assertEqual({path.name for path in self.lease.directory.iterdir()}, {"owner.json"})

    def test_second_slot_shared_saves_preserve_vanilla_bridge_binding(self):
        from launcher import game_runs
        source = self.store / "instances" / ("a" * 32)
        private = source / "saves" / "Private World" / "level.dat"
        private.parent.mkdir(parents=True)
        private.write_bytes(b"private test world")
        folder = game_runs.prepare(self.store, "a" * 32, source, 1, share_worlds=True)
        self.lease = execution_lifecycle.begin(self.store, profile_id="a" * 32, run_id="d" * 32,
                                               session="c" * 24, owner=sessions.process_identity(os.getpid()), slot=1)

        def command(frozen):
            value = self.command(frozen)
            value[value.index("--gameDir") + 1] = str(folder)
            return value

        revision = self.prepare(command)
        revision.verify()
        self.assertEqual(revision.tcp_world_plan.info["slot"], 1)
        self.assertEqual(revision.tcp_world_plan.info["runId"], "d" * 32)
        self.assertTrue((folder / "saves/Private World/level.dat").samefile(private))
        self.assertNotIn("Private World", revision._raw.decode())

    def test_retains_classpath_and_adapter_with_normal_identity_untouched(self):
        revision = self.prepare()
        self.assertIsInstance(revision, execution_revision.PreparedRevision)
        self.assertFalse(revision.runtime_image); self.assertFalse(revision.mod_inputs); self.assertFalse(revision.config_inputs)
        self.assertIsNone(revision.join_inputs); self.assertIsNone(revision.appearance_inputs)
        self.assertIn("-XX:+DisableAttachMechanism", revision.command)
        self.assertEqual(revision.command[revision.command.index("--accessToken") + 1], "PrivateToken")
        self.assertEqual(revision.command[revision.command.index("--username") + 1], "PrivatePlayer")
        self.assertEqual(revision.command[revision.command.index("--gameDir") + 1], str(self.root / "instance"))
        self.assertEqual(revision.command[revision.command.index("--assetsDir") + 1], str(self.cache / "assets"))
        self.assertNotIn("PrivateToken", revision._raw.decode()); self.assertNotIn("PrivatePlayer", revision._raw.decode())
        self.assertFalse(revision.manifest["coverage"]["complete"])
        self.assertEqual(revision.tcp_world_plan.info["runId"], "b" * 32)
        cp = revision.command[revision.command.index("-cp") + 1].split(os.pathsep)
        for path in cp:
            self.assertTrue(Path(path).is_relative_to(self.lease.directory / "inputs"))
        self.put(self.library_source, jar(b"changed source")); self.put(launch.CLIENT, jar(b"changed source"))
        revision.verify()
        self.lease.arm(revision)
        self.assertEqual(execution_lifecycle._read(self.lease.directory)["revision"]["revisionId"], revision.revision_id)

    def test_changed_retained_bytes_or_added_file_are_refused(self):
        revision = self.prepare(); path = self.lease.directory / "inputs/c/0000.jar"
        path.write_bytes(jar(b"changed retained input"))
        with self.assertRaises(ValueError):
            revision.verify()

    def test_wrong_official_byte_size_or_hash_rolls_back(self):
        self.put(self.library_source, jar(b"unexpected library"))
        with self.assertRaises(execution_revision.UnsupportedExecutionRevision):
            self.prepare()
        self.rolled_back()

    def test_extra_agent_environment_never_reaches_observed_launch(self):
        for key in ("JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS", "CLASSPATH"):
            with self.subTest(key=key), self.assertRaises(execution_revision.UnsupportedExecutionRevision):
                self.prepare(environment={key: "unreviewed input"})
            self.rolled_back()

    def test_extra_agent_command_rolls_back_only_observer_files(self):
        def command(frozen):
            value = self.command(frozen); value.insert(1, "-javaagent:other.jar"); return value
        with self.assertRaises(execution_revision.UnsupportedExecutionRevision):
            self.prepare(command)
        self.rolled_back()

    def test_wrong_version_or_loader_does_not_get_adjacent_recipe(self):
        for delta in ({"minecraft": "1.21"}, {"loader": "fabric"}, {"loaderVersion": "0"}, {"installedId": "custom"}):
            with self.subTest(delta=delta), self.assertRaises(execution_revision.UnsupportedExecutionRevision):
                self.prepare(runtime={**launch.RUNTIME, **delta})
            self.rolled_back()

    def test_builder_cannot_change_frozen_metadata(self):
        def command(frozen):
            (frozen / launch.METADATA).write_bytes(b"changed metadata")
            return self.command(frozen)
        with self.assertRaises(execution_revision.UnsupportedExecutionRevision):
            self.prepare(command)
        self.rolled_back()

    def test_ordinary_asset_index_updates_do_not_rewrite_execution_recipe(self):
        self.metadata["assetIndex"].update(sha1="f" * 40, size=450000)
        self.put(launch.METADATA, json.dumps(self.metadata, indent=2).encode())
        revision = self.prepare()
        revision.verify()

    def test_logging_configuration_is_retained_with_normal_log4j_argument(self):
        self.put("assets/log_configs/fixture.xml", b"log")
        def command(frozen):
            value = self.command(frozen)
            value.insert(1, "-Dlog4j.configurationFile=" + str(frozen / "assets/log_configs/fixture.xml"))
            return value
        revision = self.prepare(command)
        self.assertEqual(revision.manifest["logging"], "log.xml")
        self.assertIn("-Dlog4j.configurationFile=" + str(revision.directory / "inputs/log.xml"), revision.command)
        self.assertEqual((revision.directory / "inputs/log.xml").read_bytes(), b"log")
        revision.verify()

    def test_changed_execution_metadata_or_inheritance_is_refused(self):
        self.metadata["inheritsFrom"] = "1.21"
        self.put(launch.METADATA, json.dumps(self.metadata).encode())
        with self.assertRaises(execution_revision.UnsupportedExecutionRevision):
            self.prepare()
        self.rolled_back()

    def test_unpublished_classpath_file_cannot_supply_game_code(self):
        extra = "libraries/example/unpublished.jar"; self.put(extra, jar(b"unpublished"))
        def command(frozen):
            value = self.command(frozen)
            value[value.index("-cp") + 1] += os.pathsep + str(frozen / extra)
            return value
        with self.assertRaises(execution_revision.UnsupportedExecutionRevision):
            self.prepare(command)
        self.rolled_back()

    def test_duplicate_classpath_is_refused(self):
        def command(frozen):
            value = self.command(frozen)
            value[value.index("-cp") + 1] += os.pathsep + str(frozen / launch.CLIENT)
            return value
        with self.assertRaises(execution_revision.UnsupportedExecutionRevision):
            self.prepare(command)
        self.rolled_back()

    def test_only_exact_reviewed_official_index_bytes_get_the_exception(self):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as archive:
            archive.writestr("META-INF/INDEX.LIST", "JarIndex-Version: 1.0\n\nfixture.jar\nfixture\n")
            archive.writestr("fixture.txt", "owned indexed library")
        raw = out.getvalue(); self.put(self.library_source, raw)
        official = self.metadata["libraries"][0]["downloads"]["artifact"]
        official.update(size=len(raw), sha1=hashlib.sha1(raw).hexdigest())
        self.put(launch.METADATA, json.dumps(self.metadata).encode())
        projection = {key: self.metadata[key] for key in launch.METADATA_FIELDS}
        reviewed = (official["sha1"], official["size"], hashlib.sha256(raw).hexdigest())
        with patch.object(launch, "METADATA_PROJECTION_SHA256", hashlib.sha256(execution_revision._canonical(projection)).hexdigest()):
            for entries in ({}, {self.library_source + "-wrong-path": reviewed},
                            {self.library_source: ("0" * 40, reviewed[1], reviewed[2])},
                            {self.library_source: (reviewed[0], reviewed[1], "0" * 64)}):
                with self.subTest(entries=entries), patch.object(launch, "MOJANG_INDEXES", entries):
                    with self.assertRaises(execution_revision.UnsupportedExecutionRevision):
                        self.prepare()
                    self.rolled_back()
            with patch.object(launch, "MOJANG_INDEXES", {self.library_source: reviewed}):
                self.prepare().verify()

    def test_input_channel_must_be_new_and_owned_by_preparing_lease(self):
        (self.lease.directory / launch.STATUS_DIRECTORY).mkdir()
        with self.assertRaises(execution_revision.UnsupportedExecutionRevision):
            self.prepare()
        self.assertTrue((self.lease.directory / launch.STATUS_DIRECTORY).is_dir())


if __name__ == "__main__":
    unittest.main()
