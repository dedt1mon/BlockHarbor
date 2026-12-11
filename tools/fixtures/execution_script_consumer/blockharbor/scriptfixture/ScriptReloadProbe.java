package blockharbor.scriptfixture;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import cpw.mods.modlauncher.api.ServiceRunner;
import java.lang.invoke.MethodHandles;
import java.lang.reflect.Method;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** Original stock managers under genuine ModLauncher, Sponge and NeoForge AT. */
public final class ScriptReloadProbe {
    private static ClassLoader loader;
    private static Path root, instance;
    private static final Gson JSON = new GsonBuilder().disableHtmlEscaping().create();
    private ScriptReloadProbe() { }
    public static ServiceRunner supplier() { return ScriptReloadProbe::run; }

    private static void run() throws Throwable {
        loader = Thread.currentThread().getContextClassLoader();
        require(loader.getClass().getName().equals("cpw.mods.modlauncher.TransformingClassLoader"), "Actual transforming loader");
        root = Path.of(System.getProperty("proof.root")).toRealPath();
        instance = Path.of(System.getProperty("proof.instance")).toRealPath();
        type("com.llamalad7.mixinextras.MixinExtrasBootstrap").getMethod("init").invoke(null);
        type("net.neoforged.fml.loading.FMLPaths").getMethod("loadAbsolutePaths", Path.class).invoke(null, instance);
        Class<?> fml = type("net.neoforged.fml.loading.FMLLoader"), dist = type("net.neoforged.api.distmarker.Dist");
        MethodHandles.privateLookupIn(fml, MethodHandles.lookup()).findStaticVarHandle(fml, "dist", dist)
                .set(dist.getField("CLIENT").get(null));
        type("net.neoforged.fml.loading.LoadingModList").getMethod("of", List.class, List.class, List.class, List.class, Map.class)
                .invoke(null, List.of(), List.of(), List.of(), List.of(), Map.of());
        Class<?> modList = type("net.neoforged.fml.ModList");
        Object mods = modList.getMethod("of", List.class, List.class).invoke(null, List.of(), List.of());
        Method loaded = modList.getDeclaredMethod("setLoadedMods", List.class);
        require(loaded.trySetAccessible(), "Original FML fixture list setter"); loaded.invoke(mods, List.of());
        type("net.minecraft.SharedConstants").getMethod("tryDetectVersion").invoke(null);
        type("net.minecraft.server.Bootstrap").getMethod("bootStrap").invoke(null);

        Class<?> managerType = type("dev.latvian.mods.kubejs.script.ScriptManager");
        Method reload = managerType.getMethod("reload");
        List<Object> managers = new ArrayList<>();
        for (String name : List.of("dev.latvian.mods.kubejs.StartupScriptManager", "dev.latvian.mods.kubejs.client.ClientScriptManager",
                "dev.latvian.mods.kubejs.server.ServerScriptManager")) {
            Class<?> concrete = type(name);
            require(concrete.getModule().getName().equals("kubejs") && concrete.getClassLoader() == loader, "Original KubeJS manager origin");
            var constructor = concrete.getDeclaredConstructor();
            require(constructor.trySetAccessible(), "Original manager constructor");
            Object manager = constructor.newInstance(); managers.add(manager); reload.invoke(manager);
        }
        Map<?, ?> first = receipt();
        Map<String, Object> output = new LinkedHashMap<>();
        output.put("first", first);
        if (!Boolean.getBoolean("proof.script.errors")) {
            for (String relative : Files.readAllLines(root.resolve("script-source-list.txt"), StandardCharsets.UTF_8)) {
                Files.writeString(instance.resolve(relative), "throw new Error('REPLACED ORIGINAL MUST NOT EVALUATE');\n", StandardCharsets.US_ASCII);
            }
            for (Object manager : managers) reload.invoke(manager);
            output.put("replacement", receipt());
            Files.writeString(instance.resolve("kubejs/server_scripts/unselected.js"), "var unselectedMarker = 1;\n", StandardCharsets.US_ASCII);
            reload.invoke(managers.getLast());
            output.put("unselected", receipt());
            managerType.getMethod("unload").invoke(managers.getLast());
            output.put("unload", receipt());
            Files.delete(instance.resolve("kubejs/server_scripts/unselected.js"));
            Object serverManager = managers.getLast();
            serverManager.getClass().getMethod("reloadAndCapture").invoke(serverManager);
            Object registries = constructorRegistries();
            Class<?> resourcesType = type("net.minecraft.server.ReloadableServerResources");
            var resourcesConstructor = resourcesType.getDeclaredConstructor(type("net.minecraft.core.RegistryAccess$Frozen"),
                    type("net.minecraft.world.flag.FeatureFlagSet"), type("net.minecraft.commands.Commands$CommandSelection"), int.class);
            require(resourcesConstructor.trySetAccessible(), "Original resource manager constructor");
            Object resources = resourcesConstructor.newInstance(registries, type("net.minecraft.world.flag.FeatureFlags").getField("DEFAULT_FLAGS").get(null),
                            type("net.minecraft.commands.Commands$CommandSelection").getField("INTEGRATED").get(null), 2);
            require(resourcesType.getModule().getName().equals("minecraft") && resourcesType.getClassLoader() == loader,
                    "Original transformed Minecraft resource manager");
            require(resourcesType.getMethod("kjs$getServerScriptManager").invoke(resources) == serverManager,
                    "Original KubeJS constructor must attach the very same captured server manager");
            try {
                serverManager.getClass().getMethod("release").invoke(null);
                throw new AssertionError("Original constructor did not consume captured manager");
            } catch (java.lang.reflect.InvocationTargetException consumed) {
                require(consumed.getCause() instanceof NullPointerException, "Original release rejects a second consumption");
            }
            output.put("attachment", receipt());
            output.put("genuineResourceConstructorAttachment", true);
            output.put("sameCapturedServerManager", true);
            output.put("controlledEmptyDynamicRegistries", true);
        }
        Class<?> worldBridge = Class.forName("blockharbor.execution.world.bridge.WorldBridge", false, null);
        var activeWorld = worldBridge.getDeclaredField("active");
        var observation = worldBridge.getDeclaredMethod("observation", long.class);
        require(activeWorld.trySetAccessible() && observation.trySetAccessible(), "Owned world observation entry");
        // Drive an unavailable observer snapshot without a client tick or
        // invented world state. The original callback must authenticate its
        // bootstrap definition despite the intentionally absent CodeSource.
        observation.invoke(activeWorld.get(null), System.nanoTime());
        require(worldBridge.getClassLoader() == null && worldBridge.getProtectionDomain().getCodeSource() == null,
                "Actual appended bootstrap definition has no CodeSource");
        Class<?> scriptBridge = Class.forName("blockharbor.execution.script.bridge.ScriptBridge", false, null);
        Map<?, ?> script = (Map<?, ?>) scriptBridge.getMethod("diagnostics").invoke(null);
        require(Boolean.FALSE.equals(script.get("disabled")), "Script observer remains enabled for original reloads");
        require(((Number) script.get("authenticatedWorldCallbacks")).longValue() > 0,
                "Original bootstrap world snapshot passed definition and retained-resource authentication");
        Map<?, ?> world = (Map<?, ?>) worldBridge.getMethod("diagnostics").invoke(null);
        require(Boolean.FALSE.equals(world.get("disabled")), "World observer admits only the measured exact KubeJS definitions");
        require(Boolean.TRUE.equals(world.get("resourcesEnabled")) && Boolean.TRUE.equals(world.get("effectiveResourcesEnabled")),
                "Exact world resource definition authority remains enabled");
        output.put("status", "passed"); output.put("actualStockManagers", true);
        output.put("manualFmlEnvironment", true); output.put("stockPluginDiscovery", false);
        output.put("actualModLauncher", true); output.put("actualSpongeMixins", true);
        output.put("controlledObserverSnapshot", true); output.put("authenticatedBootstrapWorldCallback", true);
        output.put("minecraftRegistryBootstrap", true); output.put("minecraftMainInvoked", false);
        output.put("liveWorldAcceptance", "NOT_RUN"); output.put("worldOpened", false);
        Files.writeString(root.resolve("script-reload-result.json"), JSON.toJson(output) + "\n", StandardCharsets.UTF_8);
        System.out.println("PASS: original KubeJS startup, client and server manager discovery/evaluation");
    }

    private static Map<?, ?> receipt() throws Exception {
        return JSON.fromJson(Files.readString(root.resolve("script-route.receipt.json"), StandardCharsets.US_ASCII), Map.class);
    }
    private static Object constructorRegistries() throws Exception {
        // The constructor builds command argument definitions. It does not
        // load a world; absent dynamic registries are explicit empty originals.
        Class<?> registry = type("net.minecraft.core.Registry"), key = type("net.minecraft.resources.ResourceKey");
        Map<Object, Object> values = new LinkedHashMap<>();
        for (Object value : (Iterable<?>) type("net.minecraft.core.registries.BuiltInRegistries").getField("REGISTRY").get(null)) {
            values.put(registry.getMethod("key").invoke(value), value);
        }
        Class<?> lifecycle = type("com.mojang.serialization.Lifecycle");
        Object stable = lifecycle.getMethod("stable").invoke(null);
        var empty = type("net.minecraft.core.MappedRegistry").getConstructor(key, lifecycle);
        for (var field : type("net.minecraft.core.registries.Registries").getFields()) {
            if (field.getType() == key && java.lang.reflect.Modifier.isStatic(field.getModifiers())) {
                Object registryKey = field.get(null);
                if (!values.containsKey(registryKey)) values.put(registryKey, empty.newInstance(registryKey, stable));
            }
        }
        Object access = type("net.minecraft.core.RegistryAccess$ImmutableRegistryAccess").getConstructor(Map.class).newInstance(values);
        return type("net.minecraft.core.RegistryAccess").getMethod("freeze").invoke(access);
    }
    private static Class<?> type(String name) throws Exception { return Class.forName(name, true, loader); }
    private static void require(boolean value, String message) { if (!value) throw new AssertionError(message); }
}
