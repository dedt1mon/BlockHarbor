"""Audited assets/NeoForge overlap keeps completion and cancellation atomic."""

from concurrent.futures import Future
import hashlib
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from minecraft_launcher_lib import install

from launcher import asset_overlap, lifecycle, preparation


class AssetOverlapTests(unittest.TestCase):
    version, pin = "1.21.1", "21.1.267"

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cache = self.root / "cache"
        self.cache.mkdir()
        self.data = {"id": self.version, "assets": "17", "assetIndex": {
            "url": "https://example.invalid/index.json", "sha1": "a" * 40,
        }}
        self.parent = lifecycle.CancellationScope()

    def deferred(self, **kwargs):
        return asset_overlap.defer_for_installer(
            kwargs.get("cache", self.cache), kwargs.get("version", self.version),
            kwargs.get("loader", "neoforge"), kwargs.get("pin", self.pin))

    def capture(self, callback=None, **kwargs):
        return install.install_assets(self.data, str(self.cache), callback or {}, **kwargs)

    def start(self):
        asset_overlap.start_verified(self.cache, self.version, self.pin)

    @staticmethod
    def spawn(function):
        future = Future()

        def run():
            try:
                future.set_result(function())
            except BaseException as error:
                future.set_exception(error)

        thread = threading.Thread(target=run, name="test-asset-overlap", daemon=True)
        thread.start()
        return future, thread

    def test_java_can_run_during_assets_but_success_waits_and_preserves_trace_wrapper(self):
        entered, java, release = threading.Event(), threading.Event(), threading.Event()
        scopes = []
        ready = self.root / "ready"

        def original(*_args, **_kwargs):
            scopes.append(lifecycle.current_scope())
            entered.set()
            if not release.wait(5):
                raise AssertionError("test did not release assets")
            self.assertIsNot(install.install_assets, wrapped, "unpatched before worker returned")

        wrapped = Mock(side_effect=original)

        def prepare():
            with lifecycle.bind(self.parent):
                with self.deferred():
                    self.capture()
                    self.assertFalse(entered.is_set(), "assets delayed critical client/Java inputs")
                    self.start()
                    self.assertTrue(entered.wait(3))
                    self.start()  # A second verified hook must share one task.
                    asset_overlap.before_processor(self.cache)
                    self.assertIs(lifecycle.current_scope(), scopes[0])
                    java.set()
                self.assertIs(lifecycle.current_scope(), self.parent)
                ready.write_text("all inputs verified")

        with patch.object(install, "install_assets", wrapped):
            future, thread = self.spawn(prepare)
            try:
                self.assertTrue(java.wait(3), "Java waited for unrelated assets")
                self.assertFalse(future.done())
                self.assertFalse(ready.exists(), "success was committed before assets")
                release.set()
                future.result(timeout=3)
                self.assertIs(install.install_assets, wrapped)
            finally:
                release.set()
                thread.join(5)
        self.assertFalse(thread.is_alive())
        wrapped.assert_called_once()
        self.assertTrue(ready.exists())
        self.assertFalse(self.parent.event.is_set())
        self.assertEqual(self.parent._callbacks, set())

    def test_unknown_pin_version_and_loader_do_not_patch_or_replace_parent_scope(self):
        for options in ({"pin": "21.1.268"}, {"version": "1.21.2"}, {"loader": "forge"}):
            with self.subTest(options), patch.object(install, "install_assets") as original:
                with lifecycle.bind(self.parent), self.deferred(**options):
                    self.assertIs(install.install_assets, original)
                    self.assertIs(lifecycle.current_scope(), self.parent)
                    self.capture()
                    self.start()
                    asset_overlap.before_processor(self.cache)
                    original.assert_called_once()

    def test_fallback_flushes_synchronously_before_unverified_processor(self):
        order, threads = [], []

        def original(*_args, **_kwargs):
            threads.append(threading.get_ident())
            order.append("assets")

        with (patch.object(install, "install_assets", original),
              patch.object(lifecycle, "Executor", side_effect=AssertionError("fallback started a worker")),
              lifecycle.bind(self.parent), self.deferred()):
            self.capture()
            # A hook for another cache or pin cannot authorize this job.
            asset_overlap.start_verified(self.root / "different", self.version, self.pin)
            asset_overlap.start_verified(self.cache, self.version, "21.1.268")
            asset_overlap.before_processor(self.root / "different")
            self.assertEqual(order, [])
            asset_overlap.before_processor(self.cache)
            order.append("java")
            self.start()
            asset_overlap.before_processor(self.cache)
        self.assertEqual(order, ["assets", "java"])
        self.assertEqual(threads, [threading.get_ident()])

    def test_manifest_and_callback_mapping_are_snapshotted_before_background_work(self):
        observed, first, changed = [], Mock(), Mock()
        callback = {"setStatus": first}

        def original(data, path, callbacks, max_workers=None):
            observed.append((data["assetIndex"]["sha1"], path, max_workers))
            callbacks["setStatus"]("Download Assets")

        with patch.object(install, "install_assets", original), self.deferred():
            self.capture(callback, max_workers=4)
            self.data["assetIndex"]["sha1"] = "b" * 40
            callback["setStatus"] = changed
            self.start()
        self.assertEqual(observed, [("a" * 40, str(self.cache), 4)])
        first.assert_called_once_with("Download Assets")
        changed.assert_not_called()

    def test_repeated_identical_descriptor_does_not_schedule_assets_twice(self):
        with patch.object(install, "install_assets") as original, self.deferred():
            self.capture()
            self.capture()
            self.start()
            self.start()
        original.assert_called_once()

    def test_unexpected_descriptor_keeps_synchronous_semantics(self):
        observed = []

        def original(data, *_args, **_kwargs):
            observed.append(data["assetIndex"]["sha1"])

        with patch.object(install, "install_assets", original), self.deferred():
            self.capture()
            self.data["assetIndex"]["sha1"] = "b" * 40
            self.capture()
            self.assertEqual(observed, ["a" * 40, "b" * 40])
            self.start()

    def test_assets_error_cancels_owned_processor_and_reports_original_without_poisoning_parent(self):
        java, java_stopped = threading.Event(), threading.Event()
        asset_error = preparation.DownloadError("asset hash mismatch")
        ready = self.root / "ready"

        def original(*_args, **_kwargs):
            if not java.wait(3):
                raise AssertionError("processor did not start")
            raise asset_error

        with patch.object(install, "install_assets", original), lifecycle.bind(self.parent):
            with self.assertRaises(preparation.DownloadError) as caught:
                with self.deferred():
                    scope = lifecycle.current_scope()
                    self.assertIsNot(scope, self.parent)
                    self.capture()
                    self.start()
                    asset_overlap.before_processor(self.cache)
                    remove = scope.on_cancel(java_stopped.set)
                    try:
                        java.set()
                        self.assertTrue(scope.event.wait(3))
                        lifecycle.check()  # Same cancellation seen by lifecycle.run.
                    finally:
                        remove()
                ready.write_text("complete")
            self.assertIs(caught.exception, asset_error)
            self.assertIs(install.install_assets, original)
            self.assertIs(lifecycle.current_scope(), self.parent)
            lifecycle.check()
        self.assertTrue(java_stopped.is_set())
        self.assertFalse(ready.exists())
        self.assertFalse(self.parent.event.is_set())
        self.assertEqual(self.parent._callbacks, set())

    def test_java_failure_cancels_and_joins_assets_before_restoring_alias(self):
        entered, stopped = threading.Event(), threading.Event()
        java_error = RuntimeError("Java failed")

        def original(*_args, **_kwargs):
            entered.set()
            try:
                scope = lifecycle.current_scope()
                if not scope.event.wait(3):
                    raise AssertionError("Java failure did not stop assets")
                self.assertIsNot(install.install_assets, original)
                lifecycle.check()
            finally:
                stopped.set()

        with patch.object(install, "install_assets", original), lifecycle.bind(self.parent):
            with self.assertRaises(RuntimeError) as caught:
                with self.deferred():
                    self.capture()
                    self.start()
                    self.assertTrue(entered.wait(3))
                    asset_overlap.before_processor(self.cache)
                    raise java_error
            self.assertIs(caught.exception, java_error)
            self.assertTrue(stopped.is_set())
            self.assertIs(install.install_assets, original)
            lifecycle.check()
        self.assertFalse(self.parent.event.is_set())
        self.assertEqual(self.parent._callbacks, set())

    def test_asset_failure_terminates_only_the_owned_installer_process(self):
        spawned = threading.Event()
        processes = []
        asset_error = preparation.DownloadError("verified asset failed")
        popen = lifecycle.subprocess.Popen

        def owned_process(*args, **kwargs):
            process = popen(*args, **kwargs)
            processes.append(process)
            spawned.set()
            return process

        def original(*_args, **_kwargs):
            if not spawned.wait(3):
                raise AssertionError("installer process did not start")
            raise asset_error

        try:
            with (patch.object(install, "install_assets", original),
                  patch.object(lifecycle.subprocess, "Popen", side_effect=owned_process),
                  lifecycle.bind(self.parent)):
                with self.assertRaises(preparation.DownloadError) as caught:
                    with self.deferred():
                        self.capture()
                        self.start()
                        asset_overlap.before_processor(self.cache)
                        # Use a disposable Python child through the same owned
                        # process path as Java; never enumerate other processes.
                        lifecycle.run([sys.executable, "-c", "import time; time.sleep(30)"],
                                      capture_output=True, check=True, timeout=5)
                self.assertIs(caught.exception, asset_error)
                lifecycle.check()
            self.assertEqual(len(processes), 1)
            self.assertIsNotNone(processes[0].poll(), "failed assets left the installer alive")
            self.assertFalse(self.parent.event.is_set())
        finally:
            for process in processes:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=3)

    def test_parent_cancel_joins_worker_cleanup_before_unpatching(self):
        entered, java, cancelled, cleanup = (threading.Event() for _ in range(4))

        def original(*_args, **_kwargs):
            entered.set()
            if not lifecycle.current_scope().event.wait(4):
                raise AssertionError("window cancellation did not reach assets")
            cancelled.set()
            if not cleanup.wait(4):
                raise AssertionError("test did not finish worker cleanup")
            lifecycle.check()

        def prepare():
            with lifecycle.bind(self.parent), self.deferred():
                self.capture()
                self.start()
                self.assertTrue(entered.wait(3))
                asset_overlap.before_processor(self.cache)
                java.set()
                lifecycle.wait(5)

        with patch.object(install, "install_assets", original):
            future, thread = self.spawn(prepare)
            try:
                self.assertTrue(java.wait(3))
                self.parent.cancel()
                self.assertTrue(cancelled.wait(3))
                self.assertFalse(future.done(), "context returned with a live asset worker")
                self.assertIsNot(install.install_assets, original)
                cleanup.set()
                with self.assertRaises(lifecycle.OperationCancelled):
                    future.result(timeout=3)
                self.assertIs(install.install_assets, original)
            finally:
                self.parent.cancel()
                cleanup.set()
                thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.parent._callbacks, set())

    def test_cancellation_before_worker_start_does_not_wait_on_cancelled_future(self):
        joined = []

        class QueuedExecutor:
            def __init__(self, **_kwargs):
                pass

            def submit(self, *_args):
                future = Future()
                future.cancel()
                lifecycle.current_scope().cancel()
                return future

            def shutdown(self, wait=True, **_kwargs):
                joined.append(wait)

        with (patch.object(install, "install_assets") as original,
              patch.object(lifecycle, "Executor", QueuedExecutor), lifecycle.bind(self.parent)):
            with self.assertRaises(lifecycle.OperationCancelled):
                with self.deferred():
                    self.capture()
                    self.start()
                    asset_overlap.before_processor(self.cache)
            self.assertIs(install.install_assets, original)
            lifecycle.check()
        original.assert_not_called()
        self.assertIn(True, joined)
        self.assertFalse(self.parent.event.is_set())

    def test_cancellation_racing_completed_future_check_remains_operation_cancelled(self):
        class RacingFuture(Future):
            def done(self):
                lifecycle.current_scope().cancel()
                self.cancel()
                return True

        class QueuedExecutor:
            def __init__(self, **_kwargs):
                pass

            def submit(self, *_args):
                return RacingFuture()

            def shutdown(self, **_kwargs):
                pass

        with (patch.object(install, "install_assets") as original,
              patch.object(lifecycle, "Executor", QueuedExecutor), lifecycle.bind(self.parent)):
            with self.assertRaises(lifecycle.OperationCancelled):
                with self.deferred():
                    self.capture()
                    self.start()
                    asset_overlap.before_processor(self.cache)
            self.assertIs(install.install_assets, original)
            lifecycle.check()
        original.assert_not_called()
        self.assertFalse(self.parent.event.is_set())

    def test_base_preparation_failure_does_not_start_deferred_assets(self):
        with patch.object(install, "install_assets") as original, lifecycle.bind(self.parent):
            with self.assertRaisesRegex(ValueError, "Java download"):
                with self.deferred():
                    self.capture()
                    raise ValueError("Java download failed")
            self.assertIs(install.install_assets, original)
            lifecycle.check()
        original.assert_not_called()
        self.assertFalse(self.parent.event.is_set())

    def test_retry_reuses_completed_verified_download_and_fresh_child_scope(self):
        payloads = {"one.bin": b"verified resource one", "two.bin": b"verified resource two"}
        transfers, attempt = [], [0]
        downloader = preparation.Download(preparation.Progress(lambda _: None), cache=self.cache)
        self.addCleanup(downloader.close)

        def receive(url, output, *_args, **_kwargs):
            name = url.rsplit("/", 1)[1]
            transfers.append(name)
            output.write(payloads[name])

        def original(*_args, **_kwargs):
            for name, content in payloads.items():
                if name == "two.bin" and attempt[0] == 0:
                    raise preparation.DownloadError("interrupted after first verified asset")
                downloader("https://example.invalid/" + name, self.cache / name,
                           sha1=hashlib.sha1(content).hexdigest(), minecraft_directory=self.cache)

        with (patch.object(install, "install_assets", original),
              patch.object(preparation, "_receive", side_effect=receive), lifecycle.bind(self.parent)):
            with self.assertRaisesRegex(preparation.DownloadError, "first verified"):
                with self.deferred():
                    self.capture()
                    self.start()
            lifecycle.check()
            self.assertEqual((self.cache / "one.bin").read_bytes(), payloads["one.bin"])
            attempt[0] = 1
            with self.deferred():
                self.capture()
                self.start()
            self.assertIs(install.install_assets, original)
        self.assertEqual(transfers, ["one.bin", "two.bin"])
        self.assertEqual((self.cache / "two.bin").read_bytes(), payloads["two.bin"])
        self.assertFalse(self.parent.event.is_set())

    def test_existing_environment_keeps_six_download_slots_during_overlap(self):
        six, release, java = threading.Event(), threading.Event(), threading.Event()
        lock, active, peak = threading.Lock(), [0], [0]
        payload = b"verified asset"
        digest = hashlib.sha1(payload).hexdigest()
        original_limit = preparation._THREADS

        def receive(_url, output, *_args, **_kwargs):
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
                if active[0] == 6:
                    six.set()
            try:
                if not release.wait(5):
                    raise AssertionError("test did not release asset transfers")
                output.write(payload)
            finally:
                with lock:
                    active[0] -= 1

        def original(_data, path, callback, max_workers=None):
            with install.ThreadPoolExecutor(max_workers=24) as executor:
                futures = [executor.submit(
                    install.download_file, "https://example.invalid/" + str(index),
                    Path(path) / str(index), callback, sha1=digest, minecraft_directory=path,
                ) for index in range(8)]
                for future in futures:
                    future.result()

        def prepare():
            with lifecycle.bind(self.parent), preparation.job(lambda _: None, cache=self.cache), self.deferred():
                self.capture()
                self.start()
                asset_overlap.before_processor(self.cache)
                java.set()

        with (patch.object(install, "install_assets", original),
              patch.object(preparation, "_receive", side_effect=receive)):
            future, thread = self.spawn(prepare)
            try:
                self.assertTrue(java.wait(3))
                self.assertTrue(six.wait(3))
                self.assertIs(preparation._THREADS, original_limit)
                acquired = preparation._THREADS.acquire(blocking=False)
                if acquired:
                    preparation._THREADS.release()
                self.assertFalse(acquired, "overlap changed the shared six-download limit")
                release.set()
                future.result(timeout=5)
            finally:
                release.set()
                self.parent.cancel()
                thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(peak[0], 6)
        for index in range(8):
            self.assertEqual((self.cache / str(index)).read_bytes(), payload)


if __name__ == "__main__":
    unittest.main()
