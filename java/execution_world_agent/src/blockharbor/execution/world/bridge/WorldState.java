package blockharbor.execution.world.bridge;

import java.util.UUID;
import java.util.function.Supplier;

/** Bounded state only; it never reads world names, files, seeds or addresses. */
public final class WorldState {
    private final Supplier<String> identifiers;
    private Object pending, connection, server;
    private String session;
    private String state = "unavailable";
    private boolean opened;

    public WorldState() { this(() -> UUID.randomUUID().toString().replace("-", "")); }
    public WorldState(Supplier<String> identifiers) { this.identifiers = identifiers; }

    public synchronized void login(Object next) {
        if (next != pending) {
            pending = next;
            connection = null;
            server = null;
            session = null;
        }
        state = "unavailable";
    }

    public synchronized void logout() {
        pending = null; connection = null; server = null; session = null;
        state = opened ? "closed" : "unavailable";
    }

    public synchronized void unavailable() { state = "unavailable"; }

    public synchronized void observe(View view) {
        boolean empty = view.level() == null && view.player() == null && view.listener() == null
                && view.connection() == null && view.server() == null;
        if (view.title() && empty) {
            pending = null; connection = null; server = null; session = null;
            state = opened ? "closed" : "menu";
            return;
        }
        boolean actual = !view.title() && view.level() != null && view.player() != null
                && view.playerLevel() == view.level() && view.listener() != null
                && view.playerListener() == view.listener() && view.connection() != null
                && view.server() != null && view.local() && view.connected() && pending == view.connection();
        if (!actual) { state = "unavailable"; return; }
        if (session == null || connection != view.connection() || server != view.server()) {
            String next = identifiers.get();
            if (next == null || !next.matches("[0-9a-f]{32}")) throw new IllegalStateException("Invalid session identifier");
            session = next; connection = view.connection(); server = view.server();
        }
        opened = true; state = "open";
    }

    public synchronized Snapshot snapshot() {
        return new Snapshot(state, state.equals("open") ? session : null);
    }

    /** Only the existing local-world authority supplies this private identity. */
    public synchronized Binding binding() {
        return state.equals("open") ? new Binding(server, session) : new Binding(null, null);
    }

    public record Binding(Object server, String worldSessionId) { }
    public record Snapshot(String state, String worldSessionId, ResourceState.Snapshot appliedResources,
                           ServerConfigState.Snapshot serverConfig) {
        public Snapshot(String state, String worldSessionId) {
            this(state, worldSessionId, ResourceState.UNAVAILABLE, ServerConfigState.UNAVAILABLE);
        }
        public Snapshot(String state, String worldSessionId, ResourceState.Snapshot appliedResources) {
            this(state, worldSessionId, appliedResources, ServerConfigState.UNAVAILABLE);
        }
    }
    public record View(boolean title, Object level, Object player, Object playerLevel,
                       Object listener, Object playerListener, Object connection, Object server,
                       boolean local, boolean connected) { }
}
