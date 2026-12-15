package blockharbor.reload.probe;

import com.google.gson.GsonBuilder;
import cpw.mods.modlauncher.api.ServiceRunner;
import java.io.InputStream;
import java.lang.reflect.Method;
import java.lang.reflect.Modifier;
import java.lang.reflect.Proxy;
import java.lang.reflect.InvocationTargetException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Base64;
import java.util.Collection;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.concurrent.CancellationException;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CompletionException;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.Executor;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.Consumer;
import java.util.zip.ZipEntry;
import java.util.zip.ZipOutputStream;
import java.util.stream.Stream;

/** Genuine resource reloads and compiled functions; no Minecraft main, server or world. */
public final class ResourceReloadProbe {
    private static final String FAILURE = "owned-M1N-listener-failure";
    private static final String MEMBER = "data/blockharbor_m1n/function/probe.mcfunction";
    private static final String MOD_KEY = "c:tags/block/barrels.json";
    private static final String MOD_MEMBER = "data/c/tags/block/barrels.json";
    private static ClassLoader loader;
    private static Path root, instance;
    private static Class<?> repositoryType, packType, managerType, resourceType, locationType, reloadType;
    private static Object serverData, resourceLocation;
    private static List<String> expectedOrder;
    private static byte[] expectedWinner, expectedShadow;
    private static volatile Control current;
    private static final boolean GENERAL = Boolean.getBoolean("proof.general.resources");
    private static final AtomicInteger events = new AtomicInteger();
    private static Map<String, Object> lastInputs = unavailableInputs();

    private record Loaded(Object manager, Object resources, Object registries) { }

    private static final class Control {
        final String mode;
        final CountDownLatch entered = new CountDownLatch(1);
        final CompletableFuture<Void> release = new CompletableFuture<>(), done = new CompletableFuture<>();
        final AtomicInteger invoked = new AtomicInteger(), applied = new AtomicInteger();
        volatile Object resources;
        volatile Object closeBeforeDone;
        Control(String mode) { this.mode = mode; }
    }

    /** Counts nested scheduling as well as running work before closing pack ZIPs. */
    private static final class Tasks implements AutoCloseable {
        private final ExecutorService preparation = Executors.newFixedThreadPool(2);
        private final ExecutorService application = Executors.newSingleThreadExecutor();
        private int pending;
        final Executor prepare = tracked(preparation), apply = tracked(application);

        private Executor tracked(Executor delegate) {
            return command -> {
                synchronized (this) { pending++; }
                try {
                    delegate.execute(() -> {
                        try { command.run(); }
                        finally { synchronized (Tasks.this) { pending--; Tasks.this.notifyAll(); } }
                    });
                } catch (RuntimeException error) {
                    synchronized (this) { pending--; notifyAll(); }
                    throw error;
                }
            };
        }

        synchronized void drain() throws InterruptedException {
            long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(40);
            while (pending != 0) {
                long remaining = deadline - System.nanoTime();
                require(remaining > 0, "genuine resource tasks drained before pack close");
                TimeUnit.NANOSECONDS.timedWait(this, remaining);
            }
        }

        @Override public void close() {
            try {
                Control control = current;
                if (control != null) control.release.complete(null);
                drain();
                preparation.shutdown();
                application.shutdown();
                require(preparation.awaitTermination(10, TimeUnit.SECONDS)
                        && application.awaitTermination(10, TimeUnit.SECONDS), "owned executors exited");
            } catch (InterruptedException error) {
                Thread.currentThread().interrupt();
                throw new IllegalStateException("Owned reload cleanup interrupted", error);
            } finally {
                preparation.shutdownNow();
                application.shutdownNow();
            }
        }
    }

    public static ServiceRunner supplier() { return ResourceReloadProbe::run; }

    /** Diagnostic only: retain each original deadline and genuine future. */
    private static <T> T awaited(String stage, CompletableFuture<T> future, long seconds) throws Exception {
        long started = System.nanoTime(), deadline = started + TimeUnit.SECONDS.toNanos(seconds);
        progress(stage, "begin", started, seconds, future);
        for (;;) {
            long remaining = deadline - System.nanoTime();
            if (remaining <= 0) {
                timeoutThreads(stage);
                String detail = progress(stage, "timeout", started, seconds, future);
                throw new TimeoutException("Resource fixture wait: " + detail);
            }
            try {
                T result = future.get(Math.min(remaining, TimeUnit.SECONDS.toNanos(10)), TimeUnit.NANOSECONDS);
                progress(stage, "completed", started, seconds, future);
                return result;
            } catch (TimeoutException pending) {
                if (System.nanoTime() < deadline) progress(stage, "pending", started, seconds, future);
            } catch (Exception failure) {
                progress(stage, "failed-" + failure.getClass().getSimpleName(), started, seconds, future);
                throw failure;
            }
        }
    }

    private static String progress(String stage, String outcome, long started, long seconds, CompletableFuture<?> future) {
        String detail = "stage=" + stage + " outcome=" + outcome
                + " elapsedMs=" + TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started)
                + " deadlineSeconds=" + seconds + " futureDone=" + future.isDone()
                + " containers=" + privateCount("containers") + " catalogs=" + privateCount("catalogs");
        System.err.println("RESOURCE_FIXTURE " + detail);
        return detail;
    }

    private static String privateCount(String child) {
        // Enumerate names only. Do not query producer monitors while its reload
        // callback is running, and do not read or alter any guarded contents.
        try (var entries = Files.newDirectoryStream(root.resolve("resources").resolve(child))) {
            int count = 0;
            for (Path ignored : entries) if (++count > 65536) return "over-limit";
            return Integer.toString(count);
        } catch (Exception unavailable) { return unavailable.getClass().getSimpleName(); }
    }

    private static void timeoutThreads(String stage) {
        var threads = new ArrayList<>(Thread.getAllStackTraces().entrySet());
        threads.sort(java.util.Comparator.comparing(entry -> entry.getKey().getName()));
        int count = 0;
        for (var entry : threads) {
            Thread thread = entry.getKey();
            if (thread != Thread.currentThread() && !thread.getName().startsWith("pool-")) continue;
            if (++count > 16) break;
            System.err.println("RESOURCE_FIXTURE_THREAD stage=" + stage + " name=" + thread.getName() + " state=" + thread.getState());
            StackTraceElement[] frames = entry.getValue();
            for (int i = 0; i < Math.min(frames.length, 32); i++) System.err.println("  at " + frames[i]);
        }
    }

    private static void run() throws Throwable {
        root = Path.of(System.getProperty("proof.root")).toRealPath();
        instance = Path.of(System.getProperty("proof.instance")).toRealPath();
        Files.write(root.resolve("probe-entered"), new byte[] {1});
        loader = Thread.currentThread().getContextClassLoader();
        require(loader.getClass().getName().equals("cpw.mods.modlauncher.TransformingClassLoader"), "real transforming loader");
        if (GENERAL) { generalWorldPacks(); return; }
        expectedOrder = Files.readAllLines(root.resolve("expected-order.txt"), StandardCharsets.UTF_8);
        require(expectedOrder.size() == 2 && expectedOrder.containsAll(List.of("alpha.zip", "beta.zip")), "owned pack order");
        String winner = expectedOrder.getLast();
        expectedWinner = Files.readAllBytes(root.resolve("expected-" + winner.replace(".zip", ".txt")));
        expectedShadow = Files.readAllBytes(root.resolve("expected-shadow.txt"));
        require(!Arrays.equals(expectedWinner, expectedShadow), "distinct owned origin markers");
        configureFixture();
        Object repository = repository();
        Object defaults = type("net.minecraft.world.level.WorldDataConfiguration").getField("DEFAULT").get(null);
        Class<?> commandsType = type("net.minecraft.commands.Commands$CommandSelection");
        Object commands = commandsType.getField("INTEGRATED").get(null);
        registerControl();
        List<String> retainedCommands;
        List<String> shadowCommands = null;
        List<String> overlayCommands = null, mixedCommands = null;
        Map<String, Object> snapshots = new LinkedHashMap<>();
        Map<String, Object> effectiveSnapshots = new LinkedHashMap<>();
        int winnerIndex = List.of("alpha.zip", "beta.zip").indexOf(winner), otherIndex = 1 - winnerIndex;
        List<Integer> baselineIndices = List.of(-1, -1, otherIndex, winnerIndex);
        try (Tasks tasks = new Tasks()) {
            current = new Control("baseline");
            Control baseline = current;
            CompletableFuture<?> first = worldLoad(repository, defaults, commandsType, commands, tasks);
            pending(first, baseline, 0, 0, 0);
            baseline.release.complete(null);
            Loaded loaded = (Loaded) awaited("baseline/world-loader", first, 90);
            require(!first.isCompletedExceptionally() && loaded.resources() == baseline.resources,
                    "successful WorldLoader outer future preserves actual RSR identity");
            awaited("baseline/owned-listener", baseline.done, 30);
            tasks.drain();
            observation(1, 0, 0);
            try {
                selection(repository);
                resource(loaded.manager(), expectedWinner);
                retainedCommands = function(loaded.resources(), expectedWinner);
                snapshots.put("baseline", originSnapshot(baselineIndices));
                effectiveSnapshots.put("baseline", effectiveSnapshot());
                require(baseline.applied.get() == 1, "baseline listener actually applied");
                directSpoofs(loaded);
                readOnlyOrigins();
            } finally { closeManager(loaded.manager()); }

            // Authentic Paxi first resolves an ordered basename in the game
            // root. It preserves the same pack id while changing actual bytes.
            Path shadow = instance.resolve(winner);
            require(!Files.exists(shadow), "fresh private root has no name collision");
            pack(shadow, expectedShadow);
            long successes = 1, failures = 0, cancellations = 0;
            for (String mode : List.of("shadow", "overlay", "mixed", "closed", "fail", "cancel")) {
                current = new Control(mode);
                Control control = current;
                repositoryType.getMethod("reload").invoke(repository);
                selection(repository);
                List<Object> packs = new ArrayList<>((Collection<?>) repositoryType.getMethod("openAllSelected").invoke(repository));
                Object location = type("net.minecraft.server.packs.PackResources").getMethod("location").invoke(packs.getLast());
                byte[] expectedBytes = expectedShadow;
                List<Integer> indices = List.of(-1, -1, otherIndex, -1);
                if (mode.equals("overlay")) {
                    closePack(packs.removeLast());
                    Object composite = sealedPack(winnerIndex, location, List.of("o"));
                    require(composite.getClass() == type("net.minecraft.server.packs.CompositePackResources"),
                            "genuine openFull creates the overlay CompositePackResources");
                    packs.add(composite);
                    expectedBytes = Files.readAllBytes(root.resolve("expected-overlay-" + winner.replace(".zip", ".txt")));
                    indices = baselineIndices;
                } else if (mode.equals("mixed")) {
                    // Repeated sealed ordinals are actual distinct provider
                    // occurrences. Unknown wrappers/composites do not inherit
                    // the identity of a known delegate or a same-named pack.
                    packs.add(sealedPack(otherIndex, location, List.of()));
                    packs.add(directoryPack(location));
                    Object delegate = sealedPack(winnerIndex, location, List.of());
                    Class<?> packResources = type("net.minecraft.server.packs.PackResources");
                    Object wrapper = Proxy.newProxyInstance(loader, new Class<?>[] {packResources}, (proxy, method, args) -> {
                        if (method.getDeclaringClass() == Object.class) return objectMethod(proxy, method, args);
                        try { return method.invoke(delegate, args); }
                        catch (InvocationTargetException error) { throw error.getCause(); }
                    });
                    packs.add(wrapper);
                    Object mixed = type("net.minecraft.server.packs.CompositePackResources")
                            .getConstructor(packResources, List.class)
                            .newInstance(sealedPack(winnerIndex, location, List.of()),
                                    List.of(sealedPack(otherIndex, location, List.of())));
                    packs.add(mixed);
                    indices = List.of(-1, -1, otherIndex, -1, otherIndex, -1, -1, -1);
                    expectedBytes = Files.readAllBytes(root.resolve("expected-" + List.of("alpha", "beta").get(otherIndex) + ".txt"));
                } else if (mode.equals("closed")) {
                    control.closeBeforeDone = packs.get(2);
                    indices = List.of(-1, -1, -1, -1);
                }
                Object manager = managerType.getConstructor(packType, List.class).newInstance(serverData, packs);
                try {
                    resource(manager, expectedBytes);
                    try (Stream<?> actual = (Stream<?>) managerType.getMethod("listPacks").invoke(manager)) {
                        List<?> objects = actual.toList();
                        require(objects.size() == packs.size(), "actual manager inventory preserves provider occurrences");
                        for (int i = 0; i < objects.size(); i++) require(objects.get(i) == packs.get(i), "actual manager object identity and order");
                    }
                    Object flags = defaults.getClass().getMethod("enabledFeatures").invoke(defaults);
                    CompletableFuture<?> future = (CompletableFuture<?>) reloadType.getMethod("loadResources",
                            type("net.minecraft.server.packs.resources.ResourceManager"),
                            type("net.minecraft.core.LayeredRegistryAccess"), type("net.minecraft.world.flag.FeatureFlagSet"),
                            commandsType, int.class, Executor.class, Executor.class)
                            .invoke(null, manager, loaded.registries(), flags, commands, 2, tasks.prepare, tasks.apply);
                    pending(future, control, successes, failures, cancellations);
                    if (mode.equals("cancel")) {
                        require(future.cancel(false) && future.isCancelled(), "cancel exact RSR returned future");
                        try { future.join(); throw new AssertionError("cancelled outer future succeeded"); }
                        catch (CancellationException expected) { /* Exact returned future is cancelled. */ }
                        cancellations++;
                        observation(successes, failures, cancellations);
                        unchangedInputs();
                        control.release.complete(null);
                        awaited(mode + "/cancelled-owned-listener", control.done, 30);
                        tasks.drain();
                        require(future.isCancelled() && control.applied.get() == 1,
                                "outer remains cancelled after genuine inner tasks drain");
                        observation(successes, failures, cancellations);
                        unchangedInputs();
                    } else {
                        control.release.complete(null);
                        if (mode.equals("fail")) {
                            try { awaited(mode + "/reload", future, 40); throw new AssertionError("failed listener became successful"); }
                            catch (ExecutionException expected) {
                                Throwable cause = expected;
                                while (cause.getCause() != null) cause = cause.getCause();
                                require(cause instanceof IllegalStateException && FAILURE.equals(cause.getMessage()),
                                        "actual failing listener reaches returned outer future");
                            }
                            require(future.isCompletedExceptionally() && !future.isCancelled(), "failure differs from cancellation");
                            awaited(mode + "/failed-owned-listener", control.done, 30);
                            tasks.drain();
                            require(control.applied.get() == 0, "failing listener did not reach successful apply");
                            failures++;
                            observation(successes, failures, cancellations);
                            unchangedInputs();
                        } else {
                            Object resources = awaited(mode + "/reload", future, 40);
                            require(resources == control.resources && resources != loaded.resources(), "fresh genuine RSR result identity");
                            awaited(mode + "/owned-listener", control.done, 30);
                            tasks.drain();
                            List<String> compiled = function(resources, expectedBytes);
                            if (mode.equals("shadow")) shadowCommands = compiled;
                            else if (mode.equals("overlay")) overlayCommands = compiled;
                            else if (mode.equals("mixed")) mixedCommands = compiled;
                            require(control.applied.get() == 1, "owned listener actually applied: " + mode);
                            successes++;
                            observation(successes, failures, cancellations);
                            snapshots.put(mode, originSnapshot(indices));
                            effectiveSnapshots.put(mode, effectiveSnapshot());
                        }
                    }
                } finally {
                    control.release.complete(null);
                    tasks.drain();
                    closeManager(manager);
                }
            }
        } finally {
            Control control = current;
            if (control != null) control.release.complete(null);
            current = null;
        }
        require(events.get() == 7 && shadowCommands != null && overlayCommands != null && mixedCommands != null
                && !retainedCommands.equals(shadowCommands) && !retainedCommands.equals(overlayCommands),
                "seven genuine reload events and distinct compiled semantics");
        Map<?, ?> route = (Map<?, ?>) Class.forName("blockharbor.execution.datapack.bridge.DatapackBridge", false, null)
                .getMethod("orderingDiagnostics").invoke(null);
        require(Boolean.TRUE.equals(route.get("configured")) && ((Number) route.get("routed")).longValue() == 1,
                "actual Paxi source constructor retained the selected order");
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("status", "passed");
        for (String key : List.of("genuineWorldLoader", "genuineReloadableServerResources", "genuineFunctionLibrary",
                "genuineServerDataEvent", "genuineAccessorMixin", "genuineRepositoryMixin", "mixinsBootstrapped",
                "sameTransformingLoader", "preCompletionObserved", "cancelledAfterDrain")) result.put(key, true);
        result.put("minecraftModule", "minecraft"); result.put("paxiModule", "paxi");
        result.put("genuineServerReloadWrapperDefined", true); result.put("serverReloadWrapperInvoked", false);
        result.put("worldLoaderOuterFuture", "completed");
        result.put("successOuterFutures", 5); result.put("failureOuterFutures", 1); result.put("cancelledOuterFutures", 1);
        result.put("ownedReloadEvents", events.get()); result.put("failedListenerCause", FAILURE);
        result.put("directLoadSpoofsRefused", 3); result.put("directSpoofReceiptUnchanged", true);
        result.put("selectedOrder", expectedOrder); result.put("winnerPack", winner);
        List<String> repositoryOrder = new ArrayList<>(List.of("vanilla", "mod_data")); repositoryOrder.addAll(expectedOrder);
        result.put("repositorySelectedOrder", repositoryOrder);
        result.put("retainedFunctionCommands", retainedCommands); result.put("shadowFunctionCommands", shadowCommands);
        result.put("overlayFunctionCommands", overlayCommands); result.put("mixedFunctionCommands", mixedCommands);
        result.put("retainedManagerInputSnapshots", snapshots);
        result.put("effectiveResourceSnapshots", effectiveSnapshots);
        for (String key : List.of("genuineOverlayComposite", "directoryOriginUnverified", "wrapperOriginUnverified",
                "mixedCompositeOriginUnverified", "closedZipOriginUnverified", "duplicateOccurrencesPreserved",
                "failedAndCancelledOriginsUnchanged", "readOnlyOriginQueriesDoNotPublish")) result.put(key, true);
        result.put("originCollision", Map.of("samePackId", true, "distinctResourceBytes", true,
                "selectedRootShadow", true, "coveredRetainedOrigin", false));
        result.put("producerObservation", observation(5, 1, 1));
        result.put("serverConfigConsumer", ServerConfigProbe.run(root, instance, loader));
        for (String key : List.of("minecraftMainInvoked", "worldOpened", "fullServerApply", "fullFmlLifecycle", "emptyMinecraftStubs"))
            result.put(key, false);
        Files.writeString(root.resolve("result.json"), new GsonBuilder().serializeNulls().create().toJson(result) + "\n", StandardCharsets.UTF_8);
        System.out.println("PASS: genuine resource reload outcomes, retained provider identities and explicit unknown origins");
    }

    private static void generalWorldPacks() throws Exception {
        configureFixture(); registerControl();
        require(repositoryType.getModule().getLayer().findModule("paxi").isEmpty(), "general pipeline has no Paxi module");
        try {
            Class.forName("blockharbor.execution.datapack.bridge.DatapackBridge", false, null);
            throw new AssertionError("General pipeline unexpectedly installed the Paxi bridge");
        } catch (ClassNotFoundException expected) { /* Exact absence is part of this fixture. */ }
        Object vanilla = type("net.minecraft.server.packs.repository.ServerPacksSource").getMethod("createVanillaTrustedRepository").invoke(null);
        Object defaults = type("net.minecraft.world.level.WorldDataConfiguration").getField("DEFAULT").get(null);
        Class<?> commandsType = type("net.minecraft.commands.Commands$CommandSelection");
        Object commands = commandsType.getField("INTEGRATED").get(null);
        Map<String, Object> snapshots = new LinkedHashMap<>(), compiled = new LinkedHashMap<>();
        Path datapacks = instance.resolve("saves/fixture/datapacks");
        Path directory = datapacks.resolve("directory"), archive = datapacks.resolve("archive.zip");
        Class<?> validatorType = type("net.minecraft.world.level.validation.DirectoryValidator");
        Object validator = validatorType.getConstructor(java.nio.file.PathMatcher.class)
                .newInstance((java.nio.file.PathMatcher) path -> false);
        Class<?> sourceType = type("net.minecraft.server.packs.repository.FolderRepositorySource");
        genuine(sourceType, "minecraft");
        Object source = sourceType.getConstructor(Path.class, packType, type("net.minecraft.server.packs.repository.PackSource"), validatorType)
                .newInstance(datapacks, serverData, type("net.minecraft.server.packs.repository.PackSource").getField("WORLD").get(null), validator);
        Object repository = type("net.minecraft.server.packs.repository.ServerPacksSource").getMethod("createVanillaTrustedRepository").invoke(null);
        repositoryType.getMethod("addPackFinder", type("net.minecraft.server.packs.repository.RepositorySource")).invoke(repository, source);
        try (Tasks tasks = new Tasks()) {
            current = new Control("vanilla");
            CompletableFuture<?> first = worldLoad(vanilla, defaults, commandsType, commands, tasks);
            pending(first, current, 0, 0, 0); current.release.complete(null);
            Loaded loaded = (Loaded) awaited("vanilla/world-loader", first, 90);
            awaited("vanilla/owned-listener", current.done, 30); tasks.drain(); observation(1, 0, 0);
            snapshots.put("vanilla", effectiveSnapshot()); closeManager(loaded.manager());
            int successes = 1;
            for (String mode : List.of("world", "reverse", "fresh")) {
                boolean reverse = mode.equals("reverse"), fresh = mode.equals("fresh");
                current = new Control(mode); Control control = current;
                repositoryType.getMethod("reload").invoke(repository);
                Collection<?> available = (Collection<?>) repositoryType.getMethod("getAvailableIds").invoke(repository);
                require(available.containsAll(List.of("file/archive.zip", "file/directory")), "genuine WORLD folder discovery finds ZIP and directory");
                List<String> order = reverse ? List.of("vanilla", "mod_data", "file/directory", "file/archive.zip")
                        : List.of("vanilla", "mod_data", "file/archive.zip", "file/directory");
                repositoryType.getMethod("setSelected", Collection.class).invoke(repository, order);
                require(new ArrayList<>((Collection<?>) repositoryType.getMethod("getSelectedIds").invoke(repository)).equals(order),
                        "genuine world repository preserves requested order");
                List<?> packs = (List<?>) repositoryType.getMethod("openAllSelected").invoke(repository);
                require(packs.size() == 4 && packs.get(reverse ? 2 : 3).getClass() == type("net.minecraft.server.packs.CompositePackResources"),
                        "genuine pack metadata selected directory overlay");
                if (reverse) {
                    // Copying happened inside actual openFull. The real manager
                    // and reload consumer have not read these pack objects yet.
                    Files.copy(root.resolve("world-pack-replacement.zip"), archive, java.nio.file.StandardCopyOption.REPLACE_EXISTING);
                    Files.write(directory.resolve("overlay/" + MEMBER), Files.readAllBytes(root.resolve("expected-world-fresh.txt")));
                }
                Object manager = managerType.getConstructor(packType, List.class).newInstance(serverData, packs);
                byte[] expected = Files.readAllBytes(root.resolve("expected-world-" + (reverse ? "zip" : fresh ? "fresh" : "directory") + ".txt"));
                try {
                    resource(manager, expected);
                    Object blocked = locationType.getMethod("fromNamespaceAndPath", String.class, String.class)
                            .invoke(null, "blockharbor_m1q", "function/blocked.mcfunction");
                    Optional<?> actual = (Optional<?>) managerType.getMethod("getResource", locationType).invoke(manager, blocked);
                    require(actual.isPresent() == reverse, "real filter metadata changes effective availability with provider order");
                    List<?> stack = (List<?>) managerType.getMethod("getResourceStack", locationType).invoke(manager, resourceLocation);
                    require(stack.size() == 2, "real world resource stack preserves two source occurrences");
                    Object flags = defaults.getClass().getMethod("enabledFeatures").invoke(defaults);
                    CompletableFuture<?> future = (CompletableFuture<?>) reloadType.getMethod("loadResources",
                            type("net.minecraft.server.packs.resources.ResourceManager"), type("net.minecraft.core.LayeredRegistryAccess"),
                            type("net.minecraft.world.flag.FeatureFlagSet"), commandsType, int.class, Executor.class, Executor.class)
                            .invoke(null, manager, loaded.registries(), flags, commands, 2, tasks.prepare, tasks.apply);
                    pending(future, control, successes, 0, 0); control.release.complete(null);
                    Object result = awaited(mode + "/general-reload", future, 60);
                    require(result == control.resources, "genuine world resource result identity");
                    awaited(mode + "/general-owned-listener", control.done, 30); tasks.drain(); observation(++successes, 0, 0);
                    compiled.put(mode, function(result, expected)); snapshots.put(mode, effectiveSnapshot());
                } finally { control.release.complete(null); tasks.drain(); closeManager(manager); }
            }
        } finally { current = null; }
        require(events.get() == 4, "four genuine general pipeline events");
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("status", "passed"); result.put("effectiveResourceSnapshots", snapshots); result.put("functionCommands", compiled);
        result.put("producerObservation", observation(4, 0, 0));
        result.put("retainedModSources", retainedModSources());
        for (String name : List.of("genuineWorldFolderRepository", "genuineWorldZipAndDirectory", "genuinePackMetadataOverlay",
                "genuineMetadataFilter", "actualStackAndWinner", "sourceMutationAfterOpenBeforeRead", "newSourceGeneration",
                "paxiModuleAbsent", "paxiAgentAbsent", "generalResourcesWithoutPaxiBinding")) result.put(name, true);
        for (String name : List.of("minecraftMainInvoked", "worldOpened", "fullServerApply", "fullFmlLifecycle")) result.put(name, false);
        Files.writeString(root.resolve("result.json"), new GsonBuilder().serializeNulls().create().toJson(result) + "\n", StandardCharsets.UTF_8);
        System.out.println("PASS: genuine world pack repository, immutable reads, overlays, filters and resources without Paxi");
    }

    /** Real pinned mod bytes with controlled construction, not stock mod discovery. */
    private static Map<String, Object> retainedModSources() throws Exception {
        Object before = effectiveSnapshot();
        byte[] reportBefore = Files.readAllBytes(root.resolve("world-observation.json"));
        Path archive = Path.of(System.getProperty("proof.mod.archive")).toRealPath();
        require(archive.startsWith(root.resolve("inputs")), "selected mod archive belongs to this private revision");
        Path foreign = root.resolve("foreign-mod.jar");
        Files.copy(archive, foreign);
        require(!foreign.startsWith(root.resolve("inputs")) && Files.mismatch(archive, foreign) == -1,
                "foreign source has identical bytes but is outside the private source inventory");
        byte[] original = Files.readAllBytes(root.resolve("expected-mod-original.json"));
        byte[] overlay = Files.readAllBytes(root.resolve("expected-mod-overlay.json"));
        require(!Arrays.equals(original, overlay), "mod resource overlay has distinct actual bytes");
        Object key = locationType.getMethod("fromNamespaceAndPath", String.class, String.class)
                .invoke(null, "c", "tags/block/barrels.json");
        Class<?> contentsType = type("cpw.mods.jarhandling.JarContents");
        Class<?> pathPack = type("net.minecraft.server.packs.PathPackResources");
        genuine(pathPack, "minecraft");
        Class<?> bridge = Class.forName("blockharbor.execution.world.bridge.WorldBridge", false, null);
        var active = bridge.getDeclaredField("active");
        Method capture = bridge.getDeclaredMethod("effectiveResources", Object.class);
        require(active.trySetAccessible() && capture.trySetAccessible() && active.get(null) != null,
                "owned controlled capture entry is available");
        Map<String, Object> snapshots = new LinkedHashMap<>(), reads = new LinkedHashMap<>();
        for (String mode : List.of("retained", "overlay", "foreign")) {
            Path selected = mode.equals("foreign") ? foreign : archive;
            try (java.io.Closeable contents = (java.io.Closeable) contentsType.getMethod("of", Path.class).invoke(null, selected)) {
                Object found = contentsType.getMethod("findFile", String.class).invoke(contents, MOD_MEMBER);
                require(found instanceof Optional<?> optional && optional.isPresent(), "real JarContents finds nonempty mod data");
                Path entry = Path.of((java.net.URI) ((Optional<?>) found).orElseThrow());
                Path packRoot = entry.getFileSystem().getPath("/");
                require(packRoot.getClass().getName().equals("cpw.mods.niofs.union.UnionPath")
                        && packRoot.isAbsolute() && packRoot.toString().equals("/"), "real canonical mod UnionPath root");
                Object pack = pathPack.getConstructor(type("net.minecraft.server.packs.PackLocationInfo"), Path.class)
                        .newInstance(modLocation("owned-mod"), packRoot);
                List<Object> packs = new ArrayList<>(); packs.add(pack);
                if (mode.equals("overlay")) {
                    Class<?> supplier = type("net.minecraft.server.packs.FilePackResources$FileResourcesSupplier");
                    Object source = supplier.getConstructor(Path.class).newInstance(root.resolve("mod-overlay.zip"));
                    packs.add(supplier.getMethod("openFull", type("net.minecraft.server.packs.PackLocationInfo"),
                            type("net.minecraft.server.packs.repository.Pack$Metadata"))
                            .invoke(source, modLocation("owned-mod-overlay"), metadata(List.of())));
                }
                Object manager = managerType.getConstructor(packType, List.class).newInstance(serverData, packs);
                try {
                    List<?> stack = (List<?>) managerType.getMethod("getResourceStack", locationType).invoke(manager, key);
                    require(stack.size() == packs.size(), "original mod stack preserves provider occurrences");
                    List<Object> actual = new ArrayList<>();
                    for (int i = 0; i < stack.size(); i++) {
                        Object resource = stack.get(i);
                        require(resourceType.getMethod("source").invoke(resource) == packs.get(i), "exact original mod stack provider identity");
                        actual.add(modRead(resource, i == 0 ? original : overlay));
                    }
                    Object winner = ((Optional<?>) managerType.getMethod("getResource", locationType).invoke(manager, key)).orElseThrow();
                    require(resourceType.getMethod("source").invoke(winner) == packs.getLast(), "actual mod lookup selects last provider");
                    Map<String, Object> read = new LinkedHashMap<>(); read.put("stack", actual);
                    read.put("winner", modRead(winner, mode.equals("overlay") ? overlay : original)); reads.put(mode, read);
                    Object raw = capture.invoke(active.get(null), manager);
                    Map<String, Object> snapshot = new LinkedHashMap<>();
                    for (String name : List.of("status", "digest", "resourceCount", "stackCount", "providerCount", "unknownProviders"))
                        snapshot.put(name, raw.getClass().getMethod(name).invoke(raw));
                    boolean unknown = mode.equals("foreign");
                    require(snapshot.get("status").equals(unknown ? "partial" : "observed")
                            && snapshot.get("resourceCount").equals(unknown ? 0 : 720)
                            && snapshot.get("stackCount").equals(unknown ? 0 : mode.equals("overlay") ? 721 : 720)
                            && snapshot.get("providerCount").equals(packs.size())
                            && snapshot.get("unknownProviders").equals(unknown ? 1 : 0), "exact mod-source capture: " + snapshot);
                    snapshots.put(mode, snapshot);
                } finally { closeManager(manager); }
            }
        }
        require(events.get() == 4 && before.equals(effectiveSnapshot())
                && Arrays.equals(reportBefore, Files.readAllBytes(root.resolve("world-observation.json"))),
                "controlled captures leave genuine successful-load and world observations unchanged");
        observation(4, 0, 0);
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("status", "passed"); result.put("key", MOD_KEY); result.put("snapshots", snapshots); result.put("reads", reads);
        result.put("archive", Map.of("sha256", sha256(Files.readAllBytes(archive)), "size", Files.size(archive)));
        for (String name : List.of("actualJarContents", "actualUnionPath", "actualPathPackResources", "actualResourceLookups",
                "copiedOverlayZip", "identicalForeignArchive", "foreignConsumerReadPreserved", "controlledProviderConstruction",
                "controlledCapture", "successfulLoadObservationUnchanged", "worldReportUnchanged")) result.put(name, true);
        for (String name : List.of("stockModDiscovery", "minecraftMainInvoked", "worldOpened", "fullServerApply")) result.put(name, false);
        return result;
    }

    private static Object modLocation(String name) throws Exception {
        Class<?> component = type("net.minecraft.network.chat.Component"), source = type("net.minecraft.server.packs.repository.PackSource");
        return type("net.minecraft.server.packs.PackLocationInfo").getConstructor(String.class, component, source, Optional.class)
                .newInstance(name, component.getMethod("literal", String.class).invoke(null, "Owned mod source fixture"),
                        source.getField("BUILT_IN").get(null), Optional.empty());
    }

    private static Map<String, Object> modRead(Object resource, byte[] expected) throws Exception {
        byte[] actual;
        try (InputStream input = (InputStream) resourceType.getMethod("open").invoke(resource)) { actual = input.readAllBytes(); }
        require(Arrays.equals(actual, expected), "original mod consumer returns exact resource bytes");
        return Map.of("size", actual.length, "sha256", sha256(actual), "bytesBase64", Base64.getEncoder().encodeToString(actual));
    }

    private static void configureFixture() throws Exception {
        // The real empty FML list and explicit event-bus start are owned fixture
        // setup. They do not model NeoForge discovery or a complete lifecycle.
        type("net.neoforged.fml.loading.LoadingModList").getMethod("of", List.class, List.class, List.class, List.class, Map.class)
                .invoke(null, List.of(), List.of(), List.of(), List.of(), Map.of());
        Class<?> modList = type("net.neoforged.fml.ModList");
        Object mods = modList.getMethod("of", List.class, List.class).invoke(null, List.of(), List.of());
        Method loaded = modList.getDeclaredMethod("setLoadedMods", List.class);
        loaded.setAccessible(true); loaded.invoke(mods, List.of());
        type("net.minecraft.SharedConstants").getMethod("tryDetectVersion").invoke(null);
        type("net.minecraft.server.Bootstrap").getMethod("bootStrap").invoke(null);
        if (!GENERAL) {
            Class<?> paxi = type("com.yungnickyoung.minecraft.paxi.PaxiCommon");
            genuine(paxi, "paxi");
            Path base = instance.resolve("config/paxi");
            paxi.getField("BASE_GAME_DIRECTORY").set(null, instance.toFile());
            paxi.getField("BASE_PACK_DIRECTORY").set(null, base.toFile());
            paxi.getField("DATA_PACK_DIRECTORY").set(null, base.resolve("datapacks"));
            paxi.getField("RESOURCE_PACK_DIRECTORY").set(null, base.resolve("resourcepacks"));
            paxi.getField("DATAPACK_ORDERING_FILE").set(null, base.resolve("datapack_load_order.json").toFile());
            paxi.getField("RESOURCEPACK_ORDERING_FILE").set(null, base.resolve("resourcepack_load_order.json").toFile());
        }
        repositoryType = type("net.minecraft.server.packs.repository.PackRepository");
        packType = type("net.minecraft.server.packs.PackType");
        managerType = type("net.minecraft.server.packs.resources.MultiPackResourceManager");
        resourceType = type("net.minecraft.server.packs.resources.Resource");
        locationType = type("net.minecraft.resources.ResourceLocation");
        reloadType = type("net.minecraft.server.ReloadableServerResources");
        for (Class<?> item : List.of(repositoryType, packType, managerType, resourceType, locationType, reloadType,
                type("net.minecraft.server.WorldLoader"), type("net.minecraft.server.ServerFunctionLibrary"),
                type("net.minecraft.server.packs.resources.SimpleReloadInstance"))) genuine(item, "minecraft");
        serverWrapperDefinition();
        require(Arrays.stream(repositoryType.getDeclaredMethods()).anyMatch(method -> method.getName().contains("paxi_buildEnabledProfilesNeoForge")) != GENERAL,
                "Paxi repository Mixin belongs only to selected global-pack fixture");
        serverData = packType.getField("SERVER_DATA").get(null);
        resourceLocation = locationType.getMethod("fromNamespaceAndPath", String.class, String.class)
                .invoke(null, "blockharbor_m1n", "function/probe.mcfunction");
    }

    private static void serverWrapperDefinition() throws Exception {
        // Force genuine class/method definition (including wrapper handler and
        // StackMapTable verification), without construction or method invocation.
        Class<?> server = Class.forName("net.minecraft.server.MinecraftServer", false, loader);
        genuine(server, "minecraft");
        Method wrapper = server.getDeclaredMethod("reloadResources", Collection.class);
        Method delegate = server.getDeclaredMethod("blockharbor$reloadResources$original", Collection.class);
        require(wrapper.getReturnType() == CompletableFuture.class && wrapper.getModifiers() == Modifier.PUBLIC
                && !wrapper.isSynthetic(), "genuine public server reload wrapper definition");
        require(delegate.getReturnType() == CompletableFuture.class && delegate.getModifiers() == (Modifier.PRIVATE | 0x1000)
                && delegate.isSynthetic(), "genuine private synthetic server reload delegate definition");
    }

    private static Object repository() throws Exception {
        Object repository = type("net.minecraft.server.packs.repository.ServerPacksSource").getMethod("createVanillaTrustedRepository").invoke(null);
        Class<?> eventType = type("net.neoforged.neoforge.event.AddPackFindersEvent");
        List<Object> sources = new ArrayList<>();
        Object event = eventType.getConstructor(packType, Consumer.class, boolean.class)
                .newInstance(serverData, (Consumer<Object>) sources::add, false);
        Method handler = type("com.yungnickyoung.minecraft.paxi.PaxiNeoForge").getDeclaredMethod("addPaxiPackSource", eventType);
        handler.setAccessible(true); handler.invoke(null, event);
        require(sources.size() == 1 && sources.getFirst().getClass() == type("com.yungnickyoung.minecraft.paxi.PaxiRepositorySource"),
                "genuine Paxi SERVER_DATA event source");
        Class<?> accessor = type("com.yungnickyoung.minecraft.paxi.mixin.accessor.FolderRepositorySourceAccessor");
        require(accessor.isInstance(sources.getFirst()) && accessor.getMethod("getPackType").invoke(sources.getFirst()) == serverData,
                "authentic folder accessor Mixin activated");
        repositoryType.getMethod("addPackFinder", type("net.minecraft.server.packs.repository.RepositorySource")).invoke(repository, sources.getFirst());
        return repository;
    }

    private static CompletableFuture<?> worldLoad(Object repository, Object defaults, Class<?> commandsType, Object commands, Tasks tasks) throws Exception {
        Class<?> packsType = type("net.minecraft.server.WorldLoader$PackConfig");
        Object packs = packsType.getConstructor(repositoryType, defaults.getClass(), boolean.class, boolean.class)
                .newInstance(repository, defaults, false, true);
        Class<?> configType = type("net.minecraft.server.WorldLoader$InitConfig");
        Object config = configType.getConstructor(packsType, commandsType, int.class).newInstance(packs, commands, 2);
        Class<?> supplierType = type("net.minecraft.server.WorldLoader$WorldDataSupplier");
        Object supplier = Proxy.newProxyInstance(loader, new Class<?>[] {supplierType}, (proxy, method, args) -> {
            if (method.getDeclaringClass() == Object.class) return objectMethod(proxy, method, args);
            require(method.getName().equals("get"), "actual WorldLoader supplier method");
            Object dimensions = args[0].getClass().getMethod("datapackDimensions").invoke(args[0]);
            return type("net.minecraft.server.WorldLoader$DataLoadOutput")
                    .getConstructor(Object.class, type("net.minecraft.core.RegistryAccess$Frozen")).newInstance("owned", dimensions);
        });
        Class<?> factoryType = type("net.minecraft.server.WorldLoader$ResultFactory");
        Object factory = Proxy.newProxyInstance(loader, new Class<?>[] {factoryType}, (proxy, method, args) -> {
            if (method.getDeclaringClass() == Object.class) return objectMethod(proxy, method, args);
            require(method.getName().equals("create") && args[3].equals("owned"), "actual WorldLoader result factory");
            return new Loaded(args[0], args[1], args[2]);
        });
        return (CompletableFuture<?>) type("net.minecraft.server.WorldLoader")
                .getMethod("load", configType, supplierType, factoryType, Executor.class, Executor.class)
                .invoke(null, config, supplier, factory, tasks.prepare, tasks.apply);
    }

    private static void registerControl() throws Exception {
        Class<?> eventType = type("net.neoforged.neoforge.event.AddReloadListenerEvent");
        Class<?> listenerType = type("net.minecraft.server.packs.resources.PreparableReloadListener");
        Object bus = type("net.neoforged.neoforge.common.NeoForge").getField("EVENT_BUS").get(null);
        Consumer<Object> add = event -> {
            Control control = current;
            require(control != null, "reload belongs to owned invocation");
            try {
                control.resources = eventType.getMethod("getServerResources").invoke(event);
                require(control.resources.getClass() == reloadType, "actual reload event resource identity");
                events.incrementAndGet();
                Object listener = Proxy.newProxyInstance(loader, new Class<?>[] {listenerType}, (proxy, method, args) -> {
                    if (method.getDeclaringClass() == Object.class) return objectMethod(proxy, method, args);
                    if (method.getName().equals("getName")) return "owned-" + control.mode;
                    require(method.getName().equals("reload") && control.invoked.incrementAndGet() == 1, "one real listener reload");
                    control.entered.countDown();
                    CompletableFuture<Void> stage = control.release.thenCompose(ignored -> {
                        try {
                            return (CompletableFuture<?>) type("net.minecraft.server.packs.resources.PreparableReloadListener$PreparationBarrier")
                                    .getMethod("wait", Object.class).invoke(args[0], (Object) null);
                        } catch (Exception error) { throw new CompletionException(error); }
                    }).thenRunAsync(() -> {
                        if (control.mode.equals("fail")) throw new IllegalStateException(FAILURE);
                        if (control.closeBeforeDone != null) {
                            try { closePack(control.closeBeforeDone); }
                            catch (Exception error) { throw new CompletionException(error); }
                        }
                        control.applied.incrementAndGet();
                    }, (Executor) args[5]);
                    stage.whenComplete((ignored, error) -> control.done.complete(null));
                    return stage;
                });
                eventType.getMethod("addListener", listenerType).invoke(event, listener);
            } catch (Exception error) { throw new CompletionException(error); }
        };
        Class<?> api = type("net.neoforged.bus.api.IEventBus");
        api.getMethod("addListener", Class.class, Consumer.class).invoke(bus, eventType, add);
        api.getMethod("start").invoke(bus);
    }

    private static void pending(CompletableFuture<?> future, Control control, long success, long failed, long cancelled) throws Exception {
        require(control.entered.await(30, TimeUnit.SECONDS), "genuine reload listener reached");
        require(!future.isDone() && control.applied.get() == 0, "registration/preparation do not imply successful completion");
        observation(success, failed, cancelled);
        unchangedInputs();
    }

    private static void directSpoofs(Loaded loaded) throws Exception {
        byte[] receipt = Files.readAllBytes(root.resolve("world-observation.json"));
        Class<?> hooks = Class.forName("blockharbor.execution.world.bridge.ResourceHooks", false, null);
        Method callback = hooks.getMethod("loaded", CompletableFuture.class, Object.class);
        CompletableFuture<Object> success = CompletableFuture.completedFuture(loaded.resources());
        CompletableFuture<Object> failure = CompletableFuture.failedFuture(new IllegalStateException("owned-spoof"));
        CompletableFuture<Object> cancelled = new CompletableFuture<>();
        require(cancelled.cancel(false), "owned spoof cancellation prepared");
        // Actual resource-manager/result identities alone are insufficient:
        // only the accepted RSR class at its rewritten return site can observe.
        callback.invoke(null, success, loaded.manager());
        loadResources(callback, failure, loaded.manager());
        loadResources(callback, cancelled, loaded.manager());
        require(success.join() == loaded.resources() && failure.isCompletedExceptionally() && !failure.isCancelled()
                && cancelled.isCancelled(), "ignored spoof preserves each supplied future outcome");
        observation(1, 0, 0);
        unchangedInputs();
        require(Arrays.equals(receipt, Files.readAllBytes(root.resolve("world-observation.json"))),
                "direct and caller-name spoof cannot publish a load/world receipt");
    }

    private static void loadResources(Method callback, CompletableFuture<?> future, Object manager) throws Exception {
        callback.invoke(null, future, manager);
    }

    private static Map<String, Object> observation(long success, long failed, long cancelled) throws Exception {
        Method diagnostics = Class.forName("blockharbor.execution.world.bridge.WorldBridge", false, null).getMethod("diagnostics");
        Map<?, ?> values;
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(30);
        do {
            values = (Map<?, ?>) diagnostics.invoke(null);
            require(Boolean.TRUE.equals(values.get("started")) && Boolean.FALSE.equals(values.get("disabled"))
                    && Boolean.TRUE.equals(values.get("resourcesEnabled")) && Boolean.valueOf(!GENERAL).equals(values.get("inputOriginsEnabled")),
                    "real world agent resource/origin capability remains enabled: " + values);
            if (Long.valueOf(success).equals(values.get("successfulLoads")) && Long.valueOf(failed).equals(values.get("failedLoads"))
                    && Long.valueOf(cancelled).equals(values.get("cancelledLoads"))) break;
            require(System.nanoTime() < deadline, "exact genuine load outcome counters: " + values);
            Thread.sleep(5);
        } while (true);
        Map<String, Object> result = new LinkedHashMap<>();
        for (String key : List.of("resourcesEnabled", "successfulLoads", "failedLoads", "cancelledLoads")) result.put(key, values.get(key));
        for (String key : List.of("reloadStarts", "appliedReloads", "failedReloads", "initialCandidates")) {
            require(Long.valueOf(0).equals(values.get(key)), "resource pipeline never claims server lifecycle/apply: " + key);
            result.put(key, values.get(key));
        }
        Object applied = values.get("appliedResources");
        require(applied instanceof Map<?, ?> state && state.size() == 2 && "unavailable".equals(state.get("status"))
                && state.containsKey("generation") && state.get("generation") == null, "no applied generation without a world");
        result.put("appliedResources", applied);
        result.put("lastSuccessfulLoadSelectedInputs", values.get("lastSuccessfulLoadSelectedInputs"));
        return result;
    }

    private static Object effectiveSnapshot() throws Exception {
        Map<?, ?> values = (Map<?, ?>) Class.forName("blockharbor.execution.world.bridge.WorldBridge", false, null)
                .getMethod("diagnostics").invoke(null);
        return values.get("lastSuccessfulLoadEffectiveResources");
    }

    private static Map<String, Object> unavailableInputs() {
        Map<String, Object> value = new LinkedHashMap<>();
        value.put("status", "unavailable"); value.put("indices", null);
        return value;
    }

    private static Object actualInputs() throws Exception {
        Map<?, ?> values = (Map<?, ?>) Class.forName("blockharbor.execution.world.bridge.WorldBridge", false, null)
                .getMethod("diagnostics").invoke(null);
        return values.get("lastSuccessfulLoadSelectedInputs");
    }

    private static Map<String, Object> originSnapshot(List<Integer> indices) throws Exception {
        Map<String, Object> expected = Map.of("status", "observed", "indices", indices);
        Object value = actualInputs();
        require(expected.equals(value), "production successful-load retained-origin snapshot: expected=" + expected + "; actual=" + value);
        Map<?, ?> actual = (Map<?, ?>) value;
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("status", actual.get("status")); result.put("indices", actual.get("indices"));
        lastInputs = result;
        return result;
    }

    private static void unchangedInputs() throws Exception {
        require(lastInputs.equals(actualInputs()), "pending/failed/cancelled/spoofed load cannot replace successful provenance");
    }

    private static Object metadata(List<String> overlays) throws Exception {
        Class<?> component = type("net.minecraft.network.chat.Component"), compatibility = type("net.minecraft.server.packs.repository.PackCompatibility"),
                flags = type("net.minecraft.world.flag.FeatureFlagSet");
        return type("net.minecraft.server.packs.repository.Pack$Metadata").getConstructor(component, compatibility, flags, List.class)
                .newInstance(component.getMethod("literal", String.class).invoke(null, "Owned additional provider fixture"),
                        compatibility.getField("COMPATIBLE").get(null), flags.getMethod("of").invoke(null), overlays);
    }

    private static Object sealedPack(int ordinal, Object location, List<String> overlays) throws Exception {
        Path path = root.resolve(String.format(java.util.Locale.ROOT, "inputs/p/%04d.zip", ordinal));
        Class<?> supplier = type("net.minecraft.server.packs.FilePackResources$FileResourcesSupplier");
        Object value = supplier.getConstructor(Path.class).newInstance(path);
        return supplier.getMethod("openFull", type("net.minecraft.server.packs.PackLocationInfo"),
                type("net.minecraft.server.packs.repository.Pack$Metadata")).invoke(value, location, metadata(overlays));
    }

    private static Object directoryPack(Object location) throws Exception {
        Path path = Files.createDirectory(root.resolve("owned-directory-pack"));
        Files.writeString(path.resolve("pack.mcmeta"), "{\"pack\":{\"pack_format\":48,\"description\":\"Owned directory provider\"}}\n", StandardCharsets.US_ASCII);
        Class<?> supplier = type("net.minecraft.server.packs.PathPackResources$PathResourcesSupplier");
        Object value = supplier.getConstructor(Path.class).newInstance(path);
        Object pack = supplier.getMethod("openFull", type("net.minecraft.server.packs.PackLocationInfo"),
                type("net.minecraft.server.packs.repository.Pack$Metadata")).invoke(value, location, metadata(List.of()));
        require(pack.getClass() == type("net.minecraft.server.packs.PathPackResources"), "genuine directory PackResources");
        return pack;
    }

    private static void readOnlyOrigins() throws Exception {
        Path inputs = root.resolve("inputs"), config = inputs.resolve("a/datapack-route.conf"), agent = inputs.resolve("a/datapack-route.jar");
        List<String> rows = Files.readAllLines(config, StandardCharsets.US_ASCII);
        String run = rows.get(1).substring(4), profile = rows.get(2).substring(8), snapshot = rows.get(4).substring(9);
        int slot = Integer.parseInt(rows.get(3).substring(5));
        String agentSHA = sha256(Files.readAllBytes(agent)), configSHA = sha256(Files.readAllBytes(config));
        Class<?> bridge = Class.forName("blockharbor.execution.datapack.bridge.DatapackBridge", false, null);
        require(bridge.getClassLoader() == null, "single bootstrap retained-origin authority");
        Method query = bridge.getMethod("retainedOrigin", String.class, String.class, int.class, String.class,
                Path.class, Path.class, String.class, String.class);
        byte[] receipt = Files.readAllBytes(root.resolve("world-observation.json"));
        require(Map.of().equals(query.invoke(null, run, profile, slot, snapshot, inputs, null, agentSHA, configSHA)),
                "guarded descriptor/code same-run handshake");
        for (int ordinal = 0; ordinal < 2; ordinal++) {
            Path file = inputs.resolve(String.format(java.util.Locale.ROOT, "p/%04d.zip", ordinal));
            Map<String, Object> expected = Map.of("ordinal", ordinal, "size", Files.size(file), "sha256", sha256(Files.readAllBytes(file)));
            require(expected.equals(query.invoke(null, run, profile, slot, snapshot, inputs, file, agentSHA, configSHA)),
                    "read-only API returns exact guarded content identity");
        }
        Path author = instance.resolve("config/paxi/datapacks/" + expectedOrder.getLast());
        require(Map.of().equals(query.invoke(null, run, profile, slot, snapshot, inputs, author, agentSHA, configSHA)),
                "author path and selected name never establish retained origin");
        for (Object[] invalid : List.of(
                new Object[] {"0".repeat(32), profile, slot, snapshot, inputs, null, agentSHA, configSHA},
                new Object[] {run, profile, slot, snapshot, inputs, null, "0".repeat(64), configSHA},
                new Object[] {run, profile, slot, snapshot, inputs, null, agentSHA, "0".repeat(64)})) {
            try { query.invoke(null, invalid); throw new AssertionError("invalid retained authority became an unknown path"); }
            catch (InvocationTargetException error) {
                require(error.getCause() instanceof IllegalStateException, "invalid binding is unavailable, not observed unknown");
            }
        }
        observation(1, 0, 0); unchangedInputs();
        require(Arrays.equals(receipt, Files.readAllBytes(root.resolve("world-observation.json"))),
                "read-only origin queries cannot publish a resource/world receipt");
    }

    private static String sha256(byte[] bytes) throws Exception {
        return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes));
    }

    private static void selection(Object repository) throws Exception {
        List<?> selected = new ArrayList<>((Collection<?>) repositoryType.getMethod("getSelectedIds").invoke(repository));
        List<String> expected = new ArrayList<>(List.of("vanilla", "mod_data")); expected.addAll(expectedOrder);
        require(selected.equals(expected), "real vanilla/Paxi selected repository order: " + selected);
    }

    private static void resource(Object manager, byte[] expected) throws Exception {
        Object value = ((Optional<?>) managerType.getMethod("getResource", locationType).invoke(manager, resourceLocation)).orElseThrow();
        String winner = GENERAL ? current.mode.equals("reverse") ? "file/archive.zip" : "file/directory" : expectedOrder.getLast();
        require(winner.equals(resourceType.getMethod("sourcePackId").invoke(value)), "same actual winner pack id");
        try (InputStream stream = (InputStream) resourceType.getMethod("open").invoke(value)) {
            byte[] data = stream.readNBytes(4096);
            require(data.length < 4096 && stream.read() == -1 && Arrays.equals(data, expected), "actual winning bytes from known origin");
        }
    }

    private static List<String> function(Object resources, byte[] expected) throws Exception {
        Object library = reloadType.getMethod("getFunctionLibrary").invoke(resources);
        require(library.getClass() == type("net.minecraft.server.ServerFunctionLibrary"), "genuine semantic function consumer");
        Object location = locationType.getMethod("fromNamespaceAndPath", String.class, String.class).invoke(null, "blockharbor_m1n", "probe");
        Object function = ((Optional<?>) library.getClass().getMethod("getFunction", locationType).invoke(library, location)).orElseThrow();
        genuine(function.getClass(), "minecraft");
        require(function.getClass().getName().equals("net.minecraft.commands.functions.PlainTextFunction")
                && location.equals(function.getClass().getMethod("id").invoke(function)), "genuine compiled function identity");
        List<?> entries = (List<?>) function.getClass().getMethod("entries").invoke(function);
        List<String> commands = entries.stream().map(Object::toString).toList();
        require(commands.equals(new String(expected, StandardCharsets.US_ASCII).lines().toList()), "exact semantic compiled commands");
        return commands;
    }

    private static void pack(Path path, byte[] commands) throws Exception {
        try (ZipOutputStream zip = new ZipOutputStream(Files.newOutputStream(path))) {
            zip.putNextEntry(new ZipEntry("pack.mcmeta"));
            zip.write("{\"pack\":{\"pack_format\":48,\"description\":\"Owned root collision\"}}\n".getBytes(StandardCharsets.US_ASCII));
            zip.closeEntry(); zip.putNextEntry(new ZipEntry(MEMBER)); zip.write(commands); zip.closeEntry();
        }
    }

    private static Object objectMethod(Object proxy, Method method, Object[] args) {
        return switch (method.getName()) {
            case "hashCode" -> System.identityHashCode(proxy);
            case "equals" -> proxy == args[0];
            case "toString" -> "owned-resource-reload-fixture";
            default -> throw new AssertionError(method);
        };
    }

    private static Class<?> type(String name) throws ClassNotFoundException { return Class.forName(name, true, loader); }
    private static void genuine(Class<?> type, String module) {
        require(type.getClassLoader() == loader && module.equals(type.getModule().getName()), "genuine named module and same loader: " + type.getName());
    }
    private static void closeManager(Object manager) throws Exception { managerType.getMethod("close").invoke(manager); }
    private static void closePack(Object pack) throws Exception { type("net.minecraft.server.packs.PackResources").getMethod("close").invoke(pack); }
    private static void require(boolean value, String message) { if (!value) throw new AssertionError(message); }
}
