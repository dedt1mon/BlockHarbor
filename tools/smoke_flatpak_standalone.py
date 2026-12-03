#!/usr/bin/env python3
"""Install the actual standalone bundle after the local repository has stopped.

The Flatpak installation is isolated in a new temporary FLATPAK_USER_DIR.
The official GNOME runtime may be downloaded; this is not a no-network claim.
No application source, existing installation, GPG policy or sandbox permission
is changed. The packaged process reads its own package-info.json only.
"""
from __future__ import annotations

import argparse
import configparser
import ctypes
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit

from build_flatpak import APP_ID, RUNTIME, RUNTIME_REPO


def stopped_loopback(url):
    parsed = urlsplit(url)
    if (parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "::1"}
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.path not in {"", "/"} or not parsed.port):
        raise ValueError("The previous update test must identify its exact loopback repository")
    try:
        connection = socket.create_connection((parsed.hostname, parsed.port), timeout=2)
    except ConnectionRefusedError:
        return
    else:
        connection.close()
        raise ValueError("The update repository is still listening; stop it before the standalone test")


def validate_bundle_receipts(update, build, bundle):
    if (update.get("kind") != "local-signed-flatpak-update" or update.get("status") != "PASS"
            or update.get("publicChannel") is not False or update.get("appId") != APP_ID
            or not update.get("newCommit") or update.get("newCommit") == update.get("oldCommit")):
        raise ValueError("First complete the signed local repository update test")
    if (build.get("sourceDirty") is not False or build.get("appId") != APP_ID
            or build.get("ostreeCommit") != update["newCommit"]):
        raise ValueError("Build receipt must describe the same clean-source updated package")
    bundle = Path(bundle)
    receipt = build.get("bundle", {})
    if (bundle.is_symlink() or not bundle.is_file() or bundle.name != receipt.get("file")
            or bundle.stat().st_size != receipt.get("bytes")
            or hashlib.sha256(bundle.read_bytes()).hexdigest() != receipt.get("sha256")):
        raise ValueError("Standalone bundle bytes do not match the build receipt")


def inspect_bundle(bundle_path):
    """Read the public libflatpak BundleRef API without installing the bundle."""
    gio = ctypes.CDLL("libgio-2.0.so.0")
    gobject = ctypes.CDLL("libgobject-2.0.so.0")
    glib = ctypes.CDLL("libglib-2.0.so.0")
    flatpak = ctypes.CDLL("libflatpak.so.0")
    gio.g_file_new_for_path.argtypes = [ctypes.c_char_p]
    gio.g_file_new_for_path.restype = ctypes.c_void_p
    gobject.g_object_unref.argtypes = [ctypes.c_void_p]
    gobject.g_object_unref.restype = None
    glib.g_error_free.argtypes = [ctypes.c_void_p]
    glib.g_error_free.restype = None
    flatpak.flatpak_bundle_ref_new.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    flatpak.flatpak_bundle_ref_new.restype = ctypes.c_void_p
    file = gio.g_file_new_for_path(os.fsencode(bundle_path))
    error = ctypes.c_void_p()
    bundle = None
    try:
        bundle = flatpak.flatpak_bundle_ref_new(file, ctypes.byref(error))
        if not bundle:
            raise ValueError("libflatpak rejected the standalone bundle")
        result = {}
        for field, name in (("origin", "flatpak_bundle_ref_get_origin"),
                            ("runtimeRepo", "flatpak_bundle_ref_get_runtime_repo_url"),
                            ("commit", "flatpak_ref_get_commit"),
                            ("appId", "flatpak_ref_get_name"),
                            ("architecture", "flatpak_ref_get_arch"),
                            ("branch", "flatpak_ref_get_branch")):
            function = getattr(flatpak, name)
            function.argtypes = [ctypes.c_void_p]
            function.restype = ctypes.c_char_p
            value = function(bundle)
            result[field] = value.decode("utf-8") if value is not None else None
        return result
    finally:
        if bundle:
            gobject.g_object_unref(bundle)
        if file:
            gobject.g_object_unref(file)
        if error:
            glib.g_error_free(error)


def signing_configuration(installation, origin_name):
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(Path(installation) / "repo" / "config", encoding="utf-8")
    section = 'remote "' + origin_name + '"'
    if (not parser.has_section(section) or not parser.getboolean(section, "gpg-verify", fallback=False)
            or not parser.getboolean(section, "gpg-verify-summary", fallback=False)):
        raise ValueError("Standalone installation did not retain signature verification")
    origin = parser.get(section, "url", fallback="") or None
    if origin is not None:
        raise ValueError("The internal standalone bundle unexpectedly acquired an update URL")
    return {"origin": origin, "gpgVerify": True, "gpgVerifySummary": True}


def command(arguments, environment, *, capture=False, timeout=900):
    print("+ " + " ".join(map(str, arguments)), flush=True)
    try:
        result = subprocess.run(list(map(str, arguments)), env=environment, check=True,
                                capture_output=capture, text=True, timeout=timeout)
    except subprocess.CalledProcessError as exc:
        if capture and exc.stderr:
            print(exc.stderr[-6000:], file=sys.stderr)
        raise
    return result.stdout.strip() if capture else None


def smoke(update_report, build_report, bundle, output):
    output = Path(output)
    if output.exists():
        raise ValueError("Do not overwrite an existing standalone installation report")
    output.parent.mkdir(parents=True, exist_ok=True)
    result = {"schema": 1, "kind": "standalone-flatpak-install", "status": "RUNNING",
              "publicChannel": False, "origin": None,
              "notValidated": ["installation without an available GNOME runtime or runtime network access",
                  "portal file selection", "Microsoft sign-in", "Minecraft world", "physical GPU",
                  "Ubuntu desktop", "Fedora KDE", "Steam Deck Desktop Mode", "Steam Deck Gaming Mode"]}
    try:
        update = json.loads(Path(update_report).read_text("utf-8"))
        build = json.loads(Path(build_report).read_text("utf-8"))
        bundle = Path(bundle).absolute()
        validate_bundle_receipts(update, build, bundle)
        stopped_loopback(update["repositoryUrl"])
        metadata = inspect_bundle(bundle)
        if (metadata["origin"] is not None or metadata["runtimeRepo"] != RUNTIME_REPO
                or metadata["commit"] != update["newCommit"] or metadata["appId"] != APP_ID
                or metadata["architecture"] != "x86_64" or metadata["branch"] != "test"):
            raise ValueError("Standalone bundle identity or repository metadata differs from the tested package")
        result.update(bundleMetadata=metadata, appId=APP_ID, bundle=build["bundle"],
                      sourceCommit=build["sourceCommit"], localRepositoryStopped=True)
        with tempfile.TemporaryDirectory(prefix="blockharbor-standalone-", dir=output.parent) as temporary:
            installation = Path(temporary) / "installation"
            environment = {**os.environ, "FLATPAK_USER_DIR": str(installation)}
            result["stage"] = "signed-runtime-install"
            command(["flatpak", "remote-add", "--user", "--if-not-exists", "flathub", RUNTIME_REPO], environment)
            command(["flatpak", "install", "--user", "--noninteractive", "--assumeyes", "flathub", RUNTIME], environment)
            # The normal install command must obtain the application from the
            # file itself. No disabled GPG checks, host access or no-pull shortcut.
            stopped_loopback(update["repositoryUrl"])
            result["stage"] = "consumer-bundle-install"
            command(["flatpak", "install", "--user", "--noninteractive", "--assumeyes", bundle], environment)
            commit = command(["flatpak", "info", "--user", "--show-commit", APP_ID], environment, capture=True, timeout=30)
            if commit != update["newCommit"]:
                raise ValueError("The consumer install did not deploy the verified bundle commit")
            origin_name = command(["flatpak", "info", "--user", "--show-origin", APP_ID], environment, capture=True, timeout=30)
            result["signatureVerification"] = signing_configuration(installation, origin_name)
            result["stage"] = "read-installed-package"
            script = "import json; from pathlib import Path; print(Path('/app/share/blockharbor/package-info.json').read_text())"
            package = json.loads(command(["flatpak", "run", "--user", "--command=python3", APP_ID, "-c", script],
                                         environment, capture=True, timeout=40))
            if any(package.get(key) != build.get(key) for key in ("appId", "version", "sourceCommit", "sourceDirty", "buildLabel")):
                raise ValueError("The installed process did not read the expected package identity")
            result.update(status="PASS", stage="complete", installedCommit=commit, installedPackage=package,
                          installationIsolated=True, originName=origin_name,
                          checks={"bundleDigest": "PASS", "loopbackRepositoryStopped": "PASS",
                                  "ordinaryConsumerInstall": "PASS", "gpgVerificationRetained": "PASS",
                                  "expectedCommit": "PASS", "installedPackageRead": "PASS"})
    except BaseException as exc:
        result.update(status="FAILED", error=str(exc) or type(exc).__name__)
        raise
    finally:
        with output.open("x", encoding="utf-8") as stream:
            json.dump(result, stream, indent=2)
            stream.write("\n")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--update-report", required=True, type=Path)
    parser.add_argument("--build-report", required=True, type=Path)
    parser.add_argument("--bundle", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(smoke(args.update_report, args.build_report, args.bundle, args.output), indent=2))
