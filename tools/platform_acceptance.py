"""Read-only data preservation checks for an explicitly marked test installation.

This proves bytes/metadata survived a package update. It never certifies OAuth,
successful gameplay, actual update delivery, GPU support, or a tested device.
"""

from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
import os
import sqlite3
import stat
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

MARKER = ".blockharbor-platform-acceptance.json"
PURPOSE = "isolated-platform-update-acceptance"
FORMAT = 1
DURABLE_DIRECTORIES = ("instances", "deleted-instances", "game-runs", "recovery", "skins")
TABLES = ("profiles", "settings", "deleted_profiles")


def plain(path):
    path = Path(os.path.abspath(path))
    for current in (path, *path.parents):
        try:
            info = current.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("The test path must not contain a symlink or junction.")
    return path


def write_new(path, value):
    path = plain(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def read_json(path, limit=32 * 1024 * 1024):
    path = plain(path)
    if not path.is_file() or path.stat().st_size > limit:
        raise ValueError("Missing or oversized acceptance metadata.")
    with path.open("rb") as source:
        data = source.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Oversized acceptance metadata.")
    return json.loads(data)


def initialize(root):
    root = plain(root)
    if root.exists() and (not root.is_dir() or any(root.iterdir())):
        raise ValueError("Choose a new empty test data folder; existing player data is not accepted.")
    root.mkdir(parents=True, exist_ok=True)
    value = {"format": FORMAT, "purpose": PURPOSE, "installation": uuid.uuid4().hex}
    write_new(root / MARKER, value)
    return value


def marked_root(root):
    root = plain(root)
    value = read_json(root / MARKER, 2048)
    if (not isinstance(value, dict) or value.get("format") != FORMAT
            or value.get("purpose") != PURPOSE
            or not isinstance(value.get("installation"), str)
            or len(value["installation"]) != 32
            or any(c not in "0123456789abcdef" for c in value["installation"])):
        raise ValueError("This folder is not a marked platform acceptance installation.")
    return root, value["installation"]


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()


def database_snapshot(root):
    database = plain(root / "settings.sqlite3")
    if not database.is_file():
        return {"present": False, "tables": {}}
    result = {}
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=3)) as db, db:
        db.execute("PRAGMA query_only = ON")
        db.execute("BEGIN")
        known = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table in TABLES:
            if table not in known:
                raise ValueError("Test settings database has an unsupported schema.")
            # Fixed identifiers only. Store an aggregate digest, never settings,
            # account identifiers, access tokens, or a SQL dump in the report.
            rows = list(db.execute('SELECT * FROM "' + table + '" ORDER BY 1'))
            result[table] = {"rows": len(rows), "sha256": hashlib.sha256(_canonical(rows)).hexdigest()}
    return {"present": True, "tables": result}


def _files(root):
    files, directories = [], []
    for name in DURABLE_DIRECTORIES:
        directory = plain(root / name)
        if not directory.exists():
            continue
        if not directory.is_dir():
            raise ValueError("A durable data directory is not an ordinary folder.")
        directories.append(directory.relative_to(root).as_posix())
        for current, dirs, names in os.walk(directory, followlinks=False):
            base = Path(current)
            for child in dirs:
                path = plain(base / child)
                directories.append(path.relative_to(root).as_posix())
            for child in names:
                path = plain(base / child)
                if not stat.S_ISREG(path.stat().st_mode):
                    raise ValueError("The test data contains a special file.")
                files.append(path)
    skin = plain(root / "skin.png")
    if skin.exists():
        if not stat.S_ISREG(skin.stat().st_mode):
            raise ValueError("The test skin is not an ordinary file.")
        files.append(skin)
    return sorted(files), sorted(directories)


def snapshot(root):
    root, installation = marked_root(root)
    metadata = database_snapshot(root)
    paths, directories = _files(root)
    files = {}
    for path in paths:
        before = path.stat()
        digest = hashlib.sha256()
        with path.open("rb") as source:
            while block := source.read(1024 * 1024):
                digest.update(block)
        after = path.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError("Data changed while reading. Close BlockHarbor and Minecraft first.")
        files[path.relative_to(root).as_posix()] = {"size": after.st_size, "sha256": digest.hexdigest()}
    if _files(root) != (paths, directories) or database_snapshot(root) != metadata:
        raise ValueError("Data changed while reading. Close BlockHarbor and Minecraft first.")
    return {
        "format": FORMAT, "purpose": PURPOSE, "installation": installation,
        "recordedAt": datetime.now(timezone.utc).isoformat(),
        "scope": "closed-launcher-data-preservation-only", "gameplayVerified": False,
        "database": metadata, "directories": directories, "files": files,
        "coverage": {
            "files": len(files), "bytes": sum(row["size"] for row in files.values()),
            "profiles": metadata["tables"].get("profiles", {}).get("rows", 0),
            "worldMetadataFiles": sum(
                name.endswith("/level.dat") and "saves" in Path(name).parts for name in files),
        },
    }


def compare(before, after):
    for value in (before, after):
        if (not isinstance(value, dict) or value.get("format") != FORMAT
                or value.get("purpose") != PURPOSE or "files" not in value
                or value.get("scope") != "closed-launcher-data-preservation-only"):
            raise ValueError("Expected a snapshot generated by this tool.")
    if before["installation"] != after["installation"]:
        raise ValueError("Snapshots belong to different test installations.")
    old, new = before["files"], after["files"]
    changed = sorted(name for name in old.keys() & new.keys() if old[name] != new[name])
    removed, added = sorted(old.keys() - new.keys()), sorted(new.keys() - old.keys())
    metadata_equal = before["database"] == after["database"]
    directories_equal = before["directories"] == after["directories"]
    preserved = not (changed or removed or added) and metadata_equal and directories_equal
    return {
        "format": FORMAT, "purpose": PURPOSE, "installation": before["installation"],
        "status": "PASS" if preserved else "FAIL", "dataPreserved": preserved,
        "scope": "closed-launcher-data-preservation-only", "gameplayVerified": False,
        "updateDeliveryVerified": False, "platformAccepted": False,
        "databaseUnchanged": metadata_equal, "directoriesUnchanged": directories_equal,
        "changedFiles": changed, "removedFiles": removed, "addedFiles": added,
        "coverageBefore": before["coverage"], "coverageAfter": after["coverage"],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init")
    init.add_argument("--root", "--data", required=True, type=Path)
    take = commands.add_parser("snapshot")
    take.add_argument("--root", "--data", required=True, type=Path)
    take.add_argument("--output", required=True, type=Path)
    check = commands.add_parser("compare")
    check.add_argument("--before", required=True, type=Path)
    target = check.add_mutually_exclusive_group(required=True)
    target.add_argument("--root", "--data", type=Path)
    target.add_argument("--after", type=Path)
    check.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    if args.command == "init":
        initialize(args.root)
        print("Created an empty isolated acceptance root.")
        return 0
    if args.command == "snapshot":
        result = snapshot(args.root)
    else:
        result = compare(read_json(args.before),
                         snapshot(args.root) if args.root else read_json(args.after))
    # Reports outside the test root keep repeated snapshots from changing their
    # own input. Never overwrite an earlier receipt or any player data file.
    if args.root and plain(args.output).is_relative_to(plain(args.root)):
        raise ValueError("Write the report outside the test data folder.")
    write_new(args.output, result)
    print(json.dumps({key: result[key] for key in ("status", "scope", "coverage") if key in result}))
    return 1 if result.get("status") == "FAIL" else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2)
