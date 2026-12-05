"""Duplicate launcher-lib artifacts must not race validation with publication."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from contextlib import contextmanager
import errno
import hashlib
import io
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import zipfile

from launcher import lifecycle, preparation


def jar(value):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("library.txt", value)
    return output.getvalue()


class DownloadConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.target = self.root / "lwjgl-opengl-3.3.3.jar"
        self.payload = jar("verified library")
        self.digest = hashlib.sha1(self.payload).hexdigest()
        self.url = "https://files.example.test/library.jar"
        self.downloader = preparation.Download(preparation.Progress(lambda _: None))
        self.addCleanup(self.downloader.close)

    def test_duplicate_base_and_classifier_request_reuses_verified_bytes_while_other_paths_stay_parallel(self):
        entered, release = threading.Event(), threading.Event()
        calls, count_lock = Counter(), threading.Lock()

        def receive(url, output, *_args, **_kwargs):
            with count_lock:
                calls[url] += 1
            if url == self.url:
                entered.set()
                if not release.wait(5):
                    raise AssertionError("Test did not release the first transfer")
            output.write(self.payload)

        with patch.object(preparation, "_receive", side_effect=receive), ThreadPoolExecutor(max_workers=3) as pool:
            try:
                # The wrapper resolves the manifest's expected digest before
                # launcher-lib's unsigned base request and classifier request.
                self.downloader.expected_hashes(self.url, self.target, sha1=self.digest)
                first = pool.submit(self.downloader, self.url, self.target, minecraft_directory=self.root)
                self.assertTrue(entered.wait(3))
                duplicate = pool.submit(self.downloader, self.url, self.target, sha1=self.digest,
                                        minecraft_directory=self.root)
                other = self.root / "another-library.jar"
                independent = pool.submit(self.downloader, self.url + "?other", other, sha1=self.digest,
                                          minecraft_directory=self.root)
                self.assertTrue(independent.result(timeout=3), "A duplicate blocked unrelated download slots")
                self.assertFalse(first.done())
                self.assertEqual(other.read_bytes(), self.payload)
                release.set()
                self.assertTrue(first.result(timeout=3))
                self.assertFalse(duplicate.result(timeout=3), "Duplicate target was downloaded again instead of verified")
            finally:
                release.set()
        self.assertEqual(calls, {self.url: 1, self.url + "?other": 1})
        self.assertEqual(self.target.read_bytes(), self.payload)
        self.assertEqual(self.downloader._target_locks, {})

    def test_reader_finishes_before_same_target_is_replaced_on_windows(self):
        original = jar("old verified version")
        self.target.write_bytes(original)
        original_digest = hashlib.sha1(original).hexdigest()
        reading, release, writer_ready = threading.Event(), threading.Event(), threading.Event()
        identities = {}
        open_file, resolve_path, replace = Path.open, Path.resolve, preparation.os.replace

        @contextmanager
        def hold_reader(path, *args, **kwargs):
            with open_file(path, *args, **kwargs) as stream:
                reading.set()
                if not release.wait(5):
                    raise AssertionError("Test did not release the open verification handle")
                try:
                    yield stream
                finally:
                    reading.clear()

        def opened(path, *args, **kwargs):
            if path == self.target and args == ("rb",) and threading.get_ident() == identities.get("reader"):
                return hold_reader(path, *args, **kwargs)
            return open_file(path, *args, **kwargs)

        def resolved(path, *args, **kwargs):
            result = resolve_path(path, *args, **kwargs)
            if path == self.target and threading.get_ident() == identities.get("writer"):
                writer_ready.set()
            return result

        def publish(source, target):
            # Deterministically reproduce Windows sharing restrictions on
            # every CI platform, with an actual open target and atomic rename.
            if Path(target) == self.target and reading.is_set():
                raise PermissionError(errno.EACCES, "Target is still open for verification", str(target))
            return replace(source, target)

        def read():
            identities["reader"] = threading.get_ident()
            return self.downloader(self.url, self.target, sha1=original_digest, minecraft_directory=self.root)

        def write():
            identities["writer"] = threading.get_ident()
            return self.downloader(self.url, self.target, sha1=self.digest, overwrite=True, minecraft_directory=self.root)

        with (patch.object(Path, "open", opened), patch.object(Path, "resolve", resolved),
              patch.object(preparation.os, "replace", side_effect=publish),
              patch.object(preparation, "_receive", side_effect=lambda _url, output, *_args, **_kwargs: output.write(self.payload)),
              ThreadPoolExecutor(max_workers=2) as pool):
            try:
                reader = pool.submit(read)
                self.assertTrue(reading.wait(3))
                writer = pool.submit(write)
                self.assertTrue(writer_ready.wait(3))
                with self.assertRaises(FutureTimeout):
                    writer.result(timeout=0.15)
                release.set()
                self.assertFalse(reader.result(timeout=3))
                self.assertTrue(writer.result(timeout=3))
            finally:
                release.set()
        self.assertEqual(self.target.read_bytes(), self.payload)
        self.assertEqual(self.downloader._target_locks, {})

    def test_cancelled_duplicate_stops_waiting_without_interrupting_the_owner(self):
        entered, release, waiting = threading.Event(), threading.Event(), threading.Event()
        scope = lifecycle.CancellationScope()
        resolve_path = Path.resolve
        identities = {}

        def receive(_url, output, *_args, **_kwargs):
            entered.set()
            if not release.wait(5):
                raise AssertionError("Test did not release the owner transfer")
            output.write(self.payload)

        def resolved(path, *args, **kwargs):
            result = resolve_path(path, *args, **kwargs)
            if path == self.target and threading.get_ident() == identities.get("waiter"):
                waiting.set()
            return result

        def duplicate():
            with lifecycle.bind(scope):
                identities["waiter"] = threading.get_ident()
                return self.downloader(self.url, self.target, sha1=self.digest)

        with (patch.object(preparation, "_receive", side_effect=receive) as transfer,
              patch.object(Path, "resolve", resolved), ThreadPoolExecutor(max_workers=2) as pool):
            try:
                owner = pool.submit(self.downloader, self.url, self.target, sha1=self.digest)
                self.assertTrue(entered.wait(3))
                waiter = pool.submit(duplicate)
                self.assertTrue(waiting.wait(3))
                scope.cancel()
                with self.assertRaises(lifecycle.OperationCancelled):
                    waiter.result(timeout=1)
                self.assertFalse(owner.done())
                release.set()
                self.assertTrue(owner.result(timeout=3))
                self.assertEqual(transfer.call_count, 1)
            finally:
                scope.cancel()
                release.set()
        self.assertEqual(self.downloader._target_locks, {})

    def test_persistent_permission_failure_is_reported_without_network_or_overwriting(self):
        self.target.write_bytes(b"preserve existing data")
        denied = PermissionError(errno.EACCES, "Permission denied", str(self.target))
        open_file = Path.open

        def opened(path, *args, **kwargs):
            if path == self.target and args == ("rb",):
                raise denied
            return open_file(path, *args, **kwargs)

        with (patch.object(Path, "open", opened), patch.object(preparation, "_receive") as transfer,
              self.assertRaisesRegex(preparation.DownloadError, "Нет доступа к файлам") as caught):
            self.downloader(self.url, self.target, sha1=self.digest)
        self.assertIs(caught.exception.__cause__, denied)
        transfer.assert_not_called()
        self.assertEqual(self.target.read_bytes(), b"preserve existing data")
        self.assertEqual(self.downloader._target_locks, {})
        # The failed reader released its gate; a later authorized repair still
        # validates the new bytes and can publish the expected library.
        with patch.object(preparation, "_receive", side_effect=lambda _url, output, *_args, **_kwargs: output.write(self.payload)):
            self.assertTrue(self.downloader(self.url, self.target, sha1=self.digest))
        self.assertEqual(self.target.read_bytes(), self.payload)


if __name__ == "__main__":
    unittest.main()
