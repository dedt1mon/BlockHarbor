"""The real install transaction cannot publish success ahead of its assets."""

from concurrent.futures import Future
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import minecraft_launcher_lib as mc

from launcher import asset_overlap, game, lifecycle, preparation


class GameAssetOverlapTests(unittest.TestCase):
    version, pin, installed = "1.21.1", "21.1.267", "neoforge-21.1.267"

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cache, self.instance = self.root / "cache", self.root / "instance"
        self.instance.mkdir()
        self.imported_pin = {"version": self.version, "loader": "neoforge", "loader_version": self.pin}
        game._atomic_json(self.instance / game.STAMP, self.imported_pin)
        self.java = self.cache / "runtime/fixture-runtime/bin/java"
        self.parent = lifecycle.CancellationScope()
        self.threads = []
        self.transfers = []
        self.prepared_profiles = []
        self.asset_threads = []
        self.asset_scopes = []
        self.asset_error = None
        self.verified_offline = True
        self.release, self.assets_entered, self.assets_finished, self.vendor_finished = (
            threading.Event() for _ in range(4)
        )

        self.asset_bytes = (b"verified first asset", b"verified second asset")
        self.asset_hashes = [hashlib.sha1(value).hexdigest() for value in self.asset_bytes]
        self.asset_urls = ["https://resources.download.minecraft.net/" + key[:2] + "/" + key
                           for key in self.asset_hashes]
        self.asset_paths = [self.cache / "assets/objects" / key[:2] / key for key in self.asset_hashes]
        self.index_bytes = json.dumps({"objects": {
            "fixture/" + str(i): {"hash": key, "size": len(value)}
            for i, (key, value) in enumerate(zip(self.asset_hashes, self.asset_bytes))
        }}).encode()
        self.index_url = "https://example.invalid/assets.json"
        self.index_path = self.cache / "assets/indexes/fixture-assets.json"
        self.payloads = {self.index_url: self.index_bytes, **dict(zip(self.asset_urls, self.asset_bytes))}
        self.base_library = self._library("base", b"verified base library")
        self.loader_library = self._library("loader", b"verified loader library")
        self.metadata = {
            "id": self.version, "type": "release", "mainClass": "fixture.Main",
            "javaVersion": {"component": "fixture-runtime", "majorVersion": 21},
            "libraries": [self.base_library],
            "downloads": {"client": {"size": 4, "sha1": hashlib.sha1(b"game").hexdigest(),
                                      "url": "https://piston-data.mojang.com/client.jar"}},
            "arguments": {"game": [], "jvm": ["-cp", "${classpath}"]},
            "assets": "fixture-assets", "assetIndex": {
                "id": "fixture-assets", "url": self.index_url, "size": len(self.index_bytes),
                "sha1": hashlib.sha1(self.index_bytes).hexdigest(),
            },
        }

        self.provider = mc.mod_loader.get_mod_loader("neoforge")
        self.enterContext(patch.object(mc.mod_loader, "get_mod_loader", return_value=self.provider))
        self.enterContext(patch.object(mc.runtime, "get_executable_path", return_value=str(self.java)))
        self.enterContext(patch.object(preparation, "runtime_problem", side_effect=self._runtime_problem))
        self.enterContext(patch.object(game.loader_catalog, "require_supported"))
        self.enterContext(patch.object(game, "_prepare_files", side_effect=self._prepare))
        self.enterContext(patch.object(self.provider._base, "install", side_effect=self._vendor))
        self.enterContext(patch.object(mc.install, "install_assets", side_effect=self._assets))
        self.enterContext(patch.object(preparation, "_receive", side_effect=self._receive))
        self.enterContext(patch.object(preparation, "_receive_requests", side_effect=self._receive))
        self.processor = self.enterContext(patch.object(lifecycle, "run", side_effect=self._processor))
        for target in ("launcher.preparation.urlopen", "launcher.game._get_json", "launcher.loader_catalog._fetch_provider"):
            self.enterContext(patch(target, side_effect=AssertionError("unexpected network")))
        # Running workers must end before provider patches and temporary paths
        # disappear, even when an assertion in the main test thread fails.
        self.addCleanup(self._stop_workers)

    @staticmethod
    def _library(name, content):
        return {"name": "fixture:" + name + ":1", "downloads": {"artifact": {
            "path": f"fixture/{name}/1/{name}-1.jar", "size": len(content),
            "sha1": hashlib.sha1(content).hexdigest(), "url": "https://example.invalid/" + name,
        }}}

    @staticmethod
    def _put(path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    def _runtime_problem(self, _cache, _component, _executable):
        return None if self.java.is_file() and self.java.read_bytes() == b"managed Java" else "Java fixture"

    def _receive(self, url, output, *_args, **_kwargs):
        self.transfers.append(url)
        output.write(self.payloads[url])

    def _prepare(self, version, cache, callbacks, _status):
        self.assertEqual(Path(cache), self.cache)
        if version == self.installed:
            self.assertTrue(self.assets_finished.is_set(), "installed profile was prepared ahead of assets")
            self.prepared_profiles.append(version)
            return
        self.assertEqual(version, self.version)
        game._atomic_json(game._manifest_path(self.cache, self.version), self.metadata)
        self._put(game._manifest_path(self.cache, self.version).with_suffix(".jar"), b"game")
        self._put(self.cache / "libraries" / self.base_library["downloads"]["artifact"]["path"],
                  b"verified base library")
        self._put(self.java, b"managed Java")
        # This is the actual launcher-lib seam intercepted by the coordinator.
        mc.install.install_assets(self.metadata, str(self.cache), callbacks)

    def _assets(self, data, path, callback, max_workers=None):
        self.assertEqual(Path(path), self.cache)
        self.asset_threads.append(threading.get_ident())
        self.asset_scopes.append(lifecycle.current_scope())
        callback["setStatus"]("Download Assets")
        callback["setMax"](1)
        # Use the production downloader and its hash checks/cache reuse. Only
        # the byte transport is replaced by a deterministic tiny fixture.
        mc.install.download_file(data["assetIndex"]["url"], self.index_path, callback,
                                 sha1=data["assetIndex"]["sha1"], minecraft_directory=path)
        mc.install.download_file(self.asset_urls[0], self.asset_paths[0], callback,
                                 sha1=self.asset_hashes[0], minecraft_directory=path)
        callback["setProgress"](1)
        self.assets_entered.set()
        deadline = time.monotonic() + 5
        while not self.release.wait(0.02):
            lifecycle.check()
            if time.monotonic() >= deadline:
                raise AssertionError("test did not release assets")
        lifecycle.check()
        if self.asset_error is not None:
            raise self.asset_error
        mc.install.download_file(self.asset_urls[1], self.asset_paths[1], callback,
                                 sha1=self.asset_hashes[1], minecraft_directory=path)
        callback["setProgress"](2)
        self.assets_finished.set()

    def _vendor(self, version, cache, **kwargs):
        self.assertEqual((version, Path(cache), kwargs["loader_version"]),
                         (self.version, self.cache, self.pin))
        kwargs["callback"]["setStatus"]("Running installer")
        if self.verified_offline:
            # Adapter input authentication and its exact hook placement have
            # separate corruption tests in test_neoforge_install.py.
            asset_overlap.start_verified(self.cache, self.version, self.pin)
        preparation._Processors(cache=self.cache).run([str(self.java), "fixture-installer"], check=True)
        game._atomic_json(game._manifest_path(self.cache, self.installed), {
            "id": self.installed, "inheritsFrom": self.version, "jar": self.version,
            "mainClass": "fixture.Loader", "libraries": [self.loader_library],
        })
        self._put(self.cache / "libraries" / self.loader_library["downloads"]["artifact"]["path"],
                  b"verified loader library")
        self.vendor_finished.set()

    def _processor(self, command, **_kwargs):
        if not self.verified_offline:
            self.assertTrue(self.assets_finished.is_set(), "unknown Java processor started before asset flush")
        return subprocess.CompletedProcess(command, 0, b"", b"")

    def _spawn_install(self, *, official=False):
        future = Future()
        parent = self.parent

        def run():
            try:
                with lifecycle.bind(parent):
                    if official:
                        with game._install_lock(self.cache), preparation.job(lambda _: None, cache=self.cache) as status:
                            result = game._install(self.version, "neoforge", self.cache, self.instance, status, official=True)
                    else:
                        result = game.install(self.version, "neoforge", self.cache, self.instance)
                future.set_result(result)
            except BaseException as error:
                future.set_exception(error)

        thread = threading.Thread(target=run, name="test-game-assets", daemon=True)
        self.threads.append((thread, parent))
        thread.start()
        return future, thread

    def _stop_workers(self):
        for _thread, scope in self.threads:
            scope.cancel()
        self.release.set()
        for thread, _scope in self.threads:
            thread.join(5)

    def _pending_without_success(self):
        self.assertEqual(self.prepared_profiles, [])
        self.assertFalse(game._loader_receipt_path(self.cache, self.installed).exists())
        self.assertEqual(game._record(self.instance), self.imported_pin)

    def _ready(self):
        self.assertEqual(self.prepared_profiles, [self.installed])
        self.assertTrue(game._completed_loader(self.cache, self.version, "neoforge", self.pin, self.installed))
        self.assertEqual(game._record(self.instance)["id"], self.installed)
        self.assertIsNone(game._missing_install_file(self.cache, self.version, self.installed))

    def _retry(self):
        self.asset_error = None
        for event in (self.release, self.assets_entered, self.assets_finished, self.vendor_finished):
            event.clear()
        future, thread = self._spawn_install()
        self.assertTrue(self.assets_entered.wait(3))
        self.assertTrue(self.vendor_finished.wait(3))
        self._pending_without_success()
        self.release.set()
        self.assertEqual(future.result(timeout=5), self.installed)
        thread.join(1)
        self._ready()
        # A successful first file and its verified index survive failure/cancel.
        self.assertEqual(self.transfers.count(self.index_url), 1)
        self.assertEqual(self.transfers.count(self.asset_urls[0]), 1)
        self.assertEqual(self.transfers.count(self.asset_urls[1]), 1)

    def test_vendor_finishes_while_assets_run_but_profile_receipt_and_stamp_wait(self):
        future, thread = self._spawn_install()
        self.assertTrue(self.assets_entered.wait(3))
        self.assertTrue(self.vendor_finished.wait(3))
        self.assertTrue(game._manifest_path(self.cache, self.installed).is_file())
        self.assertFalse(future.done())
        self._pending_without_success()
        self.release.set()
        self.assertEqual(future.result(timeout=5), self.installed)
        thread.join(1)
        self._ready()
        self.assertIsNot(self.asset_scopes[0], self.parent)
        self.assertFalse(self.parent.event.is_set())
        self.assertEqual(self.parent._callbacks, set())

    def test_asset_failure_after_vendor_completion_cannot_commit_and_retry_reuses_files(self):
        error = self.asset_error = preparation.DownloadError("fixture asset failed")
        future, thread = self._spawn_install()
        self.assertTrue(self.assets_entered.wait(3))
        self.assertTrue(self.vendor_finished.wait(3))
        self.release.set()
        with self.assertRaises(preparation.DownloadError) as caught:
            future.result(timeout=5)
        thread.join(1)
        self.assertIs(caught.exception, error)
        self._pending_without_success()
        self.assertEqual(self.asset_paths[0].read_bytes(), self.asset_bytes[0])
        self.assertFalse(self.parent.event.is_set(), "failed child poisoned the window scope")
        self.assertEqual(self.parent._callbacks, set())
        self._retry()

    def test_cancellation_after_vendor_completion_cannot_commit_and_new_attempt_can_retry(self):
        future, thread = self._spawn_install()
        self.assertTrue(self.assets_entered.wait(3))
        self.assertTrue(self.vendor_finished.wait(3))
        self.parent.cancel()
        with self.assertRaises(lifecycle.OperationCancelled):
            future.result(timeout=5)
        thread.join(1)
        self._pending_without_success()
        self.assertEqual(self.parent._callbacks, set())
        self.parent = lifecycle.CancellationScope()
        self._retry()

    def test_processor_fallback_flushes_assets_before_starting_java(self):
        self.verified_offline = False
        future, thread = self._spawn_install()
        self.assertTrue(self.assets_entered.wait(3))
        self.processor.assert_not_called()
        self.assertFalse(self.vendor_finished.is_set())
        self._pending_without_success()
        self.release.set()
        self.assertEqual(future.result(timeout=5), self.installed)
        thread.join(1)
        self._ready()
        self.assertEqual(self.asset_threads, [thread.ident])

    def test_official_preparation_keeps_assets_serial_and_parent_scope_unchanged(self):
        with patch.object(asset_overlap, "defer_for_installer", side_effect=AssertionError("official path deferred assets")):
            future, thread = self._spawn_install(official=True)
            self.assertTrue(self.assets_entered.wait(3))
            self.processor.assert_not_called()
            self.assertFalse(self.vendor_finished.is_set())
            self._pending_without_success()
            self.release.set()
            self.assertEqual(future.result(timeout=5), self.installed)
            thread.join(1)
        self.assertEqual(self.asset_threads, [thread.ident])
        self.assertEqual(self.asset_scopes, [self.parent])
        self.assertEqual(game._record(self.instance)["id"], self.installed)
        self.assertFalse(game._loader_receipt_path(self.cache, self.installed).exists())


if __name__ == "__main__":
    unittest.main()
