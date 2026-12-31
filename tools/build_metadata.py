"""Reproduce the public, pinned Mojang JSON archive (Python 3.10+ standard library)."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha1, sha256
import json
from pathlib import Path
import re
import tempfile
import time
from urllib.request import build_opener, HTTPRedirectHandler
from urllib.parse import urlsplit
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1] / "core" / "src"
HOSTS = ("piston-meta.mojang.com", "launchermeta.mojang.com")
LIMIT = 16 * 1024**2


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def java_pins():
    source = (ROOT / "java.rs").read_text(encoding="utf-8")
    builds = re.findall(r"const J(\d+): Build = Build \{([^}]+)\};", source)
    for major, body in builds:
        pin = re.search(r'sha1: "([a-f0-9]{40})"', body)[1]
        yield dict(id="Java " + major, sha1=pin,
                   sha256=re.search(r'sha256: "([a-f0-9]{64})"', body)[1],
                   size=int(re.search(r'size: (\d+)', body)[1]),
                   url=f"https://piston-meta.mojang.com/v1/packages/{pin}/manifest.json")


def verify(spec, data):
    if (not 0 < len(data) <= LIMIT or len(data) != spec.get("size", len(data))
            or sha1(data).hexdigest() != spec["sha1"]
            or ("sha256" in spec and sha256(data).hexdigest() != spec["sha256"])):
        raise ValueError(f'Invalid metadata for {spec["id"]}')
    obj = json.loads(data)
    if not isinstance(obj, dict):
        raise ValueError("Expected Mojang JSON object")
    if spec.get("type") == "release" and (obj.get("id") != spec["id"] or "assetIndex" not in obj):
        raise ValueError("Unexpected release metadata")
    return obj


def fetch(spec, cache):
    pin = spec["sha1"]
    url = urlsplit(spec["url"])
    if (url.scheme != "https" or url.netloc not in HOSTS or url.query or url.fragment
            or not re.fullmatch(r"[a-f0-9]{40}", pin)
            or not re.fullmatch(r"/v1/packages/" + pin + r"/[\w.-]+\.json", url.path)):
        raise ValueError(spec["url"])
    path = cache / f"{pin}.json"
    if path.exists():
        data = path.read_bytes()
        verify(spec, data)
        return data
    hosts = [url.netloc, next(h for h in HOSTS if h != url.netloc)]
    for attempt in range(4):
        try:
            origin = f"https://{hosts[attempt % 2]}{url.path}"
            with build_opener(NoRedirect).open(origin, timeout=16) as response:
                data = response.read(LIMIT + 1)
                header = response.getheader("Content-Length")
                if response.status != 200 or (header and len(data) != int(header)):
                    raise ValueError("Incomplete metadata")
            verify(spec, data)
            path.write_bytes(data)
            return data
        except (OSError, ValueError) as err:
            if attempt == 3:
                raise RuntimeError(f'Could not fetch {spec["id"]}: {err}') from err
            print(f'Retrying {spec["id"]} ({type(err).__name__})', flush=True)
            time.sleep(attempt + 1)


def build(cache):
    cache.mkdir(parents=True, exist_ok=True)
    metadata = {}
    manifest = json.loads((ROOT / "mojang.json").read_bytes())
    releases = [v for v in manifest["versions"] if v["type"] == "release"]
    java = list(java_pins())
    if not releases or len(java) != 5:
        raise ValueError("Missing version pins")
    with ThreadPoolExecutor(max_workers=8) as pool:
        def add(group):
            specs = {v["sha1"]: v for v in group}
            for pin, data in zip(specs, pool.map(lambda spec: fetch(spec, cache), specs.values())):
                metadata[pin] = data
            print(f"{len(specs)} documents verified", flush=True)
        add(releases + java)
        add([json.loads(metadata[v["sha1"]])["assetIndex"] for v in releases])
    dest = ROOT / "bundled.zip"
    with ZipFile(dest.with_suffix(".tmp"), "w", allowZip64=False) as archive:
        for pin, data in sorted(metadata.items()):
            info = ZipInfo(pin + ".json", (1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data, compress_type=ZIP_DEFLATED, compresslevel=9)
    dest.with_suffix(".tmp").replace(dest)
    print(f"{len(metadata)} documents, {dest.stat().st_size} bytes, SHA-256 {sha256(dest.read_bytes()).hexdigest()}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, help="Reuse a separate metadata-only cache")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        build(args.cache or Path(tmp))
