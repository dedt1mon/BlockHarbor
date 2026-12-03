#!/usr/bin/env python3
"""Observe Paxi 5.1.3 in disposable NeoForge 1.21.1 server worlds.

Requires an already installed official NeoForge 21.1.267 server and the two
pinned official mods. Downloads no game files, never uses user saves, and runs
only on loopback. Uses production DatapackService and BuildCare for mutations;
the HTTP/browser flows and native Windows launcher have separate tests.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import queue
import shutil
import socket
import subprocess
import sys
import threading
import time
from unittest.mock import patch
import zipfile


NEOFORGE = "21.1.267"
PINNED_MODS = {
    "paxi": ("Paxi-1.21.1-NeoForge-5.1.3.jar", 102980,
             "ed6a33eb9a4ac6ce4dd0cd03a45aba6068536121ab89cd4040d8c53964d59a7a8ceaee2f3bae13a3df3813eaf8d4fc4f82883e28ac4577b53aa26b750a181699"),
    "yungsapi": ("YungsApi-1.21.1-NeoForge-5.1.9.jar", 413763,
                 "7e3cf0b429e8a1c51dca094c2d8eabf12245bb42cbcd8b6e3e54959f931bef93201b81a08d200b417059aaa438e8eb445c3978a09568597bfb588199b7775967"),
}
WORLD_MARKER = "BH_DATAPACK_WORLD_ONLY"
GLOBAL_MARKER = "BH_DATAPACK_BUILD_WIDE"
ORDER_MARKERS = ("BH_ORDER_WORLD", "BH_ORDER_GLOBAL_UNORDERED", "BH_ORDER_A", "BH_ORDER_B")


def digest(path: Path, name="sha256") -> str:
    hasher = hashlib.new(name)
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(block)
    return hasher.hexdigest()


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def pack(path: Path, functions: dict[str, str]):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("pack.mcmeta", json.dumps({"pack": {
            "pack_format": 48, "description": "BlockHarbor disposable datapack acceptance fixture"}}))
        for identifier, marker in functions.items():
            namespace, name = identifier.split(":", 1)
            archive.writestr(f"data/{namespace}/function/{name}.mcfunction", f"say {marker}\n")


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def prepare_build(path: Path, prepared: Path, mod_paths: dict[str, Path]):
    path.mkdir(exist_ok=True)
    shutil.copytree(prepared / "libraries", path / "libraries")
    (path / "mods").mkdir(exist_ok=True)
    for key, source in mod_paths.items():
        name, size, expected = PINNED_MODS[key]
        require(source.stat().st_size == size and digest(source, "sha512") == expected,
                f"Unexpected {key} artifact")
        shutil.copyfile(source, path / "mods" / name)
    # Explicit CLI acceptance is scoped exclusively to this new disposable tree.
    (path / "eula.txt").write_text("# Disposable BlockHarbor local QA fixture\neula=true\n", encoding="utf-8")
    properties = {
        "server-ip": "127.0.0.1", "server-port": str(free_port()),
        "online-mode": "true", "enforce-secure-profile": "true",
        "white-list": "true", "enable-rcon": "false", "enable-query": "false",
        "enable-status": "false", "max-players": "1", "view-distance": "2",
        "simulation-distance": "2", "spawn-protection": "0", "difficulty": "peaceful",
        "level-type": "minecraft:flat", "generate-structures": "false",
        "generator-settings": json.dumps({"biome": "minecraft:plains", "layers": [
            {"block": "minecraft:bedrock", "height": 1},
            {"block": "minecraft:dirt", "height": 2},
            {"block": "minecraft:grass_block", "height": 1}]}),
        "allow-nether": "false", "spawn-animals": "false", "spawn-monsters": "false",
        "spawn-npcs": "false", "motd": "Disposable BlockHarbor datapack QA",
    }
    (path / "server.properties").write_text("".join(f"{k}={v}\n" for k, v in properties.items()), encoding="utf-8")


def run_world(java: str, build: Path, world: str, case: str, logs: Path,
              *, expect_world: bool, expect_global: bool, expect_order: str | None = None,
              before_probes=()):
    platform = "win" if os.name == "nt" else "unix"
    args_file = build / "libraries/net/neoforged/neoforge" / NEOFORGE / f"{platform}_args.txt"
    require(args_file.is_file(), f"Missing NeoForge launch arguments: {args_file}")
    command = [java, "-Xms256M", "-Xmx1536M", "-XX:ActiveProcessorCount=4",
               "-Djava.net.preferIPv4Stack=true", "-Dterminal.jline=false",
               "-Dterminal.ansi=false", "@" + str(args_file),
               "--nogui", "--universe", "saves", "--world", world]
    started = time.monotonic()
    lines: list[str] = []
    pending: queue.Queue[str | None] = queue.Queue()
    process = subprocess.Popen(command, cwd=build, stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               text=True, encoding="utf-8", errors="replace", bufsize=1)

    def pump():
        for line in process.stdout:
            pending.put(line)
        pending.put(None)

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()

    def until(marker: str, timeout: float):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                line = pending.get(timeout=min(0.25, max(0.01, deadline - time.monotonic())))
            except queue.Empty:
                if process.poll() is not None:
                    raise RuntimeError(f"Server exited before {marker}: {process.returncode}")
                continue
            if line is None:
                raise RuntimeError(f"Server output ended before {marker}")
            lines.append(line)
            if marker in line:
                return
        raise TimeoutError(f"Timed out waiting for {marker}")

    try:
        until("Done (", 150)
        for console_command, response_marker in before_probes:
            if console_command:
                process.stdin.write(console_command + "\n")
                process.stdin.flush()
            until(response_marker, 30)
        process.stdin.write("gamerule spawnChunkRadius 0\n")
        process.stdin.write("function bh_acceptance_world:probe\n")
        process.stdin.write("function bh_acceptance_global:probe\n")
        process.stdin.write("function bh_acceptance_order:probe\n")
        process.stdin.write("datapack list enabled\n")
        process.stdin.write(f"say BH_CASE_END_{case}\n")
        process.stdin.flush()
        until(f"BH_CASE_END_{case}", 30)
        process.stdin.write("stop\n")
        process.stdin.flush()
        process.wait(timeout=45)
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
        reader.join(timeout=5)
        while not pending.empty():
            line = pending.get_nowait()
            if line is not None:
                lines.append(line)
        log_path = logs / (case + ".log")
        log_path.write_text("".join(lines), encoding="utf-8")
        if process.stdin:
            process.stdin.close()
        if process.stdout:
            process.stdout.close()

    output = "".join(lines)
    observed = {"world": WORLD_MARKER in output, "build": GLOBAL_MARKER in output,
                "order": [marker for marker in ORDER_MARKERS if marker in output]}
    require(process.returncode == 0, f"{case}: server exit {process.returncode}")
    require(observed["world"] == expect_world, f"{case}: unexpected per-world pack state")
    require(observed["build"] == expect_global, f"{case}: unexpected build-wide pack state")
    if not expect_world:
        require("Unknown function bh_acceptance_world:probe" in output,
                f"{case}: missing negative per-world command evidence")
    if not expect_global:
        require("Unknown function bh_acceptance_global:probe" in output,
                f"{case}: missing negative build-wide command evidence")
    if expect_order is not None:
        require(observed["order"] == [expect_order], f"{case}: wrong override precedence")
    return {"id": case, "status": "PASS", "build": build.name, "world": world,
            "elapsedSeconds": round(time.monotonic() - started, 2), "observed": observed,
            "log": str(log_path), "logSha256": digest(log_path), "exitCode": process.returncode,
            "evidence": [line.strip() for line in lines if any(token in line for token in
                         ["BH_DATAPACK_", "BH_ORDER_", "Unknown function bh_acceptance_", "data pack(s) enabled", "BH_CASE_END_"])]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepared-server", required=True, type=Path)
    parser.add_argument("--paxi-jar", required=True, type=Path)
    parser.add_argument("--yungsapi-jar", required=True, type=Path)
    parser.add_argument("--work-root", required=True, type=Path,
                        help="New disposable directory; existing directories are rejected")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--java", default=shutil.which("java"))
    parser.add_argument("--accept-minecraft-eula", action="store_true",
                        help="Accept https://www.minecraft.net/en-us/eula for these disposable local fixtures")
    args = parser.parse_args()
    require(args.accept_minecraft_eula, "Read the Minecraft EULA and pass --accept-minecraft-eula for local QA")
    require(args.java, "Java 21 is required")
    root = args.work_root.resolve()
    require(not root.exists(), "Refusing to reuse an existing work directory")
    root.mkdir(parents=True)
    logs = root / "logs"
    logs.mkdir()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from launcher import datapacks
    from launcher.build_care import BuildCare
    from launcher.store import Store

    report = {"status": "RUNNING", "scope": "Production DatapackService + BuildCare, real NeoForge dedicated server + pinned Paxi, disposable worlds, loopback only",
              "limitations": "Does not exercise launcher HTTP/browser UI or native Windows launcher. Mod transport reuses SHA512-verified official local cache; production digest and metadata checks run unchanged. Antivirus result is reported, not mocked.",
              "minecraft": "1.21.1", "neoforge": NEOFORGE, "paxi": "5.1.3", "yungsapi": "5.1.9",
              "toolSha256": digest(Path(__file__)), "workRoot": str(root), "cases": [], "operations": [],
              "productionSourceHashes": {name: digest(Path(__file__).resolve().parents[1] / "launcher" / name)
                                         for name in ("datapacks.py", "build_care.py", "store.py", "paxi_catalog.json")}}

    def save():
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def run(build, world, case, **expected):
        result = run_world(args.java, build, world, case, logs, **expected)
        report["cases"].append(result)
        save()
        print(f"{case}: PASS ({result['elapsedSeconds']}s) {result['observed']}", flush=True)

    try:
        store = Store(root / "launcher-data")
        pid_a = store.create("Acceptance build A", "1.21.1", "neoforge")
        pid_b = store.create("Acceptance build B", "1.21.1", "neoforge")
        a, b = store.folder(pid_a), store.folder(pid_b)
        care = BuildCare(store)
        service = datapacks.DatapackService(store, care)
        mods = {"paxi": args.paxi_jar, "yungsapi": args.yungsapi_jar}
        report["builds"] = {"a": pid_a, "b": pid_b}
        prepare_build(a, args.prepared_server, {})
        prepare_build(b, args.prepared_server, mods)
        inputs = root / "inputs"
        inputs.mkdir()

        def preview_pack(name, functions, *, scope="build", world=""):
            source = inputs / name
            pack(source, functions)
            with source.open("rb") as handle:
                preview = service.preview(pid_a, scope, world, name, handle, source.stat().st_size)
            require(not preview["blocked"], "Preview blocked: " + "; ".join(preview["errors"]))
            report["operations"].append({"action": "preview", "scope": scope, "world": world,
                                         "name": name, "sha256": preview["sha256"],
                                         "paxiConsentRequired": preview["paxiConsentRequired"], "scan": preview["scan"]})
            return preview

        def install_preview(preview, *, backup=False, consent=False):
            mod_by_name = {PINNED_MODS[key][0]: value for key, value in mods.items()}

            def verified_cache(release, destination, transfer=None, status=lambda _message: None):
                source = mod_by_name.get(release.filename)
                require(source is not None, "Unexpected dependency request")
                require(digest(source, "sha512") == release.sha512, "Unexpected cached dependency digest")
                shutil.copyfile(source, destination)
                report["operations"].append({"action": "verified-mod-cache", "name": release.filename,
                                             "sha512": release.sha512, "url": release.url})

            with patch("launcher.datapacks.modrinth._download", side_effect=verified_cache):
                result = service.install(preview["token"], backup=backup, consent_paxi=consent)
            report["operations"].append({"action": "install", "name": preview["name"], "result": result})
            return result

        def world_hashes():
            folder = a / "saves/world-one"
            return {str(p.relative_to(folder)): digest(p) for p in folder.rglob("*")
                    if p.is_file() and p.name != "session.lock"}

        run(a, "world-one", "01-existing-one-baseline", expect_world=False, expect_global=False)
        run(a, "world-two", "02-existing-two-baseline", expect_world=False, expect_global=False)
        original_world = world_hashes()
        world_zip = a / "saves/world-one/datapacks/bh-world-only.zip"
        world_preview = preview_pack("bh-world-only.zip", {"bh_acceptance_world:probe": WORLD_MARKER,
                                     "bh_acceptance_order:probe": "BH_ORDER_WORLD"}, scope="world", world="world-one")
        world_result = install_preview(world_preview, backup=True)
        require(len(world_result["snapshots"]) == 1, "World installation did not create its requested backup")
        require(not list((a / "mods").glob("*.jar")), "World-only install added a mod")
        report["worldZipSha256"] = digest(world_zip)
        run(a, "world-one", "03-world-installed-target", expect_world=True, expect_global=False,
            expect_order="BH_ORDER_WORLD")
        run(a, "world-two", "04-world-installed-neighbor", expect_world=False, expect_global=False)
        global_zip = a / "config/paxi/datapacks/bh-build-wide.zip"
        global_preview = preview_pack("bh-build-wide.zip", {"bh_acceptance_global:probe": GLOBAL_MARKER,
                                      "bh_acceptance_order:probe": "BH_ORDER_GLOBAL_UNORDERED"})
        require(global_preview["paxiConsentRequired"], "Fresh global install did not request Paxi consent")
        try:
            service.install(global_preview["token"], backup=False, consent_paxi=False)
        except ValueError as error:
            require("согласие" in str(error), "Unexpected no-consent failure")
        else:
            raise AssertionError("Paxi was installed without consent")
        require(not list((a / "mods").glob("*.jar")), "No-consent attempt wrote a mod")
        report["paxiConsentEnforced"] = True
        global_result = install_preview(global_preview, backup=True, consent=True)
        require(len(global_result["snapshots"]) == 3, "Global installation did not back up the build and both worlds")
        run(a, "world-one", "05-global-existing-one", expect_world=True, expect_global=True)
        run(a, "world-two", "06-global-existing-two", expect_world=False, expect_global=True,
            expect_order="BH_ORDER_GLOBAL_UNORDERED")
        run(a, "world-new", "07-global-new-world", expect_world=False, expect_global=True,
            expect_order="BH_ORDER_GLOBAL_UNORDERED")
        run(b, "world-one", "08-second-build-isolated", expect_world=False, expect_global=False)
        for name, marker in [("ordered-a.zip", "BH_ORDER_A"), ("ordered-b.zip", "BH_ORDER_B")]:
            install_preview(preview_pack(name, {"bh_acceptance_order:probe": marker}))
        order_file = a / "config/paxi/datapack_load_order.json"
        author_order = b'{\n  "loadOrder": ["ordered-a.zip", "ordered-b.zip"]\n}\n'
        order_file.write_bytes(author_order)
        install_preview(preview_pack("unrelated-after-author.zip", {"bh_acceptance_extra:probe": "BH_EXTRA"}))
        require(order_file.read_bytes() == author_order, "Launcher changed imported author load-order bytes")
        run(a, "world-one", "09-author-order-overrides", expect_world=True, expect_global=True,
            expect_order="BH_ORDER_B")
        require(order_file.read_bytes() == author_order, "Paxi changed author load-order bytes")
        disabled = service.change(pid_a, "build", "", "ordered-b.zip", "disable",
                                  expected_sha256=digest(a / "config/paxi/datapacks/ordered-b.zip"),
                                  backup=True, acknowledge_risk=True)
        report["operations"].append({"action": "disable", "name": "ordered-b.zip", "result": disabled})
        require(order_file.read_bytes() == author_order, "Disable rewrote author order")
        run(a, "world-one", "10-disabled-ordered-pack", expect_world=True, expect_global=True,
            expect_order="BH_ORDER_A")
        care.restore(pid_a, world_result["snapshots"][0])
        require(world_hashes() == original_world, "Restored world files do not exactly match the original backup")
        report["worldBackupRestored"] = {"filesCompared": len(original_world), "identicalBeforeReload": True,
                                         "snapshot": world_result["snapshots"][0]}
        run(a, "world-one", "11-restored-world-loads", expect_world=False, expect_global=True,
            expect_order="BH_ORDER_A")
        require(not list((b / "config/paxi/datapacks").glob("*.zip")), "Global data leaked into second build")
        require(not list((a / "saves/world-two/datapacks").glob("*.zip")), "Global pack copied into second save")
        require(not list((a / "saves/world-new/datapacks").glob("*.zip")), "Global pack copied into new save")
        report.update(status="PASS", authorOrderSha256=hashlib.sha256(author_order).hexdigest(),
                      authorOrderPreserved=True, globalPacksCopiedIntoWorlds=False,
                      globalZipSha256=digest(global_zip))
        service.close()
    except BaseException as exc:
        report.update(status="FAIL", error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        save()


if __name__ == "__main__":
    main()
