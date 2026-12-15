package blockharbor.join.bridge;

import java.nio.file.Path;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Set;

/** An optional immutable M5 authority, held beside the already verified M4 run. */
record AppearanceDescriptor(Path file, JoinDescriptor join, String sessionId, String nonce, Path quickSkin) {
    static final String QUICK_SKIN_SHA256 = "382174dff844279538894db61b178595a0883a7630feaad0ecc8d3bd9580048b";
    static final long QUICK_SKIN_SIZE = 6170718;
    static final Set<String> IDENTITY = Set.of("runId", "profileId", "slot", "snapshotId", "nonce", "sessionId");
    static final Set<String> KEYS = Set.of("format", "runId", "profileId", "slot", "snapshotId", "nonce", "sessionId", "quickSkin", "quickSkinSha256");
    static AppearanceDescriptor read(JoinDescriptor join, JoinFiles guard) throws Exception {
        Path lease = join.file().getParent().getParent(), file = lease.resolve("appearance/descriptor.json");
        byte[] raw = guard.read(file, 32768); Map<String, Object> m = Json.object(raw);
        if (!m.keySet().equals(KEYS) || !"BlockHarborRoomAppearance/1".equals(m.get("format"))
                || !QUICK_SKIN_SHA256.equals(m.get("quickSkinSha256"))) throw bad();
        String session = JoinDescriptor.hex(m.get("sessionId"), 32), nonce = JoinDescriptor.hex(m.get("nonce"), 64);
        Path skin = Path.of(Json.string(m.get("quickSkin")));
        if (!skin.isAbsolute() || !skin.normalize().equals(skin) || !skin.toString().equals(m.get("quickSkin"))
                || !skin.getParent().equals(lease.resolve("inputs/m")) || !skin.getFileName().toString().toLowerCase(java.util.Locale.ROOT).endsWith(".jar")) throw bad();
        AppearanceDescriptor d = new AppearanceDescriptor(file, join, session, nonce, skin); d.identity(m);
        Path twin = lease.resolve("inputs/a/room-appearance.json");
        if (!java.util.Arrays.equals(raw, guard.read(twin, 32768))) throw bad();
        guard.hold(file, JoinFiles.hash(raw), 32768); guard.hold(twin, JoinFiles.hash(raw), 32768);
        guard.hold(skin, QUICK_SKIN_SHA256, QUICK_SKIN_SIZE);
        if (guard.ordinary(skin, false).size() != QUICK_SKIN_SIZE) throw bad();
        return d;
    }
    Map<String, Object> identity() {
        Map<String, Object> m = new LinkedHashMap<>(); m.put("runId", join.runId()); m.put("profileId", join.profileId());
        m.put("slot", join.slot()); m.put("snapshotId", join.snapshotId()); m.put("nonce", nonce); m.put("sessionId", sessionId); return m;
    }
    void identity(Map<String, Object> m) {
        for (var entry : identity().entrySet()) {
            Object actual = m.get(entry.getKey());
            if (entry.getKey().equals("slot")) { if (Json.number(actual) != join.slot()) throw bad(); }
            else if (!entry.getValue().equals(actual)) throw bad();
        }
    }
    private static IllegalArgumentException bad() { return new IllegalArgumentException("Invalid private appearance authority"); }
}
