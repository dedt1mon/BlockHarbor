package blockharbor.reload.probe;

import com.google.gson.GsonBuilder;
import cpw.mods.modlauncher.api.ServiceRunner;
import java.io.InputStream;
import java.lang.reflect.Method;
import java.lang.reflect.Modifier;
import java.lang.reflect.Proxy;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collection;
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
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.Consumer;
import java.util.zip.ZipEntry;
import java.util.zip.ZipOutputStream;

/** Genuine resource reloads and compiled functions; no Minecraft main, server or world. */
public final class ResourceReloadProbe {
    private static final String FAILURE = "owned-M1N-listener-failure";
    private static final String MEMBER = "data/blockharbor_m1n/function/probe.mcfunction";
    private static ClassLoader loader;
    private static Path root, instance;
    private static Class<?> repositoryType, packType, managerType, resourceType, locationType, reloadType;
    private static Object serverData, resourceLocation;
    private static List<String> expectedOrder;
    private static byte[] expectedWinner, expectedShadow;
    private static volatile Control current;
    private static final AtomicInteger events = new AtomicInteger();

    private record Loaded(Object manager, Object resources, Object registries) { }

    private static final class Control {
        final String mode;
        final CountDownLatch entered = new CountDownLatch(1);
        final CompletableFuture<Void> release = new CompletableFuture<>(), done = new CompletableFuture<>();
        final AtomicInteger invoked = new AtomicInteger(), applied = new AtomicInteger();
        volatile Object resources;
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

    private static void run() throws Throwable {
        root = Path.of(System.getProperty("proof.root")).toRealPath();
        instance = Path.of(System.getProperty("proof.instance")).toRealPath();
        Files.write(root.resolve("probe-entered"), new byte[] {1});
        loader = Thread.currentThread().getContextClassLoader();
        require(loader.getClass().getName().equals("cpw.mods.modlauncher.TransformingClassLoader"), "real transforming loader");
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
        try (Tasks tasks = new Tasks()) {
            current = new Control("baseline");
            Control baseline = current;
            CompletableFuture<?> first = worldLoad(repository, defaults, commandsType, commands, tasks);
            pending(first, baseline, 0, 0, 0);
            baseline.release.complete(null);
            Loaded loaded = (Loaded) first.get(90, TimeUnit.SECONDS);
            require(!first.isCompletedExceptionally() && loaded.resources() == baseline.resources,
                    "successful WorldLoader outer future preserves actual RSR identity");
            baseline.done.get(30, TimeUnit.SECONDS);
            tasks.drain();
            observation(1, 0, 0);
            try {
                selection(repository);
                resource(loaded.manager(), expectedWinner);
                retainedCommands = function(loaded.resources(), expectedWinner);
                require(baseline.applied.get() == 1, "baseline listener actually applied");
                directSpoofs(loaded);
            } finally { closeManager(loaded.manager()); }

            // Authentic Paxi first resolves an ordered basename in the game
            // root. It preserves the same pack id while changing actual bytes.
            Path shadow = instance.resolve(winner);
            require(!Files.exists(shadow), "fresh private root has no name collision");
            pack(shadow, expectedShadow);
            for (String mode : List.of("shadow", "fail", "cancel")) {
                current = new Control(mode);
                Control control = current;
                repositoryType.getMethod("reload").invoke(repository);
                selection(repository);
                Object packs = repositoryType.getMethod("openAllSelected").invoke(repository);
                Object manager = managerType.getConstructor(packType, List.class).newInstance(serverData, packs);
                try {
                    resource(manager, expectedShadow);
                    Object flags = defaults.getClass().getMethod("enabledFeatures").invoke(defaults);
                    CompletableFuture<?> future = (CompletableFuture<?>) reloadType.getMethod("loadResources",
                            type("net.minecraft.server.packs.resources.ResourceManager"),
                            type("net.minecraft.core.LayeredRegistryAccess"), type("net.minecraft.world.flag.FeatureFlagSet"),
                            commandsType, int.class, Executor.class, Executor.class)
                            .invoke(null, manager, loaded.registries(), flags, commands, 2, tasks.prepare, tasks.apply);
                    pending(future, control, mode.equals("shadow") ? 1 : 2, mode.equals("cancel") ? 1 : 0, 0);
                    if (mode.equals("cancel")) {
                        require(future.cancel(false) && future.isCancelled(), "cancel exact RSR returned future");
                        try { future.join(); throw new AssertionError("cancelled outer future succeeded"); }
                        catch (CancellationException expected) { /* Exact returned future is cancelled. */ }
                        observation(2, 1, 1);
                        control.release.complete(null);
                        control.done.get(30, TimeUnit.SECONDS);
                        tasks.drain();
                        require(future.isCancelled() && control.applied.get() == 1,
                                "outer remains cancelled after genuine inner tasks drain");
                        observation(2, 1, 1);
                    } else {
                        control.release.complete(null);
                        if (mode.equals("fail")) {
                            try { future.get(40, TimeUnit.SECONDS); throw new AssertionError("failed listener became successful"); }
                            catch (ExecutionException expected) {
                                Throwable cause = expected;
                                while (cause.getCause() != null) cause = cause.getCause();
                                require(cause instanceof IllegalStateException && FAILURE.equals(cause.getMessage()),
                                        "actual failing listener reaches returned outer future");
                            }
                            require(future.isCompletedExceptionally() && !future.isCancelled(), "failure differs from cancellation");
                            control.done.get(30, TimeUnit.SECONDS);
                            tasks.drain();
                            require(control.applied.get() == 0, "failing listener did not reach successful apply");
                            observation(2, 1, 0);
                        } else {
                            Object resources = future.get(40, TimeUnit.SECONDS);
                            require(resources == control.resources && resources != loaded.resources(), "fresh genuine RSR result identity");
                            control.done.get(30, TimeUnit.SECONDS);
                            tasks.drain();
                            shadowCommands = function(resources, expectedShadow);
                            require(control.applied.get() == 1, "shadow listener actually applied");
                            observation(2, 0, 0);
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
        require(events.get() == 4 && shadowCommands != null && !retainedCommands.equals(shadowCommands),
                "four genuine reload events and distinct compiled semantics");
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
        result.put("successOuterFutures", 2); result.put("failureOuterFutures", 1); result.put("cancelledOuterFutures", 1);
        result.put("ownedReloadEvents", events.get()); result.put("failedListenerCause", FAILURE);
        result.put("directLoadSpoofsRefused", 3); result.put("directSpoofReceiptUnchanged", true);
        result.put("selectedOrder", expectedOrder); result.put("winnerPack", winner);
        List<String> repositoryOrder = new ArrayList<>(List.of("vanilla", "mod_data")); repositoryOrder.addAll(expectedOrder);
        result.put("repositorySelectedOrder", repositoryOrder);
        result.put("retainedFunctionCommands", retainedCommands); result.put("shadowFunctionCommands", shadowCommands);
        result.put("originCollision", Map.of("samePackId", true, "distinctResourceBytes", true,
                "selectedRootShadow", true, "coveredRetainedOrigin", false));
        result.put("producerObservation", observation(2, 1, 1));
        for (String key : List.of("minecraftMainInvoked", "worldOpened", "fullServerApply", "fullFmlLifecycle", "emptyMinecraftStubs"))
            result.put(key, false);
        Files.writeString(root.resolve("result.json"), new GsonBuilder().serializeNulls().create().toJson(result) + "\n", StandardCharsets.UTF_8);
        System.out.println("PASS: genuine resource reload success, failure, cancellation and compiled origin collision");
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
        Class<?> paxi = type("com.yungnickyoung.minecraft.paxi.PaxiCommon");
        genuine(paxi, "paxi");
        Path base = instance.resolve("config/paxi");
        paxi.getField("BASE_GAME_DIRECTORY").set(null, instance.toFile());
        paxi.getField("BASE_PACK_DIRECTORY").set(null, base.toFile());
        paxi.getField("DATA_PACK_DIRECTORY").set(null, base.resolve("datapacks"));
        paxi.getField("RESOURCE_PACK_DIRECTORY").set(null, base.resolve("resourcepacks"));
        paxi.getField("DATAPACK_ORDERING_FILE").set(null, base.resolve("datapack_load_order.json").toFile());
        paxi.getField("RESOURCEPACK_ORDERING_FILE").set(null, base.resolve("resourcepack_load_order.json").toFile());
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
        require(Arrays.stream(repositoryType.getDeclaredMethods()).anyMatch(method -> method.getName().contains("paxi_buildEnabledProfilesNeoForge")),
                "authentic Paxi repository Mixin activated");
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
        require(Arrays.equals(receipt, Files.readAllBytes(root.resolve("world-observation.json"))),
                "direct and caller-name spoof cannot publish a load/world receipt");
    }

    private static void loadResources(Method callback, CompletableFuture<?> future, Object manager) throws Exception {
        callback.invoke(null, future, manager);
    }

    private static Map<String, Object> observation(long success, long failed, long cancelled) throws Exception {
        Method diagnostics = Class.forName("blockharbor.execution.world.bridge.WorldBridge", false, null).getMethod("diagnostics");
        Map<?, ?> values;
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(5);
        do {
            values = (Map<?, ?>) diagnostics.invoke(null);
            require(Boolean.TRUE.equals(values.get("started")) && Boolean.FALSE.equals(values.get("disabled"))
                    && Boolean.TRUE.equals(values.get("resourcesEnabled")), "real world agent resource capability remains enabled: " + values);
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
        return result;
    }

    private static void selection(Object repository) throws Exception {
        List<?> selected = new ArrayList<>((Collection<?>) repositoryType.getMethod("getSelectedIds").invoke(repository));
        List<String> expected = new ArrayList<>(List.of("vanilla", "mod_data")); expected.addAll(expectedOrder);
        require(selected.equals(expected), "real vanilla/Paxi selected repository order: " + selected);
    }

    private static void resource(Object manager, byte[] expected) throws Exception {
        Object value = ((Optional<?>) managerType.getMethod("getResource", locationType).invoke(manager, resourceLocation)).orElseThrow();
        require(expectedOrder.getLast().equals(resourceType.getMethod("sourcePackId").invoke(value)), "same actual winner pack id");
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
    private static void require(boolean value, String message) { if (!value) throw new AssertionError(message); }
}
