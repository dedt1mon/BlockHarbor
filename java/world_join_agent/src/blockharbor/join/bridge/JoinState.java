package blockharbor.join.bridge;

import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;

/** One JVM's finite admission ledger. The caller supplies factual session objects. */
final class JoinState {
    static final long FRESH_NS = 3_000_000_000L;
    static final class Host {
        final Object server, session;
        final String world, id, steamId;
        final byte[] token;
        final int port;
        volatile boolean managed;
        Host(Object server, Object session, String world, String steamId, byte[] token, int port) {
            this.server = server; this.session = session; this.world = world; this.steamId = steamId;
            this.token = token.clone(); this.port = port; id = UUID.randomUUID().toString().replace("-", "");
        }
    }
    static final class Attempt {
        final Commands.Command command;
        final long deadline;
        final Host host;
        volatile String state, admission;
        volatile Object key, bridge, loginConnection;
        volatile Map<String, Object> gameProfile;
        volatile boolean consumed, dispatched;
        Attempt(Commands.Command c, Host host, long nowMillis, long nowNanos, String state) {
            command = c; this.host = host; this.state = state; deadline = nowNanos + Math.max(0, c.expiresAt() - nowMillis) * 1_000_000L;
        }
        boolean terminal() { return List.of("revoked", "expired", "failed", "cancelled", "disconnected").contains(state); }
        Map<String, Object> status(boolean guest) {
            Map<String, Object> m = new LinkedHashMap<>(); m.put("id", command.id()); m.put("state", state);
            m.put("worldSessionId", command.world()); m.put(guest ? "hostSteamId" : "peerSteamId", command.peer()); m.put("admissionId", admission);
            if (!guest) m.put("gameProfile", state.equals("joined") ? gameProfile : null); return m;
        }
    }
    private final Map<String, Attempt> grants = new LinkedHashMap<>();
    private final List<Object> closing = new ArrayList<>();
    private final Map<String, Boolean> guestIds = new LinkedHashMap<>();
    private final Set<String> revoked = new java.util.HashSet<>(), cancelled = new java.util.HashSet<>();
    Host host;
    Attempt guest;
    long proofNanos;
    Object pendingLogin;
    private Object managedSession;

    synchronized Host bind(Object server, Object session, String world, String steamId, byte[] token, int port, long now) {
        proofNanos = now;
        if (server == null || session == null || world == null || token == null || token.length != 16 || port <= 0 || port > 65535) { loseHost(); return null; }
        if (host == null || host.server != server || host.session != session || !host.world.equals(world)
                || !host.steamId.equals(steamId) || host.port != port || !Arrays.equals(host.token, token)) {
            loseHost(); host = new Host(server, session, world, steamId, token, port);
        }
        return host;
    }
    synchronized void loseHost() {
        host = null;
        for (Attempt grant : grants.values()) if (!grant.terminal()) finish(grant, "revoked");
    }
    synchronized void command(Commands.Command c, boolean identity, long nowMillis, long nowNanos) {
        switch (c.action()) {
            case "allow" -> {
                Attempt old = grants.get(c.id()); if (old != null) { if (!old.command.equals(c)) finish(old, "failed"); return; }
                prune();
                if (grants.size() >= 32) throw new IllegalStateException("Join grant bound");
                boolean valid = !revoked.contains(c.id()) && identity && host != null && nowNanos - proofNanos <= FRESH_NS && host.world.equals(c.world())
                        && !host.steamId.equals(c.peer()) && !Arrays.equals(host.token, java.util.HexFormat.of().parseHex(c.alias()))
                        && grants.values().stream().noneMatch(a -> a.command.alias().equals(c.alias()));
                if (valid) { host.managed = true; managedSession = host.session; }
                grants.put(c.id(), new Attempt(c, valid ? host : null, nowMillis, nowNanos, valid ? "ready" : "failed"));
            }
            case "revoke" -> { tombstone(revoked, c.id()); Attempt a = grants.get(c.id()); if (a != null && !a.terminal()) finish(a, "revoked"); }
            case "connect" -> {
                if (guest != null && guest.command.id().equals(c.id())) { if (!guest.command.equals(c)) finish(guest, "failed"); return; }
                if (guest != null && !guest.terminal() || guestIds.containsKey(c.id())) throw new IllegalStateException("An owned join is already active");
                if (guestIds.size() >= 1024) throw new IllegalStateException("Join attempt bound");
                guestIds.put(c.id(), true);
                guest = new Attempt(c, null, nowMillis, nowNanos, cancelled.contains(c.id()) ? "cancelled" : "waiting"); pendingLogin = null;
            }
            case "cancel" -> { tombstone(cancelled, c.id()); if (guest != null && guest.command.id().equals(c.id()) && !guest.terminal()) finish(guest, "cancelled"); }
            default -> throw new IllegalArgumentException();
        }
    }
    private void prune() { if (grants.size() >= 24) { var it = grants.entrySet().iterator(); while (it.hasNext() && grants.size() >= 24) if (it.next().getValue().terminal()) it.remove(); } }
    private static void tombstone(Set<String> set, String id) { if (!set.contains(id) && set.size() >= 1024) throw new IllegalStateException("Join tombstone bound"); set.add(id); }
    synchronized Attempt claim(long peer, byte[] alias, Host current, Object key, long now) {
        if (alias == null || alias.length != 16 || current == null || current != host || now - proofNanos > FRESH_NS) return null;
        String token = java.util.HexFormat.of().formatHex(alias);
        for (Attempt a : grants.values()) {
            if (!token.equals(a.command.alias())) continue;
            if (a.host != current || a.consumed || !a.state.equals("ready") || now >= a.deadline
                    || !Long.toUnsignedString(peer).equals(a.command.peer())) return null;
            a.consumed = true; a.key = key; return a;
        }
        return null;
    }
    synchronized boolean aliasKnown(byte[] token) {
        if (token == null || token.length != 16) return false; String hex = java.util.HexFormat.of().formatHex(token);
        return grants.values().stream().anyMatch(a -> a.command.alias().equals(hex));
    }
    synchronized boolean opened(Attempt a, Object bridge, Host current) throws Exception {
        if (a == null || a.host != host || host != current || !a.consumed || a.terminal() || bridge == null) return false;
        a.bridge = bridge; a.state = "admitted"; a.admission = admission(a.command); return true;
    }
    synchronized boolean sent(Object bridge, long peer, byte[] token, long now) throws Exception {
        Attempt a = guest;
        if (a == null || token == null || !java.util.HexFormat.of().formatHex(token).equals(a.command.alias())) return true;
        if (a.terminal() || a.consumed || !a.dispatched || now >= a.deadline || !Long.toUnsignedString(peer).equals(a.command.peer())) return false;
        a.consumed = true; a.bridge = bridge; a.state = "connecting"; a.admission = admission(a.command); return true;
    }
    synchronized void login(Object connection) { pendingLogin = connection; }
    synchronized void logout() { pendingLogin = null; if (guest != null && guest.state.equals("joined")) finish(guest, "disconnected"); }
    synchronized boolean guestPlay(Object[] view, Object remoteBridge, boolean transport) {
        Attempt a = guest;
        boolean actual = a != null && !a.terminal() && a.consumed && a.bridge != null && a.bridge == remoteBridge && transport
                && view.length == 10 && Boolean.FALSE.equals(view[0]) && view[1] != null && view[2] != null && view[1] == view[3]
                && view[4] != null && view[4] == view[5] && view[6] != null && view[6] == pendingLogin && view[7] == null
                && Boolean.FALSE.equals(view[8]) && Boolean.TRUE.equals(view[9]);
        if (actual) { a.state = "joined"; a.loginConnection = view[6]; }
        else if (a != null && a.state.equals("joined")) finish(a, "disconnected");
        return actual;
    }
    synchronized void joined(Attempt a, Host expected) { if (host == expected && a.host == expected && a.state.equals("admitted") && a.bridge != null) a.state = "joined"; }
    synchronized void closed(Attempt a) { if (a != null && !a.terminal()) finish(a, a.state.equals("joined") ? (a == guest ? "disconnected" : "revoked") : "failed"); }
    synchronized void failed(Attempt a) { if (a != null && !a.terminal()) finish(a, "failed"); }
    synchronized void transport(Attempt a) { if (a == guest && !a.terminal() && !a.state.equals("joined")) a.state = "transport-connected"; }
    synchronized void expire(long now) {
        if (host != null && now - proofNanos > FRESH_NS) loseHost();
        if (guest != null && guest.state.equals("joined") && now - proofNanos > FRESH_NS) finish(guest, "disconnected");
        for (Attempt a : grants.values()) if (!a.terminal() && !a.state.equals("joined") && now >= a.deadline) finish(a, "expired");
        if (guest != null && !guest.terminal() && !guest.state.equals("joined") && now >= guest.deadline) finish(guest, "failed");
    }
    synchronized void stop() { loseHost(); if (guest != null && !guest.terminal()) finish(guest, "failed"); }
    synchronized boolean managed(Object session) { return session != null && session == managedSession; }
    synchronized void session(Object actual) { if (managedSession != actual) managedSession = null; }
    synchronized Host host() { return host; }
    synchronized Attempt guest() { return guest; }
    private void finish(Attempt a, String status) { a.state = status; if (a.bridge != null && !closing.contains(a.bridge)) closing.add(a.bridge); }
    synchronized List<Object> closing() { List<Object> copy = List.copyOf(closing); closing.clear(); return copy; }
    synchronized List<Attempt> grants() { return List.copyOf(grants.values()); }
    synchronized List<Map<String, Object>> grantStatus() { return grants.values().stream().map(a -> a.status(false)).toList(); }
    synchronized Map<String, Object> guestStatus() { return guest == null ? null : guest.status(true); }
    static String admission(Commands.Command c) throws Exception { return JoinFiles.hash(("BlockHarborM4Admission/1\0" + c.id() + "\0" + c.alias()).getBytes(StandardCharsets.UTF_8)).substring(0, 32); }
}
