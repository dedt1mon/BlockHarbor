"""Windows CI only. Upgrade the published 2.7.14 payload to the same-version audit candidate."""
import argparse
import gzip
import os
from pathlib import Path
import re
import secrets
import struct
import sys
import tempfile

sys.path.insert(0, str(Path.cwd() / "tools"))
import smoke_windows_release as smoke
from smoke_windows_desktop import full_uninstall_root_stamp, known_local_app_data

VERSION = "2.7.14"
PUBLIC_APP = "5f15905e8cfab2064c316ddea9cb8606c0ddae14c40eb434cb353b4a348dbd8c"


def public_installer(target):
    # Use the existing bounded downloader and redirects policy in this process.
    # Hash and size match the public tag's asset and its independently extracted app.
    smoke.PREVIOUS_VERSION = VERSION
    smoke.PREVIOUS_SETUP_BYTES = 81_406_413
    smoke.PREVIOUS_SETUP_SHA256 = "05d0bb37640c00f9ebffb3d586e68e0ee826d8e126c666746a81692a5f6b19c9"
    smoke.PREVIOUS_SETUP_URL = (
        "https://github.com/dedt1mon/BlockHarbor/releases/download/v2.7.14/BlockHarbor-Setup-2.7.14.exe")
    return smoke.download_previous_setup(target)


def seed(installed, root, data, shutdowns):
    with smoke.upgrade_runtime(installed, root / "before", data, VERSION, shutdowns=shutdowns) as call:
        for name, game in (("До обновления", "1.20.1"), ("Test 2", "1.21.1")):
            call("api/action", dict(action="create", name=name, version=game,
                                    loader="vanilla", allowWithoutSteam=True))
        call("api/action", dict(action="settings", mode="direct", memory="6144",
                                clientId="00000000-0000-4000-8000-000000000001",
                                steamAutoStart=False, skinSharingEnabled=False))
        call("api/action", dict(action="settings", language="de"))
        profiles = call("api/state")["profiles"]
    assert len(profiles) == 2 and len({p["id"] for p in profiles}) == 2
    files = []
    for index, profile in enumerate(profiles):
        assert re.fullmatch("[0-9a-f]{32}", profile["id"])
        world = f"Мир {index + 1}"
        name = world.encode()
        nbt = b"\x0a\0\0\x0a\0\x04Data\x08\0\x09LevelName" + struct.pack(">H", len(name)) + name + b"\0\0"
        for suffix, raw in {
            f"saves/{world}/level.dat": gzip.compress(nbt, mtime=0),
            f"saves/{world}/data/upgrade.fixture": name,
            "options.txt": f"renderDistance:{12 + index}\nlang:ru_ru\n".encode(),
        }.items():
            relative = f"instances/{profile['id']}/{suffix}"
            path = data / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
            files.append(relative)
    before = smoke.upgrade_state(data, files)
    assert len(before["profiles"]) == 2 and before["settings"]["language"] == "de"
    return before


def verify(setup, portable, output):
    if not __debug__:
        raise RuntimeError("Verification requires Python assertions")
    smoke.ensure_ci()
    parent = known_local_app_data()
    data = parent / "BlockHarbor"
    if os.path.lexists(data):
        raise RuntimeError("This check requires an empty CI user profile")
    report = dict(status="failed", targetVersion=VERSION, completedStages=[], runtimeShutdowns=[],
                  targetSetup=smoke.digest(setup), targetApp=smoke.digest(portable))
    assert report["targetApp"] != PUBLIC_APP
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="bh-audit-", dir=parent) as temporary:
        root = Path(temporary)
        folder = root / "Проверка обновления"
        installed = folder / "BlockHarbor.exe"
        previous = root / "public-setup.exe"
        smoke.upgrade_checkpoint(output, report, "download-public")
        report["previous"] = public_installer(previous)
        smoke.upgrade_checkpoint(output, report, "install-public")
        smoke.verify_previous_setup(previous)
        smoke.install(previous, folder)
        smoke.check_registry(folder, VERSION)
        report["previousApp"] = smoke.digest(installed)
        assert report["previousApp"] == PUBLIC_APP
        # Exercise the actual NSIS KnownFolder rather than an unrelated test directory.
        smoke.prepare_upgrade_data(data)
        stamp = full_uninstall_root_stamp(data)
        marker = data / ("test-" + secrets.token_hex(16))
        token = secrets.token_bytes(32)
        marker.write_bytes(token)
        try:
            smoke.upgrade_checkpoint(output, report, "seed-public")
            before = seed(installed, root, data, report["runtimeShutdowns"])
            smoke.upgrade_checkpoint(output, report, "update-install", files=before["files"],
                                     settingKeys=sorted(before["settings"]))
            smoke.install(setup, folder, upgrade=True)
            smoke.check_registry(folder, VERSION)
            assert smoke.digest(installed) == report["targetApp"]
            smoke.verify_upgrade_state(data, before)
            smoke.upgrade_checkpoint(output, report, "restart-candidate")
            with smoke.upgrade_runtime(installed, root / "after", data, VERSION,
                                       shutdowns=report["runtimeShutdowns"]) as call:
                state = call("api/state")
                assert state["language"] == "de" and state["mode"] == "direct"
                assert state["memory"] == 6144 and not state["skinSharingEnabled"]
            smoke.verify_upgrade_state(data, before)
            smoke.upgrade_checkpoint(output, report, "app-only-uninstall")
            smoke.uninstall_owned(folder / "Uninstall.exe", folder)
            assert not installed.exists()
            smoke.verify_upgrade_state(data, before)
        finally:
            if (full_uninstall_root_stamp(data) != stamp or marker.is_symlink()
                    or marker.read_bytes() != token):
                raise RuntimeError("Refusing cleanup after test folder identity changed")
            data.rename(root / "owned-fixtures")
    smoke.upgrade_checkpoint(output, report, "complete", status="passed",
                             buildsPreserved=2, worldsPreserved=2, userFilesPreserved=6)
    print("PASS public 2.7.14 -> audit 2.7.14, two builds, two worlds, settings and restart")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for name in ("setup", "portable", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    verify(args.setup.resolve(), args.portable.resolve(), args.output.resolve())
