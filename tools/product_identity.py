"""Generate native identity constants from the runtime's fixed profiles."""

from __future__ import annotations

import io
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

PROJECT = Path(__file__).resolve().parents[1]
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

from launcher.product import (BuildIdentity, MAX_METADATA_BYTES, METADATA_PATH,
                              decode_identity, encode_identity, get_profile, make_identity)

try:
    from .windows_payload import inspect_payload
except ImportError:
    from windows_payload import inspect_payload


def source_identity(name="stable", build_id=None):
    get_profile(name)
    if build_id is None:
        try:
            build_id = subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=PROJECT, text=True,
                stderr=subprocess.DEVNULL, timeout=10,
            ).strip()
        except (OSError, subprocess.SubprocessError):
            build_id = ""
    return make_identity(name, build_id)


def write_metadata(stage, identity):
    target = Path(stage) / METADATA_PATH
    data = encode_identity(identity)
    if target.exists() and target.read_bytes() != data:
        raise ValueError("Staged product metadata does not match the selected build profile")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target


def go_identity_source(profile):
    if profile != get_profile(profile.name):
        raise ValueError("Native identity must use a fixed product profile")
    values = {
        "productName": profile.name,
        "productDataDirectory": profile.data_directory,
        "productDisplayName": profile.display_name,
        "productRegistryKey": profile.app_registry_key,
        "productUninstallRegistryKey": profile.uninstall_registry_key,
        "productInstallerMutex": profile.installer_mutex,
        "productBootstrapMutexPrefix": profile.bootstrap_mutex_prefix,
        "productCredentialPrefix": profile.credential_prefix,
        "productAppUserModelID": profile.app_user_model_id,
        "productWindowClass": profile.window_class,
    }
    # JSON and Go string literals agree for these validated ASCII constants.
    width = max(map(len, values))
    return ("// Code generated from launcher/product.py; DO NOT EDIT.\npackage main\n\nconst (\n"
            + "".join(f"\t{name:<{width}} = {json.dumps(value)}\n" for name, value in values.items()) + ")\n")


def write_go_identity(path, profile):
    target = Path(path)
    target.write_text(go_identity_source(profile), encoding="utf-8")
    return target


def read_packaged_identity(path):
    data = Path(path).read_bytes()
    payload = inspect_payload(data)
    with ZipFile(io.BytesIO(data[payload.start:payload.footer])) as archive:
        matches = [info for info in archive.infolist() if info.filename.casefold() == METADATA_PATH.casefold()]
        if not matches:
            # Historical stable releases predate profile metadata.
            return make_identity("stable")
        if len(matches) != 1 or matches[0].filename != METADATA_PATH:
            raise ValueError("Ambiguous packaged product metadata")
        info = matches[0]
        if info.is_dir() or info.file_size > MAX_METADATA_BYTES:
            raise ValueError("Invalid packaged product metadata size")
        with archive.open(info) as stream:
            return decode_identity(stream.read(MAX_METADATA_BYTES + 1))
