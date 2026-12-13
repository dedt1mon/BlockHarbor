package blockharbor.m1fixture;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import cpw.mods.jarhandling.JarContents;
import cpw.mods.modlauncher.api.NamedPath;
import cpw.mods.modlauncher.api.ServiceRunner;
import java.lang.invoke.MethodHandles;
import java.lang.reflect.Field;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.Executor;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.Supplier;
import net.neoforged.bus.api.BusBuilder;
import net.neoforged.bus.api.IEventBus;
import net.neoforged.fml.ModContainer;
import net.neoforged.fml.ModList;
import net.neoforged.fml.ModLoadingIssue;
import net.neoforged.fml.config.ConfigTracker;
import net.neoforged.fml.config.ModConfig;
import net.neoforged.fml.loading.FMLConfig;
import net.neoforged.fml.loading.FMLPaths;
import net.neoforged.fml.loading.ModDirTransformerDiscoverer;
import net.neoforged.fml.loading.moddiscovery.ModFile;
import net.neoforged.fml.loading.moddiscovery.ModInfo;
import net.neoforged.fml.loading.moddiscovery.locators.ModsFolderLocator;
import net.neoforged.fml.loading.moddiscovery.readers.JarModsDotTomlModFileReader;
import net.neoforged.fml.loading.moddiscovery.readers.NestedLibraryModReader;
import net.neoforged.neoforge.common.ModConfigSpec;
import net.neoforged.neoforgespi.locating.IDiscoveryPipeline;
import net.neoforged.neoforgespi.locating.IModFile;
import net.neoforged.neoforgespi.locating.IncompatibleFileReporting;
import net.neoforged.neoforgespi.locating.ModFileDiscoveryAttributes;

/**
 * One live JVM, original input consumers and production observation writers.
 *
 * The small client-view/server-apply seams below are controlled fixture input,
 * not Minecraft.main, an opened game world, or the stock FML plugin lifecycle.
 * Resource loading, function compilation, config acceptance, script evaluation,
 * immutable catalogs and every receipt file use the original implementations.
 */
public final class M1CompositionProbe {
    private static final Gson JSON = new GsonBuilder().disableHtmlEscaping().serializeNulls().create();
    private static final String KEY = "blockharbor_m1:function/probe.mcfunction";
    // The parent's shared deadline is 150 s for both JVMs, including its
    // bounded producer-read and TTL phases. Keep a cleanup margin here.
    private static final long ACK_TIMEOUT_SECONDS = 180;
    private static final List<String> PHASES = List.of("initial-complete", "reload-complete", "terminal-revoked",
            "reverted-still-revoked", "fresh-manager-complete", "world-closed", "reopened-complete");
    private static final Map<String, Object> SCOPE = Map.of(
            "actualModLauncher", true, "actualSpongeMixins", true, "manualFmlEnvironment", true,
            "controlledWorldBinding", true, "controlledServerApply", true,
            "minecraftMainInvoked", false, "stockPluginDiscovery", false, "worldOpened", false);
    private static final List<Map<String, Object>> phases = new ArrayList<>();
    private static final List<Loaded> retained = new ArrayList<>();
    private static ClassLoader loader;
    private static Path root, instance;
    private static String slot;
    private static Object bridge, worldState, resourceState, server;
    private static Method observation, publish;
    private static Field currentServer;
    private static Object previousServer;
    private static ModConfig common, client, serverConfig;
    private static long loads;
    private static int earlyCandidates, discoveredMods;

    private M1CompositionProbe() { }
    public static ServiceRunner supplier() { return M1CompositionProbe::run; }

    private record Loaded(Object pack, Object manager, Object resources, Object bundle, Object scripts,
                          AtomicInteger calls, byte[] bytes, List<String> commands) { }

    private static void run() throws Throwable {
        try {
            bootstrap();
            for (String name : List.of("dev.latvian.mods.kubejs.StartupScriptManager",
                    "dev.latvian.mods.kubejs.client.ClientScriptManager")) {
                Object scripts = construct(name);
                invoke(type("dev.latvian.mods.kubejs.script.ScriptManager").getMethod("reload"), scripts);
            }
            server = newServer();
            loadServerConfig();
            Loaded initial = load("INITIAL");
            openWorld(initial);
            checkpoint(1, initial, "open", "observed");

            Loaded reloaded = reload("RELOAD");
            checkpoint(2, reloaded, "open", "observed");
            // Genuine provider mutation, after its real load callback sealed the
            // catalog, must revoke only that manager's existing applied proof.
            add(reloaded.pack(), () -> "say CHANGED\n".getBytes(StandardCharsets.UTF_8));
            checkpoint(3, reloaded, "open", "unavailable");
            add(reloaded.pack(), reloaded.bytes()::clone);
            checkpoint(4, reloaded, "open", "unavailable");
            require(reloaded.calls().get() == 1, "Mutation and reversion never replay the original lazy supplier");

            Loaded recovered = reload("RECOVERED");
            checkpoint(5, recovered, "open", "observed");
            closeWorld(recovered);
            checkpoint(6, recovered, "closed", "unavailable");

            Object oldServer = server;
            server = newServer();
            require(server != oldServer, "World reopen uses a distinct genuine IntegratedServer identity");
            loadServerConfig();
            Loaded reopened = load("REOPENED");
            openWorld(reopened);
            checkpoint(7, reopened, "open", "observed");
            require(!phases.getFirst().get("worldSessionId").equals(phases.getLast().get("worldSessionId")),
                    "World reopen obtains a fresh production session identifier");
            Map<String, Object> result = row("schema", 1, "status", "passed", "scope", SCOPE,
                    "phase", "finished", "pid", ProcessHandle.current().pid(), "phases", phases,
                    "successfulLoads", loads, "originalSupplierCalls", retained.stream().mapToInt(value -> value.calls().get()).sum(),
                    "earlyCandidates", earlyCandidates, "discoveredMods", discoveredMods,
                    "officialNeoForgeAT", Boolean.getBoolean("proof.official.at.loaded"),
                    "actualResourceLoadCompletion", true, "automaticEffectiveCapture", true,
                    "actualCompiledFunctions", retained.stream().map(Loaded::commands).toList(),
                    "sameCapturedServerManagers", true, "productionReceiptWriters", true,
                    "supportsControlledHeartbeatPause", true,
                    "liveWorldAcceptance", "NOT_RUN", "diagnostics", diagnostics());
            write(root.resolve("m1-result.json"), result);
            System.out.println("PASS: one live JVM, all original consumers, seven coherent production-receipt phases");
        } finally {
            if (worldState != null && observation != null && publish != null) {
                invoke(worldState.getClass().getMethod("logout"), worldState);
                publishNow(true);
            }
            for (Loaded value : retained) invoke(managerType().getMethod("close"), value.manager());
            if (serverConfig != null) ConfigTracker.INSTANCE.unloadConfigs(ModConfig.Type.SERVER);
            if (currentServer != null) currentServer.set(null, previousServer);
        }
    }

    private static void bootstrap() throws Throwable {
        loader = Thread.currentThread().getContextClassLoader();
        require(loader.getClass().getName().equals("cpw.mods.modlauncher.TransformingClassLoader"), "Actual transforming loader");
        require(Boolean.getBoolean("proof.official.at.loaded"), "Complete official NeoForge AT precedes GAME definitions");
        root = Path.of(System.getProperty("proof.root")).toRealPath();
        instance = Path.of(System.getProperty("proof.instance")).toRealPath();
        slot = System.getProperty("proof.m1.slot");
        require(slot != null && slot.matches("0|[1-9][0-9]?"), "Bounded fixture slot");
        Path mods = Path.of(System.getProperty("proof.m1.mods")).toRealPath();
        // These are the genuine early and ordinary FML lookup paths. A direct
        // read of FMLPaths by this fixture cannot substitute for discovery.
        List<NamedPath> early = new ModDirTransformerDiscoverer().candidates(instance, "forgeclient");
        earlyCandidates = early.size();
        for (NamedPath candidate : early) for (Path path : candidate.paths())
            require(path.toAbsolutePath().normalize().startsWith(mods), "Early candidates stay in private inputs");
        Pipeline pipeline = new Pipeline(mods);
        new ModsFolderLocator().findCandidates(null, pipeline);
        discoveredMods = pipeline.files.size();
        require(discoveredMods > 0 && FMLPaths.MODSDIR.get().equals(mods), "Actual private mod-folder discovery");
        require(FMLPaths.GAMEDIR.get().equals(instance) && FMLPaths.CONFIGDIR.get().equals(instance.resolve("config")),
                "Mod route preserves the actual instance/config paths");
        FMLConfig.load();
        type("com.llamalad7.mixinextras.MixinExtrasBootstrap").getMethod("init").invoke(null);
        Class<?> fml = type("net.neoforged.fml.loading.FMLLoader"), dist = type("net.neoforged.api.distmarker.Dist");
        MethodHandles.privateLookupIn(fml, MethodHandles.lookup()).findStaticVarHandle(fml, "dist", dist)
                .set(dist.getField("CLIENT").get(null));
        Path universal = Path.of(System.getProperty("proof.selected.consumer")).toRealPath();
        ModFile file = (ModFile) JarModsDotTomlModFileReader.createModFile(JarContents.of(universal), ModFileDiscoveryAttributes.DEFAULT);
        if (file.getModFileInfo() == null) file.identifyMods();
        ModInfo info = (ModInfo) file.getModInfos().stream().filter(value -> value.getModId().equals("neoforge")).findFirst().orElseThrow();
        type("net.neoforged.fml.loading.LoadingModList").getMethod("of", List.class, List.class, List.class, List.class, Map.class)
                .invoke(null, List.of(), List.of(file), List.of(info), List.of(), Map.of());
        ModList list = ModList.of(List.of(file), List.of(info));
        IEventBus modBus = BusBuilder.builder().build(); modBus.start();
        ModContainer container = new ModContainer(info) { @Override public IEventBus getEventBus() { return modBus; } };
        Method loaded = ModList.class.getDeclaredMethod("setLoadedMods", List.class);
        require(loaded.trySetAccessible(), "Original FML container setter"); loaded.invoke(list, List.of(container));
        require(list.getModFileById("neoforge") == file.getModFileInfo(), "Genuine retained NeoForge ModFile identity");
        type("net.minecraft.SharedConstants").getMethod("tryDetectVersion").invoke(null);
        type("net.minecraft.server.Bootstrap").getMethod("bootStrap").invoke(null);
        // Only the pinned primary authority selects the game class loader.
        // Defining it does not initialize Minecraft or invoke a client tick.
        Class.forName("net.neoforged.neoforge.client.ClientHooks", false, loader);
        Files.createDirectories(instance.resolve("kubejs/data")); Files.createDirectories(instance.resolve("kubejs/assets"));
        Class<?> owner = type("net.neoforged.neoforge.common.NeoForgeConfig");
        ConfigTracker tracker = ConfigTracker.INSTANCE;
        common = tracker.registerConfig(ModConfig.Type.COMMON, (ModConfigSpec) field(owner, "commonSpec").get(null), container, "neoforge-common.toml");
        client = tracker.registerConfig(ModConfig.Type.CLIENT, (ModConfigSpec) field(owner, "clientSpec").get(null), container, "neoforge-client.toml");
        serverConfig = tracker.registerConfig(ModConfig.Type.SERVER, (ModConfigSpec) field(owner, "serverSpec").get(null), container, "neoforge-server.toml");
        tracker.loadConfigs(ModConfig.Type.COMMON, instance.resolve("config"));
        tracker.loadConfigs(ModConfig.Type.CLIENT, instance.resolve("config"));
        require(((ModConfigSpec) common.getSpec()).isLoaded() && ((ModConfigSpec) client.getSpec()).isLoaded(), "Original COMMON and CLIENT specs accepted");
        require(common.getFullPath().equals(root.resolve("config-work/neoforge-common.toml")), "Narrow COMMON route consumes its private working file");
        require(client.getFullPath().equals(root.resolve("selected-config-work/0000.toml")), "General CLIENT route consumes its selected private working file");
        Class<?> lifecycle = type("net.neoforged.neoforge.server.ServerLifecycleHooks");
        currentServer = field(lifecycle, "currentServer"); previousServer = currentServer.get(null);
        Class<?> world = bootstrapType("WorldBridge");
        bridge = field(world, "active").get(null); require(bridge != null, "Production world agent is active");
        worldState = field(world, "state").get(bridge);
        Object resources = field(world, "resources").get(bridge);
        resourceState = field(resources.getClass(), "state").get(resources);
        observation = world.getDeclaredMethod("observation", long.class);
        publish = world.getDeclaredMethod("publishObservation", bootstrapType("WorldState$Snapshot"), long.class, boolean.class);
        require(observation.trySetAccessible() && publish.trySetAccessible(), "Owned world-view/publish fixture seam");
        require(Boolean.TRUE.equals(worldDiagnostics().get("producerBound")), "Exact primary world producer selected this genuine game loader");
        Object bus = type("net.neoforged.neoforge.common.NeoForge").getField("EVENT_BUS").get(null);
        invoke(type("net.neoforged.bus.api.IEventBus").getMethod("start"), bus);
    }

    private static Object newServer() throws Exception {
        Class<?> type = type("net.minecraft.client.server.IntegratedServer");
        require("minecraft".equals(type.getModule().getName()) && type.getClassLoader() == loader, "Genuine IntegratedServer identity type");
        Class<?> unsafe = Class.forName("sun.misc.Unsafe");
        Object allocator = field(unsafe, "theUnsafe").get(null);
        Object value = unsafe.getMethod("allocateInstance", Class.class).invoke(allocator, type);
        currentServer.set(null, value); return value;
    }

    private static void loadServerConfig() {
        ConfigTracker.INSTANCE.loadConfigs(ModConfig.Type.SERVER, instance.resolve("config"),
                instance.resolve("saves/m1-controlled/serverconfig"));
        require(((ModConfigSpec) serverConfig.getSpec()).isLoaded(), "Genuine serverSpec accepted for the current controlled server identity");
    }

    private static Loaded load(String marker) throws Throwable {
        Class<?> stage = kube("GeneratedDataStage");
        Object pack = kube("VirtualDataPack").getConstructor(stage, Supplier.class)
                .newInstance(stage.getField("AFTER_MODS").get(null), (Supplier<Object>) () -> null);
        AtomicInteger calls = new AtomicInteger();
        byte[] bytes = ("say M1_" + marker + "_" + slot + "\n").getBytes(StandardCharsets.UTF_8);
        add(pack, () -> { calls.incrementAndGet(); return bytes.clone(); });
        Object manager = managerType().getConstructor(type("net.minecraft.server.packs.PackType"), List.class)
                .newInstance(type("net.minecraft.server.packs.PackType").getField("SERVER_DATA").get(null), List.of(pack));
        Object scripts = construct("dev.latvian.mods.kubejs.server.ServerScriptManager");
        invoke(scripts.getClass().getMethod("reloadAndCapture"), scripts);
        Class<?> layer = type("net.minecraft.server.RegistryLayer"), layered = type("net.minecraft.core.LayeredRegistryAccess");
        Object registries = layer.getMethod("createRegistryAccess").invoke(null);
        registries = layered.getMethod("replaceFrom", Object.class, List.class)
                .invoke(registries, layer.getField("STATIC").get(null), List.of(constructorRegistries()));
        Class<?> resourcesType = type("net.minecraft.server.ReloadableServerResources");
        ExecutorService preparation = Executors.newSingleThreadExecutor(), application = Executors.newSingleThreadExecutor();
        Object resources;
        List<String> commands;
        try {
            CompletableFuture<?> future = (CompletableFuture<?>) invoke(resourcesType.getMethod("loadResources",
                    type("net.minecraft.server.packs.resources.ResourceManager"), layered,
                    type("net.minecraft.world.flag.FeatureFlagSet"), type("net.minecraft.commands.Commands$CommandSelection"),
                    int.class, Executor.class, Executor.class), null, manager, registries,
                    type("net.minecraft.world.flag.FeatureFlags").getField("DEFAULT_FLAGS").get(null),
                    type("net.minecraft.commands.Commands$CommandSelection").getField("INTEGRATED").get(null),
                    2, preparation, application);
            resources = future.get(60, TimeUnit.SECONDS);
            require(resourcesType.getMethod("kjs$getServerScriptManager").invoke(resources) == scripts, "Original load attaches the same captured server script manager");
            Object library = resourcesType.getMethod("getFunctionLibrary").invoke(resources);
            Object function = ((Optional<?>) library.getClass().getMethod("getFunction", type("net.minecraft.resources.ResourceLocation"))
                    .invoke(library, id("blockharbor_m1:probe"))).orElseThrow();
            require(function.getClass().getName().equals("net.minecraft.commands.functions.PlainTextFunction"), "Actual Minecraft semantic function consumer");
            commands = ((List<?>) function.getClass().getMethod("entries").invoke(function)).stream().map(Object::toString).toList();
            require(commands.equals(new String(bytes, StandardCharsets.UTF_8).lines().toList()), "Original function compiler consumed the exact phase bytes");
            long expected = ++loads, deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(30);
            for (;;) {
                Map<?, ?> diagnostics = worldDiagnostics();
                if (Long.valueOf(expected).equals(diagnostics.get("successfulLoads"))) {
                    require(Long.valueOf(0).equals(diagnostics.get("failedLoads")) && Long.valueOf(0).equals(diagnostics.get("cancelledLoads")), "Only genuine successful resource completions");
                    Map<?, ?> receipt = (Map<?, ?>) diagnostics.get("lastSuccessfulLoadEffectiveResources");
                    require("observed".equals(receipt.get("status")) && Integer.valueOf(1).equals(receipt.get("resourceCount"))
                            && Integer.valueOf(1).equals(receipt.get("stackCount")) && Integer.valueOf(1).equals(receipt.get("providerCount"))
                            && Integer.valueOf(0).equals(receipt.get("unknownProviders")), "Actual load callback sealed the complete one-resource catalog");
                    break;
                }
                require(System.nanoTime() < deadline, "Original resource-load callback deadline"); Thread.sleep(5);
            }
            require(calls.get() == 1, "Automatic capture never replays the original dynamic supplier");
        } finally {
            preparation.shutdownNow(); application.shutdownNow();
            require(preparation.awaitTermination(10, TimeUnit.SECONDS) && application.awaitTermination(10, TimeUnit.SECONDS), "Owned reload executors terminated");
        }
        Object bundle = type("net.minecraft.server.MinecraftServer$ReloadableResources")
                .getConstructor(type("net.minecraft.server.packs.resources.CloseableResourceManager"), resourcesType)
                .newInstance(manager, resources);
        Loaded value = new Loaded(pack, manager, resources, bundle, scripts, calls, bytes, commands);
        retained.add(value); return value;
    }

    private static Loaded reload(String marker) throws Throwable {
        Object token = invoke(resourceState.getClass().getMethod("begin", Object.class), resourceState, server);
        publishNow(true);
        Loaded value = load(marker);
        Class<?> tokenType = bootstrapType("ResourceState$Token");
        CompletableFuture<Void> outer = CompletableFuture.completedFuture(null);
        invoke(resourceState.getClass().getMethod("future", tokenType, CompletableFuture.class), resourceState, token, outer);
        invoke(resourceState.getClass().getMethod("applying", tokenType), resourceState, token);
        invoke(resourceState.getClass().getMethod("applied", tokenType, Object.class, Object.class, Object.class, long.class),
                resourceState, token, value.bundle(), value.manager(), value.resources(), System.nanoTime());
        invoke(resourceState.getClass().getMethod("returned", tokenType, Object.class), resourceState, token, outer);
        invoke(resourceState.getClass().getMethod("completed", tokenType, Throwable.class), resourceState, token, null);
        return value;
    }

    private static void openWorld(Loaded value) throws Throwable {
        invoke(resourceState.getClass().getMethod("started", Object.class, Object.class, Object.class, Object.class, long.class),
                resourceState, server, value.bundle(), value.manager(), value.resources(), System.nanoTime());
        Object level = new Object(), player = new Object(), listener = new Object(), connection = new Object();
        invoke(worldState.getClass().getMethod("login", Object.class), worldState, connection);
        Class<?> viewType = bootstrapType("WorldState$View");
        Object view = viewType.getConstructor(boolean.class, Object.class, Object.class, Object.class,
                Object.class, Object.class, Object.class, Object.class, boolean.class, boolean.class)
                .newInstance(false, level, player, level, listener, listener, connection, server, true, true);
        invoke(worldState.getClass().getMethod("observe", viewType), worldState, view);
    }

    private static void closeWorld(Loaded current) throws Throwable {
        invoke(worldState.getClass().getMethod("logout"), worldState);
        publishNow(true);
        invoke(resourceState.getClass().getMethod("stopped", Object.class), resourceState, server);
        ConfigTracker.INSTANCE.unloadConfigs(ModConfig.Type.SERVER);
        currentServer.set(null, null);
        invoke(managerType().getMethod("close"), current.manager());
    }

    private static void checkpoint(int index, Loaded loaded, String expectedWorld, String expectedEffective) throws Throwable {
        String phase = PHASES.get(index - 1);
        Object value;
        long snapshotDeadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(20);
        do {
            value = publishNow(true);
            if (value != null) break;
            require(System.nanoTime() < snapshotDeadline, "Genuine config lock must release within the fixture deadline");
            Thread.sleep(5);
        } while (true);
        String state = (String) accessor(value, "state");
        Object resources = accessor(value, "appliedResources"), effective = accessor(resources, "effectiveResources");
        String applied = (String) accessor(resources, "status"), effectiveStatus = (String) accessor(effective, "status");
        String serverStatus = (String) accessor(accessor(value, "serverConfig"), "status");
        require(state.equals(expectedWorld) && effectiveStatus.equals(expectedEffective), "Exact world/effective phase outcome: " + phase);
        require(applied.equals(expectedWorld.equals("open") ? "applied" : "unavailable"), "Applied status remains explicit through manager revocation/close");
        require(serverStatus.equals(expectedWorld.equals("open") ? "observed" : "unavailable"), "Genuine SERVER acceptance follows current world binding");
        require(loaded.calls().get() == 1, "No observation-side supplier replay at phase " + phase);
        Map<String, Object> metadata = row("schema", 1, "index", index, "phase", phase, "pid", ProcessHandle.current().pid(),
                "worldSessionId", accessor(value, "worldSessionId"), "appliedGeneration", accessor(resources, "generation"),
                "worldState", state, "appliedStatus", applied, "effectiveStatus", effectiveStatus, "serverConfigStatus", serverStatus,
                "functionCommands", loaded.commands(), "sourceSha256", HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(loaded.bytes())),
                "supplierCalls", loaded.calls().get(), "successfulLoads", loads, "scope", SCOPE);
        phases.add(metadata); write(root.resolve("m1-phase.json"), metadata);
        Path acknowledgement = root.resolve("m1-ack-" + index + ".json");
        Path pause = root.resolve("m1-pause-heartbeat");
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(ACK_TIMEOUT_SECONDS);
        while (!Files.exists(acknowledgement, LinkOption.NOFOLLOW_LINKS)) {
            require(System.nanoTime() < deadline, "Parent did not confirm production-reader phase: " + phase);
            // The parent can withhold only this controlled tick source to
            // exercise the real TTL. It never rewrites a production receipt;
            // independent script/config heartbeat threads continue normally.
            if (Files.exists(pause, LinkOption.NOFOLLOW_LINKS))
                require(Files.isRegularFile(pause, LinkOption.NOFOLLOW_LINKS) && Files.size(pause) <= 64,
                        "Bounded owned heartbeat-pause marker");
            else publishNow(false);
            Thread.sleep(100);
        }
        require(Files.isRegularFile(acknowledgement, LinkOption.NOFOLLOW_LINKS) && Files.size(acknowledgement) <= 1024,
                "Bounded owned acknowledgement file");
        JsonObject ack = JsonParser.parseString(Files.readString(acknowledgement, StandardCharsets.UTF_8)).getAsJsonObject();
        require(ack.keySet().equals(Set.of("schema", "index", "phase")) && ack.get("schema").getAsInt() == 1
                && ack.get("index").getAsInt() == index && ack.get("phase").getAsString().equals(phase), "Exact phase acknowledgement");
    }

    private static Object publishNow(boolean force) throws Throwable {
        long now = System.nanoTime();
        synchronized (bridge) {
            Object value = invoke(observation, bridge, now);
            invoke(publish, bridge, value, now, force); return value;
        }
    }

    private static Object constructorRegistries() throws Exception {
        Class<?> registry = type("net.minecraft.core.Registry"), key = type("net.minecraft.resources.ResourceKey");
        Map<Object, Object> values = new LinkedHashMap<>();
        for (Object value : (Iterable<?>) type("net.minecraft.core.registries.BuiltInRegistries").getField("REGISTRY").get(null))
            values.put(registry.getMethod("key").invoke(value), value);
        Set<Object> reloaded = new java.util.HashSet<>();
        Class<?> loot = type("net.minecraft.world.level.storage.loot.LootDataType");
        try (var types = (java.util.stream.Stream<?>) loot.getMethod("values").invoke(null)) {
            for (Object value : types.toList()) reloaded.add(loot.getMethod("registryKey").invoke(value));
        }
        Class<?> lifecycle = type("com.mojang.serialization.Lifecycle");
        Object stable = lifecycle.getMethod("stable").invoke(null);
        var empty = type("net.minecraft.core.MappedRegistry").getConstructor(key, lifecycle);
        for (Field field : type("net.minecraft.core.registries.Registries").getFields()) {
            if (field.getType() == key && java.lang.reflect.Modifier.isStatic(field.getModifiers())) {
                Object registryKey = field.get(null);
                if (!values.containsKey(registryKey) && !reloaded.contains(registryKey)) values.put(registryKey, empty.newInstance(registryKey, stable));
            }
        }
        Object access = type("net.minecraft.core.RegistryAccess$ImmutableRegistryAccess").getConstructor(Map.class).newInstance(values);
        return type("net.minecraft.core.RegistryAccess").getMethod("freeze").invoke(access);
    }

    private static void add(Object pack, Supplier<byte[]> supplier) throws Throwable {
        Object generated = kube("GeneratedData").getConstructor(type("net.minecraft.resources.ResourceLocation"), Supplier.class).newInstance(id(KEY), supplier);
        invoke(kube("VirtualResourcePack").getMethod("add", kube("GeneratedData")), pack, generated);
    }
    private static Object construct(String name) throws Exception {
        Class<?> actual = type(name);
        require("kubejs".equals(actual.getModule().getName()) && actual.getClassLoader() == loader, "Original KubeJS manager origin");
        var constructor = actual.getDeclaredConstructor(); require(constructor.trySetAccessible(), "Original script manager constructor");
        return constructor.newInstance();
    }
    private static Object id(String name) throws Exception { return type("net.minecraft.resources.ResourceLocation").getMethod("parse", String.class).invoke(null, name); }
    private static Class<?> managerType() throws Exception { return type("net.minecraft.server.packs.resources.MultiPackResourceManager"); }
    private static Class<?> kube(String name) throws Exception { return type("dev.latvian.mods.kubejs.script.data." + name); }
    private static Class<?> type(String name) throws ClassNotFoundException { return Class.forName(name, true, loader); }
    private static Class<?> bootstrapType(String name) throws ClassNotFoundException { return Class.forName("blockharbor.execution.world.bridge." + name, false, null); }
    private static Object accessor(Object value, String name) throws Throwable { return invoke(value.getClass().getMethod(name), value); }
    private static Field field(Class<?> owner, String name) throws Exception {
        Field field = owner.getDeclaredField(name); require(field.trySetAccessible(), "Owned fixture reflection: " + name); return field;
    }
    private static Object invoke(Method method, Object owner, Object... args) throws Throwable {
        try { return method.invoke(owner, args); } catch (InvocationTargetException error) { throw error.getCause(); }
    }
    private static Map<?, ?> worldDiagnostics() throws Throwable { return (Map<?, ?>) invoke(bootstrapType("WorldBridge").getMethod("diagnostics"), null); }
    private static Map<String, Object> diagnostics() throws Throwable {
        Map<?, ?> world = worldDiagnostics();
        Map<?, ?> scripts = (Map<?, ?>) invoke(Class.forName("blockharbor.execution.script.bridge.ScriptBridge", false, null).getMethod("diagnostics"), null);
        require(Boolean.FALSE.equals(world.get("disabled")) && Boolean.TRUE.equals(world.get("resourcesEnabled"))
                && Boolean.TRUE.equals(world.get("effectiveResourcesEnabled")) && Boolean.TRUE.equals(world.get("dynamicResourcesEnabled")), "All production world/resource authorities remain enabled");
        require(Boolean.FALSE.equals(scripts.get("disabled")), "Actual script authority remains enabled");
        return row("world", world, "scripts", scripts);
    }
    private static void write(Path path, Map<String, Object> value) throws Exception {
        Path temporary = path.resolveSibling(path.getFileName() + ".tmp");
        Files.writeString(temporary, JSON.toJson(value) + "\n", StandardCharsets.UTF_8);
        Files.move(temporary, path, StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
    }
    private static Map<String, Object> row(Object... pairs) {
        Map<String, Object> value = new LinkedHashMap<>();
        for (int index = 0; index < pairs.length; index += 2) value.put((String) pairs[index], pairs[index + 1]);
        return value;
    }
    private static void require(boolean condition, String reason) { if (!condition) throw new AssertionError(reason); }

    /** Genuine upstream readers; only their collection pipeline is fixture-owned. */
    private static final class Pipeline implements IDiscoveryPipeline {
        private final Path mods;
        private final List<IModFile> files = new ArrayList<>();
        private final JarModsDotTomlModFileReader ordinary = new JarModsDotTomlModFileReader();
        private final NestedLibraryModReader nested = new NestedLibraryModReader();
        Pipeline(Path mods) { this.mods = mods; }
        @Override public Optional<IModFile> addPath(List<Path> paths, ModFileDiscoveryAttributes attributes, IncompatibleFileReporting reporting) {
            require(paths.size() == 1 && paths.getFirst().toAbsolutePath().normalize().getParent().equals(mods), "Actual ordinary discovery stays in private inputs");
            return addJarContent(JarContents.of(paths), attributes, reporting);
        }
        @Override public Optional<IModFile> addJarContent(JarContents contents, ModFileDiscoveryAttributes attributes, IncompatibleFileReporting reporting) {
            IModFile value = readModFile(contents, attributes);
            if (value == null) return Optional.empty();
            addModFile(value); return Optional.of(value);
        }
        @Override public IModFile readModFile(JarContents contents, ModFileDiscoveryAttributes attributes) {
            IModFile value = ordinary.read(contents, attributes); return value == null ? nested.read(contents, attributes) : value;
        }
        @Override public boolean addModFile(IModFile value) {
            require(value.getClass() == ModFile.class, "Discovery retained actual FML ModFile objects"); files.add(value); return true;
        }
        @Override public void addIssue(ModLoadingIssue issue) { throw new IllegalStateException("Original discovery issue: " + issue); }
    }
}
