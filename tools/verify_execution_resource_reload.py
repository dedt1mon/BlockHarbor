"""Verify genuine Minecraft resource reload outcomes without opening a world.

Authenticated Minecraft 1.21.1 / NeoForge 21.1.267 classes run in the actual
ModLauncher and Sponge Mixin pipeline. WorldLoader builds real registries and
ReloadableServerResources compiles an owned function selected by Paxi. A real
NeoForge reload listener supplies controlled failure and cancellation cases.
The production observer must record those load outcomes while keeping applied
resources unavailable: this fixture never creates a server or applies a world.
It also captures ordered actual manager-provider identities, authenticates the
retained ZIP subset, and keeps root shadows, directories and unknown wrappers
outside that legacy subset. A separate bounded effective catalog records real
manager stacks and lookup winners, with independently verified content blobs.
Its third JVM has neither Paxi nor its agent: genuine WORLD folder discovery
opens ZIP/directory packs, overlays and filters, changes original sources only
after immutable copies were opened, and observes a fresh source generation.
It also constructs real UnionPath/PathPackResources over the pinned NeoForge
archive, checks its nonempty data and a copied ZIP winner, and refuses the same
archive outside the source inventory. These extra captures are controlled;
they do not claim stock mod discovery or another successful resource load.
Unknown providers remain partial and never authorize guessed fallback winners.

Manual empty FML lists, event-bus start, descriptor construction and GAME layer
setup are explicit fixture boundaries. The same-name Paxi game-root collision
also proves why a selected pack id cannot establish retained content origin.
The SERVER consumer additionally uses the real FML tracker/spec/watcher and
constructor-free IntegratedServer objects as controlled identities. Its manual
world binding is an explicit fixture boundary, never a live-world acceptance.
No upstream game/provider binaries are included in distributable outputs.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import build_execution_datapack_agent as datapack_builder
from tools import build_execution_world_agent as world_builder
from tools import smoke_execution_mods as native
from tools import verify_execution_datapack_consumer as consumer
from tools import verify_execution_datapack_discovery as discovery
from tools.smoke_execution_revision import _digest, _json, _run

FIXTURES = ROOT / "java/execution_resource_reload"
MAIN = "blockharbor.reload.probe.ResourceReloadProbe"
MEMBER = "data/blockharbor_m1n/function/probe.mcfunction"
MOD_KEY = "c:tags/block/barrels.json"
MOD_MEMBER = "data/" + MOD_KEY.replace(":", "/", 1)
MOD_ORIGINAL = b'{\n  "values": [\n    "#c:barrels/wooden",\n    {\n      "id": "#forge:barrels",\n      "required": false\n    }\n  ]\n}'
MOD_OVERLAY = b'{"replace":true,"values":["minecraft:barrel"]}\n'
MOD_ARCHIVE = {"size": 3565541, "sha256": "db3e0033ba1375f15f322b7a386a41f414441567e593d03e917080a427410121"}
MOD_INVENTORY_SHA256 = "c927fd35122d704cc94ea3030cfc86234547afc33bf6f9ba78df08f0759575b6"
AT_NAMES = ("accesstransformers-10.0.1.jar", "at-modlauncher-10.0.1.jar", "antlr4-runtime-4.13.1.jar")
AT_RULES = {"size": 70086, "sha256": "e5f6e279a19e7333507d90ab23a3ee6ba479dcbac5512b6122e0a082f38fabee"}
AT_FILES = {
    "accesstransformers-10.0.1.jar": (67234, "89fb0dc3d68f8a5961f309ee110dad7d2c1094ba204595602b71e02e104838a1"),
    "at-modlauncher-10.0.1.jar": (2347, "2a4b447c6944a2b89e383c1eed9a26bb5cc60330a5bb26ef0a912a38d52df935"),
    "antlr4-runtime-4.13.1.jar": (326305, "54665d2838cc66458343468efc539e454fc95b46a8a04b13c6ac43fc9be63505"),
    "slf4j-api-2.0.9.jar": (64579, "0818930dc8d7debb403204611691da58e49d42c50b6ffcfdce02dadb7c3c2b6c"),
}
CLASS_PINS = {
    "net/minecraft/server/MinecraftServer.class": "3f1b7a260a249ae836d9d71bf0a0fe7575b62aff48f2b8fac10dd06aaa9efd2f",
    "net/minecraft/server/WorldLoader.class": "706dfbf7217a4879c8839e5d52e15dd0069f46db31c0a9c833b5feed2355a88e",
    "net/minecraft/server/ReloadableServerResources.class": "fbc292723903dd29167a506538f15e6b908de6ed87cb13045a273b281193c5a5",
    "net/minecraft/server/ServerFunctionLibrary.class": "53c2f8da4bbcfca44f6a0e2ed1d03620e5497a2bdbb08aa86079627ceb9bdae3",
    "net/minecraft/commands/functions/PlainTextFunction.class": "09b845f4a2f6d2815e18bc110d9d7c7248b32da12d2e718f03a7673620748e6b",
    "net/minecraft/server/packs/resources/SimpleReloadInstance.class": "4c1a8ee5350f08ed0c26372d4a60d6eaa4f63863266f812eb246c6ea9654fa63",
    "net/neoforged/neoforge/event/AddReloadListenerEvent.class": "5de45b3bd057bd7de4fbf3c8fd201c994b4405d9bb792101d086c1d0df71f52b",
    "net/neoforged/neoforge/event/AddReloadListenerEvent$WrappedStateAwareListener.class": "baec79ce410084b2819ad4ef56bb8dcf3bcc3e02f43be887239ec7ad4fbeb6aa",
    "net/neoforged/neoforge/event/EventHooks.class": "d6d00eef3a34258f0ffded79baaa1bd17bad7c1bdbce4f5b072d77d76f29fb7a",
    "net/minecraft/server/packs/resources/MultiPackResourceManager.class": "931fd2c73cce450ad2556c5950cfb1847622d75077d6e63d4382b9de13dab833",
    "net/minecraft/server/packs/PackResources.class": "dbfc16c179ff58727600f195b0bc5465a8da06c32c632435889a07a7bb9a81f5",
    "net/minecraft/server/packs/FilePackResources.class": "2b72b2e1bdf5b6192f642ff69c3fd9488a42f8bb74203e2f04ec971e260e1953",
    "net/minecraft/server/packs/FilePackResources$SharedZipFileAccess.class": "d0fd339f0715eceef2b8dfe9a80b0c5377f2cb4eaf6a3719a9b9951e45e21766",
    "net/minecraft/server/packs/FilePackResources$FileResourcesSupplier.class": "4166739f69946a258488a7462bf0b33a9e1a1b11406a9910a775ac8d49123d2c",
    "net/minecraft/server/packs/CompositePackResources.class": "5c6f0676c18c9bdeea92045f26d19c94108ab0672cc84d27e14c75242700aa2e",
    "net/minecraft/server/packs/PathPackResources.class": "1d0b738208e41941575b3c811fe0e61cca3dfeec5853cc2c178fa3fe55506e71",
    "net/minecraft/server/packs/PathPackResources$PathResourcesSupplier.class": "8f033c048740287106457808bfa36fc564d93c5009f0a24dcb6273f246137e75",
    "net/minecraft/server/packs/repository/FolderRepositorySource.class": "fce2659c9020c92dd33a3a1f5d07e407448d4b3bfedbbeb72b01b49219cbfc7d",
    "net/minecraft/world/level/validation/DirectoryValidator.class": "785aacaa8627e47192d7c12cd9fd7ed198838cf0da24cee423f3fd99a55df031",
    "net/minecraft/server/packs/metadata/pack/PackMetadataSection.class": "b240fe3c4a10f7a1b05cc2c4f21cbffcefe1dbbf3d96a4006a14e8f9e680180f",
    "net/minecraft/server/packs/OverlayMetadataSection.class": "20cf6173fb1c423eb2e095aa177c5f5485af351ac26d7a76d23c04ecb0a84baf",
    "net/minecraft/server/packs/resources/ResourceFilterSection.class": "3151fa613687df9f45e6f998035ceaf34b0cb5e1c138a778c11cdabd65440ad0",
    "net/neoforged/fml/config/ModConfig.class": "f808464e312f83e2548c728c21b8911a188e8c9f1457f4aed8177d84ae4a15eb",
    "net/neoforged/fml/config/LoadedConfig.class": "3826338c5a0c5b001e78da258600610e1f0f05761a96b4054509d1409b4c8451",
    "net/neoforged/fml/config/IConfigSpec$ILoadedConfig.class": "382eb119d89be3605a7541a7937740065ce1462bdf68bb388875a1cb0d2cc586",
    "net/neoforged/neoforge/common/NeoForgeConfig.class": "dc6eb1c536846294d6ee8e986a85491f93d4d241b6166ff014f54c6ba259e23c",
    "net/neoforged/neoforge/common/NeoForgeConfig$Server.class": "d4a6f48c52818489b237e05fd72f7a1fd21de0e2575e5c812c2520068b21eb3b",
    "net/neoforged/neoforge/common/ModConfigSpec.class": "7edd46a6754ef61d80804bb4a239883dd5c53bc0173cf3ba545f0e42770e0d36",
    "net/neoforged/neoforge/server/ServerLifecycleHooks.class": "8e5b9a6cd4af5b98bff2106b03dd2386090718026ca7f5bc959167246a634549",
}
CHECKS = (
    "authenticated-official-client-processing", "genuine-reload-and-discovery-class-pins", "both-owned-agent-rebuilds-match",
    "real-modlauncher-and-sponge-mixin-bootstrap", "genuine-paxi-server-data-and-repository-mixins",
    "genuine-worldloader-registry-and-resource-pipeline", "outer-completion-required-after-listener-registration",
    "genuine-server-reload-wrapper-and-delegate-defined",
    "semantic-compiled-function-from-retained-winner", "two-independent-opposite-retained-orders",
    "same-pack-id-root-shadow-has-distinct-compiled-content", "actual-listener-failure-reaches-outer-future",
    "exact-returned-resource-future-cancelled-before-completion", "cancelled-outcome-preserved-after-inner-work-drains",
    "real-production-load-outcome-observation", "direct-and-caller-name-load-spoofs-ignored",
    "pipeline-never-reports-world-or-server-application",
    "owned-workspace-and-explicit-runtime-placement",
    "production-successful-load-captures-actual-retained-provider-identities",
    "same-pack-id-root-shadow-loses-retained-origin",
    "genuine-same-zip-overlay-composite-preserves-retained-origin",
    "directory-wrapper-and-mixed-composite-origins-remain-unverified",
    "actual-duplicate-retained-provider-occurrences-preserved",
    "closed-zip-handle-cannot-confirm-retained-origin",
    "failed-cancelled-and-spoofed-loads-do-not-replace-provenance",
    "guarded-origin-api-is-read-only-and-bound-to-exact-code-and-config",
    "genuine-server-spec-acceptance-independent-from-common",
    "genuine-server-base-world-override-and-default-correction",
    "genuine-server-config-watcher-generation-and-original-events",
    "genuine-server-acceptance-failure-preserves-original-exception",
    "server-config-wrong-world-close-and-unaccepted-mutation-rejected",
    "server-config-accepted-values-do-not-claim-world-restart-effects",
    "server-fixture-controlled-identity-and-manual-world-binding-explicit",
    "genuine-official-access-transformer-plugin-and-full-rules-before-game-definition",
    "real-world-folder-source-discovers-zip-and-directory-packs",
    "world-resource-copies-opened-before-original-source-edit",
    "fresh-world-source-generation-does-not-reuse-prior-copy",
    "genuine-overlay-metadata-selects-directory-layer",
    "genuine-filter-metadata-changes-resource-availability",
    "actual-resource-manager-stacks-and-lookup-winners",
    "every-effective-catalog-and-source-blob-hash-verified",
    "unknown-provider-remains-partial-without-guessed-winner",
    "general-resources-without-paxi-module-agent-or-binding",
    "world-pack-copy-excludes-save-level-and-region-content",
    "raw-resource-metadata-bytes-present-in-effective-catalog",
    "genuine-server-shared-mod-lock-nonblocking-defer",
    "server-config-busy-does-not-refresh-world-heartbeat",
    "server-config-unchanged-generation-resumes-after-lock-release",
    "server-config-close-and-mutation-under-contention-remain-terminal",
    "server-fixture-null-only-bounded-snapshot-wait",
    "server-fixture-deferred-snapshot-wait-resumes-same-generation",
    "server-fixture-manual-acceptance-holds-genuine-lock-through-first-snapshot",
    "server-fixture-drains-genuine-watcher-before-manual-negative-phases",
    "genuine-retained-mod-unionpath-and-nonempty-source-bytes",
    "copied-zip-overlays-actual-mod-resource-stack-and-winner",
    "identical-foreign-mod-archive-keeps-original-read-without-provenance",
    "controlled-mod-capture-preserves-real-load-and-world-observations",
)


def _sources():
    return [Path(__file__), Path(consumer.__file__), Path(discovery.__file__), Path(native.__file__),
            Path(datapack_builder.__file__), Path(world_builder.__file__), ROOT / "tools/smoke_execution_revision.py",
            *sorted((discovery.FIXTURES / "service").rglob("*.java")), *sorted(FIXTURES.rglob("*.java"))]


def _official_at(upstream):
    with zipfile.ZipFile(upstream["paths"][consumer.UNIVERSAL]) as archive:
        rules = archive.read("META-INF/accesstransformer.cfg")
    if {"size": len(rules), "sha256": hashlib.sha256(rules).hexdigest()} != AT_RULES:
        raise ValueError("Official NeoForge access transformer rules changed")
    files = []
    for name, (size, sha256) in AT_FILES.items():
        matches = [(key, path) for key, path in upstream["paths"].items() if Path(key).name == name]
        if len(matches) != 1 or matches[0][1].stat().st_size != size or _digest(matches[0][1]) != sha256:
            raise ValueError("Official access transformer runtime changed: " + name)
        files.append({"path": matches[0][0], "size": size, "sha256": sha256})
    return {"rules": {"origin": consumer.UNIVERSAL, "member": "META-INF/accesstransformer.cfg", **AT_RULES},
            "runtimeFiles": files, "allOfficialRulesLoaded": True, "loadedBeforeGameClasses": True,
            "launchPlugin": "net.neoforged.accesstransformer.ml.AccessTransformerService"}


def _class_pins(upstream):
    evidence = []
    fml = [name for name in upstream["paths"] if Path(name).name == "loader-4.0.45.jar"]
    if len(fml) != 1:
        raise ValueError("Missing exact FML SERVER consumer origin")
    for name, digest in CLASS_PINS.items():
        for origin in (consumer.PATCHED, consumer.EXTRA, consumer.SRG, consumer.UNIVERSAL, fml[0]):
            with zipfile.ZipFile(upstream["paths"][origin]) as archive:
                entries = [item for item in archive.infolist() if item.filename == name]
                if not entries:
                    continue
                if len(entries) != 1 or not 0 < entries[0].file_size < 512 * 1024:
                    raise ValueError("Ambiguous genuine reload class")
                raw = archive.read(entries[0])
                if hashlib.sha256(raw).hexdigest() != digest:
                    raise ValueError("Original reload class differs from reviewed pin: " + name)
                evidence.append({"class": name, "origin": origin, "size": len(raw), "sha256": digest})
                break
        else:
            raise ValueError("Missing genuine reload class: " + name)
    return evidence


def _compile(java, work, upstream):
    named = discovery._paths(upstream)
    modulepath = os.pathsep.join(str(consumer._copy(named[name], work / "compiler-inputs" / name)) for name in discovery.BOOT_NAMES)
    jars = {}
    for part, sources in (("service", FIXTURES / "service"), ("probe", FIXTURES / "probe")):
        classes = work / (part + "-classes")
        classes.mkdir()
        command = [java, "-m", "jdk.compiler/com.sun.tools.javac.Main", "--release", "21", "-proc:none", "-g:none",
                   "-encoding", "UTF-8", "-Xlint:all,-requires-automatic", "-Werror", "--module-path", modulepath]
        if part == "probe":
            classpath = os.pathsep.join(str(consumer._copy(source, work / "compiler-inputs" / name))
                                       for name, source in [*((name, named[name]) for name in discovery.GAME_NAMES),
                                                            (Path(consumer.UNIVERSAL).name, upstream["paths"][consumer.UNIVERSAL])])
            command += ["--add-modules", "ALL-MODULE-PATH", "-classpath", classpath]
        _run([*command, "-d", classes, *sorted(sources.rglob("*.java"))], timeout=60)
        jars[part] = discovery._jar(classes, work / (part + ".jar"))
    return jars


def _commands(slot, name):
    count = 4 if name.startswith("overlay-") else 3 if name == "shadow" else 1 if name == "alpha" else 2
    return ("say BLOCKHARBOR-M1N-" + str(slot) + "-" + name.upper() + "\n") * count


def _pack(path, commands, overlay_commands=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as archive:
        members = [("pack.mcmeta", b'{"pack":{"pack_format":48,"description":"Owned reload marker"}}\n'),
                   (MEMBER, commands.encode("ascii"))]
        if overlay_commands is not None:
            members.append(("o/" + MEMBER, overlay_commands.encode("ascii")))
        for name, content in members:
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, content)


def _prepare(work, upstream, agents, fixtures, instance, slot):
    prepared = discovery._prepare(work, upstream, agents["datapack"], fixtures, instance, slot)
    for index, name in enumerate(AT_NAMES, 9000):
        sources = [path for key, path in upstream["paths"].items() if Path(key).name == name]
        if len(sources) != 1:
            raise ValueError("Missing official access transformer dependency: " + name)
        prepared["mapped"][name] = consumer._copy(sources[0], prepared["inputs"] / f"j/{index:04d}" / name)
    with zipfile.ZipFile(upstream["paths"][consumer.UNIVERSAL]) as archive:
        rules = archive.read("META-INF/accesstransformer.cfg")
    prepared["officialAT"] = prepared["root"] / "official-neoforge-at.cfg"
    prepared["officialAT"].write_bytes(rules)
    # AT lives in the launch-plugin layer and therefore needs SLF4J in that
    # parent. The GAME layer reuses that actual module instead of duplicating it.
    game_lines = prepared["game"].read_text("utf-8").splitlines()
    game_lines = [line for line in game_lines if line != "-|" + str(prepared["mapped"]["slf4j-api-2.0.9.jar"])]
    prepared["game"].write_bytes(("\n".join(game_lines) + "\n").encode("utf-8"))
    encode = lambda value: base64.b64encode(str(value).encode("utf-8")).decode("ascii")
    lines = prepared["config"].read_bytes().decode("ascii").splitlines()
    snapshot = hashlib.sha256((str(slot) + "-m1n-owned").encode("ascii")).hexdigest()
    lines[4] = "snapshot=" + snapshot
    for index, (path, name) in enumerate(zip(prepared["packs"], discovery.PACK_NAMES)):
        commands = _commands(slot, name[:-4])
        overlay = _commands(slot, "overlay-" + name[:-4])
        _pack(path, commands, overlay)
        (prepared["root"] / ("expected-" + name[:-4] + ".txt")).write_bytes(commands.encode("ascii"))
        (prepared["root"] / ("expected-overlay-" + name[:-4] + ".txt")).write_bytes(overlay.encode("ascii"))
        lines[11 + index] = "pack=" + encode("config/paxi/datapacks/" + name) + "|" + str(path.stat().st_size) + "|" + _digest(path)
    prepared["config"].write_bytes(("\n".join(lines) + "\n").encode("ascii"))
    (prepared["root"] / "expected-shadow.txt").write_bytes(_commands(slot, "shadow").encode("ascii"))
    prepared["worldAgent"] = consumer._copy(agents["world"], prepared["inputs"] / "a/world-observer.jar")
    prepared["worldConfig"] = prepared["inputs"] / "a/world-observer.conf"
    prepared["worldReport"] = prepared["root"] / "world-observation.json"
    binding = {"runId": lines[1].removeprefix("run="), "profileId": lines[2].removeprefix("profile="),
               "slot": slot, "snapshotId": snapshot, "nonce": hashlib.sha256((str(slot) + "-m1n-nonce").encode("ascii")).hexdigest()}
    rows = ["BlockHarborExecutionWorld/5", lines[1], lines[2], lines[3], lines[4], "nonce=" + binding["nonce"]]
    for prefix, name in (("producer", consumer.UNIVERSAL), ("client", consumer.PATCHED),
                         ("clientSrg", consumer.SRG), ("clientExtra", consumer.EXTRA)):
        path = prepared["mapped"][name]
        rows += [prefix + "=" + encode(path), prefix + "SHA=" + _digest(path)]
    rows.append("report=" + encode(prepared["worldReport"]))
    rows += ["datapackAgentSHA=" + _digest(prepared["agent"]), "datapackConfigSHA=" + _digest(prepared["config"])]
    fml = prepared["mapped"]["loader-4.0.45.jar"]
    rows += ["fml=" + encode(fml), "fmlSHA=" + _digest(fml)]
    from launcher import execution_world_route
    source_rows = [{"path": path.relative_to(prepared["inputs"]).as_posix(), "size": path.stat().st_size, "sha256": _digest(path)}
                   for path in prepared["inputs"].rglob("*.jar")]
    source_data = execution_world_route._source_authority(source_rows)
    source_path = prepared["inputs"] / execution_world_route.SOURCES
    source_path.write_bytes(source_data)
    rows += ["resourceSources=" + encode(source_path), "resourceSourcesSHA=" + _digest(source_path)]
    prepared["worldConfig"].write_bytes(("\n".join(rows) + "\n").encode("ascii"))
    prepared["binding"] = binding
    return prepared


def _command(java, work, prepared, fixtures):
    command = discovery._command(java, work, prepared, fixtures)
    classpath = command.index("-cp") + 1
    command[classpath] += os.pathsep + os.pathsep.join(native._native_under(work, prepared["mapped"][name])
                                                     for name in (*AT_NAMES, "slf4j-api-2.0.9.jar"))
    command.insert(2, "-Dproof.official.at=" + native._native_under(work, prepared["officialAT"]))
    index = command.index("-Dtest.harness.callable=" + discovery.MAIN)
    command[index] = "-Dtest.harness.callable=" + MAIN
    option = "config64/1:" + base64.b64encode(str(prepared["worldConfig"]).encode("utf-8")).decode("ascii")
    command.insert(2, "-javaagent:" + native._native_under(work, prepared["worldAgent"]) + "=" + option)
    if prepared.get("generalResources"):
        command = [item for item in command if not item.startswith("-javaagent:" + native._native_under(work, prepared["agent"]) + "=")]
        index = command.index("--mixin.config")
        command[index:] = []
        command.insert(2, "-Dproof.general.resources=true")
        command.insert(2, "-Dproof.mod.archive=" + native._native_under(work, prepared["mapped"][consumer.UNIVERSAL]))
    return command


def _world_commands(name):
    return "say BLOCKHARBOR-M1Q-WORLD-" + name.upper() + "\n"


def _prepare_general(work, upstream, agents, fixtures, instance):
    prepared = _prepare(work, upstream, agents, fixtures, instance, 2)
    prepared["generalResources"] = True
    lines = prepared["worldConfig"].read_text("ascii").splitlines()
    lines[15:17] = ["datapackAgentSHA=none", "datapackConfigSHA=none"]
    prepared["worldConfig"].write_bytes(("\n".join(lines) + "\n").encode("ascii"))
    game = prepared["game"].read_text("utf-8").splitlines()
    prepared["game"].write_bytes(("\n".join(line for line in game if not line.startswith(("paxi|", "yungsapi|"))) + "\n").encode("utf-8"))
    datapacks = instance / "saves/fixture/datapacks"
    directory = datapacks / "directory"
    for name in ("zip", "directory", "fresh"):
        (prepared["root"] / ("expected-world-" + name + ".txt")).write_bytes(_world_commands(name).encode("ascii"))
    metadata = {"pack": {"pack_format": 48, "description": "Owned world directory"},
                "overlays": {"entries": [{"formats": 48, "directory": "overlay"}]},
                "filter": {"block": [{"namespace": "blockharbor_m1q", "path": "function/blocked\\.mcfunction"}]}}
    members = {"pack.mcmeta": (json.dumps(metadata, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii"),
               MEMBER: _world_commands("directory-base").encode("ascii"),
               "overlay/" + MEMBER: _world_commands("directory").encode("ascii"),
               "data/blockharbor_m1q/function/directory_only.mcfunction": _world_commands("directory-only").encode("ascii"),
               "data/blockharbor_m1q/function/with_meta.mcfunction": _world_commands("with-meta").encode("ascii"),
               "data/blockharbor_m1q/function/with_meta.mcfunction.mcmeta": b'{"owned":{"marker":"metadata-source"}}\n'}
    for name, raw in members.items():
        target = directory / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
    for target, command in ((datapacks / "archive.zip", "zip"), (prepared["root"] / "world-pack-replacement.zip", "zip-after")):
        _pack(target, _world_commands(command))
        with zipfile.ZipFile(target, "a", compression=zipfile.ZIP_STORED) as archive:
            for name in ("blocked", "zip_only"):
                info = zipfile.ZipInfo("data/blockharbor_m1q/function/" + name + ".mcfunction", (1980, 1, 1, 0, 0, 0))
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                archive.writestr(info, _world_commands(name).encode("ascii"))
    for name in ("level.dat", "region/r.0.0.mca"):
        target = datapacks.parent / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"OWNED-SAVE-SENTINEL-MUST-NOT-BE-COPIED\n")
    (prepared["root"] / "expected-mod-original.json").write_bytes(MOD_ORIGINAL)
    (prepared["root"] / "expected-mod-overlay.json").write_bytes(MOD_OVERLAY)
    (prepared["root"] / "mod-overlay.zip").write_bytes(_mod_overlay_bytes())
    return prepared


def _mod_overlay_bytes():
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, raw in (("pack.mcmeta", b'{"pack":{"pack_format":48,"description":"Owned mod overlay"}}\n'),
                          (MOD_MEMBER, MOD_OVERLAY)):
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, raw)
    return output.getvalue()


def _effective_snapshots(value, general=False):
    modes = ("vanilla", "world", "reverse", "fresh") if general else ("baseline", "shadow", "overlay", "mixed", "closed")
    if not isinstance(value, dict) or set(value) != set(modes):
        raise AssertionError("Missing exact effective resource snapshots")
    for mode in modes:
        row = value[mode]
        unknown = int(mode == "mixed")
        providers = 2 if mode == "vanilla" else 8 if unknown else 4
        if (not isinstance(row, dict) or set(row) != {"status", "digest", "resourceCount", "stackCount", "providerCount", "unknownProviders"}
                or row["status"] != ("partial" if unknown else "observed")
                or not isinstance(row["digest"], str) or re.fullmatch("[0-9a-f]{64}", row["digest"]) is None
                or any(type(row[key]) is not int for key in ("resourceCount", "stackCount", "providerCount", "unknownProviders"))
                or row["providerCount"] != providers or row["unknownProviders"] != unknown
                or (unknown and (row["resourceCount"] != 0 or row["stackCount"] != 0))
                or (not unknown and not 1000 <= row["resourceCount"] <= row["stackCount"] <= 131072)
                or row["resourceCount"] > 32768):
            raise AssertionError("Invalid exact effective resource evidence: " + mode)
    distinct = modes if general else ("baseline", "shadow", "overlay", "mixed")
    if len({value[mode]["digest"] for mode in distinct}) != len(distinct):
        raise AssertionError("Effective resource identity did not change with actual input/order")
    if not general and value["closed"] != value["shadow"]:
        raise AssertionError("Closed original handle changed independently retained effective bytes")
    return value


def _catalog(prepared, receipt):
    directory = prepared["root"] / "resources"
    path = directory / "catalogs" / (receipt["digest"] + ".json")
    raw = path.read_bytes()
    def read_container(digest, size):
        with (directory / "containers" / (digest + ".bin")).open("rb") as stream:
            return stream.read(size + 1)
    return _catalog_data(raw, receipt, read_container)


def _catalog_data(raw, receipt, read_container):
    if len(raw) > 16 * 1024 * 1024 or hashlib.sha256(raw).hexdigest() != receipt["digest"]:
        raise AssertionError("Effective catalog hash/size mismatch")
    value = json.loads(raw)
    if (type(value) is not dict or set(value) != {"blobs", "containers", "format", "policy", "providers", "resources"}
            or value["format"] != "BlockHarborEffectiveResources/2"
            or value["policy"] != "minecraft-1.21.1-neoforge-21.1.267-server-data-v1"
            or raw != (json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")):
        raise AssertionError("Noncanonical effective catalog")
    providers, resources = value["providers"], value["resources"]
    if (type(providers) is not list or type(resources) is not list
            or len(providers) > 256 or len(resources) > 32768
            or len(providers) != receipt["providerCount"] or len(resources) != receipt["resourceCount"]):
        raise AssertionError("Effective counts do not match authenticated catalog")
    kinds = {"vanilla", "retained-archive", "retained-global", "copied-zip", "copied-directory", "empty", "unknown"}
    for provider in providers:
        if (type(provider) is not dict or set(provider) != {"kind", "digest"}
                or not isinstance(provider["kind"], str) or provider["kind"] not in kinds
                or (provider["kind"] == "unknown" and provider["digest"] is not None)
                or (provider["kind"] != "unknown" and (not isinstance(provider["digest"], str)
                    or re.fullmatch("[0-9a-f]{64}", provider["digest"]) is None))):
            raise AssertionError("Invalid effective provider provenance")
    unknown = sum(provider["kind"] == "unknown" for provider in providers)
    if unknown != receipt["unknownProviders"] or unknown and resources:
        raise AssertionError("Unknown providers cannot authorize effective fallback assertions")
    containers, physical_bytes = {}, 0
    if type(value["containers"]) is not list or len(value["containers"]) > 65536:
        raise AssertionError("Invalid effective carrier inventory")
    for carrier in value["containers"]:
        if (type(carrier) is not dict or set(carrier) != {"sha256", "size"}
                or not isinstance(carrier["sha256"], str) or re.fullmatch("[0-9a-f]{64}", carrier["sha256"]) is None
                or type(carrier["size"]) is not int or not 0 <= carrier["size"] <= 8 * 1024 * 1024
                or carrier["sha256"] in containers):
            raise AssertionError("Invalid effective carrier identity/size")
        physical_bytes += carrier["size"]
        if physical_bytes > 256 * 1024 * 1024:
            raise AssertionError("Effective carrier byte limit exceeded")
        data = read_container(carrier["sha256"], carrier["size"])
        if len(data) != carrier["size"] or hashlib.sha256(data).hexdigest() != carrier["sha256"]:
            raise AssertionError("Effective source carrier hash/size mismatch")
        containers[carrier["sha256"]] = data
    if list(containers) != sorted(containers):
        raise AssertionError("Effective carrier inventory is not sorted")
    blobs, locations, logical_bytes = {}, {}, 0
    if type(value["blobs"]) is not list or len(value["blobs"]) > 65536:
        raise AssertionError("Invalid effective blob inventory")
    for blob in value["blobs"]:
        if (type(blob) is not dict or set(blob) != {"containerSha256", "offset", "sha256", "size"}
                or not isinstance(blob["sha256"], str) or re.fullmatch("[0-9a-f]{64}", blob["sha256"]) is None
                or not isinstance(blob["containerSha256"], str) or blob["containerSha256"] not in containers
                or type(blob["offset"]) is not int or not 0 <= blob["offset"] <= 8 * 1024 * 1024
                or type(blob["size"]) is not int or not 0 <= blob["size"] <= 8 * 1024 * 1024
                or blob["sha256"] in blobs):
            raise AssertionError("Invalid effective blob location/size")
        carrier = containers[blob["containerSha256"]]
        if blob["offset"] + blob["size"] > len(carrier):
            raise AssertionError("Effective blob slice exceeds its carrier")
        logical_bytes += blob["size"]
        if logical_bytes > 256 * 1024 * 1024:
            raise AssertionError("Effective logical blob byte limit exceeded")
        data = carrier[blob["offset"]:blob["offset"] + blob["size"]]
        if len(data) != blob["size"] or hashlib.sha256(data).hexdigest() != blob["sha256"]:
            raise AssertionError("Effective source blob hash/size mismatch")
        blobs[blob["sha256"]] = data
        locations[blob["sha256"]] = blob
    if (list(blobs) != sorted(blobs)
            or {blob["containerSha256"] for blob in locations.values()} != containers.keys()):
        raise AssertionError("Effective packed inventory ordering/reference mismatch")
    ordered, stacks, references = {}, 0, set()
    for row in resources:
        if (type(row) is not dict or set(row) != {"key", "stack", "winner"} or not isinstance(row["key"], str)
                or re.fullmatch("[a-z0-9_.-]+:[a-z0-9_./-]+", row["key"]) is None
                or len(row["key"]) > 1024 or row["key"] in ordered
                or type(row["stack"]) is not list or not 1 <= len(row["stack"]) <= 256):
            raise AssertionError("Invalid effective resource key/stack")
        stack = row["stack"]
        indices = []
        for content in [*stack, row["winner"]]:
            if (type(content) is not dict or set(content) != {"provider", "sha256", "size"} or type(content["provider"]) is not int
                    or not 0 <= content["provider"] < len(providers) or type(content["size"]) is not int
                    or not 0 <= content["size"] <= 8 * 1024 * 1024 or not isinstance(content["sha256"], str)
                    or re.fullmatch("[0-9a-f]{64}", content["sha256"]) is None):
                raise AssertionError("Invalid effective source bytes")
            digest = content["sha256"]
            if digest not in blobs or len(blobs[digest]) != content["size"]:
                raise AssertionError("One effective blob has conflicting sizes")
            references.add(digest)
        indices = [content["provider"] for content in stack]
        if sorted(set(indices)) != indices or row["winner"] != stack[-1]:
            raise AssertionError("Actual stack order and actual lookup winner disagree")
        ordered[row["key"]] = row
        stacks += len(stack)
    if (list(ordered) != sorted(ordered) or stacks != receipt["stackCount"] or stacks > 131072
            or references != blobs.keys()
            or len(blobs) > 65536 or sum(map(len, blobs.values())) > 256 * 1024 * 1024):
        raise AssertionError("Effective catalog ordering/count/bounds mismatch")
    return value, ordered, blobs


def _catalog_evidence(prepared, receipts, general=False):
    rows = {}
    probe = "blockharbor_m1n:function/probe.mcfunction"
    for mode, receipt in receipts.items():
        value, resources, blobs = _catalog(prepared, receipt)
        kinds = [provider["kind"] for provider in value["providers"]]
        if mode == "mixed":
            if kinds.count("unknown") != 1 or resources:
                raise AssertionError("Unknown provider contaminated partial catalog")
        elif mode == "vanilla":
            if probe in resources or kinds != ["vanilla", "empty"]:
                raise AssertionError("General vanilla resource proof is not independent")
        else:
            if general:
                first, second = (("directory", "zip") if mode == "reverse" else ("zip-after", "fresh") if mode == "fresh" else ("zip", "directory"))
                expected_bytes = [_world_commands(name).encode("ascii") for name in (first, second)]
                expected_kinds = ["vanilla", "empty", *( ["copied-directory", "copied-zip"] if mode == "reverse" else ["copied-zip", "copied-directory"])]
                if ("blockharbor_m1q:function/blocked.mcfunction" in resources) != (mode == "reverse"):
                    raise AssertionError("Effective catalog ignored actual resource filter")
                if "blockharbor_m1q:function/with_meta.mcfunction.mcmeta" not in resources:
                    raise AssertionError("Effective source catalog omitted metadata bytes")
            else:
                winner = prepared["selectedOrder"][-1][:-4]
                other = prepared["selectedOrder"][0][:-4]
                selected = winner if mode == "baseline" else "overlay-" + winner if mode == "overlay" else "shadow"
                expected_bytes = [_commands(prepared["binding"]["slot"], name).encode("ascii") for name in (other, selected)]
                expected_kinds = ["vanilla", "empty", "retained-global", "retained-global" if mode in ("baseline", "overlay") else "copied-zip"]
            row = resources.get(probe)
            if (row is None or kinds != expected_kinds or [part["provider"] for part in row["stack"]] != [2, 3]
                    or [blobs[part["sha256"]] for part in row["stack"]] != expected_bytes
                    or blobs[row["winner"]["sha256"]] != expected_bytes[-1]):
                raise AssertionError("Independent effective bytes do not match genuine compiled winner and stack: " + mode)
        rows[mode] = {"catalogSha256": receipt["digest"], "providerKinds": kinds, "resourceCount": len(resources),
                      "stackCount": receipt["stackCount"], "uniqueBlobs": len(blobs), "uniqueBytes": sum(map(len, blobs.values())),
                      "allCatalogAndBlobHashesVerified": True, "catalogFormat": value["format"],
                      "containers": len(value["containers"]), "containerBytes": sum(row["size"] for row in value["containers"]),
                      "allContainerHashesVerified": True}
    if general:
        saved = prepared["instance"] / "saves/fixture"
        if any((saved / name).read_bytes() != b"OWNED-SAVE-SENTINEL-MUST-NOT-BE-COPIED\n" for name in ("level.dat", "region/r.0.0.mca")):
            raise AssertionError("World datapack routing changed save content")
        if any(path.name == "level.dat" or path.suffix == ".mca" for path in (prepared["root"] / "resources").rglob("*")):
            raise AssertionError("World resource route copied whole save content")
    return rows


def _exact(value, expected):
    if type(value) is not type(expected):
        return False
    if isinstance(expected, dict):
        return set(value) == set(expected) and all(_exact(value[key], item) for key, item in expected.items())
    if isinstance(expected, list):
        return len(value) == len(expected) and all(_exact(got, wanted) for got, wanted in zip(value, expected))
    return value == expected


def _result(value, selected_order, slot):
    winner = discovery.PACK_NAMES.index(selected_order[-1])
    other = 1 - winner
    observed = lambda indices: {"status": "observed", "indices": indices}
    snapshots = {"baseline": observed([-1, -1, other, winner]), "shadow": observed([-1, -1, other, -1]),
                 "overlay": observed([-1, -1, other, winner]), "mixed": observed([-1, -1, other, -1, other, -1, -1, -1]),
                 "closed": observed([-1, -1, -1, -1])}
    expected = {"status": "passed", "genuineWorldLoader": True, "genuineReloadableServerResources": True,
                "genuineFunctionLibrary": True, "genuineServerDataEvent": True, "genuineAccessorMixin": True,
                "genuineRepositoryMixin": True, "mixinsBootstrapped": True, "sameTransformingLoader": True,
                "preCompletionObserved": True, "cancelledAfterDrain": True,
                "minecraftModule": "minecraft", "paxiModule": "paxi", "worldLoaderOuterFuture": "completed",
                "genuineServerReloadWrapperDefined": True, "serverReloadWrapperInvoked": False,
                "successOuterFutures": 5, "failureOuterFutures": 1, "cancelledOuterFutures": 1, "ownedReloadEvents": 7,
                "directLoadSpoofsRefused": 3, "directSpoofReceiptUnchanged": True,
                "failedListenerCause": "owned-M1N-listener-failure", "selectedOrder": selected_order, "winnerPack": selected_order[-1],
                "repositorySelectedOrder": ["vanilla", "mod_data", *selected_order],
                "retainedFunctionCommands": _commands(slot, selected_order[-1][:-4]).splitlines(),
                "shadowFunctionCommands": _commands(slot, "shadow").splitlines(),
                "overlayFunctionCommands": _commands(slot, "overlay-" + selected_order[-1][:-4]).splitlines(),
                "mixedFunctionCommands": _commands(slot, discovery.PACK_NAMES[other][:-4]).splitlines(),
                "retainedManagerInputSnapshots": snapshots,
                "effectiveResourceSnapshots": _effective_snapshots(value.get("effectiveResourceSnapshots") if isinstance(value, dict) else None),
                "genuineOverlayComposite": True, "directoryOriginUnverified": True, "wrapperOriginUnverified": True,
                "mixedCompositeOriginUnverified": True, "closedZipOriginUnverified": True,
                "duplicateOccurrencesPreserved": True, "failedAndCancelledOriginsUnchanged": True, "readOnlyOriginQueriesDoNotPublish": True,
                "originCollision": {"samePackId": True, "distinctResourceBytes": True, "selectedRootShadow": True, "coveredRetainedOrigin": False},
                "producerObservation": {"resourcesEnabled": True, "successfulLoads": 5, "failedLoads": 1, "cancelledLoads": 1,
                                        "reloadStarts": 0, "appliedReloads": 0, "failedReloads": 0, "initialCandidates": 0,
                                        "appliedResources": {"status": "unavailable", "generation": None},
                                        "lastSuccessfulLoadSelectedInputs": snapshots["closed"]},
                "serverConfigConsumer": _server_result(value.get("serverConfigConsumer") if isinstance(value, dict) else None),
                "minecraftMainInvoked": False, "worldOpened": False, "fullServerApply": False,
                "fullFmlLifecycle": False, "emptyMinecraftStubs": False}
    if not _exact(value, expected):
        raise AssertionError("Reload probe did not provide exact semantic, future, origin and non-world evidence")
    return value


def _general_result(value):
    expected = {"status": "passed", "effectiveResourceSnapshots": _effective_snapshots(value.get("effectiveResourceSnapshots"), general=True),
                "retainedModSources": _retained_mod_result(value.get("retainedModSources")),
                "functionCommands": {"world": [_world_commands("directory").strip()], "reverse": [_world_commands("zip").strip()],
                                     "fresh": [_world_commands("fresh").strip()]},
                "producerObservation": {"resourcesEnabled": True, "successfulLoads": 4, "failedLoads": 0, "cancelledLoads": 0,
                                        "reloadStarts": 0, "appliedReloads": 0, "failedReloads": 0, "initialCandidates": 0,
                                        "appliedResources": {"status": "unavailable", "generation": None},
                                        "lastSuccessfulLoadSelectedInputs": {"status": "unavailable", "indices": None}}}
    expected.update(dict.fromkeys(("genuineWorldFolderRepository", "genuineWorldZipAndDirectory", "genuinePackMetadataOverlay",
                                   "genuineMetadataFilter", "actualStackAndWinner", "sourceMutationAfterOpenBeforeRead", "newSourceGeneration",
                                   "paxiModuleAbsent", "paxiAgentAbsent", "generalResourcesWithoutPaxiBinding"), True))
    expected.update(dict.fromkeys(("minecraftMainInvoked", "worldOpened", "fullServerApply", "fullFmlLifecycle"), False))
    if not _exact(value, expected):
        raise AssertionError("General resource probe did not provide exact world-pack and no-Paxi scope evidence")
    return value


def _retained_mod_result(value):
    if not isinstance(value, dict):
        raise AssertionError("Missing retained mod source evidence")
    snapshots = value.get("snapshots")
    if not isinstance(snapshots, dict) or set(snapshots) != {"retained", "overlay", "foreign"}:
        raise AssertionError("Missing exact retained mod snapshots")
    for mode, snapshot in snapshots.items():
        if (not isinstance(snapshot, dict) or not isinstance(snapshot.get("digest"), str)
                or re.fullmatch("[0-9a-f]{64}", snapshot["digest"]) is None):
            raise AssertionError("Invalid retained mod snapshot digest")
        unknown = mode == "foreign"
        expected = {"status": "partial" if unknown else "observed", "digest": snapshot["digest"],
                    "resourceCount": 0 if unknown else 720, "stackCount": 0 if unknown else 721 if mode == "overlay" else 720,
                    "providerCount": 2 if mode == "overlay" else 1, "unknownProviders": int(unknown)}
        if not _exact(snapshot, expected):
            raise AssertionError("Invalid retained mod counts or unknown boundary")
    if len({snapshot["digest"] for snapshot in snapshots.values()}) != 3:
        raise AssertionError("Retained mod input/order did not change catalog identity")
    def content(raw):
        return {"size": len(raw), "sha256": hashlib.sha256(raw).hexdigest(), "bytesBase64": base64.b64encode(raw).decode("ascii")}
    original, overlay = content(MOD_ORIGINAL), content(MOD_OVERLAY)
    expected = {"status": "passed", "key": MOD_KEY, "archive": MOD_ARCHIVE, "snapshots": snapshots,
                "reads": {"retained": {"stack": [original], "winner": original},
                          "overlay": {"stack": [original, overlay], "winner": overlay},
                          "foreign": {"stack": [original], "winner": original}}}
    expected.update(dict.fromkeys(("actualJarContents", "actualUnionPath", "actualPathPackResources", "actualResourceLookups",
                                   "copiedOverlayZip", "identicalForeignArchive", "foreignConsumerReadPreserved", "controlledProviderConstruction",
                                   "controlledCapture", "successfulLoadObservationUnchanged", "worldReportUnchanged"), True))
    expected.update(dict.fromkeys(("stockModDiscovery", "minecraftMainInvoked", "worldOpened", "fullServerApply"), False))
    if not _exact(value, expected):
        raise AssertionError("Retained mod evidence changed original bytes, authority or explicit controlled scope")
    return value


def _mod_inventory(rows):
    raw = (json.dumps(rows, sort_keys=True, ensure_ascii=True, separators=(",", ":")) + "\n").encode("ascii")
    return hashlib.sha256(raw).hexdigest()


def _retained_mod_catalogs(prepared, result):
    """Verify every original mod byte, not just the single demonstrated winner."""
    _retained_mod_result(result)
    archive_path = prepared["mapped"][consumer.UNIVERSAL]
    if archive_path.stat().st_size != MOD_ARCHIVE["size"] or _digest(archive_path) != MOD_ARCHIVE["sha256"]:
        raise AssertionError("Retained mod archive does not match the exact NeoForge source")
    original = {}
    with zipfile.ZipFile(archive_path) as archive:
        for member in archive.infolist():
            if not member.filename.startswith("data/") or member.is_dir():
                continue
            namespace, path = member.filename[5:].split("/", 1)
            key = namespace + ":" + path
            if key in original or re.fullmatch("[a-z0-9_.-]+:[a-z0-9_./-]+", key) is None:
                raise AssertionError("Pinned mod source has an ambiguous resource key")
            original[key] = archive.read(member)
    inventory = [{"key": key, "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()} for key, raw in sorted(original.items())]
    if len(original) != 720 or _mod_inventory(inventory) != MOD_INVENTORY_SHA256 or original.get(MOD_KEY) != MOD_ORIGINAL:
        raise AssertionError("Pinned mod resource inventory changed")
    provider_digest = hashlib.sha256(("BlockHarborResourceArchivePaths/1\n/\n" + str(MOD_ARCHIVE["size"])
                                      + ":" + MOD_ARCHIVE["sha256"] + "\n").encode("ascii")).hexdigest()
    overlay_bytes = _mod_overlay_bytes()
    if (prepared["root"] / "mod-overlay.zip").read_bytes() != overlay_bytes:
        raise AssertionError("Owned mod overlay archive changed")
    overlay_digest = hashlib.sha256(overlay_bytes).hexdigest()
    rows, carriers = {}, {}
    for mode, receipt in result["snapshots"].items():
        catalog, resources, blobs = _catalog(prepared, receipt)
        providers = [{"kind": "unknown", "digest": None}] if mode == "foreign" else [{"kind": "retained-archive", "digest": provider_digest}]
        if mode == "overlay":
            providers.append({"kind": "copied-zip", "digest": overlay_digest})
        if catalog["providers"] != providers:
            raise AssertionError("Mod provider order/digests do not match exact retained archives")
        if mode == "foreign":
            if resources or blobs or catalog["containers"] or catalog["blobs"]:
                raise AssertionError("Foreign archive gained a private resource claim")
        else:
            if set(resources) != set(original):
                raise AssertionError("Retained mod catalog omitted or invented source keys")
            for key, content in original.items():
                row = resources[key]
                overlaid = mode == "overlay" and key == MOD_KEY
                expected_bytes = [content, MOD_OVERLAY] if overlaid else [content]
                if ([part["provider"] for part in row["stack"]] != ([0, 1] if overlaid else [0])
                        or [blobs[part["sha256"]] for part in row["stack"]] != expected_bytes
                        or row["winner"] != row["stack"][-1]):
                    raise AssertionError("Actual mod resource stack/winner differs from original source bytes")
        directory = prepared["root"] / "resources"
        rows[mode] = {"catalogSha256": receipt["digest"], "providerKinds": [p["kind"] for p in catalog["providers"]],
                      "resourceCount": len(resources), "stackCount": receipt["stackCount"],
                      "pinnedModInventorySha256": MOD_INVENTORY_SHA256 if mode != "foreign" else None,
                      "allCatalogAndBlobHashesVerified": True, "originalConsumerBytesVerified": True,
                      "catalogBase64": base64.b64encode((directory / "catalogs" / (receipt["digest"] + ".json")).read_bytes()).decode("ascii")}
        for entry in catalog["containers"]:
            carriers.setdefault(entry["sha256"], base64.b64encode((directory / "containers" / (entry["sha256"] + ".bin")).read_bytes()).decode("ascii"))
    payload = {"snapshots": rows, "containersBase64": dict(sorted(carriers.items()))}
    _retained_mod_payload(result, payload)
    return payload


def _retained_mod_payload(result, payload):
    """Pure offline audit: exact source inventory and every retained byte.

    The source pin is the canonical 720-key inventory measured from the exact
    NeoForge archive, not a digest supplied by the report. Carrier padding may
    include earlier fixture resources; the complete carrier and each logical
    slice are independently checked by the same parser as the live verifier.
    """
    _retained_mod_result(result)
    if (not isinstance(payload, dict) or set(payload) != {"snapshots", "containersBase64"}
            or not isinstance(payload["snapshots"], dict) or set(payload["snapshots"]) != {"retained", "overlay", "foreign"}
            or not isinstance(payload["containersBase64"], dict) or len(payload["containersBase64"]) > 1441):
        raise AssertionError("Invalid retained mod payload inventory")
    def decoded(value, limit):
        if not isinstance(value, str) or len(value) > ((limit + 2) // 3) * 4:
            raise AssertionError("Retained mod base64 exceeds its bound")
        try:
            raw = base64.b64decode(value, validate=True)
        except ValueError as error:
            raise AssertionError("Invalid retained mod base64") from error
        if len(raw) > limit or base64.b64encode(raw).decode("ascii") != value:
            raise AssertionError("Noncanonical retained mod base64")
        return raw
    carriers, total = {}, 0
    for digest, encoded in payload["containersBase64"].items():
        if not isinstance(digest, str) or re.fullmatch("[0-9a-f]{64}", digest) is None:
            raise AssertionError("Invalid retained mod carrier identity")
        if not isinstance(encoded, str) or len(encoded) > ((min(8 * 1024 * 1024, 256 * 1024 * 1024 - total) + 2) // 3) * 4:
            raise AssertionError("Retained mod carrier budget exceeded")
        raw = decoded(encoded, 8 * 1024 * 1024)
        total += len(raw)
        if total > 256 * 1024 * 1024 or hashlib.sha256(raw).hexdigest() != digest:
            raise AssertionError("Retained mod carrier hash/size mismatch")
        carriers[digest] = raw
    if list(carriers) != sorted(carriers):
        raise AssertionError("Retained mod carriers are not sorted")
    provider_digest = hashlib.sha256(("BlockHarborResourceArchivePaths/1\n/\n" + str(MOD_ARCHIVE["size"])
                                      + ":" + MOD_ARCHIVE["sha256"] + "\n").encode("ascii")).hexdigest()
    overlay_digest = hashlib.sha256(_mod_overlay_bytes()).hexdigest()
    used = set()
    for mode, receipt in result["snapshots"].items():
        evidence = payload["snapshots"][mode]
        if not isinstance(evidence, dict):
            raise AssertionError("Missing retained mod catalog payload")
        raw = decoded(evidence.get("catalogBase64"), 16 * 1024 * 1024)
        try:
            catalog, resources, blobs = _catalog_data(raw, receipt, lambda digest, size: carriers[digest])
        except (KeyError, ValueError, TypeError) as error:
            raise AssertionError("Invalid retained mod catalog payload") from error
        providers = [{"kind": "unknown", "digest": None}] if mode == "foreign" else [{"kind": "retained-archive", "digest": provider_digest}]
        if mode == "overlay":
            providers.append({"kind": "copied-zip", "digest": overlay_digest})
        if catalog["providers"] != providers:
            raise AssertionError("Retained mod payload provider identity changed")
        used.update(entry["sha256"] for entry in catalog["containers"])
        if mode != "foreign":
            inventory = []
            for key, row in resources.items():
                first = row["stack"][0]
                overlaid = mode == "overlay" and key == MOD_KEY
                if ([part["provider"] for part in row["stack"]] != ([0, 1] if overlaid else [0])
                        or row["winner"] != row["stack"][-1]
                        or overlaid and blobs[row["winner"]["sha256"]] != MOD_OVERLAY
                        or key == MOD_KEY and blobs[first["sha256"]] != MOD_ORIGINAL):
                    raise AssertionError("Retained mod payload stack/winner changed")
                inventory.append({"key": key, "size": first["size"], "sha256": first["sha256"]})
            if _mod_inventory(inventory) != MOD_INVENTORY_SHA256:
                raise AssertionError("Retained mod payload differs from the pinned 720-key source inventory")
        expected = {"catalogSha256": receipt["digest"], "providerKinds": [p["kind"] for p in providers],
                    "resourceCount": len(resources), "stackCount": receipt["stackCount"],
                    "pinnedModInventorySha256": MOD_INVENTORY_SHA256 if mode != "foreign" else None,
                    "allCatalogAndBlobHashesVerified": True, "originalConsumerBytesVerified": True,
                    "catalogBase64": evidence["catalogBase64"]}
        if not _exact(evidence, expected):
            raise AssertionError("Retained mod payload summary differs from its verified bytes")
    if used != carriers.keys():
        raise AssertionError("Retained mod payload has missing or unreferenced carriers")
    return payload


def _server_digest(values):
    keys = ("removeErroringBlockEntities", "removeErroringEntities", "fullBoundingBoxLadders",
            "permissionHandler", "advertiseDedicatedServerToLan")
    raw = "BlockHarborNeoForgeServerValues/1\n" + "".join(
        key + "=" + (str(value).lower() if type(value) is bool else value) + "\n" for key, value in zip(keys, values))
    return hashlib.sha256(raw.encode("ascii")).hexdigest()


def _server_result(value):
    generations = value.get("generations") if isinstance(value, dict) else None
    if (not isinstance(generations, list) or len(generations) != 4
            or any(type(number) is not int or not 0 < number <= 9_007_199_254_740_991 for number in generations)
            or any(left >= right for left, right in zip(generations, generations[1:]))):
        raise AssertionError("SERVER consumer lacks independent successful acceptance generations")
    quiescence = value.get("watcherQuiescence")
    reload_events = quiescence.get("reloadEventsAtBoundary") if isinstance(quiescence, dict) else None
    if type(reload_events) is not int or not 0 < reload_events <= 9_007_199_254_740_986:
        raise AssertionError("SERVER consumer lacks genuine watcher events before the controlled manual phases")
    expected = {"status": "passed", "policy": "neoforge-server-accepted-values-v1", "settingCount": 5,
                "fmlModule": "fml_loader", "consumerModule": "neoforge",
                "serverIdentityClass": "net.minecraft.client.server.IntegratedServer",
                "baseDigest": _server_digest((False, False, False, "neoforge:default_handler", False)),
                "correctedDigest": _server_digest((True, False, False, "neoforge:default_handler", True)),
                "reloadedDigest": _server_digest((False, True, True, "fixture:custom_handler", False)),
                "generations": generations, "minecraftMainInvoked": False, "worldOpened": False, "serverThreadStarted": False,
                "snapshotWait": {"lockHeldNullObserved": True, "completedBeforeRelease": False, "nonNullSamples": 1,
                                 "generationBefore": generations[2], "generationAfter": generations[2]},
                "snapshotWaitContract": {"nullSamplesBeforeResult": 2, "unavailableAttempts": 1, "digestMismatchAttempts": 1,
                                         "generationMismatchAttempts": 1, "unexpectedObservedAttempts": 1,
                                         "nullTimeoutAttempts": 1, "failurePhasePreserved": True},
                "manualAcceptanceLock": {"currentLoadedFetchedUnderLock": True, "contenderQueuedDuringAcceptance": True,
                                         "firstSnapshotUnderLock": True, "contenderAcquiredAfterObservation": True,
                                         "nonNullSamples": 1, "generation": generations[3]},
                "watcherQuiescence": {"scope": "owned-server-watch-after-genuine-reload", "actualWatcherReloadBeforeRemoval": True,
                                      "freshBarrierDirectory": True, "sameFileSystem": True, "serverWatchRemovedBeforeBarrierWrite": True,
                                      "barrierCallbacksBeforeWrite": 0, "actualBarrierCallbackCompleted": True,
                                      "barrierWatchRemoved": True, "waitedOutsideSharedModLock": True,
                                      "reloadEventsAtBoundary": reload_events, "manualReloadEvents": 5,
                                      "reloadEventsAfterManualPhases": reload_events + 5, "unexpectedReloadEvents": 0}}
    expected.update(dict.fromkeys(("exactServerSpec", "actualFmlPathSelection", "existingWorldOverride", "actualDefaultCorrection",
                                  "actualWatcherReload", "originalLoadingReloadingUnloadingEvents", "sameOriginalExceptionPreserved",
                                  "directCallbackRefused", "wrongWorldRejected", "closedWorldCannotRevive", "silentMutationInvalidates",
                                  "independentFromCommon", "worldRestartEffectsNotClaimed", "controlledConstructorFreeIdentity",
                                  "manualWorldBinding", "officialAccessTransformersApplied", "levelResourceConstructorPublic",
                                  "clearedServerAcceptanceRefused", "genuineSharedModLock", "busySnapshotDeferred",
                                  "busyWorldHeartbeatUnchanged", "sameGenerationAfterLockRelease", "closureDuringContentionRevokes",
                                  "mutationDuringContentionInvalidates"), True))
    if not _exact(value, expected):
        raise AssertionError("SERVER consumer lacks exact accepted values, genuine FML outcomes or explicit fixture boundaries")
    return value


def _world_result(value, binding):
    expected = {"format": "BlockHarborWorldObservation/5", **binding, "state": "unavailable", "worldSessionId": None,
                "appliedResources": {"status": "unavailable", "generation": None,
                                     "selectedInputs": {"status": "unavailable", "indices": None},
                                     "effectiveResources": {"status": "unavailable", "digest": None, "resourceCount": None,
                                                            "stackCount": None, "providerCount": None, "unknownProviders": None}},
                "serverConfig": {"status": "unavailable", "generation": None, "digest": None}}
    if (not isinstance(value, dict) or set(value) != {*expected, "pid", "sequence"}
            or not _exact({key: value.get(key) for key in expected}, expected)
            or any(type(value.get(key)) is not int or not 0 < value[key] <= 9_007_199_254_740_991 for key in ("pid", "sequence"))):
        raise AssertionError("Resource pipeline produced a world/application claim or invalid run binding")
    return value


def _path_bounds(work, runtime, actual_java):
    def scan(directory):
        files = directories = 0
        for path in (directory, *directory.rglob("*")):
            count = len(str(path).encode("utf-16-le")) // 2
            if path.is_dir():
                directories = max(directories, count)
            elif path.is_file():
                files = max(files, count)
        if sys.platform == "win32" and (files >= 260 or directories >= 248):
            raise AssertionError("Fixture or verified runtime exceeds reviewed native Windows path bounds")
        return {"maximumFileUtf16": files, "maximumDirectoryUtf16": directories}

    result = {"workspace": scan(work.parent), "privateRuntimeCacheParent": False,
              "nativeWindowsLimitsChecked": sys.platform == "win32"}
    if runtime["kind"] == "pinned-managed-image":
        placement = runtime["placement"]
        image = Path(placement["canonicalImageRoot"]).resolve(strict=True)
        executable = Path(placement["canonicalExecutable"]).resolve(strict=True)
        private = placement["kind"] == "ascii-sibling-temporary-root"
        if (placement["kind"] not in {"ascii-sibling-temporary-root", "supplied-ascii-root"}
                or executable != Path(actual_java).resolve(strict=True) or not executable.is_relative_to(image)
                or private and not image.is_relative_to((work.parent / "runtime-cache").resolve(strict=True))):
            raise AssertionError("Runtime placement does not match the actual verified image")
        result["privateRuntimeCacheParent"] = private
        result["runtime"] = {**scan(image), "placement": placement["kind"], "boundsChecked": True}
    elif runtime["kind"] == "jdk-fixture-runtime":
        result["runtime"] = {"placement": "external-jdk-fixture", "boundsChecked": False}
    else:
        raise AssertionError("Unknown verified runtime placement")
    return result


def _agents(java, work):
    agents, metadata = {}, {}
    for name, builder in (("datapack", datapack_builder), ("world", world_builder)):
        built = work / (name + "-agent.jar")
        description = builder.build(java, built)
        if built.read_bytes() != builder.ARTIFACT.read_bytes() or description != _json(builder.METADATA):
            raise AssertionError("The shipped " + name + " agent does not match its owned source rebuild")
        agents[name], metadata[name] = built, description
    return agents, metadata


def verify(java, output, artifact_cache, runtime_java=None, runtime_artifact_cache=None):
    output = Path(output).absolute()
    output.parent.mkdir(parents=True, exist_ok=True)
    report = {"schema": 1, "status": "failed", "sourceCommit": os.environ.get("GITHUB_SHA"),
              "scope": "Genuine resource outcomes, immutable world packs, effective bytes/stacks/winners and FML SERVER accepted values with official AT; controlled identities, no world/server application",
              "sourceSha256": {path.relative_to(ROOT).as_posix(): _digest(path) for path in _sources()},
              "minecraftLaunched": False, "worldOpened": False, "fullServerApply": False, "fullFmlLifecycle": False,
              "manualEmptyFmlLists": True, "manualEventBusStarted": True, "manualDescriptorFixture": True,
              "manualAdditionalPackProviders": True, "manualOverlayMetadata": True,
              "productionCaptureExercised": False, "processLeaseExercised": False,
              "resourceReloadListenersExercised": True, "liveWorldAcceptance": "NOT_RUN",
              "serverConfigCoverage": "accepted-five-value-projection", "runtimeConsumptionReceipt": "not-provided",
              "effectiveCoverage": "bounded-server-data-bytes-provider-identities-and-manager-stacks",
              "parsedMetadataValuesClaimed": False, "dynamicGeneratedProvidersClaimed": False,
              "completeM1Claimed": False,
              "manualConstructorFreeServerIdentity": True, "manualWorldBinding": True, "serverThreadStarted": False,
              "originCoverageClaimed": False}
    temporary = None
    try:
        temporary = tempfile.TemporaryDirectory(prefix="bhr-", dir=None if sys.platform == "win32" else output.parent)
        # _runtime puts its pinned image next to work. A private container owns
        # both that image and the short work child, even after earlier helpers.
        work = Path(temporary.name).resolve() / "w"
        work.mkdir()
        # Capture both reproducibly built agents before long upstream processing;
        # later fixture JVMs use these immutable copies, not a changing worktree.
        agents, report["agents"] = _agents(java, work)
        upstream = consumer._upstream(java, work, Path(artifact_cache).absolute(), output.parent / "official-client-processors.log")
        report.update({key: upstream[key] for key in ("upstream", "processed", "classes", "installer")})
        report["accessTransformers"] = _official_at(upstream)
        report["reloadClasses"] = _class_pins(upstream)
        report["discoveryClasses"] = discovery._class_pins(upstream)
        fixtures = _compile(java, work, upstream)
        actual_java, runtime = native._runtime(java, work, Path(runtime_artifact_cache or ROOT / "artifacts/execution-runtime-inputs/java"), runtime_java)
        report["runtime"] = runtime
        report["runtimeVersion"] = _run([native._native_java(actual_java), "-version"])
        results, observations, catalogs = [], [], []
        for slot in (0, 1):
            # Each JVM owns a distinct author root: one run's root-name shadow
            # cannot contaminate the next run's baseline retained-winner proof.
            instance = work / ("source-instance-" + str(slot))
            for name in discovery.PACK_NAMES:
                _pack(instance / "config/paxi/datapacks" / name, "say AUTHOR-" + str(slot) + "-" + name[:-4].upper() + "\n")
            original_order = instance / discovery.ORDER_SOURCE
            author_order = list(discovery.PACK_NAMES) if slot == 0 else list(reversed(discovery.PACK_NAMES))
            original_order.write_bytes((json.dumps({"loadOrder": author_order}, separators=(",", ":")) + "\n").encode("ascii"))
            source_before = {path: _digest(path) for path in (original_order, *(instance / "config/paxi/datapacks" / name for name in discovery.PACK_NAMES))}
            prepared = _prepare(work, upstream, agents, fixtures, instance, slot)
            log = output.parent / ("reload-" + str(slot) + ".log")
            # subprocess.run owns and waits for this child, including timeout
            # termination. No detached-helper or process-lease claim is made.
            with log.open("wb") as stream:
                process = subprocess.run(_command(actual_java, work, prepared, fixtures), cwd=prepared["root"],
                                         stdout=stream, stderr=subprocess.STDOUT, timeout=180)
            if process.returncode != 0 or not prepared["result"].is_file():
                raise RuntimeError("Genuine reload JVM failed: " + log.read_text("utf-8", errors="replace")[-16000:])
            result = _result(_json(prepared["result"]), prepared["selectedOrder"], slot)
            results.append(result)
            catalogs.append(_catalog_evidence(prepared, result["effectiveResourceSnapshots"]))
            observations.append(_world_result(_json(prepared["worldReport"]), prepared["binding"]))
            if any(_digest(path) != digest for path, digest in source_before.items()):
                raise AssertionError("Genuine fixture unexpectedly changed author pack/order inputs")
        instance = work / "source-world-instance"
        instance.mkdir()
        prepared = _prepare_general(work, upstream, agents, fixtures, instance)
        log = output.parent / "reload-general-world.log"
        with log.open("wb") as stream:
            process = subprocess.run(_command(actual_java, work, prepared, fixtures), cwd=prepared["root"],
                                     stdout=stream, stderr=subprocess.STDOUT, timeout=180)
        if process.returncode != 0 or not prepared["result"].is_file():
            raise RuntimeError("Genuine general resource JVM failed: " + log.read_text("utf-8", errors="replace")[-16000:])
        general = _general_result(_json(prepared["result"]))
        general_catalogs = _catalog_evidence(prepared, general["effectiveResourceSnapshots"], general=True)
        retained_mod_catalogs = _retained_mod_catalogs(prepared, general["retainedModSources"])
        observations.append(_world_result(_json(prepared["worldReport"]), prepared["binding"]))
        report["pathBounds"] = _path_bounds(work, runtime, actual_java)
        report.update(status="passed", checks=list(CHECKS), runs=results, worldObservations=observations,
                      effectiveCatalogs=catalogs, generalWorldPacks=general, generalEffectiveCatalogs=general_catalogs,
                      retainedModCatalogs=retained_mod_catalogs, actualRetainedModSourceBytesConfirmed=True,
                      actualEffectiveResourceBytesConfirmed=True, generalResourcePathWithoutPaxiConfirmed=True,
                      worldPackSourceCopiesConfirmed=True, actualResourceFilterAndOverlayConfirmed=True,
                      actualPipelineOutcomesConfirmed=True, actualFunctionSemanticsConfirmed=True,
                      retainedManagerInputsConfirmed=True,
                      actualServerConfigAcceptanceConfirmed=True,
                      twoIndependentPrivateCopies=True, authorPackInputsUnchanged=True,
                      serverApplyObservation="unavailable", worldSessionId=None)
    except Exception as error:
        report["failure"] = type(error).__name__ + ": " + str(error)
        raise
    finally:
        try:
            if temporary is not None:
                temporary.cleanup()
        except Exception as error:
            report.update(status="failed", cleanupFailure=type(error).__name__ + ": " + str(error))
            report.setdefault("failure", "Owned resource-reload cleanup did not complete")
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if report["status"] != "passed":
        raise RuntimeError(report["failure"])
    print("PASS: " + str(len(CHECKS)) + " genuine resource reload contracts")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--java", default=shutil.which("java"), help="JDK 21 compiler and official installer processor JVM")
    parser.add_argument("--runtime-java", help="Consumer JVM; Windows requires the complete pinned Mojang image")
    parser.add_argument("--runtime-artifact-cache", type=Path, default=ROOT / "artifacts/execution-runtime-inputs/java")
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/execution-resource-reload/report.json")
    parser.add_argument("--artifact-cache", type=Path, default=ROOT / "artifacts/execution-datapack-inputs")
    args = parser.parse_args()
    if not args.java:
        parser.error("A full JDK 21 is required")
    verify(args.java, args.output, args.artifact_cache, args.runtime_java, args.runtime_artifact_cache)


if __name__ == "__main__":
    main()
