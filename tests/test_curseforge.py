import io
import json
import os
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

from launcher import curseforge as cf, lifecycle


class CurseForgeTests(unittest.TestCase):
    def setUp(self):
        self.key = "fake-test-only-api-key"
        self.env = patch.dict(os.environ, {"BLOCKHARBOR_CURSEFORGE_API_KEY": self.key})
        self.env.start()
        self.addCleanup(self.env.stop)
        with cf._lock:
            cf._cache.clear()
            cf._cache_bytes = 0

    def response(self, data):
        return io.BytesIO(json.dumps(data).encode())

    def test_not_configured_never_opens_network(self):
        with patch.dict(os.environ, {"BLOCKHARBOR_CURSEFORGE_API_KEY": ""}), patch.object(cf, "build_opener") as opened:
            self.assertFalse(cf.configured())
            with self.assertRaises(cf.CurseForgeError):
                cf.get("/minecraft/modloader", version="1.21.1")
            opened.assert_not_called()

    def test_key_header_only_and_raw_envelope(self):
        opener = Mock()
        opener.open.return_value = self.response({"data": [{"name": "neoforge-21.1.267"}]})
        with patch.object(cf, "build_opener", return_value=opener):
            result = cf.get("/minecraft/modloader", version="1.21.1", includeAll="true")
        self.assertEqual(result["data"][0]["name"], "neoforge-21.1.267")
        request = opener.open.call_args.args[0]
        self.assertEqual(request.get_header("X-api-key"), self.key)
        self.assertNotIn(self.key, request.full_url)
        self.assertIn("includeAll=true", request.full_url)
        self.assertEqual(opener.open.call_args.kwargs["timeout"], 8)

    def test_memory_cache_copied_and_credential_changes_do_not_share_cache(self):
        opener = Mock()
        opener.open.side_effect = [self.response({"data": [1]}), self.response({"data": [2]})]
        with patch.object(cf, "build_opener", return_value=opener):
            result = cf.get("/mods/1")
            result["data"].append(999)
            self.assertEqual(cf.get("/mods/1")["data"], [1])
            with patch.dict(os.environ, {"BLOCKHARBOR_CURSEFORGE_API_KEY": "another-key"}):
                self.assertEqual(cf.get("/mods/1")["data"], [2])
        self.assertEqual(opener.open.call_count, 2)
        self.assertNotIn(self.key, repr(cf._cache))

    def test_download_headers_restricted_to_official_file_hosts(self):
        for host in cf.CDN_HOSTS:
            self.assertEqual(cf.headers_for_download(f"https://{host}/files/1/2/m.jar"), {"x-api-key": self.key})
        for url in ("https://evil.invalid/files/a", "http://edge.forgecdn.net/files/a",
                    "https://edge.forgecdn.net.evil/files/a", "https://user@edge.forgecdn.net/files/a",
                    "https://edge.forgecdn.net/not-files/a"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                cf.headers_for_download(url)

    def test_metadata_redirect_never_forwards_key(self):
        with self.assertRaises(cf.CurseForgeError):
            cf._NoRedirect().redirect_request(Mock(), Mock(), 302, "redirect", {}, "https://evil.invalid/")

    def test_http_and_transport_errors_hide_sensitive_context(self):
        for error in (HTTPError("https://example/?api-key=" + self.key, 401, self.key, {}, io.BytesIO()),
                      HTTPError("https://example/", 403, self.key, {}, io.BytesIO()),
                      HTTPError("https://example/", 429, self.key, {}, io.BytesIO()),
                      URLError(self.key)):
            opener = Mock()
            opener.open.side_effect = error
            with patch.object(cf, "build_opener", return_value=opener), self.assertRaises(cf.CurseForgeError) as raised:
                cf.get("/mods/1")
            self.assertNotIn(self.key, str(raised.exception))

    def test_oversized_invalid_or_unenveloped_response_rejected(self):
        for raw in (b"not json", b"[]", b"{}", b"x" * 65):
            opener = Mock()
            opener.open.return_value = io.BytesIO(raw)
            with patch.object(cf, "_MAX_RESPONSE", 64), patch.object(cf, "build_opener", return_value=opener), self.assertRaises(cf.CurseForgeError):
                cf.get("/mods/1")

    def test_readonly_bulk_only_and_fifty_id_limit(self):
        opener = Mock()
        opener.open.return_value = self.response({"data": []})
        with patch.object(cf, "build_opener", return_value=opener):
            self.assertEqual(cf.post("/mods/files", {"fileIds": [1, 2]}), {"data": []})
        request = opener.open.call_args.args[0]
        self.assertEqual(json.loads(request.data), {"fileIds": [1, 2]})
        self.assertEqual(request.get_method(), "POST")
        for path, body in (("/mods/delete", {"modIds": [1]}), ("/mods", {"modIds": [True]}),
                           ("/mods/files", {"fileIds": list(range(1, 52))}), ("/mods", {"modIds": []}),
                           ("/mods", {"modIds": [1], "secret": self.key})):
            with self.subTest(path=path, body=body), self.assertRaises(cf.CurseForgeError):
                cf.post(path, body)

    def test_arbitrary_url_and_path_traversal_rejected(self):
        with patch.object(cf, "build_opener") as opened:
            for path in ("https://evil.invalid/", "//evil.invalid/a", "/../secret", "/mods?api-key=anything"):
                with self.subTest(path=path), self.assertRaises(cf.CurseForgeError):
                    cf.get(path)
            opened.assert_not_called()

    def test_cancellation_prevents_network(self):
        scope = lifecycle.CancellationScope()
        with lifecycle.bind(scope), patch.object(cf, "build_opener") as opened:
            scope.cancel()
            with self.assertRaises(lifecycle.OperationCancelled):
                cf.get("/mods/1")
            opened.assert_not_called()


if __name__ == "__main__":
    unittest.main()
