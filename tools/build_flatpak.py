#!/usr/bin/env python3
"""Build BlockHarbor's own signed Flatpak test repository (not Flathub).

One persistent key, application ID, branch, URL and existing OSTree repository
form an update channel. A local-test key is deliberately never a public channel.
The script does not generate keys, publish files or alter a user's installation.
"""
from __future__ import annotations

import argparse
import ast
import base64
import configparser
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET
import zipfile

if __package__ or str(Path(__file__).resolve().parent) not in sys.path:
    from tools.public_steam_policy import LEGACY_RUNTIME_FILES, verify_public_runtime
else:
    from public_steam_policy import LEGACY_RUNTIME_FILES, verify_public_runtime

PROJECT = Path(__file__).resolve().parents[1]
APP_ID = "io.github.dedt1mon.BlockHarbor"
COLLECTION = APP_ID + ".Test"
BRANCH = "test"
ARCH = "x86_64"
RUNTIME = "org.gnome.Platform/x86_64/49"
SDK = "org.gnome.Sdk/x86_64/49"
RUNTIME_REPO = "https://dl.flathub.org/repo/flathub.flatpakrepo"
PACKAGE = PROJECT / "packaging" / "flatpak"
FORBIDDEN_PERMISSIONS = ("--filesystem=", "--device=all", "--socket=session-bus", "--socket=system-bus", "--talk-name=org.freedesktop.Flatpak")


def run(arguments, **kwargs):
    print("+ " + " ".join(map(str, arguments)), flush=True)
    return subprocess.run(list(map(str, arguments)), check=True, **kwargs)


def output(arguments):
    return subprocess.check_output(list(map(str, arguments)), text=True).strip()


def version(project=PROJECT):
    tree = ast.parse((project / "launcher" / "version.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(x, ast.Name) and x.id == "VERSION" for x in node.targets):
            value = ast.literal_eval(node.value)
            if isinstance(value, str) and re.fullmatch(r"\d+\.\d+\.\d+", value):
                return value
    raise ValueError("A stable three-component launcher version is required")


def repository_url(value, *, local_test=False):
    parsed = urlsplit(value)
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Repository URL must not contain credentials, query or fragment")
    if parsed.scheme == "https" and parsed.hostname and not local_test:
        return value.rstrip("/") + "/"
    if local_test and parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}:
        return value.rstrip("/") + "/"
    raise ValueError("Use a permanent HTTPS repository URL, or --local-test with a loopback HTTP URL")


def validate_manifest(manifest):
    if (manifest.get("app-id"), manifest.get("branch"), manifest.get("runtime"), manifest.get("runtime-version")) != (APP_ID, BRANCH, "org.gnome.Platform", "49"):
        raise ValueError("The permanent application/channel/runtime identity changed")
    for value in manifest.get("finish-args", []):
        if value.startswith(FORBIDDEN_PERMISSIONS):
            raise ValueError("Broad host access is not part of this package: " + value)
    if "--env=GTK_USE_PORTAL=1" not in manifest.get("finish-args", []):
        raise ValueError("The system file picker must use the desktop portal")


def public_key(key_id, key_home):
    if not re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", key_id):
        raise ValueError("Use the complete GPG fingerprint, not a short key ID")
    arguments = ["gpg", "--batch", "--homedir", str(key_home)]
    details = output(arguments + ["--with-colons", "--list-secret-keys", key_id])
    fingerprint = next((line.split(":")[9] for line in details.splitlines() if line.startswith("fpr:")), None)
    if fingerprint != key_id.upper():
        raise ValueError("The signing secret key does not match the requested fingerprint")
    exported = subprocess.check_output(arguments + ["--export-options", "export-minimal", "--export", fingerprint])
    if not exported:
        raise ValueError("No public signing key was exported")
    return fingerprint, exported


def descriptors(url, key, *, local_test=False):
    encoded = base64.b64encode(key).decode("ascii")
    title = "BlockHarbor local update verification" if local_test else "BlockHarbor testing"
    values = {
        "Flatpak Ref": {"Name": APP_ID, "Branch": BRANCH, "Title": title, "Url": url,
                        "RuntimeRepo": RUNTIME_REPO, "IsRuntime": "false", "GPGKey": encoded},
        "Flatpak Repo": {"Title": title, "Url": url, "Homepage": "https://github.com/dedt1mon/BlockHarbor",
                         "Comment": "Testing channel; platform acceptance is reported separately", "GPGKey": encoded},
    }
    result = {}
    for section, fields in values.items():
        parser = configparser.ConfigParser(interpolation=None)
        parser.optionxform = str
        parser[section] = fields
        stream = io.StringIO()
        parser.write(stream, space_around_delimiters=False)
        result["flatpakref" if section == "Flatpak Ref" else "flatpakrepo"] = stream.getvalue()
    return result


def restore_repository(archive, destination):
    """Restore only a bounded, ordinary-file repository; never arbitrary links."""
    destination = Path(destination)
    if destination.exists() and any(destination.iterdir()):
        raise ValueError("Restore destination is not empty")
    with tarfile.open(archive, "r:*") as stream:
        members = stream.getmembers()
        if len(members) > 250_000 or sum(item.size for item in members) > 8 * 1024**3:
            raise ValueError("Repository archive exceeds the restore limit")
        for member in members:
            path = Path(member.name)
            if path.is_absolute() or ".." in path.parts or not (member.isfile() or member.isdir()):
                raise ValueError("Repository archive contains an unsafe path or link")
        stream.extractall(destination, members=members, filter="data")
    if not (destination / "config").is_file() or not (destination / "blockharbor-channel.json").is_file():
        raise ValueError("Archive is not a complete BlockHarbor channel repository")


def archive_repository(repository, destination):
    with tarfile.open(destination, "w:gz", dereference=True) as stream:
        for path in sorted(repository.iterdir()):
            stream.add(path, arcname=path.name)


def stage_source(destination, *, build_label, allow_dirty):
    commit = output(["git", "-C", PROJECT, "rev-parse", "HEAD"])
    dirty = bool(output(["git", "-C", PROJECT, "status", "--porcelain"]))
    if dirty and not allow_dirty:
        raise ValueError("Commit the source before a distributable build; --allow-dirty is for internal verification")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", build_label):
        raise ValueError("Build label must be 1–80 safe characters")
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True)
    for name in ("launcher", "ui", "bundled"):
        shutil.copytree(PROJECT / name, destination / name, symlinks=True,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "neoforge-21.1.267", "e4steam"))
    for name in ("main.py", "THIRD_PARTY.md", "LICENSE", "PRIVACY.md", "CODE_SIGNING.md", "requirements.txt"):
        if (PROJECT / name).is_symlink():
            raise ValueError("Packaging sources must not contain symlinks")
        shutil.copyfile(PROJECT / name, destination / name)
    shutil.copytree(PACKAGE, destination / "packaging" / "flatpak", symlinks=True)
    for path in destination.rglob("*"):
        if path.is_symlink():
            raise ValueError("Packaging sources must not contain symlinks")
    for name in LEGACY_RUNTIME_FILES:
        (destination / name).unlink(missing_ok=True)
    verify_public_runtime(path.relative_to(destination).as_posix()
                          for path in destination.rglob("*") if path.is_file())
    (destination / "source").mkdir()
    tracked = subprocess.check_output(["git", "-C", str(PROJECT), "ls-files", "-z"]).decode("utf-8").split("\0")
    with zipfile.ZipFile(destination / "source" / "BlockHarbor-development.zip", "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(filter(None, tracked)):
            path = PROJECT / name
            if path.is_symlink():
                raise ValueError("Development source archive contains a symlink")
            if path.is_file():
                archive.write(path, name)
    package_version = version()
    info = {"schema": 1, "appId": APP_ID, "branch": BRANCH, "architecture": ARCH, "version": package_version,
            "sourceCommit": commit, "sourceDirty": dirty, "buildLabel": build_label, "distribution": "flatpak-test"}
    (destination / "package-info.json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    metadata = destination / "packaging" / "flatpak" / (APP_ID + ".metainfo.xml")
    tree = ET.parse(metadata)
    tree.find("./releases/release").set("version", package_version)
    tree.write(metadata, encoding="utf-8", xml_declaration=True)
    hashes = {str(path.relative_to(destination)): hashlib.sha256(path.read_bytes()).hexdigest()
              for path in sorted(destination.rglob("*")) if path.is_file()}
    return info, hashes


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--repo-url", required=True)
    parser.add_argument("--gpg-key-id", required=True)
    parser.add_argument("--gpg-homedir", required=True, type=Path)
    parser.add_argument("--previous-repo-archive", type=Path)
    parser.add_argument("--build-label", default="test")
    parser.add_argument("--local-test", action="store_true", help="Loopback-only verification; generated files are not a public update channel")
    parser.add_argument("--allow-dirty", action="store_true")
    args = parser.parse_args(argv)
    if sys.platform != "linux":
        parser.error("Build on Linux x86-64")
    if os.uname().machine != "x86_64":
        parser.error("The first Linux package targets x86-64 only")
    if args.allow_dirty and not args.local_test:
        parser.error("Dirty source is accepted only for --local-test")
    out, repository = args.output.resolve(), args.repo.resolve()
    if out == repository or out in repository.parents or repository in out.parents:
        parser.error("Build output and repository must be separate, non-nested directories")
    url = repository_url(args.repo_url, local_test=args.local_test)
    fingerprint, key = public_key(args.gpg_key_id, args.gpg_homedir.resolve())
    channel = {"schema": 1, "appId": APP_ID, "branch": BRANCH, "architecture": ARCH,
               "collectionId": COLLECTION, "url": url, "gpgFingerprint": fingerprint, "localTestOnly": args.local_test}
    if args.previous_repo_archive:
        restore_repository(args.previous_repo_archive, repository)
    if (repository / "config").exists():
        marker = repository / "blockharbor-channel.json"
        if not marker.is_file() or json.loads(marker.read_text()) != channel:
            raise ValueError("Existing repository belongs to another channel/key/URL; refusing to replace its identity")
        run(["ostree", "--repo=" + str(repository), "fsck"])
    out.mkdir(parents=True, exist_ok=True)
    manifest = json.loads((PACKAGE / (APP_ID + ".json")).read_text())
    validate_manifest(manifest)
    info, source_hashes = stage_source(out / "source", build_label=args.build_label, allow_dirty=args.allow_dirty)
    shutil.copyfile(PACKAGE / "python-dependencies.json", out / "python-dependencies.json")
    manifest_path = out / (APP_ID + ".json")
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
    old_commit = None
    if (repository / "config").exists():
        old_commit = output(["ostree", "--repo=" + str(repository), "rev-parse", "app/" + APP_ID + "/" + ARCH + "/" + BRANCH])
    sign = ["--gpg-sign=" + fingerprint, "--gpg-homedir=" + str(args.gpg_homedir.resolve())]
    run(["flatpak-builder", "--user", "--arch=" + ARCH, "--force-clean", "--disable-rofiles-fuse",
         "--repo=" + str(repository), "--collection-id=" + COLLECTION,
         "--subject=BlockHarbor " + info["version"] + " " + args.build_label, *sign,
         out / "build", manifest_path], cwd=out)
    (repository / "blockharbor-channel.json").write_text(json.dumps(channel, indent=2) + "\n")
    run(["flatpak", "build-update-repo", *sign, "--generate-static-deltas", "--prune", "--prune-depth=3", repository])
    for extension, contents in descriptors(url, key, local_test=args.local_test).items():
        name = APP_ID + "." + extension
        (out / name).write_text(contents, encoding="utf-8")
        (repository / name).write_text(contents, encoding="utf-8")
    (out / "blockharbor-test.gpg").write_bytes(key)
    (repository / "blockharbor-test.gpg").write_bytes(key)
    bundle = out / ("BlockHarbor-" + info["version"] + "-linux-x86_64-test.flatpak")
    run(["flatpak", "build-bundle", "--arch=" + ARCH, "--runtime-repo=" + RUNTIME_REPO,
         "--gpg-keys=" + str(out / "blockharbor-test.gpg"), repository, bundle, APP_ID, BRANCH])
    commit = output(["ostree", "--repo=" + str(repository), "rev-parse", "app/" + APP_ID + "/" + ARCH + "/" + BRANCH])
    report = {**info, "channel": channel, "ostreeCommit": commit, "previousCommit": old_commit,
              "sourceFiles": source_hashes, "runtimeCommit": output(["flatpak", "info", "--user", "--show-commit", RUNTIME]),
              "sdkCommit": output(["flatpak", "info", "--user", "--show-commit", SDK]),
              "flatpakVersion": output(["flatpak", "--version"]), "builderVersion": output(["flatpak-builder", "--version"]),
              "bundle": {"file": bundle.name, "bytes": bundle.stat().st_size, "sha256": hashlib.sha256(bundle.read_bytes()).hexdigest()},
              "validation": {"packageBuild": "PASS", "channelUpdate": "NOT_RUN", "microsoftLogin": "NOT_RUN",
                             "minecraftWorld": "NOT_RUN", "ubuntuDesktop": "NOT_RUN", "fedoraKde": "NOT_RUN",
                             "steamDeckDesktop": "NOT_RUN", "steamDeckGaming": "NOT_RUN"}}
    (out / "flatpak-build.json").write_text(json.dumps(report, indent=2) + "\n")
    if args.local_test:
        (out / "FLATPAK-TEST-README.txt").write_text(
            "INTERNAL FLATPAK VERIFICATION ARTIFACT\n\n"
            "The .flatpak bundle can be used for a separate launch check.\n"
            "The accompanying .flatpakref and repository describe the loopback CI server,\n"
            "which ends with the test job. They are evidence, not a live update channel.\n"
            "The local signing key is discarded after verification. Public testing needs\n"
            "a persistent publisher key and a hosted signed repository.\n\n"
            "Read flatpak-update-smoke.json for the actually measured install/update checks.\n"
            "Microsoft login, a real Minecraft world, Ubuntu/Fedora desktop graphics and\n"
            "Steam Deck require separate acceptance results.\n", encoding="utf-8")
    archive_repository(repository, out / "BlockHarbor-flatpak-repository.tar.gz")
    print(json.dumps({"status": "BUILT", "commit": commit, "bundle": str(bundle), "publicChannel": False}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
