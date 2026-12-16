package blockharbor.execution.world.bridge;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CompletableFuture;
import java.util.zip.ZipEntry;
import java.util.zip.ZipOutputStream;

/** Owned archive/value boundaries only; no simulated Minecraft implementation. */
public final class InputOriginHarness {
    private static int checks;
    private InputOriginHarness() { }

    public static int run(Path root, WorldDescriptor source) throws Exception {
        prefixes(); inventory(root); resolution(root); optionalFailure(source); loaderIsolation(source);
        return checks;
    }

    private static void prefixes() {
        check(InputOriginObservation.validPrefix("", true), "Empty genuine primary prefix rejected");
        for (String value : List.of("overlay", "overlay_1.21", "layers/summer-1", "a".repeat(1024))) {
            check(InputOriginObservation.validPrefix(value, false), "Bounded relative overlay prefix rejected");
            check(!InputOriginObservation.validPrefix(value, true), "A primary archive acquired an overlay prefix");
        }
        for (String value : List.of("", ".", "..", "../inside", "inside/..", "inside/./tail", "/absolute", "tail/",
                "a//b", "a\\b", "a\nb", "a\0b", "a:b", "a".repeat(1025), "a\u007fb", "папка")) {
            check(!InputOriginObservation.validPrefix(value, false), "Unsafe or unsupported overlay prefix accepted");
        }
    }

    private static Map<String, byte[]> ownedInventory() {
        Map<String, byte[]> result = new LinkedHashMap<>();
        for (String name : List.of("DatapackBridge", "DatapackDescriptor", "GuardedRead", "RetainedOrigins", "RetainedOrigins$Entry")) {
            result.put(InputOriginObservation.BRIDGE_PREFIX + name + ".class",
                    ("owned non-executable archive member " + name).getBytes(StandardCharsets.US_ASCII));
        }
        return result;
    }

    private static void inventory(Path root) throws Exception {
        Map<String, byte[]> members = ownedInventory(); Path jar = root.resolve("input-helper-inventory.jar"); zip(jar, members);
        Map<String, String> pins = InputOriginObservation.helperPins(jar);
        check(pins.size() == members.size(), "Bootstrap inventory omitted an authority helper");
        for (Map.Entry<String, byte[]> member : members.entrySet()) {
            check(pins.get(member.getKey().substring(0, member.getKey().length() - 6)).equals(WorldBridge.sha256(member.getValue())),
                    "Helper inventory hash did not bind the exact raw member");
        }
        reject(() -> pins.put("owned", "changed"), "Expected bootstrap inventory remained mutable");
        Map<String, byte[]> extended = new LinkedHashMap<>(members);
        extended.put(InputOriginObservation.BRIDGE_PREFIX + "RetainedOrigins$Another.class", new byte[] {1});
        zip(jar, extended);
        check(InputOriginObservation.helperPins(jar).containsKey(InputOriginObservation.BRIDGE_PREFIX + "RetainedOrigins$Another"),
                "A nested bootstrap helper escaped definition capture");
        for (String missing : new ArrayList<>(members.keySet())) {
            Map<String, byte[]> incomplete = new LinkedHashMap<>(members); incomplete.remove(missing); zip(jar, incomplete);
            reject(() -> InputOriginObservation.helperPins(jar), "Incomplete authority helper inventory accepted");
        }
        for (Map.Entry<String, byte[]> invalid : Map.of(
                InputOriginObservation.BRIDGE_PREFIX + "unexpected.txt", new byte[] {1},
                InputOriginObservation.BRIDGE_PREFIX + "Empty.class", new byte[0],
                InputOriginObservation.BRIDGE_PREFIX + "Huge.class", new byte[512 * 1024 + 1]).entrySet()) {
            Map<String, byte[]> changed = new LinkedHashMap<>(members); changed.put(invalid.getKey(), invalid.getValue()); zip(jar, changed);
            reject(() -> InputOriginObservation.helperPins(jar), "Unsupported or unbounded helper entry accepted");
        }
        Map<String, byte[]> oversized = new LinkedHashMap<>(members);
        for (int i = 0; i < 257; i++) oversized.put("owned/" + i, new byte[] {1});
        zip(jar, oversized); reject(() -> InputOriginObservation.helperPins(jar), "Unbounded archive directory accepted");
        Map<String, byte[]> duplicates = new LinkedHashMap<>(members);
        duplicates.put("owned-marker-a", new byte[] {1}); duplicates.put("owned-marker-b", new byte[] {2}); zip(jar, duplicates);
        byte[] raw = Files.readAllBytes(jar), from = "owned-marker-b".getBytes(StandardCharsets.US_ASCII), to = "owned-marker-a".getBytes(StandardCharsets.US_ASCII);
        for (int offset = 0; offset <= raw.length - from.length; offset++) {
            if (Arrays.equals(Arrays.copyOfRange(raw, offset, offset + from.length), from)) System.arraycopy(to, 0, raw, offset, to.length);
        }
        Files.write(jar, raw); reject(() -> InputOriginObservation.helperPins(jar), "Duplicate archive names weakened the expected inventory");
    }

    private static void resolution(Path root) throws Exception {
        Path first = root.resolve("input-first.jar"), second = root.resolve("input-second.jar"), third = root.resolve("input-third.jar");
        String name = "owned/Shape.class";
        zip(first, Map.of("owned/Other.class", new byte[] {1})); zip(second, Map.of(name, new byte[] {2})); zip(third, Map.of(name, new byte[] {3}));
        check(Arrays.equals(InputOriginObservation.firstEntry(List.of(first, second, third), name), new byte[] {2}),
                "Union pin lookup did not use the first present archive");
        zip(first, Map.of(name, new byte[] {1}));
        check(Arrays.equals(InputOriginObservation.firstEntry(List.of(first, second, third), name), new byte[] {1}),
                "Later SRG bytes overrode a present patched class");
        zip(first, Map.of(name, new byte[0]));
        reject(() -> InputOriginObservation.firstEntry(List.of(first, second, third), name), "Invalid first-present entry fell back to another source");
        reject(() -> InputOriginObservation.firstEntry(List.of(second, third), "owned/Missing.class"), "Missing consumer class acquired a pin");
    }

    private static void optionalFailure(WorldDescriptor original) throws Exception {
        ResourceState state = new ResourceState(); Object server = new Object(), manager = new Object(), managers = new Object(), bundle = new Object();
        SelectedInputs proof = new SelectedInputs("observed", List.of(0, -1, 0));
        state.loaded(manager, managers, proof, 1); state.started(server, bundle, manager, managers, 2);
        state.bind(new WorldState.Binding(server, "a".repeat(32)), 3);
        check(state.snapshot().equals(new ResourceState.Snapshot("applied", 1L, proof)), "Owned applied precondition absent");
        WorldDescriptor version3 = new WorldDescriptor(original.file(), original.inputs(), original.lease(), original.runId(),
                original.profileId(), original.slot(), original.snapshotId(), original.nonce(), original.producer(), original.producerSHA(),
                original.client(), original.clientSHA(), original.clientSrg(), original.clientSrgSHA(), original.clientExtra(), original.clientExtraSHA(),
                original.report(), 3, "e".repeat(64), "f".repeat(64), null, null);
        try (InputOriginObservation missing = new InputOriginObservation(null, version3, state)) {
            check(Boolean.FALSE.equals(missing.diagnostics().get("inputOriginsEnabled")), "Missing optional guarded authority remained active");
            check(state.snapshot().equals(new ResourceState.Snapshot("applied", 1L)), "Optional origin failure disabled the applied resource generation");
            check(missing.capture(new Object()).equals(SelectedInputs.UNAVAILABLE), "Disabled origin accepted a direct object spoof");
            missing.health(); missing.loadedClasses(new Class<?>[] {InputOriginHarness.class});
            missing.transform(null, null, InputOriginObservation.BRIDGE, null, null, new byte[] {0});
            check(state.snapshot().equals(new ResourceState.Snapshot("applied", 1L)), "Unsupported origin callbacks changed earlier resource status");
            ResourceState.Token next = state.begin(server); CompletableFuture<Void> future = new CompletableFuture<>();
            state.future(next, future); state.loaded(manager, managers, proof, 4); state.applying(next);
            state.applied(next, bundle, manager, managers, 5); state.completed(next, null); state.returned(next, future);
            check(state.snapshot().equals(new ResourceState.Snapshot("applied", 2L)), "Origin disable prevented a later valid resource apply or restored proof");
        }
        java.lang.ref.Reference.reachabilityFence(List.of(server, manager, managers, bundle));
    }

    private static void loaderIsolation(WorldDescriptor descriptor) throws Exception {
        var constructor = WorldBridge.class.getDeclaredConstructor(WorldDescriptor.class, java.lang.instrument.Instrumentation.class, List.class);
        constructor.setAccessible(true);
        WorldBridge bridge = constructor.newInstance(descriptor, null, List.of());
        ClassLoader first = new ClassLoader(null) { }, other = new ClassLoader(null) { };
        var binding = WorldBridge.class.getDeclaredField("gameLoader"); binding.setAccessible(true);
        // These are only opaque owned loader identities. No Minecraft module,
        // class definition, or positive provenance is being simulated.
        bridge.matchInputLoader(first); bridge.matchInputLoader(other);
        check(binding.get(bridge) == null, "Optional input definitions chose the base game loader");
        check(!bridge.selectedLoader(first) && !bridge.selectedLoader(other) && !bridge.selectedLoader(null),
                "Optional input definitions acquired authority before the base producer");
        check(bridge.serverConfigLoaderCompatible(first) && bridge.serverConfigLoaderCompatible(other)
                && !bridge.serverConfigLoaderCompatible(null) && binding.get(bridge) == null,
                "Optional config compatibility selected a base loader or accepted null");
        reject(() -> bridge.matchInputLoader(null), "Absent optional loader passed binding comparison");
        binding.set(bridge, first);
        bridge.matchInputLoader(first);
        check(bridge.selectedLoader(first) && !bridge.selectedLoader(other), "Actual base loader did not own input capture");
        check(bridge.serverConfigLoaderCompatible(first) && !bridge.serverConfigLoaderCompatible(other),
                "SERVER callback compatibility ignored the observed base loader");
        java.util.concurrent.CountDownLatch completed = new java.util.concurrent.CountDownLatch(1);
        java.util.concurrent.atomic.AtomicBoolean result = new java.util.concurrent.atomic.AtomicBoolean();
        Thread callback = new Thread(() -> {
            result.set(bridge.serverConfigLoaderCompatible(first)); completed.countDown();
        }, "owned-server-config-lock-order");
        boolean nonblocking;
        synchronized (bridge) {
            callback.start();
            nonblocking = completed.await(2, java.util.concurrent.TimeUnit.SECONDS);
        }
        callback.join(2000);
        check(nonblocking && result.get() && !callback.isAlive(),
                "SERVER callback waited for the bridge monitor held by the client observation");
        reject(() -> bridge.matchInputLoader(other), "Another allowed-loader identity overrode the base binding");
        check(binding.get(bridge) == first && !Files.exists(descriptor.report()), "Optional mismatch changed the prior binding or published a world report");
    }

    private static void zip(Path target, Map<String, byte[]> entries) throws Exception {
        try (ZipOutputStream output = new ZipOutputStream(Files.newOutputStream(target))) {
            for (Map.Entry<String, byte[]> entry : entries.entrySet()) {
                output.putNextEntry(new ZipEntry(entry.getKey())); output.write(entry.getValue()); output.closeEntry();
            }
        }
    }
    private static void check(boolean valid, String message) { if (!valid) throw new AssertionError(message); checks++; }
    private static void reject(Throwing action, String message) throws Exception {
        try { action.run(); } catch (Exception expected) { checks++; return; }
        throw new AssertionError(message);
    }
    @FunctionalInterface private interface Throwing { void run() throws Exception; }
}
