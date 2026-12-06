#!/usr/bin/env python3
"""Prepare the small public download list from already verified CI packages.

The Windows installer, portable executable and update metadata keep their names
for existing clients. The Linux bundle receives an installer name so GitHub's
filename ordering puts it after Windows. Platform diagnostics stay in Actions.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import zipfile

PUBLIC_MANIFEST = "public-release-assets.json"
REPOSITORY = "dedt1mon/BlockHarbor"


def public_names(version, *, include_linux=True):
    if not re.fullmatch(r"(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})", version):
        raise ValueError("A stable release version is required")
    return [
        f"BlockHarbor-Setup-{version}.exe",
        *([f"BlockHarbor-Setup-Linux-x86_64-{version}-test.flatpak"] if include_linux else []),
        "BlockHarbor.exe",
        "BlockHarbor-update.json",
        "BlockHarbor-signatures.json",
        "SHA256SUMS.txt",
    ]


def regular(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("Expected a regular release file: " + path.name)
    return path


def digest(path):
    with regular(path).open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def read_json(path):
    if regular(path).stat().st_size > 2 * 1024**2:
        raise ValueError("Release metadata is too large: " + path.name)
    return json.loads(path.read_text(encoding="utf-8-sig"))


def verify_sums(directory, filename, names):
    path = regular(directory / filename)
    if path.stat().st_size > 128 * 1024:
        raise ValueError("Release checksums are too large")
    rows = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  ([A-Za-z0-9._-]+)", line)
        if not match or match[2] not in names or match[2] in rows:
            raise ValueError("Unexpected or duplicate release checksum entry")
        rows[match[2]] = match[1]
    if set(rows) != set(names):
        raise ValueError("Release checksums do not cover the exact verified files")
    for name in names:
        if digest(directory / name) != rows[name]:
            raise ValueError("Verified release bytes changed: " + name)
    return rows


def prepare(directory, version, source_sha, *, include_linux=True):
    names = public_names(version, include_linux=include_linux)
    if not re.fullmatch(r"[0-9a-f]{40}", source_sha):
        raise ValueError("The exact source commit is required")
    directory = Path(directory)
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("Release directory must be a real directory")
    if not include_linux:
        return prepare_windows(directory, version, names)
    linux_source = f"BlockHarbor-{version}-linux-x86_64-test.flatpak"
    platform = [linux_source, f"BlockHarbor-{version}-platform-testing-README.txt",
                f"BlockHarbor-{version}-platform-evidence.zip",
                f"BlockHarbor-{version}-platform-SHA256SUMS.txt"]
    if read_json(directory / "platform-release-assets.json") != platform:
        raise ValueError("Unexpected platform collection allowlist")
    for name in (names[1], PUBLIC_MANIFEST):
        path = directory / name
        if path.exists() or path.is_symlink():
            raise ValueError("Refusing to overwrite a staged public release: " + name)
    verify_sums(directory, "SHA256SUMS.txt", [names[0], *names[2:5]])
    platform_sums = verify_sums(directory, platform[3], platform[:3])
    with zipfile.ZipFile(regular(directory / platform[2])) as evidence:
        metadata = evidence.getinfo("platform-provenance.json")
        if metadata.file_size > 2 * 1024**2:
            raise ValueError("Platform provenance is too large")
        provenance = json.loads(evidence.read(metadata))
    if (provenance.get("kind") != "platform-release-evidence"
            or provenance.get("repository") != REPOSITORY
            or provenance.get("sourceCommit") != source_sha
            or provenance.get("version") != version
            or provenance.get("collectedAssets") != platform
            or provenance.get("linuxPublicUpdateChannel") is not False
            or provenance.get("macosPublicInstaller") is not False):
        raise ValueError("Platform provenance does not match this release")
    update = read_json(directory / "BlockHarbor-update.json")
    if (update.get("version") != version or update.get("installer") != {
            "name": names[0], "size": regular(directory / names[0]).stat().st_size,
            "sha256": digest(directory / names[0])}):
        raise ValueError("Update metadata does not match the verified installer")
    # All inputs have passed their previous gates and the checks above. Keep the
    # original platform package beside its evidence in the immutable CI artifact.
    with regular(directory / linux_source).open("rb") as source, (directory / names[1]).open("xb") as target:
        shutil.copyfileobj(source, target)
    if digest(directory / names[1]) != platform_sums[linux_source]:
        raise ValueError("The public Linux copy differs from the verified package")
    sums = "".join(digest(directory / name) + "  " + name + "\n" for name in names[:-1])
    (directory / "SHA256SUMS.txt").write_text(sums, encoding="ascii", newline="\n")
    # Written last: an incomplete preparation cannot be published by the workflow.
    with (directory / PUBLIC_MANIFEST).open("x", encoding="utf-8", newline="\n") as target:
        json.dump(names, target, indent=2)
        target.write("\n")
    return names


def prepare_windows(directory, version, names):
    """Verify the existing Windows gates without inventing platform evidence.

    Paused platform packages are never selected from an earlier release or
    inferred from files left in the output directory. Existing updater filenames
    and its checksum contract stay identical to the previous Windows releases.
    """
    manifest = directory / PUBLIC_MANIFEST
    if manifest.exists() or manifest.is_symlink():
        raise ValueError("Refusing to overwrite a staged public release: " + PUBLIC_MANIFEST)
    verify_sums(directory, "SHA256SUMS.txt", names[:-1])
    update = read_json(directory / "BlockHarbor-update.json")
    if (update.get("version") != version or update.get("installer") != {
            "name": names[0], "size": regular(directory / names[0]).stat().st_size,
            "sha256": digest(directory / names[0])}):
        raise ValueError("Update metadata does not match the verified installer")
    with manifest.open("x", encoding="utf-8", newline="\n") as target:
        json.dump(names, target, indent=2)
        target.write("\n")
    return names


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", required=True, type=Path)
    parser.add_argument("--version", required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--windows-only", action="store_true",
                        help="Publish Windows only while optional platform releases are paused")
    args = parser.parse_args()
    names = prepare(args.directory, args.version, args.sha, include_linux=not args.windows_only)
    print(json.dumps({"status": "PASS", "sourceCommit": args.sha, "publicAssets": names}))


if __name__ == "__main__":
    main()
