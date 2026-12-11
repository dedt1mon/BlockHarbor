"""Exercise the owned route through genuine Paxi and Minecraft ZIP consumers.

The authenticated NeoForge installer runs its ordinary client processors in an
owned temporary directory. No game main, pack discovery, Mixin bootstrap, world,
account, server or EULA acceptance is involved. The original processed Minecraft
classes and exact selected Paxi bytes execute in a genuine SecureJarHandler
module layer. A fixture calls Paxi's private supplier factory, then actually
reads a data member through FileResourcesSupplier and Minecraft's IoSupplier.

This verifies the narrow supplier route, not a game's enabled packs, effective
ordering or world behavior. Upstream Minecraft/Paxi binaries are downloaded for
the check and are never added to the application or its distributable artifacts.
"""

from __future__ import annotations

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
from urllib.request import Request, urlopen
import zipfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from launcher import bundled_loaders, neoforge_install, sessions
from tools import build_execution_datapack_agent as builder
from tools import smoke_execution_mods as native
from tools.smoke_execution_revision import _digest, _ended, _exact_alive, _json, _run, _wait, _write_json

FIXTURE = ROOT / "tools/fixtures/execution_datapack_consumer/blockharbor/datapackfixture/DatapackConsumerBoot.java"
MAIN = "blockharbor.datapackfixture.DatapackConsumerBoot"
SECURE = "cpw/mods/securejarhandler/3.0.8/securejarhandler-3.0.8.jar"
MODLAUNCHER = "cpw/mods/modlauncher/11.0.5/modlauncher-11.0.5.jar"
BOOT = (SECURE, "org/ow2/asm/asm/9.10.1/asm-9.10.1.jar", "org/ow2/asm/asm-tree/9.10.1/asm-tree-9.10.1.jar")
UNIVERSAL = "net/neoforged/neoforge/21.1.267/neoforge-21.1.267-universal.jar"
SRG = "net/minecraft/client/1.21.1-20240808.144430/client-1.21.1-20240808.144430-srg.jar"
EXTRA = "net/minecraft/client/1.21.1-20240808.144430/client-1.21.1-20240808.144430-extra.jar"
PATCHED = "net/neoforged/neoforge/21.1.267/neoforge-21.1.267-client.jar"
PAXI = "Paxi-1.21.1-NeoForge-5.1.3.jar"
YUNG = "YungsApi-1.21.1-NeoForge-5.1.9.jar"
PAXI_SHA = "4b60f8eb3b8b8880eff7c3ac825cde84394848eac3915ed61ade607cdd331ce7"
SOURCE = "config/paxi/datapacks/selected.zip"
MEMBER = "data/blockharbor_m1l/function/probe.mcfunction"
LAYER = (
    "com/mojang/logging/1.2.7/logging-1.2.7.jar",
    "org/slf4j/slf4j-api/2.0.9/slf4j-api-2.0.9.jar",
    "org/apache/logging/log4j/log4j-api/2.22.1/log4j-api-2.22.1.jar",
    "org/apache/logging/log4j/log4j-core/2.22.1/log4j-core-2.22.1.jar",
    "org/apache/logging/log4j/log4j-slf4j2-impl/2.22.1/log4j-slf4j2-impl-2.22.1.jar",
    "com/google/code/gson/gson/2.10.1/gson-2.10.1.jar",
    "com/google/guava/guava/32.1.2-jre/guava-32.1.2-jre.jar",
    "com/google/guava/failureaccess/1.0.1/failureaccess-1.0.1.jar",
    "com/mojang/datafixerupper/8.0.16/datafixerupper-8.0.16.jar",
    "it/unimi/dsi/fastutil/8.5.12/fastutil-8.5.12.jar",
    "com/mojang/brigadier/1.3.10/brigadier-1.3.10.jar",
    "io/netty/netty-buffer/4.1.97.Final/netty-buffer-4.1.97.Final.jar",
    "io/netty/netty-common/4.1.97.Final/netty-common-4.1.97.Final.jar",
    "io/netty/netty-codec/4.1.97.Final/netty-codec-4.1.97.Final.jar",
    "org/apache/commons/commons-lang3/3.14.0/commons-lang3-3.14.0.jar",
    "commons-io/commons-io/2.15.1/commons-io-2.15.1.jar",
    "org/joml/joml/1.10.5/joml-1.10.5.jar",
    "com/mojang/authlib/6.0.54/authlib-6.0.54.jar",
    "net/neoforged/fancymodloader/loader/4.0.45/loader-4.0.45.jar",
    "net/neoforged/mergetool/2.0.0/mergetool-2.0.0-api.jar",
    "net/sf/jopt-simple/jopt-simple/5.0.4/jopt-simple-5.0.4.jar",
    MODLAUNCHER,
)
# These are original entries produced by the authenticated official pipeline,
# before any startup instrumentation. No owned Minecraft class is substituted.
CLASS_PINS = {
    "net/minecraft/server/packs/repository/FolderRepositorySource.class": "fce2659c9020c92dd33a3a1f5d07e407448d4b3bfedbbeb72b01b49219cbfc7d",
    "net/minecraft/server/packs/FilePackResources.class": "2b72b2e1bdf5b6192f642ff69c3fd9488a42f8bb74203e2f04ec971e260e1953",
    "net/minecraft/server/packs/FilePackResources$FileResourcesSupplier.class": "4166739f69946a258488a7462bf0b33a9e1a1b11406a9910a775ac8d49123d2c",
    "net/minecraft/server/packs/FilePackResources$SharedZipFileAccess.class": "d0fd339f0715eceef2b8dfe9a80b0c5377f2cb4eaf6a3719a9b9951e45e21766",
    "net/minecraft/server/packs/resources/IoSupplier.class": "b094e101c960eec911eff4087a075dbd06fb2d5869dec38153d7c8ceb1d31019",
    "net/minecraft/server/packs/PackResources.class": "dbfc16c179ff58727600f195b0bc5465a8da06c32c632435889a07a7bb9a81f5",
    "net/minecraft/server/packs/AbstractPackResources.class": "358108ed310402c4e024da61403fec7ed1224a24c6d901d75739ba6b9835dc74",
    "net/minecraft/server/packs/PackLocationInfo.class": "2383ef635cdf423e8c95217aef5d63b8b8df3743a858f20c60b04049aff6dd55",
    "net/minecraft/server/packs/repository/Pack$ResourcesSupplier.class": "76effefd58b02a0d2531b807d2968d7b39a2145230e269484e82a2071e6a01f3",
}
CHECKS = (
    "authenticated-official-client-processing", "genuine-consumer-class-pins", "owned-agent-rebuild-matches",
    "genuine-paxi-factory-and-minecraft-member-read", "open-primary-and-full", "same-supplier-reopened",
    "new-factory-after-source-replacement", "new-factory-after-source-deletion", "two-private-runs-independent",
    "launcher-helpers-exited-before-delayed-reads", "unselected-paxi-and-root-inputs-unchanged",
    "direct-bridge-spoof-refused", "corrupt-private-pack-refused-before-consumer",
    "same-bytes-foreign-provider-refused", "genuine-provider-wrong-module-refused", "duplicate-agent-refused",
)


def _download(row, cache, *, maximum=64 * 1024**2):
    if not 0 < row["size"] <= maximum or not row["url"].startswith("https://"):
        raise ValueError("Invalid authenticated consumer input")
    hashes = {key: row[key] for key in ("sha1", "sha256", "sha512") if key in row}
    if not hashes:
        raise ValueError("Missing authenticated consumer digest")
    cache.mkdir(parents=True, exist_ok=True)
    key = next((name for name in ("sha256", "sha512", "sha1") if name in hashes))
    path = cache / (key + "-" + hashes[key])
    if path.exists():
        raw = path.read_bytes()
    else:
        with urlopen(Request(row["url"], headers={"User-Agent": "BlockHarbor-datapack-consumer-proof/1"}), timeout=45) as response:
            if response.status != 200 or response.url != row["url"]:
                raise ValueError("Consumer input left its authenticated official URL")
            raw = response.read(row["size"] + 1)
    if len(raw) != row["size"] or any(hashlib.new(name, raw).hexdigest() != value for name, value in hashes.items()):
        raise ValueError("Authenticated consumer input size/hash mismatch")
    if not path.exists():
        with tempfile.NamedTemporaryFile(dir=cache, prefix="consumer-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(raw)
        try:
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    return path


def _copy(source, destination):
    from launcher.execution_revision import _windows_file

    _windows_file(destination.absolute())
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)
    if source.stat().st_size != destination.stat().st_size or _digest(source) != _digest(destination):
        raise ValueError("Consumer input changed while copying")
    return destination


def _upstream(java, work, cache, log):
    manifest = bundled_loaders.load_manifest()
    if manifest is None:
        raise ValueError("The reviewed NeoForge bundle is required")
    locked = {row["path"]: row for row in manifest["files"] if row["kind"] in {"installer", "library"}}
    installer_row = next(row for row in locked.values() if row["kind"] == "installer")
    installer = _download(installer_row, cache)
    with zipfile.ZipFile(installer) as archive:
        profile = json.loads(archive.read("install_profile.json"))
        version = json.loads(archive.read("version.json"))
        if not neoforge_install._offline_capable(archive, profile):
            raise ValueError("Exact offline installer contract is unavailable")
    artifacts = neoforge_install.installer_artifacts(installer, "1.21.1", "21.1.267")
    meta_pin = json.loads((ROOT / "launcher/execution_mod_libraries.json").read_bytes())["provenance"]["minecraft"]
    metadata_file = _download(meta_pin, cache)
    metadata = json.loads(metadata_file.read_bytes())
    if metadata.get("id") != "1.21.1" or version.get("inheritsFrom") != "1.21.1":
        raise ValueError("Pinned client metadata has a different identity")
    by_path = {row["path"]: row for row in artifacts}
    for library in metadata["libraries"]:
        entry = library.get("downloads", {}).get("artifact")
        if entry and entry["path"] in LAYER:
            by_path.setdefault(entry["path"], entry)
    if any(path not in by_path for path in (*BOOT, MODLAUNCHER, UNIVERSAL, *LAYER)):
        raise ValueError("Pinned metadata lost a required consumer dependency")
    sources, evidence = {}, []

    def fetched(item):
        name, row = item
        if name in locked:
            pinned = locked[name]
            if any(row[key] != pinned[key] for key in ("url", "sha1", "size")):
                raise ValueError("Installer metadata disagrees with the reviewed bundle")
            row = pinned
        elif not row["url"].startswith("https://libraries.minecraft.net/"):
            raise ValueError("Unexpected official runtime-library origin")
        return name, _download(row, cache), row

    with ThreadPoolExecutor(max_workers=8) as pool:
        for name, path, row in pool.map(fetched, by_path.items()):
            sources[name] = path
            evidence.append({"path": name, "url": row["url"], "size": row["size"], "sha256": _digest(path)})
    for key in ("client", "client_mappings"):
        sources[key] = _download(metadata["downloads"][key], cache)
        evidence.append({"path": key, **metadata["downloads"][key], "sha256": _digest(sources[key])})
    providers = json.loads((ROOT / "launcher/paxi_catalog.json").read_bytes())
    if {row["filename"] for row in providers} != {PAXI, YUNG}:
        raise ValueError("The accepted provider recipe changed")
    for row in providers:
        sources[row["filename"]] = _download(row, cache)
        evidence.append({key: row[key] for key in ("filename", "url", "size", "sha512")})
    if _digest(sources[PAXI]) != PAXI_SHA:
        raise ValueError("The selected Paxi provider does not match the binary recipe")
    install = work / "client"
    for name in by_path:
        _copy(sources[name], install / "libraries" / name)
    _copy(metadata_file, install / "versions/1.21.1/1.21.1.json")
    _copy(sources["client"], install / "versions/1.21.1/1.21.1.jar")
    (install / "launcher_profiles.json").write_text('{"profiles":{},"settings":{},"version":3}\n', encoding="ascii")
    resources = work / "installer-resources"
    _copy(sources["client_mappings"], resources / "maven/minecraft/1.21.1/client_mappings.txt")
    command = [str(java), "-cp", os.pathsep.join((str(installer), str(resources))),
               "net.minecraftforge.installer.SimpleInstaller", "--offline", "--install-client", str(install)]
    with log.open("w", encoding="utf-8") as stream:
        completed = subprocess.run(command, cwd=work, stdout=stream, stderr=subprocess.STDOUT, timeout=240)
    if completed.returncode:
        raise RuntimeError("Official offline client processors failed:\n" + log.read_text("utf-8", errors="replace")[-16000:])
    processed = []
    for name in (SRG, EXTRA, PATCHED):
        sources[name] = install / "libraries" / name
        processed.append({"path": name, "size": sources[name].stat().st_size, "sha256": _digest(sources[name])})
    classes = []
    for name, digest in CLASS_PINS.items():
        for origin in (PATCHED, EXTRA, SRG):
            with zipfile.ZipFile(sources[origin]) as archive:
                matches = [item for item in archive.infolist() if item.filename == name]
                if not matches:
                    continue
                if len(matches) != 1 or not 0 < matches[0].file_size < 512 * 1024:
                    raise ValueError("Genuine consumer class entry is ambiguous or oversized")
                raw = archive.read(matches[0])
                if hashlib.sha256(raw).hexdigest() != digest:
                    raise ValueError("Official processed consumer bytes differ: " + name)
                classes.append({"class": name, "origin": origin, "size": len(raw), "sha256": digest})
                break
        else:
            raise ValueError("Official processed consumer class is absent: " + name)
    return {"paths": sources, "upstream": evidence, "processed": processed, "classes": classes,
            "installer": {"size": installer_row["size"], "sha256": installer_row["sha256"],
                          "metadata": meta_pin, "mode": "official-offline-client-processors", "exitCode": 0}}


def _pack(path, marker):
    from launcher.execution_revision import _windows_file

    _windows_file(path.absolute())
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, content in (("pack.mcmeta", '{"pack":{"pack_format":48,"description":"Owned M1l marker"}}\n'),
                              (MEMBER, marker)):
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, content.encode("ascii"))


def _prepare(work, upstream, agent, instance, slot, marker):
    profile, run = "a" * 32, ("b" if slot == 0 else "c") * 32
    root = work / "execution-revisions" / f"{profile}.{slot}.{run}.{'d' * 16}"
    inputs = root / "inputs"
    mapped = {}
    for index, name in enumerate(BOOT, 1):
        mapped[name] = _copy(upstream["paths"][name], inputs / f"j/{index:04d}" / Path(name).name)
    mapped[MODLAUNCHER] = _copy(upstream["paths"][MODLAUNCHER], inputs / "j/0011" / Path(MODLAUNCHER).name)
    for index, name in enumerate(LAYER, 20):
        if name not in mapped:
            mapped[name] = _copy(upstream["paths"][name], inputs / f"j/{index:04d}" / Path(name).name)
    for name in (UNIVERSAL, SRG, EXTRA, PATCHED):
        _copy(upstream["paths"][name], inputs / "l" / name)
    for name in (PAXI, YUNG):
        _copy(upstream["paths"][name], inputs / "m" / name)
    owned_agent = _copy(agent, inputs / "a/datapack-route.jar")
    private = inputs / "p/0000.zip"
    _pack(private, marker)
    encode = lambda value: base64.b64encode(str(value).encode("utf-8")).decode("ascii")
    descriptor = ("BlockHarborExecutionDatapacks/1\nrun=" + run + "\nprofile=" + profile + "\nslot=" + str(slot)
                  + "\nsnapshot=" + hashlib.sha256(marker.encode()).hexdigest() + "\ninstance=" + encode(instance)
                  + "\nproducer=" + encode(inputs / "m" / PAXI) + "\nproducer-sha256=" + PAXI_SHA
                  + "\nsecure=" + encode(mapped[SECURE]) + "\nmodlauncher=" + encode(mapped[MODLAUNCHER])
                  + "\ncount=1\npack=" + encode(SOURCE) + "|" + str(private.stat().st_size) + "|" + _digest(private) + "\n")
    config = inputs / "a/datapack-route.conf"
    # Both files are exact byte contracts: Java rejects CR in the descriptor,
    # and the expected marker must equal the ZIP member without text translation.
    config.write_bytes(descriptor.encode("ascii"))
    (root / "layer.list").write_text("".join(mapped[name].relative_to(inputs).as_posix() + "\n" for name in LAYER), encoding="utf-8")
    (root / "source.path").write_text(str(instance / SOURCE), encoding="utf-8")
    (root / "expected.txt").write_bytes(marker.encode("ascii"))
    return {"root": root, "inputs": inputs, "agent": owned_agent, "private": private, "config": config,
            "boot": [mapped[name] for name in BOOT], "result": root / "result.json"}


def _compile(java, work, prepared):
    classes = work / "fixture-classes"
    classes.mkdir()
    _run([java, "-m", "jdk.compiler/com.sun.tools.javac.Main", "--release", "21", "-proc:none", "-g:none",
          "-encoding", "UTF-8", "-Xlint:all", "-Werror", "--module-path", os.pathsep.join(map(str, prepared["boot"])),
          "--add-modules", "ALL-MODULE-PATH", "-d", classes, FIXTURE], timeout=60)
    return classes


def _command(java, work, prepared, classes, mode="wait"):
    options = "v1:" + base64.b64encode(str(prepared["config"]).encode("utf-8")).decode("ascii")
    local = lambda path: native._native_under(work, path)
    return [native._native_java(java), "-javaagent:" + local(prepared["agent"]) + "=" + options,
            "--module-path", os.pathsep.join(local(path) for path in prepared["boot"]), "--add-modules", "ALL-MODULE-PATH",
            "--add-opens", "java.base/java.util.jar=cpw.mods.securejarhandler",
            "--add-opens", "java.base/java.lang.invoke=cpw.mods.securejarhandler",
            "--add-exports", "java.base/sun.security.util=cpw.mods.securejarhandler",
            "-cp", local(classes), MAIN, local(prepared["root"]), local(prepared["result"]), mode]


def _launch_helper(spec_path):
    spec = _json(spec_path)
    with Path(spec["log"]).open("w", encoding="utf-8") as stream:
        process = subprocess.Popen(spec["command"], cwd=spec["cwd"], stdout=stream, stderr=subprocess.STDOUT)
    try:
        identity = sessions.process_identity(process.pid)
        if identity is None or identity["birth"] == "unknown":
            raise RuntimeError("Cannot bind the owned consumer child identity")
        _write_json(spec["identity"], identity)
    except BaseException:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=10)
        raise


def _checkpoint(prepared, name, identity, log):
    path = prepared["root"] / name
    _wait(lambda: path.is_file() or _ended(identity), "Real consumer did not reach " + name, timeout=60)
    if not path.is_file() or not _exact_alive(identity):
        raise RuntimeError("Real consumer failed:\n" + log.read_text("utf-8", errors="replace")[-16000:])


def _windows_guard(path):
    if sys.platform != "win32":
        return {"status": "not-applicable", "postStartupPosixWriteExclusion": False}
    before = _digest(path)
    replacement = path.with_name("guard-replacement.zip")
    replacement.write_bytes(b"owned replacement")
    attempts = (lambda: path.open("wb"), lambda: path.rename(path.with_name("renamed.zip")),
                lambda: path.unlink(), lambda: os.replace(replacement, path))
    try:
        for attempt in attempts:
            try:
                value = attempt()
                if hasattr(value, "close"):
                    value.close()
            except OSError:
                continue
            raise AssertionError("Live private ZIP guard allowed write/rename/delete/replacement")
        if _digest(path) != before:
            raise AssertionError("Live private ZIP guard changed bytes")
    finally:
        replacement.unlink(missing_ok=True)
    return {"status": "passed", "write": "denied", "rename": "denied", "delete": "denied", "replace": "denied"}


def _consumer_result(value):
    expected = {"status": "passed", "genuinePaxiFactory": True, "genuineMinecraftZipReader": True,
                "member": MEMBER, "memberReads": 7, "openPrimary": True, "openFull": True,
                "paxiModule": "paxi", "minecraftModule": "minecraft", "sameGenuineModuleClassLoader": True,
                "paxiDiscovery": False, "mixinsBootstrapped": False, "minecraftMainInvoked": False,
                "worldOpened": False, "emptyMinecraftStubs": False}
    if (not isinstance(value, dict) or set(value) != set(expected)
            or any(type(value[key]) is not type(wanted) or value[key] != wanted for key, wanted in expected.items())):
        raise AssertionError("Genuine consumer did not provide the exact required member-read and scope evidence")
    return value


def _negative(java, work, prepared, classes, output, case, *, duplicate=False):
    attempt = prepared["root"] / "consumer-provider-attempt"
    attempt.unlink(missing_ok=True)
    command = _command(java, work, prepared, classes, case)
    if duplicate:
        command.insert(2, command[1])
    completed = subprocess.run(command, cwd=prepared["root"], capture_output=True, text=True, timeout=30)
    log = completed.stdout + completed.stderr
    (output.parent / (case + ".log")).write_text(log, encoding="utf-8")
    provider_attempt = case in {"foreign-provider", "wrong-module"}
    reason = "TARGET" if provider_attempt else "DUPLICATE" if duplicate and sys.platform != "win32" else "BOOTSTRAP"
    if (completed.returncode != 88 or prepared["result"].exists() or attempt.is_file() != provider_attempt
            or log.count("BlockHarbor datapack route refused (" + reason + ").") != 1):
        raise AssertionError("Genuine consumer origin/startup refusal failed: " + case)
    return {"case": case, "exitCode": 88, "consumerResultProduced": False,
            "providerDefinitionAttempted": provider_attempt, "refusalReason": reason}


def _stop_children(children):
    errors = []
    for identity in children:
        try:
            if _exact_alive(identity):
                try:
                    os.kill(identity["pid"], signal.SIGTERM)
                except OSError:
                    if not _ended(identity):
                        raise
                _wait(lambda: _ended(identity), "Owned consumer did not exit after cleanup", timeout=10)
        except Exception as error:
            errors.append(type(error).__name__ + ": " + str(error))
    if errors:
        raise RuntimeError("; ".join(errors))


def verify(java, output, artifact_cache, runtime_java=None, runtime_artifact_cache=None):
    output = Path(output).absolute()
    output.parent.mkdir(parents=True, exist_ok=True)
    report = {"schema": 1, "status": "failed", "sourceCommit": os.environ.get("GITHUB_SHA"),
              "scope": "Selected Paxi ZIP supplier routing and genuine Minecraft data-member I/O in an isolated module layer",
              "minecraftLaunched": False, "worldOpened": False, "paxiDiscovery": False, "mixinsBootstrapped": False,
              "enabledPacksConfirmed": False, "effectiveOrderConfirmed": False, "sameUserAttestation": False,
              "productionCaptureExercised": False, "processLeaseExercised": False,
              "manualDescriptorFixture": True,
              "runtimeConsumptionReceipt": "not-provided", "liveWorldAcceptance": "NOT_RUN",
              "fixtureSha256": _digest(FIXTURE), "helperSha256": _digest(Path(__file__))}
    children = []
    temporary = None
    try:
        # Windows uses the normal short TEMP placement, like the existing
        # world/mod consumer gates. Nested artifact paths plus production lease
        # names can exceed the launcher's canonical Win32 path bounds.
        temporary = tempfile.TemporaryDirectory(prefix="bhp-", dir=None if sys.platform == "win32" else output.parent)
        # _runtime puts its pinned image beside work. Own that sibling too;
        # a later consumer must not inherit an image left in shared TEMP.
        work = Path(temporary.name).resolve() / "w"
        work.mkdir()
        upstream = _upstream(java, work, Path(artifact_cache).absolute(), output.parent / "official-client-processors.log")
        report.update({key: upstream[key] for key in ("upstream", "processed", "classes", "installer")})
        built = work / "datapack-route.jar"
        metadata = builder.build(java, built)
        if built.read_bytes() != builder.ARTIFACT.read_bytes() or metadata != _json(builder.METADATA):
            raise AssertionError("The shipped datapack agent does not match its owned source rebuild")
        report["agentSha256"] = metadata["sha256"]
        actual_java, runtime = native._runtime(java, work, Path(runtime_artifact_cache or ROOT / "artifacts/execution-runtime-inputs/java"), runtime_java)
        report["runtime"] = runtime
        report["runtimeVersion"] = _run([native._native_java(actual_java), "-version"])
        instance = work / "source-instance"
        source = instance / SOURCE
        _pack(source, "say BLOCKHARBOR-M1L-A\n")
        _pack(source.with_name("unselected.zip"), "say BLOCKHARBOR-UNSELECTED\n")
        root_pack = instance / "datapacks/root.zip"
        _pack(root_pack, "say BLOCKHARBOR-ROOT\n")
        preserved = {path: _digest(path) for path in (source.with_name("unselected.zip"), root_pack)}
        runs = [_prepare(work, upstream, built, instance, slot, "say BLOCKHARBOR-M1L-" + letter + "\n")
                for slot, letter in enumerate(("A", "B"))]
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
            _checkpoint(prepared, "consumer-ready", identity, log)
        report["windowsPrivateGuards"] = [_windows_guard(prepared["private"]) for prepared in runs]
        _pack(source, "say BLOCKHARBOR-M1L-C\n")
        for prepared in runs:
            (prepared["root"] / "consumer-go").write_text("go", encoding="ascii")
        for index, prepared in enumerate(runs):
            _checkpoint(prepared, "consumer-reloaded", children[index], output.parent / f"consumer-{index}.log")
        source.unlink()
        for prepared in runs:
            (prepared["root"] / "consumer-deleted").write_text("go", encoding="ascii")
        results = []
        for index, prepared in enumerate(runs):
            _wait(lambda: prepared["result"].is_file() or _ended(children[index]), "Real consumer did not finish", timeout=60)
            if not prepared["result"].is_file():
                raise RuntimeError((output.parent / f"consumer-{index}.log").read_text("utf-8", errors="replace")[-16000:])
            details = _consumer_result(_json(prepared["result"]))
            _wait(lambda: _ended(children[index]), "Owned consumer did not exit", timeout=20)
            results.append(details)
        if any(_digest(path) != digest for path, digest in preserved.items()):
            raise AssertionError("Passthrough inputs changed")
        corrupted = _prepare(work, upstream, built, instance, 2, "say BLOCKHARBOR-M1L-A\n")
        _pack(corrupted["private"], "say BLOCKHARBOR-M1L-C\n")
        refusals = [_negative(actual_java, work, corrupted, classes, output, "corrupt-private")]
        _pack(corrupted["private"], "say BLOCKHARBOR-M1L-A\n")
        _copy(upstream["paths"][PAXI], corrupted["root"] / "foreign-Paxi.jar")
        refusals.append(_negative(actual_java, work, corrupted, classes, output, "foreign-provider"))
        refusals.append(_negative(actual_java, work, corrupted, classes, output, "wrong-module"))
        refusals.append(_negative(actual_java, work, corrupted, classes, output, "duplicate-agent", duplicate=True))
        report.update(status="passed", checks=list(CHECKS), runs=results, launcherHelpersExited=True,
                      twoIndependentPrivateCopies=True, refusals=refusals,
                      windowsWriteExclusionConfirmed=sys.platform == "win32")
    except Exception as error:
        report["failure"] = type(error).__name__ + ": " + str(error)
        raise
    finally:
        # A Windows JVM retains deny-write/delete handles. Stop and identify
        # those owned children before trying to remove their private inputs.
        cleanup_errors = []
        try:
            _stop_children(children)
        except Exception as error:
            cleanup_errors.append(type(error).__name__ + ": " + str(error))
        try:
            if temporary is not None:
                temporary.cleanup()
        except Exception as error:
            cleanup_errors.append(type(error).__name__ + ": " + str(error))
        if cleanup_errors:
            report.update(status="failed", cleanupFailure=cleanup_errors)
            report.setdefault("failure", "Owned consumer cleanup did not complete")
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if report["status"] != "passed":
        raise RuntimeError(report["failure"])
    print("PASS: " + str(len(CHECKS)) + " genuine Paxi/Minecraft consumer contracts")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--java", default=shutil.which("java"), help="JDK 21 compiler and official installer processor JVM")
    parser.add_argument("--runtime-java", help="Consumer JVM; Windows requires the complete pinned Mojang image")
    parser.add_argument("--runtime-artifact-cache", type=Path, default=ROOT / "artifacts/execution-runtime-inputs/java")
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/execution-datapack-consumer/report.json")
    parser.add_argument("--artifact-cache", type=Path, default=ROOT / "artifacts/execution-datapack-inputs")
    parser.add_argument("--launch-helper", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.launch_helper:
        _launch_helper(args.launch_helper)
        return
    if not args.java:
        parser.error("A full JDK 21 is required")
    verify(args.java, args.output, args.artifact_cache, args.runtime_java, args.runtime_artifact_cache)


if __name__ == "__main__":
    main()
