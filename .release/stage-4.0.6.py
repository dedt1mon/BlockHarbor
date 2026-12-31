"""Reassemble the exact reviewed binaries in a temporary directory on the release runner."""
import base64, hashlib, json, os, re, subprocess, sys, time, zipfile, zlib
from pathlib import Path, PurePosixPath

if not __debug__ or sys.argv[1:] not in ([], ["--setup"], ["--package"], ["--restart"]):
    raise SystemExit("Run without optimization, with at most one of --setup, --package or --restart")
target = Path(os.environ["RUNNER_TEMP"]) / "dist406"
target.mkdir(exist_ok=True)
manifest = json.loads(Path(".release/v4.0.6.json").read_text())
installer = "BlockHarbor-Setup-4.0.6.exe"
source = "BlockHarbor-4.0.6-Source.zip"
package = "BlockHarbor-4.0.6.bhupdate"
names = {installer,source,package,"BlockHarbor-4.0.6-Win64.zip","BlockHarbor-update.json"}
if set(manifest) != names:
    raise ValueError("Unexpected release assets")
def get(oid):
    if not re.fullmatch('[0-9a-f]{40}', oid):
        raise ValueError('Invalid blob ID')
    for attempt in range(4):
        try:
            content = subprocess.check_output(["gh","api","repos/dedt1mon/BlockHarbor/git/blobs/"+oid,"--jq",".content"],timeout=70)
            return base64.b64decode(content)
        except subprocess.SubprocessError:
            if attempt==3: raise
            time.sleep(3*(attempt+1))
def write(name, inventory=manifest):
    spec=inventory[name]
    digest=hashlib.sha256()
    with (target/name).open("wb") as stream:
        for oid in spec["blobs"]:
            chunk=get(oid)
            digest.update(chunk)
            stream.write(chunk)
    if digest.hexdigest()!=spec["sha256"] or (target/name).stat().st_size!=spec["size"]:
        raise ValueError("Digest or length mismatch for "+name)
    print("Verified",name,digest.hexdigest(),flush=True)
if sys.argv[1:]==["--restart"]:
    # An isolated Windows job stages a test-only launcher with the new code
    # reporting 4.0.5. Neither this binary nor its compressed form may ship.
    fixture=json.loads(Path(".release/restart-4.0.6.json").read_bytes())
    compressed="RestartTest.z"
    if set(fixture)!={compressed}:
        raise ValueError("Unexpected test fixtures")
    write(package)
    write(compressed, fixture)
    binary=zlib.decompress((target/compressed).read_bytes())
    expected=fixture[compressed]["exe_sha256"]
    if hashlib.sha256(binary).hexdigest()!=expected:
        raise ValueError("Restart test executable digest mismatch")
    (target/"RestartTest.exe").write_bytes(binary)
    (target/compressed).unlink()
    print("Verified RestartTest.exe",expected,flush=True)
    sys.exit(0)
if sys.argv[1:]==["--package"]:
    write(package)
    sys.exit(0)
if sys.argv[1:]==["--setup"]:
    write(installer)
    sys.exit(0)
with (target/"SHA256SUMS.txt").open("w",encoding="ascii",newline="\n") as sums:
    for name in sorted(names):
        write(name)
        print(manifest[name]["sha256"],name,sep="  ",file=sums)
if {p.name for p in target.iterdir()} != names | {"SHA256SUMS.txt"}:
    raise ValueError("Unexpected files in the publication directory")
with zipfile.ZipFile(target/source) as archive:
    entries=archive.infolist()
    assert len(entries)==610 and len({n.filename for n in entries})==610
    for entry in entries:
        parts=PurePosixPath(entry.filename).parts
        assert len(parts)>=2 and parts[0]=="BlockHarbor-4.0.6-Source"
        assert not any(p.lower() in {"..",".git",".github",".release"} for p in parts)
        path=Path(*parts[1:])
        assert path.is_file() and not path.is_symlink() and path.read_bytes()==archive.read(entry), str(path)
print("All 610 source files match the release commit")
assert json.loads((target/"BlockHarbor-update.json").read_text())["installer"]==dict(name=installer,sha256=manifest[installer]["sha256"],size=manifest[installer]["size"])

import runpy
feed = json.loads((target/"BlockHarbor-update.json").read_bytes())
assert feed["format"]==1 and feed["version"]=="4.0.6" and feed["minDataSchema"]<=2<=feed["maxDataSchema"]
assert feed["package"]==dict(name=package,sha256=manifest[package]["sha256"],size=manifest[package]["size"])
records=runpy.run_path("tools/build_setup.py")["wizard_records"]((target/installer).read_bytes())
inner,=(data for data in records if data.startswith(b"BHUPD1\r\n"))
assert inner==(target/package).read_bytes()
print("PASS signed update is the exact installer payload and matches the public feed")
