"""Offline secondary index for the display-only catalog.

Run after build_addon_preview.py using the SAME cached Modrinth responses.
Never contacts the network. A different project set fails before output.
"""
import argparse
from datetime import datetime
import json
from pathlib import Path
import re
import struct
import build_addon_preview as shelf


def text(s):
    return " ".join(s.lower().split()).replace("\0", "")


def record(row):
    # Keep search labels separate from installer metadata and disk paths.
    return dict(title=text(row["title"]), slug=text(row["slug"]),
                author=text(row["author"]), description=text(row["description"])[:220],
                created=datetime.fromisoformat(row["date_created"].replace("Z","+00:00")),
                updated=datetime.fromisoformat(row["date_modified"].replace("Z","+00:00")),
                games=row["versions"], categories=row["categories"], kind=row["project_type"],
                downloads=row["downloads"], client=row["client_side"] != "unsupported")


def all_projects():
    entries = {}
    for key in shelf.queries():
        page = shelf.page(key)
        if page:
            for card in page["hits"]:
                if shelf.compact(card,key):
                    entries[card["project_id"]] = record(card)
    return entries


def main():
    infile = (shelf.DEST/"addon-catalog.bin").read_bytes()
    size = int.from_bytes(infile[:4],"little")
    offsets = struct.unpack_from(f"<{size//4}I",infile)
    expected = {infile[start+2:start+10].decode("ascii") for start in offsets[:-1]
                if infile[start:start+2] == b"h/"}
    projects = all_projects()
    if projects.keys() != expected or not 0 < len(expected) < 65536:
        raise ValueError("Incompatible catalog and cached responses")
    ids = sorted(projects)
    width = (len(ids)+7)//8
    groups = {}
    content = bytearray()

    def include(tag, i):
        if tag not in groups:
            groups[tag] = bytearray(width)
        groups[tag][i // 8] |= 1 << (i % 8)

    for i, pid in enumerate(ids):
        row = projects[pid]
        if row["client"] and row["kind"] in {"mod","modpack","resourcepack","shader"}:
            include("k/"+row["kind"],i)
        if row["kind"] in {"mod","datapack"} and "datapack" in row["categories"]:
            include("k/datapack",i)
        for tag in row["categories"]:
            if re.fullmatch(r"[a-zA-Z0-9_+-]{1,96}",tag):
                include("c/"+tag,i)
        for game in row["games"]:
            if re.fullmatch(r"[a-zA-Z0-9_.+ -]{1,150}",game):
                include("g/"+game,i)
        terms = " ".join([row["author"],pid.lower(),row["description"]])
        content.extend(("\t".join([pid,row["title"],row["slug"],terms])+"\n").encode())
    groups["rows"] = content
    for name in ("created","updated","downloads"):
        order = sorted(range(len(ids)), key=lambda i:projects[ids[i]][name], reverse=True)
        groups["by/"+name] = struct.pack(f"<{len(order)}H",*order)
    raw = bytearray(4*(len(groups)+1))
    for i, key in enumerate(sorted(groups)):
        struct.pack_into("<I",raw,4*i,len(raw))
        raw.extend(key.encode("ascii")+b"\0"+groups[key])
    struct.pack_into("<I",raw,4*len(groups),len(raw))
    print(len(ids),"documents",len(groups)-4,"facets",len(raw),"bytes",flush=True)
    (shelf.DEST/"addon-search.bin").write_bytes(raw)


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    shelf.args=parser.parse_args()
    shelf.args.cached_only=True
    main()
