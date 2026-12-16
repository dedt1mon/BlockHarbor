"""Create a verified offline component pack from already verified publisher downloads."""
from __future__ import annotations

import hashlib
import io
from pathlib import Path
import struct
import sys
import zipfile

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from launcher import aliases, builtin_pack as fmt, e4steam, skin_components


def pins():
    # Do not ship the on-demand Quick Skin JARs or game files here.
    for key in sorted(e4steam._CATALOG["files"]):
        if key.startswith("core/"):
            a = e4steam._asset("core", key)
            yield a.filename, a.size, a.digest, a.algorithm
    for row in aliases._SKIN_RELEASES.values():
        a = aliases.ModRelease("CustomSkinLoader", frozenset(), row["url"], row["size"], row["sha512"])
        yield a.filename, a.size, a.sha512, "sha512"
    # Different Minecraft versions can share the same publisher artifact.
    # Keep the choice of which one to install in the existing loader catalog.
    seen = set()
    for row in skin_components.CATALOG["quickskin"].values():
        for key in row["dependencies"]:
            a = skin_components.release(key)
            if a.mod_ids == {"architectury"} and a.sha512 not in seen:
                seen.add(a.sha512)
                yield a.filename, a.size, a.sha512, "sha512"


def _slices(raw):
    # Split at compressed payload boundaries. Do not extract, re-encode, or
    # change even one byte of a member, ZIP header, notice or signature.
    cuts = {0, len(raw)}
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        for member in archive.infolist():
            if member.compress_size >= 256:
                start = member.header_offset + 30 + sum(struct.unpack_from("<HH", raw, member.header_offset + 26))
                cuts.update((start, start + member.compress_size))
    positions = sorted(cuts)
    for start, end in zip(positions, positions[1:]):
        yield raw[start:end]


def write(files, path):
    records = list(files)
    if not 0 < len(records) <= fmt.MAX_FILES:
        raise ValueError("Bad release count")
    spans, entries, chunks = {}, [], {}
    with path.open("xb") as stream:
        stream.write(fmt.HEADER.pack(fmt.MAGIC, len(records)))
        stream.write(bytes(len(records) * fmt.ENTRY.size))
        for source, size, digest, algorithm in records:
            raw = source.read_bytes()
            if len(raw) != size or hashlib.new(algorithm, raw).hexdigest() != digest:
                raise ValueError(f"Unexpected release bytes: {source.name}")
            recipe = []
            for chunk in _slices(raw):
                key = hashlib.sha256(chunk).digest()
                if key not in chunks:
                    chunks[key] = (stream.tell(), len(chunk))
                    stream.write(chunk)
                offset, count = chunks[key]
                if recipe and sum(recipe[-1]) == offset:
                    recipe[-1] = (recipe[-1][0], recipe[-1][1] + count)
                else:
                    recipe.append((offset, count))
            key = bytes.fromhex(digest)[:32]
            if key in spans or not 0 < len(recipe) <= fmt.MAX_PARTS:
                raise ValueError("Duplicate or oversized component")
            spans[key] = stream.tell()
            entries.append(fmt.ENTRY.pack(key, spans[key], len(recipe)))
            for part in recipe:
                stream.write(fmt.SPAN.pack(*part))
        stream.seek(fmt.HEADER.size)
        stream.writelines(entries)
    for source, size, digest, algorithm in records:
        if fmt.read(path, size, digest, algorithm) != source.read_bytes():
            raise ValueError(f"Cannot reproduce {source.name}")
    return path


def stage_offline(source, stage):
    """Restore the exact pack from ordered source slices, checking all original pins."""
    output = stage / "bundled" / "e4steam" / fmt.FILE
    output.parent.mkdir(parents=True, exist_ok=True)
    parts = sorted(source.glob("builtins-v1.part-*"))
    if [p.name for p in parts] != [f"builtins-v1.part-{i:03d}" for i in range(15)]:
        raise ValueError("Incomplete offline component source")
    digest = hashlib.sha256()
    with output.open("xb") as stream:
        for part in parts:
            if part.is_symlink() or not part.is_file() or part.stat().st_size > 2*1024*1024:
                raise ValueError("Invalid offline component source")
            data = part.read_bytes()
            stream.write(data)
            digest.update(data)
    if (output.stat().st_size != 30387176 or digest.hexdigest()
            != "7bb6ee338f5bac2a89eb7b2a21cb6106674c344e2540f47f0a16597d891ff884"):
        raise ValueError("Unexpected bundled component archive")
    for name, size, checksum, algorithm in pins():
        if fmt.read(output.resolve(), size, checksum, algorithm) is None:
            raise ValueError("Invalid offline component: " + name)
    return output


def build(cache, stage):
    dest = stage / "bundled" / "e4steam"
    dest.mkdir(parents=True, exist_ok=True)
    return write(((cache / name, size, digest, algo) for name, size, digest, algo in pins()),
                 (dest / fmt.FILE).resolve())


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("stage", type=Path)
    args = parser.parse_args()
    print(build(args.cache, args.stage))
