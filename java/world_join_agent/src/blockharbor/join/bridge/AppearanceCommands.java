package blockharbor.join.bridge;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;

/** Revisioned private commands. A null operation and an explicit clear are distinct. */
record AppearanceCommands(long sequence, Local local, Roster roster) {
    record Skin(String sha256, int size, String model) { }
    record Local(long revision, String eventId, String origin, Skin skin) { }
    record Scope(String hostRunId, String hostSession, String worldSessionId) { }
    record Participant(UUID uuid, long revision, Skin skin) { }
    record Roster(long revision, Scope scope, List<Participant> players) { }
    static AppearanceCommands read(byte[] raw, AppearanceDescriptor d) throws Exception {
        if (raw.length > 65536) throw bad(); Map<String, Object> m = Json.object(raw, 65536); d.identity(m);
        if (!m.keySet().equals(Set.of("format", "runId", "profileId", "slot", "snapshotId", "nonce", "sessionId", "sequence", "local", "roster"))
                || !"BlockHarborRoomAppearanceCommands/1".equals(m.get("format"))) throw bad();
        long sequence = positive(m.get("sequence")); Local local = null; Roster roster = null;
        if (m.get("local") != null) {
            Map<String, Object> l = object(m.get("local"));
            if (!l.keySet().equals(Set.of("revision", "eventId", "origin", "sha256", "size", "model"))) throw bad();
            String origin = Json.string(l.get("origin")); if (!Set.of("launcher", "main-at-start", "game").contains(origin)) throw bad();
            local = new Local(positive(l.get("revision")), JoinDescriptor.hex(l.get("eventId"), 32), origin, skin(l));
        }
        if (m.get("roster") != null) {
            Map<String, Object> r = object(m.get("roster"));
            if (!r.keySet().equals(Set.of("revision", "scope", "players"))) throw bad();
            Scope scope = null;
            if (r.get("scope") != null) {
                Map<String, Object> s = object(r.get("scope")); if (!s.keySet().equals(Set.of("hostRunId", "hostSession", "worldSessionId"))) throw bad();
                scope = new Scope(JoinDescriptor.hex(s.get("hostRunId"), 32), JoinDescriptor.hex(s.get("hostSession"), 32), JoinDescriptor.hex(s.get("worldSessionId"), 32));
            }
            if (!(r.get("players") instanceof List<?> rows) || rows.size() > 65 || scope == null && !rows.isEmpty()) throw bad();
            Set<UUID> ids = new HashSet<>(); List<Participant> players = new ArrayList<>();
            for (Object value : rows) {
                Map<String, Object> row = object(value); if (!row.keySet().equals(Set.of("uuid", "revision", "sha256", "size", "model"))) throw bad();
                UUID uuid = uuid(row.get("uuid")); if (!ids.add(uuid)) throw bad();
                players.add(new Participant(uuid, positive(row.get("revision")), skin(row)));
            }
            roster = new Roster(positive(r.get("revision")), scope, List.copyOf(players));
        }
        if (local == null && roster == null) throw bad(); return new AppearanceCommands(sequence, local, roster);
    }
    static Skin skin(Map<String, Object> m) {
        String sha = m.get("sha256") == null ? null : JoinDescriptor.hex(m.get("sha256"), 64);
        long size = Json.number(m.get("size")); String model = Json.string(m.get("model"));
        if (!Set.of("classic", "slim").contains(model) || sha == null && (size != 0 || !model.equals("classic"))
                || sha != null && (size < 45 || size > 32768)) throw bad();
        return new Skin(sha, (int) size, model);
    }
    static UUID uuid(Object value) {
        String s = Json.string(value); UUID id = UUID.fromString(s);
        if (!id.toString().equals(s) || id.getMostSignificantBits() == 0 && id.getLeastSignificantBits() == 0) throw bad(); return id;
    }
    static long positive(Object value) { long n = Json.number(value); if (n < 1 || n > 9_007_199_254_740_991L) throw bad(); return n; }
    @SuppressWarnings("unchecked") static Map<String, Object> object(Object value) { if (!(value instanceof Map<?, ?>)) throw bad(); return (Map<String, Object>) value; }
    private static IllegalArgumentException bad() { return new IllegalArgumentException("Invalid private appearance command"); }
}
