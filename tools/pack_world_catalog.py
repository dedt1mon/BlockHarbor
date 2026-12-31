"""Generate the embedded gzip snapshot. The Rust test detects any drift."""
import gzip
from pathlib import Path

catalog = Path(__file__).resolve().parents[1]/"core/src/worlds/scan/maps/blockharbor-v1.json"
raw = catalog.read_bytes()
if not 0 < len(raw) <= 4 * 1024**2:
    raise ValueError("World catalog exceeds four MiB")
with catalog.with_suffix(".json.gz").open("wb") as out:
    with gzip.GzipFile(filename="", mode="wb", fileobj=out, mtime=0, compresslevel=9) as archive:
        archive.write(raw)
