"""Rebuild the optional local chat widget with a JDK 17+ (targets Java 8).

python widget.py                         Build from the small, checked-in table
python widget.py --bindings directory    Also regenerate from Mojang client_mappings
                                        files named <release>.txt in directory

Uses only GUI names needed by the widget. No Minecraft code or resources,
full Mojang mappings, game archives or third-party mods are distributed.
"""
import argparse
from pathlib import Path
import re
import subprocess
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent
BINDINGS = HERE / "screen.tsv"
MENUS = HERE / "join.tsv"
CLIENT = "net.minecraft.client."
SCREEN = CLIENT + "gui.screens.Screen"
CHAT = CLIENT + "gui.screens.ChatScreen"
BUTTON = CLIENT + "gui.components.Button"
LISTENER = CLIENT + "gui.components.events.GuiEventListener"
WIDGET = CLIENT + "gui.components.AbstractWidget"
TEXT = "net.minecraft.network.chat."
MC = CLIENT + "Minecraft"
KEYS = {
    MC: {"getInstance", "hasSingleplayerServer", "screen"},
    SCREEN: {"width", "children", "addRenderableWidget", "addButton", "removeWidget", "buttons"},
    BUTTON: {"builder"}, BUTTON+"$Builder": {"bounds", "build"}, BUTTON+"$OnPress": set(),
    CHAT: set(), TEXT+"Component": {"literal"}, TEXT+"TextComponent": set(),
    LISTENER: set(), WIDGET: set(),
}


def select(path):
    names, owner = {}, ""
    with path.open(encoding="utf-8") as raw:
        for line in raw:
            if line.startswith("#"):
                continue
            if not line.startswith(" "):
                owner = line.split(" ", 1)[0]
                if owner in KEYS:
                    names[owner] = line.strip().split(" -> ")[1].rstrip(":")
            elif owner in KEYS:
                words = line.split()
                key = words[1].split("(")[0]
                if key in KEYS[owner]:
                    names[owner + "." + key] = words[-1]
    old = SCREEN+".addButton" in names
    return [
        path.stem, names[MC], names[MC+".getInstance"], names[MC+".hasSingleplayerServer"],
        names[MC+".screen"], names[SCREEN], names[CHAT], names[SCREEN+".width"],
        names[SCREEN+".children"], names[SCREEN+(".addButton" if old else ".addRenderableWidget")],
        names[WIDGET if old else LISTENER], names[SCREEN+(".buttons" if old else ".removeWidget")],
        names[BUTTON], names[BUTTON+"$OnPress"], names[TEXT+"Component"],
        names.get(TEXT+"Component.literal", "-"), names.get(TEXT+"TextComponent", "-"),
        names.get(BUTTON+".builder", "-"), names.get(BUTTON+"$Builder.bounds", "-"),
        names.get(BUTTON+"$Builder.build", "-")
    ]


def menus(path):
    # Only fixed runtime names needed for the normal multiplayer UI.
    gui = CLIENT + "gui.screens."
    keys = [gui + v for v in ("TitleScreen", "multiplayer.JoinMultiplayerScreen",
                               "DisconnectedScreen", "ConnectScreen")]
    keys.append(CLIENT + "multiplayer.ServerData")
    names, owner = {}, ""
    with path.open(encoding="utf-8") as raw:
        for line in raw:
            if line.startswith("#"):
                continue
            if not line.startswith(" "):
                owner = line.split(" ", 1)[0]
                if owner in keys:
                    names[owner] = line.strip().split(" -> ")[1].rstrip(":")
            elif owner == MC:
                words = line.split()
                key = words[1].split("(")[0]
                if key in ("level", "setScreen", "getOverlay", "isGameLoadFinished"):
                    names[key] = words[-1]
    return [path.stem, names["level"], names["setScreen"], *[names[k] for k in keys],
            names["getOverlay"], names.get("isGameLoadFinished", "-")]


def generate(directory):
    versions = sorted((p for p in directory.glob("*.txt") if re.fullmatch(
        r'1\.(?:14\.4|1[5-9]|2[01])(?:\.\d+)?', p.stem)),
        key=lambda p: tuple(map(int, p.stem.split("."))))
    rows = [select(path) for path in versions]
    assert len(rows) == 39, "Expected all 39 releases 1.14.4 through 1.21.11"
    MENUS.write_bytes("".join("\t".join(menus(path)) + "\n" for path in versions).encode("ascii"))
    BINDINGS.write_bytes("".join("\t".join(row) + "\n" for row in rows).encode("ascii"))


def legacy(dest):
    # javac cannot import the legacy client's unnamed package from a named
    # package. Compile our four tiny controls against local type-only stubs,
    # then move just our own controls into our package. No client JAR is
    # opened by this build and no stub is included in the output.
    template = (HERE / "LegacyButton.java.in").read_text(encoding="utf-8")
    rows = (HERE / "legacy.tsv").read_text(encoding="ascii").splitlines()
    pairs = sorted({(r.split()[1], r.split()[6]) for r in rows})
    assert len(pairs) == 4
    classes = dest / "org/blockharbor/widget"
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        for client, button in pairs:
            assert re.fullmatch(r"[a-z]{3}", client) and re.fullmatch(r"[a-z]{3}", button)
            (work / (client + ".java")).write_text("public class " + client + " {}")
            stub = """public class BUTTON {
                public BUTTON(int id, int x, int y, int w, int h, String s) {}
                public boolean c(CLIENT mc, int x, int y) {return false;}
            }"""
            (work / (button + ".java")).write_text(stub.replace("BUTTON", button).replace("CLIENT", client))
            (work / ("LegacyButton_" + client + ".java")).write_text(
                template.replace("BUTTON", button).replace("CLIENT", client), encoding="utf-8")
        compile_java(work, *sorted(work.glob("*.java")))
        for client, _ in pairs:
            name = "LegacyButton_" + client
            data = (work / (name + ".class")).read_bytes()
            # CONSTANT_Utf8 entries for this class and its stack map types
            # refer to a single binary name. Verify its uniqueness first.
            def literal(string):
                return b"\x01" + len(string).to_bytes(2, "big") + string.encode("ascii")
            assert data.count(name.encode("ascii")) == 1 and data.count(literal(name)) == 1
            (classes / (name + ".class")).write_bytes(
                data.replace(literal(name), literal("org/blockharbor/widget/" + name)))


def compile_java(dest, *sources):
    subprocess.run(["javac", "--release", "8", "-g:lines", "-encoding", "UTF-8",
                    "-Xlint:all,-options", "-Werror", "-proc:none", "-classpath", dest, "-d", dest,
                    *sources], check=True)


def build():
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp)
        compile_java(dest, HERE/"ChatButton.java", HERE/"LiveJoin.java", HERE/"LegacyChat.java", HERE/"LegacySkins.java", HERE/"Skins1201.java", HERE/"NamedSkins.java", HERE/"WardrobeMenu.java", HERE/"OutfitModel.java", HERE/"OutfitCanvas.java")
        legacy(dest)
        with zipfile.ZipFile(HERE/"chat-button.zip", "w") as out:
            out.writestr(zipfile.ZipInfo("META-INF/MANIFEST.MF"),
                         b"Manifest-Version: 1.0\r\nAutomatic-Module-Name: org.blockharbor.widget\r\n\r\n")
            out.writestr(zipfile.ZipInfo("org/blockharbor/widget/join.tsv"), MENUS.read_bytes())
            out.writestr(zipfile.ZipInfo("org/blockharbor/widget/screen.tsv"), BINDINGS.read_bytes())
            out.writestr(zipfile.ZipInfo("org/blockharbor/widget/legacy.tsv"), (HERE/"legacy.tsv").read_bytes())
            out.writestr(zipfile.ZipInfo("org/blockharbor/widget/skins.tsv"), (HERE/"skins.tsv").read_bytes())
            out.writestr(zipfile.ZipInfo("org/blockharbor/widget/wardrobe.tsv"), (HERE/"wardrobe.tsv").read_bytes())
            for f in sorted(dest.rglob("*.class")):
                out.writestr(zipfile.ZipInfo(f.relative_to(dest).as_posix()), f.read_bytes())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bindings', type=Path)
    args = parser.parse_args()
    if args.bindings:
        generate(args.bindings)
    build()
