import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections import OrderedDict
from pathlib import Path
from unittest.mock import Mock, patch

import main
from launcher import curseforge as cf


ENV = "BLOCKHARBOR_CURSEFORGE_API_KEY"
ROOT = Path(__file__).resolve().parents[1]


class InitializationReached(Exception):
    pass


class CurseForgeEnvironmentTests(unittest.TestCase):
    def setUp(self):
        # These tests consume a synthetic environment setting. Restore both
        # sources of process state so later no-key tests cannot inherit it.
        self.enterContext(patch.object(cf, "_captured_key", ""))
        self.enterContext(patch.object(cf, "_cache", OrderedDict()))
        self.enterContext(patch.object(cf, "_cache_bytes", 0))
        self.enterContext(patch.dict(os.environ, {}))
        os.environ.pop(ENV, None)

    def test_startup_consumes_key_before_children_and_api_remains_configured(self):
        key = "synthetic-environment-test-key"
        os.environ[ENV] = key
        # Stop immediately after the credential boundary, before initializing
        # a real window, account, coordinator, or any background task.
        with tempfile.TemporaryDirectory() as directory, patch.object(main, "WindowStore", side_effect=InitializationReached):
            with self.assertRaises(InitializationReached):
                main.App.__new__(main.App)._initialize(Path(directory))
        self.assertNotIn(ENV, os.environ)
        self.assertTrue(cf.configured())
        # Use actual inherited process environment, not a hand-filtered env=.
        child = subprocess.run([
            sys.executable, "-c", "import os; print('present' if 'BLOCKHARBOR_CURSEFORGE_API_KEY' in os.environ else 'absent')",
        ], cwd=ROOT, capture_output=True, text=True, timeout=10, check=True)
        self.assertEqual(child.stdout.strip(), "absent")
        opener = Mock()
        opener.open.return_value = io.BytesIO(json.dumps({"data": []}).encode())
        with patch.object(cf, "build_opener", return_value=opener):
            self.assertEqual(cf.get("/minecraft/modloader", version="1.21.1"), {"data": []})
        self.assertEqual(opener.open.call_args.args[0].get_header("X-api-key"), key)
        self.assertEqual(cf.headers_for_download("https://edge.forgecdn.net/files/1/2/test.jar"), {"x-api-key": key})
        self.assertNotIn(key, repr(cf._cache))

    def test_repeated_capture_keeps_process_key_but_explicit_empty_clears_it(self):
        os.environ[ENV] = "synthetic-repeat-key"
        cf.capture_environment_key()
        cf.capture_environment_key()
        self.assertTrue(cf.configured())
        self.assertNotIn(ENV, os.environ)
        os.environ[ENV] = ""
        cf.capture_environment_key()
        self.assertFalse(cf.configured())
        self.assertNotIn(ENV, os.environ)

    def test_invalid_key_is_removed_without_becoming_configured(self):
        os.environ[ENV] = "invalid\ncredential"
        with patch.object(cf, "build_opener") as opener:
            cf.capture_environment_key()
            self.assertFalse(cf.configured())
            self.assertNotIn(ENV, os.environ)
            with self.assertRaises(cf.CurseForgeError):
                cf.get("/mods/1")
        opener.assert_not_called()

    def test_keyless_initialization_keeps_source_modules_lazy(self):
        # A fresh interpreter avoids a false result from test discovery having
        # already imported the optional modules in this process.
        program = """
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch
import main
class Stop(Exception):
    pass
with tempfile.TemporaryDirectory() as directory, patch.object(main, 'WindowStore', side_effect=Stop):
    try:
        main.App.__new__(main.App)._initialize(Path(directory))
    except Stop:
        pass
assert not {'launcher.curseforge', 'launcher.pack_sources', 'launcher.build_import', 'launcher.local_scan'} & set(sys.modules)
print('lazy')
"""
        child = subprocess.run([sys.executable, "-c", program], cwd=ROOT, capture_output=True, text=True, timeout=15, check=True)
        self.assertEqual(child.stdout.strip(), "lazy")
        self.assertFalse(cf.configured())


if __name__ == "__main__":
    unittest.main()
