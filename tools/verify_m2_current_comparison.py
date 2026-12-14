"""Compare genuine M1 consumers in two independent live JVM fixtures.

The original FML config, KubeJS script and effective-resource producers write
their own receipts. Actual process births, liveness, receipt freshness and
catalog bytes are checked by the production observer and comparison service.
The testharness launch metadata is deliberately not a production game recipe:
execution comparison must remain unconfirmed, even while the other four
content components match. This does not run Minecraft.main or open a world.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from launcher import run_current_comparison as comparison, run_world_observation as worlds
from tools import verify_execution_m1_composition as m1

COMPONENTS = ("sharedConfigs", "scripts", "serverConfig", "worldResources")
CHECKS = (
    "authenticated-consumers-and-owned-agent-rebuilds",
    "independent-live-processes-and-owned-source-authority",
    "equal-current-content-with-different-process-world-identities",
    "controlled-execution-recipe-never-promoted-to-production-match",
    "cold-reader-rejects-historical-current-comparison",
    "real-heartbeat-expiry-removes-comparison",
    "content-equality-survives-independent-association-generation",
    "changed-applied-resource-bytes-produce-different-comparison",
    "equal-reload-content-recovers-component-match",
    "terminal-provider-revocation-survives-byte-reversion",
    "new-manager-recovers-current-resource-comparison",
    "closed-world-revokes-current-comparison",
    "reopened-world-content-compares-with-new-local-identities",
    "process-exit-revokes-current-comparison",
    "private-content-fingerprints-are-never-exported",
)
SCOPE = {"productionCurrentComparison": True, "productionM1Readers": True,
         "productionReceiptWriters": True, "actualProcessIdentity": True,
         "controlledLaunchMetadata": True, "controlledWorldApplication": True,
         "productionExecutionComparison": False, "minecraftMainInvoked": False,
         "stockPluginDiscovery": False, "worldOpened": False, "liveWorldAcceptance": "NOT_RUN",
         "nativeSuspendedHandoff": "NOT_RUN"}


def _require(condition, message):
    m1._require(condition, message)


def _sources():
    return sorted({*m1._sources(), Path(__file__).resolve(), ROOT / "launcher/run_current_comparison.py"})


def _checked(value, expected):
    """The public result carries statuses only, never raw producer values."""
    validated = comparison.validate_public(value)
    _require(validated == value, "Invalid production current-comparison schema")
    _require(value["components"] == expected, "Unexpected current component comparison: " + json.dumps(value, sort_keys=True))
    _require(value["compositionMatch"] != "exact", "Controlled execution metadata became a full production match")
    _require(value["shareable"] is False and value["compatibility"] == "unconfirmed",
             "Comparison granted compatibility or transfer authority")
    return value


def _active(prepared):
    return [p["active"] for p in prepared]


def _compare(service, prepared):
    return service.compare(_active(prepared), *(p["active"]["runId"] for p in prepared))


def _wait_phase(p, index, *, timeout=60):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if p["child"].poll() is not None:
            raise RuntimeError("Live comparison JVM ended before checkpoint: " +
                               p["log"].read_text("utf-8", errors="replace")[-16000:])
        path = m1._phase_path(p["root"], index)
        if path.is_file():
            value = m1._json(path)
            phase = m1._phase(value, index, 0, p["child"].pid, p["phases"])
            p["phases"].append(phase)
            return phase
        time.sleep(.1)
    raise TimeoutError("Genuine comparison phase did not arrive")


def _advance(p, index):
    _require(len(p["phases"]) == index - 1, "Out-of-order fixture advancement")
    previous = index - 1
    m1._write(p["root"] / f"m1-ack-{previous}.json",
              {"schema": 1, "index": previous, "phase": m1.PHASES[previous - 1]})
    return _wait_phase(p, index)


def _poll(service, prepared, expected, *, timeout=40):
    for p in prepared:
        p["_diagnosticObserver"] = service
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = _compare(service, prepared)
        if last.get("components") == expected:
            return _checked(last, expected)
        if any(p["child"].poll() is not None for p in prepared):
            raise RuntimeError("Comparison consumer ended before the current-state check")
        time.sleep(.15)
    raise AssertionError("Current readers did not reach expected comparison: " + json.dumps(last, sort_keys=True))


def _coherent_current(service, prepared, expected):
    """Keep the phase snapshot and comparison from one successful poll attempt.

    These are independently checked reads, not a promise that a later state()
    remains complete while auxiliary producers publish their next heartbeat.
    Both readiness conditions share the existing M1 poll's single deadline.
    """
    latest = {"state": None, "comparison": None}

    def ready(state):
        latest["state"] = state
        latest["comparison"] = _compare(service, prepared)
        if latest["comparison"].get("components") != expected:
            return False
        _checked(latest["comparison"], expected)
        return all(m1._matches(m1._item(state, p), p["phases"][-1]) for p in prepared)

    try:
        state = m1._poll(service, prepared, ready, timeout=40)
    except AssertionError as error:
        # Preserve the last reads; diagnostics must not poll again or turn a
        # transient/invalid observation into different evidence after failure.
        raise AssertionError(str(error) + "\nLast current checkpoint: " +
                             json.dumps(latest, sort_keys=True)) from error
    return state, latest["comparison"]


def _assert_distinct_identities(state, prepared):
    first = [m1._item(state, p) for p in prepared]
    _require(all(item["composition"]["status"] == "complete" for item in first)
             and len({item["composition"]["digest"] for item in first}) == 2
             and len({item["worldSessionId"] for item in first}) == 2,
             "Local identities must differ while content components match\nAccepted public state: " +
             json.dumps(state, sort_keys=True))
    return first


def _assert_reopened_identities(reopened, prepared, first):
    _require(all(m1._item(reopened, p)["worldSessionId"] != old["worldSessionId"]
                 for p, old in zip(prepared, first)),
             "Reopened worlds reused their original local identity\nAccepted public state: " +
             json.dumps(reopened, sort_keys=True))


def _drive(prepared):
    _require(len(prepared) == 2 and len({p["active"]["runId"] for p in prepared}) == 2
             and len({p["active"]["profile"] for p in prepared}) == 2
             and len({p["child"].pid for p in prepared}) == 2, "Fixture identities must be independent")
    for p in prepared:
        _wait_phase(p, 1)
    service = worlds.WorldObservations(prepared[0]["stateRoot"])
    equal = {"execution": "unknown", **dict.fromkeys(COMPONENTS, "exact")}
    unavailable = dict.fromkeys(comparison.COMPONENTS, "unavailable")
    state, current = _coherent_current(service, prepared, equal)
    timeline = [{"phase": "same-content", "comparison": current}]
    first = _assert_distinct_identities(state, prepared)
    source_ids = [p["revision"]["modInputs"]["snapshotId"] for p in prepared]
    _require(len(set(source_ids)) == 1, "Two consumers must start with identical captured selected inputs")
    restarted = worlds.WorldObservations(prepared[0]["stateRoot"])
    cold = _checked(_compare(restarted, prepared), unavailable)
    timeline.append({"phase": "cold-reader", "comparison": cold})
    _poll(restarted, prepared, equal)
    service = restarted

    left = prepared[0]
    before = m1._receipts(left)
    (left["root"] / "m1-pause-heartbeat").write_bytes(b"pause owned comparison fixture\n")
    deadline = time.monotonic() + worlds.TTL_SECONDS + 1.5
    while time.monotonic() < deadline:
        service.state(_active(prepared))
        time.sleep(.15)
    timeline.append({"phase": "expired-world", "comparison": _checked(_compare(service, prepared), unavailable)})
    expired_sequence = m1._receipts(left)["world"]["sequence"]
    _require(0 <= expired_sequence - before["world"]["sequence"] <= 2,
             "Controlled pause did not stop the original world heartbeat")
    (left["root"] / "m1-pause-heartbeat").unlink()
    timeline.append({"phase": "fresh-equal-content", "comparison": _poll(service, prepared, equal)})
    after = m1._receipts(left)
    _require(after["world"]["sequence"] > expired_sequence
             and after["scripts"]["generation"] > before["scripts"]["generation"]
             and after["scripts"]["scopes"] == before["scripts"]["scopes"],
             "Actual association generation must change without changing scope content")

    _advance(left, 2)
    changed = {**equal, "worldResources": "different"}
    timeline.append({"phase": "different-resource-content", "comparison": _poll(service, prepared, changed)})
    _advance(prepared[1], 2)
    timeline.append({"phase": "equal-reload", "comparison": _poll(service, prepared, equal)})
    missing_resource = {**equal, "worldResources": "unavailable"}
    for index in (3, 4):
        _advance(left, index)
        timeline.append({"phase": m1.PHASES[index - 1], "comparison": _poll(service, prepared, missing_resource)})
    _advance(left, 5)
    timeline.append({"phase": "new-manager-different-content", "comparison": _poll(service, prepared, changed)})
    for index in (3, 4, 5):
        _advance(prepared[1], index)
    timeline.append({"phase": "new-manager-equal-content", "comparison": _poll(service, prepared, equal)})
    _advance(left, 6)
    timeline.append({"phase": "one-world-closed", "comparison": _poll(service, prepared, unavailable)})
    _advance(prepared[1], 6)
    timeline.append({"phase": "both-worlds-closed", "comparison": _poll(service, prepared, unavailable)})
    _advance(left, 7)
    _advance(prepared[1], 7)
    reopened, current = _coherent_current(service, prepared, equal)
    timeline.append({"phase": "reopened-equal-content", "comparison": current})
    _assert_reopened_identities(reopened, prepared, first)
    for p in prepared:
        m1._write(p["root"] / "m1-ack-7.json", {"schema": 1, "index": 7, "phase": m1.PHASES[6]})
    for p in prepared:
        p["child"].wait(timeout=45)
        _require(p["child"].returncode == 0, "Genuine current-comparison JVM failed")
        p["result"] = m1._result(m1._json(p["root"] / "m1-result.json"), 0, p["child"].pid, p["phases"])
    timeline.append({"phase": "processes-exited", "comparison": _checked(_compare(service, prepared), unavailable)})
    return {"timeline": timeline, "sourceInputsEqual": True, "processAndWorldIdentitiesDistinct": True,
            "scriptGenerationBeforePause": before["scripts"]["generation"],
            "scriptGenerationAfterPause": after["scripts"]["generation"],
            "executionScope": "controlled-testharness-unconfirmed"}


def verify(java, output, artifact_cache, runtime_java=None, runtime_artifact_cache=None):
    output = Path(output).absolute()
    output.parent.mkdir(parents=True, exist_ok=True)
    sources = _sources()
    report = {"schema": 1, "status": "failed", "sourceCommit": os.environ.get("GITHUB_SHA"),
              "scope": dict(SCOPE), "sourceSha256": {path.relative_to(ROOT).as_posix(): m1._digest(path)
                                                       for path in sorted(sources)}}
    children, streams, prepared = [], [], []
    temporary = tempfile.TemporaryDirectory(prefix="bm2-")
    try:
        work = Path(temporary.name).resolve() / "w"
        work.mkdir()
        cache = Path(artifact_cache).absolute()
        upstream = m1.resources.consumer._upstream(java, work, cache, output.parent / "m2-processors.log")
        report.update({name: upstream[name] for name in ("upstream", "processed", "classes", "installer")})
        report["accessTransformers"] = m1.resources._official_at(upstream)
        agents = {}
        for name, builder in (("world", m1.world_builder), ("config", m1.config_builder),
                              ("script", m1.script_builder), ("mods", m1.mod_builder)):
            artifact = work / (name + "-agent.jar")
            agents[name] = builder.build(java, artifact)
            _require(artifact.read_bytes() == builder.ARTIFACT.read_bytes()
                     and agents[name] == m1._json(builder.METADATA), "Owned agent differs from exact source rebuild")
        report["agents"] = agents
        engines, report["releasedNestedDependencies"] = m1._engines(upstream, work, cache)
        fixtures = m1._compile(java, work, upstream)
        actual_java, report["runtime"] = m1.resources.native._runtime(java, work,
            Path(runtime_artifact_cache or ROOT / "artifacts/execution-runtime-inputs/java"), runtime_java)
        report["runtimeVersion"] = m1._run([m1.resources.native._native_java(actual_java), "-version"])
        # Two distinct profiles and actual children, deliberately the same
        # semantic fixture slot. No source receipt or process identity is copied.
        prepared = [m1._prepare(work, upstream, engines, fixtures, actual_java, 0) for _ in range(2)]
        for index, p in enumerate(prepared):
            p["log"] = output.parent / f"m2-current-comparison-{index}.log"
            stream = p["log"].open("wb")
            streams.append(stream)
            child = subprocess.Popen(p["command"], cwd=p["instance"], stdout=stream, stderr=subprocess.STDOUT)
            children.append(child)
            p["child"] = child
            m1._bind(p, child)
        report["integration"] = _drive(prepared)
        report["consumers"] = [{"result": p["result"], "phases": p["phases"]} for p in prepared]
        report.update(status="passed", checks=list(CHECKS))
    except Exception as error:
        report["error"] = type(error).__name__ + ": " + str(error)
        report["failureDiagnostics"] = m1._failure_diagnostics(prepared)
        report["partialConsumers"] = [{"phases": p["phases"]} for p in prepared]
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
    parser.add_argument("--java", default=shutil.which("java"))
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/m2-current-comparison/verification.json")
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
