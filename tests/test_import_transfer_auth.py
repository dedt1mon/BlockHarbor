import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from launcher import transfers
from test_transfers import Response


class ImportTransferAuthTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.manager = transfers.TransferManager(self.root)
        self.addCleanup(self.manager.close)
        self.data = b"official exact file"
        self.options = {"hashes": {"sha1": hashlib.sha1(self.data).hexdigest()}, "size": len(self.data),
                        "hosts": {"edge.forgecdn.net"}, "headers": {"x-api-key": "local-test-key"}}

    def test_credentials_reach_only_transport_never_disk_or_snapshot(self):
        with patch.object(transfers, "open_https", return_value=Response(self.data)) as request:
            self.manager.download("https://edge.forgecdn.net/files/123/456/exact.jar", self.root / "exact.jar", **self.options)
        self.assertEqual(request.call_args.kwargs["headers"], {"x-api-key": "local-test-key"})
        self.assertFalse(self.manager.request_headers)
        self.assertNotIn("local-test-key", self.manager.index.read_text(encoding="utf-8"))
        self.assertNotIn("local-test-key", json.dumps(self.manager.snapshot()))

    def test_provider_key_is_never_sent_to_other_origins(self):
        options = {**self.options, "hosts": {"cdn.modrinth.com"}}
        with patch.object(transfers, "open_https") as request, self.assertRaises(ValueError):
            self.manager.download("https://cdn.modrinth.com/data/mod.jar", self.root / "bad.jar", **options)
        request.assert_not_called()

    def test_credential_header_is_erased_even_on_integrity_failure(self):
        with patch.object(transfers, "open_https", return_value=Response(b"x" * len(self.data))), self.assertRaises(ValueError):
            self.manager.download("https://edge.forgecdn.net/files/123/456/exact.jar", self.root / "exact.jar", **self.options)
        self.assertFalse(self.manager.request_headers)
        self.assertNotIn("local-test-key", self.manager.index.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
