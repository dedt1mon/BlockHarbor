"""Verify retained Paxi ordering through actual SERVER_DATA discovery and Mixins.

Pinned original Paxi/Minecraft/NeoForge classes run in the actual ModLauncher
testharness, with real Sponge Mixins and a fixture-provided GAME module layer.
The probe checks PackRepository selection and actual winner/stack resource bytes.
It explicitly prepares empty FML lists; it does not run GameMain, discover mods,
open a world, execute resource reload listeners or prove production lease wiring.
Upstream inputs are authenticated and processed by the same official installer
pipeline as the supplier-consumer verifier, and are never distributed.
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

from tools import verify_execution_datapack_consumer as consumer
from tools import build_execution_datapack_agent as builder
from tools import smoke_execution_mods as native
from tools.smoke_execution_revision import _digest, _ended, _json, _run, _wait, _write_json

FIXTURES = ROOT / "java/execution_datapack_discovery"
MAIN = "blockharbor.discovery.probe.DiscoveryProbe"
MEMBER = "data/blockharbor_m1m/function/probe.mcfunction"
ORDER_SOURCE = "config/paxi/datapack_load_order.json"
PACK_NAMES = ("alpha.zip", "beta.zip")
BASE_NAMES = (
    "bootstraplauncher-2.0.2.jar", "securejarhandler-3.0.8.jar", "asm-9.10.1.jar",
    "asm-tree-9.10.1.jar", "asm-commons-9.10.1.jar", "asm-util-9.10.1.jar", "asm-analysis-9.10.1.jar",
)
BOOT_NAMES = (
    *BASE_NAMES, "modlauncher-11.0.5.jar", "sponge-mixin-0.16.4+mixin.0.8.7.jar", "jopt-simple-5.0.4.jar",
    "log4j-api-2.22.1.jar", "log4j-core-2.22.1.jar", "gson-2.10.1.jar", "guava-32.1.2-jre.jar", "failureaccess-1.0.1.jar",
)
GAME_NAMES = (
    "logging-1.2.7.jar", "slf4j-api-2.0.9.jar", "log4j-slf4j2-impl-2.22.1.jar",
    "datafixerupper-8.0.16.jar", "fastutil-8.5.12.jar", "brigadier-1.3.10.jar", "netty-buffer-4.1.97.Final.jar",
    "netty-common-4.1.97.Final.jar", "netty-codec-4.1.97.Final.jar", "commons-lang3-3.14.0.jar", "commons-io-2.15.1.jar",
    "joml-1.10.5.jar", "authlib-6.0.54.jar", "loader-4.0.45.jar", "mergetool-2.0.0-api.jar", "bus-8.0.5.jar",
    "typetools-0.6.3.jar", "maven-artifact-3.8.5.jar", "core-3.8.3.jar", "toml-3.8.3.jar",
)
CLASS_PINS = {
    "net/minecraft/server/packs/repository/PackRepository.class": "a251c578207583c953d58e1a7d97acb908b09a64fd222167426a1ed205c951e4",
    "net/minecraft/server/packs/resources/MultiPackResourceManager.class": "931fd2c73cce450ad2556c5950cfb1847622d75077d6e63d4382b9de13dab833",
    "net/minecraft/server/packs/resources/FallbackResourceManager.class": "85daeb82bfba4cda6bbb1d4b9948ce45f5133f36aef5de81f6e010fb6983c87a",
    "net/minecraft/server/packs/resources/Resource.class": "e2d205713efd9f06428dfe08de7c2a529e1fd89e4cd475d8a150f99b1a7ae2ea",
    "net/minecraft/resources/ResourceLocation.class": "540f8bbdcaad924c637cb42a295179bcb54c04b49db7e0bc442208e5d02beec7",
    "net/neoforged/neoforge/event/AddPackFindersEvent.class": "48da1ea539b007f6fdd1da1a7839c7107a64e732c00a9b3ac58ac68dd7570078",
}
CHECKS = (
    "authenticated-official-client-processing", "genuine-discovery-class-pins", "owned-agent-rebuild-matches",
    "real-modlauncher-and-sponge-mixin-bootstrap", "genuine-paxi-server-data-event",
    "genuine-folder-accessor-and-repository-mixins", "actual-selected-order-and-winning-resource-bytes",
    "actual-ordered-resource-stack-bytes", "two-independent-opposite-retained-orders",
    "launcher-helpers-exited-before-delayed-discovery", "fresh-discovery-after-original-content-replacement",
    "fresh-discovery-after-original-order-deletion", "author-order-file-not-recreated",
    "existing-suppliers-after-source-zip-deletion", "fresh-discovery-after-source-deletion-is-empty",
    "client-resources-and-unrelated-constructors-pass-through", "direct-order-bridge-spoof-refused",
    "corrupt-retained-order-refused-before-probe", "unsupported-retained-order-refused-before-probe",
)


def _paths(upstream):
    values = {}
    for name in (*BOOT_NAMES, *GAME_NAMES):
        matches = [path for key, path in upstream["paths"].items() if Path(key).name == name]
        if len(matches) != 1:
            raise ValueError("Missing or ambiguous authenticated discovery input: " + name)
        values[name] = matches[0]
    return values


def _class_pins(upstream):
    evidence = []
    for name, digest in CLASS_PINS.items():
        for origin in (consumer.PATCHED, consumer.EXTRA, consumer.SRG, consumer.UNIVERSAL):
            with zipfile.ZipFile(upstream["paths"][origin]) as archive:
                entries = [item for item in archive.infolist() if item.filename == name]
                if not entries:
                    continue
                if len(entries) != 1 or not 0 < entries[0].file_size < 512 * 1024:
                    raise ValueError("Ambiguous genuine discovery class")
                raw = archive.read(entries[0])
                if hashlib.sha256(raw).hexdigest() != digest:
                    raise ValueError("Original discovery class differs from reviewed pin: " + name)
                evidence.append({"class": name, "origin": origin, "size": len(raw), "sha256": digest})
                break
        else:
            raise ValueError("Missing genuine discovery class: " + name)
    return evidence


def _jar(classes, output):
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
        for path in sorted(classes.rglob("*.class")):
            info = zipfile.ZipInfo(path.relative_to(classes).as_posix(), (1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, path.read_bytes())
    return output


def _compile(java, work, upstream):
    inputs = _paths(upstream)
    # javac identifies module path JARs by extension; authenticated cache keys
    # deliberately have none. Compile from individually verified named copies.
    modulepath = os.pathsep.join(str(consumer._copy(inputs[name], work / "compiler-inputs" / name)) for name in BOOT_NAMES)
    jars = {}
    for part in ("service", "probe"):
        classes = work / (part + "-classes")
        classes.mkdir()
        command = [java, "-m", "jdk.compiler/com.sun.tools.javac.Main", "--release", "21", "-proc:none", "-g:none",
                   "-encoding", "UTF-8", "-Xlint:all,-requires-automatic", "-Werror", "--module-path", modulepath]
        if part == "probe":
            command += ["--add-modules", "ALL-MODULE-PATH"]
        command += ["-d", classes, *sorted((FIXTURES / part).rglob("*.java"))]
        _run(command, timeout=60)
        jars[part] = _jar(classes, work / (part + ".jar"))
    return jars


def _pack(path, marker):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, content in (("pack.mcmeta", b'{"pack":{"pack_format":48,"description":"Owned M1m discovery marker"}}\n'),
                              (MEMBER, marker.encode("ascii"))):
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, content)


def _prepare(work, upstream, agent, fixtures, instance, slot):
    profile, run = "a" * 32, ("b" if slot == 0 else "c" if slot == 1 else "e") * 32
    root = work / "execution-revisions" / f"{profile}.{slot}.{run}.{'d' * 16}"
    inputs = root / "inputs"
    mapped = {}
    for index, (name, source) in enumerate(_paths(upstream).items()):
        mapped[name] = consumer._copy(source, inputs / f"j/{index:04d}" / name)
    for name in (consumer.UNIVERSAL, consumer.SRG, consumer.EXTRA, consumer.PATCHED):
        mapped[name] = consumer._copy(upstream["paths"][name], inputs / "l" / name)
    for name in (consumer.PAXI, consumer.YUNG):
        mapped[name] = consumer._copy(upstream["paths"][name], inputs / "m" / name)
    owned_agent = consumer._copy(agent, inputs / "a/datapack-route.jar")
    order_names = list(reversed(PACK_NAMES)) if slot != 1 else list(PACK_NAMES)
    order = inputs / "o/paxi-order.json"
    order.parent.mkdir(parents=True)
    order.write_bytes((json.dumps({"loadOrder": order_names}, separators=(",", ":")) + "\n").encode("ascii"))
    encode = lambda value: base64.b64encode(str(value).encode("utf-8")).decode("ascii")
    packs = []
    entries = []
    for index, name in enumerate(PACK_NAMES):
        path = inputs / f"p/{index:04d}.zip"
        marker = "say BLOCKHARBOR-M1M-" + str(slot) + "-" + name[:-4].upper() + "\n"
        _pack(path, marker)
        packs.append(path)
        entries.append("pack=" + encode("config/paxi/datapacks/" + name) + "|" + str(path.stat().st_size) + "|" + _digest(path))
        (root / ("expected-" + name[:-4] + ".txt")).write_bytes(marker.encode("ascii"))
    lines = ["BlockHarborExecutionDatapacks/2", "run=" + run, "profile=" + profile, "slot=" + str(slot),
             "snapshot=" + hashlib.sha256((str(slot) + "-m1m-owned").encode("ascii")).hexdigest(),
             "instance=" + encode(instance), "producer=" + encode(mapped[consumer.PAXI]), "producer-sha256=" + consumer.PAXI_SHA,
             "secure=" + encode(mapped[Path(consumer.SECURE).name]), "modlauncher=" + encode(mapped[Path(consumer.MODLAUNCHER).name]),
             "count=2", *entries, "order=" + str(order.stat().st_size) + "|" + _digest(order)]
    config = inputs / "a/datapack-route.conf"
    config.write_bytes(("\n".join(lines) + "\n").encode("ascii"))
    (root / "expected-order.txt").write_bytes(("\n".join(order_names) + "\n").encode("ascii"))
    game = root / "game.list"
    lines = ["paxi|" + str(mapped[consumer.PAXI]), "yungsapi|" + str(mapped[consumer.YUNG]),
             "minecraft|" + "|".join(str(mapped[name]) for name in (consumer.SRG, consumer.EXTRA, consumer.PATCHED)),
             "neoforge|" + str(mapped[consumer.UNIVERSAL]), "proof|" + str(fixtures["probe"])]
    lines += ["-|" + str(mapped[name]) for name in GAME_NAMES]
    game.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
    return {"root": root, "inputs": inputs, "agent": owned_agent, "order": order, "packs": packs,
            "config": config, "mapped": mapped, "game": game, "instance": instance,
            "selectedOrder": order_names, "result": root / "result.json"}


def _command(java, work, prepared, fixtures):
    local = lambda path: native._native_under(work, path)
    mapped = prepared["mapped"]
    option = "v2:" + base64.b64encode(str(prepared["config"]).encode("utf-8")).decode("ascii")
    modulepath = os.pathsep.join(local(mapped[name]) for name in BASE_NAMES)
    classpath = os.pathsep.join([local(mapped[name]) for name in BOOT_NAMES if name not in BASE_NAMES]
                               + [local(fixtures["service"])])
    return [native._native_java(java), "-XX:-UsePerfData", "-javaagent:" + local(prepared["agent"]) + "=" + option,
            "--add-opens", "java.base/java.lang.invoke=cpw.mods.securejarhandler",
            "--add-opens", "java.base/java.util.jar=cpw.mods.securejarhandler",
            "--add-exports", "java.base/sun.security.util=cpw.mods.securejarhandler",
            "--module-path", modulepath,
            "--add-modules", "ALL-MODULE-PATH,java.instrument,java.compiler,java.sql,java.desktop,java.management,java.naming,jdk.unsupported,jdk.naming.dns",
            "-cp", classpath, "-Dtest.harness.callable=" + MAIN, "-Dproof.game.paths=" + local(prepared["game"]),
            "-Dproof.root=" + local(prepared["root"]), "-Dproof.instance=" + local(prepared["instance"]),
            "-Dmixin.debug.verbose=true", "-m", "cpw.mods.bootstraplauncher/cpw.mods.bootstraplauncher.BootstrapLauncher",
            "--launchTarget", "testharness", "--mixin.config", "paxi.mixins.json", "--mixin.config", "paxi_neoforge.mixins.json"]


def _result(value, selected_order):
    expected = {"status": "passed", "genuineServerDataEvent": True, "genuineAccessorMixin": True,
                "genuineRepositoryMixin": True, "genuineMinecraftResources": True, "mixinsBootstrapped": True,
                "paxiModule": "paxi", "minecraftModule": "minecraft", "sameTransformingLoader": True,
                "repositoryLoads": 4, "resourceReads": 12, "resourceStackSize": 2,
                "selectedOrder": selected_order, "winnerPack": selected_order[-1],
                "retainedOrderAfterOriginalChange": True, "retainedOrderAfterOriginalDeletion": True,
                "existingSuppliersAfterSourceDeletion": True, "freshDiscoveryAfterSourceDeletion": "empty",
                "unrelatedConstructorsPassedThrough": 3, "directBridgeSpoofRefused": True, "orderingRouted": 4,
                "minecraftMainInvoked": False, "worldOpened": False, "fullFmlLifecycle": False, "emptyMinecraftStubs": False}
    if (not isinstance(value, dict) or set(value) != set(expected)
            or any(type(value[key]) is not type(wanted) or value[key] != wanted for key, wanted in expected.items())):
        raise AssertionError("Discovery probe did not provide the exact required selection, resource and scope evidence")
    return value


def _negative(java, work, prepared, fixtures, output, case):
    result = subprocess.run(_command(java, work, prepared, fixtures), cwd=prepared["root"],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    log = result.stdout + result.stderr
    (output.parent / (case + ".log")).write_text(log, encoding="utf-8")
    if (result.returncode != 88 or prepared["result"].exists() or (prepared["root"] / "probe-entered").exists()
            or log.count("BlockHarbor datapack route refused (BOOTSTRAP).") != 1):
        raise AssertionError("Retained ordering was not refused before the genuine discovery probe: " + case)
    return {"case": case, "exitCode": 88, "probeEntered": False, "resultProduced": False, "refusalReason": "BOOTSTRAP"}


def verify(java, output, artifact_cache, runtime_java=None, runtime_artifact_cache=None):
    output = Path(output).absolute()
    output.parent.mkdir(parents=True, exist_ok=True)
    sources = [Path(__file__), Path(consumer.__file__), Path(native.__file__), Path(builder.__file__),
               ROOT / "tools/smoke_execution_revision.py", *sorted(FIXTURES.rglob("*.java"))]
    report = {"schema": 1, "status": "failed", "sourceCommit": os.environ.get("GITHUB_SHA"),
              "scope": "Retained selected Paxi order input, real SERVER_DATA discovery and Mixin repository resource selection",
              "sourceSha256": {path.relative_to(ROOT).as_posix(): _digest(path) for path in sources},
              "minecraftLaunched": False, "worldOpened": False, "fullFmlLifecycle": False,
              "manualEmptyFmlLists": True, "manualDescriptorFixture": True,
              "productionCaptureExercised": False, "processLeaseExercised": False,
              "worldReloadListenersExercised": False, "liveWorldAcceptance": "NOT_RUN",
              "runtimeConsumptionReceipt": "not-provided", "directoryInventoryRetained": False}
    children = []
    temporary = None
    try:
        temporary = tempfile.TemporaryDirectory(prefix="bhd-", dir=None if sys.platform == "win32" else output.parent)
        # _runtime places its pinned image beside work. Own that entire parent
        # so an earlier consumer's TEMP/runtime-cache is neither reused nor
        # removed. The short child keeps native Windows paths bounded.
        work = Path(temporary.name).resolve() / "w"
        work.mkdir()
        upstream = consumer._upstream(java, work, Path(artifact_cache).absolute(), output.parent / "official-client-processors.log")
        report.update({key: upstream[key] for key in ("upstream", "processed", "classes", "installer")})
        report["discoveryClasses"] = _class_pins(upstream)
        fixtures = _compile(java, work, upstream)
        built = work / "datapack-route.jar"
        metadata = builder.build(java, built)
        if built.read_bytes() != builder.ARTIFACT.read_bytes() or metadata != _json(builder.METADATA):
            raise AssertionError("The shipped datapack agent does not match its owned source rebuild")
        report["agentSha256"] = metadata["sha256"]
        actual_java, runtime = native._runtime(java, work, Path(runtime_artifact_cache or ROOT / "artifacts/execution-runtime-inputs/java"), runtime_java)
        report["runtime"] = runtime
        report["runtimeVersion"] = _run([native._native_java(actual_java), "-version"])
        instance = work / "source-instance"
        for name in PACK_NAMES:
            _pack(instance / "config/paxi/datapacks" / name, "say ORIGINAL-" + name[:-4].upper() + "\n")
        original_order = instance / ORDER_SOURCE
        original_order.write_bytes(b'{"loadOrder":["beta.zip","alpha.zip"]}\n')
        unrelated = instance / "config/paxi/resourcepack_load_order.json"
        unrelated.write_bytes(b'{"loadOrder":[]}\n')
        unrelated_digest = _digest(unrelated)
        runs = [_prepare(work, upstream, built, fixtures, instance, slot) for slot in (0, 1)]
        for index, prepared in enumerate(runs):
            log = output.parent / f"discovery-{index}.log"
            identity_path = prepared["root"] / "identity.json"
            spec = prepared["root"] / "launcher.json"
            _write_json(spec, {"command": _command(actual_java, work, prepared, fixtures), "log": str(log),
                               "cwd": str(prepared["root"]), "identity": str(identity_path)})
            _run([sys.executable, Path(consumer.__file__).resolve(), "--launch-helper", spec], timeout=30)
            identity = _json(identity_path)
            children.append(identity)
            consumer._checkpoint(prepared, "discovery-ready", identity, log)
        report["windowsPrivateGuards"] = [{"order": consumer._windows_guard(row["order"]),
                                           "packs": [consumer._windows_guard(path) for path in row["packs"]]} for row in runs]
        for name in PACK_NAMES:
            _pack(instance / "config/paxi/datapacks" / name, "say MUTATED-" + name[:-4].upper() + "\n")
        original_order.write_bytes(b'{"loadOrder":["alpha.zip","beta.zip"]}\n')
        for prepared in runs:
            (prepared["root"] / "discovery-replaced").write_bytes(b"go")
        for index, prepared in enumerate(runs):
            consumer._checkpoint(prepared, "discovery-reloaded", children[index], output.parent / f"discovery-{index}.log")
        if original_order.read_bytes() != b'{"loadOrder":["alpha.zip","beta.zip"]}\n':
            raise AssertionError("Paxi rewrote the original order input")
        original_order.unlink()
        for prepared in runs:
            (prepared["root"] / "discovery-order-deleted").write_bytes(b"go")
        for index, prepared in enumerate(runs):
            consumer._checkpoint(prepared, "discovery-without-order", children[index], output.parent / f"discovery-{index}.log")
        if original_order.exists():
            raise AssertionError("Paxi recreated the original selected order input")
        for name in PACK_NAMES:
            (instance / "config/paxi/datapacks" / name).unlink()
        for prepared in runs:
            (prepared["root"] / "discovery-packs-deleted").write_bytes(b"go")
        results = []
        for index, prepared in enumerate(runs):
            _wait(lambda: prepared["result"].is_file() or _ended(children[index]), "Genuine discovery probe did not finish", timeout=60)
            if not prepared["result"].is_file():
                raise RuntimeError((output.parent / f"discovery-{index}.log").read_text("utf-8", errors="replace")[-16000:])
            results.append(_result(_json(prepared["result"]), prepared["selectedOrder"]))
            _wait(lambda: _ended(children[index]), "Owned discovery JVM did not exit", timeout=20)
        if _digest(unrelated) != unrelated_digest:
            raise AssertionError("Unrelated resource pack ordering changed")
        corrupted = _prepare(work, upstream, built, fixtures, instance, 2)
        corrupted["order"].write_bytes(b'{"loadOrder":[]}\n')
        refusals = [_negative(actual_java, work, corrupted, fixtures, output, "corrupt-retained-order")]
        invalid = b'{"loadOrder":["foreign.zip"]}\n'
        corrupted["order"].write_bytes(invalid)
        descriptor = corrupted["config"].read_bytes().splitlines()
        descriptor[-1] = ("order=" + str(len(invalid)) + "|" + hashlib.sha256(invalid).hexdigest()).encode("ascii")
        corrupted["config"].write_bytes(b"\n".join(descriptor) + b"\n")
        refusals.append(_negative(actual_java, work, corrupted, fixtures, output, "unsupported-retained-order"))
        report.update(status="passed", checks=list(CHECKS), runs=results, refusals=refusals,
                      launcherHelpersExited=True, paxiDiscovery=True, mixinsBootstrapped=True,
                      fixtureSelectedOrderConfirmed=True, fixtureWinningResourceBytesConfirmed=True,
                      twoIndependentPrivateCopies=True, windowsWriteExclusionConfirmed=sys.platform == "win32")
    except Exception as error:
        report["failure"] = type(error).__name__ + ": " + str(error)
        raise
    finally:
        cleanup_errors = []
        try:
            consumer._stop_children(children)
        except Exception as error:
            cleanup_errors.append(type(error).__name__ + ": " + str(error))
        try:
            if temporary is not None:
                temporary.cleanup()
        except Exception as error:
            cleanup_errors.append(type(error).__name__ + ": " + str(error))
        if cleanup_errors:
            report.update(status="failed", cleanupFailure=cleanup_errors)
            report.setdefault("failure", "Owned discovery cleanup did not complete")
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if report["status"] != "passed":
        raise RuntimeError(report["failure"])
    print("PASS: " + str(len(CHECKS)) + " genuine Paxi discovery/order contracts")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--java", default=shutil.which("java"), help="JDK 21 compiler and official installer processor JVM")
    parser.add_argument("--runtime-java", help="Consumer JVM; Windows requires the complete pinned Mojang image")
    parser.add_argument("--runtime-artifact-cache", type=Path, default=ROOT / "artifacts/execution-runtime-inputs/java")
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/execution-datapack-discovery/report.json")
    parser.add_argument("--artifact-cache", type=Path, default=ROOT / "artifacts/execution-datapack-inputs")
    args = parser.parse_args()
    if not args.java:
        parser.error("A full JDK 21 is required")
    verify(args.java, args.output, args.artifact_cache, args.runtime_java, args.runtime_artifact_cache)


if __name__ == "__main__":
    main()
