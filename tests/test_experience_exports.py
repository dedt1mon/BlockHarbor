import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from launcher.experience import Experience
from launcher.store import Store


class ScreenshotExportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.store = Store(self.root)
        self.pid = self.store.create("Скриншоты", "1.20.1", "fabric")
        self.folder = self.store.folder(self.pid) / "screenshots"
        self.folder.mkdir()
        self.experience = Experience(self.store)
        self.saved = self.root / "Downloads" / "Мой снимок.png"
        writer = patch("launcher.experience.save_to_downloads", return_value=self.saved)
        self.writer = writer.start()
        self.addCleanup(writer.stop)

    @staticmethod
    def image(color=(32, 110, 70), format="PNG"):
        stream = io.BytesIO()
        Image.new("RGB", (1400, 800), color).save(stream, format)
        return stream.getvalue()

    def screenshot(self, name="Мой снимок.png", raw=None):
        path = self.folder / name
        path.write_bytes(raw if raw is not None else self.image())
        return path

    def selected(self):
        item = self.experience.gallery(self.pid)["images"][0]
        return {"id": self.pid, "name": item["name"], "token": item["token"]}

    def test_action_saves_verified_full_original_and_preserves_source_and_selection(self):
        source = self.screenshot()
        raw, modified = source.read_bytes(), source.stat().st_mtime_ns
        selected = self.selected()
        result = self.experience.handle("experienceDownloadScreenshot", selected)
        self.writer.assert_called_once_with(source.name, raw)
        self.assertEqual(source.read_bytes(), raw)
        self.assertEqual(source.stat().st_mtime_ns, modified)
        self.assertEqual(self.selected(), selected)
        self.assertEqual(result["path"], str(self.saved))
        self.assertEqual(result["name"], self.saved.name)
        self.assertIn("Загрузки", result["message"])
        self.assertTrue(result["ok"])
        self.assertIn("experienceDownloadScreenshot", Experience.ACTIONS)
        self.assertNotIn("experienceDownloadScreenshot", Experience.READ_ACTIONS)

    def test_stale_content_and_bad_tokens_never_reach_download_writer(self):
        source = self.screenshot()
        selected = self.selected()
        for token in (None, "", "0" * 64, "x" * 64, [], 1):
            with self.subTest(token=token), self.assertRaises(ValueError):
                self.experience.download_screenshot(self.pid, selected["name"], token)
        source.write_bytes(self.image((130, 40, 50)))
        with self.assertRaisesRegex(ValueError, "изменился"):
            self.experience.handle("experienceDownloadScreenshot", selected)
        self.writer.assert_not_called()

    def test_content_digest_rejects_change_even_if_file_stamp_is_unchanged(self):
        source = self.screenshot()
        selected = self.selected()
        key = self.experience._shot_key(self.pid, source, source.stat())
        source.write_bytes(self.image((130, 40, 50)))
        with patch.object(self.experience, "_shot_key", return_value=key):
            with self.assertRaisesRegex(ValueError, "изменился"):
                self.experience.handle("experienceDownloadScreenshot", selected)
        self.writer.assert_not_called()

    def test_filenames_cannot_escape_screenshot_directory(self):
        source = self.screenshot()
        selected = self.selected()
        for name in (None, "", "../Мой снимок.png", "nested/shot.png", "nested\\shot.png",
                     "/tmp/shot.png", "C:\\shot.png", "shot.png:stream", "shot.txt"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.experience.download_screenshot(self.pid, name, selected["token"])
        self.assertTrue(source.is_file())
        self.writer.assert_not_called()

    def test_token_cannot_be_reused_for_another_build(self):
        self.screenshot()
        selected = self.selected()
        other_pid = self.store.create("Другая сборка", "1.20.1", "fabric")
        other = self.store.folder(other_pid) / "screenshots"
        other.mkdir()
        (other / selected["name"]).write_bytes(self.image())
        with self.assertRaises(ValueError):
            self.experience.download_screenshot(other_pid, selected["name"], selected["token"])
        self.writer.assert_not_called()

    def test_symbolic_file_and_redirected_screenshot_directory_are_rejected(self):
        source = self.screenshot()
        selected = self.selected()
        linked = self.folder / "linked.png"
        try:
            linked.symlink_to(source)
        except OSError as error:
            self.skipTest("Symbolic links unavailable: " + str(error))
        with self.assertRaises(ValueError):
            self.experience.download_screenshot(self.pid, linked.name, selected["token"])
        moved = self.folder.with_name("old-screenshots")
        self.folder.rename(moved)
        self.folder.symlink_to(moved, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.experience.handle("experienceDownloadScreenshot", selected)
        self.writer.assert_not_called()

    def test_invalid_or_disguised_image_is_not_exported_even_with_matching_token(self):
        for raw in (b"not a PNG", self.image(format="JPEG"), self.image()[:-16]):
            with self.subTest(prefix=raw[:8]):
                source = self.screenshot(raw=raw)
                info, _, checksum = self.experience._read_screenshot(source)
                token = self.experience._shot_token(self.experience._shot_key(self.pid, source, info), checksum)
                with self.assertRaises(ValueError):
                    self.experience.download_screenshot(self.pid, source.name, token)
        self.writer.assert_not_called()

    def test_export_failure_preserves_source(self):
        source = self.screenshot()
        raw = source.read_bytes()
        selected = self.selected()
        self.writer.side_effect = OSError("Downloads unavailable")
        with self.assertRaises(OSError):
            self.experience.handle("experienceDownloadScreenshot", selected)
        self.assertEqual(source.read_bytes(), raw)
        self.assertEqual(self.selected(), selected)


if __name__ == "__main__":
    unittest.main()
