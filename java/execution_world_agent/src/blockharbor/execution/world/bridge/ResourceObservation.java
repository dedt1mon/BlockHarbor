package blockharbor.execution.world.bridge;

import java.lang.reflect.Method;
import java.nio.file.Path;
import java.security.ProtectionDomain;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicLong;

/** Optional /2 authority: losing it never disables the earlier local-world observer. */
final class ResourceObservation {
    static final String LIFECYCLE = "net/neoforged/neoforge/server/ServerLifecycleHooks";
    static final String INTEGRATED = "net/minecraft/client/server/IntegratedServer";
    static final String BUNDLE = "net/minecraft/server/MinecraftServer$ReloadableResources";
    static final String LOOP = "net/minecraft/util/thread/BlockableEventLoop";
    static final Map<String, String> PINS = Map.ofEntries(
            Map.entry(ResourcePatcher.SERVER, "3f1b7a260a249ae836d9d71bf0a0fe7575b62aff48f2b8fac10dd06aaa9efd2f"),
            Map.entry(ResourcePatcher.LOAD, "fbc292723903dd29167a506538f15e6b908de6ed87cb13045a273b281193c5a5"),
            Map.entry(BUNDLE, "b566250d5e1672a354628bb36e7341ce33f061baf3d05d0e66f62f41907983c3"),
            Map.entry(INTEGRATED, "26a16a6055bb148e1ffbe0d73bf74c38b710046a96f50600f3ae6b38a618bf5a"),
            Map.entry(LOOP, "fbaad002561c030a73293a53102d972336d7034f1fad6400cd174ead87866f64"),
            Map.entry(LIFECYCLE, "8e5b9a6cd4af5b98bff2106b03dd2386090718026ca7f5bc959167246a634549"),
            Map.entry(ResourcePatcher.STARTED, "7b769996d7eb8a21061afe07ec4086ef6f660745e677d976f3ecb4e899941afb"),
            Map.entry(ResourcePatcher.STOPPED, "3aa7c7517bd3f535bd01c5a2cbfa7791dbeedbf7ffd3c363fcfff4b6853bb798"));
    // Definitions emitted by the official 10.0.1 AT engine with NeoForge
    // 21.1.267's complete rules (cfg SHA e5f6e279a19e7333507d90ab23a3ee6ba479dcbac5512b6122e0a082f38fabee).
    // Archive member authority remains the original PINS above. These exact
    // alternate definitions admit the supported runtime's own access pass;
    // arbitrary mod transformations and merely similar class shapes do not.
    static final Map<String, String> ACCESS_TRANSFORMED_PINS = Map.of(
            ResourcePatcher.SERVER, "fd451d3afeb09f3736e88bb2510aa5aeca7e736f86e0982d40d72c2a03414947",
            BUNDLE, "33e9e5155e257958fa8e3c091bef495cdaf2b7de0f266380540eac65c41681b2",
            LOOP, "35357b589a7af02f939699b86822b98694dd7bed56ef0233b1532b7f6e259071");
    private static final Set<String> PATCHES = Set.of(ResourcePatcher.SERVER, ResourcePatcher.LOAD,
            ResourcePatcher.STARTED, ResourcePatcher.STOPPED);
    private static final StackWalker WALKER = StackWalker.getInstance(StackWalker.Option.RETAIN_CLASS_REFERENCE);
    private final WorldBridge bridge;
    final ResourceState state = new ResourceState();
    private final Set<String> attempted = ConcurrentHashMap.newKeySet();
    private final Set<String> accepted = ConcurrentHashMap.newKeySet();
    private final AtomicLong rejected = new AtomicLong();
    private volatile boolean enabled;
    private volatile String failure = "";

    ResourceObservation(WorldBridge bridge, WorldDescriptor descriptor) {
        this.bridge = bridge;
        enabled = descriptor.protocolVersion() >= 2;
        if (!enabled) return;
        try {
            if (Runtime.version().feature() != 21) throw invalid();
            for (Map.Entry<String, String> pin : PINS.entrySet()) {
                Path source = pin.getKey().startsWith("net/minecraft/") ? descriptor.client() : descriptor.producer();
                if (!WorldBridge.sha256(OriginGuard.entry(source, pin.getKey() + ".class", 2 * 1024 * 1024))
                        .equals(pin.getValue())) throw invalid();
            }
        } catch (Throwable ignored) { disable("startup-pins"); }
    }

    boolean enabled() { return enabled; }
    void late() { if (enabled) disable("late-class"); }

    byte[] transform(Module module, ClassLoader loader, String name, Class<?> redefined,
                     ProtectionDomain domain, byte[] bytes) {
        if (!enabled) return null;
        try {
            boolean kube = bytes != null && KubeClassIdentity.accepts(bridge, name, bytes);
            if (redefined != null || !attempted.add(name) || bytes == null
                    || !acceptsDefinition(name, WorldBridge.sha256(bytes)) && !kube) {
                disable("class-pin:" + name); return null;
            }
            bridge.acceptResource(module, loader, name, domain);
            byte[] result = PATCHES.contains(name) ? ResourcePatcher.rewrite(bytes, name, kube) : null;
            accepted.add(name);
            return result;
        } catch (Throwable ignored) { disable("class-shape-origin:" + name); return null; }
    }

    static boolean acceptsDefinition(String name, String digest) {
        if (name == null || digest == null) return false;
        String original = PINS.get(name);
        return original != null && (original.equals(digest)
                || digest.equals(ACCESS_TRANSFORMED_PINS.get(name)));
    }

    void disable(String reason) {
        enabled = false; failure = reason; state.disable();
    }
    void disable() { disable("callback"); }

    void world(WorldState.Binding binding, long now) {
        if (!enabled) return;
        try { state.bind(binding, now); } catch (Throwable ignored) { disable(); }
    }
    ResourceState.Snapshot snapshot() { return enabled ? state.snapshot() : ResourceState.UNAVAILABLE; }

    Map<String, Object> diagnostics() {
        Map<String, Object> result = new java.util.LinkedHashMap<>(state.diagnostics(enabled));
        result.put("rejectedResourceCallbacks", rejected.get()); result.put("resourceFailure", failure);
        return java.util.Collections.unmodifiableMap(result);
    }

    boolean caller(String type, String method, String descriptor, int... offsets) {
        List<StackWalker.StackFrame> frames = frames(1);
        boolean valid = frames.size() == 1;
        if (valid) {
            StackWalker.StackFrame frame = frames.getFirst();
            valid = frame.getClassName().replace('.', '/').equals(type) && frame.getMethodName().equals(method)
                    && frame.getDescriptor().equals(descriptor) && trusted(frame.getDeclaringClass())
                    && java.util.Arrays.stream(offsets).anyMatch(value -> value == frame.getByteCodeIndex());
        }
        if (!valid) rejected.incrementAndGet();
        return valid;
    }

    private List<StackWalker.StackFrame> frames(int count) {
        return WALKER.walk(stream -> stream.dropWhile(frame -> {
            Class<?> type = frame.getDeclaringClass();
            return type == ResourceObservation.class || type == ResourceHooks.class || type == WorldBridge.class;
        }).limit(count).toList());
    }

    private boolean lifecycle(String event, String hook) {
        List<StackWalker.StackFrame> frames = frames(3);
        boolean valid = frames.size() == 3;
        if (valid) {
            StackWalker.StackFrame constructor = frames.get(0), producer = frames.get(1), server = frames.get(2);
            valid = constructor.getClassName().replace('.', '/').equals(event)
                    && constructor.getMethodName().equals("<init>") && constructor.getByteCodeIndex() == 6
                    && constructor.getDescriptor().equals("(Lnet/minecraft/server/MinecraftServer;)V")
                    && trusted(constructor.getDeclaringClass())
                    && producer.getClassName().replace('.', '/').equals(LIFECYCLE) && producer.getMethodName().equals(hook)
                    && producer.getDescriptor().equals("(Lnet/minecraft/server/MinecraftServer;)V")
                    && trusted(producer.getDeclaringClass())
                    && server.getClassName().replace('.', '/').equals(ResourcePatcher.SERVER)
                    && server.getMethodName().equals("runServer") && server.getDescriptor().equals("()V")
                    && trusted(server.getDeclaringClass());
        }
        if (!valid) rejected.incrementAndGet();
        return valid;
    }

    private boolean trusted(Class<?> type) {
        return type != null && accepted.contains(type.getName().replace('.', '/')) && bridge.acceptedResourceClass(type);
    }
    boolean integrated(Object server) {
        return server != null && server.getClass().getName().replace('.', '/').equals(INTEGRATED) && trusted(server.getClass());
    }

    void loaded(CompletableFuture<?> future, Object manager) {
        if (!enabled || !caller(ResourcePatcher.LOAD, "loadResources", ResourcePatcher.LOAD_DESCRIPTOR, 15)) return;
        if (future == null || manager == null) { disable(); return; }
        try {
            future.whenComplete((managers, error) -> {
                if (!enabled) return;
                try {
                    if (error != null) state.loadFailed(future.isCancelled());
                    else {
                        if (managers == null || !managers.getClass().getName().replace('.', '/').equals(ResourcePatcher.LOAD)
                                || !trusted(managers.getClass())) throw invalid();
                        state.loaded(manager, managers, bridge.selectedInputs(manager), bridge.effectiveResources(manager), System.nanoTime());
                    }
                } catch (Throwable ignored) { disable(); }
            });
        } catch (Throwable ignored) { disable(); }
    }

    void started(Object server) {
        if (!enabled || !lifecycle(ResourcePatcher.STARTED, "handleServerStarted") || !integrated(server)) return;
        try {
            Contents value = contents(server);
            state.started(server, value.bundle(), value.manager(), value.managers(), System.nanoTime());
        } catch (Throwable ignored) { disable(); }
    }
    void stopped(Object server) {
        if (!enabled || !lifecycle(ResourcePatcher.STOPPED, "handleServerStopped") || !integrated(server)) return;
        try { serverThread(server); state.stopped(server); } catch (Throwable ignored) { disable(); }
    }

    void after(ResourceState.Token token, Object server, Object supplied) {
        // Read even a superseded invocation's tail: a nested apply may have
        // completed while this older consumer was still changing managers.
        Contents actual = contents(server);
        if (actual.bundle() != supplied) state.tailMismatch(token);
        else state.applied(token, actual.bundle(), actual.manager(), actual.managers(), System.nanoTime());
    }

    private Class<?> type(Object server, String name) throws Exception {
        Class<?> value = Class.forName(name.replace('/', '.'), false, server.getClass().getClassLoader());
        if (!trusted(value)) throw invalid();
        return value;
    }
    private void serverThread(Object server) throws Exception {
        if (!integrated(server)) throw invalid();
        Class<?> loop = type(server, LOOP);
        Method thread = server.getClass().getMethod("isSameThread");
        if (thread.getDeclaringClass() != loop || !Boolean.TRUE.equals(thread.invoke(server))) throw invalid();
    }
    private Contents contents(Object server) {
        try {
            serverThread(server);
            Class<?> base = type(server, ResourcePatcher.SERVER), bundleType = type(server, BUNDLE);
            Method current = server.getClass().getMethod("getServerResources");
            if (current.getDeclaringClass() != base) throw invalid();
            Object bundle = current.invoke(server);
            if (bundle == null || bundle.getClass() != bundleType) throw invalid();
            Object manager = bundleType.getMethod("resourceManager").invoke(bundle);
            Object managers = bundleType.getMethod("managers").invoke(bundle);
            if (manager == null || managers == null || managers.getClass() != type(server, ResourcePatcher.LOAD)) throw invalid();
            return new Contents(bundle, manager, managers);
        } catch (RuntimeException error) { throw error; }
        catch (Exception error) { throw new IllegalStateException("Resource objects unavailable", error); }
    }
    private record Contents(Object bundle, Object manager, Object managers) { }
    private static IllegalStateException invalid() { return new IllegalStateException("Resource observation unavailable"); }
}
