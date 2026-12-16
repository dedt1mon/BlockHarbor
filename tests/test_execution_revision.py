"""Frozen metadata and independently copied classpath inputs, without a game."""

import copy
import hashlib
import io
import json
import os
import shutil
import struct
import tempfile
import unittest
import zipfile
import zlib
from dataclasses import FrozenInstanceError
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from launcher import execution_revision as revisions, lifecycle, run_manifest


KNOT = "net.fabricmc.loader.impl.launch.knot.KnotClient"
RUNTIME = {"minecraft": "1.20.1", "loader": "fabric", "loaderVersion": "0.16.10",
           "installedId": "fabric-loader-0.16.10-1.20.1"}


def jar(data=b"original", manifest=None, index=False, *, manifest_name="META-INF/MANIFEST.MF",
        compression=zipfile.ZIP_STORED):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr(zipfile.ZipInfo("fixture/resource.txt", date_time=(1980, 1, 1, 0, 0, 0)), data)
        if manifest is not None:
            archive.writestr(zipfile.ZipInfo(manifest_name, date_time=(1980, 1, 1, 0, 0, 0)), manifest,
                             compress_type=compression)
        if index:
            archive.writestr(zipfile.ZipInfo("META-INF/INDEX.LIST", date_time=(1980, 1, 1, 0, 0, 0)), b"JarIndex-Version: 1.0\n\nother.jar\nfixture\n")
    return output.getvalue()


class ExecutionRevisionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cache = self.root / "общий кэш"
        self.cache.mkdir()
        self.directory = self.root / "revision"
        self.directory.mkdir()
        self.owner = self.directory / "owner.json"
        self.owner.write_bytes(b"owned by a separate lifecycle service")
        self.base_relative = "versions/1.20.1/1.20.1.json"
        self.fabric_relative = "versions/" + RUNTIME["installedId"] + "/" + RUNTIME["installedId"] + ".json"
        self.client_relative = "versions/1.20.1/1.20.1.jar"
        self.library_relative = "libraries/example/test/1/test-1.jar"
        self.base = {"id": "1.20.1", "mainClass": "net.minecraft.client.main.Main", "libraries": []}
        self.fabric = {"id": RUNTIME["installedId"], "inheritsFrom": "1.20.1", "mainClass": KNOT,
                       "libraries": [], "jar": "1.20.1"}
        self.put(self.base_relative, json.dumps(self.base).encode())
        self.put(self.fabric_relative, json.dumps(self.fabric).encode())
        self.put(self.client_relative, jar(b"client"))
        self.put(self.library_relative, jar(b"library"))
        self.java = str(self.cache / "runtime" / "bin" / "java.exe")
        self.game_directory = str(self.root / "ordinary-instance")
        self.native_directory = str(self.root / "ordinary-instance" / ".blockharbor-natives" / "launch-private")

    def put(self, relative, raw):
        path = self.cache / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return path

    def command(self, frozen):
        return [self.java, "-Xmx2048M", "-Djava.library.path=" + self.native_directory,
                "-cp", os.pathsep.join(str(frozen / name) for name in (self.library_relative, self.client_relative)),
                KNOT, "--gameDir", self.game_directory, "--assetsDir", str(frozen / "assets"),
                "--username", "PrivatePlayer", "--accessToken", "SecretAccessToken"]

    def prepare(self, builder=None, **kwargs):
        return revisions.prepare(self.directory, self.cache, builder or self.command,
                                 runtime=kwargs.pop("runtime", RUNTIME), environment=kwargs.pop("environment", {}), **kwargs)

    def retained(self, revision, source):
        rows = [row for row in revision.manifest["files"] if row["sourcePath"] == source]
        self.assertEqual(len(rows), 1)
        return revision.directory / revisions.INPUTS / rows[0]["path"]

    def assert_rolled_back(self):
        self.assertEqual(set(self.directory.iterdir()), {self.owner})
        self.assertEqual(self.owner.read_bytes(), b"owned by a separate lifecycle service")
        self.assertEqual((self.cache / self.client_relative).read_bytes(), jar(b"client"))

    def test_freezes_actual_command_inputs_and_preserves_uncopied_locations(self):
        revision = self.prepare()
        self.assertEqual(revision.command[0], self.java)
        self.assertIn("-Djava.library.path=" + self.native_directory, revision.command)
        self.assertEqual(revision.command[revision.command.index("--gameDir") + 1], self.game_directory)
        self.assertEqual(revision.command[revision.command.index("--assetsDir") + 1], str(self.cache / "assets"))
        self.assertEqual(revision.command[revision.command.index("--accessToken") + 1], "SecretAccessToken")
        manifest = revision.manifest
        self.assertEqual(manifest["runtime"], RUNTIME)
        self.assertEqual(manifest["classpath"], ["c/0000.jar", "c/0001.jar"])
        self.assertEqual(revision.command[4].split(os.pathsep),
                         [str(self.directory / revisions.INPUTS / name) for name in manifest["classpath"]])
        self.assertEqual({row["sourcePath"] for row in manifest["files"]},
                         {self.library_relative, self.client_relative, self.base_relative, self.fabric_relative})
        self.assertEqual({row["kind"] for row in manifest["files"]}, {"version-metadata", "client", "library"})
        self.assertFalse(manifest["shareable"])
        self.assertFalse(manifest["coverage"]["complete"])
        self.assertEqual(manifest["coverage"]["loaderGeneratedFiles"], "outside-revision")
        self.assertEqual(manifest["compatibility"], "unconfirmed")
        raw = (self.directory / revisions.MANIFEST).read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), revision.revision_id)
        for private in (str(self.cache), self.java, self.game_directory, "SecretAccessToken", "PrivatePlayer"):
            self.assertNotIn(private.encode(), raw)
            self.assertNotIn(private, repr(revision))
        with self.assertRaises(FrozenInstanceError):
            revision.command = ()
        manifest["runtime"]["loaderVersion"] = "changed by caller"
        self.assertEqual(revision.manifest["runtime"], RUNTIME)
        revision.verify()

    def test_builder_uses_frozen_metadata_even_if_original_is_replaced(self):
        original = (self.cache / self.fabric_relative).read_bytes()

        def command(frozen):
            self.assertEqual((frozen / self.fabric_relative).read_bytes(), original)
            self.put(self.fabric_relative, b"original changed after freeze")
            self.put(self.base_relative, b"original base changed after freeze")
            return self.command(frozen)

        revision = self.prepare(command)
        self.assertEqual((self.directory / revisions.INPUTS / self.fabric_relative).read_bytes(), original)
        revision.verify()

    def test_builder_cannot_rewrite_frozen_version_metadata(self):
        def command(frozen):
            (frozen / self.fabric_relative).write_bytes(b"changed")
            return self.command(frozen)
        with self.assertRaises(ValueError):
            self.prepare(command)
        self.assert_rolled_back()

    def test_copies_survive_original_cache_changes_and_removal(self):
        revision = self.prepare()
        library = self.retained(revision, self.library_relative)
        source = self.cache / self.library_relative
        self.assertEqual(library.stat().st_nlink, 1)
        self.assertFalse(os.path.samestat(library.stat(), source.stat()))
        source.write_bytes(jar(b"changed original library"))
        (self.cache / self.client_relative).unlink()
        revision.verify()
        self.assertEqual(library.read_bytes(), jar(b"library"))
        shutil.rmtree(self.cache)
        revision.verify()

    def test_two_revisions_are_independent_and_classpath_order_is_significant(self):
        first = self.prepare()
        other = self.root / "second-revision"
        other.mkdir()
        second = revisions.prepare(other, self.cache, self.command, runtime=RUNTIME, environment={})
        self.assertEqual(first.revision_id, second.revision_id)
        a, b = (self.retained(row, self.library_relative) for row in (first, second))
        self.assertFalse(os.path.samestat(a.stat(), b.stat()))
        a.write_bytes(jar(b"edit only first revision"))
        with self.assertRaises(ValueError):
            first.verify()
        second.verify()
        third = self.root / "reordered"
        third.mkdir()
        def reverse(frozen):
            command = self.command(frozen)
            command[4] = os.pathsep.join(reversed(command[4].split(os.pathsep)))
            return command
        reordered = revisions.prepare(third, self.cache, reverse, runtime=RUNTIME, environment={})
        self.assertNotEqual(reordered.revision_id, second.revision_id)

    def test_actual_client_alias_is_selected_from_frozen_metadata(self):
        self.fabric.pop("jar")
        self.put(self.fabric_relative, json.dumps(self.fabric).encode())
        alias = "versions/" + RUNTIME["installedId"] + "/" + RUNTIME["installedId"] + ".jar"
        self.put(alias, jar(b"actual installed alias"))
        def command(frozen):
            result = self.command(frozen)
            result[4] = os.pathsep.join(str(frozen / name) for name in (self.library_relative, alias))
            return result
        revision = self.prepare(command)
        self.assertEqual([row["sourcePath"] for row in revision.manifest["files"] if row["kind"] == "client"], [alias])
        self.assertEqual(self.retained(revision, alias).read_bytes(), jar(b"actual installed alias"))
        self.assertFalse((revision.directory / revisions.INPUTS / self.client_relative).exists())

    def test_known_logging_config_and_exact_legacy_classpath_are_copied(self):
        relative = "assets/log_configs/client-1.12.xml"
        self.put(relative, b"<configuration/>")
        def command(frozen):
            result = self.command(frozen)
            result[5:5] = ["-DlegacyClassPath=" + result[4], "-Dlog4j.configurationFile=" + str(frozen / relative)]
            return result
        revision = self.prepare(command)
        self.assertEqual(revision.manifest["logging"], "log.xml")
        self.assertEqual(self.retained(revision, relative).read_bytes(), b"<configuration/>")
        self.assertIn("-Dlog4j.configurationFile=" + str(revision.directory / revisions.INPUTS / "log.xml"), revision.command)
        self.assertIn("-DlegacyClassPath=" + revision.command[4], revision.command)
        self.assertFalse((revision.directory / revisions.INPUTS / relative).exists())

    def test_separator_can_represent_windows_classpath_in_a_portable_fixture(self):
        def command(frozen):
            result = self.command(frozen)
            result[4] = ";".join(str(frozen / name) for name in (self.library_relative, self.client_relative))
            return result
        revision = self.prepare(command, classpath_separator=";")
        self.assertIn(";", revision.command[4])
        revision.verify()

    def test_offline_empty_game_argument_is_preserved_but_empty_jvm_argument_is_unsupported(self):
        def command(frozen):
            return self.command(frozen) + ["--clientId", ""]
        revision = self.prepare(command)
        self.assertEqual(revision.command[-2:], ("--clientId", ""))
        revision.verify()
        other = self.root / "empty-jvm"
        other.mkdir()
        def invalid(frozen):
            result = command(frozen)
            result.insert(1, "")
            return result
        with self.assertRaises(revisions.UnsupportedExecutionRevision):
            revisions.prepare(other, self.cache, invalid, runtime=RUNTIME, environment={})
        self.assertEqual(list(other.iterdir()), [])

    def test_compact_paths_keep_long_maven_names_out_of_the_windows_command(self):
        self.library_relative = "libraries/" + "package" * 12 + "/artifact.jar"
        self.put(self.library_relative, jar(b"long source path"))
        # The original cache path fits ordinary Win32 APIs while reproducing
        # the Maven suffix below a long lease directory would not.
        root_units = len(str(self.root).encode("utf-16-le")) // 2
        directory = self.root / ("r" * (170 - root_units - 1))
        directory.mkdir()
        with patch.object(revisions, "_WINDOWS", True):
            self.assertGreater(len(str(directory / revisions.INPUTS / self.library_relative)), 260)
            revision = revisions.prepare(directory, self.cache, self.command, runtime=RUNTIME, environment={})
        self.assertEqual(revision.manifest["classpath"], ["c/0000.jar", "c/0001.jar"])
        self.assertEqual(self.retained(revision, self.library_relative).read_bytes(), jar(b"long source path"))
        self.assertNotIn(self.library_relative, revision.command[4])
        revision.verify()

    def test_windows_metadata_path_limit_falls_back_before_creating_version_folders(self):
        root_units = len(str(self.root).encode("utf-16-le")) // 2
        directory = self.root / ("r" * (210 - root_units - 1))
        directory.mkdir()
        owner = directory / "owner.json"
        owner.write_bytes(b"lifecycle owns this directory")
        with patch.object(revisions, "_WINDOWS", True), \
                patch.object(revisions, "_write", side_effect=AssertionError("metadata must not be written")), \
                self.assertRaises(revisions.UnsupportedExecutionRevision) as error:
            revisions.prepare(directory, self.cache, self.command, runtime=RUNTIME, environment={})
        self.assertEqual(error.exception.reason, "windows-path-length")
        self.assertEqual(set(directory.iterdir()), {owner})

    def test_windows_quoted_utf16_command_limit_falls_back_before_copying_jars(self):
        for argument in ("😀" * 16400, '"' * 16400):
            with self.subTest(argument=argument[:1]):
                def command(frozen):
                    return self.command(frozen) + ["--fixture", argument]
                with patch.object(revisions, "_WINDOWS", True), \
                        patch.object(revisions, "_copy", side_effect=AssertionError("JAR must not be copied")), \
                        self.assertRaises(revisions.UnsupportedExecutionRevision) as error:
                    self.prepare(command)
                self.assertEqual(error.exception.reason, "windows-command-length")
                self.assert_rolled_back()

    def test_unknown_command_forms_are_typed_unsupported_and_do_not_leak_arguments(self):
        additions = ["@private.args", "-javaagent:private.jar", "--module=private/main", "-Xbootclasspath/a:private.jar",
                     "--module-path=private", "-XX:VMOptionsFile=private", "-Djava.system.class.loader=private.Loader",
                     "-Dfabric.gameJarPath=private.jar", "-Dfabric.gameJarPath.client=private-client.jar",
                     "-Dfabric.gameJarPath.server=private-server.jar", "-Dfabric.gameLibraries=private.jar",
                     "-Dfabric.systemLibraries=private.jar", "-Dfabric.remapClasspathFile=private.txt",
                     "-Djava.ext.dirs=private", "-Djava.endorsed.dirs=private"]
        for addition in additions:
            with self.subTest(addition=addition):
                def command(frozen):
                    result = self.command(frozen)
                    result.insert(1, addition)
                    return result
                with self.assertRaises(revisions.UnsupportedExecutionRevision) as error:
                    self.prepare(command)
                self.assertNotIn(addition, str(error.exception))
                self.assert_rolled_back()

    def test_malformed_or_ambiguous_classpath_forms_are_rejected(self):
        for variant in ("relative", "wildcard", "empty", "outside", "duplicate", "directory", "two-flags", "no-client", "wrong-main"):
            with self.subTest(variant=variant):
                def command(frozen):
                    result = self.command(frozen)
                    entries = result[4].split(os.pathsep)
                    if variant == "relative": entries[0] = "relative.jar"
                    elif variant == "wildcard": entries[0] = str(frozen / "libraries" / "*")
                    elif variant == "empty": entries.append("")
                    elif variant == "outside": entries[0] = str(self.cache / self.library_relative)
                    elif variant == "duplicate": entries.append(entries[0])
                    elif variant == "directory": entries[0] = str(frozen / "libraries")
                    elif variant == "two-flags": result[5:5] = ["-cp", entries[0]]
                    elif variant == "no-client": entries.pop()
                    elif variant == "wrong-main": result[5] = "other.Main"
                    result[4] = os.pathsep.join(entries)
                    return result
                with self.assertRaises(ValueError):
                    self.prepare(command)
                self.assert_rolled_back()

    def test_unknown_cache_references_and_assets_paths_are_excluded(self):
        for variant in ("jvm", "game", "assets", "legacy", "logging", "non-xml-logging"):
            with self.subTest(variant=variant):
                def command(frozen):
                    result = self.command(frozen)
                    if variant == "jvm": result.insert(1, "-Dextra=" + str(frozen / "other.jar"))
                    elif variant == "game": result.extend(["--extra", str(self.cache / "other.jar")])
                    elif variant == "assets": result[9] = str(frozen / "assets" / "virtual")
                    elif variant == "legacy": result.insert(1, "-DlegacyClassPath=" + str(frozen / self.client_relative))
                    elif variant == "non-xml-logging": result.insert(1, "-Dlog4j.configurationFile=" + str(frozen / "assets/log_configs/config.json"))
                    else: result.insert(1, "-Dlog4j.configurationFile=" + str(frozen / "other.xml"))
                    return result
                with self.assertRaises(revisions.UnsupportedExecutionRevision):
                    self.prepare(command)
                self.assert_rolled_back()

    def test_java_environment_injection_is_excluded_before_any_copy(self):
        for name in ("JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS", "CLASSPATH", "java_tool_options"):
            with self.subTest(name=name), self.assertRaises(revisions.UnsupportedExecutionRevision) as error:
                self.prepare(environment={name: "private value"})
            self.assertEqual(error.exception.reason, "java-environment")
            self.assert_rolled_back()
        self.prepare(environment={"CLASSPATH": ""})

    def test_unknown_runtime_and_metadata_shapes_remain_unsupported(self):
        for changes in ({"loader": "quilt"}, {"loaderVersion": None}, {"installedId": "different"}):
            with self.subTest(changes=changes), self.assertRaises(revisions.UnsupportedExecutionRevision):
                self.prepare(runtime={**RUNTIME, **changes})
            self.assert_rolled_back()
        for changes in ({"inheritsFrom": "other"}, {"mainClass": "other.Main"}, {"jar": "other"}):
            with self.subTest(changes=changes):
                self.put(self.fabric_relative, json.dumps({**self.fabric, **changes}).encode())
                with self.assertRaises(revisions.UnsupportedExecutionRevision):
                    self.prepare()
                self.assert_rolled_back()

    def test_corrupt_metadata_or_archive_is_failure_not_unsupported_fallback(self):
        for relative, payload in ((self.fabric_relative, b'{"id":'), (self.library_relative, b"not a jar")):
            with self.subTest(relative=relative):
                path = self.cache / relative
                old = path.read_bytes()
                path.write_bytes(payload)
                with self.assertRaises(ValueError) as error:
                    self.prepare()
                self.assertNotIsInstance(error.exception, revisions.UnsupportedExecutionRevision)
                self.assert_rolled_back()
                path.write_bytes(old)

    def test_implicit_jar_classpath_and_index_are_explicitly_unsupported(self):
        for payload, reason in ((jar(manifest=b"Manifest-Version: 1.0\r\nClass-Path: hidden.jar\r\n\r\n"), "jar-classpath"),
                                (jar(manifest=b"Manifest-Version: 1.0\nClass-Path: \n hidden.jar\n\n"), "jar-classpath"),
                                (jar(index=True), "jar-index")):
            with self.subTest(reason=reason):
                self.put(self.library_relative, payload)
                with self.assertRaises(revisions.UnsupportedExecutionRevision) as error:
                    self.prepare()
                self.assertEqual(error.exception.reason, reason)
                self.assert_rolled_back()

    def test_large_signed_style_manifest_retains_bytes_without_reading_its_tail(self):
        main = b"Manifest-Version: 1.0\r\nCreated-By: fixture\r\n\r\n"
        signature = b"Name: fixture.class\r\nSHA-256-Digest: " + b"A" * 44 + b"\r\n\r\n"
        manifest = main + signature * 40000
        payload = jar(manifest=manifest, compression=zipfile.ZIP_DEFLATED)
        self.put(self.library_relative, payload)
        original, reads = zipfile.ZipExtFile.read, []
        def tracked(source, size=-1):
            if source.name == "META-INF/MANIFEST.MF":
                reads.append(size)
            return original(source, size)
        with patch.object(zipfile.ZipExtFile, "read", new=tracked):
            revision = self.prepare()
        self.assertEqual(self.retained(revision, self.library_relative).read_bytes(), payload)
        self.assertTrue(reads)
        self.assertTrue(all(0 < size <= revisions.MAX_JAR_MAIN + 4 for size in reads))
        self.assertLessEqual(sum(reads), revisions.MAX_JAR_MAIN + 4)
        self.assertLess(sum(reads), len(manifest) // 10)
        revision.verify()

    def test_manifest_main_requires_termination_and_rejects_oversized_headers(self):
        for manifest in (b"Manifest-Version: 1.0", b"Manifest-Version: 1.0\nClass-Path: hidden.jar",
                         b"Manifest-Version: 1.0\nClass-Path: \n hidden.jar",
                         b"Manifest-Version: 1.0\nX: " + b"a" * revisions.MAX_JAR_MAIN + b"\n\n"):
            with self.subTest(size=len(manifest)):
                self.put(self.library_relative, jar(manifest=manifest))
                with self.assertRaises(revisions.UnsupportedExecutionRevision) as error:
                    self.prepare()
                self.assertEqual(error.exception.reason, "unsupported-jar-manifest")
                self.assert_rolled_back()

    def test_manifest_newlines_and_blank_separator_at_chunk_and_header_boundaries(self):
        for newline in (b"\r\n", b"\r", b"\n"):
            for main_size in (4095, 4096, revisions.MAX_JAR_MAIN - 1, revisions.MAX_JAR_MAIN):
                with self.subTest(newline=newline, size=main_size):
                    prefix = b"Manifest-Version: 1.0" + newline + b"X: "
                    main = prefix + b"a" * (main_size - len(prefix) - len(newline)) + newline
                    self.assertEqual(len(main), main_size)
                    # A Class-Path in a named entry is not a main attribute.
                    tail = b"Name: fixture.class" + newline + b"Class-Path: ignored.jar" + newline * 2
                    path = self.put(self.library_relative, jar(manifest=main + newline + tail))
                    revisions._jar(path)
            path = self.put(self.library_relative, jar(manifest=b"Manifest-Version: 1.0" + newline * 2))
            revisions._jar(path)  # Final bare CR also terminates an empty line at EOF.

    def test_manifest_eof_after_completed_lines_preserves_classpath_check_and_size_bound(self):
        for newline in (b"\r\n", b"\r", b"\n"):
            for main_size in (41, revisions.MAX_JAR_MAIN, revisions.MAX_JAR_MAIN + 1):
                with self.subTest(newline=newline, size=main_size):
                    prefix = b"Manifest-Version: 1.0" + newline + b"X: "
                    main = prefix + b"a" * (main_size - len(prefix) - len(newline)) + newline
                    path = self.put(self.library_relative, jar(manifest=main))
                    if main_size <= revisions.MAX_JAR_MAIN:
                        revisions._jar(path)
                    else:
                        with self.assertRaises(revisions.UnsupportedExecutionRevision):
                            revisions._jar(path)
            for folded in (False, True):
                with self.subTest(newline=newline, folded=folded):
                    main = (b"Manifest-Version: 1.0" + newline + b"Class-Path: "
                            + (newline + b" " if folded else b"") + b"hidden.jar" + newline)
                    self.put(self.library_relative, jar(manifest=main))
                    with self.assertRaises(revisions.UnsupportedExecutionRevision) as error:
                        self.prepare()
                    self.assertEqual(error.exception.reason, "jar-classpath")
                    self.assert_rolled_back()

    def test_manifest_folded_classpath_is_rejected_for_each_newline(self):
        for newline in (b"\r\n", b"\r", b"\n"):
            with self.subTest(newline=newline):
                manifest = (b"Manifest-Version: 1.0" + newline + b"cLaSs-pAtH: " + newline
                            + b" foreign.jar" + newline * 2 + b"Name: fixture.class" + newline * 2)
                self.put(self.library_relative, jar(manifest=manifest))
                with self.assertRaises(revisions.UnsupportedExecutionRevision) as error:
                    self.prepare()
                self.assertEqual(error.exception.reason, "jar-classpath")
                self.assert_rolled_back()

    def test_case_insensitive_manifest_lookup_cannot_hide_classpath_or_choose_duplicates(self):
        hidden = b"Manifest-Version: 1.0\r\nClass-Path: foreign.jar\r\n\r\n"
        for name in ("META-INF/manifest.mf", "Meta-Inf/Manifest.Mf", "meta-inf/manifest.mf"):
            with self.subTest(name=name):
                self.put(self.library_relative, jar(manifest=hidden, manifest_name=name))
                with self.assertRaises(revisions.UnsupportedExecutionRevision) as error:
                    self.prepare()
                self.assertEqual(error.exception.reason, "jar-classpath")
                self.assert_rolled_back()
        output = io.BytesIO(jar(manifest=b"Manifest-Version: 1.0\n\n"))
        with zipfile.ZipFile(output, "a") as archive:
            archive.writestr("meta-inf/manifest.mf", hidden)
        self.put(self.library_relative, output.getvalue())
        with self.assertRaises(revisions.UnsupportedExecutionRevision) as error:
            self.prepare()
        self.assertEqual(error.exception.reason, "unsupported-jar-manifest")
        self.assert_rolled_back()

    def test_corrupt_manifest_read_is_not_accepted(self):
        payload = jar(manifest=b"Manifest-Version: 1.0\n\n")
        payload = payload.replace(b"Manifest-Version", b"ManifesX-Version", 1)
        self.put(self.library_relative, payload)
        with self.assertRaises(ValueError) as error:
            self.prepare()
        self.assertNotIsInstance(error.exception, revisions.UnsupportedExecutionRevision)
        self.assert_rolled_back()

    def test_manifest_compressed_input_has_its_own_budget(self):
        manifest = b"Manifest-Version: 1.0\n\n"
        compressor = zlib.compressobj(wbits=-15)
        # Valid empty nonfinal DEFLATE blocks produce no header bytes. They
        # must not permit unbounded compressed work for a tiny main section.
        compressed = b"\0\0\0\xff\xff" * 40000 + compressor.compress(manifest) + compressor.flush()
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr("META-INF/MANIFEST.MF", compressed)
        payload = bytearray(output.getvalue())
        central = payload.index(b"PK\x01\x02")
        struct.pack_into("<H", payload, 8, zipfile.ZIP_DEFLATED)
        struct.pack_into("<I", payload, 14, zlib.crc32(manifest))
        struct.pack_into("<I", payload, 22, len(manifest))
        struct.pack_into("<H", payload, central + 10, zipfile.ZIP_DEFLATED)
        struct.pack_into("<I", payload, central + 16, zlib.crc32(manifest))
        struct.pack_into("<I", payload, central + 24, len(manifest))
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            self.assertEqual(archive.read("META-INF/MANIFEST.MF"), manifest)
        self.put(self.library_relative, payload)
        with self.assertRaises(revisions.UnsupportedExecutionRevision) as error:
            self.prepare()
        self.assertEqual(error.exception.reason, "unsupported-jar-manifest")
        self.assert_rolled_back()

    def test_source_replacement_between_stat_and_open_is_detected(self):
        source = self.cache / self.library_relative
        original = os.open
        replaced = False
        def change(path, flags, *args, **kwargs):
            nonlocal replaced
            if Path(path) == source and not replaced:
                replaced = True
                source.rename(source.with_suffix(".previous"))
                source.write_bytes(jar(b"other"))
            return original(path, flags, *args, **kwargs)
        with patch.object(run_manifest.os, "open", side_effect=change), self.assertRaises(ValueError):
            self.prepare()
        self.assertTrue(replaced)
        self.assert_rolled_back()

    def test_cancel_during_copy_removes_only_core_owned_payload(self):
        scope = lifecycle.CancellationScope()
        original = run_manifest._hash_stream
        def cancel(stream, size, maximum, output=None):
            result = original(stream, size, maximum, output)
            if str(getattr(output, "name", "")).endswith(".jar"):
                scope.cancel()
            return result
        with lifecycle.bind(scope), patch.object(run_manifest, "_hash_stream", side_effect=cancel), \
                self.assertRaises(lifecycle.OperationCancelled):
            self.prepare()
        self.assert_rolled_back()

    def test_successful_revision_is_not_deleted_when_launcher_scope_is_cancelled(self):
        scope = lifecycle.CancellationScope()
        with lifecycle.bind(scope):
            revision = self.prepare()
            scope.cancel()
            with self.assertRaises(lifecycle.OperationCancelled):
                revision.verify()
        self.assertTrue((self.directory / revisions.MANIFEST).is_file())
        revision.verify()

    def test_limits_and_disk_failure_leave_no_partial_payload(self):
        for constant, limit in (("MAX_METADATA", 10), ("MAX_FILE", 1), ("MAX_TOTAL", 1), ("MAX_MANIFEST", 1)):
            with self.subTest(constant=constant), patch.object(revisions, constant, limit), self.assertRaises(ValueError):
                self.prepare()
            self.assert_rolled_back()
        with patch.object(revisions.shutil, "disk_usage", return_value=SimpleNamespace(free=0)), self.assertRaises(ValueError):
            self.prepare()
        self.assert_rolled_back()
        original, calls = os.fsync, 0
        def disk_full(descriptor):
            nonlocal calls
            calls += 1
            if calls == 5:  # two metadata files, two JARs, then final revision.json
                raise OSError("disk full")
            return original(descriptor)
        with patch.object(revisions.os, "fsync", side_effect=disk_full), self.assertRaises(OSError):
            self.prepare()
        self.assert_rolled_back()

    def test_late_copy_corruption_is_detected_before_success(self):
        original = revisions._copy
        first = None
        def corrupt(cache, inputs, source, relative, kind, maximum):
            nonlocal first
            result = original(cache, inputs, source, relative, kind, maximum)
            if first is None:
                first = inputs / relative
            else:
                first.write_bytes(jar(b"modified after first copy"))
            return result
        with patch.object(revisions, "_copy", side_effect=corrupt), self.assertRaises(ValueError):
            self.prepare()
        self.assert_rolled_back()

    def test_recheck_rejects_extra_files_hardlinks_and_changed_manifest(self):
        revision = self.prepare()
        extra = self.directory / revisions.INPUTS / "extra.txt"
        extra.write_bytes(b"unexpected")
        with self.assertRaises(ValueError): revision.verify()
        extra.unlink()
        library = self.retained(revision, self.library_relative)
        alias = self.root / "hardlink.jar"
        os.link(library, alias)
        with self.assertRaises(ValueError): revision.verify()
        alias.unlink()
        record = self.directory / revisions.MANIFEST
        raw = record.read_bytes()
        record.write_bytes(raw + b" ")
        with self.assertRaises(ValueError): revision.verify()
        record.write_bytes(raw)
        revision.verify()

    def test_existing_revision_is_never_overwritten(self):
        revision = self.prepare()
        with self.assertRaises(ValueError):
            self.prepare()
        revision.verify()

    def test_redirected_cache_input_is_rejected(self):
        source = self.cache / self.library_relative
        other = self.root / "outside.jar"
        other.write_bytes(source.read_bytes())
        source.unlink()
        try:
            source.symlink_to(other)
        except (OSError, NotImplementedError):
            self.skipTest("Creating symlinks is unavailable on this host")
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertEqual(other.read_bytes(), jar(b"library"))
        self.assert_rolled_back()


if __name__ == "__main__":
    unittest.main()
