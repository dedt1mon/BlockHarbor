"""Regression tests for delayed default mods, shared downloads and independent retries."""
import hashlib
import io
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import main
from launcher import aliases, builtin_mods, e4steam, lifecycle


class ConcurrentBuildTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.app = main.App(self.root)
        self.addCleanup(self.app.close)
        self.app.initialize_first_run()
        self.starter = self.app.store.get("active")
        self.draft = dict(name="Тест", version="1.20.1", loader="forge")

    def wait(self, condition):
        end = time.monotonic() + 6
        while not condition() and time.monotonic() < end:
            time.sleep(0.01)
        self.assertTrue(condition(), self.app.builds.snapshot())

    def test_starter_and_new_profiles_do_not_block_each_other_or_change_selection(self):
        gate = threading.Event()
        started = set()
        def delayed(root, folder, *args, status):
            started.add(folder.name)
            self.assertTrue(gate.wait(5))
        with patch.object(builtin_mods, "prepare", side_effect=delayed):
            try:
                self.app.start_starter_components_in_background().join(2)
                self.wait(lambda: self.starter in started)
                for n in range(7):
                    self.app.action("create", {**self.draft, "name": str(n)})
                self.wait(lambda: len(started) == 3)
                self.assertEqual(len(self.app.ui_job_snapshot()["builds"]), 8)
                self.assertFalse(self.app.job_snapshot()["busy"])
                self.assertFalse(self.app._can_update())
                self.assertEqual(len(self.app.store.all()), 1)
                self.app.action("create", {**self.draft, "loader": "vanilla"})
                chosen = self.app.store.get("active")
                self.assertNotEqual(chosen, self.starter)
            finally:
                gate.set()
            self.wait(lambda: not self.app.builds.busy())
        self.assertEqual(len(self.app.store.all()), 9)
        self.assertEqual(self.app.store.get("active"), chosen)
        self.assertFalse(self.app.store.get("starterComponentsPending"))

    def test_starter_removed_while_waiting_is_never_recreated(self):
        gate, began = threading.Event(), threading.Event()
        def slow(*args, status):
            began.set()
            gate.wait(4)
            status.commit()
        with patch.object(builtin_mods, "prepare", side_effect=slow):
            self.app.start_starter_components_in_background().join(2)
            try:
                self.assertTrue(began.wait(2))
                self.app.store.move_profile(self.starter)
                self.app.store.purge_profile(self.starter)
            finally:
                gate.set()
            self.wait(lambda: not self.app.builds.busy())
        self.assertFalse((self.app.store.instances / self.starter).exists())
        self.assertFalse(self.app.store.all())

    def test_failure_and_one_click_retry_do_not_leak_partials_or_duplicate_profiles(self):
        with patch.object(builtin_mods, "prepare", side_effect=[OSError("offline"), None]):
            task = self.app.action("create", self.draft)["creation"]
            self.wait(lambda: not self.app.builds.busy())
            self.assertFalse(self.app.builds.snapshot()[0]["ok"])
            self.assertEqual([p.name for p in self.app.store.instances.iterdir()], [self.starter])
            self.app.action("retryBuild", {"id": task})
            with self.assertRaises(ValueError):
                self.app.action("retryBuild", {"id": task})
            self.wait(lambda: not self.app.builds.busy())
        self.assertEqual(len(self.app.store.all()), 2)
        self.assertTrue(self.app.builds.snapshot()[0]["ok"])

    def test_shared_transfer_passes_progress_to_waiters_and_validates_cached_digest(self):
        payload = b"a" * 160
        asset = aliases.ModRelease("Sample", frozenset(), "https://example.invalid/mod.jar",
                                   len(payload), hashlib.sha512(payload).hexdigest())
        class Slow(io.BytesIO):
            def read1(self, size):
                time.sleep(.075)
                return self.read(min(size, 10))
        def run(status):
            pin, result = builtin_mods._prefetch(self.root, self.app.store.folder(self.starter),
                                                "1.20.1", "forge", status)
            self.assertEqual(result[asset.sha512], payload)
            return {"ok": True}
        def queue():
            self.app.builds.submit("Мир", "1.20.1", "forge", run)
        with patch.object(e4steam, "_plan", return_value=[]), \
                patch.object(builtin_mods, "_cosmetic_assets", return_value=[(asset, "wardrobe")]), \
                patch.object(builtin_mods, "_STALL_SECONDS", .6), \
                patch.object(aliases, "urlopen", side_effect=[Slow(payload), io.BytesIO(payload)]) as fetch:
            queue()
            queue()
            self.wait(lambda: not self.app.builds.busy())
            self.assertTrue(all(r["ok"] for r in self.app.builds.snapshot()), self.app.builds.snapshot())
            self.assertEqual(fetch.call_count, 1)
            cached = self.root / "component-cache" / (asset.sha512 + ".jar")
            cached.write_bytes(b"b" * len(payload))
            queue()
            self.wait(lambda: not self.app.builds.busy())
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual(cached.read_bytes(), payload)

    def test_unresponsive_provider_releases_worker_and_never_publishes_late(self):
        gate = threading.Event()
        def stalled(*args):
            gate.wait(4)
            lifecycle.check()
            return "47.4.28"
        with patch.object(e4steam, "_plan", return_value=[]), \
                patch.object(builtin_mods, "_cosmetic_assets", return_value=[]), \
                patch.object(builtin_mods, "_resolve_pin", side_effect=stalled), \
                patch.object(builtin_mods, "_STALL_SECONDS", .2):
            try:
                result = self.app.action("create", self.draft)
                self.wait(lambda: not self.app.builds.busy())
                row = self.app.builds.snapshot()[0]
                self.assertFalse(row["ok"])
                self.assertIn("Повторить", row["message"])
                self.app.action("dismissBuild", {"id": result["creation"]})
                self.assertEqual(self.app.builds.snapshot(), [])
            finally:
                gate.set()
        self.assertEqual(len(self.app.store.all()), 1)
        self.assertEqual([p.name for p in self.app.store.instances.iterdir()], [self.starter])
