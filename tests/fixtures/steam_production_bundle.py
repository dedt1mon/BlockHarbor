"""Offline metadata/PE-shape fixture, not an executable or assigned App ID."""
import hashlib
import json
from pathlib import Path
import struct

from launcher import steam_component as component

FIXTURE_APP_ID = 424242


def pe_shape(tag):
    data = bytearray(128)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 0x3C, 64)
    data[64:68] = b"PE\0\0"
    struct.pack_into("<H", data, 68, 0x8664)
    struct.pack_into("<H", data, 88, 0x20B)
    return bytes(data) + tag


def metadata(root, receipt, config):
    raw = (json.dumps(receipt, indent=2) + "\n").encode()
    (root / component.RECEIPT).write_bytes(raw)
    config["receipt"] = {"name": component.RECEIPT, "sha256": hashlib.sha256(raw).hexdigest()}
    (root / component.CONFIG).write_text(json.dumps(config), encoding="utf-8")


def bundle(package, *, enabled=False):
    root = Path(package) / "bundled" / component.DIRECTORY
    root.mkdir(parents=True)
    files = {component.EXECUTABLE: pe_shape(b"fixture executable; never run"),
             component.LIBRARY: pe_shape(b"fixture DLL; not the Steam SDK")}
    for name, data in files.items():
        (root / name).write_bytes(data)
    receipt = {"schema": 1, "mode": "production", "appId": FIXTURE_APP_ID,
               "protocolVersion": 1, "namespace": component.namespace(FIXTURE_APP_ID),
               "target": "windows-x64", "sdkVersion": "1.65", "productionReady": False,
               "steamTwoClientAcceptance": "NOT_RUN",
               "files": {name: {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                         for name, data in files.items()}}
    config = {"schema": 1, "mode": "production", "enabled": enabled, "appId": FIXTURE_APP_ID,
              "protocolVersion": 1, "launchContext": "steam-client"}
    metadata(root, receipt, config)
    return root, receipt, config
