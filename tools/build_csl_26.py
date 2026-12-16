"""Rebuild the standalone BlockHarbor tab-overlay adapter with JDK 25.

No game/mod binaries or libraries are build inputs. Run with --check to compare
the compiled bytes and source hashes against the existing packaged artifacts.
"""
import argparse
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "java/csl_26/src/blockharbor/csl26/TabOverlayAdapter.java"
ARTIFACT = ROOT / "bundled/execution/blockharbor-csl-26.jar"
METADATA = ROOT / "launcher/csl_26_catalog.json"
MANIFEST = b"Manifest-Version: 1.0\r\nPremain-Class: blockharbor.csl26.TabOverlayAdapter\r\n\r\n"


def build():
    with tempfile.TemporaryDirectory() as work:
        subprocess.run(["javac", "-proc:none", "-g:none", "-encoding", "UTF-8", "--release", "17",
                        "-classpath", work, "-d", work, str(SOURCE)], check=True)
        members = {"META-INF/MANIFEST.MF": MANIFEST}
        for path in Path(work).rglob("*.class"):
            members[path.relative_to(work).as_posix()] = path.read_bytes()
    result = io.BytesIO()
    with zipfile.ZipFile(result, "w") as jar:
        for name, data in sorted(members.items()):
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            jar.writestr(info, data)
    return result.getvalue()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    data = build()
    record = {"file": ARTIFACT.relative_to(ROOT).as_posix(), "size": len(data),
              "sha256": hashlib.sha256(data).hexdigest(),
              "sourceSha256": {path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                               for path in (SOURCE, Path(__file__).resolve())}}
    if args.check:
        if ARTIFACT.read_bytes() != data or json.loads(METADATA.read_bytes()) != record:
            raise SystemExit("Rebuilt CSL adapter does not match the packaged artifact or its pins.")
    else:
        ARTIFACT.parent.mkdir(parents=True, exist_ok=True)
        ARTIFACT.write_bytes(data)
        METADATA.write_bytes((json.dumps(record, indent=2) + "\n").encode("utf-8"))
    print(record["sha256"], record["file"])


if __name__ == "__main__":
    main()
