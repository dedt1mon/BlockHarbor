"""Same-build runs retain independent process identities and writable slots."""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from launcher import lifecycle
from launcher.sessions import SessionCoordinator, atomic_json, process_alive, process_identity, read_record


PROJECT = Path(__file__).resolve().parents[1]
PROFILE = "a" * 32


class MultipleRunCoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def coordinator(self):
        current = SessionCoordinator(self.root)
        self.addCleanup(current.close)
        return current

    def child(self, code="import time; time.sleep(60)", *arguments):
        process = subprocess.Popen([sys.executable, "-c", code, *map(str, arguments)],
                                   cwd=PROJECT, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True)

        def clean():
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=5)

        self.addCleanup(clean)
        return process

    def legacy_snapshot(self):
        # Preserve the actual v2.6.19 reader contract: map keys are profile IDs,
        # extra fields are ignored and at most 256 *.json records are examined.
        launchers, profiles = 0, set()
        for path in list((self.root / "launcher-sessions").glob("*.json"))[:256]:
            if not path.stem.isdecimal():
                continue
            row = read_record(path)
            live = process_alive(row.get("owner"))
            if live:
                launchers += 1
            records = row.get("profiles", {})
            if not isinstance(records, dict):
                continue
            for pid, info in records.items():
                if (isinstance(pid, str) and re.fullmatch(r"[a-f0-9]{32}", pid)
                        and isinstance(info, dict) and (live or process_alive(info.get("process")))):
                    profiles.add(pid)
        return {"runningProfiles": sorted(profiles), "launcherCount": launchers}

    def test_two_live_runs_of_one_profile_have_separate_claims_and_real_window_count(self):
        current = self.coordinator()
        left, right = self.child(), self.child()
        with current.operation():
            first = current.claim(PROFILE, concurrent=True)
            preparing = current.snapshot()
            self.assertEqual(preparing["runningProfiles"], [PROFILE])
            self.assertEqual(preparing["preparingProfiles"], [PROFILE])
            self.assertEqual(preparing["runningCounts"], {})
            current.attach(first, left)
            second = current.claim(PROFILE, concurrent=True)
            current.attach(second, right)
        self.assertNotEqual(first, second)
        self.assertEqual((current.run_slot(first), current.run_slot(second)), (0, 1))
        state = current.snapshot()
        self.assertEqual(state["runningProfiles"], [PROFILE])
        self.assertEqual(state["runningCounts"], {PROFILE: 2})
        self.assertEqual(state["preparingProfiles"], [])
        self.assertEqual({row["runId"] for row in current.active_runs(PROFILE)}, {first, second})
        with current.operation(), self.assertRaisesRegex(ValueError, "уже запущена"):
            current.claim(PROFILE)
        record = read_record(current.path)
        self.assertEqual(record["format"], 1)
        self.assertEqual(set(record["profiles"]), {first, second})
        self.assertTrue(all(row["profile"] == PROFILE for row in record["profiles"].values()))

    def test_one_run_exit_keeps_other_reserved_and_reuses_only_released_slot(self):
        current = self.coordinator()
        left, right = self.child(), self.child()
        first = current.claim(PROFILE, concurrent=True)
        current.attach(first, left)
        second = current.claim(PROFILE, concurrent=True)
        current.attach(second, right)
        left.terminate()
        left.wait(timeout=5)
        # Counting reflects live JVMs even before the owner observes/reaps it.
        self.assertEqual(current.snapshot()["runningCounts"], {PROFILE: 1})
        self.assertEqual({row["slot"] for row in current.active_runs(PROFILE)}, {0, 1})
        current.release(first)
        self.assertEqual(current.snapshot()["runningProfiles"], [PROFILE])
        self.assertIn(second, current.claims)
        third = current.claim(PROFILE, concurrent=True)
        self.assertEqual(current.run_slot(third), 0)
        self.assertEqual(current.run_slot(second), 1)
        current.release(third)
        self.assertEqual(current.snapshot()["runningCounts"], {PROFILE: 1})
        right.terminate()
        right.wait(timeout=5)
        current.release(second)
        self.assertEqual(current.snapshot()["runningProfiles"], [])

    def test_other_launcher_observes_same_profile_and_surviving_orphan_slots(self):
        first, second = self.coordinator(), self.coordinator()
        left, right = self.child(), self.child()
        first_run = first.claim(PROFILE, concurrent=True)
        first.attach(first_run, left)
        second_run = second.claim(PROFILE, concurrent=True)
        second.attach(second_run, right)
        self.assertEqual((first.run_slot(first_run), second.run_slot(second_run)), (0, 1))
        first.close()
        orphan = read_record(first.path)
        self.assertIsNone(orphan["owner"])
        self.assertIn(first_run, orphan["profiles"])
        reopened = self.coordinator()
        self.assertNotEqual(reopened.slot, first.slot)
        self.assertEqual(reopened.snapshot()["runningCounts"], {PROFILE: 2})
        third = reopened.claim(PROFILE, concurrent=True)
        self.assertEqual(reopened.run_slot(third), 2)
        reopened.release(third)
        with self.assertRaisesRegex(ValueError, "Закрой все Minecraft"):
            # Even after the other launcher window closes, its real child holds
            # the global update guard; no game is terminated as part of cleanup.
            second.close()
            with reopened.update_guard():
                self.fail("An update must not run over surviving games")

    def test_legacy_profile_record_reserves_canonical_slot_and_counts_live_game(self):
        child = self.child()
        directory = self.root / "launcher-sessions"
        directory.mkdir()
        atomic_json(directory / "1.json", {"format": 1, "session": "b" * 24, "owner": None,
                    "profiles": {PROFILE: {"stage": "game", "process": process_identity(child.pid)}}})
        current = self.coordinator()
        self.assertEqual(current.snapshot()["runningCounts"], {PROFILE: 1})
        self.assertEqual(current.active_runs(PROFILE)[0]["slot"], 0)
        run = current.claim(PROFILE, concurrent=True)
        self.assertEqual(current.run_slot(run), 1)
        current.release(run)

    def test_owner_crash_preserves_both_children_until_each_identity_exits(self):
        left, right = self.child(), self.child()
        identities = [process_identity(left.pid), process_identity(right.pid)]
        worker = self.child(
            "import json,os,sys; from launcher.sessions import SessionCoordinator; "
            "s=SessionCoordinator(sys.argv[1]); ids=[]; "
            "\nfor identity in json.loads(sys.argv[2]):\n"
            " run=s.claim('a'*32,concurrent=True);s.claims[run].update(stage='game',process=identity);ids.append(run)\n"
            "s._save();print(json.dumps(ids),flush=True);os._exit(0)",
            self.root, json.dumps(identities))
        run_ids = json.loads(worker.stdout.readline())
        worker.wait(timeout=5)
        current = self.coordinator()
        self.assertEqual(current.snapshot()["runningCounts"], {PROFILE: 2})
        self.assertEqual({row["runId"] for row in current.active_runs(PROFILE)}, set(run_ids))
        left.terminate()
        left.wait(timeout=5)
        self.assertEqual(current.snapshot()["runningCounts"], {PROFILE: 1})
        next_run = current.claim(PROFILE, concurrent=True)
        self.assertEqual(current.run_slot(next_run), 0)
        current.release(next_run)
        right.terminate()
        right.wait(timeout=5)
        self.assertEqual(current.snapshot()["runningProfiles"], [])

    def test_actual_competing_processes_cannot_allocate_same_live_slot(self):
        current = self.coordinator()
        first = current.claim(PROFILE, concurrent=True)
        code = ("import json,sys,time; from launcher.sessions import SessionCoordinator; "
                "s=SessionCoordinator(sys.argv[1]);r=s.claim('a'*32,concurrent=True); "
                "print(json.dumps({'run':r,'slot':s.run_slot(r)}),flush=True);time.sleep(60)")
        left, right = self.child(code, self.root), self.child(code, self.root)
        left_run, right_run = json.loads(left.stdout.readline()), json.loads(right.stdout.readline())
        self.assertEqual({current.run_slot(first), left_run["slot"], right_run["slot"]}, {0, 1, 2})
        self.assertEqual(len(current.active_runs(PROFILE)), 3)

    def test_prism_waiting_protects_files_but_is_not_an_open_minecraft_window(self):
        current = self.coordinator()
        process = self.child()
        run = current.claim(PROFILE, concurrent=True)
        current.attach(run, process, stage="prism")
        state = current.snapshot()
        self.assertEqual(state["runningProfiles"], [PROFILE])
        self.assertEqual(state["preparingProfiles"], [PROFILE])
        self.assertEqual(state["runningCounts"], {})
        current.attach(run, process, stage="game")
        self.assertEqual(current.snapshot()["runningCounts"], {PROFILE: 1})
        self.assertEqual(current.snapshot()["preparingProfiles"], [])

    def test_legacy_reader_keeps_logical_profile_after_owner_and_each_game_exit(self):
        current = self.coordinator()
        left, right = self.child(), self.child()
        first = current.claim(PROFILE, concurrent=True)
        self.assertIn(PROFILE, self.legacy_snapshot()["runningProfiles"])
        self.assertEqual(self.legacy_snapshot()["launcherCount"], 1)
        current.attach(first, left)
        second = current.claim(PROFILE, concurrent=True)
        current.attach(second, right)
        self.assertEqual(current.snapshot()["runningCounts"], {PROFILE: 2})
        self.assertEqual(len(current.active_runs(PROFILE)), 2)
        self.assertIn(PROFILE, self.legacy_snapshot()["runningProfiles"])
        self.assertEqual(self.legacy_snapshot()["launcherCount"], 1)
        current.close()
        self.assertEqual(self.legacy_snapshot()["launcherCount"], 0)
        left.terminate()
        left.wait(timeout=5)
        self.assertIn(PROFILE, self.legacy_snapshot()["runningProfiles"])
        reopened = self.coordinator()
        self.assertEqual(reopened.snapshot()["runningCounts"], {PROFILE: 1})
        self.assertEqual(len(reopened.active_runs(PROFILE)), 1)
        with self.assertRaisesRegex(ValueError, "уже запущена"):
            reopened.claim(PROFILE)
        self.assertFalse(current._guard_path(first).exists())
        self.assertTrue(current._guard_path(second).exists())
        right.terminate()
        right.wait(timeout=5)
        self.assertNotIn(PROFILE, self.legacy_snapshot()["runningProfiles"])
        self.assertEqual(reopened.snapshot()["runningProfiles"], [])
        next_run = reopened.claim(PROFILE, concurrent=True)
        self.assertEqual(reopened.run_slot(next_run), 0)
        self.assertFalse(current._guard_path(second).exists())
        reopened.release(next_run)

    def test_failed_preparing_publication_removes_new_live_parent_guard(self):
        current = self.coordinator()
        original = atomic_json
        def fail_main(path, value):
            if path == current.path:
                raise OSError("Could not publish the main record")
            return original(path, value)
        with patch("launcher.sessions.atomic_json", side_effect=fail_main):
            with self.assertRaises(OSError):
                current.claim(PROFILE, concurrent=True)
        self.assertEqual(current.claims, {})
        self.assertNotIn(PROFILE, self.legacy_snapshot()["runningProfiles"])
        self.assertEqual(list(current.directory.glob("*.json")), [current.path])

    def test_released_preparation_removes_guard_and_does_not_inflate_new_counts(self):
        current, peer = self.coordinator(), self.coordinator()
        first = current.claim(PROFILE, concurrent=True)
        second = current.claim(PROFILE, concurrent=True)
        self.assertEqual(current.snapshot()["launcherCount"], 2)
        self.assertEqual(self.legacy_snapshot()["launcherCount"], 2)
        self.assertEqual(current.snapshot()["runningCounts"], {})
        self.assertEqual(len(current.active_runs(PROFILE)), 2)
        with self.assertRaisesRegex(ValueError, "уже запущена"):
            peer.claim(PROFILE)
        current.release(first)
        self.assertIn(PROFILE, self.legacy_snapshot()["runningProfiles"])
        current.release(second)
        self.assertNotIn(PROFILE, self.legacy_snapshot()["runningProfiles"])
        self.assertEqual(len(list(current.directory.glob("*.json"))), 2)

    def test_global_run_limit_keeps_compatibility_records_bounded_across_windows(self):
        current, peer = self.coordinator(), self.coordinator()
        with patch("launcher.sessions.MAX_RUNS", 2):
            first = current.claim(PROFILE, concurrent=True)
            second = peer.claim("b" * 32, concurrent=True)
            with self.assertRaisesRegex(ValueError, "слишком много"):
                current.claim("c" * 32, concurrent=True)
        current.release(first)
        peer.release(second)

    def test_guard_cannot_fall_outside_old_readers_256_record_budget(self):
        current = self.coordinator()
        # Legacy snapshots slice *.json before ignoring foreign/stale rows.
        for index in range(254):
            (current.directory / f"old-{index}.json").write_text("{}", encoding="utf-8")
        run = current.claim(PROFILE, concurrent=True)
        self.assertIn(PROFILE, self.legacy_snapshot()["runningProfiles"])
        with self.assertRaisesRegex(ValueError, "слишком много"):
            current.claim("b" * 32, concurrent=True)
        self.assertEqual(set(current.claims), {run})
        self.assertEqual(len(list(current.directory.glob("*.json"))), 256)
        current.release(run)

    def test_recycled_child_pid_does_not_hold_orphan_slot(self):
        directory = self.root / "launcher-sessions"
        directory.mkdir()
        stale = {**process_identity(os.getpid()), "birth": "different-birth"}
        atomic_json(directory / "1.json", {"format": 1, "owner": None,
                    "profiles": {"b" * 32: {"profile": PROFILE, "slot": 1, "stage": "game", "process": stale}}})
        current = self.coordinator()
        self.assertEqual(current.snapshot()["runningProfiles"], [])
        first = current.claim(PROFILE, concurrent=True)
        second = current.claim(PROFILE, concurrent=True)
        self.assertEqual((current.run_slot(first), current.run_slot(second)), (0, 1))

    def test_cancelled_or_closed_claim_does_not_leave_preparing_reservation(self):
        current = self.coordinator()
        scope = lifecycle.CancellationScope()
        with lifecycle.bind(scope):
            scope.cancel()
            with self.assertRaises(lifecycle.OperationCancelled):
                current.claim(PROFILE, concurrent=True)
        self.assertEqual(current.claims, {})
        current.close()
        with self.assertRaisesRegex(ValueError, "закрывается"):
            current.claim(PROFILE, concurrent=True)
        self.assertEqual(current.claims, {})

    def test_failed_record_write_does_not_leave_phantom_owned_claim(self):
        current = self.coordinator()
        with patch("launcher.sessions.atomic_json", side_effect=OSError("persistent write failure")):
            with self.assertRaises(OSError):
                current.claim(PROFILE, concurrent=True)
        self.assertEqual(current.claims, {})
        self.assertEqual(current.snapshot()["runningProfiles"], [])

    def test_malformed_logical_profile_and_slot_do_not_redirect_allocation(self):
        current = self.coordinator()
        child = self.child()
        record = {"format": 1, "owner": None, "profiles": {
            "b" * 32: {"profile": "../../outside", "slot": 0, "stage": "game", "process": process_identity(child.pid)},
            "c" * 32: {"profile": PROFILE, "slot": -1, "stage": "game", "process": process_identity(child.pid)},
        }}
        atomic_json(current.directory / "2.json", record)
        self.assertEqual(current.active_runs(PROFILE), [])
        run = current.claim(PROFILE, concurrent=True)
        self.assertEqual(current.run_slot(run), 0)


if __name__ == "__main__":
    unittest.main()
