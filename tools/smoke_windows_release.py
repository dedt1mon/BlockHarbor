"""Real installer/packaged application smoke test on an ephemeral Windows CI runner."""
import argparse
from contextlib import closing, contextmanager
import ctypes
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import stat
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path, PurePosixPath
from urllib.request import Request, ProxyHandler, HTTPRedirectHandler, build_opener
from urllib.parse import urlsplit
from urllib.error import HTTPError
from zipfile import ZipFile

if __package__:
    from .installer_diagnostics import DIAGNOSTIC_EXIT_CODES
    from .windows_payload import read_payload
    from .windows_signing import Signer
    from .public_steam_policy import verify_public_runtime
    from .product_identity import read_packaged_identity, read_packaged_version
else:
    from installer_diagnostics import DIAGNOSTIC_EXIT_CODES
    from windows_payload import read_payload
    from windows_signing import Signer
    from public_steam_policy import verify_public_runtime
    from product_identity import read_packaged_identity, read_packaged_version

APP_REG = r"Software\BlockHarbor"
UNINSTALL_REG = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\BlockHarbor"
DEVELOPMENT_ARCHIVE = "source/BlockHarbor-development.zip"
DEVELOPMENT_ROOTS = frozenset({"docs", "tests", "tools", "bridge", "community-registry"})
DEVELOPMENT_SUBTREES = frozenset({("java", "execution_mod_agent"), ("java", "execution_config_agent"),
                                  ("java", "execution_world_agent"), ("java", "execution_datapack_agent"),
                                  ("java", "execution_datapack_discovery"), ("java", "execution_resource_reload"),
                                  ("java", "execution_script_agent"), ("java", "execution_selected_configs"),
                                  ("java", "world_join_agent"), ("java", "tcp_world_agent"),
                                  ("java", "vanilla_lan"), ("java", "vanilla_skin"), ("java", "csl_26")})
REQUIRED_DEVELOPMENT = frozenset({
    "tests/test_preparation_paths.py", "tools/smoke_multilaunch.py",
    "tools/smoke_neoforge_download.py", "tools/smoke_neoforge_install.py",
})
PREVIOUS_VERSION = "3.0.0"
PREVIOUS_SETUP_URL = "https://github.com/dedt1mon/BlockHarbor/releases/download/v3.0.0/BlockHarbor-Setup-3.0.0.exe"
PREVIOUS_SETUP_BYTES = 114123229
PREVIOUS_SETUP_SHA256 = "a273a5bc91c76ffb904ec8bedc2b8f68b053c54d86953b1cbcb6e08b9570edfd"
MAX_PREVIOUS_SETUP_BYTES = 256 * 1024**2
PREVIOUS_DOWNLOAD_SECONDS = 180
UPGRADE_SETTINGS = ("mode", "clientId", "memory", "steamAutoStart", "skinSharingEnabled",
                    "autoUpdate", "checkUpdatesOnStart", "language")


def verify_packaged_steam_policy(installed, names):
    identity = read_packaged_identity(installed)
    # Historical stable payloads may predate both identity metadata and the
    # current version module shape. They retain the closed default policy;
    # only a build with a full ID can request the candidate's exact allowance.
    version = read_packaged_version(installed) if identity.build_id else None
    return verify_public_runtime(names, profile=identity.profile.name, identity=identity, version=version)


def ensure_ci():
    if (sys.platform != "win32" or os.getenv("GITHUB_ACTIONS") != "true"
            or os.getenv("RUNNER_ENVIRONMENT") != "github-hosted"
            or os.getenv("GITHUB_REPOSITORY") != "dedt1mon/BlockHarbor"):
        raise RuntimeError("Run only on a clean official hosted Windows runner")
    import winreg

    for key in (APP_REG, UNINSTALL_REG):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0,
                                winreg.KEY_READ | winreg.KEY_WOW64_64KEY):
                raise RuntimeError("Existing install: refuse to change a real installation")
        except FileNotFoundError:
            pass


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def install(setup, folder, *, upgrade=False, language=None):
    command = subprocess.list2cmdline([str(setup), "/S"] + (["/AUTOUPDATE"] if upgrade else [])
                                     + (["/LANG=" + language] if language else []))
    # NSIS requires /D to be last and its value unquoted even if it has spaces.
    subprocess.run(command + " /D=" + str(folder), check=True, timeout=150, stderr=subprocess.PIPE)


def uninstall_owned(uninstaller, folder):
    """Wait for the actual uninstaller of this smoke's temporary installation."""
    # Without _?=, NSIS copies itself to TEMP and the parent exits before the
    # removal/registry cleanup. Its exit code is not the uninstall result.
    # _?= must be last and unquoted, including when this Unicode path has spaces.
    command = subprocess.list2cmdline([str(uninstaller), "/S"]) + " _?=" + str(folder)
    subprocess.run(command, check=True, timeout=90)
    ensure_ci()


def verify_previous_setup(path):
    """Only the pinned official release may enter the native upgrade gate."""
    path = Path(path)
    stamp = path.lstat()
    if (not stat.S_ISREG(stamp.st_mode) or path.is_symlink()
            or getattr(stamp, "st_file_attributes", 0) & 0x400
            or not 0 < stamp.st_size <= MAX_PREVIOUS_SETUP_BYTES):
        raise ValueError("Previous installer must be a bounded regular file")
    if stamp.st_size != PREVIOUS_SETUP_BYTES or digest(path) != PREVIOUS_SETUP_SHA256:
        raise ValueError("Previous installer failed pinned size or SHA-256 verification")
    after = path.lstat()
    if (stamp.st_dev, stamp.st_ino, stamp.st_size, stamp.st_mtime_ns) != (
            after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
        raise ValueError("Previous installer changed while it was verified")
    return {"version": PREVIOUS_VERSION, "sha256": PREVIOUS_SETUP_SHA256, "bytes": stamp.st_size}


def _previous_download_url(url):
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or parsed.username is not None or parsed.password is not None
            or parsed.port not in (None, 443)
            or parsed.hostname not in {"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"}):
        raise ValueError("Previous installer download left the approved HTTPS release hosts")


class PreviousReleaseRedirects(HTTPRedirectHandler):
    max_redirections = 5

    def redirect_request(self, request, response, code, message, headers, newurl):
        _previous_download_url(newurl)
        return super().redirect_request(request, response, code, message, headers, newurl)


def download_previous_setup(path):
    """Bounded HTTPS transfer; partial or unverified bytes are never executed."""
    path = Path(path)
    if os.path.lexists(path):
        raise ValueError("Refusing to replace an existing previous installer")
    path.parent.mkdir(parents=True, exist_ok=True)
    _previous_download_url(PREVIOUS_SETUP_URL)
    opener = build_opener(PreviousReleaseRedirects())
    request = Request(PREVIOUS_SETUP_URL, headers={"User-Agent": "BlockHarbor-release-validation", "Accept": "application/octet-stream"})
    deadline = time.monotonic() + PREVIOUS_DOWNLOAD_SECONDS
    created = False
    try:
        with opener.open(request, timeout=30) as response:
            _previous_download_url(response.geturl())
            if response.status != 200:
                raise ValueError("Previous installer download did not return HTTP 200")
            declared = response.headers.get("Content-Length")
            declared = int(declared) if declared is not None else None
            if declared is not None and not 0 < declared <= MAX_PREVIOUS_SETUP_BYTES:
                raise ValueError("Previous installer download exceeds the size limit")
            with path.open("xb") as output:
                created = True
                count = 0
                while True:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Previous installer download exceeded its deadline")
                    chunk = response.read1(1024 * 1024)
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Previous installer download exceeded its deadline")
                    if not chunk:
                        break
                    count += len(chunk)
                    if count > MAX_PREVIOUS_SETUP_BYTES:
                        raise ValueError("Previous installer download exceeds the size limit")
                    output.write(chunk)
            if declared is not None and count != declared:
                raise ValueError("Previous installer download was truncated")
        return verify_previous_setup(path)
    except Exception as error:
        if created:
            path.unlink(missing_ok=True)
        # HTTP exception strings can contain temporary signed release URLs.
        if isinstance(error, (ValueError, TimeoutError)):
            raise
        raise RuntimeError("Previous installer download failed: " + type(error).__name__) from None


def exclusive_launcher_error(installed):
    """Probe a fixture file with exactly the sharing mode used by NSIS."""
    if sys.platform != "win32":
        raise RuntimeError("The owned runtime release probe requires Windows")
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True, winmode=0x800)
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                  ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    handle = kernel.CreateFileW(str(installed), 0x80000000, 0, None, 3, 0, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        return ctypes.get_last_error()
    if not kernel.CloseHandle(handle):
        raise ctypes.WinError(ctypes.get_last_error())
    return None


def wait_for_owned_launcher_release(installed, receipt, *, timeout=15):
    """Wait only for our terminated fixture's file handles, never retry setup."""
    started = time.monotonic()
    receipt.update(status="waiting", attempts=0, elapsedSeconds=0, alreadyFree=False,
                   win32Errors=[], finalWin32Error=None)
    while True:
        receipt["attempts"] += 1
        try:
            error = exclusive_launcher_error(installed)
        except BaseException as error:
            receipt.update(status="failed", elapsedSeconds=round(time.monotonic() - started, 3),
                           finalWin32Error=getattr(error, "winerror", None),
                           errorType=type(error).__name__, error=str(error))
            raise
        elapsed = time.monotonic() - started
        receipt["elapsedSeconds"] = round(elapsed, 3)
        receipt["finalWin32Error"] = 0 if error is None else error
        if error is None:
            receipt.update(status="passed", alreadyFree=receipt["attempts"] == 1)
            return
        receipt["win32Errors"].append(error)
        # Only sharing/lock violations can mean delayed release by an owner.
        # Missing files, permissions and all other errors are immediate failures.
        if error not in (32, 33) or elapsed >= timeout:
            receipt["status"] = "failed"
            raise RuntimeError(f"Owned runtime EXE release probe failed: Win32 error {error}; "
                               f"{receipt['attempts']} attempts in {elapsed:.3f}s")
        time.sleep(min(0.1, timeout - elapsed))


def wait_for_installer_readiness(installed, receipt, *, timeout=15):
    """Observe the fresh fixture's NSIS busy guards before one setup invocation.

    The read-only probe never removes sessions or terminates their owners. It
    cannot eliminate a later race; NSIS remains the final authority and is never
    retried if its own protected probe rejects the update.
    """
    started = time.monotonic()
    receipt.update(status="waiting", attempts=0, elapsedSeconds=0, alreadyFree=False,
                   filesProbed=0, activationLocks=0, win32Errors=[], finalWin32Error=None,
                   lastProbeKind=None, lastProbePath=None)
    try:
        if __package__:
            from .smoke_windows_desktop import known_local_app_data
        else:
            from smoke_windows_desktop import known_local_app_data
        # NSIS uses the current KnownFolder, not the child's redirected
        # LOCALAPPDATA environment used by our isolated runtime fixtures.
        data = known_local_app_data() / "BlockHarbor"
        while True:
            receipt["attempts"] += 1
            paths = [("launcher-executable", installed)]
            for lock in data.glob("activation-*/.session/owner.lock"):
                if len(paths) >= 257:
                    raise RuntimeError("Installer readiness exceeded 256 activation locks")
                paths.append(("activation-owner-lock", lock))
            receipt["activationLocks"] = len(paths) - 1
            error = None
            for kind, path in paths:
                receipt.update(lastProbeKind=kind, lastProbePath=str(path))
                receipt["filesProbed"] += 1
                error = exclusive_launcher_error(path)
                if error is not None:
                    break
            elapsed = time.monotonic() - started
            receipt.update(elapsedSeconds=round(elapsed, 3),
                           finalWin32Error=0 if error is None else error)
            if error is None:
                receipt.update(status="passed", alreadyFree=receipt["attempts"] == 1)
                return
            receipt["win32Errors"].append(error)
            if error not in (32, 33) or elapsed >= timeout:
                raise RuntimeError(f"Installer readiness failed for {receipt['lastProbeKind']}: "
                                   f"Win32 error {error}; {receipt['attempts']} attempts in {elapsed:.3f}s")
            time.sleep(min(0.1, timeout - elapsed))
    except BaseException as error:
        receipt.update(status="failed", elapsedSeconds=round(time.monotonic() - started, 3),
                       errorType=type(error).__name__, error=str(error))
        if getattr(error, "winerror", None) is not None:
            receipt["finalWin32Error"] = error.winerror
        raise


def stop_upgrade_runtime(process, installed, receipt):
    receipt.update(status="stopping", ownedBootstrapPid=process.pid, taskkillExitCode=None,
                   bootstrapExitCode=None, processHandleClosed=False,
                   exclusiveProbe={"status": "not-run"})
    try:
        if process.poll() is None:
            result = subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], timeout=15,
                                    check=False, stdout=subprocess.DEVNULL)
            receipt["taskkillExitCode"] = result.returncode
        receipt["bootstrapExitCode"] = process.wait(timeout=20)
        # CPython's Windows Popen retains its process Handle after wait(). Close
        # our handle before probing, rather than depend on generator/GC lifetime.
        # Handle.Close() is idempotent, so Popen's later destructor remains safe.
        process._handle.Close()
        receipt["processHandleClosed"] = True
        if receipt["taskkillExitCode"] not in (None, 0):
            raise RuntimeError(f"Owned runtime tree termination failed: taskkill exit code "
                               f"{receipt['taskkillExitCode']}; child shutdown is not confirmed")
        wait_for_owned_launcher_release(installed, receipt["exclusiveProbe"])
        receipt["status"] = "passed"
    except BaseException as error:
        receipt.update(status="failed", errorType=type(error).__name__, error=str(error))
        raise


def write_upgrade_report(output, report):
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def upgrade_checkpoint(output, report, stage, **values):
    if report.get("stage") is not None:
        report["completedStages"].append(report["stage"])
    report.update(stage=stage, **values)
    write_upgrade_report(output, report)


def _installer_guard(stderr):
    """Accept only the audit installer's single, bounded native-error marker."""
    if not isinstance(stderr, bytes) or not 0 < len(stderr) <= 64:
        return None
    match = re.fullmatch(
        rb"BH_INSTALLER_GUARD/1\|(launcher-open|launcher-close|activation-open|activation-close)"
        rb"\|(0|[1-9][0-9]{0,9})(?:\r?\n)?", stderr)
    if match is None or int(match[2]) > 0xffffffff:
        return None
    return {"guard": match[1].decode("ascii"), "win32Error": int(match[2])}


def record_upgrade_failure(report, error):
    report.update(status="failed", errorType=type(error).__name__, error=str(error),
                  setupExitCode=None, diagnosticGuard=None,
                  nativeGuard={"status": "not-recorded", "guard": None, "win32Error": None})
    if isinstance(error, subprocess.CalledProcessError):
        report.update(error=f"Native installer command returned exit code {error.returncode}",
                      setupExitCode=error.returncode,
                      diagnosticGuard=DIAGNOSTIC_EXIT_CODES.get(error.returncode))
        if report["diagnosticGuard"] == "launcher-busy":
            native = _installer_guard(error.stderr)
            if native is not None:
                report["nativeGuard"] = {"status": "recorded", **native}
                # Do not log arbitrary captured stderr, paths or payloads.
                print(f"BH_INSTALLER_GUARD/1|{native['guard']}|{native['win32Error']}",
                      file=sys.stderr, flush=True)


@contextmanager
def upgrade_runtime(installed, local, data, version, *, shutdowns=None, on_shutdown=None):
    """Start each real packaged release against one shared, isolated data root."""
    local.mkdir()
    environment = dict(os.environ, LOCALAPPDATA=str(local))
    windows = Path(os.environ["SystemRoot"])
    environment["PATH"] = os.pathsep.join((str(windows / "System32"), str(windows)))
    for variable in ("JAVA_HOME", "JDK_HOME", "PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP",
                     "VIRTUAL_ENV", "CONDA_PREFIX", "GOROOT", "GOPATH"):
        environment.pop(variable, None)
    process = subprocess.Popen([str(installed), "--no-browser", "--data", str(data)], env=environment)
    try:
        log = local / "BlockHarbor" / "logs" / "startup.log"
        deadline = time.monotonic() + 90
        match = None
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError("Upgrade fixture runtime exited before its local API was ready")
            if log.is_file():
                match = re.search(r"(http://127\.0\.0\.1:\d+/)\#([A-Za-z0-9_-]{32,128})",
                                  log.read_text(encoding="utf-8", errors="replace"))
                if match:
                    break
            time.sleep(0.25)
        if not match:
            raise RuntimeError("Upgrade fixture runtime did not expose its local API")
        base, token = match.groups()
        opener = build_opener(ProxyHandler({}))

        def call(path, body=None):
            headers = {"Authorization": "Bearer " + token}
            if body is not None:
                headers["Content-Type"] = "application/json"
                body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            with opener.open(Request(base + path, data=body, headers=headers), timeout=15) as response:
                return json.load(response)

        assert call("api/state")["appVersion"] == version, "Upgrade gate started the wrong packaged release"
        yield call
    finally:
        shutdown = {"version": version, "runtime": local.name}
        if shutdowns is not None:
            shutdowns.append(shutdown)
        try:
            stop_upgrade_runtime(process, installed, shutdown)
        finally:
            if on_shutdown is not None:
                on_shutdown()


def upgrade_state(data, files):
    """Compare semantic SQLite values and exact user-file bytes, not DB pages."""
    with closing(sqlite3.connect((data / "settings.sqlite3").as_uri() + "?mode=ro", uri=True)) as database:
        profiles = database.execute("SELECT id,name,version,loader FROM profiles ORDER BY id").fetchall()
        settings = dict(database.execute("SELECT key,value FROM settings WHERE key IN ("
                                         + ",".join("?" for _ in UPGRADE_SETTINGS) + ")", UPGRADE_SETTINGS))
    hashes = {}
    for relative in files:
        target = data / relative
        stamp = target.lstat()
        if (not stat.S_ISREG(stamp.st_mode) or target.is_symlink()
                or getattr(stamp, "st_file_attributes", 0) & 0x400
                or not target.resolve().is_relative_to(data.resolve())):
            raise ValueError("Upgrade fixture user file was redirected")
        hashes[relative] = digest(target)
    return {"profiles": profiles, "settings": settings, "files": hashes}


def verify_upgrade_state(data, expected):
    actual = upgrade_state(data, expected["files"])
    assert actual["profiles"] == expected["profiles"], "Upgrade changed saved build metadata"
    assert actual["files"] == expected["files"], "Upgrade changed a world, pack or options file"
    assert all(actual["settings"].get(key) == value for key, value in expected["settings"].items()), \
        "Upgrade changed a saved language, account configuration or privacy choice"


def prepare_upgrade_data(data):
    """Seed an existing isolated profile, with first-run creation already done."""
    data.mkdir()
    with closing(sqlite3.connect(data / "settings.sqlite3")) as database:
        with database:
            database.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            database.executemany("INSERT INTO settings VALUES (?, ?)", [
                ("checkUpdatesOnStart", "0"), ("autoUpdate", "0"), ("starterPending", "0"),
                ("steamAutoStart", "0"), ("skinSharingEnabled", "0")])


def test_previous_upgrade(previous, setup, portable, version, output):
    previous_receipt = verify_previous_setup(previous)
    if (not re.fullmatch(r"\d+\.\d+\.\d+", version)
            or tuple(map(int, version.split("."))) <= tuple(map(int, PREVIOUS_VERSION.split(".")))):
        raise ValueError("Upgrade target must be newer than the pinned previous release")
    if __package__:
        from .smoke_windows_desktop import known_local_app_data
    else:
        from smoke_windows_desktop import known_local_app_data
    actual_data = known_local_app_data() / "BlockHarbor"
    if os.path.lexists(actual_data):
        raise RuntimeError("Upgrade gate refused a pre-existing default data root")
    report = {"schema": 2, "status": "failed", "previous": previous_receipt, "targetVersion": version,
              "minecraftLaunched": False, "dataScope": "isolated CI build and world fixtures",
              "stage": None, "completedStages": [], "runtimeShutdowns": []}
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="bh-upgrade-smoke-", dir=os.environ["RUNNER_TEMP"]) as temporary:
        root = Path(temporary)
        folder, data = root / "Обновление приложения", root / "user-data"
        installed, uninstaller = folder / "BlockHarbor.exe", folder / "Uninstall.exe"
        snapshot = actual_data / "language-preferences.ini"
        mirrored_snapshot = None
        def checkpoint(stage, **values):
            upgrade_checkpoint(output, report, stage, **values)

        def runtime(local, runtime_version):
            return upgrade_runtime(installed, local, data, runtime_version,
                                   shutdowns=report["runtimeShutdowns"],
                                   on_shutdown=lambda: write_upgrade_report(output, report))

        try:
            checkpoint("prepare-isolated-data")
            prepare_upgrade_data(data)
            checkpoint("install-previous")
            # Recheck immediately before executing the historical installer.
            verify_previous_setup(previous)
            install(previous, folder)
            check_registry(folder, PREVIOUS_VERSION)
            old_payload = digest(installed)
            checkpoint("previous-runtime-fixtures", previousInstalled=True)
            with runtime(root / "previous-runtime", PREVIOUS_VERSION) as call:
                for name, minecraft in (("Сборка до обновления", "1.20.1"), ("Second retained build", "1.21.1")):
                    call("api/action", {"action": "create", "name": name, "version": minecraft,
                                        "loader": "vanilla", "allowWithoutSteam": True})
                call("api/action", {"action": "settings", "mode": "direct", "memory": "6144",
                                    "clientId": "00000000-0000-4000-8000-000000000001",
                                    "steamAutoStart": False, "skinSharingEnabled": False})
                call("api/action", {"action": "settings", "language": "de"})
                previous_state = call("api/state")
                assert previous_state["language"] == "de", "Previous release did not save the selected language"
                profiles = previous_state["profiles"]
                assert len(profiles) == 2, "Previous release did not create the isolated build fixtures"
            checkpoint("seed-world-fixtures", previousRuntimeStarted=True, fixtureBuilds=len(profiles))
            files = []
            for profile in profiles:
                assert re.fullmatch(r"[a-f0-9]{32}", profile["id"]), "Unexpected fixture build identifier"
                base = "instances/" + profile["id"] + "/"
                name = "Мир обновления".encode("utf-8")
                nbt = b"\x0a\0\0\x0a\0\x04Data\x08\0\x09LevelName" + struct.pack(">H", len(name)) + name + b"\0\0"
                for relative, content in {
                    base + "saves/Мир обновления/level.dat": gzip.compress(nbt, mtime=0),
                    base + "saves/Мир обновления/data/upgrade.fixture": b"world data must remain byte-identical\n",
                    base + "options.txt": "renderDistance:12\nlang:ru_ru\n".encode(),
                }.items():
                    target = data / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(content)
                    files.append(relative)
            before = upgrade_state(data, files)
            assert before["settings"]["language"] == "de"
            checkpoint("mirror-saved-language", savedLanguage="de")
            # The CLI data root is isolated; mirror only the previous release's
            # exact INI to the absent KnownFolder root before the real upgrade.
            # This never copies worlds or opens another user's database.
            mirrored_snapshot = (data / "language-preferences.ini").read_bytes()
            actual_data.mkdir()
            snapshot.write_bytes(mirrored_snapshot)
            checkpoint("previous-to-current-upgrade", fixtureUserFiles=len(files))
            install(setup, folder, upgrade=True)
            assert digest(installed) == digest(portable) and digest(installed) != old_payload
            check_registry(folder, version)
            verify_upgrade_state(data, before)
            assert set(actual_data.iterdir()) == {snapshot}, "Automatic upgrade wrote extra installer preferences"
            assert snapshot.read_bytes() == mirrored_snapshot
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APP_REG, 0,
                                winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
                assert winreg.QueryValueEx(key, "InstallerLanguage")[0] == 1031, \
                    "Upgrade did not preserve the previous release's saved German language"
            checkpoint("upgraded-runtime-localization", previousToCurrentUpgrade=True)
            with runtime(root / "upgraded-runtime", version) as call:
                state = call("api/state")
                assert state["language"] == "de", "Upgrade replaced the previous release's saved language"
                assert state["mode"] == "direct" and state["memory"] == 6144 and not state["skinSharingEnabled"]
                verify_upgrade_state(data, before)
            localized = upgrade_state(data, files)
            assert localized["settings"]["language"] == "de"
            checkpoint("silent-update-with-conflicting-language", upgradedRuntimeStarted=True,
                       accountAndPrivacyPreserved=True, previousSavedLanguagePreserved=True)
            install(setup, folder, upgrade=True, language="ru")
            verify_upgrade_state(data, localized)
            assert set(actual_data.iterdir()) == {snapshot}
            assert snapshot.read_bytes() == mirrored_snapshot
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APP_REG, 0,
                                winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
                assert winreg.QueryValueEx(key, "InstallerLanguage")[0] == 1031, \
                    "Silent updater replaced the saved German language with its /LANG argument"
            snapshot.unlink()
            actual_data.rmdir()
            mirrored_snapshot = None
            checkpoint("localized-runtime", silentUpdatePreservedLanguage=True)
            with runtime(root / "localized-runtime", version) as call:
                state = call("api/state")
                assert state["language"] == "de" and state["mode"] == "direct" and not state["skinSharingEnabled"]
                verify_upgrade_state(data, localized)
            checkpoint("app-only-uninstall", localizedRuntimeStarted=True)
            uninstall_owned(uninstaller, folder)
            deadline = time.monotonic() + 30
            while installed.exists() and time.monotonic() < deadline:
                time.sleep(.25)
            assert not installed.exists(), "Upgraded application did not uninstall"
            verify_upgrade_state(data, localized)
            ensure_ci()
            checkpoint("complete", status="passed", buildsPreserved=len(profiles),
                       userFilesPreserved=len(files), appOnlyUninstallPreservedData=True)
            print("PASS: real " + PREVIOUS_VERSION + " -> " + version
                  + " upgrade; two builds, world bytes, account/privacy settings and saved German language retained")
        except BaseException as error:
            record_upgrade_failure(report, error)
            raise
        finally:
            write_upgrade_report(output, report)
            if mirrored_snapshot is not None and actual_data.is_dir() and not actual_data.is_symlink():
                if (not getattr(actual_data.lstat(), "st_file_attributes", 0) & 0x400
                        and set(actual_data.iterdir()) == {snapshot}
                        and not snapshot.is_symlink() and snapshot.read_bytes() == mirrored_snapshot):
                    snapshot.unlink()
                    actual_data.rmdir()


def check_registry(path, version):
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_REG, 0,
                        winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
        assert winreg.QueryValueEx(key, "DisplayVersion")[0] == version
        assert Path(winreg.QueryValueEx(key, "InstallLocation")[0]).resolve() == path.resolve()


def extract_development_sources(packaged, receipt):
    """Restore test/build sources only for this hosted-runner acceptance gate.

    The normal bootstrap keeps them archived. Extra development directories do
    not replace its receipt members, and are never needed by the shipped UI.
    """
    packaged = Path(packaged).resolve()
    source = packaged / DEVELOPMENT_ARCHIVE
    entries = [row for row in receipt.get("Entries", []) if row.get("Name") == DEVELOPMENT_ARCHIVE]
    if len(entries) != 1:
        raise RuntimeError("Development archive must have exactly one verified receipt entry")
    expected = entries[0]
    if (type(expected.get("Size")) is not int or not 0 < expected["Size"] <= 64 * 1024**2
            or not re.fullmatch(r"[a-f0-9]{64}", str(expected.get("Hash", "")))):
        raise RuntimeError("Invalid development archive receipt")
    info = source.lstat()
    if (not stat.S_ISREG(info.st_mode) or source.is_symlink()
            or getattr(info, "st_file_attributes", 0) & 0x400
            or not source.resolve().is_relative_to(packaged)
            or info.st_size != expected["Size"]):
        raise RuntimeError("Missing, redirected or changed development archive")
    with source.open("rb") as stream:
        raw = stream.read(expected["Size"] + 1)
    if len(raw) != expected["Size"] or hashlib.sha256(raw).hexdigest() != expected["Hash"]:
        raise RuntimeError("Development archive failed SHA-256 verification")
    with ZipFile(io.BytesIO(raw)) as archive:
        members = archive.infolist()
        if not 1 <= len(members) <= 10000 or sum(row.file_size for row in members) > 256 * 1024**2:
            raise RuntimeError("Development archive exceeds acceptance limits")
        paths, names = [], set()
        for member in members:
            path = PurePosixPath(member.filename)
            parts = path.parts
            if (len(parts) < 2 or member.orig_filename != member.filename
                    or path.as_posix() != member.filename
                    or (parts[0] not in DEVELOPMENT_ROOTS
                        and (len(parts) < 3 or parts[:2] not in DEVELOPMENT_SUBTREES))
                    or re.search(r'[\\:<>|?*\x00-\x1f]', member.filename)
                    or any(part.startswith(".") or part.rstrip(" .") != part
                           or part.casefold() in {"artifacts", "__pycache__"}
                           or re.fullmatch(r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\..*)?", part, re.I)
                           for part in parts)
                    or path.suffix.casefold() == ".pyc"
                    or not stat.S_ISREG(member.external_attr >> 16)
                    or member.flag_bits & 1 or member.file_size > 32 * 1024**2):
                raise RuntimeError("Unsafe development archive member: " + member.filename)
            name = member.filename.casefold()
            if name in names:
                raise RuntimeError("Duplicate development archive member: " + member.filename)
            names.add(name)
            paths.append(parts)
        if not REQUIRED_DEVELOPMENT <= {row.filename for row in members}:
            raise RuntimeError("Development archive is missing required packaged acceptance scripts")
        if any("/".join(parts[:index]).casefold() in names
               for parts in paths for index in range(1, len(parts))):
            raise RuntimeError("Conflicting development source file/directory paths")
        roots = {parts[0] for parts in paths}
        if any(os.path.lexists(packaged / name) for name in roots):
            raise RuntimeError("Refusing to overwrite existing packaged development paths")
        # Validate every member before touching the package, and let ZipFile
        # verify each CRC while staging. A failed extraction publishes no roots.
        with tempfile.TemporaryDirectory(prefix=".ci-development-", dir=packaged) as temporary:
            staging = Path(temporary)
            for member, parts in zip(members, paths):
                target = staging.joinpath(*parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as incoming, target.open("xb") as outgoing:
                    shutil.copyfileobj(incoming, outgoing)
                if target.stat().st_size != member.file_size:
                    raise RuntimeError("Incomplete development source member")
            for name in sorted(roots):
                if os.path.lexists(packaged / name):
                    raise RuntimeError("Packaged development destination appeared during extraction")
                (staging / name).rename(packaged / name)
    return len(members)


def test_runtime(installed, root, version, *, shutdowns=None, on_shutdown=None):
    local = root / "local"
    local.mkdir()
    data = root / "data"
    environment = dict(os.environ, LOCALAPPDATA=str(local))
    # Hosted runners have development tools installed. Exercise the packaged
    # launcher with only the Windows system paths so a successful start cannot
    # depend on Python, Go, or Java from the runner's toolchain PATH/environment.
    windows = Path(os.environ["SystemRoot"])
    environment["PATH"] = os.pathsep.join((str(windows / "System32"), str(windows)))
    for variable in ("JAVA_HOME", "JDK_HOME", "PYTHONHOME", "PYTHONPATH",
                     "PYTHONSTARTUP", "VIRTUAL_ENV", "CONDA_PREFIX", "GOROOT", "GOPATH"):
        environment.pop(variable, None)
    process = subprocess.Popen([str(installed), "--no-browser", "--data", str(data)],
                               env=environment)
    try:
        log = local / "BlockHarbor" / "logs" / "startup.log"
        deadline = time.monotonic() + 90
        match = None
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError("Packaged launcher exited before serving its UI")
            if log.is_file():
                match = re.search(r"(http://127\.0\.0\.1:\d+/)\#([A-Za-z0-9_-]{32,128})",
                                  log.read_text(encoding="utf-8", errors="replace"))
                if match:
                    break
            time.sleep(0.25)
        if not match:
            raise RuntimeError("Packaged launcher did not expose its loopback endpoint")
        base, token = match.groups()
        opener = build_opener(ProxyHandler({}))

        def call(path, data=None, *, auth=True, raw=False):
            headers = {"Authorization": "Bearer " + token} if auth else {}
            if data is not None:
                headers["Content-Type"] = "application/json"
                data = json.dumps(data, ensure_ascii=False).encode("utf-8")
            with opener.open(Request(base + path, data=data, headers=headers), timeout=15) as response:
                result = response.read()
                return result if raw else json.loads(result)

        state = call("api/state")
        assert state["appVersion"] == version, state.get("appVersion")
        assert state["capabilities"]["communitySharing"] is False
        # The fresh Forge profile advertises the restored author e4steam
        # integration; catalog availability is not an installed or live session.
        assert state["steam"]["supported"] is True
        assert state["steam"]["runtimeAppId"] == 480
        assert state["steam"]["artifactVerified"] is True
        assert state["steam"]["installed"] is False
        assert state["steam"]["canEnable"] is False
        assert state["steam"]["twoClientAcceptance"] == "NOT_RUN"
        try:
            call("api/state", auth=False)
        except HTTPError as exc:
            assert exc.code == 403
            exc.close()
        else:
            raise AssertionError("Local API permitted an unauthenticated state request")
        call("api/action", {"action": "create", "name": "Тестовая сборка",
                            "version": "1.20.1", "loader": "vanilla",
                            "allowWithoutSteam": True})
        state = call("api/state")
        profile = next(x for x in state["profiles"] if x["name"] == "Тестовая сборка")
        assert state["active"] == profile["id"]
        assert state["steam"]["installed"] is False
        assert state["steam"]["twoClientAcceptance"] == "NOT_RUN"
        reads = ["careState", "careWorlds", "experienceState", "performanceState", "diagnostics", "updateState"]
        if version in ("3.0.0", "3.0.1"):
            assert state["buildProfile"] == "stable"
            assert state["roomFeaturesEnabled"] is False
            assert state["localExecutionEnabled"] is True and state["gameLanEnabled"] is True
            assert state["steam"]["supported"] is True and state["steam"]["family"] == "steam-lan"
            assert state["steam"]["runtimeAppId"] == 480 and state["steam"]["canEnable"] is False
            assert state["steam"]["artifactVerified"] is False
            try:
                call("api/feature?action=shareRoomState&id=" + profile["id"])
            except HTTPError as exc:
                assert exc.code == 400
                assert "временно отключён" in exc.read().decode("utf-8")
                exc.close()
            else:
                raise AssertionError("Packaged launcher exposed a paused room service")
            print("PASS: packaged Forge supports e4steam, Vanilla uses game LAN and legacy rooms stay paused")
        else:
            assert state["steam"]["supported"] is False
            assert state["steam"]["runtimeAppId"] is None
            assert state["steam"]["canEnable"] is True
            reads.append("shareRoomState")
            print("PASS: packaged runtime exposes author e4steam for Forge and optional activation for Vanilla")
        for action in reads:
            result = call("api/feature?action=" + action + "&id=" + profile["id"])
            assert isinstance(result, dict), action
        try:
            call("api/feature?action=communityPublication&id=" + profile["id"])
        except HTTPError as exc:
            assert exc.code == 400
            assert "временно отключена" in exc.read().decode("utf-8")
            exc.close()
        else:
            raise AssertionError("Packaged launcher permitted paused community publication")
        print("PASS: packaged runtime keeps community publication paused")
        for script in ("app.js", "window.js", "pack-hub.js", "updates.js", "build-care.js"):
            assert len(call(script, auth=False, raw=True)) > 100, script
        print("PASS: packaged runtime with isolated system PATH, local API, Russian profile, feature reads, static UI, authentication")
        # Exercise the reported failing download with the interpreter, libraries
        # and production downloader extracted by this exact release EXE. The
        # live smoke owns a separate temporary cache and never starts Minecraft.
        package = read_payload(installed)
        payload_hash = package.digest
        # provision() scopes the current pointer by payload digest, so another
        # installed release cannot supply the interpreter for this smoke.
        app_cache = local / "BlockHarbor" / "app" / ("2.0-" + payload_hash.hex()[:16])
        generation = (app_cache / "current").read_text(encoding="utf-8")
        assert re.fullmatch(r"files-[A-Za-z0-9_-]+", generation), generation
        packaged = (app_cache / generation).resolve()
        assert packaged.is_relative_to(app_cache.resolve())
        receipt = json.loads((packaged / ".installed.json").read_text(encoding="utf-8"))
        assert receipt["Package"] == payload_hash.hex()
        steam_policy = verify_packaged_steam_policy(installed, (row["Name"] for row in receipt["Entries"]))
        assert steam_policy["steamComponent"] == "e4steam-mod"
        assert steam_policy["appId"] == 480
        assert steam_policy["twoClientAcceptance"] == "NOT_RUN"
        policy_reports = Path.cwd() / "artifacts" / "windows-release-smoke"
        policy_reports.mkdir(parents=True, exist_ok=True)
        (policy_reports / "public-steam-policy.json").write_text(json.dumps(steam_policy, indent=2), encoding="utf-8")
        print("PASS: actual public runtime includes the e4steam catalog; native helper " +
              steam_policy["nativeHelper"] + "; live two-client acceptance NOT_RUN")
        restored = extract_development_sources(packaged, receipt)
        print(f"PASS: restored {restored} verified development files for packaged CI acceptance only")
        # A checkout-only native smoke cannot prove the publisher catalog was
        # included in the EXE. Load and hash it through this installed payload's
        # own interpreter, while checking that imports came from its directory.
        subprocess.run([
            str(packaged / "runtime" / "python.exe"), "-B", "-X", "utf8", "-c",
            "from pathlib import Path; from launcher import execution_java as java; "
            "assert Path(java.__file__).resolve().is_relative_to(Path.cwd().resolve()); "
            "spec=java.catalog(); assert spec['version']=='21.0.13.1-1'; "
            "assert len(spec['files'])==402; "
            "assert sum(row['size'] for row in spec['files'])==100488844",
        ], check=True, timeout=30, cwd=packaged, env=environment)
        print("PASS: actual installed runtime includes and verifies the complete managed Java catalog")
        # Exercise the actual Windows path resolver and its missing-parent race
        # in the packaged runtime before any network-dependent preparation.
        subprocess.run([
            str(packaged / "runtime" / "python.exe"), "-B", "-X", "utf8",
            "-m", "unittest", "discover", "-s", "tests",
            "-p", "test_preparation_paths.py", "-v",
        ], check=True, timeout=60, cwd=packaged, env=environment)
        print("PASS: packaged Windows download paths handle concurrent directory creation and reject escapes")
        # Exercise concurrent launches with the exact packaged application and
        # interpreter. The child processes are controlled Python stand-ins;
        # this checks lifecycle and file isolation without claiming gameplay.
        reports = Path.cwd() / "artifacts" / "windows-release-smoke"
        reports.mkdir(parents=True, exist_ok=True)
        multilaunch_root = root / "multilaunch"
        try:
            subprocess.run([
                str(packaged / "runtime" / "python.exe"), "-B", "-X", "utf8",
                str(packaged / "tools" / "smoke_multilaunch.py"),
                "--root", str(multilaunch_root), "--timeout", "60",
            ], check=True, timeout=90, cwd=packaged, env=environment)
        finally:
            if (multilaunch_root / "report.json").is_file():
                shutil.copy2(multilaunch_root / "report.json", reports / "multilaunch.json")
        runs = json.loads((multilaunch_root / "report.json").read_bytes())
        assert runs["ok"] and runs["networkDeniedAttempts"] == 0
        assert runs["nativeEngineIdentityChecked"] is True
        assert runs["childKind"] == "python-process-stand-in" and not runs["minecraftLaunched"]
        assert len(runs["phases"]) == 3 and all(row["ok"] for row in runs["phases"])
        assert runs["phases"][1]["observedCounts"] == [2, 1, 0]
        assert runs["phases"][2]["newSlot"] == 2 and runs["phases"][2]["savedWorldAndScreenshot"]
        print("PASS: actual release tracks multiple processes of one build, preserves isolated folders and survives launcher closure")
        subprocess.run([
            str(packaged / "runtime" / "python.exe"), "-B", "-X", "utf8",
            str(packaged / "tools" / "smoke_neoforge_download.py"),
            "--root", str(root / "neoforge-download"), "--timeout", "180",
        ], check=True, timeout=210, cwd=packaged, env=environment)
        download_report = json.loads((root / "neoforge-download" / "report.json").read_text(encoding="utf-8"))
        assert download_report["ok"] and len(download_report["phases"]) == 3
        primary, fallback, replay = download_report["phases"]
        assert primary["verified"] == fallback["verified"] == replay["verified"]
        assert fallback["injectedPrimaryTimeouts"] >= 2 and replay["networkDeniedAttempts"] == 0
        print("PASS: NeoForge installer SHA-256 " + primary["verified"]["sha256"])
        print("PASS: actual release payload downloads NeoForge 21.1.267, verifies fallback and reuses its cache offline")
        # The original failure can also occur after installer.jar has arrived.
        # Import an ordinary old ZIP with both NeoForge origins unavailable,
        # then transfer its prepared ZIP to another isolated store.
        smoke_root = root / "neoforge-install"
        try:
            subprocess.run([
                str(packaged / "runtime" / "python.exe"), "-B", "-X", "utf8",
                str(packaged / "tools" / "smoke_neoforge_install.py"),
                "--root", str(smoke_root), "--timeout", "1500",
            ], check=True, timeout=1530, cwd=packaged, env=environment)
        finally:
            if (smoke_root / "report.json").is_file():
                shutil.copy2(smoke_root / "report.json", reports / "report.json")
            # Keep small diagnostics even on failure, never upload the game
            # cache or downloaded third-party binaries as a workflow artifact.
            for run in smoke_root.glob("run-*"):
                target = reports / run.name
                target.mkdir(exist_ok=True)
                for name in ("cold.json", "transfer.json", "replay.json", "cold.log", "transfer.log", "replay.log"):
                    source = run / name
                    if source.is_file() and source.stat().st_size <= 16 * 1024**2:
                        shutil.copy2(source, target / name)
        full_report = json.loads((smoke_root / "report.json").read_bytes())
        assert full_report["ok"] and len(full_report["phases"]) == 3
        assert all(row["ok"] for row in full_report["phases"])
        cold = full_report["phases"][0]
        assert cold["legacyZipWithoutLoaderFiles"] and cold["bundledFilesAvailable"] == 52
        assert cold["bundledFilesUsed"] > 1
        assert cold["blockedOrigins"] == ["maven.neoforged.net", "neoforged.forgecdn.net"]
        assert cold["networkDeniedAttempts"] == 0
        assert full_report["phases"][1]["networkDeniedAttempts"] == 0
        assert full_report["phases"][1]["sourceDocumentsTransferred"] == 34
        assert full_report["phases"][2]["networkDeniedAttempts"] == 0
        print("PASS: actual release imports an old ZIP with both NeoForge origins blocked, verifies 52 shipped files, transfers prepared inputs and replays offline")
    finally:
        receipt = {}
        try:
            stop_upgrade_runtime(process, installed, receipt)
        finally:
            if shutdowns is not None:
                shutdowns.append(receipt)
            if on_shutdown is not None:
                on_shutdown()


def test_fresh_install(setup, portable, version, output, *, signer):
    report = {"schema": 1, "status": "failed", "targetVersion": version,
              "minecraftLaunched": False, "stage": None, "completedStages": [],
              "preUpgradeReadiness": {"status": "not-run"}, "runtimeShutdowns": []}
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="bh-release-smoke-", dir=os.environ["RUNNER_TEMP"]) as tmp:
        try:
            root = Path(tmp)
            folder = root / "Проверка установки"
            upgrade_checkpoint(output, report, "fresh-install")
            install(setup, folder)
            installed = folder / "BlockHarbor.exe"
            uninstaller = folder / "Uninstall.exe"
            assert installed.is_file() and uninstaller.is_file()
            assert digest(installed) == digest(portable)
            if signer.enabled:
                signer.verify(installed)
                if signer.inline:
                    signer.verify(uninstaller)
                print("PASS: publisher identity, trust chain and timestamp of setup and installed launcher")
                if signer.inline:
                    print("PASS: publisher identity, trust chain and timestamp of installed uninstaller")
            check_registry(folder, version)
            print("PASS: actual silent NSIS installation to a Unicode path and registry metadata")
            keep = folder / "preserve-test.txt"
            keep.write_text("preserve", encoding="utf-8")
            upgrade_checkpoint(output, report, "pre-upgrade-readiness")
            wait_for_installer_readiness(installed, report["preUpgradeReadiness"])
            # Persist the completed readiness receipt before the only AUTOUPDATE.
            # Its success does not override a later failure of NSIS RequireClosed.
            upgrade_checkpoint(output, report, "same-version-upgrade")
            install(setup, folder, upgrade=True)
            assert digest(installed) == digest(portable)
            if signer.inline:
                signer.verify(uninstaller)
            assert keep.read_text(encoding="utf-8") == "preserve"
            check_registry(folder, version)
            print("PASS: actual silent upgrade preserves unrelated files")
            upgrade_checkpoint(output, report, "installed-runtime")
            test_runtime(installed, root, version, shutdowns=report["runtimeShutdowns"],
                         on_shutdown=lambda: write_upgrade_report(output, report))
            upgrade_checkpoint(output, report, "app-only-uninstall")
            uninstall_owned(uninstaller, folder)
            deadline = time.monotonic() + 30
            while installed.exists() and time.monotonic() < deadline:
                time.sleep(0.25)
            assert not installed.exists(), "Uninstall did not remove launcher"
            assert keep.is_file(), "Uninstall removed unrelated file"
            print("PASS: actual silent uninstall preserves unrelated files")
            upgrade_checkpoint(output, report, "complete", status="passed")
        except BaseException as error:
            record_upgrade_failure(report, error)
            raise
        finally:
            # Keep the failure even if cleaning a still-locked temp file raises.
            write_upgrade_report(output, report)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--setup", type=Path, required=True)
    parser.add_argument("--portable", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--previous-setup", type=Path,
                        help="Pinned official previous installer for a real cross-version upgrade")
    parser.add_argument("--download-previous-setup", action="store_true",
                        help="Download the pinned previous release into the new --previous-setup path")
    args = parser.parse_args()
    if args.download_previous_setup and args.previous_setup is None:
        parser.error("--download-previous-setup requires --previous-setup")
    ensure_ci()
    setup, portable = args.setup.resolve(), args.portable.resolve()
    signer = Signer.from_environment()
    if signer.enabled:
        signer.verify(setup)
        signer.verify(portable)
    if args.previous_setup is not None:
        if args.download_previous_setup:
            download_previous_setup(args.previous_setup)
        test_previous_upgrade(args.previous_setup, setup, portable, args.version,
                              Path("artifacts/windows-release-smoke/previous-version-upgrade.json").resolve())
        ensure_ci()
    test_fresh_install(setup, portable, args.version,
                       Path("artifacts/windows-release-smoke/fresh-install.json").resolve(), signer=signer)


if __name__ == "__main__":
    main()
