package blockharbor.join.bridge;

import java.nio.file.Path;
import java.util.Map;
import java.util.Set;

/** Immutable run authority. The mutable command file cannot change these bindings. */
record JoinDescriptor(Path file, String runId, String profileId, int slot, String snapshotId, String nonce,
                      String expectedSteamId, Path worldAgent, String worldAgentSha256, Path e4steam) {
    static final String E4_SHA256 = "74d22467d6dfa34fc78835563c2517b2447bba591fb13fa993a384fe74299580";
    static final String POLICY = "e4steam-0.3.8-minecraft-session-v1";
    private static final Set<String> KEYS = Set.of("format", "runId", "profileId", "slot", "snapshotId", "nonce",
            "expectedSteamId", "worldAgent", "worldAgentSha256", "e4steam", "e4steamSha256");

    static JoinDescriptor read(String option, Path agent, JoinFiles files) throws Exception {
        if (option == null || option.length() > 8192) throw bad();
        // The JVM argv may use the exact Windows DOS alias chosen by the launcher.
        Path supplied = Path.of(option); if (!supplied.isAbsolute() || !supplied.normalize().equals(supplied)) throw bad();
        Path path = supplied.toRealPath(); files.ordinary(path, false);
        byte[] raw = files.read(path, 32768); Map<String, Object> m = Json.object(raw);
        if (!m.keySet().equals(KEYS) || !"BlockHarborWorldJoin/1".equals(m.get("format"))
                || !E4_SHA256.equals(m.get("e4steamSha256"))) throw bad();
        String run = hex(m.get("runId"), 32), profile = hex(m.get("profileId"), 32), snapshot = hex(m.get("snapshotId"), 64), nonce = hex(m.get("nonce"), 64);
        long slot = Json.number(m.get("slot")); if (slot < 0 || slot > 127) throw bad();
        Path world = path(m.get("worldAgent")), e4 = path(m.get("e4steam"));
        String worldHash = hex(m.get("worldAgentSha256"), 64), steamId = steamId(m.get("expectedSteamId"));
        Path directory = path.getParent(), lease = directory == null ? null : directory.getParent();
        if (lease == null || !path.getFileName().toString().equals("descriptor.json") || !directory.getFileName().toString().equals("join")
                || !agent.equals(lease.resolve("inputs/a/world-join.jar")) || !world.equals(lease.resolve("inputs/a/world-observer.jar"))
                || !e4.getParent().equals(lease.resolve("inputs/m")) || !e4.getFileName().toString().toLowerCase(java.util.Locale.ROOT).endsWith(".jar")) throw bad();
        if (!java.util.Arrays.equals(raw, files.read(lease.resolve("inputs/a/world-join.json"), 32768))) throw bad();
        files.hold(world, worldHash, 1024 * 1024); files.hold(e4, E4_SHA256, 16349868); files.bind(path, raw);
        return new JoinDescriptor(path, run, profile, (int) slot, snapshot, nonce, steamId, world, worldHash, e4);
    }
    static String hex(Object raw, int count) { String value = Json.string(raw); if (!value.matches("[0-9a-f]{" + count + "}")) throw bad(); return value; }
    static String steamId(Object raw) {
        String value = Json.string(raw); if (!value.matches("[1-9][0-9]{16,19}")) throw bad();
        long number; try { number = Long.parseUnsignedLong(value); } catch (NumberFormatException e) { throw bad(); }
        if ((number >>> 56) != 1 || ((number >>> 52) & 15) != 1 || ((number >>> 32) & 0xfffff) != 1 || (number & 0xffffffffL) == 0) throw bad();
        return value;
    }
    private static Path path(Object raw) {
        String value = Json.string(raw); if (value.isEmpty() || value.codePoints().anyMatch(c -> c < 32 || c == 127)) throw bad();
        Path result = Path.of(value); if (!result.isAbsolute() || !result.normalize().equals(result) || !result.toString().equals(value)) throw bad(); return result;
    }
    private static IllegalArgumentException bad() { return new IllegalArgumentException("Invalid private world join authority"); }
}
