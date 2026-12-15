package blockharbor.execution.script.bridge;

import java.io.BufferedReader;
import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.lang.instrument.ClassFileTransformer;
import java.lang.instrument.Instrumentation;
import java.nio.charset.StandardCharsets;
import java.nio.file.FileSystems;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.attribute.BasicFileAttributes;
import java.security.MessageDigest;
import java.security.ProtectionDomain;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.HexFormat;
import java.util.IdentityHashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicLong;

/** Exact stock KubeJS consumer route; a successful read alone never proves evaluation. */
public final class ScriptBridge implements ClassFileTransformer {
    public static final Map<String, String> PINS = Map.ofEntries(
            Map.entry("dev/latvian/mods/kubejs/script/ScriptFile", "17acd5cc5453b06c0d011c78dad8e3e78298b47e9d4f4bb3c366e1a4bf844110"),
            Map.entry("dev/latvian/mods/kubejs/script/ScriptFileInfo", "5df9ed7f4578a1705e253e7f7b4340cada0f8be0e6ef9c985e0d9f7893c9c224"),
            Map.entry("dev/latvian/mods/kubejs/script/ScriptPack", "3208a9d56cbd17eaf226b1f73c4df21f040f12576db11829a40668b6ca40d627"),
            Map.entry("dev/latvian/mods/kubejs/script/ScriptPackInfo", "2f44978cab423be79b92e28bade546b3b51150df917949bc7a7ef4ba037baccf"),
            Map.entry("dev/latvian/mods/kubejs/script/ScriptManager", "fa7aa1cc217acebdaf720645d37b973e9ed24f7c818fb5d62cc808a472fe4fb3"),
            Map.entry("dev/latvian/mods/kubejs/script/ScriptType", "25f71f8e9bcbc5d817c5431607db1873a83f9b9717bf2fea88936ddcf1fb44e7"),
            Map.entry("dev/latvian/mods/kubejs/script/KubeJSContext", "26a40dd91503bf3f32f4fdc11b16326ce6988648f8195fa226ce3c7619ec0c0f"),
            Map.entry("dev/latvian/mods/kubejs/StartupScriptManager", "0300de682fbef1163eef7ec23d78c3896c5317816863d33ffdbeb7e8beb6162f"),
            Map.entry("dev/latvian/mods/kubejs/client/ClientScriptManager", "ac48cced005545b455dc1334de3d7dc3ca72c238c0443c7b9f3e8ee47aacc7e3"),
            Map.entry("dev/latvian/mods/kubejs/server/ServerScriptManager", "16b34c538817008adb13c6987ea5228de8d7d438074a6c2162afd720ef4808fd"),
            Map.entry("dev/latvian/mods/kubejs/plugin/builtin/wrapper/StringUtilsWrapper", "697398a6409181e9d90146f1173d258f5787e09a8533d5daf2e349d8202866c2"),
            Map.entry("dev/latvian/mods/rhino/Context", "37d204f28bad7829c0abd64c27b096c27a0946bc1681288ae568a65fafc6d254"),
            Map.entry("dev/latvian/mods/rhino/ContextFactory", "4897c69676edb13388ccab8ab83f1c0911cb9d915eb428caeb112f717401c8c8"),
            Map.entry("cpw/mods/cl/ModuleClassLoader", "1ea195fe3b32c95e7232f49c14750b9245a664e3b66c89e298c31371d8b36376"),
            Map.entry("cpw/mods/modlauncher/TransformingClassLoader", "3ac745235b923c54341d42010d69b904039635f77485add157cc234fa8511288"),
            Map.entry("cpw/mods/niofs/union/UnionFileSystem", "f08bb177b6950b7a6c47a8db5a0a814293d180b01bfbbdf28eeffe546f66645f"),
            Map.entry("cpw/mods/niofs/union/UnionFileSystemProvider", "7d007396baf8b4576d281926451dcf540d7c452997483d340d2c8ecaa5020bb1"),
            Map.entry("cpw/mods/niofs/union/UnionPath", "dcf7c552e2f3a59ad0d3bab64ed5d91717a49087ea7042f859415b2bbf8fcdcf"));
    private static final AtomicBoolean STARTED = new AtomicBoolean();
    private static final StackWalker WALKER = StackWalker.getInstance(StackWalker.Option.RETAIN_CLASS_REFERENCE);
    private static volatile ScriptBridge active;
    private final ScriptDescriptor descriptor;
    private final Instrumentation instrumentation;
    private final OriginGuard origins;
    private final List<GuardedRead> guards;
    private final Map<Path, Selected> selected;
    private final Map<String, Proof> accepted = new ConcurrentHashMap<>();
    private final Set<String> attempted = ConcurrentHashMap.newKeySet();
    private final Set<String> patched = ConcurrentHashMap.newKeySet();
    private final ScriptState state;
    private final ScriptWriter writer;
    private final ScriptWorldState world = new ScriptWorldState();
    private final ScriptWorldOrigin worldOrigin;
    private ScriptWorldState.Snapshot previousWorld = ScriptWorldState.UNAVAILABLE;
    private final ThreadLocal<Capture> current = new ThreadLocal<>();
    private final Map<String, Capture> captures = new ConcurrentHashMap<>();
    private final AtomicLong routed = new AtomicLong(), ignored = new AtomicLong(), rejected = new AtomicLong();
    private final AtomicLong worldCallbacks = new AtomicLong();
    private volatile boolean disabled;
    private record Selected(ScriptDescriptor.Source source, byte[] bytes, GuardedRead guard) { }
    private record Proof(Module module, ClassLoader loader, String source) { }
    private record Evaluation(Capture capture, ScriptState.Entry entry, Object receiver) { }
    private static final class Capture {
        final ScriptState.Capture state;
        final Map<Path, ScriptState.Entry> reads = new HashMap<>();
        final Set<Path> unknownReads = new HashSet<>();
        final Map<Object, ScriptState.Entry> files = new IdentityHashMap<>();
        volatile List<Object> signature;
        Capture(ScriptState.Capture state) { this.state = state; }
    }

    private ScriptBridge(ScriptDescriptor descriptor, Instrumentation instrumentation, List<GuardedRead> guards,
                         Map<Path, Selected> selected) throws Exception {
        this.descriptor = descriptor; this.instrumentation = instrumentation; this.guards = List.copyOf(guards);
        this.selected = Map.copyOf(selected); this.origins = new OriginGuard(descriptor, instrumentation, this::acceptedClass);
        this.state = new ScriptState(descriptor.sources()); this.writer = new ScriptWriter(descriptor);
        this.worldOrigin = new ScriptWorldOrigin(descriptor.world());
    }

    public static void start(String option, Instrumentation instrumentation, Path agent) throws Exception {
        List<GuardedRead> guards = new ArrayList<>(); boolean installed = false;
        try {
            if (!STARTED.compareAndSet(false, true) || ScriptBridge.class.getClassLoader() != null || instrumentation == null) throw invalid();
            ScriptDescriptor d = ScriptDescriptor.read(option);
            if (!agent.equals(d.file().getParent().resolve("script-route.jar"))) throw invalid();
            ordinary(agent, false);
            for (Class<?> type : instrumentation.getAllLoadedClasses()) if (PINS.containsKey(internal(type))
                    || d.world() != null && ScriptWorldOrigin.NAME.equals(internal(type))) throw invalid();
            guards.add(retainVerified(d.producer(), ScriptDescriptor.PRODUCER_SHA, ScriptDescriptor.PRODUCER_SIZE));
            guards.add(retainVerified(d.dependency(), ScriptDescriptor.DEPENDENCY_SHA, ScriptDescriptor.DEPENDENCY_SIZE));
            guards.add(retainVerified(d.secure(), OriginGuard.SECURE_SHA, OriginGuard.SECURE_SIZE));
            guards.add(retainVerified(d.modlauncher(), OriginGuard.LAUNCHER_SHA, OriginGuard.LAUNCHER_SIZE));
            if (d.world() != null) guards.add(retainVerified(d.world(), d.worldSha256(), Files.size(d.world())));
            for (Map.Entry<String, String> pin : PINS.entrySet()) {
                Path origin = pin.getKey().startsWith("dev/latvian/mods/kubejs/") ? d.producer()
                        : pin.getKey().startsWith("dev/latvian/mods/rhino/") ? d.dependency()
                        : pin.getKey().startsWith("cpw/mods/modlauncher/") ? d.modlauncher() : d.secure();
                if (!sha256(OriginGuard.entry(origin, pin.getKey() + ".class", 1024 * 1024)).equals(pin.getValue())) throw invalid();
            }
            Map<Path, Selected> selected = new HashMap<>();
            for (ScriptDescriptor.Source source : d.sources()) {
                GuardedRead guard = retainVerified(source.retained(), source.sha256(), source.size()); guards.add(guard);
                byte[] bytes = read(source.retained(), ScriptDescriptor.MAX_FILE);
                if (!sha256(bytes).equals(source.sha256()) || bytes.length != source.size()) throw invalid();
                if (selected.put(source.source(), new Selected(source, bytes, guard)) != null) throw invalid();
            }
            ScriptBridge bridge = new ScriptBridge(d, instrumentation, guards, selected); active = bridge;
            instrumentation.addTransformer(bridge, false);
            for (Class<?> type : instrumentation.getAllLoadedClasses()) if (PINS.containsKey(internal(type)) && !bridge.acceptedClass(type)) throw invalid();
            bridge.publish();
            Thread heartbeat = new Thread(bridge::heartbeat, "BlockHarbor script observation"); heartbeat.setDaemon(true); heartbeat.start();
            installed = true;
        } finally {
            if (!installed) { active = null; for (GuardedRead guard : guards) try { guard.close(); } catch (Throwable ignored) { } }
        }
    }

    @Override public byte[] transform(Module module, ClassLoader loader, String name, Class<?> redefined,
                                      ProtectionDomain domain, byte[] bytes) {
        if (name == null || disabled) return null;
        if (ScriptWorldOrigin.NAME.equals(name) && descriptor.world() != null) {
            try {
                if (domain != null && domain.getCodeSource() != null) throw invalid();
                worldOrigin.definition(module, loader, redefined, bytes);
            }
            catch (Throwable ignored) { disable(); }
            return null;
        }
        if (!PINS.containsKey(name)) return null;
        try {
            if (redefined != null || !attempted.add(name) || bytes == null || !sha256(bytes).equals(PINS.get(name))) throw invalid();
            byte[] changed = null;
            if (name.startsWith("dev/latvian/")) {
                origins.producer(module, loader, domain, name.startsWith("dev/latvian/mods/rhino/"));
                Module helper = ScriptBridge.class.getModule(); String pack = name.substring(0, name.lastIndexOf('/')).replace('/', '.');
                instrumentation.redefineModule(module, Set.of(helper), Map.of(pack, Set.of(helper)), Map.of(pack, Set.of(helper)), Set.of(), Map.of());
                if (name.equals(ScriptPatcher.FILE) || name.equals(ScriptPatcher.MANAGER)) changed = ScriptPatcher.rewrite(bytes, name);
            } else if (name.startsWith("cpw/mods/modlauncher/")) origins.modlauncher(module, domain);
            else origins.secure(module, domain);
            accepted.put(name, new Proof(module, loader, source(domain))); if (changed != null) patched.add(name); return changed;
        } catch (Throwable error) { disable(); return null; }
    }

    /** Exact constructor call; source lookup never resolves the mutable original. */
    public static List<String> readLines(Path original) throws IOException {
        ScriptBridge bridge = active;
        if (bridge == null || !bridge.caller(ScriptPatcher.FILE, "<init>", ScriptPatcher.CONSTRUCTOR, 63)) throw new IOException("Unbound script source read");
        if (original == null) throw new NullPointerException("path");
        Path key = original.getFileSystem() == FileSystems.getDefault() ? original.toAbsolutePath().normalize() : null;
        Selected source = key == null ? null : bridge.selected.get(key);
        Capture capture = bridge.current.get();
        if (source == null) {
            bridge.ignored.incrementAndGet();
            if (capture != null && (key == null || capture.unknownReads.add(key))) bridge.state.unknown(capture.state);
            return Files.readAllLines(original);
        }
        try {
            source.guard().verifyUnchanged();
            List<String> lines = new ArrayList<>();
            try (BufferedReader reader = new BufferedReader(new InputStreamReader(new ByteArrayInputStream(source.bytes()), StandardCharsets.UTF_8.newDecoder()))) {
                String line; while ((line = reader.readLine()) != null) lines.add(line);
            }
            bridge.routed.incrementAndGet();
            if (capture != null) {
                ScriptState.Entry entry = bridge.state.read(capture.state, source.source());
                if (entry != null && capture.reads.put(key, entry) != null) capture.state.invalid = true;
            }
            return lines;
        } catch (Exception error) { bridge.disable(); throw new IOException("Selected script input unavailable", error); }
    }

    static Object enter(Object receiver, int kind) throws Exception {
        ScriptBridge bridge = active;
        if (bridge == null || bridge.disabled) return null;
        String target = kind == 1 ? ScriptPatcher.FILE : ScriptPatcher.MANAGER;
        String method = kind == 1 ? "load" : kind == 2 ? "unload" : "reload";
        if (!bridge.caller(target, method, kind == 1 ? ScriptPatcher.LOAD : "()V", 2)) throw invalid();
        if (kind == 1) {
            if (!bridge.typed(receiver, ScriptPatcher.FILE)) throw invalid();
            Object pack = bridge.field(receiver, "pack", "dev/latvian/mods/kubejs/script/ScriptPack");
            Object manager = pack.getClass().getField("manager").get(pack);
            Capture capture = bridge.current.get();
            if (capture == null || capture.state.manager != manager) {
                bridge.state.unload(manager, bridge.scope(manager)); bridge.publish(); return null;
            }
            ScriptState.Entry entry = capture.files.get(receiver);
            if (entry == null) {
                if (capture.unknownReads.add(bridge.filePath(receiver))) bridge.state.unknown(capture.state);
                return null;
            }
            if (!bridge.state.evaluating(capture.state, entry, bridge.textDigest(receiver))) return null;
            return new Evaluation(capture, entry, receiver);
        }
        String scope = bridge.scope(receiver); Capture current = bridge.current.get();
        if (kind == 2) {
            if (current == null || current.state.manager != receiver) { bridge.state.unload(receiver, scope); bridge.publish(); }
            return null;
        }
        if (kind != 0) throw invalid();
        if (current != null) { current.state.invalid = true; bridge.current.remove(); }
        Capture capture = new Capture(bridge.state.begin(receiver, scope));
        bridge.current.set(capture); bridge.captures.put(scope, capture); bridge.publish(); return capture;
    }

    static void finish(Object token, Object receiver, boolean success) throws Exception {
        ScriptBridge bridge = active;
        if (bridge == null || token == null) return;
        if (token instanceof Evaluation eval) {
            if (!bridge.caller(ScriptPatcher.FILE, "load", ScriptPatcher.LOAD, success ? 14 : 22)
                    || eval.receiver() != receiver || bridge.current.get() != eval.capture()) throw invalid();
            bridge.state.evaluated(eval.capture().state, eval.entry(), success); return;
        }
        if (!(token instanceof Capture capture) || capture.state.manager != receiver
                || !bridge.caller(ScriptPatcher.MANAGER, "reload", "()V", success ? 13 : 21)) throw invalid();
        if (bridge.current.get() != capture) { capture.state.invalid = true; bridge.publish(); return; }
        try { if (success) capture.signature = bridge.managerSignature(capture, true); }
        finally { bridge.current.remove(); bridge.state.finish(capture.state, success); bridge.publish(); }
    }

    static void skipped(Object receiver, String reason) throws Exception {
        ScriptBridge bridge = active;
        if (bridge == null || bridge.disabled) return;
        if (!bridge.caller(ScriptPatcher.FILE, "skipLoading", "()Ljava/lang/String;", 7) || !bridge.typed(receiver, ScriptPatcher.FILE)) throw invalid();
        Capture capture = bridge.current.get();
        if (capture == null) return;
        Object pack = bridge.field(receiver, "pack", "dev/latvian/mods/kubejs/script/ScriptPack");
        if (pack.getClass().getField("manager").get(pack) != capture.state.manager) { bridge.state.unknown(capture.state); return; }
        Path path = bridge.filePath(receiver); ScriptState.Entry entry = capture.reads.get(path);
        if (entry == null) return;
        if (capture.files.put(receiver, entry) != null) { capture.state.invalid = true; return; }
        bridge.state.filtered(capture.state, entry, bridge.textDigest(receiver), reason != null && !reason.isEmpty());
    }

    private List<Object> managerSignature(Capture capture, boolean qualify) throws Exception {
        Object raw = capture.state.manager.getClass().getField("packs").get(capture.state.manager);
        if (!(raw instanceof Map<?, ?> packs) || raw.getClass() != LinkedHashMap.class || packs.size() > 128) throw invalid();
        List<Object> result = new ArrayList<>(); Set<Path> found = new HashSet<>(); int count = 0;
        for (Object pack : packs.values()) {
            if (!typed(pack, "dev/latvian/mods/kubejs/script/ScriptPack") || pack.getClass().getField("manager").get(pack) != capture.state.manager) throw invalid();
            result.add(pack); Object info = field(pack, "info", "dev/latvian/mods/kubejs/script/ScriptPackInfo"); result.add(info);
            Object rawInfos = info.getClass().getField("scripts").get(info);
            if (!(rawInfos instanceof List<?> infos) || rawInfos.getClass() != ArrayList.class || infos.size() > 4096) throw invalid();
            for (Object fileInfo : infos) {
                if (!typed(fileInfo, "dev/latvian/mods/kubejs/script/ScriptFileInfo") || ++count > 4096) throw invalid();
                Object rawPath = fileInfo.getClass().getField("path").get(fileInfo);
                if (!(rawPath instanceof Path path)) throw invalid();
                result.add(fileInfo); result.add(path);
                Path key = path.getFileSystem() == FileSystems.getDefault() ? path.toAbsolutePath().normalize() : null;
                if (key == null || !found.add(key)) { if (qualify) state.unknown(capture.state); }
                else if (qualify && !capture.reads.containsKey(key) && !capture.unknownReads.contains(key)) state.unknown(capture.state);
            }
            Object rawFiles = pack.getClass().getField("scripts").get(pack);
            if (!(rawFiles instanceof List<?> files) || rawFiles.getClass() != ArrayList.class || files.size() > 4096) throw invalid();
            for (Object file : files) {
                if (!typed(file, ScriptPatcher.FILE)) throw invalid(); result.add(file);
                if (qualify && !capture.files.containsKey(file) && capture.unknownReads.add(filePath(file))) state.unknown(capture.state);
            }
        }
        if (qualify) for (Path path : capture.reads.keySet()) if (!found.contains(path)) capture.state.invalid = true;
        return List.copyOf(result);
    }

    private String scope(Object manager) throws Exception {
        if (!acceptedClass(manager.getClass()) || !Set.of("dev/latvian/mods/kubejs/StartupScriptManager",
                "dev/latvian/mods/kubejs/client/ClientScriptManager", "dev/latvian/mods/kubejs/server/ServerScriptManager",
                ScriptPatcher.MANAGER).contains(internal(manager.getClass()))) throw invalid();
        Object value = field(manager, "scriptType", "dev/latvian/mods/kubejs/script/ScriptType");
        if (!(value instanceof Enum<?> type)) throw invalid();
        String scope = type.name().toLowerCase(java.util.Locale.ROOT);
        if (!ScriptDescriptor.SCOPES.contains(scope)) throw invalid(); return scope;
    }
    private Path filePath(Object file) throws Exception {
        Object info = field(file, "info", "dev/latvian/mods/kubejs/script/ScriptFileInfo");
        Object raw = info.getClass().getField("path").get(info);
        if (!(raw instanceof Path path) || path.getFileSystem() != FileSystems.getDefault()) throw invalid();
        return path.toAbsolutePath().normalize();
    }
    private String textDigest(Object file) throws Exception {
        Object raw = file.getClass().getField("lines").get(file);
        if (!(raw instanceof String[] lines) || lines.length > ScriptDescriptor.MAX_FILE) throw invalid();
        long length = 0; for (String line : lines) { if (line == null || (length += line.length()) > ScriptDescriptor.MAX_FILE) throw invalid(); }
        return sha256(String.join("\n", lines).getBytes(StandardCharsets.UTF_8));
    }
    private Object field(Object receiver, String name, String expected) throws Exception {
        Object value = receiver.getClass().getField(name).get(receiver); if (!typed(value, expected)) throw invalid(); return value;
    }
    private boolean typed(Object value, String name) { return value != null && internal(value.getClass()).equals(name) && acceptedClass(value.getClass()); }
    private boolean caller(String type, String method, String descriptor, int bci) {
        List<StackWalker.StackFrame> frames = WALKER.walk(stream -> stream.dropWhile(frame -> frame.getDeclaringClass() == ScriptBridge.class
                || frame.getDeclaringClass() == ScriptHooks.class).limit(1).toList());
        boolean valid = !frames.isEmpty();
        if (valid) { var frame = frames.getFirst(); valid = patched.contains(type) && internal(frame.getDeclaringClass()).equals(type)
                && frame.getMethodName().equals(method) && frame.getDescriptor().equals(descriptor)
                && frame.getByteCodeIndex() == bci && acceptedClass(frame.getDeclaringClass()); }
        if (!valid) rejected.incrementAndGet(); return valid;
    }
    private boolean acceptedClass(Class<?> type) {
        if (type == null) return false;
        try { Proof proof = accepted.get(internal(type)); return proof != null && proof.module() == type.getModule()
                && proof.loader() == type.getClassLoader() && proof.source().equals(source(type.getProtectionDomain())); }
        catch (Throwable ignored) { return false; }
    }
    private static String internal(Class<?> type) { return type.getName().replace('.', '/'); }
    private static String source(ProtectionDomain domain) {
        if (domain == null || domain.getCodeSource() == null || domain.getCodeSource().getLocation() == null) throw invalid();
        return domain.getCodeSource().getLocation().toExternalForm();
    }
    private void heartbeat() {
        while (!Thread.currentThread().isInterrupted()) {
            try { Thread.sleep(1000); for (GuardedRead guard : guards) guard.verifyUnchanged();
                for (Capture capture : captures.values()) if (capture.state.finished && !capture.state.invalid && capture.signature != null
                        && !sameIdentityList(capture.signature, managerSignature(capture, false))) capture.state.invalid = true;
                publish();
            } catch (InterruptedException stopped) { Thread.currentThread().interrupt(); return; }
            catch (Throwable error) { disable(); }
        }
    }
    private static boolean sameIdentityList(List<Object> left, List<Object> right) {
        if (left.size() != right.size()) return false;
        for (int i = 0; i < left.size(); i++) {
            Object a = left.get(i), b = right.get(i);
            if (a instanceof Path path ? !path.equals(b) : a != b) return false;
        }
        return true;
    }
    /** Authenticated optional fanout; no call goes back into the world observer. */
    public static void bindWorld(Object server, String session, Object managers, long resourceGeneration) {
        ScriptBridge bridge = active;
        if (bridge == null || bridge.disabled || bridge.descriptor.world() == null) return;
        try {
            var caller = WALKER.walk(stream -> stream.skip(1).findFirst().orElseThrow());
            Class<?> type = caller.getDeclaringClass();
            if (type.getClassLoader() != null || !type.getName().equals("blockharbor.execution.world.bridge.WorldBridge")
                    || !caller.getMethodName().equals("scriptWorld")
                    || !bridge.worldOrigin.accepts(type)) return;
            bridge.worldCallbacks.incrementAndGet();
            synchronized (bridge.state) {
                Capture capture = bridge.captures.get("server");
                ScriptState.Snapshot scope = bridge.state.snapshots().get("server");
                Object scriptManager = null;
                if (server != null && managers != null && capture != null && scope.status().equals("observed")) {
                    Class<?> resourceType = managers.getClass();
                    if (!resourceType.getName().equals("net.minecraft.server.ReloadableServerResources")
                            || !"minecraft".equals(resourceType.getModule().getName())
                            || resourceType.getClassLoader() != capture.state.manager.getClass().getClassLoader()) throw invalid();
                    var field = resourceType.getDeclaredField("kjs$serverScriptManager");
                    if (!field.trySetAccessible() || java.lang.reflect.Modifier.isStatic(field.getModifiers())) throw invalid();
                    scriptManager = field.get(managers);
                    if (!bridge.typed(scriptManager, "dev/latvian/mods/kubejs/server/ServerScriptManager")
                            || scriptManager != capture.state.manager) scriptManager = null;
                }
                if (scriptManager == null || session == null || !session.matches("[a-f0-9]{32}") || resourceGeneration < 1) {
                    bridge.world.bind(null, null, null, null, 0, 0, System.nanoTime());
                } else bridge.world.bind(server, session, managers, scriptManager, resourceGeneration, scope.generation(), System.nanoTime());
            }
        } catch (Throwable ignored) {
            synchronized (bridge.state) {
                bridge.world.bind(null, null, null, null, 0, 0, System.nanoTime());
            }
        }
    }
    private void publish() throws Exception {
        synchronized (state) {
            Map<String, ScriptState.Snapshot> scopes = state.snapshots();
            Capture capture = captures.get("server");
            ScriptWorldState.Snapshot binding = world.snapshot(capture == null ? null : capture.state.manager, scopes.get("server"), System.nanoTime());
            if (!binding.equals(previousWorld)) { state.changed(); previousWorld = binding; }
            writer.publish(state.revision(), scopes, binding);
        }
    }
    private void disable() { disabled = true; state.disable(); try { publish(); } catch (Throwable ignored) { } }
    static void observerFailed() { ScriptBridge bridge = active; if (bridge != null) bridge.disable(); }
    public static Map<String, Object> diagnostics() {
        ScriptBridge bridge = active;
        if (bridge == null) return Map.of("started", false);
        return Map.of("started", true, "disabled", bridge.disabled, "patched", Set.copyOf(bridge.patched),
                "routed", bridge.routed.get(), "ignored", bridge.ignored.get(), "rejected", bridge.rejected.get(),
                "selected", bridge.selected.size(), "worldAssociation", "unconfirmed", "authenticatedWorldCallbacks", bridge.worldCallbacks.get());
    }

    static GuardedRead retainVerified(Path path, String expected, long exactSize) throws Exception {
        GuardedRead guard = GuardedRead.open(path);
        boolean retained = false;
        try {
            if (guard.before().size() != exactSize || exactSize < 0 || exactSize > 4L * 1024 * 1024) throw invalid();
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
            if (guard.before().size() < 0 || guard.before().size() > maximum) throw invalid();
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

    private static IllegalStateException invalid() { return new IllegalStateException("Selected script route refused"); }
}
