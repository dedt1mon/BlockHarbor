"""Exercise the exact released KubeJS source consumer and Rhino interpreter.

Original released classes run in an authenticated SecureJarHandler layer, with
Minecraft classes produced by the official NeoForge client processors. The
fixtures construct original ScriptFile/Context objects and execute actual
JavaScript. A second fixture runs stock managers with real ModLauncher, Sponge
Mixins and official NeoForge AT. It uses an explicit isolated FML environment;
stock plugin discovery and live world acceptance are separate unperformed gates.
No upstream binaries are shipped or installed in a user instance.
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

from launcher import execution_script_policy as policy
from tools import build_execution_script_agent as builder
from tools import verify_execution_datapack_consumer as common
from tools.smoke_execution_revision import _digest, _ended, _json, _run, _wait, _write_json

FIXTURE = ROOT / "tools/fixtures/execution_script_consumer/blockharbor/scriptfixture/ScriptConsumerBoot.java"
RELOAD_FIXTURE = FIXTURE.with_name("ScriptReloadProbe.java")
MAIN = "blockharbor.scriptfixture.ScriptConsumerBoot"
KUBEJS = {**policy.KUBEJS, "filename": "kubejs-neoforge-2101.7.2-build.381.jar",
          "version": "2101.7.2-build.381", "versionId": "GDXCpKlp", "projectId": "umyGl7zF",
          "url": "https://cdn.modrinth.com/data/umyGl7zF/versions/GDXCpKlp/kubejs-neoforge-2101.7.2-build.381.jar",
          "metadataUrl": "https://api.modrinth.com/v2/version/GDXCpKlp"}
RHINO = {**policy.RHINO, "filename": "rhino-2101.2.7-build.81.jar",
         "version": "2101.2.7-build.81", "versionId": "ZdLtebKH", "projectId": "sk9knFPE",
         "url": "https://cdn.modrinth.com/data/sk9knFPE/versions/ZdLtebKH/rhino-2101.2.7-build.81.jar",
         "metadataUrl": "https://api.modrinth.com/v2/version/ZdLtebKH"}
SOURCE = "kubejs/startup_scripts/selected.js"
CHECKS = (
    "authenticated-official-client-processing", "exact-released-kubejs-and-rhino-bytes",
    "original-scriptfile-constructor", "actual-original-filtering-and-skipLoading",
    "genuine-rhino-compilation-and-evaluation", "new-scriptfile-after-original-replacement",
    "new-scriptfile-after-original-deletion", "two-private-runs-independent",
    "launcher-helpers-exited-before-delayed-reads", "unselected-source-passthrough",
    "direct-constructor-hook-spoof-refused", "corrupt-private-source-refused-before-consumer",
    "same-bytes-foreign-engine-refused", "genuine-engine-wrong-module-refused", "duplicate-agent-refused",
    "actual-modlauncher-sponge-and-neoforge-at", "actual-startup-client-server-manager-reloads",
    "independent-scope-generations-and-stable-accepted-digests", "original-skip-directive-observed",
    "unselected-discovery-keeps-partial", "original-compile-error-keeps-partial", "actual-unload-revokes-script-generation",
    "genuine-resource-constructor-attaches-identical-captured-server-manager", "exact-world-definition-authority-remains-enabled",
)


def _prepare(work, upstream, engines, agent, instance, slot, marker):
    profile, run = "a" * 32, format(slot + 11, "x") * 32
    root = work / "execution-revisions" / f"{profile}.{slot}.{run}.{'d' * 16}"
    inputs = root / "inputs"
    mapped = {}
    for index, name in enumerate(common.BOOT, 1):
        mapped[name] = common._copy(upstream["paths"][name], inputs / f"j/{index:04d}" / Path(name).name)
    mapped[common.MODLAUNCHER] = common._copy(upstream["paths"][common.MODLAUNCHER], inputs / "j/0011" / Path(common.MODLAUNCHER).name)
    for index, name in enumerate(common.LAYER, 20):
        if name not in mapped:
            mapped[name] = common._copy(upstream["paths"][name], inputs / f"j/{index:04d}" / Path(name).name)
    for name in (common.UNIVERSAL, common.SRG, common.EXTRA, common.PATCHED):
        common._copy(upstream["paths"][name], inputs / "l" / name)
    for name, path in engines.items():
        common._copy(path, inputs / "m" / name)
    owned_agent = common._copy(agent, inputs / "a/script-route.jar")
    private = inputs / "s/0000.script"
    private.parent.mkdir(parents=True)
    text = "var marker = '" + marker + "';"
    # Original KubeJS strips comment/import/blank lines itself. The owned route
    # supplies raw bytes; it does not implement a competing preprocessor.
    private.write_bytes(("// priority: 12\n\n// owned marker\n" + text + "\n").encode("utf-8"))
    encode = lambda value: base64.b64encode(str(value).encode("utf-8")).decode("ascii")
    lines = ["BlockHarborSelectedScriptRoute/1", "run=" + run, "profile=" + profile,
             "slot=" + str(slot), "snapshot=" + hashlib.sha256(marker.encode()).hexdigest(), "nonce=" + "f" * 32,
             "instance=" + encode(instance), "producer=" + encode(inputs / "m" / KUBEJS["filename"]),
             "dependency=" + encode(inputs / "m" / RHINO["filename"]), "secure=" + encode(mapped[common.SECURE]),
             "modlauncher=" + encode(mapped[common.MODLAUNCHER]), "world=-", "world-sha256=-", "unsupported=0", "count=1",
             "script=" + encode(SOURCE) + "|" + str(private.stat().st_size) + "|" + _digest(private)]
    config = inputs / "a/script-route.conf"
    config.write_bytes(("\n".join(lines) + "\n").encode("ascii"))
    (root / "layer.list").write_text("".join(mapped[name].relative_to(inputs).as_posix() + "\n" for name in common.LAYER), encoding="utf-8")
    (root / "source.path").write_text(str(instance / SOURCE), encoding="utf-8")
    (root / "expected.txt").write_bytes(("\n\n\n" + text).encode("ascii"))
    (root / "marker.txt").write_bytes(marker.encode("ascii"))
    (root / "nested.list").write_text("".join("m/" + name + "\n" for name in engines if name not in {KUBEJS["filename"], RHINO["filename"]}), encoding="ascii")
    return {"root": root, "inputs": inputs, "agent": owned_agent, "private": private, "config": config,
            "boot": [mapped[name] for name in common.BOOT], "result": root / "result.json"}


def _compile(java, work, prepared):
    classes = work / "fixture-classes"
    classes.mkdir()
    _run([java, "-m", "jdk.compiler/com.sun.tools.javac.Main", "--release", "21", "-proc:none", "-g:none",
          "-encoding", "UTF-8", "-Xlint:all", "-Werror", "--module-path", os.pathsep.join(map(str, prepared["boot"])),
          "--add-modules", "ALL-MODULE-PATH", "-d", classes, FIXTURE], timeout=60)
    return classes


def _command(java, work, prepared, classes, mode="wait"):
    command = common._command(java, work, prepared, classes, mode)
    command[command.index(common.MAIN)] = MAIN
    return command


def _negative(java, work, prepared, classes, output, case, *, duplicate=False):
    markers = {"resultPresent": prepared["result"],
               "receiptPresent": prepared["root"] / "script-route.receipt.json",
               "proofPresent": prepared["root"] / "negative-proof.json",
               "consumerReached": prepared["root"] / "consumer-provider-attempt",
               "temporaryReceiptPresent": prepared["root"] / "script-route.receipt.json.tmp"}
    presence = lambda: {key: os.path.lexists(path) for key, path in markers.items()}
    before = presence()
    log = output.parent / (case + ".log")
    log_captured, launch_attempted, exit_code = False, False, None
    try:
        if any(before.values()):
            raise AssertionError("Negative script consumer lease contains stale output")
        command = _command(java, work, prepared, classes, "once" if duplicate or case == "corrupt-private" else case)
        if duplicate:
            command.insert(2, command[1])
        with log.open("w", encoding="utf-8") as stream:
            log_captured = True
            launch_attempted = True
            result = subprocess.run(command, cwd=prepared["root"], stdout=stream, stderr=subprocess.STDOUT, timeout=45)
            exit_code = result.returncode
        if exit_code == 0 or os.path.lexists(prepared["result"]):
            raise AssertionError("Invalid script consumer was accepted: " + case)
        if case in {"duplicate-agent", "corrupt-private"} and os.path.lexists(markers["consumerReached"]):
            raise AssertionError("Invalid private input reached the genuine script consumer")
        if case in {"foreign-provider", "wrong-module"}:
            proof = _json(markers["proofPresent"])
            if not isinstance(proof, dict) or set(proof) != {"originRejected"} or proof["originRejected"] is not True:
                raise AssertionError("Missing authenticated wrong-origin refusal evidence")
        return {"case": case, "refused": True, "exitCode": exit_code}
    except Exception as error:
        diagnostics = {"case": case, "exitCode": exit_code, "launchAttempted": launch_attempted,
                       "before": before, "after": presence(), "logCaptured": log_captured,
                       "logSize": None, "logSha256": None, "logTailBytes": 0, "logTail": ""}
        if log_captured:
            try:
                digest, size = hashlib.sha256(), 0
                with log.open("rb") as stream:
                    for block in iter(lambda: stream.read(65536), b""):
                        size += len(block)
                        digest.update(block)
                    stream.seek(max(0, size - 16384))
                    tail = stream.read(16384)
                diagnostics.update(logSize=size, logSha256=digest.hexdigest(), logTailBytes=len(tail),
                                   logTail=tail.decode("utf-8", errors="replace"))
            except OSError as log_error:
                diagnostics["logReadError"] = type(log_error).__name__
        raise AssertionError("Negative script consumer failed: " + type(error).__name__ + ": " + str(error)
                             + "\nnegativeDiagnostic=" + json.dumps(diagnostics, ensure_ascii=False)) from error


def _negative_cases(java, work, upstream, engines, agent, instance, classes, output):
    refusals = []
    for index, case in enumerate(("corrupt-private", "foreign-provider", "wrong-module", "duplicate-agent")):
        # A terminated JVM can leave its daemon heartbeat's temporary receipt.
        # Each case owns a fresh lease; retain earlier remnants for diagnosis.
        # Keep the added segment short enough for the pinned Windows inputs.
        casework = work / ("n" + str(index))
        casework.mkdir()
        prepared = _prepare(casework, upstream, engines, agent, instance, 2, "M1Q-A")
        if case == "corrupt-private":
            prepared["private"].write_bytes(b"var corrupt = true;")
        elif case == "foreign-provider":
            common._copy(engines[KUBEJS["filename"]], prepared["root"] / "foreign-KubeJS.jar")
        refusals.append(_negative(java, work, prepared, classes, output, case, duplicate=case == "duplicate-agent"))
    return refusals


def _reload_consumers(java, runtime_java, work, upstream, engines, agent, output):
    from launcher import execution_world_route
    from tools import verify_execution_resource_reload as resources
    from tools import verify_execution_datapack_discovery as discovery
    from tools import build_execution_world_agent as world_builder
    from tools import build_execution_datapack_agent as datapack_builder

    owned = work / "reload"
    owned.mkdir()
    fixtures = resources._compile(java, owned, upstream)
    modulepath = os.pathsep.join(str(owned / "compiler-inputs" / name) for name in discovery.BOOT_NAMES)
    classes = owned / "script-probe-classes"
    classes.mkdir()
    _run([java, "-m", "jdk.compiler/com.sun.tools.javac.Main", "--release", "21", "-proc:none", "-g:none", "-encoding", "UTF-8",
          "-Xlint:all,-requires-automatic", "-Werror", "--module-path", modulepath, "--add-modules", "ALL-MODULE-PATH",
          "-d", classes, RELOAD_FIXTURE], timeout=60)
    fixtures["probe"] = discovery._jar(classes, owned / "script-probe.jar")
    agents = {"world": world_builder.ARTIFACT, "datapack": datapack_builder.ARTIFACT}
    result = []
    for slot, errors in ((3, False), (4, True)):
        instance = owned / ("errors-instance" if errors else "source-instance")
        instance.mkdir()
        prepared = resources._prepare(owned, upstream, agents, fixtures, instance, slot)
        prepared["generalResources"] = True
        game = [line for line in prepared["game"].read_text("utf-8").splitlines() if not line.startswith(("paxi|", "yungsapi|"))]
        for name, origin in engines.items():
            target = common._copy(origin, prepared["inputs"] / "m" / name)
            module = "kubejs" if name == KUBEJS["filename"] else "rhino" if name == RHINO["filename"] else "-"
            game.append(module + "|" + str(target))
        prepared["game"].write_bytes(("\n".join(game) + "\n").encode("utf-8"))
        with zipfile.ZipFile(upstream["paths"][common.UNIVERSAL]) as archive:
            extras = archive.read("META-INF/jarjar/mixinextras-neoforge-0.5.5.jar")
        extra_path = prepared["inputs"] / "j/9004/mixinextras-neoforge-0.5.5.jar"
        extra_path.parent.mkdir()
        extra_path.write_bytes(extras)
        lines = prepared["worldConfig"].read_text("ascii").splitlines()
        lines[15:17] = ["datapackAgentSHA=none", "datapackConfigSHA=none"]
        source_rows = [{"path": path.relative_to(prepared["inputs"]).as_posix(), "size": path.stat().st_size, "sha256": _digest(path)}
                       for path in prepared["inputs"].rglob("*.jar")]
        source_path = prepared["inputs"] / execution_world_route.SOURCES
        source_path.write_bytes(execution_world_route._source_authority(source_rows))
        lines[-1] = "resourceSourcesSHA=" + _digest(source_path)
        prepared["worldConfig"].write_bytes(("\n".join(lines) + "\n").encode("ascii"))
        script_agent = common._copy(agent, prepared["inputs"] / "a/script-route.jar")
        scripts = {f"kubejs/{scope}_scripts/selected.js": (f"var accepted_{scope} = 'PRIVATE {scope}';\n").encode()
                   for scope in policy.SCOPES}
        scripts["kubejs/client_scripts/ignored.js"] = b"// ignored: true\nthrow new Error('IGNORED MUST NOT EVALUATE');\n"
        if errors:
            scripts["kubejs/server_scripts/broken.js"] = b"let = ; private INVALID syntax\n"
        encoded = lambda value: base64.b64encode(str(value).encode("utf-8")).decode("ascii")
        binding = prepared["binding"]
        descriptor = ["BlockHarborSelectedScriptRoute/1", "run=" + binding["runId"], "profile=" + binding["profileId"],
                      "slot=" + str(slot), "snapshot=" + binding["snapshotId"], "nonce=" + "f" * 32,
                      "instance=" + encoded(instance), "producer=" + encoded(prepared["inputs"] / "m" / KUBEJS["filename"]),
                      "dependency=" + encoded(prepared["inputs"] / "m" / RHINO["filename"]),
                      "secure=" + encoded(prepared["mapped"][Path(common.SECURE).name]),
                      "modlauncher=" + encoded(prepared["mapped"][Path(common.MODLAUNCHER).name]),
                      "world=" + encoded(prepared["worldAgent"]), "world-sha256=" + _digest(prepared["worldAgent"]),
                      "unsupported=0", "count=" + str(len(scripts))]
        for index, (relative, raw) in enumerate(sorted(scripts.items())):
            private = prepared["inputs"] / f"s/{index:04d}.script"
            private.parent.mkdir(exist_ok=True)
            private.write_bytes(raw)
            original = instance / relative
            original.parent.mkdir(parents=True, exist_ok=True)
            original.write_bytes(b"throw new Error('ORIGINAL MUST NOT EVALUATE');\n")
            descriptor.append("script=" + encoded(relative) + "|" + str(len(raw)) + "|" + hashlib.sha256(raw).hexdigest())
        script_config = prepared["inputs"] / "a/script-route.conf"
        script_config.write_bytes(("\n".join(descriptor) + "\n").encode("ascii"))
        (prepared["root"] / "script-source-list.txt").write_text("\n".join(sorted(scripts)) + "\n", encoding="utf-8")
        command = resources._command(runtime_java, work, prepared, fixtures)
        command[command.index("-cp") + 1] += os.pathsep + common.native._native_under(work, extra_path)
        command = ["-Dtest.harness.callable=blockharbor.scriptfixture.ScriptReloadProbe" if value.startswith("-Dtest.harness.callable=") else value for value in command]
        command.insert(1, "-javaagent:" + common.native._native_under(work, script_agent) + "=v1:" + encoded(script_config))
        command.insert(2, "-Dproof.script.errors=" + str(errors).lower())
        command += ["--mixin.config", "kubejs.mixins.json"]
        log = output.parent / ("reload-errors.log" if errors else "reload-managers.log")
        with log.open("w", encoding="utf-8") as stream:
            finished = subprocess.run(command, cwd=instance, stdout=stream, stderr=subprocess.STDOUT, timeout=180)
        if finished.returncode:
            raise RuntimeError("Original stock script reload failed:\n" + log.read_text("utf-8", errors="replace")[-16000:])
        value = _json(prepared["root"] / "script-reload-result.json")
        first = value["first"]["scopes"]
        if (value.get("status") != "passed" or value.get("actualStockManagers") is not True
                or first["startup"]["status"] != "observed" or first["client"]["status"] != "observed"
                or first["client"]["ignoredCount"] != 1 or first["server"]["status"] != ("partial" if errors else "observed")
                or any(first[name]["generation"] != 1 for name in policy.SCOPES)
                or errors and first["server"]["failedCount"] != 1):
            raise AssertionError("Missing original manager acceptance/compile failure evidence")
        if not errors:
            second = value["replacement"]["scopes"]
            if (any(second[name]["generation"] != 2 or second[name]["status"] != "observed" or second[name]["digest"] != first[name]["digest"] for name in policy.SCOPES)
                    or value["unselected"]["scopes"]["server"]["status"] != "partial"
                    or value["unselected"]["scopes"]["server"]["unknownCount"] < 1
                    or value["unload"]["scopes"]["server"]["status"] != "unavailable"
                    or value.get("genuineResourceConstructorAttachment") is not True
                    or value.get("sameCapturedServerManager") is not True
                    or value["attachment"]["scopes"]["server"]["status"] != "observed"
                    or value["attachment"]["scopes"]["server"]["generation"] != 4):
                raise AssertionError("Source independence, unknown discovery or unload lost its bound generation")
        for snapshot in (value[key] for key in ("first", "replacement", "unselected", "unload", "attachment") if key in value):
            if snapshot["worldBinding"]["status"] != "unavailable":
                raise AssertionError("Script fixture invented live world association")
        result.append(value)
    return {"fixtureSha256": _digest(RELOAD_FIXTURE), "worldAgentSha256": _digest(agents["world"]), "results": result}


def verify(java, output, artifact_cache, runtime_java=None, runtime_artifact_cache=None, *, enforce_bundle=True):
    output = Path(output).absolute()
    output.parent.mkdir(parents=True, exist_ok=True)
    report = {"schema": 1, "status": "failed", "sourceCommit": os.environ.get("GITHUB_SHA"),
              "scope": "Exact KubeJS source routing, stock manager reloads, Rhino evaluation and resource-manager attachment",
              "minecraftLaunched": False, "worldOpened": False, "mixinsBootstrapped": False,
              "stockPluginDiscovery": False, "stockManagerReload": False, "worldAssociationConfirmed": False,
              "productionCaptureExercised": False, "processLeaseExercised": False, "manualDescriptorFixture": True,
              "runtimeCompositionReceipt": "not-provided", "liveWorldAcceptance": "NOT_RUN",
              "fixtureSha256": _digest(FIXTURE), "helperSha256": _digest(Path(__file__)),
              "releaseInputs": [KUBEJS, RHINO]}
    children, temporary = [], None
    try:
        temporary = tempfile.TemporaryDirectory(prefix="bhs-", dir=None if sys.platform == "win32" else output.parent)
        # _runtime places its pinned image beside work. Own that entire parent
        # so previous consumers' images are neither reused nor removed, and
        # both this workspace and its runtime are cleaned up together.
        work = Path(temporary.name).resolve() / "w"
        work.mkdir()
        upstream = common._upstream(java, work, Path(artifact_cache).absolute(), output.parent / "official-client-processors.log")
        report.update({key: upstream[key] for key in ("upstream", "processed", "classes", "installer")})
        engines = {row["filename"]: common._download(row, Path(artifact_cache).absolute()) for row in (KUBEJS, RHINO)}
        nested_evidence = []
        with zipfile.ZipFile(engines[KUBEJS["filename"]]) as archive:
            nested = json.loads(archive.read("META-INF/jarjar/metadata.json"))["jars"]
            for entry in nested:
                member = entry["path"]
                if not member.startswith("META-INF/jarjar/") or len(member.split("/")) != 3 or not member.endswith(".jar"):
                    raise ValueError("Released nested dependency escaped its declared stock folder")
                data = archive.read(member)
                path = work / Path(member).name
                path.write_bytes(data)
                engines[path.name] = path
                nested_evidence.append({"path": member, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
        report["releasedNestedDependencies"] = nested_evidence
        built = work / "script-route.jar"
        metadata = builder.build(java, built)
        if enforce_bundle and (built.read_bytes() != builder.ARTIFACT.read_bytes() or metadata != _json(builder.METADATA)):
            raise AssertionError("Shipped script agent differs from the owned source rebuild")
        report["bundleRebuildVerified"] = enforce_bundle
        report["agentSha256"] = metadata["sha256"]
        actual_java, runtime = common.native._runtime(java, work, Path(runtime_artifact_cache or ROOT / "artifacts/execution-runtime-inputs/java"), runtime_java)
        report["runtime"] = runtime
        report["runtimeVersion"] = _run([common.native._native_java(actual_java), "-version"])
        instance = work / "source-instance"
        source = instance / SOURCE
        source.parent.mkdir(parents=True)
        source.write_bytes(b"var marker = 'ORIGINAL';\n")
        unselected = source.with_name("unselected.js")
        unselected.write_bytes(b"var unselectedMarker = 'UNCHANGED';\n")
        preserved = _digest(unselected)
        runs = [_prepare(work, upstream, engines, built, instance, slot, "M1Q-" + letter) for slot, letter in enumerate(("A", "B"))]
        classes = _compile(java, work, runs[0])
        for index, prepared in enumerate(runs):
            log = output.parent / f"consumer-{index}.log"
            identity_path = prepared["root"] / "identity.json"
            spec = prepared["root"] / "launcher.json"
            _write_json(spec, {"command": _command(actual_java, work, prepared, classes), "log": str(log),
                               "cwd": str(prepared["root"]), "identity": str(identity_path)})
            _run([sys.executable, Path(__file__).resolve(), "--launch-helper", spec], timeout=30)
            identity = _json(identity_path)
            children.append(identity)
            common._checkpoint(prepared, "consumer-ready", identity, log)
        report["windowsPrivateGuards"] = [common._windows_guard(prepared["private"]) for prepared in runs]
        source.write_bytes(b"throw new Error('REPLACED ORIGINAL MUST NOT EVALUATE');\n")
        for prepared in runs:
            (prepared["root"] / "consumer-go").write_text("go", encoding="ascii")
        for index, prepared in enumerate(runs):
            common._checkpoint(prepared, "consumer-reloaded", children[index], output.parent / f"consumer-{index}.log")
        source.unlink()
        for prepared in runs:
            (prepared["root"] / "consumer-deleted").write_text("go", encoding="ascii")
        results = []
        for index, prepared in enumerate(runs):
            _wait(lambda: prepared["result"].is_file() or _ended(children[index]), "Real script consumer did not finish", timeout=60)
            if not prepared["result"].is_file():
                raise RuntimeError((output.parent / f"consumer-{index}.log").read_text("utf-8", errors="replace")[-16000:])
            details = _json(prepared["result"])
            if details.get("status") != "passed" or details.get("selectedReads") != 3 or details.get("evaluations") != 3:
                raise ValueError("Missing genuine source/evaluator evidence")
            _wait(lambda: _ended(children[index]), "Owned script consumer did not exit", timeout=20)
            results.append(details)
        if _digest(unselected) != preserved:
            raise AssertionError("Unselected source changed")
        refusals = _negative_cases(actual_java, work, upstream, engines, built, instance, classes, output)
        reloads = _reload_consumers(java, actual_java, work, upstream, engines, built, output)
        report.update(status="passed", checks=list(CHECKS), consumers=results, refusals=refusals,
                      stockManagerReload=True, mixinsBootstrapped=True, reloads=reloads)
    except Exception as error:
        report["error"] = type(error).__name__ + ": " + str(error)
        raise
    finally:
        try:
            common._stop_children(children)
        finally:
            if temporary is not None:
                temporary.cleanup()
            _write_json(output, report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--java", default=shutil.which("java"))
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/execution-script-consumer/report.json")
    parser.add_argument("--artifact-cache", type=Path, default=ROOT / "artifacts/execution-runtime-inputs/consumer")
    parser.add_argument("--runtime-java")
    parser.add_argument("--runtime-artifact-cache", type=Path)
    parser.add_argument("--launch-helper", type=Path)
    args = parser.parse_args()
    if args.launch_helper:
        common._launch_helper(args.launch_helper)
        return
    if not args.java:
        parser.error("A JDK 21 executable is required")
    verify(args.java, args.output, args.artifact_cache, args.runtime_java, args.runtime_artifact_cache)


if __name__ == "__main__":
    main()
