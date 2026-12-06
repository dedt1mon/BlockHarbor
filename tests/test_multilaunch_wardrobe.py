import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from launcher import aliases, game_runs, game_wardrobe, skins
from launcher.experience import Experience
from launcher.store import Store
from tests.test_game_wardrobe import jar_blob


class MultiLaunchWardrobeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.store = Store(self.root)
        self.pid = self.store.create("KingdomWars", "1.21.1", "neoforge")
        self.source = self.store.folder(self.pid)
        self.experience = Experience(self.store, running=lambda _: True)
        releases = {}
        for attribute, mod_id, version in (("_QUICKSKIN", "quickskin", "5.0.2"),
                                           ("_ARCHITECTURY", "architectury", "13.0.12")):
            blob = jar_blob(mod_id, version)
            release = aliases.ModRelease(mod_id, frozenset({mod_id}), f"https://cdn.modrinth.com/data/test/{mod_id}.jar",
                                         len(blob), hashlib.sha512(blob).hexdigest())
            self.enterContext(patch.object(game_wardrobe, attribute, release))
            releases[release] = blob
        self.download = self.enterContext(patch.object(aliases, "_download", side_effect=lambda release: releases[release]))
        self.add_skin(1)

    def add_skin(self, number):
        stream = io.BytesIO()
        Image.new("RGBA", (64, 64), (number * 30, 100, 150, 255)).save(stream, "PNG")
        digest = skins.save_texture(self.root, stream.getvalue())
        with self.store.connection() as db:
            db.execute("INSERT INTO wardrobe(id,name,digest,model,created) VALUES(?,?,?,?,?)",
                       (f"{number:032x}", f"Skin {number}", digest, "classic", number))

    def slot(self, number):
        return game_runs.prepare(self.root, self.pid, self.source, number)

    def test_launch_hook_prepares_the_selected_window_only(self):
        additional = self.slot(1)
        result = self.experience.prepare_game_wardrobe(self.pid, loader_version="21.1.77", instance_dir=additional)
        self.assertTrue(result["ready"])
        self.assertEqual(result["count"], 1)
        self.assertEqual(len(list((additional / "quickskin/uploads/skins").glob("*.png"))), 1)
        self.assertEqual(len(list((additional / "mods").glob("*.jar"))), 2)
        self.assertFalse((self.source / "quickskin").exists())
        self.assertEqual(list((self.source / "mods").glob("*.jar")), [])

    def test_new_wardrobe_choices_reach_every_existing_window_without_resetting_native_selections(self):
        targets = [self.source, self.slot(1), self.slot(2)]
        settings = {}
        for index, target in enumerate(targets):
            self.assertTrue(self.experience.prepare_game_wardrobe(self.pid, loader_version="21.1.77", instance_dir=target)["ready"])
            file = target / "config/quickskin-client.json"
            settings[file] = json.dumps({"activeSkinHash": f"native-choice-{index}"}).encode()
            file.write_bytes(settings[file])
        downloaded = self.download.call_count
        self.add_skin(2)
        results = self.experience.sync_game_wardrobes()
        self.assertEqual({row["slot"] for row in results}, {0, 1, 2})
        self.assertTrue(all(row["ready"] for row in results))
        self.assertEqual(self.download.call_count, downloaded, "event sync must never install mods")
        for target in targets:
            self.assertEqual(len(list((target / "quickskin/uploads/skins").glob("*.png"))), 2)
        for file, value in settings.items():
            self.assertEqual(file.read_bytes(), value)

    def test_launch_hook_rejects_an_unowned_path_without_writes(self):
        external = self.root / "external" / "slot-1"
        external.mkdir(parents=True)
        self.slot(1)
        result = self.experience.prepare_game_wardrobe(self.pid, loader_version="21.1.77", instance_dir=external)
        self.assertFalse(result["ready"])
        self.assertIn("warning", result)
        self.assertEqual(list(external.iterdir()), [])
        self.download.assert_not_called()

    def test_invalid_slot_does_not_prevent_updating_other_windows(self):
        first, second = self.slot(1), self.slot(2)
        for target in (self.source, first, second):
            self.assertTrue(self.experience.prepare_game_wardrobe(self.pid, loader_version="21.1.77", instance_dir=target)["ready"])
        (first / game_runs.MARKER).write_text("invalid", "utf-8")
        self.add_skin(2)
        results = self.experience.sync_game_wardrobes()
        self.assertEqual({row["slot"] for row in results}, {0, 2})
        self.assertEqual(len(list((first / "quickskin/uploads/skins").glob("*.png"))), 1)
        self.assertEqual(len(list((second / "quickskin/uploads/skins").glob("*.png"))), 2)


if __name__ == "__main__":
    unittest.main()
