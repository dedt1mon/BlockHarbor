"""The offline mod advisory stays behind the authenticated loopback API."""
import json
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

from main import App, Handler, Server


class ModConflictsApiTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="bh-conflict-api-")
        self.addCleanup(temp.cleanup)
        self.app = App(Path(temp.name))
        self.pid = self.app.store.create("Mod advisory", "1.21.1", "fabric")
        self.mods = self.app.store.folder(self.pid) / "mods"
        self.server = Server(("127.0.0.1", 0), Handler)
        self.server.app = self.app
        self.thread = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=.02), daemon=True)
        self.thread.start()
        self.addCleanup(self.close)
        self.base = "http://127.0.0.1:" + str(self.server.server_port)
        self.opener = build_opener(ProxyHandler({}))

    def close(self):
        self.app.close()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def call(self, *, auth=True, origin=None, **query):
        headers = {"Authorization": "Bearer " + self.app.token} if auth else {}
        if origin:
            headers["Origin"] = origin
        address = self.base + "/api/mod-conflicts?" + urlencode({"id": self.pid, **query})
        with self.opener.open(Request(address, headers=headers), timeout=5) as response:
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            return json.loads(response.read())

    def jar(self, filename, metadata):
        path = self.mods / filename
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("fabric.mod.json", json.dumps(metadata))
        return path

    def test_authentication_and_origin_guard_cover_the_new_read_route(self):
        for params in ({"auth": False}, {"origin": "https://untrusted.invalid"}):
            with self.subTest(params=params), self.assertRaises(HTTPError) as caught:
                self.call(**params)
            self.assertEqual(caught.exception.code, 403)
        result = self.call()
        self.assertEqual(result["profile"]["id"], self.pid)
        self.assertEqual(result["summary"]["active"], 0)
        self.assertEqual(result["status"], "clear")

    def test_invalid_scope_and_refresh_are_rejected(self):
        for query in ({"id": "../outside"}, {"id": ""}, {"refresh": "true"}, {"refresh": "2"}):
            with self.subTest(query=query), self.assertRaises(HTTPError) as caught:
                self.call(**query)
            self.assertEqual(caught.exception.code, 400)

    def test_endpoint_reports_active_dependencies_and_rechecks_after_disable(self):
        path = self.jar("needs-library.jar", {"schemaVersion": 1, "id": "example", "version": "1.0",
            "depends": {"missing-library": ">=2.0", "minecraft": "1.21.1"}})
        before = path.read_bytes()
        result = self.call(refresh="1")
        self.assertEqual(result["summary"]["active"], 1)
        self.assertEqual(result["summary"]["checked"], 1)
        self.assertEqual(result["summary"]["missing"], 1)
        self.assertTrue(any(row["id"] == "missing-library" and not row["installed"] for row in result["required"]))
        self.assertEqual(path.read_bytes(), before, "advisory must not change mod contents")
        path.rename(path.with_name(path.name + ".disabled"))
        updated = self.call(refresh="1")
        self.assertEqual(updated["summary"]["active"], 0)
        self.assertEqual(updated["summary"]["disabled"], 1)
        self.assertEqual(updated["required"], [])
        self.assertNotEqual(result["revision"], updated["revision"])
        self.assertNotIn(str(self.mods), json.dumps(updated))


if __name__ == "__main__":
    unittest.main()
