"""Test automatic restart on a fresh Windows runner without starting the child.

RestartTest.exe is built from 4.0.6 with the running version set to 4.0.5.
Only the first process uses that test binary. The target is the real, signed
4.0.6 release. Stage both files and verify their hashes before running.
With --live the staged package only identifies the expected slot. The
launcher must discover, download and install the public update on its own.
"""
import argparse
import hashlib
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import time
from types import SimpleNamespace
import zipfile


def expected_slot(package, spec, version):
    # Derive the expected slot from the reviewed package, independently of
    # the update journal written by the launcher. ZipFile skips the prefix.
    assert package.stat().st_size == spec["size"]
    with package.open("rb") as stream:
        assert hashlib.file_digest(stream, "sha256").hexdigest() == spec["sha256"]
    with zipfile.ZipFile(package) as archive:
        raw = archive.read("release.json")
    assert json.loads(raw)["version"] == version
    return {"version": version, "id": hashlib.sha256(raw).hexdigest()}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    live = parser.parse_args().live
    here = Path(__file__).resolve().parent
    # Reuse the hosted-runner guard, stock archive pin, fixtures, Win32
    # window/EXE validation and strict journal checks from the legacy test.
    a = SimpleNamespace(**runpy.run_path(str(here / "auto-4.0.6.py")))
    assert not a.CHAIN and (a.OLD, a.NEW) == ("4.0.5", "4.0.6")
    assert a.LOCAL.is_absolute() and a.ROOT.is_absolute()
    assert not any(p.exists() for p in (a.DATA, a.PORTABLE, a.LOCAL / "BlockHarbor",
                                        a.LOCAL / "Programs" / "BlockHarbor 4"))
    dist = a.ROOT / "dist406"
    test = dist / "RestartTest.exe"
    test_sha = a.digest(test)
    fixture = json.loads((here / "restart-4.0.6.json").read_bytes())["RestartTest.z"]
    assert test_sha == fixture["exe_sha256"]
    assert test_sha not in (a.ORIGINAL, a.EXPECTED)
    package = dist / "BlockHarbor-4.0.6.bhupdate"
    spec = json.loads((here / "v4.0.6.json").read_bytes())[package.name]
    target = expected_slot(package, spec, a.NEW)

    base = a.fetch_base()
    shutil.copyfile(test, base)
    assert a.digest(base) == test_sha
    a.seed()
    assert not a.UPDATES.exists()
    if live:
        # Remove the temporary reference copy from this disposable runner
        # before starting the launcher. Do not seed the updater or its cache.
        package.unlink()
        assert not a.INBOX.parent.exists() and not package.exists()
        print("Public GitHub Releases test, no inbox or local package", flush=True)
    else:
        a.INBOX.parent.mkdir(parents=True)
        shutil.copyfile(package, a.INBOX)
        assert a.digest(a.INBOX) == spec["sha256"]

    # This is the only launcher invocation. In particular, do not use the
    # desktop context manager here, since it sends WM_CLOSE on teardown.
    with subprocess.Popen([str(base)], cwd=a.BASE) as first:
        try:
            print("Waiting for automatic shutdown, PID", first.pid, "SHA-256", test_sha, flush=True)
            # Allow another five-minute poll if the CDN still serves 4.0.5.
            code = first.wait(timeout=690 if live else 150)
            assert code == 0, f"Unexpected launcher exit code {code}"
            if live:
                assert not a.INBOX.parent.exists()
        finally:
            if first.poll() is None:
                first.kill()  # Test failure only. Never start a replacement.

    child = a.verify_inventory(a.UPDATES / "versions" / target["id"], a.NEW, a.EXPECTED)
    # Attach to the window already launched by the product. Only this new
    # window receives WM_CLOSE after the acknowledgement and stability checks.
    with a.desktop(child, a.NEW):
        a.wait_ack(target, a.BASE_SLOT)
        time.sleep(3)
        a.wait_ack(target, a.BASE_SLOT)
    a.wait_ack(target, a.BASE_SLOT)
    a.verify_player()
    assert a.digest(base) == test_sha
    if live:
        assert not a.INBOX.parent.exists()
        print("PASS public automatic update without an inbox", flush=True)
    print("PASS single launch, unattended exit and restart into signed 4.0.6,"
          " visible window acknowledged, previous slot and player data retained", flush=True)


if __name__ == "__main__":
    main()
