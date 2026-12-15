package blockharbor.join.bridge;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.attribute.BasicFileAttributes;
import java.nio.file.attribute.FileTime;
import java.util.Arrays;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.zip.ZipFile;

/** Owned negative/identity/lifecycle contracts; never presented as live Steam acceptance. */
public final class WorldJoinHarness {
    private static int checks;
    private static final String HOST = "76561198000000001", PEER = "76561198000000002", WRONG = "76561198000000003";
    private static final String ID = "1".repeat(32), WORLD = "2".repeat(32), ALIAS = "3".repeat(32), NONCE = "4".repeat(64);
    private static final long MILLIS = 100_000, NANOS = 10_000_000_000L;
    private WorldJoinHarness() { }
    public static void main(String[] args) throws Exception {
        if (args.length == 5 && args[0].equals("privacy")) {
            Files.write(Path.of(args[2]), PrivacyPatcher.rewrite(Files.readAllBytes(Path.of(args[1])), args[3], Boolean.parseBoolean(args[4])));
            System.out.println("PASS: genuine Minecraft privacy sinks patched"); return;
        }
        if (args.length == 3 && args[0].equals("patch")) {
            try (ZipFile jar = new ZipFile(args[1])) {
                byte[] original = jar.getInputStream(jar.getEntry(RuntimePatcher.TARGET + ".class")).readAllBytes();
                byte[] patched = RuntimePatcher.rewrite(original); Files.write(Path.of(args[2]), patched);
                reject(() -> RuntimePatcher.rewrite(patched), "duplicate patch refused");
                original[original.length - 1] ^= 1; reject(() -> RuntimePatcher.rewrite(original), "changed upstream bytes refused");
            }
            System.out.println("PASS: exact genuine e4steam producer patched"); return;
        }
        json(); commands(); host(); guest(); patcher(); privacy(); io(Path.of(args[0]).toRealPath());
        System.out.println("PASS: " + checks + " owned world-join contracts; nativeWindowsIo=" + (JoinFiles.windows() ? "passed" : "not-applicable"));
    }
    private static void json() throws Exception {
        check(Json.object(bytes("{\"a\":1,\"b\":[true,null,\"\\u041c\"]}")).size() == 2, "strict JSON valid");
        reject(() -> Json.object(bytes("{\"x\":1,\"x\":2}")), "duplicate JSON");
        reject(() -> Json.object(bytes("{\"x\":01}")), "leading zero");
        reject(() -> Json.object(bytes("{\"x\":1.0}")), "integer-only JSON");
        reject(() -> Json.object(bytes("{\"x\":9223372036854775808}")), "overflow");
        reject(() -> Json.object(bytes("{\"x\":\"\\ud800\"}")), "unpaired surrogate");
        reject(() -> Json.object(new byte[]{(byte) 0xff}), "invalid UTF8");
        reject(() -> Json.object(bytes("[]")), "object root");
        reject(() -> Json.object(bytes("{} true")), "trailing payload");
        check(JoinDescriptor.steamId(HOST).equals(HOST), "individual SteamID");
        for (String invalid : List.of("0", "18446744073709551616", "076561198000000001", "76561197960265728", "103582791429521412"))
            reject(() -> JoinDescriptor.steamId(invalid), "invalid SteamID");
        reject(() -> JoinDescriptor.hex("A".repeat(32), 32), "canonical hex");
        Map<String, Object> status = new LinkedHashMap<>(); status.put("state", "joined"); status.put("admissionId", null);
        check(Json.object(Json.encode(status)).equals(status), "nullable strict JSON round trip");
    }
    private static void commands() throws Exception {
        Map<String, Object> c = new LinkedHashMap<>(Map.of("action", "allow", "id", ID, "peerSteamId", PEER, "alias", ALIAS, "worldSessionId", WORLD, "expiresAt", MILLIS + 1000));
        Map<String, Object> root = new LinkedHashMap<>(Map.of("format", "BlockHarborWorldJoinCommands/1", "nonce", NONCE, "sequence", 1, "commands", List.of(c)));
        check(Commands.read(Json.encode(root), NONCE, MILLIS).values().size() == 1, "bounded allow parsed");
        reject(() -> Commands.read(Json.encode(root), "f".repeat(64), MILLIS), "wrong run nonce");
        c.put("expiresAt", MILLIS + 120001); reject(() -> Commands.read(Json.encode(root), NONCE, MILLIS), "excess grant lifetime");
        c.put("expiresAt", MILLIS); reject(() -> Commands.read(Json.encode(root), NONCE, MILLIS), "expired grant");
        c.put("expiresAt", MILLIS + 1000); c.put("endpoint", "unexpected"); reject(() -> Commands.read(Json.encode(root), NONCE, MILLIS), "unknown command field");
        c.remove("endpoint"); root.put("commands", java.util.Collections.nCopies(17, c)); reject(() -> Commands.read(Json.encode(root), NONCE, MILLIS), "command batch bound");
        root.put("commands", List.of(c, c)); reject(() -> Commands.read(Json.encode(root), NONCE, MILLIS), "duplicate command attempt");
        root.put("commands", List.of(c)); root.put("sequence", 0); reject(() -> Commands.read(Json.encode(root), NONCE, MILLIS), "positive sequence");
    }
    private static JoinState bound(Object server, Object session) {
        JoinState state = new JoinState(); state.bind(server, session, WORLD, HOST, new byte[16], 25565, NANOS); return state;
    }
    private static Commands.Command allow(String id, String alias) { return new Commands.Command("allow", id, PEER, alias, WORLD, MILLIS + 30_000); }
    private static Commands.Command connect(String id, String alias) { return new Commands.Command("connect", id, HOST, alias, WORLD, MILLIS + 30_000); }
    private static Commands.Command action(String action, String id) { return new Commands.Command(action, id, null, null, null, 0); }
    private static void host() throws Exception {
        Object server = new Object(), session = new Object(), key = new Object(); JoinState state = bound(server, session); JoinState.Host h = state.host();
        check(!state.managed(session), "ordinary pre-latch e4 behavior");
        state.command(allow(ID, ALIAS), true, MILLIS, NANOS);
        check(state.managed(session) && state.grants().getFirst().state.equals("ready"), "successful allow latches exact session");
        check(state.claim(Long.parseLong(WRONG), HexFormat.of().parseHex(ALIAS), h, key, NANOS) == null, "wrong native peer denied");
        check(!state.grants().getFirst().consumed, "wrong peer cannot burn grant");
        check(state.claim(Long.parseLong(PEER), new byte[16], h, key, NANOS) == null && state.managed(session), "raw original token fails managed gate");
        JoinState.Attempt a = state.claim(Long.parseLong(PEER), HexFormat.of().parseHex(ALIAS), h, key, NANOS);
        check(a != null && a.consumed && a.admission == null, "actual OPEN consumes but is not admission");
        check(state.claim(Long.parseLong(PEER), HexFormat.of().parseHex(ALIAS), h, new Object(), NANOS) == null, "single-use OPEN");
        check(state.opened(a, new Object(), h) && a.state.equals("admitted") && a.admission.length() == 32, "actual bridge admission differs from play");
        check(!a.state.equals("joined"), "transport never proves play");
        state.joined(a, h); check(a.state.equals("joined"), "same host server receipt");
        state.command(action("revoke", ID), true, MILLIS, NANOS); check(a.state.equals("revoked") && state.closing().size() == 1, "revoke closes only owned bridge");
        check(state.managed(session), "revoke all grants preserves latch");
        state.loseHost(); check(state.managed(session), "lost observer freshness cannot reopen raw tokens");
        Object nextSession = new Object(); state.session(nextSession); state.bind(new Object(), nextSession, WORLD, HOST, new byte[16], 25565, NANOS);
        check(!state.managed(nextSession) && state.claim(Long.parseLong(PEER), HexFormat.of().parseHex(ALIAS), state.host(), key, NANOS) == null, "old alias cannot enter reopened world");
        JoinState other = bound(new Object(), new Object()); check(other.claim(Long.parseLong(PEER), HexFormat.of().parseHex(ALIAS), other.host(), key, NANOS) == null, "same Steam account other window has no grant");
        state = bound(server, session); state.command(action("revoke", ID), true, MILLIS, NANOS); state.command(allow(ID, ALIAS), true, MILLIS, NANOS);
        check(state.grants().getFirst().state.equals("failed") && !state.managed(session), "revoke before allow tombstone");
        state = bound(server, session); state.command(allow(ID, ALIAS), true, MILLIS, NANOS); state.expire(NANOS + 31_000_000_000L);
        check(state.grants().getFirst().terminal() && state.managed(session), "expiry cannot reopen raw tokens");
        state = bound(server, session); state.command(allow(ID, ALIAS), false, MILLIS, NANOS);
        check(state.grants().getFirst().state.equals("failed"), "unattested host identity cannot grant");
        state = bound(server, session); state.command(allow(ID, "0".repeat(32)), true, MILLIS, NANOS);
        check(state.grants().getFirst().state.equals("failed"), "alias cannot equal original token");
        state = bound(server, session);
        for (int i = 1; i <= 65; i++) {
            String id = String.format("%032x", i), alias = String.format("%032x", i + 1000);
            state.command(allow(id, alias), true, MILLIS, NANOS);
            JoinState.Attempt current = state.grants().getLast();
            if (!current.command.id().equals(id) || !current.state.equals("ready")) throw new AssertionError("Sequential admission stalled");
            state.command(action("revoke", id), true, MILLIS, NANOS);
        }
        check(state.grants().size() <= 32 && state.managed(session), "65 sequential grants evict only terminal receipts");
    }
    private static void guest() throws Exception {
        JoinState state = new JoinState(); state.command(connect(ID, ALIAS), false, MILLIS, NANOS);
        check(state.guest().state.equals("waiting"), "startup identity waits before dispatch");
        Object bridge = new Object(); check(!state.sent(bridge, Long.parseLong(HOST), HexFormat.of().parseHex(ALIAS), NANOS), "no OPEN before explicit dispatch");
        state.guest().dispatched = true;
        check(!state.sent(bridge, Long.parseLong(WRONG), HexFormat.of().parseHex(ALIAS), NANOS), "guest exact host peer");
        check(state.sent(bridge, Long.parseLong(HOST), HexFormat.of().parseHex(ALIAS), NANOS), "owned guest OPEN");
        check(!state.sent(bridge, Long.parseLong(HOST), HexFormat.of().parseHex(ALIAS), NANOS), "guest OPEN replay");
        Object level = new Object(), player = new Object(), listener = new Object(), connection = new Object();
        Object[] view = {false, level, player, level, listener, listener, connection, null, false, true};
        check(!state.guestPlay(view, bridge, true), "transport without genuine login rejected");
        state.login(connection); check(!state.guestPlay(view, new Object(), true), "other bridge cannot prove play");
        check(!state.guestPlay(view, bridge, false), "login without transport rejected");
        check(state.guestPlay(view, bridge, true) && state.guest().state.equals("joined"), "actual matching game tuple joins");
        check(state.guest().admission.equals(JoinState.admission(allow(ID, ALIAS))), "independent host and guest correlation");
        state.logout(); check(state.guest().state.equals("disconnected"), "logout revokes game proof");
        state = new JoinState(); state.command(action("cancel", ID), false, MILLIS, NANOS); state.command(connect(ID, ALIAS), false, MILLIS, NANOS);
        check(state.guest().state.equals("cancelled"), "cancel before connect tombstone");
        state.guest().dispatched = true; check(!state.sent(bridge, Long.parseLong(HOST), HexFormat.of().parseHex(ALIAS), NANOS), "cancelled alias never sends");
        state = new JoinState(); state.command(connect(ID, ALIAS), true, MILLIS, NANOS); state.command(action("cancel", ID), true, MILLIS, NANOS);
        state.command(connect(ID, ALIAS), true, MILLIS, NANOS); check(state.guest().state.equals("cancelled"), "idempotent late connect stays cancelled");
    }
    private static void patcher() throws Exception {
        byte[] raw; try (var stream = WorldJoinHarness.class.getResourceAsStream("OwnedRuntimeFixture.class")) { raw = stream.readAllBytes(); }
        reject(() -> RuntimePatcher.rewrite(raw), "owned fixture is not genuine pinned producer");
        byte[] patched = RuntimePatcher.rewriteShape(raw, "blockharbor/join/bridge/OwnedRuntimeFixture");
        class Loader extends ClassLoader { Loader() { super(WorldJoinHarness.class.getClassLoader()); } Class<?> create() { return defineClass("blockharbor.join.bridge.OwnedRuntimeFixture", patched, 0, patched.length); } }
        Class<?> type = new Loader().create(); Object object = type.getConstructor().newInstance();
        type.getMethod("dispatch", long.class, link.e4steam.steam.SteamBridgeRegistry.Key.class, byte[].class).invoke(object, 1L, new link.e4steam.steam.SteamBridgeRegistry.Key(), new byte[16]);
        check((int) type.getField("opens").get(object) == 0, "unauthorized wrapper never reaches original");
        var original = type.getDeclaredMethod("blockharbor$original$handleOpen", long.class, link.e4steam.steam.SteamBridgeRegistry.Key.class, byte[].class); original.setAccessible(true);
        original.invoke(object, 1L, new link.e4steam.steam.SteamBridgeRegistry.Key(), new byte[16]);
        check((int) type.getField("opens").get(object) == 1, "original Code remains executable");
        var send = type.getDeclaredMethod("sendOpen", link.e4steam.steam.SteamConnectionBridge.class, byte[].class); send.setAccessible(true);
        check(Boolean.FALSE.equals(send.invoke(object, new link.e4steam.steam.SteamConnectionBridge(), new byte[16])), "boolean wrapper verified");
        reject(() -> RuntimePatcher.rewriteShape(patched, "blockharbor/join/bridge/OwnedRuntimeFixture"), "double-wrapper refused");
        check(!Arrays.equals(raw, patched), "wrappers actually installed");
    }
    private record Stamp(boolean folder, Object key, long created, long modified, long length, boolean link) implements BasicFileAttributes {
        public FileTime creationTime() { return FileTime.fromMillis(created); }
        public FileTime lastModifiedTime() { return FileTime.fromMillis(modified); }
        public FileTime lastAccessTime() { return FileTime.fromMillis(modified); }
        public boolean isDirectory() { return folder; }
        public boolean isRegularFile() { return !folder && !link; }
        public boolean isSymbolicLink() { return link; }
        public boolean isOther() { return false; }
        public long size() { return length; }
        public Object fileKey() { return key; }
    }
    public static final class Capture implements org.slf4j.Logger {
        String message; Object first, second; Throwable failure;
        public void info(String value, Object a, Object b) { message = value; first = a; second = b; }
        public void error(String value, Throwable error) { message = value; failure = error; }
    }
    private static Class<?> privacyFixture(String name, boolean worker) throws Exception {
        byte[] raw; try (var stream = WorldJoinHarness.class.getResourceAsStream(name + ".class")) { raw = stream.readAllBytes(); }
        String full = "blockharbor/join/bridge/" + name; byte[] patched = PrivacyPatcher.rewrite(raw, full, worker);
        reject(() -> PrivacyPatcher.rewrite(patched, full, worker), "privacy double-patch refused");
        class Loader extends ClassLoader { Loader() { super(WorldJoinHarness.class.getClassLoader()); } Class<?> create() { return defineClass(full.replace('/', '.'), patched, 0, patched.length); } }
        return new Loader().create();
    }
    private static void privacy() throws Exception {
        String endpoint = "e4steam-" + HOST + "-" + ALIAS + ".steam";
        JoinPrivacy.remember(connect(ID, ALIAS));
        Map<Object, Object> display = new LinkedHashMap<>();
        boolean[] called = {false};
        JoinPrivacy.displayThen(display, endpoint, () -> { check(display.get(endpoint).equals("blockharbor.invalid"), "safe display precedes invite"); called[0] = true; });
        check(called[0] && display.size() == 1, "normal invite invoked exactly after safe display");
        Class<?> screen = privacyFixture("OwnedScreenLogFixture", false), worker = privacyFixture("OwnedWorkerLogFixture", true);
        Object s = screen.getConstructor().newInstance(); Capture logger = new Capture();
        screen.getMethod("connect", org.slf4j.Logger.class, String.class).invoke(s, logger, endpoint);
        check(logger.first.equals("blockharbor.invalid") && logger.second.equals(25565), "actual transformed info alias redacted");
        screen.getMethod("connect", org.slf4j.Logger.class, String.class).invoke(s, logger, "ordinary.example");
        check(logger.first.equals("ordinary.example") && logger.message.equals("Connecting to {}, {}"), "non-M4 connection log unchanged");
        screen.getMethod("ordinary", org.slf4j.Logger.class, String.class).invoke(s, logger, "ordinary.example");
        check(logger.message.equals("Ordinary {} {}"), "other logger invocation untouched");
        Object w = worker.getConstructor().newInstance(); worker.getField("logger").set(w, logger);
        Exception secret = new Exception("Failed " + endpoint); secret.addSuppressed(new Exception(ALIAS)); worker.getField("exception").set(w, secret);
        worker.getMethod("run").invoke(w);
        check(logger.failure != secret && !logger.failure.toString().contains(ALIAS) && logger.failure.getCause() == null && logger.failure.getSuppressed().length == 0, "actual transformed error cannot re-expose token");
        check(!worker.getField("first").get(w).toString().contains(ALIAS) && worker.getField("first").get(w).equals(worker.getField("second").get(w)), "both actual exception UI getters sanitized");
        Exception ordinary = new Exception("ordinary failure"); worker.getField("exception").set(w, ordinary); worker.getMethod("run").invoke(w);
        check(logger.failure == ordinary && worker.getField("first").get(w).equals("ordinary failure"), "ordinary Throwable and UI message unchanged");
        Exception nested = new Exception("outer", new Exception(endpoint));
        check(JoinPrivacy.safe(nested) != nested, "nested cause alias redacted");
        check(JoinPrivacy.message(new Exception(ALIAS)).equals("[private-world]"), "bare alias redacted");
        for (int i = 0; i < 80; i++) JoinPrivacy.displayThen(display, "owned" + i, () -> { });
        check(display.size() == 64, "private upstream display cache remains bounded");
    }
    private static void io(Path root) throws Exception {
        BasicFileAttributes parent = new Stamp(true, null, 10, 11, 0, false);
        check(JoinFiles.sameParent(parent, new Stamp(true, null, 10, 12, 0, false)), "Windows null-key parent tolerates own child updates");
        check(!JoinFiles.sameParent(parent, new Stamp(true, null, 12, 12, 0, false)), "replaced null-key parent rejected");
        check(!JoinFiles.sameParent(parent, new Stamp(true, null, 10, 12, 0, true)), "redirected parent rejected");
        BasicFileAttributes before = new Stamp(false, "old", 10, 11, 20, false), after = new Stamp(false, "new", 12, 13, 30, false);
        check(JoinFiles.retryable(before, after, new java.io.IOException("replaced"), false), "proven ordinary atomic read replacement retries");
        check(!JoinFiles.retryable(before, before, new java.io.IOException("unknown"), false), "unchanged unknown IO does not retry");
        check(!JoinFiles.retryable(before, after, new IllegalArgumentException("malformed"), false), "protocol failures never enter IO retry");
        check(!JoinFiles.retryable(before, new Stamp(false, "new", 12, 13, 30, true), new java.io.IOException(), false), "symlink does not enter IO retry");
        check(JoinFiles.retryable(before, before, new java.nio.file.AccessDeniedException("owned"), true), "bounded Windows sharing retry");
        Path lease = root.resolve("io-lease"), directory = lease.resolve("join"), inputs = lease.resolve("inputs/a");
        Files.createDirectories(directory); Files.createDirectories(inputs);
        Path descriptor = directory.resolve("descriptor.json"); byte[] immutable = bytes("{\"owned\":true}");
        Files.write(descriptor, immutable); Files.write(inputs.resolve("world-join.json"), immutable);
        JoinFiles files = new JoinFiles();
        try {
            files.bind(descriptor, immutable);
            check(files.commands() == null, "initial command absence is bounded startup");
            byte[] command = bytes("{\"sequence\":1}"); Path temporary = directory.resolve("command-owned.tmp");
            Files.write(temporary, command); Files.move(temporary, directory.resolve("commands.json"), java.nio.file.StandardCopyOption.ATOMIC_MOVE);
            check(Arrays.equals(command, files.commands()), "real guarded command file read");
            files.publish(bytes("{\"sequence\":1}")); files.publish(bytes("{\"sequence\":2}"));
            check(Arrays.equals(bytes("{\"sequence\":2}"), Files.readAllBytes(directory.resolve("status.json"))), "real atomic status writer with retained descriptor");
            if (JoinFiles.windows()) reject(() -> Files.write(descriptor, bytes("changed")), "Windows immutable descriptor denies writes");
            Files.write(directory.resolve("status.json"), bytes("{\"sequence\":9}"));
            reject(() -> files.publish(bytes("{\"sequence\":3}")), "replaced report cannot be overwritten as own receipt");
        } finally { files.close(); }
    }
    private static byte[] bytes(String s) { return s.getBytes(StandardCharsets.UTF_8); }
    private static void check(boolean value, String message) { if (!value) throw new AssertionError(message); checks++; }
    private interface Checked { void run() throws Exception; }
    private static void reject(Checked action, String message) throws Exception { try { action.run(); } catch (Exception expected) { checks++; return; } throw new AssertionError(message); }
}
