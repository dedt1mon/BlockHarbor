package blockharbor.join.bridge;

import java.awt.image.BufferedImage;
import java.io.ByteArrayOutputStream;
import java.lang.instrument.Instrumentation;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.zip.ZipFile;
import javax.imageio.ImageIO;

/** Owned IPC/image/fail-closed contracts; actual Steam, game and GPU are not run here. */
public final class RoomAppearanceHarness {
    private static int checks;
    private RoomAppearanceHarness() { }
    public static void main(String[] args) throws Exception {
        if (args.length == 3 && args[0].equals("patch")) {
            Path root = Path.of(args[2]); Files.createDirectories(root);
            try (ZipFile jar = new ZipFile(args[1])) {
                for (String name : AppearancePatcher.PINS.keySet()) {
                    byte[] original = jar.getInputStream(jar.getEntry(name + ".class")).readAllBytes(); byte[] patched = AppearancePatcher.rewrite(original, name);
                    Path target = root.resolve(name + ".class"); Files.createDirectories(target.getParent()); Files.write(target, patched);
                    reject(() -> AppearancePatcher.rewrite(patched, name), "duplicate patch"); original[original.length - 1] ^= 1;
                    reject(() -> AppearancePatcher.rewrite(original, name), "changed producer");
                }
            }
            System.out.println("PASS: 6 genuine Quick Skin classes patched; upstream files unchanged"); return;
        }
        Path output = Path.of(args[0]); Files.createDirectories(output); png(output); commands(); closed(); identity(); heartbeat(); revisions();
        System.out.println("PASS: " + checks + " owned room-appearance contracts; minecraft=NOT_RUN; steam=NOT_RUN");
    }
    private static void png(Path output) throws Exception {
        BufferedImage image = new BufferedImage(64, 64, BufferedImage.TYPE_INT_ARGB);
        for (int y = 0; y < 64; y++) for (int x = 0; x < 64; x++) image.setRGB(x, y, ((x * 3 + y) & 255) << 24 | x << 16 | y << 8 | (x ^ y));
        ByteArrayOutputStream encoded = new ByteArrayOutputStream(); ImageIO.write(image, "PNG", encoded);
        byte[] canonical = AppearancePng.normalize(encoded.toByteArray()); AppearancePng.validate(canonical);
        check(canonical.length < 32768, "pixel PNG bound"); check(Arrays.equals(canonical, AppearancePng.normalize(canonical)), "repeat canonical pixel PNG");
        BufferedImage decoded = ImageIO.read(new java.io.ByteArrayInputStream(canonical));
        for (int y = 0; y < 64; y++) for (int x = 0; x < 64; x++) if (image.getRGB(x, y) != decoded.getRGB(x, y)) throw new AssertionError("RGBA mismatch");
        check(true, "all RGBA pixels retained"); Files.write(output.resolve("java-pixel-skin.png"), canonical);
        ByteArrayOutputStream tagged = new ByteArrayOutputStream(); tagged.write(canonical, 0, canonical.length - 12);
        chunk(tagged, "tEXt", new byte[100000]); tagged.write(canonical, canonical.length - 12, 12);
        check(Arrays.equals(canonical, AppearancePng.normalize(tagged.toByteArray())), "large source metadata removed without pixel changes");
        reject(() -> AppearancePng.validate(tagged.toByteArray()), "metadata never enters wire cache");
        ByteArrayOutputStream compressed = new ByteArrayOutputStream();
        try (var zip = new java.util.zip.DeflaterOutputStream(compressed)) { zip.write(new byte[100000]); }
        ByteArrayOutputStream bomb = new ByteArrayOutputStream(); bomb.write(canonical, 0, 33); chunk(bomb, "IDAT", compressed.toByteArray()); chunk(bomb, "IEND", new byte[0]);
        reject(() -> AppearancePng.normalize(bomb.toByteArray()), "bounded decompression before image reader");
        byte[] bad = canonical.clone(); bad[bad.length - 1] ^= 1; reject(() -> AppearancePng.validate(bad), "CRC rejected");
        reject(() -> AppearancePng.validate(Arrays.copyOf(canonical, canonical.length - 1)), "truncated PNG");
        reject(() -> AppearancePng.validate(Arrays.copyOf(canonical, canonical.length + 1)), "trailing bytes");
        byte[] large = canonical.clone(); large[19] = 63; reject(() -> AppearancePng.normalize(large), "foreign dimension before decoder");
        reject(() -> AppearancePng.normalize(new byte[1024 * 1024 + 1]), "source encoded bound before decoder");
        reject(() -> AppearancePng.validate(new byte[128]), "unknown image format");
        reject(() -> AppearanceConsumer.verify(canonical), "PNG is not a render producer");
    }
    private static void chunk(ByteArrayOutputStream target, String type, byte[] bytes) throws Exception {
        var out = new java.io.DataOutputStream(target); byte[] tag = type.getBytes(java.nio.charset.StandardCharsets.US_ASCII); out.writeInt(bytes.length); out.write(tag); out.write(bytes);
        var crc = new java.util.zip.CRC32(); crc.update(tag); crc.update(bytes); out.writeInt((int) crc.getValue());
    }
    private static AppearanceDescriptor descriptor() {
        JoinDescriptor join = new JoinDescriptor(Path.of("/owned/join/descriptor.json"), "1".repeat(32), "2".repeat(32), 7,
                "3".repeat(64), "4".repeat(64), "76561198000000001", Path.of("/owned/world.jar"), "5".repeat(64), Path.of("/owned/e4.jar"));
        return new AppearanceDescriptor(Path.of("/owned/appearance/descriptor.json"), join, "6".repeat(32), "e".repeat(64), Path.of("/owned/quick.jar"));
    }
    private static Map<String, Object> local() {
        Map<String, Object> m = new LinkedHashMap<>(); m.put("revision", 1); m.put("eventId", "7".repeat(32)); m.put("origin", "main-at-start"); m.put("sha256", null); m.put("size", 0); m.put("model", "classic"); return m;
    }
    private static Map<String, Object> command() {
        Map<String, Object> m = new LinkedHashMap<>(descriptor().identity()); m.put("format", "BlockHarborRoomAppearanceCommands/1"); m.put("sequence", 1); m.put("local", local()); m.put("roster", null); return m;
    }
    private static AppearanceCommands parse(Map<String, Object> m) throws Exception { return AppearanceCommands.read(Json.encode(m), descriptor()); }
    private static void commands() throws Exception {
        Map<String, Object> m = command(); check(parse(m).local().skin().sha256() == null, "explicit initial clear");
        check(!descriptor().nonce().equals(descriptor().join().nonce()), "independent M5 and M4 nonce");
        m.put("nonce", "f".repeat(64)); Map<String, Object> wrongNonce = m; reject(() -> parse(wrongNonce), "other run nonce"); m = command();
        m.put("sessionId", "f".repeat(32)); Map<String, Object> wrongSession = m; reject(() -> parse(wrongSession), "other appearance window");
        m = command(); m.put("extra", true); Map<String, Object> unknown = m; reject(() -> parse(unknown), "unknown authority field");
        m = command(); m.put("local", null); Map<String, Object> empty = m; reject(() -> parse(empty), "empty command not a clear");
        Map<String, Object> roster = new LinkedHashMap<>(); roster.put("revision", 1); roster.put("scope", null); roster.put("players", List.of());
        m.put("roster", roster); check(parse(m).roster().scope() == null && parse(m).local() == null, "roster clear preserves local");
        roster.put("scope", Map.of("hostRunId", "8".repeat(32), "hostSession", "9".repeat(32), "worldSessionId", "a".repeat(32)));
        Map<String, Object> player = new LinkedHashMap<>(local()); player.remove("eventId"); player.remove("origin"); player.put("uuid", "12345678-1234-4234-8234-123456789abc");
        roster.put("players", List.of(player)); check(parse(m).roster().players().size() == 1, "UUID-bound private roster");
        roster.put("players", List.of(player, player)); Map<String, Object> players = m; reject(() -> parse(players), "duplicate UUID denied");
        roster.put("players", List.of(player)); player.put("steamId", "76561198000000002"); reject(() -> parse(players), "Steam identity never accepted from renderer announcement"); player.remove("steamId");
        player.put("uuid", "12345678-1234-4234-8234-123456789ABC"); reject(() -> parse(players), "canonical UUID required");
        player.put("uuid", "12345678-1234-4234-8234-123456789abc"); player.put("revision", 0); reject(() -> parse(players), "positive revision required");
        player.put("revision", 1); player.put("sha256", "b".repeat(64)); player.put("size", 32769); reject(() -> parse(players), "skin encoded bound");
        player.put("size", 100); player.put("model", "auto"); reject(() -> parse(players), "resolved model required");
        player.put("model", "slim"); check(parse(players).roster().players().getFirst().skin().model().equals("slim"), "explicit slim model");
        roster.put("scope", null); reject(() -> parse(players), "scope-less renderer data refused");
    }
    private static void closed() throws Exception {
        var constructor = AppearanceBridge.class.getDeclaredConstructor(JoinBridge.class, JoinFiles.class, Object.class, Instrumentation.class,
                AppearanceDescriptor.class, AppearanceFiles.class, Map.class); constructor.setAccessible(true);
        AppearanceBridge bridge = constructor.newInstance(null, null, null, null, null, null, Map.of());
        var disabled = AppearanceBridge.class.getDeclaredField("disabled"); disabled.setAccessible(true); disabled.set(bridge, true);
        for (String name : AppearancePatcher.PINS.keySet()) check(Arrays.equals(new byte[]{0}, bridge.transform(null, null, name, null, null, new byte[20])), "disabled producer refuses class");
        check(bridge.transform(null, null, "ordinary/Unrelated", null, null, new byte[20]) == null, "unrelated class preserved");
    }
    private static void identity() {
        JoinState state = new JoinState(); Object server = new Object(), session = new Object();
        state.bind(server, session, "a".repeat(32), "76561198000000001", new byte[16], 12345, 100);
        Commands.Command c = new Commands.Command("allow", "b".repeat(32), "76561198000000002", "c".repeat(32), "a".repeat(32), 1100);
        state.command(c, true, 100, 100); JoinState.Attempt attempt = state.grants().getFirst();
        check(attempt.status(false).containsKey("gameProfile") && attempt.status(false).get("gameProfile") == null, "no UUID from permission alone");
        attempt.gameProfile = Map.of("uuid", "12345678-1234-4234-8234-123456789abc", "name", "OwnedPlayer");
        check(attempt.status(false).get("gameProfile") == null, "unjoined profile not published");
        attempt.state = "joined"; check(attempt.status(false).get("gameProfile").equals(attempt.gameProfile), "only joined server profile exposed");
        attempt.state = "revoked"; check(attempt.status(false).get("gameProfile") == null, "revocation removes profile authority");
    }
    private static void heartbeat() throws Exception {
        AppearanceHeartbeat lease = new AppearanceHeartbeat(); check(!lease.fresh(100), "no authority before first command");
        lease.observe(1, 100); check(lease.fresh(101), "fresh launcher command");
        check(!lease.fresh(101 + AppearanceHeartbeat.FRESH_NS), "stopped launcher expires remote projection");
        reject(() -> lease.observe(1, 102 + AppearanceHeartbeat.FRESH_NS), "durable old command cannot revive expired room");
        lease.observe(2, 103 + AppearanceHeartbeat.FRESH_NS); check(lease.fresh(104 + AppearanceHeartbeat.FRESH_NS), "new live heartbeat reauthorizes current snapshot");
        reject(() -> lease.observe(1, 105 + AppearanceHeartbeat.FRESH_NS), "late old command fenced after recovery");
    }
    private static void revisions() {
        AppearanceCommands.Skin a = new AppearanceCommands.Skin("a".repeat(64), 100, "classic"), b = new AppearanceCommands.Skin("b".repeat(64), 100, "slim");
        AppearanceBridge.Event first = new AppearanceBridge.Event("1".repeat(32), 1, 3, a);
        AppearanceBridge.Event latest = new AppearanceBridge.Event("2".repeat(32), 2, 3, b);
        check(AppearanceBridge.afterGameAck(first, first, 4, 2) == null, "own game acknowledgement has no echo");
        AppearanceBridge.Event rebased = AppearanceBridge.afterGameAck(latest, first, 4, 3);
        check(rebased != null && rebased.base() == 4 && rebased.sequence() == 3 && rebased.skin().equals(b) && !rebased.id().equals(latest.id()), "rapid latest choice rebased once after previous acknowledgement");
        check(AppearanceBridge.afterGameAck(rebased, rebased, 5, 4) == null, "rebased acknowledgement also has no echo");
        check(AppearanceBridge.afterGameAck(null, first, 4, 3) == null, "launcher override clears old pending game intent");
        check(AppearanceBridge.afterGameAck(rebased, first, 6, 5) == null, "old base cannot overwrite newer launcher revision");
    }
    private interface Action { void run() throws Exception; }
    private static void reject(Action action, String reason) throws Exception { try { action.run(); } catch (Exception expected) { checks++; return; } throw new AssertionError(reason); }
    private static void check(boolean value, String reason) { if (!value) throw new AssertionError(reason); checks++; }
}
