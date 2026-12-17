"""Exercise stable and Development installers together on a clean hosted runner.

Both packaged applications use their actual default roots under the same Windows
account. This is an installation/data isolation gate, not a Minecraft or Steam
multiplayer acceptance test. Never run it against an existing player's install.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import ctypes
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import stat
import struct
import subprocess
import sys
import tempfile
import time
import traceback
from urllib.error import HTTPError
from urllib.request import Request, ProxyHandler, build_opener
from zipfile import ZipFile

if __package__:
    from . import smoke_windows_release as release
    from .smoke_windows_desktop import Deadline, Native, kill_owned, known_local_app_data
    from .windows_payload import read_payload
else:
    import smoke_windows_release as release
    from smoke_windows_desktop import Deadline, Native, kill_owned, known_local_app_data
    from windows_payload import read_payload
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from launcher import product
from tools import verify_steam_room_runtime as steam_runtime
from launcher.skin_identity import WindowsCredentials, _Credential


STABLE_VERSION = "2.7.14"
STABLE_SETUP_URL = "https://github.com/dedt1mon/BlockHarbor/releases/download/v2.7.14/BlockHarbor-Setup-2.7.14.exe"
STABLE_SETUP_BYTES = 81406413
STABLE_SETUP_SHA256 = "05d0bb37640c00f9ebffb3d586e68e0ee826d8e126c666746a81692a5f6b19c9"
MAX_SETUP_BYTES = 256 * 1024**2
STABLE = product.get_profile("stable")
DEVELOPMENT = product.get_profile("development")
FIXTURE_ORIGIN = "https://bh-smoke.test.invalid"


def verify_stable_setup(path):
    path = Path(path)
    before = path.lstat()
    if (not stat.S_ISREG(before.st_mode) or path.is_symlink()
            or getattr(before, "st_file_attributes", 0) & 0x400):
        raise ValueError("Pinned stable installer must be a regular file")
    if before.st_size != STABLE_SETUP_BYTES or release.digest(path) != STABLE_SETUP_SHA256:
        raise ValueError("Stable installer failed pinned size or SHA-256 verification")
    after = path.lstat()
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
            after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
        raise ValueError("Pinned stable installer changed during verification")
    return {"version": STABLE_VERSION, "sha256": STABLE_SETUP_SHA256, "bytes": before.st_size}


def download_stable_setup(path):
    """Reuse the release gate's restricted redirect policy, with a separate pin."""
    path = Path(path)
    if os.path.lexists(path):
        raise ValueError("Refusing to overwrite an existing stable installer")
    path.parent.mkdir(parents=True, exist_ok=True)
    release._previous_download_url(STABLE_SETUP_URL)
    opener = build_opener(release.PreviousReleaseRedirects())
    request = Request(STABLE_SETUP_URL, headers={"User-Agent": "BlockHarbor-development-validation",
                                               "Accept": "application/octet-stream"})
    deadline = time.monotonic() + 180
    created = False
    try:
        with opener.open(request, timeout=30) as response:
            release._previous_download_url(response.geturl())
            if response.status != 200:
                raise ValueError("Stable installer download did not return HTTP 200")
            declared = response.headers.get("Content-Length")
            declared = int(declared) if declared is not None else None
            if declared is not None and not 0 < declared <= MAX_SETUP_BYTES:
                raise ValueError("Stable installer download exceeds its size limit")
            with path.open("xb") as output:
                created = True
                count = 0
                while True:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Stable installer download exceeded its deadline")
                    chunk = response.read1(1024 * 1024)
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Stable installer download exceeded its deadline")
                    if not chunk:
                        break
                    count += len(chunk)
                    if count > MAX_SETUP_BYTES:
                        raise ValueError("Stable installer download exceeds its size limit")
                    output.write(chunk)
            if declared is not None and count != declared:
                raise ValueError("Stable installer download was truncated")
        return verify_stable_setup(path)
    except Exception as error:
        if created:
            path.unlink(missing_ok=True)
        if isinstance(error, (ValueError, TimeoutError)):
            raise
        # HTTP exceptions may contain a signed release URL.
        raise RuntimeError("Stable installer download failed: " + type(error).__name__) from None


def verify_development_payload(portable, build_id):
    expected = product.make_identity("development", build_id)
    payload = read_payload(portable)
    with Path(portable).open("rb") as source:
        source.seek(payload.start)
        with ZipFile(io.BytesIO(source.read(payload.size))) as archive:
            entries = [entry for entry in archive.infolist() if entry.filename == product.METADATA_PATH]
            if len(entries) != 1 or entries[0].file_size > product.MAX_METADATA_BYTES:
                raise ValueError("Development portable has no unique bounded product identity")
            if product.decode_identity(archive.read(entries[0])) != expected:
                raise ValueError("Development portable belongs to a different profile or checkout")
            # The archived rooms no longer expose a provider on /api/state.
            # Inspect the actual packaged carrier instead, including the overlay.
            policy = release.verify_public_runtime(archive.namelist(), profile="development", identity=expected)
            if policy["nativeHelper"] != "steam-room-development-480":
                raise ValueError("Development portable lacks the Steam LAN carrier")
            steam_runtime.validate_bundle()
            for member in steam_runtime.FILES | {steam_runtime.RECEIPT}:
                name = steam_runtime.DIRECTORY + "/" + member
                entry = archive.getinfo(name)
                source = (steam_runtime.ROOT / name).read_bytes()
                if entry.file_size != len(source) or archive.read(entry) != source:
                    raise ValueError("Development portable has a changed Steam LAN component: " + member)
    return payload


def registered(profile):
    import winreg
    result = {}
    for key_name in (profile.app_registry_key, profile.uninstall_registry_key):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_name, 0,
                                winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
                values = {}
                for index in range(winreg.QueryInfoKey(key)[1]):
                    name, value, kind = winreg.EnumValue(key, index)
                    values[name] = (value, kind)
                result[key_name] = values
        except FileNotFoundError:
            pass
    return result


def verify_registration(profile, folder, version):
    values = registered(profile)
    assert len(values) == 2, "The selected product did not register both installation keys"
    for entry in values.values():
        assert Path(entry["InstallLocation"][0]).resolve() == folder.resolve(), "Product registration points to another install"
    uninstall = values[profile.uninstall_registry_key]
    assert uninstall["DisplayVersion"][0] == version, "Wrong installed numeric version"
    assert uninstall["DisplayName"][0] == profile.display_name, "Wrong installed product label"
    return values


def shell_folder(identifier):
    """Resolve the same current-user shell folders used by the NSIS shortcuts."""
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    query = shell.SHGetFolderPathW
    query.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_wchar_p]
    query.restype = ctypes.c_int32
    buffer = ctypes.create_unicode_buffer(32768)
    if query(None, identifier, None, 0, buffer) != 0:
        raise RuntimeError("Windows did not return the current user's shell folder")
    path = Path(buffer.value)
    if not path.is_absolute() or not path.is_dir():
        raise RuntimeError("Windows returned an unavailable shell folder")
    return path


def menu_shortcut(profile):
    return shell_folder(0x0002) / profile.shortcut_group / (profile.shortcut_name + ".lnk")  # CSIDL_PROGRAMS


def desktop_shortcut(profile):
    return shell_folder(0x0010) / (profile.shortcut_name + ".lnk")  # CSIDL_DESKTOPDIRECTORY


def shortcut_hashes(profile):
    return {"menu": release.digest(menu_shortcut(profile)), "desktop": release.digest(desktop_shortcut(profile))}


class FixtureVault(WindowsCredentials):
    def __init__(self, profile):
        super().__init__()
        self.profile = profile

    def target(self, origin, name):
        if origin != FIXTURE_ORIGIN or not re.fullmatch(r"bhci[a-f0-9]{8}", name):
            raise ValueError("Only synthetic isolation credentials are allowed")
        return self.profile.credential_prefix + hashlib.sha256(origin.encode()).hexdigest() + "/" + name

    def targets(self):
        pointer = ctypes.POINTER(_Credential)
        array = ctypes.POINTER(pointer)()
        count = ctypes.c_uint32()
        enumerate_keys = self.api.CredEnumerateW
        enumerate_keys.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32),
                                   ctypes.POINTER(ctypes.POINTER(pointer))]
        enumerate_keys.restype = ctypes.c_int
        if not enumerate_keys(self.profile.credential_prefix + "*", 0, ctypes.byref(count), ctypes.byref(array)):
            if ctypes.get_last_error() == 1168:
                return set()
            raise RuntimeError("Could not inspect the selected product credential namespace")
        try:
            if count.value > 4096 or (count.value and not array):
                raise RuntimeError("Unexpected fixture credential enumeration")
            result = set()
            for index in range(count.value):
                if not array[index]:
                    raise RuntimeError("Empty fixture credential record")
                entry = array[index].contents
                if entry.Type != 1 or not entry.TargetName or not entry.TargetName.startswith(self.profile.credential_prefix):
                    raise RuntimeError("Unexpected credential namespace")
                result.add(entry.TargetName)
            return result
        finally:
            if array:
                self.api.CredFree(array)


def ensure_clean_host():
    release.ensure_ci()
    local = known_local_app_data()
    if Path(os.environ["LOCALAPPDATA"]).resolve() != local.resolve():
        raise RuntimeError("Default runtime and cleanup roots do not identify the same Windows user")
    for profile in (STABLE, DEVELOPMENT):
        if (registered(profile) or os.path.lexists(local / profile.data_directory)
                or os.path.lexists(menu_shortcut(profile)) or os.path.lexists(desktop_shortcut(profile))):
            raise RuntimeError("Isolation gate refused an existing installation, data root or shortcut")
        if FixtureVault(profile).targets():
            raise RuntimeError("Isolation gate refused an existing shared-skin credential namespace")
    return local


def prepare_data(data):
    release.prepare_upgrade_data(data)
    marker = data / ("development-ci-" + secrets.token_hex(12) + ".fixture")
    content = secrets.token_bytes(48)
    with marker.open("xb") as output:
        output.write(content)
    stamp = data.stat()
    return (stamp.st_dev, stamp.st_ino), marker.name, content


def require_owned_data(data, ownership):
    identity, marker_name, content = ownership
    stamp = data.lstat()
    if (not stat.S_ISDIR(stamp.st_mode) or data.is_symlink()
            or getattr(stamp, "st_file_attributes", 0) & 0x400
            or (stamp.st_dev, stamp.st_ino) != identity):
        raise RuntimeError("Isolation fixture root identity changed")
    marker = data / marker_name
    info = marker.lstat()
    if (not stat.S_ISREG(info.st_mode) or marker.is_symlink() or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & 0x400
            or info.st_size != len(content) or marker.read_bytes() != content):
        raise RuntimeError("Isolation fixture ownership marker changed")


def install(setup, folder, *, upgrade=False, reject=False):
    arguments = [str(setup), "/S", "/LANG=ru"] + (["/AUTOUPDATE"] if upgrade else [])
    # NSIS requires its unquoted /D= argument to be last, including spaces.
    result = subprocess.run(subprocess.list2cmdline(arguments) + " /D=" + str(folder), timeout=150,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if reject:
        assert result.returncode != 0, "Development installer overwrote a stable install target"
    else:
        assert result.returncode == 0, "Owned installer failed"
    return result.returncode


class ApiFailure(RuntimeError):
    def __init__(self, status):
        super().__init__("Owned launcher API returned HTTP " + str(status))
        self.status = status


@contextmanager
def runtime(installed, data, version, report):
    log = data / "logs/startup.log"
    offset = log.stat().st_size if log.is_file() else 0
    environment = dict(os.environ)
    # Windows os.environ handles variable names case-insensitively, but its
    # plain dict copy contains SYSTEMROOT and loses that lookup behavior.
    windows = Path(os.environ["SystemRoot"])
    environment["PATH"] = os.pathsep.join((str(windows / "System32"), str(windows)))
    for name in ("JAVA_HOME", "JDK_HOME", "PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP",
                 "VIRTUAL_ENV", "CONDA_PREFIX", "GOROOT", "GOPATH"):
        environment.pop(name, None)
    # In particular: no --data or per-process LOCALAPPDATA override.
    process = subprocess.Popen([str(installed), "--no-browser"], env=environment,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 90
        match = None
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError("Owned packaged launcher exited before its API was ready")
            if log.is_file():
                with log.open("rb") as stream:
                    stream.seek(offset)
                    matches = re.findall(rb"(http://127\.0\.0\.1:\d+/)\#([A-Za-z0-9_-]{32,128})", stream.read())
                if matches:
                    match = matches[-1]
                    break
            time.sleep(.25)
        if not match:
            raise RuntimeError("Owned packaged launcher did not expose its API in its own log")
        base, token = (value.decode("ascii") for value in match)
        opener = build_opener(ProxyHandler({}))

        def call(path, body=None):
            assert process.poll() is None, "The other product's operation stopped this launcher"
            headers = {"Authorization": "Bearer " + token}
            if body is not None:
                headers["Content-Type"] = "application/json"
                body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            try:
                with opener.open(Request(base + path, data=body, headers=headers), timeout=15) as response:
                    return json.load(response)
            except HTTPError as error:
                raise ApiFailure(error.code) from None
            except Exception as error:
                raise RuntimeError("Owned launcher request failed: " + type(error).__name__) from None

        # Keep the authenticated URL inside this process; never put it in the
        # JSON report or a browser trace/screenshot filename.
        call.verify_interface = lambda build_id: verify_development_interface(base + "#" + token, build_id)
        assert call("api/state")["appVersion"] == version, "Wrong packaged launcher version"
        yield call
    finally:
        shutdown = {}
        report["runtimeShutdowns"].append(shutdown)
        try:
            release.stop_upgrade_runtime(process, installed, shutdown)
        finally:
            # The reusable helper's exceptional message may contain an OS path.
            shutdown.pop("error", None)


def verify_development_interface(address, build_id):
    from playwright.sync_api import sync_playwright

    browser_executable = Path(os.environ["ProgramFiles"]) / "Google/Chrome/Application/chrome.exe"
    if not browser_executable.is_file():
        raise RuntimeError("Required installed Chrome is unavailable for Development UI acceptance")
    results = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=str(browser_executable), headless=True)
        try:
            for width, height in ((1024, 768), (1280, 720)):
                context = browser.new_context(viewport={"width": width, "height": height})
                try:
                    page = context.new_page()
                    page.goto(address, wait_until="domcontentloaded", timeout=30000)
                    page.wait_for_function("document.title === 'BlockHarbor Development' && "
                                           "document.querySelector('meta[name=blockharbor-build]')?.content === " + json.dumps(build_id) +
                                           " && document.querySelector('.appversion')?.textContent === 'V3.0.1' && !document.querySelector('.brand')",
                                           timeout=15000)
                    geometry = page.evaluate("""() => ['aside nav', '.appversion'].map(selector => {
                        const element = document.querySelector(selector);
                        return {selector, exists: !!element,
                            width: element?.clientWidth ?? 0,
                            overflow: !!element && element.scrollWidth > element.clientWidth};
                    })""")
                    assert all(row["exists"] and row["width"] > 0 and not row["overflow"] for row in geometry), \
                        "Development identity overflows its sidebar at a supported window size"
                    page.wait_for_function("""() => {
                        const season = document.documentElement.dataset.season;
                        return ['winter','spring','summer','autumn'].includes(season) &&
                            document.querySelector('#harborScene')?.dataset.season === season &&
                            document.querySelector('aside .season-shore')?.dataset.drawn === season;
                    }""", timeout=15000)
                    page.wait_for_function("""() => {
                        const badge = document.querySelector('#onlineSummary');
                        const bell = document.querySelector('.notification-bell');
                        return badge && !badge.hidden && ['local','global'].includes(badge.dataset.scope) &&
                            badge.getBoundingClientRect().width > 0 &&
                            badge.getBoundingClientRect().right <= bell.getBoundingClientRect().left &&
                            document.querySelector('#onlineCount')?.textContent.trim().length > 0;
                    }""", timeout=15000)
                    scope = page.locator('#onlineSummary').get_attribute("data-scope")
                    page.locator('aside [data-view="settings"]').click()
                    page.locator('#onlineSummary').wait_for(state="hidden")
                    page.locator('.appearance-settings + .season-settings').wait_for()
                    previews = page.locator('[data-season-choice] canvas[data-drawn]')
                    assert previews.count() == 4, "Season previews were not painted in the packaged interface"
                    assert page.locator('[data-season-choice="auto"][aria-pressed="true"]').count() == 1
                    results.append({"viewport": [width, height], "titleAndBuildId": True,
                                    "brandAndVersionFit": True, "onlineScope": scope, "seasonPreviews": previews.count()})
                finally:
                    context.close()
        finally:
            browser.close()
    return results


def seed_user_files(call, data, name, memory):
    call("api/action", {"action": "create", "name": name, "version": "1.20.1",
                        "loader": "vanilla", "allowWithoutSteam": True})
    call("api/action", {"action": "settings", "mode": "direct", "memory": memory,
                        "clientId": "00000000-0000-4000-8000-000000000001",
                        "steamAutoStart": False, "skinSharingEnabled": False})
    call("api/action", {"action": "settings", "language": "ru"})
    profiles = call("api/state")["profiles"]
    assert len(profiles) == 1 and profiles[0]["name"] == name, "Default product data roots are shared"
    pid = profiles[0]["id"]
    assert re.fullmatch(r"[a-f0-9]{32}", pid), "Unexpected fixture profile identifier"
    base = "instances/" + pid + "/"
    world_name = name.encode("utf-8")
    nbt = b"\x0a\0\0\x0a\0\x04Data\x08\0\x09LevelName" + struct.pack(">H", len(world_name)) + world_name + b"\0\0"
    fixtures = {base + "saves/CI world/level.dat": gzip.compress(nbt, mtime=0),
                base + "saves/CI world/data/isolation.fixture": name.encode("utf-8"),
                base + "options.txt": ("renderDistance:12\n# " + name + "\n").encode("utf-8")}
    for relative, content in fixtures.items():
        target = data / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as output:
            output.write(content)
    assert any((data / "launcher-sessions").glob("*.json")), "Product session registry did not use its own root"
    return release.upgrade_state(data, fixtures)


def verify_development_state(call, build_id, version):
    state = call("api/state")
    assert state.get("buildProfile") == "development", "Development process has stable identity"
    assert state.get("buildId") == build_id, "Development process belongs to another checkout"
    assert state.get("appDisplayName") == DEVELOPMENT.display_name, "Development UI has a stable product name"
    assert state.get("appDisplayVersion") == f"{version} · Development {build_id[:12]}", "Development UI lost its build label"
    update = call("api/action", {"action": "updateState"})
    assert (update.get("managedUpdate") or {}).get("kind") == "development", "Development updater is not managed"
    assert update.get("autoEnabled") is False and update.get("available") is False, "Development can select a stable update"
    for action in ("updateInstall", "updateDownload", "updateRollback", "updateAutomatic", "updateChannel"):
        try:
            call("api/action", {"action": action, "enabled": True, "channel": "stable"})
        except ApiFailure as error:
            assert error.status == 400, "Development update rejection used an unexpected status"
        else:
            raise AssertionError("Development accepted a forbidden updater action")


def verify_development_lan(call):
    """Check packaged Vanilla routing without starting Steam, Java or any room."""
    state = call("api/state")
    assert state.get("roomFeaturesEnabled") is False and state.get("privacyControls") is False
    assert state.get("gameLanEnabled") is True and state.get("localExecutionEnabled") is True
    archived = {"roomExchange", "roomJoin", "roomAppearance", "roomTcp", "friendWorlds",
                "runSnapshots", "worldObservations", "roomCapabilities"}
    assert not archived.intersection(state), "Archived launcher services exposed in Development"
    route = state["steam"]
    assert route["version"] == "1.20.1" and route["loader"] == "vanilla"
    assert route["family"] == "steam-lan" and route["supported"] is True and route["runtimeAppId"] == 480
    assert route["installed"] is False and route["canEnable"] is False and route["artifactVerified"] is False
    assert route["twoClientAcceptance"] == "NOT_RUN", "Unexpected live Steam claim"
    try:
        call("api/action", {"action": "roomExchangeRefresh"})
    except ApiFailure as error:
        assert error.status == 400, "Unexpected rejection of the paused launcher exchange"
    else:
        raise AssertionError("Development reactivated the paused launcher exchange")
    print("PASS: packaged Development selects Steam LAN for Vanilla and rejects archived rooms")


def uninstall_app(folder, profile):
    command = subprocess.list2cmdline([str(folder / "Uninstall.exe"), "/S"]) + " _?=" + str(folder)
    completed = subprocess.run(command, timeout=90, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    assert completed.returncode == 0, "Owned app-only uninstall failed"
    assert not (folder / "BlockHarbor.exe").exists() and not registered(profile), "App-only uninstall left application or registration"
    assert not menu_shortcut(profile).exists() and not desktop_shortcut(profile).exists(), "App-only uninstall left its shortcuts"


def wait_for_uninstall_finish(native, process, timer, profile):
    # This is the MUI_UNPAGE_FINISH heading in both the pinned stable 2.7.14
    # installer and the profile-generated Development catalog. The earlier
    # confirmation also says "будут удалены.", so a body substring is unsafe.
    title = profile.display_name + " удалён"

    def find():
        if process.poll() is not None:
            raise RuntimeError("Owned full-uninstall wizard exited before its finish page")
        for window in native.windows(process):
            # Native.controls includes visible controls only. Require the
            # exact heading and wait until its actual Finish button is ready.
            if not any(row["text"] == title for row in native.controls(window)):
                continue
            button = native.user.GetDlgItem(window, 1)
            if button and native.user.IsWindowVisible(button) and native.user.IsWindowEnabled(button):
                return window
        return None

    return timer.wait(find, "Owned full-uninstall finish page did not appear", 45)


def full_uninstall(native, folder, profile, data, ownership, *, version):
    require_owned_data(data, ownership)
    verify_registration(profile, folder, version)
    process = subprocess.Popen(subprocess.list2cmdline([str(folder / "Uninstall.exe")]) + " _?=" + str(folder),
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    timer = Deadline(150)

    def page_with(text):
        def find():
            if process.poll() is not None:
                raise RuntimeError("Owned full-uninstall wizard exited before completion")
            return next((window for window in native.windows(process) if native.control(window, text)), None)
        return timer.wait(find, "Owned full-uninstall page did not appear", 45)

    try:
        window = page_with("Удалить только приложение")
        assert native.send(native.control(window, "Удалить только приложение"), 0xF0) == 1, "Full removal was unexpectedly preselected"
        native.check(native.control(window, "Удалить приложение и все локальные данные"), True)
        native.click(native.user.GetDlgItem(window, 1))
        window = page_with("ВСЕ локальные данные")
        require_owned_data(data, ownership)
        verify_registration(profile, folder, version)
        native.click(native.user.GetDlgItem(window, 1))
        window = wait_for_uninstall_finish(native, process, timer, profile)
        assert not os.path.lexists(data), "Full uninstall left its owned data root"
        assert not (folder / "BlockHarbor.exe").exists() and not registered(profile), "Full uninstall left application or registration"
        assert not menu_shortcut(profile).exists() and not desktop_shortcut(profile).exists(), "Full uninstall left its own shortcuts"
        native.click(native.user.GetDlgItem(window, 1))
        timer.wait(lambda: process.poll() is not None, "Full-uninstall finish did not exit", 20)
        assert process.returncode == 0, "Full uninstall did not complete successfully"
    finally:
        kill_owned(process)


def run(args, report):
    verify_development_payload(args.portable, args.build_id)
    local = ensure_clean_host()
    native = Native()
    if not native.available():
        raise RuntimeError("The required native desktop is unavailable; isolation acceptance cannot be skipped")
    args.output.parent.mkdir(parents=True, exist_ok=True)

    def checkpoint(stage, **values):
        report.update(stage=stage, **values)
        report["completedStages"].append(stage)
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print("Development isolation: " + stage, flush=True)

    checkpoint("clean-host-and-development-payload")
    if args.download_stable_setup:
        download_stable_setup(args.stable_setup)
    report["stable"] = verify_stable_setup(args.stable_setup)
    vaults = {p.name: FixtureVault(p) for p in (STABLE, DEVELOPMENT)}
    credential_name = "bhci" + secrets.token_hex(4)
    keys = {p.name: secrets.token_hex(32) for p in (STABLE, DEVELOPMENT)}
    data = {p.name: local / p.data_directory for p in (STABLE, DEVELOPMENT)}
    owned = {}
    with tempfile.TemporaryDirectory(prefix="bh-development-", dir=os.environ["RUNNER_TEMP"]) as temporary:
        folders = {"stable": Path(temporary) / "Стабильная установка",
                   "development": Path(temporary) / "Development установка"}
        try:
            for profile in (STABLE, DEVELOPMENT):
                owned[profile.name] = prepare_data(data[profile.name])
                vaults[profile.name].remember(FIXTURE_ORIGIN, credential_name, keys[profile.name])
            verify_stable_setup(args.stable_setup)  # Recheck immediately before execution.
            install(args.stable_setup, folders["stable"])
            stable_registration = verify_registration(STABLE, folders["stable"], STABLE_VERSION)
            stable_hash = release.digest(folders["stable"] / "BlockHarbor.exe")
            stable_link_hash = shortcut_hashes(STABLE)
            rejected = install(args.setup, folders["stable"], reject=True)
            assert registered(STABLE) == stable_registration and not registered(DEVELOPMENT), "Rejected install changed product registration"
            assert release.digest(folders["stable"] / "BlockHarbor.exe") == stable_hash, "Rejected install changed the stable EXE"
            assert shortcut_hashes(STABLE) == stable_link_hash, "Rejected install changed stable shortcuts"
            checkpoint("stable-target-rejected", targetRejectionExitCode=rejected)
            install(args.setup, folders["development"])
            verify_registration(DEVELOPMENT, folders["development"], args.version)
            assert release.digest(folders["development"] / "BlockHarbor.exe") == release.digest(args.portable), "Development installer embedded the wrong portable"
            shortcut_hashes(DEVELOPMENT)  # Both ordinary shell entry points must exist.

            with runtime(folders["stable"] / "BlockHarbor.exe", data["stable"], STABLE_VERSION, report) as stable:
                stable_before = seed_user_files(stable, data["stable"], "Stable retained world", "6144")

                def stable_intact():
                    assert stable("api/state")["profiles"][0]["name"] == "Stable retained world", "Stable API state changed"
                    release.verify_upgrade_state(data["stable"], stable_before)
                    assert registered(STABLE) == stable_registration, "Stable registration changed"
                    assert release.digest(folders["stable"] / "BlockHarbor.exe") == stable_hash, "Stable executable changed"
                    assert shortcut_hashes(STABLE) == stable_link_hash, "Stable shortcuts changed"
                    assert vaults["stable"].read(FIXTURE_ORIGIN, credential_name) == [keys["stable"]], "Stable recovery key changed"

                with runtime(folders["development"] / "BlockHarbor.exe", data["development"], args.version, report) as dev:
                    verify_development_state(dev, args.build_id, args.version)
                    dev_before = seed_user_files(dev, data["development"], "Development isolated world", "4096")
                    verify_development_lan(dev)
                    report["developmentInterface"] = dev.verify_interface(args.build_id)
                    assert (data["stable"] / "app").is_dir() and (data["development"] / "app").is_dir(), "Bootstrap caches are not separated"
                    stable_intact()
                    checkpoint("simultaneous-default-root-runtimes", managedDevelopmentUpdates=True,
                               distinctBootstrapDataAndSessions=True, credentialsIsolated=True)

                install(args.setup, folders["development"], upgrade=True)
                verify_registration(DEVELOPMENT, folders["development"], args.version)
                release.verify_upgrade_state(data["development"], dev_before)
                stable_intact()
                with runtime(folders["development"] / "BlockHarbor.exe", data["development"], args.version, report) as dev:
                    verify_development_state(dev, args.build_id, args.version)
                    assert dev("api/state")["profiles"][0]["name"] == "Development isolated world"
                    verify_development_lan(dev)
                stable_intact()
                checkpoint("development-reinstall-preserved-both-products")
                uninstall_app(folders["development"], DEVELOPMENT)
                release.verify_upgrade_state(data["development"], dev_before)
                assert vaults["development"].read(FIXTURE_ORIGIN, credential_name) == [keys["development"]], "App-only removal deleted the development key"
                stable_intact()
                checkpoint("development-app-only-removal")
                install(args.setup, folders["development"])
                full_uninstall(native, folders["development"], DEVELOPMENT, data["development"], owned["development"],
                               version=args.version)
                assert not vaults["development"].targets(), "Full dev removal left its credential namespace"
                stable_intact()
                checkpoint("development-full-removal-preserved-live-stable")

            # Exercise the old released cleanup in the opposite direction too.
            owned["development"] = prepare_data(data["development"])
            install(args.setup, folders["development"])
            with runtime(folders["development"] / "BlockHarbor.exe", data["development"], args.version, report) as dev:
                verify_development_state(dev, args.build_id, args.version)
                dev_before = seed_user_files(dev, data["development"], "Fresh development world", "4096")
                dev_registration = registered(DEVELOPMENT)
                dev_shortcuts = shortcut_hashes(DEVELOPMENT)
                full_uninstall(native, folders["stable"], STABLE, data["stable"], owned["stable"],
                               version=STABLE_VERSION)
                assert not vaults["stable"].targets(), "Full stable removal left its credential namespace"
                assert dev("api/state")["profiles"][0]["name"] == "Fresh development world"
                release.verify_upgrade_state(data["development"], dev_before)
                assert registered(DEVELOPMENT) == dev_registration and shortcut_hashes(DEVELOPMENT) == dev_shortcuts, "Stable removal changed the dev installation"
                assert release.digest(folders["development"] / "BlockHarbor.exe") == release.digest(args.portable), "Stable removal changed the dev executable"
                checkpoint("stable-full-removal-preserved-live-development")
            full_uninstall(native, folders["development"], DEVELOPMENT, data["development"], owned["development"],
                           version=args.version)
            ensure_clean_host()
            checkpoint("owned-fixtures-removed", status="passed")
        finally:
            # Never recursively delete real KnownFolder roots after a failure.
            # Only our temporary app folders and exact synthetic keys are owned.
            for profile in (STABLE, DEVELOPMENT):
                folder = folders[profile.name]
                if (folder / "BlockHarbor.exe").is_file() and (folder / "Uninstall.exe").is_file():
                    try:
                        uninstall_app(folder, profile)
                    except Exception:
                        report.setdefault("cleanupFailures", []).append(profile.name + "-application")
                vault = vaults[profile.name]
                remaining = vault.read(FIXTURE_ORIGIN, credential_name)
                if remaining == [keys[profile.name]]:
                    vault.delete(FIXTURE_ORIGIN, credential_name)
                elif remaining:
                    raise RuntimeError("Synthetic credential changed; automatic cleanup refused")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--setup", type=Path, required=True)
    parser.add_argument("--portable", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--build-id", required=True)
    parser.add_argument("--stable-setup", type=Path, required=True)
    parser.add_argument("--download-stable-setup", action="store_true")
    parser.add_argument("--output", type=Path, default=Path("artifacts/windows-development/isolation.json"))
    args = parser.parse_args()
    from launcher.version import VERSION
    if args.version != VERSION:
        parser.error("Development version must match the current source; the stable baseline remains independently pinned")
    report = {"schema": 1, "status": "failed", "version": args.version, "buildId": args.build_id,
              "stage": "preflight", "completedStages": [], "runtimeShutdowns": [],
              "minecraftLaunched": False, "steamMultiplayerTested": False,
              "dataScope": "owned default-root fixtures on a clean GitHub-hosted Windows runner"}
    try:
        run(args, report)
    except Exception as error:
        report.update(status="failed", errorType=type(error).__name__)
        frames = traceback.extract_tb(error.__traceback__)
        if frames:
            report["failedCheck"] = {"file": Path(frames[-1].filename).name, "line": frames[-1].lineno}
        # No live API token, credential blob, signed URL or user path in reports.
        print("FAIL: Development isolation after " + report["stage"] + " (" + type(error).__name__ + ")", file=sys.stderr)
    finally:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if report["status"] != "passed":
        raise SystemExit(1)
    print("PASS: stable and Development install, run, reinstall and uninstall independently")


if __name__ == "__main__":
    main()
