package blockharbor.execution.world.bridge;

import java.io.File;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.lang.reflect.Modifier;
import java.nio.file.FileSystems;
import java.nio.file.Path;
import java.security.ProtectionDomain;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.zip.ZipFile;

/** Optional /3 inventory of actual manager inputs, never a resource-winner claim. */
final class InputOriginObservation implements AutoCloseable {
    static final String MANAGER = "net/minecraft/server/packs/resources/MultiPackResourceManager";
    static final String FILE = "net/minecraft/server/packs/FilePackResources";
    static final String SHARED = FILE + "$SharedZipFileAccess";
    static final String COMPOSITE = "net/minecraft/server/packs/CompositePackResources";
    static final String BRIDGE_PREFIX = "blockharbor/execution/datapack/bridge/";
    static final String BRIDGE = BRIDGE_PREFIX + "DatapackBridge";
    static final Map<String, String> PINS = Map.of(
            MANAGER, "931fd2c73cce450ad2556c5950cfb1847622d75077d6e63d4382b9de13dab833",
            FILE, "2b72b2e1bdf5b6192f642ff69c3fd9488a42f8bb74203e2f04ec971e260e1953",
            SHARED, "d0fd339f0715eceef2b8dfe9a80b0c5377f2cb4eaf6a3719a9b9951e45e21766",
            COMPOSITE, "5c6f0676c18c9bdeea92045f26d19c94108ab0672cc84d27e14c75242700aa2e");
    // The full official NeoForge 21.1.267 AT pass changes these definitions.
    // Keep on-disk JAR member pins separate from exact runtime alternatives.
    static final Map<String, String> ACCESS_TRANSFORMED_PINS = Map.of(
            FILE, "f409bc3ce524d40f3fb5c4c7c29111edc99a9a7c8a6dc053e577a66dc5cde035",
            SHARED, "1fb0c86e9bad203c1deabcf65573833a2ad12cc17f33d2e05709c02565e877d3");
    private final WorldBridge bridge;
    private final WorldDescriptor descriptor;
    private final ResourceState state;
    private final List<GuardedRead> guards = new ArrayList<>();
    private final Map<String, String> helperPins = new HashMap<>();
    private final Map<String, Module> helperDefinitions = new ConcurrentHashMap<>();
    private final Set<String> attempted = ConcurrentHashMap.newKeySet();
    private final Set<String> accepted = ConcurrentHashMap.newKeySet();
    private volatile boolean enabled;
    private volatile String failure = "";

    InputOriginObservation(WorldBridge bridge, WorldDescriptor descriptor, ResourceState state) {
        this.bridge = bridge; this.descriptor = descriptor; this.state = state;
        enabled = descriptor.protocolVersion() >= 3 && descriptor.datapackAgentSHA() != null;
        if (!enabled) return;
        try {
            if (Runtime.version().feature() != 21) throw invalid();
            guards.add(WorldBridge.retainVerified(descriptor.datapackAgent(), descriptor.datapackAgentSHA(), 2 * 1024 * 1024));
            guards.add(WorldBridge.retainVerified(descriptor.datapackConfig(), descriptor.datapackConfigSHA(), 64 * 1024));
            helperPins.putAll(helperPins(descriptor.datapackAgent()));
            for (Map.Entry<String, String> pin : PINS.entrySet()) {
                if (!WorldBridge.sha256(firstEntry(descriptor.clientSearchOrder(), pin.getKey() + ".class"))
                        .equals(pin.getValue())) throw invalid();
            }
            verifyGuards();
        } catch (Throwable ignored) { disable("startup-authority"); close(); }
    }

    boolean handles(String name) { return PINS.containsKey(name) || name.startsWith(BRIDGE_PREFIX); }

    void loadedClasses(Class<?>[] classes) {
        if (!enabled) return;
        for (Class<?> type : classes) {
            String name = type.getName().replace('.', '/');
            if (handles(name) && !acceptedType(type)) { disable("late-class"); return; }
        }
    }

    void transform(Module module, ClassLoader loader, String name, Class<?> redefined,
                   ProtectionDomain domain, byte[] bytes) {
        if (!enabled) return;
        try {
            if (redefined != null || !attempted.add(name) || bytes == null) throw invalid();
            if (name.startsWith(BRIDGE_PREFIX)) {
                // Bootstrap classes have no CodeSource. The actual first
                // definition must instead match the complete guarded private
                // helper inventory before the datapack premain can use it.
                if (loader != null || module == null || module.isNamed()
                        || module.getClassLoader() != null || domain != null && domain.getCodeSource() != null
                        || !WorldBridge.sha256(bytes).equals(helperPins.get(name))) throw invalid();
                helperDefinitions.put(name, module);
            } else {
                if (!acceptsDefinition(name, WorldBridge.sha256(bytes))) throw invalid();
                bridge.acceptInputResource(module, loader, name, domain);
                accepted.add(name);
            }
        } catch (Throwable ignored) { disable("definition-origin"); }
    }

    static boolean acceptsDefinition(String name, String digest) {
        if (name == null || digest == null) return false;
        String original = PINS.get(name);
        return original != null && (original.equals(digest)
                || digest.equals(ACCESS_TRANSFORMED_PINS.get(name)));
    }

    private boolean acceptedType(Class<?> type) {
        String name = type.getName().replace('.', '/');
        if (name.startsWith(BRIDGE_PREFIX)) {
            return type.getClassLoader() == null && !type.getModule().isNamed()
                    && helperDefinitions.get(name) == type.getModule();
        }
        return accepted.contains(name) && bridge.acceptedResourceClass(type);
    }

    SelectedInputs capture(Object manager) {
        if (!enabled) return SelectedInputs.UNAVAILABLE;
        try {
            verifyGuards();
            if (manager == null || !manager.getClass().getName().replace('.', '/').equals(MANAGER)
                    || !acceptedType(manager.getClass()) || !bridge.selectedLoader(manager.getClass().getClassLoader())) {
                return SelectedInputs.UNAVAILABLE;
            }
            ClassLoader loader = manager.getClass().getClassLoader();
            Class<?> fileType = type(FILE, loader), sharedType = type(SHARED, loader), compositeType = type(COMPOSITE, loader);
            Method classifier = classifier();
            if (!lookup(classifier, null).isEmpty()) throw invalid();
            Object raw = field(manager, "packs");
            if (!(raw instanceof List<?> packs) || !immutableList(packs) || packs.size() > SelectedInputs.MAX_PACKS) {
                return SelectedInputs.UNAVAILABLE;
            }
            List<Integer> indices = new ArrayList<>(packs.size());
            for (Object pack : packs) {
                Handle handle = handle(pack, fileType, sharedType, compositeType);
                int ordinal = -1;
                if (handle != null) {
                    Map<?, ?> origin = lookup(classifier, handle.path());
                    if (!origin.isEmpty()) {
                        if (!origin.keySet().equals(Set.of("ordinal", "size", "sha256"))
                                || !(origin.get("ordinal") instanceof Integer index) || index < 0 || index >= SelectedInputs.MAX_SELECTED
                                || !(origin.get("size") instanceof Long size) || size <= 0 || size > 64L * 1024 * 1024
                                || !(origin.get("sha256") instanceof String hash) || !hash.matches("[0-9a-f]{64}")) throw invalid();
                        // The file path is accepted only while this very
                        // genuine shared access still holds this open ZIP.
                        if (open(handle, sharedType)) ordinal = index;
                    }
                }
                indices.add(ordinal);
            }
            if (!lookup(classifier, null).isEmpty()) throw invalid();
            verifyGuards();
            return enabled ? new SelectedInputs("observed", indices) : SelectedInputs.UNAVAILABLE;
        } catch (Throwable ignored) { disable("capture-authority"); return SelectedInputs.UNAVAILABLE; }
    }

    void health() {
        if (!enabled) return;
        try {
            verifyGuards();
            if (!lookup(classifier(), null).isEmpty()) throw invalid();
            verifyGuards();
        } catch (Throwable ignored) { disable("live-authority"); }
    }

    Map<String, Object> retained(Path path) {
        if (!enabled) return Map.of();
        try {
            verifyGuards(); Map<?, ?> value = lookup(classifier(), path);
            if (!value.keySet().equals(Set.of("ordinal", "size", "sha256"))) return Map.of();
            Map<String, Object> result = new HashMap<>();
            for (Map.Entry<?, ?> entry : value.entrySet()) result.put((String) entry.getKey(), entry.getValue());
            return Map.copyOf(result);
        } catch (Throwable ignored) { return Map.of(); }
    }

    private Method classifier() throws Exception {
        Class<?> type = Class.forName(BRIDGE.replace('/', '.'), false, null);
        if (!acceptedType(type)) throw invalid();
        Method result = type.getDeclaredMethod("retainedOrigin", String.class, String.class, int.class,
                String.class, Path.class, Path.class, String.class, String.class);
        if (result.getModifiers() != (Modifier.PUBLIC | Modifier.STATIC) || result.getReturnType() != Map.class) throw invalid();
        return result;
    }

    private Map<?, ?> lookup(Method classifier, Path retained) throws Exception {
        Object raw = classifier.invoke(null, descriptor.runId(), descriptor.profileId(), descriptor.slot(),
                descriptor.snapshotId(), descriptor.inputs(), retained, descriptor.datapackAgentSHA(), descriptor.datapackConfigSHA());
        if (!(raw instanceof Map<?, ?> result)) throw invalid();
        if (!enabled) throw invalid();
        return result;
    }

    private Class<?> type(String name, ClassLoader loader) throws Exception {
        Class<?> result = Class.forName(name.replace('/', '.'), false, loader);
        if (!acceptedType(result)) throw invalid();
        return result;
    }

    private static Handle handle(Object pack, Class<?> fileType, Class<?> sharedType, Class<?> compositeType) throws Exception {
        if (pack == null) return null;
        if (pack.getClass() == fileType) return leaf(pack, fileType, sharedType, true);
        if (pack.getClass() != compositeType) return null;
        Object primary = field(pack, "primaryPackResources"), raw = field(pack, "packResourcesStack");
        if (!(raw instanceof List<?> stack) || !immutableList(stack) || stack.isEmpty() || stack.size() > 64
                || stack.getLast() != primary) return null;
        Handle base = leaf(primary, fileType, sharedType, true);
        if (base == null) return null;
        for (Object child : stack) {
            Handle value = leaf(child, fileType, sharedType, child == primary);
            if (value == null || value.shared() != base.shared() || value.zip() != base.zip() || !value.path().equals(base.path())) return null;
        }
        return base;
    }

    private static Handle leaf(Object pack, Class<?> fileType, Class<?> sharedType, boolean primary) throws Exception {
        if (pack == null || pack.getClass() != fileType) return null;
        Object prefix = field(pack, "prefix"), shared = field(pack, "zipFileAccess");
        if (!(prefix instanceof String text) || !validPrefix(text, primary) || shared == null || shared.getClass() != sharedType) return null;
        Object rawFile = field(shared, "file"), rawZip = field(shared, "zipFile"), failed = field(shared, "failedToLoad");
        if (rawFile == null || rawFile.getClass() != File.class || rawZip == null || rawZip.getClass() != ZipFile.class
                || !Boolean.FALSE.equals(failed)) return null;
        File file = (File) rawFile; ZipFile zip = (ZipFile) rawZip;
        Path path = file.toPath();
        if (path.getFileSystem() != FileSystems.getDefault() || !path.isAbsolute() || !path.normalize().equals(path)
                || !zip.getName().equals(file.getPath())) return null;
        Handle result = new Handle(shared, file, zip, path);
        return open(result, sharedType) ? result : null;
    }

    private static boolean open(Handle handle, Class<?> sharedType) throws Exception {
        if (handle.shared().getClass() != sharedType || field(handle.shared(), "file") != handle.file()
                || field(handle.shared(), "zipFile") != handle.zip() || !Boolean.FALSE.equals(field(handle.shared(), "failedToLoad"))) return false;
        try { handle.zip().size(); return true; } catch (IllegalStateException closed) { return false; }
    }

    static boolean validPrefix(String prefix, boolean primary) {
        if (primary) return prefix.isEmpty();
        if (prefix.isEmpty() || prefix.length() > 1024 || !prefix.matches("[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*")) return false;
        for (String part : prefix.split("/", -1)) if (part.equals(".") || part.equals("..")) return false;
        return true;
    }

    private static boolean immutableList(List<?> value) {
        Class<?> type = value.getClass();
        return type.getClassLoader() == null && type.getModule() == Object.class.getModule()
                && (type.getName().equals("java.util.ImmutableCollections$List12") || type.getName().equals("java.util.ImmutableCollections$ListN"));
    }

    private static Object field(Object target, String name) throws Exception {
        Field field = target.getClass().getDeclaredField(name);
        if (Modifier.isStatic(field.getModifiers()) || !field.trySetAccessible()) throw invalid();
        return field.get(target);
    }

    static Map<String, String> helperPins(Path jar) throws Exception {
        Map<String, String> result = new HashMap<>(); Set<String> names = new HashSet<>();
        try (ZipFile zip = new ZipFile(jar.toFile())) {
            var entries = zip.entries(); int count = 0, total = 0;
            while (entries.hasMoreElements()) {
                var entry = entries.nextElement();
                if (++count > 256 || !names.add(entry.getName())) throw invalid();
                String name = entry.getName();
                if (!name.startsWith(BRIDGE_PREFIX)) continue;
                if (entry.isDirectory() || !name.endsWith(".class") || entry.getSize() <= 0 || entry.getSize() > 512 * 1024) throw invalid();
                byte[] bytes;
                try (var input = zip.getInputStream(entry)) { bytes = input.readNBytes(512 * 1024 + 1); }
                if (bytes.length != entry.getSize() || (total += bytes.length) > 2 * 1024 * 1024) throw invalid();
                result.put(name.substring(0, name.length() - 6), WorldBridge.sha256(bytes));
            }
        }
        if (!result.keySet().containsAll(Set.of(BRIDGE, BRIDGE_PREFIX + "DatapackDescriptor", BRIDGE_PREFIX + "GuardedRead",
                BRIDGE_PREFIX + "RetainedOrigins", BRIDGE_PREFIX + "RetainedOrigins$Entry"))) throw invalid();
        return Map.copyOf(result);
    }

    static byte[] firstEntry(List<Path> archives, String name) throws Exception {
        for (Path archive : archives) {
            try (ZipFile zip = new ZipFile(archive.toFile())) {
                if (zip.getEntry(name) != null) return OriginGuard.entry(archive, name, 2 * 1024 * 1024);
            }
        }
        throw invalid();
    }

    private void verifyGuards() throws Exception { for (GuardedRead guard : guards) guard.verifyUnchanged(); }
    void disable(String reason) { enabled = false; failure = reason; state.originsUnavailable(); }
    Map<String, Object> diagnostics() { return Map.of("inputOriginsEnabled", enabled, "inputOriginFailure", failure); }
    @Override public void close() { for (GuardedRead guard : guards) try { guard.close(); } catch (Exception ignored) { } }
    private record Handle(Object shared, File file, ZipFile zip, Path path) { }
    private static IllegalStateException invalid() { return new IllegalStateException("Retained manager inputs unavailable"); }
}
