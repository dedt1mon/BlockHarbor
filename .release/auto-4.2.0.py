"""Stock Windows updates. Preflight supplies the signed local inbox only.
Live runs use the product's official HTTPS source with no package or inbox.
4.0.3–5 require a normal close and reopen. Starting with 4.0.6 a separate
watchdog observes the process shutting down and relaunching by itself.
"""
import runpy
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
ROUTE = os.environ.get("BH_ROUTE", "4.1.0")
CHAIN = ROUTE == "chain"
OLD = "4.0.5" if CHAIN else ROUTE
NEW = "4.2.0"
VERSIONS = {
    "4.0.3": "69edfa9f6edaba2bde0821bfb594b97da142137852d95affc8928a37354ab4d9",
    "4.0.4": "10bd15fec396b5125c90a08e7d586c8ec1fc1316641f4862f11bae24b90f5d9c",
    "4.0.5": "552cfb0a800554f8d8da6ba7f1b49b360b1240c114c1eaa8ba75640375008940",
    "4.0.6": "03a486408e6fc92bf8196f8e39ffeb40637a0cf831b6f8120a6a5bec5ddd7579",
    "4.0.7": "ec791118d07f3bf5bd891bc2cf75220f00e3c2c337703679e9ba3123c4ad705c",
    "4.0.8": "a0311196855ec2245a0d95ba6bd2c5eb798fad78c04119501d2269867d6e5ec0",
    "4.1.0": "97b274db1554ecfc1949c4b483fc2ff5661a5c7b56eea61c5d53137f6ed97447"
}
ARTIFACTS = {
    "4.0.3": "ed06a39a98c49a6030d049ee5637c5257769611a12cd520ba00cb8b77f6d6b07",
    "4.0.4": "b13c12857712a269413409dfd3d5ed8f1a113b6c6dc0a5cfb4764ec6fdc827dd",
    "4.0.5": "38f05dd764256f54114e34257ba157be761a0904e164f34af480e1db7e617639",
    "4.0.6": "2e650265ac15c7a4b19c7789617d42e2fe9cb0af44101ee19c1babf36b432f4b",
    "4.0.7": "5cb2582b374a5159c89d835df9a36d1b6005b51dffa7909e247a5da0ac16405f",
    "4.0.8": "335f13a4abeba45409fe207a142f7e397e795b9ab8c8ec3da03601c31839d25d",
    "4.1.0": "5f6aed806326babcee8ed29ea1876cf3cf8ab501d89da0f81069ee3e6bc0d5cd"
}
ORIGINAL = VERSIONS[OLD]
VERSION_408 = VERSIONS["4.0.8"]
BASE_SLOT = {"version": OLD, "id": None}
INSTALLED = OLD in {"4.1.0", "4.0.8"}
PORTABLE = ROOT / "stock"
BASE = (LOCAL / "Programs" / "BlockHarbor" if INSTALLED else
        PORTABLE / ("BlockHarbor" if OLD == "4.0.7" else "BlockHarbor 4"))
EXPECTED = "65a5e353c2f354531c8319f5193d232caa50288415585fd965e83cb4fc627d28"
FILES = {"BlockHarbor.exe", "BlockHarbor-Steam.exe", "WebView2Loader.dll",
         "steam_api64.dll", "steam_appid.txt"}
PROFILE = ("b4000000000000000000000000000404", "Тест автообновления", "1.21.1", "fabric")
SETTINGS = {"active": PROFILE[0], "uiSeason": "summer"}
INSTANCE = DATA / "instances" / PROFILE[0]
FIXTURES = {
    "saves/Остров/level.dat": b"world 404",
    "saves/Остров/region/r.-1.0.mca": b"region 404",
    "config/example.toml": b"enabled=true\n",
    "options.txt": b"fov:0.6\n",
    "screenshots/Example.png": b"fixture 404",
}


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def verify_inventory(folder, version, expected):
    # The shipping client authenticates the archive and its inventory. Separately
    # verify the selected path, the reviewed executable and each inventory digest.
    raw = (folder / "release.json").read_bytes()
    if folder != BASE:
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
    archive = PORTABLE / (f"BlockHarbor-Setup-{OLD}.exe" if INSTALLED else f"BlockHarbor-{OLD}-Win64.zip")
    subprocess.run(["curl.exe", "--fail", "--show-error", "--silent", "--location",
                    "--proto", "=https", "--proto-redir", "=https", "--retry", "4",
                    "-o", str(archive),
                    f"https://github.com/dedt1mon/BlockHarbor/releases/download/v{OLD}/" + archive.name],
                   check=True, timeout=180)
    assert digest(archive) == ARTIFACTS[OLD]
    if INSTALLED:
        # Reuse the normal page walker and uncheck "Launch" at Finish.
        os.environ["BH_PREVIOUS"] = "fresh"
        bridge = runpy.run_path(".release/bridge-4.2.0.py")
        assert bridge["INSTALL"] == BASE
        bridge["wizard"](archive)
        bridge["EXE_HASH"][OLD] = ORIGINAL
        assert bridge["installed"](OLD) == BASE/"BlockHarbor.exe"
        return verify_inventory(BASE, OLD, ORIGINAL)
    with zipfile.ZipFile(archive) as z:
        assert all(Path(name).parts[0] == BASE.name and ".." not in Path(name).parts
                   for name in z.namelist())
        z.extractall(PORTABLE)
    return verify_inventory(BASE, OLD, ORIGINAL)


SECOND=("b4000000000000000000000000000410","Вторая сборка","1.11.1","vanilla")
FX=runpy.run_path(".release/fixtures-4.2.0.py")
FIXTURES.update(FX["additions"]())
KEPT={"instances/"+SECOND[0]+"/saves/Другой/level.dat":b"isolated second world",
      "instances/"+SECOND[0]+"/options.txt":b"renderDistance:4\n"}
if INSTALLED:
    SETTINGS["bh4:player"]='{"nickname":"Harbor_408","memoryMb":2048}'
    KEPT.update(FX["wardrobe"]())


def seed():
    # All data is synthetic. The product creates every update state file.
    for rel, content in KEPT.items():
        path=DATA/rel
        path.parent.mkdir(exist_ok=True,parents=True)
        path.write_bytes(content)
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
        db.executemany("INSERT INTO profiles VALUES (?,?,?,?)", [PROFILE, SECOND])
        db.executemany("INSERT INTO settings VALUES (?,?)", SETTINGS.items())
        db.commit()


def verify_player():
    with contextlib.closing(sqlite3.connect(DB.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("PRAGMA quick_check").fetchone() == ("ok",)
        assert db.execute("SELECT id,name,version,loader FROM profiles WHERE id=?", [PROFILE[0]]).fetchone() == PROFILE
        assert db.execute("SELECT id,name,version,loader FROM profiles WHERE id=?", [SECOND[0]]).fetchone()==SECOND
        prefs = dict(db.execute("SELECT key,value FROM settings"))
        assert all(prefs.get(k) == v for k, v in SETTINGS.items())
        assert prefs.get("steamStarterAdded") == "1"  # 4.x opened the actual fixture
    for name, content in FIXTURES.items():
        assert (INSTANCE / name).read_bytes() == content, name
    for rel, content in KEPT.items():
        assert (DATA/rel).read_bytes()==content, rel
    print("PASS both profiles, local add-ons, worlds, region, datapack, settings and",len(KEPT)+len(FIXTURES),
          "unchanged files, checked wardrobe and cape:",INSTALLED,flush=True)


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
def desktop(exe, version, expected_pid=None, *, unattended_timeout=None):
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
                if unattended_timeout is not None:
                    # Do not send WM_CLOSE to 4.0.8. Observe its own shutdown
                    # after a successful handoff, even from a managed slot.
                    yield
                    assert wait_process(handle, unattended_timeout * 1000) == 0, "No automatic restart"
                    print("PASS automatic shutdown from", version, "PID", pid, flush=True)
                else:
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


def wait_intermediate():
    # The 4.0.5 bootstrap applies its staged 4.0.8 only on a normal reopen.
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if LEDGER.exists():
            data = state()
            assert data["active"] == BASE_SLOT and data["previous"] is None
            pending = data["pending"]
            if pending is not None:
                assert data["attempts"] == 0
                assert pending["rollback"] is False and data["notice"] == "Staged"
                target = pending["target"]
                assert target["version"] == "4.0.8" and re.fullmatch(r"[0-9a-f]{64}", target["id"])
                return target
        time.sleep(.5)
    raise TimeoutError("Stock 4.0.5 did not stage 4.0.8")


def wait_ack(target, previous):
    deadline = time.monotonic() + 75
    while time.monotonic() < deadline:
        current = state()
        assert current["active"] == target and current["pending"] is None
        assert current["previous"] == previous and current["notice"] == "Applied"
        if current["attempts"] == 0:
            return
        assert current["attempts"] == 1
        time.sleep(.4)
    raise TimeoutError(target["version"] + " did not acknowledge the visible window")


def prepare_chain(base_exe):
    # Recreate an installation upgraded with the genuine historical package.
    INBOX.parent.mkdir(parents=True)
    subprocess.run(["curl.exe", "--fail", "--show-error", "--silent", "--location",
                    "--proto", "=https", "--proto-redir", "=https", "--retry", "4",
                    "-o", str(INBOX),
                    "https://github.com/dedt1mon/BlockHarbor/releases/download/v4.0.8/BlockHarbor-4.0.8.bhupdate"],
                   check=True, timeout=180)
    assert digest(INBOX) == "5f7787dcdd49b96212317c347a7c727082abec2839256ab9fafbd2a73929d19e"
    with subprocess.Popen([str(base_exe)], cwd=BASE) as first:
        try:
            with desktop(base_exe, OLD, first.pid):
                target = wait_intermediate()
                child = verify_inventory(UPDATES / "versions" / target["id"], target["version"], VERSION_408)
                time.sleep(2)
            assert first.wait(timeout=10) == 0
        finally:
            if first.poll() is None:
                first.kill()
    verify_player()
    assert state()["pending"]["target"] == target and digest(base_exe) == ORIGINAL
    INBOX.unlink()
    INBOX.parent.rmdir()
    return target, child


def wait_pending(offline, active, expected):
    start = time.monotonic()
    while time.monotonic() - start < (60 if offline else 390):
        if LEDGER.exists():
            data = state()
            assert data["active"] == active
            assert data["previous"] == (BASE_SLOT if active["id"] else None)
            pending = data["pending"]
            if pending is not None:
                assert data["attempts"] == 0
                assert pending["rollback"] is False and data["notice"] == "Staged"
                target = pending["target"]
                assert target["version"] == expected and re.fullmatch(r"[0-9a-f]{64}", target["id"])
                assert INBOX.exists() is offline
                print("PASS signed", expected, "pending while", active["version"], "is still open,",
                      "local inbox" if offline else "public auto-download, no inbox",
                      round(time.monotonic() - start, 1), "s", flush=True)
                return target
        time.sleep(.75)
    raise TimeoutError("Stock client did not stage " + expected)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--offline", action="store_true")
    offline = parser.parse_args().offline
    assert LOCAL.is_absolute() and ROOT.is_absolute() and re.fullmatch("[0-9a-f]{64}", EXPECTED)
    assert not any(p.exists() for p in (DATA, PORTABLE, LOCAL / "BlockHarbor",
                                        LOCAL / "Programs" / "BlockHarbor 4", LOCAL / "Programs" / "BlockHarbor"))
    base_exe = fetch_base()
    seed()
    assert not UPDATES.exists()
    active, source = prepare_chain(base_exe) if CHAIN else (BASE_SLOT, base_exe)
    package = ROOT / "dist420" / "BlockHarbor-4.2.0.bhupdate"
    target = None
    if offline:
        spec = json.loads(Path(".release/v4.2.0.json").read_bytes())[package.name]
        assert package.stat().st_size == spec["size"] and digest(package) == spec["sha256"]
        manifest = package.parent/"BlockHarbor-update.json"
        index = json.loads(Path(".release/v4.2.0.json").read_bytes())[manifest.name]
        assert digest(manifest)==index["sha256"] and manifest.stat().st_size==index["size"]
        feed=json.loads(manifest.read_bytes())
        assert feed["format"]==1 and feed["version"]==NEW
        assert feed["minDataSchema"]<=2<=feed["maxDataSchema"]
        assert feed["package"]==dict(name=package.name, size=spec["size"], sha256=spec["sha256"])
        with zipfile.ZipFile(package) as archive:
            raw = archive.read("release.json")
        assert json.loads(raw)["version"] == NEW
        target = {"version": NEW, "id": hashlib.sha256(raw).hexdigest()}
        INBOX.parent.mkdir(parents=True)
        shutil.copyfile(package, INBOX)
        assert digest(INBOX) == spec["sha256"]
        print("Preflight via local signed package", spec["sha256"], flush=True)
    else:
        assert not INBOX.parent.exists() and not package.exists()
        print("Public verification from",active["version"],"without a local package or inbox",flush=True)

    print("Source", active["version"],"installed" if INSTALLED else "portable", "base", OLD, flush=True)
    reopen = not CHAIN and OLD in {"4.0.3","4.0.4","4.0.5"}
    with subprocess.Popen([str(base_exe)], cwd=BASE) as startup:
        try:
            if reopen:
                with desktop(base_exe, OLD, startup.pid):
                    pending = wait_pending(offline, active, NEW)
                    verify_inventory(UPDATES / "versions" / pending["id"], NEW, EXPECTED)
                    if offline: assert pending == target
                    time.sleep(2)
            else:
                with desktop(source, active["version"], None if CHAIN else startup.pid,
                             unattended_timeout=200 if offline else 690):
                    if CHAIN: wait_ack(active, BASE_SLOT)
            assert startup.wait(timeout=15) == 0
        finally:
            if startup.poll() is None: startup.kill()
    if reopen:
        assert state()["pending"]["target"] == pending
        subprocess.run([str(base_exe)], cwd=BASE, timeout=100, check=True)

    selected = state()["active"]
    assert selected["version"] == NEW and re.fullmatch(r"[0-9a-f]{64}", selected["id"])
    if offline:
        assert selected == target
    else:
        assert not INBOX.parent.exists() and not package.exists()
    child = verify_inventory(UPDATES / "versions" / selected["id"], NEW, EXPECTED)
    with desktop(child, NEW):
        wait_ack(selected, active)
        time.sleep(3)
        wait_ack(selected, active)
    wait_ack(selected, active)
    verify_player()
    if CHAIN:
        verify_inventory(UPDATES / "versions" / active["id"], "4.0.8", VERSION_408)
    assert digest(base_exe) == ORIGINAL and INBOX.exists() is offline
    print("PASS",active["version"],"->", NEW,
          "local preflight" if offline else "live automatic update",
          "normal close and reopen" if reopen else "unattended restart",
          "visible window acknowledged, original binary intact, rollback retained", flush=True)


if __name__ == "__main__":
    main()
