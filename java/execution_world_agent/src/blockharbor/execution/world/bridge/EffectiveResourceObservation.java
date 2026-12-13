package blockharbor.execution.world.bridge;

import java.io.File;
import java.io.InputStream;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.lang.reflect.Modifier;
import java.nio.charset.StandardCharsets;
import java.nio.file.FileSystems;
import java.nio.file.Path;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.util.TreeSet;
import java.util.zip.ZipFile;
import java.util.stream.Stream;
import java.security.ProtectionDomain;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.IdentityHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.TreeMap;
import java.util.WeakHashMap;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.Predicate;

/** Optional /5: real provider inputs and real manager lookups, independent of Paxi. */
final class EffectiveResourceObservation implements AutoCloseable {
    static final String MANAGER = InputOriginObservation.MANAGER, FILE = InputOriginObservation.FILE;
    static final String SHARED = InputOriginObservation.SHARED, COMPOSITE = InputOriginObservation.COMPOSITE;
    static final String PATH = "net/minecraft/server/packs/PathPackResources";
    static final String VANILLA = "net/minecraft/server/packs/VanillaPackResources";
    static final String RESOURCE = "net/minecraft/server/packs/resources/Resource";
    static final String FALLBACK = "net/minecraft/server/packs/resources/FallbackResourceManager";
    static final String PACK_ENTRY = FALLBACK + "$PackEntry";
    static final String LOCATION = "net/minecraft/resources/ResourceLocation";
    static final String EMPTY = "net/neoforged/neoforge/resource/EmptyPackResources";
    static final Map<String, String> PINS = Map.ofEntries(
            Map.entry(MANAGER, "931fd2c73cce450ad2556c5950cfb1847622d75077d6e63d4382b9de13dab833"),
            Map.entry(FILE, "2b72b2e1bdf5b6192f642ff69c3fd9488a42f8bb74203e2f04ec971e260e1953"),
            Map.entry(SHARED, "d0fd339f0715eceef2b8dfe9a80b0c5377f2cb4eaf6a3719a9b9951e45e21766"),
            Map.entry(COMPOSITE, "5c6f0676c18c9bdeea92045f26d19c94108ab0672cc84d27e14c75242700aa2e"),
            Map.entry(PATH, "1d0b738208e41941575b3c811fe0e61cca3dfeec5853cc2c178fa3fe55506e71"),
            Map.entry(EffectivePatcher.FILE_SUPPLIER, "4166739f69946a258488a7462bf0b33a9e1a1b11406a9910a775ac8d49123d2c"),
            Map.entry(EffectivePatcher.PATH_SUPPLIER, "8f033c048740287106457808bfa36fc564d93c5009f0a24dcb6273f246137e75"),
            Map.entry(VANILLA, "7844acbb1a0e388b6399c79f67346107ddeb1ebe73ca593ae0cca41ff39ca916"),
            Map.entry(RESOURCE, "e2d205713efd9f06428dfe08de7c2a529e1fd89e4cd475d8a150f99b1a7ae2ea"),
            Map.entry(FALLBACK, "85daeb82bfba4cda6bbb1d4b9948ce45f5133f36aef5de81f6e010fb6983c87a"),
            Map.entry(PACK_ENTRY, "3f6983b50563990d7b1a5986362fe84b8807a5ea06b4c1fbd006dab4c9ec7877"),
            Map.entry(LOCATION, "540f8bbdcaad924c637cb42a295179bcb54c04b49db7e0bc442208e5d02beec7"),
            Map.entry(EMPTY, "62f39fc4733c8b708cafa61703f2dd2d131acd25216d5905a271c9b5cd09f5c6"));
    static final Map<String, String> ACCESS_TRANSFORMED_PINS = Map.of(
            FILE, "f409bc3ce524d40f3fb5c4c7c29111edc99a9a7c8a6dc053e577a66dc5cde035",
            SHARED, "1fb0c86e9bad203c1deabcf65573833a2ad12cc17f33d2e05709c02565e877d3",
            LOCATION, "2df3e992b4d9f4de279ba89bfd9d6a35ea10461aa898fad96765cf444930a1b5",
            FALLBACK, "83e1b811eca0fe2af3a758e1e78cf12fdc878dc7a676181c5cba3afc09144a07");
    private static final StackWalker WALKER = StackWalker.getInstance(StackWalker.Option.RETAIN_CLASS_REFERENCE);
    private final WorldBridge bridge;
    private final WorldDescriptor descriptor;
    private final ResourceState state;
    private final Set<String> attempted = ConcurrentHashMap.newKeySet(), accepted = ConcurrentHashMap.newKeySet();
    private final Map<Object, ResourceStore.Pack> routed = Collections.synchronizedMap(new WeakHashMap<>());
    private final Map<Object, ResourceStore.Pack> registered = Collections.synchronizedMap(new WeakHashMap<>());
    private final Map<Path, GuardedRead> retained = new ConcurrentHashMap<>();
    private final AtomicInteger busy = new AtomicInteger();
    private ResourceStore store;
    private ResourceSources sources;
    private DynamicResourceObservation dynamic;
    private volatile boolean enabled;
    private volatile String failure = "";
    private volatile long lastHealth;
    private volatile EffectiveResources lastSuccessful = EffectiveResources.UNAVAILABLE;
    private volatile DynamicResourceObservation.View lastDynamic;
    private record Provider(String kind, String digest) { }
    private static final Provider UNKNOWN = new Provider("unknown", null);
    private record Value(int provider, String sha256, int size) { }
    private record Row(String key, List<Value> stack, Value winner) { }
    private record ControlSelection(Object pack, Object supplier) { }

    /** The real, already constructed fallback graph for the one closing control key. */
    static final class ControlRoute {
        private final EffectiveResourceObservation owner;
        private final Object manager, namespaces, fallback, entries, packType;
        private final Class<?> entryType;
        private final List<ControlEntry> members;
        private final String namespace;
        private record ControlEntry(Object identity, Object pack, Object filter) { }
        private ControlRoute(EffectiveResourceObservation owner, Object manager, String key) throws Exception {
            this.owner = owner; this.manager = manager; namespace = key.substring(0, key.indexOf(':'));
            namespaces = field(manager, "namespacedManagers");
            if (namespaces == null || namespaces.getClass() != HashMap.class) throw invalid();
            fallback = ((Map<?, ?>) namespaces).get(namespace);
            ClassLoader loader = manager.getClass().getClassLoader();
            if (fallback == null || fallback.getClass() != owner.type(FALLBACK, loader)
                    || !namespace.equals(field(fallback, "namespace"))) throw invalid();
            packType = field(fallback, "type");
            if (!(packType instanceof Enum<?> type) || !type.name().equals("SERVER_DATA")
                    || !type.getClass().getName().equals("net.minecraft.server.packs.PackType")
                    || type.getClass().getClassLoader() != loader) throw invalid();
            entryType = owner.type(PACK_ENTRY, loader);
            entries = field(fallback, "fallbacks");
            if (entries == null || entries.getClass() != ArrayList.class || ((List<?>) entries).size() > EffectiveResources.MAX_PROVIDERS) throw invalid();
            List<ControlEntry> copied = new ArrayList<>();
            for (Object entry : (List<?>) entries) {
                if (entry == null || entry.getClass() != entryType) throw invalid();
                Object filter = field(entry, "filter");
                if (filter != null && !(filter instanceof Predicate<?>)) throw invalid();
                copied.add(new ControlEntry(entry, field(entry, "resources"), filter));
            }
            members = List.copyOf(copied);
            if (!valid()) throw invalid();
        }
        Object manager() { return manager; }
        boolean same(ControlRoute other) {
            if (other == null || owner != other.owner || manager != other.manager || namespaces != other.namespaces
                    || fallback != other.fallback || entries != other.entries || packType != other.packType
                    || entryType != other.entryType || members.size() != other.members.size()) return false;
            for (int i = 0; i < members.size(); i++) {
                ControlEntry left = members.get(i), right = other.members.get(i);
                if (left.identity() != right.identity() || left.pack() != right.pack() || left.filter() != right.filter()) return false;
            }
            return true;
        }
        boolean valid() {
            try {
                if (!owner.enabled || !owner.trusted(entryType) || field(manager, "namespacedManagers") != namespaces
                        || ((Map<?, ?>) namespaces).get(namespace) != fallback || field(fallback, "fallbacks") != entries
                        || field(fallback, "type") != packType || !namespace.equals(field(fallback, "namespace"))) return false;
                List<?> actual = (List<?>) entries;
                if (actual.size() != members.size()) return false;
                for (int i = 0; i < members.size(); i++) {
                    ControlEntry entry = members.get(i);
                    if (actual.get(i) != entry.identity() || field(entry.identity(), "resources") != entry.pack()
                            || field(entry.identity(), "filter") != entry.filter()) return false;
                }
                return true;
            } catch (Throwable ignored) { return false; }
        }
    }

    EffectiveResourceObservation(WorldBridge bridge, WorldDescriptor descriptor, ResourceState state) {
        this.bridge = bridge; this.descriptor = descriptor; this.state = state;
        enabled = descriptor.protocolVersion() >= 5;
        if (!enabled) return;
        try {
            if (Runtime.version().feature() != 21) throw invalid();
            for (Map.Entry<String, String> pin : PINS.entrySet()) {
                byte[] raw = pin.getKey().startsWith("net/minecraft/")
                        ? InputOriginObservation.firstEntry(descriptor.clientSearchOrder(), pin.getKey() + ".class")
                        : OriginGuard.entry(descriptor.producer(), pin.getKey() + ".class", 2 * 1024 * 1024);
                if (!WorldBridge.sha256(raw).equals(pin.getValue())) throw invalid();
            }
            sources = new ResourceSources(bridge, descriptor);
            store = new ResourceStore(descriptor.lease());
            dynamic = new DynamicResourceObservation(bridge, descriptor, state, store);
        } catch (Throwable ignored) { disable("startup-authority"); close(); }
    }

    boolean handles(String name) { return PINS.containsKey(name) || dynamic != null && dynamic.handles(name); }
    void loadedClasses(Class<?>[] classes) {
        if (!enabled) return;
        if (dynamic != null) dynamic.loadedClasses(classes);
        for (Class<?> type : classes) if (PINS.containsKey(type.getName().replace('.', '/')) && !trusted(type)) { disable("late-class"); return; }
    }
    byte[] transform(Module module, ClassLoader loader, String name, Class<?> redefined, ProtectionDomain domain, byte[] bytes) {
        if (!enabled) return null;
        if (dynamic != null && dynamic.handles(name)) return dynamic.transform(module, loader, name, redefined, domain, bytes);
        try {
            String hash = bytes == null ? "" : WorldBridge.sha256(bytes);
            if (redefined != null || !attempted.add(name) || !acceptsDefinition(name, hash) && !KubeClassIdentity.accepts(bridge, name, bytes)) throw invalid();
            bridge.acceptEffectiveResource(module, loader, name, domain);
            byte[] result = name.equals(EffectivePatcher.FILE_SUPPLIER) || name.equals(EffectivePatcher.PATH_SUPPLIER)
                    ? EffectivePatcher.rewrite(bytes, name)
                    : dynamic != null && dynamic.rewritesMinecraft(name) ? dynamic.rewriteMinecraft(name, bytes) : null;
            accepted.add(name); return result;
        } catch (Throwable ignored) { disable("definition-origin:" + name); return null; }
    }
    static boolean acceptsDefinition(String name, String hash) {
        return hash != null && (hash.equals(PINS.get(name)) || hash.equals(ACCESS_TRANSFORMED_PINS.get(name)));
    }
    boolean sourcesBound(String... hashes) { return enabled && sources != null && sources.guardDigests(hashes); }
    boolean archiveBound(Path archive, String hash) { return enabled && sources != null && sources.guardArchive(archive, hash); }
    DynamicResourceObservation dynamicObservation() { return enabled ? dynamic : null; }
    private boolean trusted(Class<?> type) {
        return type != null && accepted.contains(type.getName().replace('.', '/')) && bridge.acceptedResourceClass(type);
    }
    private boolean caller(Object supplier, int offset) {
        if (supplier == null || !trusted(supplier.getClass())) return false;
        String name = supplier.getClass().getName().replace('.', '/');
        if (!name.equals(EffectivePatcher.FILE_SUPPLIER) && !name.equals(EffectivePatcher.PATH_SUPPLIER)) return false;
        List<StackWalker.StackFrame> frames = WALKER.walk(stream -> stream.dropWhile(frame ->
                frame.getDeclaringClass() == EffectiveResourceObservation.class || frame.getDeclaringClass() == EffectiveHooks.class)
                .limit(1).toList());
        return frames.size() == 1 && frames.getFirst().getDeclaringClass() == supplier.getClass()
                && frames.getFirst().getMethodName().equals("openFull")
                && frames.getFirst().getDescriptor().equals(EffectivePatcher.DESCRIPTOR)
                && frames.getFirst().getByteCodeIndex() == offset;
    }

    Object route(Object original) {
        if (!enabled || !caller(original, 1)) return original;
        busy.incrementAndGet();
        try {
            Object content = field(original, "content");
            Path path = content instanceof File file && content.getClass() == File.class ? file.toPath()
                    : content instanceof Path value ? value : null;
            if (path == null || path.getFileSystem() != FileSystems.getDefault()) return original;
            path = path.toAbsolutePath().normalize();
            // Existing independent Paxi/runtime inputs keep their original identity.
            if (path.startsWith(descriptor.inputs())) return original;
            store.health(); sources.health();
            boolean directory = original.getClass().getName().replace('.', '/').equals(EffectivePatcher.PATH_SUPPLIER);
            ResourceStore.Pack copy = store.copy(path, directory);
            Object replacement = original.getClass().getConstructor(Path.class).newInstance(copy.path());
            if (routed.size() >= 4096) return original;
            routed.put(replacement, copy); return replacement;
        } catch (Throwable ignored) { return original; }
        finally { busy.decrementAndGet(); }
    }

    void opened(Object supplier, Object pack) {
        if (!enabled || !caller(supplier, 19) || pack == null) return;
        ResourceStore.Pack copy = routed.get(supplier);
        if (copy == null) return;
        try {
            if (registered.size() >= 4096 || !copied(pack, copy, true)) return;
            registered.put(pack, copy);
        } catch (Throwable ignored) { }
    }

    private boolean copied(Object pack, ResourceStore.Pack copy, boolean primary) throws Exception {
        if (pack == null || !trusted(pack.getClass())) return false;
        String name = pack.getClass().getName().replace('.', '/');
        if (name.equals(COMPOSITE)) {
            Object base = field(pack, "primaryPackResources"), raw = field(pack, "packResourcesStack");
            if (!(raw instanceof List<?> list) || list.isEmpty() || list.size() > 64 || list.getLast() != base || !copied(base, copy, true)) return false;
            for (Object child : list) if (!copied(child, copy, child == base)) return false;
            return true;
        }
        if (name.equals(FILE) && copy.kind().equals("copied-zip")) {
            Object shared = field(pack, "zipFileAccess"), prefix = field(pack, "prefix");
            return shared != null && trusted(shared.getClass()) && shared.getClass().getName().replace('.', '/').equals(SHARED)
                    && field(shared, "file") instanceof File file && file.getClass() == File.class && file.toPath().equals(copy.path())
                    && prefix instanceof String value && InputOriginObservation.validPrefix(value, primary);
        }
        if (name.equals(PATH) && copy.kind().equals("copied-directory")) {
            Object raw = field(pack, "root");
            if (!(raw instanceof Path root) || root.getFileSystem() != FileSystems.getDefault()) return false;
            return primary ? root.equals(copy.path()) : root.startsWith(copy.path()) && !root.equals(copy.path())
                    && InputOriginObservation.validPrefix(copy.path().relativize(root).toString().replace(File.separatorChar, '/'), false);
        }
        return false;
    }

    private String copiedIdentity(Object pack, ResourceStore.Pack copy) throws Exception {
        if (!copied(pack, copy, true)) throw invalid();
        if (!pack.getClass().getName().replace('.', '/').equals(COMPOSITE)) return copy.digest();
        List<?> stack = (List<?>) field(pack, "packResourcesStack");
        StringBuilder text = new StringBuilder("BlockHarborCopiedOverlay/1\n").append(copy.kind()).append(':').append(copy.digest()).append('\n');
        for (Object child : stack) {
            String prefix = child.getClass().getName().replace('.', '/').equals(FILE) ? (String) field(child, "prefix")
                    : copy.path().relativize((Path) field(child, "root")).toString().replace(File.separatorChar, '/');
            text.append(prefix).append('\n');
        }
        return WorldBridge.sha256(text.toString().getBytes(StandardCharsets.US_ASCII));
    }

    EffectiveResources capture(Object manager) {
        if (!enabled) return EffectiveResources.UNAVAILABLE;
        busy.incrementAndGet();
        try {
            store.health(); sources.health();
            if (manager == null || !manager.getClass().getName().replace('.', '/').equals(MANAGER)
                    || !trusted(manager.getClass()) || !bridge.selectedLoader(manager.getClass().getClassLoader())) throw invalid();
            Object raw = field(manager, "packs");
            if (!(raw instanceof List<?> packs) || packs.size() > EffectiveResources.MAX_PROVIDERS) throw invalid();
            DynamicResourceObservation.View view = dynamic.seal(manager);
            List<Provider> providers = new ArrayList<>(); IdentityHashMap<Object, Integer> ordinals = new IdentityHashMap<>();
            Set<Object> duplicates = Collections.newSetFromMap(new IdentityHashMap<>());
            for (int i = 0; i < packs.size(); i++) if (ordinals.put(packs.get(i), i) != null) duplicates.add(packs.get(i));
            int unknown = 0;
            for (Object pack : packs) {
                Provider provider = duplicates.contains(pack) ? UNKNOWN : provider(pack, 0, view);
                if (provider.equals(UNKNOWN)) unknown++;
                providers.add(provider);
            }
            List<Row> rows = unknown == 0 ? resources(manager, packs, ordinals, view) : List.of();
            int stacks = rows.stream().mapToInt(row -> row.stack().size()).sum();
            Set<String> references = new TreeSet<>();
            for (Row row : rows) {
                for (Value value : row.stack()) references.add(value.sha256());
                references.add(row.winner().sha256());
            }
            byte[] catalog = encode(providers, rows, store.catalogContents(references));
            String digest = store.catalog(catalog); store.health(); sources.health();
            if (!dynamic.validate(view)) throw invalid();
            EffectiveResources result = new EffectiveResources(unknown == 0 ? "observed" : "partial", digest,
                    rows.size(), stacks, providers.size(), unknown);
            if (!EffectiveResources.valid(result)) throw invalid();
            lastDynamic = view; lastSuccessful = result; return result;
        } catch (Throwable error) { failure = "capture:" + error.getClass().getSimpleName(); lastDynamic = null;
            lastSuccessful = EffectiveResources.UNAVAILABLE; return EffectiveResources.UNAVAILABLE; }
        finally { busy.decrementAndGet(); }
    }

    private Provider provider(Object pack, int depth, DynamicResourceObservation.View view) {
        if (pack == null || depth > 4) return UNKNOWN;
        if (dynamic.recognizes(pack)) {
            // A composite has a different Resource.source() identity; it is
            // not authorized merely because one child has retained reads.
            if (depth != 0) return UNKNOWN;
            String digest = dynamic.providerDigest(view, pack);
            if (digest == null || dynamic.keys(view, pack).stream().anyMatch(key -> !dynamic.canLookup(view, key) && !dynamic.controlKey(view, key))) return UNKNOWN;
            String kind = dynamic.providerKind(view, pack);
            return kind == null ? UNKNOWN : new Provider(kind, digest);
        }
        if (!trusted(pack.getClass())) return UNKNOWN;
        try {
            ResourceStore.Pack copied = registered.get(pack);
            if (copied != null) return new Provider(copied.kind(), copiedIdentity(pack, copied));
            String name = pack.getClass().getName().replace('.', '/');
            if (name.equals(EMPTY)) return new Provider("empty", WorldBridge.sha256("BlockHarborEmptyPack/1\n".getBytes(StandardCharsets.US_ASCII)));
            if (name.equals(VANILLA)) {
                List<Path> paths = new ArrayList<>();
                Object roots = field(pack, "rootPaths"), mapping = field(pack, "pathsForType");
                if (!(roots instanceof List<?> list) || !(mapping instanceof Map<?, ?> map)) return UNKNOWN;
                for (Object path : list) { if (!(path instanceof Path value)) return UNKNOWN; paths.add(value); }
                Object data = null;
                for (Map.Entry<?, ?> entry : map.entrySet()) if (entry.getKey() instanceof Enum<?> type && type.name().equals("SERVER_DATA")) data = entry.getValue();
                if (!(data instanceof List<?> content)) return UNKNOWN;
                for (Object path : content) { if (!(path instanceof Path value)) return UNKNOWN; paths.add(value); }
                return new Provider("vanilla", sources.paths(paths));
            }
            if (name.equals(PATH)) {
                Object root = field(pack, "root");
                if (!(root instanceof Path path)) return UNKNOWN;
                return new Provider("retained-archive", sources.paths(List.of(path)));
            }
            if (name.equals(FILE)) {
                Object shared = field(pack, "zipFileAccess"), prefix = field(pack, "prefix");
                if (shared == null || !trusted(shared.getClass()) || !shared.getClass().getName().replace('.', '/').equals(SHARED)
                        || !(prefix instanceof String text) || !text.isEmpty()) return UNKNOWN;
                Object value = field(shared, "file");
                if (!(value instanceof File file) || file.getClass() != File.class) return UNKNOWN;
                Path path = file.toPath(); Map<String, Object> input = bridge.retainedResource(path);
                if (!input.keySet().equals(Set.of("ordinal", "size", "sha256")) || !(input.get("sha256") instanceof String hash)
                        || !hash.matches("[0-9a-f]{64}") || !(input.get("size") instanceof Long size) || size <= 0 || size > ResourceStore.MAX_PACK) return UNKNOWN;
                GuardedRead guard = retained.get(path);
                if (guard == null) {
                    guard = WorldBridge.retainVerified(path, hash, size);
                    GuardedRead prior = retained.putIfAbsent(path, guard); if (prior != null) { guard.close(); guard = prior; }
                }
                guard.verifyRetainedHandle(); return new Provider("retained-global", hash);
            }
            if (name.equals(COMPOSITE)) {
                Object base = field(pack, "primaryPackResources"), raw = field(pack, "packResourcesStack");
                if (!(raw instanceof List<?> stack) || stack.isEmpty() || stack.size() > 64 || stack.getLast() != base) return UNKNOWN;
                Provider primary = provider(base, depth + 1, view);
                if (primary.equals(UNKNOWN)) return UNKNOWN;
                StringBuilder proof = new StringBuilder("BlockHarborCompositePack/1\n");
                for (Object child : stack) {
                    Provider next = child == base ? primary : providerLeafOverlay(child, base, primary, depth + 1, view);
                    if (next.equals(UNKNOWN)) return UNKNOWN;
                    proof.append(next.kind()).append(':').append(next.digest()).append('\n');
                }
                return new Provider(primary.kind(), WorldBridge.sha256(proof.toString().getBytes(StandardCharsets.US_ASCII)));
            }
        } catch (Throwable ignored) { return UNKNOWN; }
        return UNKNOWN;
    }

    private Provider providerLeafOverlay(Object child, Object base, Provider primary, int depth, DynamicResourceObservation.View view) throws Exception {
        if (child == null || !trusted(child.getClass())) return UNKNOWN;
        if (child.getClass().getName().replace('.', '/').equals(FILE) && base.getClass() == child.getClass()
                && field(child, "zipFileAccess") == field(base, "zipFileAccess") && field(child, "prefix") instanceof String prefix
                && InputOriginObservation.validPrefix(prefix, false)) {
            return new Provider(primary.kind(), WorldBridge.sha256((primary.digest() + ":" + prefix).getBytes(StandardCharsets.US_ASCII)));
        }
        return provider(child, depth, view);
    }

    private List<Row> resources(Object manager, List<?> packs, IdentityHashMap<Object, Integer> ordinals,
                                DynamicResourceObservation.View view) throws Exception {
        Class<?> type = manager.getClass(), resource = type(RESOURCE, type.getClassLoader()), location = type(LOCATION, type.getClassLoader());
        Class<?> fallback = type(FALLBACK, type.getClassLoader());
        Object namespaces = field(manager, "namespacedManagers");
        if (!(namespaces instanceof Map<?, ?> managers) || managers.size() > 4096) throw invalid();
        for (Object value : managers.values()) if (value == null || value.getClass() != fallback) throw invalid();
        Set<String> keys = new TreeSet<>();
        for (Object pack : packs) candidates(pack, keys, 0, view);
        for (String key : keys) if (!dynamic.canLookup(view, key) && !dynamic.controlKey(view, key)) throw invalid();
        // These lookups only verify the real pack stack and winner. Their
        // transient Resource objects are not consumer reads and must not grow
        // the retained dynamic bindings on every catalog snapshot.
        DynamicResourceObservation.CatalogLookup catalogLookup = dynamic.catalogLookup(manager);
        try {
            Method makeLocation = location.getMethod("fromNamespaceAndPath", String.class, String.class);
            Method stackLookup = type.getMethod("getResourceStack", location);
            Map<String, Map.Entry<?, ?>> ordered = new TreeMap<>();
            Map<String, Row> controlRows = new TreeMap<>();
            for (String key : keys) {
                int colon = key.indexOf(':');
                Object actual = makeLocation.invoke(null, key.substring(0, colon), key.substring(colon + 1));
                if (dynamic.controlKey(view, key)) {
                    ControlRoute route = new ControlRoute(this, manager, key);
                    dynamic.controlRoute(view, route);
                    Row projected = controlResources(route, actual, resource, ordinals, view, key);
                    if (projected != null) controlRows.put(key, projected);
                    continue;
                }
                Object stack = stackLookup.invoke(manager, actual);
                if (!(stack instanceof List<?> values)) throw invalid();
                if (!values.isEmpty()) ordered.put(key, Map.entry(actual, values));
            }
            Map<String, Row> result = new TreeMap<>(controlRows);
            int count = controlRows.values().stream().mapToInt(row -> row.stack().size()).sum();
            Method lookup = type.getMethod("getResource", location);
            for (Map.Entry<String, Map.Entry<?, ?>> item : ordered.entrySet()) {
                Object rawStack = item.getValue().getValue();
                if (!(rawStack instanceof List<?> stack) || stack.isEmpty() || (count += stack.size()) > EffectiveResources.MAX_STACKS) throw invalid();
                List<Value> values = new ArrayList<>();
                for (Object member : stack) values.add(value(member, resource, ordinals, view, item.getKey()));
                Object winner = lookup.invoke(manager, item.getValue().getKey());
                if (!(winner instanceof Optional<?> optional) || optional.isEmpty()) throw invalid();
                Value selected = value(optional.get(), resource, ordinals, view, item.getKey());
                result.put(item.getKey(), new Row(item.getKey(), List.copyOf(values), selected));
            }
            return List.copyOf(result.values());
        } finally {
            catalogLookup.close();
        }
    }

    private Row controlResources(ControlRoute route, Object location, Class<?> resource, IdentityHashMap<Object, Integer> ordinals,
                                 DynamicResourceObservation.View view, String key) throws Exception {
        Method filtered = route.entryType.getDeclaredMethod("isFiltered", location.getClass());
        if (!filtered.trySetAccessible()) throw invalid();
        int colon = key.indexOf(':');
        Object metadata = location.getClass().getMethod("fromNamespaceAndPath", String.class, String.class)
                .invoke(null, key.substring(0, colon), key.substring(colon + 1) + ".mcmeta");
        List<ControlSelection> descending = new ArrayList<>();
        // Match the exact pinned fallback: a pack supplies its own resource
        // before its filter hides lower entries, and the final stack reverses.
        for (int i = route.members.size() - 1; i >= 0; i--) {
            ControlRoute.ControlEntry entry = route.members.get(i);
            ControlSelection selected = controlSelection(entry.pack(), route.packType, location, ordinals, view, key);
            if (selected != null) descending.add(selected);
            if (Boolean.TRUE.equals(filtered.invoke(entry.identity(), location))) break;
            // Metadata is not a catalog byte stream, but the original stack
            // lookup also invokes this predicate. Preserve that call boundary.
            filtered.invoke(entry.identity(), metadata);
        }
        Collections.reverse(descending);
        List<Value> values = new ArrayList<>();
        for (ControlSelection selected : descending) values.add(controlValue(selected, resource, ordinals, view, key));
        ControlSelection winner = null;
        for (int i = route.members.size() - 1; i >= 0; i--) {
            ControlRoute.ControlEntry entry = route.members.get(i);
            winner = controlSelection(entry.pack(), route.packType, location, ordinals, view, key);
            if (winner != null || Boolean.TRUE.equals(filtered.invoke(entry.identity(), location))) break;
        }
        Value selected = winner == null ? null : controlValue(winner, resource, ordinals, view, key);
        if (!route.valid()) { dynamic.rejectManager(route.manager()); throw invalid(); }
        if (values.isEmpty()) { if (selected != null) throw invalid(); return null; }
        if (selected == null || !selected.equals(values.getLast())) throw invalid();
        return new Row(key, List.copyOf(values), selected);
    }
    private ControlSelection controlSelection(Object pack, Object packType, Object location,
                                              IdentityHashMap<Object, Integer> ordinals, DynamicResourceObservation.View view, String key) throws Exception {
        if (pack == null) return null;
        if (!ordinals.containsKey(pack)) throw invalid();
        if (dynamic.recognizes(pack)) {
            if (!dynamic.keys(view, pack).contains(key)) return null;
            return new ControlSelection(pack, null);
        }
        if (!trusted(pack.getClass())) throw invalid();
        Object supplier = pack.getClass().getMethod("getResource", packType.getClass(), location.getClass()).invoke(pack, packType, location);
        return supplier == null ? null : new ControlSelection(pack, supplier);
    }
    private Value controlValue(ControlSelection selected, Class<?> resource, IdentityHashMap<Object, Integer> ordinals,
                               DynamicResourceObservation.View view, String key) throws Exception {
        if (selected.supplier() == null) {
            ResourceStore.Blob blob = dynamic.value(view, selected.pack(), key);
            return new Value(ordinals.get(selected.pack()), blob.sha256(), blob.size());
        }
        ClassLoader loader = resource.getClassLoader();
        Class<?> packInterface = Class.forName("net.minecraft.server.packs.PackResources", false, loader);
        Class<?> ioSupplier = Class.forName("net.minecraft.server.packs.resources.IoSupplier", false, loader);
        Object actual = resource.getConstructor(packInterface, ioSupplier).newInstance(selected.pack(), selected.supplier());
        return value(actual, resource, ordinals, view, key);
    }

    static void candidate(Set<String> result, String relative) {
        int slash = relative.indexOf('/');
        if (slash < 0) return;
        if (slash == 0 || slash == relative.length() - 1) throw invalid();
        String key = relative.substring(0, slash) + ":" + relative.substring(slash + 1);
        if (!key.matches("[a-z0-9_.-]+:[a-z0-9_./-]+")) return;
        if (key.length() > 1024) throw invalid();
        // ResourceLocation accepts dots/repeated separators. Exact pack/manager
        // lookup decides availability; do not silently discard a valid ZIP key.
        result.add(key); if (result.size() > EffectiveResources.MAX_RESOURCES) throw invalid();
    }

    private void candidates(Object pack, Set<String> result, int depth, DynamicResourceObservation.View view) throws Exception {
        if (pack == null || depth > 4) throw invalid();
        if (dynamic.recognizes(pack)) {
            if (depth != 0) throw invalid();
            for (String key : dynamic.keys(view, pack)) {
                if (key.length() > 1024 || !key.matches("[a-z0-9_.-]+:[a-z0-9_./-]+")) throw invalid();
                result.add(key);
                if (result.size() > EffectiveResources.MAX_RESOURCES) throw invalid();
            }
            return;
        }
        if (!trusted(pack.getClass())) throw invalid();
        String name = pack.getClass().getName().replace('.', '/');
        if (name.equals(EMPTY)) return;
        if (name.equals(COMPOSITE)) {
            Object raw = field(pack, "packResourcesStack");
            if (!(raw instanceof List<?> stack) || stack.isEmpty() || stack.size() > 64) throw invalid();
            for (Object child : stack) candidates(child, result, depth + 1, view);
            return;
        }
        if (name.equals(FILE)) {
            Object shared = field(pack, "zipFileAccess");
            if (shared == null || !trusted(shared.getClass()) || !(field(shared, "file") instanceof File file)
                    || !(field(pack, "prefix") instanceof String prefix)) throw invalid();
            String base = prefix.isEmpty() ? "data/" : prefix + "/data/";
            try (ZipFile zip = new ZipFile(file)) {
                var entries = zip.entries(); int count = 0;
                while (entries.hasMoreElements()) {
                    var entry = entries.nextElement();
                    if (++count > EffectiveResources.MAX_STACKS) throw invalid();
                    if (!entry.isDirectory() && entry.getName().startsWith(base)) candidate(result, entry.getName().substring(base.length()));
                }
            }
            return;
        }
        if (name.equals(PATH)) {
            Object raw = field(pack, "root"); if (!(raw instanceof Path root)) throw invalid();
            candidates(root.resolve("data"), result); return;
        }
        if (name.equals(VANILLA)) {
            Object raw = field(pack, "pathsForType"); if (!(raw instanceof Map<?, ?> map)) throw invalid();
            for (Map.Entry<?, ?> entry : map.entrySet()) if (entry.getKey() instanceof Enum<?> type && type.name().equals("SERVER_DATA")) {
                if (!(entry.getValue() instanceof List<?> roots) || roots.size() > 64) throw invalid();
                for (Object root : roots) { if (!(root instanceof Path path)) throw invalid(); candidates(path, result); }
            }
            return;
        }
        throw invalid();
    }

    private static void candidates(Path root, Set<String> result) throws Exception {
        if (!Files.exists(root, LinkOption.NOFOLLOW_LINKS)) return;
        if (!Files.isDirectory(root, LinkOption.NOFOLLOW_LINKS)) throw invalid();
        try (Stream<Path> paths = Files.walk(root, 64)) {
            var iterator = paths.iterator(); int count = 0;
            while (iterator.hasNext()) {
                Path file = iterator.next(); if (++count > ResourceStore.MAX_FILES) throw invalid();
                if (Files.isSymbolicLink(file)) throw invalid();
                if (Files.isDirectory(file, LinkOption.NOFOLLOW_LINKS)) continue;
                if (!Files.isRegularFile(file, LinkOption.NOFOLLOW_LINKS)) throw invalid();
                candidate(result, root.relativize(file).toString().replace(File.separatorChar, '/'));
            }
        }
    }

    private Value value(Object value, Class<?> resource, IdentityHashMap<Object, Integer> ordinals,
                        DynamicResourceObservation.View view, String key) throws Exception {
        if (value == null || value.getClass() != resource) throw invalid();
        Object source = resource.getMethod("source").invoke(value); Integer ordinal = ordinals.get(source);
        if (ordinal == null) throw invalid();
        if (dynamic.recognizes(source)) {
            ResourceStore.Blob blob = dynamic.value(view, source, key);
            return new Value(ordinal, blob.sha256(), blob.size());
        }
        Object opened = resource.getMethod("open").invoke(value);
        if (!(opened instanceof InputStream input)) throw invalid();
        ResourceStore.Blob blob;
        try (input) { blob = store.blob(input); }
        return new Value(ordinal, blob.sha256(), blob.size());
    }

    private static byte[] encode(List<Provider> providers, List<Row> rows, ResourceStore.CatalogContents contents) {
        StringBuilder json = new StringBuilder("{\"blobs\":[");
        for (int i = 0; i < contents.blobs().size(); i++) {
            if (i != 0) json.append(','); ResourceStore.BlobLocation value = contents.blobs().get(i);
            json.append("{\"containerSha256\":\"").append(value.containerSha256()).append("\",\"offset\":").append(value.offset())
                    .append(",\"sha256\":\"").append(value.sha256()).append("\",\"size\":").append(value.size()).append('}');
            if (json.length() > EffectiveResources.MAX_CATALOG_BYTES) throw invalid();
        }
        json.append("],\"containers\":[");
        for (int i = 0; i < contents.containers().size(); i++) {
            if (i != 0) json.append(','); ResourceStore.Container value = contents.containers().get(i);
            json.append("{\"sha256\":\"").append(value.sha256()).append("\",\"size\":").append(value.size()).append('}');
            if (json.length() > EffectiveResources.MAX_CATALOG_BYTES) throw invalid();
        }
        json.append("],\"format\":\"").append(EffectiveResources.FORMAT).append("\",\"policy\":\"")
                .append(EffectiveResources.POLICY).append("\",\"providers\":[");
        for (int i = 0; i < providers.size(); i++) {
            if (i != 0) json.append(','); Provider provider = providers.get(i);
            json.append("{\"digest\":").append(provider.digest() == null ? "null" : "\"" + provider.digest() + "\"")
                    .append(",\"kind\":\"").append(provider.kind()).append("\"}");
        }
        json.append("],\"resources\":[");
        for (int i = 0; i < rows.size(); i++) {
            if (i != 0) json.append(','); Row row = rows.get(i);
            json.append("{\"key\":\"").append(row.key()).append("\",\"stack\":[");
            for (int j = 0; j < row.stack().size(); j++) { if (j != 0) json.append(','); valueJson(json, row.stack().get(j)); }
            json.append("],\"winner\":"); valueJson(json, row.winner()); json.append('}');
            if (json.length() > EffectiveResources.MAX_CATALOG_BYTES) throw invalid();
        }
        return json.append("]}\n").toString().getBytes(StandardCharsets.US_ASCII);
    }
    private static void valueJson(StringBuilder json, Value value) {
        json.append("{\"provider\":").append(value.provider()).append(",\"sha256\":\"").append(value.sha256())
                .append("\",\"size\":").append(value.size()).append('}');
    }
    private Class<?> type(String name, ClassLoader loader) throws Exception {
        Class<?> result = Class.forName(name.replace('/', '.'), false, loader);
        if (!trusted(result)) throw invalid(); return result;
    }
    private static Object field(Object target, String name) throws Exception {
        Field member = target.getClass().getDeclaredField(name);
        if (Modifier.isStatic(member.getModifiers()) || !member.trySetAccessible()) throw invalid(); return member.get(target);
    }

    void health() {
        long now = System.nanoTime();
        if (!enabled || busy.get() != 0 || now - lastHealth < ReportWriter.HEARTBEAT_NANOS) return;
        lastHealth = now;
        try {
            if (dynamic != null) {
                DynamicResourceObservation.View view = lastDynamic;
                if (view == null) dynamic.health();
                else if (!dynamic.validate(view)) lastSuccessful = EffectiveResources.UNAVAILABLE;
            }
            store.health(); sources.health();
            for (GuardedRead guard : retained.values()) guard.verifyRetainedHandle();
        } catch (Throwable ignored) { disable("retained-input-changed"); }
    }
    void disable(String reason) {
        enabled = false; failure = reason; lastDynamic = null; lastSuccessful = EffectiveResources.UNAVAILABLE;
        state.effectiveUnavailable();
    }
    Map<String, Object> diagnostics() {
        Map<String, Object> result = new java.util.LinkedHashMap<>(Map.of("effectiveResourcesEnabled", enabled,
                "effectiveResourceFailure", failure, "lastCapturedEffectiveResources", lastSuccessful.diagnostic()));
        if (dynamic != null) result.putAll(dynamic.diagnostics());
        return Collections.unmodifiableMap(result);
    }
    @Override public void close() {
        if (dynamic != null) dynamic.close();
        if (store != null) store.close(); if (sources != null) sources.close();
        for (GuardedRead guard : retained.values()) try { guard.close(); } catch (Exception ignored) { }
    }
    private static IllegalStateException invalid() { return new IllegalStateException("Effective resource observation unavailable"); }
}
