import json
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from launcher import build_errors, diagnostics
from launcher.store import Store


class ConcurrentMetricsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.root)
        self.pid = self.store.create("Несколько окон", "1.20.1", "fabric")
        self.metrics = diagnostics.SessionMetrics(self.store)
        self.addCleanup(self.metrics.close)
        self.clock = 0
        self.enterContext(patch.object(diagnostics, "time", SimpleNamespace(
            monotonic=lambda: self.clock,
            time=lambda: 1000 + self.clock,
        )))
        self.enterContext(patch.object(diagnostics, "resident_bytes", side_effect=lambda pid: pid * 1024))

    def start(self, profile, key, process_id):
        self.metrics.start(profile, SimpleNamespace(pid=process_id), run_id=key)
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            state = self.metrics.state(profile)
            if state["current"]["residentBytes"] == process_id * 1024:
                return state
            time.sleep(.005)
        self.fail("The new process did not publish its own memory sample")

    def test_overlapping_runs_have_independent_timing_memory_and_history(self):
        self.clock = 10
        self.metrics.prepare(self.pid, run_id="first")
        self.clock = 11
        self.metrics.prepare(self.pid, run_id="second")
        self.clock = 14
        self.start(self.pid, "first", 101)
        self.clock = 18
        state = self.start(self.pid, "second", 202)
        self.assertEqual(state["activeCount"], 2)
        self.assertEqual(state["current"]["preparationSeconds"], 7)
        self.assertEqual(state["current"]["peakBytes"], 202 * 1024)

        self.clock = 22
        self.metrics.finish(self.pid, 0, run_id="first")
        state = self.metrics.state(self.pid)
        self.assertEqual(state["activeCount"], 1)
        self.assertEqual(state["current"]["residentBytes"], 202 * 1024)
        self.assertEqual(state["current"]["seconds"], 4)
        self.assertEqual(state["recent"], [{
            "started": 1014.0, "duration": 8.0, "preparation": 4.0,
            "peak_rss": 101 * 1024, "exit_code": 0,
        }])

        self.clock = 25
        self.metrics.finish(self.pid, 1, run_id="second")
        # A repeated completion callback must not record another session.
        self.metrics.finish(self.pid, 1, run_id="second")
        state = self.metrics.state(self.pid)
        self.assertEqual(state["activeCount"], 0)
        self.assertIsNone(state["current"])
        self.assertEqual([row["exit_code"] for row in state["recent"]], [1, 0])
        self.assertEqual(state["recent"][0]["duration"], 7.0)
        self.assertEqual(state["recent"][0]["preparation"], 7.0)
        self.assertEqual(state["recent"][0]["peak_rss"], 202 * 1024)
        with self.store.connection() as db:
            self.assertEqual({row[0] for row in db.execute("SELECT profile FROM game_sessions")}, {self.pid})

    def test_finishing_newest_run_keeps_older_current_and_other_build_separate(self):
        other = self.store.create("Другая сборка", "1.20.1", "vanilla")
        self.clock = 2
        self.start(self.pid, "first", 101)
        self.clock = 3
        self.start(self.pid, "second", 202)
        self.clock = 4
        self.start(other, "other", 303)
        self.clock = 7
        self.metrics.finish(self.pid, 1, run_id="second")
        current = self.metrics.state(self.pid)
        self.assertEqual(current["activeCount"], 1)
        self.assertEqual(current["current"]["residentBytes"], 101 * 1024)
        self.assertEqual(current["current"]["seconds"], 5)
        separate = self.metrics.state(other)
        self.assertEqual(separate["activeCount"], 1)
        self.assertEqual(separate["current"]["residentBytes"], 303 * 1024)
        self.assertEqual(separate["recent"], [])

    def test_cancelled_preparation_does_not_consume_another_run_or_legacy_run(self):
        self.clock = 1
        self.metrics.prepare(self.pid)
        self.clock = 3
        self.metrics.prepare(self.pid, run_id="cancelled")
        self.clock = 4
        self.metrics.prepare(self.pid, run_id="next")
        self.metrics.finish(self.pid, 1, run_id="cancelled")
        self.clock = 5
        legacy = self.start(self.pid, None, 101)
        self.assertEqual(legacy["current"]["preparationSeconds"], 4)
        self.clock = 9
        current = self.start(self.pid, "next", 202)
        self.assertEqual(current["activeCount"], 2)
        self.assertEqual(current["current"]["preparationSeconds"], 5)
        self.metrics.finish(self.pid, 0)
        self.assertEqual(self.metrics.state(self.pid)["activeCount"], 1)
        self.assertEqual(len(self.metrics.state(self.pid)["recent"]), 1)


class ConcurrentCrashLogsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.root)
        self.pid = self.store.create("Два окна", "1.20.1", "fabric")
        self.primary = self.store.folder(self.pid)
        self.secondary = self.root / "game-runs" / self.pid / "slot-1"
        (self.primary / "logs").mkdir()
        (self.primary / "logs/latest.log").write_text("OutOfMemoryError: primary window", encoding="utf-8")
        (self.secondary / "logs").mkdir(parents=True)
        (self.secondary / "mods").mkdir()
        (self.secondary / "logs/latest.log").write_text(
            "GLFW error 65542: secondary window accessToken=private-value", encoding="utf-8"
        )

    def test_record_exit_keeps_only_the_failed_windows_logs(self):
        build_errors.record_exit(self.store, self.pid, 1, time.time() - 2, folder=self.secondary, slot=1)
        result = build_errors.history(Store(self.root), self.pid)
        self.assertEqual(len(result["groups"]), 1)
        group = result["groups"][0]
        self.assertIn("графический", group["title"])
        self.assertIn("окно 2", group["events"][0]["stage"])
        self.assertIn("secondary window", group["events"][0]["evidence"])
        self.assertNotIn("primary window", str(result))
        self.assertNotIn("private-value", str(result))

        # The canonical instance keeps the old API and its independent evidence.
        build_errors.record_exit(self.store, self.pid, 2, time.time() - 2)
        groups = build_errors.history(self.store, self.pid)["groups"]
        self.assertEqual(len(groups), 2)
        self.assertIn("памяти", groups[0]["title"])
        self.assertEqual(groups[0]["events"][0]["stage"], "Завершение Minecraft · код 2")

    def test_secondary_report_and_mod_metadata_come_from_same_instance(self):
        (self.primary / "logs/latest.log").write_text("UnsupportedClassVersionError: primary window", encoding="utf-8")
        (self.secondary / "logs/latest.log").write_text("secondary startup", encoding="utf-8")
        reports = self.secondary / "crash-reports"
        reports.mkdir()
        (reports / "crash-2026-11-29_12.34.56-client.txt").write_text("OutOfMemoryError: secondary report", encoding="utf-8")
        with zipfile.ZipFile(self.secondary / "mods/secondary.jar", "w") as jar:
            jar.writestr("fabric.mod.json", json.dumps({"id": "example", "version": "1.0", "depends": {"missinglib": "*"}}))

        result = diagnostics.analyze(self.store, self.pid, 1, instance_dir=self.secondary)
        self.assertEqual(result["profile"]["id"], self.pid)
        self.assertIn("memory", {finding["id"] for finding in result["findings"]})
        self.assertIn("missing-missinglib", {finding["id"] for finding in result["findings"]})
        self.assertNotIn("java", {finding["id"] for finding in result["findings"]})
        self.assertNotIn("primary window", str(result))

        build_errors.record_exit(self.store, self.pid, 1, time.time() - 2, folder=self.secondary, slot=1)
        entry = build_errors.history(self.store, self.pid)["groups"][0]["events"][0]
        self.assertIn("secondary report", entry["evidence"])
        self.assertIn("crash-reports/", entry["evidence"])

        primary = diagnostics.analyze(self.store, self.pid, 1)
        self.assertEqual({finding["id"] for finding in primary["findings"]}, {"java"})
        self.assertNotIn("secondary", str(primary))

    def test_secondary_log_symlink_cannot_read_another_windows_log(self):
        log = self.secondary / "logs/latest.log"
        log.unlink()
        try:
            log.symlink_to(self.primary / "logs/latest.log")
        except (OSError, NotImplementedError):
            self.skipTest("Symlinks are unavailable for this user")
        result = diagnostics.analyze(self.store, self.pid, 1, instance_dir=self.secondary)
        self.assertTrue(result["empty"])
        self.assertEqual(result["findings"], [])
        build_errors.record_exit(self.store, self.pid, 1, time.time() - 2, folder=self.secondary, slot=1)
        entry = build_errors.history(self.store, self.pid)["groups"][0]["events"][0]
        self.assertNotIn("primary window", entry["evidence"])
        self.assertEqual(entry["evidence"], "Код завершения процесса: 1")


if __name__ == "__main__":
    unittest.main()
