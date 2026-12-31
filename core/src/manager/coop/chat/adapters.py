"""Build the client-only Fabric/Quilt and NeoForge invite archives.

Run with JDK 21 and a local directory containing the following jars:
 - sponge-mixin-0.15.5+mixin.0.8.7 from Fabric;
 - NeoForge 21.1.200 universal, FML loader 4.0.41, bus 8.0.5,
   mergetool 2.0.0 API and Brigadier 1.1.8.
All Minecraft descriptors are synthetic compilation signatures, as in build.py.
No Minecraft files are copied into the jars. Forge 47 uses build.py separately.
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile
from build import SIGNATURES, HERE

FABRIC = {
    "class_310": """class class_310 {
      public static native class_310 method_1551();
      public native boolean method_1496();
      public class_746 field_1724;
    }""",
    "class_437": "class class_437 {}",
    "class_746": """class class_746 {
      public native void method_7353(class_2561 text, boolean bar);
    }""",
    "class_2561": """interface class_2561 {
      static class_5250 method_43470(String s){ throw new UnsupportedOperationException(); }
    }""",
    "class_5250": """class class_5250 implements class_2561 {
      public native class_5250 method_10862(class_2583 style);
    }""",
    "class_2558": """class class_2558 {
      public enum class_2559 { field_11745 }
      public class_2558(class_2559 action, String value){}
    }""",
    "class_2583": """class class_2583 {
      public static class_2583 field_24360;
      public native class_2558 method_10970();
      public native class_2583 method_36139(int color);
      public native class_2583 method_30938(Boolean underline);
      public native class_2583 method_10958(class_2558 click);
    }""",
}

NAMES = {
    "m_91087_":"getInstance", "m_91090_":"hasSingleplayerServer",
    "f_91074_":"player", "f_91065_":"gui", "m_93076_":"getChat",
    "m_93800_":"getClickedComponentStyleAt", "m_131182_":"getClickEvent",
    "m_178520_":"withColor", "m_131162_":"withUnderlined", "m_131142_":"withClickEvent",
    "f_131099_":"EMPTY", "m_5661_":"displayClientMessage", "m_237113_":"literal",
    "m_6270_":"setStyle",
}


def official(text):
    for a, b in NAMES.items():
        text = text.replace(a, b)
    return text


def build(path, kind):
    neo = kind == "neoforge-1.21.1"
    jars = sorted(str(p) for p in path.glob("*.jar"))
    if not jars:
        raise ValueError("Provide local build dependencies")
    meta = json.loads((HERE / "pack.mcmeta").read_text(encoding="utf-8"))
    metadata = dict()
    if neo:
        names = ["NeoInvite"]
        metadata["META-INF/neoforge.mods.toml"] = (HERE / "neoforge.mods.toml").read_bytes()
        metadata["META-INF/MANIFEST.MF"] = b"Manifest-Version: 1.0\r\nFMLModType: MOD\r\n\r\n"
        meta["pack"]["pack_format"] = 34
        stubs = {name: official(source) for name, source in SIGNATURES.items()}
    else:
        names = ["FabricInvite", "ChatTick", "ChatClick"]
        for filename in ["fabric.mod.json", "blockharbor_invite.mixins.json"]:
            metadata[filename] = (HERE / filename).read_bytes()
        meta["pack"]["supported_formats"] = [13, 46]
        stubs = {"net.minecraft."+name: source for name, source in FABRIC.items()}
    metadata["pack.mcmeta"] = json.dumps(meta).encode()
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp)
        files = [HERE / (name+".java") for name in names]
        for name, sig in stubs.items():
            package, cls = name.rsplit(".", 1)
            f = dest / (cls+".java")
            f.write_text(f"package {package}; public {sig}", encoding="utf-8")
            files.append(f)
        subprocess.run(["javac", "--release", "21" if neo else "17", "-g:none", "-proc:none",
                        "-encoding", "UTF-8", "-classpath", os.pathsep.join(jars), "-d", dest, *files],
                       check=True)
        classes = sorted((dest / "org/blockharbor/chat").rglob("*.class"))
        assert sorted(p.stem for p in classes) == sorted(names)
        with zipfile.ZipFile(HERE / (kind+".zip"), "w") as out:
            for name, raw in metadata.items():
                out.writestr(zipfile.ZipInfo(name), raw)
            for p in classes:
                out.writestr(zipfile.ZipInfo(p.relative_to(dest).as_posix()), p.read_bytes())


if __name__ == "__main__":
    for kind in ("fabric", "neoforge-1.21.1"):
        build(Path(sys.argv[1]), kind)
