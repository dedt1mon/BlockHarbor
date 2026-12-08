"""Real-JVM acceptance for the exact NeoForge loader-managed mod directory.

Pinned FML/SecureJarHandler implementations perform early service discovery,
ModsFolderLocator, ordinary ModFile reading and JarJar child discovery. An owned
pipeline records real upstream ModFile instances; this is not full ModDiscoverer,
Minecraft, a hostile-mod sandbox or a complete executable-input freeze.

The JDK compiles owned fixtures. On Windows the actual JVM is the complete pinned
Mojang production image, restored from the preceding runtime gate's object cache.
Unavailable JDKs, downloads, providers or evidence are failures, never skips.
"""

from __future__ import annotations

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
from urllib.request import Request, urlopen
import zipfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import build_execution_mod_agent as agent
from tools import smoke_neoforge_execution as neo
from tools.smoke_execution_revision import _digest, _json, _run, _wait, _write_json

FIXTURES = ROOT / "tools/fixtures/execution_mods"
MOJANG = "https://libraries.minecraft.net/"
TARGET = "net/neoforged/fml/loading/FMLPaths.class"
MOD_VALUE = "ORIGINAL-MOD-BYTES"
NESTED_VALUE = "ORIGINAL-JARJAR-BYTES"
MOD_RESOURCE = "blockharbor/modfixture/payload/value.txt"
NESTED_RESOURCE = "blockharbor/modfixture/nested/value.txt"
SERVICE = "META-INF/services/cpw.mods.modlauncher.api.ITransformationService"
MODFILE = "net.neoforged.fml.loading.moddiscovery.ModFile"
WINDOWS_WORK_NAMES = ("mod-fixture Моды test", "mod-fixture Mód test")
DEPENDENCIES = frozenset({
    "net.neoforged.fancymodloader:loader", "cpw.mods:modlauncher", "net.neoforged:mergetool",
    "net.neoforged:bus", "net.jodah:typetools", "com.electronwill.night-config:core", "com.electronwill.night-config:toml",
    "net.neoforged:JarJarSelector", "net.neoforged:JarJarMetadata", "org.apache.maven:maven-artifact",
    "org.apache.commons:commons-lang3", "com.mojang:logging", "org.slf4j:slf4j-api",
    "org.apache.logging.log4j:log4j-api", "org.apache.logging.log4j:log4j-core",
    "org.apache.logging.log4j:log4j-slf4j2-impl", "com.google.guava:guava",
    "com.google.guava:failureaccess", "com.google.code.gson:gson", "net.sf.jopt-simple:jopt-simple",
})
CHECKS = (
    "pinned-upstream-verified", "owned-agent-rebuild-matches", "owned-fixtures-compiled",
    "selected-runtime-java-instrument", "two-private-mod-copies-independent",
    "actual-fml-union-target-rewritten", "actual-early-service-private-candidate",
    "actual-mods-folder-real-modfiles", "original-mods-replaced-and-deleted-after-start",
    "early-service-loaded-from-private-jar", "delayed-mod-class-and-resource-private",
    "actual-jarjar-private-parent-and-delayed-child", "jarjar-parent-paths-confined",
    "empty-selection-ignores-late-original-mods", "game-config-world-sentinels-unchanged",
    "wrong-loader-refused-before-target", "wrong-class-refused-before-target",
    "wrong-source-refused-before-target", "malformed-config-refused-before-target",
    "duplicate-and-late-agent-refused",
)


def _source_hashes():
    paths = [Path(__file__).resolve(), agent.SOURCE, ROOT / "tools/build_execution_mod_agent.py",
             ROOT / "launcher/execution_mod_agent.json", ROOT / "launcher/neoforge_bundle.json",
             ROOT / "launcher/execution_mods.py", ROOT / "launcher/execution_mod_route.py",
             ROOT / "launcher/execution_mod_libraries.json", ROOT / "tools/verify_execution_mod_libraries.py",
             ROOT / "launcher/execution_revision.py", ROOT / "launcher/execution_neoforge.py",
             ROOT / "launcher/game.py", ROOT / "launcher/execution_lifecycle.py", ROOT / "launcher/run_snapshots.py",
             ROOT / "launcher/execution_java.py", ROOT / "launcher/execution_java_windows.json",
             ROOT / "tools/smoke_neoforge_execution.py", ROOT / "tools/smoke_execution_runtime.py"]
    paths += sorted(FIXTURES.rglob("*.java"))
    paths += sorted((ROOT / "java/execution_mod_agent/test").rglob("*.java"))
    return {path.relative_to(ROOT).as_posix(): _digest(path) for path in paths}


def _profile_bytes(path, entry):
    path = Path(path)
    if path.stat().st_size != entry["size"]:
        raise ValueError("Installer-authenticated runtime library failed size/hash verification: " + entry["path"])
    raw = path.read_bytes()
    if len(raw) != entry["size"] or hashlib.sha1(raw, usedforsecurity=False).hexdigest() != entry["sha1"]:
        raise ValueError("Installer-authenticated runtime library failed size/hash verification: " + entry["path"])
    return raw


def _profile_fetch(entry, cache):
    name = entry.get("path", "")
    if (not isinstance(name, str) or not name or PurePosixPath(name).is_absolute()
            or any(part in {".", ".."} for part in name.split("/")) or "\\" in name
            or entry.get("url") != MOJANG + name or not re.fullmatch(r"[0-9a-f]{40}", entry.get("sha1", ""))
            or type(entry.get("size")) is not int or not 0 < entry["size"] <= 16 * 1024**2):
        raise ValueError("Unsupported installer-authenticated fixture input")
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / ("profile-" + entry["sha1"])
    if target.exists():
        _profile_bytes(target, entry)
        return target
    with urlopen(Request(entry["url"], headers={"User-Agent": "BlockHarbor-owned-acceptance/1"}), timeout=45) as response:
        if response.status != 200 or response.url != entry["url"]:
            raise ValueError("Runtime library left its installer-authenticated official URL")
        raw = response.read(entry["size"] + 1)
    if len(raw) != entry["size"] or hashlib.sha1(raw, usedforsecurity=False).hexdigest() != entry["sha1"]:
        raise ValueError("Downloaded runtime library failed its authenticated size/hash")
    with tempfile.NamedTemporaryFile(dir=cache, prefix="profile-", suffix=".part", delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(raw)
    try:
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def _upstream(cache):
    from launcher import bundled_loaders

    version, boot, paths, evidence = neo._upstream(cache)
    manifest = bundled_loaders.load_manifest()
    locked = {row["path"]: row for row in manifest["files"] if row["kind"] == "library"}
    selected = [row for row in version["libraries"] if ":".join(row["name"].split(":")[:2]) in DEPENDENCIES]
    if {":".join(row["name"].split(":")[:2]) for row in selected} != DEPENDENCIES:
        raise ValueError("Pinned installer lost an expected FML dependency")
    bundle = ROOT / "bundled" / manifest["directory"]

    def fetch(row):
        entry = row["downloads"]["artifact"]
        name = entry["path"]
        source = neo._fetch(locked[name], cache, bundle) if name in locked else _profile_fetch(entry, cache)
        raw = source.read_bytes()
        proof = {"path": name, "size": len(raw), "sha1": hashlib.sha1(raw, usedforsecurity=False).hexdigest(),
                 "sha256": hashlib.sha256(raw).hexdigest(),
                 "provenance": "neoforge_bundle.json" if name in locked else "pinned-installer/version.json"}
        return name, source, proof

    with ThreadPoolExecutor(max_workers=6) as pool:
        for name, source, proof in pool.map(fetch, selected):
            paths[name] = source
            evidence = [row for row in evidence if row["path"] != name]
            evidence.append(proof)
    return {"version": version, "boot": boot, "paths": paths,
            "layer": [row["downloads"]["artifact"]["path"] for row in selected],
            "evidence": sorted(evidence, key=lambda row: row["path"])}


def _compile(java, source, destination, classpath):
    destination.mkdir(parents=True)
    # Upstream bytecode contains optional compile-only JetBrains annotations.
    native_classpath = os.pathsep.join(_native_under(path.parent, path) for path in classpath)
    _run([_native_java(java), "-m", "jdk.compiler/com.sun.tools.javac.Main", "--release", "21", "-proc:none",
          "-g:none", "-encoding", "UTF-8", "-Xlint:all,-classfile", "-Werror", "-d",
          _native_under(destination.parent, destination), "-classpath", native_classpath,
          *(_native_under(source, path) for path in sorted(source.rglob("*.java")))], timeout=60)


def _windows_work_name(parent, codepage):
    if type(codepage) is not int or not 0 < codepage <= 65535:
        raise ValueError("Actual Windows code page is unavailable for Unicode private paths")
    for name in WINDOWS_WORK_NAMES:
        value = str(parent / name)
        try:
            if value.encode("cp" + str(codepage), "strict").decode("cp" + str(codepage), "strict") == value:
                return name
        except (LookupError, UnicodeError):
            pass
    raise ValueError("No supported Unicode private path round-trips through the actual Windows code page")


def _work_directory(parent):
    if sys.platform == "win32":
        from launcher.execution_java import _get_acp

        codepage = _get_acp()
        name = _windows_work_name(parent, codepage)
        proof = {"windowsCodePage": codepage, "physicalPrivatePathAcpRoundTrip": True}
    else:
        name, proof = "Моды test", {}
    work = parent / name
    work.mkdir()
    return work, {**proof, "unicodeWorkName": name}


def _native_root(path):
    from launcher.execution_mod_route import native_root

    canonical = Path(path).resolve(strict=True)
    alias = native_root(canonical)
    if alias is None:
        raise RuntimeError("Required checked ASCII native path alias is unavailable")
    # Never resolve the alias back: Windows Java's native launcher consumes
    # ACP bytes before the VM starts. The helper already proved same identity.
    if sys.platform == "win32" and not str(alias).isascii():
        raise ValueError("Native Windows path alias is not ASCII")
    return Path(alias)


def _native_under(root, path):
    canonical = Path(root).resolve(strict=True)
    relative = Path(path).absolute().relative_to(canonical)
    if any(part in {"", ".", ".."} for part in relative.parts):
        raise ValueError("Native fixture path escaped its owned directory")
    value = str(_native_root(canonical) / relative)
    if sys.platform == "win32" and not value.isascii():
        raise ValueError("Native fixture relative path is not ASCII")
    return value


def _native_java(java):
    executable = Path(java).resolve(strict=True)
    return _native_under(executable.parent.parent, executable)


def _agent_option(config):
    canonical = Path(config).resolve(strict=True)
    return "config64/1:" + base64.b64encode(str(canonical).encode("utf-8")).decode("ascii")


def _jar(path, classes=None, *, resources=None, module, library=False):
    members = {} if classes is None else {p.relative_to(classes).as_posix(): p.read_bytes() for p in classes.rglob("*.class")}
    members.update(resources or {})
    manifest = "Manifest-Version: 1.0\r\nAutomatic-Module-Name: " + module + "\r\n"
    if library:
        manifest += "FMLModType: LIBRARY\r\n"
    members["META-INF/MANIFEST.MF"] = (manifest + "\r\n").encode("ascii")
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, raw in sorted(members.items()):
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, raw)


def _build_fixture(java, work, upstream):
    named = work / "compile-libraries"
    named.mkdir()
    for name, source in upstream["paths"].items():
        if name.endswith(".jar") and not name.endswith("-installer.jar"):
            shutil.copyfile(source, named / Path(name).name)
    classpath = sorted(named.glob("*.jar"))
    classes = {}
    for kind in ("boot", "probe", "service", "payload", "nested"):
        classes[kind] = work / (kind + "-classes")
        _compile(java, FIXTURES / kind, classes[kind], classpath)
    generated = work / "fixture-jars"
    nested = generated / "nested.jar"
    _jar(nested, classes["nested"], module="blockharbor.modfixture.nested",
         resources={NESTED_RESOURCE: (NESTED_VALUE + "\n").encode()})
    metadata = {"jars": [{"identifier": {"group": "blockharbor.owned", "artifact": "nested"},
                          "version": {"range": "[1.0,2.0)", "artifactVersion": "1.0"},
                          "path": "META-INF/jarjar/nested.jar", "isObfuscated": False}]}
    parent = generated / "selected-mod.jar"
    _jar(parent, classes["payload"], module="blockharbor.modfixture.payload", library=True,
         resources={MOD_RESOURCE: (MOD_VALUE + "\n").encode(), "META-INF/jarjar/nested.jar": nested.read_bytes(),
                    "META-INF/jarjar/metadata.json": json.dumps(metadata).encode()})
    service = generated / "early-service.jar"
    _jar(service, classes["service"], module="blockharbor.modfixture.early", library=True,
         resources={SERVICE: b"blockharbor.modfixture.service.EarlyService\n"})
    probe = generated / "probe.jar"
    _jar(probe, classes["probe"], module="blockharbor.modfixture.probe")
    replacement = generated / "replacement.jar"
    with zipfile.ZipFile(parent) as archive:
        replacement_members = {name: archive.read(name) for name in archive.namelist() if name != "META-INF/MANIFEST.MF"}
    replacement_members[MOD_RESOURCE] = b"REPLACED-MOD-BYTES\n"
    _jar(replacement, resources=replacement_members, module="blockharbor.modfixture.payload", library=True)
    if replacement.stat().st_size != parent.stat().st_size or _digest(replacement) == _digest(parent):
        raise ValueError("Original replacement must change bytes without changing file size")
    with zipfile.ZipFile(upstream["paths"][neo.FML]) as archive:
        target = archive.read(TARGET)
    target_path = generated / "FMLPaths.class"
    target_path.write_bytes(target)
    changed = generated / "FMLPaths-changed.class"
    if target.count(b"\x00\x04mods") != 1:
        raise ValueError("Expected pinned target constant is not unique")
    changed.write_bytes(target.replace(b"\x00\x04mods", b"\x00\x04oops"))
    return {"boot": classes["boot"], "probe": probe, "parent": parent, "service": service,
            "replacement": replacement, "target": target_path, "changedTarget": changed}


def _config(mods, loader, receipt):
    encode = lambda path: base64.b64encode(str(path).encode("utf-8")).decode("ascii")
    return ("BlockHarborExecutionMods/1\nmods=" + encode(mods) + "\nloader=" + encode(loader)
            + "\nreceipt=" + encode(receipt) + "\n").encode("ascii")


def _prepare(root, upstream, fixture, agent_path, *, empty=False):
    root.mkdir()
    inputs = root / "inputs"
    mods, adapters, libraries, test = (inputs / part for part in ("m", "a", "l", "t"))
    for directory in (mods, adapters, libraries, test):
        directory.mkdir(parents=True)
    for name in dict.fromkeys([*upstream["boot"], *upstream["layer"]]):
        shutil.copyfile(upstream["paths"][name], libraries / Path(name).name)
    loader = libraries / "loader-4.0.45.jar"
    shutil.copyfile(agent_path, adapters / "mod-route.jar")
    shutil.copyfile(fixture["probe"], test / "probe.jar")
    if not empty:
        shutil.copyfile(fixture["parent"], mods / "selected-mod.jar")
        shutil.copyfile(fixture["service"], mods / "early-service.jar")
    config = adapters / "route.conf"
    receipt = root / "mod-route.receipt"
    config.write_bytes(_config(mods, loader, receipt))
    layer = [libraries / Path(name).name for name in upstream["layer"]] + [test / "probe.jar"]
    layer_path = root / "layer.list"
    layer_path.write_text("".join(str(path) + "\n" for path in layer), encoding="utf-8")
    return {"root": root, "inputs": inputs, "mods": mods, "loader": loader, "config": config, "receipt": receipt,
            "agent": adapters / "mod-route.jar", "layer": layer_path,
            "boot": [libraries / Path(name).name for name in upstream["boot"]]}


def _command(java, prepared, fixture, control, game, *, empty=False):
    return [_native_java(java), "-javaagent:" + _native_under(prepared["inputs"], prepared["agent"])
            + "=" + _agent_option(prepared["config"]),
            "-p", os.pathsep.join(_native_under(prepared["inputs"], p) for p in prepared["boot"]),
            "--add-modules", "ALL-MODULE-PATH",
            "--add-opens", "java.base/java.util.jar=cpw.mods.securejarhandler",
            "--add-opens", "java.base/java.lang.invoke=cpw.mods.securejarhandler",
            "--add-exports", "java.base/sun.security.util=cpw.mods.securejarhandler",
            "-cp", _native_under(fixture["boot"].parent, fixture["boot"]), "blockharbor.modfixture.boot.RouteBoot",
            _native_under(prepared["root"], prepared["layer"]), _native_under(prepared["root"], control),
            _native_under(game.parent, game), _native_under(prepared["inputs"], prepared["mods"]),
            "empty" if empty else "mods"]


def _await(child, path, log):
    _wait(lambda: child.poll() is not None or path.is_file(), "Real JVM did not reach fixture gate", timeout=45)
    if not path.is_file() or child.poll() not in (None, 0):
        raise RuntimeError("Real JVM fixture failed before evidence:\n" + log.read_text("utf-8", errors="replace")[-16000:])
    return _json(path)


def _check_receipt(prepared):
    expected = prepared["config"].read_bytes().splitlines()
    raw = prepared["receipt"].read_bytes()
    if raw != b"BlockHarborExecutionModsReceipt/1\n" + expected[1] + b"\n" + expected[2] + b"\n":
        raise ValueError("Agent receipt differs from the exact selected private paths")


def _check_result(result, prepared, game, *, empty=False):
    if (Path(result["mods"]) != prepared["mods"] or Path(result["game"]) != game
            or Path(result["config"]) != game / "config" or result["fmlModule"] != "fml_loader"
            or result["fmlClassLoader"] != "MC-BOOTSTRAP"
            or not result["fmlOrigin"].startswith("union:")
            or neo._jar_uri(result["fmlOrigin"]) != prepared["loader"]):
        raise ValueError("FML target/module/origin or unchanged game paths differ")
    expected_java = Path(prepared["java"]).resolve(strict=True)
    if (Path(result["javaHome"]).resolve(strict=True) != expected_java.parent.parent
            or Path(result["processCommand"]).resolve(strict=True) != expected_java):
        raise ValueError("Actual JVM image or java.home differs from the selected runtime")
    if empty:
        if result["early"] or result["topLevel"] or result.get("emptyAfterOriginalAddition") is not True:
            raise ValueError("Empty private selection discovered a late original mod")
        return
    expected = {str(prepared["mods"] / name) for name in ("selected-mod.jar", "early-service.jar")}
    if (result["early"] != [str(prepared["mods"] / "early-service.jar")]
            or set(result["topLevel"]) != expected or result["actualModFileClasses"] != [MODFILE, MODFILE]
            or result["serviceName"] != "blockharbor_owned_early"
            or neo._jar_uri(result["serviceOrigin"]) != prepared["mods"] / "early-service.jar"
            or neo._jar_uri(result["payloadOrigin"]) != prepared["mods"] / "selected-mod.jar"
            or result["classValue"] != MOD_VALUE or result["resourceValue"] != MOD_VALUE + "\n"
            or result["nestedClassValue"] != NESTED_VALUE or result["nestedResourceValue"] != NESTED_VALUE + "\n"
            or Path(result["nestedParent"]) != prepared["mods"] / "selected-mod.jar"
            or result["nestedModFileClass"] != MODFILE or result["gameClassLoader"] != "MC-GAME"
            or result["parentPathConfinementProbes"] != 5):
        raise ValueError("Real mod/early-service/JarJar evidence differs from selected private bytes")
    parent_uri = result["payloadOrigin"].removeprefix("union:").removesuffix("!/")
    if (result["nestedPath"] != "jij:" + parent_uri + "!/META-INF/jarjar/nested.jar"
            or not re.fullmatch(re.escape("union:" + parent_uri + "_/META-INF/jarjar/nested.jar")
                                + r"%23[0-9]+!/", result["nestedOrigin"])
            or result["nestedFileSystem"] != "net.neoforged.jarjar.nio.pathfs.PathFileSystem"):
        raise ValueError("Nested child evidence lost its private JarJar parent")


def _runtime(java, work, artifact_cache, supplied):
    if sys.platform != "win32":
        return str(Path(supplied or java).resolve(strict=True)), {"kind": "jdk-fixture-runtime"}
    from launcher import execution_java
    from tools import smoke_execution_runtime as runtime

    catalog = execution_java.catalog()
    if supplied:
        executable = Path(supplied).resolve(strict=True)
        image = executable.parent.parent
    else:
        cache = work.parent.resolve(strict=True) / "runtime-cache"
        if not str(cache).isascii():
            raise ValueError("Windows mod smoke requires a physically ASCII runtime directory")
        image = runtime._managed_image(cache, artifact_cache, catalog).resolve(strict=True)
        executable = (image / catalog["executable"]).resolve(strict=True)
    # Native DLL loading canonicalizes an 8.3 spelling back to the long path.
    # Prove the physical image path itself; a native-argv alias cannot fix it.
    if not str(image).isascii() or not str(executable).isascii():
        raise ValueError("Windows mod smoke requires a physically ASCII runtime directory")
    for row in catalog["files"]:
        runtime._verified_file(image / row["path"], row)
    if executable != image / catalog["executable"]:
        raise ValueError("Windows mod smoke must execute the pinned production java.exe")
    return str(executable), {"kind": "pinned-managed-image", "version": catalog["version"],
                             "platform": catalog["platform"], "manifest": catalog["manifest"],
                             "fileCount": len(catalog["files"]),
                             "byteCount": sum(row["size"] for row in catalog["files"]),
                             "placement": {"kind": "supplied-ascii-root" if supplied else "ascii-sibling-temporary-root",
                                           "canonicalImageRoot": str(image), "canonicalExecutable": str(executable),
                                           "physicalPathIsAscii": True, "unicodeImagePathTested": False}}


def _negative(java, prepared, fixture, *, target, source):
    marker = prepared["root"] / "target-allowed.txt"
    command = [_native_java(java), "-javaagent:" + _native_under(prepared["inputs"], prepared["agent"])
               + "=" + _agent_option(prepared["config"]),
               "-cp", _native_under(fixture["boot"].parent, fixture["boot"]), "blockharbor.modfixture.boot.TargetBoot",
               _native_under(target.parent, target), _native_under(source.parent, source),
               _native_under(prepared["root"], marker)]
    result = subprocess.run(command, capture_output=True, timeout=30, check=False)
    stderr = result.stderr.decode("utf-8", errors="replace")
    if result.returncode != 86 or marker.exists() or prepared["receipt"].exists() or "BlockHarbor mod route refused (" not in stderr:
        raise ValueError("Unsafe target/configuration was not refused before definition: " + stderr[-4000:])
    return {"exitCode": result.returncode, "targetDefined": False, "receiptWritten": False,
            "refusal": stderr.strip()}


def _complete(report):
    checks = report.get("checks", [])
    if (len(checks) != len(CHECKS) or {row.get("name") for row in checks} != set(CHECKS)
            or any(row.get("status") != "passed" for row in checks) or len(report.get("runs", [])) != 3):
        raise ValueError("Real mod acceptance is missing mandatory evidence")


def verify(java, output, artifact_cache, runtime_java=None, runtime_artifact_cache=None):
    output, artifact_cache = Path(output), Path(artifact_cache)
    output.parent.mkdir(parents=True, exist_ok=True)
    report = {"schema": 1, "status": "failed", "platform": sys.platform, "sourceCommit": os.environ.get("GITHUB_SHA"),
              "runtime": neo.RUNTIME, "checks": [], "runs": [], "minecraftLaunched": False,
              "fullModDiscoverer": False, "hostileModSandbox": False,
              "coverage": "Exact upstream early-service scan, ModsFolderLocator, real ModFile readers and JarJar; "
                          "owned recording pipeline and ModuleClassLoader fixture, not full game discovery."}
    phase = "jdk"
    children, logs = [], []
    temporary = tempfile.TemporaryDirectory(prefix="bhm-")
    work = Path(temporary.name).resolve()

    def passed(name, **proof):
        report["checks"].append({"name": name, "status": "passed", **proof})

    try:
        if not java:
            raise RuntimeError("A JDK 21 compiler is required for owned mod fixtures")
        java = str(Path(java).resolve(strict=True))
        report["jdk"] = _run([_native_java(java), "-version"])
        report["sourceSha256"] = _source_hashes()
        phase = "native-paths"
        work, path_proof = _work_directory(work)
        report["nativeTransport"] = {"kind": "checked-ascii-root-aliases" if sys.platform == "win32" else "native-unicode",
                                     "optionsProtocol": "config64/1:", "canonicalPrivateRoot": str(work),
                                     "nativePrivateRoot": str(_native_root(work)), "jarBasenamesPreserved": True,
                                     **path_proof}
        phase = "upstream"
        upstream = _upstream(artifact_cache)
        report["upstream"] = upstream["evidence"]
        passed("pinned-upstream-verified", files=len(upstream["evidence"]))
        phase = "agent-build"
        built = work / "built-agent.jar"
        metadata = agent.build(_native_java(java), built)
        if built.read_bytes() != agent.ARTIFACT.read_bytes():
            raise ValueError("Shipped agent differs from its reproducible source build")
        report["agent"] = metadata
        passed("owned-agent-rebuild-matches", sha256=metadata["sha256"])
        phase = "compile-fixtures"
        fixture = _build_fixture(java, work, upstream)
        passed("owned-fixtures-compiled", release=21, upstreamClassesModified=False)
        phase = "runtime"
        runtime_java, runtime_proof = _runtime(java, work,
                Path(runtime_artifact_cache or ROOT / "artifacts/execution-runtime-inputs/java"), runtime_java)
        report["javaImage"] = runtime_proof
        report["runtimeVersion"] = _run([_native_java(runtime_java), "-version"])
        if not any(line.startswith("java.instrument@21") for line in _run([_native_java(runtime_java), "--list-modules"]).splitlines()):
            raise ValueError("Selected runtime has no Java 21 instrumentation module")
        if " " not in str(work) or not any(ord(character) > 127 for character in str(work)):
            raise ValueError("Actual private-path fixture lost its Unicode/space coverage")
        passed("selected-runtime-java-instrument", **runtime_proof, privatePathsContainSpaceAndUnicode=True)

        game = work / "game"
        originals = game / "mods"
        originals.mkdir(parents=True)
        sentinels = {"options.txt": b"owned-options\n", "config/user-sentinel.txt": b"owned-config\n",
                     "saves/owned-world/level.dat": b"owned-world\n", "outside-marker.txt": b"HOST-ONLY\n"}
        for name, raw in sentinels.items():
            path = game / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
        for key in ("parent", "service"):
            shutil.copyfile(fixture[key], originals / fixture[key].name)
        prepared = [_prepare(work / ("launch-" + str(i)), upstream, fixture, built) for i in (1, 2)]
        controls = []
        phase = "launch-mods"
        for run in prepared:
            run["java"] = runtime_java
            control = run["root"] / "control"
            control.mkdir()
            controls.append(control)
            log_path = control / "jvm.log"
            log = log_path.open("wb")
            logs.append(log)
            child = subprocess.Popen(_command(runtime_java, run, fixture, control, game),
                                     stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, cwd=game)
            children.append(child)
            _await(child, control / "ready.json", log_path)
            _check_receipt(run)
        for name in ("selected-mod.jar", "early-service.jar"):
            source = originals / name
            copies = [row["mods"] / name for row in prepared]
            if any(_digest(path) != _digest(source) or os.path.samefile(path, source) for path in copies) or os.path.samefile(*copies):
                raise ValueError("Mod inputs are not independent byte-identical copies")
        passed("two-private-mod-copies-independent", hardlinks=False, launches=2)
        passed("actual-fml-union-target-rewritten", targetClassSha256=_digest(fixture["target"]),
               module="fml_loader", classLoader="MC-BOOTSTRAP")
        passed("actual-early-service-private-candidate", scanner="ModDirTransformerDiscoverer", candidatesPerLaunch=1)
        passed("actual-mods-folder-real-modfiles", locator="ModsFolderLocator", implementation=MODFILE, perLaunch=2)
        phase = "mutate-originals"
        parent = originals / "selected-mod.jar"
        original_stat = parent.stat()
        shutil.copyfile(fixture["replacement"], parent)
        os.utime(parent, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
        if (parent.stat().st_size != original_stat.st_size or parent.stat().st_mtime_ns != original_stat.st_mtime_ns
                or _digest(parent) == _digest(fixture["parent"])):
            raise ValueError("Shared mod replacement did not change same-size bytes")
        for source in originals.iterdir():
            source.unlink()
        if list(originals.iterdir()):
            raise ValueError("Original mods were not deleted")
        passed("original-mods-replaced-and-deleted-after-start", sameSize=True, sameMtime=True, beforeDelayedReads=True)
        phase = "late-mod-reads"
        for run, control, child in zip(prepared, controls, children):
            (control / "read-now").touch()
            result = _await(child, control / "result.json", control / "jvm.log")
            if child.wait(timeout=20) != 0:
                raise RuntimeError("Real JVM failed after reporting its mod evidence")
            _check_result(result, run, game)
            report["runs"].append(result)
        passed("early-service-loaded-from-private-jar", service="blockharbor_owned_early")
        passed("delayed-mod-class-and-resource-private", launches=2, firstDefinitionAfterOriginalRemoval=True)
        passed("actual-jarjar-private-parent-and-delayed-child", locator="JarInJarDependencyLocator", actualModFile=True)
        passed("jarjar-parent-paths-confined", probesPerLaunch=5, filesystem="parent UnionFileSystem/embedded ZipFS")

        phase = "empty-selection"
        empty = _prepare(work / "launch-empty", upstream, fixture, built, empty=True)
        empty["java"] = runtime_java
        control = empty["root"] / "control"
        control.mkdir()
        log = (control / "jvm.log").open("wb")
        logs.append(log)
        child = subprocess.Popen(_command(runtime_java, empty, fixture, control, game, empty=True),
                                 stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, cwd=game)
        children.append(child)
        _await(child, control / "ready.json", control / "jvm.log")
        _check_receipt(empty)
        for key in ("parent", "service"):
            shutil.copyfile(fixture[key], originals / fixture[key].name)
        (control / "read-now").touch()
        result = _await(child, control / "result.json", control / "jvm.log")
        if child.wait(timeout=20) != 0:
            raise RuntimeError("Empty-selection JVM failed")
        _check_result(result, empty, game, empty=True)
        report["runs"].append(result)
        passed("empty-selection-ignores-late-original-mods", originalJarsAdded=2)
        if any((game / name).read_bytes() != raw for name, raw in sentinels.items()):
            raise ValueError("Game/config/world sentinel changed")
        passed("game-config-world-sentinels-unchanged", files=len(sentinels), gameDirRelocated=False)

        phase = "negative-refusals"
        refusals = {}
        for case in ("loader", "class", "source", "config"):
            run = _prepare(work / ("bad-" + case), upstream, fixture, built, empty=True)
            target, source = fixture["target"], run["loader"]
            if case == "loader":
                raw = bytearray(run["loader"].read_bytes())
                raw[-1] ^= 1
                run["loader"].write_bytes(raw)
            elif case == "class":
                target = fixture["changedTarget"]
            elif case == "source":
                source = work / "foreign-loader.jar"
                shutil.copyfile(run["loader"], source)
            else:
                run["config"].write_bytes(run["config"].read_bytes() + b"mods=duplicate\n")
            refusals[case] = _negative(runtime_java, run, fixture, target=target, source=source)
            name = "malformed-config-refused-before-target" if case == "config" else "wrong-" + case + "-refused-before-target"
            passed(name, **refusals[case])
        report["refusals"] = refusals
        phase = "agent-guards"
        # The compiler-only helper contracts use the already byte-compared repo
        # artifact. Unicode private agent copies are exercised by the JVMs above.
        agent.contract_test(_native_java(java), agent.ARTIFACT)
        agent.guard_contract_test(_native_java(java), agent.ARTIFACT, upstream["paths"][neo.FML])
        passed("duplicate-and-late-agent-refused", exitCode=86, actualPinnedTarget=True)
        phase = "complete"
        _complete(report)
        if report["sourceSha256"] != _source_hashes():
            raise ValueError("Checked source files changed during real JVM acceptance")
        report["status"] = "passed"
    except Exception as error:
        report["failure"] = {"phase": phase, "type": type(error).__name__, "message": str(error)}
        report["traceback"] = traceback.format_exc()
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=10)
        for log in logs:
            log.close()
        report["jvmLogs"] = {str(path.relative_to(work)): path.read_text("utf-8", errors="replace")[-24000:]
                             for path in work.rglob("jvm.log")}
        _write_json(output, report)
        temporary.cleanup()
    print(("PASS" if report["status"] == "passed" else "FAIL") + ": real NeoForge execution mods acceptance", flush=True)
    if report["status"] != "passed":
        print(json.dumps(report.get("failure"), ensure_ascii=False), flush=True)
    return report["status"] == "passed"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--java", default=shutil.which("java"), help="JDK 21 compiler; not the Windows runtime")
    parser.add_argument("--runtime-java", help="Actual JVM; Windows requires the pinned Mojang image")
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/execution-mods/report.json")
    parser.add_argument("--artifact-cache", type=Path, default=ROOT / "artifacts/execution-mods-inputs")
    parser.add_argument("--runtime-artifact-cache", type=Path, default=ROOT / "artifacts/execution-runtime-inputs/java")
    args = parser.parse_args()
    raise SystemExit(0 if verify(args.java, args.output, args.artifact_cache,
                                args.runtime_java, args.runtime_artifact_cache) else 1)


if __name__ == "__main__":
    main()
