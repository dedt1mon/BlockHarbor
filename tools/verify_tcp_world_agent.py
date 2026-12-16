"""Rebuild shipped Vanilla observer bytes and verify exact Mojang consumers.

The CI gate uses a temporary rebuild and verified artifact cache. It does not
modify the shipped JAR/metadata or run Minecraft, Steam, accounts or graphics.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

try:
    from . import build_tcp_world_agent as builder
    from . import verify_world_join_agent as shared
except ImportError:
    import build_tcp_world_agent as builder
    import verify_world_join_agent as shared

ROOT = Path(__file__).resolve().parents[1]
REPORT_FORMAT = "BlockHarborTcpWorldAgentVerification/1"
PATCHED_CLIENT_SHA256 = "c18599d80ddf059ac0d300be939e66322a54b42698295d7500d22daa7f625d04"
UPSTREAM = {name: dict(shared.UPSTREAM[name]) for name in ("minecraft-client.jar", "minecraft-client-mappings.txt")}
GENUINE_SCOPE = "exact published client definitions, Mojang mappings, untouched original method bytecode and wrapper call order"
OWNED_SCOPE = "owned state, synchronous departure/publication race, wrapper verifier and private file contracts"


def validate_bundle(root=ROOT):
    """Pure source/JAR guard; no JVM, network or report mutation."""
    return builder.validate_bundle(root)


def _genuine_expected():
    members = [{"class": owner, "method": method, "runtimeClass": runtime_class, "runtimeMethod": runtime_method,
                "descriptor": descriptor, "classSha256": builder.launch.CLASS_HASHES[runtime_class]}
               for owner, method, descriptor, runtime_method, runtime_class, _flags, _spelling in builder.MEMBERS]
    for field, runtime_field, descriptor in (("level", "r", "Lfzf;"), ("screen", "y", "Lfod;")):
        members.append({"class": "net.minecraft.client.Minecraft", "field": field, "runtimeClass": "fgo", "runtimeField": runtime_field,
                        "descriptor": descriptor, "classSha256": builder.launch.CLASS_HASHES["fgo"]})
    return {"status": "passed", "clientSha256": builder.launch.CLIENT_SHA256, "mappingsSha256": builder.MAPPINGS_SHA256,
            "classPins": 9, "members": members, "wrappers": 5, "preservedMethods": 233,
            "patchedClassSha256": PATCHED_CLIENT_SHA256, "scope": GENUINE_SCOPE,
            "minecraft": "NOT_RUN", "steam": "NOT_RUN", "graphics": "NOT_RUN"}


def _completed(report, *, root=ROOT):
    """Accept completed evidence only for this exact source and shipped JAR."""
    shared._finite(report)
    keys = {"format", "schema", "status", "sourceCommit", "agentSha256", "sourceSha256", "sourceBuild",
            "ownedJvmContract", "upstream", "genuineMinecraft", "minecraft", "steam", "graphics"}
    if (type(report) is not dict or set(report) != keys or report["format"] != REPORT_FORMAT
            or type(report["schema"]) is not int or report["schema"] != 1 or report["status"] != "passed"
            or any(report[key] != "NOT_RUN" for key in ("minecraft", "steam", "graphics"))
            or report["sourceCommit"] is not None and (type(report["sourceCommit"]) is not str
                                                      or re.fullmatch(r"[a-f0-9]{40}", report["sourceCommit"]) is None)):
        raise ValueError("Incomplete Vanilla observer evidence")
    metadata = validate_bundle(root)
    if (report["agentSha256"] != metadata["sha256"] or report["sourceSha256"] != metadata["sourceSha256"]
            or report["upstream"] != UPSTREAM
            or report["sourceBuild"] != {"status": "passed", "byteForByte": True, "members": len(metadata["entriesSha256"])}
            or report["sourceBuild"]["byteForByte"] is not True):
        raise ValueError("Vanilla observer evidence is not bound to the shipped source/JAR")
    owned = report["ownedJvmContract"]
    if (type(owned) is not dict or set(owned) != {"checks", "nativeWindowsIo", "jvmVerification", "scope", "minecraft", "steam"}
            or type(owned["checks"]) is not int or owned["checks"] != 46
            or owned["nativeWindowsIo"] not in {"passed", "not-applicable"}
            or owned["jvmVerification"] != "-Xverify:all" or owned["scope"] != OWNED_SCOPE
            or owned["minecraft"] != "NOT_RUN" or owned["steam"] != "NOT_RUN"):
        raise ValueError("Incomplete owned Vanilla JVM contracts")
    if report["genuineMinecraft"] != _genuine_expected():
        raise ValueError("Incomplete exact Mojang Vanilla consumer contracts")
    return report


def read_report(path, *, root=ROOT):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 128 * 1024:
        raise ValueError("Invalid Vanilla observer report")
    return _completed(json.loads(path.read_text("utf-8"), object_pairs_hook=shared._unique), root=root)


def verify(java, output, artifact_cache):
    output = Path(output).resolve(); output.parent.mkdir(parents=True, exist_ok=True)
    metadata = validate_bundle(ROOT)
    report = {"format": REPORT_FORMAT, "schema": 1, "status": "failed", "sourceCommit": os.environ.get("GITHUB_SHA"),
              "agentSha256": metadata["sha256"], "sourceSha256": metadata["sourceSha256"],
              "minecraft": "NOT_RUN", "steam": "NOT_RUN", "graphics": "NOT_RUN"}
    try:
        with tempfile.TemporaryDirectory(prefix="tcp-world-verify-", dir=output.parent) as temporary:
            rebuilt = Path(temporary).resolve() / "agent.jar"
            expected = builder.build(java, rebuilt)
            if expected != metadata or rebuilt.read_bytes() != builder.ARTIFACT.read_bytes():
                raise ValueError("Vanilla observer does not rebuild byte-for-byte")
            report["sourceBuild"] = {"status": "passed", "byteForByte": True, "members": len(metadata["entriesSha256"])}
            cache = Path(artifact_cache).resolve()
            paths = {name: shared._fetch(cache, name, entry) for name, entry in UPSTREAM.items()}
            evidence = builder.verify(java, builder.ARTIFACT, client=paths["minecraft-client.jar"], mappings=paths["minecraft-client-mappings.txt"])
            if evidence["sourceSha256"] != metadata["sourceSha256"] or evidence["artifactSha256"] != metadata["sha256"]:
                raise ValueError("Observer source/JAR changed during verification")
            report.update(ownedJvmContract=evidence["contracts"], genuineMinecraft=evidence["genuine"], upstream=UPSTREAM, status="passed")
            _completed(report)
    except Exception as error:
        report.update(status="failed", failure=type(error).__name__ + ": " + str(error))
        output.write_text(json.dumps(report, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        raise
    output.write_text(json.dumps(report, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    print("PASS: reproducible Vanilla observer; owned JVM revocation races; exact genuine Mojang definitions and wrappers")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--java", default=shutil.which("java"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--artifact-cache", type=Path, default=ROOT / "artifacts/tcp-world-inputs")
    args = parser.parse_args()
    if not args.java:
        parser.error("A full Java 21 JDK is required")
    verify(args.java, args.output, args.artifact_cache)


if __name__ == "__main__":
    main()
