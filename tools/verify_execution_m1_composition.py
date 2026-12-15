"""Join genuine M1 consumers in live, independently leased JVM fixtures.

This verifies the production capture/route/receipt/read/join chain. The launch
metadata, FML registrations and server/world apply boundary are controlled
fixtures. It does not invoke Minecraft.main or claim the Windows suspended
spawn protocol, stock plugin discovery, a real opened world or user acceptance.
No positive producer receipt is written by Python, and process identity,
liveness, reader freshness and immutable catalog validation are not mocked.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from launcher import execution_config_route as configs
from launcher import execution_configs, execution_lifecycle as leases
from launcher import execution_mod_route as mod_route, execution_mods
from launcher import execution_neoforge as neoforge, execution_revision as revisions
from launcher import execution_script_policy as script_policy, execution_script_route as scripts
from launcher import execution_selected_config_route as selected_configs
from launcher import execution_world_route as world_route
from launcher import run_composition, run_effective_resources, run_manifest, run_world_observation as worlds
from launcher import game_runs, sessions
from tools import build_execution_config_agent as config_builder
from tools import build_execution_mod_agent as mod_builder
from tools import build_execution_script_agent as script_builder
from tools import build_execution_world_agent as world_builder
from tools import smoke_execution_configs as common_configs
from tools import verify_execution_resource_reload as resources
from tools import verify_execution_script_consumer as script_consumer
from tools.smoke_execution_revision import _digest, _run

FIXTURE = ROOT / "tools/fixtures/execution_m1"
MAIN = "blockharbor.m1fixture.M1CompositionProbe"
PHASE_DEADLINE_SECONDS = 150
CHILD_ACK_DEADLINE_SECONDS = 180
MAX_JSON_BYTES = 1024 * 1024
MAX_FAILURE_LOG_BYTES = 16384
PHASES = ("initial-complete", "reload-complete", "terminal-revoked", "reverted-still-revoked",
          "fresh-manager-complete", "world-closed", "reopened-complete")
GENERATIONS = (1, 2, 2, 2, 3, None, 1)
LOADS = (1, 2, 2, 2, 3, 3, 4)
LABELS = ("INITIAL", "RELOAD", "RELOAD", "RELOAD", "RECOVERED", "RECOVERED", "REOPENED")
JAVA_SCOPE = {"actualModLauncher": True, "actualSpongeMixins": True, "manualFmlEnvironment": True,
              "controlledWorldBinding": True, "controlledServerApply": True,
              "minecraftMainInvoked": False, "stockPluginDiscovery": False, "worldOpened": False}
CHECKS = (
    "authenticated-original-consumers-and-owned-agent-rebuilds",
    "real-capture-cas-capabilities-and-production-route-descriptors",
    "independent-runtime-mod-and-library-input-copies",
    "actual-child-process-identities-and-production-liveness-probes",
    "one-jvm-common-client-server-config-and-three-script-scopes",
    "genuine-mod-folder-discovery-produces-route-receipt",
    "actual-resource-load-function-compilation-and-automatic-catalog",
    "all-five-production-readers-join-one-complete-version-vector",
    "advancing-heartbeats-preserve-content-identity",
    "reader-restart-requires-fresh-advancing-producer-heartbeats",
    "stopped-world-heartbeat-expires-and-resumes-with-fresh-evidence",
    "resource-reload-advances-generation-and-content-identity",
    "provider-mutation-and-revert-cannot-restore-applied-evidence",
    "fresh-manager-recovers-after-terminal-revocation",
    "world-close-removes-composition-and-reopen-rebinds-it",
    "two-live-leases-and-independent-resource-bytes-never-mix",
    "process-exit-revokes-previously-complete-observation",
    "controlled-launch-world-and-apply-boundaries-remain-explicit",
)


def _require(condition, message):
    if not condition:
        raise AssertionError(message)


def _snapshot_bytes(path, maximum=MAX_JSON_BYTES):
    # These are live producer files. An ordinary Python rb handle on Windows
    # denies deletion and can interfere with the producer's atomic rename.
    # Keep one bounded snapshot, including the existing shared-delete opener;
    # downstream receipt/catalog validators still establish all authority.
    with sessions._record_reader(Path(path)) as stream:
        raw = stream.read(maximum + 1)
    if len(raw) > maximum:
        raise ValueError("Fixture JSON exceeds its bound")
    return raw


def _json(path):
    return json.loads(_snapshot_bytes(path))


def _phase_path(root, index):
    _require(type(index) is int and 1 <= index <= len(PHASES), "Invalid checkpoint index")
    return Path(root) / f"m1-phase-{index}.json"


def _failure_diagnostics(prepared):
    """Retain only owned fixture state after failure, before child cleanup.

    This never calls a reader again, advances freshness, retries an invalid
    receipt or supplies evidence to an acceptance predicate. Failure to collect
    diagnostics cannot change the original failure or turn it into success.
    """
    result = []
    now = time.monotonic()
    for p in prepared:
        item = {"slot": p.get("slot"), "lastPhase": p.get("phases", [])[-1] if p.get("phases") else None,
                "scope": "failure-only-owned-fixture-diagnostics", "receipts": {}, "readers": None, "logTail": None}
        try:
            observer = p.get("_diagnosticObserver")
            key = worlds._key(p["active"])
            binding = observer._bindings.get(key) if observer is not None else None
            progress = observer._progress.get(key) if observer is not None else None
            reader = binding.config_reader if binding is not None else None
            item["readers"] = {"world": None if progress is None else {
                name: getattr(progress, name) for name in ("sequence", "confirmed", "needs_baseline", "invalid")},
                "configs": None if reader is None else {**{name: getattr(reader, name) for name in
                    ("sequence", "generation", "registry_generation", "live", "rejected", "needs_baseline")},
                    "lastAdvanceAgeSeconds": None if reader.last_advance is None else now - reader.last_advance}}
        except Exception as error:
            item["readerError"] = type(error).__name__
        for name, relative in (("world", world_route.REPORT), ("configs", selected_configs.RECEIPT), ("scripts", scripts.RECEIPT)):
            try:
                raw = _snapshot_bytes(p["root"] / relative)
                value = {"status": "captured", "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
                         "rawBase64": base64.b64encode(raw).decode("ascii")}
                try:
                    value["value"] = json.loads(raw)
                except (ValueError, UnicodeError) as error:
                    value.update(status="invalid-json", error=type(error).__name__)
                item["receipts"][name] = value
            except Exception as error:
                item["receipts"][name] = {"status": "unreadable", "error": type(error).__name__}
        try:
            # Logs are append-only outputs, not atomically replaced receipts.
            with Path(p["log"]).open("rb") as stream:
                size = stream.seek(0, os.SEEK_END)
                offset = max(0, size - MAX_FAILURE_LOG_BYTES)
                stream.seek(offset)
                raw = stream.read(min(size, MAX_FAILURE_LOG_BYTES))
            item["logTail"] = {"offset": offset, "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
                               "text": raw.decode("utf-8", errors="replace")}
        except Exception as error:
            item["logError"] = type(error).__name__
        result.append(item)
    return result


def _exact(value, expected):
    """JSON booleans never stand in for counts, generations or scope flags."""
    if type(value) is not type(expected):
        return False
    if type(value) is dict:
        return set(value) == set(expected) and all(_exact(value[key], expected[key]) for key in expected)
    if type(value) is list:
        return len(value) == len(expected) and all(_exact(a, b) for a, b in zip(value, expected))
    return value == expected


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(revisions._canonical(value))
    os.replace(temporary, path)


def _row(path, inputs, source, kind):
    data = path.read_bytes()
    return {"path": path.relative_to(inputs).as_posix(), "sourcePath": source, "kind": kind,
            "size": len(data), "sha256": hashlib.sha256(data).hexdigest(), "sha512": hashlib.sha512(data).hexdigest()}


def _sources():
    """Finite executed preparation/validation closure, plus compiled sources."""
    tools = ("verify_execution_m1_composition", "verify_execution_resource_reload", "verify_execution_script_consumer",
             "verify_execution_datapack_discovery", "verify_execution_datapack_consumer",
             "smoke_execution_mods", "smoke_execution_configs", "smoke_execution_revision", "smoke_neoforge_execution",
             "build_execution_world_agent", "build_execution_config_agent", "build_execution_script_agent", "build_execution_mod_agent")
    launcher = ("bundled_loaders", "execution_config_output", "execution_config_route", "execution_configs",
                "execution_datapack_route", "execution_lifecycle", "execution_mod_route", "execution_mods",
                "execution_neoforge", "execution_neoforge_indexes", "execution_revision", "execution_script_policy",
                "execution_script_route", "execution_selected_config_route", "execution_selected_configs",
                "execution_world_route", "game_runs", "lifecycle", "modfiles", "neoforge_install", "preparation",
                "run_composition", "run_current_comparison", "run_datapack_inputs", "run_effective_resources", "run_manifest", "run_shared_inputs",
                "run_world_observation", "sessions", "staging", "startup_wait", "store", "version_ids")
    sources = {*(ROOT / "tools" / (name + ".py") for name in tools),
               *(ROOT / "launcher" / (name + ".py") for name in launcher),
               *FIXTURE.rglob("*.java"), *(resources.FIXTURES / "service").rglob("*.java")}
    for folder in ("execution_world_agent", "execution_config_agent", "execution_script_agent", "execution_mod_agent"):
        sources.update((ROOT / "java" / folder / "src").rglob("*.java"))
    return sorted(sources)


def _compile(java, work, upstream):
    discovery, consumer = resources.discovery, resources.consumer
    named = discovery._paths(upstream)
    modulepath = os.pathsep.join(str(consumer._copy(named[name], work / "compiler-inputs" / name))
                                for name in discovery.BOOT_NAMES)
    classpath = os.pathsep.join(str(consumer._copy(source, work / "compiler-inputs" / name))
        for name, source in [*((name, named[name]) for name in discovery.GAME_NAMES),
                             (Path(consumer.UNIVERSAL).name, upstream["paths"][consumer.UNIVERSAL])])
    result = {}
    for part, source in (("service", resources.FIXTURES / "service"), ("probe", FIXTURE)):
        classes = work / (part + "-classes")
        classes.mkdir()
        command = [java, "-m", "jdk.compiler/com.sun.tools.javac.Main", "--release", "21", "-proc:none", "-g:none",
                   "-encoding", "UTF-8", "-Xlint:all,-requires-automatic", "-Werror", "--module-path", modulepath]
        if part == "probe":
            command += ["--add-modules", "ALL-MODULE-PATH", "-classpath", classpath]
        _run([*command, "-d", classes, *sorted(source.rglob("*.java"))], timeout=60)
        result[part] = discovery._jar(classes, work / (part + ".jar"))
    return result


def _engines(upstream, work, cache):
    consumer = resources.consumer
    result = {row["filename"]: consumer._download(row, cache) for row in (script_consumer.KUBEJS, script_consumer.RHINO)}
    nested = []
    for source in (result[script_consumer.KUBEJS["filename"]], upstream["paths"][consumer.UNIVERSAL]):
        with zipfile.ZipFile(source) as archive:
            for entry in json.loads(archive.read("META-INF/jarjar/metadata.json"))["jars"]:
                member = entry["path"]
                _require(member.startswith("META-INF/jarjar/") and len(member.split("/")) == 3
                         and member.endswith(".jar"), "Unexpected released nested dependency")
                raw = archive.read(member)
                name = Path(member).name
                target = work / "nested" / name
                target.parent.mkdir(exist_ok=True)
                if target.exists():
                    _require(target.read_bytes() == raw, "Ambiguous released nested dependency")
                else:
                    target.write_bytes(raw)
                result[name] = target
                nested.append({"path": member, "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()})
    return result, nested


def _prepare(work, upstream, engines, fixtures, runtime_java, slot):
    consumer, discovery = resources.consumer, resources.discovery
    state = work / "r"
    state.mkdir(exist_ok=True)
    profile, run_id, session = secrets.token_hex(16), secrets.token_hex(16), secrets.token_hex(12)
    instance = state / "instances" / profile
    (instance / "mods").mkdir(parents=True)
    for row in (script_consumer.KUBEJS, script_consumer.RHINO):
        consumer._copy(engines[row["filename"]], instance / "mods" / row["filename"])
    (instance / "config").mkdir()
    (instance / execution_configs.CONFIG_PATH).write_bytes(common_configs.SEED)
    (instance / "config/neoforge-client.toml").write_bytes(b"# Explicit owned CLIENT selection; original FML corrects defaults.\n")
    shared = ["config/neoforge-client.toml"]
    for scope in ("startup", "client", "server"):
        name = f"kubejs/{scope}_scripts/m1.js"
        path = instance / name
        path.parent.mkdir(parents=True)
        path.write_bytes(f"var blockharborM1{scope.title()} = {slot + 1};\n".encode("ascii"))
        shared.append(name)
    if slot:
        instance = game_runs.prepare(state, profile, instance, slot)
    _require(instance == game_runs.folder(state, profile, slot), "Actual production profile/slot layout")
    common = execution_configs.select(instance, neoforge.RUNTIME)
    _require(common is not None, "Missing real COMMON selection")
    captured = run_manifest.capture(state, instance, neoforge.RUNTIME, shared_paths=shared, configuration=common)
    lease = leases.begin(state, profile_id=profile, run_id=run_id, session=session,
                         owner=sessions.process_identity(os.getpid()), slot=slot)
    directory = lease.directory
    inputs = directory / revisions.INPUTS
    inputs.mkdir()
    capability = execution_mods.select(state, captured, run_id=run_id, profile_id=profile, slot=slot,
                                      instance=instance, runtime=neoforge.RUNTIME)
    mod_plan = execution_mods.plan(capability, runtime=neoforge.RUNTIME, inputs=inputs, runtime_image=True)
    _require(mod_plan is not None, "Real mod capability did not qualify")
    rows = mod_plan.copy()
    mapped = {}
    selected_names = list(dict.fromkeys((*discovery.BOOT_NAMES, *discovery.GAME_NAMES, *resources.AT_FILES)))
    for index, name in enumerate(selected_names):
        matches = [(key, path) for key, path in upstream["paths"].items() if Path(key).name == name]
        _require(len(matches) == 1, "Missing or ambiguous genuine library: " + name)
        source, path = matches[0]
        target = consumer._copy(path, inputs / f"j/{index:04d}" / name)
        mapped[name] = target
        rows.append(_row(target, inputs, "libraries/" + source, "library"))
    for source in (consumer.UNIVERSAL, consumer.PATCHED, consumer.SRG, consumer.EXTRA):
        target = consumer._copy(upstream["paths"][source], inputs / "l" / source)
        mapped[source] = target
        rows.append(_row(target, inputs, "libraries/" + source, "library"))
    root_names = {script_consumer.KUBEJS["filename"], script_consumer.RHINO["filename"]}
    for index, (name, path) in enumerate(sorted(engines.items()), 9000):
        if name in root_names:
            mapped[name] = inputs / "m" / name
        else:
            target = consumer._copy(path, inputs / f"j/{index:04d}" / name)
            mapped[name] = target
            rows.append(_row(target, inputs, "fixture-retained-nested/" + name, "library"))
    # This fixture really runs from an independent image. The Windows input is
    # the pinned production image; Linux remains explicitly a JDK fixture.
    source_java = Path(runtime_java).resolve(strict=True)
    source_image = source_java.parent.parent
    image = inputs / "runtime"
    shutil.copytree(source_image, image, symlinks=False)
    java = image / source_java.relative_to(source_image)
    for path in sorted(image.rglob("*")):
        if path.is_file():
            rows.append(_row(path, inputs, "fixture-runtime/" + path.relative_to(image).as_posix(), "runtime"))
    # Route preparation sees its original exact bootstrap shape. The actual
    # testharness argv is assembled separately and is explicitly not game.prepare.
    route_command = (str(java), neoforge.MAIN_CLASS, "--gameDir", str(instance))
    mod_adapter = mod_route.plan(inputs, route_command, rows, instance=instance)
    rows.extend(mod_adapter.copy())
    command = mod_adapter.command
    common_plan = configs.plan(capability, inputs, command, rows)
    _require(common_plan is not None, "Real COMMON route did not qualify")
    copied, output_hash = common_plan.copy()
    rows.extend(copied)
    command = common_plan.command
    assessment = script_policy.assess(capability, inputs, rows)
    world_plan = world_route.plan(capability, inputs, command, rows)
    _require(world_plan is not None and world_plan.manifest["policy"] == worlds.EFFECTIVE_POLICY,
             "Real effective-resource observer did not qualify")
    rows.extend(world_plan.copy())
    script_plan = scripts.plan(capability, inputs, world_plan.command, rows, assessment=assessment)
    _require(script_plan is not None, "Real script routes did not qualify")
    rows.extend(script_plan.copy())
    selected_plan = selected_configs.plan(capability, inputs, script_plan.command, rows, common_active=True)
    _require(selected_plan is not None and len(selected_plan.manifest["entries"]) == 1,
             "Exactly one ordinary CLIENT config must be selected")
    rows.extend(selected_plan.copy())
    revision = {"format": revisions.FORMAT, "scope": "independent-classpath-java-and-mods", "runtime": neoforge.RUNTIME,
                "shareable": False, "compatibility": "unconfirmed",
                "coverage": {"mods": "independent-neoforge-folder", "java": "independent-managed-image", "complete": False},
                "modInputs": {**mod_plan.manifest, **mod_adapter.manifest}, "configurationInputs": {**common_plan.manifest, "outputDescriptorSha256": output_hash},
                "worldObservation": world_plan.manifest, "selectedScriptPolicy": assessment.public,
                "selectedScriptInputs": script_plan.manifest, "selectedConfigurationInputs": selected_plan.manifest,
                "files": sorted(rows, key=lambda row: row["path"])}
    raw = revisions._canonical(revision)
    (directory / revisions.MANIFEST).write_bytes(raw)
    _require((inputs / world_route.SOURCES).read_bytes() == world_route._source_authority(rows),
             "Final source authority differs from actual retained inventory")
    with zipfile.ZipFile(upstream["paths"][consumer.UNIVERSAL]) as archive:
        (directory / "official-at.cfg").write_bytes(archive.read("META-INF/accesstransformer.cfg"))
    game = directory / "game.list"
    lines = ["minecraft|" + "|".join(str(mapped[name]) for name in (consumer.SRG, consumer.EXTRA, consumer.PATCHED)),
             "neoforge|" + str(mapped[consumer.UNIVERSAL]), "proof|" + str(fixtures["probe"]),
             "kubejs|" + str(mapped[script_consumer.KUBEJS["filename"]]), "rhino|" + str(mapped[script_consumer.RHINO["filename"]])]
    boot_nested = [name for name in engines if name.startswith("mixinextras-")]
    _require(len(boot_nested) == 1, "Missing original MixinExtras bootstrap")
    lines += ["-|" + str(mapped[name]) for name in discovery.GAME_NAMES if name != "slf4j-api-2.0.9.jar"]
    lines += ["-|" + str(mapped[name]) for name in engines if name not in root_names and name not in boot_nested]
    game.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
    local = lambda path: resources.native._native_under(work, path)
    modulepath = os.pathsep.join(local(mapped[name]) for name in discovery.BASE_NAMES)
    classpath = os.pathsep.join([local(mapped[name]) for name in discovery.BOOT_NAMES if name not in discovery.BASE_NAMES]
        + [local(fixtures["service"])] + [local(mapped[name]) for name in (*resources.AT_NAMES, "slf4j-api-2.0.9.jar", *boot_nested)])
    adapters = selected_plan.command[1:selected_plan.command.index(neoforge.MAIN_CLASS)]
    actual_command = [resources.native._native_java(java), *adapters, "-XX:-UsePerfData",
        "--add-opens", "java.base/java.lang.invoke=cpw.mods.securejarhandler",
        "--add-opens", "java.base/java.util.jar=cpw.mods.securejarhandler",
        "--add-exports", "java.base/sun.security.util=cpw.mods.securejarhandler", "--module-path", modulepath,
        "--add-modules", "ALL-MODULE-PATH,java.instrument,java.compiler,java.sql,java.desktop,java.management,java.naming,jdk.unsupported,jdk.naming.dns",
        "-cp", classpath, "-Dtest.harness.callable=" + MAIN, "-Dproof.game.paths=" + local(game),
        "-Dproof.official.at=" + local(directory / "official-at.cfg"), "-Dproof.root=" + local(directory),
        "-Dproof.instance=" + local(instance), "-Dproof.selected.consumer=" + local(mapped[consumer.UNIVERSAL]),
        "-Dproof.m1.mods=" + local(inputs / "m"), "-Dproof.m1.slot=" + str(slot),
        "-m", "cpw.mods.bootstraplauncher/cpw.mods.bootstraplauncher.BootstrapLauncher",
        "--launchTarget", "testharness", "--mixin.config", "kubejs.mixins.json"]
    captured.recheck()
    capability.check_unchanged()
    return {"root": directory, "stateRoot": state, "inputs": inputs, "slot": slot, "instance": instance,
            "command": actual_command, "revision": revision, "revisionId": hashlib.sha256(raw).hexdigest(),
            "owner": leases._read(directory), "phases": [], "public": [], "rawReceipts": [], "catalogs": []}


def _bind(p, child):
    identity = sessions.process_identity(child.pid)
    _require(child.poll() is None and leases._windows_identity(identity) and leases._probe(identity) == "alive",
             "Actual child process identity unavailable")
    rows = p["revision"]["files"]
    summary = {"revisionId": p["revisionId"], "fileCount": len(rows), "byteCount": sum(row["size"] for row in rows)}
    # Owned fixture metadata, never a call to arm_suspended on an ordinary Popen.
    # This permits the real consumer to validate the supported record shape;
    # native suspended binding is a separate required gate, explicitly NOT_RUN here.
    owner = {**p["owner"], "format": leases.SUSPENDED_FORMAT, "state": "bound", "process": identity,
             "revision": summary, "handoff": leases.CONFIGS_RUNTIME_SUSPENDED_HANDOFF}
    leases.atomic_json(p["root"] / leases.MARKER, owner)
    p["active"] = {**{key: owner[key] for key in ("runId", "profile", "slot", "session", "process")},
                   "stage": "game", "processAlive": True,
                   "execution": {"status": "isolated", "scope": "classpath-java-mods", **summary,
                                 "initialConfig": "neoforge-common-v1"}}


def _phase(value, index, slot, pid, previous):
    fields = {"schema", "index", "phase", "pid", "worldSessionId", "appliedGeneration", "worldState", "appliedStatus",
              "effectiveStatus", "serverConfigStatus", "functionCommands", "sourceSha256", "supplierCalls", "successfulLoads", "scope"}
    _require(type(index) is int and 1 <= index <= len(PHASES) and type(slot) is int and 0 <= slot < 128
             and type(pid) is int and 0 < pid < 2**32 and type(previous) is list and len(previous) == index - 1,
             "Invalid expected checkpoint binding")
    closed = index == 6
    command = "say M1_" + LABELS[index - 1] + "_" + str(slot)
    _require(type(value) is dict and set(value) == fields and type(value["schema"]) is int and value["schema"] == 1
             and type(value["index"]) is int and value["index"] == index and value["phase"] == PHASES[index - 1]
             and type(value["pid"]) is int and value["pid"] == pid and _exact(value["scope"], JAVA_SCOPE),
             "Unexpected genuine JVM checkpoint identity/schema")
    _require(_exact(value["appliedGeneration"], GENERATIONS[index - 1]) and _exact(value["successfulLoads"], LOADS[index - 1])
             and value["worldState"] == ("closed" if closed else "open")
             and value["appliedStatus"] == ("unavailable" if closed else "applied")
             and value["effectiveStatus"] == ("observed" if index in (1, 2, 5, 7) else "unavailable")
             and value["serverConfigStatus"] == ("unavailable" if closed else "observed")
             and _exact(value["functionCommands"], [command]) and _exact(value["supplierCalls"], 1)
             and value["sourceSha256"] == hashlib.sha256((command + "\n").encode("ascii")).hexdigest(),
             "Unexpected genuine consumer phase result")
    world = value["worldSessionId"]
    _require(world is None if closed else isinstance(world, str) and len(world) == 32
             and all(char in "0123456789abcdef" for char in world), "Invalid actual world session")
    if previous and index != 6:
        _require((world == previous[0]["worldSessionId"]) is (index < 7), "Wrong world session transition")
    return value


def _result(value, slot, pid, phases):
    """Validate the final clean-exit claim against every live checkpoint."""
    flags = {"schema": 1, "status": "passed", "scope": JAVA_SCOPE, "phase": "finished", "pid": pid,
             "phases": phases, "successfulLoads": 4, "originalSupplierCalls": 4, "discoveredMods": 2,
             "officialNeoForgeAT": True, "actualResourceLoadCompletion": True, "automaticEffectiveCapture": True,
             "actualCompiledFunctions": [["say M1_" + label + "_" + str(slot)]
                                         for label in ("INITIAL", "RELOAD", "RECOVERED", "REOPENED")],
             "sameCapturedServerManagers": True, "productionReceiptWriters": True,
             "supportsControlledHeartbeatPause": True, "liveWorldAcceptance": "NOT_RUN"}
    _require(type(value) is dict and set(value) == {*flags, "earlyCandidates", "diagnostics"}
             and all(_exact(value[name], expected) for name, expected in flags.items())
             and type(value["earlyCandidates"]) is int and 0 <= value["earlyCandidates"] <= 128,
             "Incomplete final genuine M1 evidence")
    _require(type(phases) is list and len(phases) == len(PHASES), "Missing complete live checkpoint sequence")
    for index, phase in enumerate(phases, 1):
        _phase(phase, index, slot, pid, phases[:index - 1])
    diagnostics = value["diagnostics"]
    _require(type(diagnostics) is dict and set(diagnostics) == {"world", "scripts"}
             and all(type(row) is dict for row in diagnostics.values()), "Missing original observer diagnostics")
    world, script = diagnostics["world"], diagnostics["scripts"]
    for name in ("started", "producerBound", "resourcesEnabled", "effectiveResourcesEnabled", "dynamicResourcesEnabled"):
        _require(world.get(name) is True, "Disabled original world authority: " + name)
    _require(world.get("disabled") is False and script.get("started") is True and script.get("disabled") is False,
             "Disabled original observer")
    for name, expected in (("successfulLoads", 4), ("failedLoads", 0), ("cancelledLoads", 0)):
        _require(_exact(world.get(name), expected), "Unexpected original resource completion counts")
    _require(type(script.get("authenticatedWorldCallbacks")) is int and script["authenticatedWorldCallbacks"] > 0
             and _exact(script.get("selected"), 3), "Missing actual world-to-script binding")
    return value


def _catalog_data(evidence, receipt, phase):
    """Recompute retained provider, storage and semantic bytes for one real load."""
    _require(type(evidence) is dict and set(evidence) == {"catalog", "containers"}
             and type(evidence["catalog"]) is dict and type(evidence["containers"]) is dict,
             "Missing M1 catalog bytes")
    catalog, containers = evidence["catalog"], evidence["containers"]
    _require(hashlib.sha256(revisions._canonical(catalog) + b"\n").hexdigest() == receipt["digest"],
             "Catalog digest differs from its original producer receipt")
    logical = run_effective_resources.validate(catalog, receipt)
    expected = (phase["functionCommands"][0] + "\n").encode("ascii")
    digest = hashlib.sha256(expected).hexdigest()
    _require(digest == phase["sourceSha256"] and logical == {digest: len(expected)}, "Different semantic function bytes")
    storage = {}
    for row in catalog["containers"]:
        _require(set(row) == {"sha256", "size"} and row["sha256"] in containers
                 and type(containers[row["sha256"]]) is str, "Missing catalog carrier")
        raw = base64.b64decode(containers[row["sha256"]], validate=True)
        _require(len(raw) == row["size"] and hashlib.sha256(raw).hexdigest() == row["sha256"], "Different catalog carrier bytes")
        storage[row["sha256"]] = raw
    _require(set(storage) == set(containers), "Unreferenced catalog carrier")
    _require(len(catalog["blobs"]) == 1, "Unexpected logical resource inventory")
    blob = catalog["blobs"][0]
    raw = storage[blob["containerSha256"]]
    _require(raw[blob["offset"]:blob["offset"] + blob["size"]] == expected, "Catalog slice differs from original function")
    key = "blockharbor_m1:function/probe.mcfunction"
    provider = ("BlockHarborCapturedKubeJS/1\n" + script_consumer.KUBEJS["sha256"]
                + "\ndev/latvian/mods/kubejs/script/data/VirtualDataPack\n"
                + key + "\t" + str(len(expected)) + "\t" + digest + "\n")
    member = {"provider": 0, "sha256": digest, "size": len(expected)}
    _require(catalog["providers"] == [{"kind": "captured-kubejs", "digest": hashlib.sha256(provider.encode("ascii")).hexdigest()}]
             and catalog["resources"] == [{"key": key, "stack": [member], "winner": member}],
             "Actual provider identity/stack/winner differs from semantic load")
    return evidence


def _item(state, p):
    rows = [row for row in state.get("items", []) if row.get("runId") == p["active"]["runId"]
            and row.get("profileId") == p["active"]["profile"] and row.get("slot") == p["slot"]]
    return rows[0] if len(rows) == 1 else None


def _matches(item, phase):
    if item is None or item["state"] != phase["worldState"] or item["worldSessionId"] != phase["worldSessionId"]:
        return False
    composition = item["composition"]
    if phase["index"] == 6:
        return composition == run_composition.unavailable()
    expected = "complete" if phase["index"] in (1, 2, 5, 7) else "partial"
    return (composition["status"] == expected and composition["shareable"] is False
            and item["appliedResources"]["generation"] == phase["appliedGeneration"]
            and item["appliedResources"]["effectiveResources"]["status"] == phase["effectiveStatus"]
            and all(composition["components"][name] == "observed"
                    for name in ("execution", "sharedConfigs", "scripts", "serverConfig"))
            and composition["components"]["worldResources"] == phase["effectiveStatus"])


def _poll(service, prepared, predicate, *, timeout=40, phase_deadline=None):
    for p in prepared:
        p["_diagnosticObserver"] = service
    deadline, latest = time.monotonic() + timeout, None
    if phase_deadline is not None:
        deadline = min(deadline, phase_deadline)
    while time.monotonic() < deadline:
        latest = service.state([p["active"] for p in prepared])
        if predicate(latest):
            return latest
        for p in prepared:
            if p["child"].poll() is not None:
                raise RuntimeError("Live M1 JVM ended before checkpoint: " + p["log"].read_text("utf-8", errors="replace")[-16000:])
        time.sleep(.15)
    raise AssertionError("Production readers did not reach coherent expected state: " + json.dumps(latest, sort_keys=True))


def _receipts(p):
    return {"world": _json(p["root"] / world_route.REPORT),
            "configs": _json(p["root"] / selected_configs.RECEIPT),
            "scripts": _json(p["root"] / scripts.RECEIPT)}


def _resume_evidence(before, expired, after, scripts_before, scripts_after):
    """Only a fresh script-association generation may change after the TTL."""
    _require(all(type(value) is dict for value in (before, expired, after, scripts_before, scripts_after)),
             "Missing heartbeat recovery evidence")
    old, new = before["composition"], after["composition"]
    _require(old["status"] == "complete" and new["status"] == "complete"
             and expired["state"] == "unavailable" and expired["worldSessionId"] is None
             and _exact(expired["composition"], run_composition.unavailable()), "World TTL did not revoke and recover the full vector")
    _require(_exact({key: value for key, value in before.items() if key != "composition"},
                    {key: value for key, value in after.items() if key != "composition"}),
             "Heartbeat recovery changed the actual world or resource/SERVER evidence")
    _require(type(new["sequence"]) is int and type(old["sequence"]) is int and new["sequence"] > old["sequence"],
             "Recovery reused a historical world sequence")
    old_generation, new_generation = old["generations"]["scripts"], new["generations"]["scripts"]
    _require(type(old_generation) is int and type(new_generation) is int
             and 1 <= old_generation <= new_generation <= worlds.MAX_SEQUENCE,
             "Invalid script association generation after heartbeat recovery")
    comparable = {**old, "sequence": new["sequence"], "digest": new["digest"],
                  "generations": {**old["generations"], "scripts": new_generation}}
    _require(_exact(new, comparable)
             and (new["digest"] == old["digest"]) is (new_generation == old_generation),
             "Unexpected component or content-identity change across heartbeat recovery")
    _require(_exact(scripts_before["generation"], old_generation) and _exact(scripts_after["generation"], new_generation)
             and type(scripts_before["sequence"]) is int and type(scripts_after["sequence"]) is int
             and 1 <= scripts_before["sequence"] < scripts_after["sequence"] <= worlds.MAX_SEQUENCE
             and _exact({key: value for key, value in scripts_before.items() if key not in {"sequence", "generation"}},
                        {key: value for key, value in scripts_after.items() if key not in {"sequence", "generation"}}),
             "TTL recovery changed original script bytes, scope generations or world association")
    return {"before": before, "expired": expired, "after": after,
            "scriptsBefore": scripts_before, "scriptsAfter": scripts_after}


def _initial_freshness(service, prepared, phase_deadline):
    expected = {p["slot"]: p["public"][-1]["composition"] for p in prepared}
    original_resources = {p["slot"]: p["public"][-1]["appliedResources"]["effectiveResources"]["digest"] for p in prepared}
    later = _poll(service, prepared, lambda state: all(_matches(_item(state, p), p["phases"][-1])
        and _item(state, p)["composition"]["sequence"] > expected[p["slot"]]["sequence"] for p in prepared), phase_deadline=phase_deadline)
    _require(all(_item(later, p)["composition"]["digest"] == expected[p["slot"]]["digest"] for p in prepared),
             "Heartbeat changed content identity")
    restarted = worlds.WorldObservations(prepared[0]["stateRoot"])
    cold = restarted.state([p["active"] for p in prepared])
    _require(all((_item(cold, p) or {}).get("composition", {}).get("status") != "complete" for p in prepared),
             "Restarted reader reused historical freshness")
    _poll(restarted, prepared, lambda state: all(_matches(_item(state, p), p["phases"][-1]) for p in prepared), phase_deadline=phase_deadline)
    before_pause = {p["slot"]: _json(p["root"] / world_route.REPORT)["sequence"] for p in prepared}
    for p in prepared:
        (p["root"] / "m1-pause-heartbeat").write_bytes(b"pause owned world fixture\n")
    deadline = time.monotonic() + worlds.TTL_SECONDS + 1.5
    while time.monotonic() < deadline:
        _require(time.monotonic() < phase_deadline, "Overall checkpoint deadline expired during the real TTL test")
        time.sleep(.2)
    stale = restarted.state([p["active"] for p in prepared])
    _require(all((_item(stale, p) or {}).get("state") == "unavailable"
                 and (_item(stale, p) or {}).get("composition") == run_composition.unavailable() for p in prepared),
             "Expired actual world heartbeat retained a current observation")
    paused = {p["slot"]: _json(p["root"] / world_route.REPORT)["sequence"] for p in prepared}
    _require(all(0 <= paused[slot] - sequence <= 1 for slot, sequence in before_pause.items()),
             "World producer kept publishing during the controlled heartbeat pause")
    for p in prepared:
        (p["root"] / "m1-pause-heartbeat").unlink()
    recovered = _poll(restarted, prepared, lambda state: all(_matches(_item(state, p), p["phases"][-1])
        and _item(state, p)["composition"]["sequence"] > paused[p["slot"]] for p in prepared), phase_deadline=phase_deadline)
    # ScriptBridge publishes a new aggregate generation when its independent
    # world association expires and recovers. That real version-vector change
    # correctly changes composition identity even though resource bytes stay.
    _require(all(_item(recovered, p)["appliedResources"]["effectiveResources"]["digest"] == original_resources[p["slot"]]
                 for p in prepared), "Heartbeat pause changed unchanged applied resource content")
    samples = [{"slot": p["slot"], **_resume_evidence(p["public"][-1], _item(stale, p), _item(recovered, p),
               p["rawReceipts"][-1]["scripts"], _json(p["root"] / scripts.RECEIPT))} for p in prepared]
    return restarted, {"heartbeatStableDigest": True, "coldReaderRejectedHistoricalFreshness": True,
                       "actualWorldHeartbeatExpired": True, "advancingHeartbeatRecovered": True, "samples": samples}


def _drive(prepared):
    service = worlds.WorldObservations(prepared[0]["stateRoot"])
    evidence = {}
    for index in range(1, len(PHASES) + 1):
        deadline = time.monotonic() + PHASE_DEADLINE_SECONDS
        for p in prepared:
            path = _phase_path(p["root"], index)
            while time.monotonic() < deadline:
                if p["child"].poll() is not None:
                    raise RuntimeError(p["log"].read_text("utf-8", errors="replace")[-16000:])
                if path.is_file():
                    value = _json(path)
                    p["phases"].append(_phase(value, index, p["slot"], p["child"].pid, p["phases"]))
                    break
                time.sleep(.1)
            else:
                raise TimeoutError("Genuine M1 phase did not arrive")
        state = _poll(service, prepared, lambda value: all(_matches(_item(value, p), p["phases"][-1]) for p in prepared), phase_deadline=deadline)
        for p in prepared:
            item = _item(state, p)
            p["public"].append(item)
            receipts = _receipts(p)
            p["rawReceipts"].append(receipts)
            _require(mod_route.confirmed(p["root"]) and configs.confirmed(p["root"]), "Original route receipt missing")
            if index in (1, 2, 5, 7):
                signature = receipts["world"]["appliedResources"]["effectiveResources"]
                # The production reader already validates every immutable byte;
                # independently bind our compiled function to the raw catalog.
                raw = _json(p["root"] / "resources/catalogs" / (signature["digest"] + ".json"))
                catalog = {"catalog": raw, "containers": {row["sha256"]: base64.b64encode(
                    (p["root"] / "resources/containers" / (row["sha256"] + ".bin")).read_bytes()).decode("ascii")
                    for row in raw["containers"]}}
                _catalog_data(catalog, signature, p["phases"][-1])
                p["catalogs"].append({"index": index, "receipt": signature, "evidence": catalog})
        if index == 1:
            service, evidence["freshness"] = _initial_freshness(service, prepared, deadline)
        if index in (1, 2, 5, 7):
            _require(len({p["public"][-1]["composition"]["digest"] for p in prepared}) == len(prepared)
                     and len({p["phases"][-1]["sourceSha256"] for p in prepared}) == len(prepared),
                     "Two independent slots mixed resource bytes or local observation identity")
        for p in prepared:
            _write(p["root"] / f"m1-ack-{index}.json", {"schema": 1, "index": index, "phase": PHASES[index - 1]})
    for p in prepared:
        positives = [p["public"][index - 1] for index in (1, 2, 5, 7)]
        _require(len({item["composition"]["digest"] for item in positives}) == 4
                 and len({item["appliedResources"]["effectiveResources"]["digest"] for item in positives}) == 4,
                 "Actual fresh resource loads did not advance composition and resource content identity")
        p["child"].wait(timeout=45)
        _require(p["child"].returncode == 0, "Genuine M1 JVM failed after final checkpoint")
        p["result"] = _result(_json(p["root"] / "m1-result.json"), p["slot"], p["child"].pid, p["phases"])
    ended = service.state([p["active"] for p in prepared])
    _require(all((_item(ended, p) or {}).get("composition", {}).get("status") != "complete" for p in prepared),
             "Exited child retained complete composition")
    evidence["processExitRevokes"] = True
    evidence["freshResourceLoadsChangeContentIdentity"] = True
    return evidence


def verify(java, output, artifact_cache, runtime_java=None, runtime_artifact_cache=None):
    output = Path(output).absolute()
    output.parent.mkdir(parents=True, exist_ok=True)
    sources = _sources()
    report = {"schema": 1, "status": "failed", "sourceCommit": os.environ.get("GITHUB_SHA"),
              "scope": "one-live-JVM-production-M1-readers-with-controlled-world-application",
              "productionCaptureExercised": True, "productionRoutePreparationExercised": True,
              "productionReceiptWriters": True, "productionCompositionReaders": True,
              "controlledLeaseMetadata": True, "controlledLaunchMetadata": True,
              "nativeSuspendedHandoff": "NOT_RUN", "minecraftMainInvoked": False,
              "stockPluginDiscovery": False, "worldOpened": False, "liveWorldAcceptance": "NOT_RUN",
              "phaseDeadlineSeconds": PHASE_DEADLINE_SECONDS, "childAckDeadlineSeconds": CHILD_ACK_DEADLINE_SECONDS,
              "sourceSha256": {path.relative_to(ROOT).as_posix(): _digest(path) for path in sources}}
    children, streams, prepared = [], [], []
    temporary = tempfile.TemporaryDirectory(prefix="bm1-")
    try:
        work = Path(temporary.name).resolve() / "w"
        work.mkdir()
        cache = Path(artifact_cache).absolute()
        upstream = resources.consumer._upstream(java, work, cache, output.parent / "m1-processors.log")
        report.update({name: upstream[name] for name in ("upstream", "processed", "classes", "installer")})
        report["accessTransformers"] = resources._official_at(upstream)
        metadata = {}
        for name, builder in (("world", world_builder), ("config", config_builder), ("script", script_builder), ("mods", mod_builder)):
            artifact = work / (name + "-agent.jar")
            metadata[name] = builder.build(java, artifact)
            _require(artifact.read_bytes() == builder.ARTIFACT.read_bytes() and metadata[name] == _json(builder.METADATA),
                     "Shipped owned agent differs from exact source rebuild: " + name)
        report["agents"] = metadata
        engines, report["releasedNestedDependencies"] = _engines(upstream, work, cache)
        fixtures = _compile(java, work, upstream)
        actual_java, report["runtime"] = resources.native._runtime(java, work,
            Path(runtime_artifact_cache or ROOT / "artifacts/execution-runtime-inputs/java"), runtime_java)
        report["runtimeVersion"] = _run([resources.native._native_java(actual_java), "-version"])
        prepared = [_prepare(work, upstream, engines, fixtures, actual_java, slot) for slot in (0, 1)]
        for p in prepared:
            p["log"] = output.parent / f"m1-composition-{p['slot']}.log"
            stream = p["log"].open("wb")
            streams.append(stream)
            child = subprocess.Popen(p["command"], cwd=p["instance"], stdout=stream, stderr=subprocess.STDOUT)
            children.append(child)
            p["child"] = child
            _bind(p, child)
        report["integration"] = _drive(prepared)
        report["consumers"] = [{"slot": p["slot"], "result": p["result"], "observations": p["public"],
                                "productionReceipts": p["rawReceipts"], "effectiveCatalogs": p["catalogs"]} for p in prepared]
        report.update(status="passed", checks=list(CHECKS))
    except Exception as error:
        report["error"] = type(error).__name__ + ": " + str(error)
        report["failureDiagnostics"] = _failure_diagnostics(prepared)
        # Preserve the last successful live evidence before process cleanup so
        # a later failure can be diagnosed without changing or replaying it.
        report["partialConsumers"] = [{"slot": p["slot"], "phases": p["phases"], "observations": p["public"],
                                       "productionReceipts": p["rawReceipts"], "effectiveCatalogs": p["catalogs"]}
                                      for p in prepared]
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=15)
        for stream in streams:
            stream.close()
        try:
            temporary.cleanup()
        except OSError as error:
            report.update(status="failed", cleanupError=type(error).__name__ + ": " + str(error))
        output.write_text(json.dumps(report, ensure_ascii=True, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--java", default=shutil.which("java"), help="JDK 21 compiler and official installer processor JVM")
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/execution-m1-composition/verification.json")
    parser.add_argument("--artifact-cache", type=Path, default=ROOT / "artifacts/execution-datapack-inputs")
    parser.add_argument("--runtime-java")
    parser.add_argument("--runtime-artifact-cache", type=Path)
    args = parser.parse_args()
    java = shutil.which(args.java) if args.java else None
    if not java:
        parser.error("A full JDK 21 is required")
    result = verify(java, args.output, args.artifact_cache, args.runtime_java, args.runtime_artifact_cache)
    print(json.dumps({"status": result["status"], "checks": len(result.get("checks", [])), "output": str(args.output),
                      **({"error": result["error"]} if "error" in result else {})}, ensure_ascii=True))
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
