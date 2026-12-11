"""Actual pinned FML/NightConfig acceptance for one selected COMMON consumer.

The exact NeoForge commonSpec and ConfigTracker run in the genuine named union
module loader. Two JVMs prove initial values, private saves and watcher reloads;
this does not launch Minecraft or claim immutable settings throughout a run.
Windows executes the complete pinned Mojang image, never a compiler substitute.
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
import traceback

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import build_execution_config_agent as agent
from tools import build_execution_mod_agent as mod_agent
from tools import smoke_execution_mods as mods
from tools import smoke_neoforge_execution as neo
from tools.smoke_execution_revision import _digest, _json, _run, _wait, _write_json

FIXTURES = ROOT / "tools/fixtures/execution_configs"
UNIVERSAL = "net/neoforged/neoforge/21.1.267/neoforge-21.1.267-universal.jar"
VALUES = {"attributeAdvancedTooltipDebugInfo": False, "logLegacyTagWarnings": "PROD_SHORT",
          "logUntranslatedItemTagWarnings": "DEV_VERBOSE", "maxAdhocChannelLimit": 4096,
          "splitPacketMaxSizeLimitMb": 256}
SEED = (b'attributeAdvancedTooltipDebugInfo = false\nlogLegacyTagWarnings = "PROD_SHORT"\n'
        b'logUntranslatedItemTagWarnings = "DEV_VERBOSE"\nmaxAdhocChannelLimit = 4096\n'
        b'splitPacketMaxSizeLimitMb = 256\n')
CHECKS = (
    "pinned-upstream-verified", "owned-agent-rebuild-matches", "owned-fixtures-compiled",
    "selected-runtime-java-instrument", "two-private-seeds-and-work-files-independent",
    "actual-named-fml-and-neoforge-classes", "actual-common-spec-identity",
    "receipt-absent-before-initial-load", "original-change-before-load-does-not-change-selected-values",
    "actual-initial-five-values-match-seed", "actual-working-path-read",
    "actual-loadedconfig-save-private", "actual-filewatcher-reload-private",
    "initial-receipt-remains-historical", "second-jvm-uses-new-independent-work-copy",
    "unselected-client-and-world-server-routes-unchanged", "game-cwd-config-world-personal-sentinels-unchanged",
    "m1g-agent-coexists", "changed-seed-refused-before-consumption", "duplicate-agent-refused-before-consumption",
)


def _source_hashes():
    paths = [Path(__file__).resolve(), *agent.SOURCES, ROOT / "tools/build_execution_config_agent.py",
             ROOT / "tools/verify_execution_config_agent_source.py", ROOT / "launcher/execution_config_agent.json",
             ROOT / "tools/smoke_execution_mods.py", ROOT / "tools/smoke_neoforge_execution.py",
             ROOT / "tools/smoke_execution_runtime.py", ROOT / "launcher/neoforge_bundle.json",
             ROOT / "launcher/execution_java.py", ROOT / "launcher/execution_java_windows.json",
             ROOT / "launcher/execution_mod_route.py", ROOT / "launcher/execution_mods.py",
             ROOT / "launcher/execution_revision.py", ROOT / "launcher/execution_lifecycle.py",
             ROOT / "launcher/game.py", ROOT / "launcher/run_snapshots.py",
             mod_agent.SOURCE, ROOT / "launcher/execution_mod_agent.json"]
    paths += sorted(FIXTURES.rglob("*.java"))
    paths += sorted((ROOT / "java/execution_config_agent/test").rglob("*.java"))
    for name in ("launcher/execution_configs.py", "launcher/execution_config_route.py", "launcher/execution_config_output.py",
                 "launcher/run_manifest.py", "launcher/run_compare.py", "launcher/run_materialize.py",
                 "launcher/sessions.py", "main.py", "launcher/game_runs.py", "launcher/skin_network.py"):
        paths.append(ROOT / name)
    return {path.relative_to(ROOT).as_posix(): _digest(path) for path in paths}


def _upstream(cache):
    from launcher import bundled_loaders

    result = mods._upstream(cache)
    manifest = bundled_loaders.load_manifest()
    row = next(row for row in manifest["files"] if row["path"] == UNIVERSAL)
    source = neo._fetch(row, cache, ROOT / "bundled" / manifest["directory"])
    result["paths"][UNIVERSAL] = source
    result["layer"].append(UNIVERSAL)
    result["evidence"].append({"path": UNIVERSAL, "size": row["size"], "sha1": row["sha1"],
                               "sha256": row["sha256"], "provenance": "neoforge_bundle.json"})
    # FML's real correction/backup path uses this installer-authenticated
    # dependency; M1g's discovery-only fixture did not need to load it.
    extra = next(row for row in result["version"]["libraries"] if row["name"].startswith("commons-io:commons-io:"))
    entry = extra["downloads"]["artifact"]
    locked = next((row for row in manifest["files"] if row["kind"] == "library" and row["path"] == entry["path"]), None)
    source = neo._fetch(locked, cache, ROOT / "bundled" / manifest["directory"]) if locked else mods._profile_fetch(entry, cache)
    result["paths"][entry["path"]] = source
    result["layer"].append(entry["path"])
    result["evidence"].append({"path": entry["path"], "size": entry["size"], "sha1": entry["sha1"],
                               "sha256": _digest(source), "provenance": "neoforge_bundle.json" if locked else "pinned-installer/version.json"})
    return result


def _build_fixture(java, work, upstream):
    named = work / "compile-libraries"
    named.mkdir()
    for name, source in upstream["paths"].items():
        if name.endswith(".jar") and not name.endswith("-installer.jar"):
            shutil.copyfile(source, named / Path(name).name)
    classpath = sorted(named.glob("*.jar"))
    classes = {}
    for kind in ("boot", "probe"):
        classes[kind] = work / (kind + "-classes")
        mods._compile(java, FIXTURES / kind, classes[kind], classpath)
    probe = work / "fixture-jars/probe.jar"
    mods._jar(probe, classes["probe"], module="blockharbor.configfixture.probe")
    return {"boot": classes["boot"], "probe": probe}


def _descriptor(loader, consumer, instance, seed, working, receipt):
    encoded = lambda path: base64.b64encode(str(path).encode("utf-8")).decode("ascii")
    return ("BlockHarborExecutionConfigs/1\nloader=" + encoded(loader) + "\nconsumerJar=" + encoded(consumer)
            + "\nconsumerSHA=" + _digest(consumer) + "\ninstance=" + encoded(instance)
            + "\nseed=" + encoded(seed) + "\nseedSHA=" + _digest(seed)
            + "\nworking=" + encoded(working) + "\nreceipt=" + encoded(receipt) + "\n").encode("ascii")


def _prepare(root, upstream, fixture, instance):
    root.mkdir()
    inputs = root / "inputs"
    for part in ("a", "l", "q", "m", "t"):
        (inputs / part).mkdir(parents=True)
    for name in dict.fromkeys([*upstream["boot"], *upstream["layer"]]):
        target = inputs / "l" / (name if name == UNIVERSAL else Path(name).name)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(upstream["paths"][name], target)
    loader = inputs / "l/loader-4.0.45.jar"
    consumer = inputs / "l" / UNIVERSAL
    shutil.copyfile(agent.ARTIFACT, inputs / "a/config-route.jar")
    shutil.copyfile(mod_agent.ARTIFACT, inputs / "a/mod-route.jar")
    shutil.copyfile(fixture["probe"], inputs / "t/probe.jar")
    seed = inputs / "q/neoforge-common.toml"
    working = root / "config-work/neoforge-common.toml"
    working.parent.mkdir()
    seed.write_bytes(SEED)
    working.write_bytes(SEED)
    receipt = root / "config-route.receipt"
    descriptor = inputs / "a/config-route.conf"
    descriptor.write_bytes(_descriptor(loader, consumer, instance, seed, working, receipt))
    mod_config = inputs / "a/route.conf"
    mod_config.write_bytes(mods._config(inputs / "m", loader, root / "mod-route.receipt"))
    layer = root / "layer.list"
    layer.write_text("".join(str(inputs / "l" / (name if name == UNIVERSAL else Path(name).name)) + "\n" for name in upstream["layer"])
                     + str(inputs / "t/probe.jar") + "\n", encoding="utf-8")
    control = root / "control"
    control.mkdir()
    return {"root": root, "inputs": inputs, "agent": inputs / "a/config-route.jar", "config": descriptor,
            "loader": loader, "consumer": consumer, "seed": seed, "working": working, "receipt": receipt,
            "layer": layer, "control": control, "modConfig": mod_config,
            "boot": [inputs / "l" / Path(name).name for name in upstream["boot"]]}


def _command(java, prepared, fixture, game):
    p = prepared
    return [mods._native_java(java),
            "-javaagent:" + mods._native_under(p["inputs"], p["agent"]) + "=" + mods._agent_option(p["config"]),
            "-javaagent:" + mods._native_under(p["inputs"], p["inputs"] / "a/mod-route.jar") + "=" + mods._agent_option(p["modConfig"]),
            "-DlibraryDirectory=" + mods._native_under(p["inputs"], p["inputs"] / "l"),
            "-p", os.pathsep.join(mods._native_under(p["inputs"], path) for path in p["boot"]),
            "--add-modules", "ALL-MODULE-PATH",
            "--add-opens", "java.base/java.util.jar=cpw.mods.securejarhandler",
            "--add-opens", "java.base/java.lang.invoke=cpw.mods.securejarhandler",
            "--add-exports", "java.base/sun.security.util=cpw.mods.securejarhandler",
            "-cp", mods._native_under(fixture["boot"].parent, fixture["boot"]), "blockharbor.configfixture.boot.ConfigBoot",
            mods._native_under(p["root"], p["layer"]), mods._native_under(p["root"], p["control"]),
            mods._native_under(game.parent, game), mods._native_under(p["root"], p["working"])]


def _receipt(prepared):
    return ("BlockHarborExecutionConfigReceipt/1\npolicy=neoforge-common-initial-v1\nconfig="
            + _digest(prepared["config"]) + "\nseed=" + _digest(prepared["seed"])
            + "\nconsumer=" + _digest(prepared["consumer"]) + "\n").encode("ascii")


def _matches_values(actual, expected):
    return (isinstance(actual, dict) and actual.keys() == expected.keys()
            and all(type(actual[key]) is type(value) and actual[key] == value for key, value in expected.items()))


def _check_result(result, prepared, instance, java):
    if (not _matches_values(result["initialValues"], VALUES)
            or not _matches_values(result["finalValues"], {**VALUES, "splitPacketMaxSizeLimitMb": 768})
            or Path(result["loadedPath"]) != prepared["working"] or not result["specIdentity"]
            or not result["privateSave"] or not result["actualWatcherReload"] or not result["receiptStableAfterReload"]
            or Path(result["clientPath"]) != instance / "config/personal-client.toml"
            or Path(result["serverPath"]) != instance / "saves/world/serverconfig/personal-server.toml"
            or Path(result["game"]) != instance or Path(result["cwd"]) != instance
            or Path(result["config"]) != instance / "config" or Path(result["mods"]) != prepared["inputs"] / "m"
            or result["fmlModule"] != "fml_loader" or result["consumerModule"] != "neoforge"
            or result["fmlClassLoader"] != "MC-BOOTSTRAP"
            or result["productionConsumerPaths"] != [str(prepared["consumer"])]
            or result["productionConsumerModule"] != "neoforge" or result["productionMinecraftSeparate"] is not True
            or not result["fmlOrigin"].startswith("union:") or not result["consumerOrigin"].startswith("union:")
            or neo._jar_uri(result["fmlOrigin"]) != prepared["loader"]
            or neo._jar_uri(result["consumerOrigin"]) != prepared["consumer"]):
        raise ValueError("Actual FML selected config behavior differs from the contract")
    if (Path(result["processCommand"]).resolve(strict=True) != Path(java).resolve(strict=True)
            or Path(result["javaHome"]).resolve(strict=True) != Path(java).resolve(strict=True).parent.parent):
        raise ValueError("Fixture did not execute the selected JVM image")
    if (prepared["receipt"].read_bytes() != _receipt(prepared) or prepared["seed"].read_bytes() != SEED
            or result["receiptSha256"] != _digest(prepared["receipt"])):
        raise ValueError("Initial receipt or immutable seed changed")
    mod_lines = prepared["modConfig"].read_bytes().splitlines()
    if (prepared["root"] / "mod-route.receipt").read_bytes() != b"BlockHarborExecutionModsReceipt/1\n" + mod_lines[1] + b"\n" + mod_lines[2] + b"\n":
        raise ValueError("M1g companion route did not prove its private directory")


def _complete(report):
    if (report.get("status") != "passed" or len(report.get("runs", [])) != 2
            or any(row.get("exitCode") != 0 for row in report.get("runs", []))
            or [row.get("name") for row in report.get("checks", [])] != list(CHECKS)
            or any(row.get("status") != "passed" for row in report["checks"])):
        raise ValueError("Selected config acceptance is missing mandatory evidence")
    refusals = report.get("refusals", [])
    if (len(refusals) != 2 or {row.get("case") for row in refusals} != {"changed-seed", "duplicate-agent"}
            or any(row.get("exitCode") != 86 or row.get("receiptWritten") is not False
                   or row.get("consumerStarted") is not False for row in refusals)):
        raise ValueError("Selected config acceptance is missing refusal evidence")


def verify(java, output, artifact_cache, runtime_java=None, runtime_artifact_cache=None):
    output, artifact_cache = Path(output), Path(artifact_cache)
    output.parent.mkdir(parents=True, exist_ok=True)
    report = {"schema": 1, "status": "failed", "sourceCommit": os.environ.get("GITHUB_SHA"), "platform": sys.platform,
              "runtime": neo.RUNTIME, "checks": [], "runs": [], "refusals": [], "minecraftLaunched": False,
              "policy": "neoforge-common-initial-v1", "settingsImmutableDuringRun": False,
              "coverage": "Actual pinned COMMON spec and FML/NightConfig read/save/watch; owned ModContainer with no event bus, not Minecraft startup."}
    phase = "jdk"
    children, streams = [], []
    temporary = tempfile.TemporaryDirectory(prefix="bhc-")
    try:
        if not java:
            raise RuntimeError("JDK 21 is required")
        java = str(Path(java).resolve(strict=True))
        report["jdk"] = _run([mods._native_java(java), "-version"])
        report["sourceSha256"] = _source_hashes()
        phase = "native-paths"
        work, native = mods._work_directory(Path(temporary.name).resolve())
        report["nativeTransport"] = {"kind": "checked-ascii-root-aliases" if sys.platform == "win32" else "native-unicode",
                                     "optionsProtocol": "config64/1:", "canonicalPrivateRoot": str(work),
                                     "nativePrivateRoot": str(mods._native_root(work)), **native}
        phase = "upstream"
        upstream = _upstream(artifact_cache)
        report["upstream"] = upstream["evidence"]
        phase = "agent-build"
        built = work / "built-agent.jar"
        metadata = agent.build(mods._native_java(java), built)
        if built.read_bytes() != agent.ARTIFACT.read_bytes():
            raise ValueError("Shipped config agent differs from source rebuild")
        report["agent"] = metadata
        phase = "compile-fixtures"
        fixture = _build_fixture(java, work, upstream)
        phase = "runtime"
        actual_java, runtime = mods._runtime(java, work, runtime_artifact_cache or artifact_cache / "java", runtime_java)
        modules = _run([mods._native_java(actual_java), "--list-modules"])
        if any(name + "@21" not in modules for name in ("java.instrument", "java.management", "jdk.unsupported")):
            raise ValueError("Selected runtime lacks the required Java 21 agent modules")
        report["actualRuntime"] = runtime
        instance = work / "instance"
        sentinels = {"config/personal-client.toml": b"enabled = true\n",
                     "saves/world/serverconfig/personal-server.toml": b"enabled = true\n",
                     "saves/world/level.dat": b"OWNED-WORLD-SENTINEL",
                     "options.txt": b"OWNED-OPTIONS-SENTINEL",
                     "CustomSkinLoader/CustomSkinLoader.json": b'{"enableSkull":false}',
                     "config/quickskin-client.json": b'{"owned":"personal"}'}
        for name, raw in sentinels.items():
            path = instance / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
        source = instance / "config/neoforge-common.toml"
        source.write_bytes(SEED + b"# original slot comment\n")
        prepared = [_prepare(work / ("run-" + str(i)), upstream, fixture, instance) for i in (1, 2)]
        paths = [p[key] for p in prepared for key in ("seed", "working")]
        if any(a.samefile(b) for i, a in enumerate(paths) for b in paths[i + 1:]):
            raise ValueError("Private seed/work copies share an inode")
        for index, p in enumerate(prepared, 1):
            phase = "launch-configs-" + str(index)
            log = output.parent / ("launch-" + str(index) + ".log")
            stream = log.open("wb")
            streams.append(stream)
            command = _command(actual_java, p, fixture, instance)
            child = subprocess.Popen(command, cwd=instance, stdout=stream, stderr=subprocess.STDOUT)
            children.append(child)
            ready = mods._await(child, p["control"] / "ready.json", log)
            if ready != {"registered": True, "receiptBeforeLoad": False} or p["receipt"].exists():
                raise ValueError("Receipt was written before actual config load")
            source.write_bytes(SEED.replace(b" = 256\n", (" = " + str(1024 + index) + "\n").encode()))
            original_after = source.read_bytes()
            (p["control"] / "continue").write_bytes(b"continue\n")
            result = mods._await(child, p["control"] / "result.json", log)
            if child.wait(timeout=30) != 0:
                raise RuntimeError("Config fixture failed: " + log.read_text("utf-8", errors="replace")[-16000:])
            stream.close()
            _check_result(result, p, instance, actual_java)
            if source.read_bytes() != original_after or any((instance / name).read_bytes() != raw for name, raw in sentinels.items()):
                raise ValueError("Private config execution changed original or personal state")
            report["runs"].append({"launch": index, "exitCode": 0, "receiptSha256": _digest(p["receipt"]), **result})
        phase = "refusal-guards"
        for case in ("changed-seed", "duplicate-agent"):
            p = _prepare(work / case, upstream, fixture, instance)
            command = _command(actual_java, p, fixture, instance)
            if case == "changed-seed":
                p["seed"].write_bytes(SEED.replace(b" = 256\n", b" = 257\n"))
            else:
                command.insert(2, command[1])
            result = subprocess.run(command, cwd=instance, capture_output=True, timeout=30)
            stderr = result.stderr.decode("utf-8", errors="replace")
            if (result.returncode != 86 or p["receipt"].exists() or (p["control"] / "ready.json").exists()
                    or "BlockHarbor config route refused (" not in stderr):
                raise ValueError("Unsafe selected config did not stop before consumption: " + stderr[-4000:])
            report["refusals"].append({"case": case, "exitCode": 86, "receiptWritten": False, "consumerStarted": False})
        report["checks"] = [{"name": name, "status": "passed"} for name in CHECKS]
        report["status"] = "passed"
        _complete(report)
        _write_json(output, report)
        print("PASS: 20 selected COMMON config checks, 2 actual FML JVM runs, 2 refusal guards")
        return report
    except BaseException as error:
        report.update({"phase": phase, "errorType": type(error).__name__, "message": str(error), "traceback": traceback.format_exc()})
        _write_json(output, report)
        raise
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=15)
        for stream in streams:
            if not stream.closed:
                stream.close()
        temporary.cleanup()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--java", default=shutil.which("java"))
    parser.add_argument("--runtime-java")
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/execution-configs/report.json")
    parser.add_argument("--artifact-cache", "--cache", type=Path, default=ROOT / "artifacts/execution-configs-inputs")
    parser.add_argument("--runtime-artifact-cache", type=Path, default=ROOT / "artifacts/execution-runtime-inputs/java")
    args = parser.parse_args()
    verify(args.java, args.output, args.artifact_cache, args.runtime_java, args.runtime_artifact_cache)


if __name__ == "__main__":
    main()
