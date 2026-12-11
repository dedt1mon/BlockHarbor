package blockharbor.execution.script.bridge;

/** Identity join only. Resource and script generations remain independent. */
final class ScriptWorldState {
    static final Snapshot UNAVAILABLE = new Snapshot("unavailable", null, null, null);
    private static final long MAX_AGE = 5_000_000_000L;
    record Snapshot(String status, String worldSessionId, Long resourceGeneration, Long serverGeneration) { }
    private Object server, resources, manager;
    private String session;
    private long resourceGeneration, scriptGeneration, lastBound;

    void bind(Object nextServer, String nextSession, Object nextResources, Object nextManager,
              long nextResource, long nextScript, long now) {
        if (nextServer == null) {
            clear(); return;
        }
        if (nextSession == null || !nextSession.matches("[a-f0-9]{32}") || nextResources == null || nextManager == null
                || nextResource < 1 || nextResource > ScriptState.MAX_GENERATION
                || nextScript < 1 || nextScript > ScriptState.MAX_GENERATION) {
            clear(); return;
        }
        if (server == nextServer && nextSession.equals(session)
                && (nextResource < resourceGeneration || nextResource == resourceGeneration && resources != nextResources
                    || nextScript < scriptGeneration)) {
            clear(); return;
        }
        server = nextServer; session = nextSession; resources = nextResources; manager = nextManager;
        resourceGeneration = nextResource; scriptGeneration = nextScript; lastBound = now;
    }

    Snapshot snapshot(Object currentManager, ScriptState.Snapshot current, long now) {
        if (server == null) return UNAVAILABLE;
        if (manager != currentManager || !current.status().equals("observed") || current.generation() != scriptGeneration
                || now - lastBound < 0 || now - lastBound > MAX_AGE) {
            clear(); return UNAVAILABLE;
        }
        return new Snapshot("applied", session, resourceGeneration, scriptGeneration);
    }

    private void clear() { server = null; resources = null; manager = null; session = null; }
}
