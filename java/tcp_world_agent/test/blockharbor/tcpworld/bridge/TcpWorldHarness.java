package blockharbor.tcpworld.bridge;

import java.lang.reflect.InvocationTargetException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Arrays;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import java.util.jar.JarFile;

public final class TcpWorldHarness {
    private static int checks;
    private TcpWorldHarness() { }
    private static void check(boolean condition) { if (!condition) throw new AssertionError("Contract " + checks); checks++; }
    @FunctionalInterface private interface Action { void run() throws Exception; }
    private static void refuses(Action action) throws Exception {
        try { action.run(); } catch (Exception expected) { checks++; return; }
        throw new AssertionError("Expected refusal " + checks);
    }

    public static void main(String[] args) throws Exception {
        if (args.length == 3 && args[0].equals("patch")) {
            try (JarFile source = new JarFile(args[1])) {
                byte[] original = source.getInputStream(source.getJarEntry("fgo.class")).readAllBytes();
                Files.write(Path.of(args[2]), ClientPatcher.rewrite(original));
            }
            System.out.println("PASS: exact genuine Vanilla client patched");
            return;
        }
        if (args.length != 1) throw new IllegalArgumentException();
        Path work = Path.of(args[0]).toAbsolutePath(); Files.createDirectories(work);
        state(); publication(); patch(); files(work);
        System.out.println("PASS: " + checks + " Vanilla observer contracts; nativeWindowsIo="
                + (ObserverFiles.windows() ? "passed" : "not-applicable") + "; minecraft=NOT_RUN; steam=NOT_RUN");
    }

    private static void state() {
        WorldState state = new WorldState(); Object a = new Object(), b = new Object(); long now = System.nanoTime();
        state.observe(null, false, false, 0, now);
        check(state.snapshot(now).state().equals("waiting-game"));
        state.observe(a, true, false, -1, ++now);
        check(state.snapshot(now).world() == null && state.snapshot(now).state().equals("open-lan-required"));
        state.observe(a, true, true, 25565, ++now);
        String first = state.snapshot(now).world();
        check(first != null && first.matches("[a-f0-9]{32}"));
        check(state.snapshot(now).port() == 25565 && state.snapshot(now).state().equals("ready"));
        state.observe(a, true, true, 25565, ++now); check(first.equals(state.snapshot(now).world()));
        state.observe(b, true, true, 25565, ++now); String second = state.snapshot(now).world(); check(!first.equals(second));
        state.depart(++now); check(state.snapshot(now).world() == null && state.snapshot(now).port() == null);
        state.observe(b, true, true, 25565, ++now); check(state.snapshot(now).state().equals("closed"));
        state.observe(null, false, false, 0, ++now);
        state.observe(b, true, true, 25565, ++now); check(!second.equals(state.snapshot(now).world()));
        String third = state.snapshot(now).world();
        state.observe(b, true, true, 25566, ++now); check(!third.equals(state.snapshot(now).world()));
        String fourth = state.snapshot(now).world();
        now += 5_000_000_000L; check(state.snapshot(now).world() == null);
        state.observe(b, true, true, 25566, ++now); check(!fourth.equals(state.snapshot(now).world()));
        state.observe(b, false, true, 25566, ++now); check(state.snapshot(now).world() == null);
        state.observe(b, true, true, 65536, ++now); check(state.snapshot(now).port() == null);
        state.observe(b, true, true, 0, ++now); check(state.snapshot(now).port() == null);
        state.unavailable(++now); check(state.snapshot(now).state().equals("adapter-unavailable"));
        state.nonlocal("menu", ++now); check(state.snapshot(now).state().equals("menu") && state.snapshot(now).port() == null);
        state.nonlocal("remote", ++now); check(state.snapshot(now).state().equals("remote") && state.snapshot(now).world() == null);
    }

    private static void patch() throws Exception {
        String name = "blockharbor/tcpworld/bridge/FixtureClient";
        byte[] original, screen;
        try (var input = TcpWorldHarness.class.getResourceAsStream("/" + name + ".class")) { original = input.readAllBytes(); }
        try (var input = TcpWorldHarness.class.getResourceAsStream("/" + name + "$Screen.class")) { screen = input.readAllBytes(); }
        byte[] changed = ClientPatcher.rewriteShape(original, name, name + "$Screen");
        check(!Arrays.equals(original, changed));
        refuses(() -> ClientPatcher.rewrite(original));
        refuses(() -> ClientPatcher.rewriteShape(changed, name, name + "$Screen"));
        ClassLoader loader = new ClassLoader(TcpWorldHarness.class.getClassLoader()) {
            @Override protected Class<?> loadClass(String target, boolean resolve) throws ClassNotFoundException {
                if (!target.equals(name.replace('/', '.')) && !target.equals((name + "$Screen").replace('/', '.'))) return super.loadClass(target, resolve);
                synchronized (getClassLoadingLock(target)) {
                    Class<?> type = findLoadedClass(target);
                    if (type == null) { byte[] raw = target.endsWith("$Screen") ? screen : changed; type = defineClass(target, raw, 0, raw.length); }
                    if (resolve) resolveClass(type); return type;
                }
            }
        };
        Class<?> type = Class.forName(name.replace('/', '.'), true, loader);
        Class<?> screenType = Class.forName((name + "$Screen").replace('/', '.'), true, loader);
        Object client = type.getConstructor().newInstance(), display = screenType.getConstructor().newInstance();
        type.getMethod("run", boolean.class).invoke(client, true); check(type.getField("calls").getInt(client) == 1);
        try { type.getMethod("run", boolean.class).invoke(client, false); throw new AssertionError(); }
        catch (InvocationTargetException wrapped) { check(wrapped.getCause() instanceof IllegalArgumentException && "fixture".equals(wrapped.getCause().getMessage())); }
        type.getMethod("a", screenType, boolean.class).invoke(client, display, true);
        type.getMethod("c", screenType).invoke(client, display); type.getMethod("n").invoke(client); type.getMethod("close").invoke(client);
        check(type.getField("calls").getInt(client) == 11112);
    }

    private static void publication() throws Exception {
        WorldState state = new WorldState(); Object server = new Object();
        state.observe(server, true, true, 25565, System.nanoTime());
        CountDownLatch writingReady = new CountDownLatch(1), releaseReady = new CountDownLatch(1), departing = new CountDownLatch(1);
        List<String> events = new ArrayList<>(); AtomicReference<Throwable> failure = new AtomicReference<>();
        WorldPublisher publisher = new WorldPublisher(state, new WorldPublisher.Sink() {
            @Override public void publish(WorldState.View view, long sequence) throws Exception {
                if (view.state().equals("ready")) {
                    writingReady.countDown();
                    if (!releaseReady.await(5, TimeUnit.SECONDS)) throw new AssertionError("Blocked ready writer");
                }
                events.add(view.state() + ":" + sequence);
            }
            @Override public void invalidate() { events.add("invalidated"); }
        });
        Thread heartbeat = new Thread(() -> { try { publisher.publish(); } catch (Throwable error) { failure.set(error); } });
        heartbeat.start(); check(writingReady.await(5, TimeUnit.SECONDS));
        Thread departure = new Thread(() -> {
            try {
                departing.countDown(); publisher.depart();
                // This is where the exact wrapper invokes the original game
                // departure. CLOSED must already be the final publication.
                if (!events.get(events.size() - 1).equals("closed:2")) throw new AssertionError("Original departure preceded CLOSED");
            } catch (Throwable error) { failure.set(error); }
        });
        departure.start(); check(departing.await(5, TimeUnit.SECONDS));
        releaseReady.countDown(); heartbeat.join(5000); departure.join(5000);
        check(!heartbeat.isAlive() && !departure.isAlive() && failure.get() == null);
        publisher.publish();
        check(events.equals(List.of("ready:1", "closed:2")));
        state.observe(server, true, true, 25565, System.nanoTime()); publisher.publish();
        check(events.get(events.size() - 1).startsWith("closed:"));

        List<String> failed = new ArrayList<>(); WorldState second = new WorldState();
        second.observe(new Object(), true, true, 25565, System.nanoTime());
        WorldPublisher breaking = new WorldPublisher(second, new WorldPublisher.Sink() {
            @Override public void publish(WorldState.View view, long sequence) throws Exception {
                if (view.state().equals("closed")) throw new java.io.IOException("controlled publication failure");
                failed.add(view.state() + ":" + sequence);
            }
            @Override public void invalidate() { failed.clear(); failed.add("revoked"); }
        });
        breaking.publish(); refuses(breaking::depart);
        check(failed.equals(List.of("revoked")));
        second.observe(new Object(), true, true, 25565, System.nanoTime()); breaking.publish();
        check(failed.equals(List.of("revoked")));
    }

    private static void files(Path root) throws Exception {
        Path input = root.resolve("input.bin"); byte[] raw = {1, 2, 3, 4}; Files.write(input, raw);
        check(Arrays.equals(raw, ObserverFiles.read(input, 4)));
        refuses(() -> ObserverFiles.read(input, 3));
        refuses(() -> ObserverFiles.Guard.verified(input, 4, "0".repeat(64)));
        ObserverFiles.Guard guard = ObserverFiles.Guard.verified(input, 4, ObserverFiles.hash(raw));
        try {
            guard.check(); check(true);
            if (ObserverFiles.windows()) {
                boolean writeDenied = false, deleteDenied = false;
                try { Files.write(input, new byte[]{5, 6, 7, 8}); } catch (java.io.IOException denied) { writeDenied = true; }
                try { Files.delete(input); } catch (java.io.IOException denied) { deleteDenied = true; }
                // One native immutability contract exercises both operations.
                // Keep the same complete contract count on validation Linux.
                check(writeDenied && deleteDenied);
            } else {
                Files.write(input, new byte[]{5, 6, 7, 8}); refuses(guard::check);
            }
        } finally { guard.close(); }
        refuses(guard::check);
        check(Descriptor.hex("a".repeat(32), 32)); check(!Descriptor.hex("A".repeat(32), 32));
        refuses(() -> Descriptor.decode("Li4vcmVsYXRpdmU"));
        refuses(() -> Descriptor.decode("L3RtcC8uLi9ldGM"));

        Path directory = root.resolve("owned-observer");
        Path description = directory.resolve("inputs/a/tcp-world.txt"), report = directory.resolve("tcp-world/status.json");
        Files.createDirectories(description.getParent()); Files.createDirectories(report.getParent());
        byte[] controlled = {4, 3, 2, 1}; Files.write(description, controlled);
        // The harness owns this descriptor fixture. Production accepts only
        // Descriptor.read's exact published-client inputs, checked separately.
        Descriptor descriptor = new Descriptor(description, controlled, "a".repeat(32), "b".repeat(32), 0,
                "c".repeat(64), "d".repeat(64), input, report, input, List.of());
        ObserverFiles observer = new ObserverFiles(descriptor);
        observer.publish(new byte[]{1, 2, 3}); check(Files.exists(report));
        observer.close(); refuses(() -> observer.publish(new byte[]{4, 5, 6}));
        observer.invalidate();
        check(Files.exists(report.resolveSibling("revoked")));
        check(!Files.exists(report));
    }
}
