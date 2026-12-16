"""Real files and journals for accepted room recipes, without a network claim."""

import copy
import hashlib
import io
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from launcher import lifecycle, room_content, run_input_sources, run_manifest
from launcher.store import Store
from tests.test_run_manifest import document, row


class RoomContentTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = Store(self.root)
        self.service = room_content.RoomContent(self.store)
        self.bodies = {"mods/a.jar": b"first verified object", "mods/b.jar": b"B" * (room_content.MAX_CHUNK + 31)}
        self.manifest = document([row(name, data) for name, data in sorted(self.bodies.items())])
        self.calls = []

    def payload(self, **changes):
        return {"peerId": self.service.peer_id("authenticated-host"), "authenticatedPeerId": "authenticated-host",
                "roomId": "2" * 32, "remoteRoomId": "3" * 32, "offerId": "4" * 32,
                "remoteOfferId": "5" * 32, "revision": 1, "label": "Owned recipe",
                "snapshotId": run_manifest.manifest_id(self.manifest), "manifest": self.manifest,
                "peerContentIds": sorted({entry["sha256"] for entry in self.manifest["files"]}),
                "allowExecutable": True, "allowCatalog": False, **changes}

    def request(self, value, entry, offset, length):
        self.calls.append((entry["path"], offset, length))
        self.assertEqual(value["manifest"], self.manifest)
        return self.bodies[entry["path"]][offset:offset + length]

    def accepted(self, **changes):
        return self.service.accept(self.payload(**changes))

    def test_accept_is_durable_exact_consent_replay_not_a_local_run(self):
        target = self.accepted()
        self.assertEqual(room_content.RoomContent(self.store).accept(self.payload()), target)
        self.assertEqual(room_content.RoomContent(self.store).peer_id("authenticated-host"), self.payload()["peerId"])
        for changes in ({"allowExecutable": False}, {"allowCatalog": True}, {"revision": True}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.accepted(**changes)
        self.assertFalse((self.root / "run-snapshots" / "runs").exists())
        self.assertEqual(list(self.store.instances.iterdir()), [])

    def test_complete_receipt_imports_all_bytes_and_survives_offline_restart(self):
        target = self.accepted()
        self.assertEqual(self.service.receive(target, request=self.request), target)
        fresh = room_content.RoomContent(self.store)
        self.assertEqual(fresh.resolve(target, 1), self.manifest)
        self.assertEqual(run_manifest.read_manifest(self.root, self.payload()["snapshotId"]), self.manifest)
        for entry in self.manifest["files"]:
            self.assertEqual(run_manifest.verified_object(self.root, entry).read_bytes(), self.bodies[entry["path"]])
        fresh.cancel(target)
        self.assertEqual(fresh.records()[0]["phase"], "ready")
        with self.assertRaises(ValueError):
            fresh.resolve(target, True)

    def test_partial_commit_restart_resumes_offset_and_reuses_completed_cas(self):
        target = self.accepted()
        fired = False

        def stop(name, _target):
            nonlocal fired
            if name == "append-committed" and not fired and self.calls[-1][0] == "mods/b.jar":
                fired = True
                raise OSError("Controlled interruption")

        with patch.object(room_content, "_checkpoint", stop), self.assertRaises(OSError):
            self.service.receive(target, request=self.request)
        self.assertEqual(self.service.records()[0]["phase"], "interrupted")
        run_manifest.verified_object(self.root, self.manifest["files"][0])
        self.calls.clear()
        fresh = room_content.RoomContent(self.store)
        fresh.receive(target, request=self.request)
        self.assertEqual(self.calls, [("mods/b.jar", room_content.MAX_CHUNK, 31)])
        self.assertEqual(fresh.resolve(target, 1), self.manifest)

    def test_crash_after_owned_append_before_commit_reconciles_exact_intent(self):
        target = self.accepted()
        fired = False

        def stop(name, _target):
            nonlocal fired
            if name == "append-written" and not fired:
                fired = True
                raise OSError("Crash before journal completion")

        with patch.object(room_content, "_checkpoint", stop), self.assertRaises(OSError):
            self.service.receive(target, request=self.request)
        self.calls.clear()
        room_content.RoomContent(self.store).receive(target, request=self.request)
        self.assertTrue(all(name != "mods/a.jar" for name, _offset, _length in self.calls))

    def test_tampered_partial_prefix_is_terminal_and_preserved(self):
        target = self.accepted()
        with patch.object(room_content, "_checkpoint", side_effect=lambda name, _target: (_ for _ in ()).throw(OSError("stop")) if name == "append-committed" else None), self.assertRaises(OSError):
            self.service.receive(target, request=self.request)
        path = self.root / "room-receives" / target / (self.manifest["files"][0]["sha256"] + ".part")
        path.write_bytes(b"foreign content")
        self.calls.clear()
        with self.assertRaises(room_content.ContentChanged):
            room_content.RoomContent(self.store).receive(target, request=self.request)
        self.assertEqual(path.read_bytes(), b"foreign content")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.service.records()[0]["phase"], "blocked")

    def test_cancel_after_cache_publication_never_becomes_ready_and_new_offer_reuses(self):
        target = self.accepted()
        with patch.object(room_content, "_checkpoint", side_effect=lambda name, identifier: self.service.cancel(identifier) if name == "imported" else None):
            with self.assertRaises(lifecycle.OperationCancelled):
                self.service.receive(target, request=self.request)
        self.assertEqual(self.service.records()[0]["phase"], "cancelled")
        with self.assertRaises(lifecycle.OperationCancelled):
            self.service.receive(target, request=self.request)
        other = self.accepted(remoteOfferId="6" * 32, offerId="7" * 32)
        self.calls.clear()
        self.service.receive(other, request=self.request)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.service.resolve(other, 1), self.manifest)

    def test_foreign_parent_and_hardlinked_cas_grant_no_fallback(self):
        target = self.accepted()
        source = self.root / "foreign"
        source.write_bytes(self.bodies["mods/a.jar"])
        objects = run_manifest._object_directory(self.root, create=True)
        os.link(source, objects / self.manifest["files"][0]["sha256"])
        with self.assertRaises(ValueError):
            self.service.receive(target, request=self.request)
        self.assertEqual(self.calls, [])
        self.assertEqual(source.read_bytes(), self.bodies["mods/a.jar"])

    def test_wrong_peer_bytes_never_publish_a_manifest(self):
        target = self.accepted()
        with self.assertRaises(room_content.ContentChanged):
            self.service.receive(target, request=lambda _value, _entry, _offset, length: b"x" * length)
        self.assertFalse((self.root / "run-snapshots" / "manifests" / (self.payload()["snapshotId"] + ".json")).exists())
        self.assertEqual(self.service.records()[0]["phase"], "blocked")

    def test_existing_corrupt_cas_is_not_overwritten_or_replaced_by_peer(self):
        target = self.accepted()
        objects = run_manifest._object_directory(self.root, create=True)
        poisoned = objects / self.manifest["files"][0]["sha256"]
        poisoned.write_bytes(b"poison")
        with self.assertRaises(ValueError):
            self.service.receive(target, request=self.request)
        self.assertEqual(poisoned.read_bytes(), b"poison")
        self.assertEqual(self.calls, [])

    def test_changed_selected_local_donor_never_falls_back_to_peer(self):
        target = self.accepted()
        profile = self.store.create("Donor", "1.21.1", "fabric")
        path = self.store.folder(profile) / "mods" / "source.jar"
        path.write_bytes(self.bodies["mods/a.jar"])

        def change(name, value):
            if name == "local-source-selected":
                Path(value["path"]).write_bytes(b"changed")

        with patch.object(run_input_sources, "_checkpoint", change), self.assertRaises(ValueError):
            self.service.receive(target, request=self.request)
        self.assertEqual(self.calls, [])

    def test_selected_catalog_error_never_falls_back_to_peer(self):
        target = self.accepted(peerContentIds=[], allowCatalog=True)
        with patch.object(room_content.run_catalog_sources.CatalogSources, "select", side_effect=ValueError("catalog changed")), self.assertRaises(ValueError):
            self.service.receive(target, request=self.request)
        self.assertEqual(self.calls, [])

    def test_import_rehashes_callback_bytes_and_checks_exact_membership(self):
        entry = self.manifest["files"][0]
        def forged(_entry, output):
            output.write(b"x" * entry["size"])
            return {name: entry[name] for name in ("size", "sha256", "sha512")}
        with self.assertRaises(ValueError):
            run_manifest.import_verified_object(self.root, self.manifest, entry, read_object=forged)
        with self.assertRaises(ValueError):
            run_manifest.import_verified_object(self.root, self.manifest, row("mods/other.jar", b"other"), read_object=forged)
        self.assertFalse((self.root / "run-snapshots" / "objects" / "sha256" / entry["sha256"]).exists())

    def test_import_failure_preserves_a_changed_owned_temporary(self):
        entry = self.manifest["files"][0]
        created = []
        def read(selected, output):
            created.append(Path(output.name))
            output.write(self.bodies[selected["path"]])
            return {key: selected[key] for key in ("size", "sha256", "sha512")}
        def changed():
            if created:
                created[0].write_bytes(b"foreign modified temporary")
                raise ValueError("Changed before publication")
        with self.assertRaises(ValueError):
            run_manifest.import_verified_object(self.root, self.manifest, entry, read_object=read, check=changed)
        self.assertEqual(created[0].read_bytes(), b"foreign modified temporary")
        self.assertFalse((self.root / "run-snapshots" / "objects" / "sha256" / entry["sha256"]).exists())

    def test_late_bytes_after_durable_cancel_are_never_appended(self):
        target = self.accepted()
        def late(value, entry, offset, length):
            data = self.request(value, entry, offset, length)
            room_content.RoomContent(self.store).cancel(target)
            return data
        with self.assertRaises(lifecycle.OperationCancelled):
            self.service.receive(target, request=late)
        partials = list((self.root / "room-receives" / target).iterdir())
        self.assertEqual(len(partials), 1)
        self.assertEqual(partials[0].read_bytes(), b"")
        self.assertEqual(self.service.records()[0]["phase"], "cancelled")

    def test_oversized_durable_pending_is_not_silently_empty_or_replaced(self):
        target = self.accepted()
        entry = self.manifest["files"][0]
        with self.service._locked():
            path, _saved = self.service._object(target, entry, "peer")
        with self.store.connection() as db:
            db.execute("UPDATE room_receive_objects SET pending=zeroblob(?) WHERE target_id=? AND object_id=?",
                       (room_content.MAX_CHUNK + 1, target, entry["sha256"]))
        with self.assertRaises(room_content.ContentChanged):
            self.service.receive(target, request=self.request)
        self.assertEqual(self.calls, [])
        self.assertEqual(path.read_bytes(), b"")
        with self.store.connection() as db:
            length = db.execute("SELECT length(pending) FROM room_receive_objects WHERE target_id=?", (target,)).fetchone()[0]
        self.assertEqual(length, room_content.MAX_CHUNK + 1)

    def test_windows_distinct_ctime_apis_keep_each_same_api_mutation_fence(self):
        target = self.accepted()
        entry = self.manifest["files"][0]
        with self.service._locked() as identity:
            self.service._check(target, identity)
            path, saved = self.service._object(target, entry, "peer")
            original = os.fstat
            extra = [0]
            def split(fd):
                result = original(fd)
                fields = {name: getattr(result, name) for name in dir(result) if name.startswith("st_")}
                fields["st_ctime_ns"] += 999 + extra[0]
                return SimpleNamespace(**fields)
            with patch.object(run_manifest, "_WINDOWS", True), patch.object(os, "fstat", split):
                with room_content._Sink(self.service, target, entry, path, saved) as sink:
                    sink.append(self.bodies["mods/a.jar"])
                    sink._bound()
                    extra[0] = 1
                    with self.assertRaises(room_content.ContentChanged):
                        sink._bound()


if __name__ == "__main__":
    unittest.main()
