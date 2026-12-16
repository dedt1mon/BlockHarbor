"""Native carrier and game overlay bridge with a controlled SDK; no live Steam claim."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
CHECKS = (
    "bounded-binary-framing",
    "native-os-session-challenge-entropy",
    "init-and-refresh-request-binding",
    "sdk-identity-and-mutual-nonce-authority",
    "stale-nonce-and-generation-rejection",
    "stale-sdk-failure-current-session-fence",
    "terminal-sdk-failure-revokes-current-authority",
    "global-generation-follows-emission-order",
    "exact-data-credits-and-replay-rejection",
    "sdk-backpressure-isolated-and-bounded",
    "pending-native-send-quota",
    "friendship-loss-revokes-pending-authority",
    "local-account-change-terminally-revokes-helper",
    "post-sdk-send-context-fence",
    "fair-discovery-after-unresponsive-peers",
    "bounded-discovery-across-entire-friend-list",
    "bounded-nonempty-utf8-persona",
    "malformed-packet-release-and-peer-isolation",
    "exact-generation-close-and-stop",
    "invite-ipc-version-and-request-isolation",
    "bounded-steam-roster-independent-of-game-and-peers",
    "game-overlay-single-owner-and-app-id",
    "game-overlay-world-loss-cancels-queued-request",
    "game-overlay-activation-timeouts-retry-and-close",
    "selected-steam-invite-friendship-and-sdk-result",
    "rich-presence-join-starts-only-friend-handshake",
)


@unittest.skipUnless(sys.platform in {"linux", "win32"}, "Native carrier supports Linux and Windows")
class SteamRoomNativeTests(unittest.TestCase):
    def test_actual_carrier_authority_lifecycle_and_native_single_instance(self):
        # CI supplies its already installed MinGW clang explicitly. This is a
        # test compiler selection only; production provider paths remain fixed.
        compiler = os.environ.get("BH_STEAM_ROOM_CXX")
        if compiler:
            compiler = shutil.which(compiler) or (str(Path(compiler)) if Path(compiler).is_file() else None)
        else:
            compiler = next((value for name in ("g++", "clang++", "c++") if (value := shutil.which(name))), None)
        self.assertIsNotNone(compiler, "Native carrier contracts require a C++17 compiler")
        fixture = ROOT / "tests/fixtures/steam_room"
        with tempfile.TemporaryDirectory(prefix="steam-room-native-") as temporary:
            output = Path(temporary) / ("native-contract.exe" if sys.platform == "win32" else "native-contract")
            command = [compiler, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-I", str(fixture),
                       str(fixture / "native_contract.cpp"), "-o", str(output)]
            if sys.platform == "win32":
                command += ["-static", "-lbcrypt"]
            compiled = subprocess.run(command, capture_output=True, text=True, timeout=90, cwd=temporary)
            self.assertEqual(compiled.returncode, 0, compiled.stdout + compiled.stderr)
            completed = subprocess.run([str(output)], capture_output=True, text=True, timeout=20, cwd=temporary)
            self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
            self.assertEqual(completed.stderr, "")
            self.assertEqual(json.loads(completed.stdout), {
                "format": "BlockHarborSteamRoomNativeContracts/1",
                "scope": "actual-carrier-controlled-sdk",
                "liveSteam": "NOT_RUN",
                "nativeWindowsSingleInstance": "passed" if sys.platform == "win32" else "not-applicable",
                "checks": list(CHECKS),
            })


if __name__ == "__main__":
    unittest.main()
