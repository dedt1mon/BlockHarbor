package blockharbor.join.bridge;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Set;

record Commands(long sequence, List<Commands.Command> values) {
    record Command(String action, String id, String peer, String alias, String world, long expiresAt) { }
    static Commands read(byte[] raw, String nonce, long nowMillis) throws Exception {
        Map<String, Object> m = Json.object(raw);
        if (!m.keySet().equals(Set.of("format", "nonce", "sequence", "commands"))
                || !"BlockHarborWorldJoinCommands/1".equals(m.get("format")) || !nonce.equals(m.get("nonce"))) throw bad();
        long seq = Json.number(m.get("sequence")); if (seq <= 0 || seq > 9_007_199_254_740_991L) throw bad();
        if (!(m.get("commands") instanceof List<?> list) || list.isEmpty() || list.size() > 16) throw bad();
        List<Command> commands = new ArrayList<>(); Set<String> ids = new java.util.HashSet<>();
        for (Object value : list) {
            Map<String, Object> c = Json.map(value); String action = Json.string(c.get("action")), id = JoinDescriptor.hex(c.get("id"), 32);
            if (!ids.add(id)) throw bad();
            if (action.equals("revoke") || action.equals("cancel")) {
                if (!c.keySet().equals(Set.of("action", "id"))) throw bad(); commands.add(new Command(action, id, null, null, null, 0));
            } else if (action.equals("allow") || action.equals("connect")) {
                String peerKey = action.equals("allow") ? "peerSteamId" : "hostSteamId";
                if (!c.keySet().equals(Set.of("action", "id", peerKey, "alias", "worldSessionId", "expiresAt"))) throw bad();
                long expiry = Json.number(c.get("expiresAt")); if (expiry <= nowMillis || expiry - nowMillis > 120_000L) throw bad();
                commands.add(new Command(action, id, JoinDescriptor.steamId(c.get(peerKey)), JoinDescriptor.hex(c.get("alias"), 32), JoinDescriptor.hex(c.get("worldSessionId"), 32), expiry));
            } else throw bad();
        }
        return new Commands(seq, List.copyOf(commands));
    }
    private static IllegalArgumentException bad() { return new IllegalArgumentException("Invalid private join commands"); }
}
