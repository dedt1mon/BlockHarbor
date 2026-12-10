"""Catalog consent and journal-owned bytes survive actual process exits."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import unittest
from unittest.mock import patch

from launcher import game, lifecycle, run_manifest
from launcher import run_catalog_sources as catalog
from launcher import run_copy_recovery as recovery
from launcher.store import Store
from test_run_input_sources import InputFixture
from test_run_catalog_sources import CatalogTransport, MemoryResponse, MOD_C, assert_sources, operation_payload


PROJECT = Path(__file__).resolve().parents[1]
CRASH_BYTES = MOD_C * 11
EXIT_CODE = 91
COPY_NAME = "Копия с разрешением каталога"
CRASH_SCRIPT = r'''
import os, socket, sys
from pathlib import Path
sys.path.insert(0, str(Path("tests").resolve()))
from launcher import run_catalog_sources as catalog, run_copy_recovery as recovery
from launcher.store import Store
from test_run_catalog_sources import CatalogTransport

root, snapshot_id, copy_id, boundary, allowed, selection, action = sys.argv[1:]
def forbidden(*args, **kwargs):
    raise AssertionError("No external network in the process-exit fixture")
socket.create_connection = forbidden
socket.socket.connect = forbidden
catalog._open = CatalogTransport([(Path(root) / "catalog-fixture.bin").read_bytes()])
def copy_checkpoint(name, operation_id):
    if name == boundary and operation_id == copy_id:
        os._exit(91)
def source_checkpoint(name, context):
    if name == boundary:
        if name == "catalog-chunk":
            # The first 128-KiB write is larger than Python's output buffer.
            # This is process-exit acceptance, not a simulated power outage.
            target = Path(root) / "instances" / copy_id / context["entry"]["path"]
            assert 0 < target.stat().st_size < context["entry"]["size"]
        os._exit(91)
recovery._checkpoint = copy_checkpoint
catalog._checkpoint = source_checkpoint
service = recovery.SnapshotCopies(Store(root))
if action == "create":
    service.create(snapshot_id, name="Копия с разрешением каталога", copy_id=copy_id,
                   select_on_commit=selection == "true", allow_catalog=allowed == "true")
elif action == "resume":
    service.resume(copy_id)
else:
    raise AssertionError("Unknown fixture action")
raise AssertionError("The requested process-exit boundary was not reached")
'''


class CatalogCopyRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.fixture = InputFixture(self)
        self.root, self.store = self.fixture.root, self.fixture.store
        self.snapshot = self.fixture.capture({"mods/required.jar": CRASH_BYTES})
        self.fixture.missing(self.snapshot)
        (self.root / "catalog-fixture.bin").write_bytes(CRASH_BYTES)
        self.enterContext(patch.object(socket, "create_connection", side_effect=AssertionError("No external network")))
        self.enterContext(patch.object(socket.socket, "connect", side_effect=AssertionError("No external network")))
        self.enterContext(patch.object(game, "install", side_effect=AssertionError("Recovery cannot prepare a runtime")))

    def crash(self, boundary, *, allowed=True, selection=False, copy_id=None, action="create"):
        copy_id = copy_id or secrets.token_hex(16)
        command = [sys.executable, "-c", CRASH_SCRIPT, str(self.root), self.snapshot.snapshot_id,
                   copy_id, boundary, str(allowed).lower(), str(selection).lower(), action]
        process = subprocess.Popen(command, cwd=PROJECT, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            stdout, stderr = process.communicate(timeout=30)
        except BaseException:
            if process.poll() is None: process.kill()
            process.communicate(timeout=5)
            raise
        self.assertEqual(process.returncode, EXIT_CODE,
                         (stdout + stderr).decode("utf-8", errors="replace"))
        self.store = Store(self.root)
        return copy_id, self.store.instances / copy_id

    def assert_copy(self, copy_id):
        folder = self.store.folder(copy_id)
        path = folder / "mods/required.jar"
        self.assertEqual(path.read_bytes(), CRASH_BYTES)
        self.assertEqual(path.stat().st_nlink, 1)
        self.assertEqual(self.store.profile(copy_id)["name"], COPY_NAME)
        self.assertFalse(self.fixture.object_path(self.snapshot.manifest["files"][0]).exists())
        return path

    def test_real_crash_after_reservation_preserves_exact_opt_in_and_selection_policy(self):
        for selection in (False, True):
            with self.subTest(selection=selection):
                copy_id, _folder = self.crash("reserved", selection=selection)
                intent = operation_payload(self.store, copy_id)
                self.assertEqual(intent, {"format": "BlockHarborCopyOperation/3",
                    "manifest": self.snapshot.manifest, "snapshotId": self.snapshot.snapshot_id,
                    "name": COPY_NAME, "allowCatalog": True, "selectOnCommit": selection})
                newer = self.store.create("Более новый выбор", "1.21.1", "fabric")
                self.store.set("active", newer)
                wire = CatalogTransport([CRASH_BYTES])
                with patch.object(catalog, "_open", side_effect=wire):
                    result = recovery.SnapshotCopies(self.store).resume(copy_id)
                assert_sources(self, result, catalog_files=1)
                self.assert_copy(copy_id)
                self.assertEqual(self.store.get("active"), copy_id if selection else newer)
                self.assertEqual((len(wire.lookups), len(wire.bodies)), (1, 1))
                # Do not let a preceding successful copy become a local donor.
                (self.store.folder(copy_id) / "mods/required.jar").unlink()

    def test_old_v1_and_v2_intents_do_not_gain_network_permission_on_resume(self):
        for selection in (True, False):
            with self.subTest(selection=selection):
                copy_id, _folder = self.crash("reserved", allowed=False, selection=selection)
                intent = operation_payload(self.store, copy_id)
                self.assertEqual(intent["format"], "BlockHarborCopyOperation/1" if selection else "BlockHarborCopyOperation/2")
                self.assertNotIn("allowCatalog", intent)
                with patch.object(catalog, "_open", side_effect=AssertionError("Old journal has no consent")):
                    with self.assertRaises((OSError, ValueError)):
                        recovery.SnapshotCopies(self.store).resume(copy_id)
                self.assertNotIn(copy_id, {row["id"] for row in self.store.all()})

    def test_real_mid_stream_exit_resumes_with_full_prefix_proof_then_fresh_body(self):
        copy_id, folder = self.crash("catalog-chunk")
        target = folder / "mods/required.jar"
        prefix = target.read_bytes()
        self.assertGreater(len(prefix), 0)
        self.assertLess(len(prefix), len(CRASH_BYTES))
        self.assertEqual(prefix, CRASH_BYTES[:len(prefix)])
        wire = CatalogTransport([CRASH_BYTES])
        with patch.object(catalog, "_open", side_effect=wire):
            result = recovery.SnapshotCopies(self.store).resume(copy_id)
        assert_sources(self, result, catalog_files=1)
        self.assert_copy(copy_id)
        self.assertEqual(self.store.get("active"), self.fixture.active)
        self.assertEqual((len(wire.lookups), len(wire.bodies)), (1, 2))
        body_responses = wire.responses[1:]
        self.assertEqual([response.bytes_read for response in body_responses], [len(CRASH_BYTES)] * 2)

    def test_full_owned_output_resumes_without_provider_or_local_donor_scan(self):
        copy_id, folder = self.crash("file-copied")
        self.assertEqual((folder / "mods/required.jar").read_bytes(), CRASH_BYTES)
        def forbidden_donor(_pid):
            raise AssertionError("A full owned output cannot need a donor")
        with patch.object(catalog, "_open", side_effect=AssertionError("A full owned output cannot need a provider")):
            result = recovery.SnapshotCopies(self.store, busy=forbidden_donor).resume(copy_id)
        assert_sources(self, result, existing=1)
        self.assert_copy(copy_id)
        self.assertEqual(self.store.get("active"), self.fixture.active)

    def test_second_real_exit_during_resume_keeps_one_operation_and_finished_file(self):
        copy_id, _folder = self.crash("catalog-chunk")
        self.crash("file-copied", copy_id=copy_id, action="resume")
        before = len(self.store.all())
        with patch.object(catalog, "_open", side_effect=AssertionError("The second attempt finished the input")):
            service = recovery.SnapshotCopies(self.store)
            result, replay = service.resume(copy_id), service.resume(copy_id)
        assert_sources(self, result, existing=1)
        self.assertEqual({k: v for k, v in result.items() if k != "inputSources"}, replay)
        self.assertNotIn("inputSources", replay)
        self.assertEqual(len(self.store.all()), before + 1)
        self.assert_copy(copy_id)

    def test_non_cancel_network_failure_retains_consent_for_explicit_resume(self):
        copy_id = secrets.token_hex(16)
        class Disconnected(MemoryResponse):
            def read(self, amount=-1):
                if self.bytes_read: raise OSError("PRIVATE_NETWORK_DETAIL")
                return super().read(min(amount, 113))
            read1 = read
        wire = CatalogTransport([CRASH_BYTES])
        wire.body_factory = lambda _url: Disconnected(CRASH_BYTES)
        with patch.object(catalog, "_open", side_effect=wire), self.assertRaises(ValueError) as failure:
            recovery.SnapshotCopies(self.store).create(self.snapshot.snapshot_id, name=COPY_NAME,
                copy_id=copy_id, select_on_commit=False, allow_catalog=True)
        self.assertNotIn("PRIVATE_NETWORK_DETAIL", str(failure.exception))
        target = self.store.instances / copy_id / "mods/required.jar"
        self.assertEqual(target.read_bytes(), CRASH_BYTES[:113])
        self.store = Store(self.root)
        service = recovery.SnapshotCopies(self.store)
        with patch.object(catalog, "_open", side_effect=AssertionError("State is metadata-only")):
            state = service.recover_pending()
        pending = next(row for row in state["items"] if row["id"] == copy_id)
        self.assertTrue(pending["canResume"], pending)
        self.assertEqual(pending["state"], "interrupted")
        self.assertTrue(operation_payload(self.store, copy_id)["allowCatalog"])
        resumed_wire = CatalogTransport([CRASH_BYTES])
        with patch.object(catalog, "_open", side_effect=resumed_wire):
            result = service.resume(copy_id)
        assert_sources(self, result, catalog_files=1)
        self.assert_copy(copy_id)
        self.assertEqual(len(resumed_wire.bodies), 2)

    def test_modified_owned_prefix_is_preserved_on_resume_and_offline_discard(self):
        copy_id, folder = self.crash("catalog-chunk")
        target = folder / "mods/required.jar"
        previous = target.stat()
        changed = b"!" + target.read_bytes()[1:]
        target.write_bytes(changed)
        os.utime(target, ns=(previous.st_atime_ns, previous.st_mtime_ns))
        wire = CatalogTransport([CRASH_BYTES])
        with patch.object(catalog, "_open", side_effect=wire), self.assertRaises(ValueError):
            recovery.SnapshotCopies(self.store).resume(copy_id)
        self.assertEqual(target.read_bytes(), changed)
        self.assertEqual(target.stat().st_ino, previous.st_ino)
        self.assertEqual(len(wire.bodies), 1, "A changed prefix must not authorize a new destination write")
        with patch.object(catalog, "_open", side_effect=AssertionError("Discard must not fetch deletion authority")):
            result = recovery.SnapshotCopies(self.store).discard(copy_id)
        self.assertTrue(result["cancelled"])
        self.assertTrue(result["retained"])
        self.assertEqual(target.read_bytes(), changed)

    def test_wrong_remote_tail_cannot_authorize_deleting_a_correct_owned_prefix(self):
        copy_id, folder = self.crash("catalog-chunk")
        target = folder / "mods/required.jar"
        before, identity = target.read_bytes(), target.stat()
        wire = CatalogTransport([CRASH_BYTES])
        wire.body_factory = lambda _url: MemoryResponse(CRASH_BYTES[:-1] + b"!")
        with patch.object(catalog, "_open", side_effect=wire), self.assertRaises(ValueError):
            recovery.SnapshotCopies(self.store).resume(copy_id)
        self.assertEqual(target.read_bytes(), before)
        self.assertTrue(os.path.samestat(identity, target.stat()))
        self.assertEqual(len(wire.bodies), 1)
        self.assertNotIn(copy_id, {row["id"] for row in self.store.all()})

    def test_explicit_cancel_after_partial_exit_stays_terminal_and_cleans_up_offline(self):
        copy_id, folder = self.crash("catalog-chunk")
        target = folder / "mods/required.jar"
        prefix = target.read_bytes()
        service = recovery.SnapshotCopies(self.store)
        service.request_cancel(copy_id)
        self.store = Store(self.root)
        service = recovery.SnapshotCopies(self.store)
        with patch.object(catalog, "_open", side_effect=AssertionError("Cancelled recovery cannot use a provider")):
            with self.assertRaises(lifecycle.OperationCancelled): service.resume(copy_id)
            result = service.discard(copy_id)
            self.assertEqual(service.discard(copy_id), result)
            with self.assertRaises(lifecycle.OperationCancelled): service.resume(copy_id)
        self.assertTrue(result["cancelled"])
        self.assertTrue(result["retained"], "A missing CAS cannot prove a partial file safe to delete")
        self.assertEqual(target.read_bytes(), prefix)
        self.assertNotIn(copy_id, {row["id"] for row in self.store.all()})

    def test_committed_real_exit_replays_without_network_or_changing_newer_selection(self):
        copy_id, _folder = self.crash("committed")
        newer = self.store.create("Новый выбор после завершения", "1.21.1", "fabric")
        self.store.set("active", newer)
        before = len(self.store.all())
        with patch.object(catalog, "_open", side_effect=AssertionError("Committed receipt needs no network")):
            service = recovery.SnapshotCopies(self.store)
            first, second = service.resume(copy_id), service.resume(copy_id)
        self.assertEqual(first, second)
        self.assertNotIn("inputSources", first)
        self.assertEqual(len(self.store.all()), before)
        self.assertEqual(self.store.get("active"), newer)
        self.assert_copy(copy_id)

    def test_malformed_v3_cannot_enable_network_or_authorize_ambiguous_cleanup(self):
        copy_id, folder = self.crash("catalog-chunk")
        base = operation_payload(self.store, copy_id)
        target = folder / "mods/required.jar"
        before = target.read_bytes()
        invalid = []
        for field, value in (("allowCatalog", False), ("allowCatalog", 1), ("allowCatalog", "true"),
                             ("selectOnCommit", 0), ("selectOnCommit", None),
                             ("format", "BlockHarborCopyOperation/1"), ("url", "https://private.invalid/")):
            changed = copy.deepcopy(base)
            changed[field] = value
            invalid.append(changed)
        for field in ("allowCatalog", "selectOnCommit"):
            changed = copy.deepcopy(base)
            del changed[field]
            invalid.append(changed)
        with patch.object(catalog, "_open", side_effect=AssertionError("Invalid durable consent cannot reach the provider")):
            for value in invalid:
                with self.subTest(value=value):
                    with self.store.connection() as db:
                        db.execute("UPDATE snapshot_copy_operations SET payload=? WHERE id=?", (json.dumps(value), copy_id))
                    with self.assertRaises(recovery.CopyConflict): recovery.SnapshotCopies(self.store).resume(copy_id)
                    self.assertEqual(target.read_bytes(), before)
                    self.assertNotIn(copy_id, {row["id"] for row in self.store.all()})
            result = recovery.SnapshotCopies(self.store).discard(copy_id)
        self.assertTrue(result["retained"])
        self.assertEqual(target.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
