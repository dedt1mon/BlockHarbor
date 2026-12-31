"""Standalone Java integration test of the accepted-invitation menu bridge.

No game assets, network access, Steam or credentials are needed. Run after
widget.py with the same JDK (17+). The fixture models the named client API,
including a real render queue with pauses between dispatch and execution.
"""
import os
from pathlib import Path
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
MC = "net.minecraft.client."
GUI = MC + "gui.screens."
NET = MC + "multiplayer."
SOURCES = {
    MC + "main.Main": """{public static void main(String[] args) throws Exception {
        Minecraft.getInstance().run();
    }}""",
    GUI + "Screen": "{}",
    GUI + "TitleScreen": "extends Screen {}",
    GUI + "JoinIgnored": "extends TitleScreen {}",
    GUI + "DisconnectedScreen": "extends Screen {}",
    GUI + "multiplayer.JoinMultiplayerScreen": "extends Screen {}",
    NET + "ServerData": """{
        public enum Type { OTHER, LAN, REALM }
        public final String address;
        public ServerData(String label, String address, Type type) {
            assert type == Type.LAN && label.equals("BlockHarbor · Steam");
            this.address = address;
        }
    }""",
    NET + "Address": """{
        public final int port;
        public Address(String host, int port) {
            assert host.equals("127.0.0.1");
            this.port = port;
        }
    }""",
    GUI + "ConnectScreen": """extends Screen {
        public static void startConnecting(Screen parent, Minecraft client, Address addr,
                                           ServerData row, boolean quickPlay, Object transfer) {
            assert Thread.currentThread() == client.owner;
            assert client.level == null && parent == client.screen;
            assert row.address.equals("127.0.0.1:" + addr.port);
            assert !quickPlay && transfer == null;
            client.ports.add(addr.port);
            client.screen = new ConnectScreen();
        }
    }""",
    MC + "Minecraft": """implements java.util.concurrent.Executor {
        private static final Minecraft client = new Minecraft();
        public static Minecraft getInstance() {return client;}
        private final BlockingQueue<Runnable> tasks = new LinkedBlockingQueue<>();
        public final Thread owner = Thread.currentThread();
        public final java.util.List<Integer> ports = new java.util.ArrayList<>();
        public Object level, overlay = new Object();
        public Object getOverlay() {return overlay;}
        public boolean loaded;
        public boolean isGameLoadFinished() {return loaded;}
        public Screen screen;
        private final Path root = Paths.get(System.getProperty("blockharbor.steam.chat"));
        private final Path ready = root.resolve("join-ready");
        private final Path join = root.resolve("join");
        private static final String A = "0123456789abcdef0123456789abcdef";
        private static final String B = "11111111111111111111111111111111";
        private static final String C = "22222222222222222222222222222222";
        public void execute(Runnable action) {tasks.add(action);}
        private Runnable next() throws Exception {
            Runnable work = tasks.poll(4, TimeUnit.SECONDS);
            if (work == null) throw new AssertionError("Missing render tick");
            return work;
        }
        private void tick() throws Exception {next().run();}
        public void run() throws Exception {
            screen = new JoinIgnored(); tick();
            assert !Files.exists(ready);
            screen = new TitleScreen(); tick();
            assert !Files.exists(ready);
            loaded = true; tick();
            assert !Files.exists(ready);
            loaded = false; overlay = null; tick();
            assert !Files.exists(ready);
            loaded = true; tick();
            assert Files.size(ready) == 0;
            for (String invalid : new String[]{A + ":1023", A + ":65536", A + ":01234",
                A + ":1234 ", A + ":5555/host", "127.0.0.1:45678", A + ":1".repeat(1024),
                A.toUpperCase() + ":5555", A + ":9a99"}) {
                Files.writeString(join, invalid); tick();
                assert ports.isEmpty() && Files.exists(ready);
            }
            Files.writeString(join, A + ":5555");
            Files.setLastModifiedTime(join, java.nio.file.attribute.FileTime.fromMillis(
                    System.currentTimeMillis() - 60000));
            tick();
            assert ports.isEmpty();
            Files.writeString(join, B + ":4567");
            Runnable canceled = next();
            Files.delete(join);
            canceled.run();
            assert ports.isEmpty();
            Files.writeString(join, C + ":4646");
            Runnable superseded = next();
            Files.writeString(join, A + ":1024");
            superseded.run();
            assert ports.isEmpty();
            tick();
            assert ports.equals(java.util.List.of(1024)) && !Files.exists(ready);
            tick();
            screen = new DisconnectedScreen();
            Runnable dropped = next(); // clearLevel discarded this task.
            tick(); // Watcher re-queues a fresh tick without restarting Java.
            assert ports.size() == 1 && Files.exists(ready);
            dropped.run(); // A late delivery must have no effect.
            tick();
            Files.writeString(join, A + ":6789"); tick();
            assert ports.size() == 1;
            Files.writeString(join, "44444444444444444444444444444444:65535"); tick();
            assert ports.equals(java.util.List.of(1024, 65535));
            screen = new net.minecraft.client.gui.screens.multiplayer.JoinMultiplayerScreen();
            tick();
            Files.writeString(join, A + ":1024"); tick();
            assert ports.size() == 2;
            Files.writeString(join, "33333333333333333333333333333333:1234");
            Runnable interrupted = next();
            level = new Object(); interrupted.run();
            assert !Files.exists(ready) && ports.size() == 2;
            level = null; tick(); tick();
            assert Files.exists(ready) && ports.size() == 2;
            Files.writeString(join, "55555555555555555555555555555555:40000"); tick();
            assert ports.equals(java.util.List.of(1024, 65535, 40000));
        }
    }""",
}


def run():
    with tempfile.TemporaryDirectory(prefix="LAN тест ") as d:
        root = Path(d)
        files = []
        for name, body in SOURCES.items():
            package, _, cls = name.rpartition(".")
            path = root / (cls + ".java")
            path.write_text(f"""package {package};
                import java.nio.file.*;
                import java.util.concurrent.*;
                import net.minecraft.client.*;
                import net.minecraft.client.gui.screens.*;
                import net.minecraft.client.multiplayer.*;
                public class {cls} {body}""", encoding="utf-8")
            files.append(path)
        subprocess.run(["javac", "-encoding", "UTF-8", "-proc:none", "-d", root, *files], check=True)
        cp = os.pathsep.join((str(HERE/"chat-button.zip"), d))
        subprocess.run(["java", "-ea", "-Dblockharbor.steam.chat="+d, "-cp", cp,
                        "org.blockharbor.widget.ChatButton", MC+"main.Main", "named"],
                       check=True, timeout=35)
    print("PASS startup, LAN dispatch, rejoin, canceled, replaced, stale, malformed, replay, active world")


if __name__ == "__main__":
    run()
