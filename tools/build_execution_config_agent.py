"""Build the owned Java 21 selected-config agent without third-party dependencies.

The agent adapts one exact FML binary. Its JAR uses stored ZIP members with
fixed timestamps, ordering and permissions so reproducibility does not depend
on the host zlib version. No upstream Minecraft/FML classes are distributed.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "java/execution_config_agent/src/blockharbor/execution/config/ConfigRouteAgent.java"
SOURCES = tuple(sorted((ROOT / "java/execution_config_agent/src").rglob("*.java")))
HARNESS = ROOT / "java/execution_config_agent/test/blockharbor/execution/config/ConfigRouteHarness.java"
HARNESS_SOURCES = tuple(sorted((ROOT / "java/execution_config_agent/test").rglob("*.java")))
ARTIFACT = ROOT / "bundled/execution/blockharbor-config-route.jar"
METADATA = ROOT / "launcher/execution_config_agent.json"
FORMAT = "BlockHarborExecutionConfigAgent/1"
JAVA_RELEASE = 21
MANIFEST = (b"Manifest-Version: 1.0\r\n"
            b"Premain-Class: blockharbor.execution.config.ConfigRouteAgent\r\n"
            b"Can-Redefine-Classes: false\r\n"
            b"Can-Retransform-Classes: false\r\n"
            b"Implementation-Title: BlockHarbor Execution Configs\r\n"
            b"Implementation-Version: 1.0.0\r\n\r\n")


def compile_sources(java, sources, classes, classpath=None):
    command = [str(java), "-m", "jdk.compiler/com.sun.tools.javac.Main", "--release", str(JAVA_RELEASE),
               "-proc:none", "-g:none", "-encoding", "UTF-8", "-Xlint:all", "-Werror", "-d", str(classes)]
    if classpath is not None:
        command += ["-classpath", str(classpath)]
    subprocess.run(command + [str(source) for source in sources], check=True, timeout=60)


def source_hashes():
    sources = [*SOURCES, ROOT / "tools/build_execution_config_agent.py"]
    if (ROOT / "LICENSE").is_file():
        sources.append(ROOT / "LICENSE")
    return {path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sources}


def build(java, output):
    with tempfile.TemporaryDirectory(prefix="blockharbor-config-agent-") as temporary:
        classes = Path(temporary) / "classes"
        classes.mkdir()
        compile_sources(java, SOURCES, classes)
        members = {path.relative_to(classes).as_posix(): path.read_bytes() for path in classes.rglob("*.class")}
        members["META-INF/MANIFEST.MF"] = MANIFEST
        if (ROOT / "LICENSE").is_file():
            members["META-INF/LICENSE"] = (ROOT / "LICENSE").read_bytes()
        output = Path(output)
        output.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
            for name, data in sorted(members.items()):
                entry = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
                entry.compress_type = zipfile.ZIP_STORED
                entry.create_system = 3
                entry.create_version = entry.extract_version = 20
                entry.external_attr = 0o100644 << 16
                archive.writestr(entry, data)
        data = output.read_bytes()
        return {"format": FORMAT, "javaRelease": JAVA_RELEASE, "file": ARTIFACT.relative_to(ROOT).as_posix(),
                "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                "sha512": hashlib.sha512(data).hexdigest(), "sourceSha256": source_hashes()}


def contract_test(java, artifact):
    """Owned strict descriptor/value/classfile contracts; real FML is separate."""
    import os

    with tempfile.TemporaryDirectory(prefix="blockharbor-config-agent-test-") as temporary:
        classes = Path(temporary) / "classes"
        classes.mkdir()
        compile_sources(java, HARNESS_SOURCES, classes, Path(artifact).resolve())
        classpath = os.pathsep.join((str(classes), str(Path(artifact).resolve())))
        result = subprocess.run([str(java), "-cp", classpath, "blockharbor.execution.config.ConfigRouteHarness",
                                 str(Path(temporary).resolve())], capture_output=True, text=True, timeout=30)
        if result.returncode != 0:
            raise RuntimeError("Owned config-agent contract failed:\n" + (result.stdout + result.stderr)[-8000:])
        details = _contract_result(result.stdout, windows=sys.platform == "win32")
        print(result.stdout.strip())
        return details


def _contract_result(stdout, *, windows):
    match = re.fullmatch(r"PASS: ([0-9]+) owned config-agent contracts; nativeWindowsReadGuard=(passed|not-applicable)"
                        r"; nativeWindowsPublication=(passed|not-applicable)\s*", stdout)
    expected = "passed" if windows else "not-applicable"
    if not match or int(match[1]) != (91 if windows else 81) or match[2] != expected or match[3] != expected:
        raise ValueError("Missing mandatory native config-agent guard/publication evidence")
    return {"checks": int(match[1]), "nativeWindowsReadGuard": match[2], "nativeWindowsPublication": match[3]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--java", default=shutil.which("java"), help="JDK 21 java executable with jdk.compiler")
    parser.add_argument("--output", type=Path, default=ARTIFACT)
    parser.add_argument("--metadata", type=Path, help="Write generated metadata to this path")
    parser.add_argument("--test", action="store_true")
    args = parser.parse_args()
    if not args.java:
        parser.error("A JDK 21 java executable is required")
    metadata = build(args.java, args.output)
    if args.test:
        contract_test(args.java, args.output)
    if args.metadata:
        args.metadata.parent.mkdir(parents=True, exist_ok=True)
        args.metadata.write_text(json.dumps(metadata, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(metadata, indent=2))


if __name__ == "__main__":
    main()
