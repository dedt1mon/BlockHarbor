import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from tools.vanilla_inputs import Inputs


class CatalogInputs(unittest.TestCase):
    def test_only_reviewed_bytes_enter_binding_builder(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            client = base / "clients"
            client.mkdir()
            file = client / "1.12.jar"
            file.write_bytes(b"known")
            lock = base / "review.json"
            lock.write_text(json.dumps({file.name: hashlib.sha256(b"known").hexdigest()}))
            inputs = Inputs(client, lock)
            self.assertEqual(inputs.read(file.name), b"known")
            file.write_bytes(b"other")
            for name in (file.name, "../review.json", "C:/1.12.jar"):
                with self.assertRaises(ValueError):
                    inputs.read(name)
            for pin in (None, client / "review.json"):
                with self.assertRaises(ValueError):
                    Inputs(client, pin)
