package blockharbor.reload.probe;

import com.electronwill.nightconfig.core.file.FileWatcher;
import java.lang.reflect.Field;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.lang.reflect.Proxy;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.concurrent.Callable;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import java.util.concurrent.locks.Lock;
import java.util.function.BooleanSupplier;
import java.util.function.Function;
import net.neoforged.bus.api.BusBuilder;
import net.neoforged.bus.api.IEventBus;
import net.neoforged.fml.ModContainer;
import net.neoforged.fml.config.ConfigTracker;
import net.neoforged.fml.config.IConfigSpec;
import net.neoforged.fml.config.ModConfig;
import net.neoforged.fml.event.config.ModConfigEvent;
import net.neoforged.fml.loading.FMLConfig;
import net.neoforged.fml.loading.FMLPaths;
import net.neoforged.neoforge.common.ModConfigSpec;
import net.neoforged.neoforgespi.language.IModInfo;

/**
 * Genuine SERVER config consumer in the existing genuine game class layer.
 * A constructor-free IntegratedServer supplies controlled identity only. No
 * server thread, world, Minecraft main, or complete FML lifecycle is started.
 */
public final class ServerConfigProbe {
    private static final String A = "a".repeat(32), B = "b".repeat(32);
    private ServerConfigProbe() { }

    @SuppressWarnings("deprecation") // This exact FML version exposes its NightConfig valueMap.
    public static Map<String, Object> run(Path root, Path instance, ClassLoader loader) throws Exception {
        require("true".equals(System.getProperty("proof.official.at.loaded")), "full official AT loaded before GAME definitions");
        Class<?> levelResource = Class.forName("net.minecraft.world.level.storage.LevelResource", false, loader);
        require(java.lang.reflect.Modifier.isPublic(levelResource.getDeclaredConstructor(String.class).getModifiers()),
                "actual official AT makes LevelResource constructor public");
        FMLPaths.loadAbsolutePaths(instance);
        FMLConfig.load();
        Class<?> owner = Class.forName("net.neoforged.neoforge.common.NeoForgeConfig", true, loader);
        require("neoforge".equals(owner.getModule().getName()) && owner.getClassLoader() == loader, "genuine NeoForge owner");
        Field specField = owner.getDeclaredField("serverSpec"); specField.setAccessible(true);
        ModConfigSpec spec = (ModConfigSpec) specField.get(null);
        Class<?> lifecycle = Class.forName("net.neoforged.neoforge.server.ServerLifecycleHooks", true, loader);
        Field current = lifecycle.getDeclaredField("currentServer"); current.setAccessible(true);
        Object previous = current.get(null);
        Class<?> integrated = Class.forName("net.minecraft.client.server.IntegratedServer", false, loader);
        require("minecraft".equals(integrated.getModule().getName()) && integrated.getClassLoader() == loader,
                "genuine IntegratedServer identity type");
        Object server = allocate(integrated), another = allocate(integrated);
        require(server != another, "distinct owned server identities");
        current.set(null, server);
        ConfigTracker tracker = new ConfigTracker();
        AtomicInteger loading = new AtomicInteger(), reloading = new AtomicInteger(), unloading = new AtomicInteger();
        IEventBus bus = BusBuilder.builder().build();
        bus.addListener(ModConfigEvent.Loading.class, event -> loading.incrementAndGet());
        bus.addListener(ModConfigEvent.Reloading.class, event -> reloading.incrementAndGet());
        bus.addListener(ModConfigEvent.Unloading.class, event -> unloading.incrementAndGet());
        bus.start();
        ModConfig config = tracker.registerConfig(ModConfig.Type.SERVER, spec, container(bus), "neoforge-server.toml");
        require(config.getSpec() == specField.get(null), "exact official serverSpec identity");
        ModConfigSpec.Builder siblingBuilder = new ModConfigSpec.Builder(); siblingBuilder.define("ownedLock", true);
        ModConfig sibling = tracker.registerConfig(ModConfig.Type.COMMON, siblingBuilder.build(), container(bus), "owned-server-lock-common.toml");
        Field configLock = config.getClass().getDeclaredField("lock"); configLock.setAccessible(true);
        Lock shared = (Lock) configLock.get(config);
        require(configLock.get(sibling) == shared, "original FML shares the real mod lock across COMMON and SERVER");
        Path base = instance.resolve("config"), world = instance.resolve("saves/config-fixture/serverconfig");
        Files.createDirectories(base); Files.createDirectories(world);
        Path ordinary = base.resolve("neoforge-server.toml"), override = world.resolve("neoforge-server.toml");
        Map<String, Object> baseValues = values(false, false, false, "neoforge:default_handler", false);
        Files.writeString(ordinary, toml(baseValues), StandardCharsets.UTF_8);
        Object observer = observer();
        Class<?> bindingClass = Class.forName("blockharbor.execution.world.bridge.WorldState$Binding", false, null);
        Object binding = bindingClass.getConstructor(Object.class, String.class).newInstance(server, A);
        Object wrong = bindingClass.getConstructor(Object.class, String.class).newInstance(another, B);
        Object none = bindingClass.getConstructor(Object.class, String.class).newInstance(null, null);
        Method snapshot = observer.getClass().getMethod("snapshot", bindingClass);
        Class<?> loadedType = Class.forName("net.neoforged.fml.config.LoadedConfig", false, config.getClass().getClassLoader());
        Method setConfig = config.getClass().getDeclaredMethod("setConfig", loadedType, Function.class);
        setConfig.setAccessible(true);
        Method delegate = config.getClass().getDeclaredMethod("blockharbor$setConfig$original", loadedType, Function.class);
        require(delegate.isSynthetic() && java.lang.reflect.Modifier.isPrivate(delegate.getModifiers()), "real FML wrapper verified");
        Function<ModConfig, ModConfigEvent> reload = ModConfigEvent.Reloading::new;
        long firstGeneration, correctedGeneration, reloadGeneration, recoveredGeneration;
        try {
            tracker.loadConfigs(ModConfig.Type.SERVER, base, world);
            require(config.getFullPath().equals(ordinary) && config.getLoadedConfig().config().valueMap().equals(baseValues),
                    "absent world override uses actual base config");
            require(loading.get() == 1, "original loading event reached real bus");
            Map<String, Object> first = observed(snapshot.invoke(observer, binding), digest(baseValues));
            firstGeneration = ((Number) first.get("generation")).longValue();
            require(!Files.exists(instance.resolve("config/neoforge-common.toml")), "SERVER route independent of COMMON file");
            tracker.unloadConfigs(ModConfig.Type.SERVER);
            drainWatcher(root);
            require(config.getLoadedConfig() == null && !spec.isLoaded() && unloading.get() == 1,
                    "original unload accepts null and fires event");
            unavailable(snapshot.invoke(observer, binding), "initial-unload");

            // Actual FML corrects wrong/missing values before successful spec
            // acceptance. This projection intentionally differs from raw bytes.
            Files.writeString(override, "removeErroringBlockEntities = true\nremoveErroringEntities = false\n"
                    + "fullBoundingBoxLadders = \"wrong-type\"\npermissionHandler = 123\n", StandardCharsets.UTF_8);
            tracker.loadConfigs(ModConfig.Type.SERVER, base, world);
            drainWatcher(root);
            Map<String, Object> corrected = values(true, false, false, "neoforge:default_handler", true);
            require(config.getFullPath().equals(override) && config.getLoadedConfig().config().valueMap().equals(corrected),
                    "existing world override and actual corrected accepted values");
            correctedGeneration = ((Number) observed(snapshot.invoke(observer, binding), digest(corrected)).get("generation")).longValue();
            require(correctedGeneration > firstGeneration && loading.get() == 2, "unload/reload advances independent generation");
            Object serverValues = owner.getField("SERVER").get(null);
            Object ladder = serverValues.getClass().getField("fullBoundingBoxLadders").get(serverValues);
            Method get = ladder.getClass().getMethod("get");
            require(Boolean.FALSE.equals(get.invoke(ladder)), "worldRestart cache initially false");
            Object before = config.getLoadedConfig();
            Map<String, Object> changed = values(false, true, true, "fixture:custom_handler", false);
            Files.writeString(override, toml(changed), StandardCharsets.UTF_8);
            await(() -> config.getLoadedConfig() != before && reloading.get() > 0
                    && config.getLoadedConfig().config().valueMap().equals(changed), "actual watcher did not accept modified SERVER values");
            drainWatcher(root);
            reloadGeneration = ((Number) observed(snapshot.invoke(observer, binding), digest(changed)).get("generation")).longValue();
            require(reloadGeneration > correctedGeneration && Boolean.FALSE.equals(get.invoke(ladder)),
                    "accepted values do not claim worldRestart cached effects");

            Class<?> hooks = Class.forName("blockharbor.execution.world.bridge.ServerConfigHooks", false, null);
            Object spoof = hooks.getMethod("enter", Object.class).invoke(null, config);
            require(spoof == null, "direct callback cannot create acceptance token");
            require(((Number) observed(snapshot.invoke(observer, binding), digest(changed)).get("generation")).longValue() == reloadGeneration,
                    "direct callback did not change valid proof");
            Map<String, Object> beforeContention = observed(snapshot.invoke(observer, binding), digest(changed));
            withSharedLock(shared, () -> { }, () -> { deferredSnapshot(observer, snapshot, binding); return null; });
            require(observed(snapshot.invoke(observer, binding), digest(changed)).equals(beforeContention),
                    "unchanged SERVER acceptance resumes at the same generation after shared-lock release");
            RuntimeException failure = new RuntimeException("owned-SERVER-event-failure");
            Function<ModConfig, ModConfigEvent> fail = ignored -> { throw failure; };
            try {
                setConfig.invoke(config, config.getLoadedConfig(), fail);
                throw new AssertionError("Original event failure disappeared");
            } catch (InvocationTargetException expected) {
                require(expected.getCause() == failure, "original same failure object preserved");
            }
            unavailable(snapshot.invoke(observer, binding), "failed-event");
            setConfig.invoke(config, config.getLoadedConfig(), reload);
            recoveredGeneration = ((Number) observed(snapshot.invoke(observer, binding), digest(changed)).get("generation")).longValue();
            require(recoveredGeneration > reloadGeneration, "actual successful acceptance recovers after failure");
            unavailable(snapshot.invoke(observer, wrong), "different-server");
            unavailable(snapshot.invoke(observer, binding), "old-server-after-switch");
            setConfig.invoke(config, config.getLoadedConfig(), reload);
            observed(snapshot.invoke(observer, binding), digest(changed));
            withSharedLock(shared, () -> { }, () -> {
                unavailable(snapshot.invoke(observer, none), "closed-world-while-lock-busy");
                unavailable(snapshot.invoke(observer, binding), "closed-world-cannot-revive-while-lock-busy"); return null;
            });
            unavailable(snapshot.invoke(observer, binding), "reopened-without-new-acceptance");
            setConfig.invoke(config, config.getLoadedConfig(), reload);
            observed(snapshot.invoke(observer, binding), digest(changed));
            withSharedLock(shared, () -> config.getLoadedConfig().config().set("advertiseDedicatedServerToLan", true),
                    () -> { deferredSnapshot(observer, snapshot, binding); return null; });
            unavailable(snapshot.invoke(observer, binding), "silent-mutation");
            config.getLoadedConfig().config().set("advertiseDedicatedServerToLan", false);
            unavailable(snapshot.invoke(observer, binding), "silent-mutation-reverted");
            setConfig.invoke(config, config.getLoadedConfig(), reload);
            observed(snapshot.invoke(observer, binding), digest(changed));
            // Pinned handleServerStopped clears currentServer before unloading.
            // A previously queued real watcher may still accept another value;
            // it must not bind that acceptance back to the stopped server.
            current.set(null, null);
            setConfig.invoke(config, config.getLoadedConfig(), reload);
            unavailable(snapshot.invoke(observer, binding), "accepted-without-current-server");
            Lock held = (Lock) configLock.get(config);
            held.lock();
            try {
                tracker.unloadConfigs(ModConfig.Type.SERVER);
                require(config.getLoadedConfig() == null && !spec.isLoaded() && unloading.get() == 2, "final unload preserved");
            } finally { held.unlock(); }
            drainWatcher(root);
            unavailable(snapshot.invoke(observer, binding), "final-unload");
        } finally {
            if (config.getLoadedConfig() != null) tracker.unloadConfigs(ModConfig.Type.SERVER);
            current.set(null, previous);
        }
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("status", "passed"); result.put("policy", "neoforge-server-accepted-values-v1");
        result.put("settingCount", 5); result.put("fmlModule", config.getClass().getModule().getName());
        result.put("consumerModule", owner.getModule().getName()); result.put("serverIdentityClass", integrated.getName());
        result.put("baseDigest", digest(baseValues));
        result.put("correctedDigest", digest(values(true, false, false, "neoforge:default_handler", true)));
        result.put("reloadedDigest", digest(values(false, true, true, "fixture:custom_handler", false)));
        result.put("generations", java.util.List.of(firstGeneration, correctedGeneration, reloadGeneration, recoveredGeneration));
        for (String key : java.util.List.of("exactServerSpec", "actualFmlPathSelection", "existingWorldOverride", "actualDefaultCorrection",
                "actualWatcherReload", "originalLoadingReloadingUnloadingEvents", "sameOriginalExceptionPreserved", "directCallbackRefused",
                "wrongWorldRejected", "closedWorldCannotRevive", "silentMutationInvalidates", "independentFromCommon",
                "worldRestartEffectsNotClaimed", "controlledConstructorFreeIdentity", "manualWorldBinding",
                "officialAccessTransformersApplied", "levelResourceConstructorPublic", "clearedServerAcceptanceRefused",
                "genuineSharedModLock", "busySnapshotDeferred", "busyWorldHeartbeatUnchanged", "sameGenerationAfterLockRelease",
                "closureDuringContentionRevokes", "mutationDuringContentionInvalidates")) result.put(key, true);
        result.put("minecraftMainInvoked", false); result.put("worldOpened", false); result.put("serverThreadStarted", false);
        return result;
    }

    private static void withSharedLock(Lock lock, Runnable mutation, Callable<Void> reader) throws Exception {
        CountDownLatch acquired = new CountDownLatch(1), release = new CountDownLatch(1);
        AtomicReference<Throwable> failure = new AtomicReference<>();
        Thread holder = new Thread(() -> {
            lock.lock();
            try {
                mutation.run(); acquired.countDown();
                if (!release.await(5, TimeUnit.SECONDS)) throw new AssertionError("Owned shared-lock reader blocked until release");
            } catch (Throwable error) { failure.set(error); acquired.countDown(); }
            finally { lock.unlock(); }
        }, "owned-SERVER-shared-mod-lock");
        holder.setDaemon(true);
        holder.start();
        try {
            require(acquired.await(5, TimeUnit.SECONDS) && failure.get() == null, "genuine shared mod lock acquired by another thread");
            reader.call();
            require(holder.isAlive() && failure.get() == null && release.getCount() == 1,
                    "SERVER observation stayed nonblocking while another scope held the shared lock");
        } finally {
            release.countDown(); holder.join(6000);
            require(!holder.isAlive() && failure.get() == null, "owned shared mod lock released cleanly");
        }
    }

    private static void deferredSnapshot(Object observer, Method snapshot, Object binding) throws Exception {
        Class<?> bridgeType = Class.forName("blockharbor.execution.world.bridge.WorldBridge", false, null);
        Field active = bridgeType.getDeclaredField("active"); active.setAccessible(true); Object bridge = active.get(null);
        Field writerField = bridgeType.getDeclaredField("writer"); writerField.setAccessible(true); Object writer = writerField.get(bridge);
        Method sequence = writer.getClass().getMethod("sequence"); long before = (Long) sequence.invoke(writer);
        Field descriptorField = bridgeType.getDeclaredField("descriptor"); descriptorField.setAccessible(true);
        Object descriptor = descriptorField.get(bridge);
        Path report = (Path) descriptor.getClass().getMethod("report").invoke(descriptor);
        byte[] bytes = Files.readAllBytes(report); var modified = Files.getLastModifiedTime(report);
        Object deferred = snapshot.invoke(observer, binding);
        require(deferred == null, "busy genuine SERVER lock defers rather than publishing or invalidating");
        Class<?> state = Class.forName("blockharbor.execution.world.bridge.WorldState$Snapshot", false, null);
        Method publish = bridgeType.getDeclaredMethod("publishObservation", state, long.class, boolean.class); publish.setAccessible(true);
        publish.invoke(bridge, null, System.nanoTime(), true);
        require(before == (Long) sequence.invoke(writer) && java.util.Arrays.equals(bytes, Files.readAllBytes(report))
                && modified.equals(Files.getLastModifiedTime(report)), "deferred SERVER capture does not refresh the genuine world report");
    }

    private static ModContainer container(IEventBus bus) {
        IModInfo info = (IModInfo) Proxy.newProxyInstance(IModInfo.class.getClassLoader(), new Class<?>[] {IModInfo.class},
                (proxy, method, args) -> {
                    if (method.getName().equals("getModId")) return "neoforge";
                    if (method.getName().equals("toString")) return "Owned SERVER consumer container";
                    throw new UnsupportedOperationException("Unexpected owned mod-info access");
                });
        return new ModContainer(info) { @Override public IEventBus getEventBus() { return bus; } };
    }

    private static Object allocate(Class<?> type) throws Exception {
        Class<?> unsafe = Class.forName("sun.misc.Unsafe");
        Field field = unsafe.getDeclaredField("theUnsafe"); field.setAccessible(true);
        return unsafe.getMethod("allocateInstance", Class.class).invoke(field.get(null), type);
    }
    private static Object observer() throws Exception {
        Class<?> bridge = Class.forName("blockharbor.execution.world.bridge.WorldBridge", false, null);
        Method method = bridge.getDeclaredMethod("serverConfigObservation"); method.setAccessible(true);
        Object result = method.invoke(null);
        require(result != null, "production SERVER observer exists");
        return result;
    }
    private static Map<String, Object> observed(Object snapshot, String expected) throws Exception {
        String status = (String) snapshot.getClass().getMethod("status").invoke(snapshot);
        Object generation = snapshot.getClass().getMethod("generation").invoke(snapshot);
        String digest = (String) snapshot.getClass().getMethod("digest").invoke(snapshot);
        require(status.equals("observed") && generation instanceof Long number && number > 0 && expected.equals(digest),
                "production accepted SERVER values digest and generation");
        return Map.of("status", status, "generation", generation, "digest", digest);
    }
    private static void unavailable(Object snapshot, String phase) throws Exception {
        require(snapshot.getClass().getMethod("status").invoke(snapshot).equals("unavailable")
                && snapshot.getClass().getMethod("generation").invoke(snapshot) == null
                && snapshot.getClass().getMethod("digest").invoke(snapshot) == null,
                "SERVER proof unavailable at " + phase + ": " + snapshot);
    }
    private static Map<String, Object> values(boolean block, boolean entity, boolean ladder, String permission, boolean lan) {
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("removeErroringBlockEntities", block); result.put("removeErroringEntities", entity);
        result.put("fullBoundingBoxLadders", ladder); result.put("permissionHandler", permission);
        result.put("advertiseDedicatedServerToLan", lan); return result;
    }
    private static String toml(Map<String, Object> values) {
        StringBuilder text = new StringBuilder();
        values.forEach((key, value) -> text.append(key).append(" = ").append(value instanceof String ? '"' + value.toString() + '"' : value).append('\n'));
        return text.toString();
    }
    private static String digest(Map<String, Object> values) throws Exception {
        StringBuilder text = new StringBuilder("BlockHarborNeoForgeServerValues/1\n");
        values.forEach((key, value) -> text.append(key).append('=').append(value).append('\n'));
        return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(text.toString().getBytes(StandardCharsets.US_ASCII)));
    }
    private static void drainWatcher(Path root) throws Exception {
        Path barrier = root.resolve("server-config-watch-barrier"); Files.writeString(barrier, "owned watcher queue barrier");
        FileWatcher.defaultInstance().addWatchFuture(barrier, () -> { }).get(10, TimeUnit.SECONDS);
        FileWatcher.defaultInstance().removeWatchFuture(barrier).get(10, TimeUnit.SECONDS);
    }
    private static void await(BooleanSupplier condition, String reason) throws Exception {
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(20);
        while (!condition.getAsBoolean()) {
            require(System.nanoTime() < deadline, reason); Thread.sleep(25);
        }
    }
    private static void require(boolean value, String reason) { if (!value) throw new AssertionError(reason); }
}
