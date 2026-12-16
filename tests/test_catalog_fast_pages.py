"""Catalog metadata, bounded requests and reuse of validated search results."""

from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import io
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from launcher import catalog_search, modrinth, pack_hub
from launcher.store import Store


def release(project, index=0, suffix=".jar"):
    return {"id": project + str(index), "version_number": str(index), "version_type": "release",
            "name": "Example", "date_published": "2026-01-01", "project_id": project, "game_versions": ["1.21.1"], "loaders": ["fabric"],
            "files": [{"filename": project + suffix, "size": 20,
                       "hashes": {"sha1": "a" * 40, "sha512": hashlib.sha512(b"data").hexdigest()},
                       "url": f"https://cdn.modrinth.com/data/{project}/file{suffix}"}]}


class FastCatalogTests(unittest.TestCase):
    def setUp(self):
        for cached in (modrinth._get_cached, catalog_search._confirmed):
            cached.cache_clear()
            self.addCleanup(cached.cache_clear)

    def test_compressed_metadata_rejects_truncation_overflow_and_extra_members(self):
        def read(payload):
            body = io.BytesIO(payload)
            body.headers = {"Content-Encoding": "gzip"}
            return modrinth._read_response(body)

        compressed = gzip.compress(b'{"hits":[]}')
        self.assertEqual(read(compressed), {"hits": []})
        for payload in (compressed[:-1], compressed * 2, gzip.compress(b" " * (8 * 1024**2) + b"{}")):
            with self.assertRaises(modrinth.CatalogError):
                read(payload)

    def test_concurrent_reads_share_one_network_request_and_retry_failures(self):
        gate, entered = threading.Event(), threading.Event()

        def respond(*args, **kwargs):
            entered.set()
            gate.wait(2)
            return io.BytesIO(b'{"ok":true}')

        with patch.object(modrinth, "_open", side_effect=respond) as request, ThreadPoolExecutor(5) as pool:
            jobs = [pool.submit(modrinth._get, "/search", query="jazz") for _ in range(5)]
            self.assertTrue(entered.wait(1))
            gate.set()
            for job in jobs:
                self.assertEqual(job.result(timeout=2), {"ok": True})
            self.assertEqual(request.call_count, 1)
        with patch.object(modrinth, "_open", side_effect=[io.BytesIO(b"bad"), io.BytesIO(b"[]")]):
            with self.assertRaises(modrinth.CatalogError):
                modrinth._get("/search", query="offline")
            self.assertEqual(modrinth._get("/search", query="offline"), [])

    def test_project_page_reuses_search_but_install_revalidates(self):
        with tempfile.TemporaryDirectory() as temp:
            hub = pack_hub.PackHub(Store(temp))
            hit = {"project_id": "ABC", "title": "ABC", "description": "Original",
                   "categories": ["adventure"], "descriptions": {"ru": "Перевод"}, "project_type": "modpack"}
            with patch.object(modrinth, "_get", side_effect=[
                {"hits": [hit], "total_hits": 1}, [release("ABC", suffix=".mrpack")],
                {"id": "ABC", "project_type": "modpack"}, release("Wrong", suffix=".mrpack"),
            ]) as get:
                hub.search({})
                result = hub.handle("packVersions", {"project": "ABC", "compact": "1"})
                self.assertEqual(result["descriptions"]["ru"], "Перевод")
                self.assertEqual(result["categories"], ["adventure"])
                self.assertNotIn("steam", result["versions"][0])
                self.assertEqual([r.args[0] for r in get.call_args_list], ["/search", "/project/ABC/version"])
                with self.assertRaisesRegex(ValueError, "другую сборку"):
                    hub.prepare_release("ABC", "ABC0")
                self.assertEqual(get.call_args_list[2].args, ("/project/ABC",))

    def test_local_files_are_not_rehashed_for_unrelated_sizes_and_versions_are_bounded(self):
        def get(path, **params):
            if path == "/search":
                return {"hits": [{"project_id": "ABC", "title": "ABC", "categories": ["library"]},
                                 {"project_id": "DEF", "title": "DEF"}], "total_hits": 2}
            project = path.split("/")[2]
            return [release(project, n) for n in range(3 if project == "ABC" else 12)]

        with tempfile.TemporaryDirectory() as temp, patch.object(modrinth, "_get", side_effect=get), \
                patch.object(modrinth, "file_stamp", side_effect=AssertionError("wrong-size file stamped")):
            f = Path(temp, "large.jar")
            f.write_bytes(b"not the requested size")
            service = catalog_search.SearchService()
            self.addCleanup(service.close)
            page = service.search({"version": "1.21.1", "loader": "fabric"}, "mods", "", 0, installed_files=[f])
            first, second = page["hits"]
            self.assertEqual([r["id"] for r in first["versions"]], ["ABC0", "ABC1", "ABC2"])
            self.assertTrue(first["versionsComplete"])
            self.assertEqual(first["categories"], ["library"])
            self.assertEqual(len(second["versions"]), 8)
            self.assertFalse(second["versionsComplete"])
            self.assertNotIn("url", first["versions"][0])
