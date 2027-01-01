"""Preflight the stock 3.0.1 default install path with a staged 4.1.0 setup.

There is no public update discovery in this test. The actual old helper builds
the NSIS command. We reproduce its single restart via the original EXE path.
Run on a separate fresh Windows desktop with WebView2, legacy301 and dist410.
"""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import runpy
import sqlite3
import subprocess
import sys
import time
import winreg

if (sys.argv[1:] or os.name != "nt" or sys.maxsize <= 2**32 or not __debug__
        or os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("GITHUB_REPOSITORY") != "dedt1mon/BlockHarbor"
        or os.environ.get("BH_RUNNER") != "github-hosted"):
    raise SystemExit("Requires a clean x64 GitHub-hosted Windows runner and assertions enabled")

ROOT = Path(os.environ["RUNNER_TEMP"])
LOCAL = Path(os.environ["LOCALAPPDATA"])
SOURCE = LOCAL / "BlockHarbor"
DATA = LOCAL / "BlockHarbor-4"
BACKUPS = LOCAL / "BlockHarbor-4-Backups"
OLD = LOCAL / "Programs" / "BlockHarbor" / "BlockHarbor.exe"
NEW = LOCAL / "Programs" / "DedTimon" / "BlockHarbor" / "BlockHarbor.exe"
OLD_REG = r"Software\BlockHarbor"
NEW_REG = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\DedTimon.BlockHarbor.V4"
STOCK = ROOT / "BlockHarbor-Setup-3.0.1.exe"
SETUP = ROOT / "dist410" / "BlockHarbor-Setup-4.1.0.exe"
STOCK_SHA = "f8ef2e8706014ef8da0201f731a57d2415bdcc71fd272a5896374c00715edb87"
OLD_SHA = "09ef471857b4dbb5faed29e0af995900e6600c381808d4c275568284820381a7"
NEW_SHA = "97b274db1554ecfc1949c4b483fc2ff5661a5c7b56eea61c5d53137f6ed97447"
DB = "settings.sqlite3"
PROFILES = {
    "d0123456789abcdef0123456789abcde": ("Сборка 1", "1.20.1", "fabric"),
    "c0123456789abcdef0123456789abcde": ("Сборка 2", "1.21.1", "vanilla"),
}
ACTIVE = next(iter(PROFILES))


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def install_stock():
    assert LOCAL.is_absolute() and ROOT.is_absolute()
    for path in (SOURCE, DATA, BACKUPS, OLD.parent, NEW.parent, LOCAL / "Programs/BlockHarbor 4"):
        assert not path.exists(), path
    for name in (OLD_REG, NEW_REG):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, name):
                raise AssertionError("Runner already has BlockHarbor registered")
        except FileNotFoundError:
            pass
    spec = json.loads(Path(".release/v4.1.0.json").read_bytes())[SETUP.name]
    assert SETUP.stat().st_size == spec["size"] and digest(SETUP) == spec["sha256"]
    print("Verified staged setup", spec["sha256"], flush=True)
    if not STOCK.exists():
        subprocess.run(["curl.exe", "--fail", "--silent", "--show-error", "--location",
                        "--retry", "4", "--proto", "=https", "--proto-redir", "=https",
                        "-o", str(STOCK),
                        "https://github.com/dedt1mon/BlockHarbor/releases/download/v3.0.1/" + STOCK.name],
                       check=True, timeout=185)
    assert digest(STOCK) == STOCK_SHA
    subprocess.run([str(STOCK), "/S"], timeout=145, check=True)
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, OLD_REG) as key:
        installed = Path(winreg.QueryValueEx(key, "InstallLocation")[0])
    assert installed == OLD.parent, (installed, OLD.parent)
    assert OLD.stat().st_size == 119_996_855 and digest(OLD) == OLD_SHA
    assert not NEW.parent.exists()
    print("PASS stock 3.0.1 setup, default registry path and launcher SHA-256", OLD, flush=True)


def seed():
    SOURCE.mkdir(exist_ok=True)
    assert not (SOURCE / DB).exists()
    fixture = Path("core/src/manager/migration/tests.rs").read_text(encoding="utf-8").split("fn old_store(")[1]
    schema = fixture.split('db.execute_batch("')[1].split('").unwrap()')[0]
    with contextlib.closing(sqlite3.connect(SOURCE / DB)) as db:
        db.executescript(schema)
        db.execute("UPDATE settings SET value='1' WHERE key='autoUpdate'")
        db.execute("INSERT INTO settings VALUES ('active',?)", [ACTIVE])
        db.executemany("INSERT INTO profiles VALUES (?,?,?,?)", [(k, *v) for k, v in PROFILES.items()])
        db.commit()
    files = {}
    for ident in PROFILES:
        paths = ["saves/Остров/level.dat", "saves/Остров/region/r.-1.0.mca", "options.txt",
                 "config/a.toml", "screenshots/test.png", "resourcepacks/example.zip"]
        if ident == ACTIVE:
            paths.append("mods/m.jar")
        for suffix in paths:
            rel = Path("instances") / ident / suffix
            path = SOURCE / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes((ident + " " + suffix).encode())
            files[rel] = digest(path)
    return digest(SOURCE / DB), files


def upgrade():
    sys.path.insert(0, str(Path("legacy301").resolve()))
    from launcher.update_helper import _installer_command
    cmd = _installer_command(SETUP, OLD, True)
    assert cmd.endswith(" /S /AUTOUPDATE /D=" + str(OLD.parent))
    backup = SOURCE / "updates/rollback/BlockHarbor-3.0.1.exe"
    siblings = {p: digest(p) for p in OLD.parent.iterdir() if p != OLD and p.is_file()}
    proc = subprocess.run(cmd, cwd=SETUP.parent, timeout=180, close_fds=True)
    print("Setup exit", proc.returncode, "backup", backup.exists(), "target", NEW.exists(), flush=True)
    assert proc.returncode == 0
    assert digest(backup) == OLD_SHA and digest(OLD) != OLD_SHA
    assert all(digest(path) == expected for path, expected in siblings.items())
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, NEW_REG) as key:
        assert winreg.QueryValueEx(key, "DisplayVersion")[0] == "4.1.0"
        assert winreg.QueryValueEx(key, "DisplayName")[0] == "BlockHarbor"
        assert Path(winreg.QueryValueEx(key, "InstallLocation")[0]) == NEW.parent
    assert (NEW.parent / "Uninstall.exe").is_file()
    assert (NEW.parent / "install-v4.id").read_bytes() == b"dev.dedtimon.blockharbor.v4/install/1\n"
    assert digest(NEW) == NEW_SHA
    print("PASS separate installation, legacy backup and 4.1.0 binary", NEW, flush=True)


def verify_migration(original, files):
    for _ in range(180):
        if (DATA / DB).exists():
            try:
                with contextlib.closing(sqlite3.connect((DATA / DB).as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
                    prefs = dict(db.execute("SELECT key,value FROM settings"))
                    if "bh4:stable3x:imported:v1" in prefs:
                        profiles = {r[0]: r[1:] for r in db.execute("SELECT id,name,version,loader FROM profiles")}
                        assert db.execute("PRAGMA quick_check").fetchone() == ("ok",)
                        break
            except sqlite3.Error:
                pass
        time.sleep(.5)
    else:
        raise TimeoutError("Missing 3.0.1 migration marker after restart via legacy path")
    assert profiles == PROFILES and prefs["active"] == ACTIVE
    assert prefs["uiSeason"] == "winter" and "Fox_01" in prefs["bh4:player"] and "4096" in prefs["bh4:player"]
    assert digest(SOURCE / DB) == original and BACKUPS.is_dir()
    for rel, expected in files.items():
        assert digest(SOURCE / rel) == digest(DATA / rel) == expected, rel
    print("PASS two profiles, worlds, regions, options, mods, configs, resource packs, screenshots,"
          " player, memory, season and source integrity", flush=True)


if __name__ == "__main__":
    # Reuse the runner's strict visible-window check (title, PID and exact path)
    # without invoking either its update discovery or its installer scenario.
    desktop = runpy.run_path(".release/auto-4.1.0.py")["desktop"]
    install_stock()
    original, files = seed()
    upgrade()
    subprocess.run([str(OLD), "--data", str(SOURCE)], cwd=OLD.parent, timeout=25, check=True)
    with desktop(NEW, "4.1.0"):
        verify_migration(original, files)
        time.sleep(2)
    print("PASS stock installed 3.0.1 -> staged 4.1.0 via old launch path, visible desktop and normal exit", flush=True)
