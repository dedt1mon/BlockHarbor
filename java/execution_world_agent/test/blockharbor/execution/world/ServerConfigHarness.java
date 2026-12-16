package blockharbor.execution.world;

import blockharbor.execution.world.bridge.ServerConfigObservation;
import blockharbor.execution.world.bridge.ServerConfigState;
import blockharbor.execution.world.bridge.WorldState;
import java.nio.charset.StandardCharsets;
import java.util.LinkedHashMap;
import java.util.Map;

/** Owned state/projection boundaries; genuine FML consumer evidence is separate. */
public final class ServerConfigHarness {
    private static int checks;
    private static final String A = "a".repeat(32), B = "b".repeat(32), D = "c".repeat(64), E = "d".repeat(64);
    private ServerConfigHarness() { }

    public static int run() {
        checks = 0;
        Object serverA = new Object(), serverB = new Object(), config = new Object();
        WorldState.Binding none = new WorldState.Binding(null, null), worldA = new WorldState.Binding(serverA, A);
        WorldState.Binding worldB = new WorldState.Binding(serverB, B);
        ServerConfigState state = new ServerConfigState();
        unavailable(state.snapshot(none), "empty");
        var first = state.begin(serverA, config);
        check(first.generation() == 1, "first config generation");
        check(state.accepted(first, D), "accepted exact token");
        unavailable(state.snapshot(none), "prelogin is private");
        observed(state.snapshot(worldA), 1, D, "prelogin acceptance binds to actual server");
        check(!state.accepted(new ServerConfigState.Token(serverA, config, 1), E), "equivalent token cannot forge callback");
        observed(state.snapshot(worldA), 1, D, "forgery did not change digest");
        var second = state.begin(serverA, config);
        unavailable(state.snapshot(worldA), "attempt immediately invalidates prior generation");
        check(!state.accepted(first, E), "late previous acceptance refused");
        state.failed(first);
        check(state.accepted(second, E), "late failure does not invalidate current token");
        observed(state.snapshot(worldA), 2, E, "new accepted config generation");
        state.failed(second);
        unavailable(state.snapshot(worldA), "failure removes proof");
        check(!state.accepted(second, E), "failed token cannot revive");
        var third = state.begin(serverA, config);
        check(state.accepted(third, D), "next actual acceptance recovers");
        observed(state.snapshot(worldA), 3, D, "generation independent of datapacks");
        unavailable(state.snapshot(none), "closing world hides proof");
        unavailable(state.snapshot(worldA), "closed world's same identity does not revive");
        var next = state.begin(serverB, config);
        check(state.accepted(next, E), "next server accepts before next login");
        observed(state.snapshot(worldB), 4, E, "new server binds");
        unavailable(state.snapshot(new WorldState.Binding(serverB, A)), "reused server under new session requires acceptance");

        ServerConfigState race = new ServerConfigState();
        check(race.accepted(race.begin(serverA, config), D), "race initial acceptance");
        observed(race.snapshot(worldA), 1, D, "race initial bind");
        check(race.accepted(race.begin(serverB, config), E), "next server accepts before old menu heartbeat");
        unavailable(race.snapshot(none), "old world closed after future acceptance");
        observed(race.snapshot(worldB), 2, E, "future candidate survives old-world close");
        check(race.begin(null, config) == null, "no owner yields no token");
        unavailable(race.snapshot(worldB), "unowned acceptance removes old proof");
        race.disable();
        check(race.begin(serverB, config) == null, "disabled state remains disabled");
        unavailable(race.snapshot(worldB), "disabled state cannot revive");

        check(ServerConfigState.valid(ServerConfigState.UNAVAILABLE), "canonical unavailable schema");
        for (Long generation : new Long[] {null, -1L, 0L, ServerConfigState.MAX_GENERATION + 1}) {
            check(!ServerConfigState.valid(new ServerConfigState.Snapshot("observed", generation, D)), "reject generation range");
        }
        for (String digest : new String[] {null, "", "x".repeat(64), "A".repeat(64), "a".repeat(65)}) {
            check(!ServerConfigState.valid(new ServerConfigState.Snapshot("observed", 1L, digest)), "reject malformed digest");
        }
        check(!ServerConfigState.valid(new ServerConfigState.Snapshot(null, null, null)), "null status rejected");
        check(!ServerConfigState.valid(new ServerConfigState.Snapshot("unavailable", 1L, D)), "unavailable cannot carry proof");

        Map<String, Object> values = defaults();
        String text = new String(ServerConfigObservation.canonical(values), StandardCharsets.US_ASCII);
        check(text.equals("BlockHarborNeoForgeServerValues/1\nremoveErroringBlockEntities=false\nremoveErroringEntities=false\n"
                + "fullBoundingBoxLadders=false\npermissionHandler=neoforge:default_handler\nadvertiseDedicatedServerToLan=true\n"),
                "projection exact deterministic order");
        Map<String, Object> reversed = new LinkedHashMap<>();
        ServerConfigObservation.KEYS.reversed().forEach(key -> reversed.put(key, values.get(key)));
        check(text.equals(new String(ServerConfigObservation.canonical(reversed), StandardCharsets.US_ASCII)), "map order irrelevant");
        for (String key : ServerConfigObservation.KEYS) {
            Map<String, Object> missing = defaults(); missing.remove(key);
            refused(missing, "missing value");
            Map<String, Object> wrong = defaults(); wrong.put(key, null);
            refused(wrong, "null value");
            if (!key.equals("permissionHandler")) {
                for (Object bad : new Object[] {"false", 0, 1L, Map.of()}) {
                    Map<String, Object> invalid = defaults(); invalid.put(key, bad);
                    refused(invalid, "only booleans accepted");
                }
            }
        }
        for (Object bad : new Object[] {"", "UPPER:value", "no_namespace", "a:one\ntwo", "a:" + "x".repeat(255), "a:../x space", 123}) {
            Map<String, Object> invalid = defaults(); invalid.put("permissionHandler", bad);
            refused(invalid, "bounded permission selection");
        }
        Map<String, Object> unknown = defaults(); unknown.put("secret", "not selected");
        refused(unknown, "unknown keys excluded");
        return checks;
    }

    private static Map<String, Object> defaults() {
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("removeErroringBlockEntities", false); result.put("removeErroringEntities", false);
        result.put("fullBoundingBoxLadders", false); result.put("permissionHandler", "neoforge:default_handler");
        result.put("advertiseDedicatedServerToLan", true); return result;
    }
    private static void refused(Map<String, Object> values, String reason) {
        try { ServerConfigObservation.canonical(values); throw new AssertionError(reason); }
        catch (IllegalArgumentException expected) { checks++; }
    }
    private static void unavailable(ServerConfigState.Snapshot actual, String reason) { check(actual.equals(ServerConfigState.UNAVAILABLE), reason); }
    private static void observed(ServerConfigState.Snapshot actual, long generation, String digest, String reason) {
        check(actual.equals(new ServerConfigState.Snapshot("observed", generation, digest)), reason);
    }
    private static void check(boolean value, String reason) { if (!value) throw new AssertionError(reason); checks++; }
}
