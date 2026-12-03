"""Real authenticated loopback import boundary; isolated profiles and no network.

These tests exercise the normal HTTP/job/coordinator path. The scanner and
official source transport are explicit fixtures; no real game or AV is run.
"""
import hashlib
import io
import json
import tempfile
import threading
import time
import unittest
import zipfile
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

from main import App, Handler, Server
from launcher import lifecycle
from launcher.transfers import TransferNetworkError


def archive(manifest, name="blockharbor.json", files=()):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as target:
        target.writestr(name, json.dumps(manifest))
        for path, data in files:
            target.writestr(path, data)
    return output.getvalue()


def blockharbor():
    return archive({"format": "BlockHarbor", "formatVersion": 1, "name": "Imported pack",
                    "minecraft": "1.21.1", "loader": "vanilla", "worlds": False},
                   files=[("config/example.json", b'{"enabled":true}')])


def mrpack(payload):
    return archive({"formatVersion": 1, "game": "minecraft", "versionId": "pinned-release", "name": "Pinned import",
                    "dependencies": {"minecraft": "1.21.1"},
                    "files": [{"path": "config/pinned.json", "fileSize": len(payload),
                               "hashes": {kind: hashlib.new(kind, payload).hexdigest() for kind in ("sha1", "sha512")},
                               "downloads": ["https://cdn.modrinth.com/data/Project/versions/Pinned/pinned.json"],
                               "env": {"client": "required", "server": "optional"}}]}, "modrinth.index.json")


class BuildImportApiTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="bh-import-api-")
        self.addCleanup(temp.cleanup)
        self.patches = ExitStack()
        self.addCleanup(self.patches.close)
        self.patches.enter_context(patch("launcher.build_import.loader_catalog.availability", return_value={
            "loaders": [{"id": "vanilla", "supported": True, "message": "fixture"}]}))
        self.scan = self.patches.enter_context(patch("launcher.build_import.local_scan.scan", return_value={
            "status": "clean", "message": "Угроз не обнаружено", "blocked": False, "engine": "test fixture"}))
        self.app = App(Path(temp.name))
        self.pid = self.app.store.create("Existing profile", "1.21.1", "vanilla")
        self.world = self.app.store.folder(self.pid) / "saves" / "untouched" / "level.dat"
        self.world.parent.mkdir(parents=True)
        self.world.write_bytes(b"existing world must remain")
        self.app.store.set("memory", "2816")
        self.gates = []
        self.server = Server(("127.0.0.1", 0), Handler)
        self.server.app = self.app
        self.thread = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=.02), daemon=True)
        self.thread.start()
        self.addCleanup(self.close)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.opener = build_opener(ProxyHandler({}))

    def close(self):
        for gate in self.gates:
            gate.set()
        self.app.close()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def call(self, path, data=None, *, auth=True, origin=None, raw=False, timeout=2):
        headers = {"Authorization": "Bearer " + self.app.token} if auth else {}
        if origin:
            headers["Origin"] = origin
        if data is not None:
            if isinstance(data, bytes):
                headers["Content-Type"] = "application/octet-stream"
            else:
                data = json.dumps(data).encode("utf-8")
                headers["Content-Type"] = "application/json"
        with self.opener.open(Request(self.base + path, data=data, headers=headers), timeout=timeout) as response:
            result = response.read()
            return result if raw else json.loads(result)

    def preview(self, raw=None):
        return self.call("/api/build-import/preview", blockharbor() if raw is None else raw)

    def state(self, token, **query):
        return self.call("/api/build-import/state?" + urlencode({"token": token, **query}))

    def install(self, preview, **params):
        return self.call("/api/build-import/install", {"token": preview["token"], "revision": preview["revision"], "optional": [], **params})

    def terminal(self, token):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            result = self.state(token)
            if result["state"] in {"complete", "cancelled", "failed"}:
                return result
            time.sleep(.01)
        self.fail("Import did not reach a terminal state within five seconds")

    def unchanged(self):
        self.assertEqual(self.world.read_bytes(), b"existing world must remain")
        self.assertEqual(self.app.store.get("memory"), "2816")
        self.assertEqual(self.app.store.profile(self.pid)["name"], "Existing profile")

    def blocking_scan(self):
        entered, release = threading.Event(), threading.Event()
        self.gates.append(release)

        def scan(folder, **kwargs):
            entered.set()
            deadline = time.monotonic() + 5
            while not release.wait(.02):
                lifecycle.check()
                if time.monotonic() >= deadline:
                    raise TimeoutError("Test scanner gate exceeded five seconds")
            lifecycle.check()
            return {"status": "clean", "message": "Угроз не обнаружено", "blocked": False, "engine": "test fixture"}

        self.scan.side_effect = scan
        return entered, release

    def test_unauthorized_and_cross_origin_calls_do_not_construct_import_service(self):
        for auth, origin in ((False, None), (True, "https://untrusted.invalid")):
            for path, body in (("/api/build-import/preview", blockharbor()),
                               ("/api/build-import/state?token=unknown", None),
                               ("/api/build-import/install", {"token": "unknown", "revision": 1}),
                               ("/api/build-import/manual?token=unknown&file=unknown", b"file"),
                               ("/api/build-import/cancel", {"token": "unknown"})):
                with self.subTest(path=path, auth=auth, origin=origin), self.assertRaises(HTTPError) as error:
                    self.call(path, body, auth=auth, origin=origin)
                self.assertEqual(error.exception.code, 403)
                error.exception.close()
        self.assertIsNone(getattr(self.app, "_build_imports", None))
        self.assertFalse((self.app.store.root / "import-staging").exists())
        self.assertEqual(len(self.app.store.all()), 1)

    def test_preview_is_content_detected_read_only_and_new_assets_are_lazy(self):
        index = self.call("/", auth=False, raw=True).decode()
        self.assertNotIn('src="/build-import.js"', index)
        self.assertNotIn('href="/build-import.css"', index)
        for asset in ("/build-import.js", "/build-import.css"):
            self.assertGreater(len(self.call(asset, auth=False, raw=True)), 100)
        with patch.object(self.app, "build_import_service", side_effect=AssertionError("startup touched importer")):
            self.call("/api/state")
            self.call("/api/job")
        result = self.preview()
        self.assertEqual(result["format"], "blockharbor")
        self.assertEqual(result["minecraft"], "1.21.1")
        self.assertEqual(result["files"][0]["path"], "config/example.json")
        self.assertEqual(result["state"], "preview")
        self.assertEqual(len(self.app.store.all()), 1)
        self.scan.assert_not_called()
        short = self.state(result["token"], after=result["revision"])
        self.assertNotIn("files", short)
        self.assertIn("files", self.state(result["token"], after=result["revision"], details=1))
        self.unchanged()

    def test_install_is_async_and_ui_reads_stay_responsive_until_scan_completes(self):
        entered, release = self.blocking_scan()
        preview = self.preview()
        accepted = self.install(preview)
        self.assertEqual(accepted["state"], "installing")
        self.assertTrue(entered.wait(2), "Worker did not enter the staged scanner")
        started = time.monotonic()
        state = self.call("/api/state", timeout=1)
        job = self.call("/api/job", timeout=1)
        progress = self.state(preview["token"], after=accepted["revision"])
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual([row["id"] for row in state["profiles"]], [self.pid])
        self.assertTrue(job["busy"])
        self.assertEqual(progress["state"], "installing")
        self.assertEqual(len(self.app.store.all()), 1)
        with self.assertRaises(HTTPError) as duplicate:
            self.install(preview)
        self.assertEqual(duplicate.exception.code, 400)
        duplicate.exception.close()
        release.set()
        done = self.terminal(preview["token"])
        self.assertEqual(done["state"], "complete")
        self.assertEqual(done["scan"]["status"], "clean")
        self.assertEqual(len(self.app.store.all()), 2)
        self.assertEqual((self.app.store.folder(done["result"]["id"]) / "config/example.json").read_bytes(), b'{"enabled":true}')
        self.unchanged()

    def test_missing_or_stale_revision_cannot_resurrect_a_cancelled_preview(self):
        preview = self.preview()
        with self.assertRaises(HTTPError) as missing:
            self.call("/api/build-import/install", {"token": preview["token"], "optional": []})
        self.assertEqual(missing.exception.code, 400)
        missing.exception.close()
        cancelled = self.call("/api/build-import/cancel", {"token": preview["token"]})
        self.assertEqual(cancelled["state"], "cancelled")
        self.assertGreater(cancelled["revision"], preview["revision"])
        with self.assertRaises(HTTPError) as stale:
            self.install(preview)
        self.assertEqual(stale.exception.code, 400)
        stale.exception.close()
        self.assertFalse(self.app.job_snapshot()["busy"])
        self.assertEqual(len(self.app.store.all()), 1)
        self.scan.assert_not_called()
        self.install(cancelled)
        self.assertEqual(self.terminal(preview["token"])["state"], "complete")
        self.unchanged()

    def test_cancel_during_scan_never_publishes_a_partial_profile(self):
        entered, release = self.blocking_scan()
        preview = self.preview()
        self.install(preview)
        self.assertTrue(entered.wait(2))
        result = self.call("/api/build-import/cancel", {"token": preview["token"]})
        self.assertIn(result["state"], {"cancelling", "cancelled"})
        cancelled = self.terminal(preview["token"])
        self.assertEqual(cancelled["state"], "cancelled")
        self.assertEqual([row["id"] for row in self.app.store.all()], [self.pid])
        self.assertEqual({path.name for path in self.app.store.instances.iterdir()}, {self.pid})
        self.unchanged()
        release.set()

    def test_cancel_and_discard_remain_available_when_new_mutations_are_blocked(self):
        entered, release = self.blocking_scan()
        preview = self.preview()
        self.install(preview)
        self.assertTrue(entered.wait(2))
        with patch.object(self.app, "require_mutations_allowed", side_effect=ValueError("Update is preparing")):
            with self.assertRaises(HTTPError) as blocked:
                self.preview()
            self.assertEqual(blocked.exception.code, 400)
            blocked.exception.close()
            self.call("/api/build-import/cancel", {"token": preview["token"]})
            self.assertEqual(self.terminal(preview["token"])["state"], "cancelled")
            self.assertTrue(self.call("/api/build-import/discard", {"token": preview["token"]})["ok"])
        release.set()
        self.assertEqual([row["id"] for row in self.app.store.all()], [self.pid])
        self.unchanged()

    def test_manual_upload_rejects_wrong_hash_and_exact_retry_reuses_the_verified_file(self):
        payload = b'{"enabled":true}'
        preview = self.preview(mrpack(payload))
        token, file_id = preview["token"], preview["files"][0]["id"]
        with patch.object(self.app.transfers, "download", side_effect=TransferNetworkError("Official source denied automatic download", status_code=403)) as download:
            self.install(preview)
            failed = self.terminal(token)
            self.assertEqual(failed["state"], "failed")
            self.assertEqual(failed["files"][0]["mode"], "manual")
            path = "/api/build-import/manual?" + urlencode({"token": token, "file": file_id})
            with self.assertRaises(HTTPError) as wrong:
                self.call(path, b"x" * len(payload))
            self.assertEqual(wrong.exception.code, 400)
            self.assertIn("Контрольная сумма", wrong.exception.read().decode())
            wrong.exception.close()
            self.assertFalse(self.state(token)["files"][0]["ready"])
            self.assertEqual(len(self.app.store.all()), 1)
            verified = self.call(path, payload)
            self.assertTrue(verified["files"][0]["ready"])
            self.install(verified)
            done = self.terminal(token)
            self.assertEqual(done["state"], "complete")
            download.assert_called_once()
        folder = self.app.store.folder(done["result"]["id"])
        self.assertEqual((folder / "config/pinned.json").read_bytes(), payload)
        self.unchanged()


if __name__ == "__main__":
    unittest.main()
