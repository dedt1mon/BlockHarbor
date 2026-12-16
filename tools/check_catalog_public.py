"""Isolated CI: retrieve byte-pinned public releases only. Never run their code."""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit
import subprocess, json, hashlib, zipfile
root=Path("public-files")
root.mkdir()
pins={}
def get(row):
    u,h,n=row
    assert len(h)==128 and all(c in "0123456789abcdef" for c in h)
    assert urlsplit(u).hostname in {"github.com","cdn.modrinth.com"} and u.startswith("https://")
    assert 0<n<=192*1024*1024
    path=root/h
    subprocess.run(["curl","-A","dedt1mon/BlockHarbor-3.0.1 compatibility validation","--proto","=https","--retry","3","--max-time","120","-fsSL","--max-filesize",str(n),"-o",path,u],check=True)
    assert path.stat().st_size==n and hashlib.sha512(path.read_bytes()).hexdigest()==h
    return path
for project in json.loads(Path("launcher/author_packs.json").read_bytes())["projects"]:
    for pack in project["releases"]:
        path=get((pack["url"],pack["sha512"],pack["size"]))
        with zipfile.ZipFile(path) as archive:
            raw=json.loads(archive.read("modrinth.index.json"))
            for f in raw["files"]:
                url=f["downloads"][0]
                assert url.startswith("https://cdn.modrinth.com/data/")
                pins[f['hashes']['sha512']]=(url,f['hashes']['sha512'],f["fileSize"])
print(len(pins),"unique pack assets")
for project in json.loads(Path("launcher/author_releases.json").read_bytes())["projects"]:
    for release in project["releases"]:
        f=release["file"]
        pins[f["sha512"]]=(f["url"],f["sha512"],f["size"])
with ThreadPoolExecutor(5) as p:
    list(p.map(get,pins.values()))
print(len(list(root.iterdir())), "verified downloads")

listed = 0
for path in root.iterdir():
    with zipfile.ZipFile(path) as z:
        entries = z.infolist()
        assert len(set(r.filename for r in entries)) == len(entries) == len(set(r.header_offset for r in entries))
        assert sum(r.file_size for r in entries)<512*1024**2
        assert z.testzip() is None
        listed += len(entries)
print(listed,"entries checked for CRC and unique paths/offsets")
