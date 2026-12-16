"""Build BlockHarbor's local Vanilla skin adapter and its exact client pins.

The adapter needs Java 8-compatible class files. Rebuilding uses a JDK 17–25
and the exact Maven org.ow2.asm:asm:9.9.1 JAR. Clients are only read to derive
hashes. No Minecraft classes or artwork are redistributed.
"""
import argparse
from io import BytesIO
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "java/vanilla_skin"
SOURCES = sorted((BASE / "src/blockharbor/skin").glob("*.java"))
ARTIFACT = ROOT / "bundled/execution/blockharbor-vanilla-skin.jar"
METADATA = ROOT / "launcher/vanilla_skin_catalog.json"
ASM_DIGEST = "6f3828a215c920059a5efa2fb55c233d6c54ec5cadca99ce1b1bdd10077c7ddd"
ASM = "org/objectweb/asm/"
PRIVATE = "bhv/skinpatch/asm/"
MANIFEST = b"Manifest-Version: 1.0\r\nPremain-Class: blockharbor.skin.SkinAgent\r\n\r\n"


def build(asm, target):
    if hashlib.sha256(asm.read_bytes()).hexdigest() != ASM_DIGEST:
        raise ValueError("Expected org.ow2.asm:asm:9.9.1")
    members = {"META-INF/MANIFEST.MF": MANIFEST, "META-INF/ASM-LICENSE.txt": (BASE / "ASM-LICENSE.txt").read_bytes()}
    with tempfile.TemporaryDirectory() as temporary:
        subprocess.run(["javac", "--release", "8", "-Xlint:all,-options,-classfile", "-Werror", "-proc:none", "-g:none",
                        "-encoding", "UTF-8", "-cp", str(asm), "-d", temporary, *map(str, SOURCES)], check=True, timeout=60)
        for path in Path(temporary).rglob("*.class"):
            members[path.relative_to(temporary).as_posix()] = path.read_bytes()
    with zipfile.ZipFile(asm) as archive:
        for name in archive.namelist():
            if name.startswith(ASM) and name.endswith(".class"):
                members[name] = archive.read(name)
    # The two packages have equal byte lengths. Retain constant lengths, JVM
    # descriptors and offsets while avoiding collisions with a game's own ASM.
    if len(ASM) != len(PRIVATE):
        raise AssertionError()
    with zipfile.ZipFile(target, "w") as result:
        for name, data in sorted(members.items()):
            info = zipfile.ZipInfo(name.replace(ASM, PRIVATE))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            result.writestr(info, data.replace(ASM.encode(), PRIVATE.encode()))


def route(client, version):
    with zipfile.ZipFile(client) as jar:
        candidates = []
        for name in jar.namelist():
            if not name.endswith(".class") or ("/" in name and "SkinManager" not in name):
                continue
            data = jar.read(name)
            if tuple(map(int, version.split("."))) < (1, 7, 6):
                match = all(key in data for key in (b"java/net/HttpURLConnection", b"javax/imageio/ImageIO",
                                                     b"openConnection", b"java/lang/Thread"))
            elif version == "1.20.2":
                match = name == "gaf.class" and b"(Lcom/mojang/authlib/GameProfile;Lgaf$c;)" in data
            elif b"getPackedTextures" in data:
                match = b"(Ljava/util/UUID;Lcom/mojang/authlib/minecraft/MinecraftProfileTextures;)" in data
            else:
                match = all(key in data for key in (b"com/mojang/authlib/minecraft/MinecraftSessionService",
                                                     b"getTextures", b"putAll"))
            if match:
                candidates.append((name[:-6], hashlib.sha256(data).hexdigest()))
    if len(candidates) != 1:
        raise ValueError(f"Unexpected skin method for {version} {candidates!r}")
    return {"class": candidates[0][0], "sha256": candidates[0][1]}


def release_pins(directory, lock):
    if __package__:
        from .vanilla_inputs import Inputs
    else:
        from vanilla_inputs import Inputs
    inputs = Inputs(directory, lock)
    # All inputs are pinned with independent SHA-256 before decoding.
    # SHA-1 is also the Mojang manifest's legacy content identifier.
    manifest = json.loads(inputs.read("manifest.json"))
    versions = [item for item in manifest["versions"] if item["type"] == "release"]
    pins = {}
    for entry in versions:
        version = entry["id"]
        client = inputs.read(version + ".jar")
        spec = inputs.read(version + ".json")
        if hashlib.sha1(spec, usedforsecurity=False).hexdigest() != entry["sha1"]:
            raise ValueError(f"Wrong release metadata for {version}")
        expected = json.loads(spec)["downloads"]["client"]["sha1"]
        if hashlib.sha1(client, usedforsecurity=False).hexdigest() != expected:
            raise ValueError(f"Wrong client for {version}")
        pins[version] = route(BytesIO(client), version)
    return pins


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("asm", type=Path)
    parser.add_argument("--clients", type=Path, help="Folder containing manifest.json and VERSION.json + VERSION.jar")
    parser.add_argument("--client-sha256", type=Path, help="Reviewed JSON filename-to-SHA256 lock, required with --clients")
    args = parser.parse_args()
    pins = release_pins(args.clients, args.client_sha256) if args.clients else json.loads(METADATA.read_bytes())["releases"]
    build(args.asm, ARTIFACT)
    record = {"file": ARTIFACT.relative_to(ROOT).as_posix(), "size": ARTIFACT.stat().st_size,
              "sha256": hashlib.sha256(ARTIFACT.read_bytes()).hexdigest(),
              "sourceSha256": {path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                               for path in (*SOURCES, BASE / "ASM-LICENSE.txt", Path(__file__).resolve())},
              "releases": pins}
    METADATA.write_bytes((json.dumps(record, indent=2) + "\n").encode())


if __name__ == "__main__":
    main()
