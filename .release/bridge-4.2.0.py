"""Install 4.2.0 on a clean desktop or upgrade an actual 4.0.0, 4.0.1 or 4.0.2 installation.

The silent /AUTOUPDATE contract is exclusive to the 3.0.1 helper. Here we use
the same normal setup pages as a player, including the registered destination.
Run after .release/stage-4.2.0.py --setup on a separate fresh Windows desktop.
"""
import contextlib
import ctypes as C
from ctypes import wintypes as W
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import winreg

if (os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("BH_RUNNER") != "github-hosted"
        or sys.flags.optimize or C.sizeof(C.c_void_p) != 8):
    raise SystemExit("Requires an isolated x64 GitHub-hosted Windows runner and assertions enabled")

ROOT = Path(os.environ["RUNNER_TEMP"])
LOCAL = Path(os.environ["LOCALAPPDATA"])
DATA = LOCAL / "BlockHarbor-4"
DB = DATA / "settings.sqlite3"
REG = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\DedTimon.BlockHarbor.V4"
OLD = os.environ["BH_PREVIOUS"]
assert OLD in {"fresh", "4.0.0", "4.0.1", "4.0.2"}
INSTALL = LOCAL / "Programs" / ("BlockHarbor" if OLD == "fresh" else "BlockHarbor 4")
OLD_SETUP = ROOT / f"BlockHarbor-Setup-{OLD}.exe"
NEW_SETUP = ROOT / "dist420" / "BlockHarbor-Setup-4.2.0.exe"
OLD_HASH = None if OLD == "fresh" else json.loads(
    Path(f".release/v{OLD}.json").read_bytes())[OLD_SETUP.name]["sha256"]
EXE_HASH = {
    "4.0.1": "538e00e9500f6580cc5dd1ca7f907b952c97d0ea3fde353747c144e4be2e605e",
    "4.0.2": "860f3923c4cf00aea963e3cf126f2613f708e0fbaf20579f4eefd4534687533e",
    "4.2.0": "65a5e353c2f354531c8319f5193d232caa50288415585fd965e83cb4fc627d28",
}
PROFILE = ("b4000000000000000000000000000402", "Тест обновления", "1.21.1", "fabric")
PREFS = {"active": PROFILE[0], "uiSeason": "summer"}
FILES = {
    "saves/Остров/level.dat": b"test world 402",
    "saves/Остров/region/r.-1.0.mca": b"test region 402",
    "config/example.toml": b"enabled=true\n",
    "options.txt": b"fov:0.6\n",
    "screenshots/Example.png": b"test screenshot 402",
}
INSTANCE = DATA / "instances" / PROFILE[0]
LANGS = json.loads(Path("tools/build_setup/languages.json").read_text(encoding="utf-8"))
assert len(LANGS) == 10
for language, table in LANGS.items():
    for key in ("WelcomeTitle", "Launch", "InstalledTitle", "RemoveTitle", "RemovedTitle"):
        assert "BlockHarbor" in table[key] and "BlockHarbor 4" not in table[key], (language, key)

# Bound all calls to cross-process controls. Do not send clicks to any window
# outside the setup process. No screen coordinates or global keyboard events.
USER = C.WinDLL("user32", use_last_error=True)
CALLBACK = C.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)


def api(name, result, *args):
    method = getattr(USER, name)
    method.argtypes, method.restype = args, result
    return method


enum_windows = api("EnumWindows", W.BOOL, CALLBACK, W.LPARAM)
enum_children = api("EnumChildWindows", W.BOOL, W.HWND, CALLBACK, W.LPARAM)
visible = api("IsWindowVisible", W.BOOL, W.HWND)
enabled = api("IsWindowEnabled", W.BOOL, W.HWND)
owner = api("GetWindowThreadProcessId", W.DWORD, W.HWND, C.POINTER(W.DWORD))
get_item = api("GetDlgItem", W.HWND, W.HWND, C.c_int)
class_name = api("GetClassNameW", C.c_int, W.HWND, W.LPWSTR, C.c_int)
post = api("PostMessageW", W.BOOL, W.HWND, W.UINT, W.WPARAM, W.LPARAM)
send = api("SendMessageTimeoutW", C.c_ssize_t, W.HWND, W.UINT, W.WPARAM, W.LPARAM,
           W.UINT, W.UINT, C.POINTER(C.c_size_t))


def windows(pid, parent=None):
    result = []

    @CALLBACK
    def visit(hwnd, _):
        proc = W.DWORD()
        owner(hwnd, C.byref(proc))
        if proc.value == pid and visible(hwnd):
            result.append(hwnd)
        return True

    if parent is None:
        enum_windows(visit, 0)
    else:
        enum_children(parent, visit, 0)
    return result


def message(hwnd, code, w=0, l=0):
    answer = C.c_size_t()
    if not send(hwnd, code, w, l, 2, 2000, C.byref(answer)):
        raise RuntimeError(f"Unresponsive control {hwnd} for message {code}")
    return answer.value


def caption(hwnd):
    buf = C.create_unicode_buffer(1024)
    message(hwnd, 0x000D, len(buf), C.addressof(buf))  # WM_GETTEXT, including child controls
    return buf.value.replace("\r\n", "\n").strip()


def classname(hwnd):
    buf = C.create_unicode_buffer(128)
    class_name(hwnd, buf, len(buf))
    return buf.value


def wizard(executable):
    proc = subprocess.Popen([str(executable)], cwd=executable.parent)
    try:
        diagnostic = []
        for page in ("LanguagePrompt", "WelcomeBody", "DirectoryBody", "DesktopShortcut", "Completed", "Launch"):
            deadline = time.monotonic() + (130 if page == "Completed" else 45)
            labels = set() if page == "Completed" else {table[page].strip() for table in LANGS.values()}
            if page == "WelcomeBody":
                labels.update(table["WelcomeTitle"].strip() for table in LANGS.values())
            if executable == OLD_SETUP:
                # The historical installer still contains the original branding.
                labels.update(label.replace("BlockHarbor", "BlockHarbor 4") for label in list(labels))
            while time.monotonic() < deadline:
                assert proc.poll() is None, (page, proc.returncode)
                advanced = False
                for dialog in windows(proc.pid):
                    if classname(dialog) != "#32770" or not enabled(dialog):
                        continue
                    ok = get_item(dialog, 1)
                    if not ok or not enabled(ok) or not visible(ok):
                        continue
                    try:
                        children = windows(proc.pid, dialog)
                        controls = {h: (classname(h), caption(h)) for h in children}
                    except RuntimeError:
                        continue  # The wizard can destroy the preceding page while queried.
                    diagnostic = list(controls.values())[:16]
                    matched = [h for h, (_, text) in controls.items() if text in labels]
                    if page == "LanguagePrompt":
                        if not any(cls == "ComboBox" for cls, _ in controls.values()):
                            continue
                    elif page == "DirectoryBody":
                        paths = [text for cls, text in controls.values() if cls == "Edit"]
                        if not paths:
                            continue
                        assert any(Path(path) == INSTALL for path in paths), paths
                    elif page == "Completed":
                        if caption(ok) == "OK":
                            raise RuntimeError(("Installer warning", diagnostic))
                        if not any(cls == "msctls_progress32" for cls, _ in controls.values()):
                            continue
                        # Standard NSIS installation status page. Wait for successful
                        # completion and use the enabled Next button before Finish.
                        if not any(text == "Setup was completed successfully." for _, text in controls.values()):
                            continue
                    elif not matched:
                        continue
                    if executable == NEW_SETUP and page in {"WelcomeBody", "Launch"}:
                        texts = [caption(dialog), *(text for _, text in controls.values())]
                        assert any("BlockHarbor" in text for text in texts), (page, texts)
                        assert all("BlockHarbor 4" not in text and "Development" not in text for text in texts), (page, texts)
                        print("PASS BlockHarbor branding", page, caption(dialog), flush=True)
                    if page == "Launch":
                        # Start each installed EXE ourselves, tracking its exact PID.
                        launch, = [h for h in matched if controls[h][0] == "Button"]
                        if message(launch, 0x00F0):  # BM_GETCHECK
                            message(launch, 0x00F5)  # BM_CLICK
                        assert message(launch, 0x00F0) == 0
                    print(executable.name, page, caption(ok), flush=True)
                    if page == "DesktopShortcut":
                        time.sleep(.65)
                    assert post(dialog, 0x0111, 1, ok)  # WM_COMMAND / IDOK / BN_CLICKED
                    advanced = True
                    time.sleep(.35)
                    break
                if advanced:
                    break
                time.sleep(.2)
            else:
                raise TimeoutError((page, diagnostic))
        assert proc.wait(timeout=45) == 0, proc.returncode
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def installed(version):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
        assert winreg.QueryValueEx(key, "DisplayVersion")[0] == version
        if version == "4.2.0":
            assert winreg.QueryValueEx(key, "DisplayName")[0] == "BlockHarbor"
        assert Path(winreg.QueryValueEx(key, "InstallLocation")[0]) == INSTALL
        assert winreg.QueryValueEx(key, "UninstallString")[0] == f'"{INSTALL / "Uninstall.exe"}"'
    assert (INSTALL / "Uninstall.exe").is_file()
    assert (INSTALL / "install-v4.id").read_bytes() == b"dev.dedtimon.blockharbor.v4/install/1\n"
    inventory = json.loads((INSTALL / "release.json").read_bytes())
    assert inventory["version"] == version
    assert {entry["name"] for entry in inventory["files"]} == {
        "BlockHarbor.exe", "BlockHarbor-Steam.exe", "WebView2Loader.dll", "steam_api64.dll", "steam_appid.txt"
    }
    for entry in inventory["files"]:
        path = INSTALL / entry["name"]
        assert path.stat().st_size == entry["size"] and digest(path) == entry["sha256"], path
    exe = INSTALL / "BlockHarbor.exe"
    assert digest(exe) == EXE_HASH[version]
    print("PASS registration, installed inventory and launcher SHA-256", version, EXE_HASH[version], flush=True)
    return exe


def launch(version):
    proc = subprocess.Popen([str(installed(version))], cwd=INSTALL)
    try:
        deadline = time.monotonic() + 75
        while time.monotonic() < deadline:
            assert proc.poll() is None, (version, proc.returncode)
            for hwnd in windows(proc.pid):
                try:
                    title = caption(hwnd)
                except RuntimeError:
                    continue  # The splash can disappear after enumeration.
                if title == "BlockHarbor " + version and DB.is_file():
                    time.sleep(2)
                    assert visible(hwnd) and proc.poll() is None
                    print("PASS visible launcher", version, proc.pid, flush=True)
                    assert post(hwnd, 0x0010, 0, 0)  # WM_CLOSE while no game is running
                    assert proc.wait(timeout=40) == 0
                    return
            time.sleep(.3)
        raise TimeoutError(f"Missing visible launcher window for {version}")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)


def verify_data():
    with contextlib.closing(sqlite3.connect(DB.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("PRAGMA quick_check").fetchone() == ("ok",)
        assert db.execute("SELECT id,name,version,loader FROM profiles WHERE id=?", [PROFILE[0]]).fetchone() == PROFILE
        settings = dict(db.execute("SELECT key,value FROM settings"))
        assert all(settings.get(k) == v for k, v in PREFS.items())
    for name, value in FILES.items():
        assert (INSTANCE / name).read_bytes() == value, name


def desktop_link(version, start=False):
    installed(version)
    # Only follow the link after checking that it points to this exact verified
    # installation, without parameters, on the fresh disposable Windows runner.
    script = r"""
    $ErrorActionPreference = 'Stop'
    $shell = New-Object -ComObject WScript.Shell
    $desk = [Environment]::GetFolderPath('DesktopDirectory')
    $path = Join-Path $desk $env:VERIFY_LINK_NAME
    if (!(Test-Path -LiteralPath $path -PathType Leaf)) { throw 'Desktop shortcut is missing' }
    $link = $shell.CreateShortcut($path)
    $target = $env:VERIFY_INSTALL_EXE
    if ($link.TargetPath -ne $target -or $link.Arguments) { throw 'Unexpected desktop shortcut' }
    Write-Output "PASS $path, target $target, icon $($link.IconLocation)"
    if ($env:VERIFY_LINK_START -ne 'yes') { exit 0 }
    if (Test-Path -LiteralPath (Join-Path $desk 'BlockHarbor 4.lnk')) { throw 'Old desktop link was not retired' }
    $info = (Get-Item -LiteralPath $env:VERIFY_SETUP_EXE).VersionInfo
    if ($info.ProductName -ne 'BlockHarbor' -or $info.FileDescription -ne 'BlockHarbor Setup') {
      throw "Unexpected setup properties $($info.ProductName) and $($info.FileDescription)"
    }
    Start-Process -FilePath $path
    for ($i=0; $i -lt 180; $i++) {
      $p = Get-Process -Name BlockHarbor -ErrorAction SilentlyContinue |
        Where-Object { $_.Path -eq $target -and $_.MainWindowTitle -eq 'BlockHarbor 4.2.0' } |
        Select-Object -First 1
      if ($p) {
        Start-Sleep -Seconds 2
        if (!$p.CloseMainWindow() -or !$p.WaitForExit(40000) -or ($null -ne $p.ExitCode -and $p.ExitCode -ne 0)) { throw 'Desktop launch did not close normally' }
        Write-Output "PASS launched and closed the upgraded 4.2.0 desktop via its shortcut"
        exit 0
      }
      Start-Sleep -Milliseconds 350
    }
    throw 'No upgraded 4.2.0 window launched via the desktop shortcut'
    """
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                   env={**os.environ, "VERIFY_LINK_START": "yes" if start else "no",
                        "VERIFY_INSTALL_EXE": str(INSTALL / "BlockHarbor.exe"),
                        "VERIFY_SETUP_EXE": str(NEW_SETUP),
                        "VERIFY_LINK_NAME": "BlockHarbor.lnk" if version == "4.2.0" else "BlockHarbor 4.lnk"},
                   timeout=120, check=True)


def main():
    assert not any(p.exists() for p in (DATA, LOCAL / "BlockHarbor", OLD_SETUP,
                                        LOCAL / "Programs" / "BlockHarbor", LOCAL / "Programs" / "BlockHarbor 4"))
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG):
            raise AssertionError("This runner already has BlockHarbor installed")
    except FileNotFoundError:
        pass
    assert NEW_SETUP.is_file() and digest(NEW_SETUP) == "58aa7a312a2aa9412ce671775f7d17a84f553f582ed3440a0649bd3dc5504f62"
    if OLD == "fresh":
        wizard(NEW_SETUP)
        desktop_link("4.2.0", start=True)
        assert not (LOCAL / "Programs" / "BlockHarbor 4").exists()
        print("PASS fresh setup, BlockHarbor name, default folder and working shortcut", flush=True)
        return
    subprocess.run(["curl.exe", "--fail", "--silent", "--show-error", "--location", "--retry", "4",
                    "--proto", "=https", "--proto-redir", "=https", "-o", str(OLD_SETUP),
                    f"https://github.com/dedt1mon/BlockHarbor/releases/download/v{OLD}/" + OLD_SETUP.name],
                   check=True, timeout=180)
    assert digest(OLD_SETUP) == OLD_HASH
    if OLD == "4.0.0":
        # Derive the expected executable from the independently pinned original
        # installer before running it. The launcher's own verifier still applies.
        import io, runpy, zipfile
        records = runpy.run_path("tools/build_setup.py")["wizard_records"](OLD_SETUP.read_bytes())
        payload, = [r for r in records if r.startswith(b"BHUPD1\r\n")]
        with zipfile.ZipFile(io.BytesIO(payload)) as bundle:
            assert bundle.testzip() is None
            assert json.loads(bundle.read("release.json"))["version"] == OLD
            EXE_HASH[OLD] = hashlib.sha256(bundle.read("BlockHarbor.exe")).hexdigest()
    wizard(OLD_SETUP)
    launch(OLD)
    # Use the database actually initialized by the shipping launcher.
    for folder in ("mods", "resourcepacks", "shaderpacks"):
        (INSTANCE / folder).mkdir(parents=True)
    for name, value in FILES.items():
        path = INSTANCE / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value)
    with contextlib.closing(sqlite3.connect(DB)) as db:
        db.execute("INSERT INTO profiles(id,name,version,loader) VALUES (?,?,?,?)", PROFILE)
        db.executemany("INSERT OR REPLACE INTO settings(key,value) VALUES (?,?)", PREFS.items())
        db.commit()
    launch(OLD)  # Ensure the installed prior version actually opens the seeded profile.
    verify_data()
    time.sleep(3)  # Let WebView2 finish closing before the installer starts.
    desktop_link(OLD)
    before = digest(DB)
    wizard(NEW_SETUP)
    assert digest(DB) == before, "Setup rewrote the existing database"
    verify_data()
    desktop_link("4.2.0", start=True)
    verify_data()
    print(f"PASS {OLD} to 4.2.0 via setup wizard, same install directory, profile, season and",
          len(FILES), "fixture files preserved", flush=True)


if __name__ == "__main__":
    main()
