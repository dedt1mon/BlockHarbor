"""Windows CI. Launch the installed Development desktop under a disposable local root."""
from __future__ import annotations

import ctypes
import json
import os
import secrets
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

if __package__:
    from . import smoke_windows_desktop as desktop
else:
    import smoke_windows_desktop as desktop

from launcher import product


def process_names(native, process):
    owned = native.descendants(process.pid)
    snap = native.kernel.CreateToolhelp32Snapshot(2, 0)
    if snap == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry = desktop.ProcessEntry()
        entry.size = ctypes.sizeof(entry)
        more = native.kernel.Process32FirstW(snap, ctypes.byref(entry))
        names = set()
        while more:
            if entry.pid in owned:
                names.add(entry.exe.lower())
            more = native.kernel.Process32NextW(snap, ctypes.byref(entry))
        return names
    finally:
        native.kernel.CloseHandle(snap)


def links_match(links, expected):
    # Read back the shortcut icon via the same Shell API Windows users see.
    command = """$ErrorActionPreference='Stop'
    $shell=New-Object -ComObject WScript.Shell
    foreach ($path in @($env:BH_CI_LINK1,$env:BH_CI_LINK2)) {
        if (!(Test-Path -LiteralPath $path)) {Write-Output 'shortcut missing';exit 1}
        $link=$shell.CreateShortcut($path)
        $icon=$link.IconLocation
        $sep=$icon.LastIndexOf(',')
        if ($sep -lt 0) {Write-Output 'shortcut missing its icon';exit 1}
        $source=[Environment]::ExpandEnvironmentVariables($icon.Substring(0,$sep).Trim().Trim('"'))
        $index=$icon.Substring($sep+1).Trim()
        $same=$source -eq $link.TargetPath
        Write-Output "Shortcut same executable=$same index=$index expected=$env:BH_CI_INDEX"
        if (!$same -or $index -ne $env:BH_CI_INDEX) {exit 1}
    }
    exit 0"""
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    status = subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-Command", command],
                            env=dict(os.environ, BH_CI_LINK1=str(links[0]), BH_CI_LINK2=str(links[1]),
                                     BH_CI_INDEX=str(expected)), timeout=15, capture_output=True)
    print(status.stdout.decode("ascii", "replace").strip(), flush=True)
    if status.stderr:
        raise RuntimeError(status.stderr.decode("ascii", "replace")[:450])
    return status.returncode == 0


def verify(native, installed, links, root):
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("RUNNER_OS") != "Windows":
        raise RuntimeError("Dedicated CI runner required")
    desktop.assert_no_steam()
    profile = product.get_profile("development")
    local = root / "native-test"
    data = local / profile.data_directory
    data.mkdir(parents=True)
    diagnostics = local / "startup"
    diagnostics.mkdir()
    pid = secrets.token_hex(16)
    with closing(sqlite3.connect(data / "settings.sqlite3")) as db, db:
        db.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        db.execute("CREATE TABLE profiles(id TEXT PRIMARY KEY, name TEXT NOT NULL, version TEXT NOT NULL, loader TEXT NOT NULL)")
        db.execute("INSERT INTO profiles VALUES (?, ?, ?, ?)", (pid, "Test", "1.20.1", "forge"))
        db.executemany("INSERT INTO settings VALUES (?, ?)", [
            ("uiSeason", "winter"), ("starterPending", "0"), ("active", pid),
            ("skinSharingEnabled", "0"), ("autoUpdate", "0"), ("checkUpdatesOnStart", "0")])
    for kind in ("mods", "shaderpacks", "resourcepacks"):
        (data / "instances" / pid / kind).mkdir(parents=True)
    env = dict(os.environ, LOCALAPPDATA=str(local), BLOCKHARBOR_NATIVE_DIAGNOSTICS=str(diagnostics))
    timer = desktop.Deadline(150)
    process = subprocess.Popen([str(installed), "--data", str(data)], env=env)
    previous = desktop.NATIVE_HOST_CLASS
    desktop.NATIVE_HOST_CLASS = profile.window_class
    try:
        def registered():
            if process.poll() is not None:
                raise RuntimeError("Launcher exited before the native window registered")
            for handle in native.windows(process, native=True):
                if native.text(handle, kind=True) == profile.window_class and native.marker(handle):
                    return handle
        hwnd = timer.wait(registered, "Development host did not register", 55)
        helper = desktop.packaged_native_host(installed, local, directory=profile.data_directory)
        marker = native.marker(hwnd)
        base, token = desktop.owned_app_address(native, hwnd, marker, expected_executable=helper)
        opener = build_opener(ProxyHandler({}))

        def call(body=None):
            payload = json.dumps(body).encode() if body else None
            headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
            req = Request(base + ("api/action" if body else "api/state"), data=payload, headers=headers)
            with opener.open(req, timeout=10) as response:
                return json.load(response)

        def ready():
            state = call()
            assert state["buildId"] == os.environ["GITHUB_SHA"]
            return state["windowState"] == dict(pageOpened=True, attached=True, customChrome=True, shellKind="native")

        timer.wait(ready, "Real WebView2 page and native caption did not attach", 40)
        names = process_names(native, process)
        assert {"blockharborwindow.exe", "msedgewebview2.exe"} <= names
        assert not names.intersection({"msedge.exe", "chrome.exe", "brave.exe", "firefox.exe", "vivaldi.exe"})
        print("PASS: owned Development HWND and WebView2 renderer, no desktop browser", flush=True)

        def painted():
            shot = native.capture(hwnd, root / "window.png")
            return (shot["nativeHeaderPixels"]["upperRightPaleFraction"] < .1
                    and shot["nativeHeaderPixels"]["topDarkFraction"] > .85 and shot["blueChannelValues"] > 15)
        timer.wait(painted, "Header or content is blank or obscured", 12)
        timer.wait(lambda: links_match(links, 2), "Winter desktop/Start icons did not apply", 14)
        old = native.send(hwnd, 0x7f, 1)  # WM_GETICON, ICON_BIG
        assert old
        assert call({"action": "experiencePreferences", "scale": 100, "reducedMotion": False, "season": "autumn"})["ok"]
        timer.wait(lambda: native.send(hwnd, 0x7f, 1) not in (0, old), "Native icon did not change", 8)
        timer.wait(lambda: links_match(links, 4), "Autumn desktop/Start icons did not update", 14)
        for command in ("maximize", "maximize", "minimize"):
            assert call({"action": "windowControl", "marker": marker, "command": command})["ok"]
        assert native.user.IsIconic(hwnd)
        assert call({"action": "windowControl", "marker": marker, "command": "maximize"})["ok"]
        assert not native.user.IsIconic(hwnd)
        assert ready()
        native.send(hwnd, 0x10)
        assert process.wait(timeout=30) == 0
        print("PASS: colored native bar, live window and Shell icons, maximize, restore, minimize and close")
    finally:
        desktop.NATIVE_HOST_CLASS = previous
        desktop.kill_owned(process)
        stages = set()
        for log in diagnostics.glob("native-window-*.jsonl"):
            rows = [json.loads(line) for line in log.read_text().splitlines()]
            print("WebView2", [(r["stage"], r["hresult"], r["elapsedMs"]) for r in rows])
            stages.update(r["stage"] for r in rows)
    assert {"profile-validated", "settings-ready", "navigation-completed", "frame-color-updated"} <= stages
