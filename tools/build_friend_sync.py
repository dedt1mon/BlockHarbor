"""Build with JDK 21, or --test the exact bundled Development adapter in an isolated JVM."""
import argparse
import hashlib
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "java/friend_sync"
BUNDLE = ROOT / "bundled/execution"
JAR = BUNDLE / "blockharbor-friend-sync.jar"
ASM = BUNDLE / "blockharbor-vanilla-lan.jar"


def compile_java(folder, output, *args):
    sources = sorted((SOURCE / folder).rglob("*.java"))
    subprocess.run(["java", "-m", "jdk.compiler/com.sun.tools.javac.Main",
                    "-proc:none", "-source", "8", "-target", "8", "-Xlint:-options",
                    "-encoding", "UTF-8", "-g:none", "-d", str(output),
                    *args, *map(str, sources)], check=True, timeout=60)


def fingerprint():
    h = hashlib.sha256()
    for src in sorted((SOURCE / "src").rglob("*.java")):
        h.update(src.name.encode() + b"\0" + src.read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest().encode("ascii")


def build(output):
    compile_java("src", output, "-cp", str(ASM))
    items = {
        "META-INF/MANIFEST.MF": b"Manifest-Version: 1.0\r\nPremain-Class: blockharbor.friend.FriendAgent\r\n\r\n",
        "META-INF/source.sha256": fingerprint(),
    }
    with zipfile.ZipFile(ASM) as z:
        for name in z.namelist():
            if name.startswith("bhv/chatpatch/asm/") or name == "META-INF/ASM-LICENSE.txt":
                items[name] = z.read(name)
    for path in output.rglob("*.class"):
        items[path.relative_to(output).as_posix()] = path.read_bytes()
    with zipfile.ZipFile(JAR, "w") as z:
        for name, data in sorted(items.items()):
            info = zipfile.ZipInfo(name, (2020, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            z.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    print("Pin in launcher/friend_adapter.py", hashlib.sha256(JAR.read_bytes()).hexdigest())


def test(output):
    with zipfile.ZipFile(JAR) as z:
        assert z.testzip() is None and z.read("META-INF/source.sha256") == fingerprint()
        assert all(n.startswith(("META-INF/", "bhv/chatpatch/asm/", "blockharbor/friend/"))
                   and "Harness" not in n for n in z.namelist())
    compile_java("test", output)
    subprocess.run(["java", "-cp", str(output), "blockharbor.friend.FriendHarness", str(JAR)],
                   check=True, timeout=65)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--test", action="store_true")
    options = parser.parse_args()
    with TemporaryDirectory() as temp:
        (test if options.test else build)(Path(temp))
