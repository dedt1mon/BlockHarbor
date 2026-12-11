package blockharbor.execution.datapack.bridge;

import java.io.File;
import java.io.InputStream;
import java.lang.instrument.ClassFileTransformer;
import java.lang.instrument.Instrumentation;
import java.nio.file.FileSystems;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.attribute.BasicFileAttributes;
import java.security.MessageDigest;
import java.security.ProtectionDomain;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicLong;

/** Selected supplier and optional ordering-input paths, without discovery or world attestation. */
public final class DatapackBridge implements ClassFileTransformer {
    public static final Map<String, String> PINS = Map.of(
            ClassPatcher.TARGET, ClassPatcher.SHA256,
            "cpw/mods/cl/ModuleClassLoader", "1ea195fe3b32c95e7232f49c14750b9245a664e3b66c89e298c31371d8b36376",
            "cpw/mods/modlauncher/TransformingClassLoader", "3ac745235b923c54341d42010d69b904039635f77485add157cc234fa8511288",
            "cpw/mods/niofs/union/UnionFileSystem", "f08bb177b6950b7a6c47a8db5a0a814293d180b01bfbbdf28eeffe546f66645f",
            "cpw/mods/niofs/union/UnionFileSystemProvider", "7d007396baf8b4576d281926451dcf540d7c452997483d340d2c8ecaa5020bb1",
            "cpw/mods/niofs/union/UnionPath", "dcf7c552e2f3a59ad0d3bab64ed5d91717a49087ea7042f859415b2bbf8fcdcf");
    private static final AtomicBoolean STARTED = new AtomicBoolean();
    private static final StackWalker WALKER = StackWalker.getInstance(StackWalker.Option.RETAIN_CLASS_REFERENCE);
    private static volatile DatapackBridge active;
    private final DatapackDescriptor descriptor;
    private final Instrumentation instrumentation;
    private final OriginGuard origins;
    private final List<GuardedRead> retained;
    private final List<GuardedRead> provenance;
    private final Map<Path, GuardedPack> selected;
    private final GuardedRead ordering;
    private final RetainedOrigins retainedOrigins;
    private final Map<String, Proof> accepted = new ConcurrentHashMap<>();
    private final Set<String> attempted = ConcurrentHashMap.newKeySet();
    private final AtomicLong routed = new AtomicLong(), ignored = new AtomicLong(), rejected = new AtomicLong();
    private final AtomicLong orderRouted = new AtomicLong(), orderIgnored = new AtomicLong(), orderRejected = new AtomicLong();
    private volatile boolean patched;

    private record GuardedPack(DatapackDescriptor.Pack pack, GuardedRead guard) { }
    private record Proof(Module module, ClassLoader loader, String source) { }

    private DatapackBridge(DatapackDescriptor descriptor, Instrumentation instrumentation,
                           List<GuardedRead> retained, List<GuardedRead> provenance,
                           Map<Path, GuardedPack> selected, GuardedRead ordering, RetainedOrigins retainedOrigins) {
        this.descriptor = descriptor; this.instrumentation = instrumentation;
        this.retained = List.copyOf(retained); this.provenance = List.copyOf(provenance); this.selected = Map.copyOf(selected);
        this.ordering = ordering;
        this.retainedOrigins = retainedOrigins;
        this.origins = new OriginGuard(descriptor, instrumentation, this::acceptedClass);
    }

    public static void start(String option, Instrumentation instrumentation, Path agent) throws Exception {
        List<GuardedRead> handles = new ArrayList<>();
        RetainedOrigins retainedOrigins = null;
        boolean installed = false;
        try {
            if (!STARTED.compareAndSet(false, true) || DatapackBridge.class.getClassLoader() != null || instrumentation == null) throw invalid();
            DatapackDescriptor descriptor = DatapackDescriptor.read(option);
            if (!agent.equals(descriptor.file().getParent().resolve("datapack-route.jar"))) throw invalid();
            ordinary(agent, false);
            for (Class<?> type : instrumentation.getAllLoadedClasses()) if (PINS.containsKey(internal(type))) throw invalid();
            handles.add(retainVerified(descriptor.producer(), DatapackDescriptor.PRODUCER_SHA, DatapackDescriptor.PRODUCER_SIZE));
            handles.add(retainVerified(descriptor.secure(), OriginGuard.SECURE_SHA, OriginGuard.SECURE_SIZE));
            handles.add(retainVerified(descriptor.modlauncher(), OriginGuard.LAUNCHER_SHA, OriginGuard.LAUNCHER_SIZE));
            List<GuardedRead> provenance = List.copyOf(handles);
            for (Map.Entry<String, String> pin : PINS.entrySet()) {
                Path source = pin.getKey().equals(ClassPatcher.TARGET) ? descriptor.producer()
                        : pin.getKey().startsWith("cpw/mods/modlauncher/") ? descriptor.modlauncher() : descriptor.secure();
                if (!sha256(OriginGuard.entry(source, pin.getKey() + ".class", 64 * 1024)).equals(pin.getValue())) throw invalid();
            }
            Map<Path, GuardedPack> selected = new HashMap<>();
            for (DatapackDescriptor.Pack pack : descriptor.packs()) {
                GuardedRead guard = retainVerified(pack.retained(), pack.sha256(), pack.size());
                handles.add(guard);
                if (selected.put(pack.source(), new GuardedPack(pack, guard)) != null) throw invalid();
            }
            GuardedRead ordering = null;
            if (descriptor.order() != null) {
                ordering = retainOrder(descriptor.order(), descriptor.packs());
                handles.add(ordering);
            }
            Map<Path, GuardedRead> selectedGuards = new HashMap<>();
            for (GuardedPack pack : selected.values()) selectedGuards.put(pack.pack().retained(), pack.guard());
            try { retainedOrigins = RetainedOrigins.capture(descriptor, agent, option, provenance, selectedGuards); }
            catch (Exception ignored) {
                // Optional provenance cannot weaken or disable the existing
                // critical selected-input route. Its API will be unavailable.
            }
            DatapackBridge bridge = new DatapackBridge(descriptor, instrumentation, handles, provenance, selected, ordering, retainedOrigins);
            active = bridge;
            instrumentation.addTransformer(bridge, false);
            // Detect already defined targets on either side of registration.
            for (Class<?> type : instrumentation.getAllLoadedClasses()) {
                if (PINS.containsKey(internal(type)) && !bridge.acceptedClass(type)) throw invalid();
            }
            installed = true;
        } finally {
            if (!installed) {
                active = null;
                if (retainedOrigins != null) retainedOrigins.close();
                for (GuardedRead handle : handles) try { handle.close(); } catch (Throwable ignored) { }
            }
        }
    }

    @Override
    public byte[] transform(Module module, ClassLoader loader, String name, Class<?> redefined,
                            ProtectionDomain domain, byte[] bytes) {
        if (name == null || !PINS.containsKey(name)) return null;
        try {
            if (redefined != null || !attempted.add(name) || bytes == null || !sha256(bytes).equals(PINS.get(name))) throw invalid();
            byte[] changed = null;
            if (name.equals(ClassPatcher.TARGET)) {
                origins.producer(module, loader, domain);
                changed = ClassPatcher.rewrite(bytes, descriptor.order() != null);
                Module helper = DatapackBridge.class.getModule();
                instrumentation.redefineModule(module, Set.of(helper), Map.of(), Map.of(), Set.of(), Map.of());
            } else if (name.startsWith("cpw/mods/modlauncher/")) {
                origins.modlauncher(module, domain);
            } else {
                origins.secure(module, domain);
            }
            accepted.put(name, new Proof(module, loader, source(domain)));
            if (name.equals(ClassPatcher.TARGET)) patched = true;
            return changed;
        } catch (Throwable error) {
            refuse("TARGET");
            return new byte[] {0};
        }
    }

    /** Called only by the inserted instruction in the accepted private factory. */
    public static Path route(Object receiver, Path original) {
        DatapackBridge bridge = active;
        if (bridge == null || !bridge.caller(receiver)) throw invalid();
        if (original == null) throw invalid();
        if (original.getFileSystem() != FileSystems.getDefault()) {
            bridge.ignored.incrementAndGet();
            return original;
        }
        // No realpath/exists/hash of the original: it may have changed or
        // disappeared since selection. Its lexical path is the lookup key.
        GuardedPack selected = bridge.selected.get(original.toAbsolutePath().normalize());
        if (selected == null) {
            bridge.ignored.incrementAndGet();
            return original;
        }
        try {
            for (GuardedRead guard : bridge.provenance) guard.verifyUnchanged();
            selected.guard().verifyUnchanged();
            bridge.routed.incrementAndGet();
            return selected.pack().retained();
        } catch (Throwable error) {
            refuse("INPUT");
            throw invalid();
        }
    }

    /** Replaces only the exact selected ordering File argument before the original constructor body. */
    public static File routeOrder(Path folder, Object packType, File original) {
        DatapackBridge bridge = active;
        if (bridge == null) throw invalid();
        StackWalker.StackFrame frame = bridge.orderCaller();
        DatapackDescriptor.Order order = bridge.descriptor.order();
        if (!serverData(frame, packType) || folder == null || original == null || original.getClass() != File.class
                || folder.getFileSystem() != FileSystems.getDefault() || !folder.isAbsolute()
                || !folder.normalize().equals(folder)
                || !folder.equals(bridge.descriptor.instance().resolve("config/paxi/datapacks"))) {
            bridge.orderIgnored.incrementAndGet();
            return original;
        }
        Path source = original.toPath();
        if (!source.isAbsolute() || !source.normalize().equals(source) || !source.equals(order.source())) {
            bridge.orderIgnored.incrementAndGet();
            return original;
        }
        try {
            for (GuardedRead guard : bridge.provenance) guard.verifyUnchanged();
            bridge.ordering.verifyUnchanged();
            bridge.orderRouted.incrementAndGet();
            // Paxi still owns discovery, resolution and ordering semantics.
            // In particular, a basename can resolve under the game directory.
            return order.retained().toFile();
        } catch (Throwable error) {
            refuse("ORDER_INPUT");
            throw invalid();
        }
    }

    private StackWalker.StackFrame orderCaller() {
        List<StackWalker.StackFrame> frames = WALKER.walk(stream -> stream
                .dropWhile(frame -> frame.getDeclaringClass() == DatapackBridge.class).limit(1).toList());
        if (patched && ordering != null && !frames.isEmpty()) {
            StackWalker.StackFrame frame = frames.get(0);
            if (internal(frame.getDeclaringClass()).equals(ClassPatcher.TARGET)
                    && frame.getMethodName().equals("<init>") && frame.getDescriptor().equals(ClassPatcher.CONSTRUCTOR)
                    && frame.getByteCodeIndex() == 3 && acceptedClass(frame.getDeclaringClass())) return frame;
        }
        orderRejected.incrementAndGet();
        throw invalid();
    }

    private static boolean serverData(StackWalker.StackFrame frame, Object value) {
        if (!(value instanceof Enum<?> packType) || !packType.name().equals("SERVER_DATA")) return false;
        Class<?> type = packType.getDeclaringClass();
        // The StackWalker method type resolves the actual typed constructor
        // parameter in the accepted defining loader; a matching enum label is
        // insufficient. The unrelated resource-pack constructor passes through.
        return type.getName().equals("net.minecraft.server.packs.PackType")
                && type == frame.getMethodType().parameterType(1)
                && type.getClassLoader() == frame.getDeclaringClass().getClassLoader()
                && type.getModule().isNamed() && "minecraft".equals(type.getModule().getName());
    }

    private boolean caller(Object receiver) {
        List<StackWalker.StackFrame> frames = WALKER.walk(stream -> stream
                .dropWhile(frame -> frame.getDeclaringClass() == DatapackBridge.class).limit(1).toList());
        boolean valid = patched && receiver != null && !frames.isEmpty();
        if (valid) {
            StackWalker.StackFrame frame = frames.get(0);
            valid = frame.getDeclaringClass() == receiver.getClass()
                    && internal(frame.getDeclaringClass()).equals(ClassPatcher.TARGET)
                    && frame.getMethodName().equals(ClassPatcher.METHOD)
                    && frame.getDescriptor().equals(ClassPatcher.DESCRIPTOR)
                    && frame.getByteCodeIndex() == 2 && acceptedClass(frame.getDeclaringClass());
        }
        if (!valid) rejected.incrementAndGet();
        return valid;
    }

    private boolean acceptedClass(Class<?> type) {
        try {
            Proof proof = accepted.get(internal(type));
            return proof != null && proof.module() == type.getModule() && proof.loader() == type.getClassLoader()
                    && proof.source().equals(source(type.getProtectionDomain()));
        } catch (Throwable error) { return false; }
    }

    private static String internal(Class<?> type) { return type.getName().replace('.', '/'); }
    private static String source(ProtectionDomain domain) {
        if (domain == null || domain.getCodeSource() == null || domain.getCodeSource().getLocation() == null) throw invalid();
        return domain.getCodeSource().getLocation().toExternalForm();
    }

    /**
     * Read-only retained-file lookup for the separately authenticated world
     * observer. A path match alone is never a resource-load or world receipt.
     * Unknown paths return an empty map; unavailable authority throws so it
     * cannot be mistaken for an observed inventory containing no known ZIPs.
     */
    public static Map<String, Object> retainedOrigin(String run, String profile, int slot, String snapshot,
                                                      Path inputs, Path retained, String agentSHA, String configSHA) {
        DatapackBridge bridge = active;
        if (bridge == null || bridge.retainedOrigins == null) {
            throw new IllegalStateException("Retained datapack origin unavailable");
        }
        return bridge.retainedOrigins.lookup(run, profile, slot, snapshot, inputs, retained, agentSHA, configSHA);
    }

    /** Test-driver diagnostics; path selection is not a resource-read receipt. */
    public static Map<String, Object> diagnostics() {
        DatapackBridge bridge = active;
        if (bridge == null) return Map.of("started", false, "patched", false);
        return Map.of("started", true, "patched", bridge.patched, "selected", bridge.selected.size(),
                "retainedGuards", bridge.retained.size(), "acceptedClasses", bridge.accepted.size(),
                "routed", bridge.routed.get(), "ignored", bridge.ignored.get(), "rejected", bridge.rejected.get(),
                "runtimeConsumption", "unconfirmed");
    }

    /** Constructor selection is not evidence that Paxi parsed the input or selected a pack. */
    public static Map<String, Object> orderingDiagnostics() {
        DatapackBridge bridge = active;
        if (bridge == null) return Map.of("configured", false);
        return Map.of("configured", bridge.ordering != null, "routed", bridge.orderRouted.get(),
                "ignored", bridge.orderIgnored.get(), "rejected", bridge.orderRejected.get(),
                "runtimeConsumption", "unconfirmed", "discovery", "unconfirmed",
                "repositorySelection", "unconfirmed", "effectiveOrder", "unconfirmed");
    }

    static GuardedRead retainOrder(DatapackDescriptor.Order order, List<DatapackDescriptor.Pack> packs) throws Exception {
        GuardedRead guard = GuardedRead.open(order.retained());
        boolean retained = false;
        try {
            if (order.size() <= 0 || order.size() > DatapackDescriptor.MAX_ORDER || guard.before().size() != order.size()) throw invalid();
            byte[] raw = guard.input().readNBytes(DatapackDescriptor.MAX_ORDER + 1);
            guard.verifyUnchanged();
            if (raw.length != order.size() || !sha256(raw).equals(order.sha256())) throw invalid();
            OrderInput.names(raw, packs);
            retained = true;
            return guard;
        } finally { if (!retained) guard.close(); }
    }

    static GuardedRead retainVerified(Path path, String expected, long exactSize) throws Exception {
        GuardedRead guard = GuardedRead.open(path);
        boolean retained = false;
        try {
            if (guard.before().size() != exactSize || exactSize <= 0 || exactSize > DatapackDescriptor.MAX_FILE) throw invalid();
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            InputStream input = guard.input();
            byte[] buffer = new byte[16384]; long size = 0; int count;
            while ((count = input.read(buffer)) >= 0) {
                size += count; if (size > exactSize) throw invalid(); digest.update(buffer, 0, count);
            }
            guard.verifyUnchanged();
            if (size != exactSize || !HexFormat.of().formatHex(digest.digest()).equals(expected)) throw invalid();
            retained = true; return guard;
        } finally { if (!retained) guard.close(); }
    }

    static byte[] read(Path path, int maximum) throws Exception {
        try (GuardedRead guard = GuardedRead.open(path)) {
            if (guard.before().size() <= 0 || guard.before().size() > maximum) throw invalid();
            byte[] bytes = guard.input().readNBytes(maximum + 1); guard.verifyUnchanged();
            if (bytes.length != guard.before().size()) throw invalid(); return bytes;
        }
    }

    static BasicFileAttributes ordinary(Path path, boolean directory) throws Exception {
        Path current = path.getRoot();
        if (current == null || path.getFileSystem() != FileSystems.getDefault() || !path.normalize().equals(path)) throw invalid();
        BasicFileAttributes result = null;
        for (Path component : path) {
            current = current.resolve(component);
            result = Files.readAttributes(current, BasicFileAttributes.class, LinkOption.NOFOLLOW_LINKS);
            boolean last = current.equals(path);
            if (result.isSymbolicLink() || result.isOther() || (last && !directory ? !result.isRegularFile() : !result.isDirectory())
                    || !current.toRealPath().equals(current.toRealPath(LinkOption.NOFOLLOW_LINKS))) throw invalid();
        }
        if (result == null || !path.toRealPath().equals(path)) throw invalid();
        if (!directory && Files.getFileStore(path).supportsFileAttributeView("unix")) {
            Object links = Files.getAttribute(path, "unix:nlink", LinkOption.NOFOLLOW_LINKS);
            if (!(links instanceof Number count) || count.longValue() != 1) throw invalid();
        }
        return result;
    }

    public static String sha256(byte[] bytes) throws Exception {
        return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes));
    }

    private static IllegalStateException invalid() { return new IllegalStateException("Selected datapack route refused"); }
    private static void refuse(String reason) {
        System.err.println("BlockHarbor datapack route refused (" + reason + ").");
        Runtime.getRuntime().halt(88);
    }
}
