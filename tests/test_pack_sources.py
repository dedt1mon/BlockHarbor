import copy
import hashlib
import json
import stat
import tempfile
import threading
import time
import unittest
import warnings
import zipfile
from pathlib import Path
from unittest.mock import patch

from launcher import lifecycle, pack_sources as packs


DATA = b"exact pinned mod bytes"


def mrfile(path="mods/test.jar", **extra):
    return {"path": path, "fileSize": len(DATA),
            "hashes": {name: hashlib.new(name, DATA).hexdigest() for name in ("sha1", "sha512")},
            "downloads": ["https://cdn.modrinth.com/data/abcd/versions/version/test.jar"], **extra}


def mrmeta(files=None, **extra):
    return {"formatVersion": 1, "game": "minecraft", "versionId": "pinned-pack-1", "name": "Точный набор",
            "files": [mrfile()] if files is None else files,
            "dependencies": {"minecraft": "1.21.1", "neoforge": "21.1.267"}, **extra}


def cfmeta(files=None, **extra):
    return {"manifestType": "minecraftModpack", "manifestVersion": 1, "name": "CF pack",
            "minecraft": {"version": "1.21.1", "modLoaders": [{"id": "neoforge-21.1.267", "primary": True}]},
            "files": [{"projectID": 10, "fileID": 20, "required": True}] if files is None else files,
            "overrides": "overrides", **extra}


class FakeCF:
    def __init__(self, *, configured=True):
        self.enabled = configured
        self.calls = []
        self.files = {20: {"id": 20, "modId": 10, "gameId": 432, "isAvailable": True,
                           "fileName": "pinned.jar", "fileLength": len(DATA),
                           "hashes": [{"algo": 1, "value": hashlib.sha1(DATA).hexdigest()},
                                      {"algo": 2, "value": hashlib.md5(DATA).hexdigest()}],
                           "gameVersions": ["1.21.1", "NeoForge"],
                           "downloadUrl": "https://edge.forgecdn.net/files/0/20/pinned.jar"}}
        self.projects = {10: {"id": 10, "gameId": 432, "classId": 6, "isAvailable": True,
                             "allowModDistribution": True,
                             "links": {"websiteUrl": "https://www.curseforge.com/minecraft/mc-mods/pinned"}}}
        self.url = None

    def configured(self):
        return self.enabled

    def post(self, path, body):
        self.calls.append((path, copy.deepcopy(body)))
        ids = body.get("fileIds", body.get("modIds"))
        source = self.files if path == "/mods/files" else self.projects
        return {"data": [copy.deepcopy(source[ident]) for ident in ids if ident in source]}

    def get(self, path, **params):
        self.calls.append((path, params))
        return {"data": self.url}


class PackSourcesTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.path = self.root / "not-a-pack-extension.bin"

    def archive(self, manifest, metadata, extras=()):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with zipfile.ZipFile(self.path, "w") as archive:
                if manifest:
                    archive.writestr(manifest, json.dumps(metadata))
                for name, value in extras:
                    if isinstance(name, str) and "\\" in name:
                        item = zipfile.ZipInfo()
                        item.filename = item.orig_filename = name
                        name = item
                    archive.writestr(name, value)
        return self.path

    def inspect(self, metadata=None, extras=(), **kwargs):
        return packs.inspect_archive(self.archive("modrinth.index.json", mrmeta() if metadata is None else metadata, extras), **kwargs)

    def cf(self, api, metadata=None, extras=()):
        return packs.inspect_archive(self.archive("manifest.json", cfmeta() if metadata is None else metadata, extras), curseforge_api=api)

    def test_format_by_content_and_exact_versions(self):
        plan = self.inspect()
        self.assertEqual(plan["format"], "modrinth")
        self.assertEqual((plan["minecraft"], plan["loader"], plan["loaderVersion"]), ("1.21.1", "neoforge", "21.1.267"))
        row = plan["files"][0]
        self.assertEqual(row["mode"], "automatic")
        self.assertEqual(row["hashes"], mrfile()["hashes"])
        self.assertEqual(row["size"], len(DATA))
        self.assertTrue(row["required"])
        self.assertEqual(row["id"], self.inspect()["files"][0]["id"])

    def test_client_optional_and_unsupported(self):
        metadata = mrmeta(files=[mrfile(), mrfile("mods/optional.jar", env={"client": "optional", "server": "required"}),
                                 mrfile("mods/server.jar", env={"client": "unsupported", "server": "required"})])
        rows = self.inspect(metadata)["files"]
        self.assertEqual([row["path"] for row in rows], ["mods/test.jar", "mods/optional.jar"])
        self.assertEqual([row["required"] for row in rows], [True, False])

    def test_partial_environment_keeps_existing_required_defaults(self):
        metadata = mrmeta(files=[mrfile(env={"client": "optional"}), mrfile("mods/other.jar", env={"server": "unsupported"})])
        self.assertEqual([row["required"] for row in self.inspect(metadata)["files"]], [False, True])
        with self.assertRaises(ValueError):
            self.inspect(mrmeta(files=[mrfile(env={"client": {"bad": "value"}})]))

    def test_client_override_precedence_server_not_installed(self):
        plan = self.inspect(mrmeta(files=[]), [("overrides/config/a.json", b"{}"),
                            ("client-overrides/config/a.json", b'{"client":true}'),
                            ("server-overrides/config/server.json", b"{}")])
        self.assertEqual(len(plan["files"]), 1)
        self.assertEqual(plan["files"][0]["archivePath"], "client-overrides/config/a.json")

    def test_declared_download_overridden_without_wasteful_download(self):
        plan = self.inspect(extras=[("overrides/mods/test.jar", DATA)])
        self.assertEqual(plan["files"][0]["mode"], "embedded")
        self.assertEqual(plan["files"][0]["downloads"], [])

    def test_unknown_dependency_preserved_for_capability_check(self):
        plan = self.inspect(mrmeta(dependencies={"minecraft": "1.21.1", "example-loader": "1.2"}))
        self.assertEqual(plan["loader"], "example-loader")
        self.assertTrue(plan["warnings"])

    def test_vanilla_has_no_loader_pin(self):
        plan = self.inspect(mrmeta(files=[], dependencies={"minecraft": "1.21.1"}))
        self.assertEqual((plan["loader"], plan["loaderVersion"]), ("vanilla", ""))

    def test_unknown_extra_dependency_never_silently_ignored(self):
        with self.assertRaises(ValueError):
            self.inspect(mrmeta(dependencies={"minecraft": "1.21.1", "neoforge": "21.1.267", "custom": "1"}))

    def test_both_mr_hashes_required_and_well_formed(self):
        for hashes in ({"sha1": "1" * 40}, {"sha1": "1" * 40, "sha512": "not a digest"}, {}, []):
            with self.subTest(hashes=hashes), self.assertRaises(ValueError):
                self.inspect(mrmeta(files=[mrfile(hashes=hashes)]))

    def test_declared_paths_case_collisions_and_injection_rejected(self):
        for path in ("../outside.jar", "/absolute.jar", "C:/escape.jar", "mods/a:stream.jar", "mods/CON.jar",
                     "mods\\evil.jar", "runtime/java.exe", "versions/owned.json", "libraries/evil.jar",
                     ".blockharbor-install.json", "config/accounts.json", "scripts/run.ps1"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.inspect(mrmeta(files=[mrfile(path)]))
        with self.assertRaises(ValueError):
            self.inspect(mrmeta(files=[mrfile("mods/A.jar"), mrfile("mods/a.jar")]))

    def test_override_paths_symlinks_and_unicode_aliases_rejected(self):
        symlink = zipfile.ZipInfo("overrides/mods/link.jar")
        symlink.create_system = 3
        symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
        cases = [[("overrides/../outside", b"x")], [(symlink, b"target")],
                 [("overrides/mods/A.jar", b"a"), ("overrides/mods/a.jar", b"b")],
                 [("overrides/config/caf\u00e9.json", b"{}"), ("overrides/config/cafe\u0301.json", b"{}")],
                 [("overrides/config", b"file"), ("overrides/config/a.json", b"{}")],
                 [("overrides/config/a.json", b"{}"), ("overrides/config", b"file")]]
        for extra in cases:
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                self.inspect(mrmeta(files=[]), extra)

    def test_cross_layer_case_alias_and_file_directory_conflict_rejected(self):
        for extra in ([('overrides/config/A.json', b'{}'), ('client-overrides/config/a.json', b'{}')],
                      [('overrides/config/a.json', b'{}'), ('client-overrides/config/a.json/child.txt', b'x')]):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                self.inspect(mrmeta(files=[]), extra)

    def test_ambiguous_or_duplicate_root_manifests_rejected(self):
        for extra in ([('manifest.json', json.dumps(cfmeta()))], [('modrinth.index.json', json.dumps(mrmeta()))],
                      [('MODRINTH.INDEX.JSON', json.dumps(mrmeta()))]):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                self.inspect(extras=extra)

    def test_unknown_format_and_nested_manifest_rejected(self):
        for names in ([('inner/modrinth.index.json', json.dumps(mrmeta()))], [('something.txt', 'x')]):
            with self.subTest(names=names), self.assertRaises(ValueError):
                packs.inspect_archive(self.archive(None, None, names))

    def test_duplicate_json_fields_rejected(self):
        path = self.archive(None, None, [('modrinth.index.json', '{"game":"minecraft","game":"other"}')])
        with self.assertRaises(ValueError):
            packs.inspect_archive(path)

    def test_declared_total_and_file_limits(self):
        with patch.object(packs, "MAX_TOTAL", 10), self.assertRaises(ValueError):
            self.inspect()
        with self.assertRaises(ValueError):
            self.inspect(mrmeta(files=[mrfile(fileSize=512 * 1024**2 + 1)]))
        with self.assertRaises(ValueError):
            self.inspect(mrmeta(files=[mrfile(fileSize=True)]))

    def test_high_compression_rejected_before_extract(self):
        with zipfile.ZipFile(self.path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("modrinth.index.json", json.dumps(mrmeta(files=[])))
            archive.writestr("overrides/resources/bomb.bin", b"0" * (9 * 1024**2))
        with self.assertRaisesRegex(ValueError, "сжатия"):
            packs.inspect_archive(self.path)

    def test_https_only_no_credentials_and_scoped_github_redirects(self):
        bad = ("http://cdn.modrinth.com/a", "https://cdn.modrinth.com.evil/a", "https://localhost/a",
               "https://user:pass@github.com/a", "https://github.com/a?api-key=secret", "https://github.com/a b",
               "https://github.com:444/a", "https://github.com/a#fragment")
        for url in bad:
            with self.subTest(url=url), self.assertRaises(ValueError):
                self.inspect(mrmeta(files=[mrfile(downloads=[url])]))
        row = self.inspect(mrmeta(files=[mrfile(downloads=["https://github.com/author/repo/releases/download/v1/a.jar"])]))["files"][0]
        self.assertIn("release-assets.githubusercontent.com", row["hosts"])
        self.assertNotIn("gitlab.com", row["hosts"])

    def test_blockharbor_preview_preserves_semantics(self):
        meta = {"format": "BlockHarbor", "formatVersion": 1, "name": "Native", "minecraft": "1.21.1",
                "loader": "neoforge", "loaderVersion": "21.1.267", "worlds": True}
        path = self.archive("blockharbor.json", meta, [("mods/a.jar", DATA), ("saves/New/level.dat", b"world")])
        plan = packs.inspect_archive(path)
        self.assertEqual(plan["format"], "blockharbor")
        self.assertEqual([row["mode"] for row in plan["files"]], ["embedded", "embedded"])
        self.assertEqual(plan["loaderVersion"], "21.1.267")

    def test_blockharbor_private_and_bundle_validation_reused(self):
        meta = {"format": "BlockHarbor", "formatVersion": 1, "name": "Native", "minecraft": "1.21.1", "loader": "neoforge"}
        with self.assertRaises(ValueError):
            packs.inspect_archive(self.archive("blockharbor.json", meta, [("config/accounts.json", b"{}")]))
        with self.assertRaises(ValueError):
            packs.inspect_archive(self.archive("blockharbor.json", {**meta, "formatVersion": 2, "loaderFiles": True}))

    def test_cf_no_key_makes_no_requests_and_requires_metadata_for_manual(self):
        api = FakeCF(configured=False)
        plan = self.cf(api)
        self.assertFalse(api.calls)
        self.assertEqual(plan["files"][0]["mode"], "unavailable")
        self.assertEqual(plan["files"][0]["hashes"], {})
        self.assertTrue(plan["warnings"])

    def test_cf_uses_bulk_exact_ids_and_retains_all_hashes_without_mutating_provider(self):
        api = FakeCF()
        row = self.cf(api)["files"][0]
        self.assertEqual(row["mode"], "automatic")
        self.assertEqual(row["id"], "curseforge:10:20")
        self.assertEqual(row["path"], "mods/pinned.jar")
        self.assertEqual(row["hashes"], {"sha1": hashlib.sha1(DATA).hexdigest(), "md5": hashlib.md5(DATA).hexdigest()})
        self.assertEqual(set(path for path, _ in api.calls), {"/mods", "/mods/files"})
        self.assertEqual(len(api.files[20]["hashes"]), 2)

    def test_cf_distribution_disabled_is_manual_and_never_requests_alternate_url(self):
        api = FakeCF()
        api.projects[10]["allowModDistribution"] = False
        api.files[20]["downloadUrl"] = None
        row = self.cf(api)["files"][0]
        self.assertEqual(row["mode"], "manual")
        self.assertIn("sha1", row["hashes"])
        self.assertEqual(row["downloads"], [])
        self.assertTrue(row["sourceUrl"].endswith("/pinned/files/20"))
        self.assertEqual(len(api.calls), 2)

    def test_cf_missing_download_url_resolved_by_official_exact_endpoint(self):
        api = FakeCF()
        api.files[20]["downloadUrl"] = None
        api.url = "https://mediafilez.forgecdn.net/files/0/20/pinned.jar"
        row = self.cf(api)["files"][0]
        self.assertEqual(row["mode"], "automatic")
        self.assertEqual(row["downloads"], [api.url])
        self.assertIn(("/mods/10/files/20/download-url", {}), api.calls)

    def test_cf_md5_only_requires_manual(self):
        api = FakeCF()
        api.files[20]["hashes"] = api.files[20]["hashes"][1:]
        row = self.cf(api)["files"][0]
        self.assertEqual(row["mode"], "manual")
        self.assertEqual(row["hashes"], {"md5": hashlib.md5(DATA).hexdigest()})

    def test_cf_mismatched_game_loader_owner_and_unverifiable_files_blocked(self):
        for extra in ({"gameVersions": ["1.20.1", "NeoForge"]}, {"gameVersions": ["1.21.1", "Fabric"]},
                      {"gameVersions": []}, {"modId": 99}, {"gameId": 1}, {"hashes": []},
                      {"isAvailable": False}, {"fileLength": True}, {"fileName": "../bad.jar"}):
            with self.subTest(extra=extra):
                api = FakeCF()
                api.files[20].update(extra)
                self.assertEqual(self.cf(api)["files"][0]["mode"], "unavailable")

    def test_cf_unsafe_download_url_is_manual_never_used(self):
        for url in ("https://evil.invalid/test.jar", "https://edge.forgecdn.net/not-files/test.jar",
                    "https://edge.forgecdn.net/files/test.jar?api-key=secret"):
            with self.subTest(url=url):
                api = FakeCF()
                api.files[20]["downloadUrl"] = url
                row = self.cf(api)["files"][0]
                self.assertEqual(row["mode"], "manual")
                self.assertEqual(row["downloads"], [])
                self.assertNotIn("secret", json.dumps(row))

    def test_cf_optional_resources_route_from_official_class(self):
        api = FakeCF()
        api.projects[10]["classId"] = 12
        api.files[20].update(fileName="textures.zip", gameVersions=["1.21.1"])
        row = self.cf(api, cfmeta(files=[{"projectID": 10, "fileID": 20, "required": False}]))["files"][0]
        self.assertEqual(row["path"], "resourcepacks/textures.zip")
        self.assertFalse(row["required"])
        self.assertEqual(row["mode"], "automatic")

    def test_cf_unknown_class_and_duplicate_references_block(self):
        api = FakeCF()
        api.projects[10]["classId"] = 999999
        self.assertEqual(self.cf(api)["files"][0]["mode"], "unavailable")
        with self.assertRaises(ValueError):
            self.cf(FakeCF(), cfmeta(files=[{"projectID": 10, "fileID": 20}, {"projectID": 10, "fileID": 21}]))

    def test_cf_pinned_loader_and_ambiguous_primary(self):
        plan = self.cf(FakeCF(configured=False))
        self.assertEqual(plan["loaderVersion"], "21.1.267")
        with self.assertRaises(ValueError):
            self.cf(FakeCF(), cfmeta(minecraft={"version": "1.21.1", "modLoaders": [
                {"id": "fabric-0.16.9", "primary": True}, {"id": "forge-52.0.0", "primary": True}]}))

    def test_cf_override_cannot_replace_exact_file(self):
        with self.assertRaises(ValueError):
            self.cf(FakeCF(), extras=[("overrides/mods/pinned.jar", b"different")])

    def test_cf_batches_at_most_fifty_and_bounded_concurrency(self):
        api = FakeCF()
        requests = []
        for index in range(121):
            pid, fid = 1000 + index, 2000 + index
            requests.append({"projectID": pid, "fileID": fid, "required": True})
            api.files[fid] = {**api.files[20], "id": fid, "modId": pid, "fileName": f"m{index}.jar"}
            api.projects[pid] = {**api.projects[10], "id": pid}
        active = peak = 0
        lock = threading.Lock()
        original = api.post

        def slow(path, payload):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            try:
                time.sleep(0.005)
                return original(path, payload)
            finally:
                with lock:
                    active -= 1

        api.post = slow
        plan = self.cf(api, cfmeta(files=requests))
        self.assertEqual(len(plan["files"]), 121)
        self.assertEqual(len(api.calls), 6)
        self.assertLessEqual(peak, 4)
        self.assertTrue(all(len(next(iter(body.values()))) <= 50 for _, body in api.calls))

    def test_metadata_workers_inherit_cancellation(self):
        api = FakeCF()
        scope = lifecycle.CancellationScope()

        def cancel(path, body):
            self.assertIsNot(lifecycle.current_scope(), scope)
            self.assertIsNotNone(lifecycle.current_scope())
            scope.cancel()
            lifecycle.check()

        api.post = cancel
        with lifecycle.bind(scope), self.assertRaises(lifecycle.OperationCancelled):
            self.cf(api)

    def test_provider_error_cancels_only_owned_work_and_bounds_submission(self):
        parent = lifecycle.CancellationScope()
        started = []
        workers = []

        def fail_or_wait(number):
            started.append(number)
            workers.append(threading.current_thread())
            if number == 0:
                raise ValueError("provider unavailable")
            lifecycle.wait(2)
            return number

        with lifecycle.bind(parent), self.assertRaisesRegex(ValueError, "provider unavailable"):
            list(packs._parallel_map(fail_or_wait, range(100), time.monotonic() + 5))
        self.assertFalse(parent.event.is_set())
        self.assertLessEqual(len(started), 4)
        self.assertTrue(all(worker.daemon and not worker.is_alive() for worker in workers))

    def test_metadata_deadline_stops_own_workers_without_cancelling_window(self):
        parent = lifecycle.CancellationScope()
        workers = []

        def wait_for_abort(number):
            workers.append(threading.current_thread())
            lifecycle.wait(5)
            return number

        started = time.monotonic()
        with lifecycle.bind(parent), self.assertRaisesRegex(ValueError, "Истекло время"):
            list(packs._parallel_map(wait_for_abort, range(100), started + 0.02))
        self.assertLess(time.monotonic() - started, 1)
        self.assertFalse(parent.event.is_set())
        self.assertTrue(all(worker.daemon and not worker.is_alive() for worker in workers))

    def test_offline_metadata_is_unavailable_and_parent_remains_usable(self):
        api = FakeCF()
        parent = lifecycle.CancellationScope()
        api.post = lambda *args: (_ for _ in ()).throw(ValueError("temporary API failure"))
        with lifecycle.bind(parent):
            plan = self.cf(api)
            lifecycle.check()
        self.assertFalse(parent.event.is_set())
        self.assertEqual(plan["files"][0]["mode"], "unavailable")
        self.assertTrue(plan["warnings"])


if __name__ == "__main__":
    unittest.main()
