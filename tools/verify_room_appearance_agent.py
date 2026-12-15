"""Verify the owned M5 bridge against exact published Quick Skin and Mojang bytes.

The genuine methods are inspected independently; four patched transport methods
also execute against an owned throwing boundary. This is not GameMain, GPU,
Steam, room membership, or two-computer acceptance.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

try:
    from . import build_world_join_agent as builder, verify_world_join_agent as join
except ImportError:
    import build_world_join_agent as builder
    import verify_world_join_agent as join

ROOT = Path(__file__).resolve().parents[1]
FORMAT = "BlockHarborRoomAppearanceAgentVerification/1"
QS = "com/quickskin/mod/"
SOURCE_COMMIT = "573e5f685a80099d48620b407d87ffe0d1c94d74"
PINS = {
    QS + "networking/PayloadNetworkTransport": "25b4cd30c307345a19ffc35f992af6dea71c4e427d62621b75c9fe34bc936b85",
    QS + "client/services/PlayerAppearanceService": "985a48bbc5357c33dbce3f5cc2cb2d03ef4769e9e1abe3f43b25d62a65dd1b6e",
    QS + "client/util/MojangSkinUploader": "4a5d515e8803d5e51d69c4c1769de224c46628053334c1ff1390ce5dcd3af8f1",
    QS + "config/ClientConfig": "402b8579449595af13a6c75641c8aeba6203ea0a7930d3e9e29286bcb9c43dec",
    QS + "client/storage/LocalAppearanceStorage": "a9377dcd815bbba6f7ec611fc627160bb7849f4149059ee3bf2351bb420ba354",
    QS + "client/services/LocalAssetManager": "d6adfc29bc0eaa3336d2c6aa3a7242b97e2d2dc65bdef0e7ee76750ba0f981b4",
}
PATCHED_PINS = {
    QS + "networking/PayloadNetworkTransport": "af742f1ab582df2f0336bd94fed97599dcdfc7097e6924a9b8d4315caa4a13f4",
    QS + "client/services/PlayerAppearanceService": "6a7920ad130f35a021cf1777d93d0ddb137ef16d5a84557d7e433a2fe6c44057",
    QS + "client/util/MojangSkinUploader": "992a5e6d3f9ca08b2c932f6430a51ef5606817f873c5d0caffee5131762ede63",
    QS + "config/ClientConfig": "231732e3e8b28b40641ab97cdfc76ba8f528ac9055e8cad8dd057e835c675194",
    QS + "client/storage/LocalAppearanceStorage": "fbb5d355e53a7fcf25a2e3b3bcd3bb715ae5ba401681ba265b7e727fffda9ba7",
    QS + "client/services/LocalAssetManager": "f195610bd79c2508bc4188845dd5cf5ad12d55d5a91ccae21785bd71f7e126c8",
}
REFLECTION_PINS = {
    QS + "client/services/PlayerAppearanceService": PINS[QS + "client/services/PlayerAppearanceService"],
    QS + "client/services/LocalAssetManager": PINS[QS + "client/services/LocalAssetManager"],
    QS + "client/services/ModelService": "bae3da8976a5e27af1d6562b44da5c33f5e14a972da737c4eb6fe8efa79a9e86",
    QS + "common/data/PlayerAppearanceRepository": "5bfd0847f4c24c39c4e758ee0514512eaa4fe5eaf0878e08106cf4d29e053ddc",
    QS + "common/data/PlayerAppearance": "11dd17dc8294fbc440de03086a724d9ec597152a4ec7d0a7c613739b3b32845a",
    QS + "platform/MinecraftTextures": "0f4d195cd2ec52be668f7e276efcdf800638d4aad267bc4345907a7fd81d68c5",
    QS + "platform/MinecraftTextures$Reference": "3b4cb17253fc2cee2d332059936a2e1f968e9ac154ef1a19ef0498bfa2d103e7",
    QS + "platform/TextureReference": "e8ffbe7c1a2ed6a7769cf8a0c2aede095c81435b51e97f842e1df9a458c20365",
    QS + "client/compat/QuickSkinSkinLookupAccess": "6a545723b99ac72aa749b82b238396498fdc411b4d52fd7b8faebcb47454abd7",
}
UPSTREAM = {
    "quickskin.jar": {
        "url": "https://cdn.modrinth.com/data/zAIE84Ch/versions/Y863HK0w/Quick%20Skin%20-%20NeoForge%20-%201.21.1-5.0.2.jar",
        "size": 6170718, "sha256": "382174dff844279538894db61b178595a0883a7630feaad0ecc8d3bd9580048b"},
    "customskinloader.jar": {
        "url": "https://cdn.modrinth.com/data/idMHQ4n2/versions/w01oabna/CustomSkinLoader_ForgeV3-14.27.jar",
        "size": 192066, "sha256": "046736973cb277e872119bf0a77a88eb4b6d5a39cf9e9c3a0e78540d8fdce22f"},
    **{key: join.UPSTREAM[key] for key in ("minecraft-client.jar", "minecraft-client-mappings.txt")},
}
MC_PINS = {
    "com.mojang.blaze3d.platform.NativeImage": "1fe68fcc45474482e6f30550df180653a790f4eae4b474a9ef72cd51088be5d8",
    "net.minecraft.client.Minecraft": "81b000661c1cc805209d409115897067cfe44987cc452c43767a26f8468748eb",
    "net.minecraft.client.renderer.texture.DynamicTexture": "b097379e3743ffdaf5259e68f44cd09bf675be93635286f9eff86c78d648b612",
    "net.minecraft.client.renderer.texture.TextureManager": "5ae9e5229cba8f8c6d51326355329d436489b5a3875104181a2a860c2f544582",
    "net.minecraft.resources.ResourceLocation": "143a5767b02120e87c2aa8dd9b5f7452eaf2f9a97bd3a51c4aa5eb32569c4e74",
    "net.minecraft.util.thread.BlockableEventLoop": "0e38c5521049726bae547792b258e053402159238630020a908ebb54d424201e",
    "net.minecraft.world.entity.Entity": "de2b58e3d3e9976c2ca74c7142f8ff27ef613cbfda9010df36606555e374fee5",
    "net.minecraft.world.entity.player.Player": "cf857b1a2a716131f78eadec2ee5be22167e3dcf648ee42e2036edc1935edab5",
    "net.minecraft.client.multiplayer.ClientPacketListener": "e43c95a3346f89934f43170414f210cc385b2d75da435aea553dd9ac2c8298ca",
}
MC_MEMBERS = {
    ("net.minecraft.client.Minecraft", "getInstance"): "()Lfgo;",
    ("net.minecraft.client.Minecraft", "getTextureManager"): "()Lgqm;",
    ("net.minecraft.client.Minecraft", "getConnection"): "()Lfzg;",
    ("net.minecraft.client.multiplayer.ClientPacketListener", "getPlayerInfo"): "(Ljava/util/UUID;)Lfzq;",
    ("net.minecraft.util.thread.BlockableEventLoop", "isSameThread"): "()Z",
    ("net.minecraft.util.thread.BlockableEventLoop", "execute"): "(Ljava/lang/Runnable;)V",
    ("com.mojang.blaze3d.platform.NativeImage", "read"): "([B)Lfaj;",
    ("com.mojang.blaze3d.platform.NativeImage", "close"): "()V",
    ("net.minecraft.client.renderer.texture.DynamicTexture", "<init>"): "(Lfaj;)V",
    ("net.minecraft.client.renderer.texture.DynamicTexture", "close"): "()V",
    ("net.minecraft.client.renderer.texture.TextureManager", "register"): "(Lakr;Lgpw;)V",
    ("net.minecraft.client.renderer.texture.TextureManager", "release"): "(Lakr;)V",
    ("net.minecraft.resources.ResourceLocation", "fromNamespaceAndPath"): "(Ljava/lang/String;Ljava/lang/String;)Lakr;",
    ("net.minecraft.world.entity.Entity", "getUUID"): "()Ljava/util/UUID;",
    ("net.minecraft.world.entity.player.Player", "getScoreboardName"): "()Ljava/lang/String;",
}
OWNED_CHECKS = 51


def _calls(clazz, key):
    return [ref for _, ref in clazz.calls(key)]


def _code(clazz, key):
    raw = clazz.methods[key]["attrs"]["Code"]
    return raw[8:8 + int.from_bytes(raw[4:8], "big")]


def validate_bundle(root):
    """Pure strict package/source/pin check; no network or JVM execution."""
    root = Path(root)
    metadata = join.validate_bundle(root)
    with zipfile.ZipFile(root / metadata["file"]) as archive:
        prefix = "blockharbor/join/bridge/"
        for name in ("AppearanceAccess", "AppearanceBridge", "AppearanceCommands", "AppearanceConsumer", "AppearanceDescriptor",
                     "AppearanceFiles", "AppearanceHeartbeat", "AppearancePatcher", "AppearancePng"):
            if prefix + name + ".class" not in archive.namelist():
                raise ValueError("Missing owned appearance class: " + name)
        patcher = join.ClassFile(archive.read(prefix + "AppearancePatcher.class"))
        constants = {entry[1] for entry in patcher.cp if entry and entry[0] == 1}
        if not set(PINS).issubset(constants) or not set(PINS.values()).issubset(constants):
            raise ValueError("Appearance runtime producer pins differ from verifier")
        bridge = join.ClassFile(archive.read(prefix + "JoinBridge.class"))
        invocations = [ref for key, value in bridge.methods.items() if "Code" in value["attrs"] for ref in _calls(bridge, key)]
        if not any(owner == prefix + "AppearanceBridge" and name == "start" for owner, name, _ in invocations):
            raise ValueError("Optional appearance bridge is not wired into the actual agent")
        if not any(owner == prefix + "AppearanceBridge" and name == "worldEvent" for owner, name, _ in invocations):
            raise ValueError("Appearance bridge lacks the authenticated game event fanout")
    catalog = json.loads((root / "launcher/skin_components_catalog.json").read_text("utf-8"))
    pin = catalog["files"]["quickskin/neoforge/1.21.1"]
    if any(pin[key] != UPSTREAM["quickskin.jar"][key] for key in ("url", "size", "sha256")) or pin["modVersion"] != "5.0.2":
        raise ValueError("M5 and selected Quick Skin recipe disagree")
    return metadata


def _run(java, classes, artifact, main, *args):
    result = subprocess.run([str(java), "-Xverify:all", "-cp", os.pathsep.join((str(classes), str(artifact))), main, *map(str, args)],
                            capture_output=True, text=True, timeout=45)
    if result.returncode:
        raise ValueError("Appearance JVM contract failed: " + (result.stdout + result.stderr)[-6000:])
    return result.stdout.strip()


def _hooks():
    payload = "Lnet/minecraft/network/protocol/common/custom/CustomPacketPayload;"
    return {
        QS + "networking/PayloadNetworkTransport": {
            ("sendToServer", "(" + payload + ")V"): "void",
            ("sendToPlayer", "(Lnet/minecraft/server/level/ServerPlayer;" + payload + ")V"): "void",
            ("canServerReceive", "(Lnet/minecraft/network/protocol/common/custom/CustomPacketPayload$Type;)Z"): "false",
            ("canPlayerReceive", "(Lnet/minecraft/server/level/ServerPlayer;Lnet/minecraft/network/protocol/common/custom/CustomPacketPayload$Type;)Z"): "false"},
        QS + "client/services/PlayerAppearanceService": {("syncIfLocal", "(Ljava/util/UUID;)V"): "selection"},
        QS + "client/util/MojangSkinUploader": {("uploadSkin", "(L" + QS + "common/data/AssetMetadata;)L" + QS + "client/util/MojangSkinUploader$UploadResult;"): "upload"},
        QS + "config/ClientConfig": {("save", "()Z"): "false", ("save", "(Ljava/nio/file/Path;)Z"): "false"},
        QS + "client/storage/LocalAppearanceStorage": {("savePlayerPreferences", "(Ljava/util/UUID;Ljava/lang/String;Ljava/lang/String;)V"): "void",
                                                      ("savePreferencesData", "(L" + QS + "client/storage/LocalAppearanceStorage$PreferencesData;)Z"): "false"},
        QS + "client/services/LocalAssetManager": {("savePreferences", "()V"): "void"},
    }


def _genuine(java, classes, artifact, source, work):
    patched_root = work / "patched"
    output = _run(java, classes, artifact, "blockharbor.join.bridge.RoomAppearanceHarness", "patch", source, patched_root)
    if output != "PASS: 6 genuine Quick Skin classes patched; upstream files unchanged":
        raise ValueError("Incomplete genuine producer patch gate")
    verified = []
    with zipfile.ZipFile(source) as archive:
        for owner, hooks in _hooks().items():
            original_bytes = archive.read(owner + ".class")
            if hashlib.sha256(original_bytes).hexdigest() != PINS[owner]:
                raise ValueError("Pinned appearance class changed")
            original = join.ClassFile(original_bytes)
            changed_bytes = (patched_root / (owner + ".class")).read_bytes()
            changed = join.ClassFile(changed_bytes)
            if hashlib.sha256(changed_bytes).hexdigest() != PATCHED_PINS[owner]:
                raise ValueError("Genuine appearance patch differs from the reviewed bytecode")
            if original.fields != changed.fields or len(changed.methods) != len(original.methods) + len(hooks):
                raise ValueError("Appearance wrapper changes upstream state/member inventory")
            for key, method in original.methods.items():
                if key not in hooks:
                    if method != changed.methods.get(key):
                        raise ValueError("Unrelated upstream method changed")
                    continue
                kept = changed.methods.get(("blockharbor$original$" + key[0], key[1]))
                if kept is None or kept["attrs"] != method["attrs"] or kept["flags"] != (method["flags"] & ~5) | 2:
                    raise ValueError("Original Code/debug/annotations were not preserved")
                if changed.methods[key]["flags"] != method["flags"]:
                    raise ValueError("Wrapper visibility changed")
                code, calls = _code(changed, key), _calls(changed, key)
                kind = hooks[key]
                if kind == "void" and (code != bytes([177]) or calls):
                    raise ValueError("Network/persistence no-op has a side effect")
                if kind == "false" and (code != bytes([3, 172]) or calls):
                    raise ValueError("Network/persistence capability was not refused")
                if kind == "selection" and (len(code) != 6 or code[:3] != bytes([42, 43, 184]) or code[-1] != 177
                        or calls != [("blockharbor/join/bridge/AppearanceBridge", "selection", "(Ljava/lang/Object;Ljava/lang/Object;)V")]):
                    raise ValueError("Wrong owned selection callback")
                if kind == "upload":
                    expected = [(QS + "client/util/MojangSkinUploader$UploadResult", "<init>", "(ZLjava/lang/String;I)V")]
                    if len(code) != 15 or code[:1] != bytes([187]) or code[3:6] != bytes([89, 3, 19]) or code[8:11] != bytes([17, 1, 147]) or code[-1] != 176 or calls != expected:
                        raise ValueError("Public upload must return false/403 without any network or token access")
                verified.append({"class": owner, "method": key[0], "descriptor": key[1], "behavior": kind,
                                 "originalCodePreserved": True, "patchedClassSha256": hashlib.sha256(changed_bytes).hexdigest()})
        audit = _audit_calls(archive)
        members = _quick_members(archive)
    output = _run(java, classes, artifact, "blockharbor.join.bridge.OwnedAppearanceTransportHarness", patched_root, source, classes)
    expected = "PASS: 4 genuine Quick Skin transport wrappers; owned network boundary calls=0; minecraft=NOT_RUN"
    if output != expected:
        raise ValueError("Genuine transport guard did not execute against the tripwire")
    output = _run(java, classes, artifact, "blockharbor.join.bridge.OwnedAppearanceStateHarness", source, classes)
    if output != "PASS: 15 genuine Quick Skin pure-state checks; owned type boundaries; minecraft=NOT_RUN":
        raise ValueError("Genuine owner/render/model state is incoherent")
    return {"status": "passed", "classes": 6, "wrappers": verified, "callsiteAudit": audit, "reflectionMembers": members,
            "executedGenuineTransportMethods": 4, "ownedNetworkBoundaryCalls": 0, "genuinePureStateChecks": 15, "minecraft": "NOT_RUN"}


def _audit_calls(archive):
    direct, counts, public_upload, save_branches = [], {"sendToServer": 0, "sendToPlayer": 0}, [], []
    classes = {}
    for entry in archive.namelist():
        if not entry.startswith(QS) or not entry.endswith(".class"):
            continue
        clazz = join.ClassFile(archive.read(entry)); classes[entry[:-6]] = clazz
        for key, method in clazz.methods.items():
            if "Code" not in method["attrs"]:
                continue
            code = _code(clazz, key)
            for offset, ref in clazz.calls(key):
                owner, name, descriptor = ref
                if owner == "dev/architectury/networking/NetworkManager" and name.startswith("send"):
                    direct.append((entry[:-6], key[0], ref))
                if owner.startswith(("net/minecraft/network/", "net/neoforged/")) and name.startswith("send"):
                    raise ValueError("Additional unguarded native/game send sink")
                if owner == QS + "networking/NetworkTransport" and name in counts:
                    counts[name] += 1
                if owner == "java/net/HttpURLConnection" and name == "getOutputStream":
                    public_upload.append((entry[:-6], key[0]))
                if owner == QS + "config/ClientConfig" and name == "save" and code[offset + 3] != 87:
                    save_branches.append((entry[:-6], key[0]))
    if len(direct) != 2 or {row[:2] for row in direct} != {(QS + "networking/PayloadNetworkTransport", "sendToServer"), (QS + "networking/PayloadNetworkTransport", "sendToPlayer")}:
        raise ValueError("The two reviewed transport methods are not the sole game send sinks")
    if counts != {"sendToServer": 18, "sendToPlayer": 22}:
        raise ValueError("Genuine Quick Skin packet call inventory changed")
    if public_upload != [(QS + "client/util/MojangSkinUploader", "uploadSkin")]:
        raise ValueError("Unexpected public HTTP upload sink")
    if set(save_branches) != {(QS + "client/services/LocalContentIdMigration", "migrateClientConfig"), (QS + "config/ClientConfig", "save")}:
        raise ValueError("A menu selection now depends on writing ClientConfig")
    appearance = classes[QS + "client/services/PlayerAppearanceService"]
    apply = ("applyLook", "(Ljava/util/UUID;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;)V")
    calls = _calls(appearance, apply)
    if (QS + "client/services/PlayerAppearanceService", "syncIfLocal", "(Ljava/util/UUID;)V") not in calls:
        raise ValueError("Actual applyLook no longer reaches the owned event hook")
    mixin = classes[QS + "mixin/PlayerInfoMixin"]
    key = ("quickskin$overrideSkinTail", "(Lorg/spongepowered/asm/mixin/injection/callback/CallbackInfoReturnable;)V")
    required = {(QS + "client/services/PlayerAppearanceService", "getSkinLocation", "(Ljava/util/UUID;)Lnet/minecraft/resources/ResourceLocation;"),
                (QS + "client/services/PlayerAppearanceService", "getModelName", "(Ljava/util/UUID;)Ljava/lang/String;"),
                ("com/mojang/authlib/GameProfile", "getId", "()Ljava/util/UUID;"),
                ("org/spongepowered/asm/mixin/injection/callback/CallbackInfoReturnable", "setReturnValue", "(Ljava/lang/Object;)V")}
    if not required.issubset(_calls(mixin, key)):
        raise ValueError("Genuine UUID-preserving final renderer hook changed")
    refresh = ("quickskin$refreshSkinLookup", "()V")
    if (QS + "mixin/PlayerInfoMixin", "createSkinLookup", "(Lcom/mojang/authlib/GameProfile;)Ljava/util/function/Supplier;") not in _calls(mixin, refresh):
        raise ValueError("Genuine withdrawal no longer invalidates the cached vanilla lookup")
    clear = _code(appearance, ("clearAssignedSkin", "()V"))
    if len(clear) != 6 or clear[:3] != bytes([42, 1, 181]) or clear[-1] != 177 or appearance.ref(int.from_bytes(clear[3:5], "big")) != (QS + "client/services/PlayerAppearanceService", "ownLook", "L" + QS + "client/services/PlayerAppearanceService$OwnLook;"):
        raise ValueError("Genuine local ownership reset changed")
    return {"packetCallers": counts, "directGameSendSinks": len(direct), "publicUploadSinks": len(public_upload),
            "menuSaveResult": "ignored-by-all-menu-callers", "gameSelection": "applyLook->syncIfLocal",
            "renderSourceClassSha256": hashlib.sha256(archive.read(QS + "mixin/PlayerInfoMixin.class")).hexdigest(),
            "runtimeConsumer": "actual merged PlayerInfo.getSkin call chain required before ready"}


def _quick_specs():
    ref = "L" + QS + "platform/TextureReference;"
    expected = {
        "client/services/PlayerAppearanceService": [("ownAppearance", "(Ljava/util/UUID;)L" + QS + "common/data/PlayerAppearance;"), ("clearAssignedSkin", "()V")],
        "client/services/LocalAssetManager": [("getInstance", "()L" + QS + "client/services/LocalAssetManager;"), ("getSourcePath", "(Ljava/lang/String;)Ljava/nio/file/Path;")],
        "client/services/ModelService": [("getInstance", "()L" + QS + "client/services/ModelService;"), ("getModelOverride", "(Ljava/util/UUID;)Ljava/lang/String;"),
                                          ("setModelOverride", "(Ljava/util/UUID;Ljava/lang/String;)V"), ("clearModelOverride", "(Ljava/util/UUID;)V")],
        "common/data/PlayerAppearanceRepository": [("getInstance", "()L" + QS + "common/data/PlayerAppearanceRepository;"),
                                                    ("getAppearance", "(Ljava/util/UUID;)L" + QS + "common/data/PlayerAppearance;"),
                                                    ("setAppearance", "(L" + QS + "common/data/PlayerAppearance;)V"), ("removeAppearance", "(Ljava/util/UUID;)V")],
        "common/data/PlayerAppearance": [("<init>", "(Ljava/util/UUID;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;)V"), ("getSkinId", "()Ljava/lang/String;"),
                                         ("getModel", "()Ljava/lang/String;"), ("setSkinLocation", "(" + ref + ")V"), ("getCapeId", "()Ljava/lang/String;"),
                                         ("getCapeLocation", "()" + ref), ("setCapeLocation", "(" + ref + ")V"), ("getElytraId", "()Ljava/lang/String;"),
                                         ("getElytraLocation", "()" + ref), ("setElytraId", "(Ljava/lang/String;)V"), ("setElytraLocation", "(" + ref + ")V")],
        "platform/MinecraftTextures": [("reference", "(Lnet/minecraft/resources/ResourceLocation;)" + ref)],
        "platform/MinecraftTextures$Reference": [("<init>", "(Lnet/minecraft/resources/ResourceLocation;)V")],
        "platform/TextureReference": [("namespace", "()Ljava/lang/String;"), ("path", "()Ljava/lang/String;")],
        "client/compat/QuickSkinSkinLookupAccess": [("quickskin$refreshSkinLookup", "()V")],
    }
    return expected


def _quick_members(archive):
    expected = _quick_specs()
    rows = []
    for name, members in expected.items():
        raw = archive.read(QS + name + ".class"); clazz = join.ClassFile(raw)
        if hashlib.sha256(raw).hexdigest() != REFLECTION_PINS[QS + name]:
            raise ValueError("Genuine reflection class changed")
        for member in members:
            # The nested value record is private and is constructed only by the
            # genuine public MinecraftTextures.reference factory, never reflected.
            expected_access = 2 if name == "platform/MinecraftTextures$Reference" else 1
            if member not in clazz.methods or clazz.methods[member]["flags"] & 7 != expected_access:
                raise ValueError("Genuine Quick Skin reflection member missing: " + name + "." + member[0])
            rows.append({"class": QS + name, "member": member[0], "descriptor": member[1], "classSha256": hashlib.sha256(raw).hexdigest()})
    clazz = join.ClassFile(archive.read(QS + "client/services/PlayerAppearanceService.class"))
    for field in ("applyingNetworkUpdate", "reloadingTransparency", "applyingAssignedSkin"):
        if (field, "Z") not in clazz.fields:
            raise ValueError("Missing source/echo suppression state")
        rows.append({"class": QS + "client/services/PlayerAppearanceService", "member": field, "descriptor": "Z"})
    return rows


def _minecraft(client, mapping):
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
        return {"void": "V", "boolean": "Z", "byte": "B", "int": "I"}.get(name) or "L" + names.get(name, name).replace(".", "/") + ";"
    expected = [
        ("net.minecraft.client.Minecraft", "getInstance", (), "net.minecraft.client.Minecraft"),
        ("net.minecraft.client.Minecraft", "getTextureManager", (), "net.minecraft.client.renderer.texture.TextureManager"),
        ("net.minecraft.client.Minecraft", "getConnection", (), "net.minecraft.client.multiplayer.ClientPacketListener"),
        ("net.minecraft.client.multiplayer.ClientPacketListener", "getPlayerInfo", ("java.util.UUID",), "net.minecraft.client.multiplayer.PlayerInfo"),
        ("net.minecraft.util.thread.BlockableEventLoop", "isSameThread", (), "boolean"),
        ("net.minecraft.util.thread.BlockableEventLoop", "execute", ("java.lang.Runnable",), "void"),
        ("com.mojang.blaze3d.platform.NativeImage", "read", ("byte[]",), "com.mojang.blaze3d.platform.NativeImage"),
        ("com.mojang.blaze3d.platform.NativeImage", "close", (), "void"),
        ("net.minecraft.client.renderer.texture.DynamicTexture", "<init>", ("com.mojang.blaze3d.platform.NativeImage",), "void"),
        ("net.minecraft.client.renderer.texture.DynamicTexture", "close", (), "void"),
        ("net.minecraft.client.renderer.texture.TextureManager", "register", ("net.minecraft.resources.ResourceLocation", "net.minecraft.client.renderer.texture.AbstractTexture"), "void"),
        ("net.minecraft.client.renderer.texture.TextureManager", "release", ("net.minecraft.resources.ResourceLocation",), "void"),
        ("net.minecraft.resources.ResourceLocation", "fromNamespaceAndPath", ("java.lang.String", "java.lang.String"), "net.minecraft.resources.ResourceLocation"),
        ("net.minecraft.world.entity.Entity", "getUUID", (), "java.util.UUID"),
        ("net.minecraft.world.entity.player.Player", "getScoreboardName", (), "java.lang.String"),
    ]
    rows = []
    with zipfile.ZipFile(client) as archive:
        for owner, member, params, result in expected:
            spelling = result + " " + member + "(" + ",".join(params) + ")"
            matches = []
            for line in blocks[owner]:
                left, right = line.rsplit(" -> ", 1); left = re.sub(r"^\d+:\d+:", "", left); left = re.sub(r":\d+(?::\d+)?$", "", left)
                if left == spelling:
                    matches.append(right)
            if len(matches) != 1:
                raise ValueError("Official Minecraft appearance member mismatch: " + spelling)
            raw = archive.read(names[owner].replace(".", "/") + ".class")
            if hashlib.sha256(raw).hexdigest() != MC_PINS[owner]:
                raise ValueError("Genuine Minecraft class changed")
            clazz = join.ClassFile(raw); descriptor = "(" + "".join(map(dtype, params)) + ")" + dtype(result)
            if descriptor != MC_MEMBERS.get((owner, member)) or (matches[0], descriptor) not in clazz.methods or not clazz.methods[matches[0], descriptor]["flags"] & 1:
                raise ValueError("Missing genuine public texture/identity method")
            rows.append({"class": owner, "member": member, "descriptor": descriptor, "classSha256": MC_PINS[owner]})
    return {"status": "passed", "members": rows, "minecraft": "NOT_RUN", "identityPolicy": "existing-game-UUID-preserved"}


def _same(actual, expected):
    if type(actual) is not type(expected):
        raise ValueError("Appearance evidence type mismatch")
    if isinstance(expected, dict):
        if actual.keys() != expected.keys():
            raise ValueError("Appearance evidence fields changed")
        for key in expected:
            _same(actual[key], expected[key])
    elif isinstance(expected, list):
        if len(actual) != len(expected):
            raise ValueError("Appearance evidence list changed")
        for left, right in zip(actual, expected):
            _same(left, right)
    elif actual != expected:
        raise ValueError("Appearance evidence value mismatch")


def _completed(report, *, root=ROOT):
    """Read-only report authority: finite schema, exact pins and the current source bundle."""
    join._finite(report)
    expected_keys = {"format", "status", "sourceCommit", "agentSha256", "sourceSha256", "minecraft", "steam", "twoComputer", "gpuPixels",
                     "sourceBuild", "ownedJvmContracts", "javaPythonPng", "upstream", "documentedQuickSkinSourceCommit",
                     "genuineQuickSkin", "genuineMinecraft", "optionalCustomSkinLoader"}
    if type(report) is not dict or report.keys() != expected_keys:
        raise ValueError("Incomplete appearance verification evidence")
    metadata = validate_bundle(root)
    for key, value in {"format": FORMAT, "status": "passed", "agentSha256": metadata["sha256"], "sourceSha256": metadata["sourceSha256"],
                       "minecraft": "NOT_RUN", "steam": "NOT_RUN", "twoComputer": "NOT_RUN", "gpuPixels": "NOT_RUN", "upstream": UPSTREAM,
                       "documentedQuickSkinSourceCommit": SOURCE_COMMIT,
                       "sourceBuild": {"status": "passed", "byteForByte": True},
                       "ownedJvmContracts": {"status": "passed", "checks": OWNED_CHECKS, "jvmVerification": "-Xverify:all"},
                       "optionalCustomSkinLoader": {"status": "passed", "role": "ordinary baseline only; private PNG never added to its sources", "required": False}}.items():
        _same(report[key], value)
    if report["sourceCommit"] is not None and (type(report["sourceCommit"]) is not str or not re.fullmatch(r"[0-9a-f]{40}", report["sourceCommit"])):
        raise ValueError("Invalid appearance source revision")
    png = report["javaPythonPng"]
    if type(png) is not dict or png.keys() != {"status", "sha256", "size", "byteForByte", "file"}:
        raise ValueError("Missing cross-language image identity")
    _same({key: png[key] for key in ("status", "byteForByte", "file")}, {"status": "passed", "byteForByte": True, "file": "java-pixel-skin.png"})
    if type(png["size"]) is not int or not 45 <= png["size"] <= 32768 or type(png["sha256"]) is not str or not re.fullmatch(r"[0-9a-f]{64}", png["sha256"]):
        raise ValueError("Invalid cross-language image digest")
    quick = report["genuineQuickSkin"]
    if type(quick) is not dict or quick.keys() != {"status", "classes", "wrappers", "callsiteAudit", "reflectionMembers", "executedGenuineTransportMethods", "ownedNetworkBoundaryCalls", "genuinePureStateChecks", "minecraft"}:
        raise ValueError("Incomplete genuine Quick Skin evidence")
    for key, value in {"status": "passed", "classes": 6, "executedGenuineTransportMethods": 4, "ownedNetworkBoundaryCalls": 0, "genuinePureStateChecks": 15, "minecraft": "NOT_RUN"}.items():
        _same(quick[key], value)
    wanted = {(owner, name, descriptor, behavior) for owner, hooks in _hooks().items() for (name, descriptor), behavior in hooks.items()}
    actual = set()
    if type(quick["wrappers"]) is not list:
        raise ValueError("Missing genuine wrappers")
    for row in quick["wrappers"]:
        if type(row) is not dict or row.keys() != {"class", "method", "descriptor", "behavior", "originalCodePreserved", "patchedClassSha256"}:
            raise ValueError("Invalid wrapper evidence")
        if any(type(row[key]) is not str for key in ("class", "method", "descriptor", "behavior", "patchedClassSha256")):
            raise ValueError("Invalid wrapper evidence types")
        _same(row["originalCodePreserved"], True)
        if row["patchedClassSha256"] != PATCHED_PINS.get(row["class"]):
            raise ValueError("Unbound patched class hash")
        actual.add((row["class"], row["method"], row["descriptor"], row["behavior"]))
    if actual != wanted or len(quick["wrappers"]) != len(wanted):
        raise ValueError("Missing, duplicated or additional wrapper")
    audit = {"packetCallers": {"sendToServer": 18, "sendToPlayer": 22}, "directGameSendSinks": 2, "publicUploadSinks": 1,
             "menuSaveResult": "ignored-by-all-menu-callers", "gameSelection": "applyLook->syncIfLocal",
             "renderSourceClassSha256": "e2e8ffb198f4bcd853cad75d70f1c90509249b035fb18dce5fde029bc935b523",
             "runtimeConsumer": "actual merged PlayerInfo.getSkin call chain required before ready"}
    _same(quick["callsiteAudit"], audit)
    reflection = quick["reflectionMembers"]
    specs = {(QS + owner, name, desc) for owner, members in _quick_specs().items() for name, desc in members}
    fields = {(QS + "client/services/PlayerAppearanceService", name, "Z") for name in ("applyingNetworkUpdate", "reloadingTransparency", "applyingAssignedSkin")}
    seen = set()
    if type(reflection) is not list:
        raise ValueError("Missing reflection evidence")
    for row in reflection:
        if type(row) is not dict or row.keys() not in ({"class", "member", "descriptor", "classSha256"}, {"class", "member", "descriptor"}):
            raise ValueError("Invalid reflection member evidence")
        if any(type(value) is not str for value in row.values()):
            raise ValueError("Invalid reflection member evidence types")
        key = (row["class"], row["member"], row["descriptor"])
        if key in seen or key not in specs | fields or ("classSha256" in row) != (key in specs):
            raise ValueError("Reflection member inventory changed")
        if key in specs and row["classSha256"] != REFLECTION_PINS.get(row["class"]):
            raise ValueError("Wrong genuine reflection class hash")
        seen.add(key)
    if seen != specs | fields:
        raise ValueError("Incomplete reflection member inventory")
    minecraft = report["genuineMinecraft"]
    if type(minecraft) is not dict or minecraft.keys() != {"status", "members", "minecraft", "identityPolicy"}:
        raise ValueError("Missing genuine Minecraft consumer evidence")
    for key, value in {"status": "passed", "minecraft": "NOT_RUN", "identityPolicy": "existing-game-UUID-preserved"}.items():
        _same(minecraft[key], value)
    expected_members = set(MC_MEMBERS)
    seen = set()
    if type(minecraft["members"]) is not list:
        raise ValueError("Missing genuine texture members")
    for row in minecraft["members"]:
        if type(row) is not dict or row.keys() != {"class", "member", "descriptor", "classSha256"}:
            raise ValueError("Invalid genuine texture member")
        if any(type(value) is not str for value in row.values()):
            raise ValueError("Invalid genuine texture member types")
        key = (row["class"], row["member"])
        if key not in expected_members or key in seen or row["classSha256"] != MC_PINS.get(row["class"]) or row["descriptor"] != MC_MEMBERS[key]:
            raise ValueError("Genuine texture member binding changed")
        seen.add(key)
    if seen != expected_members:
        raise ValueError("Incomplete genuine texture member inventory")
    return report


def read_report(path, *, root=ROOT):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 512 * 1024:
        raise ValueError("Invalid appearance report path")
    report = json.loads(path.read_text("utf-8"), object_pairs_hook=join._unique)
    return _completed(report, root=root)


def verify(java, output, artifact_cache):
    output = Path(output).resolve(); output.parent.mkdir(parents=True, exist_ok=True)
    metadata = validate_bundle(ROOT)
    report = {"format": FORMAT, "status": "failed", "sourceCommit": os.environ.get("GITHUB_SHA"), "agentSha256": metadata["sha256"],
              "sourceSha256": metadata["sourceSha256"], "minecraft": "NOT_RUN", "steam": "NOT_RUN", "twoComputer": "NOT_RUN", "gpuPixels": "NOT_RUN"}
    try:
        with tempfile.TemporaryDirectory(prefix="room-appearance-verify-", dir=output.parent) as temporary:
            work = Path(temporary).resolve(); rebuilt = work / "agent.jar"
            if builder.build(java, rebuilt) != metadata or rebuilt.read_bytes() != (ROOT / metadata["file"]).read_bytes():
                raise ValueError("Appearance agent does not rebuild byte-for-byte")
            report["sourceBuild"] = {"status": "passed", "byteForByte": True}
            classes = work / "classes"; classes.mkdir()
            builder.compile_sources(java, sorted((ROOT / "java/world_join_agent/test").rglob("*.java")), classes, rebuilt)
            owned = _run(java, classes, rebuilt, "blockharbor.join.bridge.RoomAppearanceHarness", work / "owned")
            match = re.fullmatch(r"PASS: (\d+) owned room-appearance contracts; minecraft=NOT_RUN; steam=NOT_RUN", owned)
            if not match or int(match[1]) != OWNED_CHECKS:
                raise ValueError("Missing required appearance IPC/image/heartbeat contracts: " + owned)
            report["ownedJvmContracts"] = {"status": "passed", "checks": int(match[1]), "jvmVerification": "-Xverify:all"}
            sys.path.insert(0, str(ROOT))
            from launcher.room_appearance_cache import pixel_png
            sample = (work / "owned/java-pixel-skin.png").read_bytes()
            if pixel_png(sample, "slim") != sample:
                raise ValueError("Python changed the genuine Java encoder content ID")
            sample_path = output.parent / "java-pixel-skin.png"; sample_path.write_bytes(sample)
            report["javaPythonPng"] = {"status": "passed", "sha256": hashlib.sha256(sample).hexdigest(), "size": len(sample), "byteForByte": True, "file": sample_path.name}
            cache = Path(artifact_cache).resolve(); paths = {name: join._fetch(cache, name, value) for name, value in UPSTREAM.items()}
            report["upstream"] = UPSTREAM; report["documentedQuickSkinSourceCommit"] = SOURCE_COMMIT
            report["genuineQuickSkin"] = _genuine(java, classes, rebuilt, paths["quickskin.jar"], work)
            report["genuineMinecraft"] = _minecraft(paths["minecraft-client.jar"], paths["minecraft-client-mappings.txt"])
            with zipfile.ZipFile(paths["customskinloader.jar"]) as csl:
                if b"Implementation-Version: 14.27" not in csl.read("META-INF/MANIFEST.MF") or "customskinloader/CustomSkinLoader.class" not in csl.namelist():
                    raise ValueError("Unexpected optional CustomSkinLoader origin")
            report["optionalCustomSkinLoader"] = {"status": "passed", "role": "ordinary baseline only; private PNG never added to its sources", "required": False}
            report["status"] = "passed"
            _completed(report)
    except Exception as error:
        report["failure"] = type(error).__name__ + ": " + str(error)
        output.write_text(json.dumps(report, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        raise
    output.write_text(json.dumps(report, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    print("PASS: owned M5 bridge; genuine Quick Skin wrappers/member audit; genuine Mojang texture contract; Java/Python PNG identity")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--java", default=shutil.which("java"))
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/room-appearance-agent/report.json")
    parser.add_argument("--artifact-cache", type=Path, default=ROOT / "artifacts/world-join-inputs")
    args = parser.parse_args()
    if not args.java:
        parser.error("A full Java 21 JDK is required")
    verify(args.java, args.output, args.artifact_cache)


if __name__ == "__main__":
    main()
