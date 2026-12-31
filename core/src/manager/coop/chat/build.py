"""Rebuild the client-only Forge 47.3.0 invite artifact using JDK 17+.

Usage: python build.py directory-of-local-Forge-dependencies
Supply forge-1.20.1-47.3.0-universal.jar, javafmllanguage, fmlcore,
fmlloader, eventbus 6.0.5, mergetool 1.1.5-api and Brigadier 1.1.8.
Uses the local classpath only. The synthetic signatures are for compilation,
derived from the public 1.20.1 SRG descriptors. Only our own class ships.
"""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent
CHAT = "net.minecraft.network.chat."
PLAYER = "net.minecraft.client.player."
SIGNATURES = {
    "net.minecraft.commands.CommandSourceStack": "class CommandSourceStack {}",
    "net.minecraft.commands.CommandBuildContext": "interface CommandBuildContext {}",
    "net.minecraft.client.gui.screens.Screen": "class Screen {}",
    "net.minecraft.client.gui.screens.ChatScreen": "class ChatScreen extends Screen {}",
    "net.minecraft.client.gui.Gui": """class Gui {
      public native net.minecraft.client.gui.components.ChatComponent m_93076_();
    }""",
    "net.minecraft.client.gui.components.ChatComponent": """class ChatComponent {
      public native net.minecraft.network.chat.Style m_93800_(double x,double y);
    }""",
    "net.minecraft.client.Minecraft": """class Minecraft {
      public static native Minecraft m_91087_();
      public native boolean m_91090_();
      public net.minecraft.client.player.LocalPlayer f_91074_;
      public net.minecraft.client.gui.Gui f_91065_;
    }""",
    PLAYER+"LocalPlayer": """class LocalPlayer {
      public native void m_5661_(net.minecraft.network.chat.Component text,boolean bar);
    }""",
    CHAT+"Component": """interface Component {
      static MutableComponent m_237113_(String s){ throw new UnsupportedOperationException(); }
    }""",
    CHAT+"MutableComponent": """class MutableComponent implements Component {
      public native MutableComponent m_6270_(Style s);
    }""",
    CHAT+"ClickEvent": """class ClickEvent {
      public enum Action { SUGGEST_COMMAND }
      public ClickEvent(Action action,String value){}
    }""",
    CHAT+"Style": """class Style {
      public static Style f_131099_;
      public native ClickEvent m_131182_();
      public native Style m_178520_(int color);
      public native Style m_131162_(Boolean underline);
      public native Style m_131142_(ClickEvent click);
    }""",
}


def build(path):
    jars = sorted(str(p) for p in path.glob("*.jar"))
    if not jars:
        raise ValueError("Provide a local Forge classpath")
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp)
        files = [HERE / "HarborInvite.java"]
        for name, sig in SIGNATURES.items():
            package, cls = name.rsplit(".", 1)
            f = dest / (cls+".java")
            f.write_text(f"package {package}; public {sig}", encoding="utf-8")
            files.append(f)
        subprocess.run(["javac", "--release", "17", "-g:none", "-proc:none", "-encoding", "UTF-8",
                        "-classpath", os.pathsep.join(jars), "-d", dest, *files], check=True)
        cls = "org/blockharbor/chat/HarborInvite.class"
        with zipfile.ZipFile(HERE / "forge-1.20.1.zip", "w") as out:
            for name, raw in [
                    ("META-INF/MANIFEST.MF", b"Manifest-Version: 1.0\r\nFMLModType: MOD\r\n\r\n"),
                    ("META-INF/mods.toml", (HERE / "mods.toml").read_bytes()),
                    ("pack.mcmeta", (HERE / "pack.mcmeta").read_bytes()),
                    (cls, (dest / cls).read_bytes())]:
                out.writestr(zipfile.ZipInfo(name), raw)


if __name__ == "__main__":
    build(Path(sys.argv[1]))
