import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from launcher import e4steam, game
from main import App


class CreateBuildTests(unittest.TestCase):
    def setUp(self):
        data = tempfile.TemporaryDirectory()
        self.addCleanup(data.cleanup)
        self.app = App(Path(data.name))
        self.addCleanup(self.app.close)

    def test_new_data_stays_empty_through_restart_without_seeding_instances(self):
        for app in (self.app, App(self.app.store.root)):
            self.addCleanup(app.close)
            state = app.state()
            self.assertEqual(state["profiles"], [])
            self.assertEqual(state["active"], "")
            self.assertEqual(state["deletedProfiles"], [])
            self.assertEqual(
                state["contents"], {"mods": [], "shaderpacks": [], "resourcepacks": []}
            )
            self.assertFalse(state["steam"]["supported"])
            self.assertEqual(list(app.store.instances.iterdir()), [])

    def test_upgrade_preserves_both_original_profile_names_and_custom_data(self):
        store = self.app.store
        fabric = store.create("Остров друзей", "1.20.1", "fabric")
        forge = store.create("Остров друзей · Forge", "1.20.1", "forge")
        level = store.folder(fabric) / "saves" / "Первый мир" / "level.dat"
        level.parent.mkdir(parents=True)
        level.write_bytes(b"existing world")
        archived = store.create("Перенесено", "1.19.2", "vanilla")
        store.move_profile(archived)
        store.set_many({"active": forge, "nickname": "OldPlayer"})
        with store.connection() as db:
            db.execute("DELETE FROM settings WHERE key='steamStarterAdded'")
        reopened = App(store.root)
        self.addCleanup(reopened.close)
        state = reopened.state()
        self.assertEqual([p["id"] for p in state["profiles"]], [fabric, forge])
        self.assertEqual([p["id"] for p in state["deletedProfiles"]], [archived])
        self.assertEqual(state["active"], forge)
        self.assertEqual(state["nickname"], "OldPlayer")
        self.assertEqual(level.read_bytes(), b"existing world")

    def result(self, job):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            state = self.app.job_snapshot()
            if state["id"] == job["job"] and not state["busy"]:
                return state
            time.sleep(0.01)
        self.fail("Creation job timed out")

    def test_all_normal_builds_are_created_without_steam_network_or_payload(self):
        store = self.app.store
        with patch.object(e4steam, "ensure", side_effect=AssertionError("public builds never install Steam")):
            for loader in ("vanilla", "fabric", "forge", "quilt", "neoforge"):
                result = self.app.action("create", dict(name=loader, loader=loader, version="1.20.2" if loader == "neoforge" else "1.20.1"))
                self.assertTrue(result["ok"])
                pid = store.get("active")
                self.assertEqual(store.profile(pid)["loader"], loader)
                self.assertEqual(list((store.folder(pid) / "mods").iterdir()), [])
        self.assertEqual(len(store.all()), 5)
        self.assertFalse((store.root / "steam-mod-cache").exists())

    def test_vanilla_and_old_releases_can_be_created_offline(self):
        with patch.object(e4steam, "ensure") as ensure:
            for loader, version in (("vanilla", "1.20.1"), ("forge", "1.7.10")):
                self.app.action(
                    "create", dict(name=version, loader=loader, version=version)
                )
                self.assertEqual(
                    self.app.store.profile(self.app.store.get("active"))["loader"],
                    loader,
                )
            ensure.assert_not_called()

    def test_release_catalog_initial_offline_refresh_and_legacy_cache(self):
        self.app.store.set("versions", '["1.20.1"]')
        bundled = self.app.state()["versions"]
        self.assertGreaterEqual(len(bundled), 103)
        self.assertEqual(bundled[-1], "1.0")
        self.assertIn("26.3", bundled)
        with patch.object(game, "version_catalog", side_effect=OSError("offline")):
            with self.assertRaisesRegex(OSError, "offline"):
                self.app.refresh_releases()
            self.assertEqual(self.app.state()["versions"], bundled)
        updated = ["27.1", *bundled]
        full = [{"id": version, "type": "release"} for version in updated]
        full.insert(1, {"id": "27.1-snapshot-1", "type": "snapshot"})
        with patch.object(game, "version_catalog", return_value=full) as get:
            self.assertEqual(self.app.refresh_releases(), updated)
            self.assertEqual(self.app.refresh_releases(), updated)
            get.assert_called_once()
        self.assertEqual(self.app.version_catalog()[:len(full)], full)
        reopened = App(self.app.store.root)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.state()["versions"], updated)
        self.assertEqual(reopened.version_catalog()[:len(full)], full)
        with patch.object(game, "version_catalog", return_value=full) as get:
            self.assertEqual(reopened.refresh_releases(force=True), updated)
            get.assert_called_once()
