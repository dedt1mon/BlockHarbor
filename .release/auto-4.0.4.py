"""Windows release test with the original, public 4.0.3 portable application.

--offline supplies only the approved signed package to the stock local inbox.
The default test gives the app no update assets, URL, or discovery commands.
In both cases the runner starts only the same unmodified 4.0.3 EXE twice.
"""
import argparse
import contextlib
import ctypes as C
from ctypes import wintypes as W
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import zipfile

if (sys.platform != "win32" or C.sizeof(C.c_void_p) != 8 or not __debug__
        or os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("GITHUB_REPOSITORY") != "dedt1mon/BlockHarbor"
        or os.environ.get("BH_RUNNER") != "github-hosted"):
    raise SystemExit("Requires an isolated GitHub-hosted Windows x64 runner and Python assertions")

ROOT = Path(os.environ["RUNNER_TEMP"])
LOCAL = Path(os.environ["LOCALAPPDATA"])
DATA = LOCAL / "BlockHarbor-4"
DB = DATA / "settings.sqlite3"
UPDATES = DATA / "updates"
LEDGER = UPDATES / "state-400-v1.json"
INBOX = UPDATES / "inbox" / "development.bhupdate"
PORTABLE = ROOT / "stock403"
BASE = PORTABLE / "BlockHarbor 4"
OLD = "4.0.3"
NEW = "4.0.4"
ZIP_HASH = "ed06a39a98c49a6030d049ee5637c5257769611a12cd520ba00cb8b77f6d6b07"
ORIGINAL = "69edfa9f6edaba2bde0821bfb594b97da142137852d95affc8928a37354ab4d9"
EXPECTED = "10bd15fec396b5125c90a08e7d586c8ec1fc1316641f4862f11bae24b90f5d9c"
FILES = {"BlockHarbor.exe", "BlockHarbor-Steam.exe", "WebView2Loader.dll",
         "steam_api64.dll", "steam_appid.txt"}
PROFILE = ("b4000000000000000000000000000403", "Тест автообновления", "1.21.1", "fabric")
SETTINGS = {"active": PROFILE[0], "uiSeason": "summer"}
INSTANCE = DATA / "instances" / PROFILE[0]
FIXTURES = {
    "saves/Остров/level.dat": b"world 403",
    "saves/Остров/region/r.-1.0.mca": b"region 403",
    "config/example.toml": b"enabled=true\n",
    "options.txt": b"fov:0.6\n",
    "screenshots/Example.png": b"fixture 403",
}


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def verify_inventory(folder, version, expected):
    # The shipping client authenticates the archive and its inventory. Separately
    # verify the selected path, the reviewed executable and each inventory digest.
    raw = (folder / "release.json").read_bytes()
    if version == NEW:
        assert hashlib.sha256(raw).hexdigest() == folder.name
        assert {p.name for p in folder.iterdir()} == FILES | {"release.json", "release.json.sig"}
    meta = json.loads(raw)
    assert meta["format"] == "blockharbor.portable/1" and meta["target"] == "windows-x86_64"
    assert meta["version"] == version and meta["channel"] == "development"
    assert (folder / "release.json.sig").stat().st_size > 0
    assert len(meta["files"]) == len(FILES) and {e["name"] for e in meta["files"]} == FILES
    for entry in meta["files"]:
        p = folder / entry["name"]
        assert p.stat().st_size == entry["size"] and digest(p) == entry["sha256"], p
        if p.name == "BlockHarbor.exe":
            assert entry["sha256"] == expected
    print("PASS inventory and launcher SHA-256", version, expected, flush=True)
    return folder / "BlockHarbor.exe"


def fetch_base():
    PORTABLE.mkdir()
    archive = PORTABLE / "BlockHarbor-4.0.3-Win64.zip"
    subprocess.run(["curl.exe", "--fail", "--show-error", "--silent", "--location",
                    "--proto", "=https", "--proto-redir", "=https", "--retry", "4",
                    "-o", str(archive),
                    "https://github.com/dedt1mon/BlockHarbor/releases/download/v4.0.3/" + archive.name],
                   check=True, timeout=180)
    assert digest(archive) == ZIP_HASH
    with zipfile.ZipFile(archive) as z:
        assert all(Path(name).parts[0] == BASE.name and ".." not in Path(name).parts
                   for name in z.namelist())
        z.extractall(PORTABLE)
    return verify_inventory(BASE, OLD, ORIGINAL)


def seed():
    # Minimal player data only. The product creates every update state file.
    for directory in ("mods", "shaderpacks", "resourcepacks"):
        (INSTANCE / directory).mkdir(parents=True)
    for name, content in FIXTURES.items():
        path = INSTANCE / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    with contextlib.closing(sqlite3.connect(DB)) as db:
        db.executescript("""
            CREATE TABLE profiles(id TEXT PRIMARY KEY, name TEXT NOT NULL, version TEXT NOT NULL, loader TEXT NOT NULL);
            CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        """)
        db.execute("INSERT INTO profiles VALUES (?,?,?,?)", PROFILE)
        db.executemany("INSERT INTO settings VALUES (?,?)", SETTINGS.items())
        db.commit()


def verify_player():
    with contextlib.closing(sqlite3.connect(DB.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("PRAGMA quick_check").fetchone() == ("ok",)
        assert db.execute("SELECT id,name,version,loader FROM profiles WHERE id=?", [PROFILE[0]]).fetchone() == PROFILE
        prefs = dict(db.execute("SELECT key,value FROM settings"))
        assert all(prefs.get(k) == v for k, v in SETTINGS.items())
        assert prefs.get("steamStarterAdded") == "1"  # 4.x opened the actual fixture
    for name, content in FIXTURES.items():
        assert (INSTANCE / name).read_bytes() == content, name
    print("PASS active Fabric profile, season, world, region, config, options and screenshot", flush=True)


USER = C.WinDLL("user32", use_last_error=True)
KERNEL = C.WinDLL("kernel32", use_last_error=True)
CALLBACK = C.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)


def api(dll, name, result, *args):
    f = getattr(dll, name)
    f.restype, f.argtypes = result, args
    return f


enumerate_windows = api(USER, "EnumWindows", W.BOOL, CALLBACK, W.LPARAM)
visible = api(USER, "IsWindowVisible", W.BOOL, W.HWND)
caption = api(USER, "GetWindowTextW", C.c_int, W.HWND, W.LPWSTR, C.c_int)
owner = api(USER, "GetWindowThreadProcessId", W.DWORD, W.HWND, C.POINTER(W.DWORD))
post = api(USER, "PostMessageW", W.BOOL, W.HWND, W.UINT, W.WPARAM, W.LPARAM)
open_process = api(KERNEL, "OpenProcess", W.HANDLE, W.DWORD, W.BOOL, W.DWORD)
image_name = api(KERNEL, "QueryFullProcessImageNameW", W.BOOL, W.HANDLE, W.DWORD, W.LPWSTR, C.POINTER(W.DWORD))
wait_process = api(KERNEL, "WaitForSingleObject", W.DWORD, W.HANDLE, W.DWORD)
exit_code = api(KERNEL, "GetExitCodeProcess", W.BOOL, W.HANDLE, C.POINTER(W.DWORD))
close_handle = api(KERNEL, "CloseHandle", W.BOOL, W.HANDLE)


def get_pid(hwnd):
    value = W.DWORD()
    owner(hwnd, C.byref(value))
    return value.value


@contextlib.contextmanager
def desktop(exe, version, expected_pid=None):
    # Bind a visible top-level window to the exact executable in the verified slot.
    # Never send WM_CLOSE or any other message to an unrelated process.
    found = []

    @CALLBACK
    def visit(hwnd, _):
        title = C.create_unicode_buffer(128)
        if visible(hwnd) and caption(hwnd, title, len(title)) and title.value == "BlockHarbor " + version:
            found.append((hwnd, get_pid(hwnd)))
        return True

    deadline = time.monotonic() + 100
    while time.monotonic() < deadline:
        found.clear()
        enumerate_windows(visit, 0)
        for hwnd, pid in found:
            if not pid or (expected_pid is not None and pid != expected_pid):
                continue
            handle = open_process(0x00100000 | 0x1000, False, pid)  # SYNCHRONIZE, QUERY_LIMITED_INFORMATION
            if not handle:
                continue
            try:
                buf = C.create_unicode_buffer(32768)
                size = W.DWORD(len(buf))
                if not image_name(handle, 0, buf, C.byref(size)) or Path(buf.value) != exe:
                    continue
                print("PASS visible window", version, "PID", pid, "at", exe, flush=True)
                try:
                    yield
                finally:
                    assert visible(hwnd) and get_pid(hwnd) == pid
                    assert post(hwnd, 0x0010, 0, 0)  # normal WM_CLOSE
                    assert wait_process(handle, 40000) == 0, "Window did not close normally"
                    code = W.DWORD()
                    assert exit_code(handle, C.byref(code)) and code.value == 0, code.value
                return
            finally:
                close_handle(handle)
        time.sleep(.25)
    raise TimeoutError(f"No visible {version} window at {exe}")


def state():
    data = json.loads(LEDGER.read_bytes())
    assert data["base"] == OLD and data["schema"] == 1 and data["automatic"] is True
    assert data["channel"] == "development"
    return data


def wait_pending(offline):
    start = time.monotonic()
    timeout = 60 if offline else 390
    while time.monotonic() - start < timeout:
        if LEDGER.exists():
            data = state()
            assert data["active"] == {"version": OLD, "id": None} and data["attempts"] == 0
            assert data["previous"] is None
            pending = data["pending"]
            if pending is not None:
                assert pending["rollback"] is False and data["notice"] == "Staged"
                target = pending["target"]
                assert target["version"] == NEW and re.fullmatch(r"[0-9a-f]{64}", target["id"])
                assert INBOX.exists() is offline
                print("PASS signed 4.0.4 pending while 4.0.3 is still open,",
                      "local inbox" if offline else "public auto-download, no inbox",
                      round(time.monotonic() - start, 1), "s", flush=True)
                return target
        time.sleep(.75)
    raise TimeoutError("Stock 4.0.3 did not stage the expected update")


def wait_ack(target):
    # A successful UI confirmation resets the launch counter from 1 to 0.
    deadline = time.monotonic() + 75
    while time.monotonic() < deadline:
        current = state()
        assert current["active"] == target and current["pending"] is None
        assert current["previous"] == {"version": OLD, "id": None}
        assert current["notice"] == "Applied"
        if current["attempts"] == 0:
            return
        assert current["attempts"] == 1
        time.sleep(.4)
    raise TimeoutError("4.0.4 did not acknowledge the visible window")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--offline", action="store_true", help="Pre-release check using only the local signed package")
    offline = parser.parse_args().offline
    assert LOCAL.is_absolute() and ROOT.is_absolute() and re.fullmatch("[0-9a-f]{64}", EXPECTED)
    assert not any(p.exists() for p in (DATA, PORTABLE, LOCAL / "BlockHarbor", LOCAL / "Programs" / "BlockHarbor 4"))
    base_exe = fetch_base()
    seed()
    assert not UPDATES.exists()
    if offline:
        package = ROOT / "dist404" / "BlockHarbor-4.0.4.bhupdate"
        INBOX.parent.mkdir(parents=True)
        shutil.copyfile(package, INBOX)
        print("Preflight via local signed package", digest(INBOX), flush=True)
    else:
        print("Public verification using only the original 4.0.3 client and its built-in update source", flush=True)
    with subprocess.Popen([str(base_exe)], cwd=BASE) as first:
        try:
            with desktop(base_exe, OLD, first.pid):
                target = wait_pending(offline)
                child = verify_inventory(UPDATES / "versions" / target["id"], NEW, EXPECTED)
                time.sleep(2)
            assert first.wait(timeout=10) == 0
        finally:
            if first.poll() is None:
                first.kill()
    verify_player()
    assert state()["pending"]["target"] == target and digest(base_exe) == ORIGINAL
    # No direct invocation of the downloaded EXE. The original process must
    # re-verify the published slot and spawn the updated application itself.
    subprocess.run([str(base_exe)], cwd=BASE, timeout=100, check=True)
    with desktop(child, NEW):
        wait_ack(target)
        time.sleep(2)
    wait_ack(target)
    verify_player()
    assert digest(base_exe) == ORIGINAL and INBOX.exists() is offline
    print("PASS stock 4.0.3 -> 4.0.4 via", "local preflight" if offline else "live automatic update",
          "with visible window acknowledged, launcher intact and rollback retained", flush=True)


if __name__ == "__main__":
    main()
