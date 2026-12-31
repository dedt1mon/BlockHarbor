"""R30 native IPC and local release integration, with no external requests.

Point BH_MAPS_KIT at the unpacked owner kit containing Repository/ and Releases/.
The Rust adapter and every world written by it are confined to a fresh temp tree.
"""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import zipfile

PROJECT = Path(__file__).resolve().parents[2]
EXE = Path(os.getenv("CARGO_TARGET_DIR", PROJECT / "target")) / "debug/examples/ui_test"
PINS = {r["file"]: r for r in json.loads((PROJECT/"core/src/worlds/scan/maps/catalog.json").read_bytes()) if "file" in r}
def pin(row):
    return PINS.get(file_id(row), {})
ONE_CHUNK = 8922175
STARTER = 8170478


@contextlib.contextmanager
def native(preview=None):
    env = os.environ.copy()
    for var in ("BH_MAPS_PREVIEW", "BH_MAPS_ORIGIN"):
        env.pop(var, None)
    if preview:
        env["BH_MAPS_PREVIEW"] = str(preview.resolve())
    with tempfile.TemporaryDirectory(prefix="bh-r30-") as temporary:
        # Rust tempfile uses TMPDIR on Unix and the Windows temporary path on Windows.
        sandbox = Path(temporary).resolve()
        env.update(TEMP=str(sandbox), TMP=str(sandbox), TMPDIR=str(sandbox))
        with subprocess.Popen(
            [str(EXE)], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            text=True, encoding="utf-8"
        ) as proc:
            try:
                data = Path(json.loads(proc.stdout.readline())).resolve()
                if data.name != "BlockHarbor-Dev4" or sandbox not in data.parents:
                    raise RuntimeError("Adapter did not create a private test directory")

                def call(cmd, **args):
                    print(json.dumps(dict(command=cmd, args=args)), file=proc.stdin, flush=True)
                    return json.loads(proc.stdout.readline())

                counter = 0
                def create(game, loader="vanilla"):
                    nonlocal counter
                    counter += 1
                    result = call("apply", op=dict(
                        action="create", name=f"Maps {counter} {game}",
                        loader=loader, version=game, loaderVersion=None
                    ))
                    assert "Ok" in result, (game, loader, result)
                    instance = result["Ok"]["active"]
                    if not re.fullmatch("[0-9a-f]{32}", instance):
                        raise RuntimeError("Unexpected instance ID")
                    saves = data / "instances" / instance / "saves"

                    def op(action, **fields):
                        return call("worlds", id=instance, op=dict(action=action, **fields))

                    def cleanup(world):
                        # Never follow a redirected root or remove the whole saves directory.
                        if (world.parent != saves or world.is_symlink()
                                or world.resolve(strict=True) != world
                                or not world.is_dir() or not (world / "level.dat").is_file()):
                            raise RuntimeError(f"Refusing cleanup of {world}")
                        shutil.rmtree(world)
                    return op, saves, cleanup

                yield create
            finally:
                proc.stdin.close()


def file_id(row):
    return int(row["asset"].removesuffix(".zip").split("-")[-1])


def shelf_for(op, revision):
    shelf = op("mapCatalog")["Ok"]
    assert "worlds" not in shelf
    assert not shelf["managed"] and shelf["bundledRevision"] == 2
    assert shelf["revision"] == revision, (shelf["revision"], revision)
    names = [r["project"].casefold() for r in shelf["catalog"]]
    assert len(set(names)) == len(names), names
    return shelf


def mismatch(op, saves, row, key):
    result = op("downloadCatalogMap", project=row["name"], key=key)
    assert "Err" in result, (row["name"], result)
    assert not list(saves.glob("*/level.dat"))


def check_matrix(create, rows, revision):
    """Every supported game must select exactly one SHA-512 per compatible name."""
    by_name = {row["name"] for row in rows}
    versions = {v for row in rows for v in row["games"]}
    forge_games = {v for row in rows if pin(row).get("loader") for v in row["games"]}
    cases = {(v, "vanilla") for v in versions}
    cases.update((v, loader) for v in forge_games
                 for loader in ("forge", "neoforge", "fabric", "quilt"))
    matched = set()
    for game, loader in sorted(cases):
        op, saves, _ = create(game, loader)
        shelf = shelf_for(op, revision)
        selected = {r["project"]: r for r in shelf["catalog"] if r["project"] in by_name}
        expected = {}
        for row in rows:
            if game not in row["games"]:
                continue
            mod = pin(row).get("required")
            if pin(row).get("loader",loader) != loader:
                mismatch(op, saves, row, row["sha512"])
                continue
            name = row["name"]
            assert name not in expected, (name, game)
            expected[name] = row["sha512"]
            card = selected.get(name)
            assert card and card["key"] == row["sha512"], (game, loader, name)
            assert card["author"] == row["author"] and card["size"] == row["size"]
            assert card["icon"] == "data:image/png;base64," + row["icon"]
            if mod:
                assert isinstance(card.get("requiresMod"), str), (game, name, card.get("requiresMod"))
                assert mod.casefold() in card["requiresMod"].replace("’", "'").casefold(), (name, card["requiresMod"])
            else:
                assert not card.get("requiresMod"), name
            matched.add((file_id(row), game))
        assert {n: c["key"] for n, c in selected.items()} == expected, (game, loader)
    assert matched == {(file_id(row), v) for row in rows for v in row["games"]}
    print(f"PASS revision {revision}, {len(versions)} games, {len(matched)} version choices, "
          "all icons and loader restrictions", flush=True)


def install(op, saves, row, expected_level):
    before = set(saves.glob("*/level.dat"))
    result = op("downloadCatalogMap", project=row["name"], key=row["sha512"])
    assert "Ok" in result, (row["asset"], result)
    world = saves / result["Ok"]["folder"]
    assert world.parent == saves and world.resolve() == world
    assert set(saves.glob("*/level.dat")) - before == {world / "level.dat"}
    assert (world / "level.dat").read_bytes() == expected_level, row["asset"]
    assert not (world / "session.lock").exists()
    return world


def install_all(create, kit, rows):
    installs = 0
    for row in rows:
        ident = file_id(row)
        asset = kit / "Releases" / row["tag"] / row["asset"]
        assert asset.stat().st_size == row["size"]
        digest = hashlib.sha512()
        with asset.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        assert digest.hexdigest() == row["sha512"], asset
        with zipfile.ZipFile(asset) as archive:
            levels = [name for name in archive.namelist() if name.split("/")[-1] == "level.dat"]
            if ident == ONE_CHUNK:
                variants = {
                    "1.21.4": "One Chunk 1.3/One Chunk/level.dat",
                    "26.3": "One Chunk 1.3/level.dat",
                }
                assert set(variants.values()) == set(levels)
                assert len({archive.read(n) for n in levels}) == 2
            elif pin(row).get("main"):
                roots = {}
                for version in row["games"]:
                    path = pin(row).get("roots",{}).get(version, pin(row)["main"])
                    assert path in levels
                    roots.setdefault(path,version)
                variants = {v:path for path,v in roots.items()}
            else:
                assert len(levels) == 1, (ident, levels)
                variants = {row["games"][0]: levels[0]}
            for game, level in variants.items():
                assert game in row["games"]
                op, saves, cleanup = create(game, pin(row).get("loader","vanilla"))
                mismatch(op, saves, row, "0" * 128)
                world = install(op, saves, row, archive.read(level))
                try:
                    worlds = op("installedWorlds")["Ok"]["worlds"]
                    assert [w["folder"] for w in worlds] == [world.name]
                    if ident == ONE_CHUNK:
                        assert worlds[0]["version"] == game, (game, worlds[0]["version"])
                finally:
                    cleanup(world)
                installs += 1
                print("PASS", ident, game, row["name"], flush=True)
    assert installs == sum(len({pin(r).get("roots", {}).get(g,pin(r).get("main")) for g in r["games"]}) for r in rows)
    print(f"PASS {len(rows)} ZIPs, {installs} installs including both One Chunk roots")


def updates(starter):
    with tempfile.TemporaryDirectory() as work:
        repo = Path(work) / "Repository"
        repo.mkdir()
        target = repo / "catalog-v1.json"
        item = dict(starter, name="Test A", games=["1.12.2"])

        def write(revision, row):
            target.write_text(json.dumps(dict(schema=1, revision=revision, maps=[row])), encoding="utf-8")

        write(3, item)
        with native(Path(work)) as create:
            op, saves, _ = create("1.12.2")
            assert op("refreshMaps")["Ok"]["changed"]
            assert any(c["project"] == "Test A" for c in shelf_for(op, 3)["catalog"])
            write(4, {})
            assert not op("refreshMaps")["Ok"]["available"]
            shelf_for(op, 3)
            write(4, dict(item, name="Test B"))
            assert op("refreshMaps")["Ok"]["changed"]
            assert any(c["project"] == "Test B" for c in shelf_for(op, 4)["catalog"])
            mismatch(op, saves, item, item["sha512"])
            write(3, item)
            assert not op("refreshMaps")["Ok"]["changed"]
            target.unlink()
            assert not op("refreshMaps")["Ok"]["available"]
            assert any(c["project"] == "Test B" for c in shelf_for(op, 4)["catalog"])
            print("PASS refresh, stale selection, invalid update, rollback and missing file")


def run():
    kit = Path(os.environ["BH_MAPS_KIT"]).resolve()
    doc = json.loads((kit / "Repository/catalog-v1.json").read_bytes())
    rows = doc["maps"]
    assert doc["schema"] == 1 and doc["revision"] == 2
    assert len(rows) == len({file_id(r) for r in rows}) == len(PINS) + 1
    assert len({r["name"] for r in rows}) >= 21
    assert all(r.get("icon") for r in rows)
    starter = next(row for row in rows if file_id(row) == STARTER)
    with native() as create:
        check_matrix(create, rows, 0)
        op, saves, cleanup = create("1.12.2")
        with zipfile.ZipFile(kit / "Releases" / starter["tag"] / starter["asset"]) as archive:
            level = archive.read("1.12.2 basic SkyBlock/level.dat")
        first = install(op, saves, starter, level)
        second = install(op, saves, starter, level)
        assert first != second and (first / "level.dat").read_bytes() == level
        cleanup(first)
        cleanup(second)
        print("PASS built-in 1.12.2 SkyBlock works without an origin, both saves preserved")
    with native(kit) as create:
        op, _, _ = create("1.12.2")
        assert op("refreshMaps")["Ok"]["changed"]
        assert not op("refreshMaps")["Ok"]["changed"]
        check_matrix(create, rows, doc["revision"])
        install_all(create, kit, rows)
    updates(starter)


if __name__ == "__main__":
    run()
