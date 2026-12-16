import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from launcher import game_runs, lifecycle


class GameRunDirectoryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.pid = "a" * 32
        self.source = self.root / "instances" / self.pid
        self.source.mkdir(parents=True)

    @staticmethod
    def put(root, name, value):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value)
        return path

    def prepare(self, slot=1):
        return game_runs.prepare(self.root, self.pid, self.source, slot)

    def test_junction_substitution_paths_match_only_the_expected_drive_and_directory(self):
        from pathlib import PureWindowsPath
        expected = PureWindowsPath(r"C:\Игры\instances\abc\saves")
        for prefix in ("", "\\\\?\\", "\\??\\"):
            self.assertEqual(PureWindowsPath(game_runs._junction_name(prefix + str(expected))), expected)
            for other in (r"D:\Игры\instances\abc\saves", r"C:\Игры\instances\def\saves",
                          r"C:\Игры\instances\abc\saves\..\saves", r"\Игры\instances\abc\saves"):
                self.assertNotEqual(PureWindowsPath(game_runs._junction_name(prefix + other)), expected)
        self.assertEqual(game_runs._junction_name(r"\\?\UNC\server\folder\file"), r"\\server\folder\file")

    def test_shared_library_only_links_its_real_saves_and_purge_never_walks_the_link(self):
        source = self.put(self.source, "saves/one/level.dat", b"one")
        extra = game_runs.prepare(self.root, self.pid, self.source, 1, share_worlds=True)
        self.assertTrue(source.samefile(extra / "saves/one/level.dat"))
        self.put(extra, "saves/two/level.dat", b"two")
        self.assertEqual((self.source / "saves/two/level.dat").read_bytes(), b"two")
        self.assertEqual(game_runs.prepare(self.root, self.pid, self.source, 1, share_worlds=True), extra)
        game_runs.purge_owned(self.root, self.pid)
        self.assertFalse(extra.exists())
        self.assertEqual(source.read_bytes(), b"one")
        self.assertEqual((self.source / "saves/two/level.dat").read_bytes(), b"two")

    def test_shared_saves_survive_archive_restore_and_purge_of_dangling_link(self):
        self.put(self.source, "saves/one/level.dat", b"keep")
        extra = game_runs.prepare(self.root, self.pid, self.source, 1, share_worlds=True)
        archived = self.root / "archive"
        self.source.rename(archived)
        self.assertFalse((extra / "saves/one/level.dat").exists())
        archived.rename(self.source)
        self.assertEqual((extra / "saves/one/level.dat").read_bytes(), b"keep")
        self.source.rename(archived)
        game_runs.purge_owned(self.root, self.pid)
        self.assertFalse(extra.exists())
        self.assertEqual((archived / "saves/one/level.dat").read_bytes(), b"keep")

    def test_shared_saves_keep_legacy_worlds_separate_and_reject_foreign_links(self):
        extra = self.prepare()
        self.put(extra, "saves/one/level.dat", b"legacy")
        self.put(self.source, "saves/one/level.dat", b"mine")
        game_runs.prepare(self.root, self.pid, self.source, 1, share_worlds=True)
        legacy, = extra.glob("saves-before-sharing-*")
        self.assertEqual((legacy / "one/level.dat").read_bytes(), b"legacy")
        self.assertEqual((extra / "saves/one/level.dat").read_bytes(), b"mine")
        second = self.prepare(2)
        external = self.root / "external"
        self.put(external, "world/level.dat", b"protected")
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(external), str(second / "saves"))
        else:
            (second / "saves").symlink_to(external, target_is_directory=True)
        with self.assertRaises(ValueError):
            game_runs.prepare(self.root, self.pid, self.source, 2, share_worlds=True)
        with self.assertRaises(ValueError):
            game_runs.purge_owned(self.root, self.pid)
        self.assertEqual((external / "world/level.dat").read_bytes(), b"protected")
        self.assertEqual((extra / "saves/one/level.dat").read_bytes(), b"mine")

    def test_original_slot_is_unchanged(self):
        self.put(self.source, "saves/world/level.dat", b"world")
        self.assertEqual(self.prepare(0), self.source)
        self.assertFalse((self.root / "game-runs").exists())
        self.assertEqual(game_runs.folders(self.root, self.pid), [])

    def test_batch_ui_hints_recheck_external_changes_and_ignore_redirected_paths(self):
        second, redirected, bad_slot = "b" * 32, "c" * 32, "d" * 32
        profiles = [self.pid, second, redirected, bad_slot, "e" * 32]
        self.assertEqual(game_runs.profiles_with_folders(self.root, profiles), set())
        target = self.prepare()
        # Interrupted slots still contain user data and should expose the folder
        # button, although a mutating caller must validate their full manifest.
        interrupted = self.put(self.root / "game-runs" / second, "slot-2/" + game_runs.MARKER, b"{}")
        external = self.root / "external"
        self.put(external, "slot-1/" + game_runs.MARKER, b"{}")
        (self.root / "game-runs" / redirected).symlink_to(external, target_is_directory=True)
        invalid = self.root / "game-runs" / bad_slot
        invalid.mkdir()
        (invalid / "slot-1").symlink_to(external / "slot-1", target_is_directory=True)
        self.put(invalid, "slot-128/" + game_runs.MARKER, b"{}")
        with patch.object(game_runs, "_read_marker", side_effect=AssertionError("UI hints do not authorize access")):
            self.assertEqual(game_runs.profiles_with_folders(self.root, profiles), {self.pid, second})
        interrupted.unlink()
        self.assertEqual(game_runs.profiles_with_folders(self.root, profiles), {self.pid})
        (target / game_runs.MARKER).unlink()
        self.assertEqual(game_runs.profiles_with_folders(self.root, profiles), set())
        interrupted.write_bytes(b"{}")
        self.assertEqual(game_runs.profiles_with_folders(self.root, profiles), {second})

    def test_batch_ui_hints_reject_a_redirected_shared_parent(self):
        external = self.root / "external"
        self.put(external, self.pid + "/slot-1/" + game_runs.MARKER, b"{}")
        (self.root / "game-runs").symlink_to(external, target_is_directory=True)
        with self.assertRaises(ValueError):
            game_runs.profiles_with_folders(self.root, [self.pid])

    def test_additional_window_copies_inputs_without_worlds_logs_or_shared_inodes(self):
        included = {
            "mods/example.jar": b"jar", "config/mod.toml": b"configured",
            "options.txt": b"video settings", "servers.dat": b"server list",
            "shaderpacks/light.zip": b"shader", "resourcepacks/pack.zip": b"resource",
            ".blockharbor-install.json": b'{"id":"neoforge-21.1.267"}',
        }
        omitted = ["saves/world/level.dat", "screenshots/picture.png", "logs/latest.log",
                   "crash-reports/failure.txt", ".fabric/cache.jar", "backups/world.zip",
                   ".blockharbor-room/status.json", ".blockharbor-natives/launch-1/native.dll",
                   "CustomSkinLoader/caches/private.png"]
        for name, value in included.items():
            self.put(self.source, name, value)
        for name in omitted:
            self.put(self.source, name, b"runtime state")
        target = self.prepare()
        self.assertEqual(target, self.root / "game-runs" / self.pid / "slot-1")
        for name, value in included.items():
            with self.subTest(name=name):
                self.assertEqual((target / name).read_bytes(), value)
                self.assertFalse(os.path.samestat((target / name).stat(), (self.source / name).stat()))
        for name in omitted:
            self.assertFalse((target / name).exists(), name)
        (target / "mods/example.jar").write_bytes(b"changed in the additional window")
        self.assertEqual((self.source / "mods/example.jar").read_bytes(), b"jar")

    def test_each_slot_retains_its_own_worlds_screenshots_and_player_settings(self):
        self.put(self.source, "options.txt", b"original settings")
        first, second = self.prepare(1), self.prepare(2)
        self.put(first, "options.txt", b"first settings")
        self.put(first, "saves/first/level.dat", b"first world")
        self.put(first, "screenshots/first.png", b"first screenshot")
        self.put(first, "logs/latest.log", b"first log")
        self.put(second, "options.txt", b"second settings")
        self.put(second, "saves/second/level.dat", b"second world")
        self.prepare(1)
        self.prepare(2)
        self.assertEqual((first / "options.txt").read_bytes(), b"first settings")
        self.assertEqual((second / "options.txt").read_bytes(), b"second settings")
        self.assertEqual((self.source / "options.txt").read_bytes(), b"original settings")
        self.assertEqual((first / "saves/first/level.dat").read_bytes(), b"first world")
        self.assertEqual((first / "screenshots/first.png").read_bytes(), b"first screenshot")
        self.assertEqual((first / "logs/latest.log").read_bytes(), b"first log")
        self.assertFalse((second / "saves/first").exists())
        self.assertEqual([row["slot"] for row in game_runs.folders(self.root, self.pid)], [1, 2])
        self.assertEqual(game_runs.folder(self.root, self.pid, 2), second)

    def test_build_changes_refresh_mods_and_back_up_diverged_local_config(self):
        self.put(self.source, "mods/old.jar", b"old mod")
        self.put(self.source, "config/mod.toml", b"original config")
        target = self.prepare()
        self.put(target, "config/mod.toml", b"local customization")
        self.put(self.source, "config/mod.toml", b"updated build config")
        (self.source / "mods/old.jar").unlink()
        self.put(self.source, "mods/new.jar", b"new mod")
        self.prepare()
        self.assertFalse((target / "mods/old.jar").exists())
        self.assertEqual((target / "mods/new.jar").read_bytes(), b"new mod")
        self.assertEqual((target / "config/mod.toml").read_bytes(), b"updated build config")
        backups = list((target / game_runs.BACKUPS).glob("*/config/mod.toml"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), b"local customization")

    def test_case_only_rename_is_rejected_before_changing_a_ready_slot(self):
        source = self.put(self.source, "mods/Example.jar", b"original")
        target = self.prepare()
        manifest = (target / game_runs.MARKER).read_bytes()
        renamed = source.with_name("example.jar")
        source.rename(renamed)
        with self.assertRaisesRegex(ValueError, "регистр"):
            self.prepare()
        self.assertEqual((target / game_runs.MARKER).read_bytes(), manifest)
        self.assertEqual((target / "mods/Example.jar").read_bytes(), b"original")
        self.assertEqual([path.name for path in (target / "mods").iterdir()], ["Example.jar"])
        self.assertEqual(len(game_runs.folders(self.root, self.pid)), 1)
        renamed.rename(source)
        self.assertEqual(self.prepare(), target)

    def test_removed_mutable_file_preserves_local_changes_but_removes_unchanged_input(self):
        self.put(self.source, "config/first.toml", b"original")
        self.put(self.source, "config/second.toml", b"original")
        target = self.prepare()
        self.put(target, "config/first.toml", b"player preference")
        (self.source / "config/first.toml").unlink()
        (self.source / "config/second.toml").unlink()
        self.prepare()
        self.assertEqual((target / "config/first.toml").read_bytes(), b"player preference")
        self.assertFalse((target / "config/second.toml").exists())

    def test_unchanged_large_input_is_reused_without_rewriting_or_rehashing(self):
        self.put(self.source, "mods/example.jar", b"jar" * 100_000)
        target = self.prepare()
        before = (target / "mods/example.jar").stat()
        with patch.object(game_runs, "_snapshot", wraps=game_runs._snapshot) as snapshot:
            self.prepare()
        after = (target / "mods/example.jar").stat()
        self.assertEqual((before.st_ino, before.st_mtime_ns), (after.st_ino, after.st_mtime_ns))
        snapshot.assert_not_called()

    def test_cancellation_during_staging_preserves_the_previous_ready_slot(self):
        self.put(self.source, "mods/example.jar", b"original")
        target = self.prepare()
        self.put(target, "saves/world/level.dat", b"keep this world")
        self.put(self.source, "mods/example.jar", b"updated")
        original = game_runs._snapshot
        scope = lifecycle.CancellationScope()

        def cancel_after_copy(source, destination=None):
            result = original(source, destination)
            if destination is not None:
                scope.cancel()
            return result

        with lifecycle.bind(scope), patch.object(game_runs, "_snapshot", side_effect=cancel_after_copy):
            with self.assertRaises(lifecycle.OperationCancelled):
                self.prepare()
        self.assertEqual((target / "mods/example.jar").read_bytes(), b"original")
        self.assertEqual((target / "saves/world/level.dat").read_bytes(), b"keep this world")
        self.assertEqual(len(game_runs.folders(self.root, self.pid)), 1)
        self.assertFalse(list(target.parent.glob("game-run-*")))
        self.prepare()
        self.assertEqual((target / "mods/example.jar").read_bytes(), b"updated")

    def test_partial_publication_reconciles_new_inputs_even_if_source_changes_before_retry(self):
        self.put(self.source, "mods/old.jar", b"original")
        target = self.prepare()
        self.put(target, "saves/world/level.dat", b"never remove")
        (self.source / "mods/old.jar").unlink()
        self.put(self.source, "mods/a.jar", b"complete first file")
        self.put(self.source, "mods/b.jar", b"complete second file")
        original = os.replace
        copied = 0

        def fail_second_input(source, destination):
            nonlocal copied
            if "inputs" in Path(source).parts:
                copied += 1
                if copied == 2:
                    raise OSError("simulated disk failure")
            return original(source, destination)

        with patch.object(game_runs.os, "replace", side_effect=fail_second_input):
            with self.assertRaisesRegex(OSError, "simulated"):
                self.prepare()
        self.assertEqual((target / "mods/a.jar").read_bytes(), b"complete first file")
        self.assertEqual(game_runs.folders(self.root, self.pid), [])
        with patch.object(game_runs, "_read_marker", side_effect=AssertionError("UI hint must not parse manifests")):
            self.assertTrue(game_runs.has_folders(self.root, self.pid))
        (self.source / "mods/a.jar").unlink()
        self.prepare()
        self.assertFalse((target / "mods/a.jar").exists())
        self.assertFalse((target / "mods/old.jar").exists())
        self.assertEqual((target / "mods/b.jar").read_bytes(), b"complete second file")
        self.assertEqual((target / "saves/world/level.dat").read_bytes(), b"never remove")
        self.assertEqual(len(game_runs.folders(self.root, self.pid)), 1)

    def test_redirected_sources_and_destinations_are_rejected_without_external_writes(self):
        external = self.root / "external"
        external.mkdir()
        outside = self.put(external, "private.txt", b"private")
        source_link = self.source / "config"
        source_link.symlink_to(external, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.prepare()
        source_link.unlink()
        self.put(self.source, "options.txt", b"original")
        target = self.prepare()
        (target / "options.txt").unlink()
        (target / "options.txt").symlink_to(outside)
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertEqual(outside.read_bytes(), b"private")

    def test_live_world_symlink_is_not_followed_or_copied(self):
        external = self.root / "external"
        external.mkdir()
        self.put(external, "level.dat", b"active world")
        (self.source / "saves").symlink_to(external, target_is_directory=True)
        target = self.prepare()
        self.assertFalse((target / "saves").exists())
        self.assertEqual((external / "level.dat").read_bytes(), b"active world")

    def test_hardlinked_runtime_file_is_rejected(self):
        self.put(self.source, "options.txt", b"original")
        target = self.prepare()
        (target / "options.txt").unlink()
        os.link(self.source / "options.txt", target / "options.txt")
        with self.assertRaisesRegex(ValueError, "связан"):
            self.prepare()
        self.assertEqual((self.source / "options.txt").read_bytes(), b"original")

    @unittest.skipIf(os.name == "nt", "POSIX integration for the fallback world lock")
    def test_an_unregistered_live_world_is_never_refreshed(self):
        self.put(self.source, "mods/example.jar", b"original")
        target = self.prepare()
        lock = self.put(target, "saves/world/session.lock", b"locked")
        self.put(self.source, "mods/example.jar", b"updated")
        child = subprocess.Popen([sys.executable, "-c", (
            "import fcntl,sys; handle=open(sys.argv[1],'r+b'); "
            "fcntl.lockf(handle,fcntl.LOCK_EX); print('ready',flush=True); sys.stdin.read()"
        ), str(lock)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(child.stdout.readline().strip(), "ready")
            with self.assertRaisesRegex(ValueError, "заняты"):
                self.prepare()
            self.assertEqual((target / "mods/example.jar").read_bytes(), b"original")
            # A different idle slot is still available while this one runs.
            self.assertEqual((self.prepare(2) / "mods/example.jar").read_bytes(), b"updated")
        finally:
            child.terminate()
            child.communicate(timeout=10)

    def test_foreign_or_corrupt_slots_are_not_listed_or_overwritten(self):
        target = self.prepare(1)
        self.prepare(2)
        marker = target / game_runs.MARKER
        record = json.loads(marker.read_text("utf-8"))
        record["profile"] = "b" * 32
        marker.write_text(json.dumps(record), "utf-8")
        with self.assertRaises(ValueError):
            self.prepare(1)
        self.assertEqual([row["slot"] for row in game_runs.folders(self.root, self.pid)], [2])
        self.assertEqual(json.loads(marker.read_text("utf-8"))["profile"], "b" * 32)

    def test_manifest_paths_cannot_escape_slot_or_modify_player_data(self):
        self.put(self.source, "options.txt", b"original")
        target = self.prepare()
        marker = target / game_runs.MARKER
        record = json.loads(marker.read_text("utf-8"))
        entry = record["files"]["options.txt"]
        for name in ("../outside.txt", "/", "/tmp/escape", "C:/outside", "saves/world/level.dat"):
            with self.subTest(path=name):
                record["files"] = {name: entry}
                marker.write_text(json.dumps(record), "utf-8")
                with self.assertRaises(ValueError):
                    self.prepare()

    def test_copy_limits_leave_an_incomplete_slot_recoverable(self):
        self.put(self.source, "first.txt", b"one")
        self.put(self.source, "second.txt", b"two")
        with patch.object(game_runs, "MAX_FILES", 1):
            with self.assertRaisesRegex(ValueError, "слишком"):
                self.prepare()
        self.assertEqual(game_runs.folders(self.root, self.pid), [])
        target = self.prepare()
        self.assertEqual((target / "first.txt").read_bytes(), b"one")
        with patch.object(game_runs, "MAX_BYTES", 5):
            with self.assertRaises(ValueError):
                self.prepare(2)
        self.assertEqual((target / "second.txt").read_bytes(), b"two")

    def test_permanent_purge_removes_all_owned_slot_data_and_can_be_repeated(self):
        self.put(self.source, "mods/example.jar", b"original")
        first, second = self.prepare(1), self.prepare(2)
        self.put(first, "saves/world/level.dat", b"first world")
        self.put(second, "screenshots/test.png", b"second screenshot")
        game_runs.purge_owned(self.root, self.pid)
        self.assertFalse(first.parent.exists())
        self.assertEqual((self.source / "mods/example.jar").read_bytes(), b"original")
        game_runs.purge_owned(self.root, self.pid)

    def test_purge_rejects_links_before_removing_any_slot_or_external_data(self):
        first, second = self.prepare(1), self.prepare(2)
        self.put(first, "saves/world/level.dat", b"keep first world")
        external = self.root / "external"
        self.put(external, "level.dat", b"keep external world")
        (second / "saves").symlink_to(external, target_is_directory=True)
        with self.assertRaises(ValueError):
            game_runs.purge_owned(self.root, self.pid)
        self.assertEqual((first / "saves/world/level.dat").read_bytes(), b"keep first world")
        self.assertEqual((external / "level.dat").read_bytes(), b"keep external world")
        self.assertTrue((second / "saves").is_symlink())

    @unittest.skipIf(os.name == "nt", "POSIX integration for the fallback world lock")
    def test_purge_checks_every_slot_lock_before_removing_the_first_slot(self):
        first, second = self.prepare(1), self.prepare(2)
        self.put(first, "saves/world/level.dat", b"keep first world")
        lock = self.put(second, "saves/world/session.lock", b"locked")
        child = subprocess.Popen([sys.executable, "-c", (
            "import fcntl,sys; handle=open(sys.argv[1],'r+b'); "
            "fcntl.lockf(handle,fcntl.LOCK_EX); print('ready',flush=True); sys.stdin.read()"
        ), str(lock)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(child.stdout.readline().strip(), "ready")
            with self.assertRaisesRegex(ValueError, "заняты"):
                game_runs.purge_owned(self.root, self.pid)
            self.assertEqual((first / "saves/world/level.dat").read_bytes(), b"keep first world")
            self.assertEqual(lock.read_bytes(), b"locked")
        finally:
            child.terminate()
            child.communicate(timeout=10)

    def test_interrupted_permanent_purge_retains_ownership_for_retry(self):
        target = self.prepare()
        self.put(target, "saves/world/level.dat", b"world")
        self.put(target, "screenshots/test.png", b"screenshot")
        original = game_runs.shutil.rmtree

        def fail_screenshots(path, *args, **kwargs):
            if Path(path).name == "screenshots":
                raise OSError("simulated disk failure")
            return original(path, *args, **kwargs)

        with patch.object(game_runs.shutil, "rmtree", side_effect=fail_screenshots):
            with self.assertRaisesRegex(OSError, "simulated"):
                game_runs.purge_owned(self.root, self.pid)
        self.assertTrue((target / game_runs.MARKER).is_file())
        game_runs.purge_owned(self.root, self.pid)
        self.assertFalse(target.parent.exists())


if __name__ == "__main__":
    unittest.main()
