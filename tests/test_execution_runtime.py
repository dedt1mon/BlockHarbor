"""Complete Java image integration into retained NeoForge inputs, without a JVM."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from execution_java_fixture import PAYLOADS, mock_image, write_image
from test_execution_neoforge import write_fixture
from launcher import execution_java as java, execution_neoforge as neo
from launcher import execution_revision as revisions, game, lifecycle


class ManagedJavaRevisionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cache = self.root / "cache"
        self.directory = self.root / "revision"
        self.directory.mkdir()
        self.owner = self.directory / "owner.json"
        self.owner.write_bytes(b"owned by lifecycle")
        write_fixture(self.cache)
        self.spec = write_image(self.cache)
        self.enterContext(mock_image(self.spec))
        self.java = str(self.cache / java.ROOT / java.EXECUTABLE)
        self.instance = self.root / "instance"

    def command(self, frozen):
        return game._execution_command(neo.RUNTIME["installedId"], self.cache, frozen, {
            "username": "PrivatePlayer", "uuid": "0" * 32, "token": "PrivateToken",
            "executablePath": self.java, "gameDirectory": str(self.instance),
            "nativesDirectory": str(self.instance / "native-launch"), "jvmArguments": ["-Xmx256M"],
            "enableLoggingConfig": True,
        })

    def prepare(self, *, directory=None, managed_java=True):
        return revisions.prepare(directory or self.directory, self.cache, self.command,
                                 runtime=dict(neo.RUNTIME), environment={}, managed_java=managed_java)

    def assert_rollback(self):
        self.assertEqual(set(self.directory.iterdir()), {self.owner})
        self.assertEqual(self.owner.read_bytes(), b"owned by lifecycle")

    def test_complete_image_rebases_selected_java_after_loader_plan(self):
        revision = self.prepare()
        body = revision.manifest
        self.assertTrue(revision.runtime_image)
        self.assertEqual(revision.command[0], str(self.directory / "inputs/r/bin/java.exe"))
        self.assertEqual(body["scope"], "independent-classpath-and-java")
        self.assertEqual(body["coverage"]["java"], "independent-managed-image")
        self.assertEqual(body["javaRuntime"]["fileCount"], len(PAYLOADS))
        self.assertEqual(body["javaRuntime"]["version"], java.VERSION)
        self.assertFalse(body["coverage"]["complete"])
        self.assertFalse(body["shareable"])
        self.assertEqual(body["compatibility"], "unconfirmed")
        rows = [row for row in body["files"] if row["kind"] == "java-runtime"]
        self.assertEqual({row["path"] for row in rows}, {"r/" + name for name in PAYLOADS})
        for row in rows:
            source = self.cache / row["sourcePath"]
            target = self.directory / "inputs" / row["path"]
            self.assertEqual(source.read_bytes(), target.read_bytes())
            self.assertFalse(os.path.samestat(source.stat(), target.stat()))
            self.assertEqual(target.stat().st_nlink, 1)
        raw = json.dumps(body)
        for private in (str(self.root), "PrivatePlayer", "PrivateToken", java.MARKER):
            self.assertNotIn(private, raw)
        self.assertEqual(revision.command[revision.command.index("--gameDir") + 1], str(self.instance))
        revision.verify()

    def test_two_images_survive_source_removal_and_do_not_share_writable_files(self):
        first = self.prepare()
        second_directory = self.root / "other"
        second_directory.mkdir()
        second = self.prepare(directory=second_directory)
        self.assertEqual(first.revision_id, second.revision_id)
        shutil.rmtree(self.cache / java.ROOT)
        first.verify()
        second.verify()
        a, b = (item.directory / "inputs/r/bin/server/jvm.dll" for item in (first, second))
        self.assertFalse(os.path.samestat(a.stat(), b.stat()))
        before = a.stat()
        a.write_bytes(b"!" * before.st_size)
        os.utime(a, ns=(before.st_atime_ns, before.st_mtime_ns))
        with self.assertRaises(ValueError):
            first.verify()
        second.verify()
        self.assertEqual(b.read_bytes(), PAYLOADS["bin/server/jvm.dll"])

    def test_same_size_source_dll_change_is_not_downgraded_to_external_java(self):
        dll = self.cache / java.ROOT / "bin/server/jvm.dll"
        before = dll.stat()
        dll.write_bytes(b"!" * before.st_size)
        os.utime(dll, ns=(before.st_atime_ns, before.st_mtime_ns))
        with self.assertRaises(ValueError) as caught:
            self.prepare()
        self.assertNotIsInstance(caught.exception, revisions.UnsupportedExecutionRevision)
        self.assert_rollback()

    def test_new_source_file_during_copy_invalidates_the_complete_image(self):
        copy_file = revisions._copy
        changed = False
        def copy(*args, **kwargs):
            nonlocal changed
            row = copy_file(*args, **kwargs)
            if row["kind"] == "java-runtime" and not changed:
                changed = True
                (self.cache / java.ROOT / "extra.bin").write_bytes(b"unreviewed")
            return row
        with patch.object(revisions, "_copy", side_effect=copy), self.assertRaises(ValueError):
            self.prepare()
        self.assertTrue(changed)
        self.assert_rollback()

    def test_cancellation_during_runtime_copy_rolls_back_only_its_inputs(self):
        copy_file = revisions._copy
        scope = lifecycle.CancellationScope()
        def copy(*args, **kwargs):
            row = copy_file(*args, **kwargs)
            if row["kind"] == "java-runtime":
                scope.cancel()
            return row
        with lifecycle.bind(scope), patch.object(revisions, "_copy", side_effect=copy), \
                self.assertRaises(lifecycle.OperationCancelled):
            self.prepare()
        self.assert_rollback()
        self.assertEqual((self.cache / java.ROOT / java.EXECUTABLE).read_bytes(), PAYLOADS[java.EXECUTABLE])

    def test_java_entries_participate_in_aggregate_revision_limits(self):
        baseline = self.root / "baseline"
        baseline.mkdir()
        count = len(self.prepare(directory=baseline, managed_java=False).manifest["files"])
        with patch.object(revisions, "MAX_FILES", count), self.assertRaisesRegex(ValueError, "много файлов"):
            self.prepare()
        self.assert_rollback()

    def test_another_valid_managed_version_keeps_library_revision_without_java_claim(self):
        (self.cache / java.MARKER).write_text("21.0.14-1", encoding="ascii")
        revision = self.prepare()
        self.assertFalse(revision.runtime_image)
        self.assertEqual(revision.command[0], self.java)
        self.assertEqual(revision.manifest["coverage"]["java"], "external")
        self.assertNotIn("javaRuntime", revision.manifest)
        self.assertFalse(any(row["kind"] == "java-runtime" for row in revision.manifest["files"]))

    def test_explicit_opt_out_never_reads_the_managed_java_catalog(self):
        with patch.object(java, "plan", side_effect=AssertionError("Explicit Java must stay external")):
            revision = self.prepare(managed_java=False)
        self.assertFalse(revision.runtime_image)
        self.assertEqual(revision.command[0], self.java)

    def test_missing_marker_at_managed_selection_stops_without_fallback(self):
        (self.cache / java.MARKER).unlink()
        with self.assertRaises(ValueError) as caught:
            self.prepare()
        self.assertNotIsInstance(caught.exception, revisions.UnsupportedExecutionRevision)
        self.assert_rollback()

    def test_non_boolean_managed_selection_is_rejected_before_creating_inputs(self):
        for value in (None, 1, "true"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.prepare(managed_java=value)
            self.assert_rollback()


if __name__ == "__main__":
    unittest.main()
