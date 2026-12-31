"""Prepare the display-only Modrinth shelf. No pack files or release metadata.
Use a scratch cache outside the source tree. No accounts, cookies or secrets.
Usage: python tools/build_addon_preview.py CACHE [--cached-only]
The optional CDN cache is reduced to 64px WebP by tools/pack_thumbnails.cjs.
Node and ImageMagick are needed only to regenerate thumbnails.
"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import argparse
import hashlib
import json
import re
import threading
import time
import subprocess
import struct
import urllib.parse
import urllib.request
from urllib.error import HTTPError

SRC = Path(__file__).resolve().parents[1] / "core/src"
DEST = SRC / "mods/api"
POPULAR = ("1.20.1", "1.21.1", "26.1.2", "1.21.11", "26.4.1", "1.21.8", "1.21.4",
           "1.20.4", "1.19.2", "1.18.2", "1.16.5", "1.12.2", "1.8", "1.8.9")
API = "https://api.modrinth.com/v2/search?"
CDN = "https://cdn.modrinth.com/data/"
SLOT = threading.Lock()
NEXT = 0.0
HEADERS = {"User-Agent":"dedt1mon/BlockHarbor/3.1.0 (catalog preview)"}
ASSET = re.compile(r"(?:icon|[a-zA-Z0-9]{32,128})(?:_(?:32|48|64|96|128|256|512))?\.(?:png|webp|gif|jpe?g)",re.I)


class Direct(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def get(path, url, images=False):
    global NEXT
    limit = 2*1024*1024 if images else 12*1024*1024
    if path.exists():
        return path.read_bytes()
    if args.cached_only:
        return None
    with SLOT:
        if not images or NEXT > time.monotonic() + 1:
            time.sleep(max(0, NEXT - time.monotonic()))
        if not images:
            NEXT = time.monotonic() + .42
    try:
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.build_opener(Direct()).open(req, timeout=14) as res:
            data = res.read(limit+1)
            if not 0 < len(data) <= limit:
                return None
            if not images:
                json.loads(data)
            elif not mime(data):
                return None
        path.write_bytes(data)
        return data
    except HTTPError as err:
        if err.code == 429:
            with SLOT:
                NEXT = max(NEXT, time.monotonic()+max(2, int(err.headers.get("Retry-After","30"))))
        print("Unavailable", path.name, err.code, flush=True)
    except (OSError,ValueError) as err:
        print("Skipped",path.name,err,flush=True)
    return None


def page(key):
    kind, game, loader, offset = key
    filters = [["categories:datapack" if kind=="datapack" else "project_type:"+kind]]
    if game:
        filters.append(["versions:"+game])
    if loader:
        filters.append(["categories:"+loader])
    if kind != "datapack":
        filters.append(["client_side:optional","client_side:required","client_side:unknown"])
    params = dict(query="",facets=json.dumps(filters,separators=(",",":")),index="relevance",offset=offset,limit=100)
    cache = args.cache / ("-".join(map(str,key))+"-100.json")
    if offset and not cache.is_file():
        start = args.cache / ("-".join(map(str,(*key[:3],0)))+"-100.json")
        if start.is_file() and json.loads(start.read_bytes())["total_hits"] <= offset:
            return None
    data = get(cache, API+urllib.parse.urlencode(params))
    if not data:
        return None
    row = json.loads(data)
    if row["offset"] != offset or row["limit"] != 100:
        return None
    return row


def compact(row, key):
    kind, game, loader, _ = key
    pid = row["project_id"]
    if not re.fullmatch(r"[a-zA-Z0-9]{8}",pid) or (game and game not in row["versions"]):
        return None
    if loader and loader not in row["categories"]:
        return None
    if kind == "datapack":
        if row["project_type"] not in ("datapack","mod") or "datapack" not in row["categories"]:
            return None
    elif row["project_type"] != kind or row["client_side"] == "unsupported":
        return None
    icon = row.get("icon_url") or ""
    prefix = CDN+pid+"/"
    name = icon.removeprefix(prefix)
    hit = dict(id=pid,title=row["title"][:100],author=row["author"][:64],
               downloads=row["downloads"],projectType=row["project_type"],description="")
    if icon.startswith(prefix) and len(name)<=144 and ASSET.fullmatch(name):
        hit["iconAsset"] = name
    return hit


def queries():
    releases = [v["id"] for v in json.loads((SRC/"mojang.json").read_bytes())["versions"] if v["type"]=="release"]
    games = list(dict.fromkeys([*POPULAR,*releases[:releases.index("1.7.10")+1]]))
    engines = json.loads((SRC/"manager/loader-preview.json").read_bytes())
    for offset in range(0,1000,100):
        yield ("modpack","","",offset)
    for game in games:
        for engine,groups in engines.items():
            if any(game in group["games"] for group in groups):
                yield ("mod",game,engine,0)
        for kind in ("resourcepack","shader","datapack"):
            yield (kind,game,"",0)
    for key in POPULAR:
        yield ("modpack",key,"",0)
    # Extend all popular filters in rounds. A partial refresh keeps
    # a contiguous prefix even when the network is interrupted.
    for offset in range(100, 800, 100):
        for game in POPULAR:
            for loader, groups in engines.items():
                if any(game in group["games"] for group in groups):
                    yield ("mod",game,loader,offset)
            for kind in ("resourcepack","shader","datapack","modpack"):
                yield (kind,game,"",offset)
    for game in games:
        if game in POPULAR:
            continue
        for offset in range(100,500,100):
            for engine,groups in engines.items():
                if any(game in group["games"] for group in groups):
                    yield ("mod",game,engine,offset)
            for kind in ("resourcepack","shader","datapack"):
                yield (kind,game,"",offset)


def dump(value):
    return json.dumps(value,ensure_ascii=False,separators=(",",":")).encode("utf-8")


def mime(data):
    if data.startswith(b"RIFF") and data[8:12]==b"WEBP": return "webp"
    if data.startswith(b"\x89PNG\r\n\x1a\n"): return "png"
    if data.startswith(b"\xff\xd8\xff"): return "jpeg"
    if data[:6] in (b"GIF89a",b"GIF87a"): return "gif"
    return None


def icon(pair):
    pid,name = pair
    ref = pid+"/"+name
    image = args.cache/"images"/hashlib.sha256(ref.encode()).hexdigest()
    data = get(image,CDN+ref,True)
    if data and mime(data):
        return ref, image.name


def build():
    args.cache.mkdir(parents=True,exist_ok=True)
    (args.cache/"images").mkdir(exist_ok=True)
    keys = list(queries())
    pages,projects = {},{}
    print("Filters",len(keys),flush=True)
    with ThreadPoolExecutor(6) as pool:
        for i,(key,data) in enumerate(zip(keys,pool.map(page,keys))):
            if i%50==0:print("Search",i,len(pages),len(projects),flush=True)
            if not data:
                continue
            for index in range(0,len(data["hits"]),20):
                ids=[]
                for card in data["hits"][index:index+20]:
                    hit=compact(card,key)
                    if hit and hit["id"] not in ids:
                        projects[hit["id"]]=hit
                        ids.append(hit["id"])
                if ids:
                    pages["/".join((*key[:3],str(key[3]+index)))]=[data["total_hits"],ids]
    print("Pages",len(pages),"projects",len(projects),flush=True)
    for kind in ("mod","shader","resourcepack","datapack","modpack"):
        if not any(k.startswith(kind+"/") for k in pages):
            raise ValueError("Missing "+kind)
    images = {(p["id"],p["iconAsset"]) for p in projects.values() if p.get("iconAsset")}
    records = {b"p/"+name.encode():dump(page) for name,page in pages.items()}
    records.update({b"h/"+pid.encode():dump(hit) for pid,hit in projects.items()})
    icons = 0
    with ThreadPoolExecutor(5) as pool:
        names = [entry for entry in pool.map(icon,sorted(images)) if entry]
    subprocess.run(["node", str(Path(__file__).with_name("pack_thumbnails.cjs")),str(args.cache)],check=True)
    for ref, name in names:
        path = args.cache/"small"/name
        if not path.is_file():
            continue
        data = path.read_bytes()
        if 24 <= len(data) <= 24576 and mime(data) == "webp":
            records[b"i/"+ref.encode()] = data
            icons += 1
    if icons<len(images)*.90 or len(pages)<300:
        raise ValueError("Incomplete offline data. Check network, previous cache and API rate limits.")
    print("CDN thumbnails",icons,"of",len(images),flush=True)
    # Sorted offset directory, then key/NUL/payload records. Binary search
    # directly in the executable touches only the requested records.
    raw = bytearray(4*(len(records)+1))
    for i, key in enumerate(sorted(records)):
        assert b"\0" not in key
        struct.pack_into("<I",raw,4*i,len(raw))
        raw.extend(key+b"\0"+records[key])
    struct.pack_into("<I",raw,4*len(records),len(raw))
    (DEST/"addon-catalog.bin").write_bytes(raw)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("--cached-only",action="store_true")
    args=parser.parse_args()
    build()
