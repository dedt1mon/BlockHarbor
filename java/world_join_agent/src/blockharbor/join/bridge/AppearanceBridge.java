package blockharbor.join.bridge;

import java.lang.instrument.ClassFileTransformer;
import java.lang.instrument.Instrumentation;
import java.nio.file.Path;
import java.security.ProtectionDomain;
import java.util.Arrays;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.function.Predicate;
import java.util.zip.ZipFile;

/** Optional M5 bridge: a private, revisioned side channel, never a public skin source. */
public final class AppearanceBridge implements ClassFileTransformer {
    static final String PLAYER_INFO = "net/minecraft/client/multiplayer/PlayerInfo";
    static final Set<String> QUICK_TYPES = quickTypes();
    private static final StackWalker WALKER = StackWalker.getInstance(StackWalker.Option.RETAIN_CLASS_REFERENCE);
    private static volatile AppearanceBridge active;
    private final JoinBridge join;
    private final JoinFiles guard;
    private final Object world;
    private final Instrumentation instrumentation;
    private final AppearanceDescriptor descriptor;
    private final AppearanceFiles files;
    private final Map<String, byte[]> originals;
    private final Map<String, Proof> accepted = new ConcurrentHashMap<>();
    private final Set<String> patched = ConcurrentHashMap.newKeySet();
    private final ScheduledExecutorService worker;
    private final Map<String, Event> events = new LinkedHashMap<>();
    private final AppearanceHeartbeat heartbeat = new AppearanceHeartbeat();
    private volatile boolean disabled, renderBound, ready;
    private volatile String reason = "waiting-game";
    private volatile AppearanceAccess access;
    private volatile ClassLoader loader;
    private volatile Map<String, Object> localPlayer;
    private long sequence, commandSequence, eventSequence, appliedRevision, appliedRosterRevision, processedSequence;
    private String commandHash;
    private Prepared pending;
    private AppearanceCommands.Local desiredLocal;
    private AppearanceCommands.Roster desiredRoster;
    private AppearanceCommands.Scope appliedScope;
    private Event localEvent;
    private Object currentLevel, currentPlayer;
    private final Set<UUID> remotePlayers = new HashSet<>();
    private record Proof(Module module, ClassLoader loader, String source) { }
    private record Prepared(AppearanceCommands command, Map<String, byte[]> blobs) { }
    record Event(String id, long sequence, long base, AppearanceCommands.Skin skin) {
        Map<String, Object> json() {
            Map<String, Object> m = new LinkedHashMap<>(); m.put("eventId", id); m.put("sequence", sequence); m.put("baseRevision", base); m.put("origin", "game"); AppearanceBridge.skin(m, skin); return m;
        }
    }
    private static Set<String> quickTypes() {
        Set<String> types = new HashSet<>(AppearancePatcher.PINS.keySet());
        for (String name : List.of("client/services/ModelService", "common/data/PlayerAppearance", "common/data/PlayerAppearanceRepository",
                "platform/MinecraftTextures", "platform/MinecraftTextures$Reference", "platform/TextureReference", "client/util/MojangSkinUploader$UploadResult",
                "client/compat/QuickSkinSkinLookupAccess"))
            types.add(AppearancePatcher.PREFIX + name); return Set.copyOf(types);
    }
    private AppearanceBridge(JoinBridge join, JoinFiles guard, Object world, Instrumentation instrumentation,
                             AppearanceDescriptor descriptor, AppearanceFiles files, Map<String, byte[]> originals) {
        this.join = join; this.guard = guard; this.world = world; this.instrumentation = instrumentation;
        this.descriptor = descriptor; this.files = files; this.originals = originals;
        worker = Executors.newSingleThreadScheduledExecutor(r -> { Thread t = new Thread(r, "BlockHarbor room appearance"); t.setDaemon(true); return t; });
    }
    static void start(JoinBridge join, JoinDescriptor d, JoinFiles guard, Object world, Instrumentation instrumentation) {
        Path path = d.file().getParent().getParent().resolve("appearance/descriptor.json");
        try { guard.ordinary(path, false); } catch (java.nio.file.NoSuchFileException absent) { return; }
        catch (Throwable invalid) { blocked(join, guard, world, instrumentation); return; }
        try {
            if (active != null) throw bad();
            for (Class<?> type : instrumentation.getAllLoadedClasses()) if (QUICK_TYPES.contains(type.getName().replace('.', '/')) || type.getName().equals(PLAYER_INFO.replace('/', '.'))) throw bad();
            AppearanceDescriptor descriptor = AppearanceDescriptor.read(d, guard); AppearanceFiles files = new AppearanceFiles(descriptor, guard);
            Map<String, byte[]> originals = new HashMap<>(); int total = 0;
            try (ZipFile archive = new ZipFile(descriptor.quickSkin().toFile())) {
                var entries = archive.entries();
                while (entries.hasMoreElements()) { var entry = entries.nextElement(); String name = entry.getName();
                    if (!name.endsWith(".class") || !QUICK_TYPES.contains(name.substring(0, name.length() - 6))) continue;
                    if (entry.getSize() <= 0 || entry.getSize() > 1024 * 1024 || originals.size() >= 10000) throw bad();
                    byte[] bytes; try (var stream = archive.getInputStream(entry)) { bytes = stream.readNBytes(1024 * 1024 + 1); }
                    total += bytes.length; if (total > 32 * 1024 * 1024 || originals.put(name.substring(0, name.length() - 6), bytes) != null) throw bad();
                }
            }
            for (var pin : AppearancePatcher.PINS.entrySet()) if (!pin.getValue().equals(JoinFiles.hash(originals.get(pin.getKey())))) throw bad();
            AppearanceBridge bridge = new AppearanceBridge(join, guard, world, instrumentation, descriptor, files, Map.copyOf(originals));
            active = bridge; instrumentation.addTransformer(bridge, false);
            bridge.worker.scheduleWithFixedDelay(bridge::pulse, 0, 150, TimeUnit.MILLISECONDS);
            Runtime.getRuntime().addShutdownHook(new Thread(bridge::shutdown, "BlockHarbor appearance cleanup"));
        } catch (Throwable invalid) { blocked(join, guard, world, instrumentation); }
    }
    private static void blocked(JoinBridge join, JoinFiles guard, Object world, Instrumentation instrumentation) {
        AppearanceBridge b = new AppearanceBridge(join, guard, world, instrumentation, null, null, Map.of());
        b.disabled = true; b.reason = "adapter-unavailable"; active = b; instrumentation.addTransformer(b, false);
    }
    @Override public byte[] transform(Module module, ClassLoader candidate, String name, Class<?> redefining, ProtectionDomain domain, byte[] bytes) {
        if (name == null || !QUICK_TYPES.contains(name) && !PLAYER_INFO.equals(name)) return null;
        try {
            if (disabled || redefining != null || module == null || candidate == null) throw bad(); guard.loader(world, candidate);
            if (PLAYER_INFO.equals(name)) {
                guard.clientOrigin(world, module, domain); AppearanceConsumer.verify(bytes); renderBound = true; return null;
            }
            if (loader != null && loader != candidate || !source(domain).startsWith("union:")
                    || !descriptor.quickSkin().equals(guard.archive(world, module, domain, "quickskin")) || !Arrays.equals(originals.get(name), bytes)) throw bad();
            loader = candidate; Set<Module> target = Set.of(AppearanceBridge.class.getModule());
            String p = name.substring(0, name.lastIndexOf('/')).replace('/', '.');
            instrumentation.redefineModule(module, target, Map.of(p, target), Map.of(p, target), Set.of(), Map.of());
            if (accepted.putIfAbsent(name, new Proof(module, candidate, source(domain))) != null) throw bad();
            if (AppearancePatcher.PINS.containsKey(name)) { byte[] result = AppearancePatcher.rewrite(bytes, name); patched.add(name); return result; }
            return null;
        } catch (Throwable error) {
            fail("adapter-unavailable");
            // Instrumentation swallows transformer exceptions. Refuse the class explicitly:
            // falling through to the original network/persistence implementation would leak.
            return new byte[]{0};
        }
    }
    private boolean accepted(Class<?> type) {
        Proof p = accepted.get(type.getName().replace('.', '/'));
        return p != null && p.module() == type.getModule() && p.loader() == type.getClassLoader() && p.source().equals(source(type.getProtectionDomain()));
    }
    static void worldEvent(int kind, Object[] objects, Predicate<Class<?>> trusted) {
        AppearanceBridge b = active; if (b == null) return;
        try {
            if (kind == 0) { b.fail("adapter-unavailable"); b.cleanup(); return; }
            if (kind == 2) { b.cleanup(); return; }
            if (kind != 3 || objects == null || objects.length != 10) return;
            if (b.disabled) { b.cleanup(); return; }
            if (b.access == null) {
                if (b.loader == null || objects[2] == null) return;
                b.access = new AppearanceAccess(b.loader, trusted, b::accepted, b.instrumentation, b.guard, b.descriptor.sessionId());
                Class<?> info = Class.forName(PLAYER_INFO.replace('/', '.'), false, b.loader); if (!trusted.test(info)) throw bad();
            }
            b.tick(objects);
        } catch (Throwable error) { b.fail("adapter-unavailable"); try { b.cleanup(); } catch (Throwable ignored) { } }
    }
    private synchronized void tick(Object[] objects) throws Exception {
        AppearanceAccess api = access; if (!api.onThread() || !renderBound || !patched.containsAll(AppearancePatcher.PINS.keySet())) throw bad();
        boolean actual = objects[1] != null && objects[2] != null && objects[1] == objects[3] && objects[4] != null && objects[4] == objects[5] && Boolean.TRUE.equals(objects[9]);
        if (!actual) { cleanup(); return; }
        if (currentLevel != objects[1] || currentPlayer != objects[2]) {
            api.clear(); currentLevel = objects[1]; currentPlayer = objects[2]; remotePlayers.clear(); appliedScope = null; appliedRevision = appliedRosterRevision = 0; localEvent = null; events.clear();
        }
        localPlayer = api.profile(currentPlayer); ready = heartbeat.fresh(System.nanoTime()); reason = ready ? "ready" : "launcher-unavailable";
        Prepared next = pending;
        if (next != null && next.command().sequence() >= processedSequence) {
            AppearanceCommands.Local local = next.command().local(); AppearanceCommands.Roster roster = next.command().roster();
            if (local != null && (desiredLocal == null || local.revision() >= desiredLocal.revision())) {
                if (desiredLocal != null && local.revision() == desiredLocal.revision() && !local.equals(desiredLocal)) throw bad(); desiredLocal = local;
            }
            if (roster != null && (desiredRoster == null || roster.revision() >= desiredRoster.revision())) {
                if (desiredRoster != null && roster.revision() == desiredRoster.revision() && !roster.equals(desiredRoster)) throw bad(); desiredRoster = roster;
            }
            processedSequence = next.command().sequence();
            if (desiredLocal != null && desiredLocal.revision() > appliedRevision) applyLocal(next.blobs());
            if (ready && desiredRoster != null && desiredRoster.revision() > appliedRosterRevision) applyRoster(next.blobs());
        }
        if (!ready || desiredRoster != null && desiredRoster.scope() != null && !join.appearanceScope(desiredRoster.scope())) {
            for (UUID player : List.copyOf(remotePlayers)) api.remove(player); remotePlayers.clear(); appliedScope = null; appliedRosterRevision = 0;
        }
    }
    private void applyLocal(Map<String, byte[]> blobs) throws Exception {
        AppearanceCommands.Local local = desiredLocal; Event acknowledged = events.get(local.eventId());
        boolean gameAck = local.origin().equals("game") && acknowledged != null && acknowledged.skin().equals(local.skin());
        if (gameAck && appliedRevision > 0) {
            localEvent = afterGameAck(localEvent, acknowledged, local.revision(), eventSequence + 1); events.clear();
            if (localEvent != null) { eventSequence = localEvent.sequence(); events.put(localEvent.id(), localEvent); }
        } else {
            access.apply(access.uuid(currentPlayer), local.skin(), data(local.skin(), blobs), true); localEvent = null; events.clear();
        }
        appliedRevision = local.revision(); files.acknowledge(local.skin().sha256());
    }
    static Event afterGameAck(Event latest, Event accepted, long revision, long sequence) {
        if (latest == null || latest.id().equals(accepted.id()) || latest.base() != accepted.base()) return null;
        return new Event(id(), sequence, revision, latest.skin());
    }
    private void applyRoster(Map<String, byte[]> blobs) throws Exception {
        AppearanceCommands.Roster roster = desiredRoster;
        if (roster.scope() != null && !join.appearanceScope(roster.scope())) return;
        if (!java.util.Objects.equals(appliedScope, roster.scope())) {
            for (UUID player : List.copyOf(remotePlayers)) access.remove(player); remotePlayers.clear(); appliedScope = roster.scope();
        }
        UUID local = access.uuid(currentPlayer); Set<UUID> next = new HashSet<>();
        for (var player : roster.players()) { if (player.uuid().equals(local)) throw bad(); next.add(player.uuid()); }
        for (UUID old : List.copyOf(remotePlayers)) if (!next.contains(old)) access.remove(old);
        for (var player : roster.players()) access.apply(player.uuid(), player.skin(), data(player.skin(), blobs), false);
        remotePlayers.clear(); remotePlayers.addAll(next); appliedRosterRevision = roster.revision();
    }
    public static void selection(Object service, Object player) {
        AppearanceBridge b = active; if (b == null || b.disabled || !b.ready || !(player instanceof UUID uuid)) return;
        try {
            List<StackWalker.StackFrame> frames = WALKER.walk(s -> s.dropWhile(f -> f.getDeclaringClass() == AppearanceBridge.class).limit(2).toList());
            if (frames.size() != 2 || frames.get(0).getDeclaringClass() != service.getClass() || !frames.get(0).getMethodName().equals("syncIfLocal")
                    || frames.get(1).getDeclaringClass() != service.getClass() || !Set.of("applyLook", "applyElytra").contains(frames.get(1).getMethodName()) || !b.accepted(service.getClass())) return;
            b.selected(service, uuid);
        } catch (Throwable error) { b.fail("unsupported-selection"); }
    }
    private synchronized void selected(Object service, UUID uuid) throws Exception {
        if (appliedRevision < 1 || currentPlayer == null || !uuid.equals(access.uuid(currentPlayer))) return;
        AppearanceAccess.Selection selection = access.selection(service, uuid); if (selection == null) return;
        AppearanceCommands.Skin skin = files.event(selection.bytes(), selection.model());
        if (localEvent != null && localEvent.skin().equals(skin) || localEvent == null && desiredLocal != null && desiredLocal.skin().equals(skin)) return;
        localEvent = new Event(id(), ++eventSequence, appliedRevision, skin); events.put(localEvent.id(), localEvent);
        if (events.size() > 64) { String oldest = events.keySet().iterator().next(); events.remove(oldest); }
    }
    private void pulse() {
        if (files == null) return;
        try {
            if (!disabled) {
                byte[] raw = files.commands();
                if (raw != null) { String hash = JoinFiles.hash(raw);
                    synchronized (this) {
                        if (!hash.equals(commandHash)) {
                            AppearanceCommands command = AppearanceCommands.read(raw, descriptor);
                            if (command.sequence() <= commandSequence) throw bad();
                            AppearanceCommands.Local local = command.local() != null ? command.local() : pending == null ? null : pending.command().local();
                            AppearanceCommands.Roster roster = command.roster() != null ? command.roster() : pending == null ? null : pending.command().roster();
                            Map<String, byte[]> blobs = new HashMap<>();
                            if (local != null && local.skin().sha256() != null) blobs.put(local.skin().sha256(), files.blob(local.skin()));
                            if (roster != null) for (var p : roster.players()) if (p.skin().sha256() != null && !blobs.containsKey(p.skin().sha256())) blobs.put(p.skin().sha256(), files.blob(p.skin()));
                            pending = new Prepared(new AppearanceCommands(command.sequence(), local, roster), Map.copyOf(blobs));
                            commandSequence = command.sequence(); commandHash = hash; heartbeat.observe(command.sequence(), System.nanoTime());
                        }
                    }
                }
            }
            publish();
        } catch (Throwable error) { fail("adapter-unavailable"); try { publish(); } catch (Throwable ignored) { worker.shutdown(); } }
    }
    private synchronized void publish() throws Exception {
        Map<String, Object> status = new LinkedHashMap<>(descriptor.identity()); status.put("format", "BlockHarborRoomAppearanceStatus/1");
        status.put("pid", ProcessHandle.current().pid()); status.put("sequence", ++sequence); status.put("commandSequence", commandSequence);
        status.put("ready", ready && !disabled); status.put("reason", reason); status.put("appliedRevision", appliedRevision); status.put("appliedRosterRevision", appliedRosterRevision);
        status.put("localPlayer", localPlayer); status.put("localEvent", disabled || localEvent == null ? null : localEvent.json()); files.publish(Json.encode(status));
    }
    private synchronized void cleanup() throws Exception {
        if (access != null && access.onThread()) access.clear(); currentLevel = currentPlayer = null; localPlayer = null;
        remotePlayers.clear(); appliedScope = null; ready = false; if (!disabled) reason = "waiting-game"; appliedRevision = appliedRosterRevision = 0; localEvent = null; events.clear();
    }
    private void shutdown() {
        worker.shutdownNow(); AppearanceAccess api = access;
        if (api != null) try { if (api.onThread()) cleanup(); else api.execute(() -> { try { cleanup(); } catch (Throwable ignored) { } }); } catch (Throwable ignored) { }
    }
    private void fail(String why) { disabled = true; ready = false; reason = why; }
    private static byte[] data(AppearanceCommands.Skin skin, Map<String, byte[]> blobs) { byte[] data = skin.sha256() == null ? null : blobs.get(skin.sha256()); if (skin.sha256() != null && data == null) throw bad(); return data; }
    private static void skin(Map<String, Object> m, AppearanceCommands.Skin skin) { m.put("sha256", skin.sha256()); m.put("size", skin.size()); m.put("model", skin.model()); }
    private static String id() { return UUID.randomUUID().toString().replace("-", ""); }
    private static String source(ProtectionDomain domain) { if (domain == null || domain.getCodeSource() == null || domain.getCodeSource().getLocation() == null) throw bad(); return domain.getCodeSource().getLocation().toExternalForm(); }
    private static IllegalStateException bad() { return new IllegalStateException("Private room appearance unavailable"); }
}
