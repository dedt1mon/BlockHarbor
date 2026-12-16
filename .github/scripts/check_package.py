"""Check the Go components in a real Windows package, including the uninstaller."""
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from windows_payload import inspect_payload


def sha(data):
    return hashlib.sha256(data).hexdigest()


def extract(source, name):
    raw = subprocess.check_output(["7z", "e", "-so", "-r", source, name], timeout=120)
    if not raw.startswith(b"MZ"):
        raise ValueError("Missing Windows component " + name)
    return raw


def verify(setup, portable, checker, report):
    result = {"setupSha256": sha(setup.read_bytes()), "components": {}}
    print("Installer SHA256", result["setupSha256"], flush=True)
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        app = extract(setup, "BlockHarbor.exe")
        if app != portable.read_bytes():
            raise ValueError("Packaged launcher differs from portable build")
        overlay = inspect_payload(app)
        with zipfile.ZipFile(io.BytesIO(app[overlay.start:overlay.footer])) as archive:
            if archive.testzip() is not None or archive.namelist().count("runtime/BlockHarborWindow.exe") != 1:
                raise ValueError("Invalid launcher payload")
            window = archive.read("runtime/BlockHarborWindow.exe")
        uninstaller = root / "Uninstall.exe"
        uninstaller.write_bytes(extract(setup, "Uninstall.exe"))
        cleanup = extract(uninstaller, "BlockHarborDataCleanup.exe")
        for name, data in (("BlockHarbor.exe", app), ("BlockHarborWindow.exe", window),
                           ("BlockHarborDataCleanup.exe", cleanup)):
            target = root / name
            target.write_bytes(data)
            meta = subprocess.check_output(["go", "version", "-m", name], cwd=root, timeout=60).decode()
            version = meta.splitlines()[0].split()[-1]
            check = subprocess.run([checker, "-mode", "binary", name], cwd=root, timeout=180,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            log = check.stdout.decode("utf-8", errors="replace")
            ok = (version == "go1.27.5" and "GOOS=windows" in meta and "GOARCH=amd64" in meta
                  and check.returncode == 0)
            details = dict(sha256=sha(data), goVersion=version, govulncheckExit=check.returncode,
                           passed=ok, buildInfo=meta, govulncheck=log)
            result["components"][name] = details
            print(name, version, details["sha256"], "govulncheck exit", check.returncode, log, flush=True)
    result["passed"] = all(v["passed"] for v in result["components"].values())
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps(result, indent=2), encoding="utf-8")
    if not result["passed"]:
        raise SystemExit("Packaged Go component verification failed")


if __name__ == "__main__":
    verify(*(Path(arg).resolve() for arg in sys.argv[1:]))
