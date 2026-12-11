"""Verify genuine Minecraft resource reload outcomes without opening a world.

Authenticated Minecraft 1.21.1 / NeoForge 21.1.267 classes run in the actual
ModLauncher and Sponge Mixin pipeline. WorldLoader builds real registries and
ReloadableServerResources compiles an owned function selected by Paxi. A real
NeoForge reload listener supplies controlled failure and cancellation cases.
The production observer must record those load outcomes while keeping applied
resources unavailable: this fixture never creates a server or applies a world.
It also captures ordered actual manager-provider identities, authenticates the
retained ZIP subset, and keeps root shadows, directories and unknown wrappers
outside that subset. This is not a digest of effective resources or winners.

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
import json
import os
from pathlib import Path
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
    rows = ["BlockHarborExecutionWorld/4", lines[1], lines[2], lines[3], lines[4], "nonce=" + binding["nonce"]]
    for prefix, name in (("producer", consumer.UNIVERSAL), ("client", consumer.PATCHED),
                         ("clientSrg", consumer.SRG), ("clientExtra", consumer.EXTRA)):
        path = prepared["mapped"][name]
        rows += [prefix + "=" + encode(path), prefix + "SHA=" + _digest(path)]
    rows.append("report=" + encode(prepared["worldReport"]))
    rows += ["datapackAgentSHA=" + _digest(prepared["agent"]), "datapackConfigSHA=" + _digest(prepared["config"])]
    fml = prepared["mapped"]["loader-4.0.45.jar"]
    rows += ["fml=" + encode(fml), "fmlSHA=" + _digest(fml)]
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
    return command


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
    expected = {"status": "passed", "policy": "neoforge-server-accepted-values-v1", "settingCount": 5,
                "fmlModule": "fml_loader", "consumerModule": "neoforge",
                "serverIdentityClass": "net.minecraft.client.server.IntegratedServer",
                "baseDigest": _server_digest((False, False, False, "neoforge:default_handler", False)),
                "correctedDigest": _server_digest((True, False, False, "neoforge:default_handler", True)),
                "reloadedDigest": _server_digest((False, True, True, "fixture:custom_handler", False)),
                "generations": generations, "minecraftMainInvoked": False, "worldOpened": False, "serverThreadStarted": False}
    expected.update(dict.fromkeys(("exactServerSpec", "actualFmlPathSelection", "existingWorldOverride", "actualDefaultCorrection",
                                  "actualWatcherReload", "originalLoadingReloadingUnloadingEvents", "sameOriginalExceptionPreserved",
                                  "directCallbackRefused", "wrongWorldRejected", "closedWorldCannotRevive", "silentMutationInvalidates",
                                  "independentFromCommon", "worldRestartEffectsNotClaimed", "controlledConstructorFreeIdentity",
                                  "manualWorldBinding", "officialAccessTransformersApplied", "levelResourceConstructorPublic",
                                  "clearedServerAcceptanceRefused"), True))
    if not _exact(value, expected):
        raise AssertionError("SERVER consumer lacks exact accepted values, genuine FML outcomes or explicit fixture boundaries")
    return value


def _world_result(value, binding):
    expected = {"format": "BlockHarborWorldObservation/4", **binding, "state": "unavailable", "worldSessionId": None,
                "appliedResources": {"status": "unavailable", "generation": None,
                                     "selectedInputs": {"status": "unavailable", "indices": None}},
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
              "scope": "Genuine resource outcomes and FML SERVER accepted values with official AT; controlled server identity/manual binding, no world/server application",
              "sourceSha256": {path.relative_to(ROOT).as_posix(): _digest(path) for path in _sources()},
              "minecraftLaunched": False, "worldOpened": False, "fullServerApply": False, "fullFmlLifecycle": False,
              "manualEmptyFmlLists": True, "manualEventBusStarted": True, "manualDescriptorFixture": True,
              "manualAdditionalPackProviders": True, "manualOverlayMetadata": True,
              "productionCaptureExercised": False, "processLeaseExercised": False,
              "resourceReloadListenersExercised": True, "liveWorldAcceptance": "NOT_RUN",
              "serverConfigCoverage": "accepted-five-value-projection", "runtimeConsumptionReceipt": "not-provided",
              "manualConstructorFreeServerIdentity": True, "manualWorldBinding": True, "serverThreadStarted": False,
              "originCoverageClaimed": False}
    temporary = None
    try:
        temporary = tempfile.TemporaryDirectory(prefix="bhr-", dir=None if sys.platform == "win32" else output.parent)
        # _runtime puts its pinned image next to work. A private container owns
        # both that image and the short work child, even after earlier helpers.
        work = Path(temporary.name).resolve() / "w"
        work.mkdir()
        upstream = consumer._upstream(java, work, Path(artifact_cache).absolute(), output.parent / "official-client-processors.log")
        report.update({key: upstream[key] for key in ("upstream", "processed", "classes", "installer")})
        report["accessTransformers"] = _official_at(upstream)
        report["reloadClasses"] = _class_pins(upstream)
        report["discoveryClasses"] = discovery._class_pins(upstream)
        fixtures = _compile(java, work, upstream)
        agents, report["agents"] = _agents(java, work)
        actual_java, runtime = native._runtime(java, work, Path(runtime_artifact_cache or ROOT / "artifacts/execution-runtime-inputs/java"), runtime_java)
        report["runtime"] = runtime
        report["runtimeVersion"] = _run([native._native_java(actual_java), "-version"])
        results, observations = [], []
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
            results.append(_result(_json(prepared["result"]), prepared["selectedOrder"], slot))
            observations.append(_world_result(_json(prepared["worldReport"]), prepared["binding"]))
            if any(_digest(path) != digest for path, digest in source_before.items()):
                raise AssertionError("Genuine fixture unexpectedly changed author pack/order inputs")
        report["pathBounds"] = _path_bounds(work, runtime, actual_java)
        report.update(status="passed", checks=list(CHECKS), runs=results, worldObservations=observations,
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
