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
import java.util.concurrent.locks.ReentrantLock;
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
        AtomicInteger manualReloading = new AtomicInteger();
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
        ReentrantLock shared = (ReentrantLock) configLock.get(config);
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
        Callable<Object> readSnapshot = () -> snapshot.invoke(observer, binding);
        Class<?> loadedType = Class.forName("net.neoforged.fml.config.LoadedConfig", false, config.getClass().getClassLoader());
        Method setConfig = config.getClass().getDeclaredMethod("setConfig", loadedType, Function.class);
        setConfig.setAccessible(true);
        Method delegate = config.getClass().getDeclaredMethod("blockharbor$setConfig$original", loadedType, Function.class);
        require(delegate.isSynthetic() && java.lang.reflect.Modifier.isPrivate(delegate.getModifiers()), "real FML wrapper verified");
        Function<ModConfig, ModConfigEvent> reload = accepted -> {
            manualReloading.incrementAndGet();
            return new ModConfigEvent.Reloading(accepted);
        };
        long firstGeneration, correctedGeneration, reloadGeneration, recoveredGeneration;
        Map<String, Object> snapshotWaitContract = snapshotWaitContract(), snapshotWait, manualAcceptanceLock;
        Map<String, Object> watcherQuiescence;
        try {
            tracker.loadConfigs(ModConfig.Type.SERVER, base, world);
            require(config.getFullPath().equals(ordinary) && config.getLoadedConfig().config().valueMap().equals(baseValues),
                    "absent world override uses actual base config");
            require(loading.get() == 1, "original loading event reached real bus");
            Map<String, Object> first = observed(readSnapshot, digest(baseValues), "initial-base-acceptance");
            firstGeneration = ((Number) first.get("generation")).longValue();
            require(!Files.exists(instance.resolve("config/neoforge-common.toml")), "SERVER route independent of COMMON file");
            tracker.unloadConfigs(ModConfig.Type.SERVER);
            drainWatcher(root);
            require(config.getLoadedConfig() == null && !spec.isLoaded() && unloading.get() == 1,
                    "original unload accepts null and fires event");
            unavailable(readSnapshot, "initial-unload");

            // Actual FML corrects wrong/missing values before successful spec
            // acceptance. This projection intentionally differs from raw bytes.
            Files.writeString(override, "removeErroringBlockEntities = true\nremoveErroringEntities = false\n"
                    + "fullBoundingBoxLadders = \"wrong-type\"\npermissionHandler = 123\n", StandardCharsets.UTF_8);
            tracker.loadConfigs(ModConfig.Type.SERVER, base, world);
            drainWatcher(root);
            Map<String, Object> corrected = values(true, false, false, "neoforge:default_handler", true);
            require(config.getFullPath().equals(override) && config.getLoadedConfig().config().valueMap().equals(corrected),
                    "existing world override and actual corrected accepted values");
            correctedGeneration = ((Number) observed(readSnapshot, digest(corrected), "corrected-world-override").get("generation")).longValue();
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
            // Keep the real watcher acceptance proof above. Later negative
            // phases require no intervening new acceptance, so remove only this
            // owned SERVER watch and drain its already scheduled callbacks.
            watcherQuiescence = quiesceServerWatcher(root, override, shared);
            int reloadsAtBoundary = reloading.get();
            require(reloadsAtBoundary > 0 && manualReloading.get() == 0, "genuine watcher reload precedes manual fixture phases");
            watcherQuiescence.put("actualWatcherReloadBeforeRemoval", true);
            watcherQuiescence.put("reloadEventsAtBoundary", reloadsAtBoundary);
            reloadGeneration = ((Number) observed(readSnapshot, digest(changed), "watcher-reload").get("generation")).longValue();
            require(reloadGeneration > correctedGeneration && Boolean.FALSE.equals(get.invoke(ladder)),
                    "accepted values do not claim worldRestart cached effects");

            Class<?> hooks = Class.forName("blockharbor.execution.world.bridge.ServerConfigHooks", false, null);
            Object spoof = hooks.getMethod("enter", Object.class).invoke(null, config);
            require(spoof == null, "direct callback cannot create acceptance token");
            require(((Number) observed(readSnapshot, digest(changed), "direct-callback-refused").get("generation")).longValue() == reloadGeneration,
                    "direct callback did not change valid proof");
            Map<String, Object> beforeContention = observed(readSnapshot, digest(changed), "before-shared-lock-contention");
            withSharedLock(shared, () -> { }, () -> { deferredSnapshot(observer, snapshot, binding); return null; });
            require(observed(readSnapshot, digest(changed), "after-shared-lock-contention").equals(beforeContention),
                    "unchanged SERVER acceptance resumes at the same generation after shared-lock release");
            snapshotWait = snapshotWaitAcrossSharedLock(shared, readSnapshot, digest(changed), beforeContention);
            RuntimeException failure = new RuntimeException("owned-SERVER-event-failure");
            Function<ModConfig, ModConfigEvent> fail = ignored -> { throw failure; };
            shared.lock();
            try {
                try {
                    setConfig.invoke(config, config.getLoadedConfig(), fail);
                    throw new AssertionError("Original event failure disappeared");
                } catch (InvocationTargetException expected) {
                    require(expected.getCause() == failure, "original same failure object preserved");
                }
                unavailable(readSnapshot, "failed-event");
            } finally { shared.unlock(); }
            manualAcceptanceLock = manualAcceptanceWithContender(shared, config, setConfig, reload, readSnapshot, digest(changed));
            recoveredGeneration = ((Number) manualAcceptanceLock.get("generation")).longValue();
            require(recoveredGeneration > reloadGeneration, "actual successful acceptance recovers after failure");
            unavailable(() -> snapshot.invoke(observer, wrong), "different-server");
            unavailable(readSnapshot, "old-server-after-switch");
            manualAcceptance(shared, config, setConfig, reload,
                    () -> observed(readSnapshot, digest(changed), "accepted-before-close"));
            withSharedLock(shared, () -> { }, () -> {
                unavailable(snapshot.invoke(observer, none), "closed-world-while-lock-busy");
                unavailable(snapshot.invoke(observer, binding), "closed-world-cannot-revive-while-lock-busy"); return null;
            });
            unavailable(readSnapshot, "reopened-without-new-acceptance");
            manualAcceptance(shared, config, setConfig, reload,
                    () -> observed(readSnapshot, digest(changed), "accepted-before-silent-mutation"));
            withSharedLock(shared, () -> config.getLoadedConfig().config().set("advertiseDedicatedServerToLan", true),
                    () -> { deferredSnapshot(observer, snapshot, binding); return null; });
            unavailable(readSnapshot, "silent-mutation");
            config.getLoadedConfig().config().set("advertiseDedicatedServerToLan", false);
            unavailable(readSnapshot, "silent-mutation-reverted");
            manualAcceptance(shared, config, setConfig, reload,
                    () -> observed(readSnapshot, digest(changed), "accepted-before-server-clear"));
            // Pinned handleServerStopped clears currentServer before unloading.
            // A previously queued real watcher may still accept another value;
            // it must not bind that acceptance back to the stopped server.
            current.set(null, null);
            manualAcceptance(shared, config, setConfig, reload,
                    () -> { unavailable(readSnapshot, "accepted-without-current-server"); return null; });
            Lock held = (Lock) configLock.get(config);
            held.lock();
            try {
                tracker.unloadConfigs(ModConfig.Type.SERVER);
                require(config.getLoadedConfig() == null && !spec.isLoaded() && unloading.get() == 2, "final unload preserved");
            } finally { held.unlock(); }
            drainWatcher(root);
            unavailable(readSnapshot, "final-unload");
            int manualEvents = manualReloading.get(), finalReloads = reloading.get();
            require(manualEvents == 5 && finalReloads == reloadsAtBoundary + manualEvents,
                    "only the five explicit manual Reloading events occur after SERVER watcher quiescence: boundary="
                            + reloadsAtBoundary + ", manual=" + manualEvents + ", total=" + finalReloads);
            watcherQuiescence.put("manualReloadEvents", manualEvents);
            watcherQuiescence.put("reloadEventsAfterManualPhases", finalReloads);
            watcherQuiescence.put("unexpectedReloadEvents", finalReloads - reloadsAtBoundary - manualEvents);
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
        result.put("snapshotWait", snapshotWait); result.put("snapshotWaitContract", snapshotWaitContract);
        result.put("manualAcceptanceLock", manualAcceptanceLock);
        result.put("watcherQuiescence", watcherQuiescence);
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

    private static <T> T manualAcceptance(ReentrantLock lock, ModConfig config, Method setConfig,
            Function<ModConfig, ModConfigEvent> event, Callable<T> assertion) throws Exception {
        // ConfigWatcher.run owns this same outer lock around loadConfig. The
        // original setConfig releases its inner hold before our returned hook.
        // Manual fixture transitions must retain the watcher ownership boundary
        // through both that hook and their first strict observation.
        lock.lock();
        try {
            require(lock.isHeldByCurrentThread(), "manual SERVER acceptance owns the genuine shared mod lock");
            Object loaded = config.getLoadedConfig();
            setConfig.invoke(config, loaded, event);
            return assertion.call();
        } finally { lock.unlock(); }
    }

    private static Map<String, Object> manualAcceptanceWithContender(ReentrantLock lock, ModConfig config,
            Method setConfig, Function<ModConfig, ModConfigEvent> reload, Callable<Object> capture, String expectedDigest) throws Exception {
        CountDownLatch observed = new CountDownLatch(1), acquired = new CountDownLatch(1), release = new CountDownLatch(1);
        AtomicInteger nonNullSamples = new AtomicInteger();
        AtomicReference<Throwable> failure = new AtomicReference<>();
        String phase = "recovered-after-event-failure-with-queued-lock-contender";
        Thread contender = new Thread(() -> {
            lock.lock();
            try {
                require(observed.getCount() == 0, "contender cannot acquire before strict observation at " + phase);
                acquired.countDown();
                require(release.await(5, TimeUnit.SECONDS), "owned contender released at " + phase);
            } catch (Throwable error) { failure.set(error); acquired.countDown(); }
            finally { lock.unlock(); }
        }, "owned-SERVER-manual-acceptance-contender");
        contender.setDaemon(true);
        Function<ModConfig, ModConfigEvent> event = current -> {
            contender.start();
            try { await(() -> lock.hasQueuedThread(contender), "actual contender queued during acceptance at " + phase); }
            catch (Exception error) { throw new IllegalStateException("Cannot queue genuine lock contender at " + phase, error); }
            return reload.apply(current);
        };
        try {
            Map<String, Object> accepted = manualAcceptance(lock, config, setConfig, event, () -> {
                Map<String, Object> value = observed(() -> {
                    Object snapshot = capture.call();
                    if (snapshot != null) nonNullSamples.incrementAndGet();
                    return snapshot;
                }, expectedDigest, phase);
                require(lock.isHeldByCurrentThread() && lock.getHoldCount() == 1 && lock.hasQueuedThread(contender)
                        && acquired.getCount() == 1 && nonNullSamples.get() == 1,
                        "manual outer lock protects first strict snapshot from an actual queued contender at " + phase);
                observed.countDown();
                return value;
            });
            require(acquired.await(5, TimeUnit.SECONDS) && failure.get() == null,
                    "contender acquires only after the observed manual transition releases its lock at " + phase);
            return Map.of("currentLoadedFetchedUnderLock", true, "contenderQueuedDuringAcceptance", true,
                    "firstSnapshotUnderLock", true, "contenderAcquiredAfterObservation", true,
                    "nonNullSamples", nonNullSamples.get(), "generation", accepted.get("generation"));
        } finally {
            release.countDown(); contender.join(6000);
            require(!contender.isAlive() && failure.get() == null, "owned manual acceptance contender stopped at " + phase);
        }
    }

    private static Map<String, Object> snapshotWaitAcrossSharedLock(Lock lock, Callable<Object> capture,
            String expectedDigest, Map<String, Object> before) throws Exception {
        CountDownLatch deferred = new CountDownLatch(1), completed = new CountDownLatch(1);
        AtomicInteger nonNullSamples = new AtomicInteger();
        AtomicReference<Map<String, Object>> after = new AtomicReference<>();
        AtomicReference<Throwable> failure = new AtomicReference<>();
        String phase = "await-genuine-shared-lock-release";
        Thread reader = new Thread(() -> {
            try {
                after.set(observed(() -> {
                    Object value = capture.call();
                    if (value == null) deferred.countDown(); else nonNullSamples.incrementAndGet();
                    return value;
                }, expectedDigest, phase));
            } catch (Throwable error) { failure.set(error); }
            finally { completed.countDown(); }
        }, "owned-SERVER-deferred-snapshot-reader");
        reader.setDaemon(true);
        try {
            // Hold the real shared FML lock until the helper has actually seen
            // its null deferral. No sleep or watcher scheduling assumption.
            lock.lock();
            try {
                reader.start();
                require(deferred.await(5, TimeUnit.SECONDS) && failure.get() == null,
                        "snapshot helper observed actual shared-lock deferral at " + phase);
                require(completed.getCount() == 1 && nonNullSamples.get() == 0,
                        "snapshot helper cannot complete before shared-lock release at " + phase);
            } finally { lock.unlock(); }
            require(completed.await(5, TimeUnit.SECONDS), "snapshot helper completed after shared-lock release at " + phase);
            if (failure.get() != null) throw new AssertionError("snapshot helper failed at " + phase, failure.get());
            require(before.equals(after.get()) && nonNullSamples.get() == 1,
                    "first non-null snapshot preserves accepted digest and generation at " + phase);
            return Map.of("lockHeldNullObserved", true, "completedBeforeRelease", false,
                    "nonNullSamples", nonNullSamples.get(), "generationBefore", before.get("generation"),
                    "generationAfter", after.get().get("generation"));
        } finally {
            if (reader.isAlive()) reader.interrupt();
            reader.join(6000);
            require(!reader.isAlive(), "owned snapshot helper reader stopped at " + phase);
        }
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
    /** A null is only a busy-lock deferral; every non-null state is final for this assertion. */
    private static Object awaitSnapshot(Callable<Object> capture, String phase) throws Exception {
        return awaitSnapshot(capture, phase, TimeUnit.SECONDS.toNanos(20));
    }
    private static Object awaitSnapshot(Callable<Object> capture, String phase, long timeoutNanos) throws Exception {
        long deadline = System.nanoTime() + timeoutNanos;
        while (true) {
            Object value;
            try { value = capture.call(); }
            catch (Exception error) { throw new AssertionError("SERVER snapshot capture failed at " + phase, error); }
            if (value != null) return value;
            require(System.nanoTime() < deadline, "SERVER snapshot remained deferred at " + phase);
            Thread.sleep(25);
        }
    }
    private static Map<String, Object> observed(Callable<Object> capture, String expected, String phase) throws Exception {
        Object snapshot = awaitSnapshot(capture, phase);
        String status = (String) snapshot.getClass().getMethod("status").invoke(snapshot);
        Object generation = snapshot.getClass().getMethod("generation").invoke(snapshot);
        String digest = (String) snapshot.getClass().getMethod("digest").invoke(snapshot);
        require(status.equals("observed") && generation instanceof Long number && number > 0 && expected.equals(digest),
                "production accepted SERVER values digest and generation at " + phase + ": " + snapshot);
        return Map.of("status", status, "generation", generation, "digest", digest);
    }
    private static void unavailable(Callable<Object> capture, String phase) throws Exception {
        unavailable(awaitSnapshot(capture, phase), phase);
    }
    private static void unavailable(Object snapshot, String phase) throws Exception {
        require(snapshot != null && snapshot.getClass().getMethod("status").invoke(snapshot).equals("unavailable")
                && snapshot.getClass().getMethod("generation").invoke(snapshot) == null
                && snapshot.getClass().getMethod("digest").invoke(snapshot) == null,
                "SERVER proof unavailable at " + phase + ": " + snapshot);
    }
    private static Map<String, Object> snapshotWaitContract() throws Exception {
        var constructor = Class.forName("blockharbor.execution.world.bridge.ServerConfigState$Snapshot", false, null)
                .getConstructor(String.class, Long.class, String.class);
        String digest = "a".repeat(64);
        Object valid = constructor.newInstance("observed", 1L, digest);
        Object unavailable = constructor.newInstance("unavailable", null, null);
        AtomicInteger deferred = new AtomicInteger();
        Map<String, Object> result = observed(() -> deferred.incrementAndGet() <= 2 ? null : valid,
                digest, "helper-null-deferral");
        require(deferred.get() == 3 && result.get("generation").equals(1L), "helper retries only the two null samples");
        Map<String, Object> evidence = new LinkedHashMap<>();
        evidence.put("nullSamplesBeforeResult", deferred.get() - 1);
        for (var entry : Map.of("unavailableAttempts", unavailable,
                "digestMismatchAttempts", constructor.newInstance("observed", 1L, "b".repeat(64))).entrySet()) {
            AtomicInteger samples = new AtomicInteger();
            String phase = "helper-first-non-null-" + entry.getKey();
            evidence.put(entry.getKey(), rejectedFirstSample(() -> observed(
                    () -> samples.incrementAndGet() == 1 ? entry.getValue() : valid, digest, phase), samples, phase));
        }
        AtomicInteger generation = new AtomicInteger();
        Object differentGeneration = constructor.newInstance("observed", 2L, digest);
        String generationPhase = "helper-first-non-null-generation-mismatch";
        evidence.put("generationMismatchAttempts", rejectedFirstSample(() -> {
            Map<String, Object> value = observed(() -> generation.incrementAndGet() == 1 ? differentGeneration : valid,
                    digest, generationPhase);
            require(value.get("generation").equals(1L), "same accepted generation required at " + generationPhase);
            return null;
        }, generation, generationPhase));
        AtomicInteger unexpected = new AtomicInteger();
        String unexpectedPhase = "helper-unavailable-rejects-observed";
        evidence.put("unexpectedObservedAttempts", rejectedFirstSample(() -> {
            unavailable(() -> unexpected.incrementAndGet() == 1 ? valid : unavailable, unexpectedPhase); return null;
        }, unexpected, unexpectedPhase));
        AtomicInteger timeout = new AtomicInteger();
        String timeoutPhase = "helper-null-timeout";
        evidence.put("nullTimeoutAttempts", rejectedFirstSample(() -> awaitSnapshot(
                () -> { timeout.incrementAndGet(); return null; }, timeoutPhase, 0), timeout, timeoutPhase));
        evidence.put("failurePhasePreserved", true);
        return evidence;
    }
    private static int rejectedFirstSample(Callable<?> assertion, AtomicInteger samples, String phase) throws Exception {
        try { assertion.call(); }
        catch (AssertionError expected) {
            require(samples.get() == 1 && expected.getMessage().contains(phase),
                    "helper rejects the first non-null mismatch or bounded null timeout with phase " + phase);
            return samples.get();
        }
        throw new AssertionError("helper accepted or retried a terminal mismatch at " + phase);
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
    private static Map<String, Object> quiesceServerWatcher(Path root, Path serverFile, ReentrantLock lock) throws Exception {
        require(!lock.isHeldByCurrentThread(), "SERVER watcher quiescence waits outside the shared mod lock");
        FileWatcher watcher = FileWatcher.defaultInstance();
        // This parent has never been watched. Creating its file before watch
        // registration prevents an earlier creation event from faking a drain.
        Path directory = Files.createTempDirectory(root, "sw-");
        Path barrier = directory.resolve("done.txt");
        Files.writeString(barrier, "before-removal\n", StandardCharsets.US_ASCII);
        require(barrier.getFileSystem() == serverFile.getFileSystem(), "SERVER and barrier use the same filesystem watcher");
        CountDownLatch callback = new CountDownLatch(1);
        AtomicInteger callbacks = new AtomicInteger();
        AtomicReference<Throwable> failure = new AtomicReference<>();
        try {
            watcher.addWatchFuture(barrier, () -> {
                try {
                    require(Files.readString(barrier, StandardCharsets.US_ASCII).equals("after-removal\n"),
                            "real barrier callback reads the post-removal write");
                    callbacks.incrementAndGet();
                } catch (Throwable error) { failure.compareAndSet(null, error); }
                finally { callback.countDown(); }
            }).get(10, TimeUnit.SECONDS);
            watcher.removeWatchFuture(serverFile).get(10, TimeUnit.SECONDS);
            require(callback.getCount() == 1 && callbacks.get() == 0 && failure.get() == null,
                    "watch registration/removal alone cannot satisfy the actual callback barrier");
            // Pinned NightConfig has one scheduled executor per filesystem and
            // one debounce delay. This post-removal callback is ordered after
            // every earlier SERVER callback, including one already running.
            Files.writeString(barrier, "after-removal\n", StandardCharsets.US_ASCII);
            require(callback.await(10, TimeUnit.SECONDS) && callbacks.get() > 0 && failure.get() == null,
                    "actual post-removal callback drains scheduled SERVER reloads");
        } finally {
            watcher.removeWatchFuture(barrier).get(10, TimeUnit.SECONDS);
        }
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("scope", "owned-server-watch-after-genuine-reload");
        result.put("barrierCallbacksBeforeWrite", 0);
        for (String key : java.util.List.of("freshBarrierDirectory", "sameFileSystem", "serverWatchRemovedBeforeBarrierWrite",
                "actualBarrierCallbackCompleted", "barrierWatchRemoved", "waitedOutsideSharedModLock")) result.put(key, true);
        return result;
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
