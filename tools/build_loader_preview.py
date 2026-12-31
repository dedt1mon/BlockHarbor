"""Rebuild the display-only loader lists. Does not change any installer pins."""
import json
from pathlib import Path
import re
import sys
import urllib.request
from xml.etree import ElementTree

SRC = Path(__file__).resolve().parents[1] / "core/src"
GAMES = {v["id"] for v in json.loads((SRC / "mojang.json").read_bytes())["versions"]}
CACHE = Path(sys.argv[1]) if len(sys.argv) > 1 else None


def load(name, url):
    if CACHE:
        return (CACHE / name).read_bytes()
    req = urllib.request.Request(url, headers={"User-Agent": "dedt1mon/BlockHarbor/3.1.0"})
    with urllib.request.urlopen(req, timeout=30) as response:
        return response.read(4 * 1024 * 1024)


def numbers(v):
    return tuple(map(int, v.split(".")))


def maven(loader, url):
    name = "forge" if loader == "forge" else "neo"
    xml = ElementTree.fromstring(load(name, url + "/maven-metadata.xml"))
    rows = {}
    for entry in xml.findall("./versioning/versions/version"):
        version = entry.text
        if loader == "forge":
            game, _, version = version.partition("-")
            if not re.fullmatch(r"1\.\d+(?:\.\d+)?|2[6-9]\.\d+(?:\.\d+)?", game):
                continue
            if (not re.fullmatch(r"\d+\.\d+\.\d+(?:\.\d+)?", version)
                    or (numbers(game) < (1, 13) and
                        (game != "1.12.2" or numbers(version) < (14, 23, 5, 2859)))):
                continue
        else:
            if not re.fullmatch(r"\d+\.\d+\.\d+(?:\.\d+)?", version):
                continue
            groups = version.split(".")
            if len(groups) == 3:
                game = "1." + groups[0] + ("." + groups[1] if groups[1] != "0" else "")
                if numbers(game) < (1, 20, 2):
                    continue
            else:
                game = ".".join(groups[:2 if groups[2] == "0" else 3])
        if game in GAMES:
            rows.setdefault(game, set()).add(version)
    promos = {}
    if loader == "forge":
        promos = json.loads(load("forge-promos", "https://files.minecraftforge.net/net/minecraftforge/forge/promotions_slim.json"))["promos"]
        for game, item in json.loads((SRC / "forge/legacy.json").read_bytes())["games"].items():
            rows[game] = {item["pin"]}
    return [{"games": [g], "choices": sorted(options,
             key=lambda v: (v == promos.get(g + "-recommended"), numbers(v)), reverse=True)}
            for g, options in sorted(rows.items())]


def knot(loader, url, coordinate, main):
    games = sorted({row["version"] for row in json.loads(load(loader + "-game", url + "/game"))} & GAMES)
    allowed = {"https://maven.fabricmc.net/"}
    # Keep only common, supported versions across both obfuscated and
    # unobfuscated game metadata. Per-game requests refresh this preview.
    common = None
    for game in ["1.18.2", "1.19.2", "1.20.1", "1.21.1", "26.1.2"]:
        choices = set()
        for row in json.loads(load(loader + "-loader-" + game, url + "/loader/" + game)):
            version = row["loader"]["version"]
            if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_+.-]{0,95}", version) or ".." in version:
                continue
            if row["loader"]["maven"] != coordinate + ":" + version:
                continue
            meta = row.get("launcherMeta") or {}
            client = meta.get("mainClass")
            if isinstance(client, dict):
                client = client.get("client")
            if client not in (main, "net.fabricmc.loader.launch.knot.KnotClient", None):
                continue
            if not all(lib.get("url") in allowed for side in ("common", "client")
                       for lib in meta.get("libraries", {}).get(side, [])):
                continue
            stable = row["loader"].get("stable", True) and re.fullmatch(r"\d+(?:\.\d+)+", version)
            choices.add((numbers(version) if stable else (), version))
        common = choices if common is None else common & choices
    if not common or not games:
        raise ValueError(loader)
    return [{"games": games, "choices": [v for _, v in sorted(common, reverse=True)]}]


def build():
    lists = {
        "forge": maven("forge", "https://maven.minecraftforge.net/net/minecraftforge/forge"),
        "neoforge": maven("neoforge", "https://maven.neoforged.net/releases/net/neoforged/neoforge"),
        "fabric": knot("fabric", "https://meta.fabricmc.net/v2/versions", "net.fabricmc:fabric-loader",
                       "net.fabricmc.loader.impl.launch.knot.KnotClient"),
    }
    for k, entries in lists.items():
        print(k, sum(len(e["games"]) for e in entries), sum(len(e["choices"]) for e in entries))
        assert entries and all(e["choices"] for e in entries)
    (SRC / "manager/loader-preview.json").write_text(json.dumps(lists, separators=(",", ":"))+"\n", encoding="utf-8")


if __name__ == "__main__":
    build()
