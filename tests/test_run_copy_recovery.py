"""Interrupted snapshot copies survive real exits without publishing partial builds."""

from __future__ import annotations

import json
import itertools
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from launcher import game, lifecycle, run_manifest, run_materialize
from launcher import run_copy_recovery as recovery
from launcher.store import Store


PROJECT = Path(__file__).resolve().parents[1]
RUNTIME = {"minecraft": "1.21.1", "loader": "fabric", "loaderVersion": "0.16.14",
           "installedId": "fabric-loader-0.16.14-1.21.1"}
COPY_NAME = "Восстановленная копия"
EXIT_CODE = 87


# Every interruption happens in another interpreter and skips finally/rollback.
# The same boundaries run on Windows and Linux; no timing-dependent kill is used.
CRASH_SCRIPT = r'''
import os, sys
from pathlib import Path
from launcher import game, run_copy_recovery as recovery, run_manifest, run_materialize
from launcher.store import Store

root, snapshot_id, copy_id, boundary, action = sys.argv[1:]
service = recovery.SnapshotCopies(Store(root))
original_checkpoint = recovery._checkpoint

def checkpoint(name, operation_id):
    if name == boundary and operation_id == copy_id:
        os._exit(87)
    return original_checkpoint(name, operation_id)

recovery._checkpoint = checkpoint
if boundary == "partial-payload":
    original_read = run_manifest._read_file
    class PartialOutput:
        def __init__(self, output):
            self.output = output
        def write(self, data):
            self.output.write(data[:min(113, len(data))])
            self.output.flush()
            os.fsync(self.output.fileno())
            os._exit(87)
    def partial_read(path, *, output=None, **kwargs):
        if output is not None and Path(path).parent.name == "sha256" and Path(path).parent.parent.name == "objects":
            output = PartialOutput(output)
        return original_read(path, output=output, **kwargs)
    run_manifest._read_file = partial_read
elif boundary in {"partial-stamp", "partial-receipt"}:
    selected = game.STAMP if boundary == "partial-stamp" else run_materialize.RECEIPT
    original_open = Path.open
    class PartialRecord:
        def __init__(self, output):
            self.output = output
        def __enter__(self):
            self.output.__enter__()
            return self
        def __exit__(self, *args):
            return self.output.__exit__(*args)
        def fileno(self):
            return self.output.fileno()
        def write(self, data):
            self.output.write(data[:17])
            self.output.flush()
            os.fsync(self.output.fileno())
            os._exit(87)
    def partial_open(path, mode="r", *args, **kwargs):
        output = original_open(path, mode, *args, **kwargs)
        if mode == "xb" and path.name == selected and path.parent.name == copy_id:
            return PartialRecord(output)
        return output
    Path.open = partial_open

if action == "create":
    service.create(snapshot_id, name="Восстановленная копия", copy_id=copy_id)
elif action == "resume":
    service.resume(copy_id)
elif action == "discard":
    service.discard(copy_id)
elif action == "request-cancel":
    service.request_cancel(copy_id)
else:
    raise AssertionError("Unknown fixture action")
raise AssertionError("The requested crash boundary was not reached: " + boundary)
'''


def crash_copy(root, snapshot_id, copy_id, boundary, *, action="create", popen=subprocess.Popen):
    command = [sys.executable, "-c", CRASH_SCRIPT, str(root), snapshot_id, copy_id, boundary, action]
    process = popen(command, cwd=PROJECT, stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        stdout, stderr = process.communicate(timeout=30)
    except BaseException:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=5)
        raise
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


class SnapshotCopyRecoveryTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.root = (Path(temporary) / "Данные с пробелами").resolve()
        self.store = Store(self.root)
        self.original = self.store.create("Исходная сборка", "1.21.1", "fabric")
        self.source = self.store.folder(self.original)
        self.payloads = {"mods/a.jar": b"first retained input\n" * 4096,
                         "mods/b.jar": b"second retained input\n" * 4096}
        for relative, content in self.payloads.items():
            (self.source / relative).write_bytes(content)
        world = self.source / "saves/Мир/level.dat"
        world.parent.mkdir(parents=True)
        world.write_bytes(b"private world must survive")
        self.store.set("nickname", "PrivatePlayer")
        self.store.set("performanceMemory:" + self.original, "4096")
        self.snapshot = run_manifest.capture(self.root, self.source, RUNTIME)
        self.before_profiles = self.store.all()
        self.service = recovery.SnapshotCopies(self.store)

    def crash(self, boundary, *, copy_id=None, action="create"):
        copy_id = copy_id or secrets.token_hex(16)
        result = crash_copy(self.root, self.snapshot.snapshot_id, copy_id, boundary, action=action)
        self.assertEqual(result.returncode, EXIT_CODE, result.stderr.decode("utf-8", errors="replace"))
        return copy_id

    def fresh(self):
        self.store = Store(self.root)
        self.service = recovery.SnapshotCopies(self.store)
        return self.service

    def row(self, copy_id):
        state = self.service.state()
        self.assertEqual(state["format"], "BlockHarborPendingCopies/1")
        rows = [row for row in state["items"] if row["id"] == copy_id]
        self.assertEqual(len(rows), 1, state)
        return rows[0]

    def copy_folder(self):
        folders = [path for path in self.store.instances.iterdir() if path.name != self.original]
        self.assertEqual(len(folders), 1, folders)
        return folders[0]

    def assert_original(self):
        self.assertEqual(self.store.profile(self.original), self.before_profiles[0])
        self.assertEqual((self.source / "saves/Мир/level.dat").read_bytes(), b"private world must survive")
        self.assertEqual(self.store.get("nickname"), "PrivatePlayer")
        self.assertEqual(self.store.get("performanceMemory:" + self.original), "4096")

    def assert_unpublished(self):
        self.assert_original()
        self.assertEqual(self.store.all(), self.before_profiles)
        self.assertEqual(self.store.get("active"), self.original)

    def assert_complete(self, result):
        self.assert_original()
        profile = self.store.profile(result["id"])
        self.assertEqual((profile["name"], profile["version"], profile["loader"]),
                         (COPY_NAME, "1.21.1", "fabric"))
        self.assertEqual(result["snapshotId"], self.snapshot.snapshot_id)
        self.assertEqual(result["fileCount"], len(self.payloads))
        self.assertEqual(result["byteCount"], sum(map(len, self.payloads.values())))
        folder = self.store.folder(result["id"])
        for relative, content in self.payloads.items():
            copied = folder / relative
            self.assertEqual(copied.read_bytes(), content)
            self.assertEqual(copied.stat().st_nlink, 1)
            source = self.source / relative
            if source.exists():
                self.assertFalse(os.path.samestat(copied.stat(), source.stat()))
        self.assertFalse((folder / "saves").exists())
        self.assertFalse((folder / "options.txt").exists())
        receipt = json.loads((folder / run_materialize.RECEIPT).read_text("utf-8"))
        self.assertEqual(receipt, {"format": run_materialize.FORMAT, "snapshotId": self.snapshot.snapshot_id,
                                  "scope": "selected-inputs", "compatibility": "unconfirmed", "shareable": False})
        self.assertEqual(game._record(folder), {"version": "1.21.1", "loader": "fabric", "loader_version": "0.16.14"})
        self.assertEqual(len(self.store.all()), 2)
        return folder

    def require_symlinks(self):
        probe = self.root / "symlink-probe"
        try:
            probe.symlink_to(self.source, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("Creating symlinks is unavailable on this host")
        probe.unlink()

    def test_real_crash_boundaries_resume_one_verified_profile(self):
        # Each iteration uses a fresh operation and removes only a completed
        # fixture profile through the normal Store API before the next crash.
        for boundary in ("reserved", "directory-bound", "file-opened", "file-copied", "verified", "before-commit"):
            with self.subTest(boundary=boundary):
                copy_id = self.crash(boundary)
                self.fresh()
                self.assert_unpublished()
                row = self.row(copy_id)
                self.assertTrue(row["canResume"], row)
                self.assertEqual(row["snapshotId"], self.snapshot.snapshot_id)
                result = self.service.resume(copy_id)
                self.assert_complete(result)
                self.assertEqual(self.service.state()["items"], [])
                self.store.move_profile(result["id"])
                self.store.purge_profile(result["id"])
                self.store.set("active", self.original)

    def test_partial_owned_payload_is_recovered_from_fully_checked_retained_bytes(self):
        copy_id = self.crash("partial-payload")
        partial = self.copy_folder() / "mods/a.jar"
        self.assertEqual(partial.read_bytes(), self.payloads["mods/a.jar"][:113])
        for relative in self.payloads:
            (self.source / relative).unlink()
        self.fresh()
        with patch.object(socket, "create_connection", side_effect=AssertionError("No network recovery")), \
                patch.object(socket.socket, "connect", side_effect=AssertionError("No network recovery")), \
                patch.object(game, "install", side_effect=AssertionError("No runtime installation")), \
                patch.object(subprocess, "Popen", side_effect=AssertionError("No Java or helper launch")):
            result = self.service.resume(copy_id)
        self.assert_complete(result)

    def test_real_crash_mid_generated_metadata_recovers_durably_owned_prefix(self):
        records = run_materialize._records(self.snapshot.manifest, self.snapshot.snapshot_id)
        for boundary, relative in (("partial-stamp", game.STAMP),
                                   ("partial-receipt", run_materialize.RECEIPT)):
            with self.subTest(record=relative):
                copy_id = self.crash(boundary)
                partial = self.copy_folder() / relative
                expected = run_materialize._record_bytes(records[relative])
                self.assertGreater(len(expected), 17)
                self.assertEqual(partial.read_bytes(), expected[:17])
                self.fresh()
                self.assert_unpublished()
                result = self.service.resume(copy_id)
                self.assert_complete(result)
                self.assertEqual(partial.read_bytes(), expected)
                self.assertEqual(self.service.state()["items"], [])
                self.store.move_profile(result["id"])
                self.store.purge_profile(result["id"])
                self.store.set("active", self.original)

    def test_unbound_directory_after_crash_is_preserved_instead_of_adopted(self):
        copy_id = self.crash("directory-created")
        folder = self.copy_folder()
        sentinel = folder / "manual.txt"
        sentinel.write_bytes(b"unbound directory is not proved owned")
        self.fresh()
        with self.assertRaises((OSError, ValueError)):
            self.service.resume(copy_id)
        result = self.service.discard(copy_id)
        self.assertTrue(result["retained"], result)
        self.assertTrue(result["cancelled"], result)
        self.assertEqual(sentinel.read_bytes(), b"unbound directory is not proved owned")
        self.assert_unpublished()

    def test_commit_survives_crash_without_duplicate_or_active_selection_replay(self):
        copy_id = self.crash("committed")
        self.fresh()
        profiles = [row for row in self.store.all() if row["id"] != self.original]
        self.assertEqual(len(profiles), 1)
        copied_id = profiles[0]["id"]
        self.store.set("active", self.original)
        before = (self.store.folder(copied_id) / "mods/a.jar").read_bytes()
        for _ in range(2):
            state = self.service.recover_pending()
            self.assertEqual(state["items"], [])
        self.assertEqual(self.store.get("active"), self.original)
        self.assertEqual((self.store.folder(copied_id) / "mods/a.jar").read_bytes(), before)
        self.assertEqual(len(self.store.all()), 2)
        result = self.service.discard(copy_id)
        self.assertFalse(result["cancelled"], result)
        self.assertEqual(result.get("createdProfile"), copied_id)

    def test_committed_receipt_never_inspects_or_resurrects_later_deleted_profile(self):
        copy_id = self.crash("committed")
        self.fresh()
        copied_id, = [row["id"] for row in self.store.all() if row["id"] != self.original]
        self.store.move_profile(copied_id)
        self.store.purge_profile(copied_id)
        with patch.object(run_manifest, "_read_file", side_effect=AssertionError("Committed profile is now independent")):
            self.assertEqual(self.service.recover_pending()["items"], [])
            result = self.service.discard(copy_id)
        self.assertFalse(result["cancelled"], result)
        self.assertFalse((self.store.instances / copied_id).exists())
        self.assert_unpublished()

    def test_lost_commit_acknowledgement_is_resolved_using_a_fresh_receipt_read(self):
        copy_id = secrets.token_hex(16)
        connection = self.store.connection
        interrupted = []

        @contextmanager
        def uncertain_connection():
            with connection() as db:
                yield db
                publishing = not interrupted and db.execute(
                    "SELECT 1 FROM profiles WHERE id=?", (copy_id,),
                ).fetchone() is not None
            # The real SQLite context has successfully committed and closed.
            # Only delivery of its acknowledgement is lost to the caller.
            if publishing:
                interrupted.append(copy_id)
                raise OSError("lost acknowledgement after durable commit")

        with patch.object(self.store, "connection", side_effect=uncertain_connection):
            result = self.service.create(self.snapshot.snapshot_id, name=COPY_NAME, copy_id=copy_id)
        self.assertEqual(interrupted, [copy_id])
        self.assert_complete(result)
        self.assertEqual(self.store.get("active"), copy_id)
        self.assertEqual(self.service.state()["items"], [])

    def test_lost_commit_ack_and_unavailable_receipt_reads_preserve_committed_profile(self):
        copy_id = secrets.token_hex(16)
        connection = self.store.connection
        committed = False
        unavailable_reads = []

        @contextmanager
        def uncertain_connection():
            nonlocal committed
            if committed:
                unavailable_reads.append(True)
                raise OSError("receipt database temporarily unavailable")
            with connection() as db:
                yield db
                publishing = db.execute("SELECT 1 FROM profiles WHERE id=?", (copy_id,)).fetchone() is not None
            if publishing:
                committed = True
                raise OSError("lost acknowledgement after durable commit")

        with patch.object(self.store, "connection", side_effect=uncertain_connection), self.assertRaises(OSError):
            self.service.create(self.snapshot.snapshot_id, name=COPY_NAME, copy_id=copy_id)
        self.assertTrue(committed)
        # Both the publication and outer exception handlers attempted a fresh
        # receipt read. Neither can infer permission to clean up from failure.
        self.assertGreaterEqual(len(unavailable_reads), 2)
        self.assertEqual(len(self.store.all()), 2)
        self.assertEqual(self.store.get("active"), copy_id)
        self.assertEqual((self.store.instances / copy_id / "mods/a.jar").read_bytes(), self.payloads["mods/a.jar"])
        self.fresh()
        self.assert_complete(self.service.resume(copy_id))
        result = self.service.discard(copy_id)
        self.assertFalse(result["cancelled"], result)
        self.assertEqual(result["createdProfile"], copy_id)
        self.assertEqual(self.service.state()["items"], [])

    def test_second_real_crash_while_resuming_keeps_one_operation(self):
        copy_id = self.crash("file-opened")
        self.crash("file-copied", copy_id=copy_id, action="resume")
        self.fresh()
        self.assertEqual(len(self.service.state()["items"]), 1)
        self.assert_complete(self.service.resume(copy_id))
        self.assertEqual(self.service.state()["items"], [])

    def test_durable_cancel_before_reservation_prevents_late_creation(self):
        copy_id = secrets.token_hex(16)
        self.service.request_cancel(copy_id)
        self.fresh()
        with self.assertRaises((lifecycle.OperationCancelled, ValueError)):
            self.service.create(self.snapshot.snapshot_id, name=COPY_NAME, copy_id=copy_id)
        self.assert_unpublished()
        self.assertEqual({p.name for p in self.store.instances.iterdir()}, {self.original})

    def test_existing_intent_can_cancel_when_pre_reservation_tombstone_quota_is_full(self):
        copy_id = self.crash("reserved", copy_id="e" * 32)
        created = time.time()
        with self.store.connection() as db:
            db.executemany("INSERT INTO snapshot_copy_cancellations VALUES(?,?)",
                           [(f"{index:032x}", created) for index in range(4096)])
        result = self.service.request_cancel(copy_id)
        self.assertTrue(result["cancelRequested"], result)
        self.assertFalse(result["committed"])
        self.fresh()
        pending = self.row(copy_id)
        self.assertEqual(pending["state"], "cancelling")
        self.assertFalse(pending["canResume"])
        with self.assertRaises(lifecycle.OperationCancelled):
            self.service.resume(copy_id)
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM snapshot_copy_cancellations").fetchone()[0], 4096)
        # Cancellation of this reserved intent must not consume or bypass the
        # bounded queue reserved for workers which have not yet started.
        with self.assertRaises(ValueError):
            self.service.request_cancel("f" * 32)
        result = self.service.discard(copy_id)
        self.assertTrue(result["cancelled"], result)
        self.assertFalse(result["retained"], result)
        self.assert_unpublished()
        self.assertEqual({p.name for p in self.store.instances.iterdir()}, {self.original})

    def test_cancel_request_survives_crash_and_never_turns_into_resume(self):
        copy_id = self.crash("file-copied")
        self.crash("cancel-requested", copy_id=copy_id, action="request-cancel")
        self.fresh()
        with self.assertRaises((lifecycle.OperationCancelled, ValueError)):
            self.service.resume(copy_id)
        result = self.service.discard(copy_id)
        self.assertTrue(result["cancelled"], result)
        self.assertFalse(result["retained"], result)
        self.assert_unpublished()
        self.assertEqual({p.name for p in self.store.instances.iterdir()}, {self.original})

    def test_real_crash_during_cancel_retries_remaining_owned_files(self):
        copy_id = self.crash("verified")
        self.crash("file-removed", copy_id=copy_id, action="discard")
        self.fresh()
        self.assert_unpublished()
        result = self.service.discard(copy_id)
        self.assertTrue(result["cancelled"], result)
        self.assertFalse(result["retained"], result)
        self.assertEqual(self.service.state()["items"], [])
        self.assertEqual({p.name for p in self.store.instances.iterdir()}, {self.original})

    def test_bounded_cancel_cleanup_leaves_durable_work_for_explicit_discard(self):
        self.payloads["mods/a.jar"] = b"a" * (33 * 1024**2)
        (self.source / "mods/a.jar").write_bytes(self.payloads["mods/a.jar"])
        self.snapshot = run_manifest.capture(self.root, self.source, RUNTIME)
        copy_id = secrets.token_hex(16)
        scope = lifecycle.CancellationScope()
        cancelled = []

        def cancel_after_large_file(name, operation_id):
            if name == "file-copied" and operation_id == copy_id and not cancelled:
                cancelled.append(operation_id)
                scope.cancel()

        with patch.object(recovery, "_checkpoint", side_effect=cancel_after_large_file), \
                lifecycle.bind(scope), self.assertRaises(lifecycle.OperationCancelled):
            self.service.create(self.snapshot.snapshot_id, name=COPY_NAME, copy_id=copy_id)
        self.assertEqual(cancelled, [copy_id])
        self.fresh()
        pending = self.row(copy_id)
        self.assertEqual(pending["state"], "cancelling")
        self.assertFalse(pending["canResume"])
        self.assertTrue(pending["canCancel"])
        partial = self.store.instances / copy_id / "mods/a.jar"
        self.assertEqual(partial.stat().st_size, len(self.payloads["mods/a.jar"]))
        self.assert_unpublished()
        with self.assertRaises(lifecycle.OperationCancelled):
            self.service.resume(copy_id)
        result = self.service.discard(copy_id)
        self.assertTrue(result["cancelled"], result)
        self.assertFalse(result["retained"], result)
        self.assertEqual(self.service.state()["items"], [])
        self.assertEqual({p.name for p in self.store.instances.iterdir()}, {self.original})

    def test_cancelled_terminal_record_is_idempotent_after_real_crash(self):
        copy_id = self.crash("file-copied")
        self.crash("cancelled", copy_id=copy_id, action="discard")
        self.fresh()
        for _ in range(2):
            result = self.service.discard(copy_id)
            self.assertTrue(result["cancelled"], result)
            self.assertFalse(result["retained"], result)
        self.assertEqual(self.service.state()["items"], [])
        self.assert_unpublished()

    def test_same_size_edit_with_restored_mtime_is_preserved_on_resume_and_discard(self):
        copy_id = self.crash("file-copied")
        file = self.copy_folder() / "mods/a.jar"
        before = file.stat()
        changed = b"x" * len(self.payloads["mods/a.jar"])
        file.write_bytes(changed)
        os.utime(file, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.fresh()
        with self.assertRaises((OSError, ValueError)):
            self.service.resume(copy_id)
        result = self.service.discard(copy_id)
        self.assertTrue(result["retained"], result)
        self.assertTrue(result["cancelled"], result)
        self.assertEqual(file.read_bytes(), changed)
        self.assert_unpublished()

    def test_identical_bytes_in_a_replaced_inode_are_not_owned_cleanup(self):
        copy_id = self.crash("file-copied")
        file = self.copy_folder() / "mods/a.jar"
        identity = file.stat()
        replacement = self.root / "replacement.jar"
        replacement.write_bytes(file.read_bytes())
        os.replace(replacement, file)
        self.assertFalse(os.path.samestat(identity, file.stat()))
        self.fresh()
        with self.assertRaises((OSError, ValueError)):
            self.service.resume(copy_id)
        result = self.service.discard(copy_id)
        self.assertTrue(result["retained"], result)
        self.assertEqual(file.read_bytes(), self.payloads["mods/a.jar"])
        self.assert_unpublished()

    def test_extra_user_file_is_preserved_when_unfinished_copy_is_cancelled(self):
        copy_id = self.crash("verified")
        folder = self.copy_folder()
        sentinel = folder / "my-note.txt"
        sentinel.write_bytes(b"user added this after the crash")
        self.fresh()
        with self.assertRaises((OSError, ValueError)):
            self.service.resume(copy_id)
        result = self.service.discard(copy_id)
        self.assertTrue(result["retained"], result)
        self.assertEqual(sentinel.read_bytes(), b"user added this after the crash")
        self.assert_unpublished()

    def test_hardlinked_copy_file_cannot_be_changed_or_removed_by_recovery(self):
        copy_id = self.crash("file-copied")
        file = self.copy_folder() / "mods/a.jar"
        outside = self.root / "manual-hardlink.jar"
        os.link(file, outside)
        self.fresh()
        with self.assertRaises((OSError, ValueError)):
            self.service.resume(copy_id)
        result = self.service.discard(copy_id)
        self.assertTrue(result["retained"], result)
        self.assertTrue(file.exists())
        self.assertEqual(outside.read_bytes(), self.payloads["mods/a.jar"])
        self.assert_unpublished()

    def test_redirected_copy_directory_preserves_external_files(self):
        self.require_symlinks()
        copy_id = self.crash("file-copied")
        folder = self.copy_folder()
        retained = self.root / "retained-original-copy"
        folder.rename(retained)
        outside = self.root / "external"
        outside.mkdir()
        sentinel = outside / "important.txt"
        sentinel.write_bytes(b"outside files must stay")
        folder.symlink_to(outside, target_is_directory=True)
        self.fresh()
        with self.assertRaises((OSError, ValueError)):
            self.service.resume(copy_id)
        result = self.service.discard(copy_id)
        self.assertTrue(result["retained"], result)
        self.assertTrue(folder.is_symlink())
        self.assertEqual(sentinel.read_bytes(), b"outside files must stay")
        self.assertEqual((retained / "mods/a.jar").read_bytes(), self.payloads["mods/a.jar"])
        self.assert_unpublished()

    def test_corrupt_cas_tail_does_not_authorize_replacing_a_valid_partial_prefix(self):
        copy_id = self.crash("partial-payload")
        partial = self.copy_folder() / "mods/a.jar"
        before = partial.read_bytes()
        entry = self.snapshot.manifest["files"][0]
        cached = run_manifest.verified_object(self.root, entry)
        payload = cached.read_bytes()
        cached.write_bytes(payload[:-1] + bytes([payload[-1] ^ 1]))
        self.fresh()
        with self.assertRaises((OSError, ValueError)):
            self.service.resume(copy_id)
        self.assertEqual(partial.read_bytes(), before)
        self.assert_unpublished()

    def test_modified_partial_prefix_is_preserved_instead_of_overwritten_or_deleted(self):
        copy_id = self.crash("partial-payload")
        partial = self.copy_folder() / "mods/a.jar"
        changed = b"x" * partial.stat().st_size
        partial.write_bytes(changed)
        self.fresh()
        with self.assertRaises((OSError, ValueError)):
            self.service.resume(copy_id)
        result = self.service.discard(copy_id)
        self.assertTrue(result["retained"], result)
        self.assertEqual(partial.read_bytes(), changed)
        self.assert_unpublished()

    def test_missing_remaining_cas_without_idle_donors_never_publishes_partial_profile(self):
        copy_id = self.crash("file-copied")
        cached = run_manifest.verified_object(self.root, self.snapshot.manifest["files"][1])
        cached.unlink()
        self.fresh()
        with self.assertRaises((OSError, ValueError)):
            recovery.SnapshotCopies(self.store, busy=lambda _profile_id: True).resume(copy_id)
        self.assert_unpublished()
        self.assertEqual((self.copy_folder() / "mods/a.jar").read_bytes(), self.payloads["mods/a.jar"])

    def test_public_state_is_small_read_only_metadata_without_private_paths(self):
        copy_id = self.crash("file-copied")
        folder = self.copy_folder()
        file = folder / "mods/a.jar"
        before = file.read_bytes()
        with patch.object(run_manifest, "_read_file", side_effect=AssertionError("Polling must not hash payload")), \
                patch.object(run_manifest, "read_manifest", side_effect=AssertionError("Polling must not read the manifest")):
            state = self.fresh().state()
        self.assertEqual(state["format"], "BlockHarborPendingCopies/1")
        row, = state["items"]
        self.assertEqual(row["id"], copy_id)
        self.assertEqual(row["name"], COPY_NAME)
        self.assertEqual(row["snapshotId"], self.snapshot.snapshot_id)
        self.assertEqual(row["fileCount"], len(self.payloads))
        self.assertEqual(row["byteCount"], sum(map(len, self.payloads.values())))
        raw = json.dumps(state, ensure_ascii=False)
        self.assertNotIn(str(self.root), raw)
        self.assertNotIn("PrivatePlayer", raw)
        self.assertNotIn(self.payloads["mods/a.jar"].decode()[:40], raw)
        self.assertLess(len(raw.encode()), 8192)
        self.assertEqual(file.read_bytes(), before)
        self.assert_unpublished()

    def test_live_cross_process_mutex_blocks_recovery_and_is_released_by_real_exit(self):
        copy_id = secrets.token_hex(16)
        ready = self.root / "copy-worker-ready"
        script = r'''
import sys
from pathlib import Path
from launcher import run_copy_recovery as recovery
from launcher.store import Store
root, snapshot_id, copy_id, ready = sys.argv[1:]
original = recovery._checkpoint
def pause(name, operation_id):
    if name == "file-copied" and operation_id == copy_id:
        Path(ready).write_text("ready", encoding="utf-8")
        sys.stdin.buffer.read(1)
    return original(name, operation_id)
recovery._checkpoint = pause
recovery.SnapshotCopies(Store(root)).create(snapshot_id, name="Восстановленная копия", copy_id=copy_id)
'''
        process = subprocess.Popen([sys.executable, "-c", script, str(self.root), self.snapshot.snapshot_id,
                                    copy_id, str(ready)], cwd=PROJECT, stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            deadline = time.monotonic() + 10
            while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertTrue(ready.exists(), "The real worker never reached its held mutex checkpoint")
            self.assertIsNone(process.poll())
            state = self.fresh().state()
            self.assertTrue(state["busy"], state)
            self.assert_unpublished()
            # Move the waiting deadline forward without sleeping for the
            # production timeout while another real process owns the lock.
            clock = itertools.count(0.0, 3600.0)
            with patch.object(recovery.time, "monotonic", side_effect=lambda: next(clock)), self.assertRaises(ValueError):
                self.service.resume(copy_id)
            self.assertIsNone(process.poll())
            self.assertEqual((self.copy_folder() / "mods/a.jar").read_bytes(), self.payloads["mods/a.jar"])
            process.kill()
            process.communicate(timeout=5)
        finally:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=5)
        self.fresh()
        self.assertFalse(self.service.state()["busy"])
        self.assert_complete(self.service.resume(copy_id))

    def test_replaced_persistent_mutex_identity_never_authorizes_old_payload(self):
        copy_id = self.crash("file-copied")
        folder = self.copy_folder()
        file = folder / "mods/a.jar"
        old = self.service.lock_path.stat()
        replacement = self.root / "replacement-lock"
        replacement.write_bytes(self.service.lock_path.read_bytes())
        os.replace(replacement, self.service.lock_path)
        self.assertFalse(os.path.samestat(old, self.service.lock_path.stat()))
        self.fresh()
        with self.assertRaises(ValueError):
            self.service.resume(copy_id)
        try:
            result = self.service.discard(copy_id)
        except ValueError:
            pass
        else:
            self.assertTrue(result["retained"], result)
        self.assertEqual(file.read_bytes(), self.payloads["mods/a.jar"])
        self.assert_unpublished()

    def test_corrupt_persisted_intent_cannot_publish_or_erase_its_directory(self):
        copy_id = self.crash("file-copied")
        file = self.copy_folder() / "mods/a.jar"
        with self.store.connection() as db:
            db.execute("UPDATE snapshot_copy_operations SET payload=? WHERE id=?", ('{"format":', copy_id))
        self.fresh()
        with self.assertRaises(ValueError):
            self.service.resume(copy_id)
        try:
            result = self.service.discard(copy_id)
        except ValueError:
            pass
        else:
            self.assertTrue(result["retained"], result)
        self.assertEqual(file.read_bytes(), self.payloads["mods/a.jar"])
        self.assert_unpublished()

    def test_pending_id_taken_by_profile_deleted_profile_or_purge_never_creates_directories(self):
        for table in ("profiles", "deleted_profiles", "build_purges"):
            with self.subTest(table=table):
                copy_id = self.crash("reserved")
                target = self.store.instances / copy_id
                self.assertFalse(target.exists())
                with self.store.connection() as db:
                    if table == "build_purges":
                        db.execute("INSERT INTO build_purges VALUES (?, 1)", (copy_id,))
                    else:
                        db.execute(f"INSERT INTO {table} VALUES (?, ?, ?, ?)",
                                   (copy_id, "Existing foreign profile", "1.21.1", "fabric"))
                before = self.store.all()
                self.fresh()
                with self.assertRaises(ValueError):
                    self.service.resume(copy_id)
                self.assertFalse(target.exists(), "Rejected recovery created directories for another profile")
                self.assertEqual(self.store.all(), before)
                self.assertEqual(self.store.get("active"), self.original)
                self.assert_original()

    def test_publication_rechecks_inventory_after_verified_checkpoint(self):
        original = recovery._checkpoint
        for variant in ("extra", "edited"):
            with self.subTest(variant=variant):
                copy_id = secrets.token_hex(16)
                changed = {}

                def mutate(name, selected):
                    if name == "verified" and selected == copy_id:
                        folder = self.store.instances / copy_id
                        if variant == "extra":
                            file, content = folder / "my-note.txt", b"manually added after verification"
                            file.write_bytes(content)
                        else:
                            file = folder / "mods/a.jar"
                            before = file.stat()
                            content = b"x" * before.st_size
                            file.write_bytes(content)
                            os.utime(file, ns=(before.st_atime_ns, before.st_mtime_ns + 2_000_000_000))
                        changed.update(path=file, content=content)
                    return original(name, selected)

                with patch.object(recovery, "_checkpoint", side_effect=mutate), self.assertRaises(ValueError):
                    self.service.create(self.snapshot.snapshot_id, name=COPY_NAME, copy_id=copy_id)
                self.assertEqual(changed["path"].read_bytes(), changed["content"])
                self.assert_unpublished()
                result = self.service.discard(copy_id)
                self.assertTrue(result["cancelled"], result)
                self.assertTrue(result["retained"], result)
                self.assertEqual(changed["path"].read_bytes(), changed["content"])

    def test_invalid_or_unknown_operation_id_never_adopts_an_unmarked_directory(self):
        unknown = secrets.token_hex(16)
        folder = self.store.instances / unknown
        folder.mkdir()
        sentinel = folder / "user.txt"
        sentinel.write_bytes(b"unknown directory")
        for value in ("../outside", "", "A" * 32, True, None, unknown):
            for method in (self.service.resume, self.service.discard):
                with self.subTest(value=value, method=method.__name__), self.assertRaises(ValueError):
                    method(value)
        self.assertEqual(sentinel.read_bytes(), b"unknown directory")
        self.assert_unpublished()


if __name__ == "__main__":
    unittest.main()
