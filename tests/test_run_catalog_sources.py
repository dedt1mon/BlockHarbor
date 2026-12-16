"""Exact opt-in catalog bytes pass through the real snapshot-copy journal."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import threading
import unittest
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from launcher import execution_configs, execution_neoforge, game, lifecycle
from launcher import run_catalog_sources as catalog
from launcher import run_copy_recovery as recovery
from launcher import run_input_sources, run_manifest, run_materialize
from test_run_input_sources import InputFixture, MOD_A, MOD_B, SEED


MOD_C = b"exact catalog input with independently verified content\n" * 701


class MemoryResponse:
    """A transport response, not a fake resolver or copy implementation."""

    def __init__(self, data, *, headers=None, code=200, chunk=None):
        self.stream = io.BytesIO(data)
        self.headers = {"Content-Length": str(len(data))} if headers is None else headers
        self.code, self.chunk = code, chunk
        self.closed = False
        self.read_sizes, self.bytes_read = [], 0

    def getcode(self):
        return self.code

    def read(self, amount=-1):
        self.read_sizes.append(amount)
        if self.chunk is not None:
            amount = self.chunk if amount < 0 else min(amount, self.chunk)
        data = self.stream.read(amount)
        self.bytes_read += len(data)
        return data

    read1 = read

    def close(self):
        self.closed = True
        self.stream.close()


class CatalogTransport:
    """Only fixed Modrinth hash lookup and its selected CDN URL are accepted."""

    def __init__(self, payloads):
        self.payloads = {hashlib.sha512(data).hexdigest(): data for data in payloads}
        self.metadata, self.urls = {}, {}
        self.requests, self.responses = [], []
        self.metadata_factory = self.body_factory = None
        for digest, data in self.payloads.items():
            url = "https://cdn.modrinth.com/data/ProjectA/versions/VersionA/" + digest[:20] + ".jar"
            self.urls[url] = data
            # Real Modrinth metadata commonly has SHA512/SHA1, without SHA256.
            self.metadata[digest] = {"id": "VersionA", "project_id": "ProjectA", "files": [{
                "filename": "provider-name.jar", "primary": True, "url": url,
                "size": len(data), "hashes": {"sha512": digest, "sha1": hashlib.sha1(data).hexdigest()},
            }]}

    @property
    def lookups(self):
        return [row for row in self.requests if row["host"] == "api.modrinth.com"]

    @property
    def bodies(self):
        return [row for row in self.requests if row["host"] == "cdn.modrinth.com"]

    def __call__(self, url, hosts, *, headers=None, timeout=15):
        parsed = urlsplit(url)
        self.requests.append({"url": url, "host": parsed.hostname, "hosts": set(hosts),
                              "headers": dict(headers or {}), "timeout": timeout})
        if parsed.hostname == "api.modrinth.com":
            assert set(hosts) == {"api.modrinth.com"}, hosts
            assert parsed.path.startswith("/v2/version_file/"), url
            assert parse_qs(parsed.query) == {"algorithm": ["sha512"]}, url
            digest = parsed.path.rsplit("/", 1)[1]
            assert digest in self.metadata, "A nonselected hash was sent to the catalog"
            response = (self.metadata_factory(digest) if self.metadata_factory else
                        MemoryResponse(json.dumps(self.metadata[digest]).encode("utf-8")))
        elif parsed.hostname == "cdn.modrinth.com":
            assert set(hosts) == {"cdn.modrinth.com"}, hosts
            assert url in self.urls, "An unselected artifact or dependency was requested"
            assert not any(key.lower() in {"range", "if-range"} for key in (headers or {})), headers
            response = self.body_factory(url) if self.body_factory else MemoryResponse(self.urls[url])
        else:
            raise AssertionError("Unexpected transport host: " + str(parsed.hostname))
        self.responses.append(response)
        return response


def save_manifest(root, manifest):
    value = run_manifest.validate_manifest(manifest)
    identifier = run_manifest.manifest_id(value)
    path = Path(root) / "run-snapshots/manifests" / (identifier + ".json")
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                    encoding="utf-8")
    return identifier


def operation_payload(store, copy_id):
    with store.connection() as db:
        row = db.execute("SELECT payload FROM snapshot_copy_operations WHERE id=?", (copy_id,)).fetchone()
    return json.loads(row[0]) if row and row[0] is not None else None


def assert_sources(test, result, *, cache=0, local=0, catalog_files=0, existing=0):
    test.assertEqual(result["inputSources"], {"format": "BlockHarborCopyInputs/2",
        "cacheFiles": cache, "localFiles": local, "catalogFiles": catalog_files,
        "existingFiles": existing})
    test.assertEqual(cache + local + catalog_files + existing, result["fileCount"])


class CatalogInputSourceTests(unittest.TestCase):
    def setUp(self):
        self.fixture = InputFixture(self)
        self.root, self.store = self.fixture.root, self.fixture.store
        self.enterContext(patch.object(socket, "create_connection", side_effect=AssertionError("No external network")))
        self.enterContext(patch.object(socket.socket, "connect", side_effect=AssertionError("No external network")))
        self.enterContext(patch.object(game, "install", side_effect=AssertionError("No runtime preparation")))

    def missing(self, files=None):
        snapshot = self.fixture.capture(files)
        self.fixture.missing(snapshot)
        return snapshot

    def create(self, snapshot, **kwargs):
        return self.fixture.create(snapshot, allow_catalog=True, **kwargs)

    def assert_unpublished(self, snapshot, **kwargs):
        profiles, active = self.store.all(), self.store.get("active")
        with self.assertRaises((OSError, ValueError)) as failure:
            self.create(snapshot, **kwargs)
        self.assertEqual(self.store.all(), profiles)
        self.assertEqual(self.store.get("active"), active)
        return failure.exception

    def test_default_and_explicit_false_never_lookup_missing_inputs(self):
        snapshot = self.missing()
        with patch.object(catalog, "_open", side_effect=AssertionError("No consent for network")):
            for params in ({}, {"allow_catalog": False}):
                with self.subTest(params=params), self.assertRaises((OSError, ValueError)):
                    self.fixture.create(snapshot, **params)
        self.assertEqual(len(self.store.all()), 1)
        self.assertEqual(self.store.get("active"), self.fixture.active)

    def test_catalog_permission_does_not_bypass_available_cache_or_local_bytes(self):
        snapshot = self.fixture.capture({"mods/cached.jar": MOD_A, "mods/local.jar": MOD_B})
        self.fixture.missing(snapshot, "mods/local.jar")
        self.fixture.donor({"mods/different-name.zip": MOD_B})
        with patch.object(catalog, "_open", side_effect=AssertionError("Available bytes need no catalog")):
            result = self.create(snapshot)
        assert_sources(self, result, cache=1, local=1)

    def test_mixed_sources_create_independent_outputs_without_repairing_cas_or_donors(self):
        files = {"mods/cached.jar": MOD_A, "mods/local.jar": MOD_B, "mods/catalog.jar": MOD_C}
        snapshot = self.fixture.capture(files)
        missing = self.fixture.missing(snapshot, "mods/local.jar", "mods/catalog.jar")
        _pid, donor = self.fixture.donor({"mods/renamed.zip": MOD_B, "options.txt": b"private"})
        donor_before, cache_before = self.fixture.tree(donor), self.fixture.tree(self.root / "run-snapshots")
        wire = CatalogTransport([MOD_C])
        with patch.object(catalog, "_open", side_effect=wire):
            result = self.create(snapshot)
        assert_sources(self, result, cache=1, local=1, catalog_files=1)
        folder = self.store.folder(result["id"])
        for relative, payload in files.items():
            path = folder / relative
            self.assertEqual(path.read_bytes(), payload)
            self.assertEqual(path.stat().st_nlink, 1)
        self.assertFalse(os.path.samestat((folder / "mods/local.jar").stat(), (donor / "mods/renamed.zip").stat()))
        self.assertEqual(self.fixture.tree(donor), donor_before)
        self.assertEqual(self.fixture.tree(self.root / "run-snapshots"), cache_before)
        self.assertTrue(all(not path.exists() for path in missing))
        self.assertFalse((folder / "options.txt").exists())
        self.assertEqual(self.store.get("active"), self.fixture.active)
        self.assertEqual((len(wire.lookups), len(wire.bodies)), (1, 1))
        self.assertTrue(all(response.closed for response in wire.responses))

    def test_exact_secondary_file_ignores_primary_dependencies_and_provider_filename(self):
        snapshot = self.missing({"mods/selected-name.jar": MOD_C})
        wire = CatalogTransport([MOD_C])
        metadata = next(iter(wire.metadata.values()))
        exact = metadata["files"][0]
        exact.update(primary=False, filename="../../provider-path-must-not-be-written.zip")
        metadata["files"].insert(0, {"filename": "latest.jar", "primary": True, "size": len(MOD_C),
            "url": "https://cdn.modrinth.com/latest.jar", "hashes": {"sha512": "0" * 128}})
        metadata["dependencies"] = [{"project_id": "NotSelected", "dependency_type": "required"}]
        with patch.object(catalog, "_open", side_effect=wire):
            result = self.create(snapshot)
        assert_sources(self, result, catalog_files=1)
        folder = self.store.folder(result["id"])
        self.assertEqual((folder / "mods/selected-name.jar").read_bytes(), MOD_C)
        self.assertEqual({p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()},
                         {"mods/selected-name.jar", game.STAMP, run_materialize.RECEIPT})
        self.assertEqual((len(wire.lookups), len(wire.bodies)), (1, 1))

    def test_sha512_only_metadata_does_not_skip_manifest_sha256_verification(self):
        snapshot = self.missing()
        manifest = copy.deepcopy(snapshot.manifest)
        manifest["files"][0]["sha256"] = "0" * 64
        identifier = save_manifest(self.root, manifest)
        wire = CatalogTransport([MOD_A])
        with patch.object(catalog, "_open", side_effect=wire):
            self.assert_unpublished(identifier)
        self.assertEqual(len(wire.bodies), 1)
        self.assertTrue(all(response.closed for response in wire.responses))

    def test_catalog_counts_selected_paths_and_creates_no_shared_inodes(self):
        snapshot = self.missing({"mods/a.jar": MOD_C, "mods/b.jar": MOD_C})
        wire = CatalogTransport([MOD_C])
        with patch.object(catalog, "_open", side_effect=wire):
            result = self.create(snapshot)
        assert_sources(self, result, catalog_files=2)
        folder = self.store.folder(result["id"])
        first, second = folder / "mods/a.jar", folder / "mods/b.jar"
        self.assertEqual(first.read_bytes(), MOD_C)
        self.assertEqual(second.read_bytes(), MOD_C)
        self.assertFalse(os.path.samestat(first.stat(), second.stat()))
        first.write_bytes(b"independent edit")
        self.assertEqual(second.read_bytes(), MOD_C)

    def test_malformed_metadata_never_opens_a_payload_or_publishes(self):
        snapshot = self.missing()
        original = next(iter(CatalogTransport([MOD_A]).metadata.values()))
        cases = {"not-object": [], "no-files": {}, "empty": {"files": []},
                 "not-list": {"files": {}}, "nonobject-file": {"files": [None]},
                 "too-many-files": {"files": [copy.deepcopy(original["files"][0]) for _ in range(129)]}}
        for label, change in (
            ("size-bool", {"size": True}), ("size-mismatch", {"size": len(MOD_A) + 1}),
            ("sha512-mismatch", {"hashes": {"sha512": "0" * 128}}),
            ("optional-sha256-conflict", {"hashes": {"sha512": hashlib.sha512(MOD_A).hexdigest(), "sha256": "0" * 64}}),
            ("external-url", {"url": "https://private.invalid/SECRET_METADATA_URL"}),
            ("plain-http", {"url": "http://cdn.modrinth.com/file.jar"}),
            ("userinfo", {"url": "https://user@cdn.modrinth.com/file.jar"}),
            ("fragment", {"url": "https://cdn.modrinth.com/file.jar#fragment"}),
        ):
            value = copy.deepcopy(original)
            value["files"][0].update(change)
            cases[label] = value
        cases["ambiguous-exact-files"] = {"files": original["files"] * 2}
        for label, value in cases.items():
            with self.subTest(label=label):
                wire = CatalogTransport([MOD_A])
                wire.metadata[hashlib.sha512(MOD_A).hexdigest()] = value
                with patch.object(catalog, "_open", side_effect=wire):
                    error = self.assert_unpublished(snapshot)
                self.assertEqual(len(wire.bodies), 0)
                self.assertNotIn("SECRET_METADATA_URL", str(error))
                self.assertTrue(all(response.closed for response in wire.responses))

    def test_invalid_body_length_encoding_hash_and_eof_never_publish(self):
        snapshot = self.missing()
        cases = {
            "wrong-hash": (b"x" * len(MOD_A), {"Content-Length": str(len(MOD_A))}),
            "short-body": (MOD_A[:-1], {"Content-Length": str(len(MOD_A))}),
            "extra-eof-byte": (MOD_A + b"!", {"Content-Length": str(len(MOD_A))}),
            "gzip": (MOD_A, {"Content-Length": str(len(MOD_A)), "Content-Encoding": "gzip"}),
            "invalid-length": (MOD_A, {"Content-Length": "not-an-integer"}),
            "wrong-length": (MOD_A, {"Content-Length": str(len(MOD_A) + 1)}),
        }
        for label, (body, headers) in cases.items():
            with self.subTest(label=label):
                wire = CatalogTransport([MOD_A])
                response = MemoryResponse(body, headers=headers)
                wire.body_factory = lambda _url: response
                with patch.object(catalog, "_open", side_effect=wire):
                    self.assert_unpublished(snapshot)
                self.assertTrue(response.closed)
                self.assertLessEqual(response.bytes_read, len(MOD_A) + 1)

    def test_unsafe_or_corrupt_existing_cas_never_falls_through_to_catalog(self):
        for kind in ("corrupt", "directory", "symlink", "hardlink"):
            with self.subTest(kind=kind):
                snapshot = self.fixture.capture({"mods/" + kind + ".jar": (kind + " payload").encode()})
                entry = snapshot.manifest["files"][0]
                cached = self.fixture.object_path(entry)
                cached.unlink()
                outside = self.root / (kind + "-outside")
                outside.write_bytes((kind + " payload").encode())
                if kind == "corrupt": cached.write_bytes(b"x" * entry["size"])
                elif kind == "directory": cached.mkdir()
                elif kind == "symlink": cached.symlink_to(outside)
                else: os.link(outside, cached)
                try:
                    with patch.object(catalog, "_open", side_effect=AssertionError("Unsafe CAS cannot authorize network")):
                        self.assert_unpublished(snapshot)
                    self.assertEqual(outside.read_bytes(), (kind + " payload").encode())
                finally:
                    # The next capture verifies the whole CAS inventory. Each
                    # malformed-object case must leave the fixture ordinary.
                    if kind == "directory": cached.rmdir()
                    else: cached.unlink()
                    cached.write_bytes((kind + " payload").encode())

    def test_cas_reappearing_after_metadata_must_be_rechecked_before_cdn(self):
        snapshot = self.missing()
        cached = self.fixture.object_path(snapshot.manifest["files"][0])
        wire = CatalogTransport([MOD_A])
        reached = []
        def checkpoint(name, _context):
            if name == "catalog-source-selected":
                reached.append(name)
                cached.write_bytes(b"x" * len(MOD_A))
        with patch.object(catalog, "_open", side_effect=wire), patch.object(catalog, "_checkpoint", side_effect=checkpoint):
            self.assert_unpublished(snapshot)
        self.assertEqual(reached, ["catalog-source-selected"])
        self.assertEqual(len(wire.bodies), 0)
        self.assertEqual(cached.read_bytes(), b"x" * len(MOD_A))

    def test_unstable_or_limited_local_resolution_cannot_trigger_network_fallback(self):
        snapshot = self.missing()
        _pid, donor = self.fixture.donor({"mods/local.jar": MOD_A})
        changed = []
        def checkpoint(name, _context):
            if name == "local-source-selected":
                changed.append(name)
                (donor / "mods/local.jar").write_bytes(b"x" * len(MOD_A))
        with patch.object(catalog, "_open", side_effect=AssertionError("Resolver failure is not a cache miss")):
            with patch.object(run_input_sources, "_checkpoint", side_effect=checkpoint):
                self.assert_unpublished(snapshot)
            self.assertEqual(changed, ["local-source-selected"])
            with patch.object(run_input_sources, "MAX_PROFILES", 0):
                self.assert_unpublished(snapshot)

    def test_missing_projected_config_is_never_sent_to_the_catalog(self):
        snapshot = self.fixture.capture({}, config=SEED, runtime=dict(execution_neoforge.RUNTIME))
        self.fixture.missing(snapshot)
        with patch.object(catalog, "_open", side_effect=AssertionError("Config is not a catalog mod")):
            self.assert_unpublished(snapshot)

    def test_metadata_and_lookup_request_byte_budgets_are_finite(self):
        snapshot = self.missing()
        limits = ((catalog, "MAX_METADATA_BYTES", 128),
                  (catalog, "MAX_TOTAL_METADATA_BYTES", 128),
                  (catalog, "MAX_LOOKUPS", 0), (catalog, "MAX_REQUESTS", 1),
                  (catalog, "MAX_NETWORK_BYTES", len(MOD_A) - 1),
                  (catalog, "MAX_SECONDS", 0), (run_input_sources, "MAX_READ_BYTES", 0))
        for module, name, value in limits:
            with self.subTest(limit=name):
                wire = CatalogTransport([MOD_A])
                with patch.object(module, name, value), patch.object(catalog, "_open", side_effect=wire):
                    self.assert_unpublished(snapshot)
                self.assertLessEqual(len(wire.lookups), 1)
                self.assertLessEqual(len(wire.bodies), 1)
                self.assertTrue(all(response.closed for response in wire.responses))
                if name == "MAX_METADATA_BYTES":
                    self.assertLessEqual(sum(response.bytes_read for response in wire.responses), value + 1)

    def test_provider_errors_never_expose_raw_url_or_response_body(self):
        snapshot = self.missing()
        for failing_host in ("api.modrinth.com", "cdn.modrinth.com"):
            with self.subTest(host=failing_host):
                wire = CatalogTransport([MOD_A])
                error_body = io.BytesIO(b"SECRET_PROVIDER_BODY")
                def opened(url, hosts, **kwargs):
                    if urlsplit(url).hostname == failing_host:
                        raise HTTPError(url + "?token=SECRET_PROVIDER_URL", 503,
                                        "SECRET_PROVIDER_REASON", {}, error_body)
                    return wire(url, hosts, **kwargs)
                with patch.object(catalog, "_open", side_effect=opened):
                    error = self.assert_unpublished(snapshot)
                for private in ("SECRET_PROVIDER_BODY", "SECRET_PROVIDER_URL", "SECRET_PROVIDER_REASON"):
                    self.assertNotIn(private, str(error))
                self.assertTrue(error_body.closed)

    def test_second_metadata_response_cannot_read_past_remaining_aggregate_budget(self):
        snapshot = self.missing({"mods/a.jar": MOD_A, "mods/b.jar": MOD_B})
        wire = CatalogTransport([MOD_A, MOD_B])
        first_digest = hashlib.sha512(MOD_A).hexdigest()
        first_size = len(json.dumps(wire.metadata[first_digest]).encode("utf-8"))
        second_response = MemoryResponse(json.dumps(wire.metadata[hashlib.sha512(MOD_B).hexdigest()]).encode("utf-8"), headers={})
        wire.metadata_factory = lambda digest: (MemoryResponse(json.dumps(wire.metadata[digest]).encode("utf-8"))
                                                if digest == first_digest else second_response)
        with patch.object(catalog, "MAX_TOTAL_METADATA_BYTES", first_size + 17), \
                patch.object(catalog, "_open", side_effect=wire):
            self.assert_unpublished(snapshot)
        self.assertEqual((len(wire.lookups), len(wire.bodies)), (2, 1))
        self.assertGreater(second_response.bytes_read, 0)
        self.assertLessEqual(second_response.bytes_read, 18, "Only the remaining bytes plus one EOF probe may be read")
        self.assertTrue(second_response.closed)

    def test_cancel_after_open_closes_body_before_any_payload_read(self):
        snapshot = self.missing()
        wire, scope = CatalogTransport([MOD_A]), lifecycle.CancellationScope()
        response = MemoryResponse(MOD_A)
        def opened_body(_url):
            scope.cancel()
            return response
        wire.body_factory = opened_body
        with patch.object(catalog, "_open", side_effect=wire), lifecycle.bind(scope):
            with self.assertRaises(lifecycle.OperationCancelled):
                self.create(snapshot)
        self.assertTrue(response.closed)
        self.assertEqual(response.bytes_read, 0)
        self.assertEqual(len(self.store.all()), 1)

    def test_parent_cancellation_unblocks_open_body_and_cleanup_stays_offline(self):
        snapshot = self.missing()
        entered, release = threading.Event(), threading.Event()
        class StalledResponse(MemoryResponse):
            def read(self, amount=-1):
                entered.set()
                if not release.wait(5):
                    raise AssertionError("Cancellation did not close the owned response")
                raise OSError("cancelled body")
            read1 = read
            def close(self):
                release.set()
                super().close()
        response = StalledResponse(MOD_A)
        wire, scope, errors = CatalogTransport([MOD_A]), lifecycle.CancellationScope(), []
        wire.body_factory = lambda _url: response
        def create():
            try:
                with lifecycle.bind(scope): self.create(snapshot)
            except BaseException as error: errors.append(error)
        worker = threading.Thread(target=create, daemon=True)
        with patch.object(catalog, "_open", side_effect=wire):
            try:
                worker.start()
                self.assertTrue(entered.wait(3), "Catalog body never opened")
                scope.cancel()
                worker.join(timeout=2)
                self.assertFalse(worker.is_alive(), "Cancellation left a catalog read blocked")
                self.assertEqual(len(errors), 1)
                self.assertIsInstance(errors[0], lifecycle.OperationCancelled)
                self.assertTrue(response.closed)
                self.assertEqual((len(wire.lookups), len(wire.bodies)), (1, 1))
                self.assertEqual(len(self.store.all()), 1)
            finally:
                scope.cancel()
                release.set()
                worker.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
