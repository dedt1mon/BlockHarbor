"""Keep the native Flatpak smoke confined to its verified test installation."""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("linux_bundle_smoke", PROJECT / "tools" / "smoke_linux_bundle.py")
smoke = importlib.util.module_from_spec(spec)
spec.loader.exec_module(smoke)


class NativeSmokeScopeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.report = self.root / "update.json"
        self.receipt = {"kind": "local-signed-flatpak-update", "status": "PASS",
                        "publicChannel": False, "appId": smoke.APP_ID,
                        "oldCommit": "a" * 64, "newCommit": "b" * 64}
        self.report.write_text(json.dumps(self.receipt))

    def test_failed_update_cannot_trigger_a_native_host_launch(self):
        self.receipt["status"] = "FAILED"
        self.report.write_text(json.dumps(self.receipt))
        with patch.object(smoke, "capture") as command:
            with self.assertRaises(ValueError):
                smoke.verified_installation(self.report)
            command.assert_not_called()

    def test_other_installed_commit_is_not_the_verified_update(self):
        with patch.object(smoke, "capture", return_value="c" * 64):
            with self.assertRaises(ValueError):
                smoke.verified_installation(self.report)

    def test_exact_second_commit_is_required(self):
        with patch.object(smoke, "capture", return_value=self.receipt["newCommit"]):
            self.assertEqual(smoke.verified_installation(self.report), self.receipt["newCommit"])

    def test_profile_must_stay_inside_its_flatpak_private_cache(self):
        with patch.object(smoke.Path, "home", return_value=self.root):
            for path in (self.root, self.root / "Downloads", self.root / ".var/app/other.app/cache"):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    smoke.private_cache_path(str(path))
            expected = self.root / ".var" / "app" / smoke.APP_ID / "cache"
            self.assertEqual(smoke.private_cache_path(str(expected)), expected)

    def test_redirected_cache_is_rejected(self):
        expected = self.root / ".var" / "app" / smoke.APP_ID / "cache"
        expected.parent.mkdir(parents=True)
        destination = self.root / "unrelated"
        destination.mkdir()
        try:
            expected.symlink_to(destination, target_is_directory=True)
        except OSError:
            self.skipTest("Symbolic links unavailable")
        with patch.object(smoke.Path, "home", return_value=self.root), self.assertRaises(ValueError):
            smoke.private_cache_path(str(expected))


if __name__ == "__main__":
    unittest.main()
