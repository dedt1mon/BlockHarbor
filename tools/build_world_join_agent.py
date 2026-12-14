"""Reproducibly build the owned Java 21 M4 join adapter; no upstream classes are shipped."""

from __future__ import annotations

import argparse
import hashlib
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
ARTIFACT = ROOT / "bundled/execution/blockharbor-world-join.jar"
METADATA = ROOT / "launcher/world_join_agent.json"
FORMAT = "BlockHarborWorldJoinAgent/1"
JAVA_RELEASE = 21
MANIFEST = (b"Manifest-Version: 1.0\r\n"
            b"Premain-Class: blockharbor.join.WorldJoinAgent\r\n"
            b"Can-Redefine-Classes: false\r\nCan-Retransform-Classes: false\r\n"
            b"Implementation-Title: BlockHarbor World Join\r\n"
            b"Implementation-Version: 1.0.0\r\n\r\n")
PRODUCER = {"minecraft": "1.21.1", "loader": "neoforge", "loaderVersion": "21.1.267", "e4steamVersion": "0.3.8",
            "e4steamSha256": "74d22467d6dfa34fc78835563c2517b2447bba591fb13fa993a384fe74299580",
            "e4steamSourceCommit": "43bb138fe4deca291ac06e4cbf952ec010717768",
            "runtimeClassSha256": "f023f95d887e041592f51453d31e24648b152041a3e88a14b3cd51520272edaf",
            "identityPolicy": "e4steam-0.3.8-minecraft-session-v1"}


def sources(root=ROOT):
    return tuple(sorted((Path(root) / "java/world_join_agent/src").rglob("*.java")))


def source_hashes(root=ROOT):
    root = Path(root)
    files = [*sources(root), *sorted((root / "java/world_join_agent/test").rglob("*.java")),
             root / "tools/build_world_join_agent.py", root / "tools/verify_world_join_agent.py", root / "tools/verify_room_appearance_agent.py", root / "LICENSE"]
    if any(path.is_symlink() or not path.is_file() for path in files):
        raise ValueError("Missing or redirected join adapter source")
    return {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in files}


def compile_sources(java, inputs, classes, classpath=None):
    command = [str(java), "-m", "jdk.compiler/com.sun.tools.javac.Main", "--release", "21", "-proc:none",
               "-g:none", "-encoding", "UTF-8", "-Xlint:all", "-Werror", "-d", str(classes)]
    if classpath is not None:
        command += ["-classpath", str(classpath)]
    subprocess.run(command + list(map(str, inputs)), check=True, timeout=60)


def build(java, output):
    with tempfile.TemporaryDirectory(prefix="blockharbor-join-build-") as temporary:
        work = Path(temporary).resolve()
        classes = work / "classes"
        classes.mkdir()
        compile_sources(java, sources(), classes)
        members = {path.relative_to(classes).as_posix(): path.read_bytes() for path in classes.rglob("*.class")}
        members.update({"META-INF/MANIFEST.MF": MANIFEST, "META-INF/LICENSE": (ROOT / "LICENSE").read_bytes()})
        output = Path(output)
        output.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
            for name, raw in sorted(members.items()):
                entry = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
                entry.compress_type = zipfile.ZIP_STORED
                entry.create_system = 3
                entry.create_version = entry.extract_version = 20
                entry.external_attr = 0o100644 << 16
                archive.writestr(entry, raw)
        data = output.read_bytes()
        return {"format": FORMAT, "javaRelease": JAVA_RELEASE, "file": ARTIFACT.relative_to(ROOT).as_posix(),
                "size": len(data), "sha256": hashlib.sha256(data).hexdigest(), "sha512": hashlib.sha512(data).hexdigest(),
                "sourceSha256": source_hashes(), "entriesSha256": {name: hashlib.sha256(raw).hexdigest() for name, raw in sorted(members.items())},
                "producer": PRODUCER}


def contract_test(java, artifact):
    with tempfile.TemporaryDirectory(prefix="blockharbor-join-test-") as temporary:
        work = Path(temporary).resolve()
        classes = work / "classes"
        classes.mkdir()
        compile_sources(java, sorted((ROOT / "java/world_join_agent/test").rglob("*.java")), classes, Path(artifact).resolve())
        observer = ROOT / "bundled/execution/blockharbor-world-observer.jar"
        boot = os.pathsep.join((str(classes), str(Path(artifact).resolve()), str(observer.resolve())))
        result = subprocess.run([str(java), "-Xverify:all", "-Xbootclasspath/a:" + boot, "-cp", str(classes),
                                 "blockharbor.join.bridge.WorldJoinHarness", str(work)], capture_output=True, text=True, timeout=30)
        if result.returncode:
            raise RuntimeError("Owned join JVM contract failed:\n" + (result.stdout + result.stderr)[-10000:])
        found = re.fullmatch(r"PASS: ([0-9]+) owned world-join contracts; nativeWindowsIo=(passed|not-applicable)\s*", result.stdout)
        expected_native = "passed" if sys.platform == "win32" else "not-applicable"
        if found is None or int(found[1]) < 90 or found[2] != expected_native:
            raise ValueError("Missing required world-join contracts")
        print(result.stdout.strip())
        return {"checks": int(found[1]), "nativeWindowsIo": found[2], "jvmVerification": "-Xverify:all", "minecraft": "NOT_RUN", "steam": "NOT_RUN"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--java", default=shutil.which("java"))
    parser.add_argument("--output", type=Path, default=ARTIFACT)
    parser.add_argument("--metadata", type=Path)
    parser.add_argument("--test", action="store_true")
    args = parser.parse_args()
    if not args.java:
        parser.error("A full Java 21 JDK is required")
    metadata = build(args.java, args.output)
    if args.test:
        contract_test(args.java, args.output)
    if args.metadata:
        args.metadata.parent.mkdir(parents=True, exist_ok=True)
        args.metadata.write_text(json.dumps(metadata, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: metadata[key] for key in ("format", "size", "sha256")}, indent=2))


if __name__ == "__main__":
    main()
