package blockharbor.execution.world.bridge;

/** One accepted SERVER projection; its generation is unrelated to resource reloads. */
public final class ServerConfigState {
    public static final long MAX_GENERATION = 9_007_199_254_740_991L;
    public static final Snapshot UNAVAILABLE = new Snapshot("unavailable", null, null);
    private long generation;
    private Token current;
    private String digest, boundSession;
    private Object boundServer;
    private boolean disabled;

    public synchronized Token begin(Object server, Object config) {
        digest = null;
        if (disabled || generation == MAX_GENERATION) { disable(); return null; }
        generation++;
        current = server == null || config == null ? null : new Token(server, config, generation);
        return current;
    }

    public synchronized boolean accepted(Token token, String value) {
        if (!current(token) || value == null || !value.matches("[0-9a-f]{64}")) return false;
        digest = value;
        return true;
    }

    public synchronized void failed(Token token) {
        if (current(token)) { current = null; digest = null; }
    }

    public synchronized boolean current(Token token) { return !disabled && token != null && current == token; }
    public synchronized Token token() { return disabled ? null : current; }
    public synchronized String digest() { return disabled ? null : digest; }

    public synchronized Snapshot snapshot(WorldState.Binding binding) {
        Object server = binding == null ? null : binding.server();
        String session = binding == null ? null : binding.worldSessionId();
        if (server == null || session == null || !session.matches("[0-9a-f]{32}")) {
            // Initial SERVER acceptance precedes client login. Once bound,
            // losing that binding must never revive an old world's proof.
            if (boundSession != null && (current == null || current.server() == boundServer)) {
                current = null; digest = null;
            }
            boundServer = null; boundSession = null;
            return UNAVAILABLE;
        }
        if (boundSession != null && (boundServer != server || !boundSession.equals(session))) {
            // A new server can already have supplied a new accepted candidate.
            // Retain it only if it actually belongs to that new server.
            if (current == null || current.server() != server || boundServer == server) {
                current = null; digest = null;
            }
        }
        boundServer = server; boundSession = session;
        if (disabled || current == null || current.server() != server || digest == null) return UNAVAILABLE;
        return new Snapshot("observed", current.generation(), digest);
    }

    public synchronized void disable() { disabled = true; current = null; digest = null; }

    public static boolean valid(Snapshot value) {
        return value != null && (value.equals(UNAVAILABLE)
                || "observed".equals(value.status()) && value.generation() != null
                && value.generation() > 0 && value.generation() <= MAX_GENERATION
                && value.digest() != null && value.digest().matches("[0-9a-f]{64}"));
    }

    public record Token(Object server, Object config, long generation) { }
    public record Snapshot(String status, Long generation, String digest) { }
}
