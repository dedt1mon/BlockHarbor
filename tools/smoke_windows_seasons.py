"""Preview two real wizard windows only on a clean, disposable hosted runner.

Run after smoke_windows_development.py has verified the same installer and
removed its fixtures. The installed launcher runs with an isolated test profile.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile

if __package__:
    from . import smoke_windows_development as dev
    from .installer_artwork import SEASONS
    from .installer_localization import read_catalog
    from .smoke_windows_desktop import page
    from .verify_installer_languages import verify
else:
    import smoke_windows_development as dev
    from installer_artwork import SEASONS
    from installer_localization import read_catalog
    from smoke_windows_desktop import page
    from verify_installer_languages import verify

from launcher.version import VERSION


def palette_counts(raw, season):
    # The capture is top-down BGRA. Include the real primary-button hover
    # shades, since Windows might leave the cursor over the footer.
    shades = {"winter": ("77BEE8", "C0EAFF"), "spring": ("E79EBF", "FFD5E6")}
    background = bytes.fromhex(SEASONS[season]["background"])[::-1]
    accent = {bytes.fromhex(c)[::-1] for c in (SEASONS[season]["accent"], *shades[season])}
    return (sum(raw[i:i+3] == background for i in range(0, len(raw), 4)),
            sum(raw[i:i+3] in accent for i in range(0, len(raw), 4)))


def preview(native, setup, folder, season, *, removing):
    catalog = read_catalog(profile="development")["ru"]
    label = "uninstall" if removing else "install"
    if removing:
        command = subprocess.list2cmdline([str(folder / "Uninstall.exe")]) + " _?=" + str(folder)
        text = catalog["RemoveApp"]
    else:
        command = subprocess.list2cmdline([str(setup), "/LANG=ru"]) + " /D=" + str(folder)
        text = catalog["WelcomeBody"].splitlines()[0][:60]
    timer = dev.Deadline(70)
    process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        window = page(native, process, timer, text, 40)
        native.capture(window, folder.parent / (label + ".png"))
        _, _, raw = native.last_capture_pixels
        background, accent = palette_counts(raw, season)
        print(f"Windows {label} {season} pixels: background={background}, accent={accent}", flush=True)
        if background < 1000 or accent < 100:
            raise AssertionError("Visible wizard did not use the saved season")
        # Cancel on the first page. Never select a removal option.
        native.click(native.user.GetDlgItem(window, 2))
        if not removing:
            prompt = page(native, process, timer, catalog["CancelSetup"].splitlines()[0])
            native.click(native.user.GetDlgItem(prompt, 6))  # IDYES confirms setup cancellation.
        if process.wait(timeout=15) != 1:
            raise AssertionError("Wizard did not exit as a user cancellation")
    finally:
        dev.kill_owned(process)


def run(setup):
    local = dev.ensure_clean_host()
    temp = Path(os.environ["RUNNER_TEMP"]).resolve()
    artifacts = temp / "season-artifact"
    receipt = json.loads((artifacts / "windows-isolation.json").read_text(encoding="utf-8"))
    if (not __debug__ or setup.resolve().parent != artifacts
            or receipt.get("status") != "passed" or receipt.get("stage") != "owned-fixtures-removed"
            or receipt.get("buildId") != os.environ["GITHUB_SHA"] or receipt.get("version") != VERSION
            or (artifacts / "SHA256SUMS.txt").read_text(encoding="utf-8-sig").strip()
            != dev.release.digest(setup) + "  " + setup.name):
        raise RuntimeError("Expected the same Development setup already verified on this runner")
    verify(setup, profile="development")
    native = dev.Native()
    if not native.available():
        print("SKIP: No visible Windows desktop")
        return

    # Always choose a season different from both calendar auto and green.
    season = "winter" if datetime.now().month in (3, 4, 5) else "spring"
    data = local / dev.DEVELOPMENT.data_directory
    with tempfile.TemporaryDirectory(prefix="bh-wizard-", dir=temp) as directory:
        folder = Path(directory) / "Preview"
        ownership = dev.prepare_data(data)
        db = data / "settings.sqlite3"
        with closing(sqlite3.connect(db)) as connection, connection:
            connection.execute("INSERT INTO settings VALUES ('uiSeason', ?)", (season,))
        previous = dev.release.digest(db)
        try:
            preview(native, setup, folder, season, removing=False)
            if folder.exists() or dev.registered(dev.DEVELOPMENT):
                raise AssertionError("Preview copied application files before installation")
            dev.install(setup, folder)
            dev.verify_registration(dev.DEVELOPMENT, folder, VERSION)
            dev.verify_development_payload(folder / "BlockHarbor.exe", os.environ["GITHUB_SHA"])
            preview(native, setup, folder, season, removing=True)
            if __package__:
                from .smoke_native_development import verify as verify_native
            else:
                from smoke_native_development import verify as verify_native
            verify_native(native, folder / "BlockHarbor.exe", (dev.desktop_shortcut(dev.DEVELOPMENT),
                          dev.menu_shortcut(dev.DEVELOPMENT)), folder.parent)
        finally:
            dev.require_owned_data(data, ownership)
            if (folder / "Uninstall.exe").is_file():
                dev.verify_registration(dev.DEVELOPMENT, folder, VERSION)
                dev.uninstall_app(folder, dev.DEVELOPMENT)
            # Only remove the two known fixture files. Never recursively
            # delete any KnownFolder tree or pre-existing application state.
            marker = data / ownership[1]
            dev.require_owned_data(data, ownership)
            if set(data.iterdir()) != {db, marker} or db.is_symlink() or dev.release.digest(db) != previous:
                raise AssertionError("Wizard changed the owned settings fixture")
            db.unlink()
            marker.unlink()
            data.rmdir()
    dev.ensure_clean_host()
    print("PASS: both interactive wizards used the saved season without changing launcher data")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--setup", type=Path, required=True)
    run(parser.parse_args().setup)
