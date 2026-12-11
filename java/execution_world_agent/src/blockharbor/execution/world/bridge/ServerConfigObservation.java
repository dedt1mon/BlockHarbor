package blockharbor.execution.world.bridge;

import java.lang.reflect.Field;
import java.nio.charset.StandardCharsets;
import java.security.ProtectionDomain;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.locks.Lock;

/**
 * Optional, read-only observation of one actual accepted SERVER spec. It never
 * redirects configuration files, changes values, starts a game, or controls
 * the mandatory COMMON route. Loaded values are not proof of gameplay effects.
 */
public final class ServerConfigObservation implements AutoCloseable {
    public static final String MOD_CONFIG = "net/neoforged/fml/config/ModConfig";
    public static final String LOADED_CONFIG = "net/neoforged/fml/config/LoadedConfig";
    public static final String LOADED_API = "net/neoforged/fml/config/IConfigSpec$ILoadedConfig";
    public static final String OWNER = "net/neoforged/neoforge/common/NeoForgeConfig";
    public static final String SERVER = OWNER + "$Server";
    public static final String SPEC = "net/neoforged/neoforge/common/ModConfigSpec";
    public static final String LIFECYCLE = "net/neoforged/neoforge/server/ServerLifecycleHooks";
    public static final String FML_SHA = "8390398e67df23e72d85ed809685be2752c8ec545b7cbb6ad4b70fdc81e4dcd4";
    public static final Map<String, String> PINS = Map.of(
            MOD_CONFIG, "f808464e312f83e2548c728c21b8911a188e8c9f1457f4aed8177d84ae4a15eb",
            LOADED_CONFIG, "3826338c5a0c5b001e78da258600610e1f0f05761a96b4054509d1409b4c8451",
            LOADED_API, "382eb119d89be3605a7541a7937740065ce1462bdf68bb388875a1cb0d2cc586",
            OWNER, "dc6eb1c536846294d6ee8e986a85491f93d4d241b6166ff014f54c6ba259e23c",
            SERVER, "d4a6f48c52818489b237e05fd72f7a1fd21de0e2575e5c812c2520068b21eb3b",
            SPEC, "7edd46a6754ef61d80804bb4a239883dd5c53bc0173cf3ba545f0e42770e0d36",
            LIFECYCLE, "8e5b9a6cd4af5b98bff2106b03dd2386090718026ca7f5bc959167246a634549");
    public static final List<String> KEYS = List.of("removeErroringBlockEntities", "removeErroringEntities",
            "fullBoundingBoxLadders", "permissionHandler", "advertiseDedicatedServerToLan");
    private static final StackWalker WALKER = StackWalker.getInstance(StackWalker.Option.RETAIN_CLASS_REFERENCE);
    private final WorldBridge bridge;
    private final WorldDescriptor descriptor;
    private final ServerConfigState state = new ServerConfigState();
    private final Map<String, Proof> accepted = new ConcurrentHashMap<>();
    private final Set<String> attempted = ConcurrentHashMap.newKeySet();
    private GuardedRead guard;
    private volatile boolean disabled, patched;
    private volatile String reason = "not-started";
    private Object acceptedLoaded;
    private long acceptedCallbacks, rejectedCallbacks;
    private static final Projection LOCK_BUSY = new Projection(null, null);

    public ServerConfigObservation(WorldBridge bridge, WorldDescriptor descriptor) {
        this.bridge = bridge; this.descriptor = descriptor;
        if (descriptor.protocolVersion() < 4) { disable("legacy-protocol"); return; }
        try {
            if (!FML_SHA.equals(descriptor.fmlSHA())) throw invalid();
            guard = WorldBridge.retainVerified(descriptor.fml(), FML_SHA, 4L * 1024 * 1024);
            for (Map.Entry<String, String> pin : PINS.entrySet()) {
                byte[] bytes = OriginGuard.entry(isFml(pin.getKey()) ? descriptor.fml() : descriptor.producer(),
                        pin.getKey() + ".class", 256 * 1024);
                if (!WorldBridge.sha256(bytes).equals(pin.getValue())) throw invalid();
            }
            reason = "awaiting-consumer";
        } catch (Throwable error) { disable("authority"); }
    }

    public boolean handles(String name) { return descriptor.protocolVersion() >= 4 && PINS.containsKey(name); }

    public byte[] transform(Module module, ClassLoader loader, String name, Class<?> redefined,
                            ProtectionDomain domain, byte[] bytes) {
        if (!handles(name) || disabled) return null;
        try {
            if (redefined != null || !attempted.add(name) || bytes == null
                    || !WorldBridge.sha256(bytes).equals(PINS.get(name))) throw invalid();
            guard.verifyUnchanged();
            bridge.acceptServerConfigClass(module, loader, name, domain);
            byte[] changed = MOD_CONFIG.equals(name) ? ServerConfigPatcher.rewrite(bytes) : null;
            accepted.put(name, new Proof(module, loader, source(domain)));
            if (changed != null) patched = true;
            return changed;
        } catch (Throwable error) { disable("consumer-class"); return null; }
    }

    public void loadedClasses(Class<?>[] classes) {
        if (disabled) return;
        for (Class<?> type : classes) {
            if (handles(type.getName().replace('.', '/')) && !accepted(type)) { disable("late-consumer"); return; }
        }
    }

    public synchronized Object enter(Object config) {
        if (disabled || !caller(1)) { rejectedCallbacks++; return null; }
        try {
            if (!target(config)) return null;
            acceptedLoaded = null;
            Class<?> owner = checkSpec(config);
            Object server = currentServer(owner.getClassLoader());
            return state.begin(server, config);
        } catch (Throwable error) { disable("acceptance-entry"); return null; }
    }

    public synchronized void returned(Object opaque, Object config, Object loaded) {
        if (!(opaque instanceof ServerConfigState.Token token) || disabled || !state.current(token)) return;
        if (!caller(14) || token.config() != config) { rejectedCallbacks++; state.failed(token); return; }
        try {
            Projection projection = capture(config, loaded, token.server());
            if (projection == null || projection == LOCK_BUSY) { state.failed(token); return; }
            if (state.accepted(token, projection.digest())) {
                acceptedLoaded = projection.loaded(); acceptedCallbacks++; reason = "accepted";
            }
        } catch (Throwable error) { state.failed(token); acceptedLoaded = null; reason = "acceptance-unavailable"; }
    }

    public synchronized void failed(Object opaque) {
        if (!(opaque instanceof ServerConfigState.Token token) || disabled) return;
        if (!caller(21)) { rejectedCallbacks++; return; }
        state.failed(token); acceptedLoaded = null; reason = "acceptance-failed";
    }

    /** Null defers the complete world heartbeat; it is never a report state. */
    public synchronized ServerConfigState.Snapshot snapshot(WorldState.Binding binding) {
        if (disabled) return ServerConfigState.UNAVAILABLE;
        ServerConfigState.Snapshot result = state.snapshot(binding);
        if (!result.status().equals("observed")) return result;
        ServerConfigState.Token token = state.token();
        try {
            guard.verifyUnchanged();
            Projection current = token == null ? null : capture(token.config(), acceptedLoaded, token.server());
            // FML shares locks by mod across scopes. Contention during an
            // unrelated acceptance is not evidence that these bytes changed.
            if (current == LOCK_BUSY) return null;
            if (current == null) {
                state.failed(token); acceptedLoaded = null; reason = "consumer-unavailable";
                return ServerConfigState.UNAVAILABLE;
            }
            if (!result.digest().equals(current.digest())) {
                state.failed(token); acceptedLoaded = null; reason = "unaccepted-mutation";
                return ServerConfigState.UNAVAILABLE;
            }
            return result;
        } catch (Throwable error) {
            state.failed(token); acceptedLoaded = null; reason = "consumer-unavailable";
            return ServerConfigState.UNAVAILABLE;
        }
    }

    private Projection capture(Object config, Object expectedLoaded, Object server) throws Exception {
        if (expectedLoaded == null || server == null || !target(config)) return null;
        Class<?> owner = checkSpec(config);
        if (currentServer(owner.getClassLoader()) != server) return null;
        Field field = config.getClass().getDeclaredField("lock"); field.setAccessible(true);
        Object raw = field.get(config);
        if (!(raw instanceof Lock lock)) return null;
        if (!lock.tryLock()) return LOCK_BUSY;
        try {
            Object loaded = call(config, "getLoadedConfig");
            if (loaded != expectedLoaded || !LOADED_CONFIG.equals(loaded.getClass().getName().replace('.', '/'))
                    || !accepted(loaded.getClass())) return null;
            Object spec = call(config, "getSpec");
            Field installed = spec.getClass().getDeclaredField("loadedConfig"); installed.setAccessible(true);
            if (installed.get(spec) != loaded) return null;
            Class<?> api = Class.forName(LOADED_API.replace('/', '.'), false, config.getClass().getClassLoader());
            if (!accepted(api)) return null;
            Object parsed = api.getMethod("config").invoke(loaded);
            Class<?> view = Class.forName("com.electronwill.nightconfig.core.UnmodifiableConfig", false,
                    config.getClass().getClassLoader());
            Object values = view.getMethod("valueMap").invoke(parsed);
            if (!(values instanceof Map<?, ?> map)) return null;
            String digest = WorldBridge.sha256(canonical(map));
            if (call(config, "getLoadedConfig") != loaded || installed.get(spec) != loaded
                    || currentServer(owner.getClassLoader()) != server) return null;
            return new Projection(loaded, digest);
        } finally { lock.unlock(); }
    }

    private boolean target(Object config) throws Exception {
        if (config == null || !MOD_CONFIG.equals(config.getClass().getName().replace('.', '/')) || !accepted(config.getClass())) {
            throw invalid();
        }
        if (!"neoforge".equals(call(config, "getModId")) || !"neoforge-server.toml".equals(call(config, "getFileName"))) return false;
        Object type = call(config, "getType");
        return type instanceof Enum<?> value && value.name().equals("SERVER");
    }

    private Class<?> checkSpec(Object config) throws Exception {
        Object spec = call(config, "getSpec");
        if (spec == null || !SPEC.equals(spec.getClass().getName().replace('.', '/')) || !accepted(spec.getClass())) throw invalid();
        ClassLoader loader = spec.getClass().getClassLoader();
        // Tick holds the world's lock while querying this observer. A callback
        // must never acquire that lock in the reverse order; this is one
        // nonblocking read of the already selected volatile loader authority.
        if (!bridge.serverConfigLoaderCompatible(loader)) throw invalid();
        Class<?> owner = Class.forName(OWNER.replace('/', '.'), false, loader);
        if (!accepted(owner)) throw invalid();
        Field field = owner.getDeclaredField("serverSpec"); field.setAccessible(true);
        if (field.get(null) != spec) throw invalid();
        Object consumer = owner.getField("SERVER").get(null);
        if (consumer == null || !SERVER.equals(consumer.getClass().getName().replace('.', '/')) || !accepted(consumer.getClass())) throw invalid();
        return owner;
    }

    private Object currentServer(ClassLoader loader) throws Exception {
        Proof proof = accepted.get(LIFECYCLE);
        if (proof == null || proof.loader() != loader) return null;
        Class<?> type = Class.forName(LIFECYCLE.replace('/', '.'), false, loader);
        if (!accepted(type)) throw invalid();
        return type.getMethod("getCurrentServer").invoke(null);
    }

    private boolean caller(int offset) {
        if (!patched) return false;
        List<StackWalker.StackFrame> frames = WALKER.walk(stream -> stream
                .dropWhile(frame -> frame.getDeclaringClass() == ServerConfigObservation.class
                        || frame.getDeclaringClass() == ServerConfigHooks.class).limit(1).toList());
        return frames.size() == 1 && frames.getFirst().getClassName().replace('.', '/').equals(MOD_CONFIG)
                && frames.getFirst().getMethodName().equals("setConfig")
                && frames.getFirst().getDescriptor().equals(ServerConfigPatcher.DESCRIPTOR)
                && frames.getFirst().getByteCodeIndex() == offset && accepted(frames.getFirst().getDeclaringClass());
    }

    private boolean accepted(Class<?> type) {
        try {
            Proof proof = accepted.get(type.getName().replace('.', '/'));
            return proof != null && proof.module() == type.getModule() && proof.loader() == type.getClassLoader()
                    && proof.source().equals(source(type.getProtectionDomain()));
        } catch (Throwable error) { return false; }
    }

    /** A bounded projection; source comments and arbitrary settings never enter it. */
    public static byte[] canonical(Map<?, ?> values) {
        if (values == null || !values.keySet().equals(Set.copyOf(KEYS))) throw invalid();
        StringBuilder text = new StringBuilder("BlockHarborNeoForgeServerValues/1\n");
        for (String key : KEYS) {
            Object value = values.get(key);
            if (key.equals("permissionHandler")) {
                if (!(value instanceof String string) || string.length() > 256
                        || !string.matches("[a-z0-9_.-]+:[a-z0-9/._-]+")) throw invalid();
            } else if (!(value instanceof Boolean)) throw invalid();
            text.append(key).append('=').append(value).append('\n');
        }
        return text.toString().getBytes(StandardCharsets.US_ASCII);
    }

    public synchronized void disable(String why) {
        disabled = true; reason = why; state.disable(); acceptedLoaded = null;
        close();
    }

    @Override public synchronized void close() {
        GuardedRead current = guard; guard = null;
        if (current != null) try { current.close(); } catch (Throwable ignored) { }
    }

    public synchronized Map<String, Object> diagnostics() {
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("serverConfigDisabled", disabled); result.put("serverConfigReason", reason);
        result.put("serverConfigPatched", patched); result.put("serverConfigAcceptedCallbacks", acceptedCallbacks);
        result.put("serverConfigRejectedCallbacks", rejectedCallbacks);
        return Map.copyOf(result);
    }

    private static boolean isFml(String name) { return name.startsWith("net/neoforged/fml/"); }
    private static Object call(Object target, String name) throws Exception { return target.getClass().getMethod(name).invoke(target); }
    private static String source(ProtectionDomain domain) {
        if (domain == null || domain.getCodeSource() == null || domain.getCodeSource().getLocation() == null) throw invalid();
        return domain.getCodeSource().getLocation().toExternalForm();
    }
    private record Proof(Module module, ClassLoader loader, String source) { }
    private record Projection(Object loaded, String digest) { }
    private static IllegalArgumentException invalid() { return new IllegalArgumentException("SERVER config observation unavailable"); }
}
