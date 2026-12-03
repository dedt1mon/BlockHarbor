"""Standalone installer checks must not pass using an earlier installation."""
from __future__ import annotations

import copy
import hashlib
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import smoke_flatpak_standalone as smoke


class StandaloneFlatpakTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.bundle = self.root / "candidate.flatpak"
        self.bundle.write_bytes(b"bounded installer test bytes")
        self.update = {"kind": "local-signed-flatpak-update", "status": "PASS", "publicChannel": False,
                       "appId": smoke.APP_ID, "oldCommit": "a" * 64, "newCommit": "b" * 64}
        self.build = {"sourceDirty": False, "appId": smoke.APP_ID, "ostreeCommit": "b" * 64,
                      "bundle": {"file": self.bundle.name, "bytes": self.bundle.stat().st_size,
                                 "sha256": hashlib.sha256(self.bundle.read_bytes()).hexdigest()}}

    def test_matching_bundle_and_successful_update_are_required(self):
        smoke.validate_bundle_receipts(self.update, self.build, self.bundle)
        for field, value in (("status", "FAILED"), ("publicChannel", True), ("newCommit", "a" * 64), ("appId", "other")):
            altered = {**self.update, field: value}
            with self.subTest(field=field), self.assertRaises(ValueError):
                smoke.validate_bundle_receipts(altered, self.build, self.bundle)

    def test_dirty_or_different_build_receipt_is_rejected(self):
        for field, value in (("sourceDirty", True), ("ostreeCommit", "c" * 64), ("appId", "other")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                smoke.validate_bundle_receipts(self.update, {**self.build, field: value}, self.bundle)

    def test_changed_bundle_bytes_or_digest_are_rejected(self):
        self.bundle.write_bytes(b"different installer bytes")
        with self.assertRaises(ValueError):
            smoke.validate_bundle_receipts(self.update, self.build, self.bundle)
        altered = copy.deepcopy(self.build)
        altered["bundle"]["bytes"] = self.bundle.stat().st_size
        with self.assertRaises(ValueError):
            smoke.validate_bundle_receipts(self.update, altered, self.bundle)

    def test_bundle_symlink_is_rejected(self):
        renamed = self.root / "actual"
        self.bundle.rename(renamed)
        try:
            self.bundle.symlink_to(renamed)
        except OSError:
            self.skipTest("This account cannot create a test symlink")
        with self.assertRaises(ValueError):
            smoke.validate_bundle_receipts(self.update, self.build, self.bundle)

    def write_remote(self, settings):
        (self.root / "repo").mkdir(exist_ok=True)
        (self.root / "repo" / "config").write_text('[remote "blockharbor-origin"]\n' + settings, encoding="utf-8")

    def test_standalone_origin_can_be_empty_with_verification_enabled(self):
        self.write_remote("url=\ngpg-verify=true\ngpg-verify-summary=true\n")
        self.assertEqual(smoke.signing_configuration(self.root, "blockharbor-origin"),
                         {"origin": None, "gpgVerify": True, "gpgVerifySummary": True})

    def test_disabled_or_missing_gpg_verification_is_rejected(self):
        for settings in ("url=\n", "url=\ngpg-verify=false\ngpg-verify-summary=true\n",
                         "url=\ngpg-verify=true\ngpg-verify-summary=false\n"):
            with self.subTest(settings=settings):
                self.write_remote(settings)
                with self.assertRaises(ValueError):
                    smoke.signing_configuration(self.root, "blockharbor-origin")

    def test_unexpected_update_url_is_rejected(self):
        self.write_remote("url=http://127.0.0.1:12345/\ngpg-verify=true\ngpg-verify-summary=true\n")
        with self.assertRaises(ValueError):
            smoke.signing_configuration(self.root, "blockharbor-origin")

    def test_live_loopback_server_is_rejected(self):
        with socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            server.listen(1)
            server.settimeout(2)
            url = "http://127.0.0.1:" + str(server.getsockname()[1]) + "/"
            with self.assertRaises(ValueError):
                smoke.stopped_loopback(url)
            # Drain and close our accepted peer before closing the listener.
            # An unaccepted Windows connection can make the next probe time out.
            connection, _ = server.accept()
            with connection:
                connection.settimeout(2)
                self.assertEqual(connection.recv(1), b"")

    def test_only_connection_refused_proves_the_repository_stopped(self):
        url = "http://127.0.0.1:12345/"
        with patch.object(smoke.socket, "create_connection", side_effect=ConnectionRefusedError):
            smoke.stopped_loopback(url)
        for error in (TimeoutError("no reply"), PermissionError("blocked"), OSError("network failure")):
            with self.subTest(error=type(error).__name__), \
                    patch.object(smoke.socket, "create_connection", side_effect=error), \
                    self.assertRaises(type(error)):
                smoke.stopped_loopback(url)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Native closed-port probe is part of the Linux Flatpak gate.")
    def test_closed_linux_loopback_listener_is_accepted(self):
        # Test the real network refusal on the platform that runs this installer.
        # Other platforms still test the live socket and strict error policy above.
        with socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            server.listen(1)
            url = "http://127.0.0.1:" + str(server.getsockname()[1]) + "/"
        smoke.stopped_loopback(url)

    def test_external_or_ambiguous_origin_is_never_probed(self):
        for url in ("https://example.org/", "http://example.org:1234/", "http://127.0.0.1/",
                    "http://u:p@127.0.0.1:1234/", "http://127.0.0.1:1234/path", "http://127.0.0.1:1234/?secret=x"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                smoke.stopped_loopback(url)


if __name__ == "__main__":
    unittest.main()
