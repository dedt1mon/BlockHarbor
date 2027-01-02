"""Launch the real chat widget in isolated JVMs with synthetic game GUI fixtures.

Requires only a JDK 17+. Does not run Minecraft or require a Steam account.
Each mock has the public names of a selected runtime. No game code is embedded.
"""
import os
from pathlib import Path
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
LAYOUTS = {row.split()[0]: row.split() for row in (HERE / "screen.tsv").read_text().splitlines()}
LAYOUTS["named"] = """named net.minecraft.client.Minecraft getInstance hasSingleplayerServer
 screen net.minecraft.client.gui.screens.Screen net.minecraft.client.gui.screens.ChatScreen width
 children addRenderableWidget net.minecraft.client.gui.components.events.GuiEventListener removeWidget
 net.minecraft.client.gui.components.Button net.minecraft.client.gui.components.Button$OnPress
 net.minecraft.network.chat.Component literal - builder bounds build""".split()
LAYOUTS["srg"] = LAYOUTS["named"].copy()
for index, name in zip([2, 3, 4, 7, 8, 9, 11, 15, 17, 18, 19], """
 m_91087_ m_91090_ f_91080_ f_96543_ m_6702_ m_142416_ m_169411_ m_237113_
 m_253074_ m_252987_ m_253136_""".split()):
    LAYOUTS["srg"][index] = name
LAYOUTS["fabric"] = """named net.minecraft.class_310 method_1551 method_1496 field_1755
 net.minecraft.class_437 net.minecraft.class_408 field_22789 method_25396 method_37063 net.minecraft.class_364
 method_37066 net.minecraft.class_4185 net.minecraft.class_4185$class_4241 net.minecraft.class_2561
 method_43470 - method_46430 method_46434 method_46431""".split()


def exercise(layout, entry="net.minecraft.client.main.Main", gui=False):
    (binding, mc, instance, local, screen, base, chat, width, children, add, listener, remove,
     btn, click, component, literal, old_text, builder, bounds, build) = LAYOUTS[layout]
    controls = f"""private final java.util.List<Object> {remove} = new java.util.ArrayList<>();
        public java.util.List<Object> buttons() {{ return {remove}; }}""" if layout.startswith(
        ("1.14", "1.15", "1.16")) else f"""
        protected void {remove}({listener} b) {{ all.remove(b); }}
        public java.util.List<Object> buttons() {{ return all; }}"""
    string = layout.startswith(("1.14", "1.15"))
    field = f"public {base} {screen} = new {base}();"
    if gui:
        field = f"""public final Gui gui = new Gui();
            public static class Gui {{
                public {base} {screen} = new {base}();
                public {base} screen() {{ return {screen}; }}
            }}"""
        screen = "gui." + screen
    label = "String" if string else component
    factory = "" if builder == "-" else f"""
        public static Builder {builder}({component} text,{click} f) {{ return new Builder(text,f); }}
        public static class Builder {{
            {component} text; {click} f; int x,y,w,h;
            Builder({component} t,{click} h) {{text=t;f=h;}}
            public Builder {bounds}(int x,int y,int w,int h) {{this.x=x;this.y=y;this.w=w;this.h=h;return this;}}
            public {btn} {build}() {{return new {btn}(x,y,w,h,text,f);}}
        }}"""
    sources = {
        mc: f"""implements java.util.concurrent.Executor {{
            private static final {mc} singleton = new {mc}();
            public static {mc} {instance}() {{return singleton;}}
            public boolean hosting;
            public boolean {local}() {{return hosting;}}
            {field}
            public final java.util.concurrent.BlockingQueue<Runnable> work = new java.util.concurrent.LinkedBlockingQueue<>();
            public void execute(Runnable r) {{work.add(r);}}
            public void pump() throws Exception {{
                Runnable r = work.poll(3, java.util.concurrent.TimeUnit.SECONDS);
                if (r==null) throw new AssertionError("No GUI update");
                r.run();
            }}
        }}""",
        base: f"""{{
            public int {width}=480;
            private final java.util.List<Object> all = new java.util.ArrayList<>();
            public java.util.List<Object> {children}() {{return all;}}
            {controls}
            protected {listener} {add}({listener} b) {{
                assert Thread.currentThread().getName().equals("main");
                if (buttons()!=all) buttons().add(b);
                all.add(b);return b;
            }}
        }}""",
        chat: f"extends {base} {{}}",
        listener: "{}",
        btn: f"""extends {listener} {{
            public final {click} callback;
            public final int x;
            public {btn.split('.')[-1]}(int x,int y,int w,int h,{label} title,{click} f) {{
                assert "Пригласить друга".equals({ 'title' if string else 'title.label' });
                assert y==4 && w==104 && h==16;
                callback=f;this.x=x;
            }}
            public void press() {{callback.onPress(this);}}
            {factory}
        }}""",
        component: """{ public String label;""" + (
            "" if literal == "-" else f"""
            public static {component} {literal}(String s) {{
                {component} t=new {component}();t.label=s;return t;
            }}""") + "}",
        entry: """{public static void main(String[] args) throws Exception {
            Class.forName("Run").getMethod("test",String[].class).invoke(null,(Object)args);
        }}""",
        "Run": f"""{{public static void test(String[] args) throws Exception {{
            assert java.util.Arrays.equals(args,new String[]{{"--username","Player_1","--gameDir","Мои миры"}});
            java.nio.file.Path folder=java.nio.file.Paths.get(System.getProperty("blockharbor.steam.chat"));
            java.nio.file.Path ready=folder.resolve("ready");
            java.nio.file.Path clicked=folder.resolve("invite.42");
            {mc} client={mc}.{instance}();
            {chat} page=new {chat}();
            client.{screen}=page;
            java.nio.file.Files.writeString(ready,"../bad");
            Thread.sleep(500);
            assert client.work.isEmpty();
            java.nio.file.Files.writeString(ready,"42");
            client.pump();
            assert page.buttons().isEmpty();
            client.hosting=true;
            client.pump();client.pump();
            assert page.buttons().size()==1;
            {btn} first=({btn})page.buttons().get(0);
            assert first.x==372;
            first.press(); first.press();
            assert java.nio.file.Files.deleteIfExists(clicked);
            page.buttons().clear();page.{children}().clear();page.{width}=328;
            client.pump();
            {btn} resized=({btn})page.buttons().get(0);
            assert resized.x==220;
            first.press();
            assert !java.nio.file.Files.exists(clicked);
            client.{screen}=new {base}();
            resized.press();client.pump();
            assert !java.nio.file.Files.exists(clicked) && page.buttons().isEmpty();
            client.{screen}=page;
            client.pump();
            {btn} reopened=({btn})page.buttons().get(0);
            java.nio.file.Files.writeString(ready,"51");
            reopened.press();
            assert !java.nio.file.Files.exists(clicked);
            client.pump();client.pump();
            {btn} last=({btn})page.buttons().get(0);
            last.press();
            assert java.nio.file.Files.deleteIfExists(folder.resolve("invite.51"));
            java.nio.file.Files.delete(ready);
            client.pump();
            if(!page.buttons().isEmpty())client.pump();
            assert page.buttons().isEmpty() && page.{children}().isEmpty();
            java.nio.file.Path guest=folder.resolve("guest-invite");
            client.hosting=false;
            java.nio.file.Files.writeString(guest,"109775245000000011");
            client.pump();if(page.buttons().isEmpty())client.pump();
            assert page.buttons().size()==1;
            {btn} pick=({btn})page.buttons().get(0);
            pick.press();
            java.nio.file.Path targeted=folder.resolve("invite.109775245000000011");
            assert java.nio.file.Files.deleteIfExists(targeted);
            java.nio.file.Files.delete(guest);
            pick.press();
            assert !java.nio.file.Files.exists(targeted);
            client.pump();if(!page.buttons().isEmpty())client.pump();
            assert page.buttons().isEmpty() && page.{children}().isEmpty();
        }}}}"""
    }
    if old_text != "-":
        sources[old_text] = f"extends {component} {{ public {old_text}(String s){{ label=s; }} }}"
    with tempfile.TemporaryDirectory(prefix="Игровая папка ") as tmp:
        root = Path(tmp)
        files = []
        for name, source in sources.items():
            package, _, cls = name.rpartition(".")
            path = root / (cls + ".java")
            path.write_text((f"package {package};" if package else "") +
                            f" public class {cls} {source}", encoding="utf-8")
            files.append(path)
        f = root / (click.split(".")[-1]+".java")
        package = click.rpartition(".")[0]
        f.write_text((f"package {package};" if package else "") +
                     f" public interface {f.stem} {{void onPress({btn} button);}}")
        subprocess.run(["javac", "-encoding", "UTF-8", "-proc:none", "-d", root, *files, f], check=True)
        cp = os.pathsep.join([str(HERE/"chat-button.zip"), str(root)])
        subprocess.run(["java", "-ea", "-Dblockharbor.steam.chat="+tmp, "-cp", cp, "-Dlog=a b",
                        "org.blockharbor.widget.ChatButton", entry, binding,
                        "--username", "Player_1", "--gameDir", "Мои миры"], check=True, timeout=20)
    print("PASS", layout, entry, "Gui.screen()" if gui else "client.screen", flush=True)


if __name__ == "__main__":
    for version in ["1.14.4", "1.16.5", "1.17.1", "1.19.2", "1.20.1", "1.21.11", "named"]:
        exercise(version)
    exercise("named", gui=True)
    exercise("srg", "cpw.mods.bootstraplauncher.BootstrapLauncher")
    exercise("named", "net.neoforged.fml.startup.Client")
    exercise("fabric", "net.fabricmc.loader.impl.launch.knot.KnotClient")
    exercise("fabric", "org.quiltmc.loader.impl.launch.knot.KnotClient")
