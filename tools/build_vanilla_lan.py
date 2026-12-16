"""Rebuild the pinned Development Vanilla LAN chat adapter with JDK 25 and ASM 9.9.1.

--clients is optional and regenerates selectors from verified publisher JARs
and Mojang client_mappings for 1.14.4 onward. Older clients use reviewed
selectors pinned to their release class bytes. Runtime bindings for modded
clients use the corresponding SRG or intermediary namespace. No game
bytecode is distributed.
"""
import argparse
from io import BytesIO
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "java/vanilla_lan"
JOIN_BINDINGS = BASE / "join_bindings.json"
SOURCES = sorted((BASE / "src/blockharbor/lan").glob("*.java"))
ARTIFACT = ROOT / "bundled/execution/blockharbor-vanilla-lan.jar"
METADATA = ROOT / "launcher/vanilla_lan_catalog.json"
ASM_DIGEST = "6f3828a215c920059a5efa2fb55c233d6c54ec5cadca99ce1b1bdd10077c7ddd"
ASM = "org/objectweb/asm/"
PRIVATE = "bhv/chatpatch/asm/"
MANIFEST = b"Manifest-Version: 1.0\r\nPremain-Class: blockharbor.lan.LanAgent\r\n\r\n"
CLASSES = {
    "Minecraft": "client.Minecraft", "LocalPlayer": "client.player.LocalPlayer",
    "TitleScreen": "client.gui.screens.TitleScreen", "Screen": "client.gui.screens.Screen",
    "ChatScreen": "client.gui.screens.ChatScreen", "ChatFormatting": "ChatFormatting",
    "IntegratedServer": "client.server.IntegratedServer",
    **{key: "network.chat." + key for key in (
        "Style", "Component", "MutableComponent", "TextComponent", "ClickEvent",
        "ClickEvent$Action", "ClickEvent$SuggestCommand")},
}


def selected_names(data):
    targets = {"net.minecraft." + value: key for key, value in CLASSES.items()}
    names = {}
    for line in data.decode("utf-8").splitlines():
        if line.startswith("#") or not line:
            continue
        if not line.startswith(" "):
            key = targets.get(line.split()[0])
            if key:
                names[key] = [line.split()[-1].rstrip(":")]
        elif key:
            names[key].append(re.sub(r"^([0-9]+:[0-9]+:)?", "", line.strip()))
    return names


def route(version, names, jar):
    v = tuple(map(int, version.split(".")))
    legacy = v < (1, 16)
    def klass(key):
        return names[key][0] if names else "net.minecraft." + CLASSES[key]

    def member(key, sig):
        if not names:
            return sig.split("(")[0]
        found = [value.split(" -> ")[1] for value in names[key][1:]
                 if " " + sig + " -> " in value]
        if len(found) != 1:
            raise ValueError((version, key, sig, found))
        return found[0]

    screen = "ChatScreen" if v >= (1, 21, 11) else "Screen"
    clicked = "Component" if legacy else "Style"
    params = ",boolean" if v >= (1, 21, 11) else ""
    target = "Component" if legacy else "MutableComponent"
    props = {name: klass(name) for name in ("Minecraft", "TitleScreen", "Screen", "LocalPlayer", "IntegratedServer",
                                              "Component", "Style", "ClickEvent", "ChatFormatting")}
    props.update(
        clickOwner=klass(screen), tick=member("Minecraft", "tick()"),
        click=member(screen, f"handleComponentClicked(net.minecraft.network.chat.{clicked}{params})"),
        clickDesc="(L" + klass(clicked).replace(".", "/") + ";" + ("Z" if params else "") + ")Z",
        player=member("Minecraft", "player"), server=member("Minecraft", "getSingleplayerServer()"),
        port=member("IntegratedServer", "getPort()"), published=member("IntegratedServer", "isPublished()"),
        textType=klass(target), append=member(target, "append(net.minecraft.network.chat.Component)"),
        setStyle=member(target, "setStyle(net.minecraft.network.chat.Style)"),
        getClick=member("Style", "getClickEvent()"), green=member("ChatFormatting", "GREEN"),
        color=member("Style", ("set" if legacy else "with") + "Color(net.minecraft.ChatFormatting)"),
        underline=member("Style", ("set" if legacy else "with") + "Underlined(java.lang.Boolean)"),
        withClick=member("Style", ("set" if legacy else "with") + "ClickEvent(net.minecraft.network.chat.ClickEvent)"))
    if v in ((1, 16), (1, 16, 1)):
        # These two publisher clients strip the underline setter despite its mapping.
        props.pop("underline")
    if v < (26, 2):
        props["screen"] = member("Minecraft", "screen")
    if v < (26, 1):
        props["display"] = member("LocalPlayer", "displayClientMessage(net.minecraft.network.chat.Component,boolean)")
    if legacy:
        props["getStyle"] = member("Component", "getStyle()")
    else:
        props["empty"] = member("Style", "EMPTY")
    if v < (1, 19):
        props["TextComponent"] = klass("TextComponent")
    else:
        props["literal"] = member("Component", "literal(java.lang.String)")
    if v < (1, 21, 5):
        props.update(action=klass("ClickEvent$Action"), suggest=member("ClickEvent$Action", "SUGGEST_COMMAND"))
    else:
        props["suggestType"] = klass("ClickEvent$SuggestCommand")
    for name in ("Minecraft", "clickOwner"):
        data = jar.read(props[name].replace(".", "/") + ".class")
        props[name + "Hash"] = hashlib.sha256(data).hexdigest()
    return props


def release_pins(directory, lock):
    if __package__:
        from .vanilla_inputs import Inputs
    else:
        from vanilla_inputs import Inputs
    inputs = Inputs(directory, lock)
    # All inputs are pinned with independent SHA-256 before decoding.
    # SHA-1 is also the Mojang manifest's legacy content identifier.
    manifest = json.loads(inputs.read("manifest.json"))
    pins = {}
    for entry in manifest["versions"]:
        version = entry["id"]
        if entry["type"] != "release" or tuple(map(int, version.split("."))) < (1, 14, 4):
            continue
        spec = inputs.read(version + ".json")
        if hashlib.sha1(spec, usedforsecurity=False).hexdigest() != entry["sha1"]:
            raise ValueError(f"Wrong release metadata for {version}")
        downloads = json.loads(spec)["downloads"]
        names = {}
        if "client_mappings" in downloads:
            data = inputs.read(version + ".txt")
            if hashlib.sha1(data, usedforsecurity=False).hexdigest() != downloads["client_mappings"]["sha1"]:
                raise ValueError(f"Wrong mappings for {version}")
            names = selected_names(data)
        client = inputs.read(version + ".jar")
        digest = hashlib.sha1(client, usedforsecurity=False).hexdigest()
        if digest != downloads["client"]["sha1"]:
            raise ValueError(f"Wrong client for {version}")
        with zipfile.ZipFile(BytesIO(client)) as jar:
            pins[version] = {"sha1": digest, "bindings": route(version, names, jar)}
    return pins


def build(asm, target, pins):
    if hashlib.sha256(asm.read_bytes()).hexdigest() != ASM_DIGEST:
        raise ValueError("Expected org.ow2.asm:asm:9.9.1")
    members = {"META-INF/MANIFEST.MF": MANIFEST, "META-INF/ASM-LICENSE.txt": (BASE / "ASM-LICENSE.txt").read_bytes()}
    from verify_steam_room_runtime import DLL, OVERLAY, validate_bundle
    runtime = validate_bundle(ROOT)["files"]
    members["META-INF/lan-overlay.properties"] = "".join(
        name + "=" + runtime[name]["sha256"] + "\n" for name in (DLL, OVERLAY)
    ).encode("ascii")
    joins = json.loads(JOIN_BINDINGS.read_bytes())
    if not joins or not set(joins) <= set(pins):
        raise ValueError("Unexpected guest join bindings")
    for version, binding in joins.items():
        if set(binding).intersection(pins[version]["bindings"]) or binding["joinMode"] not in {
                "legacy", "constructor", "static4", "static5", "static6"}:
            raise ValueError("Unexpected connection selector: " + version)
        if any(not re.fullmatch(r"[a-zA-Z0-9_.$]+", word) for pair in binding.items() for word in pair):
            raise ValueError("Invalid connection property")
        props = "".join(key + "=" + value + "\n" for key, value in sorted(binding.items()))
        members["META-INF/join/" + version + ".properties"] = props.encode("ascii")
    for version, record in pins.items():
        props = "".join(key + "=" + value + "\n" for key, value in sorted(record["bindings"].items()))
        members["META-INF/lan/" + version + ".properties"] = props.encode("ascii")
    with tempfile.TemporaryDirectory() as temporary:
        subprocess.run(["javac", "--release", "8", "-Xlint:all,-options,-classfile", "-Werror", "-proc:none", "-g:none",
                        "-encoding", "UTF-8", "-cp", str(asm), "-d", temporary, *map(str, SOURCES)], check=True, timeout=60)
        for path in Path(temporary).rglob("*.class"):
            members[path.relative_to(temporary).as_posix()] = path.read_bytes()
    with zipfile.ZipFile(asm) as archive:
        for name in archive.namelist():
            if name.startswith(ASM) and name.endswith(".class"):
                members[name] = archive.read(name)
    if len(ASM) != len(PRIVATE):
        raise AssertionError()
    with zipfile.ZipFile(target, "w") as result:
        for name, data in sorted(members.items()):
            info = zipfile.ZipInfo(name.replace(ASM, PRIVATE))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            result.writestr(info, data.replace(ASM.encode(), PRIVATE.encode()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("asm", type=Path)
    parser.add_argument("--clients", type=Path)
    parser.add_argument("--client-sha256", type=Path, help="Reviewed JSON filename-to-SHA256 lock, required with --clients")
    args = parser.parse_args()
    catalog = json.loads(METADATA.read_bytes())
    pins, loaders = catalog["releases"], catalog["loaders"]
    if args.clients:
        regenerated = release_pins(args.clients, args.client_sha256)
        for version, pin in regenerated.items():
            if version in pins and pins[version]["sha1"] != pin["sha1"]:
                raise ValueError(f"Review runtime bindings for changed release {version}")
        pins.update(regenerated)
    for name, item in loaders.items():
        version, kind = name.split("+")
        runtime = item["bindings"]
        if kind != runtime["loader"] or version not in pins:
            raise ValueError(name)
        for key in ("Minecraft", "IntegratedServer", "clickOwner"):
            if key + "Source" in runtime:
                original = pins[version]["bindings"]
                if (original[key] != runtime[key + "Source"] or original[key + "Hash"] != runtime[key + "Hash"]):
                    raise ValueError(f"Invalid source pin for {name} {key}")
    build(args.asm, ARTIFACT, {**pins, **loaders})
    record = {"file": ARTIFACT.relative_to(ROOT).as_posix(), "size": ARTIFACT.stat().st_size,
              "sha256": hashlib.sha256(ARTIFACT.read_bytes()).hexdigest(),
              "sourceSha256": {path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                               for path in (*SOURCES, JOIN_BINDINGS, BASE / "ASM-LICENSE.txt", Path(__file__).resolve())},
              "releases": pins, "loaders": loaders}
    METADATA.write_bytes((json.dumps(record, indent=2) + "\n").encode())


if __name__ == "__main__":
    main()
