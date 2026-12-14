"""Verify the owned join adapter and exact genuine e4steam/Minecraft consumer contracts.

No Steam client, player account, Minecraft window or successful game join is
simulated by this gate. Genuine producer bytes and official Mojang mappings are
read independently; the state/IPC/wrapper JVM harness uses clearly owned data.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import struct
import subprocess
import tempfile
import urllib.request
import zipfile

try:
    from . import build_world_join_agent as builder
except ImportError:
    import build_world_join_agent as builder

ROOT = Path(__file__).resolve().parents[1]
REPORT_FORMAT = "BlockHarborWorldJoinAgentVerification/1"
RUNTIME = "link/e4steam/steam/SteamRuntime"
HELPER = "blockharbor/join/bridge/JoinBridge"
PATCHED_RUNTIME_SHA256 = "40e1199f4289d13d7c82cdbc61f5625118c671bce8023ad7f76294c917064e43"
MINECRAFT_SCOPE = "Genuine Mojang client bytecode and official mapping member contracts; runtime uses the M1 authenticated NeoForge Minecraft union"
MINECRAFT_MEMBER_PINS = (
    ("net.minecraft.client.Minecraft", "getInstance", "method", "()Lfgo;", "81b000661c1cc805209d409115897067cfe44987cc452c43767a26f8468748eb"),
    ("net.minecraft.client.Minecraft", "getSingleplayerServer", "method", "()Lguo;", "81b000661c1cc805209d409115897067cfe44987cc452c43767a26f8468748eb"),
    ("net.minecraft.client.Minecraft", "level", "field", "Lfzf;", "81b000661c1cc805209d409115897067cfe44987cc452c43767a26f8468748eb"),
    ("net.minecraft.client.server.IntegratedServer", "getPort", "method", "()I", "753c4a56caee657197105279745b8645c19603241d22031c4f7882a75079e818"),
    ("net.minecraft.server.MinecraftServer", "getPlayerList", "method", "()Laur;", "8ce674270a27e02aae69bd6c5a3cd2fad8f2181fbb92349d882251e9db65faef"),
    ("net.minecraft.server.players.PlayerList", "getPlayers", "method", "()Ljava/util/List;", "d2d3752c16b4db3c63d3c2c909b02186394894f052cec6be4fc4f36a06d37c11"),
    ("net.minecraft.server.level.ServerPlayer", "connection", "field", "Laru;", "dd2eda5581be45c53d2d692b7184c25f0cb4a7725b3ed84f2a558920e82fef52"),
    ("net.minecraft.server.network.ServerCommonPacketListenerImpl", "connection", "field", "Lvt;", "488d4063def31196d2a03a04336629079d92f6bd8921953494ff09137b2f271c"),
    ("net.minecraft.network.Connection", "getRemoteAddress", "method", "()Ljava/net/SocketAddress;", "e0d221cdc960474912e5951939e2603695d3e87f7beeedd33d204f33326285f8"),
    ("net.minecraft.network.Connection", "isConnected", "method", "()Z", "e0d221cdc960474912e5951939e2603695d3e87f7beeedd33d204f33326285f8"),
    ("net.minecraft.network.Connection", "isMemoryConnection", "method", "()Z", "e0d221cdc960474912e5951939e2603695d3e87f7beeedd33d204f33326285f8"),
    ("net.minecraft.util.thread.BlockableEventLoop", "execute", "method", "(Ljava/lang/Runnable;)V", "0e38c5521049726bae547792b258e053402159238630020a908ebb54d424201e"),
    ("net.minecraft.util.thread.BlockableEventLoop", "isSameThread", "method", "()Z", "0e38c5521049726bae547792b258e053402159238630020a908ebb54d424201e"),
    ("net.minecraft.world.entity.Entity", "getUUID", "method", "()Ljava/util/UUID;", "de2b58e3d3e9976c2ca74c7142f8ff27ef613cbfda9010df36606555e374fee5"),
    ("net.minecraft.world.entity.player.Player", "getScoreboardName", "method", "()Ljava/lang/String;", "cf857b1a2a716131f78eadec2ee5be22167e3dcf648ee42e2036edc1935edab5"),
)
PRIVACY_EVIDENCE = {
    "status": "passed", "classes": [
        {"class": "net.minecraft.client.gui.screens.ConnectScreen", "sourceClassSha256": "806d251bdbef499da55fa24ccc26f1e2cfb98a8279ad8623d4141e846ec6f0a0",
         "patchedClassSha256": "035046e388e55a5c0835e21222e3efad8597425b9fd254a8da630fa516ec4db9", "preservedMethods": 10,
         "preservedFields": 12, "changedMethods": 1, "calls": {"info": 1, "error": 0, "message": 0}},
        {"class": "net.minecraft.client.gui.screens.ConnectScreen$1", "sourceClassSha256": "cc85ede73e16be0f29b063de18fd3f4d60efb31731c4a47dc7d82641848a77df",
         "patchedClassSha256": "da2e66aef61875602f874bed0c20da562a4da7fcbfa8f614abd6e20a04682c27", "preservedMethods": 5,
         "preservedFields": 5, "changedMethods": 1, "calls": {"info": 0, "error": 1, "message": 2}},
    ], "serverData": "safe-display-before-original-invite", "display": "blockharbor.invalid", "transport": "unchanged",
    "identityPolicy": "unchanged", "minecraft": "NOT_RUN",
}
UPSTREAM = {
    "e4steam.jar": {"url": "https://github.com/Kamilhik/e4steam/releases/download/v0.3.8/e4steam-neoforge-mc1.20.2-26.3-v0.3.8.jar",
                    "size": 16349868, "sha256": builder.PRODUCER["e4steamSha256"]},
    "minecraft-client.jar": {"url": "https://piston-data.mojang.com/v1/objects/30c73b1c5da787909b2f73340419fdf13b9def88/client.jar",
                             "size": 26836906, "sha256": "499f6897d1837516680f3114072d8106e11c9adcd933fe5cf051b551089b0c99"},
    "minecraft-client-mappings.txt": {"url": "https://piston-data.mojang.com/v1/objects/2244b6f072256667bcd9a73df124d6c58de77992/client.txt",
                                      "size": 9598610, "sha256": "140c47931cccc8fc9e4c22d7603e2d714d1a953a146f51ea7397d95c955536ec"},
}


def _unique(pairs):
    value = {}
    for key, raw in pairs:
        if key in value:
            raise ValueError("Duplicate join metadata member")
        value[key] = raw
    return value


def _finite(value, depth=0):
    if depth > 8:
        raise ValueError("World join evidence depth exceeded")
    if value is None or type(value) is bool:
        return
    if type(value) is int and abs(value) <= 9_007_199_254_740_991:
        return
    if isinstance(value, str) and len(value) <= 8192:
        return
    if isinstance(value, list) and len(value) <= 256:
        for item in value:
            _finite(item, depth + 1)
        return
    if isinstance(value, dict) and len(value) <= 256 and all(isinstance(key, str) and len(key) <= 512 for key in value):
        for item in value.values():
            _finite(item, depth + 1)
        return
    raise ValueError("World join evidence is not a finite typed JSON value")


def _members(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 1024 * 1024:
        raise ValueError("Invalid world join JAR")
    result, folded = {}, set()
    with zipfile.ZipFile(path) as archive:
        items = archive.infolist()
        if not 1 <= len(items) <= 64 or sum(item.file_size for item in items) > 1024 * 1024:
            raise ValueError("Invalid world join JAR inventory bound")
        for item in items:
            name, canonical = item.filename, PurePosixPath(item.filename)
            if (item.is_dir() or item.flag_bits & 1 or name != item.orig_filename or canonical.is_absolute()
                    or name != canonical.as_posix() or any(part in {".", ".."} for part in canonical.parts)
                    or any(char in name for char in "\\:\0\r\n") or name.casefold() in folded
                    or not 0 < item.file_size <= 1024 * 1024
                    or not (name in {"META-INF/MANIFEST.MF", "META-INF/LICENSE"}
                            or name.startswith("blockharbor/join/") and name.endswith(".class"))):
                raise ValueError("Unexpected or duplicate join JAR member")
            result[name] = archive.read(item)
            folded.add(name.casefold())
    if result.get("META-INF/MANIFEST.MF") != builder.MANIFEST:
        raise ValueError("Startup-only join manifest changed")
    for name, raw in result.items():
        if name.endswith(".class") and (len(raw) < 8 or raw[:4] != b"\xca\xfe\xba\xbe" or int.from_bytes(raw[6:8], "big") != 65):
            raise ValueError("Join adapter is not Java 21")
    if not {"blockharbor/join/WorldJoinAgent.class", HELPER + ".class"}.issubset(result):
        raise ValueError("Missing executable join adapter")
    return result


def validate_bundle(root: Path):
    """Pure packaging guard: no JVM, network, Steam session or game launch."""
    root = Path(root)
    metadata = root / "launcher/world_join_agent.json"
    if metadata.is_symlink() or not metadata.is_file() or not 0 < metadata.stat().st_size <= 65536:
        raise ValueError("Invalid join adapter metadata")
    actual = json.loads(metadata.read_text("utf-8"), object_pairs_hook=_unique)
    _finite(actual)
    artifact = root / "bundled/execution/blockharbor-world-join.jar"
    entries = _members(artifact)
    data = artifact.read_bytes()
    expected = {"format": builder.FORMAT, "javaRelease": 21, "file": "bundled/execution/blockharbor-world-join.jar",
                "size": len(data), "sha256": hashlib.sha256(data).hexdigest(), "sha512": hashlib.sha512(data).hexdigest(),
                "sourceSha256": builder.source_hashes(root), "entriesSha256": {name: hashlib.sha256(raw).hexdigest() for name, raw in sorted(entries.items())},
                "producer": builder.PRODUCER}
    if actual != expected:
        raise ValueError("Join adapter metadata/source/inventory mismatch")
    return expected


def _minecraft_members():
    return [{"class": owner, "member": member, "kind": kind, "descriptor": descriptor, "classSha256": digest}
            for owner, member, kind, descriptor, digest in MINECRAFT_MEMBER_PINS]


def _completed(report, *, root=ROOT):
    """Strict completed evidence reader; no process, network or evidence mutation."""
    _finite(report)
    keys = {"format", "schema", "status", "sourceCommit", "agentSha256", "sourceSha256", "minecraft", "steam",
            "sourceBuild", "ownedJvmContract", "upstream", "genuineE4Consumer", "genuineMinecraftMembers", "genuinePrivacySinks"}
    if (not isinstance(report, dict) or set(report) != keys or report["format"] != REPORT_FORMAT
            or type(report["schema"]) is not int or report["schema"] != 1 or report["status"] != "passed"
            or report["minecraft"] != "NOT_RUN" or report["steam"] != "NOT_RUN"
            or report["sourceCommit"] is not None and (not isinstance(report["sourceCommit"], str)
                                                      or re.fullmatch(r"[a-f0-9]{40}", report["sourceCommit"]) is None)):
        raise ValueError("Incomplete world join evidence")
    metadata = validate_bundle(Path(root))
    if (report["agentSha256"] != metadata["sha256"] or report["sourceSha256"] != metadata["sourceSha256"]
            or report["upstream"] != UPSTREAM
            or report["sourceBuild"] != {"status": "passed", "byteForByte": True, "members": len(metadata["entriesSha256"])}):
        raise ValueError("World join evidence is not bound to the exact source/bundle")
    if report["sourceBuild"]["byteForByte"] is not True:
        raise ValueError("World join reproducibility evidence must be boolean")
    owned = report["ownedJvmContract"]
    if (not isinstance(owned, dict) or set(owned) != {"checks", "nativeWindowsIo", "jvmVerification", "minecraft", "steam"}
            or type(owned["checks"]) is not int or not 90 <= owned["checks"] <= 10000
            or owned["nativeWindowsIo"] not in {"passed", "not-applicable"}
            or owned["jvmVerification"] != "-Xverify:all" or owned["minecraft"] != "NOT_RUN" or owned["steam"] != "NOT_RUN"):
        raise ValueError("Owned join JVM contract is incomplete")
    expected_e4 = {"status": "passed", "sourceClassSha256": builder.PRODUCER["runtimeClassSha256"],
                   "patchedClassSha256": PATCHED_RUNTIME_SHA256, "preservedMethods": 177, "preservedFields": 85,
                   "wrappers": 2, "nativePeerDispatch": ["receiveDedicatedPackets", "receivePackets"],
                   "genuineReflectionMembers": 17, "upstreamMinecraftIdentityPolicy": "unchanged", "steam": "NOT_RUN"}
    if report["genuineE4Consumer"] != expected_e4:
        raise ValueError("Genuine e4steam consumer evidence is incomplete")
    if report["genuineMinecraftMembers"] != {"status": "passed", "version": "1.21.1", "members": _minecraft_members(),
                                             "minecraft": "NOT_RUN", "scope": MINECRAFT_SCOPE}:
        raise ValueError("Genuine Minecraft consumer evidence is incomplete")
    if report["genuinePrivacySinks"] != PRIVACY_EVIDENCE:
        raise ValueError("Genuine private alias sink evidence is incomplete")
    return report


def read_report(path, *, root=ROOT):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 128 * 1024:
        raise ValueError("Invalid world join verification report")
    value = json.loads(path.read_text("utf-8"), object_pairs_hook=_unique)
    return _completed(value, root=root)


class ClassFile:
    """Small independent bounded reader for genuine member and preservation proof."""
    def __init__(self, raw):
        self.raw, self.at = raw, 0
        if self.u4() != 0xcafebabe:
            raise ValueError("Not a classfile")
        self.minor, self.major = self.u2(), self.u2()
        count = self.u2()
        self.cp = [None] * count
        i = 1
        while i < count:
            tag = self.u1()
            if tag == 1:
                value = self.take(self.u2()).decode("utf-8", errors="replace")
            elif tag in {3, 4}:
                value = self.take(4)
            elif tag in {5, 6}:
                value = self.take(8)
            elif tag in {7, 8, 16, 19, 20}:
                value = self.u2()
            elif tag in {9, 10, 11, 12, 17, 18}:
                value = (self.u2(), self.u2())
            elif tag == 15:
                value = (self.u1(), self.u2())
            else:
                raise ValueError("Unknown classfile constant")
            self.cp[i] = (tag, value)
            i += 2 if tag in {5, 6} else 1
        self.flags, self.this, self.super = self.u2(), self.u2(), self.u2()
        self.interfaces = [self.u2() for _ in range(self.u2())]
        self.fields, self.methods = self.members(), self.members()
        self.attributes = self.attrs()
        if self.at != len(raw):
            raise ValueError("Trailing classfile data")

    def take(self, n):
        if not 0 <= n <= len(self.raw) - self.at:
            raise ValueError("Truncated classfile")
        result = self.raw[self.at:self.at + n]
        self.at += n
        return result

    def u1(self):
        return int.from_bytes(self.take(1), "big")

    def u2(self):
        return int.from_bytes(self.take(2), "big")

    def u4(self):
        return int.from_bytes(self.take(4), "big")

    def utf(self, index):
        tag, value = self.cp[index]
        if tag != 1:
            raise ValueError("Expected UTF8")
        return value

    def name(self, index):
        tag, value = self.cp[index]
        if tag != 7:
            raise ValueError("Expected class constant")
        return self.utf(value)

    def ref(self, index):
        tag, (owner, nt) = self.cp[index]
        if tag not in {9, 10, 11} or self.cp[nt][0] != 12:
            raise ValueError("Expected member reference")
        name, desc = self.cp[nt][1]
        return self.name(owner), self.utf(name), self.utf(desc)

    def attrs(self):
        result = {}
        for _ in range(self.u2()):
            key = self.utf(self.u2())
            if key in result:
                raise ValueError("Duplicate classfile attribute")
            result[key] = self.take(self.u4())
        return result

    def members(self):
        result = {}
        for _ in range(self.u2()):
            start = self.at
            flags, name, desc = self.u2(), self.utf(self.u2()), self.utf(self.u2())
            attrs = self.attrs()
            if (name, desc) in result:
                raise ValueError("Duplicate classfile member")
            result[name, desc] = {"flags": flags, "attrs": attrs, "raw": self.raw[start:self.at]}
        return result

    def calls(self, method):
        raw = self.methods[method]["attrs"]["Code"]
        length = int.from_bytes(raw[4:8], "big")
        code = raw[8:8 + length]
        result, offset = [], 0
        while offset < len(code):
            op = code[offset]
            size = 1
            if op in {16, 18, *range(21, 26), *range(54, 59), 169, 188}:
                size = 2
            elif op in {17, 19, 20, 132, *range(153, 169), *range(178, 185), 187, 189, 192, 193, 198, 199}:
                size = 3
            elif op == 197:
                size = 4
            elif op in {185, 186, 200, 201}:
                size = 5
            elif op == 196:
                size = 6 if code[offset + 1] == 132 else 4
            elif op in {170, 171}:
                aligned = (offset + 4) & ~3
                if op == 170:
                    low, high = struct.unpack_from(">ii", code, aligned + 4)
                    size = aligned + 12 + 4 * (high - low + 1) - offset
                else:
                    pairs = struct.unpack_from(">i", code, aligned + 4)[0]
                    size = aligned + 8 + 8 * pairs - offset
            if op in {182, 183, 184, 185}:
                result.append((offset, self.ref(int.from_bytes(code[offset + 1:offset + 3], "big"))))
            if size <= 0 or offset + size > len(code):
                raise ValueError("Invalid bytecode boundary")
            offset += size
        return result


def _fetch(root, name, entry):
    root.mkdir(parents=True, exist_ok=True)
    path = root / name
    def valid():
        return (path.is_file() and not path.is_symlink() and path.stat().st_size == entry["size"]
                and hashlib.sha256(path.read_bytes()).hexdigest() == entry["sha256"])
    if not valid():
        with tempfile.NamedTemporaryFile(dir=root, prefix=".join-input-", delete=False) as out:
            temporary = Path(out.name)
            try:
                request = urllib.request.Request(entry["url"], headers={"User-Agent": "BlockHarbor-world-join-verifier/1"})
                with urllib.request.urlopen(request, timeout=60) as response:
                    data = response.read(entry["size"] + 1)
                if len(data) != entry["size"] or hashlib.sha256(data).hexdigest() != entry["sha256"]:
                    raise ValueError("Wrong genuine consumer artifact: " + name)
                out.write(data)
            except BaseException:
                out.close()
                temporary.unlink(missing_ok=True)
                raise
        temporary.replace(path)
    if not valid():
        raise ValueError("Unverified consumer artifact")
    return path


def _e4_contract(java, artifact, upstream, work):
    classes = work / "harness-classes"
    classes.mkdir()
    builder.compile_sources(java, sorted((ROOT / "java/world_join_agent/test").rglob("*.java")), classes, artifact)
    patched_path = work / "SteamRuntime.class"
    result = subprocess.run([str(java), "-Xverify:all", "-cp", os.pathsep.join((str(classes), str(artifact))),
                             "blockharbor.join.bridge.WorldJoinHarness", "patch", str(upstream), str(patched_path)],
                            capture_output=True, text=True, timeout=30)
    if result.returncode or result.stdout.strip() != "PASS: exact genuine e4steam producer patched":
        raise ValueError("Genuine e4steam patcher refused: " + (result.stdout + result.stderr)[-4000:])
    with zipfile.ZipFile(upstream) as archive:
        original_bytes = archive.read(RUNTIME + ".class")
        original, patched = ClassFile(original_bytes), ClassFile(patched_path.read_bytes())
        if hashlib.sha256(original_bytes).hexdigest() != builder.PRODUCER["runtimeClassSha256"]:
            raise ValueError("Wrong SteamRuntime producer")
        if hashlib.sha256(patched_path.read_bytes()).hexdigest() != PATCHED_RUNTIME_SHA256:
            raise ValueError("Pinned e4steam wrapper output changed")
        targets = {("handleOpen", "(JLlink/e4steam/steam/SteamBridgeRegistry$Key;[B)V"): ("inbound", "(Ljava/lang/Object;JLjava/lang/Object;[B)V"),
                   ("sendOpen", "(Llink/e4steam/steam/SteamConnectionBridge;[B)Z"): ("outbound", "(Ljava/lang/Object;Ljava/lang/Object;[B)Z")}
        if len(patched.methods) != len(original.methods) + 2 or original.fields != patched.fields:
            raise ValueError("Wrapper altered upstream data or method count")
        for key, method in original.methods.items():
            if key in targets:
                renamed = ("blockharbor$original$" + key[0], key[1])
                if patched.methods[renamed]["attrs"] != method["attrs"] or patched.methods[renamed]["flags"] != 2:
                    raise ValueError("Upstream login/Steam method body changed")
                calls = patched.calls(key)
                if [ref for _, ref in calls] != [(HELPER, *targets[key])]:
                    raise ValueError("Wrong production wrapper invocation")
            elif patched.methods[key] != method:
                raise ValueError("Unrelated upstream method changed")
        dispatch = original.calls(("dispatchFrame", "(JLlink/e4steam/steam/SteamProtocol$Frame;)V"))
        if (RUNTIME, "handleOpen", next(iter(targets))[1]) not in [ref for _, ref in dispatch]:
            raise ValueError("Native frame dispatch does not feed the exact OPEN consumer")
        native_methods = []
        for key in original.methods:
            if "Code" not in original.methods[key]["attrs"]:
                continue
            calls = [ref for _, ref in original.calls(key)]
            if (RUNTIME, "dispatchFrame", "(JLlink/e4steam/steam/SteamProtocol$Frame;)V") in calls:
                native_methods.append(key[0])
        if not {"receivePackets", "receiveDedicatedPackets"}.issubset(native_methods):
            raise ValueError("Exact native peer dispatch origins are missing")
        # These are genuine class members used by reflection, independently
        # checked rather than inferred from the owned fixture's spelling.
        members = {
            "link/e4steam/E4steamClient": [("acceptDirectSteamInvite", "(Ljava/lang/String;Ljava/lang/String;)V")],
            "link/e4steam/steam/SteamSession": [("address", "()Llink/e4steam/steam/SteamAddress;"), ("localPort", "()I"), ("accessMode", "()Llink/e4steam/steam/SteamAccessMode;")],
            "link/e4steam/steam/SteamConnectionBridge": [("localPort", "()I"), ("remoteSteamId", "()J"), ("isHostSide", "()Z"), ("isClosed", "()Z"), ("isHostedBy", "(Ljava/lang/Object;)Z"), ("close", "(Z)V")],
            "link/e4steam/steam/SteamBridgeRegistry": [("get", "(Llink/e4steam/steam/SteamBridgeRegistry$Key;)Ljava/lang/Object;")],
        }
        member_count = 0
        for owner, values in members.items():
            clazz = ClassFile(archive.read(owner + ".class"))
            for key in values:
                if key not in clazz.methods:
                    raise ValueError("Genuine e4 member missing: " + owner + "." + key[0])
                member_count += 1
        for key in [("authenticatedMinecraftPeer", "(Ljava/net/SocketAddress;)J"), ("steamId", "()Ljava/lang/String;"),
                    ("sendStandaloneReset", "(JI)V")]:
            if key not in original.methods:
                raise ValueError("Genuine e4 runtime member missing")
            member_count += 1
        bridge = ClassFile(archive.read("link/e4steam/steam/SteamConnectionBridge.class"))
        for key in [("started", "Ljava/util/concurrent/atomic/AtomicBoolean;"), ("peerReady", "Ljava/util/concurrent/atomic/AtomicBoolean;")]:
            if key not in bridge.fields:
                raise ValueError("Genuine transport acknowledgment field missing")
        if ("status", "Llink/e4steam/steam/SteamRuntime$Status;") not in original.fields:
            raise ValueError("Genuine Steam RUNNING lifecycle field missing")
        return {"status": "passed", "sourceClassSha256": hashlib.sha256(original_bytes).hexdigest(),
                "patchedClassSha256": hashlib.sha256(patched_path.read_bytes()).hexdigest(),
                "preservedMethods": len(original.methods), "preservedFields": len(original.fields), "wrappers": 2,
                "nativePeerDispatch": sorted(native_methods), "genuineReflectionMembers": member_count + 3,
                "upstreamMinecraftIdentityPolicy": "unchanged", "steam": "NOT_RUN"}


def _minecraft_contract(client, mapping):
    text = mapping.read_text("utf-8")
    names = {a: b for a, b in re.findall(r"^([^ #].*?) -> (.*?):$", text, re.M)}
    blocks, current = {}, None
    for line in text.splitlines():
        if line and not line.startswith((" ", "#")):
            current = line.split(" -> ")[0]
        elif line.startswith("    ") and current is not None:
            blocks.setdefault(current, []).append(line.strip())
    def dtype(name):
        if name.endswith("[]"):
            return "[" + dtype(name[:-2])
        return {"void": "V", "boolean": "Z", "byte": "B", "short": "S", "char": "C", "int": "I", "long": "J", "float": "F", "double": "D"}.get(name) or "L" + names.get(name, name).replace(".", "/") + ";"
    expected = [
        ("net.minecraft.client.Minecraft", "getInstance", (), "net.minecraft.client.Minecraft"),
        ("net.minecraft.client.Minecraft", "getSingleplayerServer", (), "net.minecraft.client.server.IntegratedServer"),
        ("net.minecraft.client.Minecraft", "level", None, "net.minecraft.client.multiplayer.ClientLevel"),
        ("net.minecraft.client.server.IntegratedServer", "getPort", (), "int"),
        ("net.minecraft.server.MinecraftServer", "getPlayerList", (), "net.minecraft.server.players.PlayerList"),
        ("net.minecraft.server.players.PlayerList", "getPlayers", (), "java.util.List"),
        ("net.minecraft.server.level.ServerPlayer", "connection", None, "net.minecraft.server.network.ServerGamePacketListenerImpl"),
        ("net.minecraft.server.network.ServerCommonPacketListenerImpl", "connection", None, "net.minecraft.network.Connection"),
        ("net.minecraft.network.Connection", "getRemoteAddress", (), "java.net.SocketAddress"),
        ("net.minecraft.network.Connection", "isConnected", (), "boolean"),
        ("net.minecraft.network.Connection", "isMemoryConnection", (), "boolean"),
        ("net.minecraft.util.thread.BlockableEventLoop", "execute", ("java.lang.Runnable",), "void"),
        ("net.minecraft.util.thread.BlockableEventLoop", "isSameThread", (), "boolean"),
        ("net.minecraft.world.entity.Entity", "getUUID", (), "java.util.UUID"),
        ("net.minecraft.world.entity.player.Player", "getScoreboardName", (), "java.lang.String"),
    ]
    checked = []
    with zipfile.ZipFile(client) as archive:
        for owner, member, parameters, result in expected:
            spelling = result + " " + member + ("(" + ",".join(parameters) + ")" if parameters is not None else "")
            matches = []
            for line in blocks[owner]:
                left, right = line.rsplit(" -> ", 1)
                left = re.sub(r"^\d+:\d+:", "", left)
                left = re.sub(r":\d+(?::\d+)?$", "", left)
                if left == spelling:
                    matches.append(right)
            if len(matches) != 1:
                raise ValueError("Official mapping member mismatch: " + owner + "." + member)
            raw = archive.read(names[owner].replace(".", "/") + ".class")
            clazz = ClassFile(raw)
            descriptor = dtype(result) if parameters is None else "(" + "".join(map(dtype, parameters)) + ")" + dtype(result)
            values = clazz.fields if parameters is None else clazz.methods
            if (matches[0], descriptor) not in values:
                raise ValueError("Actual Mojang bytecode member mismatch: " + owner + "." + member)
            flags = values[matches[0], descriptor]["flags"]
            if owner != "net.minecraft.server.network.ServerCommonPacketListenerImpl" and not flags & 1:
                raise ValueError("Actual Minecraft reflection member is not public")
            checked.append({"class": owner, "member": member, "kind": "field" if parameters is None else "method",
                            "classSha256": hashlib.sha256(raw).hexdigest(), "descriptor": descriptor})
    if checked != _minecraft_members():
        raise ValueError("Exact Minecraft member inventory changed")
    return {"status": "passed", "version": "1.21.1", "members": checked, "minecraft": "NOT_RUN", "scope": MINECRAFT_SCOPE}


def _privacy_contract(java, artifact, client, e4steam, work):
    classes = work / "harness-classes"
    if not classes.exists():
        classes.mkdir()
        builder.compile_sources(java, sorted((ROOT / "java/world_join_agent/test").rglob("*.java")), classes, artifact)
    proof = []
    with zipfile.ZipFile(client) as archive:
        for owner, worker, source_hash in (("fnc", False, "806d251bdbef499da55fa24ccc26f1e2cfb98a8279ad8623d4141e846ec6f0a0"),
                                           ("fnc$1", True, "cc85ede73e16be0f29b063de18fd3f4d60efb31731c4a47dc7d82641848a77df")):
            raw = archive.read(owner + ".class")
            if hashlib.sha256(raw).hexdigest() != source_hash:
                raise ValueError("Wrong genuine Minecraft privacy producer")
            original_path, patched_path = work / (owner + ".class"), work / (owner + "-private.class")
            original_path.write_bytes(raw)
            result = subprocess.run([str(java), "-Xverify:all", "-cp", os.pathsep.join((str(classes), str(artifact))),
                                     "blockharbor.join.bridge.WorldJoinHarness", "privacy", str(original_path), str(patched_path), owner, str(worker).lower()],
                                    capture_output=True, text=True, timeout=30)
            if result.returncode or result.stdout.strip() != "PASS: genuine Minecraft privacy sinks patched":
                raise ValueError("Genuine Minecraft privacy patch refused: " + (result.stdout + result.stderr)[-4000:])
            before, after = ClassFile(raw), ClassFile(patched_path.read_bytes())
            if before.fields != after.fields or before.attributes != after.attributes or set(before.methods) != set(after.methods):
                raise ValueError("Privacy patch changed unrelated Minecraft class structure")
            counts = {"info": 0, "error": 0, "message": 0}
            changed = 0
            for key, original in before.methods.items():
                actual = after.methods[key]
                if original == actual:
                    continue
                changed += 1
                if original["flags"] != actual["flags"] or set(original["attrs"]) != set(actual["attrs"]):
                    raise ValueError("Privacy patch changed method attributes")
                for name, value in original["attrs"].items():
                    if name != "Code" and actual["attrs"][name] != value:
                        raise ValueError("Privacy patch changed an unrelated attribute")
                old_code, new_code = original["attrs"]["Code"], actual["attrs"]["Code"]
                size = int.from_bytes(old_code[4:8], "big")
                if old_code[:8] != new_code[:8] or old_code[8 + size:] != new_code[8 + size:]:
                    raise ValueError("Privacy patch relocated frames or exception handlers")
                allowed = set()
                old_calls, new_calls = dict(before.calls(key)), dict(after.calls(key))
                if old_calls.keys() != new_calls.keys():
                    raise ValueError("Privacy patch altered control-flow call positions")
                for at, old in old_calls.items():
                    new = new_calls[at]
                    if old == new:
                        continue
                    name = new[1]
                    expected = {
                        "info": (("org/slf4j/Logger", "info", "(Ljava/lang/String;Ljava/lang/Object;Ljava/lang/Object;)V"),
                                 "(Ljava/lang/Object;Ljava/lang/String;Ljava/lang/Object;Ljava/lang/Object;)V", 5),
                        "error": (("org/slf4j/Logger", "error", "(Ljava/lang/String;Ljava/lang/Throwable;)V"),
                                  "(Ljava/lang/Object;Ljava/lang/String;Ljava/lang/Throwable;)V", 5),
                        "message": (("java/lang/Exception", "getMessage", "()Ljava/lang/String;"),
                                    "(Ljava/lang/Throwable;)Ljava/lang/String;", 3),
                    }
                    if name not in expected or old != expected[name][0] or new != ("blockharbor/join/bridge/JoinPrivacy", name, expected[name][1]):
                        raise ValueError("Privacy patch replaced an unexpected call")
                    counts[name] += 1
                    allowed.update(range(8 + at, 8 + at + expected[name][2]))
                if any(a != b and index not in allowed for index, (a, b) in enumerate(zip(old_code, new_code, strict=True))):
                    raise ValueError("Privacy patch altered non-sink instructions")
            if changed != 1 or counts != ({"info": 0, "error": 1, "message": 2} if worker else {"info": 1, "error": 0, "message": 0}):
                raise ValueError("Unexpected privacy sink count")
            proof.append({"class": "net.minecraft.client.gui.screens.ConnectScreen" + ("$1" if worker else ""),
                          "sourceClassSha256": source_hash, "patchedClassSha256": hashlib.sha256(patched_path.read_bytes()).hexdigest(),
                          "preservedMethods": len(before.methods), "preservedFields": len(before.fields), "changedMethods": changed, "calls": counts})
    with zipfile.ZipFile(e4steam) as archive:
        named = ClassFile(archive.read("link/e4steam/steam/SteamNamedAddress.class"))
        if ("DISPLAY", "Ljava/util/Map;") not in named.fields or ("displayFor", "(Ljava/lang/String;)Ljava/lang/String;") not in named.methods:
            raise ValueError("Genuine bounded display cache contract missing")
        e4 = ClassFile(archive.read("link/e4steam/E4steamClient.class"))
        key = ("connectToSteamHost", "(Lnet/minecraft/client/Minecraft;Ljava/lang/String;Ljava/lang/String;Lnet/minecraft/client/gui/screens/Screen;)V")
        calls = [ref for _, ref in e4.calls(key)]
        display = ("link/e4steam/steam/SteamNamedAddress", "displayFor", "(Ljava/lang/String;)Ljava/lang/String;")
        connect = ("link/e4steam/MinecraftUiCompat", "connect", "(Lnet/minecraft/client/gui/screens/Screen;Lnet/minecraft/client/Minecraft;Lnet/minecraft/client/multiplayer/resolver/ServerAddress;Ljava/lang/String;Ljava/lang/String;)V")
        if calls.count(display) != 1 or calls.count(connect) != 1 or calls.index(display) >= calls.index(connect):
            raise ValueError("Genuine display-to-ServerData flow changed")
        compat = ClassFile(archive.read("link/e4steam/MinecraftUiCompat.class"))
        consumer = compat.calls((connect[1], connect[2]))
        if not any(ref[0:2] == ("link/e4steam/MinecraftUiCompat", "createServerData") for _, ref in consumer):
            raise ValueError("Genuine display argument no longer feeds ServerData")
    result = {"status": "passed", "classes": proof, "serverData": "safe-display-before-original-invite",
              "display": "blockharbor.invalid", "transport": "unchanged", "identityPolicy": "unchanged", "minecraft": "NOT_RUN"}
    if result != PRIVACY_EVIDENCE:
        raise ValueError("Exact genuine private alias sink inventory changed")
    return result


def verify(java, output, artifact_cache):
    output = Path(output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    metadata = validate_bundle(ROOT)
    report = {"format": REPORT_FORMAT, "schema": 1, "status": "failed", "sourceCommit": os.environ.get("GITHUB_SHA"),
              "agentSha256": metadata["sha256"], "sourceSha256": metadata["sourceSha256"],
              "minecraft": "NOT_RUN", "steam": "NOT_RUN"}
    try:
        with tempfile.TemporaryDirectory(prefix="world-join-verify-", dir=output.parent) as temporary:
            work = Path(temporary).resolve()
            rebuilt = work / "agent.jar"
            expected = builder.build(java, rebuilt)
            if expected != metadata or rebuilt.read_bytes() != builder.ARTIFACT.read_bytes():
                raise ValueError("Join adapter does not rebuild byte-for-byte")
            report["sourceBuild"] = {"status": "passed", "byteForByte": True, "members": len(metadata["entriesSha256"])}
            report["ownedJvmContract"] = builder.contract_test(java, builder.ARTIFACT)
            cache = Path(artifact_cache).resolve()
            paths = {name: _fetch(cache, name, entry) for name, entry in UPSTREAM.items()}
            report["upstream"] = UPSTREAM
            report["genuineE4Consumer"] = _e4_contract(java, builder.ARTIFACT.resolve(), paths["e4steam.jar"], work)
            report["genuineMinecraftMembers"] = _minecraft_contract(paths["minecraft-client.jar"], paths["minecraft-client-mappings.txt"])
            report["genuinePrivacySinks"] = _privacy_contract(java, builder.ARTIFACT.resolve(), paths["minecraft-client.jar"], paths["e4steam.jar"], work)
            report["status"] = "passed"
            _completed(report)
    except Exception as error:
        report["failure"] = type(error).__name__ + ": " + str(error)
        output.write_text(json.dumps(report, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        raise
    output.write_text(json.dumps(report, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    print("PASS: reproducible owned join adapter; JVM guards; exact genuine e4 and Minecraft member contracts")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--java", default=shutil.which("java"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--artifact-cache", type=Path, default=ROOT / "artifacts/world-join-inputs")
    args = parser.parse_args()
    if not args.java:
        parser.error("A full Java 21 JDK is required")
    verify(args.java, args.output, args.artifact_cache)


if __name__ == "__main__":
    main()
