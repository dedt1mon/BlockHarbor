"""Reassemble the exact reviewed binaries in a temporary directory on the release runner."""
import base64, hashlib, json, os, re, subprocess, sys, time, zipfile
from pathlib import Path, PurePosixPath

target = Path(os.environ["RUNNER_TEMP"]) / "dist401"
target.mkdir(exist_ok=True)
manifest = json.loads(Path(".release/v4.0.1.json").read_text())
installer = "BlockHarbor-Setup-4.0.1.exe"
source = "BlockHarbor-4.0.1-Source.zip"
names = {installer,source,"BlockHarbor-4.0.1-Win64.zip","BlockHarbor-update.json"}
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
def write(name):
    spec=manifest[name]
    digest=hashlib.sha256()
    with (target/name).open("wb") as stream:
        for oid in spec["blobs"]:
            chunk=get(oid)
            digest.update(chunk)
            stream.write(chunk)
    if digest.hexdigest()!=spec["sha256"] or (target/name).stat().st_size!=spec["size"]:
        raise ValueError("Digest or length mismatch for "+name)
    print("Verified",name,digest.hexdigest(),flush=True)
if sys.argv[1:]==["--setup"]:
    write(installer)
    sys.exit(0)
with (target/"SHA256SUMS.txt").open("w",encoding="ascii",newline="\n") as sums:
    for name in sorted(names):
        write(name)
        print(manifest[name]["sha256"],name,sep="  ",file=sums)
with zipfile.ZipFile(target/source) as archive:
    entries=archive.infolist()
    assert len(entries)==600 and len({n.filename for n in entries})==600
    for entry in entries:
        parts=PurePosixPath(entry.filename).parts
        assert len(parts)>=2 and parts[0]=="BlockHarbor-4.0.1-Source"
        assert not any(p.lower() in {"..",".git",".github",".release"} for p in parts)
        path=Path(*parts[1:])
        assert path.is_file() and not path.is_symlink() and path.read_bytes()==archive.read(entry), str(path)
print("All 600 source files match the release commit")
assert json.loads((target/"BlockHarbor-update.json").read_text())["installer"]==dict(name=installer,sha256=manifest[installer]["sha256"],size=manifest[installer]["size"])
