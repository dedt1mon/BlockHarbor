"""Python reference for bounded, generated launcher-like benchmark fixtures.

This worker is benchmark-only. It is not a substitute for the launcher's
archive, path, download or compatibility validation.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import time


def inventory(root):
    # Carry the relative prefix during traversal instead of reconstructing a
    # pathlib object and rechecking all root components for every entry.
    pending = [(os.fspath(root), "")]
    rows = []
    while pending:
        folder, prefix = pending.pop()
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.is_symlink():
                    raise ValueError("Generated fixtures must not contain symlinks")
                relative = prefix + entry.name
                if entry.is_dir(follow_symlinks=False):
                    pending.append((entry.path, relative + "/"))
                elif entry.is_file(follow_symlinks=False):
                    rows.append((relative, entry.stat(follow_symlinks=False).st_size))
    rows.sort()
    manifest = "".join(f"{name}\t{size}\n" for name, size in rows).encode("utf-8")
    return {
        "files": len(rows),
        "bytes": sum(size for _, size in rows),
        "disabled": sum(name.endswith(".disabled") for name, _ in rows),
        "sha256": hashlib.sha256(manifest).hexdigest(),
    }


def hash_files(root):
    rows = []
    size = 0
    # Use CPython's real optimized hashlib path, as launcher.modfiles does when
    # no cancellation scope is active. Its default buffer is 256 KiB.
    for path in sorted(root.iterdir()):
        with path.open("rb") as stream:
            size += os.fstat(stream.fileno()).st_size
            digest = hashlib.file_digest(stream, "sha256")
        rows.append(f"{path.name}\t{digest.hexdigest()}\n")
    manifest = "".join(rows).encode("utf-8")
    return {"files": len(rows), "bytes": size, "sha256": hashlib.sha256(manifest).hexdigest()}


def catalog(root):
    data = json.loads((root / "catalog.json").read_bytes())
    selected = [
        {"id": row["id"], "title": row["title"], "downloads": row["downloads"],
         "file": row["files"][0]["filename"]}
        for row in data["projects"]
        if row["project_type"] == "mod"
        and "1.21.1" in row["game_versions"] and "neoforge" in row["loaders"]
    ]
    selected.sort(key=lambda row: (-row["downloads"], row["id"]))
    encoded = json.dumps(selected, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
    return {"matches": len(selected), "bytes": len(encoded),
            "sha256": hashlib.sha256(encoded).hexdigest()}


OPERATIONS = {"inventory": inventory, "sha256": hash_files, "catalog": catalog}


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--app-root":
        # Real Python backend readiness, deliberately separate from the Rust
        # workload worker. Never print the state or its session identifiers.
        sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
        from main import App
        app = App(Path(sys.argv[2]))
        try:
            snapshot = json.dumps(app.state(), ensure_ascii=False).encode("utf-8")
            print(json.dumps({"ready": True, "implementation": "real-python-app",
                              "state_bytes": len(snapshot)}), flush=True)
            if json.loads(sys.stdin.readline()).get("operation") != "quit":
                raise ValueError("Application baseline accepts only shutdown")
        finally:
            app.close()
        return
    print(json.dumps({"ready": True, "implementation": "python"}), flush=True)
    for line in sys.stdin:
        request = json.loads(line)
        if request["operation"] == "quit":
            return
        operation = OPERATIONS[request["operation"]]
        started = time.perf_counter_ns()
        result = operation(Path(request["root"]))
        elapsed = time.perf_counter_ns() - started
        print(json.dumps({"elapsed_ns": elapsed, "result": result}), flush=True)


if __name__ == "__main__":
    main()
