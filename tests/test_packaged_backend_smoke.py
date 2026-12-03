import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools import smoke_packaged_backend as smoke


class PackagedBackendSmokeTests(unittest.TestCase):
    def test_only_complete_literal_loopback_session_lines_are_accepted(self):
        token = "private_session_" + "a" * 32
        endpoint = smoke.Endpoint.parse("http://127.0.0.1:12345/#" + token + "\r\n")
        self.assertEqual(endpoint.port, 12345)
        self.assertEqual(endpoint.token, token)
        self.assertNotIn(token, repr(endpoint))
        for line in (
            "http://example.com:12345/#" + token,
            "http://127.0.0.1.example:12345/#" + token,
            "http://127.0.0.1:12345@evil.example/#" + token,
            "http://127.0.0.1:12345/other#" + token,
            "http://127.0.0.1:12345/?token=" + token,
            "http://127.0.0.1:0/#" + token,
            "http://127.0.0.1:65536/#" + token,
            "prefix http://127.0.0.1:12345/#" + token,
            "http://127.0.0.1:12345/#" + token + "\ntrailing",
        ):
            with self.subTest(kind=line.split(":", 1)[0]):
                self.assertIsNone(smoke.Endpoint.parse(line))

    def test_pipe_reader_does_not_treat_an_overlong_log_tail_as_a_session_url(self):
        token = "s" * 43
        raw = b"x" * (smoke.MAX_LINE + 1) + ("http://127.0.0.1:12345/#" + token + "\n").encode()
        raw += ("http://127.0.0.1:45678/#" + token + "\n").encode()
        process = SimpleNamespace(stdout=io.BytesIO(raw), stderr=io.BytesIO(b"KeyboardInterrupt\n"))
        output = smoke.PrivateOutput(process)
        output.finish(process)
        self.assertEqual(output.endpoint.get_nowait().port, 45678)
        self.assertTrue(output.endpoint.empty())
        self.assertTrue(output.interrupt_seen)

    def test_only_new_owned_tree_is_removed_and_child_symlinks_do_not_escape(self):
        with tempfile.TemporaryDirectory() as temporary:
            parent = Path(temporary)
            foreign = parent / "existing-user-data"
            foreign.mkdir()
            sentinel = foreign / "keep"
            sentinel.write_bytes(b"user world")
            owned = smoke.OwnedData(parent)
            self.assertFalse(owned.data.exists())
            owned.data.mkdir()
            try:
                (owned.data / "link").symlink_to(foreign, target_is_directory=True)
            except OSError:
                owned.cleanup()
                self.skipTest("Creating a directory symlink is not permitted on this runner.")
            owned.cleanup()
            self.assertFalse(owned.root.exists())
            self.assertEqual(sentinel.read_bytes(), b"user world")

    def test_replaced_owned_root_is_never_deleted(self):
        with tempfile.TemporaryDirectory() as temporary:
            parent = Path(temporary)
            owned = smoke.OwnedData(parent)
            owned.root.rename(parent / "original-inode")
            owned.root.mkdir()
            sentinel = owned.root / "foreign"
            sentinel.write_text("keep", encoding="utf-8")
            with self.assertRaisesRegex(smoke.SmokeFailure, "owned-directory-replaced"):
                owned.cleanup()
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep")

    def test_failures_never_export_exception_urls_settings_or_child_output(self):
        token = "secret-token-" + "x" * 32
        secret = "http://127.0.0.1:2222/#" + token + ' {"account":"private player"}'
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "report.json"
            failure = subprocess.CalledProcessError(1, [secret], output=secret, stderr=secret)
            with patch.object(smoke, "target", side_effect=failure):
                report = smoke.smoke(None, None, "2.7.2", output)
            raw = output.read_text(encoding="utf-8")
            self.assertEqual(report["status"], "FAILED")
            self.assertEqual(report["error"], {"code": "unexpected-error", "type": "CalledProcessError"})
            self.assertEqual(json.loads(raw), report)
            self.assertNotIn(token, raw)
            self.assertNotIn("http://", raw)
            self.assertNotIn("private player", raw)

    def test_existing_report_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "report.json"
            path.write_text("previous evidence", encoding="utf-8")
            with patch.object(smoke, "target") as target, self.assertRaises(FileExistsError):
                smoke.smoke(None, None, "2.7.2", path)
            target.assert_not_called()
            self.assertEqual(path.read_text(encoding="utf-8"), "previous evidence")

    def test_asset_parser_rejects_external_or_traversing_resource_urls(self):
        for address in ("https://evil.example/app.js", "//evil.example/a.js", "/../app.js", "/app.js?credential=x"):
            with self.subTest(address=address), self.assertRaises(smoke.SmokeFailure):
                smoke.Assets().feed('<script src="' + address + '"></script>')

    @unittest.skipIf(os.name == "nt", "The package smoke targets Linux and macOS process sessions.")
    def test_child_sigint_executes_finally_and_does_not_signal_an_unowned_group(self):
        with tempfile.TemporaryDirectory() as temporary:
            marker = Path(temporary) / "finally-ran"
            code = ("import signal,sys\nfrom pathlib import Path\n"
                    "try:\n print('ready',flush=True)\n signal.pause()\n"
                    "finally:\n Path(sys.argv[1]).write_text('closed')\n")
            process = subprocess.Popen([sys.executable, "-c", code, str(marker)],
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
            try:
                self.assertEqual(process.stdout.readline(), b"ready\n")
                with patch.object(smoke.os, "getpgid", return_value=process.pid + 1), \
                        patch.object(smoke.os, "killpg") as send:
                    with self.assertRaisesRegex(smoke.SmokeFailure, "owned-process-group-changed"):
                        smoke.stop_owned(process)
                    send.assert_not_called()
                report = smoke.stop_owned(process)
                self.assertEqual(report["signal"], "SIGINT")
                self.assertFalse(report["forced"])
                self.assertIn(report["exitCode"], {-signal.SIGINT, 128 + signal.SIGINT})
                self.assertEqual(marker.read_text(), "closed")
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=5)
                process.stdout.close()
                process.stderr.close()


if __name__ == "__main__":
    unittest.main()
