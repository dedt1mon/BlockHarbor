"""Verify private NeoForge launch inputs with real upstream Java implementations.

The unmodified, pinned BootstrapLauncher/SecureJarHandler load an owned modular
Consumer service. Two real JVMs survive their launcher helpers, then load owned
class/resource bytes after the shared input JARs are replaced. A separate JVM
calls the actual pinned FML LibraryFinder for all four selected Maven inputs.

This is not Minecraft, ModLauncher/FML game discovery, Steam, or a complete
runtime freeze. The official installer's argument recipe is retained, while its
library list and four Minecraft/NeoForge payload JARs use controlled fixtures.
JDK or download failures are failures, never skips. Only reviewed artifact
bytes already pinned in launcher/neoforge_bundle.json are downloaded.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import traceback
from urllib.parse import unquote, urlsplit
from urllib.request import Request, urlopen
import zipfile


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.smoke_execution_revision import _digest, _ended, _exact_alive, _json, _prune, _run, _wait, _write_json

FIXTURES = ROOT / "tools" / "fixtures" / "neoforge_execution"
RUNTIME = {"minecraft": "1.21.1", "loader": "neoforge", "loaderVersion": "21.1.267",
           "installedId": "neoforge-21.1.267"}
PROFILE = "b" * 32
MAIN = "cpw.mods.bootstraplauncher.BootstrapLauncher"
ORIGINAL = "ORIGINAL-INPUTS"
REPLACED = "REPLACED-INPUTS"
RESOURCE = "blockharbor/fixture/late/payload.txt"
BOOT = "libraries/blockharbor/fixture/boot/1/fixture-boot-1.jar"
PAYLOAD = "libraries/blockharbor/fixture/payload/1/fixture-payload-1.jar"
CLIENT = "versions/neoforge-21.1.267/neoforge-21.1.267.jar"
BOOTSTRAP = "libraries/cpw/mods/bootstraplauncher/2.0.2/bootstraplauncher-2.0.2.jar"
SECURE_JAR = "libraries/cpw/mods/securejarhandler/3.0.8/securejarhandler-3.0.8.jar"
FML = "net/neoforged/fancymodloader/loader/4.0.45/loader-4.0.45.jar"
NASHORN = "libraries/org/openjdk/nashorn/nashorn-core/15.4/nashorn-core-15.4.jar"
MAVEN = (
    "libraries/net/minecraft/client/1.21.1-20240808.144430/client-1.21.1-20240808.144430-srg.jar",
    "libraries/net/minecraft/client/1.21.1-20240808.144430/client-1.21.1-20240808.144430-extra.jar",
    "libraries/net/neoforged/neoforge/21.1.267/neoforge-21.1.267-client.jar",
    "libraries/net/neoforged/neoforge/21.1.267/neoforge-21.1.267-universal.jar",
)
ORIGIN = "https://maven.neoforged.net/releases/"


def _verified_bytes(path, entry):
    path = Path(path)
    if path.stat().st_size != entry["size"]:
        raise ValueError("Pinned artifact has a different size: " + entry["path"])
    raw = path.read_bytes()
    if (hashlib.sha256(raw).hexdigest() != entry["sha256"]
            or hashlib.sha1(raw, usedforsecurity=False).hexdigest() != entry["sha1"]):
        raise ValueError("Pinned artifact hashes do not match: " + entry["path"])
    return raw


def _fetch(entry, cache, bundle):
    if entry["url"] != ORIGIN + entry["path"] or not 0 < entry["size"] <= 16 * 1024**2:
        raise ValueError("Unsupported upstream fixture input")
    target = cache / entry["sha256"]
    for existing in (target, bundle / "objects" / entry["sha256"]):
        if existing.is_file():
            _verified_bytes(existing, entry)
            return existing
    cache.mkdir(parents=True, exist_ok=True)
    request = Request(entry["url"], headers={"User-Agent": "BlockHarbor-owned-acceptance/1"})
    with urlopen(request, timeout=45) as response:
        if response.status != 200 or not response.url.startswith(ORIGIN):
            raise ValueError("Pinned artifact download left its official Maven origin")
        raw = response.read(entry["size"] + 1)
    if (len(raw) != entry["size"] or hashlib.sha256(raw).hexdigest() != entry["sha256"]
            or hashlib.sha1(raw, usedforsecurity=False).hexdigest() != entry["sha1"]):
        raise ValueError("Downloaded artifact failed its reviewed lock: " + entry["path"])
    # The cache is owned by this acceptance tool. Atomic publication prevents a
    # stopped download from becoming an apparently reusable upstream artifact.
    with tempfile.NamedTemporaryFile(dir=cache, prefix="input-", suffix=".part", delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(raw)
    try:
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def _upstream(cache):
    from launcher import bundled_loaders

    manifest = bundled_loaders.load_manifest()
    if manifest is None:
        raise ValueError("The reviewed NeoForge artifact lock is required")
    entries = {row["path"]: row for row in manifest["files"] if row["kind"] in {"installer", "library"}}
    installer = "net/neoforged/neoforge/21.1.267/neoforge-21.1.267-installer.jar"
    bundle = ROOT / "bundled" / manifest["directory"]
    paths = {installer: _fetch(entries[installer], cache, bundle)}
    with zipfile.ZipFile(paths[installer]) as archive:
        info = archive.getinfo("version.json")
        if not 0 < info.file_size < 4 * 1024**2:
            raise ValueError("Official launch profile exceeds its bound")
        version = json.loads(archive.read(info))
    if (version.get("id") != RUNTIME["installedId"] or version.get("inheritsFrom") != RUNTIME["minecraft"]
            or version.get("mainClass") != MAIN):
        raise ValueError("Official launch profile has an unexpected identity")
    arguments = version["arguments"]["jvm"]
    if arguments.count("-p") != 1:
        raise ValueError("Official launch profile has an unexpected module path")
    modules = arguments[arguments.index("-p") + 1].split("${classpath_separator}")
    prefix = "${library_directory}/"
    if len(modules) != 8 or any(not name.startswith(prefix) for name in modules):
        raise ValueError("Official launch profile has an unexpected module recipe")
    modules = [name[len(prefix):] for name in modules]
    required = [*modules, FML, NASHORN[len("libraries/"):]]
    if len(set(modules)) != 8 or any(name not in entries for name in required):
        raise ValueError("Official launch profile refers to an unpinned artifact")
    for name in required:
        paths[name] = _fetch(entries[name], cache, bundle)
    evidence = [{"path": name, "size": entries[name]["size"], "sha1": entries[name]["sha1"],
                 "sha256": entries[name]["sha256"]} for name in paths]
    return version, modules, paths, evidence


def _compile(java, source, destination, *, classpath=None):
    destination.mkdir(parents=True)
    command = [java, "com.sun.tools.javac.Main", "-source", "21", "-target", "21", "-g:none", "-encoding", "UTF-8",
               "-Xlint:all", "-Werror", "-d", destination]
    if classpath is not None:
        command.extend(["-classpath", classpath])
    sources = sorted(Path(source).rglob("*.java"))
    if not sources:
        raise ValueError("No owned Java source files")
    _run([*command, *sources])


def _jar(path, classes=None, *, resources=None, module=None):
    entries = {} if classes is None else {p.relative_to(classes).as_posix(): p.read_bytes()
                                         for p in Path(classes).rglob("*.class")}
    entries.update(resources or {})
    manifest = "Manifest-Version: 1.0\r\n"
    if module is not None:
        manifest += "Automatic-Module-Name: " + module + "\r\n"
    entries["META-INF/MANIFEST.MF"] = (manifest + "\r\n").encode("ascii")
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, raw in sorted(entries.items()):
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, raw)


def _build_fixture(java, work, upstream):
    version, modules, paths, _ = upstream
    cache = work / "cache"
    cache.mkdir()
    boot, payload, replacement_classes, probe = (work / name for name in ("boot", "payload", "replacement", "probe"))
    _compile(java, FIXTURES / "boot", boot)
    _compile(java, FIXTURES / "payload", payload)
    replacement_source = work / "replacement-source"
    shutil.copytree(FIXTURES / "payload", replacement_source)
    source = replacement_source / "blockharbor/fixture/late/LatePayload.java"
    text = source.read_text("utf-8")
    if text.count('"' + ORIGINAL + '"') != 1:
        raise ValueError("Owned delayed class marker is ambiguous")
    source.write_text(text.replace('"' + ORIGINAL + '"', '"' + REPLACED + '"'), encoding="utf-8")
    _compile(java, replacement_source, replacement_classes)
    fml_probe = work / "probe-upstream" / Path(FML).name
    fml_probe.parent.mkdir()
    shutil.copyfile(paths[FML], fml_probe)
    if _digest(fml_probe) != _digest(paths[FML]):
        raise ValueError("Pinned FML probe input changed while being copied")
    _compile(java, FIXTURES / "probe", probe, classpath=str(fml_probe))
    _jar(cache / BOOT, boot)
    _jar(cache / PAYLOAD, payload, resources={RESOURCE: (ORIGINAL + "\n").encode()})
    replaced_payload = work / "replacement.jar"
    _jar(replaced_payload, replacement_classes, resources={RESOURCE: (REPLACED + "\n").encode()})
    _jar(cache / CLIENT, resources={"owned-client-marker.txt": b"not Minecraft\n"}, module="blockharbor.fixture.client")
    for index, relative in enumerate(MAVEN):
        _jar(cache / relative, resources={"blockharbor/fixture/maven.txt": (ORIGINAL + "\n").encode()},
             module="blockharbor.fixture.maven" + str(index))
    for name in [*modules, NASHORN[len("libraries/"):]]:
        target = cache / "libraries" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(paths[name], target)
    classpath = ["libraries/" + name for name in modules] + [NASHORN, BOOT, PAYLOAD, MAVEN[3], CLIENT]
    profile = copy.deepcopy(version)
    original_rows = {row["downloads"]["artifact"]["path"]: row for row in version["libraries"]
                     if isinstance(row.get("downloads", {}).get("artifact"), dict)}
    profile["libraries"] = [copy.deepcopy(original_rows[name]) for name in [*modules, NASHORN[len("libraries/"):]]]
    for relative, coordinate in ((BOOT, "blockharbor.fixture:boot:1"), (PAYLOAD, "blockharbor.fixture:payload:1"),
                                 (MAVEN[3], "net.neoforged:neoforge:21.1.267:universal")):
        profile["libraries"].append({"name": coordinate, "downloads": {"artifact": {"path": relative[len("libraries/"):]}}})
    base = cache / "versions/1.21.1/1.21.1.json"
    base.parent.mkdir(parents=True)
    _write_json(base, {"id": "1.21.1", "mainClass": "net.minecraft.client.main.Main", "libraries": []})
    _write_json((cache / CLIENT).with_suffix(".json"), profile)
    return {"cache": cache, "classpath": classpath, "modules": ["libraries/" + name for name in modules],
            "replacement": replaced_payload, "probe": probe, "fml": fml_probe}


def _builder(java, control, classpath):
    def command(frozen):
        frozen = Path(frozen)
        metadata = _json(frozen / "versions" / RUNTIME["installedId"] / (RUNTIME["installedId"] + ".json"))
        cp = os.pathsep.join(str(frozen / name) for name in classpath)
        substitutions = {"${library_directory}": str(frozen / "libraries"), "${classpath_separator}": os.pathsep,
                         "${version_name}": RUNTIME["installedId"]}
        jvm = []
        for value in metadata["arguments"]["jvm"]:
            for before, after in substitutions.items():
                value = value.replace(before, after)
            jvm.append(value)
        return [str(java), *jvm, "-DlegacyClassPath=" + cp, "-cp", cp, metadata["mainClass"],
                *metadata["arguments"]["game"], "--assetsDir", str(frozen / "assets"), "--bh-fixture-dir", str(control)]
    return command


def _paths(command, flag):
    if command.count(flag) != 1:
        raise ValueError("Ambiguous command path flag: " + flag)
    return command[command.index(flag) + 1].split(os.pathsep)


def _helper(spec_path):
    from launcher import execution_lifecycle, execution_revision, sessions

    spec = _json(spec_path)
    root, control = Path(spec["root"]), Path(spec["control"])
    coordinator = sessions.SessionCoordinator(root)
    coordinator.supplemental_runs = lambda: execution_lifecycle.active_runs(root)
    child = lease = None
    try:
        with coordinator.operation(wait=True):
            run_id = coordinator.claim(PROFILE, concurrent=True)
            lease = execution_lifecycle.begin(root, profile_id=PROFILE, run_id=run_id,
                                              session=coordinator.session, owner=coordinator.owner,
                                              slot=coordinator.run_slot(run_id))
            environment = dict(os.environ)
            revision = execution_revision.prepare(lease.directory, Path(spec["cache"]),
                _builder(spec["java"], control, spec["classpath"]), runtime=RUNTIME, environment=environment)
            revision.verify()
            manifest, command = revision.manifest, list(revision.command)
            selected = {row["sourcePath"]: row["path"] for row in manifest["files"]}
            directory = Path(lease.directory).resolve(strict=True)
            private = {name: str((directory / "inputs" / selected[name]).resolve(strict=True))
                       for name in set(spec["classpath"]) | set(MAVEN)}
            cp, modules = _paths(command, "-cp"), _paths(command, "-p")
            if (cp != [private[name] for name in spec["classpath"]]
                    or modules != [private[name] for name in spec["modules"]]
                    or [arg for arg in command if arg.startswith("-DlegacyClassPath=")] != ["-DlegacyClassPath=" + os.pathsep.join(cp)]):
                raise ValueError("The runtime paths do not share the manifest's single-copy mapping")
            if any(Path(private[name]).name != Path(name).name for name in private):
                raise ValueError("A filename-sensitive NeoForge input was renamed")
            library_directory = directory / "inputs" / manifest["libraryDirectory"]
            if [arg for arg in command if arg.startswith("-DlibraryDirectory=")] != ["-DlibraryDirectory=" + str(library_directory)]:
                raise ValueError("FML Maven lookup does not use the private root")
            if any(Path(private[name]) != library_directory / name[len("libraries/"):] for name in MAVEN):
                raise ValueError("FML Maven layout was not preserved")
            if command[command.index("--assetsDir") + 1] != str(Path(spec["cache"]) / "assets"):
                raise ValueError("Shared assets were unexpectedly moved")
            lease.arm(revision)
            kwargs = {"cwd": control, "stdin": subprocess.DEVNULL, "stderr": subprocess.STDOUT,
                      "env": environment, "close_fds": True}
            if os.name == "nt":
                kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
            else:
                kwargs["start_new_session"] = True
            with (control / "jvm.log").open("wb") as stream:
                child = subprocess.Popen(command, stdout=stream, **kwargs)
            if lease.attach(child) is not True:
                raise RuntimeError("Real modular JVM did not attach durably")
            coordinator.attach(run_id, child)
            identity = sessions.process_identity(child.pid)
            if not identity or identity.get("birth") in ("", "unknown"):
                raise RuntimeError("Real modular JVM has no exact birth identity")
            _wait(lambda: child.poll() is not None or (control / "ready.json").is_file(), "Official bootstrap did not reach the delayed-read gate")
            if child.poll() is not None:
                raise RuntimeError("Official bootstrap exited early:\n" + (control / "jvm.log").read_text("utf-8", errors="replace")[-12000:])
            ready = _json(control / "ready.json")
            if ready != {"state": "waiting-before-payload-read", "classLoader": "MC-BOOTSTRAP", "serviceModule": "blockharbor.fixture.boot", "clientAliasIgnored": True}:
                raise ValueError("The service did not run through the official modular bootstrap")
            _write_json(control / "receipt.json", {"runId": run_id, "slot": coordinator.run_slot(run_id),
                "owner": coordinator.owner, "process": identity, "directory": str(directory),
                "revisionId": revision.revision_id, "private": private, "libraryDirectory": str(library_directory),
                "privateClasspath": manifest["classpath"], "privateModulePath": manifest["modulePath"],
                "execution": {"status": "isolated", "scope": "classpath", "revisionId": revision.revision_id,
                              "fileCount": len(manifest["files"]), "byteCount": sum(row["size"] for row in manifest["files"])}})
        coordinator.close()
    except BaseException:
        if child is not None and child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=10)
        if lease is not None and child is None:
            lease.abort_before_spawn()
        raise
    finally:
        coordinator.close()


def _file_uri(value):
    parsed = urlsplit(value)
    if parsed.scheme != "file" or parsed.netloc not in ("", "localhost") or parsed.query or parsed.fragment:
        raise ValueError("Unexpected upstream class origin URI")
    path = unquote(parsed.path)
    if os.name == "nt" and len(path) > 2 and path[0] == "/" and path[2] == ":":
        path = path[1:]
    return Path(path).resolve(strict=True)


def _jar_uri(value, *, member=""):
    parsed = urlsplit(value)
    if parsed.scheme == "file" and not member:
        return _file_uri(value)
    if parsed.scheme != "union" or parsed.netloc or parsed.query or parsed.fragment:
        raise ValueError("Unexpected modular class/resource origin URI")
    match = re.fullmatch(r"(.+\.jar)#[0-9]+!/(.*)", unquote(parsed.path))
    if match is None or match[2] != member:
        raise ValueError("Unexpected SecureJarHandler union member")
    path = match[1]
    if os.name == "nt" and len(path) > 2 and path[0] == "/" and path[2] == ":":
        path = path[1:]
    return Path(path).resolve(strict=True)


def _read_result(control, receipt):
    _wait(lambda: (control / "result.json").is_file() or _ended(receipt["process"]), "Modular JVM did not complete its delayed read")
    result = _json(control / "result.json")
    if (result.get("classValue") != ORIGINAL or result.get("resourceValue") != ORIGINAL + "\n"
            or result.get("resourceSha256") != hashlib.sha256((ORIGINAL + "\n").encode()).hexdigest()
            or result.get("classLoader") != "MC-BOOTSTRAP"):
        raise ValueError("Real bootstrap served unexpected delayed class/resource bytes")
    private = receipt["private"]
    for field, source in (("bootstrapOrigin", BOOTSTRAP), ("secureJarOrigin", SECURE_JAR),
                          ("serviceOrigin", BOOT), ("payloadOrigin", PAYLOAD), ("payloadModuleLocation", PAYLOAD),
                          ("nashornOrigin", NASHORN)):
        if _jar_uri(result[field]) != Path(private[source]):
            raise ValueError("A JVM class/module originated outside the selected private input: " + field)
    # SecureJarHandler exposes resources through its union filesystem URL. Its
    # exact URL carries a per-JVM filesystem key; the module origin above proves
    # the physical backing JAR, while the resource is read by that same loader.
    if _jar_uri(result["resourceOrigin"], member=RESOURCE) != Path(private[PAYLOAD]):
        raise ValueError("Delayed resource did not pass through SecureJarHandler")
    if Path(result["libraryDirectory"]).resolve(strict=True) != Path(receipt["libraryDirectory"]):
        raise ValueError("Modular JVM observed a different libraryDirectory")
    return {"classValue": result["classValue"], "resourceSha256": result["resourceSha256"],
            "classLoader": "MC-BOOTSTRAP", "upstreamAndOwnedClassOrigins": "private-revision",
            "resourceProvider": "union", "lateRead": "passed", "pinnedNashornLoaded": True}


def _probe_fml(java, fixture, receipt):
    text = _run([java, "-DlibraryDirectory=" + receipt["libraryDirectory"], "-cp",
                 os.pathsep.join((str(fixture["fml"]), str(fixture["probe"]))),
                 "blockharbor.fixture.probe.LibraryFinderProbe"])
    origins = [line[len("FML_ORIGIN="):] for line in text.splitlines() if line.startswith("FML_ORIGIN=")]
    actual = [line[len("MAVEN="):] for line in text.splitlines() if line.startswith("MAVEN=")]
    if len(origins) != 1 or _file_uri(origins[0]) != Path(fixture["fml"]).resolve(strict=True):
        raise ValueError("Maven probe did not execute the actual pinned FML LibraryFinder")
    if actual != [receipt["private"][name] for name in MAVEN]:
        raise ValueError("Actual FML LibraryFinder did not resolve all four private Maven paths")
    return {"implementation": "FancyModLoader 4.0.45 LibraryFinder", "selectedMavenInputs": 4,
            "originalPrivateBytes": True, "probeLauncher": "separate-real-jvm"}


def verify(java, output, artifact_cache):
    from launcher import execution_lifecycle, sessions

    report = {"schema": 1, "status": "failed", "sourceCommit": os.environ.get("GITHUB_SHA"),
              "platform": sys.platform, "checks": [], "runs": [], "runtime": dict(RUNTIME),
              "coverage": "Official BootstrapLauncher 2.0.2 and SecureJarHandler 3.0.8 load owned modular fixtures; "
                          "actual FML 4.0.45 LibraryFinder resolves four owned Maven inputs. Two JVMs retain private "
                          "inputs after launcher exit and shared-cache replacement. No Minecraft, ModLauncher/FML "
                          "game discovery, Steam, or complete runtime immutability."}
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    controls, receipts = [], []
    coordinator = None
    temporary = tempfile.TemporaryDirectory(prefix="bhn-")
    work = Path(temporary.name).resolve()
    phase = "jdk"

    def passed(name, **evidence):
        report["checks"].append({"name": name, "status": "passed", **evidence})

    try:
        if not java:
            raise RuntimeError("A JDK with jdk.compiler is required")
        java = str(Path(java).resolve(strict=True))
        report["jdk"] = _run([java, "-version"])
        phase = "official-inputs"
        upstream = _upstream(Path(artifact_cache))
        report["upstreamArtifacts"] = upstream[3]
        passed("official-bootstrap-and-fml-inputs-verified", reviewedArtifacts=len(upstream[3]),
               sha1AndSha256Verified=True, officialInstallerArguments=True)
        phase = "compile-fixtures"
        fixture = _build_fixture(java, work, upstream)
        passed("owned-modular-fixtures-compiled", targetBytecode=21, substitutedGamePayload=True)
        root = work / "d"
        (root / "instances" / PROFILE).mkdir(parents=True)
        source_paths = sorted(set(fixture["classpath"]) | set(MAVEN))
        original = {name: {"sha256": _digest(fixture["cache"] / name),
                           "stat": (fixture["cache"] / name).stat()} for name in source_paths}
        if (fixture["replacement"].stat().st_size != original[PAYLOAD]["stat"].st_size
                or _digest(fixture["replacement"]) == original[PAYLOAD]["sha256"]):
            raise ValueError("Replacement class/resource fixture must have changed bytes at the same length")
        phase = "launcher-helpers"
        for index in range(2):
            control = work / ("ctl" + str(index))
            control.mkdir()
            controls.append(control)
            spec = control / "spec.json"
            _write_json(spec, {"root": str(root), "cache": str(fixture["cache"]), "control": str(control),
                              "java": java, "classpath": fixture["classpath"], "modules": fixture["modules"]})
            _run([sys.executable, Path(__file__).resolve(), "--helper", spec], timeout=60)
            receipt = _json(control / "receipt.json")
            receipts.append(receipt)
            if not _ended(receipt["owner"]) or not _exact_alive(receipt["process"]) or (control / "result.json").exists():
                raise ValueError("Launcher exit did not precede the owned delayed reads")
        coordinator = sessions.SessionCoordinator(root)
        coordinator.supplemental_runs = lambda: execution_lifecycle.active_runs(root)
        active = {row["runId"]: row for row in coordinator.active_runs()}
        for receipt in receipts:
            actual = active.get(receipt["runId"], {})
            if actual.get("process") != receipt["process"] or actual.get("execution") != receipt["execution"]:
                raise ValueError("Reopened coordinator did not recover the modular JVM and its scope")
        if len({r["directory"] for r in receipts}) != 2 or sorted(r["slot"] for r in receipts) != [0, 1]:
            raise ValueError("Independent modular launches share a revision or slot")
        passed("two-official-bootstrap-jvms-survive-launcher-exit", exactProcessBirths=True, independentSlots=True)
        phase = "private-inputs"
        for index, receipt in enumerate(receipts):
            for source in source_paths:
                private = receipt["private"][source]
                if os.path.samefile(fixture["cache"] / source, private) or _digest(private) != original[source]["sha256"]:
                    raise ValueError("Runtime input is shared with the mutable cache")
                if index and os.path.samefile(receipts[0]["private"][source], private):
                    raise ValueError("Two JVMs share a mutable input copy")
        _prune(coordinator, root)
        if any(not Path(receipt["directory"]).is_dir() for receipt in receipts):
            raise ValueError("Cleanup deleted a live modular JVM's inputs")
        passed("single-copy-paths-basenames-and-maven-layout-preserved", classpathAndModulePathSharedIdentity=True,
               legacyClasspathSharedIdentity=True, selectedMavenInputs=4, physicalCopiesPerJvm=True)
        phase = "replace-source-cache"
        for source in source_paths:
            path, before = fixture["cache"] / source, original[source]["stat"]
            if source == PAYLOAD:
                path.write_bytes(fixture["replacement"].read_bytes())
            elif source in MAVEN:
                index = MAVEN.index(source)
                _jar(path, resources={"blockharbor/fixture/maven.txt": (REPLACED + "\n").encode()},
                     module="blockharbor.fixture.maven" + str(index))
            else:
                path.write_bytes(b"!" * before.st_size)
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
            if path.stat().st_size != before.st_size or path.stat().st_mtime_ns != before.st_mtime_ns or _digest(path) == original[source]["sha256"]:
                raise ValueError("Source replacement did not change bytes at the same size/mtime")
        for receipt in receipts:
            if any(_digest(receipt["private"][name]) != original[name]["sha256"] for name in source_paths):
                raise ValueError("Changing the shared cache changed a private input")
        passed("all-selected-shared-jar-inputs-replaced", files=len(source_paths), sameSizes=True, sameMtimes=True)
        for index, (control, receipt) in enumerate(zip(controls, receipts)):
            phase = "actual-fml-finder-" + str(index + 1)
            finder = _probe_fml(java, fixture, receipt)
            passed("jvm-%d-real-fml-finder-read-private-inputs" % (index + 1), **finder)
            phase = "delayed-modular-read-" + str(index + 1)
            (control / "read.gate").write_bytes(b"read\n")
            result = _read_result(control, receipt)
            _prune(coordinator, root)
            if not Path(receipt["directory"]).is_dir() or not _exact_alive(receipt["process"]):
                raise ValueError("Cleanup did not retain the JVM after its delayed read")
            passed("jvm-%d-bootstrap-read-original-private-bytes" % (index + 1), **result)
            report["runs"].append({"runId": receipt["runId"], "slot": receipt["slot"],
                                   "revisionId": receipt["revisionId"], "process": receipt["process"],
                                   "privateClasspath": receipt["privateClasspath"],
                                   "privateModulePath": receipt["privateModulePath"], **result})
            phase = "exact-process-cleanup-" + str(index + 1)
            (control / "exit.gate").write_bytes(b"exit\n")
            _wait(lambda: _ended(receipt["process"]), "Modular JVM identity did not end")
            _prune(coordinator, root)
            if Path(receipt["directory"]).exists():
                raise ValueError("Finished modular JVM revision was not removed")
            if index == 0 and (not _exact_alive(receipts[1]["process"]) or not Path(receipts[1]["directory"]).is_dir()):
                raise ValueError("Cleaning one JVM affected the second live JVM")
            passed("jvm-%d-cleaned-after-exact-process-ended" % (index + 1), otherLiveRevisionRetained=index == 0)
        report["status"] = "passed"
    except BaseException as error:
        report["failure"] = {"phase": phase, "error": str(error), "traceback": traceback.format_exc()[-20000:]}
    finally:
        for control in controls:
            for gate in ("read.gate", "exit.gate"):
                try:
                    (control / gate).write_bytes(b"cleanup\n")
                except OSError:
                    pass
        for receipt in receipts:
            try:
                _wait(lambda: _ended(receipt["process"]), "Fixture cleanup timed out", timeout=5)
            except (TimeoutError, RuntimeError):
                if _exact_alive(receipt["process"]):
                    try:
                        os.kill(receipt["process"]["pid"], signal.SIGTERM)
                        _wait(lambda: _ended(receipt["process"]), "Terminated fixture did not end", timeout=5)
                    except OSError:
                        pass
                    except (TimeoutError, RuntimeError) as error:
                        report["cleanupError"] = str(error)
                        report["status"] = "failed"
        if coordinator is not None:
            coordinator.close()
        report["jvmLogs"] = [(p / "jvm.log").read_text("utf-8", errors="replace")[-10000:]
                             if (p / "jvm.log").exists() else "" for p in controls]
        sources = [Path(__file__).resolve(), *sorted(FIXTURES.rglob("*.java")),
                   ROOT / "tools/smoke_execution_revision.py", ROOT / "launcher/execution_revision.py",
                   ROOT / "launcher/execution_neoforge.py", ROOT / "launcher/execution_neoforge_indexes.py",
                   ROOT / "launcher/execution_lifecycle.py",
                   ROOT / "launcher/neoforge_bundle.json"]
        report["sourceSha256"] = {p.relative_to(ROOT).as_posix(): _digest(p) for p in sources if p.is_file()}
        try:
            temporary.cleanup()
        except OSError as error:
            report["cleanupError"] = str(error)
            report["status"] = "failed"
        _write_json(output, report)
    print(("PASS" if report["status"] == "passed" else "FAIL") + ": NeoForge execution real JVM acceptance", flush=True)
    if report["status"] != "passed":
        print(json.dumps(report.get("failure", report.get("cleanupError")), ensure_ascii=False), flush=True)
    return report["status"] == "passed"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--java", default=shutil.which("java"), help="JDK 21 java including jdk.compiler")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--artifact-cache", type=Path, default=ROOT / "artifacts/neoforge-execution-inputs")
    parser.add_argument("--helper", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.helper:
        _helper(args.helper)
        return
    if args.output is None:
        parser.error("--output is required")
    raise SystemExit(0 if verify(args.java, args.output, args.artifact_cache) else 1)


if __name__ == "__main__":
    main()
