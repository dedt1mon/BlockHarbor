"""Inspect one publisher-bundled Steam component; never select it from user data.

An absent or disabled bundle is normal. File hashes detect a changed bundle,
not publisher identity or Valve approval. A test installer may be explicitly
enabled while live acceptance remains NOT_RUN; those are different decisions.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
import json
from pathlib import Path
import re
import stat
import struct
import sys

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
DIRECTORY = "steam-component"
CONFIG = "steam-component.json"
RECEIPT = "steam-component-build.json"
EXECUTABLE = "blockharbor-steam.exe"
LIBRARY = "steam_api64.dll"
PROTOCOL_VERSION = 1
MAX_METADATA = 32 * 1024
MAX_BINARY = 128 * 1024 * 1024
HEX256 = re.compile(r"[0-9a-f]{64}\Z")


class ComponentUnavailable(ValueError):
    """Bounded reason code suitable for a caller-owned localized UI message."""


def app_id(value):
    if type(value) is not int or not 1 <= value < 2**32 or value == 480:
        raise ComponentUnavailable("steam-component-app-id-invalid")
    return value


def namespace(value):
    return "blockharbor-bridge-production-v1:" + str(app_id(value))


def _plain_path(path, *, directory=False):
    # Inspect the supplied spelling before resolving Windows aliases; a junction
    # in any component must not be hidden by canonicalization.
    for part in reversed((path, *path.parents)):
        info = part.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ComponentUnavailable("steam-component-path-redirected")
    info = path.stat()
    if directory:
        if not stat.S_ISDIR(info.st_mode):
            raise ComponentUnavailable("steam-component-directory-invalid")
    elif not stat.S_ISREG(info.st_mode):
        raise ComponentUnavailable("steam-component-file-invalid")
    return path.resolve(strict=True)


def _bytes(path, maximum):
    path = _plain_path(path)
    with path.open("rb") as source:
        data = source.read(maximum + 1)
    if not data or len(data) > maximum:
        raise ComponentUnavailable("steam-component-file-size-invalid")
    return data


def _json(data):
    def pairs(rows):
        result = {}
        for key, value in rows:
            if key in result:
                raise ComponentUnavailable("steam-component-duplicate-key")
            result[key] = value
        return result
    try:
        result = json.loads(data.decode("utf-8"), object_pairs_hook=pairs)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise ComponentUnavailable("steam-component-json-invalid") from error
    if not isinstance(result, dict):
        raise ComponentUnavailable("steam-component-json-invalid")
    return result


def _sha(data, expected):
    return (type(expected) is str and HEX256.fullmatch(expected) is not None
            and hmac.compare_digest(hashlib.sha256(data).hexdigest(), expected))


def _pe64(data):
    if len(data) < 64 or data[:2] != b"MZ":
        return False
    offset = struct.unpack_from("<I", data, 0x3C)[0]
    if not 64 <= offset <= len(data) - 26 or data[offset:offset + 4] != b"PE\0\0":
        return False
    return (struct.unpack_from("<H", data, offset + 4)[0] == 0x8664
            and struct.unpack_from("<H", data, offset + 24)[0] == 0x20B)


@dataclass(frozen=True)
class Component:
    directory: Path
    executable: Path
    app_id: int
    enabled: bool
    production_ready: bool
    two_client_acceptance: str


def inspect_component():
    """Read only the fixed application bundle. No path, env or HTTP override."""
    root = PACKAGE_ROOT / "bundled" / DIRECTORY
    if not root.exists():
        raise ComponentUnavailable("steam-component-not-bundled")
    root = _plain_path(root, directory=True)
    expected_names = {CONFIG, RECEIPT, EXECUTABLE, LIBRARY}
    if {path.name for path in root.iterdir()} != expected_names:
        raise ComponentUnavailable("steam-component-file-set-invalid")
    config = _json(_bytes(root / CONFIG, MAX_METADATA))
    if (set(config) != {"schema", "mode", "enabled", "appId", "protocolVersion", "launchContext", "receipt"}
            or type(config.get("schema")) is not int or config["schema"] != 1
            or config.get("mode") != "production" or type(config.get("enabled")) is not bool
            or type(config.get("protocolVersion")) is not int or config["protocolVersion"] != PROTOCOL_VERSION
            or config.get("launchContext") != "steam-client"):
        raise ComponentUnavailable("steam-component-config-invalid")
    identity = app_id(config.get("appId"))
    reference = config.get("receipt")
    if not isinstance(reference, dict) or set(reference) != {"name", "sha256"} or reference.get("name") != RECEIPT:
        raise ComponentUnavailable("steam-component-receipt-reference-invalid")
    raw_receipt = _bytes(root / RECEIPT, MAX_METADATA)
    if not _sha(raw_receipt, reference.get("sha256")):
        raise ComponentUnavailable("steam-component-receipt-changed")
    receipt = _json(raw_receipt)
    if (type(receipt.get("schema")) is not int or receipt["schema"] != 1
            or receipt.get("mode") != "production" or app_id(receipt.get("appId")) != identity
            or type(receipt.get("protocolVersion")) is not int or receipt["protocolVersion"] != PROTOCOL_VERSION
            or receipt.get("namespace") != namespace(identity) or receipt.get("target") != "windows-x64"
            or receipt.get("sdkVersion") != "1.65" or type(receipt.get("productionReady")) is not bool
            or type(receipt.get("steamTwoClientAcceptance")) is not str
            or receipt["steamTwoClientAcceptance"] not in {"NOT_RUN", "PASS", "FAIL"}):
        raise ComponentUnavailable("steam-component-receipt-invalid")
    files = receipt.get("files")
    if not isinstance(files, dict) or set(files) != {EXECUTABLE, LIBRARY}:
        raise ComponentUnavailable("steam-component-file-set-invalid")
    for name, record in files.items():
        if (not isinstance(record, dict) or set(record) != {"size", "sha256"}
                or type(record.get("size")) is not int or not 0 < record["size"] <= MAX_BINARY):
            raise ComponentUnavailable("steam-component-binary-record-invalid")
        data = _bytes(root / name, MAX_BINARY)
        if len(data) != record["size"] or not _sha(data, record.get("sha256")):
            raise ComponentUnavailable("steam-component-binary-changed")
        if not _pe64(data):
            raise ComponentUnavailable("steam-component-windows-x64-required")
    return Component(root, root / EXECUTABLE, identity, config["enabled"],
                     receipt["productionReady"], receipt["steamTwoClientAcceptance"])


def require_component():
    if sys.platform != "win32" or struct.calcsize("P") != 8:
        raise ComponentUnavailable("steam-component-windows-x64-required")
    component = inspect_component()
    if not component.enabled:
        raise ComponentUnavailable("steam-component-disabled")
    return component


def capability():
    """Bundle readiness only; a service must still prove a live Steam context."""
    try:
        component = require_component()
    except (OSError, ValueError) as error:
        reason = str(error) if isinstance(error, ComponentUnavailable) else "steam-component-unreadable"
        return {"available": False, "mode": "production", "appId": None,
                "reason": reason, "twoClientAcceptance": "NOT_RUN"}
    return {"available": True, "mode": "production", "appId": component.app_id,
            "productionReady": component.production_ready,
            "twoClientAcceptance": component.two_client_acceptance,
            "requiresSteamContext": True}
