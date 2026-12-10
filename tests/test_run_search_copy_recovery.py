"""Deferred selection is durable copy intent, including real process exits."""

import copy
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from launcher import game, lifecycle, run_manifest, run_materialize
from launcher import run_copy_recovery as recovery
from launcher.sessions import WindowStore


PROJECT = Path(__file__).resolve().parents[1]
RUNTIME = {"minecraft": "1.21.1", "loader": "fabric", "loaderVersion": "0.16.14",
           "installedId": "fabric-loader-0.16.14-1.21.1"}
COPY_NAME = "Копия без смены выбора"
CRASH_SCRIPT = r'''
import os, sys
from launcher import run_copy_recovery as recovery
from launcher.sessions import WindowStore

root, snapshot_id, copy_id, boundary = sys.argv[1:]
def checkpoint(name, operation_id):
    if name == boundary and operation_id == copy_id:
        os._exit(87)
recovery._checkpoint = checkpoint
recovery.SnapshotCopies(WindowStore(root)).create(
    snapshot_id, name="Копия без смены выбора", copy_id=copy_id, select_on_commit=False)
raise AssertionError("The requested crash boundary was not reached")
'''


class SearchCopyRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.root = (Path(self.enterContext(tempfile.TemporaryDirectory())) / "Копии с пробелами").resolve()
        self.store = WindowStore(self.root)
        self.original = self.store.create("Исходная сборка", "1.21.1", "fabric")
        self.source = self.store.folder(self.original)
        self.payloads = {"mods/a.jar": b"retained first bytes\n" * 128,
                         "mods/b.jar": b"retained second bytes\n" * 128}
        for relative, payload in self.payloads.items():
            (self.source / relative).write_bytes(payload)
        world = self.source / "saves/Личный мир/level.dat"
        world.parent.mkdir(parents=True)
        world.write_bytes(b"private original world")
        self.snapshot = run_manifest.capture(self.root, self.source, RUNTIME)
        self.service = recovery.SnapshotCopies(self.store)

    def crash(self, boundary):
        copy_id = secrets.token_hex(16)
        command = [sys.executable, "-c", CRASH_SCRIPT, str(self.root), self.snapshot.snapshot_id, copy_id, boundary]
        result = subprocess.run(command, cwd=PROJECT, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        self.assertEqual(result.returncode, 87, result.stderr.decode("utf-8", errors="replace"))
        return copy_id

    def fresh(self):
        self.store = WindowStore(self.root)
        self.service = recovery.SnapshotCopies(self.store)

    def assert_active(self, expected):
        self.assertEqual(self.store.get("active"), expected)
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT value FROM settings WHERE key='active'").fetchone()[0], expected)

    def assert_copy(self, copy_id):
        folder = self.store.folder(copy_id)
        self.assertEqual(self.store.profile(copy_id)["name"], COPY_NAME)
        for relative, expected in self.payloads.items():
            path = folder / relative
            self.assertEqual(path.read_bytes(), expected)
            self.assertEqual(path.stat().st_nlink, 1)
            self.assertFalse(os.path.samestat(path.stat(), (self.source / relative).stat()))
            self.assertEqual((self.source / relative).read_bytes(), expected)
        self.assertEqual({p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()},
                         {*self.payloads, game.STAMP, run_materialize.RECEIPT})
        self.assertEqual((self.source / "saves/Личный мир/level.dat").read_bytes(), b"private original world")
        receipt = json.loads((folder / run_materialize.RECEIPT).read_text("utf-8"))
        self.assertEqual(receipt["snapshotId"], self.snapshot.snapshot_id)
        self.assertFalse(receipt["shareable"])
        self.assertEqual(receipt["compatibility"], "unconfirmed")
        return folder

    def payload(self, copy_id):
        with self.store.connection() as db:
            row = db.execute("SELECT payload FROM snapshot_copy_operations WHERE id=?", (copy_id,)).fetchone()
        return json.loads(row[0])

    def test_default_and_explicit_legacy_selection_keep_v1_payload_and_normal_selection(self):
        reserved = []
        checkpoint = recovery._checkpoint

        def inspect_intent(name, copy_id):
            if name == "reserved":
                reserved.append(self.payload(copy_id))
            return checkpoint(name, copy_id)

        with patch.object(recovery, "_checkpoint", side_effect=inspect_intent):
            first = run_materialize.create_profile(self.store, self.snapshot.snapshot_id, name=COPY_NAME)
            self.assert_active(first["id"])
            self.store.set("active", self.original)
            second = run_materialize.create_profile(self.store, self.snapshot.snapshot_id,
                                                    name=COPY_NAME, select_on_commit=True)
            self.assert_active(second["id"])
        self.assertEqual(len(reserved), 2)
        for value in reserved:
            self.assertEqual(set(value), {"format", "manifest", "snapshotId", "name"})
            self.assertEqual(value["format"], "BlockHarborCopyOperation/1")
        self.assert_copy(first["id"])
        self.assert_copy(second["id"])

    def test_v2_publication_preserves_sql_and_window_selection_without_schema_change(self):
        legacy = self.service.create(self.snapshot.snapshot_id, name=COPY_NAME)
        self.store.set("active", self.original)
        with self.store.connection() as db:
            before_columns = [tuple(row) for row in db.execute("PRAGMA table_info(snapshot_copy_operations)")]
        reserved = []
        checkpoint = recovery._checkpoint

        def inspect_intent(name, copy_id):
            if name == "reserved":
                reserved.append(self.payload(copy_id))
            return checkpoint(name, copy_id)

        with patch.object(recovery, "_checkpoint", side_effect=inspect_intent), \
                patch.object(self.store, "remember", wraps=self.store.remember) as remember, \
                patch.object(game, "install", side_effect=AssertionError("No install")), \
                patch.object(subprocess, "Popen", side_effect=AssertionError("No runtime process")), \
                patch.object(socket.socket, "connect", side_effect=AssertionError("No network")):
            result = run_materialize.create_profile(self.store, self.snapshot.snapshot_id,
                                                    name=COPY_NAME, select_on_commit=False)
        remember.assert_not_called()
        self.assertNotEqual(result["id"], legacy["id"])
        self.assertEqual(len(reserved), 1)
        self.assertEqual(set(reserved[0]), {"format", "manifest", "snapshotId", "name", "selectOnCommit"})
        self.assertEqual(reserved[0]["format"], "BlockHarborCopyOperation/2")
        self.assertIs(reserved[0]["selectOnCommit"], False)
        with self.store.connection() as db:
            self.assertEqual([tuple(row) for row in db.execute("PRAGMA table_info(snapshot_copy_operations)")], before_columns)
        self.assert_copy(result["id"])
        self.assert_active(self.original)

    def test_invalid_selection_policy_is_rejected_before_creating_a_journal_or_copy(self):
        before_profiles = self.store.all()
        before_directories = set(self.store.instances.iterdir())
        for value in (None, 0, 1, "false", [], {}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                run_materialize.create_profile(self.store, self.snapshot.snapshot_id,
                                               name=COPY_NAME, select_on_commit=value)
        with self.store.connection() as db:
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='snapshot_copy_operations'").fetchone())
        self.assertEqual(self.store.all(), before_profiles)
        self.assertEqual(set(self.store.instances.iterdir()), before_directories)
        self.assert_active(self.original)

    def test_real_crashes_preserve_deferred_selection_on_resume_and_committed_replay(self):
        for boundary in ("reserved", "file-copied", "committed"):
            with self.subTest(boundary=boundary):
                copy_id = self.crash(boundary)
                self.fresh()
                self.assert_active(self.original)
                newer = self.store.create("Новый выбор после сбоя", "1.21.1", "fabric")
                self.store.set("active", newer)
                if boundary != "committed":
                    intent = self.payload(copy_id)
                    self.assertEqual(intent["format"], "BlockHarborCopyOperation/2")
                    self.assertIs(intent["selectOnCommit"], False)
                    self.assertTrue(any(row["id"] == copy_id for row in self.service.state()["items"]))
                before_count = len(self.store.all())
                with patch.object(self.store, "remember", wraps=self.store.remember) as remember, \
                        patch.object(game, "install", side_effect=AssertionError("Recovery must not install")), \
                        patch.object(subprocess, "Popen", side_effect=AssertionError("Recovery must not launch")), \
                        patch.object(socket.socket, "connect", side_effect=AssertionError("Recovery must remain local")):
                    result = self.service.resume(copy_id)
                    again = self.service.resume(copy_id)
                remember.assert_not_called()
                self.assertEqual({key: value for key, value in result.items() if key != "inputSources"}, again)
                self.assertNotIn("inputSources", again)
                if boundary == "committed":
                    self.assertNotIn("inputSources", result)
                else:
                    existing = int(boundary == "file-copied")
                    self.assertEqual(result["inputSources"], {
                        "format": "BlockHarborCopyInputs/1", "cacheFiles": len(self.payloads) - existing,
                        "localFiles": 0, "existingFiles": existing})
                self.assertEqual(result["id"], copy_id)
                self.assertEqual(len(self.store.all()), before_count + (boundary != "committed"))
                self.assert_copy(copy_id)
                self.assert_active(newer)
                self.assertEqual(self.service.state()["items"], [])
                self.store.set("active", self.original)

    def test_cancel_after_real_crash_does_not_select_or_revive_the_copy(self):
        copy_id = self.crash("file-copied")
        self.fresh()
        profiles = self.store.all()
        self.service.request_cancel(copy_id)
        self.fresh()
        with self.assertRaises(lifecycle.OperationCancelled):
            self.service.resume(copy_id)
        result = self.service.discard(copy_id)
        self.assertTrue(result["cancelled"], result)
        self.assertFalse(result["retained"], result)
        self.assertEqual(self.service.discard(copy_id), result)
        with self.assertRaises(lifecycle.OperationCancelled):
            self.service.resume(copy_id)
        self.assertEqual(self.store.all(), profiles)
        self.assertFalse((self.store.instances / copy_id).exists())
        self.assertEqual((self.source / "saves/Личный мир/level.dat").read_bytes(), b"private original world")
        self.assert_active(self.original)

    def test_malformed_v2_intent_never_falls_back_to_legacy_selection_and_preserves_ambiguous_files(self):
        copy_id = self.crash("file-copied")
        self.fresh()
        base = self.payload(copy_id)
        folder = self.store.instances / copy_id
        files = {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}
        profiles = self.store.all()
        invalid = []
        for selection in (True, 0, 1, None, "false"):
            value = copy.deepcopy(base)
            value["selectOnCommit"] = selection
            invalid.append(value)
        value = copy.deepcopy(base)
        value.pop("selectOnCommit")
        invalid.append(value)
        value = copy.deepcopy(base)
        value["format"] = "BlockHarborCopyOperation/1"
        invalid.append(value)
        value = copy.deepcopy(base)
        value["extra"] = "unrecognized intent"
        invalid.append(value)
        value = copy.deepcopy(base)
        value["format"] = "BlockHarborCopyOperation/3"
        invalid.append(value)
        for value in invalid:
            with self.subTest(value=value):
                with self.store.connection() as db:
                    db.execute("UPDATE snapshot_copy_operations SET payload=? WHERE id=?", (json.dumps(value), copy_id))
                with self.assertRaises(recovery.CopyConflict):
                    self.service.resume(copy_id)
                self.assertEqual(self.store.all(), profiles)
                self.assertEqual({p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}, files)
                self.assert_active(self.original)
        result = self.service.discard(copy_id)
        self.assertTrue(result["cancelled"], result)
        self.assertTrue(result["retained"], result)
        self.assertEqual({p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}, files)
        self.assertEqual(self.store.all(), profiles)
        self.assert_active(self.original)


if __name__ == "__main__":
    unittest.main()
