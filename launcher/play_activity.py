"""Local calendar days with an observed Minecraft process, shared by windows.

The launcher is not an input/activity monitor: a day means the Minecraft
process was observed alive. Preparation and Prism's account window do not count.
Historical dates are never inferred from file times or an unobserved interval.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import re
import threading
import time


_PROFILE = re.compile(r"[a-f0-9]{32}\Z")
FLAMES = ((100, "green"), (75, "purple"), (50, "blue"), (25, "red"), (10, "orange"))
OBSERVE_SECONDS = 30
DISPLAY_DAYS = 20


def flame_for_streak(days):
    return next((color for threshold, color in FLAMES if days >= threshold), None)


class PlayActivity:
    def __init__(self, store, *, clock=None, monotonic=None):
        self.store = store
        self._clock = clock or (lambda: datetime.now().astimezone())
        self._monotonic = monotonic or time.monotonic
        self._lock = threading.RLock()
        self._observe_lock = threading.Lock()
        self._seen_day = None
        self._seen = set()
        self._scan_day = None
        self._last_scan = None
        with store.connection() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS play_activity_days(
                profile TEXT NOT NULL, day TEXT NOT NULL, first_seen REAL NOT NULL,
                PRIMARY KEY(profile, day))""")
            db.execute("CREATE INDEX IF NOT EXISTS play_activity_by_day ON play_activity_days(day)")

    def _record(self, profiles, moment):
        day = moment.date().isoformat()
        profiles = {pid for pid in profiles if isinstance(pid, str) and _PROFILE.fullmatch(pid)}
        with self._lock:
            if self._seen_day != day:
                self._seen_day, self._seen = day, set()
            profiles.difference_update(self._seen)
            if not profiles:
                return False
            with self.store.connection() as db:
                # A journal must not manufacture builds or resurrect a purged
                # profile. Keep the journal for a restored build.
                profiles.intersection_update(row[0] for row in db.execute("SELECT id FROM profiles"))
                if not profiles:
                    return False
                cursor = db.executemany(
                    "INSERT OR IGNORE INTO play_activity_days(profile,day,first_seen) VALUES(?,?,?)",
                    [(pid, day, moment.timestamp()) for pid in sorted(profiles)],
                )
                changed = cursor.rowcount > 0
            # Only cache after the transaction commits. Other windows use the
            # same primary key; duplicate launches cannot increment a day twice.
            self._seen.update(profiles)
            return changed

    def record_launch(self, profile_id, process):
        """Called only by the real game-process hook, including Prism on_game."""
        poll = getattr(process, "poll", None)
        if not callable(poll) or poll() is not None:
            return False
        return self._record((profile_id,), self._clock())

    def observe(self, runs):
        """Credit today for verified living game runs, at most every 30 seconds.

        Pass SessionCoordinator.active_runs as a callable to defer its process
        scan. Crossing a local midnight bypasses the throttle. Reopening while
        Minecraft still runs credits today only; missed, unobserved dates are
        not invented, even if a process survived for several days.
        """
        with self._observe_lock:
            moment, tick = self._clock(), self._monotonic()
            day = moment.date()
            elapsed = None if self._last_scan is None else tick - self._last_scan
            if self._scan_day == day and elapsed is not None and 0 <= elapsed < OBSERVE_SECONDS:
                return False
            self._scan_day, self._last_scan = day, tick
            rows = runs() if callable(runs) else runs
            profiles = (row.get("profile") for row in rows
                        if isinstance(row, dict) and row.get("stage") == "game"
                        and row.get("processAlive") is True)
            return self._record(profiles, moment)

    def snapshot(self, profile_id=None, *, days=DISPLAY_DAYS):
        """One build owns its squares, totals, streak and flame."""
        if type(days) is not int or not 1 <= days <= 366:
            raise ValueError("Неверное число дней истории.")
        today = self._clock().date()
        first = today - timedelta(days=days - 1)
        selected = profile_id if isinstance(profile_id, str) and _PROFILE.fullmatch(profile_id) else ""
        with self.store.connection() as db:
            profile_days = {row[0] for row in db.execute(
                "SELECT day FROM play_activity_days WHERE profile=? AND day<=?",
                (selected, today.isoformat()),
            )} if selected else set()
            # Keep the optional tooltip for another build bounded by the
            # displayed calendar. It never advances this build's streak.
            any_days = {row[0] for row in db.execute(
                "SELECT DISTINCT day FROM play_activity_days WHERE day BETWEEN ? AND ?",
                (first.isoformat(), today.isoformat()),
            )}
        # A partial current day is not a missed day. A run ending yesterday
        # retains its streak until the next midnight if today remains unplayed.
        cursor = today if today.isoformat() in profile_days else today - timedelta(days=1)
        streak = 0
        while cursor.isoformat() in profile_days:
            streak += 1
            cursor -= timedelta(days=1)
        dates = [first + timedelta(days=offset) for offset in range(days)]
        return {
            "available": True,
            "today": today.isoformat(),
            "profileId": selected,
            "days": [{"date": day.isoformat(), "played": day.isoformat() in profile_days,
                      "anyPlayed": day.isoformat() in any_days} for day in dates],
            "streakDays": streak,
            "flame": flame_for_streak(streak),
            "playedToday": today.isoformat() in profile_days,
            "totalDays": len(profile_days),
        }
