"""Run all 1.8 legacy chat adapters against local Java fixtures, without Steam.

JDK 17+ is sufficient. The synthetic client models the pre-Executor scheduler,
integrated server marker, local HUD and button list. No game JAR is needed.
"""
import os
from pathlib import Path
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ROWS = [line.split() for line in (HERE / "legacy.tsv").read_text("ascii").splitlines()]


def exercise(row):
    version, game, getter, host, screen, chat, button, component, text = row
    entry = "net.minecraft.client.main.Main"
    sources = {
        "Main": """package net.minecraft.client.main;
            public class Main {
                public static void main(String[] args) throws Exception {
                    Class.forName("Exercise").getMethod("run").invoke(null);
                }
            }""",
        button: f"""public class {button} {{
            final int x, y, width, height;
            public {button}(int id, int x, int y, int w, int h, String title) {{
                assert title.equals("Пригласить друга");
                assert y==4 && w==112 && h==20;
                this.x=x;this.y=y;width=w;height=h;
            }}
            public boolean c({game} game, int xx, int yy) {{
                return xx>=x && yy>=y && xx<x+width && yy<y+height;
            }}
            public void press() {{assert c({game}.{getter}(), x+3, y+4);}}
        }}""",
        screen: f"""public class {screen} {{
            public int l=480;
            protected java.util.List<{button}> n=new java.util.ArrayList<>();
        }}""",
        chat: f"public class {chat} extends {screen} {{}}",
        game: f"""public class {game} {{
            private static final {game} instance=new {game}();
            public static {game} {getter}() {{return instance;}}
            public {screen} m;
            public final Hud q=new Hud();
            Object integrated;
            public Object {host}() {{return integrated;}}
            final java.util.concurrent.BlockingQueue<Runnable> queue =
                new java.util.concurrent.LinkedBlockingQueue<>();
            public Object a(Runnable task) {{queue.add(task);return null;}}
            void tick() throws Exception {{
                Runnable r=queue.poll(3, java.util.concurrent.TimeUnit.SECONDS);
                if (r==null) throw new AssertionError("No game task");
                r.run();
            }}
        }}""",
        "Hud": f"""public class Hud {{
            int printed=0;
            public Hud d() {{return this;}}
            public void a({component} message) {{
                assert Thread.currentThread().getName().equals("main");
                assert (({text}) message).value.contains("Пригласить друга");
                printed++;
            }}
        }}""",
        component: f"public interface {component} {{}}",
        text: f"""public class {text} implements {component} {{
            public final String value;
            public {text}(String value) {{this.value=value;}}
        }}""",
        "Exercise": f"""import java.nio.file.*;
        public class Exercise {{
            public static void run() throws Exception {{
                Path ipc=Paths.get(System.getProperty("blockharbor.steam.chat"));
                Path ready=ipc.resolve("ready");
                Path old=ipc.resolve("invite.41");
                Path newer=ipc.resolve("invite.145527239090120901");
                {game} client={game}.{getter}();
                {chat} page=new {chat}();
                client.m=page;
                Files.writeString(ready, "41");
                client.tick();
                assert page.n.isEmpty() && client.q.printed==0;
                client.integrated=new Object();
                client.tick();client.tick();
                assert client.q.printed==1 && page.n.size()==1;
                {button} original=page.n.get(0);
                assert original.x==364 && !original.c(client, 1, 1) && !Files.exists(old);
                original.press();original.press();
                assert Files.deleteIfExists(old);
                client.m=new {screen}();
                original.press();client.tick();
                assert !Files.exists(old) && page.n.isEmpty();
                page.l=320;
                client.m=page;client.tick();
                assert page.n.get(0).x==204 && client.q.printed==1;
                {button} first=page.n.get(0);
                Files.writeString(ready, "145527239090120901");
                first.press();
                assert !Files.exists(old) && !Files.exists(newer);
                client.tick();client.tick();
                assert client.q.printed==2 && page.n.size()==1;
                page.n.get(0).press();
                assert Files.deleteIfExists(newer);
                client.integrated=null;
                page.n.get(0).press();client.tick();
                assert !Files.exists(newer) && page.n.isEmpty();
                Files.delete(ready);
            }}
        }}""",
    }
    if version == "1.8.9":
        sources["azh"] = """public class azh extends axu {
            public static class Row {
                final String name, address;
                Row(String n, String a) {name=n;address=a;}
                public String a() {return name;}
                public String b() {return address;}
            }
            public static class Rows {
                java.util.List<Row> rows=new java.util.ArrayList<>();
                public java.util.List<Row> c() {return java.util.Collections.unmodifiableList(rows);}
                public void a(String advert, java.net.InetAddress local) {
                    assert local.getHostAddress().equals("127.0.0.1");
                    assert advert.startsWith("[MOTD]BlockHarbor · Steam[/MOTD][AD]");
                    String port=advert.substring(advert.indexOf("[AD]")+4, advert.indexOf("[/AD]"));
                    rows.add(new Row("BlockHarbor · Steam","127.0.0.1:"+port));
                }
            }
            public static class Selector {
                private java.util.List<azj> w=new java.util.ArrayList<>();
                int selected=-1, updates;
                public int e() {return selected;}
                public azj b(int index) {return w.get(index);}
                public void a(java.util.List<Row> rows) {
                    assert Thread.currentThread().getName().equals("main");
                    updates++;w.clear();
                    for(Row r:rows) w.add(new azj(r));
                }
                int size() {return w.size();}
            }
            final Rows A=new Rows();
            final Selector h=new Selector();
            public void b(int index) {h.selected=index;}
        }"""
        sources["azj"] = """public class azj {
            final azh.Row row;
            azj(azh.Row row) {this.row=row;}
            public azh.Row a() {return row;}
        }"""
        guest = """Files.delete(ready);
            Path lan=ipc.resolve("lan");
            azh screen=new azh();
            azh.Rows nativeList=screen.A;
            azh.Selector selector=screen.h;
            client.m=screen;
            String title="BlockHarbor · Steam";
            nativeList.rows.add(new azh.Row("Private server","127.0.0.1:41256"));
            nativeList.rows.add(new azh.Row(title,"127.0.0.1:32123"));
            nativeList.rows.add(new azh.Row(title,"192.168.1.2:41256"));
            selector.a(nativeList.rows);
            Files.writeString(lan,"41256");
            client.tick();client.tick();
            assert selector.size()==4 && selector.b(3).a().address.equals("127.0.0.1:41256");
            int drawn=selector.updates;
            client.tick();client.tick();
            assert selector.updates==drawn;
            nativeList.rows.add(new azh.Row(title,"127.0.0.1:41256"));
            selector.a(nativeList.rows);
            client.tick();
            assert selector.size()==4;
            assert selector.b(3).a()==nativeList.rows.get(3);
            for (String encoding:new String[]{"windows-1251","windows-1252"}) {
                String localName=new String(title.getBytes("UTF-8"), encoding);
                assert !localName.equals(title);
                nativeList.rows.set(3,new azh.Row(localName,"127.0.0.1:41256"));
                selector.a(nativeList.rows);
                selector.selected=3;
                client.tick();
                assert selector.size()==4 && selector.b(3).a().name.equals(title);
                assert selector.selected==3;
            }
            selector.selected=3;
            Files.writeString(lan,"39871");
            client.tick();client.tick();
            assert selector.size()==4 && selector.b(3).a().address.equals("127.0.0.1:39871");
            assert selector.selected==-1;
            nativeList.rows.add(new azh.Row(title,"127.0.0.1:39871"));
            selector.a(nativeList.rows);
            client.tick();
            assert selector.size()==4 && nativeList.rows.size()==5;
            selector.selected=1;
            Files.delete(lan);
            client.tick();client.tick();
            assert selector.size()==3 && selector.selected==1;
            selector.a(nativeList.rows);
            client.tick();
            assert selector.size()==3 && selector.selected==1;
            for(String invalid:new String[]{"80","65536","-1","127.0.0.1:1234","45678\\n"}) {
                Files.writeString(lan,invalid);client.tick();
                assert selector.size()==3;
            }
            Files.writeString(lan,"39871");
            client.tick();client.tick();
            assert selector.size()==4;
            client.m=new axu();client.tick();
            assert selector.size()==3;
            Files.delete(lan);"""
        sources["Exercise"] = sources["Exercise"].replace("Files.delete(ready);", guest)
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        for name, source in sources.items():
            (base / f"{name}.java").write_text(source, encoding="utf-8")
        subprocess.run(["javac", "-proc:none", "-encoding", "UTF-8", "-d", base,
                        *sorted(base.glob("*.java"))], check=True)
        cp = os.pathsep.join((str(HERE / "chat-button.zip"), tmp))
        subprocess.run(["java", "-ea", "-cp", cp, "-Dblockharbor.steam.chat=" + tmp,
                        "org.blockharbor.widget.ChatButton", entry, version], check=True, timeout=20)
    print("PASS", version, "host, HUD, native click, resize, stale and guest checks", flush=True)
    if version == "1.8.9":
        print("PASS LAN + launcher deduplication in UTF-8, Windows-1251 and Windows-1252", flush=True)


if __name__ == "__main__":
    assert [line[0] for line in ROWS] == ["1.8", *(f"1.8.{i}" for i in range(1, 10))]
    for layout in ROWS:
        exercise(layout)
