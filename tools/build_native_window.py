"""Cross-build the small Win32 WebView2 host without .NET, MSVC or Go modules.

Only the official pinned x64 loader and redistribution notices are extracted
from the Microsoft SDK. The Evergreen Runtime itself is never downloaded or
installed by this builder or the application.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from urllib.request import urlopen
from zipfile import ZipFile

try:
    from .windows_resources import write_object
    from .product_identity import make_identity, source_identity, write_go_identity
except ImportError:
    from windows_resources import write_object
    from product_identity import make_identity, source_identity, write_go_identity

TOOLS = Path(__file__).resolve().parent
MAX_PACKAGE = 24 * 1024 * 1024

# The host deliberately uses the stable COM interfaces. Validate the exact
# hand-written call positions against the pinned official C declarations before
# compiling, without adding a generated wrapper or a network-dependent unit test.
ABI_METHODS = {
    "ICoreWebView2Environment": {"CreateCoreWebView2Controller": "envCreateController", "get_BrowserVersionString": "envBrowserVersion"},
    "ICoreWebView2Environment7": {"get_UserDataFolder": "env7UserDataFolder"},
    "ICoreWebView2Controller": {"put_IsVisible": "controllerVisible", "put_Bounds": "controllerBounds",
        "MoveFocus": "controllerFocus", "NotifyParentWindowPositionChanged": "controllerPositionChanged",
        "Close": "controllerClose", "get_CoreWebView2": "controllerCore"},
    "ICoreWebView2Controller2": {"put_DefaultBackgroundColor": "controller2Background"},
    "ICoreWebView2": {"get_Settings": "coreSettings", "Navigate": "coreNavigate",
        "add_NavigationStarting": "coreNavigationStarting", "add_NavigationCompleted": "coreNavigationCompleted",
        "add_ProcessFailed": "coreProcessFailed", "add_NewWindowRequested": "coreNewWindow",
        "add_DocumentTitleChanged": "coreTitleChanged", "get_DocumentTitle": "coreTitle", "add_WindowCloseRequested": "coreWindowClose"},
    "ICoreWebView2Settings": {"put_AreDefaultScriptDialogsEnabled": 8, "put_IsStatusBarEnabled": 10,
        "put_AreDevToolsEnabled": 12, "put_AreDefaultContextMenusEnabled": 14,
        "put_AreHostObjectsAllowed": 16, "put_IsZoomControlEnabled": 18, "put_IsBuiltInErrorPageEnabled": 20},
    "ICoreWebView2Settings3": {"put_AreBrowserAcceleratorKeysEnabled": 24},
    "ICoreWebView2Settings5": {"put_IsPasswordAutosaveEnabled": 26, "put_IsGeneralAutofillEnabled": 28, "put_IsPinchZoomEnabled": 30},
    "ICoreWebView2Settings6": {"put_IsSwipeNavigationEnabled": 32},
    "ICoreWebView2Settings9": {"put_IsNonClientRegionSupportEnabled": "settings9NonClientRegion"},
    "ICoreWebView2NavigationStartingEventArgs": {"get_Uri": 3, "get_IsUserInitiated": 4, "put_Cancel": 8},
    "ICoreWebView2NewWindowRequestedEventArgs": {"get_Uri": 3, "put_Handled": 6, "get_IsUserInitiated": 8},
    "ICoreWebView2NavigationCompletedEventArgs": {"get_IsSuccess": 3},
    "ICoreWebView2ProcessFailedEventArgs": {"get_ProcessFailedKind": 3},
}


def validate_abi_header(header, source, methods=ABI_METHODS):
    constants = {name: int(value) for name, value in re.findall(r"^\s*(\w+)\s*=\s*(\d+)\s*(?://.*)?$", source, re.MULTILINE)}
    interfaces = dict((iid.lower(), name) for iid, name in re.findall(r'MIDL_INTERFACE\("([0-9a-fA-F-]{36})"\)\s*(\w+)\s*:', header))

    def slots(interface):
        match = re.search(r"typedef struct " + re.escape(interface) + r"Vtbl\s*\{(.*?)\}\s*" + re.escape(interface) + r"Vtbl;", header, re.DOTALL)
        if not match:
            raise ValueError("Missing WebView2 SDK interface: " + interface)
        return re.findall(r"\(\s*STDMETHODCALLTYPE\s*\*(\w+)\s*\)", match[1])

    for interface, members in methods.items():
        actual = slots(interface)
        for name, expected in members.items():
            position = constants.get(expected) if isinstance(expected, str) else expected
            if position is None or position >= len(actual) or actual[position] != name:
                raise ValueError("WebView2 host ABI does not match SDK: " + interface + "." + name)
    for iid in set(re.findall(r'"([0-9a-fA-F-]{36})"', source)) - {"00000000-0000-0000-c000-000000000046"}:
        interface = interfaces.get(iid.lower())
        if not interface:
            raise ValueError("WebView2 host IID does not exist in pinned SDK")
        if interface.endswith("Handler") and slots(interface) != ["QueryInterface", "AddRef", "Release", "Invoke"]:
            raise ValueError("WebView2 callback ABI does not match SDK")


def validate_sdk_abi(package, lock):
    with ZipFile(package) as archive:
        metadata = lock["abi_header"]
        info = archive.getinfo(metadata["member"])
        if info.file_size > 4 * 1024 * 1024:
            raise ValueError("Unexpected WebView2 SDK header size")
        header = archive.read(info)
    if sha256(header).hexdigest() != metadata["sha256"]:
        raise ValueError("WebView2 ABI header does not match its pinned SHA-256")
    validate_abi_header(header.decode("utf-8-sig"), (TOOLS / "native_window_windows.go").read_text(encoding="utf-8"))


def sdk_package(cache, lock):
    cache = Path(cache)
    cache.mkdir(parents=True, exist_ok=True)
    package = cache / lock["file"]
    if package.is_file() and package.stat().st_size <= MAX_PACKAGE:
        if sha256(package.read_bytes()).hexdigest() == lock["sha256"]:
            return package
    with urlopen(lock["url"], timeout=90) as response:
        data = response.read(MAX_PACKAGE + 1)
    if len(data) > MAX_PACKAGE or sha256(data).hexdigest() != lock["sha256"]:
        raise ValueError("WebView2 SDK package does not match its pinned SHA-256")
    with tempfile.NamedTemporaryFile(dir=cache, delete=False) as stream:
        staged = Path(stream.name)
        stream.write(data)
    try:
        os.replace(staged, package)
    finally:
        staged.unlink(missing_ok=True)
    return package


def sdk_destination_parts(raw):
    """Validate the lock's POSIX spelling before native Windows normalization."""
    if not isinstance(raw, str) or any(character in raw for character in ("\\", ":", "\0")):
        raise ValueError("Invalid WebView2 SDK destination")
    parts = tuple(raw.split("/"))
    # Empty components reject absolute/UNC paths and noncanonical separators;
    # ':' also rejects Windows drive-relative paths and alternate data streams.
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError("Invalid WebView2 SDK destination")
    return parts


def install_loader(package, runtime, lock):
    """Validate all selected members before writing any of them."""
    package, runtime = Path(package), Path(runtime)
    if package.stat().st_size > MAX_PACKAGE or sha256(package.read_bytes()).hexdigest() != lock["sha256"]:
        raise ValueError("WebView2 SDK package does not match its pinned SHA-256")
    contents = []
    with ZipFile(package) as archive:
        for member, metadata in lock["members"].items():
            destination = sdk_destination_parts(metadata["destination"])
            info = archive.getinfo(member)
            if info.file_size > 1024 * 1024 or archive.namelist().count(member) != 1:
                raise ValueError("Invalid WebView2 SDK member")
            data = archive.read(member)
            if sha256(data).hexdigest() != metadata["sha256"]:
                raise ValueError("WebView2 SDK member does not match its pinned SHA-256")
            contents.append((destination, data))
    for destination, data in contents:
        target = runtime.joinpath(*destination)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    notices = runtime / "webview2-notices"
    notices.mkdir(parents=True, exist_ok=True)
    (notices / "sdk.json").write_text(json.dumps({key: lock[key] for key in ("package", "version", "url", "sha256")},
                                               indent=2) + "\n", encoding="utf-8")


def build_native_window(go, cache, stage, *, identity=None):
    identity = identity or make_identity("stable")
    stage = Path(stage).resolve()
    lock = json.loads((TOOLS / "webview2-lock.json").read_text(encoding="utf-8"))
    package = sdk_package(cache, lock)
    validate_sdk_abi(package, lock)
    runtime = stage / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    install_loader(package, runtime, lock)
    output = runtime / "BlockHarborWindow.exe"
    environment = {**os.environ, "GOOS": "windows", "GOARCH": "amd64", "GOAMD64": "v1",
                   "CGO_ENABLED": "0", "GOTOOLCHAIN": "local", "GOWORK": "off", "GOFLAGS": "",
                   "GOPROXY": "off", "GOSUMDB": "off"}
    with tempfile.TemporaryDirectory(prefix="bh-native-host-", dir=stage.parent) as temporary:
        source = Path(temporary)
        for name in ("native_window_windows.go", "native_window_policy.go"):
            shutil.copyfile(TOOLS / name, source / name)
        write_go_identity(source / "product_identity.go", identity.profile)
        (source / "go.mod").write_text("module blockharbor-native-window\n\ngo 1.20\n", encoding="ascii")
        write_object(TOOLS.parent / "ui" / "icon.ico", source / "windows_amd64.syso",
                     profile=identity.profile, build_id=identity.build_id)
        subprocess.run([str(go), "build", "-trimpath", "-buildvcs=false", "-ldflags",
                        "-H=windowsgui -s -w -buildid=", "-o", str(output), "."],
                       check=True, cwd=source, env=environment)
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--go", default="go")
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--stage", type=Path, required=True)
    parser.add_argument("--profile", choices=("stable", "development"), default="stable")
    parser.add_argument("--build-id")
    args = parser.parse_args()
    print(build_native_window(args.go, args.cache, args.stage,
                              identity=source_identity(args.profile, args.build_id)))
