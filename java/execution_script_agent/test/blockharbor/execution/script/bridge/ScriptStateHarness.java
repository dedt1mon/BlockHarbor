package blockharbor.execution.script.bridge;

import java.nio.file.Path;
import java.util.List;

/** Distinct generations, failure, late completion and unselected-source contracts. */
public final class ScriptStateHarness {
    private static int checks;
    private ScriptStateHarness() { }

    public static int run(Path root) throws Exception {
        for (String scope : ScriptDescriptor.SCOPES) {
            require(ScriptDescriptor.scope("kubejs/" + scope + "_scripts/start.js").equals(scope));
            require(ScriptDescriptor.scope("kubejs/" + scope + "_scripts/folder/main.ts").equals(scope));
        }
        for (String path : List.of("scripts/test.zs", "kubejs/server_scripts/test.d.ts", "kubejs/server_scripts/test.JS",
                "kubejs/server_scripts/../test.js", "kubejs/server_scripts/.hidden.js", "kubejs/server_scripts/a\\b.js",
                "kubejs/server_scripts/CON.js", "kubejs/server_scripts/a.js ", "kubejs/server_scripts//a.js")) {
            require(ScriptDescriptor.scope(path) == null);
        }
        var source = new ScriptDescriptor.Source(0, "kubejs/server_scripts/start.js", "server", root.resolve("start.js"),
                root.resolve("s/0000.script"), 3, "a".repeat(64));
        var second = new ScriptDescriptor.Source(1, "kubejs/server_scripts/second.js", "server", root.resolve("second.js"),
                root.resolve("s/0001.script"), 3, "b".repeat(64));
        ScriptState state = new ScriptState(List.of(source));
        require(state.snapshots().get("server").status().equals("pending"));
        Object manager = new Object();
        var first = state.begin(manager, "server");
        require(state.snapshots().get("server").status().equals("pending") && first.generation == 1);
        accepted(state, first, source, "c".repeat(64)); state.finish(first, true);
        var original = state.snapshots().get("server");
        require(original.status().equals("observed") && original.readCount() == 1 && original.evaluatedCount() == 1);
        require(original.digest().length() == 64);
        var unchanged = state.begin(manager, "server"); accepted(state, unchanged, source, "c".repeat(64)); state.finish(unchanged, true);
        require(state.snapshots().get("server").digest().equals(original.digest()) && unchanged.generation == 2);
        var failed = state.begin(manager, "server"); var fe = state.read(failed, source);
        state.filtered(failed, fe, "c".repeat(64), false);
        require(state.evaluating(failed, fe, "c".repeat(64))); state.evaluated(failed, fe, false); state.finish(failed, true);
        require(state.snapshots().get("server").status().equals("partial") && state.snapshots().get("server").failedCount() == 1);
        var changed = state.begin(manager, "server"); var ce = state.read(changed, source); state.filtered(changed, ce, "c".repeat(64), false);
        require(!state.evaluating(changed, ce, "d".repeat(64))); state.finish(changed, true);
        require(state.snapshots().get("server").status().equals("unavailable"));
        var skipped = state.begin(manager, "server"); var se = state.read(skipped, source); state.filtered(skipped, se, "c".repeat(64), true); state.finish(skipped, true);
        require(state.snapshots().get("server").status().equals("observed") && state.snapshots().get("server").ignoredCount() == 1);
        require(!state.snapshots().get("server").digest().equals(original.digest()));
        var missing = state.begin(manager, "server"); state.finish(missing, true);
        require(state.snapshots().get("server").status().equals("partial") && state.snapshots().get("server").readCount() == 0);
        var unknown = state.begin(manager, "server"); accepted(state, unknown, source, "c".repeat(64)); state.unknown(unknown); state.finish(unknown, true);
        require(state.snapshots().get("server").status().equals("partial") && state.snapshots().get("server").unknownCount() == 1);
        var old = state.begin(manager, "server"); accepted(state, old, source, "d".repeat(64));
        Object newManager = new Object(); var replacement = state.begin(newManager, "server"); accepted(state, replacement, source, "c".repeat(64)); state.finish(replacement, true);
        state.finish(old, true); require(state.snapshots().get("server").generation() == replacement.generation);
        state.unload(manager, "server"); require(state.snapshots().get("server").status().equals("observed"));
        state.unload(newManager, "server"); require(state.snapshots().get("server").status().equals("unavailable"));
        var client = state.begin(new Object(), "client"); state.finish(client, true);
        require(state.snapshots().get("client").status().equals("observed"));
        require(state.snapshots().get("server").status().equals("unavailable"));
        var duplicate = state.begin(manager, "server"); state.read(duplicate, source); require(state.read(duplicate, source) == null);
        require(state.snapshots().get("server").status().equals("unavailable"));
        ScriptState empty = new ScriptState(List.of()); var emptyManager = empty.begin(new Object(), "server");
        require(empty.snapshots().get("server").status().equals("pending")); empty.unknown(emptyManager); empty.finish(emptyManager, true);
        require(empty.snapshots().get("server").status().equals("partial"));
        ScriptState ordered = new ScriptState(List.of(source, second)); var orderA = ordered.begin(manager, "server");
        accepted(ordered, orderA, source, "c".repeat(64)); accepted(ordered, orderA, second, "d".repeat(64)); ordered.finish(orderA, true);
        String digestA = ordered.snapshots().get("server").digest(); var orderB = ordered.begin(manager, "server");
        accepted(ordered, orderB, second, "d".repeat(64)); accepted(ordered, orderB, source, "c".repeat(64)); ordered.finish(orderB, true);
        require(!ordered.snapshots().get("server").digest().equals(digestA));
        require(state.revision() > replacement.generation);
        try { ScriptBridge.readLines(root.resolve("outside.js")); throw new AssertionError("Direct read spoof accepted"); }
        catch (java.io.IOException expected) { checks++; }
        require(ScriptHooks.enter(manager, 0) == null);
        ScriptWorldState world = new ScriptWorldState();
        Object server = new Object(), resources = new Object();
        var scope = new ScriptState.Snapshot("observed", 17, 1, 1, 1, 0, 0, 0, "c".repeat(64));
        require(world.snapshot(manager, scope, 1).equals(ScriptWorldState.UNAVAILABLE));
        world.bind(server, "a".repeat(32), resources, manager, 4, 17, 10);
        require(world.snapshot(manager, scope, 11).equals(new ScriptWorldState.Snapshot("applied", "a".repeat(32), 4L, 17L)));
        require(world.snapshot(newManager, scope, 12).equals(ScriptWorldState.UNAVAILABLE));
        require(world.snapshot(manager, scope, 13).equals(ScriptWorldState.UNAVAILABLE));
        world.bind(server, "a".repeat(32), resources, manager, 4, 17, 20);
        require(world.snapshot(manager, scope, 5_000_000_021L).equals(ScriptWorldState.UNAVAILABLE));
        world.bind(server, "a".repeat(32), resources, manager, 4, 17, 20);
        require(world.snapshot(manager, new ScriptState.Snapshot("pending", 18, 1, 0, 0, 0, 0, 0, null), 21).equals(ScriptWorldState.UNAVAILABLE));
        world.bind(server, "a".repeat(32), resources, manager, 4, 17, 20);
        world.bind(null, null, null, null, 0, 0, 21);
        require(world.snapshot(manager, scope, 22).equals(ScriptWorldState.UNAVAILABLE));
        world.bind(server, "a".repeat(32), resources, manager, 4, 17, 20);
        world.bind(server, "a".repeat(32), new Object(), manager, 4, 17, 21);
        require(world.snapshot(manager, scope, 22).equals(ScriptWorldState.UNAVAILABLE));
        world.bind(server, "b".repeat(32), resources, manager, 1, 17, 30);
        require(world.snapshot(manager, scope, 31).worldSessionId().equals("b".repeat(32)));
        require(world.snapshot(manager, scope, 29).equals(ScriptWorldState.UNAVAILABLE));
        Path worldSource = root.resolve("owned-world-origin.jar");
        byte[] owned = {1, 2, 3};
        try (var jar = new java.util.jar.JarOutputStream(java.nio.file.Files.newOutputStream(worldSource))) {
            jar.putNextEntry(new java.util.jar.JarEntry(ScriptWorldOrigin.NAME + ".class")); jar.write(owned); jar.closeEntry();
        }
        var bootstrapOrigin = new ScriptWorldOrigin(worldSource);
        require(!bootstrapOrigin.accepts(ScriptStateHarness.class));
        for (int failure = 0; failure < 4; failure++) {
            try {
                new ScriptWorldOrigin(worldSource).definition(failure == 0 ? String.class.getModule() : ScriptBridge.class.getModule(),
                        failure == 1 ? ScriptStateHarness.class.getClassLoader() : null,
                        failure == 2 ? ScriptStateHarness.class : null, failure == 3 ? new byte[] {1, 2, 4} : owned);
                throw new AssertionError("Unauthenticated bootstrap definition accepted");
            } catch (IllegalStateException expected) { checks++; }
        }
        bootstrapOrigin.definition(ScriptBridge.class.getModule(), null, null, owned);
        require(!bootstrapOrigin.accepts(ScriptStateHarness.class));
        try {
            bootstrapOrigin.definition(ScriptBridge.class.getModule(), null, null, owned);
            throw new AssertionError("Duplicate bootstrap definition accepted");
        } catch (IllegalStateException expected) { checks++; }
        return checks;
    }
    private static void accepted(ScriptState state, ScriptState.Capture capture, ScriptDescriptor.Source source, String digest) {
        var entry = state.read(capture, source); state.filtered(capture, entry, digest, false);
        if (!state.evaluating(capture, entry, digest)) throw new AssertionError("Expected accepted source");
        state.evaluated(capture, entry, true);
    }
    private static void require(boolean value) { if (!value) throw new AssertionError("Script contract failed at " + checks); checks++; }
}
