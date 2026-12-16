"""Exercise injection-shaped input through the real local HTTP and SQLite paths."""

from http.client import HTTPConnection
from http.cookies import SimpleCookie
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from main import App, Handler, Server


class InjectionBoundaryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.app = App(Path(temporary.name).resolve())
        self.addCleanup(self.app.close)
        self.pid = self.app.store.create("Проверка", "1.20.1", "vanilla")
        self.server = Server(("127.0.0.1", 0), Handler)
        self.server.app = self.app
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()

        def close_server():
            self.server.shutdown()
            self.server.server_close()
            thread.join(timeout=2)

        self.addCleanup(close_server)
        self.host = f"127.0.0.1:{self.server.server_port}"

    def request(self, method, path, body=b"", *, headers=(), auth=True, length=True):
        if isinstance(body, dict):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            connection.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            connection.putheader("Host", self.host)
            if auth:
                connection.putheader("Authorization", "Bearer " + self.app.token)
            if method == "POST" and length:
                connection.putheader("Content-Length", str(len(body)))
                connection.putheader("Content-Type", "application/json")
            for key, value in headers:
                connection.putheader(key, value)
            connection.endheaders(body)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def test_exact_origin_and_single_auth_headers_protect_reads(self):
        path = "/api/feature?action=experienceNotifications"
        for headers in ((), (("Origin", "http://" + self.host),),
                        (("Sec-Fetch-Site", "same-origin"),),
                        (("Sec-Fetch-Site", "none"),)):
            with self.subTest(accepted=headers):
                self.assertEqual(self.request("GET", path, headers=headers)[0], 200)
        for headers in (
            (("Origin", "https://attacker.example"),),
            (("Origin", "null"),),
            (("Origin", "http://" + self.host), ("Origin", "https://attacker.example")),
            (("Host", "attacker.example"),),
            (("Host", self.host),),
            (("Authorization", "Bearer " + self.app.token),),
            (("Authorization", "Bearer invalid"),),
            (("Sec-Fetch-Site", "cross-site"),),
            (("Sec-Fetch-Site", "same-site"),),
            (("Sec-Fetch-Site", "same-origin"), ("Sec-Fetch-Site", "cross-site")),
        ):
            with self.subTest(rejected=headers):
                self.assertEqual(self.request("GET", path, headers=headers)[0], 403)
        self.assertEqual(self.request("GET", path, auth=False)[0], 403)

    def test_ambiguous_http_framing_never_dispatches_an_action(self):
        body = b'{"action":"select","id":"unused"}'
        with patch.object(self.app, "action") as dispatch:
            for headers, length in (
                ((("Content-Length", str(len(body))),), True),
                ((("Transfer-Encoding", "chunked"),), True),
                ((("Content-Length", "+" + str(len(body))),), False),
                ((("Content-Length", "-1"),), False),
                ((), False),
            ):
                with self.subTest(headers=headers):
                    self.assertEqual(self.request("POST", "/api/action", body,
                                                  headers=headers, length=length)[0], 400)
            dispatch.assert_not_called()

    def test_only_one_canonical_target_and_one_value_per_query_field(self):
        for path in ("/api/preview?model=classic&model=slim", "/api/preview?model=&%6Dodel=slim",
                     "/api/preview?model=%ff", "/api/preview?model=slim%00",
                     "/api/preview?" + "&".join(f"field{i}=1" for i in range(65))):
            with self.subTest(path=path):
                self.assertEqual(self.request("GET", path)[0], 400)
        with patch.object(self.app, "action") as dispatch:
            for path in ("/api/action?id=second", "/api/../api/action", "/api//action",
                         "http://" + self.host + "/api/action"):
                with self.subTest(path=path):
                    self.assertEqual(self.request("POST", path, {"action": "select", "id": self.pid})[0], 400)
            dispatch.assert_not_called()

    def test_account_and_build_actions_reject_cross_operation_fields(self):
        before = self.app.store.settings()
        for request in (
            {"action": "saveNickname", "nickname": "/admin"},
            {"action": "saveNickname", "nickname": "Player", "role": "admin"},
            {"action": "settings", "steamAutoStart": True, "isAdmin": True},
            {"action": "settings", "memory": 1024.5},
            {"action": "settings", "memory": -1},
            {"action": "deleteBuild", "id": self.pid, "path": "extra"},
            {"action": "select", "id": self.pid, "deleteBuild": True},
        ):
            with self.subTest(request=request):
                self.assertEqual(self.request("POST", "/api/action", request)[0], 400)
        self.assertEqual(self.request("POST", "/api/profile?skinDestination=profile&nickname=Edit&role=admin")[0], 400)
        self.assertEqual(self.request("POST", "/api/build-export", {"id": self.pid, "worlds": -1})[0], 400)
        self.assertEqual(self.app.store.settings(), before)
        self.assertEqual(self.app.store.profile(self.pid)["name"], "Проверка")

    def test_static_routes_do_not_serve_source_or_secrets(self):
        for path in ("/.env", "/.git/config", "/main.py", "/settings.sqlite3"):
            self.assertEqual(self.request("GET", path, auth=False)[0], 403)
            self.assertEqual(self.request("GET", path)[0], 404)

    def test_json_is_a_single_unambiguous_object_with_finite_numbers(self):
        bodies = (
            b'{"action":"select","action":"deleteBuild"}',
            b'{"action":"select","options":{"id":"one","id":"two"}}',
            b'[]', b'null', b'1', b'"select"', b'{}',
            b'{"action":[]}', b'{"action":{}}',
            b'{"action":"select","value":NaN}',
            b'{"action":"select","value":Infinity}',
            b'{"action":"select","value":-Infinity}',
            b'{"action":"select","value":1e999}',
            b'{"action":"select"}{}',
            b'{"action":"select","value":"\xff"}',
            b'{"action":"select","id":"\\ud800"}',
            b'{"action":"select","id":"\\u0000"}',
            b'{"action":"select","id":' + b'[' * 40 + b']' * 40 + b'}',
        )
        with patch.object(self.app, "action") as dispatch:
            for body in bodies:
                with self.subTest(body=body):
                    self.assertEqual(self.request("POST", "/api/action", body)[0], 400)
            dispatch.assert_not_called()

    def test_window_beacon_uses_the_same_json_and_origin_checks(self):
        body = json.dumps({"token": self.app.token, "event": "opened", "page": "test"})
        duplicate = body[:-1] + ',"event":"closed"}'
        with patch.object(self.app, "page_event", return_value={"ok": True}) as page_event:
            self.assertEqual(self.request("POST", "/api/window", duplicate.encode(), auth=False)[0], 400)
            self.assertEqual(self.request("POST", "/api/window", body.encode(), auth=False,
                                          headers=(("Sec-Fetch-Site", "cross-site"),))[0], 403)
            page_event.assert_not_called()
            self.assertEqual(self.request("POST", "/api/window", body.encode(), auth=False)[0], 200)
            page_event.assert_called_once_with("opened", "test")

    def assert_security_headers(self, headers):
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(headers["Cross-Origin-Resource-Policy"], "same-origin")
        self.assertEqual(headers["X-Frame-Options"], "DENY")
        self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        policy = headers["Content-Security-Policy"]
        self.assertIn("script-src 'self'", policy)
        self.assertIn("script-src-attr 'none'", policy)
        self.assertNotIn("unsafe-inline", policy)
        self.assertNotIn("unsafe-eval", policy)

    def test_security_headers_cover_html_errors_export_tickets_and_zip(self):
        for path, expected in (("/", 200), ("/missing", 403)):
            status, headers, _ = self.request("GET", path, auth=False)
            self.assertEqual(status, expected)
            self.assert_security_headers(headers)
        status, headers, raw = self.request("POST", "/api/build-export", {"id": self.pid})
        self.assertEqual(status, 200, raw)
        self.assert_security_headers(headers)
        ticket = json.loads(raw)
        cookie = SimpleCookie(headers["Set-Cookie"])["bh_export"].value
        status, headers, raw = self.request("GET", ticket["download"], auth=False,
                                            headers=(("Cookie", "bh_export=" + cookie),))
        self.assertEqual(status, 200, raw)
        self.assertTrue(raw.startswith(b"PK"))
        self.assert_security_headers(headers)

    def test_sql_and_html_payloads_remain_literal_profile_metadata(self):
        name = "x'); DROP TABLE profiles;--"
        description = '</script><img src=x onerror="alert(1)"> & "quoted"'
        group = "' OR 1=1 --"
        other = self.app.store.create("Не изменять", "1.20.1", "vanilla")
        with self.app.store.connection() as db:
            tables = list(db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"))
        status, _, raw = self.request("POST", "/api/action", {
            "action": "experienceSaveBuild", "id": self.pid, "name": name,
            "description": description, "group": group,
        })
        self.assertEqual(status, 200, raw)
        self.assertEqual(self.app.store.profile(self.pid)["name"], name)
        self.assertEqual(self.app.store.profile(other)["name"], "Не изменять")
        details = self.app.experience.metadata()[self.pid]
        self.assertEqual(details["description"], description)
        self.assertEqual(details["group_name"], group)
        status, _, _ = self.request("POST", "/api/action", {
            "action": "experienceFavorite", "id": "' OR 1=1 --", "favorite": True,
        })
        self.assertEqual(status, 400)
        key = "key'); DROP TABLE settings; --"
        self.app.store.set(key, description)
        self.assertEqual(self.app.store.get(key), description)
        with self.app.store.connection() as db:
            self.assertEqual(list(db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")), tables)
            self.assertEqual(db.execute("SELECT count(*) FROM profiles").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT favorite FROM build_details WHERE profile=?", (self.pid,)).fetchone()[0], 0)
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")


if __name__ == "__main__":
    unittest.main()
