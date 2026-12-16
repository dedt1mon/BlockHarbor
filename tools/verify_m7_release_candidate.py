"""Verify local Windows release bytes without publishing or installing them.

The supplied directory must contain the ordinary stable-profile portable and
installer. Native migration and game acceptance are separate gates. The updater
is exercised with finite local responses; no release URL is requested.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
from html.parser import HTMLParser
import io
import json
from pathlib import Path
import re
import stat
import struct
import subprocess
import sys
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from launcher import product, updates
from tools import (prepare_release_downloads, product_identity,
                   release_update_manifest, verify_installer_languages,
                   windows_payload, windows_signing)

FORMAT = "BlockHarborM7ReleaseCandidate/1"
VERSION = "3.0.1"
BASELINE = "2.7.14"
MAX_REPORT = 2 * 1024**2
MAX_BINARY = 512 * 1024**2
CHECKS = (
    "exact-stable-profile-and-build", "packaged-runtime-and-static-ui-version",
    "native-portable-and-installer-version-resources", "ten-installer-languages",
    "actual-executable-signature-inspection", "local-update-manifest",
    "updater-api-digest-and-checksum-readers", "updater-public-manifest-reader",
    "exact-windows-download-allowlist", "unchanged-input-bytes-and-sources",
)
SOURCE_NAMES = frozenset({
    ".github/workflows/audit-validation.yml", ".github/workflows/release.yml",
    "main.py", "launcher/version.py", "launcher/product.py", "launcher/updates.py",
    "launcher/room_transport.py", "ui/app.js", "tools/public_steam_policy.py",
    "launcher/update_cache.py", "launcher/transfers.py", "launcher/lifecycle.py",
    "launcher/tls.py", "ui/index.html", "tools/build_windows.py",
    "tools/build_installer.py", "tools/product_identity.py", "tools/windows_payload.py",
    "tools/windows_resources.py", "tools/windows_signing.py", "tools/installer_windows.nsi",
    "tools/installer_localization.py", "tools/installer-locales.json",
    "tools/verify_installer_languages.py", "tools/release_update_manifest.py",
    "tools/prepare_release_downloads.py", "tools/verify_m7_release_candidate.py",
    "tests/test_m7_release_candidate.py",
    "tools/smoke_windows_m7_upgrade.py", "tests/test_windows_m7_upgrade_smoke.py",
    "tools/smoke_windows_release.py", "tests/test_room_feature_policy.py",
    "tests/test_public_steam_policy.py", "tests/test_product_profiles.py", "tests/ui-steam-release.cjs",
})


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _hash(value):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _unique(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, "Duplicate JSON key")
        result[key] = value
    return result


def _read(path, maximum):
    path = Path(path)
    before = path.lstat()
    _require(stat.S_ISREG(before.st_mode) and not path.is_symlink()
             and not getattr(before, "st_file_attributes", 0) & 0x400
             and 0 < before.st_size <= maximum, "Expected a bounded regular file: " + path.name)
    with path.open("rb") as stream:
        raw = stream.read(maximum + 1)
    after = path.lstat()
    _require(len(raw) == before.st_size and len(raw) <= maximum
             and (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
             == (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns),
             "File changed while reading: " + path.name)
    return raw


def _record(path):
    raw = _read(path, MAX_BINARY)
    return {"name": Path(path).name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def _json(raw):
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique,
                          parse_constant=lambda _value: (_ for _ in ()).throw(ValueError("Nonfinite JSON")))
    except RecursionError as error:
        raise ValueError("Candidate JSON nesting exceeds its limit") from error


def _write_json(path, value):
    raw = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    _require(len(raw) <= MAX_REPORT, "Candidate metadata exceeds its size limit")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(raw)


def source_hashes(root=ROOT):
    root = Path(root)
    return {name: hashlib.sha256(_read(root / name, 2 * 1024**2)).hexdigest()
            for name in sorted(SOURCE_NAMES)}


def _commit(root):
    value = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root,
                                    text=True, stderr=subprocess.DEVNULL, timeout=10).strip()
    _require(re.fullmatch(r"[a-f0-9]{40}", value) is not None, "Missing exact source commit")
    return value


def _version_values(raw):
    tree = ast.parse(raw.decode("utf-8-sig"), filename="launcher/version.py")
    result = {}
    for index, node in enumerate(tree.body):
        if (index == 0 and isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
                and type(node.value.value) is str):
            continue
        _require(isinstance(node, ast.Assign) and len(node.targets) == 1
                 and isinstance(node.targets[0], ast.Name)
                 and node.targets[0].id in {"VERSION", "DATA_SCHEMA"}
                 and node.targets[0].id not in result and isinstance(node.value, ast.Constant),
                 "Version module must contain only unique literal version and schema")
        result[node.targets[0].id] = node.value.value
    _require(set(result) == {"VERSION", "DATA_SCHEMA"} and result["VERSION"] == VERSION
             and type(result["DATA_SCHEMA"]) is int and 1 <= result["DATA_SCHEMA"] <= 10000,
             "Candidate source version or data schema is invalid")
    return result


class _UIVersion(HTMLParser):
    def __init__(self):
        super().__init__()
        self.values = []
        self.active = False

    def handle_starttag(self, tag, attrs):
        if any(key == "data-app-version" for key, _value in attrs):
            _require(tag == "span" and not self.active, "Invalid static application version element")
            self.values.append("")
            self.active = True
        elif self.active:
            raise ValueError("Nested markup in static application version")

    def handle_endtag(self, tag):
        if self.active:
            _require(tag == "span", "Invalid static application version closing tag")
            self.active = False

    def handle_data(self, data):
        if self.active:
            self.values[-1] += data


def _ui_version(raw):
    parser = _UIVersion()
    parser.feed(raw.decode("utf-8-sig"))
    parser.close()
    _require(not parser.active and parser.values == [VERSION], "Static UI version differs from candidate")
    return VERSION


def _portable(path, root, build_id):
    identity = product_identity.read_packaged_identity(path)
    _require(identity == product.make_identity("stable", build_id), "Candidate must have exact stable profile and build ID")
    _require(product_identity.read_packaged_version(path) == VERSION,
             "Portable runtime version differs from installer version")
    data = _read(path, MAX_BINARY)
    payload = windows_payload.inspect_payload(data)
    selected = {}
    with ZipFile(io.BytesIO(data[payload.start:payload.footer])) as archive:
        members = archive.infolist()
        _require(len(members) <= 8192, "Too many portable payload members")
        for name, maximum in (("launcher/version.py", 8192), ("ui/index.html", 2 * 1024**2)):
            matches = [entry for entry in members if entry.filename.casefold() == name]
            _require(len(matches) == 1 and matches[0].filename == name and not matches[0].is_dir()
                     and 0 < matches[0].file_size <= maximum, "Missing or ambiguous packaged source: " + name)
            with archive.open(matches[0]) as stream:
                raw = stream.read(maximum + 1)
            _require(len(raw) == matches[0].file_size and raw == _read(Path(root) / name, maximum),
                     "Packaged source differs from current source: " + name)
            selected[name] = raw
    values = _version_values(selected["launcher/version.py"])
    _ui_version(selected["ui/index.html"])
    _require(values["DATA_SCHEMA"] == updates.DATA_SCHEMA, "Updater and source data schemas differ")
    return {"profile": "stable", "buildId": build_id, "version": VERSION,
            "dataSchema": values["DATA_SCHEMA"], "staticUiVersion": VERSION,
            "payloadSha256": payload.digest.hex()}


def _text(node):
    raw = node["value"]
    _require(node["type"] == 1 and raw.endswith(b"\0\0"), "Missing terminated version-resource text")
    value = raw[:-2].decode("utf-16-le")
    _require("\0" not in value, "Embedded NUL in version-resource text")
    return value


def _native_versions(path, *, installer):
    # The shared PE reader checks AMD64/PE32+ headers and bounded sections even
    # when this file is the NSIS installer rather than a launcher overlay.
    windows_payload._package_boundary(_read(path, MAX_BINARY))
    resources = verify_installer_languages.read_version_resources(Path(path))
    languages = sorted(language for _name, language, _raw in resources)
    expected_languages = sorted(value[1] for value in verify_installer_languages.LANGUAGES.values()) if installer else [1033]
    _require(languages == expected_languages, "Unexpected native version-resource languages")
    major, minor, patch = map(int, VERSION.split("."))
    numeric = ((major << 16) | minor, patch << 16)
    for _name, _language, raw in resources:
        block = verify_installer_languages.parse_version_block(raw)
        _require(block["key"] == "VS_VERSION_INFO" and block["type"] == 0
                 and block["length"] == len(raw) and len(block["value"]) == 52,
                 "Invalid native version-resource root")
        fixed = struct.unpack("<13I", block["value"])
        # NSIS 3.13 writes zero for dwStrucVersion. The Go launcher always
        # writes 1.0. This field is independent of both 64-bit version pairs.
        _require(fixed[0] == 0xFEEF04BD and (fixed[1] == 0x10000 or (installer and fixed[1] == 0)),
                 "Native fixed version-resource header is invalid")
        _require(fixed[2:4] == numeric and fixed[4:6] == numeric,
                 "Native fixed file/product version differs from 3.0.1")
        tables = block["children"]["StringFileInfo"]["children"]
        _require(len(tables) == 1, "Ambiguous native version string table")
        fields = next(iter(tables.values()))["children"]
        expected = {"ProductName": "BlockHarbor", "ProductVersion": VERSION,
                    "FileVersion": VERSION if installer else VERSION + ".0"}
        for key, value in expected.items():
            _require(key in fields and _text(fields[key]) == value, "Native " + key + " differs from candidate")
    return {"resources": len(resources), "languages": languages, "machine": "AMD64", "fileVersion": VERSION + ".0",
            "productVersion": VERSION + ".0", "productName": "BlockHarbor"}


def _updater_roundtrip(directory, metadata, records):
    version = metadata["version"]
    names = prepare_release_downloads.public_names(version, include_linux=False)
    tag = "v" + version
    base = updates.WEB + "/releases/download/" + tag + "/"
    raw = {base + name: _read(directory / name, MAX_REPORT)
           for name in ("BlockHarbor-update.json", "SHA256SUMS.txt")}
    raw[updates.WEB + "/releases/latest/download/BlockHarbor-update.json"] = raw[base + "BlockHarbor-update.json"]
    requests = []

    def local_bytes(url, *, limit, **_kwargs):
        _require(url in raw and len(raw[url]) <= limit, "Unexpected updater request outside finite local fixtures")
        requests.append(url)
        return raw[url]

    assets = [{"name": name, "state": "uploaded", "size": (directory / name).stat().st_size,
               "digest": "sha256:" + hashlib.sha256(_read(directory / name, MAX_BINARY)).hexdigest(),
               "browser_download_url": base + name} for name in names]
    release = {"tag_name": tag, "draft": False, "prerelease": False, "assets": assets}
    expected = {"filename": records["installer"]["name"], "size": records["installer"]["bytes"],
                "sha256": records["installer"]["sha256"], "version": version, "compatible": True}
    with patch.object(updates, "_read_bytes", side_effect=local_bytes), \
            patch.object(updates, "open_https", side_effect=AssertionError("Network is forbidden in candidate verification")):
        selected = [updates.release_info(release)]
        for asset in assets:
            asset.pop("digest")
        selected.append(updates.release_info(release))
        selected.append(updates.public_release())
    for result in selected:
        _require(all(result.get(key) == value for key, value in expected.items())
                 and result["compatibility"] == metadata and result["prerelease"] is False,
                 "Actual updater reader selected different release metadata")
    _require(updates.version_key(version) > updates.version_key(BASELINE), "Candidate does not upgrade baseline")
    return {"apiDigest": "PASS", "checksumFallback": "PASS", "publicManifest": "PASS",
            "baselineVersion": BASELINE, "targetNewer": True, "compatible": True,
            "networkRequests": 0, "localReads": len(requests)}


def _migration(path, root, build_id, records):
    if path is None:
        return {"status": "NOT_RUN", "rollbackSafe": False}
    # Imported only for an explicitly supplied native proof. Its strict reader
    # owns the migration semantics and rejects fixtures or different binaries.
    from tools import smoke_windows_m7_upgrade
    raw = _read(path, MAX_REPORT)
    report = smoke_windows_m7_upgrade.read_report(
        path, root=root, expected_commit=build_id,
        expected_setup_sha256=records["installer"]["sha256"],
        expected_portable_sha256=records["portable"]["sha256"],
        require_rollback=True, require_windows=True)
    _require(raw == _read(path, MAX_REPORT), "Native migration report changed during verification")
    _require(_json(raw) == report, "Native reader did not return the complete original report")
    return {"status": "PASS", "rollbackSafe": True, "sourceCommit": report["sourceCommit"],
            "reportSha256": hashlib.sha256(raw).hexdigest(), "reportBytes": len(raw),
            "scope": "controlled-owned-data-fixtures", "originalJson": raw.decode("utf-8"), "evidence": report}


def verify(directory, *, version, build_id, root=ROOT, migration_report=None):
    _require(sys.platform == "win32", "Candidate PE and Authenticode inspection requires native Windows")
    _require(version == VERSION and type(build_id) is str and re.fullmatch(r"[0-9a-f]{40}", build_id),
             "M7 requires version 3.0.1 and a full lowercase source commit")
    root, directory = Path(root), Path(directory)
    _require(directory.is_dir() and not directory.is_symlink(), "Candidate directory must be a real directory")
    _require(_commit(root) == build_id, "Candidate build ID differs from checkout HEAD")
    sources = source_hashes(root)
    names = prepare_release_downloads.public_names(version, include_linux=False)
    _require({path.name for path in directory.iterdir()} == {names[0], "BlockHarbor.exe"},
             "Candidate directory must contain only the two new executables")
    paths = {"portable": directory / "BlockHarbor.exe", "installer": directory / names[0]}
    records = {key: _record(path) for key, path in paths.items()}
    packaged = _portable(paths["portable"], root, build_id)
    native = {key: _native_versions(path, installer=key == "installer") for key, path in paths.items()}
    languages = verify_installer_languages.verify(paths["installer"])
    migration = _migration(migration_report, root, build_id, records)
    signer = windows_signing.Signer.from_environment()
    windows_signing.write_report([paths["installer"], paths["portable"]], directory / "BlockHarbor-signatures.json", signer)
    signature_report = _json(_read(directory / "BlockHarbor-signatures.json", MAX_REPORT))
    _require(len(signature_report["files"]) == 2
             and all(item["status"] in {"Valid", "NotSigned"} for item in signature_report["files"]),
             "Executable has an invalid embedded signature")
    metadata = release_update_manifest.manifest(version, data_schema=packaged["dataSchema"],
                                                rollback_safe=migration["rollbackSafe"], installer=paths["installer"])
    _write_json(directory / "BlockHarbor-update.json", metadata)
    sums = "".join(hashlib.sha256(_read(directory / name, MAX_BINARY)).hexdigest() + "  " + name + "\n"
                   for name in names[:-1])
    with (directory / "SHA256SUMS.txt").open("x", encoding="ascii", newline="\n") as stream:
        stream.write(sums)
    updater = _updater_roundtrip(directory, metadata, records)
    allowed = prepare_release_downloads.prepare(directory, version, build_id, include_linux=False)
    _require(allowed == names and records == {key: _record(path) for key, path in paths.items()}
             and sources == source_hashes(root), "Candidate bytes or source changed during verification")
    report = {"format": FORMAT, "status": "PASS", "sourceCommit": build_id, "sourceSha256": sources,
              "version": version, "platform": sys.platform, "packaged": packaged, "artifacts": records,
              "nativeVersions": native, "installerLanguages": languages["verifiedLanguages"],
              "signatures": signature_report, "manifest": metadata, "updater": updater,
              "publicAssets": allowed, "migration": migration,
              "metadata": {name: _record(directory / name) for name in names[2:] + [prepare_release_downloads.PUBLIC_MANIFEST]},
              "checks": [{"name": name, "status": "PASS"} for name in CHECKS],
              "limits": {"published": False, "gameMain": "NOT_RUN", "liveSteam": "NOT_RUN",
                         "twoPC": "NOT_RUN", "installerExecution": "NOT_RUN",
                         "rollbackScope": "controlled-owned-data-fixtures" if migration["rollbackSafe"] else "NOT_RUN"}}
    return validate_report(report, root=root, expected_commit=build_id)


def _validate_report(value, *, root=ROOT, expected_commit=None, require_windows=True):
    keys = {"format", "status", "sourceCommit", "sourceSha256", "version", "platform", "packaged", "artifacts",
            "nativeVersions", "installerLanguages", "signatures", "manifest", "updater", "publicAssets",
            "migration", "metadata", "checks", "limits"}
    _require(type(value) is dict and set(value) == keys and value["format"] == FORMAT
             and value["status"] == "PASS" and value["version"] == VERSION, "Invalid release candidate report")
    commit = value["sourceCommit"]
    _require(type(commit) is str and re.fullmatch(r"[0-9a-f]{40}", commit)
             and (expected_commit is None or commit == expected_commit), "Candidate report belongs to another commit")
    _require(type(value["sourceSha256"]) is dict and value["sourceSha256"] == source_hashes(root),
             "Candidate report source hashes differ")
    source_version = _version_values(_read(Path(root) / "launcher/version.py", 8192))
    _ui_version(_read(Path(root) / "ui/index.html", 2 * 1024**2))
    _require(value["platform"] == "win32" or not require_windows, "Candidate report lacks native Windows evidence")
    _require(value["checks"] == [{"name": name, "status": "PASS"} for name in CHECKS],
             "Candidate report is missing a required successful check")
    packaged = value["packaged"]
    _require(type(packaged) is dict and set(packaged) == {"profile", "buildId", "version", "dataSchema", "staticUiVersion", "payloadSha256"}
             and packaged["profile"] == "stable" and packaged["buildId"] == commit
             and packaged["version"] == packaged["staticUiVersion"] == VERSION
             and type(packaged["dataSchema"]) is int
             and packaged["dataSchema"] == source_version["DATA_SCHEMA"] == updates.DATA_SCHEMA
             and _hash(packaged["payloadSha256"]), "Invalid candidate packaged identity")
    names = prepare_release_downloads.public_names(VERSION, include_linux=False)
    _require(value["publicAssets"] == names, "Candidate public asset allowlist differs")
    _require(type(value["artifacts"]) is dict and set(value["artifacts"]) == {"portable", "installer"}, "Missing candidate executables")
    for key, name in (("portable", "BlockHarbor.exe"), ("installer", names[0])):
        record = value["artifacts"][key]
        _require(type(record) is dict and set(record) == {"name", "bytes", "sha256"}
                 and record["name"] == name and type(record["bytes"]) is int
                 and 0 < record["bytes"] <= MAX_BINARY and _hash(record["sha256"]), "Invalid candidate binary record")
    _require(type(value["nativeVersions"]) is dict and set(value["nativeVersions"]) == {"portable", "installer"},
             "Missing native candidate version records")
    for key, count, languages in (("portable", 1, [1033]),
                                  ("installer", 10, sorted(item[1] for item in verify_installer_languages.LANGUAGES.values()))):
        expected = {"resources": count, "languages": languages, "machine": "AMD64", "fileVersion": VERSION + ".0",
                    "productVersion": VERSION + ".0", "productName": "BlockHarbor"}
        record = value["nativeVersions"][key]
        _require(type(record) is dict and record == expected and type(record["resources"]) is int
                 and all(type(language) is int for language in record["languages"]), "Candidate PE version proof differs")
    _require(type(value["installerLanguages"]) is int and value["installerLanguages"] == 10,
             "Missing exact installer language evidence")
    migration = value["migration"]
    if (type(migration) is dict and migration == {"status": "NOT_RUN", "rollbackSafe": False}
            and migration["rollbackSafe"] is False):
        rollback = False
    else:
        _require(type(migration) is dict and set(migration) == {"status", "rollbackSafe", "sourceCommit", "reportSha256", "reportBytes", "scope", "originalJson", "evidence"}
                 and migration["status"] == "PASS" and migration["rollbackSafe"] is True
                 and migration["sourceCommit"] == commit and _hash(migration["reportSha256"])
                 and type(migration["reportBytes"]) is int and 0 < migration["reportBytes"] <= MAX_REPORT
                 and migration["scope"] == "controlled-owned-data-fixtures", "Invalid native rollback proof binding")
        _require(type(migration["originalJson"]) is str and len(migration["originalJson"]) <= MAX_REPORT,
                 "Missing bounded original native report JSON")
        original = migration["originalJson"].encode("utf-8")
        _require(len(original) == migration["reportBytes"]
                 and hashlib.sha256(original).hexdigest() == migration["reportSha256"],
                 "Original native report bytes differ from their recorded identity")
        native_evidence = _json(original)
        _require(json.dumps(native_evidence, sort_keys=True, ensure_ascii=False)
                 == json.dumps(migration["evidence"], sort_keys=True, ensure_ascii=False),
                 "Embedded native evidence differs from its original JSON")
        from tools import smoke_windows_m7_upgrade
        smoke_windows_m7_upgrade.validate_report(
            native_evidence, root=root, expected_commit=commit,
            expected_setup_sha256=value["artifacts"]["installer"]["sha256"],
            expected_portable_sha256=value["artifacts"]["portable"]["sha256"],
            require_rollback=True, require_windows=True)
        rollback = True
    installer = value["artifacts"]["installer"]
    expected_manifest = release_update_manifest.manifest(VERSION, data_schema=packaged["dataSchema"], rollback_safe=rollback)
    expected_manifest["installer"] = {"name": installer["name"], "size": installer["bytes"], "sha256": installer["sha256"]}
    updates._compatibility(value["manifest"], VERSION)
    _require(value["manifest"] == expected_manifest, "Manifest differs from exact candidate bytes or rollback proof")
    _require(type(value["updater"]) is dict and value["updater"] == {"apiDigest": "PASS", "checksumFallback": "PASS", "publicManifest": "PASS",
                                  "baselineVersion": BASELINE, "targetNewer": True, "compatible": True,
                                  "networkRequests": 0, "localReads": 4}
             and value["updater"]["targetNewer"] is True and value["updater"]["compatible"] is True
             and type(value["updater"]["networkRequests"]) is int and type(value["updater"]["localReads"]) is int,
             "Invalid actual updater-reader evidence")
    signature = value["signatures"]
    _require(type(signature) is dict and set(signature) == {"schema", "mode", "files", "note"}
             and type(signature["schema"]) is int and signature["schema"] == 1
             and signature["mode"] in {"none", "artifact", "store", "signpath"}
             and type(signature["files"]) is list and len(signature["files"]) == 2
             and type(signature["note"]) is str and 0 < len(signature["note"]) <= 2048,
             "Invalid actual signature report")
    for row, key in zip(signature["files"], ("installer", "portable")):
        record = value["artifacts"][key]
        _require(type(row) is dict and set(row) == {"file", "size", "sha256", "status", "subject", "issuer", "thumbprint", "timestamp", "type"}
                 and row["file"] == record["name"] and type(row["size"]) is int
                 and row["size"] == record["bytes"] and row["sha256"] == record["sha256"]
                 and row["status"] in {"Valid", "NotSigned"} and type(row["timestamp"]) is bool,
                 "Signature record differs from actual candidate file")
        if row["status"] == "NotSigned":
            _require(signature["mode"] == "none" and row["timestamp"] is False
                     and all(row[field] is None for field in ("subject", "issuer", "thumbprint", "type")),
                     "Unsigned executable is mislabeled as publisher verified")
        else:
            _require(row["type"] == "Authenticode" and type(row["thumbprint"]) is str
                     and re.fullmatch(r"[a-fA-F0-9]{40}", row["thumbprint"])
                     and all(type(row[field]) is str and 0 < len(row[field]) <= 4096 for field in ("subject", "issuer")),
                     "Signed executable lacks actual certificate identity")
    metadata_names = names[2:] + [prepare_release_downloads.PUBLIC_MANIFEST]
    _require(type(value["metadata"]) is dict and set(value["metadata"]) == set(metadata_names), "Missing local release metadata")
    for name, record in value["metadata"].items():
        _require(type(record) is dict and set(record) == {"name", "bytes", "sha256"}
                 and record["name"] == name and type(record["bytes"]) is int
                 and 0 < record["bytes"] <= MAX_REPORT and _hash(record["sha256"]), "Invalid local metadata record")
    _require(type(value["limits"]) is dict and value["limits"] == {"published": False, "gameMain": "NOT_RUN", "liveSteam": "NOT_RUN",
                                  "twoPC": "NOT_RUN", "installerExecution": "NOT_RUN",
                                  "rollbackScope": "controlled-owned-data-fixtures" if rollback else "NOT_RUN"}
             and value["limits"]["published"] is False,
             "Candidate report overstates publication or game acceptance")
    return value


def validate_report(value, *, root=ROOT, expected_commit=None, require_windows=True):
    try:
        return _validate_report(value, root=root, expected_commit=expected_commit, require_windows=require_windows)
    except (KeyError, TypeError, IndexError, AttributeError, RecursionError) as error:
        raise ValueError("Malformed release candidate report") from error


def read_report(path, *, root=ROOT, expected_commit=None, require_windows=True):
    return validate_report(_json(_read(path, MAX_REPORT)), root=root,
                           expected_commit=expected_commit, require_windows=require_windows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--build-id", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--migration-report", type=Path)
    args = parser.parse_args()
    _require(args.output.resolve() != args.directory.resolve()
             and args.directory.resolve() not in args.output.resolve().parents,
             "Report must be separate from public candidate assets")
    _require(not args.output.exists() and not args.output.is_symlink(), "Refusing to overwrite an existing candidate report")
    report = verify(args.directory, version=args.version, build_id=args.build_id, migration_report=args.migration_report)
    _write_json(args.output, report)
    print(json.dumps({"status": report["status"], "sourceCommit": report["sourceCommit"],
                      "version": report["version"], "checks": len(CHECKS), "rollbackSafe": report["manifest"]["rollbackSafe"]}))


if __name__ == "__main__":
    main()
