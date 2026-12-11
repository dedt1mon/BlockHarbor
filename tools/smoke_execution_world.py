"""Real pinned NeoForge producer/origin and explicit synthetic lifecycle checks.

The production agent runs against genuine SecureJarHandler modules and actual
NeoForge event definitions. Empty owned Minecraft signature fixtures supply no
positive game behavior. Full live Minecraft world acceptance is NOT_RUN. Windows
producer processes execute the complete pinned Mojang production Java image.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import traceback
import zipfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from launcher import bundled_loaders
from tools import build_execution_world_agent as agent
from tools import build_execution_config_agent as config_agent
from tools import build_execution_mod_agent as mod_agent
from tools import smoke_execution_configs as configs
from tools import smoke_execution_mods as mods
from tools import smoke_neoforge_execution as neo
from tools import verify_execution_world_origin as origins
from tools.smoke_execution_revision import _digest, _run, _write_json

FIXTURES = ROOT / "tools/fixtures/execution_world"
UNIVERSAL = "net/neoforged/neoforge/21.1.267/neoforge-21.1.267-universal.jar"
CLIENT = "net/neoforged/neoforge/21.1.267/neoforge-21.1.267-client.jar"
SRG = "net/minecraft/client/1.21.1-20240808.144430/client-1.21.1-20240808.144430-srg.jar"
EXTRA = "net/minecraft/client/1.21.1-20240808.144430/client-1.21.1-20240808.144430-extra.jar"
BUS = "net/neoforged/bus/8.0.5/bus-8.0.5.jar"
TYPETOOLS = "net/jodah/typetools/0.6.3/typetools-0.6.3.jar"
FML = "net/neoforged/fancymodloader/loader/4.0.45/loader-4.0.45.jar"
PINS = {
    "net/neoforged/neoforge/client/ClientHooks.class": "a4f8d6145b6e98628a7ccccde23d9e09deb8ad785b627e4c68aa5f05e2bfab46",
    "net/neoforged/neoforge/client/event/ClientTickEvent$Post.class": "3e813322554184f0b128c3c7abced4759bc758ecfdbdf2968d675eb51e78fcf6",
    "net/neoforged/neoforge/client/event/ClientPlayerNetworkEvent$LoggingIn.class": "642835f825b3ec14159139c869a998698b72ff5e1146d2967003eb675e34e08b",
    "net/neoforged/neoforge/client/event/ClientPlayerNetworkEvent$LoggingOut.class": "eb622ec6d03972326a057ebe39eb56e89ed1e4c83622fa4d4cc0001b4293a952",
}
CHECKS = (
    "owned-agent-rebuild-matches", "owned-synthetic-lifecycle-contracts", "pinned-upstream-verified",
    "real-union-origin-contracts", "selected-runtime-java-instrument", "actual-pinned-event-definitions",
    "three-owned-startup-agents-coexist", "original-constructor-behavior-preserved", "wrong-stack-and-background-cannot-refresh",
    "two-independent-process-bindings", "changed-startup-input-nonthrowing-refusal", "game-personal-sentinels-unchanged",
)


def _source_hashes():
    paths = [Path(__file__).resolve(), ROOT / "tools/build_execution_world_agent.py",
             ROOT / "tools/verify_execution_world_agent_source.py", ROOT / "tools/verify_execution_world_origin.py",
             ROOT / "launcher/execution_world_agent.json", ROOT / "launcher/execution_world_route.py",
             ROOT / "launcher/run_world_observation.py", ROOT / "launcher/neoforge_bundle.json",
             ROOT / "launcher/execution_java_windows.json", ROOT / "launcher/execution_revision.py",
             ROOT / "launcher/game.py", ROOT / "launcher/run_snapshots.py", ROOT / "main.py",
             config_agent.METADATA, mod_agent.METADATA, ROOT / "tools/smoke_execution_configs.py", *agent.SOURCES]
    paths += [*FIXTURES.rglob("*.java"), *FIXTURES.rglob("*.md"),
              *(ROOT / "tools/fixtures/execution_world_origin").rglob("*.java"), *agent.HARNESS_SOURCES]
    return {path.relative_to(ROOT).as_posix(): _digest(path) for path in sorted(set(paths))}


def _upstream(cache):
    result = origins._upstream(cache)
    manifest = bundled_loaders.load_manifest()
    bundle = ROOT / "bundled" / manifest["directory"]
    result["layer"] = [BUS, TYPETOOLS]
    for name in [*result["layer"], FML]:
        if "libraries/" + name in result["paths"]:
            continue
        row = next(row for row in manifest["files"] if row["path"] == name)
        result["paths"]["libraries/" + name] = neo._fetch(row, cache, bundle)
        result["evidence"].append({key: row[key] for key in ("path", "size", "sha1", "sha256", "url")})
    installer = next(row for row in manifest["files"] if row["kind"] == "installer")
    source = neo._fetch(installer, cache, bundle)
    result["evidence"].append({key: installer[key] for key in ("path", "size", "sha1", "sha256", "url")})
    with zipfile.ZipFile(source) as archive:
        profile = json.loads(archive.read("version.json"))
    if profile.get("id") != "neoforge-21.1.267" or profile.get("inheritsFrom") != "1.21.1":
        raise ValueError("The pinned installer no longer describes the selected recipe")
    logging = next(row for row in profile["libraries"] if row["name"].startswith("org.apache.logging.log4j:log4j-api:"))
    entry = logging["downloads"]["artifact"]
    source = mods._profile_fetch(entry, cache)
    result["paths"]["libraries/" + entry["path"]] = source
    result["layer"].append(entry["path"])
    result["evidence"].append({"path": entry["path"], "size": entry["size"], "sha1": entry["sha1"],
                               "sha256": _digest(source), "url": entry["url"], "provenance": "pinned-installer/version.json"})
    with zipfile.ZipFile(result["paths"]["libraries/" + UNIVERSAL]) as archive:
        for name, expected in PINS.items():
            if hashlib.sha256(archive.read(name)).hexdigest() != expected:
                raise ValueError("The pinned NeoForge producer class differs from its reviewed bytes")
    return result


def _fixtures(java, work, upstream):
    compile_libs = work / "compile-libraries"
    compile_libs.mkdir()
    for key in upstream["boot"]:
        shutil.copyfile(upstream["paths"][key], compile_libs / Path(key).name)
    boot, link = work / "boot-classes", work / "link-classes"
    mods._compile(java, FIXTURES / "boot", boot, sorted(compile_libs.glob("*.jar")))
    mods._compile(java, FIXTURES / "link", link, [])
    patched, srg, extra = (work / name for name in ("owned-patched.jar", "owned-srg.jar", "owned-extra.jar"))
    mods._jar(patched, link, module="minecraft")
    neo._jar(srg, resources={"owned/base.txt": b"owned non-game base input\n"})
    neo._jar(extra, resources={"owned/extra.txt": b"owned non-game extra input\n"})
    return {"boot": boot, "client": patched, "srg": srg, "extra": extra}


def _prepare(root, index, upstream, fixtures, built, game):
    inputs = root / "inputs"
    (inputs / "a").mkdir(parents=True)
    for name, source in upstream["paths"].items():
        if not name.startswith("libraries/"):
            raise ValueError("Unexpected origin-fixture library path")
        target = origins._private_input(inputs, name)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    for name, source in ((CLIENT, fixtures["client"]), (SRG, fixtures["srg"]), (EXTRA, fixtures["extra"])):
        target = inputs / "l" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    shutil.copyfile(built, inputs / "a/world-observer.jar")
    for companion, name in ((config_agent, "config-route.jar"), (mod_agent, "mod-route.jar")):
        description = json.loads(companion.METADATA.read_text())
        raw = companion.ARTIFACT.read_bytes()
        if len(raw) != description["size"] or hashlib.sha256(raw).hexdigest() != description["sha256"]:
            raise ValueError("A registered startup companion differs from its pinned owned metadata")
        (inputs / "a" / name).write_bytes(raw)
    seed, working = inputs / "q/neoforge-common.toml", root / "config-work/neoforge-common.toml"
    seed.parent.mkdir(); working.parent.mkdir()
    seed.write_bytes(configs.SEED); working.write_bytes(configs.SEED)
    (inputs / "m").mkdir()
    config_route = inputs / "a/config-route.conf"
    fml = origins._private_input(inputs, "libraries/" + FML)
    config_route.write_bytes(configs._descriptor(fml, inputs / "l" / UNIVERSAL,
                                               game, seed, working, root / "config-route.receipt"))
    mod_route = inputs / "a/route.conf"
    mod_route.write_bytes(mods._config(inputs / "m", fml, root / "mod-route.receipt"))
    config, report = inputs / "a/world-observer.conf", root / "world-observation.json"
    encode = lambda path: base64.b64encode(str(path).encode("utf-8")).decode("ascii")
    binding = {"runId": f"{index + 1:032x}", "profileId": "b" * 32, "slot": index,
               "snapshotId": "c" * 64, "nonce": f"{index + 10:064x}"}
    rows = ["BlockHarborExecutionWorld/4", "run=" + binding["runId"], "profile=" + binding["profileId"],
            "slot=" + str(index), "snapshot=" + binding["snapshotId"], "nonce=" + binding["nonce"]]
    for prefix, name in (("producer", UNIVERSAL), ("client", CLIENT), ("clientSrg", SRG), ("clientExtra", EXTRA)):
        path = inputs / "l" / name
        rows += [prefix + "=" + encode(path), prefix + "SHA=" + _digest(path)]
    rows += ["report=" + encode(report), "datapackAgentSHA=none", "datapackConfigSHA=none",
             "fml=" + encode(fml), "fmlSHA=" + _digest(fml)]
    config.write_bytes(("\n".join(rows) + "\n").encode("ascii"))
    (root / "layer.list").write_text("".join(name + "\n" for name in upstream["layer"]), encoding="utf-8")
    return {"root": root, "inputs": inputs, "agent": inputs / "a/world-observer.jar", "config": config,
            "report": report, "binding": binding,
            "configRoute": config_route, "modRoute": mod_route,
            "boot": [origins._private_input(inputs, name) for name in upstream["boot"]]}


def _command(java, prepared, fixtures, result, mode="producer"):
    p = prepared
    agents = ["-javaagent:" + mods._native_under(p["inputs"], p["agent"]) + "=" + mods._agent_option(p["config"])]
    if mode == "producer":
        agents += ["-javaagent:" + mods._native_under(p["inputs"], p["inputs"] / "a/config-route.jar")
                   + "=" + mods._agent_option(p["configRoute"]),
                   "-javaagent:" + mods._native_under(p["inputs"], p["inputs"] / "a/mod-route.jar")
                   + "=" + mods._agent_option(p["modRoute"])]
    return [mods._native_java(java), *agents,
            "-p", os.pathsep.join(mods._native_under(p["inputs"], path) for path in p["boot"]),
            "--add-modules", "ALL-MODULE-PATH", "--add-opens", "java.base/java.util.jar=cpw.mods.securejarhandler",
            "--add-opens", "java.base/java.lang.invoke=cpw.mods.securejarhandler",
            "--add-exports", "java.base/sun.security.util=cpw.mods.securejarhandler",
            "-cp", mods._native_under(fixtures["boot"].parent, fixtures["boot"]),
            "blockharbor.worldfixture.boot.WorldProducerBoot", mods._native_under(p["root"], p["root"]),
            mods._native_under(result.parent, result), mode]


def _completed(report):
    if (report.get("status") != "passed" or report.get("liveWorldAcceptance") != "NOT_RUN"
            or [row.get("name") for row in report.get("checks", [])] != list(CHECKS)
            or any(row.get("status") != "passed" for row in report["checks"])
            or len(report.get("runs", [])) != 2 or any(row.get("exitCode") != 0 for row in report["runs"])
            or any(row.get("reportFormat") != "BlockHarborWorldObservation/4"
                   or row.get("appliedResources") != {"status": "unavailable", "generation": None,
                                                       "selectedInputs": {"status": "unavailable", "indices": None}}
                   or row.get("serverConfig") != {"status": "unavailable", "generation": None, "digest": None}
                   for row in report["runs"])
            or report.get("origin", {}).get("status") != "passed"
            or report["origin"].get("details", {}).get("cases") != list(origins.CASES)
            or report["origin"].get("details", {}).get("checks") != len(origins.CASES)
            or report["origin"].get("details", {}).get("minecraft") != "NOT_RUN"
            or report["origin"].get("nativeReaderWriterOverlap", {}).get("status") != "passed"):
        raise ValueError("World-observer acceptance is missing mandatory scoped evidence")


def _stop_children(children, streams):
    for child, _, _ in children:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=10)
    for stream in streams:
        stream.close()


def verify(java, output, artifact_cache, runtime_java=None, runtime_artifact_cache=None):
    output, artifact_cache = Path(output).resolve(), Path(artifact_cache).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    report = {"schema": 1, "status": "failed", "sourceCommit": os.environ.get("GITHUB_SHA"), "platform": sys.platform,
              "runtime": neo.RUNTIME, "checks": [], "runs": [], "minecraftLaunched": False,
              "liveWorldAcceptance": "NOT_RUN", "positiveLifecycle": "owned-synthetic-state-values",
              "producerScope": "Actual pinned NeoForge definitions and constructor rewrites; owned empty Minecraft link types",
              "sameUserAttestation": False, "postStartupPosixWriteExclusion": False}
    phase, children, streams = "jdk", [], []

    def passed(name, **data):
        report["checks"].append({"name": name, "status": "passed", **data})

    try:
        if not java:
            raise ValueError("JDK 21 is required; an unavailable compiler is not a skipped check")
        java = str(Path(java).resolve(strict=True))
        report["jdk"] = _run([mods._native_java(java), "-version"])
        report["sourceSha256"] = _source_hashes()
        with tempfile.TemporaryDirectory(prefix="bhw-") as temporary, contextlib.ExitStack() as cleanup:
            cleanup.callback(_stop_children, children, streams)
            work, transport = mods._work_directory(Path(temporary).resolve())
            report["nativeTransport"] = transport
            phase = "owned-agent"
            built = work / "built-agent.jar"
            metadata = agent.build(java, built)
            if built.read_bytes() != agent.ARTIFACT.read_bytes() or json.loads(agent.METADATA.read_text()) != metadata:
                raise ValueError("Shipped world-observer bytes or metadata differ from source")
            report["agent"] = metadata
            passed("owned-agent-rebuild-matches", sha256=metadata["sha256"])
            report["ownedContract"] = agent.contract_test(java, built)
            passed("owned-synthetic-lifecycle-contracts", **report["ownedContract"])
            phase = "upstream"
            upstream = _upstream(artifact_cache)
            report["upstream"] = upstream["evidence"]
            passed("pinned-upstream-verified", producerClassSha256=PINS)
            phase = "runtime"
            runtime_java, runtime_proof = mods._runtime(java, work,
                    Path(runtime_artifact_cache or ROOT / "artifacts/execution-runtime-inputs/java"), runtime_java)
            report["javaImage"] = runtime_proof
            report["runtimeVersion"] = _run([mods._native_java(runtime_java), "-version"])
            if not any(line.startswith("java.instrument@21") for line in _run([mods._native_java(runtime_java), "--list-modules"]).splitlines()):
                raise ValueError("Selected Java 21 image has no instrumentation module")
            phase = "origin"
            report["origin"] = origins.verify(java, output.parent / "origin.json", artifact_cache,
                                               agent_path=built, runtime_java=runtime_java)
            passed("real-union-origin-contracts", checks=report["origin"]["details"]["checks"])
            phase = "fixtures"
            fixtures = _fixtures(java, work, upstream)
            passed("selected-runtime-java-instrument", **runtime_proof)
            game = work / "game"
            sentinels = {"options.txt": b"owned personal settings\n", "config/private.txt": b"owned private config\n",
                         "saves/owned-world/level.dat": b"owned world sentinel; not a real save\n"}
            for name, raw in sentinels.items():
                path = game / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(raw)
            phase = "producer-jvms"
            prepared = [_prepare(work / ("launch-" + str(index)), index, upstream, fixtures, built, game) for index in range(2)]
            for index, p in enumerate(prepared):
                result = p["root"] / "producer-result.json"
                log = (output.parent / f"producer-{index}.log").open("wb")
                streams.append(log)
                child = subprocess.Popen(_command(runtime_java, p, fixtures, result), cwd=game,
                                         stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
                children.append((child, p, result))
            for index, (child, p, result) in enumerate(children):
                code = child.wait(timeout=45)
                streams[index].close()
                if code != 0:
                    raise ValueError("Actual NeoForge producer JVM failed: " + (output.parent / f"producer-{index}.log").read_text(errors="replace")[-6000:])
                value = json.loads(result.read_text())
                if (value.get("status") != "passed" or value.get("actualPinnedEventDefinitions") != 3
                        or value.get("rejectedCallbacks") != 7 or value.get("acceptedCallbacks") != 0
                        or value.get("sequence") != 1 or value.get("minecraft") != "NOT_RUN"
                        or value.get("startupAgentOrder") != ["world", "config", "mod"]
                        or value.get("configCompanionActive") is not True or value.get("modCompanionStarted") is not True
                        or value.get("companionConsumerTransitions") != "NOT_RUN"):
                    raise ValueError("Actual producer run is missing caller-guard evidence")
                status = json.loads(p["report"].read_text())
                if (set(status) != {"format", "runId", "profileId", "slot", "snapshotId", "nonce", "pid", "sequence", "state", "worldSessionId", "appliedResources", "serverConfig"}
                        or status["format"] != "BlockHarborWorldObservation/4" or status["pid"] != child.pid
                        or any(status[key] != item for key, item in p["binding"].items())
                        or status["state"] != "unavailable" or status["worldSessionId"] is not None or status["sequence"] != 1
                        or status["appliedResources"] != {"status": "unavailable", "generation": None,
                                                          "selectedInputs": {"status": "unavailable", "indices": None}}
                        or status["serverConfig"] != {"status": "unavailable", "generation": None, "digest": None}):
                    raise ValueError("Private status lost its exact process/run binding or claimed an unobserved world")
                report["runs"].append({**value, "exitCode": code, "pid": child.pid, "slot": status["slot"],
                                       "runId": status["runId"], "reportSize": p["report"].stat().st_size,
                                       "reportFormat": status["format"], "appliedResources": status["appliedResources"],
                                       "serverConfig": status["serverConfig"]})
            passed("actual-pinned-event-definitions", processes=2, definitionsPerProcess=3)
            passed("three-owned-startup-agents-coexist", startupOrder=["world", "config", "mod"],
                   configCompanionActive=True, modCompanionStarted=True, companionConsumerTransitions="NOT_RUN",
                   consumerEvidence="Separate mandatory execution-configs and execution-mods smokes",
                   configAgentSha256=_digest(config_agent.ARTIFACT), modAgentSha256=_digest(mod_agent.ARTIFACT))
            passed("original-constructor-behavior-preserved", nullFieldsPreserved=True)
            passed("wrong-stack-and-background-cannot-refresh", rejectedPerProcess=7, sequence=1)
            if children[0][0].pid == children[1][0].pid or report["runs"][0]["runId"] == report["runs"][1]["runId"]:
                raise ValueError("Two observation leases reused their private process/run identity")
            passed("two-independent-process-bindings", processes=2, sameProfile=True, slots=[0, 1])
            phase = "startup-refusal"
            refused = _prepare(work / "changed-startup", 2, upstream, fixtures, built, game)
            with (refused["inputs"] / "l" / UNIVERSAL).open("ab") as stream:
                stream.write(b"owned changed input")
            result = refused["root"] / "refused-result.json"
            refusal = subprocess.run(_command(runtime_java, refused, fixtures, result, "refused"), cwd=game,
                                     capture_output=True, timeout=30)
            (output.parent / "startup-refusal.log").write_bytes(refusal.stdout + refusal.stderr)
            if refusal.returncode != 0 or not result.is_file() or json.loads(result.read_text()).get("gameContinued") is not True:
                raise ValueError("An unavailable world observer interrupted the original JVM or wrote an untrusted status")
            passed("changed-startup-input-nonthrowing-refusal", exitCode=0, statusWritten=False)
            if any((game / name).read_bytes() != raw for name, raw in sentinels.items()):
                raise ValueError("A fixture personal or world sentinel changed")
            passed("game-personal-sentinels-unchanged", files=len(sentinels))
            report["status"] = "passed"
            _completed(report)
    except Exception as error:
        report["status"] = "failed"
        report["failure"] = {"phase": phase, "type": type(error).__name__, "message": str(error)}
        print(traceback.format_exc(), file=sys.stderr)
    finally:
        _stop_children(children, streams)
        _write_json(output, report)
    print(("PASS" if report["status"] == "passed" else "FAIL") + ": scoped world-observer JVM acceptance; live Minecraft NOT_RUN")
    return report["status"] == "passed"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--java", default=shutil.which("java"), help="JDK 21 compiler")
    parser.add_argument("--runtime-java", help="Actual JVM; Windows requires the pinned Mojang image")
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/execution-world/report.json")
    parser.add_argument("--artifact-cache", type=Path, default=ROOT / "artifacts/execution-world-inputs")
    parser.add_argument("--runtime-artifact-cache", type=Path, default=ROOT / "artifacts/execution-runtime-inputs/java")
    args = parser.parse_args()
    raise SystemExit(0 if verify(args.java, args.output, args.artifact_cache, args.runtime_java, args.runtime_artifact_cache) else 1)


if __name__ == "__main__":
    main()
