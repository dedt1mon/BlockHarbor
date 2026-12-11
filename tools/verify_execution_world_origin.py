"""Real SecureJarHandler unions against the production world-origin guard.

The driver supplies controlled named modules and ProtectionDomains, and owned
non-executable Minecraft resource bytes. This proves origin/union policy and
native reader/writer interoperability, not Minecraft startup or world loading.
The mandatory execution-world smoke includes this report as a required phase.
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
import time
import warnings
import zipfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from launcher import bundled_loaders, run_world_observation as observations
from tools import build_execution_world_agent as builder, smoke_execution_mods as native
from tools import smoke_neoforge_execution as neo

FIXTURE = ROOT / "tools/fixtures/execution_world_origin/blockharbor/execution/world/bridge/WorldOriginHarness.java"
MAIN = "blockharbor.execution.world.bridge.WorldOriginHarness"
SECURE = "libraries/cpw/mods/securejarhandler/3.0.8/securejarhandler-3.0.8.jar"
ASM = "libraries/org/ow2/asm/asm/9.10.1/asm-9.10.1.jar"
TREE = "libraries/org/ow2/asm/asm-tree/9.10.1/asm-tree-9.10.1.jar"
PRODUCER = "libraries/net/neoforged/neoforge/21.1.267/neoforge-21.1.267-universal.jar"
FML = "libraries/net/neoforged/fancymodloader/loader/4.0.45/loader-4.0.45.jar"
CASES = (
    "production-private-module-layout-accepted", "external-secure-provider-refused",
    "legacy-loader-layout-refused", "wrong-secure-basename-refused",
    "wrong-secure-index-refused", "wrong-secure-bytes-refused",
    "single-producer-union-accepted", "exact-client-union-accepted", "production-primary-is-srg",
    "patched-resource-wins-union-lookup", "wrong-client-module-refused", "wrong-producer-module-refused",
    "plain-file-origin-refused", "unobserved-provider-classes-refused", "wrong-overlay-order-refused",
    "wrong-primary-refused", "missing-union-member-refused", "foreign-same-bytes-member-refused",
    "filtered-resource-fallback-refused", "redirected-original-member-refused", "duplicate-resource-refused",
    "oversized-resource-refused", "single-fml-union-accepted", "wrong-fml-module-refused",
    "plain-fml-file-origin-refused", "foreign-same-bytes-fml-refused", "additional-fml-union-member-refused",
    "unobserved-fml-union-provider-refused", "redirected-fml-member-refused", "legacy-fml-authority-refused",
    "python-reader-atomic-writer-overlap",
)


def _private_input(inputs, name):
    # Match the production execution_neoforge recipe for this boot/module JAR.
    # It is not a loader-generated Maven input and must not use the l/ layout.
    return (inputs / "j/0001/securejarhandler-3.0.8.jar" if name == SECURE
            else inputs / "j/0002/loader-4.0.45.jar" if name == FML
            else inputs / "l" / name.removeprefix("libraries/"))


def _upstream(cache):
    cache = Path(cache)
    manifest = bundled_loaders.load_manifest()
    if manifest is None:
        raise ValueError("Reviewed NeoForge lock is required for the origin contract")
    entries = {"libraries/" + row["path"]: row for row in manifest["files"] if row["kind"] == "library"}
    bundle = ROOT / "bundled" / manifest["directory"]
    paths, evidence = {}, []
    for name in (SECURE, ASM, TREE, PRODUCER, FML):
        row = entries[name]
        paths[name] = neo._fetch(row, cache, bundle)
        evidence.append({"path": name, **{key: row[key] for key in ("url", "size", "sha256", "sha1")}})
    return {"paths": paths, "boot": [SECURE, ASM, TREE], "evidence": evidence}


def _write_jar(path, members):
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, data in members.items():
            archive.writestr(name, data)


def _compile(java, classes, agent, boot):
    command = [str(java), "-m", "jdk.compiler/com.sun.tools.javac.Main", "--release", "21", "-proc:none",
               "-g:none", "-encoding", "UTF-8", "-Xlint:all", "-Werror", "--module-path",
               os.pathsep.join(map(str, boot)), "--add-modules", "ALL-MODULE-PATH",
               "-classpath", str(agent), "-d", str(classes), str(FIXTURE)]
    subprocess.run(command, check=True, timeout=60, capture_output=True, text=True)


def _wait_file(path, process, deadline):
    while not path.is_file():
        if process.poll() is not None:
            raise RuntimeError("Origin contract JVM exited before its reader/writer checkpoint")
        if time.monotonic() >= deadline:
            raise TimeoutError("Origin contract JVM did not reach its reader/writer checkpoint")
        time.sleep(.01)


def verify(java, output, artifact_cache, *, agent_path=None, runtime_java=None):
    output = Path(output).absolute()
    output.parent.mkdir(parents=True, exist_ok=True)
    agent = Path(agent_path if agent_path is not None else builder.ARTIFACT).resolve(strict=True)
    upstream = _upstream(artifact_cache)
    report = {"schema": 1, "status": "failed", "sourceCommit": os.environ.get("GITHUB_SHA"),
              "scope": "Real SecureJarHandler 3.0.8 union filesystem and production OriginGuard; controlled named modules, ProtectionDomains and non-executable Minecraft resource fixtures",
              "minecraft": "NOT_RUN", "upstream": upstream["evidence"],
              "runtimeKind": "supplied-private-image" if runtime_java is not None else "compiler-jdk",
              "agentSha256": hashlib.sha256(agent.read_bytes()).hexdigest(),
              "fixtureSha256": hashlib.sha256(FIXTURE.read_bytes()).hexdigest(),
              "helperSha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    log = output.parent / "origin-jvm.log"
    try:
        with tempfile.TemporaryDirectory(prefix="world-origin-", dir=output.parent) as temporary:
            work = Path(temporary).resolve()
            data = work / "lease"
            inputs = data / "inputs"
            for name, source in upstream["paths"].items():
                target = _private_input(inputs, name)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
            boot = [_private_input(inputs, name) for name in upstream["boot"]]
            classes = work / "classes"
            classes.mkdir()
            _compile(java, classes, agent, boot)
            harness = work / "origin-harness.jar"
            members = {path.relative_to(classes).as_posix(): path.read_bytes() for path in classes.rglob("*.class")}
            members["META-INF/MANIFEST.MF"] = ("Manifest-Version: 1.0\r\nPremain-Class: " + MAIN
                                                + "\r\nCan-Retransform-Classes: false\r\n\r\n").encode("ascii")
            _write_jar(harness, members)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                with zipfile.ZipFile(data / "duplicate-resource.jar", "w") as archive:
                    archive.writestr("net/minecraft/client/Minecraft.class", b"owned-first")
                    archive.writestr("net/minecraft/client/Minecraft.class", b"owned-second")
            _write_jar(data / "oversized-resource.jar", {"net/minecraft/client/Minecraft.class": b"x" * 1025})
            result = work / "result.json"
            secure = _private_input(inputs, SECURE)
            options = base64.b64encode(str(secure).encode("utf-8")).decode("ascii")
            command = [native._native_java(runtime_java or java), "-javaagent:" + native._native_under(work, harness) + "=" + options,
                       "--module-path", os.pathsep.join(native._native_under(work, path) for path in boot),
                       "--add-modules", "ALL-MODULE-PATH",
                       "--add-opens", "java.base/java.util.jar=cpw.mods.securejarhandler",
                       "--add-opens", "java.base/java.lang.invoke=cpw.mods.securejarhandler",
                       "--add-exports", "java.base/sun.security.util=cpw.mods.securejarhandler",
                       "-cp", os.pathsep.join((native._native_under(work, harness), str(agent))), MAIN,
                       native._native_under(work, data), native._native_under(work, result)]
            with log.open("w", encoding="utf-8") as stream:
                process = subprocess.Popen(command, stdout=stream, stderr=subprocess.STDOUT)
                try:
                    _wait_file(data / "overlap-ready", process, time.monotonic() + 20)
                    path = data / "world-observation.json"
                    held_for = .1
                    with observations._report_reader(path) as reader:
                        before = os.fstat(reader.fileno())
                        (data / "overlap-go").write_text("go", encoding="ascii")
                        time.sleep(held_for)
                        previous = reader.read(4097)
                    if before.st_size > 4096 or json.loads(previous)["sequence"] != 1:
                        raise AssertionError("Shared report handle did not retain the bounded original snapshot")
                    if process.wait(timeout=20) != 0:
                        raise RuntimeError("Production origin/overlap JVM contract failed")
                    actual = json.loads(observations._report_bytes(path, observations._Budget()))
                    if actual["sequence"] != 2 or actual["state"] != "open" or actual["worldSessionId"] != "e" * 32:
                        raise AssertionError("The next atomic report was not readable after overlap")
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait(timeout=5)
            details = json.loads(result.read_text(encoding="ascii"))
            if (details.get("status") != "passed" or details.get("cases") != list(CASES)
                    or details.get("checks") != len(CASES) or details.get("secureClassProofs") != 3
                    or details.get("controlledModulesAndProtectionDomains") is not True
                    or details.get("minecraft") != "NOT_RUN"):
                raise AssertionError("Mandatory production origin/overlap cases are missing")
            report.update(status="passed", details=details,
                          nativeReaderWriterOverlap={"status": "passed", "platform": sys.platform,
                                                     "heldMilliseconds": 100, "initialSequence": 1, "finalSequence": 2,
                                                     "reader": "production-share-delete-snapshot",
                                                     "writer": "production-atomic-report"})
    except Exception as error:
        report["failure"] = type(error).__name__ + ": " + str(error)
        if isinstance(error, subprocess.CalledProcessError):
            report["compilerOutput"] = ((error.stdout or "") + (error.stderr or ""))[-16000:]
        if log.exists():
            report["jvmOutput"] = log.read_text("utf-8", errors="replace")[-16000:]
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        raise
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("PASS: " + str(len(CASES)) + " production world-origin and reader/writer contracts")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--java", default=shutil.which("java"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--artifact-cache", type=Path, default=ROOT / "artifacts/execution-world-inputs")
    args = parser.parse_args()
    if not args.java:
        parser.error("A full JDK 21 is required")
    verify(args.java, args.output, args.artifact_cache)


if __name__ == "__main__":
    main()
