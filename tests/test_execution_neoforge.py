"""NeoForge's module identity and implicit Maven inputs, without Minecraft."""

import copy
import hashlib
import io
import json
import os
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from launcher import execution_neoforge as neoforge, execution_revision as revisions, game
from launcher import execution_neoforge_indexes as indexes


BASE_JSON = "versions/1.21.1/1.21.1.json"
LOADER_JSON = "versions/neoforge-21.1.267/neoforge-21.1.267.json"
CLIENT = "versions/neoforge-21.1.267/neoforge-21.1.267.jar"
FIXTURE_LIBRARY = "libraries/example/late/1/late-1.jar"


def jar(content=b"original", *, index=False, manifest=None):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("fixture/resource.txt", content)
        if index:
            archive.writestr("META-INF/INDEX.LIST", "JarIndex-Version: 1.0\n\nnashorn.jar\nfixture\n")
        if manifest is not None:
            archive.writestr("META-INF/MANIFEST.MF", manifest)
    return output.getvalue()


def metadata_fixture():
    """Small owned libraries plus the exact official installer argument recipe."""
    base = {
        "id": "1.21.1", "type": "release", "mainClass": "net.minecraft.client.main.Main",
        "javaVersion": {"component": "fixture-runtime", "majorVersion": 21},
        "assets": "17", "assetIndex": {"id": "17"}, "libraries": [],
        "arguments": {"jvm": ["-Djava.library.path=${natives_directory}", "-cp", "${classpath}"],
                      "game": ["--username", "${auth_player_name}", "--gameDir", "${game_directory}",
                               "--assetsDir", "${assets_root}", "--accessToken", "${auth_access_token}"]},
        "logging": {"client": {"argument": "-Dlog4j.configurationFile=${path}", "file": {"id": "fixture.xml"}}},
    }
    libraries = []
    for source in (*neoforge.MODULE_SOURCES, FIXTURE_LIBRARY, neoforge.LOADER_SOURCES[-1]):
        path = source.removeprefix("libraries/")
        parts = path.split("/")
        group, artifact, version = ".".join(parts[:-3]), parts[-3], parts[-2]
        name = f"{group}:{artifact}:{version}"
        if source == neoforge.LOADER_SOURCES[-1]:
            name += ":universal"
        libraries.append({"name": name, "downloads": {"artifact": {"path": path}}})
    loader = {"id": "neoforge-21.1.267", "inheritsFrom": "1.21.1", "type": "release",
              "mainClass": neoforge.MAIN_CLASS, "libraries": libraries,
              "arguments": {"game": list(neoforge.GAME_ARGUMENTS), "jvm": list(neoforge.JVM_ARGUMENTS)}}
    return base, loader


def write_fixture(cache):
    """Create only owned inputs; usable by actual App -> game integration tests."""
    cache = Path(cache)
    base, loader = metadata_fixture()
    inputs = {BASE_JSON: json.dumps(base).encode(), LOADER_JSON: json.dumps(loader).encode(),
              CLIENT: jar(b"client alias"), FIXTURE_LIBRARY: jar(b"late resource"),
              "assets/log_configs/fixture.xml": b"<Configuration/>"}
    for path in neoforge.MODULE_SOURCES + neoforge.LOADER_SOURCES:
        inputs[path] = jar(path.encode())
    for relative, raw in inputs.items():
        target = cache / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
    return base, loader


class NeoForgeExecutionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cache = self.root / "cache"
        self.directory = self.root / "revision"
        self.directory.mkdir()
        self.owner = self.directory / "owner.json"
        self.owner.write_bytes(b"separate lifecycle owner")
        self.base, self.loader = write_fixture(self.cache)
        self.java = str(self.cache / "runtime" / "fixture-java")
        self.instance = self.root / "instance"
        self.natives = self.instance / "native-launch"

    def command(self, frozen):
        return game._execution_command("neoforge-21.1.267", self.cache, frozen, {
            "username": "PrivatePlayer", "uuid": "0" * 32, "token": "SecretAccessToken",
            "executablePath": self.java, "gameDirectory": str(self.instance),
            "nativesDirectory": str(self.natives), "jvmArguments": ["-Xmx2048M"],
            "enableLoggingConfig": True,
        })

    def prepare(self, builder=None, directory=None, **kwargs):
        return revisions.prepare(directory or self.directory, self.cache, builder or self.command,
                                 runtime=kwargs.pop("runtime", dict(neoforge.RUNTIME)),
                                 environment=kwargs.pop("environment", {}), **kwargs)

    def assert_rollback(self):
        self.assertEqual(set(self.directory.iterdir()), {self.owner})
        self.assertEqual(self.owner.read_bytes(), b"separate lifecycle owner")

    def retained(self, revision, source):
        rows = [row for row in revision.manifest["files"] if row["sourcePath"] == source]
        self.assertEqual(len(rows), 1)
        return revision.directory / revisions.INPUTS / rows[0]["path"]

    def test_runtime_gate_is_exact_and_does_not_claim_other_neoforge_pins(self):
        self.assertTrue(neoforge.supports_runtime(dict(neoforge.RUNTIME)))
        for value in (None, [], {}, {**neoforge.RUNTIME, "loaderVersion": "21.1.266"},
                      {**neoforge.RUNTIME, "minecraft": "1.21.4"}, {**neoforge.RUNTIME, "extra": "value"},
                      {**neoforge.RUNTIME, "installedId": "alias"}):
            with self.subTest(value=value):
                self.assertFalse(neoforge.supports_runtime(value))
        with self.assertRaises(revisions.UnsupportedExecutionRevision):
            self.prepare(runtime={**neoforge.RUNTIME, "loaderVersion": "21.1.266"})
        self.assert_rollback()

    def test_actual_builder_preserves_module_identity_basenames_and_game_options(self):
        revision = self.prepare()
        manifest, command = revision.manifest, revision.command
        private = self.directory / revisions.INPUTS
        cp = command[command.index("-cp") + 1].split(os.pathsep)
        modules = command[command.index("-p") + 1].split(os.pathsep)
        self.assertEqual(modules, [str(private / path) for path in manifest["modulePath"]])
        self.assertTrue(set(modules) <= set(cp))
        for source, target in zip(neoforge.MODULE_SOURCES, modules):
            self.assertEqual(Path(target).name, Path(source).name)
            self.assertEqual(target, str(self.retained(revision, source)))
        self.assertIn("-DignoreList=client-extra,neoforge-21.1.267.jar", command)
        self.assertIn("-DlibraryDirectory=" + str(private / "l"), command)
        self.assertEqual(command[0], self.java)
        self.assertEqual(command[command.index("--gameDir") + 1], str(self.instance))
        self.assertEqual(command[command.index("--assetsDir") + 1], str(self.cache / "assets"))
        self.assertIn("-Djava.library.path=" + str(self.natives), command)
        self.assertEqual(command[command.index("--accessToken") + 1], "SecretAccessToken")
        self.assertEqual(manifest["scope"], "independent-classpath")
        self.assertFalse(manifest["shareable"])
        self.assertEqual(manifest["compatibility"], "unconfirmed")
        self.assertEqual(manifest["coverage"]["loaderGeneratedFiles"], "selected-inputs-only")
        self.assertFalse(manifest["coverage"]["complete"])
        self.assertEqual(manifest["logging"], "log.xml")
        raw = (self.directory / revisions.MANIFEST).read_bytes()
        for secret in (str(self.cache), str(self.instance), self.java, "SecretAccessToken", "PrivatePlayer"):
            self.assertNotIn(secret.encode(), raw)
            self.assertNotIn(secret, repr(revision))
        revision.verify()

    def test_all_four_implicit_fml_inputs_are_retained_in_exact_maven_layout(self):
        revision = self.prepare()
        private = self.directory / revisions.INPUTS
        for source in neoforge.LOADER_SOURCES:
            target = "l/" + source.removeprefix("libraries/")
            self.assertIn(target, revision.manifest["loaderInputs"])
            self.assertEqual(self.retained(revision, source), private / target)
            self.assertEqual((private / target).read_bytes(), (self.cache / source).read_bytes())
            self.assertEqual((private / target).stat().st_nlink, 1)
            self.assertFalse(os.path.samestat((private / target).stat(), (self.cache / source).stat()))
        # Universal is both an explicit classpath entry and a LibraryFinder input.
        universal = "l/" + neoforge.LOADER_SOURCES[-1].removeprefix("libraries/")
        self.assertIn(universal, revision.manifest["classpath"])
        self.assertEqual(sum(row["sourcePath"] == neoforge.LOADER_SOURCES[-1]
                             for row in revision.manifest["files"]), 1)

    def test_frozen_metadata_and_private_payloads_survive_shared_cache_changes(self):
        before = (self.cache / LOADER_JSON).read_bytes()
        def builder(frozen):
            (self.cache / LOADER_JSON).write_bytes(b"changed shared metadata")
            return self.command(frozen)
        revision = self.prepare(builder)
        self.assertEqual((self.directory / revisions.INPUTS / LOADER_JSON).read_bytes(), before)
        original = self.retained(revision, neoforge.LOADER_SOURCES[0]).read_bytes()
        (self.cache / neoforge.LOADER_SOURCES[0]).write_bytes(jar(b"changed processor result"))
        shutil.rmtree(self.cache)
        revision.verify()
        self.assertEqual(self.retained(revision, neoforge.LOADER_SOURCES[0]).read_bytes(), original)

    def test_exact_legacy_classpath_uses_same_physical_module_copies(self):
        def builder(frozen):
            command = self.command(frozen)
            command.insert(1, "-DlegacyClassPath=" + command[command.index("-cp") + 1])
            return command
        revision = self.prepare(builder)
        self.assertIn("-DlegacyClassPath=" + revision.command[revision.command.index("-cp") + 1], revision.command)
        self.assertEqual(len(revision.manifest["files"]), len({row["sourcePath"] for row in revision.manifest["files"]}))

    def test_missing_or_corrupt_processor_output_stops_preparation_without_fallback(self):
        target = self.cache / neoforge.LOADER_SOURCES[0]
        for content in (None, b"corrupt generated jar"):
            with self.subTest(content=content):
                if content is None:
                    target.unlink()
                else:
                    target.write_bytes(content)
                with self.assertRaises((ValueError, OSError)) as caught:
                    self.prepare()
                self.assertNotIsInstance(caught.exception, revisions.UnsupportedExecutionRevision)
                self.assert_rollback()

    def test_private_implicit_input_tampering_is_detected_on_verify(self):
        revision = self.prepare()
        target = self.retained(revision, neoforge.LOADER_SOURCES[2])
        target.write_bytes(jar(b"altered private patched client"))
        with self.assertRaises(ValueError):
            revision.verify()

    def test_reviewed_nashorn_index_pin_matches_existing_bundle_lock(self):
        bundle = json.loads((Path(neoforge.__file__).parent / "neoforge_bundle.json").read_text(encoding="utf-8"))
        source = "libraries/org/openjdk/nashorn/nashorn-core/15.4/nashorn-core-15.4.jar"
        artifact = next(row for row in bundle["files"] if row.get("path") == source.removeprefix("libraries/"))
        self.assertEqual(indexes.BUNDLED_INDEXES, {source: artifact["sha256"]})
        self.assertEqual(neoforge.INDEX_EXCEPTIONS[source], artifact["sha256"])
        self.assertNotIn(source, indexes.MOJANG_INDEXES)

    def test_index_exception_binds_source_and_complete_bytes_without_relaxing_classpath(self):
        source = next(iter(neoforge.INDEX_EXCEPTIONS))
        indexed = jar(index=True)
        def builder(selected):
            def build(frozen):
                command = self.command(frozen)
                cp = command.index("-cp") + 1
                command[cp] += os.pathsep + str(frozen / selected)
                return command
            return build
        for case in ("unreviewed", "matching", "different-source", "altered-bytes", "manifest-classpath"):
            with self.subTest(case=case):
                selected = "libraries/example/renamed/1/nashorn-core-15.4.jar" if case == "different-source" else source
                target = self.cache / selected
                target.parent.mkdir(parents=True, exist_ok=True)
                payload = (jar(b"altered", index=True) if case == "altered-bytes" else
                           jar(index=True, manifest="Manifest-Version: 1.0\nClass-Path: foreign.jar\n\n")
                           if case == "manifest-classpath" else indexed)
                target.write_bytes(payload)
                directory = self.root / case
                directory.mkdir()
                # Owned bytes exercise the policy boundary here. The separate
                # real-JVM smoke verifies the unmodified pinned Nashorn JAR.
                exception = (neoforge.INDEX_EXCEPTIONS if case == "unreviewed" else
                             {source: hashlib.sha256(payload if case == "manifest-classpath" else indexed).hexdigest()})
                with patch.object(neoforge, "INDEX_EXCEPTIONS", exception):
                    if case == "matching":
                        revision = self.prepare(builder(selected), directory=directory)
                        self.assertEqual(self.retained(revision, source).read_bytes(), indexed)
                        revision.verify()
                    else:
                        with self.assertRaises(revisions.UnsupportedExecutionRevision) as caught:
                            self.prepare(builder(selected), directory=directory)
                        self.assertEqual(caught.exception.reason, "jar-classpath" if case == "manifest-classpath" else "jar-index")
                        self.assertEqual(list(directory.iterdir()), [])

    def test_fabric_does_not_inherit_neoforge_index_exception(self):
        source = next(iter(neoforge.INDEX_EXCEPTIONS))
        payload = jar(index=True)
        path = self.cache / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        installed = "fabric-loader-0.16.10-1.21.1"
        metadata = self.cache / "versions" / installed / (installed + ".json")
        metadata.parent.mkdir(parents=True)
        main = "net.fabricmc.loader.impl.launch.knot.KnotClient"
        metadata.write_text(json.dumps({"id": installed, "inheritsFrom": "1.21.1", "mainClass": main, "jar": "1.21.1"}))
        client = "versions/1.21.1/1.21.1.jar"
        (self.cache / client).write_bytes(jar(b"fabric client"))
        runtime = {"minecraft": "1.21.1", "loader": "fabric", "loaderVersion": "0.16.10", "installedId": installed}
        def builder(frozen):
            return [self.java, "-cp", os.pathsep.join(str(frozen / p) for p in (source, client)), main]
        with patch.object(neoforge, "INDEX_EXCEPTIONS", {source: hashlib.sha256(payload).hexdigest()}), \
                self.assertRaises(revisions.UnsupportedExecutionRevision) as caught:
            self.prepare(builder, runtime=runtime)
        self.assertEqual(caught.exception.reason, "jar-index")
        self.assert_rollback()

    def test_unknown_metadata_and_installer_argument_recipes_fall_back(self):
        for change in ("main", "inherits", "jar", "fml-pin", "module-pin", "additional-jvm", "client-download"):
            with self.subTest(change=change):
                loader = copy.deepcopy(self.loader)
                if change == "main": loader["mainClass"] = "other.Main"
                elif change == "inherits": loader["inheritsFrom"] = "1.21.4"
                elif change == "jar": loader["jar"] = "1.21.1"
                elif change == "fml-pin": loader["arguments"]["game"][3] = "4.0.46"
                elif change == "module-pin": loader["arguments"]["jvm"][4] += ";extra.jar"
                elif change == "additional-jvm": loader["arguments"]["jvm"].append("-Dextra=unknown")
                else: loader["downloads"] = {"client": {"url": "https://example.invalid/client.jar"}}
                (self.cache / LOADER_JSON).write_text(json.dumps(loader))
                with self.assertRaises(revisions.UnsupportedExecutionRevision):
                    self.prepare()
                self.assert_rollback()

    def test_unknown_module_routes_and_different_legacy_classpath_are_rejected(self):
        for change in ("outside", "wildcard", "duplicate", "different-order", "no-module-cp", "two-module-flags", "legacy", "add-modules"):
            with self.subTest(change=change):
                def builder(frozen):
                    command = self.command(frozen)
                    module_index = command.index("-p") + 1
                    paths = command[module_index].split(os.pathsep)
                    if change == "outside": paths[0] = str(self.cache / neoforge.MODULE_SOURCES[0])
                    elif change == "wildcard": paths[0] = str(frozen / "libraries" / "*")
                    elif change == "duplicate": paths.append(paths[0])
                    elif change == "different-order": paths.reverse()
                    elif change == "no-module-cp":
                        cp = command.index("-cp") + 1
                        command[cp] = os.pathsep.join(command[cp].split(os.pathsep)[1:])
                    elif change == "two-module-flags": command[1:1] = ["--module-path", paths[0]]
                    elif change == "legacy": command.insert(1, "-DlegacyClassPath=" + paths[0])
                    else: command[command.index("--add-modules") + 1] = "other.module"
                    if change in {"outside", "wildcard", "duplicate", "different-order"}:
                        command[module_index] = os.pathsep.join(paths)
                    return command
                with self.assertRaises(ValueError):
                    self.prepare(builder)
                self.assert_rollback()

    def test_jopt_single_dash_and_abbreviated_fml_routes_do_not_escape_the_recipe(self):
        # The real pinned jopt-simple accepts these as external FML options,
        # including one-dash long names and the shortest unique prefixes.
        for option in ("-fml.mavenRoots", "-fml.mavenR", "-fml.ma", "--fml.ma",
                       "-fml.modL", "-fml.mods", "-fml.mavenRoots=/external",
                       "--fml.mavenRoots=/external", "-fml", "--fml"):
            with self.subTest(option=option):
                def builder(frozen):
                    return [*self.command(frozen), option, "/external"]
                with self.assertRaises(revisions.UnsupportedExecutionRevision):
                    self.prepare(builder)
                self.assert_rollback()

    def test_wrong_library_directory_and_filename_filters_are_rejected(self):
        for change in ("library-outside", "library-duplicate", "ignore", "ignore-duplicate", "unhandled-cache"):
            with self.subTest(change=change):
                def builder(frozen):
                    command = self.command(frozen)
                    if change == "library-outside":
                        command = ["-DlibraryDirectory=" + str(self.cache / "libraries") if x.startswith("-DlibraryDirectory=") else x for x in command]
                    elif change == "library-duplicate": command.insert(1, "-DlibraryDirectory=" + str(frozen / "libraries"))
                    elif change == "ignore": command = ["-DignoreList=everything" if x.startswith("-DignoreList=") else x for x in command]
                    elif change == "ignore-duplicate": command.insert(1, "-DignoreList=everything")
                    else: command.insert(1, "-Dunknown=" + str(frozen / "other.jar"))
                    return command
                with self.assertRaises(revisions.UnsupportedExecutionRevision):
                    self.prepare(builder)
                self.assert_rollback()

    def test_duplicate_mismatched_and_inline_fml_game_overrides_are_rejected(self):
        for change in ("target", "pin", "duplicate", "inline", "unknown"):
            with self.subTest(change=change):
                def builder(frozen):
                    command = self.command(frozen)
                    if change == "target": command[command.index("--launchTarget") + 1] = "forgeserver"
                    elif change == "pin": command[command.index("--fml.neoForgeVersion") + 1] = "21.1.266"
                    elif change == "duplicate": command += ["--launchTarget", "forgeclient"]
                    elif change == "inline": command += ["--launchTarget=forgeserver"]
                    else: command += ["--fml.hidden", "external-input"]
                    return command
                with self.assertRaises(revisions.UnsupportedExecutionRevision):
                    self.prepare(builder)
                self.assert_rollback()

    def test_hidden_bootstrap_file_properties_and_development_environment_are_excluded(self):
        for arg in ("-DlegacyClassPath.file=private.txt", "-Dfml.modFoldersFile=private.txt",
                    "-Dfml.modFolders=private", "-DmergeModules=one.jar,two.jar",
                    "-Djdk.module.upgrade.path=private", "-Djava.system.class.loader=other.Loader",
                    "-Dlog4j2.configurationFile=private.xml", "-Xrunjdwp:transport=dt_socket",
                    "--module-path=private", "@private.args"):
            with self.subTest(arg=arg):
                def builder(frozen):
                    command = self.command(frozen)
                    command.insert(1, arg)
                    return command
                with self.assertRaises(revisions.UnsupportedExecutionRevision) as caught:
                    self.prepare(builder)
                self.assertNotIn(arg, str(caught.exception))
                self.assert_rollback()
        for key in ("MOD_CLASSES", "mod_classes"):
            with self.subTest(key=key), self.assertRaises(revisions.UnsupportedExecutionRevision):
                self.prepare(environment={key: "private outside directory"})
            self.assert_rollback()

    def test_long_maven_paths_keep_their_basename_in_short_private_directories(self):
        source = "libraries/com/google/guava/listenablefuture/9999.0-empty-to-avoid-conflict-with-guava/listenablefuture-9999.0-empty-to-avoid-conflict-with-guava.jar"
        target = self.cache / source
        target.parent.mkdir(parents=True)
        target.write_bytes(jar(b"long Maven input"))
        def builder(frozen):
            command = self.command(frozen)
            cp = command.index("-cp") + 1
            command[cp] += os.pathsep + str(frozen / source)
            return command
        root_units = len(str(self.root).encode("utf-16-le")) // 2
        directory = self.root / ("r" * (153 - root_units - 1))
        directory.mkdir()
        with patch.object(revisions, "_WINDOWS", True):
            self.assertGreater(len(str(directory / revisions.INPUTS / source)), 260)
            revision = self.prepare(builder, directory=directory)
        retained = self.retained(revision, source)
        self.assertEqual(retained.name, target.name)
        self.assertLess(len(str(retained)), 260)
        self.assertTrue(retained.relative_to(directory / revisions.INPUTS).as_posix().startswith("j/"))
        revision.verify()

    def test_too_long_implicit_maven_path_falls_back_before_copying_jars(self):
        root_units = len(str(self.root).encode("utf-16-le")) // 2
        directory = self.root / ("r" * (183 - root_units - 1))
        directory.mkdir()
        with patch.object(revisions, "_WINDOWS", True), \
                patch.object(revisions, "_copy", side_effect=AssertionError("no JAR copy before path checks")), \
                self.assertRaises(revisions.UnsupportedExecutionRevision) as caught:
            self.prepare(directory=directory)
        self.assertEqual(caught.exception.reason, "windows-path-length")
        self.assertEqual(list(directory.iterdir()), [])

    def test_too_long_windows_command_falls_back_before_copying_jars(self):
        def builder(frozen):
            return self.command(frozen) + ["--fixture", '"' * 16400]
        with patch.object(revisions, "_WINDOWS", True), \
                patch.object(revisions, "_copy", side_effect=AssertionError("no JAR copy before command check")), \
                self.assertRaises(revisions.UnsupportedExecutionRevision) as caught:
            self.prepare(builder)
        self.assertEqual(caught.exception.reason, "windows-command-length")
        self.assert_rollback()

    def test_other_launches_get_separate_physical_files_and_stable_content_identity(self):
        first = self.prepare()
        other = self.root / "second"
        other.mkdir()
        second = self.prepare(directory=other)
        self.assertEqual(first.revision_id, second.revision_id)
        self.assertEqual(hashlib.sha256((other / revisions.MANIFEST).read_bytes()).hexdigest(), second.revision_id)
        a, b = (self.retained(revision, neoforge.LOADER_SOURCES[2]) for revision in (first, second))
        self.assertFalse(os.path.samestat(a.stat(), b.stat()))
        a.write_bytes(jar(b"altered first private input"))
        with self.assertRaises(ValueError): first.verify()
        second.verify()


if __name__ == "__main__":
    unittest.main()
