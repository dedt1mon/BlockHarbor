"""Steam autostart observes processes; it never activates an existing client."""

import ctypes
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from launcher import steam_startup


class SteamProcessTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.exe = self.root / "Steam" / "steam.exe"

    @staticmethod
    def kernel(rows):
        entries = iter(rows)
        table = {row["pid"]: row for row in rows}
        error = [0]

        def advance(_snapshot, pointer):
            try:
                row = next(entries)
            except StopIteration:
                error[0] = 18
                return 0
            pointer._obj.th32ProcessID = row["pid"]
            pointer._obj.szExeFile = Path(row["image"]).name
            return 1

        def session(pid, output):
            value = 7 if pid == os.getpid() else table[pid].get("session", 7)
            if value is None:
                return 0
            output._obj.value = value
            return 1

        def opened(_rights, _inherit, pid):
            if not table[pid].get("accessible", True):
                error[0] = table[pid].get("open_error", 5)
                return 0
            return pid + 1000

        def exit_code(handle, output):
            output._obj.value = 259 if table[handle - 1000].get("alive", True) else 0
            return 1

        def image(handle, _flags, output, length):
            row = table[handle - 1000]
            if not row.get("query", True):
                return 0
            output.value = str(row["image"])
            length._obj.value = len(output.value)
            return 1

        return SimpleNamespace(
            error=error,
            CreateMutexW=Mock(return_value=20),
            WaitForSingleObject=Mock(return_value=0),
            ReleaseMutex=Mock(return_value=1),
            CloseHandle=Mock(return_value=1),
            CreateToolhelp32Snapshot=Mock(return_value=10),
            Process32FirstW=Mock(side_effect=advance),
            Process32NextW=Mock(side_effect=advance),
            ProcessIdToSessionId=Mock(side_effect=session),
            OpenProcess=Mock(side_effect=opened),
            GetExitCodeProcess=Mock(side_effect=exit_code),
            QueryFullProcessImageNameW=Mock(side_effect=image),
        )

    def observe(self, kernel):
        with (patch.object(ctypes, "WinDLL", return_value=kernel, create=True),
              patch.object(ctypes, "get_last_error", side_effect=lambda: kernel.error[0], create=True)):
            return steam_startup._WindowsSteam().running(self.exe)

    def test_exact_live_client_in_current_session_is_found_without_window_commands(self):
        kernel = self.kernel([
            {"pid": 41, "image": self.root / "steamwebhelper.exe"},
            {"pid": 42, "image": self.exe},
        ])
        self.assertTrue(self.observe(kernel))
        kernel.OpenProcess.assert_called_once_with(0x1000, False, 42)
        self.assertEqual(kernel.CloseHandle.call_args_list, [call(1042), call(10)])

    def test_other_windows_session_and_exited_client_do_not_block_start(self):
        kernel = self.kernel([
            {"pid": 41, "image": self.exe, "session": 9},
            {"pid": 42, "image": self.exe, "alive": False},
        ])
        self.assertIs(self.observe(kernel), False)
        kernel.OpenProcess.assert_called_once_with(0x1000, False, 42)
        kernel.QueryFullProcessImageNameW.assert_not_called()

    def test_different_installation_or_inaccessible_client_is_inconclusive(self):
        for row in (
            {"pid": 42, "image": self.root / "other" / "steam.exe"},
            {"pid": 42, "image": self.exe, "accessible": False},
            {"pid": 42, "image": self.exe, "query": False},
            {"pid": 42, "image": self.exe, "session": None},
        ):
            with self.subTest(row=row):
                self.assertIsNone(self.observe(self.kernel([row])))

    def test_process_exiting_during_snapshot_is_absent_and_broken_snapshot_is_unknown(self):
        kernel = self.kernel([{"pid": 42, "image": self.exe, "accessible": False, "open_error": 87}])
        self.assertIs(self.observe(kernel), False)
        kernel = self.kernel([])
        kernel.CreateToolhelp32Snapshot.return_value = ctypes.c_void_p(-1).value
        self.assertIsNone(self.observe(kernel))
        kernel.CloseHandle.assert_not_called()


class SteamStartupGuardTests(unittest.TestCase):
    def native(self, state=False, wait=0):
        api = SimpleNamespace(
            running=Mock(return_value=state),
            kernel=SimpleNamespace(
                CreateMutexW=Mock(return_value=20), WaitForSingleObject=Mock(return_value=wait),
                ReleaseMutex=Mock(return_value=1), CloseHandle=Mock(return_value=1),
            ),
        )
        self.enterContext(patch.object(steam_startup, "os", SimpleNamespace(name="nt")))
        self.enterContext(patch.object(steam_startup, "_WindowsSteam", return_value=api))
        return api

    def test_absence_check_and_spawn_share_one_mutex_and_spawn_errors_are_not_suppressed(self):
        api = self.native()
        denied = OSError("Steam cannot start")
        with self.assertRaises(OSError) as caught:
            with steam_startup.startup_guard(Path("steam.exe")) as ready:
                self.assertTrue(ready)
                api.kernel.ReleaseMutex.assert_not_called()
                raise denied
        self.assertIs(caught.exception, denied)
        api.kernel.CreateMutexW.assert_called_once_with(None, False, "Local\\BlockHarbor.SteamStartup.v1")
        api.kernel.WaitForSingleObject.assert_called_once_with(20, 0)
        api.kernel.ReleaseMutex.assert_called_once_with(20)
        api.kernel.CloseHandle.assert_called_once_with(20)

    def test_running_unknown_and_concurrent_client_never_permit_spawn(self):
        for state, wait in ((True, 0), (None, 0), (False, 0x102), (False, 0xffffffff)):
            with self.subTest(state=state, wait=wait):
                api = SimpleNamespace(running=Mock(return_value=state), kernel=SimpleNamespace(
                    CreateMutexW=Mock(return_value=20), WaitForSingleObject=Mock(return_value=wait),
                    ReleaseMutex=Mock(), CloseHandle=Mock()))
                with (patch.object(steam_startup, "os", SimpleNamespace(name="nt")),
                      patch.object(steam_startup, "_WindowsSteam", return_value=api)):
                    with steam_startup.startup_guard(Path("steam.exe")) as ready:
                        self.assertFalse(ready)
                api.kernel.CloseHandle.assert_called_once_with(20)
                if wait:
                    api.running.assert_not_called()
                    api.kernel.ReleaseMutex.assert_not_called()
                else:
                    api.kernel.ReleaseMutex.assert_called_once_with(20)

    def test_abandoned_owner_rechecks_process_and_nonwindows_never_initializes_native_api(self):
        api = self.native(wait=0x80)
        with steam_startup.startup_guard(Path("steam.exe")) as ready:
            self.assertTrue(ready)
        api.running.assert_called_once()
        with (patch.object(steam_startup, "os", SimpleNamespace(name="posix")),
              patch.object(steam_startup, "_WindowsSteam") as factory):
            with steam_startup.startup_guard(Path("steam.exe")) as ready:
                self.assertFalse(ready)
            factory.assert_not_called()


@unittest.skipUnless(os.name == "nt", "native Windows process/mutex APIs")
class NativeSteamStartupGuardTests(unittest.TestCase):
    def test_real_running_executable_is_detected_without_steam_or_window_access(self):
        self.assertTrue(steam_startup._WindowsSteam().running(Path(sys.executable)))
        with steam_startup.startup_guard(Path(sys.executable)) as ready:
            self.assertFalse(ready)

    def test_second_launcher_process_cannot_race_the_spawn_window(self):
        candidate = Path(tempfile.gettempdir()) / ("blockharbor-steam-absent-" + str(os.getpid()) + ".exe")
        script = (
            "from launcher.steam_startup import startup_guard\n"
            "import sys\n"
            "with startup_guard(sys.argv[1]) as ready: print('ready' if ready else 'skip')\n"
        )
        with steam_startup.startup_guard(candidate) as ready:
            self.assertTrue(ready)
            result = subprocess.run([sys.executable, "-c", script, str(candidate)],
                                    cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True,
                                    timeout=15, check=True)
            self.assertEqual(result.stdout.strip(), "skip")
        with steam_startup.startup_guard(candidate) as ready:
            self.assertTrue(ready)


if __name__ == "__main__":
    unittest.main()
