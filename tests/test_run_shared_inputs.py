"""Explicit common-file selection stays bounded, private and profile-owned."""

from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch

from launcher import run_manifest, run_shared_inputs as shared
from launcher.store import Store


class SharedFixture:
    def __init__(self, test, *, root=None):
        self.root = (Path(test.enterContext(tempfile.TemporaryDirectory())) / "Данные с пробелами").resolve() if root is None else Path(root)
        self.store = Store(self.root)
        self.profile = self.store.create("Общие файлы", "1.21.1", "neoforge")
        self.folder = self.store.folder(self.profile)

    @staticmethod
    def put(folder, relative, data):
        path = Path(folder) / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def write(self, relative, data=b"reviewed shared input\n"):
        return self.put(self.folder, relative, data)

    def describe(self):
        return shared.describe(self.store, self.profile)

    def select(self, paths):
        return shared.save(self.store, self.profile, paths, self.describe()["revision"])

    @property
    def key(self):
        return "runSharedInputs:" + self.profile


class SharedInputSelectionTests(unittest.TestCase):
    def setUp(self):
        self.fixture = SharedFixture(self)
        self.root, self.store = self.fixture.root, self.fixture.store
        self.profile, self.folder = self.fixture.profile, self.fixture.folder
        self.enterContext(patch.object(socket, "create_connection", side_effect=AssertionError("No network for selection")))
        self.enterContext(patch.object(socket.socket, "connect", side_effect=AssertionError("No network for selection")))

    def test_empty_default_is_read_only_and_profile_bound(self):
        before = self.store.settings()
        with patch.object(run_manifest, "_read_file", side_effect=AssertionError("Inventory must not read file contents")):
            result = self.fixture.describe()
        self.assertEqual(set(result), {"format", "profileId", "name", "revision", "selected", "files", "truncated"})
        self.assertEqual(result["format"], "BlockHarborSharedInputs/2")
        self.assertEqual((result["profileId"], result["name"]), (self.profile, "Общие файлы"))
        self.assertRegex(result["revision"], r"^[a-f0-9]{64}$")
        self.assertEqual((result["selected"], result["files"], result["truncated"]), ([], [], False))
        self.assertEqual(shared.selected(self.store, self.profile), ())
        self.assertEqual(self.store.settings(), before)
        self.assertFalse((self.root / "run-snapshots").exists())

    def test_inventory_lists_only_four_roots_without_contents_or_private_paths(self):
        allowed = {"config/example.toml": "config", "defaultconfigs/recipes.toml": "config",
                   "scripts/start.zs": "script", "kubejs/server_scripts/start.js": "script"}
        for relative in allowed:
            self.fixture.write(relative, b"PRIVATE_CONTENT_NOT_A_PREVIEW")
        forbidden = ("options.txt", "mods/example.jar", "saves/Home/serverconfig/recipe.toml",
                     "logs/latest.log", "screenshots/photo.png", "config/accounts.json",
                     "config/private/token.txt", "scripts/session.json", "kubejs/secrets/key.json")
        for relative in forbidden:
            self.fixture.write(relative, b"PRIVATE_OTHER")
        with patch.object(run_manifest, "_read_file", side_effect=AssertionError("Inventory cannot hash or preview content")):
            result = self.fixture.describe()
        self.assertEqual({row["path"]: row["kind"] for row in result["files"]}, allowed)
        for row in result["files"]:
            self.assertEqual(set(row), {"path", "kind", "size"})
            self.assertEqual(row["size"], len(b"PRIVATE_CONTENT_NOT_A_PREVIEW"))
        public = json.dumps(result, ensure_ascii=False)
        self.assertNotIn(str(self.root), public)
        self.assertNotIn("PRIVATE_", public)
        self.assertEqual(result["selected"], [])

    def test_save_persists_canonical_sorted_selection_across_store_reopen(self):
        paths = ["scripts/start.zs", "config/example.toml", "kubejs/server_scripts/start.js"]
        for relative in paths:
            self.fixture.write(relative)
        before_files = {relative: (self.folder / relative).read_bytes() for relative in paths}
        result = self.fixture.select(paths)
        self.assertEqual(result, self.fixture.describe())
        self.assertEqual(result["selected"], sorted(paths))
        self.assertEqual(shared.selected(Store(self.root), self.profile), tuple(sorted(paths)))
        persisted = json.loads(self.store.get(self.fixture.key))
        self.assertEqual(persisted, {"format": "BlockHarborSharedInputSelection/2", "paths": sorted(paths)})
        self.assertEqual({relative: (self.folder / relative).read_bytes() for relative in paths}, before_files)
        self.assertFalse((self.root / "run-snapshots").exists())

    def test_one_profile_selection_does_not_change_another_or_active(self):
        other = self.store.create("Другая сборка", "1.21.1", "neoforge")
        self.fixture.write("scripts/start.zs")
        active = self.store.get("active")
        self.fixture.select(["scripts/start.zs"])
        self.assertEqual(shared.selected(self.store, other), ())
        self.assertEqual(self.store.get("active"), active)
        self.assertEqual(shared.describe(self.store, other)["selected"], [])

    def test_empty_selection_is_explicit_and_does_not_delete_user_files(self):
        path = self.fixture.write("config/example.toml")
        self.fixture.select(["config/example.toml"])
        result = self.fixture.select([])
        self.assertEqual(result["selected"], [])
        self.assertEqual(shared.selected(self.store, self.profile), ())
        self.assertEqual(path.read_bytes(), b"reviewed shared input\n")

    def test_stale_revision_from_another_editor_cannot_overwrite_new_selection(self):
        for relative in ("config/example.toml", "scripts/start.zs"):
            self.fixture.write(relative)
        stale = self.fixture.describe()["revision"]
        self.fixture.select(["config/example.toml"])
        with self.assertRaises(ValueError):
            shared.save(Store(self.root), self.profile, ["scripts/start.zs"], stale)
        self.assertEqual(shared.selected(self.store, self.profile), ("config/example.toml",))

    def test_other_profile_revision_and_malformed_revision_do_not_authorize_save(self):
        self.fixture.write("config/example.toml")
        other = self.store.create("Другой профиль", "1.21.1", "neoforge")
        self.fixture.put(self.store.folder(other), "config/example.toml", b"reviewed shared input\n")
        invalid = [shared.describe(self.store, other)["revision"], "0" * 64, "F" * 64, "x", None, 0, True]
        for revision in invalid:
            with self.subTest(revision=revision), self.assertRaises((ValueError, TypeError)):
                shared.save(self.store, self.profile, ["config/example.toml"], revision)
        self.assertEqual(shared.selected(self.store, self.profile), ())

    def test_invalid_path_shapes_and_private_or_runtime_paths_are_rejected(self):
        self.fixture.write("config/example.toml")
        revision = self.fixture.describe()["revision"]
        bad = (None, "config/example.toml", {}, [None], [1], [True],
               ["config/../options.txt"], ["/etc/passwd"], ["config\\example.toml"],
               ["config/example.toml:secret"], ["config/CON.txt"], ["mods/extra.jar"],
               ["saves/Home/serverconfig/example.toml"], ["config/accounts.json"],
               ["scripts/session.json"], ["kubejs/secrets/key.json"], ["config/missing.toml"],
               ["config"], ["config/example.toml", "config/example.toml"],
               ["config/example.toml", "config/EXAMPLE.toml"])
        for paths in bad:
            with self.subTest(paths=paths), self.assertRaises((ValueError, TypeError, OSError)):
                shared.save(self.store, self.profile, paths, revision)
        self.assertEqual(shared.selected(self.store, self.profile), ())

    def test_saved_record_is_strict_and_malformed_data_is_preserved(self):
        invalid = ("{", "[]", "null", json.dumps({"format": "unknown", "paths": []}),
                   json.dumps({"format": "BlockHarborSharedInputSelection/1", "paths": [], "private": True}),
                   json.dumps({"format": "BlockHarborSharedInputSelection/1", "paths": ["../secret"]}),
                   json.dumps({"format": "BlockHarborSharedInputSelection/1", "paths": ["config/a.toml", "config/a.toml"]}))
        for raw in invalid:
            self.store.set(self.fixture.key, raw)
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                shared.selected(self.store, self.profile)
            self.assertEqual(self.store.get(self.fixture.key), raw)

    def test_selected_count_and_file_size_limits_refuse_before_persisting(self):
        self.fixture.write("config/a.toml", b"a")
        self.fixture.write("config/b.toml", b"bb")
        with patch.object(shared, "MAX_SELECTED", 1):
            with self.assertRaises(ValueError): self.fixture.select(["config/a.toml", "config/b.toml"])
        with patch.object(shared, "MAX_FILE_BYTES", 1):
            revision = self.fixture.describe()["revision"]
            with self.assertRaises(ValueError): shared.save(self.store, self.profile, ["config/b.toml"], revision)
        self.assertEqual(shared.selected(self.store, self.profile), ())

    def test_total_byte_budget_cannot_be_bypassed_by_small_individual_files(self):
        self.fixture.write("config/a.toml", b"aaa")
        self.fixture.write("scripts/start.zs", b"bbb")
        with patch.object(shared, "MAX_TOTAL_BYTES", 5), self.assertRaises(ValueError):
            self.fixture.select(["config/a.toml", "scripts/start.zs"])
        self.assertEqual(shared.selected(self.store, self.profile), ())

    def test_inventory_count_limits_report_truncation_without_selecting_omitted_files(self):
        for index in range(5):
            self.fixture.write(f"config/{index}.toml")
        with patch.object(shared, "MAX_FILES", 2):
            result = self.fixture.describe()
            self.assertTrue(result["truncated"])
            self.assertLessEqual(len(result["files"]), 2)
            omitted = next(f"config/{i}.toml" for i in range(5) if f"config/{i}.toml" not in {row["path"] for row in result["files"]})
            with self.assertRaises(ValueError):
                shared.save(self.store, self.profile, [omitted], result["revision"])
        with patch.object(shared, "MAX_ENTRIES", 2):
            self.assertTrue(self.fixture.describe()["truncated"])
        self.assertEqual(shared.selected(self.store, self.profile), ())

    def test_hardlinks_are_not_listed_or_selectable(self):
        original = self.fixture.write("config/original.toml")
        linked = self.folder / "config/alias.toml"
        os.link(original, linked)
        result = self.fixture.describe()
        self.assertNotIn("config/original.toml", {row["path"] for row in result["files"]})
        self.assertNotIn("config/alias.toml", {row["path"] for row in result["files"]})
        with self.assertRaises((ValueError, OSError)):
            shared.save(self.store, self.profile, ["config/alias.toml"], result["revision"])
        self.assertEqual(linked.read_bytes(), b"reviewed shared input\n")

    def test_symlinked_file_or_directory_never_becomes_a_selection_source(self):
        outside = self.fixture.put(self.root, "outside/shared.toml", b"outside private bytes")
        (self.folder / "config").mkdir(exist_ok=True)
        try:
            (self.folder / "config/link.toml").symlink_to(outside)
            (self.folder / "scripts").symlink_to(outside.parent, target_is_directory=True)
        except OSError as error:
            self.skipTest("Native symlink creation unavailable: " + str(error))
        result = self.fixture.describe()
        self.assertEqual(result["files"], [])
        for relative in ("config/link.toml", "scripts/shared.toml"):
            with self.subTest(relative=relative), self.assertRaises((ValueError, OSError)):
                shared.save(self.store, self.profile, [relative], result["revision"])
        self.assertEqual(outside.read_bytes(), b"outside private bytes")

    def test_selected_file_removed_after_inventory_cannot_be_saved(self):
        path = self.fixture.write("config/example.toml")
        revision = self.fixture.describe()["revision"]
        path.unlink()
        with self.assertRaises((ValueError, OSError)):
            shared.save(self.store, self.profile, ["config/example.toml"], revision)
        self.assertEqual(shared.selected(self.store, self.profile), ())

    def test_known_personal_configs_and_canonical_projection_cannot_be_selected_raw(self):
        forbidden = ("config/neoforge-common.toml", "config/NEOFORGE-COMMON.toml",
                     "config/quickskin-client.json", "config/CustomSkinLoader/CustomSkinLoader.json",
                     "config/e4steam-client.toml", "scripts/passwords.txt")
        for relative in forbidden: self.fixture.write(relative, b"PRIVATE_OR_PROJECTED")
        result = self.fixture.describe()
        self.assertEqual(result["files"], [])
        for relative in forbidden:
            with self.subTest(relative=relative), self.assertRaises(ValueError):
                shared.save(self.store, self.profile, [relative], result["revision"])
        self.assertEqual(shared.selected(self.store, self.profile), ())

    def test_selection_changed_before_transaction_is_not_overwritten(self):
        for relative in ("config/example.toml", "scripts/start.zs"): self.fixture.write(relative)
        revision = self.fixture.describe()["revision"]
        changed = False
        def checkpoint(name, context):
            nonlocal changed
            if name == "before-save" and not changed:
                changed = True
                self.assertEqual(context["profileId"], self.profile)
                self.store.set(self.fixture.key, json.dumps({"format": "BlockHarborSharedInputSelection/1", "paths": ["scripts/start.zs"]}))
        with patch.object(shared, "_checkpoint", side_effect=checkpoint), self.assertRaises(ValueError):
            shared.save(self.store, self.profile, ["config/example.toml"], revision)
        self.assertTrue(changed)
        self.assertEqual(shared.selected(self.store, self.profile), ("scripts/start.zs",))

    def test_directory_replaced_during_inventory_cannot_publish_its_old_file_list(self):
        self.fixture.write("config/example.toml")
        replaced = False
        def checkpoint(name, context):
            nonlocal replaced
            if name == "inventory-scanned" and not replaced:
                replaced = True
                self.assertEqual(context["profileId"], self.profile)
                (self.folder / "config").rename(self.folder / "previous-config")
                self.fixture.write("config/example.toml", b"another directory")
        with patch.object(shared, "_checkpoint", side_effect=checkpoint), self.assertRaises(ValueError):
            self.fixture.describe()
        self.assertTrue(replaced)
        self.assertEqual((self.folder / "previous-config/example.toml").read_bytes(), b"reviewed shared input\n")

    def test_foreign_or_deleted_profile_is_not_an_inventory_authority(self):
        for profile in ("0" * 32, "../private", None, True):
            with self.subTest(profile=profile), self.assertRaises((ValueError, TypeError, OSError)):
                shared.describe(self.store, profile)
        self.store.move_profile(self.profile)
        with self.assertRaises((ValueError, OSError)):
            shared.describe(self.store, self.profile)


if __name__ == "__main__":
    unittest.main()
