"""Owned socket/log proofs and Mojang 1.21.1 Quick Play receipt boundaries."""
import copy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from launcher import steam_game
from main import App


def receipt(address):
    return [{"type":"multiplayer", "id":address, "name":"Minecraft Server",
             "lastPlayedTime":datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
             "gamemode":"survival"}]


class QuickPlayTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.valid = True
        self.request = steam_game.QuickPlay.prepare(self.folder, "127.0.0.1:12345", lambda: self.valid)
        self.path = self.folder / self.request.relative_log
        self.game = Mock(folder=self.folder)
        self.game.valid.return_value = True

    def test_only_internal_loopback_target_and_exact_supported_profile(self):
        for address in ("localhost:12345", "192.168.1.1:12345", "127.0.0.1:0", "127.0.0.1:65536", "127.0.0.1:12345 --demo"):
            with self.subTest(address=address), self.assertRaises(ValueError):
                steam_game.QuickPlay.prepare(self.folder, address, lambda: True)
        options = self.request.options(self.folder, {"version":"1.21.1", "loader":"vanilla"})
        self.assertEqual(options["quickPlayMultiplayer"], "127.0.0.1:12345")
        self.assertEqual(options["quickPlayPath"], self.request.relative_log)
        for version, loader in (("1.20.1", "vanilla"), ("1.21.1", "fabric")):
            with self.assertRaises(ValueError):
                self.request.options(self.folder, {"version":version, "loader":loader})
        self.valid = False
        with self.assertRaises(ValueError):
            self.request.options(self.folder, {"version":"1.21.1", "loader":"vanilla"})

    def test_generated_command_must_include_both_exact_quick_play_arguments(self):
        command = ["java", "Main", "--quickPlayPath", self.request.relative_log,
                   "--quickPlayMultiplayer", self.request.address]
        self.request.verify_command(command)
        for wrong in (command[:-2], command + command[-2:], [value.replace("12345", "12346") for value in command]):
            with self.assertRaises(ValueError):
                self.request.verify_command(wrong)
        self.path.write_text("preexisting file")
        with self.assertRaises(ValueError):
            self.request.verify_command(command)
        self.assertEqual(self.path.read_text(), "preexisting file")

    def test_only_fresh_exact_vanilla_server_login_receipt_is_accepted(self):
        self.assertFalse(self.request.login_received(self.game))
        value = receipt(self.request.address)
        self.path.write_text(json.dumps(value))
        self.assertTrue(self.request.login_received(self.game))
        for change in ({"type":"singleplayer"}, {"id":"127.0.0.1:12346"}, {"lastPlayedTime":"2000-01-01T00:00:00Z"},
                       {"gamemode":"unknown"}, {"lastPlayedTime":"not-a-time"}):
            wrong = copy.deepcopy(value)
            wrong[0].update(change)
            self.path.write_text(json.dumps(wrong))
            self.assertFalse(self.request.login_received(self.game), change)
        for raw in ("[{", json.dumps(value[0]), json.dumps([*value, *value]),
                    json.dumps([{"quickPlayWorld":value[0]}]), "[" * 10000):
            self.path.write_text(raw)
            self.assertFalse(self.request.login_received(self.game))
        self.path.write_text(json.dumps(value))
        self.game.valid.return_value = False
        self.assertFalse(self.request.login_received(self.game))
        self.game.valid.return_value = True
        self.valid = False
        self.assertFalse(self.request.login_received(self.game))

    def test_receipt_path_never_reads_redirected_or_old_evidence(self):
        value = json.dumps(receipt(self.request.address))
        self.path.write_text(value)
        os.utime(self.path, ns=(1, 1))
        self.assertFalse(self.request.login_received(self.game))
        self.path.unlink()
        outside = self.folder / "outside.json"
        outside.write_text(value)
        try:
            self.path.symlink_to(outside)
        except OSError:
            self.skipTest("symlink unavailable")
        self.assertFalse(self.request.login_received(self.game))
        self.assertEqual(outside.read_text(), value)


class OwnedLanTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.app = App(self.root)
        self.addCleanup(self.app.close)
        self.pid = self.app.store.create("LAN", "1.21.1", "vanilla")
        self.folder = self.app.store.folder(self.pid).resolve()
        (self.folder / "logs").mkdir()
        self.log = self.folder / "logs/latest.log"

    def child(self):
        child = subprocess.Popen([sys.executable, "-u", "-c",
            "import socket,time; s=socket.socket(); s.bind(('127.0.0.1',0)); s.listen(); print(s.getsockname()[1],flush=True); time.sleep(60)"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        def cleanup():
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=5)
            child.stdout.close()
        self.addCleanup(cleanup)
        return child, int(child.stdout.readline())

    def track(self, mark):
        child, port = self.child()
        run_id = self.app.coordinator.claim(self.pid, concurrent=True)
        slot = self.app.coordinator.run_slot(run_id)
        self.app.launch_runs[run_id] = {"profile":self.pid, "folder":self.folder, "slot":slot, "steamLogMark":mark}
        self.app._track_game(child, self.app.store.profile(self.pid), run_id=run_id, folder=self.folder, slot=slot)
        return child, port, run_id

    def test_old_log_line_is_not_fresh_even_when_current_process_owns_port(self):
        child, port = self.child()
        self.log.write_text(f"[12:00:00] [Render thread/INFO]: Started serving on {port}\n")
        mark = steam_game.LanLogMark.capture(self.folder)
        self.assertEqual(mark.ports(), ())
        with self.log.open("a") as output:
            output.write("[12:00:01] [Render thread/INFO]: Unrelated new event\n")
        self.assertEqual(mark.ports(), ())
        with self.log.open("a") as output:
            output.write(f"[12:00:02] [Render thread/INFO]: Started serving on {port}\n")
        self.assertEqual(mark.ports(), (port,))

    def test_fresh_lan_hint_requires_exact_owned_process_and_survives_no_pid_reuse(self):
        mark = steam_game.LanLogMark.capture(self.folder)
        child, port, run_id = self.track(mark)
        self.log.write_text(f"[12:00:00] [Render thread/INFO]: Started serving on {port}\n")
        owned = steam_game.selected_game(self.app, self.pid)
        endpoint = owned.endpoint()
        self.assertIsNotNone(endpoint)
        self.assertTrue(endpoint.valid())
        self.assertEqual(endpoint.port, port)
        with self.app.coordinator.record_lock:
            self.app.coordinator.claims[run_id]["process"]["birth"] = "changed-birth"
        self.assertFalse(endpoint.valid())
        self.assertIsNone(child.poll())

    def test_foreign_listener_and_prism_or_missing_app_binding_are_rejected(self):
        mark = steam_game.LanLogMark.capture(self.folder)
        child, port, run_id = self.track(mark)
        foreign, foreign_port = self.child()
        self.log.write_text(f"[12:00:00] [Render thread/INFO]: Started serving on {foreign_port}\n")
        self.assertIsNone(steam_game.selected_game(self.app, self.pid).endpoint())
        self.app.prism_games[run_id] = self.app.games.pop(run_id)
        with self.assertRaises(steam_game.GameUnavailable):
            steam_game.selected_game(self.app, self.pid)
        self.assertIsNone(child.poll())
        self.assertIsNone(foreign.poll())

    def test_multiple_owned_runs_require_unambiguous_selection(self):
        mark = steam_game.LanLogMark.capture(self.folder)
        self.track(mark)
        self.track(mark)
        with self.assertRaisesRegex(steam_game.GameUnavailable, "steam-game-ambiguous"):
            steam_game.selected_game(self.app, self.pid)


if __name__ == "__main__":
    unittest.main()
