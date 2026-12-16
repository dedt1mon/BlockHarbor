"""Game days are persisted evidence, not a counter incremented by UI clicks."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from launcher.play_activity import PlayActivity, flame_for_streak
from launcher.store import Store


class Clock:
    def __init__(self):
        self.value = datetime(2026, 12, 2, 21, 30, tzinfo=timezone(timedelta(hours=3)))
        self.tick = 1.0

    def now(self):
        return self.value

    def monotonic(self):
        return self.tick

    def advance(self, **kwargs):
        step = timedelta(**kwargs)
        self.value += step
        self.tick += step.total_seconds()


class PlayActivityTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.root)
        self.first = self.store.create("Первая", "1.21.1", "vanilla")
        self.second = self.store.create("Вторая", "1.20.1", "forge")
        self.clock = Clock()
        self.activity = self.open()
        self.game = Mock()
        self.game.poll.return_value = None

    def open(self):
        return PlayActivity(self.store, clock=self.clock.now, monotonic=self.clock.monotonic)

    def observe(self, profile=None, **fields):
        return self.activity.observe([{"profile": profile or self.first, "stage": "game", "processAlive": True, **fields}])

    def test_new_feature_has_no_invented_history_and_20_dates_end_today(self):
        # An old measured session or a touched Minecraft log is not a complete
        # calendar journal and must not silently backfill days on migration.
        with self.store.connection() as db:
            db.execute("CREATE TABLE game_sessions(profile TEXT, started REAL, duration REAL)")
            db.execute("INSERT INTO game_sessions VALUES(?,?,?)", (self.first, self.clock.now().timestamp(), 3600))
        (self.store.folder(self.first) / "latest.log").write_text("Old log", encoding="utf-8")
        state = self.open().snapshot(self.first)
        self.assertTrue(state["available"])
        self.assertEqual(state["streakDays"], 0)
        self.assertEqual(state["totalDays"], 0)
        self.assertIsNone(state["flame"])
        self.assertEqual(len(state["days"]), 20)
        self.assertEqual(state["days"][0]["date"], "2026-11-13")
        self.assertEqual(state["days"][-1]["date"], "2026-12-02")
        self.assertFalse(any(row["played"] or row["anyPlayed"] for row in state["days"]))

    def test_successful_launch_counts_once_across_windows_and_builds(self):
        self.assertTrue(self.activity.record_launch(self.first, self.game))
        self.assertFalse(self.activity.record_launch(self.first, self.game))
        self.assertFalse(self.open().record_launch(self.first, self.game))
        self.assertTrue(self.open().record_launch(self.second, self.game))
        state = self.open().snapshot(self.first)
        self.assertEqual((state["streakDays"], state["totalDays"]), (1, 1))
        self.assertTrue(state["playedToday"])
        self.assertTrue(state["days"][-1]["played"])
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM play_activity_days").fetchone()[0], 2)

    def test_parallel_windows_upsert_without_lost_days(self):
        trackers = [self.open() for _ in range(8)]
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda tracker: tracker.record_launch(self.first, self.game), trackers))
        self.assertEqual(sum(results), 1)
        self.assertEqual(self.open().snapshot(self.first)["totalDays"], 1)

    def test_preparation_prism_wait_dead_process_and_unknown_profile_do_not_count(self):
        dead = Mock()
        dead.poll.return_value = 1
        self.assertFalse(self.activity.record_launch(self.first, dead))
        self.assertFalse(self.activity.record_launch(self.first, object()))
        self.assertFalse(self.activity.record_launch("f" * 32, self.game))
        self.assertFalse(self.activity.record_launch("../invalid", self.game))
        self.activity.observe([
            {"profile": self.first, "stage": "preparing", "processAlive": True},
            {"profile": self.first, "stage": "prism", "processAlive": True},
            {"profile": self.first, "stage": "game", "processAlive": False, "ownerLive": True},
            {"profile": self.first, "stage": "game", "processAlive": 1},
            {"profile": "f" * 32, "stage": "game", "processAlive": True},
        ])
        self.assertEqual(self.activity.snapshot(self.first)["streakDays"], 0)

    def test_each_build_owns_its_history_streak_and_today_flag(self):
        self.activity.record_launch(self.first, self.game)
        self.clock.advance(days=1)
        self.activity.record_launch(self.second, self.game)
        first = self.activity.snapshot(self.first)
        second = self.activity.snapshot(self.second)
        self.assertEqual(first["streakDays"], 1)
        self.assertEqual(second["streakDays"], 1)
        self.assertEqual(first["totalDays"], 1)
        self.assertEqual(second["totalDays"], 1)
        self.assertFalse(first["playedToday"])
        self.assertTrue(second["playedToday"])
        self.assertTrue(first["days"][-2]["played"])
        self.assertFalse(first["days"][-1]["played"])
        self.assertTrue(first["days"][-1]["anyPlayed"])
        self.assertTrue(second["days"][-1]["played"])
        self.assertFalse(second["days"][-2]["played"])

    def test_yesterday_retains_streak_until_a_whole_day_is_missed(self):
        for _ in range(3):
            self.activity.record_launch(self.first, self.game)
            self.clock.advance(days=1)
        self.assertEqual(self.activity.snapshot(self.first)["streakDays"], 3)
        self.assertFalse(self.activity.snapshot(self.first)["playedToday"])
        self.clock.advance(days=1)
        self.assertEqual(self.activity.snapshot(self.first)["streakDays"], 0)
        self.activity.record_launch(self.second, self.game)
        self.assertEqual(self.activity.snapshot(self.first)["streakDays"], 0)
        self.assertEqual(self.activity.snapshot(self.first)["totalDays"], 3)
        self.assertEqual(self.activity.snapshot(self.second)["totalDays"], 1)

    def test_midnight_bypasses_throttle_and_uses_local_calendar_not_utc(self):
        self.clock.value = datetime(2026, 12, 2, 23, 59, 55, tzinfo=timezone(timedelta(hours=3)))
        runs = Mock(return_value=[{"profile": self.first, "stage": "game", "processAlive": True}])
        self.assertTrue(self.activity.observe(runs))
        self.clock.advance(seconds=10)
        self.assertTrue(self.activity.observe(runs))
        state = self.activity.snapshot(self.first)
        self.assertEqual(state["today"], "2026-12-03")
        self.assertEqual(state["streakDays"], 2)
        self.assertEqual(runs.call_count, 2)
        self.assertFalse(self.activity.observe(runs))
        self.assertEqual(runs.call_count, 2)

    def test_resuming_surviving_game_records_only_observed_day_not_missing_interval(self):
        self.activity.record_launch(self.first, self.game)
        self.clock.advance(days=4)
        resumed = self.open()
        self.assertTrue(resumed.observe([{"profile": self.first, "stage": "game", "processAlive": True}]))
        state = resumed.snapshot(self.first)
        self.assertEqual(state["streakDays"], 1)
        self.assertEqual(state["totalDays"], 2)
        self.assertEqual([row["played"] for row in state["days"][-5:]], [True, False, False, False, True])

    def test_observation_throttles_process_scan_and_recovers_from_clock_reversal(self):
        runs = Mock(return_value=[])
        self.activity.observe(runs)
        self.clock.advance(seconds=29)
        self.activity.observe(runs)
        self.assertEqual(runs.call_count, 1)
        self.clock.advance(seconds=1)
        self.activity.observe(runs)
        self.assertEqual(runs.call_count, 2)
        self.clock.tick -= 10
        self.activity.observe(runs)
        self.assertEqual(runs.call_count, 3)

    def test_future_days_do_not_inflate_streak_after_wall_clock_moves_back(self):
        self.activity.record_launch(self.first, self.game)
        self.clock.advance(days=-2)
        state = self.activity.snapshot(self.first)
        self.assertEqual(state["streakDays"], 0)
        self.assertEqual(state["totalDays"], 0)
        self.assertFalse(any(row["anyPlayed"] for row in state["days"]))

    def test_reading_state_never_credits_a_day_or_changes_the_database(self):
        before = self.store.db.read_bytes()
        for _ in range(3):
            self.activity.snapshot(self.first)
        self.assertEqual(self.store.db.read_bytes(), before)

    def test_failed_write_can_be_retried_and_is_not_cached_as_success(self):
        with patch.object(self.store, "connection", side_effect=sqlite3.OperationalError("busy")):
            with self.assertRaises(sqlite3.OperationalError):
                self.activity.record_launch(self.first, self.game)
        self.assertTrue(self.activity.record_launch(self.first, self.game))
        self.assertEqual(self.activity.snapshot(self.first)["streakDays"], 1)

    def test_deleting_build_keeps_persons_history_and_cannot_record_deleted_build(self):
        self.activity.record_launch(self.first, self.game)
        self.store.move_profile(self.first)
        self.clock.advance(days=1)
        self.assertFalse(self.open().record_launch(self.first, self.game))
        self.assertEqual(self.activity.snapshot(self.second)["streakDays"], 0)
        self.activity.record_launch(self.second, self.game)
        self.assertEqual(self.activity.snapshot(self.second)["streakDays"], 1)
        self.store.move_profile(self.first, restore=True)
        self.assertEqual(self.open().snapshot(self.first)["totalDays"], 1)

    def test_flames_use_exact_thresholds_and_highest_reached_color(self):
        expected = {0: None, 1: None, 9: None, 10: "orange", 24: "orange", 25: "red",
                    49: "red", 50: "blue", 74: "blue", 75: "purple", 99: "purple",
                    100: "green", 250: "green"}
        for days, color in expected.items():
            with self.subTest(days=days):
                self.assertEqual(flame_for_streak(days), color)
        for _ in range(100):
            self.activity.record_launch(self.first, self.game)
            self.clock.advance(days=1)
        state = self.open().snapshot(self.first)
        self.assertEqual((state["streakDays"], state["flame"]), (100, "green"))
        self.assertEqual(len(state["days"]), 20)
        self.assertEqual(state["totalDays"], 100)
        # The visible window does not truncate journals created in an earlier
        # version, or cap a streak/flame at the number of rendered squares.
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM play_activity_days").fetchone()[0], 100)
        self.assertEqual(len(self.open().snapshot(self.first, days=100)["days"]), 100)

    def test_days_window_is_bounded(self):
        for days in (0, -1, 367, True, "20"):
            with self.subTest(days=days), self.assertRaises(ValueError):
                self.activity.snapshot(self.first, days=days)


if __name__ == "__main__":
    unittest.main()
