package blockharbor.tcpworld.bridge;

import java.lang.instrument.ClassFileTransformer;
import java.lang.instrument.Instrumentation;
import java.lang.management.ManagementFactory;
import java.lang.reflect.Method;
import java.lang.reflect.Modifier;
import java.lang.reflect.Field;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.security.ProtectionDomain;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicBoolean;

/** Exact source definitions; only real frame callbacks observe game objects. */
public final class TcpWorldBridge implements ClassFileTransformer {
    public static final Map<String, String> PINS = Map.of(
            "fgo", ClientPatcher.SHA256,
            "guo", "753c4a56caee657197105279745b8645c19603241d22031c4f7882a75079e818",
            "net/minecraft/server/MinecraftServer", "8ce674270a27e02aae69bd6c5a3cd2fad8f2181fbb92349d882251e9db65faef",
            "bph", "0e38c5521049726bae547792b258e053402159238630020a908ebb54d424201e",
            "bpl", "6269151115ea1179fefa4d519b83aa8148dac313ad8e42c2e3a0c09ded8ed238",
            "net/minecraft/client/main/Main", "2cc64e1c3deee791bbc2a0b87b07db32d594bbc0f2b42b57474abfaa320771a0",
            "fod", "058b78574f521202860a40fbdc85fe7f4d9d8aed8120a38ffda6db0c8d7d6871",
            "fof", "6aaa6e7d395262d5b025c7737f9a33faa1c07e2f73a9f3603f9e9838837b7c3a",
            "fzf", "3b6964ae9235ed6f2145746820e887ac070b152da6aa04baf8419b5619a8b2a4");
    private static final AtomicBoolean STARTED = new AtomicBoolean();
    private static final StackWalker WALKER = StackWalker.getInstance(StackWalker.Option.RETAIN_CLASS_REFERENCE);
    private static volatile TcpWorldBridge active;
    private final Descriptor descriptor;
    private final ObserverFiles files;
    private final WorldState state = new WorldState();
    private final Set<String> accepted = ConcurrentHashMap.newKeySet();
    private final Set<String> attempted = ConcurrentHashMap.newKeySet();
    private volatile boolean disabled, patched;
    private volatile long nextSample;
    private final WorldPublisher publisher;
    private Access access;

    private TcpWorldBridge(Descriptor descriptor, ObserverFiles files) {
        this.descriptor = descriptor; this.files = files;
        publisher = new WorldPublisher(state, new WorldPublisher.Sink() {
            @Override public void publish(WorldState.View view, long sequence) throws Exception { files.publish(status(view, sequence)); }
            @Override public void invalidate() { files.invalidate(); }
        });
    }

    public static void start(String option, Instrumentation instrumentation, Path agent) {
        ObserverFiles files = null;
        try {
            if (!STARTED.compareAndSet(false, true) || TcpWorldBridge.class.getClassLoader() != null || instrumentation == null) throw bad();
            Descriptor descriptor = Descriptor.read(option, agent);
            command(descriptor, option);
            for (Class<?> loaded : instrumentation.getAllLoadedClasses()) if (PINS.containsKey(loaded.getName().replace('.', '/'))) throw bad();
            files = new ObserverFiles(descriptor);
            TcpWorldBridge bridge = new TcpWorldBridge(descriptor, files);
            active = bridge;
            instrumentation.addTransformer(bridge, false);
            Thread writer = new Thread(bridge::write, "blockharbor-vanilla-world-observer");
            writer.setDaemon(true); writer.start();
        } catch (Throwable ignored) {
            TcpWorldBridge bridge = active; if (bridge != null) bridge.disable();
            if (files != null) files.close();
        }
    }

    private static void command(Descriptor d, String option) throws Exception {
        if (Runtime.version().feature() != 21) throw bad();
        String main = System.getProperty("sun.java.command", "");
        if (!(main.equals("net.minecraft.client.main.Main") || main.startsWith("net.minecraft.client.main.Main "))) throw bad();
        List<String> classpath = d.inputs().stream().filter(f -> f.kind().equals("client") || f.kind().equals("library"))
                .map(f -> f.path().toString()).toList();
        if (!String.join(java.io.File.pathSeparator, classpath).equals(System.getProperty("java.class.path"))) throw bad();
        int agents = 0; boolean noAttach = false;
        for (String arg : ManagementFactory.getRuntimeMXBean().getInputArguments()) {
            if (arg.equals("-XX:+DisableAttachMechanism")) noAttach = true;
            if (arg.startsWith("-javaagent:")) {
                agents++;
                if (!arg.equals("-javaagent:" + d.agent() + "=" + option)) throw bad();
            }
            if (arg.startsWith("-agentlib:") || arg.startsWith("-agentpath:") || arg.startsWith("-Xrun")
                    || arg.startsWith("-Xbootclasspath") || arg.startsWith("-Djava.system.class.loader")
                    || arg.startsWith("--patch-module") || arg.startsWith("-XX:-DisableAttachMechanism")) throw bad();
        }
        if (agents != 1 || !noAttach) throw bad();
    }

    @Override
    public byte[] transform(Module module, ClassLoader loader, String name, Class<?> redefined, ProtectionDomain domain, byte[] bytes) {
        if (name == null || !PINS.containsKey(name) || disabled) return null;
        try {
            if (redefined != null || !attempted.add(name) || loader != ClassLoader.getSystemClassLoader()
                    || module == null || module.isNamed() || domain == null || domain.getCodeSource() == null
                    || !Path.of(domain.getCodeSource().getLocation().toURI()).toRealPath().equals(descriptor.client())
                    || !ObserverFiles.hash(bytes).equals(PINS.get(name))) throw bad();
            accepted.add(name);
            if (name.equals(ClientPatcher.TARGET)) {
                byte[] transformed = ClientPatcher.rewrite(bytes); patched = true; return transformed;
            }
        } catch (Throwable ignored) { disable(); }
        return null;
    }

    public static void frame(Object minecraft) {
        TcpWorldBridge bridge = active;
        if (bridge == null || bridge.disabled || !bridge.patched) return;
        long now = System.nanoTime(); if (now < bridge.nextSample) return;
        try {
            if (!bridge.trusted(WALKER.getCallerClass()) || minecraft == null || minecraft.getClass() != WALKER.getCallerClass()) throw bad();
            bridge.nextSample = now + 250_000_000L;
            bridge.sample(minecraft, now);
        } catch (Throwable ignored) { bridge.disable(); }
    }

    public static void depart(Object minecraft) {
        TcpWorldBridge bridge = active;
        if (bridge == null || bridge.disabled) return;
        try {
            Class<?> caller = WALKER.getCallerClass();
            if (!bridge.trusted(caller) || minecraft == null || minecraft.getClass() != caller) throw bad();
            bridge.nextSample = 0;
            // Revoke before the original client method can close its listener.
            // The host checks this file again after connect(), so immediate
            // port reuse by a new world cannot inherit the earlier epoch.
            // Only this departure path performs bounded IO on the game thread.
            bridge.publisher.depart();
        } catch (Throwable ignored) { bridge.disable(); }
    }

    private synchronized void sample(Object minecraft, long now) throws Exception {
        if (disabled) return;
        if (access == null) access = new Access();
        if (!Boolean.TRUE.equals(access.sameThread.invoke(minecraft)) || access.singleton.invoke(null) != minecraft) throw bad();
        Object server = access.server.invoke(minecraft);
        if (server == null) {
            Object level = access.level.get(minecraft), screen = access.screen.get(minecraft);
            if (level != null && level.getClass() != access.clientLevel) throw bad();
            state.nonlocal(level != null ? "remote" : screen != null && screen.getClass() == access.title ? "menu" : "waiting-game", now);
            return;
        }
        if (server.getClass() != access.integrated) throw bad();
        boolean running = Boolean.TRUE.equals(access.running.invoke(server)) && !Boolean.TRUE.equals(access.stopped.invoke(server));
        boolean published = Boolean.TRUE.equals(access.published.invoke(server));
        Object port = access.port.invoke(server);
        if (!(port instanceof Integer listening)) throw bad();
        state.observe(server, running, published, listening, now);
    }

    private boolean trusted(Class<?> type) throws Exception {
        if (!accepted.contains(type.getName().replace('.', '/')) || type.getClassLoader() != ClassLoader.getSystemClassLoader()
                || type.getModule().isNamed() || type.getProtectionDomain().getCodeSource() == null) return false;
        return Path.of(type.getProtectionDomain().getCodeSource().getLocation().toURI()).toRealPath().equals(descriptor.client());
    }

    private final class Access {
        final Class<?> minecraft, integrated, serverType, loop, title, clientLevel;
        final Method singleton, server, sameThread, running, stopped, published, port;
        final Field level, screen;
        Access() throws Exception {
            ClassLoader loader = ClassLoader.getSystemClassLoader();
            minecraft = Class.forName("fgo", false, loader); integrated = Class.forName("guo", false, loader);
            serverType = Class.forName("net.minecraft.server.MinecraftServer", false, loader); loop = Class.forName("bph", false, loader);
            title = Class.forName("fof", false, loader); clientLevel = Class.forName("fzf", false, loader);
            for (Class<?> type : List.of(minecraft, integrated, serverType, loop, title, clientLevel)) if (!trusted(type)) throw bad();
            level = minecraft.getField("r"); screen = minecraft.getField("y");
            if (level.getDeclaringClass() != minecraft || screen.getDeclaringClass() != minecraft || level.getType() != clientLevel
                    || !screen.getType().getName().equals("fod") || !trusted(screen.getType())) throw bad();
            singleton = minecraft.getMethod("Q"); server = minecraft.getMethod("V"); sameThread = loop.getMethod("bx");
            running = serverType.getMethod("x"); stopped = serverType.getMethod("ag");
            published = integrated.getMethod("r"); port = integrated.getMethod("R");
            if (!Modifier.isStatic(singleton.getModifiers()) || singleton.getReturnType() != minecraft
                    || server.getReturnType() != integrated || port.getReturnType() != int.class
                    || integrated.getSuperclass() != serverType) throw bad();
            for (Method method : List.of(singleton, server, sameThread, running, stopped, published, port)) {
                if (!trusted(method.getDeclaringClass()) || method.getParameterCount() != 0) throw bad();
            }
            for (Method method : List.of(sameThread, running, stopped, published)) if (method.getReturnType() != boolean.class) throw bad();
        }
    }

    private void disable() {
        disabled = true;
        publisher.invalidate();
    }

    private void write() {
        try {
            while (true) {
                publisher.publish();
                if (disabled) return;
                Thread.sleep(200);
            }
        } catch (Throwable ignored) { disable(); }
        finally { files.close(); }
    }

    private byte[] status(WorldState.View view, long sequence) {
        String json = "{\"format\":\"BlockHarborTcpWorldStatus/1\",\"recipe\":\"" + Descriptor.RECIPE
                + "\",\"runId\":\"" + descriptor.run() + "\",\"profileId\":\"" + descriptor.profile()
                + "\",\"slot\":" + descriptor.slot() + ",\"nonce\":\"" + descriptor.nonce()
                + "\",\"inputDigest\":\"" + descriptor.inputDigest() + "\",\"pid\":" + ProcessHandle.current().pid()
                + ",\"sequence\":" + sequence + ",\"state\":\"" + view.state() + "\",\"ready\":" + view.state().equals("ready")
                + ",\"worldSessionId\":" + (view.world() == null ? "null" : "\"" + view.world() + "\"")
                + ",\"port\":" + (view.port() == null ? "null" : view.port()) + "}";
        return json.getBytes(StandardCharsets.US_ASCII);
    }

    private static IllegalStateException bad() { return new IllegalStateException("Vanilla world observer unavailable"); }
}
