"""Build and verify the exact optional Vanilla 1.21.1 TCP-world observer.

The owned JVM harness and genuine bytecode/mapping checks do not run GameMain,
Steam, player accounts or graphics. Their scope is recorded independently.
"""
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
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from launcher import tcp_world_launch as launch

ARTIFACT = ROOT / launch.AGENT_SOURCE
METADATA = ROOT / launch.AGENT_METADATA
REPORT_FORMAT = "BlockHarborTcpWorldVerification/1"
MANIFEST = (b"Manifest-Version: 1.0\r\nPremain-Class: blockharbor.tcpworld.TcpWorldAgent\r\n"
            b"Can-Redefine-Classes: false\r\nCan-Retransform-Classes: false\r\n"
            b"Implementation-Title: BlockHarbor Vanilla World Observer\r\n"
            b"Implementation-Version: 1.0.0\r\n\r\n")
MAPPINGS_SHA256 = "140c47931cccc8fc9e4c22d7603e2d714d1a953a146f51ea7397d95c955536ec"
MEMBERS = (
    ("net.minecraft.client.Minecraft", "runTick", "(Z)V", "c", "fgo", 2, "void runTick(boolean)"),
    ("net.minecraft.client.Minecraft", "disconnect", "(Lfod;Z)V", "a", "fgo", 1, "void disconnect(net.minecraft.client.gui.screens.Screen,boolean)"),
    ("net.minecraft.client.Minecraft", "clearClientLevel", "(Lfod;)V", "c", "fgo", 1, "void clearClientLevel(net.minecraft.client.gui.screens.Screen)"),
    ("net.minecraft.client.Minecraft", "destroy", "()V", "n", "fgo", 1, "void destroy()"),
    ("net.minecraft.client.Minecraft", "close", "()V", "close", "fgo", 1, "void close()"),
    ("net.minecraft.client.Minecraft", "getInstance", "()Lfgo;", "Q", "fgo", 9, "net.minecraft.client.Minecraft getInstance()"),
    ("net.minecraft.client.Minecraft", "getSingleplayerServer", "()Lguo;", "V", "fgo", 1, "net.minecraft.client.server.IntegratedServer getSingleplayerServer()"),
    ("net.minecraft.client.server.IntegratedServer", "isPublished", "()Z", "r", "guo", 1, "boolean isPublished()"),
    ("net.minecraft.client.server.IntegratedServer", "getPort", "()I", "R", "guo", 1, "int getPort()"),
    ("net.minecraft.server.MinecraftServer", "isRunning", "()Z", "x", "net/minecraft/server/MinecraftServer", 1, "boolean isRunning()"),
    ("net.minecraft.server.MinecraftServer", "isStopped", "()Z", "ag", "net/minecraft/server/MinecraftServer", 1, "boolean isStopped()"),
    ("net.minecraft.util.thread.BlockableEventLoop", "isSameThread", "()Z", "bx", "bph", 1, "boolean isSameThread()"),
)


def source_hashes(root=ROOT):
    root = Path(root)
    files = [*sorted((root / "java/tcp_world_agent/src").rglob("*.java")),
             *sorted((root / "java/tcp_world_agent/test").rglob("*.java")),
             *sorted((root / "tests").glob("test_tcp_world*.py")),
             root / "launcher/tcp_world_launch.py", root / "launcher/tcp_world_adapter.py",
             root / "launcher/execution_neoforge_indexes.py",
             root / "tools/build_tcp_world_agent.py", root / "tools/verify_tcp_world_agent.py",
             root / "tools/verify_world_join_agent.py", root / "LICENSE"]
    if any(path.is_symlink() or not path.is_file() for path in files):
        raise ValueError("Missing or redirected Vanilla observer source")
    return {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in files}


def compile_sources(java, files, classes, classpath=None):
    command = [str(java), "-m", "jdk.compiler/com.sun.tools.javac.Main", "--release", "21", "-proc:none",
               "-g:none", "-encoding", "UTF-8", "-Xlint:all", "-Werror", "-d", str(classes)]
    if classpath is not None:
        command += ["-classpath", str(classpath)]
    subprocess.run(command + list(map(str, files)), check=True, timeout=60)


def build(java, output):
    with tempfile.TemporaryDirectory(prefix="blockharbor-tcp-world-") as temporary:
        classes = Path(temporary) / "classes"
        classes.mkdir()
        compile_sources(java, sorted((ROOT / "java/tcp_world_agent/src").rglob("*.java")), classes)
        members = {path.relative_to(classes).as_posix(): path.read_bytes() for path in classes.rglob("*.class")}
        members.update({"META-INF/MANIFEST.MF": MANIFEST, "META-INF/LICENSE": (ROOT / "LICENSE").read_bytes()})
        output = Path(output); output.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
            for name, raw in sorted(members.items()):
                item = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
                item.compress_type = zipfile.ZIP_STORED; item.create_system = 3
                item.create_version = item.extract_version = 20; item.external_attr = 0o100644 << 16
                archive.writestr(item, raw)
        raw = output.read_bytes()
        return {"format": launch.AGENT_FORMAT, "javaRelease": 21, "file": launch.AGENT_SOURCE,
                "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest(), "sha512": hashlib.sha512(raw).hexdigest(),
                "sourceSha256": source_hashes(), "entriesSha256": {name: hashlib.sha256(raw).hexdigest() for name, raw in sorted(members.items())},
                "producer": launch.producer()}


def validate_bundle(root=ROOT):
    """Pure packaging guard; this opens neither Steam nor a game/JVM process."""
    root = Path(root)
    value = json.loads((root / launch.AGENT_METADATA).read_text("utf-8"))
    if (set(value) != {"format", "javaRelease", "file", "size", "sha256", "sha512", "sourceSha256", "entriesSha256", "producer"}
            or value["format"] != launch.AGENT_FORMAT or value["javaRelease"] != 21
            or value["file"] != launch.AGENT_SOURCE or value["producer"] != launch.producer()
            or value["sourceSha256"] != source_hashes(root)):
        raise ValueError("Vanilla observer metadata/source binding changed")
    path = root / launch.AGENT_SOURCE
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= launch.MAX_AGENT:
        raise ValueError("Invalid Vanilla observer artifact")
    raw = path.read_bytes()
    if any(value[key] != expected for key, expected in {"size": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
                                                      "sha512": hashlib.sha512(raw).hexdigest()}.items()):
        raise ValueError("Vanilla observer artifact changed")
    with zipfile.ZipFile(path) as archive:
        members = archive.infolist()
        if (not 1 <= len(members) <= 64 or len({row.filename for row in members}) != len(members)
                or sum(row.file_size for row in members) > launch.MAX_AGENT):
            raise ValueError("Invalid Vanilla observer inventory")
        actual = {}
        for row in members:
            if (row.is_dir() or row.flag_bits & 1 or row.file_size > launch.MAX_AGENT
                    or row.filename not in {"META-INF/MANIFEST.MF", "META-INF/LICENSE"}
                    and not re.fullmatch(r"blockharbor/tcpworld/[A-Za-z0-9_/$]+\.class", row.filename)):
                raise ValueError("Unexpected Vanilla observer member")
            data = archive.read(row)
            if row.filename.endswith(".class") and (data[:4] != b"\xca\xfe\xba\xbe" or int.from_bytes(data[6:8], "big") != 65):
                raise ValueError("Vanilla observer is not Java 21")
            actual[row.filename] = hashlib.sha256(data).hexdigest()
        if archive.read("META-INF/MANIFEST.MF") != MANIFEST or actual != value["entriesSha256"]:
            raise ValueError("Vanilla observer member hashes changed")
    return value


def _harness(java, artifact, classes, work):
    compile_sources(java, sorted((ROOT / "java/tcp_world_agent/test").rglob("*.java")), classes, artifact)
    command = [str(java), "-Xverify:all", "-cp", os.pathsep.join((str(classes), str(artifact))),
               "blockharbor.tcpworld.bridge.TcpWorldHarness", str(work)]
    result = subprocess.run(command, capture_output=True, text=True, timeout=30)
    match = re.fullmatch(r"PASS: ([0-9]+) Vanilla observer contracts; nativeWindowsIo=(passed|not-applicable); minecraft=NOT_RUN; steam=NOT_RUN\s*", result.stdout)
    if result.returncode or match is None or int(match[1]) != 46:
        raise RuntimeError("Vanilla observer contracts failed: " + (result.stdout + result.stderr)[-5000:])
    if match[2] != ("passed" if sys.platform == "win32" else "not-applicable"):
        raise ValueError("Native Windows IO was not confirmed")
    return {"checks": int(match[1]), "nativeWindowsIo": match[2], "jvmVerification": "-Xverify:all",
            "scope": "owned state, synchronous departure/publication race, wrapper verifier and private file contracts",
            "minecraft": "NOT_RUN", "steam": "NOT_RUN"}


def _genuine(java, artifact, classes, work, client, mappings):
    from tools.verify_world_join_agent import ClassFile
    client, mappings = Path(client), Path(mappings)
    raw = client.read_bytes()
    if len(raw) != launch.CLIENT_SIZE or hashlib.sha256(raw).hexdigest() != launch.CLIENT_SHA256:
        raise ValueError("Wrong genuine Vanilla client")
    text = mappings.read_bytes()
    if hashlib.sha256(text).hexdigest() != MAPPINGS_SHA256:
        raise ValueError("Wrong official Vanilla mappings")
    names, blocks, current = {}, {}, None
    for line in text.decode("utf-8").splitlines():
        if line and not line.startswith((" ", "#")):
            current, alias = line.rstrip(":").split(" -> ")
            names[current] = alias.replace(".", "/")
        elif line.startswith("    ") and current is not None:
            blocks.setdefault(current, []).append(line.strip())
    checked = []
    with zipfile.ZipFile(client) as archive:
        for name, digest in launch.CLASS_HASHES.items():
            if hashlib.sha256(archive.read(name + ".class")).hexdigest() != digest:
                raise ValueError("Genuine Vanilla class pin changed")
        for owner, method, descriptor, obfuscated, class_name, flags, spelling in MEMBERS:
            found = []
            for line in blocks[owner]:
                left, right = line.rsplit(" -> ", 1)
                left = re.sub(r"^\d+:\d+:", "", left); left = re.sub(r":\d+(?::\d+)?$", "", left)
                if left == spelling:
                    found.append(right)
            clazz = ClassFile(archive.read(class_name + ".class"))
            if names[owner] != class_name or found != [obfuscated] or clazz.methods[obfuscated, descriptor]["flags"] != flags:
                raise ValueError("Genuine Vanilla member/type mismatch: " + owner + "." + method)
            checked.append({"class": owner, "method": method, "runtimeClass": class_name, "runtimeMethod": obfuscated,
                            "descriptor": descriptor, "classSha256": launch.CLASS_HASHES[class_name]})
        for field, runtime_field, descriptor, spelling in (
                ("level", "r", "Lfzf;", "net.minecraft.client.multiplayer.ClientLevel level"),
                ("screen", "y", "Lfod;", "net.minecraft.client.gui.screens.Screen screen")):
            matches = [line.rsplit(" -> ", 1)[1] for line in blocks["net.minecraft.client.Minecraft"] if line.startswith(spelling + " -> ")]
            clazz = ClassFile(archive.read("fgo.class"))
            if matches != [runtime_field] or clazz.fields[runtime_field, descriptor]["flags"] != 1:
                raise ValueError("Genuine Vanilla world/menu field changed")
            checked.append({"class": "net.minecraft.client.Minecraft", "field": field, "runtimeClass": "fgo", "runtimeField": runtime_field,
                            "descriptor": descriptor, "classSha256": launch.CLASS_HASHES["fgo"]})
        if names["net.minecraft.client.gui.screens.TitleScreen"] != "fof" or names["net.minecraft.client.multiplayer.ClientLevel"] != "fzf":
            raise ValueError("Genuine Vanilla menu/world class mapping changed")
        original = ClassFile(archive.read("fgo.class"))
    patched_path = work / "Minecraft.class"
    result = subprocess.run([str(java), "-Xverify:all", "-cp", os.pathsep.join((str(classes), str(artifact))),
                             "blockharbor.tcpworld.bridge.TcpWorldHarness", "patch", str(client), str(patched_path)],
                            capture_output=True, text=True, timeout=30)
    if result.returncode or result.stdout.strip() != "PASS: exact genuine Vanilla client patched":
        raise ValueError("Genuine Vanilla transformation failed: " + (result.stdout + result.stderr)[-4000:])
    patched = ClassFile(patched_path.read_bytes())
    if original.fields != patched.fields or original.attributes != patched.attributes or original.flags != patched.flags:
        raise ValueError("Vanilla fields or class attributes changed")
    targets = {("c", "(Z)V"): (0, "frame"), ("a", "(Lfod;Z)V"): (1, "depart"),
               ("c", "(Lfod;)V"): (2, "depart"), ("n", "()V"): (3, "depart"), ("close", "()V"): (4, "depart")}
    if len(patched.methods) != len(original.methods) + len(targets):
        raise ValueError("Unexpected Vanilla method inventory")
    for key, member in original.methods.items():
        if key not in targets:
            if patched.methods[key] != member:
                raise ValueError("Untargeted Vanilla method changed")
            continue
        selection, callback = targets[key]
        renamed = ("blockharbor$original$" + key[0] + "$" + str(selection), key[1])
        if patched.methods[renamed]["attrs"] != member["attrs"] or patched.methods[renamed]["flags"] != 2:
            raise ValueError("Original Vanilla Code attribute was changed")
        calls = [call for _, call in patched.calls(key)]
        if calls != [("blockharbor/tcpworld/bridge/TcpWorldBridge", callback, "(Ljava/lang/Object;)V"),
                     ("fgo", renamed[0], renamed[1])]:
            raise ValueError("Vanilla callback/original call order changed")
    return {"status": "passed", "clientSha256": launch.CLIENT_SHA256, "mappingsSha256": MAPPINGS_SHA256,
            "classPins": len(launch.CLASS_HASHES), "members": checked, "wrappers": len(targets),
            "preservedMethods": len(original.methods), "patchedClassSha256": hashlib.sha256(patched_path.read_bytes()).hexdigest(),
            "scope": "exact published client definitions, Mojang mappings, untouched original method bytecode and wrapper call order",
            "minecraft": "NOT_RUN", "steam": "NOT_RUN", "graphics": "NOT_RUN"}


def verify(java, artifact, *, client=None, mappings=None):
    with tempfile.TemporaryDirectory(prefix="blockharbor-tcp-verify-") as temporary:
        work = Path(temporary).resolve(); classes = work / "classes"; classes.mkdir()
        result = {"format": REPORT_FORMAT, "sourceSha256": source_hashes(),
                  "artifactSha256": hashlib.sha256(Path(artifact).read_bytes()).hexdigest(),
                  "contracts": _harness(java, Path(artifact).resolve(), classes, work / "io"),
                  "minecraft": "NOT_RUN", "steam": "NOT_RUN", "graphics": "NOT_RUN"}
        if client is not None and mappings is not None:
            result["genuine"] = _genuine(java, Path(artifact).resolve(), classes, work, client, mappings)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--java", default=shutil.which("java")); parser.add_argument("--output", type=Path, default=ARTIFACT)
    parser.add_argument("--metadata", type=Path); parser.add_argument("--test", action="store_true")
    parser.add_argument("--client", type=Path); parser.add_argument("--mappings", type=Path); parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if not args.java or (args.client is None) != (args.mappings is None):
        parser.error("A full Java 21 JDK and a matching client/mappings pair are required")
    metadata = build(args.java, args.output)
    if args.metadata:
        args.metadata.parent.mkdir(parents=True, exist_ok=True)
        args.metadata.write_text(json.dumps(metadata, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    if args.test or args.client is not None:
        report = verify(args.java, args.output, client=args.client, mappings=args.mappings)
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(json.dumps(report, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"contracts": report["contracts"], "genuine": {key: value for key, value in report.get("genuine", {}).items() if key != "members"}}, indent=2))
    print(json.dumps({key: metadata[key] for key in ("format", "size", "sha256")}, indent=2))


if __name__ == "__main__":
    main()
