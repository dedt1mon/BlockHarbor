"""Exercise the shipped Vanilla 1.12.2 menu bridge with an offline Java fixture.

Run with Python 3 and a JDK 17+ after widget.py. The fixture contains only
the public API shapes used by the bridge and a deterministic client queue.
No Minecraft, Steam, native libraries, accounts or network are required.
"""

import os
from pathlib import Path
import subprocess
import tempfile


HERE = Path(__file__).resolve().parent

# Signatures checked against the 1.12.2 client with SHA-1
# 0f275bc1547d01fa5f56ba34bdc87d981ee12daf. The connector below records
# attempts in memory. It never opens a socket.
SOURCES = {
    "Main": """package net.minecraft.client.main;
        public class Main {
            public static void main(String[] args) throws Exception {
                Class.forName("bib").getMethod("exercise").invoke(null);
            }
        }""",
    "ListenableFuture": """package com.google.common.util.concurrent;
        public interface ListenableFuture<T> {}""",
    "blk": "public class blk {}",
    "blr": "public class blr extends blk {}",
    "bnf": "public class bnf extends blk { public bnf(blk parent) {} }",
    "hh": "public interface hh {}",
    "bky": "public class bky extends blk { public bky(blk page, String description, hh reason) {} }",
    "bsb": "public class bsb {}",
    "bse": """public class bse {
            final String address;
            public bse(String label, String address, boolean lan) {
                assert label.equals("BlockHarbor · Steam");
                assert lan;
                this.address = address;
            }
        }""",
    "bkr": """public class bkr extends blk {
            public bkr(blk parent, bib client, bse server) {
                assert Thread.currentThread() == client.owner;
                assert client.f == null && parent == client.m;
                client.attempts.add(server.address);
            }
        }""",
    "bib": """import java.nio.charset.StandardCharsets;
        import java.nio.file.*;
        import java.nio.file.attribute.FileTime;
        import java.util.*;
        import java.util.concurrent.*;
        import com.google.common.util.concurrent.ListenableFuture;

        public class bib {
            private static final bib INSTANCE = new bib();
            public static bib z() { return INSTANCE; }
            public static void exercise() throws Exception { INSTANCE.run(); }
            public bsb f;
            public blk m;
            final Thread owner = Thread.currentThread();
            final List<String> attempts = new ArrayList<>();
            private final BlockingQueue<Runnable> queue = new LinkedBlockingQueue<>();
            public ListenableFuture<Object> a(Runnable task) {
                queue.add(task);
                return null;
            }
            public void a(blk page) {
                assert Thread.currentThread() == owner;
                assert page instanceof bkr;
                m = page;
            }

            private final Path root = Paths.get(System.getProperty("blockharbor.steam.chat"));
            private final Path ready = root.resolve("join-ready");
            private final Path request = root.resolve("join");

            private Runnable next() throws Exception {
                Runnable item = queue.poll(5, TimeUnit.SECONDS);
                if (item == null) throw new AssertionError("Missing 1.12.2 client task");
                return item;
            }
            private void tick() throws Exception { next().run(); }
            private void offer(int id, int port) throws Exception {
                String line = String.format(Locale.ROOT, "%032x:%d", id, port);
                Files.write(request, line.getBytes(StandardCharsets.US_ASCII));
            }
            private void expire() throws Exception {
                Files.setLastModifiedTime(request, FileTime.fromMillis(System.currentTimeMillis() - 60000L));
            }
            private void expected(int count) {
                assert attempts.size() == count : attempts;
                for (String target : attempts) assert target.equals("127.0.0.1:45825");
            }

            private void run() throws Exception {
                m = new blk();
                tick();
                assert !Files.exists(ready);
                m = new blr();
                tick();
                assert Files.size(ready) == 0;

                // The request may have expired before or after dispatch.
                offer(1, 4567); expire(); tick();
                offer(2, 4567);
                Runnable stale = next();
                expire(); stale.run();
                offer(3, 4567);
                Runnable withdrawn = next();
                Files.delete(request); withdrawn.run();
                expected(0);
                assert Files.exists(ready);

                offer(4, 45825); tick();
                expected(1);
                assert m instanceof bkr && !Files.exists(ready);
                tick();
                m = new bky(new blr(), "disconnected", null);
                tick(); tick();
                assert Files.exists(ready);
                // A previously dispatched ticket cannot connect a second time.
                offer(4, 4567); tick(); expected(1);

                // An active world takes priority even if the task was queued
                // at the title screen. It must not run after leaving the world.
                offer(5, 4567);
                Runnable interrupted = next();
                f = new bsb();
                interrupted.run(); tick();
                expected(1);
                assert !Files.exists(ready);
                f = null;
                m = new bnf(new blr());
                tick(); tick();
                expected(1);
                assert Files.exists(ready);

                // A new acceptance on the same local endpoint must work.
                offer(6, 45825); tick();
                expected(2);
                assert m instanceof bkr && !Files.exists(ready);
            }
        }""",
}


def run():
    with tempfile.TemporaryDirectory(prefix="BlockHarbor 1.12.2 ") as directory:
        root = Path(directory)
        files = []
        for name, source in SOURCES.items():
            path = root / (name + ".java")
            path.write_text(source, encoding="utf-8")
            files.append(path)
        subprocess.run(
            ["javac", "--release", "8", "-Xlint:-options", "-encoding", "UTF-8", "-proc:none",
             "-classpath", directory, "-d", root, *files],
            check=True, timeout=30,
        )
        classpath = os.pathsep.join((str(HERE / "chat-button.zip"), directory))
        subprocess.run(
            ["java", "-ea", "-Dblockharbor.steam.chat=" + directory,
             "-cp", classpath, "org.blockharbor.widget.ChatButton",
             "net.minecraft.client.main.Main", "1.12.2"],
            check=True, timeout=30,
        )
    print("PASS Vanilla 1.12.2 LAN, rejoin, active world, expired, withdrawn and replayed invite")


if __name__ == "__main__":
    run()
