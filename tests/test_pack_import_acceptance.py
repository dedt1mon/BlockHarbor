"""Verify the isolated Windows helper's safety seed using the real application.

No claim is made that these Linux checks execute PowerShell 5.1 or its EXE.
"""
import base64
import gzip
import hashlib
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from main import App


SCRIPT = Path(__file__).resolve().parents[1] / "tools/Invoke-PackImportAcceptance.ps1"


def safety_seed():
    source = SCRIPT.read_text(encoding="utf-8-sig")
    encoded = re.findall(r"\$seedBase64 = '([A-Za-z0-9+/=]+)'", source)
    if len(encoded) != 1:
        raise AssertionError("The helper must contain exactly one safety seed")
    data = gzip.decompress(base64.b64decode(encoded[0], validate=True))
    digest = re.search(r"\$digest -cne '([a-f0-9]{64})'", source).group(1)
    if len(data) != 12288 or hashlib.sha256(data).hexdigest() != digest:
        raise AssertionError("Safety seed does not match its bounded length/hash")
    return data


class PackImportAcceptanceSeedTests(unittest.TestCase):
    def test_settings_only_database_with_explicit_safe_defaults(self):
        self.assertTrue(SCRIPT.read_bytes().startswith(b"\xef\xbb\xbf"), "Cyrillic requires a BOM in Windows PowerShell 5.1")
        with tempfile.TemporaryDirectory(prefix="bh-acceptance-seed-") as temporary:
            database = Path(temporary) / "settings.sqlite3"
            database.write_bytes(safety_seed())
            with sqlite3.connect(database) as db:
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall(), [("settings",)])
                self.assertEqual(dict(db.execute("SELECT key, value FROM settings")), {
                    "autoUpdate": "0", "checkUpdatesOnStart": "0", "steamAutoStart": "0",
                    "mode": "local", "nickname": "BHImportTest", "memory": "4096", "starterPending": "0",
                })

    def test_real_app_does_not_create_starter_or_start_optional_services(self):
        with tempfile.TemporaryDirectory(prefix="bh-acceptance-app-") as temporary:
            root = Path(temporary)
            (root / "settings.sqlite3").write_bytes(safety_seed())
            app = App(root)
            try:
                app.initialize_first_run()
                self.assertEqual(app.store.all(), [])
                self.assertEqual(app.store.get("mode"), "local")
                self.assertFalse(app.updates.automatic_enabled())
                with patch("main.friends.start_background") as steam, patch.object(app.updates, "_spawn") as worker:
                    app.start_steam()
                    app.updates.start_auto()
                    steam.assert_not_called()
                    worker.assert_not_called()
            finally:
                app.close()


if __name__ == "__main__":
    unittest.main()
