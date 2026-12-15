package blockharbor.join.bridge;

import java.lang.instrument.ClassFileTransformer;
import java.lang.instrument.Instrumentation;
import java.net.InetSocketAddress;
import java.nio.file.Path;
import java.security.ProtectionDomain;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.Predicate;
import java.util.zip.ZipFile;

/** Optional M4 capability. Steam transport and actual game receipts remain separate. */
public final class JoinBridge implements ClassFileTransformer {
    private static final StackWalker WALKER = StackWalker.getInstance(StackWalker.Option.RETAIN_CLASS_REFERENCE);
    private static final AtomicBoolean STARTED = new AtomicBoolean();
    private static final String E4 = "link/e4steam/";
    private static final Set<String> TYPES = Set.of(RuntimePatcher.TARGET, E4 + "E4steamClient", E4 + "steam/SteamConnectionBridge",
            E4 + "steam/SteamClientBridge", E4 + "steam/SteamSession", E4 + "steam/SteamBridgeRegistry", E4 + "steam/SteamBridgeRegistry$Key",
            E4 + "steam/SteamAddress", E4 + "steam/SteamNamedAddress");
    private static final Set<String> PRIVACY = Set.of(PrivacyPatcher.SCREEN, PrivacyPatcher.WORKER);
    private static volatile JoinBridge active;
    private final JoinDescriptor descriptor;
    private final JoinFiles files;
    private final Instrumentation instrumentation;
    private final Object world;
    private final Map<String, byte[]> originals;
    private final Map<String, Proof> accepted = new ConcurrentHashMap<>();
    private final Set<String> privacyPatched = ConcurrentHashMap.newKeySet();
    private final JoinState state = new JoinState();
    private final AtomicBoolean serverPoll = new AtomicBoolean();
    private final ScheduledExecutorService worker;
    private volatile boolean disabled, runtimePatched;
    private volatile RuntimeAccess e4;
    private volatile GameAccess game;
    private volatile String steamId, reason = "steam-starting";
    private volatile WorldView view;
    private volatile Map<String, Object> localPlayer;
    private volatile ClassLoader loader;
    private long sequence, commandSequence;
    private String commandHash;
    private long nextServerPoll;
    private record Proof(Module module, ClassLoader loader, String source) { }
    private record WorldView(Object[] objects, String session, long nanos) { }

    private JoinBridge(JoinDescriptor d, JoinFiles f, Instrumentation i, Object world, Map<String, byte[]> originals) {
        descriptor = d; files = f; instrumentation = i; this.world = world; this.originals = originals;
        worker = Executors.newSingleThreadScheduledExecutor(r -> { Thread t = new Thread(r, "BlockHarbor world join"); t.setDaemon(true); return t; });
    }
    public static void start(String option, Instrumentation instrumentation, Path agent) {
        JoinFiles files = null;
        try {
            if (!STARTED.compareAndSet(false, true) || JoinBridge.class.getClassLoader() != null || instrumentation == null) throw bad();
            files = new JoinFiles(); JoinDescriptor d = JoinDescriptor.read(option, agent, files); Object world = files.world(d);
            for (Class<?> type : instrumentation.getAllLoadedClasses()) if (TYPES.contains(type.getName().replace('.', '/')) || PRIVACY.contains(type.getName().replace('.', '/'))) throw bad();
            Map<String, byte[]> originals = new HashMap<>();
            try (ZipFile jar = new ZipFile(d.e4steam().toFile())) {
                for (String name : TYPES) {
                    var entry = jar.getEntry(name + ".class"); if (entry == null || entry.getSize() <= 0 || entry.getSize() > 256 * 1024) throw bad();
                    try (var stream = jar.getInputStream(entry)) { originals.put(name, stream.readNBytes(256 * 1024 + 1)); }
                }
            }
            if (!RuntimePatcher.SHA256.equals(JoinFiles.hash(originals.get(RuntimePatcher.TARGET)))) throw bad();
            JoinBridge bridge = new JoinBridge(d, files, instrumentation, world, Map.copyOf(originals));
            active = bridge; instrumentation.addTransformer(bridge, false);
            AppearanceBridge.start(bridge, d, files, world, instrumentation);
            bridge.worker.scheduleWithFixedDelay(bridge::pulse, 0, 250, TimeUnit.MILLISECONDS);
        } catch (Throwable ignored) {
            if (files != null) files.close();
            try { System.err.println("BlockHarbor world join adapter unavailable."); } catch (Throwable unused) { }
        }
    }
    @Override public byte[] transform(Module module, ClassLoader candidateLoader, String name, Class<?> redefining,
                                      ProtectionDomain domain, byte[] bytes) {
        if (!TYPES.contains(name) && !PRIVACY.contains(name)) return null;
        try {
            if (disabled || redefining != null || module == null || candidateLoader == null) throw bad();
            files.loader(world, candidateLoader);
            if (PRIVACY.contains(name)) {
                files.clientOrigin(world, module, domain);
                byte[] result = PrivacyPatcher.rewrite(bytes, name, name.equals(PrivacyPatcher.WORKER));
                if (!privacyPatched.add(name) || accepted.putIfAbsent(name, new Proof(module, candidateLoader, dSource(domain))) != null) throw bad();
                Module helper = JoinBridge.class.getModule(); instrumentation.redefineModule(module, Set.of(helper), Map.of(), Map.of(), Set.of(), Map.of());
                return result;
            }
            if (!dSource(domain).startsWith("union:") || !files.origin(world, module, domain).equals(descriptor.e4steam())
                    || !Arrays.equals(originals.get(name), bytes) || loader != null && loader != candidateLoader) throw bad();
            loader = candidateLoader;
            Module helper = JoinBridge.class.getModule(); Set<Module> target = Set.of(helper);
            Map<String, Set<Module>> packages = Map.of("link.e4steam", target, "link.e4steam.steam", target);
            instrumentation.redefineModule(module, target, packages, packages, Set.of(), Map.of());
            if (accepted.putIfAbsent(name, new Proof(module, candidateLoader, dSource(domain))) != null) throw bad();
            if (name.equals(RuntimePatcher.TARGET)) { byte[] result = RuntimePatcher.rewrite(bytes); runtimePatched = true; return result; }
        } catch (Throwable ignored) { fail("adapter-unavailable"); }
        return null;
    }
    private boolean accepted(Class<?> type) {
        try {
            Proof proof = accepted.get(type.getName().replace('.', '/'));
            return proof != null && proof.module() == type.getModule() && proof.loader() == type.getClassLoader()
                    && proof.source().equals(dSource(type.getProtectionDomain()));
        } catch (Throwable ignored) { return false; }
    }

    /** Called only by the optional fanout after M1 accepted a genuine game event. */
    public static void worldEvent(int kind, Object[] objects, String session, Predicate<Class<?>> trusted) {
        JoinBridge bridge = active; if (bridge == null || bridge.disabled) return;
        try {
            List<StackWalker.StackFrame> stack = WALKER.walk(s -> s.dropWhile(f -> f.getDeclaringClass() == JoinBridge.class).limit(2).toList());
            if (stack.size() != 2 || stack.get(0).getDeclaringClass() != bridge.files.worldClass()
                    || !stack.get(0).getMethodName().equals("joinEvent") || stack.get(1).getDeclaringClass() != bridge.files.worldClass()
                    || !List.of("login", "logout", "tick", "disable").contains(stack.get(1).getMethodName()) || trusted == null) return;
            if (kind == 0) { AppearanceBridge.worldEvent(kind, objects, trusted); bridge.localPlayer = null; bridge.fail("adapter-unavailable"); return; }
            if (kind == 1) { if (objects != null && objects.length == 1) bridge.state.login(objects[0]); return; }
            if (kind == 2) { AppearanceBridge.worldEvent(kind, objects, trusted); bridge.localPlayer = null; bridge.state.logout(); bridge.state.loseHost(); return; }
            if (kind != 3 || objects == null || objects.length != 10) return;
            bridge.view = new WorldView(objects.clone(), session, System.nanoTime());
            if (!bridge.runtimePatched || bridge.loader == null) return;
            if (bridge.e4 == null) bridge.e4 = new RuntimeAccess(bridge.loader, bridge::accepted);
            if (bridge.game == null) bridge.game = new GameAccess(bridge.loader, trusted, bridge.instrumentation);
            bridge.localPlayer = objects[1] != null && objects[1] == objects[3] && objects[4] != null && objects[4] == objects[5]
                    && Boolean.TRUE.equals(objects[9]) ? bridge.game.localProfile(objects[2]) : null;
            bridge.tick();
            AppearanceBridge.worldEvent(kind, objects, trusted);
        } catch (Throwable ignored) { bridge.fail("adapter-unavailable"); }
    }
    private void tick() throws Exception {
        RuntimeAccess api = e4; GameAccess mc = game; WorldView proof = view; long now = System.nanoTime();
        steamId = api.steamId();
        if (steamId == null) { reason = "steam-starting"; state.loseHost(); return; }
        if (!descriptor.expectedSteamId().equals(steamId)) { fail("identity-mismatch"); return; }
        Object currentSession = api.session(); state.session(currentSession);
        Object server = proof.objects()[7]; String worldId = proof.session();
        if (server != null && worldId != null && mc.current(server) && Boolean.TRUE.equals(proof.objects()[8]) && Boolean.TRUE.equals(proof.objects()[9])) {
            if (currentSession == null || !api.accessMode(currentSession).equals("FRIENDS_ONLY")) {
                state.bind(null, null, null, steamId, null, 0, now); reason = "open-lan-required";
            } else if (!api.state(currentSession).equals("STARTED")) {
                state.bind(null, null, null, steamId, null, 0, now); reason = api.state(currentSession).equals("STARTING") ? "steam-starting" : "steam-unavailable";
            } else if (mc.port(server) == api.port(currentSession)) {
                state.bind(server, currentSession, worldId, steamId, api.token(currentSession), api.port(currentSession), now); reason = state.host() != null ? "ready" : "open-lan-required";
            } else { state.bind(null, null, null, steamId, null, 0, now); reason = "open-lan-required"; }
        } else { state.bind(null, null, null, steamId, null, 0, now); reason = "open-lan-required"; }
        JoinState.Attempt guest = state.guest();
        if (guest != null && !guest.terminal()) {
            if (guest.state.equals("waiting") && !guest.dispatched) {
                if (Boolean.TRUE.equals(proof.objects()[0]) && proof.objects()[1] == null && proof.objects()[2] == null
                        && proof.objects()[4] == null && proof.objects()[6] == null && proof.objects()[7] == null && mc.menu()) {
                    for (String name : PRIVACY) {
                        Class<?> type = Class.forName(name.replace('/', '.'), false, loader);
                        if (!privacyPatched.contains(name) || !accepted(type) || disabled) throw bad();
                    }
                    synchronized (state) { guest.dispatched = true; guest.state = "connecting"; }
                    api.connect(guest.command);
                } else if (proof.objects()[1] != null || proof.objects()[7] != null) state.failed(guest);
            }
            Object own = guest.bridge;
            InetSocketAddress endpoint = mc.remote(proof.objects()[6]);
            boolean matching = own != null && api.guest(own) && api.live(own) && endpoint != null
                    && endpoint.getPort() == api.localPort(own) && Long.toUnsignedString(api.peer(own)).equals(guest.command.peer());
            state.guestPlay(proof.objects(), matching ? own : null, matching && api.transport(own));
        }
    }
    private boolean validHost(JoinState.Host host) throws Exception {
        WorldView proof = view;
        return !disabled && host != null && e4 != null && game != null && proof != null && System.nanoTime() - proof.nanos() <= JoinState.FRESH_NS
                && host.server == proof.objects()[7] && host.world.equals(proof.session()) && game.current(host.server)
                && e4.session() == host.session && e4.state(host.session).equals("STARTED") && e4.accessMode(host.session).equals("FRIENDS_ONLY")
                && e4.port(host.session) == host.port && game.port(host.server) == host.port
                && descriptor.expectedSteamId().equals(e4.steamId()) && Arrays.equals(e4.token(host.session), host.token);
    }

    /** The peer argument is from the exact native-receive dispatchFrame call, never IPC. */
    public static void inbound(Object runtime, long peer, Object key, byte[] token) {
        JoinBridge b = active; if (b == null) return;
        try {
            RuntimeAccess api = b.e4;
            if (api == null || runtime != api.runtime || !b.caller(runtime, "handleOpen", RuntimePatcher.TARGET, "dispatchFrame") || !api.key(key, peer)) return;
            JoinState.Host host = b.state.host();
            JoinState.Attempt grant = b.validHost(host) ? b.state.claim(peer, token, host, key, System.nanoTime()) : null;
            if (grant == null) {
                if (b.state.managed(api.session()) || b.state.aliasKnown(token)) { api.reset(peer, key); return; }
                api.originalOpen(runtime, peer, key, token); return;
            }
            api.originalOpen(runtime, peer, key, host.token.clone());
            Object connection = api.bridge(key);
            if (b.validHost(host) && api.live(connection) && api.host(connection, host.session) && api.peer(connection) == peer
                    && b.state.opened(grant, connection, host)) return;
            if (connection != null && api.host(connection, host.session)) api.close(connection);
            b.state.failed(grant);
        } catch (Throwable ignored) { b.fail("join-failed"); }
    }
    public static boolean outbound(Object runtime, Object bridge, byte[] token) {
        JoinBridge b = active; if (b == null) return false;
        try {
            RuntimeAccess api = b.e4;
            if (api == null || runtime != api.runtime || !b.caller(runtime, "sendOpen", E4 + "steam/SteamClientBridge", "acceptMinecraftConnection")
                    || !api.guest(bridge) || !api.live(bridge)) return false;
            JoinState.Attempt guest = b.state.guest();
            boolean owned = guest != null && token != null && guest.command.alias().equals(java.util.HexFormat.of().formatHex(token));
            if (owned && (b.disabled || !b.descriptor.expectedSteamId().equals(api.steamId()) || !b.state.sent(bridge, api.peer(bridge), token, System.nanoTime()))) return false;
            boolean result = api.originalSend(runtime, bridge, token);
            if (!result && owned) b.state.failed(guest); return result;
        } catch (Throwable ignored) { b.fail("join-failed"); return false; }
    }
    private boolean caller(Object runtime, String wrapper, String caller, String method) {
        List<StackWalker.StackFrame> stack = WALKER.walk(s -> s.dropWhile(f -> f.getDeclaringClass() == JoinBridge.class).limit(2).toList());
        return stack.size() == 2 && stack.get(0).getDeclaringClass() == runtime.getClass() && stack.get(0).getMethodName().equals(wrapper)
                && accepted(stack.get(0).getDeclaringClass()) && stack.get(1).getClassName().replace('.', '/').equals(caller)
                && stack.get(1).getMethodName().equals(method) && accepted(stack.get(1).getDeclaringClass());
    }
    private void pulse() {
        try {
            if (!disabled) {
                byte[] raw = files.commands();
                if (raw != null) {
                    String hash = JoinFiles.hash(raw);
                    if (!hash.equals(commandHash)) {
                        Commands commands = Commands.read(raw, descriptor.nonce(), System.currentTimeMillis());
                        if (commands.sequence() != commandSequence + 1) throw bad();
                        boolean identity = descriptor.expectedSteamId().equals(steamId);
                        for (Commands.Command command : commands.values()) state.command(command, identity, System.currentTimeMillis(), System.nanoTime());
                        commandHash = hash; commandSequence = commands.sequence();
                    }
                }
            }
            state.expire(System.nanoTime());
            RuntimeAccess api = e4;
            if (api != null) {
                for (Object bridge : state.closing()) api.close(bridge);
                JoinState.Attempt guest = state.guest();
                if (guest != null && guest.bridge != null && !guest.terminal()) {
                    if (!api.live(guest.bridge)) state.closed(guest); else if (api.transport(guest.bridge)) state.transport(guest);
                }
                for (JoinState.Attempt grant : state.grants()) if (grant.bridge != null && !grant.terminal() && !api.live(grant.bridge)) state.closed(grant);
                pollServer();
            }
            publish();
        } catch (Throwable ignored) { fail("adapter-unavailable"); try { publish(); } catch (Throwable unused) { } }
    }
    private void pollServer() throws Exception {
        JoinState.Host host = state.host(); long now = System.nanoTime();
        if (disabled || game == null || host == null || now < nextServerPoll || !validHost(host) || !serverPoll.compareAndSet(false, true)) return;
        nextServerPoll = now + 250_000_000L;
        try {
            game.execute(host.server, () -> {
                try {
                    if (!validHost(host)) return;
                    for (JoinState.Attempt grant : state.grants()) {
                        if (grant.host != host || grant.bridge == null || grant.terminal()) continue;
                        Map<String, Object> profile = game.gameProfile(host.server, grant.bridge, e4, Long.parseUnsignedLong(grant.command.peer()));
                        if (validHost(host)) { if (profile != null) { grant.gameProfile = profile; state.joined(grant, host); } else if (grant.state.equals("joined")) state.closed(grant); }
                    }
                } catch (Throwable ignored) { fail("join-failed"); }
                finally { serverPoll.set(false); }
            });
        } catch (Throwable error) { serverPoll.set(false); throw error; }
    }
    private void publish() throws Exception {
        JoinState.Host host = state.host(); boolean ready = !disabled && host != null && validHost(host);
        Map<String, Object> status = new LinkedHashMap<>(); status.put("format", "BlockHarborWorldJoinStatus/2");
        status.put("runId", descriptor.runId()); status.put("profileId", descriptor.profileId()); status.put("slot", descriptor.slot());
        status.put("snapshotId", descriptor.snapshotId()); status.put("nonce", descriptor.nonce()); status.put("pid", ProcessHandle.current().pid());
        status.put("sequence", ++sequence); status.put("commandSequence", commandSequence); status.put("steamId", steamId);
        status.put("identityPolicy", JoinDescriptor.POLICY); status.put("ready", ready); status.put("reason", disabled ? reason : ready ? "ready" : reason.equals("ready") ? "open-lan-required" : reason);
        status.put("hostSession", ready ? host.id : null); status.put("worldSessionId", ready ? host.world : null);
        status.put("localPlayer", disabled ? null : localPlayer);
        status.put("grants", state.grantStatus()); status.put("guest", state.guestStatus()); files.publish(Json.encode(status));
    }
    private void fail(String why) { disabled = true; reason = why; state.stop(); }
    boolean appearanceScope(AppearanceCommands.Scope scope) throws Exception {
        if (disabled || scope == null || localPlayer == null || view == null || System.nanoTime() - view.nanos() > JoinState.FRESH_NS) return false;
        JoinState.Host host = state.host();
        if (host != null && descriptor.runId().equals(scope.hostRunId()) && host.id.equals(scope.hostSession()) && host.world.equals(scope.worldSessionId()) && validHost(host)) return true;
        JoinState.Attempt guest = state.guest();
        return guest != null && guest.state.equals("joined") && guest.command.world().equals(scope.worldSessionId()) && guest.bridge != null && e4 != null && e4.live(guest.bridge);
    }
    private static String dSource(ProtectionDomain d) { if (d == null || d.getCodeSource() == null || d.getCodeSource().getLocation() == null) throw bad(); return d.getCodeSource().getLocation().toExternalForm(); }
    private static IllegalStateException bad() { return new IllegalStateException("World join adapter unavailable"); }
}
