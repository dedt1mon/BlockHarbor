"""Rebuild and verify every shipped byte of the owned execution world observer.

No network dependency is needed. This verifier also checks the generated
launcher metadata and executes the owned classfile/path contract harness.
Pinned NeoForge class origins and actual constructor guards are checked by
the separate execution-world smoke; a full Minecraft launch is not claimed.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import tempfile
from zipfile import ZipFile

try:
    from . import build_execution_world_agent as builder
except ImportError:
    import build_execution_world_agent as builder


ROOT = Path(__file__).resolve().parents[1]
MAX_ARCHIVE = 1024 * 1024
MAX_METADATA = 16384
# The reviewed /5 observer contains 66 compiled classes plus its manifest and
# license. This is only an intake bound: every member and the complete archive
# must still equal the independently rebuilt owned sources below.
MAX_MEMBERS = 68


def archive_members(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= MAX_ARCHIVE:
        raise ValueError("Invalid execution world observer JAR")
    members, folded = {}, set()
    with ZipFile(path) as archive:
        infos = archive.infolist()
        if not 1 <= len(infos) <= MAX_MEMBERS or sum(info.file_size for info in infos) > MAX_ARCHIVE:
            raise ValueError("Unexpected execution world observer JAR size")
        for info in infos:
            name = info.filename
            canonical = PurePosixPath(name)
            if (info.is_dir() or info.flag_bits & 1 or name != info.orig_filename
                    or name != canonical.as_posix() or canonical.is_absolute()
                    or not canonical.parts or any(part in {".", ".."} for part in canonical.parts)
                    or any(char in name for char in "\\:\0\r\n") or name.casefold() in folded
                    or not 0 <= info.file_size <= MAX_ARCHIVE):
                raise ValueError("Unexpected or duplicate execution world observer JAR member")
            members[name] = archive.read(info)
            folded.add(name.casefold())
    return members


def compare_artifacts(bundled, rebuilt):
    actual, expected = archive_members(bundled), archive_members(rebuilt)
    missing, extra = sorted(expected.keys() - actual.keys()), sorted(actual.keys() - expected.keys())
    changed = sorted(name for name in actual.keys() & expected.keys() if actual[name] != expected[name])
    if missing or extra or changed:
        raise ValueError("Execution world observer differs from source: "
                         + json.dumps({"missing": missing, "extra": extra, "changed": changed}))
    classes = {name: data for name, data in actual.items() if name.endswith(".class")}
    if not classes or any(len(data) < 8 or data[:4] != b"\xca\xfe\xba\xbe"
                          or int.from_bytes(data[6:8], "big") != builder.JAVA_RELEASE + 44
                          for data in classes.values()):
        raise ValueError("Execution world observer must contain Java 21 executable classes")
    if actual.get("META-INF/MANIFEST.MF") != builder.MANIFEST:
        raise ValueError("Execution world observer manifest differs from its startup-only contract")
    if Path(bundled).read_bytes() != Path(rebuilt).read_bytes():
        raise ValueError("Execution world observer JAR is not reproducible byte-for-byte")
    return {"comparedMembers": sorted(actual), "byteForByte": True}


def read_metadata(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= MAX_METADATA:
        raise ValueError("Invalid execution world observer metadata")

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate execution world observer metadata field")
            result[key] = value
        return result

    value = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    if not isinstance(value, dict):
        raise ValueError("Invalid execution world observer metadata object")
    return value


def verify(java, output, *, bundled=None, metadata=None):
    bundled = Path(bundled) if bundled is not None else builder.ARTIFACT
    metadata = Path(metadata) if metadata is not None else builder.METADATA
    with tempfile.TemporaryDirectory(prefix="blockharbor-world-observer-source-") as temporary:
        rebuilt = Path(temporary) / "blockharbor-world-observer.jar"
        expected = builder.build(java, rebuilt)
        result = compare_artifacts(bundled, rebuilt)
        if read_metadata(metadata) != expected:
            raise ValueError("Execution world observer metadata differs from its source build")
        contract = builder.contract_test(java, bundled)
        compiler = subprocess.run([str(java), "-version"], check=True, capture_output=True, text=True, timeout=15)
        report = {"schema": 1, "status": "passed", "sourceCommit": os.environ.get("GITHUB_SHA"),
                  "jdk": (compiler.stdout + compiler.stderr).strip(), "agentSha256": expected["sha256"],
                  "agentSha512": expected["sha512"], "sourceSha256": expected["sourceSha256"],
                  "jvmContract": "passed", "jvmContractDetails": contract, **result}
        output = Path(output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        print("PASS: owned world observer JAR and metadata match source byte-for-byte; JVM contract passed")
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--java", default=shutil.which("java"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--bundled", type=Path)
    parser.add_argument("--metadata", type=Path)
    args = parser.parse_args()
    if not args.java:
        parser.error("A JDK 21 java executable is required")
    verify(args.java, args.output, bundled=args.bundled, metadata=args.metadata)


if __name__ == "__main__":
    main()
