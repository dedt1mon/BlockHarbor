"""Public rename action is an atomic title update only, including after an upgrade."""

from pathlib import Path
import tempfile
import unittest

from launcher.store import Store
from main import App


class RenameTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.app = App(self.root)
        self.addCleanup(self.app.close)
        self.pid = self.app.store.create("Test", "1.21.1", "neoforge")

    def change(self, name, **extra):
        return self.app.action("renameBuild", {"id": self.pid, "expected": "Test", "name": name, **extra})

    def test_title_only_persists_without_recreating_content(self):
        folder = self.app.store.folder(self.pid)
        for rel in ("saves/Мир/level.dat", "mods/own.jar"):
            member = folder / rel
            member.parent.mkdir(exist_ok=True, parents=True)
            member.write_bytes(b"untouched")
        self.assertEqual(self.change("  Мой мир 2  ")["name"], "Мой мир 2")
        reopened = Store(self.root)
        self.assertEqual(reopened.profile(self.pid)["name"], "Мой мир 2")
        self.assertEqual(reopened.folder(self.pid), folder)
        self.assertEqual(self.app.store.get("active"), self.pid)
        for rel in ("saves/Мир/level.dat", "mods/own.jar"):
            self.assertEqual((folder / rel).read_bytes(), b"untouched")

    def test_bad_fields_stale_editor_and_cross_profile_id_rejected(self):
        for name in ("", " ", True, 4, "a" * 49, "bad\nname"):
            with self.assertRaises(ValueError):
                self.change(name)
        for fields in ({"id": "../other"}, {"loader": "vanilla"}, {"admin": True}, {"expected": "Older"}):
            with self.assertRaises(ValueError):
                self.change("Next", **fields)
        title = "Дом ' и <друзья>"
        self.change(title)
        with self.assertRaises(ValueError):
            self.change("Another window")
        self.assertEqual(self.app.store.profile(self.pid)["name"], title)
