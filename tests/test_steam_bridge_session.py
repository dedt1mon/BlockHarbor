import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from launcher.sessions import process_identity
from launcher.steam_bridge_session import DevelopmentSession, ID, inspect_build
from tests.test_steam_bridge import wait_until
from tools.steam_bridge_smoke import EchoService, probe
from tools.build_steam_bridge import build

ROOT = Path(__file__).resolve().parents[1]


class SteamSessionTests(unittest.TestCase):
    def fixture_session(self):
        original = subprocess.Popen
        def launch(args, **kwargs):
            self.assertEqual(args[-1], "--development-480")
            return original([sys.executable, str(ROOT / "tests/fixtures/steam_bridge_helper_fixture.py")], **kwargs)
        with patch("launcher.steam_bridge_session.inspect_build", return_value=(ROOT, ROOT / "fixture")), \
                patch("launcher.steam_bridge_session.subprocess.Popen", side_effect=launch):
            session = DevelopmentSession(ROOT, development=True)
        self.addCleanup(session.close)
        return session

    def test_private_subprocess_coordinator_echo_and_lifecycle(self):
        session = self.fixture_session()
        self.assertEqual(session.snapshot()["state"], "idle")
        with self.assertRaises(ValueError):
            session.join(999)
        session.friends()
        wait_until(lambda: bool(session.snapshot()["friends"]))
        wait_until(lambda: 999 in session._invitations)
        self.assertEqual(session.snapshot()["friends"][0]["id"], "202")
        session.join(999)
        wait_until(lambda: session.snapshot()["state"] == "joined")
        result = probe(session.snapshot()["address"], 512 * 1024)
        self.assertEqual(result["verifiedBytes"], 512 * 1024)
        # Two callers racing to close cannot queue two different CLOSE commands.
        with session._lock:
            before = session._counter
            session.close_room(); session.close_room()
            self.assertEqual(session._counter, before + 1)
        wait_until(lambda: session.snapshot()["state"] == "idle")
        session.close()
        self.assertEqual(session._process.returncode, 0)
        self.assertEqual(session.snapshot()["state"], "closed")
        self.assertTrue(all(not thread.is_alive() for thread in (session._writer, session._reader, session._timer)))

    @unittest.skipUnless(sys.platform in ("linux", "win32"), "Owned endpoint platforms")
    def test_selected_run_owns_host_endpoint_and_invalid_peer_is_isolated(self):
        session = self.fixture_session()
        echo = EchoService(); self.addCleanup(echo.close)
        coordinator = SimpleNamespace(record_lock=threading.RLock(), closed=False,
            claims={"game-run": {"stage": "game", "process": process_identity(os.getpid())}})
        session.host_game(coordinator, "game-run", echo.port)
        wait_until(lambda: session.snapshot()["state"] == "hosting")
        session.invite(202)
        wait_until(lambda: 202 in session._bridge._grants)
        session._bridge.allow_peer(204)
        session._dispatch(133, 0, ID.pack(202) + b"x" * 48)
        self.assertNotIn(202, session._bridge._grants)
        self.assertIn(204, session._bridge._grants)
        self.assertEqual(session.snapshot()["state"], "hosting")
        coordinator.claims.clear()
        wait_until(lambda: session.snapshot()["state"] == "idle")

    def test_concurrent_events_remain_bounded_and_cannot_prevent_shutdown(self):
        session = self.fixture_session()
        errors = []
        def produce():
            try:
                for _ in range(200):
                    session._event("test")
            except Exception as error:
                errors.append(error)
        threads = [threading.Thread(target=produce) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(2)
        self.assertEqual(errors, [])
        self.assertLessEqual(len(session.events()), 64)
        session.close()
        self.assertIsNotNone(session._process.poll())

    def test_development_opt_in_is_required_before_starting_process(self):
        with patch("launcher.steam_bridge_session.subprocess.Popen") as launch:
            with self.assertRaises(ValueError):
                DevelopmentSession(ROOT)
            launch.assert_not_called()

    def test_build_receipt_integrity_and_exact_app_id_bytes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            executable = "blockharbor-steam-dev.exe" if sys.platform == "win32" else "blockharbor-steam-dev"
            library = "steam_api64.dll" if sys.platform == "win32" else "libsteam_api.so"
            files = {executable: b"fixture executable", library: b"fixture SDK library", "steam_appid.txt": b"480\n"}
            for name, data in files.items():
                (root / name).write_bytes(data)
            receipt = {"schema": 1, "mode": "development-480", "appId": 480, "productionReady": False,
                       "steamTwoClientAcceptance": "NOT_RUN",
                       "files": {name: {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                                 for name, data in files.items()}}
            (root / "steam-bridge-build.json").write_text(json.dumps(receipt), encoding="utf-8")
            self.assertEqual(inspect_build(root), (root, root / executable))
            (root / "steam_appid.txt").write_bytes(b"480\r\n")
            with self.assertRaises(ValueError):
                inspect_build(root)
            (root / "steam_appid.txt").write_bytes(b"480\n")
            (root / executable).write_bytes(b"changed executable")
            with self.assertRaises(ValueError):
                inspect_build(root)

    @unittest.skipUnless(sys.platform in ("linux", "win32"), "Development build platforms")
    def test_build_recipe_and_receipt_agree_on_exact_bytes_across_platforms(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve(); sdk = root / "sdk"; output = root / "built"
            files = ["public/steam/steam_api.h", "public/steam/isteamnetworkingmessages.h"]
            if sys.platform == "win32":
                files.extend(["redistributable_bin/win64/steam_api64.dll", "redistributable_bin/win64/steam_api64.lib"])
            else:
                files.append("redistributable_bin/linux64/libsteam_api.so")
            for relative in files:
                path = sdk / relative; path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"test fixture; not an SDK")
            def compile_fixture(args, **kwargs):
                target = next((arg[5:] for arg in args if arg.startswith("/OUT:")), None)
                if target is None:
                    target = args[args.index("-o") + 1]
                Path(target).write_bytes(b"test fixture; not a native adapter")
                return subprocess.CompletedProcess(args, 0)
            with patch("tools.build_steam_bridge.subprocess.run", side_effect=compile_fixture):
                receipt = build(sdk, output, compiler="fixture-compiler")
            self.assertEqual((output / "steam_appid.txt").read_bytes(), b"480\n")
            self.assertFalse(receipt["productionReady"])
            self.assertEqual(inspect_build(output)[0], output)

    @unittest.skipUnless(shutil.which("c++"), "SDK-free selftest requires a local C++17 compiler")
    def test_native_wire_parser_without_sdk(self):
        with tempfile.TemporaryDirectory() as temporary:
            executable = Path(temporary) / ("wire-test.exe" if os.name == "nt" else "wire-test")
            subprocess.run([shutil.which("c++"), "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror",
                            str(ROOT / "tools/steam_bridge/wire_selftest.cpp"), "-o", str(executable)],
                           check=True, capture_output=True, timeout=30)
            result = subprocess.run([str(executable)], check=True, capture_output=True, text=True, timeout=10)
            report = json.loads(result.stdout)
            self.assertEqual(report["frames"], 1024)
            self.assertEqual(report["scope"], "SDK-free wire parser")
            self.assertLess(report["readIterations"], 400)


if __name__ == "__main__":
    unittest.main()
