"""Generate display-only lists for the version selector, without installer data.
Use the same scratch cache as build_addon_preview.py, after collecting searches.
Usage: python tools/build_release_index.py CACHE [--cached-only]
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import build_addon_preview as shelf


def projects(cache):
    # First page of several common configurations, then representative
    # cards across the catalog. Arbitrary projects use SQLite and live data.
    for prefix in ("modpack--", "mod-1.20.1-forge", "mod-1.20.1-fabric", "mod-1.21.1-neoforge",
                   "mod-1.21.1-fabric", "mod-26.1.2-neoforge", "mod-26.1.2-fabric"):
        kind = prefix.split("-",1)[0]
        for offset in range(0,1000 if kind == "modpack" else 800,100):
            path = cache / f"{prefix}-{offset}-100.json"
            if not path.exists():
                continue
            hits = json.loads(path.read_bytes())["hits"]
            selected = []
            if not offset:
                selected.extend(hits[:25 if kind == "modpack" else 20])
            if prefix in ("modpack--","mod-1.20.1-forge","mod-1.20.1-fabric","mod-1.21.1-neoforge"):
                selected.extend(hits[::20])
            for hit in selected:
                pid = hit["project_id"]
                if (hit["project_type"] == kind and hit["client_side"] != "unsupported"
                        and re.fullmatch(r"[a-zA-Z0-9]{8}", pid)):
                    yield (kind,pid)


def display(kind, pid, row):
    pack = kind == "modpack"
    ext = ".mrpack" if pack else ".jar"
    if (row["project_id"] != pid or not re.fullmatch("[a-zA-Z0-9]{8}",row["id"]) or
            row["version_type"] not in ("release","beta","alpha")):
        return
    files = row["files"]
    candidates = [f for f in files if f["primary"]]
    if pack and len(files) == 1:
        candidates = files
    if not pack and not candidates:
        candidates = [f for f in files if f["filename"].lower().endswith(ext)
                      and not f["filename"].lower().endswith(("-sources.jar","-javadoc.jar"))]
    if len(candidates) != 1:
        return
    f = candidates[0]
    name = f["filename"]
    if (not name.lower().endswith(ext) or name.lower().endswith(("-sources.jar","-javadoc.jar"))
            or len(name.encode()) > 255 or re.search(r'[<>:"/\\|?*\x00-\x1f]',name)
            or not 1 <= f["size"] <= (512 if pack else 256)*1024*1024
            or not re.fullmatch(r"[0-9a-fA-F]{128}",f["hashes"].get("sha512",""))
            or not re.fullmatch(re.escape(shelf.CDN+pid+"/versions/")+r"[^/#?\s]+/[^/#?\s]+"+re.escape(ext),
                                f["url"],re.I)):
        return
    result = dict(id=row["id"],name=row["name"],number=row["version_number"],
                  kind=row["version_type"],date=row["date_published"],
                  games=row["game_versions"],loaders=row["loaders"])
    if pack:
        result["size"] = f["size"]
    return result


def entry(pair):
    kind,pid = pair
    path = shelf.args.cache/"releases"/(pid+".json")
    raw = shelf.get(path, f"https://api.modrinth.com/v2/project/{pid}/version")
    if not raw or len(raw)>12*1024*1024:
        return
    data = json.loads(raw)
    versions = [d for v in data if (d:=display(kind,pid,v))]
    if versions:
        return [kind,pid,versions]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("--cached-only",action="store_true")
    shelf.args = parser.parse_args()
    (shelf.args.cache/"releases").mkdir(exist_ok=True,parents=True)
    with ThreadPoolExecutor(4) as pool:
        rows = [r for r in pool.map(entry,sorted(set(projects(shelf.args.cache)))) if r]
    if {r[0] for r in rows} != {"mod","modpack"}:
        raise ValueError("Both catalogs are required")
    print("Projects",len(rows),"versions",sum(len(r[2]) for r in rows))
    (shelf.DEST/"release_index.jsonl").write_bytes(b"".join(shelf.dump(r)+b"\n" for r in rows))
