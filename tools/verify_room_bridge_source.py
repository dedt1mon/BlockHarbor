"""Rebuild every owned bridge class/resource and verify the shipped JAR.

The pinned e4steam API is compile-only. All JAR members are compared, with one
documented allowance: the older shipped JAR predates the root MIT license, which
is now included separately in the application and in newly compiled JARs.
"""

from __future__ import annotations

import argparse
from datetime import timezone
from email.utils import parsedate_to_datetime
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.request import urlopen
from zipfile import ZipFile

try:
    from . import build_room_bridge
except ImportError:
    import build_room_bridge


ROOT = Path(__file__).resolve().parents[1]
API_URL = "https://repo.maven.apache.org/maven2/io/github/kamilhik/e4steam-api/1.1.0/e4steam-api-1.1.0.jar"
MAX_ARCHIVE = 4 * 1024 * 1024


def download_api():
    """Fetch only the pinned official compile API, within a bounded retry budget."""
    deadline = time.monotonic() + 120
    for attempt in range(1, 4):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Official compile-only API download exhausted its 120-second budget")
        try:
            with urlopen(API_URL, timeout=min(45, remaining)) as response:
                data = response.read(MAX_ARCHIVE + 1)
        except HTTPError as error:
            try:
                if error.code not in (429, 502, 503, 504):
                    raise
                if attempt == 3:
                    print(f"Official Maven HTTP {error.code}: all 3 compile-only API attempts failed.", file=sys.stderr, flush=True)
                    raise
                delay = ((30, 60) if error.code == 429 else (5, 15))[attempt - 1]
                retry_after = (error.headers.get("Retry-After", "") if error.headers else "").strip()
                if retry_after.isascii() and retry_after.isdecimal():
                    delay = float(retry_after)
                elif retry_after:
                    try:
                        when = parsedate_to_datetime(retry_after)
                        if when.tzinfo is None:
                            when = when.replace(tzinfo=timezone.utc)
                        delay = max(0, when.timestamp() - time.time())
                    except (ValueError, TypeError, OverflowError):
                        pass  # An invalid header does not replace the bounded default backoff.
                remaining = deadline - time.monotonic()
                if delay >= remaining:
                    raise TimeoutError("Official Maven HTTP " + str(error.code)
                                       + ": retry delay leaves no time within the 120-second budget; no early retry") from error
                print(f"Temporary official Maven HTTP {error.code}; compile-only API retry {attempt + 1}/3 in {delay:g}s.",
                      file=sys.stderr, flush=True)
            finally:
                error.close()
            time.sleep(delay)
            continue
        if len(data) > MAX_ARCHIVE:
            raise ValueError("Official compile-only API exceeds MAX_ARCHIVE")
        if hashlib.sha256(data).hexdigest() != build_room_bridge.API_SHA256:
            raise ValueError("Official compile-only API failed its pinned SHA-256 check")
        if time.monotonic() > deadline:
            raise TimeoutError("Official compile-only API download exhausted its 120-second budget")
        return data


def archive_members(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_ARCHIVE:
        raise ValueError("Invalid bridge JAR file")
    members = {}
    with ZipFile(path) as archive:
        infos = archive.infolist()
        if not 1 <= len(infos) <= 64 or sum(info.file_size for info in infos) > MAX_ARCHIVE:
            raise ValueError("Unexpected bridge JAR contents")
        for info in infos:
            name = info.filename
            parts = PurePosixPath(name).parts
            if (info.is_dir() or info.flag_bits & 1 or name != info.orig_filename
                    or name != PurePosixPath(name).as_posix() or PurePosixPath(name).is_absolute()
                    or not parts or any(part in {".", ".."} for part in parts)
                    or any(char in name for char in "\\:\0\r\n")
                    or name.casefold() in {entry.casefold() for entry in members}
                    or info.file_size < 0 or info.file_size > MAX_ARCHIVE):
                raise ValueError("Unexpected or duplicate bridge JAR member")
            members[name] = archive.read(info)
    return members


def compare_artifacts(bundled, rebuilt, *, license_path=ROOT / "LICENSE"):
    actual, expected = archive_members(bundled), archive_members(rebuilt)
    missing = set(expected) - set(actual)
    license_omitted = missing == {"META-INF/LICENSE"}
    if license_omitted:
        license_path = Path(license_path)
        if not license_path.is_file() or expected["META-INF/LICENSE"] != license_path.read_bytes():
            raise ValueError("Only the exact published root license may be absent from the older JAR")
        missing.clear()
    extra = set(actual) - set(expected)
    changed = sorted(name for name in actual.keys() & expected.keys() if actual[name] != expected[name])
    if missing or extra or changed:
        raise ValueError("The bundled bridge differs from its source build: "
                         + json.dumps({"missing": sorted(missing), "extra": sorted(extra), "changed": changed}))
    if not any(name.endswith(".class") for name in actual):
        raise ValueError("The bridge source verification requires executable classes")
    return {"comparedMembers": sorted(actual), "rootLicenseProvidedSeparately": license_omitted}


def verify(java, output, api=None):
    bundled = ROOT / "bundled/bridge/blockharbor-room-status.jar"
    with tempfile.TemporaryDirectory(prefix="blockharbor-bridge-source-") as temporary:
        temporary = Path(temporary)
        if api is None:
            api = temporary / "e4steam-api-1.1.0.jar"
            api.write_bytes(download_api())
        rebuilt = temporary / "blockharbor-room-status.jar"
        build = build_room_bridge.build(api, java, rebuilt)
        result = compare_artifacts(bundled, rebuilt)
        # Exercise the exact shipped classes against the real dependency API.
        build_room_bridge.contract_test(api, java, bundled)
        compiler = subprocess.run([str(java), "-version"], check=True, capture_output=True, text=True, timeout=15)
        report = {"schema": 1, "status": "passed", "sourceCommit": os.environ.get("GITHUB_SHA"),
                  "jdk": (compiler.stdout + compiler.stderr).strip(), "apiSha256": build["apiSha256"],
                  "bundledSha512": hashlib.sha512(bundled.read_bytes()).hexdigest(),
                  "rebuiltSha512": build["sha512"], "jvmContract": "passed", **result,
                  "sourceSha256": {str(path.relative_to(ROOT)).replace("\\", "/"): hashlib.sha256(path.read_bytes()).hexdigest()
                                   for path in (ROOT / "bridge/src/blockharbor/bridge/RoomStatusAddon.java",
                                                ROOT / "bridge/fabric.mod.json",
                                                ROOT / "bridge/test/blockharbor/bridge/RoomStatusHarness.java",
                                                ROOT / "tools/build_room_bridge.py")}}
        output = Path(output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print("PASS: every shipped bridge class and resource matches the source build; real JVM contract passed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--java", default=shutil.which("java"))
    parser.add_argument("--api", type=Path, help="Previously downloaded official pinned compile-only API")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not args.java:
        parser.error("A JDK with jdk.compiler is required")
    verify(args.java, args.output, args.api)


if __name__ == "__main__":
    main()
