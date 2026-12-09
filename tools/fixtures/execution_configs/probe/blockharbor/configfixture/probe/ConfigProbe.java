package blockharbor.configfixture.probe;

import com.google.gson.Gson;
import com.electronwill.nightconfig.core.file.FileWatcher;
import cpw.mods.jarhandling.JarContents;
import java.lang.reflect.Proxy;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.ArrayList;
import java.util.function.BooleanSupplier;
import java.util.concurrent.TimeUnit;
import net.neoforged.bus.api.IEventBus;
import net.neoforged.fml.ModContainer;
import net.neoforged.fml.config.ConfigTracker;
import net.neoforged.fml.config.IConfigSpec;
import net.neoforged.fml.config.ModConfig;
import net.neoforged.fml.loading.FMLConfig;
import net.neoforged.fml.loading.FMLPaths;
import net.neoforged.fml.loading.VersionInfo;
import net.neoforged.fml.loading.targets.NeoForgeClientLaunchHandler;
import net.neoforged.fml.loading.moddiscovery.locators.PathBasedLocator;
import net.neoforged.fml.loading.moddiscovery.locators.ProductionClientProvider;
import net.neoforged.fml.loading.moddiscovery.readers.JarModsDotTomlModFileReader;
import net.neoforged.neoforge.common.ModConfigSpec;
import net.neoforged.neoforgespi.language.IModInfo;
import net.neoforged.neoforgespi.locating.IModFileCandidateLocator;
import net.neoforged.neoforgespi.locating.ModFileDiscoveryAttributes;

/** Actual pinned Common spec + FML/NightConfig read, save and watcher calls. */
public final class ConfigProbe {
    private ConfigProbe() { }

    @SuppressWarnings("deprecation") // Inspect the actual pinned NightConfig 3.8.3 view used by FML.
    public static void run(String[] args) throws Exception {
        Path control = Path.of(args[0]).toRealPath();
        Path game = Path.of(args[1]).toRealPath();
        Path working = Path.of(args[2]).toRealPath();
        Path receipt = working.getParent().getParent().resolve("config-route.receipt");
        FMLPaths.loadAbsolutePaths(game);
        FMLConfig.load();
        Class<?> owner = Class.forName("net.neoforged.neoforge.common.NeoForgeConfig", true,
                Thread.currentThread().getContextClassLoader());
        var commonField = owner.getDeclaredField("commonSpec");
        commonField.setAccessible(true);
        IConfigSpec spec = (IConfigSpec) commonField.get(null);
        // Exercise the real production handler's topology: the patched client
        // belongs to Minecraft, while NeoForge's consumer has one universal
        // input. Verify the actual FML reader assigns that input module neoforge.
        var locators = new ArrayList<IModFileCandidateLocator>();
        new NeoForgeClientLaunchHandler().collectAdditionalModFileLocators(
                new VersionInfo("21.1.267", "4.0.45", "1.21.1", "20240808.144430"), locators::add);
        var selectedLocators = locators.stream().filter(value -> value instanceof PathBasedLocator path
                && path.name().equals("neoforge")).map(value -> (PathBasedLocator) value).toList();
        if (selectedLocators.size() != 1 || selectedLocators.getFirst().paths().size() != 1
                || locators.stream().filter(value -> value instanceof ProductionClientProvider).count() != 1) {
            throw new AssertionError("Production NeoForge consumer topology changed");
        }
        Path productionConsumer = selectedLocators.getFirst().paths().getFirst().toRealPath();
        var actualMod = JarModsDotTomlModFileReader.createModFile(JarContents.of(productionConsumer), ModFileDiscoveryAttributes.DEFAULT);
        if (actualMod == null || !actualMod.getSecureJar().getPrimaryPath().toRealPath().equals(productionConsumer)
                || !actualMod.getSecureJar().name().equals("neoforge")) throw new AssertionError("Wrong actual consumer module metadata");
        var tracker = new ConfigTracker();
        ModConfig selected = tracker.registerConfig(ModConfig.Type.COMMON, spec, container("neoforge"), "neoforge-common.toml");
        var clientBuilder = new ModConfigSpec.Builder();
        clientBuilder.define("enabled", true);
        ModConfig client = tracker.registerConfig(ModConfig.Type.CLIENT, clientBuilder.build(), container("fixture"), "personal-client.toml");
        var serverBuilder = new ModConfigSpec.Builder();
        serverBuilder.define("enabled", true);
        ModConfig server = tracker.registerConfig(ModConfig.Type.SERVER, serverBuilder.build(), container("fixture"), "personal-server.toml");
        write(control.resolve("ready.json"), Map.of("registered", true, "receiptBeforeLoad", Files.exists(receipt)));
        await(() -> Files.isRegularFile(control.resolve("continue")), "No host continuation");
        tracker.loadConfigs(ModConfig.Type.COMMON, game.resolve("config"));
        if (!selected.getFullPath().equals(working) || !Files.isRegularFile(receipt)) throw new AssertionError("No actual private initial consumption");
        Map<String, Object> initial = new LinkedHashMap<>(selected.getLoadedConfig().config().valueMap());
        byte[] initialReceipt = Files.readAllBytes(receipt);
        tracker.loadConfigs(ModConfig.Type.CLIENT, game.resolve("config"));
        tracker.loadConfigs(ModConfig.Type.SERVER, game.resolve("config"), game.resolve("saves/world/serverconfig"));
        if (!client.getFullPath().equals(game.resolve("config/personal-client.toml"))
                || !server.getFullPath().equals(game.resolve("saves/world/serverconfig/personal-server.toml"))) {
            throw new AssertionError("Unselected config was rerouted");
        }
        // addWatch enqueues registration. An unrelated future on the same
        // filesystem drains that queue without replacing FML's own watcher.
        Path barrier = control.resolve("watch-barrier");
        Files.writeString(barrier, "owned queue barrier");
        FileWatcher.defaultInstance().addWatchFuture(barrier, () -> { }).get(10, TimeUnit.SECONDS);
        FileWatcher.defaultInstance().removeWatchFuture(barrier).get(10, TimeUnit.SECONDS);
        var accepted = selected.getLoadedConfig();
        accepted.config().set("splitPacketMaxSizeLimitMb", 512);
        accepted.save();
        await(() -> selected.getLoadedConfig() != accepted && number(selected, "splitPacketMaxSizeLimitMb") == 512,
                "Actual save did not trigger watcher reload");
        byte[] saved = Files.readAllBytes(working);
        String changed = Files.readString(working).replace("splitPacketMaxSizeLimitMb = 512", "splitPacketMaxSizeLimitMb = 768");
        if (changed.equals(new String(saved, StandardCharsets.UTF_8))) throw new AssertionError("Save did not write expected setting");
        Files.writeString(working, changed, StandardCharsets.UTF_8);
        await(() -> number(selected, "splitPacketMaxSizeLimitMb") == 768, "Actual watcher did not read edited private file");
        if (!java.util.Arrays.equals(initialReceipt, Files.readAllBytes(receipt))) throw new AssertionError("Initial receipt changed after reload");
        Map<String, Object> report = new LinkedHashMap<>();
        report.put("initialValues", initial);
        report.put("finalValues", new LinkedHashMap<>(selected.getLoadedConfig().config().valueMap()));
        report.put("loadedPath", selected.getFullPath().toString());
        report.put("clientPath", client.getFullPath().toString());
        report.put("serverPath", server.getFullPath().toString());
        report.put("game", FMLPaths.GAMEDIR.get().toString());
        report.put("config", FMLPaths.CONFIGDIR.get().toString());
        report.put("cwd", Path.of("").toAbsolutePath().toRealPath().toString());
        report.put("mods", FMLPaths.MODSDIR.get().toString());
        report.put("fmlModule", ConfigTracker.class.getModule().getName());
        report.put("fmlClassLoader", ConfigTracker.class.getClassLoader().getName());
        report.put("fmlOrigin", ConfigTracker.class.getProtectionDomain().getCodeSource().getLocation().toString());
        report.put("consumerModule", owner.getModule().getName());
        report.put("consumerOrigin", owner.getProtectionDomain().getCodeSource().getLocation().toString());
        report.put("productionConsumerPaths", java.util.List.of(productionConsumer.toString()));
        report.put("productionConsumerModule", actualMod.getSecureJar().name());
        report.put("productionMinecraftSeparate", true);
        report.put("specIdentity", selected.getSpec() == commonField.get(null));
        report.put("privateSave", true);
        report.put("actualWatcherReload", true);
        report.put("receiptStableAfterReload", true);
        report.put("receiptSha256", HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(initialReceipt)));
        report.put("javaHome", System.getProperty("java.home"));
        report.put("processCommand", ProcessHandle.current().info().command().orElseThrow());
        tracker.unloadConfigs(ModConfig.Type.COMMON);
        tracker.unloadConfigs(ModConfig.Type.CLIENT);
        tracker.unloadConfigs(ModConfig.Type.SERVER);
        write(control.resolve("result.json"), report);
    }

    private static ModContainer container(String id) {
        IModInfo info = (IModInfo) Proxy.newProxyInstance(IModInfo.class.getClassLoader(), new Class<?>[] {IModInfo.class},
                (proxy, method, args) -> {
                    if (method.getName().equals("getModId")) return id;
                    if (method.getName().equals("toString")) return "Owned " + id + " config fixture";
                    throw new UnsupportedOperationException("Unexpected fixture info method: " + method.getName());
                });
        return new ModContainer(info) {
            @Override public IEventBus getEventBus() { return null; }
        };
    }

    private static long number(ModConfig config, String key) { return ((Number) config.getLoadedConfig().config().get(key)).longValue(); }
    private static void await(BooleanSupplier condition, String error) throws Exception {
        long deadline = System.nanoTime() + 20_000_000_000L;
        while (!condition.getAsBoolean()) {
            if (System.nanoTime() > deadline) throw new AssertionError(error);
            Thread.sleep(25);
        }
    }
    private static void write(Path path, Object value) throws Exception { Files.writeString(path, new Gson().toJson(value), StandardCharsets.UTF_8); }
}
