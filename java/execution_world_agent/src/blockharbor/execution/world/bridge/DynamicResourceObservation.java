package blockharbor.execution.world.bridge;

import java.io.ByteArrayInputStream;
import java.io.InputStream;
import java.lang.ref.ReferenceQueue;
import java.lang.ref.WeakReference;
import java.lang.reflect.Field;
import java.lang.reflect.Modifier;
import java.nio.charset.StandardCharsets;
import java.nio.file.FileSystems;
import java.nio.file.Path;
import java.nio.file.attribute.BasicFileAttributes;
import java.security.ProtectionDomain;
import java.util.ArrayList;
import java.util.Collections;
import java.util.IdentityHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.TreeMap;
import java.util.TreeSet;
import java.util.concurrent.ConcurrentHashMap;

/**
 * Actual lazy reads, not a second invocation of a generator. Game identities
 * never enter hash/equals based collections. No consumer runs under our lock.
 */
final class DynamicResourceObservation implements AutoCloseable {
    static final String KUBE = KubeClassIdentity.KUBE;
    static final String CONTROL_KEY = "kubejs:__internal.reload";
    static final String GUAVA = "bc65dea7cfd9e4dacf8419d8af0e741655857d27885bb35d943d7187fc3a8fce";
    static final Map<String, String> PINS = Map.of(
            DynamicResourcePatcher.DATA, "adc363c4fe75f97e3629b4501792c5eff8178cdce6b3171bbcba19d9b72edd0f",
            DynamicResourcePatcher.VIRTUAL, "1cc525f997ad71bbb2f243a929c7a96c6d64fe3dd6b7c1408e274954fcdf6654",
            DynamicResourcePatcher.VIRTUAL_DATA, "fc1d4dc24579c16af0fc32161970effdbea6947db379f837f39293dd914b4f12",
            DynamicResourcePatcher.FILE, "f25e20209fa922b10d363592251448ec4ba6000cbe5ae9f4bc6306f78ed0cc9f",
            DynamicResourcePatcher.LAZY, "c5fdc45ab7856fcc6b05586c83fb5f81957d5f8afdaf1136679f207c3961a45c");
    private static final String LISTS = "com/google/common/collect/Lists";
    private static final String REVERSE = LISTS + "$ReverseList", RANDOM_REVERSE = LISTS + "$RandomAccessReverseList";
    private static final Map<String, String> CARRIERS = Map.of(
            LISTS, "38ec7634664f847cc847431a4bc82d3a81cfd8e555e98c5abe137765ea593a75",
            REVERSE, "2fe55e018e1c4364ec035e30871a0cc73f8fc97e747bfdb9fe8c1aa2d49178c5",
            RANDOM_REVERSE, "17f841c5377bb83f5f2e57dc9860c1741602391fc4bdbbbf6fe6757b6251d6fa",
            REVERSE + "$1", "dcf9a24e92f1f4d0c889d0097d50131fe6876f2a9a5029d2e2ff56ceac043e80");
    private static final String RESOURCE = DynamicResourcePatcher.RESOURCE;
    private static final String MANAGER = DynamicResourcePatcher.MANAGER;
    private static final String LOCATION = "net/minecraft/resources/ResourceLocation";
    private static final int MAX_MANAGERS = 128, MAX_PACKS = 4096;
    private static final StackWalker WALKER = StackWalker.getInstance(StackWalker.Option.RETAIN_CLASS_REFERENCE);
    private final WorldBridge bridge;
    private final ResourceState state;
    private final ResourceStore store;
    private final Object lock = new Object();
    private final Set<String> attempted = ConcurrentHashMap.newKeySet(), rewritten = ConcurrentHashMap.newKeySet();
    private final Map<String, Proof> accepted = new ConcurrentHashMap<>();
    private final IdentityHashMap<Object, Pack> packs = new IdentityHashMap<>();
    private final IdentityHashMap<Object, Manager> managers = new IdentityHashMap<>();
    private final List<Tombstone> tombstones = new ArrayList<>();
    private final IdentityHashMap<Object, Binding> bindings = new IdentityHashMap<>();
    private final IdentityHashMap<byte[], SourceArray> arrays = new IdentityHashMap<>();
    private final ReferenceQueue<byte[]> collectedCopies = new ReferenceQueue<>();
    private final Set<Copy> copies = Collections.newSetFromMap(new IdentityHashMap<>());
    private final Set<Object> pendingRevocations = Collections.newSetFromMap(new IdentityHashMap<>());
    private final ThreadLocal<Read> reading = new ThreadLocal<>();
    private final ThreadLocal<CatalogLookup> catalogLooking = new ThreadLocal<>();
    private volatile boolean enabled;
    private volatile String failure = "";
    private volatile Control control;
    private ControlSeed controlSeed;
    private long reads, revocations, originalBytes, copyBytes, reservedOriginalBytes;
    private long controlOriginalReads, fileOriginalReads;
    private long fullInventoryScans, arrayPruneScans, inventoryEntryComparisons;
    private boolean arraysDirty;
    private int reservedCopies;

    private record Proof(Module module, ClassLoader loader, String source) { }
    private record ControlSeed(Thread thread, Object lazy, Object factory) { }
    private record Control(Object data, Object lazy, Object factory, ResourceStore.Blob blob) { }
    private static final class Pack {
        Object identity;
        final Set<Manager> managers = Collections.newSetFromMap(new IdentityHashMap<>());
        Object map;
        Map<String, Object> members;
        Inventory inventory;
        String control;
        long revision = 1;
        int busy;
        boolean malformed;
        Pack(Object identity) { this.identity = identity; }
    }
    private static final class Manager {
        Object identity;
        List<Object> packList;
        final IdentityHashMap<Pack, Map<String, Capture>> captures = new IdentityHashMap<>();
        long version = 1;
        boolean revoked, sealed;
        View view;
        EffectiveResourceObservation.ControlRoute controlRoute;
        Manager(Object identity, List<Object> packList) { this.identity = identity; this.packList = packList; }
    }
    private static final class Tombstone {
        final WeakReference<Object> identity;
        final Manager manager;
        Tombstone(Object identity, Manager manager) { this.identity = new WeakReference<>(identity); this.manager = manager; }
    }
    private static final class Inventory {
        final Object map;
        final Object pathsIdentity, namespacesIdentity;
        final Map<String, Object> members;
        final Map<String, Object> paths;
        final Set<String> namespaces;
        final String control;
        final boolean coherent;
        Inventory(Object map, Map<String, Object> members, String control, Object pathsIdentity, Map<String, Object> paths,
                  Object namespacesIdentity, Set<String> namespaces, boolean coherent) {
            this.map = map; this.members = members; this.control = control; this.pathsIdentity = pathsIdentity;
            this.paths = paths; this.namespacesIdentity = namespacesIdentity; this.namespaces = namespaces; this.coherent = coherent;
        }
    }
    private static final Inventory MALFORMED = new Inventory(null, Map.of(), null, null, Map.of(), null, Set.of(), false);
    private record Check(Pack pack, Object identity, Inventory inventory, long revision) { }
    private static final class SourceArray {
        final byte[] original;
        final String digest;
        final Set<Manager> owners = Collections.newSetFromMap(new IdentityHashMap<>());
        SourceArray(byte[] original, String digest) { this.original = original; this.digest = digest; }
    }
    private static final class Copy extends WeakReference<byte[]> {
        final int size;
        Copy(byte[] value, ReferenceQueue<byte[]> queue) { super(value, queue); size = value.length; }
    }
    private static final class Binding {
        final Manager manager;
        final Pack pack;
        final String key;
        final Object data;
        final long revision;
        Binding(Manager manager, Pack pack, String key, Object data) {
            this.manager = manager; this.pack = pack; this.key = key; this.data = data; revision = pack.revision;
        }
    }
    private static final class FileRead {
        final Path path;
        final BasicFileAttributes attributes;
        final String digest;
        final int size;
        FileRead(Path path, BasicFileAttributes attributes, String digest, int size) {
            this.path = path; this.attributes = attributes; this.digest = digest; this.size = size;
        }
    }
    private static final class Capture {
        final Object data;
        final ResourceStore.Blob blob;
        final FileRead file;
        Capture(Object data, ResourceStore.Blob blob, FileRead file) { this.data = data; this.blob = blob; this.file = file; }
    }
    static final class Read {
        final DynamicResourceObservation owner;
        final Thread thread;
        final Read previous;
        final Binding binding;
        ByteArrayInputStream stream;
        byte[] bytes;
        FileRead file;
        boolean rejected, ended;
        Read(DynamicResourceObservation owner, Read previous, Binding binding) {
            this.owner = owner; thread = Thread.currentThread(); this.previous = previous; this.binding = binding;
        }
    }
    static final class Mutation {
        final DynamicResourceObservation owner;
        final Thread thread;
        final Pack pack;
        final Class<?> declaring;
        final String method, descriptor;
        boolean ended;
        Mutation(DynamicResourceObservation owner, Pack pack, StackWalker.StackFrame frame) {
            this.owner = owner; thread = Thread.currentThread(); this.pack = pack;
            declaring = frame.getDeclaringClass(); method = frame.getMethodName(); descriptor = frame.getDescriptor();
        }
    }
    static final class CatalogLookup implements AutoCloseable {
        private final DynamicResourceObservation owner;
        private final Thread thread;
        private final Object manager;
        private final CatalogLookup previous;
        private boolean ended;
        private CatalogLookup(DynamicResourceObservation owner, Object manager, CatalogLookup previous) {
            this.owner = owner; thread = Thread.currentThread(); this.manager = manager; this.previous = previous;
        }
        @Override public void close() {
            if (thread != Thread.currentThread() || ended || owner.catalogLooking.get() != this) throw invalid();
            ended = true;
            if (previous == null) owner.catalogLooking.remove(); else owner.catalogLooking.set(previous);
        }
    }
    private static final class Provider {
        final Pack pack;
        final long revision;
        final Object map;
        final Map<String, Object> members;
        final Map<String, ResourceStore.Blob> values;
        final String digest, control, kind;
        Provider(Pack pack, Map<String, ResourceStore.Blob> values, String digest, String kind) {
            this.pack = pack; revision = pack.revision; map = pack.map;
            members = pack.members == null ? Map.of() : pack.members; control = pack.control;
            this.values = Collections.unmodifiableMap(new TreeMap<>(values)); this.digest = digest; this.kind = kind;
        }
    }
    static final class View {
        private final Manager manager;
        private final long version;
        private final IdentityHashMap<Object, Provider> providers;
        private final Set<String> controls;
        private View(Manager manager, IdentityHashMap<Object, Provider> providers) {
            this.manager = manager; version = manager.version; this.providers = providers;
            Set<String> controls = new java.util.HashSet<>();
            for (Provider provider : providers.values()) if (provider.control != null) controls.add(provider.control);
            this.controls = Set.copyOf(controls);
        }
    }

    DynamicResourceObservation(WorldBridge bridge, WorldDescriptor descriptor, ResourceState state, ResourceStore store) {
        this.bridge = bridge; this.state = state; this.store = store; enabled = descriptor.protocolVersion() >= 5;
    }
    boolean handles(String name) { return PINS.containsKey(name) || CARRIERS.containsKey(name); }
    boolean rewritesMinecraft(String name) { return name.equals(RESOURCE) || name.equals(MANAGER); }

    byte[] transform(Module module, ClassLoader loader, String name, Class<?> redefined, ProtectionDomain domain, byte[] bytes) {
        if (!enabled || !handles(name)) return null;
        try {
            boolean carrier = CARRIERS.containsKey(name);
            String pin = carrier ? CARRIERS.get(name) : PINS.get(name);
            if (redefined != null || !attempted.add(name) || bytes == null || !pin.equals(WorldBridge.sha256(bytes))) throw invalid();
            Path origin;
            try {
                origin = carrier ? bridge.acceptDynamicCarrier(module, loader, name, domain, GUAVA)
                        : bridge.acceptDynamicResource(module, loader, name, domain, KUBE);
            } catch (Throwable error) { disable((carrier ? "carrier-origin:" : "definition-origin:") + name); return null; }
            if (!pin.equals(WorldBridge.sha256(OriginGuard.entry(origin, name + ".class", 2 * 1024 * 1024)))) throw invalid();
            byte[] result = carrier || name.equals(DynamicResourcePatcher.VIRTUAL_DATA) || name.equals(DynamicResourcePatcher.LAZY)
                    ? null : DynamicResourcePatcher.rewrite(bytes, name);
            accepted.put(name, new Proof(module, loader, source(domain))); return result;
        } catch (Throwable error) { disable("definition:" + name); return null; }
    }
    byte[] rewriteMinecraft(String name, byte[] bytes) {
        if (!enabled || !rewritesMinecraft(name)) return null;
        try {
            if (!rewritten.add(name)) throw invalid();
            return DynamicResourcePatcher.rewrite(bytes, name);
        } catch (Throwable error) { disable("minecraft-definition:" + name); return null; }
    }
    void loadedClasses(Class<?>[] classes) {
        if (!enabled) return;
        for (Class<?> type : classes) if (handles(internal(type)) && !trusted(type)) { disable("late-class:" + internal(type)); return; }
    }
    private boolean trusted(Class<?> type) {
        if (type == null) return false;
        String name = internal(type);
        if (name.equals(RESOURCE) || name.equals(MANAGER) || name.equals(LOCATION)) {
            return bridge.acceptedResourceClass(type) && (!rewritesMinecraft(name) || rewritten.contains(name));
        }
        Proof proof = accepted.get(name);
        try {
            return proof != null && proof.module() == type.getModule() && proof.loader() == type.getClassLoader()
                    && proof.source().equals(source(type.getProtectionDomain())) && bridge.acceptedResourceClass(type);
        } catch (Throwable ignored) { return false; }
    }
    boolean recognizes(Object pack) {
        if (!enabled || pack == null || !trusted(pack.getClass())) return false;
        String name = internal(pack.getClass());
        if (!name.equals(DynamicResourcePatcher.VIRTUAL_DATA) && !name.equals(DynamicResourcePatcher.FILE)) return false;
        try {
            Object type = field(pack, "packType");
            return type instanceof Enum<?> value && value.name().equals("SERVER_DATA")
                    && type.getClass().getName().equals("net.minecraft.server.packs.PackType")
                    && type.getClass().getClassLoader() == pack.getClass().getClassLoader();
        } catch (Throwable ignored) { return false; }
    }
    private StackWalker.StackFrame caller(String name, String method, String descriptor, int... offsets) {
        StackWalker.StackFrame frame = WALKER.walk(stream -> stream.dropWhile(value ->
                value.getDeclaringClass() == DynamicResourceObservation.class
                        || value.getDeclaringClass() == DynamicResourceHooks.class).findFirst().orElse(null));
        if (frame == null || !internal(frame.getDeclaringClass()).equals(name) || !frame.getMethodName().equals(method)
                || !frame.getDescriptor().equals(descriptor) || !trusted(frame.getDeclaringClass())) return null;
        for (int offset : offsets) if (offset == frame.getByteCodeIndex()) return frame;
        return null;
    }
    CatalogLookup catalogLookup(Object manager) {
        StackWalker.StackFrame frame = WALKER.walk(stream -> stream.dropWhile(value ->
                value.getDeclaringClass() == DynamicResourceObservation.class).findFirst().orElse(null));
        if (frame == null || frame.getDeclaringClass() != EffectiveResourceObservation.class
                || !frame.getMethodName().equals("resources") || !typed(manager, MANAGER)) throw invalid();
        CatalogLookup scope = new CatalogLookup(this, manager, catalogLooking.get());
        catalogLooking.set(scope); return scope;
    }

    void controlLazy(Object lazy) throws Exception {
        if (!enabled || caller(DynamicResourcePatcher.DATA, "<clinit>", "()V", 18) == null) return;
        if (!typed(lazy, DynamicResourcePatcher.LAZY)) throw invalid();
        Object factory = field(lazy, "factory");
        if (factory == null || !factory.getClass().isHidden() || !trusted(factory.getClass().getNestHost())
                || !internal(factory.getClass().getNestHost()).equals(DynamicResourcePatcher.DATA)
                || !Long.valueOf(0).equals(field(lazy, "expiresAfter")) || !Long.valueOf(0).equals(field(lazy, "expires"))
                || !Boolean.FALSE.equals(field(lazy, "cached")) || field(lazy, "value") != null) throw invalid();
        synchronized (lock) {
            if (controlSeed != null || control != null) throw invalid();
            controlSeed = new ControlSeed(Thread.currentThread(), lazy, factory);
        }
    }
    void control(Object data) throws Exception {
        if (!enabled || caller(DynamicResourcePatcher.DATA, "<clinit>", "()V", 73) == null) return;
        ControlSeed seed;
        synchronized (lock) { seed = controlSeed; }
        if (seed == null || seed.thread() != Thread.currentThread() || !typed(data, DynamicResourcePatcher.DATA)
                || field(data, "data") != seed.lazy() || !CONTROL_KEY.equals(key(field(data, "id")))) throw invalid();
        // The exact original initializer and Lazy.of have already constructed
        // this object. Its pinned lambda$static$0 is new byte[0]; do not call it.
        Control proof = new Control(data, seed.lazy(), seed.factory(), store.blob(new ByteArrayInputStream(new byte[0])));
        if (!controlStable(proof)) throw invalid();
        synchronized (lock) {
            if (controlSeed != seed || control != null) throw invalid();
            control = proof; controlSeed = null;
        }
    }
    private boolean controlStable(Control proof) throws Exception {
        if (proof == null || !typed(proof.data(), DynamicResourcePatcher.DATA) || !typed(proof.lazy(), DynamicResourcePatcher.LAZY)
                || field(proof.data(), "data") != proof.lazy() || field(proof.lazy(), "factory") != proof.factory()
                || !CONTROL_KEY.equals(key(field(proof.data(), "id")))
                || !Long.valueOf(0).equals(field(proof.lazy(), "expiresAfter")) || !Long.valueOf(0).equals(field(proof.lazy(), "expires"))) return false;
        Field marker = proof.data().getClass().getDeclaredField("INTERNAL_RELOAD");
        if (!Modifier.isStatic(marker.getModifiers()) || !marker.trySetAccessible() || marker.get(null) != proof.data()) return false;
        Object cached = field(proof.lazy(), "cached"), value = field(proof.lazy(), "value");
        return Boolean.FALSE.equals(cached) && value == null
                || Boolean.TRUE.equals(cached) && value instanceof byte[] bytes && bytes.length == 0;
    }

    void owned(Object pack, Object type, Object location, Object data) throws Exception {
        if (!enabled || pack == null) return;
        String parent = internal(pack.getClass()).equals(DynamicResourcePatcher.VIRTUAL_DATA)
                ? DynamicResourcePatcher.VIRTUAL : DynamicResourcePatcher.FILE;
        if (caller(parent, "getResource", DynamicResourcePatcher.PACK_LOOKUP, 11) == null || !recognizes(pack)) return;
        if (!(type instanceof Enum<?> value) || !value.name().equals("SERVER_DATA")) return;
        Check check = check(pack);
        if (check == null) return;
        if (!steady(check, key(location), location, data)) rejectCheck(check);
    }
    void ownedMap(Object pack, Object map) throws Exception {
        if (!enabled || caller(DynamicResourcePatcher.FILE, "getGenerated", "()Ljava/util/Map;", 7) == null || !recognizes(pack)) return;
        Check check = check(pack);
        if (check == null) return;
        if (check.inventory == null || check.inventory.map != map || !steady(check, null, null, null)) rejectCheck(check);
    }

    void lookup(Object manager, Object query, Object result, int kind) throws Exception {
        if (!enabled || kind < 1 || kind > 4) return;
        String method = switch (kind) { case 1 -> "getResource"; case 2 -> "getResourceStack"; case 3 -> "listResources"; default -> "listResourceStacks"; };
        String descriptor = kind == 1 ? "(" + DynamicResourcePatcher.LOCATION + ")Ljava/util/Optional;"
                : kind == 2 ? "(" + DynamicResourcePatcher.LOCATION + ")Ljava/util/List;"
                : "(Ljava/lang/String;Ljava/util/function/Predicate;)Ljava/util/Map;";
        if (caller(MANAGER, method, descriptor, kind <= 2 ? 10 : 11) == null || !typed(manager, MANAGER)
                || !bridge.selectedLoader(manager.getClass().getClassLoader())) return;
        CatalogLookup catalog = catalogLooking.get();
        if (catalog != null && !catalog.ended && catalog.manager == manager) return;
        List<Object> actual = managerPacks(manager);
        if (kind == 1) {
            if (!(result instanceof Optional<?> optional)) throw invalid();
            if (optional.isPresent()) bind(manager, actual, key(query), optional.get());
        } else if (kind == 2) {
            for (Object resource : list(result)) bind(manager, actual, key(query), resource);
        } else {
            Map<?, ?> map = map(result, false);
            if (map.size() > EffectiveResources.MAX_RESOURCES) throw invalid();
            for (Map.Entry<?, ?> entry : map.entrySet()) {
                String key = key(entry.getKey());
                if (kind == 3) bind(manager, actual, key, entry.getValue());
                else for (Object resource : list(entry.getValue())) bind(manager, actual, key, resource);
            }
        }
    }
    private void bind(Object manager, List<Object> actual, String key, Object resource) throws Exception {
        if (!typed(resource, RESOURCE)) throw invalid();
        Object pack = field(resource, "source");
        if (!recognizes(pack)) return;
        if (!identityContains(actual, pack)) throw invalid();
        Manager owner;
        synchronized (lock) { owner = manager(manager, actual); if (owner.revoked) return; }
        Check check = check(pack);
        Inventory inventory = check == null ? null : check.inventory;
        Object data = inventory == null || inventory == MALFORMED ? null : inventory.members.get(key);
        boolean cached = check != null && data != null && steady(check, key, null, data);
        if (check != null && !cached) {
            rejectCheck(check);
            synchronized (lock) { if (owner.revoked) return; }
        }
        if (!cached) {
            inventory = inspect(pack);
            if (inventory == null || inventory == MALFORMED || !inventory.coherent || !inventory.members.containsKey(key)) {
                rejectPack(pack); return;
            }
            data = inventory.members.get(key);
        }
        synchronized (lock) {
            if (owner.revoked) return;
            if (cached && !matches(check)) { revoke(owner); return; }
            Pack known = cached ? check.pack : ingest(pack, inventory);
            if (owner.revoked) { releasePack(known); return; }
            known.managers.add(owner);
            if (known.busy != 0) revoke(owner);
            if (owner.revoked) return;
            Binding prior = bindings.get(resource);
            if (prior != null) {
                if (prior.manager != owner || prior.pack != known || !prior.key.equals(key)
                        || prior.data != data || prior.revision != known.revision) { revoke(prior.manager); revoke(owner); }
                return;
            }
            if (bindings.size() >= EffectiveResources.MAX_STACKS) throw invalid();
            bindings.put(resource, new Binding(owner, known, key, data));
        }
    }
    Object begin(Object resource) throws Exception {
        if (!enabled || caller(RESOURCE, "open", "()Ljava/io/InputStream;", 1) == null || !typed(resource, RESOURCE)) return null;
        Binding binding; synchronized (lock) { binding = bindings.get(resource); }
        Read previous = reading.get();
        if (binding == null && previous == null) return null;
        Read read = new Read(this, previous, binding);
        if (binding != null) {
            Check check;
            synchronized (lock) { check = check(binding.pack); if (!current(binding)) read.rejected = true; }
            boolean steady = !read.rejected && check != null && steady(check, binding.key, null, binding.data);
            Object source = field(resource, "source");
            synchronized (lock) {
                if (!steady && check != null && matches(check)) changed(check.pack);
                if (!steady || !current(binding) || source != binding.pack.identity) {
                    read.rejected = true; revoke(binding.manager);
                }
            }
        }
        reading.set(read); return read;
    }
    InputStream generated(Object data, byte[] bytes) throws Exception {
        // The original method also rejects null at ByteArrayInputStream construction.
        if (bytes == null) return new ByteArrayInputStream(bytes);
        if (!enabled || caller(DynamicResourcePatcher.DATA, "get", "()Ljava/io/InputStream;", 13) == null) return new ByteArrayInputStream(bytes);
        Control controlProof = control;
        if (controlProof != null && data == controlProof.data()) synchronized (lock) { controlOriginalReads++; }
        Read read = reading.get();
        if (read == null || read.binding == null) return new ByteArrayInputStream(bytes);
        long reservation;
        synchronized (lock) {
            pruneArrays(); drainCopies();
            if (!current(read.binding) || read.rejected || read.bytes != null || data != read.binding.data
                    || !typed(data, DynamicResourcePatcher.DATA) || bytes.length > EffectiveResources.MAX_RESOURCE_BYTES) {
                read.rejected = true; revoke(read.binding.manager); return new ByteArrayInputStream(bytes);
            }
            reservation = arrays.containsKey(bytes) ? 0 : bytes.length;
            if (copies.size() + reservedCopies >= EffectiveResources.MAX_BLOBS || arrays.size() >= EffectiveResources.MAX_BLOBS
                    || originalBytes + copyBytes + reservedOriginalBytes + reservation + bytes.length > EffectiveResources.MAX_CONTENT_BYTES) {
                read.rejected = true; revoke(read.binding.manager); return new ByteArrayInputStream(bytes);
            }
            copyBytes += bytes.length; reservedOriginalBytes += reservation; reservedCopies++;
        }
        byte[] copy;
        try { copy = bytes.clone(); }
        catch (Throwable error) {
            synchronized (lock) { copyBytes -= bytes.length; reservedOriginalBytes -= reservation; reservedCopies--; }
            throw error;
        }
        ByteArrayInputStream stream = new ByteArrayInputStream(copy);
        String digest = WorldBridge.sha256(copy);
        synchronized (lock) {
            reservedOriginalBytes -= reservation; reservedCopies--; copies.add(new Copy(copy, collectedCopies));
            if (!current(read.binding)) { read.rejected = true; revoke(read.binding.manager); }
            SourceArray source = arrays.get(bytes);
            if (source != null && !source.digest.equals(digest)) {
                for (Manager manager : source.owners) revoke(manager);
                pruneArrays(); source = null;
            }
            if (!read.binding.manager.revoked) {
                if (source == null) {
                    if (originalBytes + copyBytes + reservedOriginalBytes + bytes.length > EffectiveResources.MAX_CONTENT_BYTES) {
                        read.rejected = true; revoke(read.binding.manager);
                    } else {
                        source = new SourceArray(bytes, digest); arrays.put(bytes, source); originalBytes += bytes.length;
                    }
                }
                if (source != null) source.owners.add(read.binding.manager);
            }
            read.bytes = copy; read.stream = stream;
        }
        return stream;
    }
    void fileRead(Object path, byte[] bytes) throws Exception {
        if (!enabled || caller(DynamicResourcePatcher.FILE, "lambda$getGenerated$4", "(Ljava/nio/file/Path;)[B", 7) == null) return;
        synchronized (lock) { fileOriginalReads++; }
        Read read = reading.get();
        if (read == null || read.binding == null || bytes == null) return;
        if (!(path instanceof Path original) || original.getFileSystem() != FileSystems.getDefault()
                || bytes.length > EffectiveResources.MAX_RESOURCE_BYTES || read.file != null) { read.rejected = true; return; }
        Path normalized = original.toAbsolutePath().normalize();
        BasicFileAttributes attributes = WorldBridge.ordinary(normalized, false);
        if (attributes.size() != bytes.length) { read.rejected = true; return; }
        read.file = new FileRead(normalized, attributes, WorldBridge.sha256(bytes), bytes.length);
    }
    void returned(Object token, Object stream) throws Exception {
        if (!(token instanceof Read read) || read.owner != this || read.thread != Thread.currentThread()
                || caller(RESOURCE, "open", "()Ljava/io/InputStream;", 12) == null) return;
        finish(read);
        if (read.binding == null) return;
        Binding binding = read.binding;
        if (!enabled || read.rejected || read.bytes == null || stream != read.stream) {
            synchronized (lock) { revoke(binding.manager); } return;
        }
        Check check;
        synchronized (lock) {
            if (!current(binding)) { revoke(binding.manager); return; }
            check = check(binding.pack);
        }
        ResourceStore.Blob blob = store.blob(new ByteArrayInputStream(read.bytes));
        if (read.file != null && (!read.file.digest.equals(blob.sha256()) || read.file.size != blob.size())) {
            synchronized (lock) { revoke(binding.manager); } return;
        }
        boolean steady = check != null && steady(check, binding.key, null, binding.data);
        synchronized (lock) {
            if (!steady && check != null && matches(check)) changed(check.pack);
            if (!steady || !matches(check) || !current(binding)) { revoke(binding.manager); return; }
            Map<String, Capture> captured = binding.manager.captures.computeIfAbsent(binding.pack, ignored -> new TreeMap<>());
            Capture prior = captured.get(binding.key);
            if (prior != null) {
                if (prior.data != binding.data || !prior.blob.equals(blob) || !sameFile(prior.file, read.file)) revoke(binding.manager);
            } else if (binding.manager.sealed) revoke(binding.manager);
            else {
                if (captured.size() >= EffectiveResources.MAX_RESOURCES) throw invalid();
                captured.put(binding.key, new Capture(binding.data, blob, read.file)); binding.manager.version++;
            }
            reads++;
        }
    }
    void failed(Object token, Object error) {
        if (!(token instanceof Read read) || read.owner != this || read.thread != Thread.currentThread()
                || caller(RESOURCE, "open", "()Ljava/io/InputStream;", 20) == null) return;
        finish(read);
        synchronized (lock) { if (read.binding != null) revoke(read.binding.manager); }
    }
    private void finish(Read read) {
        if (read.ended || reading.get() != read) throw invalid();
        read.ended = true;
        if (read.previous == null) reading.remove(); else reading.set(read.previous);
    }
    static DynamicResourceObservation owner(Object token) {
        if (token instanceof Read read) return read.owner;
        if (token instanceof Mutation mutation) return mutation.owner;
        return null;
    }

    Object mutation(Object pack) throws Exception {
        if (!enabled || !recognizes(pack)) return null;
        String declaring = internal(pack.getClass()).equals(DynamicResourcePatcher.VIRTUAL_DATA)
                ? DynamicResourcePatcher.VIRTUAL : DynamicResourcePatcher.FILE;
        StackWalker.StackFrame frame = caller(declaring, "add", "(L" + DynamicResourcePatcher.DATA + ";)V", 1);
        if (frame == null) frame = caller(declaring, "reset", "()V", 1);
        if (frame == null) frame = caller(declaring, "close", "()V", 1);
        if (frame == null) return null;
        synchronized (lock) {
            Pack known = packs.get(pack);
            if (known == null) return null;
            if (known.busy >= 64) throw invalid();
            known.busy++; changed(known); return new Mutation(this, known, frame);
        }
    }
    void mutated(Object token) throws Exception {
        if (!(token instanceof Mutation mutation) || mutation.owner != this || mutation.thread != Thread.currentThread()) return;
        int normal = mutation.method.equals("add") ? 11 : 10, exceptional = mutation.method.equals("add") ? 17 : 16;
        if (caller(internal(mutation.declaring), mutation.method, mutation.descriptor, normal, exceptional) == null) return;
        synchronized (lock) {
            if (mutation.ended || mutation.pack.busy <= 0) throw invalid();
            mutation.ended = true; mutation.pack.busy--;
            // Mutation start already revoked every owner. A new owner cannot
            // attach while busy; its later first lookup performs the full scan.
            update(mutation.pack, null);
            releasePack(mutation.pack);
        }
    }
    void managerClosed(Object manager) {
        if (caller(MANAGER, "close", "()V", 1) == null) return;
        synchronized (lock) {
            Manager known = managers.get(manager);
            if (known == null) known = deadManager(manager);
            if (known == null) known = new Manager(manager, List.of());
            revoke(known);
        }
    }

    View seal(Object identity) {
        if (!enabled) return null;
        try {
            if (!typed(identity, MANAGER) || !bridge.selectedLoader(identity.getClass().getClassLoader())) return null;
            List<Object> actual = managerPacks(identity);
            IdentityHashMap<Object, Inventory> inventories = new IdentityHashMap<>();
            for (Object pack : actual) if (recognizes(pack)) inventories.put(pack, inspect(pack));
            if (inventories.isEmpty()) return null;
            synchronized (lock) {
                Manager manager = manager(identity, actual);
                if (manager.revoked) {
                    if (manager.view == null) manager.view = new View(manager, new IdentityHashMap<>());
                    return manager.view;
                }
                IdentityHashMap<Object, Provider> providers = new IdentityHashMap<>();
                for (Object identityPack : actual) if (inventories.containsKey(identityPack)) {
                    Pack pack = ingest(identityPack, inventories.get(identityPack));
                    if (manager.revoked) { releasePack(pack); break; }
                    pack.managers.add(manager);
                    if (pack.busy != 0) revoke(manager);
                    if (manager.revoked) break;
                    Map<String, Capture> captured = manager.captures.get(pack);
                    Map<String, ResourceStore.Blob> values = new TreeMap<>();
                    boolean complete = !pack.malformed && pack.inventory != null && pack.inventory.coherent && pack.members != null;
                    boolean verified = internal(identityPack.getClass()).equals(DynamicResourcePatcher.FILE)
                            || pack.members != null && pack.members.isEmpty();
                    String kind = verified ? "verified-kubejs" : "captured-kubejs";
                    if (pack.members != null) for (Map.Entry<String, Object> entry : pack.members.entrySet()) {
                        Control proof = control;
                        if (entry.getKey().equals(pack.control) && proof != null && entry.getValue() == proof.data()) {
                            values.put(entry.getKey(), proof.blob()); continue;
                        }
                        Capture capture = captured == null ? null : captured.get(entry.getKey());
                        if (capture == null || capture.data != entry.getValue()) complete = false;
                        else values.put(entry.getKey(), capture.blob);
                    }
                    String digest = null;
                    if (complete && !manager.revoked) {
                        StringBuilder text = new StringBuilder(verified ? "BlockHarborVerifiedKubeJS/1\n" : "BlockHarborCapturedKubeJS/1\n").append(KUBE).append('\n')
                                .append(internal(identityPack.getClass())).append('\n');
                        if (verified) text.append(pack.control == null ? "empty-inventory\n" : "stock-internal-reload-empty-lazy/1\n");
                        for (Map.Entry<String, ResourceStore.Blob> entry : values.entrySet()) text.append(entry.getKey()).append('\t')
                                .append(entry.getValue().size()).append('\t').append(entry.getValue().sha256()).append('\n');
                        digest = WorldBridge.sha256(text.toString().getBytes(StandardCharsets.US_ASCII));
                    }
                    providers.put(identityPack, new Provider(pack, values, digest, kind));
                }
                if (manager.revoked) providers.clear();
                manager.sealed = true;
                if (manager.view == null || manager.view.version != manager.version) manager.view = new View(manager, providers);
                return manager.view;
            }
        } catch (Throwable error) { rejectManager(identity); return null; }
        finally { flushRevocations(); }
    }
    String providerDigest(View view, Object pack) {
        if (view == null) return null;
        synchronized (lock) {
            Provider provider = view.providers.get(pack);
            return validViewLocked(view) && validProviderLocked(provider) ? provider.digest : null;
        }
    }
    String providerKind(View view, Object pack) {
        if (view == null) return null;
        synchronized (lock) {
            Provider provider = view.providers.get(pack);
            return validViewLocked(view) && validProviderLocked(provider) && provider.digest != null ? provider.kind : null;
        }
    }
    Set<String> keys(View view, Object pack) {
        if (view == null) return Set.of();
        synchronized (lock) {
            Provider provider = view.providers.get(pack);
            return validViewLocked(view) && validProviderLocked(provider) ? provider.members.keySet() : Set.of();
        }
    }
    ResourceStore.Blob value(View view, Object pack, String key) {
        synchronized (lock) {
            if (view == null || !validViewLocked(view)) throw invalid();
            Provider provider = view.providers.get(pack);
            ResourceStore.Blob value = !validProviderLocked(provider) || provider.digest == null ? null : provider.values.get(key);
            if (value == null) throw invalid(); return value;
        }
    }
    boolean canLookup(View view, String key) {
        if (view == null) return true;
        synchronized (lock) {
            return validViewLocked(view) && !view.controls.contains(key);
        }
    }
    boolean controlKey(View view, String key) {
        if (view == null) return false;
        synchronized (lock) { return validViewLocked(view) && view.controls.contains(key); }
    }
    void controlRoute(View view, EffectiveResourceObservation.ControlRoute route) {
        synchronized (lock) {
            if (view == null || !validLocked(view) || route == null || route.manager() != view.manager.identity) throw invalid();
            EffectiveResourceObservation.ControlRoute prior = view.manager.controlRoute;
            if (prior != null && !prior.same(route)) { revoke(view.manager); throw invalid(); }
            view.manager.controlRoute = route;
        }
    }
    boolean validate(View view) {
        if (view == null) return true;
        try {
            health();
            List<Object> actual = managerPacks(view.manager.identity);
            synchronized (lock) {
                if (!sameList(actual, view.manager.packList)) revoke(view.manager);
                return validLocked(view);
            }
        } catch (Throwable error) {
            synchronized (lock) { revoke(view.manager); } return false;
        } finally { flushRevocations(); }
    }
    private boolean validLocked(View view) {
        if (!validViewLocked(view)) return false;
        for (Provider provider : view.providers.values()) if (!validProviderLocked(provider)) return false;
        return true;
    }
    private boolean validViewLocked(View view) {
        return enabled && !view.manager.revoked && view.manager.version == view.version;
    }
    private static boolean validProviderLocked(Provider provider) {
        return provider != null && provider.pack.busy == 0 && provider.revision == provider.pack.revision
                && provider.map == provider.pack.map
                && (provider.pack.members == null ? provider.members.isEmpty() : provider.members == provider.pack.members);
    }
    void health() {
        if (!enabled) return;
        List<Pack> packSnapshot; List<Manager> managerSnapshot; List<SourceArray> sourceArrays;
        List<Map.Entry<Manager, FileRead>> files = new ArrayList<>();
        synchronized (lock) {
            pruneArrays(); drainCopies();
            packSnapshot = new ArrayList<>(packs.values());
            managerSnapshot = managers.values().stream().filter(manager -> !manager.revoked).toList();
            sourceArrays = new ArrayList<>(arrays.values());
            for (Manager manager : managers.values()) if (!manager.revoked) {
                Set<FileRead> unique = Collections.newSetFromMap(new IdentityHashMap<>());
                for (Map<String, Capture> entries : manager.captures.values()) for (Capture capture : entries.values())
                    if (capture.file != null && unique.add(capture.file)) files.add(Map.entry(manager, capture.file));
            }
        }
        try {
            for (Manager manager : managerSnapshot) {
                try {
                    List<Object> actual = managerPacks(manager.identity);
                    EffectiveResourceObservation.ControlRoute route;
                    synchronized (lock) { route = manager.controlRoute; }
                    boolean routeValid = route == null || route.valid();
                    synchronized (lock) { if (!routeValid || !sameList(actual, manager.packList)) revoke(manager); }
                } catch (Throwable error) { synchronized (lock) { revoke(manager); } }
            }
            for (Pack pack : packSnapshot) {
                Object identity;
                synchronized (lock) { identity = pack.identity; }
                if (identity == null) continue;
                Inventory inventory = inspect(identity);
                synchronized (lock) {
                    if (pack.busy == 0 && packs.get(identity) == pack) releasePack(ingest(identity, inventory));
                }
            }
            for (SourceArray array : sourceArrays) if (!WorldBridge.sha256(array.original).equals(array.digest)) {
                synchronized (lock) {
                    if (arrays.get(array.original) == array) for (Manager manager : array.owners) revoke(manager);
                }
            }
            long total = 0;
            for (Map.Entry<Manager, FileRead> entry : files) {
                FileRead file = entry.getValue();
                if ((total += file.size) > EffectiveResources.MAX_CONTENT_BYTES) throw invalid();
                try (GuardedRead guard = GuardedRead.open(file.path)) {
                    byte[] bytes = guard.input().readNBytes(file.size + 1);
                    guard.verifyUnchanged();
                    if (!sameAttributes(file.attributes, guard.before()) || bytes.length != file.size
                            || !WorldBridge.sha256(bytes).equals(file.digest)) {
                        synchronized (lock) { revoke(entry.getKey()); }
                    }
                } catch (Throwable error) { synchronized (lock) { revoke(entry.getKey()); } }
            }
        } catch (Throwable error) { disable("health"); }
        finally { flushRevocations(); }
    }

    private Manager manager(Object identity, List<Object> actual) {
        Manager dead = deadManager(identity);
        if (dead != null) return dead;
        Manager manager = managers.get(identity);
        if (manager == null) {
            if (managers.size() >= MAX_MANAGERS) throw invalid();
            manager = new Manager(identity, actual); managers.put(identity, manager);
        } else if (!sameList(manager.packList, actual)) revoke(manager);
        return manager;
    }
    private Manager deadManager(Object identity) {
        tombstones.removeIf(tombstone -> tombstone.identity.get() == null);
        for (Tombstone tombstone : tombstones) if (tombstone.identity.get() == identity) return tombstone.manager;
        return null;
    }
    private Pack pack(Object identity) {
        Pack pack = packs.get(identity);
        if (pack == null) {
            if (packs.size() >= MAX_PACKS) throw invalid();
            pack = new Pack(identity); packs.put(identity, pack);
        }
        return pack;
    }
    private Pack ingest(Object identity, Inventory inventory) {
        Pack pack = pack(identity);
        if (!sameInventory(pack.inventory, inventory)) {
            if (pack.inventory != null || inventory == MALFORMED) changed(pack);
            if (pack.identity == null) pack = pack(identity);
            update(pack, inventory);
        }
        return pack;
    }
    private static void update(Pack pack, Inventory inventory) {
        pack.inventory = inventory; pack.malformed = inventory == MALFORMED;
        pack.map = inventory == null || inventory == MALFORMED ? null : inventory.map;
        pack.members = inventory == null || inventory == MALFORMED ? null : inventory.members;
        pack.control = inventory == null || inventory == MALFORMED ? null : inventory.control;
    }
    private Check check(Object identity) {
        synchronized (lock) { return check(packs.get(identity)); }
    }
    private Check check(Pack pack) {
        return pack == null || pack.identity == null ? null : new Check(pack, pack.identity, pack.inventory, pack.revision);
    }
    private boolean matches(Check check) {
        return check != null && packs.get(check.identity) == check.pack && check.pack.identity == check.identity
                && check.pack.inventory == check.inventory && check.pack.revision == check.revision && check.pack.busy == 0;
    }
    private void rejectCheck(Check check) {
        synchronized (lock) {
            if (matches(check)) { changed(check.pack); releasePack(check.pack); }
        }
    }
    /** Constant-size association check. Full membership is checked at seal/health. */
    private boolean steady(Check check, String key, Object location, Object data) throws Exception {
        Inventory inventory = check.inventory;
        if (inventory == null || inventory == MALFORMED || !inventory.coherent || !recognizes(check.identity)) return false;
        boolean file = internal(check.identity.getClass()).equals(DynamicResourcePatcher.FILE);
        if (file && !controlStable(control)) return false;
        Object raw = field(check.identity, file ? "generated" : "locationToData");
        if (raw != inventory.map) return false;
        Map<?, ?> members = providerMap(raw, file);
        if (members.size() != inventory.members.size()) return false;
        Object rawNamespaces = field(check.identity, file ? "generatedNamespaces" : "namespaces");
        if (rawNamespaces != inventory.namespacesIdentity) return false;
        Set<?> namespaces = null;
        if (rawNamespaces != null) {
            if (rawNamespaces.getClass() != java.util.HashSet.class) return false;
            namespaces = (Set<?>) rawNamespaces;
            if (namespaces.size() != inventory.namespaces.size()) return false;
        } else if (!file) return false;
        Map<?, ?> paths = null;
        if (!file) {
            Object rawPaths = field(check.identity, "pathToData");
            if (rawPaths != inventory.pathsIdentity || rawPaths.getClass() != java.util.HashMap.class) return false;
            paths = (Map<?, ?>) rawPaths;
            if (paths.size() != inventory.paths.size()) return false;
        }
        if (key == null) return true;
        if (inventory.members.get(key) != data) return false;
        if (data != null) {
            if (!typed(data, DynamicResourcePatcher.DATA)) return false;
            Object id = field(data, "id");
            if (!key.equals(key(id))) return false;
            if (location == null) location = id;
        }
        if (location == null || !key.equals(key(location)) || members.get(location) != data) return false;
        if (data != null) {
            int colon = key.indexOf(':'); String namespace = key.substring(0, colon);
            if (namespaces != null && !namespaces.contains(namespace)) return false;
            if (paths != null && paths.get("data/" + namespace + "/" + key.substring(colon + 1)) != data) return false;
        }
        return true;
    }
    private boolean current(Binding binding) {
        return enabled && !binding.manager.revoked && !binding.pack.malformed && binding.pack.busy == 0 && binding.revision == binding.pack.revision
                && binding.pack.members != null && binding.pack.members.get(binding.key) == binding.data;
    }
    private void changed(Pack pack) {
        pack.revision++;
        for (Manager manager : new ArrayList<>(pack.managers)) revoke(manager);
    }
    private void revoke(Manager manager) {
        if (manager.revoked) return;
        Object identity = manager.identity;
        manager.revoked = true; manager.version++; revocations++; arraysDirty = true;
        boolean overflow = false;
        if (identity != null) {
            pendingRevocations.add(identity);
            if (enabled && deadManager(identity) == null) {
                if (tombstones.size() >= MAX_MANAGERS) {
                    enabled = false; failure = "revocation-history-limit"; overflow = true;
                } else tombstones.add(new Tombstone(identity, manager));
            }
            managers.remove(identity);
        }
        bindings.entrySet().removeIf(entry -> entry.getValue().manager == manager);
        for (Pack pack : new ArrayList<>(packs.values())) {
            if (pack.managers.remove(manager)) releasePack(pack);
        }
        manager.captures.clear(); manager.packList = List.of(); manager.identity = null; manager.controlRoute = null;
        if (manager.view != null) manager.view.providers.clear();
        if (overflow) for (Manager remaining : new ArrayList<>(managers.values())) revoke(remaining);
    }
    private void releasePack(Pack pack) {
        if (!pack.managers.isEmpty() || pack.busy != 0) return;
        if (pack.identity != null) packs.remove(pack.identity);
        pack.identity = null; update(pack, null);
    }
    void flushRevocations() {
        List<Object> identities;
        synchronized (lock) {
            identities = pendingRevocations.isEmpty() ? List.of() : new ArrayList<>(pendingRevocations);
            pendingRevocations.clear(); pruneArrays(); drainCopies();
        }
        for (Object identity : identities) state.revokeEffective(identity);
    }
    void rejectManager(Object identity) {
        synchronized (lock) { Manager manager = managers.get(identity); if (manager != null) revoke(manager); }
    }
    void rejectPack(Object identity) {
        synchronized (lock) { Pack pack = packs.get(identity); if (pack != null) { changed(pack); update(pack, MALFORMED); } }
    }
    void rejectResource(Object resource) {
        synchronized (lock) { Binding binding = bindings.get(resource); if (binding != null) revoke(binding.manager); }
    }
    void rejectRead(Object token) {
        if (!(token instanceof Read read) || read.owner != this || read.thread != Thread.currentThread()) return;
        if (!read.ended && reading.get() == read) finish(read);
        read.bytes = null; read.stream = null;
        synchronized (lock) { if (read.binding != null) revoke(read.binding.manager); }
    }
    void rejectCurrentRead() {
        Read read = reading.get();
        if (read == null) return;
        read.rejected = true;
        synchronized (lock) { if (read.binding != null) revoke(read.binding.manager); }
    }
    private void pruneArrays() {
        if (!arraysDirty) return;
        arraysDirty = false;
        if (arrays.isEmpty()) return;
        arrayPruneScans++;
        var iterator = arrays.entrySet().iterator();
        while (iterator.hasNext()) {
            SourceArray array = iterator.next().getValue();
            array.owners.removeIf(manager -> manager.revoked);
            if (array.owners.isEmpty()) { originalBytes -= array.original.length; iterator.remove(); }
        }
    }
    private void drainCopies() {
        Copy copy;
        while ((copy = (Copy) collectedCopies.poll()) != null) if (copies.remove(copy)) copyBytes -= copy.size;
    }
    void failure() { disable("callback"); }
    private void disable(String why) {
        synchronized (lock) {
            enabled = false; failure = why;
            for (Manager manager : new ArrayList<>(managers.values())) revoke(manager);
        }
        flushRevocations();
    }
    Map<String, Object> diagnostics() {
        synchronized (lock) {
            tombstones.removeIf(tombstone -> tombstone.identity.get() == null);
            int captures = managers.values().stream().mapToInt(manager ->
                    manager.captures.values().stream().mapToInt(Map::size).sum()).sum();
            return Map.ofEntries(Map.entry("dynamicResourcesEnabled", enabled), Map.entry("dynamicResourceFailure", failure),
                    Map.entry("dynamicAcceptedClasses", (int) accepted.keySet().stream().filter(PINS::containsKey).count()),
                    Map.entry("dynamicCarrierAcceptedClasses", (int) accepted.keySet().stream().filter(CARRIERS::containsKey).count()),
                    Map.entry("dynamicControlRecipeBound", control != null), Map.entry("dynamicControlOriginalReads", controlOriginalReads),
                    Map.entry("dynamicFileOriginalReads", fileOriginalReads),
                    Map.entry("dynamicManagers", managers.size()),
                    Map.entry("dynamicResourceReads", reads), Map.entry("dynamicResourceRevocations", revocations),
                    Map.entry("dynamicRetainedArrayBytes", originalBytes), Map.entry("dynamicLiveCopyBytes", copyBytes),
                    Map.entry("dynamicFullInventoryScans", fullInventoryScans), Map.entry("dynamicArrayPruneScans", arrayPruneScans),
                    Map.entry("dynamicInventoryEntryComparisons", inventoryEntryComparisons),
                    Map.entry("dynamicBindings", bindings.size()), Map.entry("dynamicCaptures", captures),
                    Map.entry("dynamicPacks", packs.size()), Map.entry("dynamicRevokedManagers", tombstones.size()));
        }
    }
    @Override public void close() { disable("closed"); }

    private Inventory inspect(Object pack) {
        synchronized (lock) { fullInventoryScans++; }
        try { return inventory(pack); } catch (Throwable error) { return MALFORMED; }
    }
    private Inventory inventory(Object pack) throws Exception {
        if (!recognizes(pack)) throw invalid();
        boolean file = internal(pack.getClass()).equals(DynamicResourcePatcher.FILE);
        Control proof = control;
        if (file && !controlStable(proof)) throw invalid();
        Object raw = field(pack, file ? "generated" : "locationToData");
        if (raw == null) return null;
        Map<?, ?> map = providerMap(raw, file);
        if (map.size() > EffectiveResources.MAX_RESOURCES) throw invalid();
        Map<String, Object> members = new TreeMap<>(); String control = null;
        for (Map.Entry<?, ?> entry : map.entrySet()) {
            String key = key(entry.getKey()); Object data = entry.getValue();
            if (!typed(data, DynamicResourcePatcher.DATA) || !key.equals(key(field(data, "id"))) || members.put(key, data) != null) throw invalid();
            if (file && proof.data() == data) control = key;
        }
        if (file && (!CONTROL_KEY.equals(control) || members.get(CONTROL_KEY) != proof.data())) throw invalid();
        Object rawNamespaces = field(pack, file ? "generatedNamespaces" : "namespaces");
        Set<String> namespaces = new TreeSet<>();
        if (rawNamespaces != null) {
            if (rawNamespaces.getClass() != java.util.HashSet.class) throw invalid();
            for (Object value : (Set<?>) rawNamespaces) {
                if (!(value instanceof String text) || !text.matches("[a-z0-9_.-]+")) throw invalid();
                namespaces.add(text);
                if (namespaces.size() > EffectiveResources.MAX_RESOURCES) throw invalid();
            }
        }
        Object rawPaths = file ? null : field(pack, "pathToData");
        Map<String, Object> paths = new TreeMap<>(), expectedPaths = new TreeMap<>();
        Set<String> expectedNamespaces = new TreeSet<>();
        for (Map.Entry<String, Object> entry : members.entrySet()) {
            int colon = entry.getKey().indexOf(':');
            String namespace = entry.getKey().substring(0, colon);
            expectedNamespaces.add(namespace);
            expectedPaths.put("data/" + namespace + "/" + entry.getKey().substring(colon + 1), entry.getValue());
        }
        if (!file) for (Map.Entry<?, ?> entry : providerMap(rawPaths, false).entrySet()) {
            if (!(entry.getKey() instanceof String key) || key.length() > 1029 || !typed(entry.getValue(), DynamicResourcePatcher.DATA)
                    || paths.put(key, entry.getValue()) != null || paths.size() > EffectiveResources.MAX_RESOURCES) throw invalid();
        }
        boolean coherent = (file || sameMembers(paths, expectedPaths))
                && (rawNamespaces == null ? file : namespaces.equals(expectedNamespaces));
        return new Inventory(raw, Collections.unmodifiableMap(new java.util.HashMap<>(members)), control,
                rawPaths, Collections.unmodifiableMap(new java.util.HashMap<>(paths)),
                rawNamespaces, Collections.unmodifiableSet(namespaces), coherent);
    }
    private List<Object> managerPacks(Object manager) throws Exception {
        if (!typed(manager, MANAGER)) throw invalid();
        List<?> raw = list(field(manager, "packs"));
        if (raw.size() > EffectiveResources.MAX_PROVIDERS) throw invalid();
        List<Object> result = new ArrayList<>(raw.size()); Set<Object> unique = Collections.newSetFromMap(new IdentityHashMap<>());
        for (Object pack : raw) { if (pack == null || !unique.add(pack)) throw invalid(); result.add(pack); }
        return Collections.unmodifiableList(result);
    }
    private String key(Object location) throws Exception {
        if (!typed(location, LOCATION)) throw invalid();
        Object namespace = field(location, "namespace"), path = field(location, "path");
        if (!(namespace instanceof String space) || !(path instanceof String relative)) throw invalid();
        String key = space + ":" + relative;
        if (key.length() > 1024 || !key.matches("[a-z0-9_.-]+:[a-z0-9_./-]+")) throw invalid();
        return key;
    }
    private boolean typed(Object value, String name) { return value != null && internal(value.getClass()).equals(name) && trusted(value.getClass()); }
    private static Object field(Object value, String name) throws Exception {
        Class<?> type = value.getClass();
        if (internal(type).equals(DynamicResourcePatcher.VIRTUAL_DATA) && !name.equals("dataMaps")) type = type.getSuperclass();
        Field field = type.getDeclaredField(name);
        if (Modifier.isStatic(field.getModifiers()) || !field.trySetAccessible()) throw invalid(); return field.get(value);
    }
    private static Map<?, ?> map(Object value, boolean immutable) {
        if (!(value instanceof Map<?, ?> map)) throw invalid();
        String name = value.getClass().getName();
        boolean frozen = name.equals("java.util.ImmutableCollections$MapN") || name.equals("java.util.ImmutableCollections$Map1");
        if (!frozen && (immutable || !Set.of("java.util.HashMap", "java.util.LinkedHashMap", "java.util.TreeMap",
                "java.util.Collections$EmptyMap").contains(name))) throw invalid();
        return map;
    }
    private static Map<?, ?> providerMap(Object value, boolean file) {
        Map<?, ?> map = map(value, file);
        if (!file && value.getClass() != java.util.HashMap.class) throw invalid();
        return map;
    }
    private List<?> list(Object value) throws Exception {
        if (!(value instanceof List<?> list)) throw invalid();
        String name = value.getClass().getName();
        if (internal(value.getClass()).equals(RANDOM_REVERSE)) {
            Class<?> type = value.getClass(), parent = type.getSuperclass();
            if (!trusted(type) || !internal(parent).equals(REVERSE) || !trusted(parent)
                    || !accepted.containsKey(LISTS)
                    || !trusted(Class.forName(LISTS.replace('/', '.'), false, type.getClassLoader()))) throw invalid();
            Field field = parent.getDeclaredField("forwardList");
            if (Modifier.isStatic(field.getModifiers()) || !field.trySetAccessible()) throw invalid();
            Object raw = field.get(value);
            if (raw == null || raw.getClass() != ArrayList.class) throw invalid();
            ArrayList<?> forward = (ArrayList<?>) raw;
            if (forward.size() > EffectiveResources.MAX_STACKS) throw invalid();
            List<Object> reversed = new ArrayList<>(forward.size());
            // The original pinned fallback creates this exact ArrayList. Do not
            // invoke a foreign carrier's get/size/iterator or any supplier.
            for (int i = forward.size() - 1; i >= 0; i--) reversed.add(forward.get(i));
            return Collections.unmodifiableList(reversed);
        }
        if (!Set.of("java.util.ArrayList", "java.util.ImmutableCollections$List12", "java.util.ImmutableCollections$ListN",
                "java.util.Collections$EmptyList", "java.util.Collections$SingletonList").contains(name)) throw invalid();
        if (list.size() > EffectiveResources.MAX_STACKS) throw invalid(); return list;
    }
    private boolean sameMembers(Map<String, Object> left, Map<String, Object> right) {
        if (left == right) return true;
        if (left == null || right == null || left.size() != right.size()) return false;
        long compared = 0;
        try {
            for (Map.Entry<String, Object> entry : left.entrySet()) {
                compared++;
                if (right.get(entry.getKey()) != entry.getValue()) return false;
            }
            return true;
        } finally { synchronized (lock) { inventoryEntryComparisons += compared; } }
    }
    private boolean sameInventory(Inventory left, Inventory right) {
        if (left == null || right == null || left == MALFORMED || right == MALFORMED) return left == right;
        return left.map == right.map && left.pathsIdentity == right.pathsIdentity && left.namespacesIdentity == right.namespacesIdentity
                && left.coherent == right.coherent && sameMembers(left.members, right.members)
                && sameMembers(left.paths, right.paths) && left.namespaces.equals(right.namespaces);
    }
    private static boolean sameList(List<?> left, List<?> right) {
        if (left.size() != right.size()) return false;
        for (int i = 0; i < left.size(); i++) if (left.get(i) != right.get(i)) return false;
        return true;
    }
    private static boolean identityContains(List<?> list, Object value) { for (Object member : list) if (member == value) return true; return false; }
    private static boolean sameFile(FileRead left, FileRead right) {
        return left == null || right == null ? left == right : left.path.equals(right.path)
                && left.digest.equals(right.digest) && sameAttributes(left.attributes, right.attributes);
    }
    private static boolean sameAttributes(BasicFileAttributes left, BasicFileAttributes right) {
        return left.size() == right.size() && left.creationTime().equals(right.creationTime())
                && left.lastModifiedTime().equals(right.lastModifiedTime())
                && (left.fileKey() == null ? right.fileKey() == null : left.fileKey().equals(right.fileKey()));
    }
    private static String internal(Class<?> type) { return type.getName().replace('.', '/'); }
    private static String source(ProtectionDomain domain) {
        if (domain == null || domain.getCodeSource() == null || domain.getCodeSource().getLocation() == null) throw invalid();
        return domain.getCodeSource().getLocation().toExternalForm();
    }
    private static IllegalStateException invalid() { return new IllegalStateException("Dynamic resource proof unavailable"); }
}
