"""Write small, deterministic inputs for the isolated Windows datapack check."""

import argparse
import json
from pathlib import Path
import zipfile


def write_zip(path, entries):
    with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in sorted(entries.items()):
            item = zipfile.ZipInfo(name)
            item.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(item, data.encode("utf-8") if isinstance(data, str) else data)


def generate(output):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    fixtures = []
    for name, namespace, marker, number in (
        ("BH-World-Only-1.21.1.zip", "bh_world", "BH_WORLD_ONLY", 48),
        ("BH-Build-Wide-1.21.1.zip", "bh_build", "BH_BUILD_WIDE", 48),
        ("BH-Incompatible-1.20.1.zip", "bh_legacy", "BH_INCOMPATIBLE", 15),
    ):
        path = output / name
        functions = "functions" if number == 15 else "function"
        write_zip(path, {
            "pack.mcmeta": json.dumps({"pack": {"pack_format": number, "description": "BlockHarbor isolated acceptance: " + marker}}),
            f"data/{namespace}/{functions}/check.mcfunction": "tellraw @a " + json.dumps({"text": marker, "color": "green"}) + "\n",
        })
        fixtures.append(path)
    invalid = output / "BH-Invalid-No-Metadata.zip"
    write_zip(invalid, {"README.txt": "Deliberately invalid ZIP: no root pack.mcmeta. Must be rejected."})
    fixtures.append(invalid)
    for suffix in ("A", "B"):
        path = output / f"Build-{suffix}-NeoForge-1.21.1.zip"
        write_zip(path, {"blockharbor.json": json.dumps({
            "format": "BlockHarbor", "formatVersion": 1,
            "name": "Датапаки — тест " + suffix, "minecraft": "1.21.1",
            "loader": "neoforge", "loaderVersion": "21.1.267", "worlds": False,
        }, ensure_ascii=False)})
        fixtures.append(path)
    return fixtures


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    for path in generate(args.output):
        print(path)
