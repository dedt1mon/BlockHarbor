package blockharbor.execution.world.bridge;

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
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicLong;

/** Startup-only, exact producer observation. Every callback is non-throwing. */
public final class WorldBridge implements ClassFileTransformer {
    public static final String HOOKS = "net/neoforged/neoforge/client/ClientHooks";
    public static final String MINECRAFT = "net/minecraft/client/Minecraft";
    public static final String POST = "net/neoforged/neoforge/client/event/ClientTickEvent$Post";
    public static final String LOGIN = "net/neoforged/neoforge/client/event/ClientPlayerNetworkEvent$LoggingIn";
    public static final String LOGOUT = "net/neoforged/neoforge/client/event/ClientPlayerNetworkEvent$LoggingOut";
    public static final Map<String, String> PINS = Map.of(
            HOOKS, "a4f8d6145b6e98628a7ccccde23d9e09deb8ad785b627e4c68aa5f05e2bfab46",
            POST, "3e813322554184f0b128c3c7abced4759bc758ecfdbdf2968d675eb51e78fcf6",
            LOGIN, "642835f825b3ec14159139c869a998698b72ff5e1146d2967003eb675e34e08b",
            LOGOUT, "eb622ec6d03972326a057ebe39eb56e89ed1e4c83622fa4d4cc0001b4293a952",
            "cpw/mods/niofs/union/UnionFileSystem", "f08bb177b6950b7a6c47a8db5a0a814293d180b01bfbbdf28eeffe546f66645f",
            "cpw/mods/niofs/union/UnionFileSystemProvider", "7d007396baf8b4576d281926451dcf540d7c452997483d340d2c8ecaa5020bb1",
            "cpw/mods/niofs/union/UnionPath", "dcf7c552e2f3a59ad0d3bab64ed5d91717a49087ea7042f859415b2bbf8fcdcf");
    private static final AtomicBoolean STARTED = new AtomicBoolean();
    private static final StackWalker WALKER = StackWalker.getInstance(StackWalker.Option.RETAIN_CLASS_REFERENCE);
    private static volatile WorldBridge active;
    private final WorldDescriptor descriptor;
    private final Instrumentation instrumentation;
    private final List<GuardedRead> guards;
    private final OriginGuard origins;
    private final Map<String, Proof> accepted = new ConcurrentHashMap<>();
    private final Set<String> attempted = ConcurrentHashMap.newKeySet();
    private final Set<String> patched = ConcurrentHashMap.newKeySet();
    private final WorldState state = new WorldState();
    private final ReportWriter writer;
    private final ResourceObservation resources;
    private final InputOriginObservation inputOrigins;
    private final ServerConfigObservation serverConfigs;
    private final EffectiveResourceObservation effectiveResources;
    private final AtomicLong acceptedCallbacks = new AtomicLong(), rejectedCallbacks = new AtomicLong();
    private volatile boolean disabled, producerBound, clientBound;
    private volatile ClassLoader gameLoader;
    private volatile Module clientModule;
    private volatile String clientSource;
    private WorldAccess access;
    private java.lang.reflect.Method selectedConfigBinding;
    private boolean selectedConfigLookup;
    private java.lang.reflect.Method scriptBinding;
    private boolean scriptLookup;
    private java.lang.reflect.Method joinBinding;
    private boolean joinLookup;

    private WorldBridge(WorldDescriptor descriptor, Instrumentation instrumentation, List<GuardedRead> guards) throws Exception {
        this.descriptor = descriptor; this.instrumentation = instrumentation; this.guards = guards;
        this.origins = new OriginGuard(descriptor, instrumentation, this::acceptedClass, guards);
        this.writer = new ReportWriter(descriptor);
        this.resources = new ResourceObservation(this, descriptor);
        this.inputOrigins = new InputOriginObservation(this, descriptor, resources.state);
        this.serverConfigs = new ServerConfigObservation(this, descriptor);
        this.effectiveResources = new EffectiveResourceObservation(this, descriptor, resources.state);
    }

    public static void start(String option, Instrumentation instrumentation, Path agent) {
        List<GuardedRead> guards = Collections.synchronizedList(new ArrayList<>());
        boolean retained = false;
        try {
            if (!STARTED.compareAndSet(false, true) || WorldBridge.class.getClassLoader() != null || instrumentation == null) throw invalid();
            WorldDescriptor d = WorldDescriptor.read(option);
            if (!agent.equals(d.file().getParent().resolve("world-observer.jar"))) throw invalid();
            ordinary(agent, false);
            for (Class<?> type : instrumentation.getAllLoadedClasses()) {
                String name = type.getName().replace('.', '/');
                if (PINS.containsKey(name) || name.equals(MINECRAFT)) throw invalid();
            }
            guards.add(retainVerified(d.producer(), d.producerSHA(), 4L * 1024 * 1024));
            guards.add(retainVerified(d.client(), d.clientSHA(), WorldDescriptor.MAX_CLIENT));
            guards.add(retainVerified(d.clientSrg(), d.clientSrgSHA(), WorldDescriptor.MAX_CLIENT));
            guards.add(retainVerified(d.clientExtra(), d.clientExtraSHA(), WorldDescriptor.MAX_CLIENT));
            for (Map.Entry<String, String> pin : PINS.entrySet()) {
                if (pin.getKey().startsWith("net/")) {
                    byte[] bytes = OriginGuard.entry(d.producer(), pin.getKey() + ".class", 256 * 1024);
                    if (!sha256(bytes).equals(pin.getValue())) throw invalid();
                }
            }
            WorldBridge bridge = new WorldBridge(d, instrumentation, guards);
            if (d.protocolVersion() >= 2) for (Class<?> type : instrumentation.getAllLoadedClasses()) {
                if (ResourceObservation.PINS.containsKey(type.getName().replace('.', '/'))) bridge.resources.late();
            }
            bridge.inputOrigins.loadedClasses(instrumentation.getAllLoadedClasses());
            bridge.serverConfigs.loadedClasses(instrumentation.getAllLoadedClasses());
            bridge.effectiveResources.loadedClasses(instrumentation.getAllLoadedClasses());
            active = bridge;
            instrumentation.addTransformer(bridge, false);
            bridge.inputOrigins.loadedClasses(instrumentation.getAllLoadedClasses());
            bridge.serverConfigs.loadedClasses(instrumentation.getAllLoadedClasses());
            bridge.effectiveResources.loadedClasses(instrumentation.getAllLoadedClasses());
            bridge.writer.publish(bridge.state.snapshot(), System.nanoTime(), true);
            retained = true;
        } catch (Throwable error) { quiet(); }
        finally {
            if (!retained) {
                WorldBridge bridge = active;
                if (bridge != null) {
                    bridge.disabled = true; bridge.inputOrigins.close(); bridge.serverConfigs.close(); bridge.effectiveResources.close();
                }
                for (GuardedRead guard : guards) try { guard.close(); } catch (Throwable ignored) { }
            }
        }
    }

    @Override
    public byte[] transform(Module module, ClassLoader loader, String name, Class<?> redefined,
                            ProtectionDomain domain, byte[] bytes) {
        if (name == null) return null;
        // Optional consumers independently see the original JVM bytes. The
        // sole shared lifecycle target is pinned by both and patched by
        // neither; a future double rewrite is refused instead of composed
        // against another observer's unverified transformed input.
        byte[] effectiveBytes = !disabled && effectiveResources.handles(name)
                ? effectiveResources.transform(module, loader, name, redefined, domain, bytes) : null;
        byte[] configBytes = null;
        if (ServerConfigObservation.PINS.containsKey(name) && !disabled) {
            configBytes = serverConfigs.transform(module, loader, name, redefined, domain, bytes);
        }
        if (inputOrigins.handles(name)) {
            if (!disabled) inputOrigins.transform(module, loader, name, redefined, domain, bytes);
            return effectiveBytes != null ? effectiveBytes : configBytes;
        }
        if (ResourceObservation.PINS.containsKey(name)) {
            byte[] resourceBytes = disabled ? null : resources.transform(module, loader, name, redefined, domain, bytes);
            if (resourceBytes != null && configBytes != null) {
                resources.disable("overlapping-rewrite"); serverConfigs.disable("overlapping-rewrite");
                return null;
            }
            return resourceBytes != null ? resourceBytes : configBytes;
        }
        if (!PINS.containsKey(name) && !MINECRAFT.equals(name)) return effectiveBytes != null ? effectiveBytes : configBytes;
        if (disabled) return null;
        try {
            if (redefined != null || !attempted.add(name) || bytes == null) throw invalid();
            if (PINS.containsKey(name) && !sha256(bytes).equals(PINS.get(name))) throw invalid();
            if (name.startsWith("cpw/")) {
                origins.secure(module, domain);
                accepted.put(name, proof(module, loader, domain));
                return null;
            }
            bindLoader(loader);
            if (MINECRAFT.equals(name)) {
                origins.client(module, domain);
                clientModule = module; clientSource = source(domain);
                clientAccess(module);
                accepted.put(name, proof(module, loader, domain)); clientBound = true;
                return null;
            }
            origins.producer(module, domain);
            String packageName = name.substring(0, name.lastIndexOf('/')).replace('/', '.');
            access(module, Set.of(packageName));
            if (HOOKS.equals(name)) {
                accepted.put(name, proof(module, loader, domain)); producerBound = true;
                return null;
            }
            byte[] changed = ClassPatcher.rewrite(bytes, name);
            accepted.put(name, proof(module, loader, domain)); patched.add(name);
            return changed;
        } catch (Throwable error) { disable(); return null; }
    }

    private synchronized void bindLoader(ClassLoader loader) {
        loaderShape(loader);
        if (gameLoader == null) gameLoader = loader;
        else if (gameLoader != loader) throw invalid();
    }

    private static void loaderShape(ClassLoader loader) {
        if (loader == null) throw invalid();
        String name = loader.getClass().getName(), module = loader.getClass().getModule().getName();
        if (!(name.equals("cpw.mods.cl.ModuleClassLoader") && "cpw.mods.securejarhandler".equals(module))
                && !(name.equals("cpw.mods.modlauncher.TransformingClassLoader") && "cpw.mods.modlauncher".equals(module))) throw invalid();
    }

    private void access(Module module, Set<String> packages) {
        Module helper = WorldBridge.class.getModule();
        Map<String, Set<Module>> edges = new HashMap<>();
        for (String name : packages) if (module.getPackages().contains(name)) edges.put(name, Set.of(helper));
        instrumentation.redefineModule(module, Set.of(helper), edges, edges, Set.of(), Map.of());
    }

    private void clientAccess(Module module) {
        access(module, Set.of("net.minecraft.client", "net.minecraft.client.multiplayer", "net.minecraft.client.player",
                "net.minecraft.client.server", "net.minecraft.client.gui.screens", "net.minecraft.network",
                "net.minecraft.world.entity", "net.minecraft.world.entity.player", "net.minecraft.world.level",
                "net.minecraft.server", "net.minecraft.util.thread"));
    }

    void acceptResource(Module module, ClassLoader loader, String name, ProtectionDomain domain) throws Exception {
        if (name.startsWith("net/minecraft/")) origins.client(module, domain);
        else origins.producer(module, domain);
        bindLoader(loader);
        access(module, Set.of(name.substring(0, name.lastIndexOf('/')).replace('/', '.')));
        accepted.put(name, proof(module, loader, domain));
    }
    void acceptInputResource(Module module, ClassLoader loader, String name, ProtectionDomain domain) throws Exception {
        loaderShape(loader);
        origins.client(module, domain);
        // Optional provenance may inspect a legitimate earlier class, but it
        // cannot choose the loader that owns the existing world/resource proof.
        matchInputLoader(loader);
        access(module, Set.of(name.substring(0, name.lastIndexOf('/')).replace('/', '.')));
        accepted.put(name, proof(module, loader, domain));
    }
    void acceptEffectiveResource(Module module, ClassLoader loader, String name, ProtectionDomain domain) throws Exception {
        loaderShape(loader);
        if (name.startsWith("net/minecraft/")) origins.client(module, domain);
        else origins.producer(module, domain);
        matchInputLoader(loader);
        access(module, Set.of(name.substring(0, name.lastIndexOf('/')).replace('/', '.')));
        accepted.put(name, proof(module, loader, domain));
    }
    Path acceptDynamicResource(Module module, ClassLoader loader, String name, ProtectionDomain domain, String archiveHash) throws Exception {
        loaderShape(loader);
        if (!name.startsWith("dev/latvian/mods/kubejs/")) throw invalid();
        Path archive = origins.singleArchive(module, "kubejs", domain);
        if (!effectiveResources.archiveBound(archive, archiveHash)) throw invalid();
        matchInputLoader(loader);
        access(module, Set.of(name.substring(0, name.lastIndexOf('/')).replace('/', '.')));
        accepted.put(name, proof(module, loader, domain));
        return archive;
    }
    Path acceptDynamicCarrier(Module module, ClassLoader loader, String name, ProtectionDomain domain, String archiveHash) throws Exception {
        loaderShape(loader);
        if (!name.startsWith("com/google/common/collect/Lists")) throw invalid();
        Path archive = origins.libraryArchive(module, "com.google.common", domain);
        if (!effectiveResources.archiveBound(archive, archiveHash)) throw invalid();
        // This authenticated bootstrap dependency cannot select the game loader.
        access(module, Set.of("com.google.common.collect"));
        accepted.put(name, proof(module, loader, domain));
        return archive;
    }
    List<Path> resourceBasePaths(Path root) throws Exception { return origins.resourcePaths(root); }
    Map<String, Object> retainedResource(Path path) { return inputOrigins.retained(path); }
    EffectiveResources effectiveResources(Object manager) { return effectiveResources.capture(manager); }
    static EffectiveResourceObservation effectiveObservation() {
        WorldBridge bridge = active;
        return bridge == null || bridge.disabled ? null : bridge.effectiveResources;
    }
    static DynamicResourceObservation dynamicObservation() {
        EffectiveResourceObservation observation = effectiveObservation();
        return observation == null ? null : observation.dynamicObservation();
    }

    void acceptServerConfigClass(Module module, ClassLoader loader, String name, ProtectionDomain domain) throws Exception {
        loaderShape(loader);
        if (name.startsWith("net/neoforged/fml/")) {
            origins.fml(module, domain);
        } else if (name.startsWith("net/neoforged/neoforge/")) {
            origins.producer(module, domain);
            if (!serverConfigLoaderCompatible(loader)) throw invalid();
        } else throw invalid();
        openServerConfigPackage(module, name.substring(0, name.lastIndexOf('/')).replace('/', '.'));
        accepted.put(name, proof(module, loader, domain));
    }
    void openServerConfigPackage(Module module, String packageName) {
        access(module, Set.of(packageName));
    }
    synchronized void matchInputLoader(ClassLoader loader) {
        if (loader == null || gameLoader != null && gameLoader != loader) throw invalid();
    }
    synchronized boolean selectedLoader(ClassLoader loader) { return gameLoader != null && gameLoader == loader; }
    boolean serverConfigLoaderCompatible(ClassLoader loader) {
        // Config callbacks hold their own observer lock; client ticks hold
        // this bridge before consulting that observer. A single volatile
        // snapshot avoids the reverse lock order and cannot bind a loader.
        ClassLoader selected = gameLoader;
        return loader != null && (selected == null || selected == loader);
    }
    boolean acceptedResourceClass(Class<?> type) { return acceptedClass(type); }
    boolean effectiveSourcesBound(String... hashes) { return effectiveResources.sourcesBound(hashes); }
    SelectedInputs selectedInputs(Object manager) { return inputOrigins.capture(manager); }
    static ResourceObservation resourceObservation() {
        WorldBridge bridge = active;
        return bridge == null || bridge.disabled ? null : bridge.resources;
    }
    static ServerConfigObservation serverConfigObservation() {
        WorldBridge bridge = active;
        return bridge == null || bridge.disabled ? null : bridge.serverConfigs;
    }
    private WorldState.Snapshot observation(long now) {
        WorldState.Snapshot basic = state.snapshot();
        WorldState.Binding binding = state.binding();
        // Keep the factual world binding current for independent observers
        // even when a config lock defers publication of this world's report.
        resources.world(binding, now);
        selectedConfigWorld(binding);
        if (basic.state().equals("open")) { inputOrigins.health(); effectiveResources.health(); }
        ResourceState.Snapshot applied = basic.state().equals("open") ? resources.snapshot() : ResourceState.UNAVAILABLE;
        scriptWorld(applied);
        ServerConfigState.Snapshot config;
        try {
            config = serverConfigs.snapshot(binding);
            if (config == null) return null;
            if (!ServerConfigState.valid(config)
                    || !basic.state().equals("open") && !ServerConfigState.UNAVAILABLE.equals(config)) throw invalid();
        } catch (Throwable ignored) {
            serverConfigs.disable("snapshot"); config = ServerConfigState.UNAVAILABLE;
        }
        return new WorldState.Snapshot(basic.state(), basic.worldSessionId(), applied, config);
    }

    private void publishObservation(WorldState.Snapshot value, long now, boolean force) throws Exception {
        // A busy genuine config lock defers the whole report without advancing
        // sequence. The unchanged backend TTL can then expire old evidence.
        if (value != null) writer.publish(value, now, force);
    }

    private void selectedConfigWorld(WorldState.Binding binding) {
        try {
            if (!selectedConfigLookup) {
                selectedConfigLookup = true;
                Class<?> type = Class.forName("blockharbor.execution.config.bridge.SelectedConfigBridge", false, null);
                if (type.getClassLoader() != null || type.getModule().isNamed()) return;
                selectedConfigBinding = type.getMethod("bindWorld", Object.class, String.class);
            }
            if (selectedConfigBinding != null) selectedConfigBinding.invoke(null, binding.server(), binding.worldSessionId());
        } catch (Throwable ignored) {
            // Optional selected inputs cannot alter the independent world/SERVER route.
        }
    }

    private void scriptWorld(ResourceState.Snapshot applied) {
        try {
            if (!scriptLookup) {
                scriptLookup = true;
                Class<?> type = Class.forName("blockharbor.execution.script.bridge.ScriptBridge", false, null);
                if (type.getClassLoader() != null || type.getModule().isNamed()) return;
                scriptBinding = type.getMethod("bindWorld", Object.class, String.class, Object.class, long.class);
            }
            if (scriptBinding != null) {
                ResourceState.AppliedIdentity value = resources.state.appliedIdentity(applied);
                if (value == null) scriptBinding.invoke(null, null, null, null, 0L);
                else scriptBinding.invoke(null, value.server(), value.session(), value.managers(), value.generation());
            }
        } catch (Throwable ignored) {
            // Optional script composition cannot alter the independent resource proof.
        }
    }

    private void joinEvent(int kind, Object[] values) {
        try {
            if (!joinLookup) {
                joinLookup = true;
                Class<?> type = Class.forName("blockharbor.join.bridge.JoinBridge", false, null);
                if (type.getClassLoader() != null || type.getModule().isNamed()) return;
                joinBinding = type.getMethod("worldEvent", int.class, Object[].class, String.class, java.util.function.Predicate.class);
            }
            if (joinBinding != null) joinBinding.invoke(null, kind, values, state.binding().worldSessionId(),
                    (java.util.function.Predicate<Class<?>>) this::clientClass);
        } catch (Throwable ignored) {
            // Optional M4 receipts cannot change the independent M1 observer.
        }
    }

    public static void login(Object connection) {
        WorldBridge bridge = active;
        if (bridge == null || bridge.disabled) return;
        try {
            if (!bridge.caller(LOGIN, "firePlayerLogin", "net.minecraft.client.multiplayer.ClientPacketListener", "handleLogin")) return;
            synchronized (bridge) {
                if (bridge.disabled) return;
                bridge.state.login(connection);
                bridge.joinEvent(1, new Object[]{connection});
                long now = System.nanoTime(); bridge.publishObservation(bridge.observation(now), now, true);
            }
        } catch (Throwable error) { bridge.disable(); }
    }

    public static void logout() {
        WorldBridge bridge = active;
        if (bridge == null || bridge.disabled) return;
        try {
            if (!bridge.caller(LOGOUT, "firePlayerLogout", "net.minecraft.client.Minecraft", null)) return;
            synchronized (bridge) {
                if (bridge.disabled) return;
                bridge.state.logout();
                bridge.joinEvent(2, null);
                long now = System.nanoTime(); bridge.publishObservation(bridge.observation(now), now, true);
            }
        } catch (Throwable error) { bridge.disable(); }
    }

    public static void tick() {
        WorldBridge bridge = active;
        if (bridge == null || bridge.disabled) return;
        try {
            if (!bridge.caller(POST, "fireClientTickPost", "net.minecraft.client.Minecraft", "tick")) return;
            synchronized (bridge) {
                if (bridge.disabled) return;
                if (bridge.access == null) bridge.access = new WorldAccess(bridge.gameLoader, bridge::clientClass);
                WorldState.View view = bridge.access.view();
                if (bridge.disabled) return;
                if (view == null) { bridge.rejectedCallbacks.incrementAndGet(); return; }
                bridge.state.observe(view);
                bridge.joinEvent(3, new Object[]{view.title(), view.level(), view.player(), view.playerLevel(), view.listener(),
                        view.playerListener(), view.connection(), view.server(), view.local(), view.connected()});
                long now = System.nanoTime(); bridge.publishObservation(bridge.observation(now), now, false);
            }
        } catch (Throwable error) { bridge.disable(); }
    }

    private boolean caller(String event, String hook, String owner, String method) {
        List<StackWalker.StackFrame> frames = WALKER.walk(stream -> stream
                .dropWhile(frame -> frame.getDeclaringClass() == WorldBridge.class).limit(4).toList());
        boolean valid = producerBound && clientBound && patched.contains(event) && frames.size() >= 3;
        if (valid) {
            StackWalker.StackFrame constructor = frames.get(0), producer = frames.get(1), client = frames.get(2);
            valid = constructor.getClassName().replace('.', '/').equals(event) && constructor.getMethodName().equals("<init>")
                    && acceptedClass(constructor.getDeclaringClass())
                    && producer.getClassName().replace('.', '/').equals(HOOKS) && producer.getMethodName().equals(hook)
                    && acceptedClass(producer.getDeclaringClass()) && client.getClassName().equals(owner)
                    && (method == null || client.getMethodName().equals(method)) && clientClass(client.getDeclaringClass());
        }
        if (valid) acceptedCallbacks.incrementAndGet(); else rejectedCallbacks.incrementAndGet();
        return valid;
    }

    private boolean acceptedClass(Class<?> type) {
        try {
            Proof value = accepted.get(type.getName().replace('.', '/'));
            return value != null && value.module() == type.getModule() && value.loader() == type.getClassLoader()
                    && value.source().equals(source(type.getProtectionDomain()));
        } catch (Throwable error) { return false; }
    }

    private boolean clientClass(Class<?> type) {
        try {
            return clientBound && type.getModule() == clientModule && type.getClassLoader() == gameLoader
                    && clientSource.equals(source(type.getProtectionDomain()));
        } catch (Throwable error) { return false; }
    }

    private static Proof proof(Module module, ClassLoader loader, ProtectionDomain domain) {
        return new Proof(module, loader, source(domain));
    }
    private static String source(ProtectionDomain domain) {
        if (domain == null || domain.getCodeSource() == null || domain.getCodeSource().getLocation() == null) throw invalid();
        return domain.getCodeSource().getLocation().toExternalForm();
    }
    private record Proof(Module module, ClassLoader loader, String source) { }

    private synchronized void disable() {
        if (disabled) return;
        disabled = true; state.unavailable();
        joinEvent(0, null);
        resources.disable("world-observer");
        inputOrigins.disable("world-observer");
        serverConfigs.disable("world-observer");
        effectiveResources.disable("world-observer");
        try { writer.publish(state.snapshot(), System.nanoTime(), true); } catch (Throwable ignored) { }
        quiet();
    }

    /** Read-only bounded diagnostics for the real-JVM acceptance driver. */
    public static Map<String, Object> diagnostics() {
        WorldBridge bridge = active;
        if (bridge == null) return Map.of("started", false, "disabled", true);
        Map<String, Object> result = new java.util.LinkedHashMap<>(Map.of("started", true, "disabled", bridge.disabled, "producerBound", bridge.producerBound,
                "clientBound", bridge.clientBound, "secureClasses", bridge.accepted.keySet().stream().filter(n -> n.startsWith("cpw/")).count(),
                "patchedClasses", bridge.patched.size(), "acceptedCallbacks", bridge.acceptedCallbacks.get(),
                "rejectedCallbacks", bridge.rejectedCallbacks.get(), "sequence", bridge.writer.sequence()));
        result.putAll(bridge.resources.diagnostics());
        result.putAll(bridge.inputOrigins.diagnostics());
        result.putAll(bridge.effectiveResources.diagnostics());
        result.putAll(bridge.serverConfigs.diagnostics());
        return java.util.Collections.unmodifiableMap(result);
    }

    static GuardedRead retainVerified(Path path, String expected, long maximum) throws Exception {
        GuardedRead guard = GuardedRead.open(path);
        boolean retained = false;
        try {
            BasicFileAttributes before = guard.before();
            if (before.size() <= 0 || before.size() > maximum) throw invalid();
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            InputStream input = guard.input(); byte[] buffer = new byte[16384]; long size = 0; int count;
            while ((count = input.read(buffer)) >= 0) {
                size += count; if (size > before.size()) throw invalid(); digest.update(buffer, 0, count);
            }
            guard.verifyUnchanged();
            if (size != before.size() || !HexFormat.of().formatHex(digest.digest()).equals(expected)) throw invalid();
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
        // The pinned Windows provider never exposes the Unix nlink view. Avoid
        // probing the volume for every retained blob; all prefix/canonical
        // checks above and the native no-write/no-delete handles still apply.
        if (!directory && !GuardedRead.windowsProvider() && Files.getFileStore(path).supportsFileAttributeView("unix")) {
            Object links = Files.getAttribute(path, "unix:nlink", LinkOption.NOFOLLOW_LINKS);
            if (!(links instanceof Number count) || count.longValue() != 1) throw invalid();
        }
        return result;
    }

    public static String sha256(byte[] bytes) throws Exception {
        return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes));
    }
    private static IllegalStateException invalid() { return new IllegalStateException("World observation unavailable"); }
    private static void quiet() {
        try { System.err.println("BlockHarbor world observation unavailable."); } catch (Throwable ignored) { }
    }
}
