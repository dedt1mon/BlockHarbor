package blockharbor.datapackfixture;

import cpw.mods.cl.JarModuleFinder;
import cpw.mods.cl.ModuleClassLoader;
import cpw.mods.jarhandling.JarContents;
import cpw.mods.jarhandling.JarMetadata;
import cpw.mods.jarhandling.SecureJar;
import java.io.InputStream;
import java.lang.module.ModuleDescriptor;
import java.lang.module.ModuleFinder;
import java.lang.reflect.Method;
import java.lang.reflect.InvocationTargetException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Optional;
import java.util.Map;

/** Isolated real Paxi factory and Minecraft ZIP I/O, without pack discovery or a game main. */
public final class DatapackConsumerBoot {
    private static final String PAXI = "com.yungnickyoung.minecraft.paxi.PaxiRepositorySource";
    private static final String PACK = "net.minecraft.server.packs.";
    private static final String MARKER = "data/blockharbor_m1l/function/probe.mcfunction";
    private static final String LIB = "net/minecraft/client/1.21.1-20240808.144430/client-1.21.1-20240808.144430-";

    private DatapackConsumerBoot() { }

    public static void main(String[] args) throws Exception {
        if (args.length != 3) throw new AssertionError("Expected lease, result and mode");
        Path root = Path.of(args[0]).toRealPath(), result = Path.of(args[1]);
        String mode = args[2];
        Path inputs = root.resolve("inputs"), libraries = inputs.resolve("l");
        var jars = new ArrayList<SecureJar>();
        Path provider = mode.equals("foreign-provider") ? root.resolve("foreign-Paxi.jar")
                : inputs.resolve("m/Paxi-1.21.1-NeoForge-5.1.3.jar");
        jars.add(named(JarContents.of(provider), mode.equals("wrong-module") ? "owned_wrong_paxi" : "paxi"));
        jars.add(named(JarContents.of(inputs.resolve("m/YungsApi-1.21.1-NeoForge-5.1.9.jar")), "yungsapi"));
        jars.add(named(JarContents.of(libraries.resolve("net/neoforged/neoforge/21.1.267/neoforge-21.1.267-universal.jar")), "neoforge"));
        jars.add(named(JarContents.of(List.of(libraries.resolve(LIB + "srg.jar"), libraries.resolve(LIB + "extra.jar"),
                libraries.resolve("net/neoforged/neoforge/21.1.267/neoforge-21.1.267-client.jar"))), "minecraft"));
        for (String relative : Files.readAllLines(root.resolve("layer.list"), StandardCharsets.UTF_8)) {
            jars.add(SecureJar.from(inputs.resolve(relative)));
        }
        var finder = JarModuleFinder.of(jars.toArray(SecureJar[]::new));
        var configuration = ModuleLayer.boot().configuration().resolveAndBind(
                finder, ModuleFinder.ofSystem(), jars.stream().map(SecureJar::name).toList());
        var loader = new ModuleClassLoader("DATAPACK-CONSUMER-ACCEPTANCE", configuration,
                List.of(ModuleLayer.boot()), ClassLoader.getSystemClassLoader());
        var controller = ModuleLayer.defineModules(configuration, List.of(ModuleLayer.boot()), ignored -> loader);
        Thread.currentThread().setContextClassLoader(loader);
        Files.writeString(root.resolve("consumer-provider-attempt"), "defining genuine Paxi", StandardCharsets.US_ASCII);
        Class<?> sourceType = Class.forName(PAXI, true, loader);
        Class<?> packType = Class.forName(PACK + "PackType", true, loader);
        Object serverData = packType.getField("SERVER_DATA").get(null);
        Path source = Path.of(Files.readString(root.resolve("source.path"), StandardCharsets.UTF_8));
        Object receiver = sourceType.getConstructor(Path.class, packType, java.io.File.class)
                .newInstance(source.getParent(), serverData, null);
        Method factory = sourceType.getDeclaredMethod("createPackResourcesSupplier", Path.class);
        require(factory.trySetAccessible(), "Genuine Paxi factory is inaccessible in its automatic module");
        Object supplier = factory.invoke(receiver, source);
        Class<?> supplierType = Class.forName(PACK + "FilePackResources$FileResourcesSupplier", false, loader);
        Class<?> locationType = Class.forName(PACK + "PackLocationInfo", false, loader);
        require(supplier.getClass() == supplierType, "Genuine Paxi did not return the genuine Minecraft ZIP supplier");
        require(sourceType.getModule().getName().equals("paxi") && supplierType.getModule().getName().equals("minecraft")
                && sourceType.getClassLoader() == loader && supplierType.getClassLoader() == loader
                && sourceType.getModule().getLayer() == controller.layer(), "Consumer classes lost their genuine named loader binding");
        Class<?> componentType = Class.forName("net.minecraft.network.chat.Component", false, loader);
        Class<?> packSourceType = Class.forName(PACK + "repository.PackSource", false, loader);
        Object location = locationType.getConstructor(String.class, componentType, packSourceType, Optional.class)
                .newInstance(source.getFileName().toString(), null, null, Optional.empty());
        String expected = Files.readString(root.resolve("expected.txt"), StandardCharsets.US_ASCII);
        String first = read(loader, supplier, location, locationType, serverData, packType, false);
        require(first.equals(expected), "Actual Minecraft ZIP member bytes differ from the selected snapshot");
        require(read(loader, supplier, location, locationType, serverData, packType, true).equals(expected),
                "Actual full-resource supplier read different selected bytes");
        int reads = 2;
        if (mode.equals("wait")) {
            Class<?> bridge = Class.forName("blockharbor.execution.datapack.bridge.DatapackBridge", false, null);
            try {
                bridge.getMethod("route", Object.class, Path.class).invoke(null, receiver, source);
                throw new AssertionError("A direct bridge call impersonated the genuine Paxi factory");
            } catch (InvocationTargetException error) {
                require(error.getCause() instanceof IllegalStateException, "Unexpected spoof-call failure");
            }
            checkpoint(root, "consumer-ready", "consumer-go");
        } else require(mode.equals("once"), "Unknown consumer mode");
        String delayed = read(loader, supplier, location, locationType, serverData, packType, false);
        require(delayed.equals(expected), "Reopened original supplier read changed source bytes");
        require(read(loader, supplier, location, locationType, serverData, packType, true).equals(expected),
                "Reopened full-resource supplier read changed source bytes");
        Object reloaded = factory.invoke(receiver, source);
        require(reloaded.getClass() == supplierType, "Factory reload lost its genuine supplier");
        String reload = read(loader, reloaded, location, locationType, serverData, packType, true);
        require(reload.equals(expected), "Reloaded factory read changed source bytes");
        reads += 3;
        if (mode.equals("wait")) {
            checkpoint(root, "consumer-reloaded", "consumer-deleted");
            require(!Files.exists(source), "Original source was not removed before delayed reopens");
            require(read(loader, supplier, location, locationType, serverData, packType, false).equals(expected),
                    "Same supplier lost its private bytes after source deletion");
            Object afterDeletion = factory.invoke(receiver, source);
            require(read(loader, afterDeletion, location, locationType, serverData, packType, true).equals(expected),
                    "Fresh genuine factory lost its private bytes after source deletion");
            reads += 2;
            Path unselected = source.resolveSibling("unselected.zip");
            Path instance = source.getParent().getParent().getParent().getParent();
            Path rootPack = instance.resolve("datapacks/root.zip");
            require(read(loader, factory.invoke(receiver, unselected), location, locationType, serverData, packType, true)
                    .equals("say BLOCKHARBOR-UNSELECTED\n"), "Unselected Paxi input was substituted");
            require(read(loader, factory.invoke(receiver, rootPack), location, locationType, serverData, packType, false)
                    .equals("say BLOCKHARBOR-ROOT\n"), "Root datapack input was substituted");
            Class<?> bridge = Class.forName("blockharbor.execution.datapack.bridge.DatapackBridge", false, null);
            Map<?, ?> diagnostics = (Map<?, ?>) bridge.getMethod("diagnostics").invoke(null);
            require(Boolean.TRUE.equals(diagnostics.get("started")) && Boolean.TRUE.equals(diagnostics.get("patched"))
                    && ((Number) diagnostics.get("selected")).intValue() == 1
                    && ((Number) diagnostics.get("routed")).intValue() == 3
                    && ((Number) diagnostics.get("ignored")).intValue() == 2
                    && ((Number) diagnostics.get("rejected")).intValue() == 1
                    && diagnostics.get("runtimeConsumption").equals("unconfirmed"), "Production bridge evidence has an unexpected scope");
        }
        String json = "{\"status\":\"passed\",\"genuinePaxiFactory\":true,\"genuineMinecraftZipReader\":true,"
                + "\"member\":\"" + MARKER + "\",\"memberReads\":" + reads + ",\"openPrimary\":true,\"openFull\":true,"
                + "\"paxiModule\":\"paxi\",\"minecraftModule\":\"minecraft\","
                + "\"sameGenuineModuleClassLoader\":true,\"paxiDiscovery\":false,\"mixinsBootstrapped\":false,"
                + "\"minecraftMainInvoked\":false,\"worldOpened\":false,\"emptyMinecraftStubs\":false}\n";
        Files.writeString(result, json, StandardCharsets.US_ASCII);
        System.out.println("PASS: genuine Paxi supplier and Minecraft resource I/O read the selected marker " + reads + " times");
    }

    private static String read(ClassLoader loader, Object supplier, Object location, Class<?> locationType,
                               Object serverData, Class<?> packType, boolean full) throws Exception {
        Class<?> supplierApi = Class.forName(PACK + "repository.Pack$ResourcesSupplier", false, loader);
        Object resources;
        if (full) {
            Class<?> metadata = Class.forName(PACK + "repository.Pack$Metadata", false, loader);
            Object value = metadata.getConstructor(Class.forName("net.minecraft.network.chat.Component", false, loader),
                    Class.forName(PACK + "repository.PackCompatibility", false, loader),
                    Class.forName("net.minecraft.world.flag.FeatureFlagSet", false, loader), List.class)
                    .newInstance(null, null, null, List.of());
            resources = supplierApi.getMethod("openFull", locationType, metadata).invoke(supplier, location, value);
        } else resources = supplierApi.getMethod("openPrimary", locationType).invoke(supplier, location);
        Class<?> resourceApi = Class.forName(PACK + "PackResources", false, loader);
        try {
            Class<?> resourceLocation = Class.forName("net.minecraft.resources.ResourceLocation", true, loader);
            Object member = resourceLocation.getMethod("fromNamespaceAndPath", String.class, String.class)
                    .invoke(null, "blockharbor_m1l", "function/probe.mcfunction");
            Object io = resourceApi.getMethod("getResource", packType, resourceLocation).invoke(resources, serverData, member);
            require(io != null, "The genuine Minecraft reader did not find the data member");
            Class<?> ioApi = Class.forName(PACK + "resources.IoSupplier", false, loader);
            try (InputStream stream = (InputStream) ioApi.getMethod("get").invoke(io)) {
                byte[] bytes = stream.readNBytes(4097);
                require(bytes.length <= 4096 && stream.read() == -1, "Marker exceeds its fixture bound");
                return new String(bytes, StandardCharsets.US_ASCII);
            }
        } finally { resourceApi.getMethod("close").invoke(resources); }
    }

    private static void checkpoint(Path root, String ready, String continuation) throws Exception {
        Files.writeString(root.resolve(ready), "ready", StandardCharsets.US_ASCII);
        long deadline = System.nanoTime() + 90_000_000_000L;
        while (!Files.exists(root.resolve(continuation))) {
            if (System.nanoTime() > deadline) throw new AssertionError("No consumer continuation: " + continuation);
            Thread.sleep(10);
        }
    }

    private static SecureJar named(JarContents contents, String name) {
        ModuleDescriptor descriptor = ModuleDescriptor.newAutomaticModule(name).packages(contents.getPackages()).build();
        return SecureJar.from(contents, new JarMetadata() {
            @Override public String name() { return name; }
            @Override public String version() { return null; }
            @Override public ModuleDescriptor descriptor() { return descriptor; }
        });
    }

    private static void require(boolean value, String message) { if (!value) throw new AssertionError(message); }
}
