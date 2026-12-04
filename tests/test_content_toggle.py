"""Rename-only toggles keep dependencies, original bytes, and crash recovery."""

import json
import os
import tempfile
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from launcher import build_care
from launcher.build_care import BuildCare, _atomic_json, _rename_identity
from launcher.store import Store


def jar(path, key, depends=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("fabric.mod.json", json.dumps({"schemaVersion": 1, "id": key,
            "version": "1.0", "name": key.title(), "depends": depends or {}}))
    return path


class ContentToggleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "data")
        self.pid = self.store.create("Toggle test", "1.20.2", "fabric")
        self.folder = self.store.folder(self.pid)
        self.care = BuildCare(self.store)

    def tearDown(self):
        self.temp.cleanup()

    def pending(self, names):
        work = self.care.root / ("transaction-" + "c" * 32)
        work.mkdir()
        journal = {"phase": "prepared", "operation": "toggle", "pid": self.pid,
            "targets": [{"source": "mods/" + name, "target": "mods/" + name + ".disabled",
                         "identity": _rename_identity(self.folder / "mods" / name)} for name in names]}
        _atomic_json(work / "journal.json", journal)
        return work, journal

    def test_switch_only_renames_selected_file_without_copy_or_archive(self):
        files = [jar(self.folder / "mods" / (f"mod{n}.jar"), f"mod{n}") for n in range(32)]
        before = {file.name: (file.read_bytes(), file.stat().st_ino) for file in files}
        self.care.inventory(self.pid)
        with patch.object(self.care, "inventory", wraps=self.care.inventory) as inventory, \
             patch.object(self.care, "before_change", side_effect=AssertionError("toggle must not snapshot")), \
             patch("launcher.build_care._copy_sections", side_effect=AssertionError("toggle must not copy the modpack")):
            disabled = self.care.mutate(self.pid, "mods", ["mod0.jar"], "disable")
            self.assertEqual(inventory.call_count, 1)
            self.assertEqual(disabled["changes"][0]["previousName"], "mod0.jar")
            self.assertEqual(disabled["changes"][0]["name"], "mod0.jar.disabled")
            self.assertFalse(disabled["changes"][0]["enabled"])
            inventory.reset_mock()
            enabled = self.care.mutate(self.pid, "mods", ["mod0.jar.disabled"], "enable")
            self.assertEqual(inventory.call_count, 1)
            self.assertTrue(enabled["changes"][0]["enabled"])
        self.assertEqual(before, {file.name: (file.read_bytes(), file.stat().st_ino) for file in files})
        self.assertEqual([], list(self.care.root.glob("transaction-*")))
        self.assertEqual([], self.care.state(self.pid)["snapshots"])
        # Destructive removal retains the original recovery policy.
        self.care.mutate(self.pid, "mods", ["mod0.jar"], "remove")
        self.assertEqual(1, len(self.care.state(self.pid)["snapshots"]))

    def test_dependency_reviews_leave_original_files_untouched(self):
        library = jar(self.folder / "mods" / "library.jar", "library")
        client = jar(self.folder / "mods" / "client.jar", "client", {"library": ">=1.0"})
        result = self.care.mutate(self.pid, "mods", [library.name], "disable")
        self.assertEqual(["Client"], result["dependents"])
        self.assertTrue(library.exists())
        self.assertTrue(client.exists())
        self.care.mutate(self.pid, "mods", [library.name], "disable", True)
        self.care.mutate(self.pid, "mods", [client.name], "disable")
        result = self.care.mutate(self.pid, "mods", [client.name + ".disabled"], "enable")
        self.assertTrue(result["review"])
        self.assertTrue(result["warnings"])
        self.assertFalse(client.exists())
        self.assertEqual([], list(self.care.root.glob("transaction-*")))

    def test_existing_case_insensitive_destination_is_preserved(self):
        file = jar(self.folder / "mods" / "original.jar", "original")
        other = self.folder / "mods" / "ORIGINAL.JAR.DISABLED"
        other.write_bytes(b"another original")
        before = file.read_bytes()
        with self.assertRaisesRegex(ValueError, "уже есть файл"):
            self.care.mutate(self.pid, "mods", [file.name], "disable")
        self.assertEqual(file.read_bytes(), before)
        self.assertEqual(other.read_bytes(), b"another original")

    def test_second_rename_failure_rolls_back_first_and_retains_all_bytes(self):
        files = [jar(self.folder / "mods" / (name + ".jar"), name) for name in ("first", "second")]
        original = build_care._move_without_replace
        def fail_second(source, target, identity):
            if source.name == "second.jar":
                raise PermissionError("sharing violation")
            return original(source, target, identity)
        before = {file.name: file.read_bytes() for file in files}
        with patch("launcher.build_care._move_without_replace", side_effect=fail_second):
            with self.assertRaisesRegex(PermissionError, "sharing violation"):
                self.care.mutate(self.pid, "mods", [file.name for file in files], "disable")
        self.assertEqual(before, {file.name: file.read_bytes() for file in files})
        self.assertFalse(any((self.folder / "mods").glob("*.disabled")))
        self.assertEqual([], list(self.care.root.glob("transaction-*")))

    def test_destination_appearing_during_publish_is_never_overwritten(self):
        first = jar(self.folder / "mods" / "first.jar", "first")
        second = jar(self.folder / "mods" / "second.jar", "second")
        original = build_care.publish_new
        def introduce_conflict(source, target):
            if source.name == "second.jar":
                target.write_bytes(b"external file")
            return original(source, target)
        with patch("launcher.build_care.publish_new", side_effect=introduce_conflict):
            with self.assertRaises(FileExistsError):
                self.care.mutate(self.pid, "mods", [first.name, second.name], "disable")
        self.assertTrue(first.exists())
        self.assertTrue(second.exists())
        self.assertEqual(second.with_name(second.name + ".disabled").read_bytes(), b"external file")
        self.assertFalse(self.care.recovery_errors)

    def test_restart_reverses_partial_batch(self):
        first = jar(self.folder / "mods" / "first.jar", "first")
        second = jar(self.folder / "mods" / "second.jar", "second")
        work, journal = self.pending([first.name, second.name])
        first.rename(first.with_name(first.name + ".disabled"))
        recovered = BuildCare(self.store)
        self.assertFalse(recovered.recovery_errors)
        self.assertTrue(first.exists())
        self.assertTrue(second.exists())
        self.assertFalse(work.exists())
        self.assertFalse(any((self.folder / "mods").glob("*.disabled")))

    def test_restart_handles_crash_between_link_and_unlink(self):
        file = jar(self.folder / "mods" / "first.jar", "first")
        work, _ = self.pending([file.name])
        target = file.with_name(file.name + ".disabled")
        os.link(file, target)
        before = file.read_bytes()
        recovered = BuildCare(self.store)
        self.assertFalse(recovered.recovery_errors)
        self.assertEqual(file.read_bytes(), before)
        self.assertFalse(target.exists())
        self.assertFalse(work.exists())

    def test_restart_preserves_replaced_destination_and_journal(self):
        file = jar(self.folder / "mods" / "first.jar", "first")
        work, _ = self.pending([file.name])
        target = file.with_name(file.name + ".disabled")
        file.rename(target)
        target.unlink()
        target.write_bytes(b"external replacement")
        recovered = BuildCare(self.store)
        self.assertIn(self.pid, recovered.recovery_errors)
        self.assertEqual(target.read_bytes(), b"external replacement")
        self.assertTrue(work.exists())
        self.assertFalse(file.exists())

    def test_restart_keeps_committed_state(self):
        file = jar(self.folder / "mods" / "first.jar", "first")
        work, journal = self.pending([file.name])
        file.rename(file.with_name(file.name + ".disabled"))
        journal["phase"] = "committed"
        _atomic_json(work / "journal.json", journal)
        recovered = BuildCare(self.store)
        self.assertFalse(recovered.recovery_errors)
        self.assertFalse(file.exists())
        self.assertTrue(file.with_name(file.name + ".disabled").exists())
        self.assertFalse(work.exists())

    def test_game_lock_blocks_toggle_before_any_rename(self):
        file = jar(self.folder / "mods" / "first.jar", "first")
        with patch("launcher.build_care.require_idle_files", side_effect=ValueError("Minecraft running")):
            with self.assertRaisesRegex(ValueError, "Minecraft running"):
                self.care.mutate(self.pid, "mods", [file.name], "disable")
        self.assertTrue(file.exists())
        self.assertEqual([], list(self.care.root.glob("transaction-*")))

    def test_post_commit_history_error_exposes_actual_state_for_reconciliation(self):
        file = jar(self.folder / "mods" / "first.jar", "first")
        with patch.object(self.care, "history", side_effect=OSError("history storage unavailable")):
            with self.assertRaisesRegex(OSError, "history storage unavailable"):
                self.care.mutate(self.pid, "mods", [file.name], "disable")
        self.assertFalse(file.exists())
        self.assertTrue(file.with_name(file.name + ".disabled").exists())
        row = self.care.state(self.pid)["contents"]["mods"][0]
        self.assertFalse(row["enabled"])
        self.assertEqual(row["name"], "first.jar.disabled")
        self.assertEqual([], list(self.care.root.glob("transaction-*")))

    def test_file_changed_after_inventory_is_not_switched(self):
        file = jar(self.folder / "mods" / "first.jar", "first")
        original = self.care.inventory
        def changed(pid):
            result = original(pid)
            file.write_bytes(b"new file placed manually")
            return result
        with patch.object(self.care, "inventory", side_effect=changed):
            with self.assertRaisesRegex(ValueError, "изменился"):
                self.care.mutate(self.pid, "mods", [file.name], "disable")
        self.assertEqual(file.read_bytes(), b"new file placed manually")
        self.assertFalse(file.with_name(file.name + ".disabled").exists())
        self.assertEqual([], list(self.care.root.glob("transaction-*")))

    def test_parallel_requests_for_distinct_mods_do_not_drop_changes(self):
        files = [jar(self.folder / "mods" / (f"mod{n}.jar"), f"mod{n}") for n in range(12)]
        with ThreadPoolExecutor(max_workers=4) as workers:
            results = list(workers.map(lambda file: self.care.mutate(self.pid, "mods", [file.name], "disable"), files))
        self.assertTrue(all(result["ok"] for result in results))
        self.assertEqual(12, len(list((self.folder / "mods").glob("*.jar.disabled"))))
        self.assertEqual([], list(self.care.root.glob("transaction-*")))
        self.assertFalse(self.care.recovery_errors)


if __name__ == "__main__":
    unittest.main()
