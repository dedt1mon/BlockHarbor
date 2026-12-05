"""Whole-build notices stay offline, current, bounded and advisory."""

import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from launcher import compatibility
from launcher.store import Store


class ModConflictAdvisoryTests(unittest.TestCase):
    def setUp(self):
        compatibility._INSTANCE_CACHE.clear()
        self.addCleanup(compatibility._INSTANCE_CACHE.clear)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.root)
        self.pid = self.store.create("Проверка модов", "1.20.1", "fabric")
        self.folder = self.store.content_folder(self.pid, "mods")

    def jar(self, filename, metadata):
        path = self.folder / filename
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("fabric.mod.json", json.dumps(metadata))
        return path

    def check(self, **kwargs):
        return compatibility.instance_report(self.store, self.pid, **kwargs)

    def test_all_enabled_mods_are_checked_including_reverse_conflicts_and_missing_dependencies(self):
        self.jar("base.jar", {"id": "base", "version": "1", "breaks": {"next": "*"}})
        self.jar("next.jar", {"id": "next", "version": "2", "depends": {"absent": ">=3"}})
        self.jar("soft.jar", {"id": "soft", "version": "1", "conflicts": {"base": "*"}})
        self.jar("ignored.jar.disabled", {"id": "base", "version": "9"})
        result = self.check()
        self.assertEqual(result["status"], "conflicts")
        self.assertEqual(result["summary"], {
            "active": 3, "disabled": 1, "checked": 3, "described": 3, "unknown": 0,
            "missing": 1, "conflicts": 1, "warnings": 1, "partial": False,
        })
        self.assertIn("base.jar", result["conflicts"][0])
        self.assertIn("next.jar", result["conflicts"][0])
        self.assertEqual(result["required"][0]["id"], "absent")
        self.assertNotIn(str(self.root), json.dumps(result, ensure_ascii=False))
        self.assertRegex(result["revision"], r"^[0-9a-f]{64}$")

    def test_duplicate_id_is_one_issue_instead_of_every_direction_or_pair(self):
        for index in range(4):
            self.jar(f"copy-{index}.jar", {"id": "same", "version": str(index)})
        result = self.check()
        self.assertEqual(len(result["conflicts"]), 1)
        self.assertIn("same", result["conflicts"][0])
        self.assertIn("ещё 1", result["conflicts"][0])

    def test_unknown_metadata_and_opaque_ranges_do_not_claim_compatibility(self):
        self.jar("unknown.jar", {})
        self.jar("base.jar", {"id": "base", "version": "release-custom"})
        self.jar("other.jar", {"id": "other", "version": "1", "breaks": {"base": ">=2"}})
        result = self.check()
        self.assertFalse(result["blocked"])
        self.assertEqual(result["status"], "warnings")
        self.assertEqual(result["summary"]["described"], 2)
        self.assertEqual(result["summary"]["unknown"], 1)
        self.assertTrue(result["summary"]["partial"])
        self.assertTrue(any("возможна несовместимость" in value for value in result["warnings"]))

    def test_metadata_not_filenames_determine_conflicts_and_notice_explains_limits(self):
        self.jar("optifine.jar", {"id": "example_one", "version": "1"})
        self.jar("sodium.jar", {"id": "example_two", "version": "2"})
        result = self.check()
        self.assertEqual(result["status"], "clear")
        self.assertFalse(result["conflicts"])
        self.assertFalse(result["warnings"])
        self.assertIn("в игре", result["notice"])

    def test_frequent_poll_uses_snapshot_then_stats_without_hashing_or_rereading_archives(self):
        self.jar("a.jar", {"id": "a", "version": "1"})
        with patch.object(compatibility, "file_stamp", side_effect=AssertionError("advisory must not hash")), \
                patch.object(compatibility.os, "scandir", wraps=os.scandir) as scan, \
                patch.object(compatibility._metadata, "__wrapped__", wraps=compatibility._metadata.__wrapped__) as read, \
                patch.object(compatibility, "time", wraps=compatibility.time) as clock:
            clock.monotonic.return_value = 10
            first = self.check()
            self.assertEqual(scan.call_count, 1)
            self.assertEqual(read.call_count, 1)
            clock.monotonic.return_value = 10.2
            self.assertEqual(first, self.check())
            self.assertEqual(scan.call_count, 1)
            clock.monotonic.return_value = 12
            self.assertEqual(first, self.check())
            self.assertEqual(scan.call_count, 2)
            self.assertEqual(read.call_count, 1)
            first["warnings"].append("caller mutation")
            self.assertNotIn("caller mutation", self.check()["warnings"])

    def test_refresh_reloads_metadata_even_when_editor_preserves_the_entire_stat_key(self):
        self.jar("a.jar", {"id": "a", "version": "1", "depends": {"minecraft": "1.20.1"}})
        with patch.object(compatibility, "_advisory_stamp", return_value=(100, 10, 10, 1, 1)):
            before = self.check()
            self.jar("a.jar", {"id": "a", "version": "1", "depends": {"minecraft": "1.19.4"}})
            self.assertEqual(self.check()["revision"], before["revision"])
            after = self.check(refresh=True)
            self.assertTrue(after["blocked"])
            self.assertNotEqual(after["revision"], before["revision"])
            self.assertEqual(after["revision"], self.check(refresh=True)["revision"])
            self.assertEqual(after["revision"], self.check()["revision"])

    def test_toggle_and_profile_changes_invalidate_revision(self):
        path = self.jar("a.jar", {"id": "a", "version": "1", "depends": {"minecraft": "1.20.1"}})
        before = self.check()
        directory = self.folder.stat()
        path.rename(path.with_name(path.name + ".disabled"))
        os.utime(self.folder, ns=(directory.st_atime_ns, directory.st_mtime_ns + 100000000))
        disabled = self.check()
        self.assertNotEqual(before["revision"], disabled["revision"])
        self.assertEqual(disabled["summary"]["checked"], 0)
        self.assertEqual(disabled["summary"]["disabled"], 1)
        with self.store.connection() as database:
            database.execute("UPDATE profiles SET version=? WHERE id=?", ("1.21.1", self.pid))
        self.assertNotEqual(disabled["revision"], self.check()["revision"])

    def test_redirected_jars_are_not_read_and_redirected_mods_folder_is_rejected(self):
        outside = self.root / "external.jar"
        with zipfile.ZipFile(outside, "w") as archive:
            archive.writestr("fabric.mod.json", json.dumps({"id": "outside", "version": "1"}))
        link = self.folder / "link.jar"
        try:
            link.symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("Creating symlinks requires OS support/permission")
        result = self.check()
        self.assertEqual(result["summary"]["checked"], 0)
        self.assertEqual(result["summary"]["unknown"], 1)
        self.assertTrue(result["summary"]["partial"])
        link.unlink()
        self.folder.rmdir()
        destination = self.root / "outside-mods"
        destination.mkdir()
        self.folder.symlink_to(destination, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "перенаправлена"):
            self.check()

    def test_file_and_analysis_budgets_report_partial_results(self):
        for index in range(5):
            self.jar(f"{index}.jar", {"id": f"example_{index}", "version": "1"})
        with patch.object(compatibility, "_INSTANCE_MAX_FILES", 3):
            result = self.check()
        self.assertTrue(result["summary"]["partial"])
        self.assertEqual(result["summary"]["checked"], 3)
        self.assertEqual(result["status"], "warnings")
        meta = compatibility.Metadata(provided={"one": ("One", "1")}, rules=[("required", "missing", ("*",))])
        result = compatibility._evaluate_report(self.store.profile(self.pid), {}, {"one.jar": None}, {"one.jar": meta}, budget=0)
        self.assertTrue(result["partial"])
        self.assertFalse(result["blocked"])
        self.assertTrue(result["warnings"])

    def test_advisory_cache_has_profile_and_file_budgets(self):
        self.jar("a.jar", {"id": "a", "version": "1"})
        with patch.object(compatibility, "_INSTANCE_MAX_PROFILES", 1):
            self.check()
            other = self.store.create("Другая", "1.20.1", "fabric")
            compatibility.instance_report(self.store, other)
            self.assertEqual(len(compatibility._INSTANCE_CACHE), 1)
            self.assertEqual(next(iter(compatibility._INSTANCE_CACHE))[1], other)
        with patch.object(compatibility, "_INSTANCE_MAX_CACHED_FILES", 0):
            self.check()
            self.assertFalse(compatibility._INSTANCE_CACHE)

    def test_timed_partial_snapshot_can_resume_without_rereading_completed_files(self):
        self.jar("a.jar", {"id": "a", "version": "1"})
        self.jar("b.jar", {"id": "b", "version": "1"})
        with patch.object(compatibility, "time", wraps=compatibility.time) as clock:
            clock.monotonic.side_effect = [0, 0, 0, 4, 4]
            partial = self.check()
        self.assertTrue(partial["summary"]["partial"])
        self.assertEqual(partial["summary"]["checked"], 1)
        self.assertEqual(partial["summary"]["unknown"], 1)
        with patch.object(compatibility, "time", wraps=compatibility.time) as clock, \
                patch.object(compatibility._metadata, "__wrapped__", wraps=compatibility._metadata.__wrapped__) as read:
            clock.monotonic.return_value = 10
            complete = self.check()
        self.assertEqual(read.call_count, 1)
        self.assertEqual(complete["status"], "clear")
        self.assertFalse(complete["summary"]["partial"])
        self.assertEqual(complete["summary"]["checked"], 2)
        self.assertNotEqual(partial["revision"], complete["revision"])

    def test_large_valid_dependency_chain_does_not_exhaust_warning_budget(self):
        mods = {}
        for index in range(400):
            key = f"mod_{index}"
            rules = [("required", "minecraft", ("1.20.1",))]
            if index:
                rules.append(("required", f"mod_{index - 1}", (">=1.0",)))
            mods[key + ".jar"] = compatibility.Metadata(
                provided={key: (key, "1.0")}, direct={key}, rules=rules,
            )
        result = compatibility._evaluate_report(self.store.profile(self.pid), {}, mods, mods, budget=100000)
        self.assertFalse(result.get("partial"))
        self.assertFalse(result["warnings"])
        self.assertFalse(result["conflicts"])
        self.assertEqual(len(result["required"]), 399)
        self.assertTrue(all(row["installed"] for row in result["required"]))

    def test_many_declared_conflicts_return_a_bounded_partial_report(self):
        mods = {"owner.jar": compatibility.Metadata(
            provided={"owner": ("Owner", "1")}, direct={"owner"},
            rules=[("soft", "shared", ("*",))],
        )}
        for index in range(600):
            mods[f"provider-{index}.jar"] = compatibility.Metadata(provided={"shared": ("Shared", "1")})
        result = compatibility._evaluate_report(self.store.profile(self.pid), {}, mods, mods, budget=100000)
        self.assertTrue(result["partial"])
        self.assertLessEqual(len(result["warnings"]), 257)


if __name__ == "__main__":
    unittest.main()
