"""Build the owned Java 21 mod-path agent without third-party dependencies.

The agent adapts one exact FML binary. Its JAR uses stored ZIP members with
fixed timestamps, ordering and permissions so reproducibility does not depend
on the host zlib version. No upstream Minecraft/FML classes are distributed.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import zipfile


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "java/execution_mod_agent/src/blockharbor/execution/ModRouteAgent.java"
HARNESS = ROOT / "java/execution_mod_agent/test/blockharbor/execution/ModRouteHarness.java"
GUARD_HARNESS = ROOT / "java/execution_mod_agent/test/blockharbor/execution/ModRouteGuardHarness.java"
ARTIFACT = ROOT / "bundled/execution/blockharbor-mod-route.jar"
METADATA = ROOT / "launcher/execution_mod_agent.json"
FORMAT = "BlockHarborExecutionModAgent/1"
JAVA_RELEASE = 21
MANIFEST = (b"Manifest-Version: 1.0\r\n"
            b"Premain-Class: blockharbor.execution.ModRouteAgent\r\n"
            b"Can-Redefine-Classes: false\r\n"
            b"Can-Retransform-Classes: false\r\n"
            b"Implementation-Title: BlockHarbor Execution Mods\r\n"
            b"Implementation-Version: 1.0.0\r\n\r\n")


def compile_sources(java, sources, classes, classpath=None):
    command = [str(java), "-m", "jdk.compiler/com.sun.tools.javac.Main", "--release", str(JAVA_RELEASE),
               "-proc:none", "-g:none", "-encoding", "UTF-8", "-Xlint:all", "-Werror", "-d", str(classes)]
    if classpath is not None:
        command += ["-classpath", str(classpath)]
    subprocess.run(command + [str(source) for source in sources], check=True, timeout=60)


def source_hashes():
    sources = [SOURCE, ROOT / "tools/build_execution_mod_agent.py"]
    if (ROOT / "LICENSE").is_file():
        sources.append(ROOT / "LICENSE")
    return {path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sources}


def build(java, output):
    with tempfile.TemporaryDirectory(prefix="blockharbor-mod-agent-") as temporary:
        classes = Path(temporary) / "classes"
        classes.mkdir()
        compile_sources(java, [SOURCE], classes)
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
    """Pure classfile/path checks; real FML/union routing has a separate smoke."""
    import os

    with tempfile.TemporaryDirectory(prefix="blockharbor-mod-agent-test-") as temporary:
        classes = Path(temporary) / "classes"
        classes.mkdir()
        compile_sources(java, [HARNESS, GUARD_HARNESS], classes, Path(artifact).resolve())
        classpath = os.pathsep.join((str(classes), str(Path(artifact).resolve())))
        subprocess.run([str(java), "-cp", classpath, "blockharbor.execution.ModRouteHarness",
                        str(Path(temporary).resolve())], check=True, timeout=30)
        late = subprocess.run([str(java), "-cp", classpath, "blockharbor.execution.ModRouteGuardHarness", "late"],
                              capture_output=True, text=True, timeout=30)
        _refused(late, "LATE")


def _refused(result, reason):
    if (result.returncode != 86 or result.stderr.strip() != f"BlockHarbor mod route refused ({reason})."
            or "UNEXPECTED_APPLICATION_CONTINUATION" in result.stdout):
        raise AssertionError(f"Agent guard did not stop at {reason}: code={result.returncode}, "
                             f"stdout={result.stdout!r}, stderr={result.stderr!r}")


def guard_contract_test(java, artifact, loader):
    """Exercise duplicate definitions and already-loaded classes on a real JVM.

    The supplied official loader remains a test input, never a shipped member.
    An independent test-only preload agent makes FMLPaths exist before premain;
    the duplicate-definition case loads it twice without initializing FML.
    """
    loader = Path(loader)
    if hashlib.sha256(loader.read_bytes()).hexdigest() != "8390398e67df23e72d85ed809685be2752c8ec545b7cbb6ad4b70fdc81e4dcd4":
        raise ValueError("Guard fixtures require the exact official FML 4.0.45 JAR")
    with tempfile.TemporaryDirectory(prefix="blockharbor-mod-agent-guards-") as temporary:
        root = Path(temporary).resolve()
        classes = root / "classes"
        classes.mkdir()
        compile_sources(java, [GUARD_HARNESS], classes, Path(artifact).resolve())
        preload = root / "preload.jar"
        with zipfile.ZipFile(preload, "w") as archive:
            archive.writestr("META-INF/MANIFEST.MF", "Manifest-Version: 1.0\r\nPremain-Class: "
                             "blockharbor.execution.ModRouteGuardHarness$EarlyAgent\r\n\r\n")
            for path in sorted(classes.rglob("*.class")):
                archive.write(path, path.relative_to(classes).as_posix())
        for case, reason in (("duplicate", "DUPLICATE"), ("already-loaded", "LATE"),
                             ("duplicate-agent", "DUPLICATE"), ("raw-options", "CONFIG")):
            lease = root / case
            agent_dir = lease / "inputs/a"
            mods = lease / "inputs/m"
            libraries = lease / "inputs/j"
            for directory in (agent_dir, mods, libraries):
                directory.mkdir(parents=True)
            private_agent, private_loader = agent_dir / "mod-route.jar", libraries / "loader-4.0.45.jar"
            shutil.copyfile(artifact, private_agent)
            shutil.copyfile(loader, private_loader)
            config = agent_dir / "route.conf"
            encoded = lambda path: base64.b64encode(str(path).encode("utf-8")).decode("ascii")
            config.write_text("BlockHarborExecutionMods/1\nmods=" + encoded(mods)
                              + "\nloader=" + encoded(private_loader)
                              + "\nreceipt=" + encoded(lease / "mod-route.receipt") + "\n", encoding="ascii", newline="\n")
            agent_option = "-javaagent:" + str(private_agent) + "=config64/1:" + encoded(config)
            if case == "raw-options":
                agent_option = "-javaagent:" + str(private_agent) + "=" + str(config)
            options = [agent_option]
            if case == "already-loaded":
                options.insert(0, "-javaagent:" + str(preload) + "=" + encoded(private_loader))
            elif case == "duplicate-agent":
                options.append(agent_option)
            arguments = ["duplicate", str(private_loader)] if case == "duplicate" else ["must-not-run"]
            result = subprocess.run([str(java), *options, "-cp", str(classes),
                                     "blockharbor.execution.ModRouteGuardHarness", *arguments],
                                    capture_output=True, text=True, timeout=30)
            _refused(result, reason)
            if case == "duplicate" and result.stdout.strip() != "FIRST_TARGET_DEFINED":
                raise AssertionError("Duplicate guard did not follow a successful first target definition")
            if case == "raw-options" and (lease / "mod-route.receipt").exists():
                raise AssertionError("Malformed options must not produce a route receipt")
        print("PASS: duplicate target, already-loaded target, duplicate premain and ASCII options guards")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--java", default=shutil.which("java"), help="JDK 21 java executable with jdk.compiler")
    parser.add_argument("--output", type=Path, default=ARTIFACT)
    parser.add_argument("--metadata", type=Path, help="Write generated metadata to this path")
    parser.add_argument("--test", action="store_true")
    parser.add_argument("--loader", type=Path, help="Exact official FML 4.0.45 JAR for optional JVM guard tests")
    args = parser.parse_args()
    if not args.java:
        parser.error("A JDK 21 java executable is required")
    metadata = build(args.java, args.output)
    if args.test:
        contract_test(args.java, args.output)
        if args.loader:
            guard_contract_test(args.java, args.output, args.loader)
    if args.metadata:
        args.metadata.parent.mkdir(parents=True, exist_ok=True)
        args.metadata.write_text(json.dumps(metadata, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(metadata, indent=2))


if __name__ == "__main__":
    main()
