package blockharbor.discovery.probe;

import cpw.mods.modlauncher.api.ServiceRunner;
import java.io.File;
import java.io.InputStream;
import java.lang.reflect.Array;
import java.lang.reflect.Field;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collection;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.function.Consumer;

/** Real SERVER_DATA discovery and Mixin repository selection, without GameMain or a world. */
public final class DiscoveryProbe {
    private static ClassLoader loader;
    private static Path root, instance;
    private static Class<?> packType, sourceType, repositoryType, resourceType, locationType, managerType;
    private static Object serverData, location;
    private static List<String> expectedOrder;
    private static byte[] expectedWinner, expectedAlpha, expectedBeta;
    private static int repositoryLoads, resourceReads;

    public static ServiceRunner supplier() { return DiscoveryProbe::run; }

    private static void run() throws Throwable {
        root = Path.of(System.getProperty("proof.root")).toRealPath();
        Files.writeString(root.resolve("probe-entered"), "started", StandardCharsets.US_ASCII);
        loader = Thread.currentThread().getContextClassLoader();
        require(loader.getClass().getName().equals("cpw.mods.modlauncher.TransformingClassLoader"), "genuine transforming loader");
        instance = Path.of(System.getProperty("proof.instance")).toRealPath();
        expectedOrder = Files.readAllLines(root.resolve("expected-order.txt"), StandardCharsets.UTF_8);
        require(expectedOrder.size() == 2 && expectedOrder.containsAll(List.of("alpha.zip", "beta.zip")), "owned order");
        expectedAlpha = Files.readAllBytes(root.resolve("expected-alpha.txt"));
        expectedBeta = Files.readAllBytes(root.resolve("expected-beta.txt"));
        expectedWinner = expectedOrder.getLast().equals("alpha.zip") ? expectedAlpha : expectedBeta;

        // This is an explicit testharness lifecycle. FML discovery/registration
        // and a full game invocation remain outside this fixture's evidence.
        type("net.neoforged.fml.loading.LoadingModList").getMethod("of", List.class, List.class, List.class, List.class, Map.class)
                .invoke(null, List.of(), List.of(), List.of(), List.of(), Map.of());
        type("net.neoforged.fml.ModList").getMethod("of", List.class, List.class).invoke(null, List.of(), List.of());
        type("net.minecraft.SharedConstants").getMethod("tryDetectVersion").invoke(null);
        type("net.minecraft.server.Bootstrap").getMethod("bootStrap").invoke(null);
        Class<?> paxi = type("com.yungnickyoung.minecraft.paxi.PaxiCommon");
        require(paxi.getModule().isNamed() && paxi.getModule().getName().equals("paxi") && paxi.getClassLoader() == loader, "genuine Paxi module");
        Path base = instance.resolve("config/paxi");
        paxi.getField("BASE_GAME_DIRECTORY").set(null, instance.toFile());
        paxi.getField("BASE_PACK_DIRECTORY").set(null, base.toFile());
        paxi.getField("DATA_PACK_DIRECTORY").set(null, base.resolve("datapacks"));
        paxi.getField("RESOURCE_PACK_DIRECTORY").set(null, base.resolve("resourcepacks"));
        paxi.getField("DATAPACK_ORDERING_FILE").set(null, base.resolve("datapack_load_order.json").toFile());
        paxi.getField("RESOURCEPACK_ORDERING_FILE").set(null, base.resolve("resourcepack_load_order.json").toFile());

        packType = type("net.minecraft.server.packs.PackType");
        serverData = packType.getField("SERVER_DATA").get(null);
        sourceType = type("com.yungnickyoung.minecraft.paxi.PaxiRepositorySource");
        repositoryType = type("net.minecraft.server.packs.repository.PackRepository");
        managerType = type("net.minecraft.server.packs.resources.MultiPackResourceManager");
        resourceType = type("net.minecraft.server.packs.resources.Resource");
        locationType = type("net.minecraft.resources.ResourceLocation");
        require(packType.getClassLoader() == loader && "minecraft".equals(packType.getModule().getName()), "genuine Minecraft module");
        require(Arrays.stream(repositoryType.getDeclaredMethods()).anyMatch(method -> method.getName().contains("paxi_buildEnabledProfilesNeoForge")), "genuine repository ordering Mixin");
        location = locationType.getMethod("fromNamespaceAndPath", String.class, String.class)
                .invoke(null, "blockharbor_m1m", "function/probe.mcfunction");

        constructorBoundaries(base);
        Object repository = discover();
        checkSelection(repository, true);
        checkpoint("discovery-ready", "discovery-replaced");
        repository = discover();
        checkSelection(repository, true);
        checkpoint("discovery-reloaded", "discovery-order-deleted");
        repository = discover();
        checkSelection(repository, true);
        require(!Files.exists(base.resolve("datapack_load_order.json")), "author ordering file must not be recreated");
        checkpoint("discovery-without-order", "discovery-packs-deleted");
        checkSelection(repository, true);
        Object rediscovered = discover();
        checkSelection(rediscovered, false);

        Class<?> bridge = Class.forName("blockharbor.execution.datapack.bridge.DatapackBridge", false, null);
        Map<?, ?> orderDiagnostics = (Map<?, ?>) bridge.getMethod("orderingDiagnostics").invoke(null);
        require(Boolean.TRUE.equals(orderDiagnostics.get("configured")), "retained order configured");
        require(((Number) orderDiagnostics.get("routed")).longValue() == 4L, "four genuine event constructors routed");
        require(((Number) orderDiagnostics.get("ignored")).longValue() == 3L, "three unrelated constructors ignored");
        require(((Number) orderDiagnostics.get("rejected")).longValue() == 1L, "direct bridge call refused");
        require(repositoryLoads == 4 && resourceReads == 12, "complete expected reads");
        String result = "{\"status\":\"passed\",\"genuineServerDataEvent\":true,\"genuineAccessorMixin\":true,"
                + "\"genuineRepositoryMixin\":true,\"genuineMinecraftResources\":true,\"mixinsBootstrapped\":true,"
                + "\"paxiModule\":\"paxi\",\"minecraftModule\":\"minecraft\",\"sameTransformingLoader\":true,"
                + "\"repositoryLoads\":4,\"resourceReads\":12,\"resourceStackSize\":2,"
                + "\"selectedOrder\":[\"" + expectedOrder.get(0) + "\",\"" + expectedOrder.get(1) + "\"],"
                + "\"winnerPack\":\"" + expectedOrder.getLast() + "\",\"retainedOrderAfterOriginalChange\":true,"
                + "\"retainedOrderAfterOriginalDeletion\":true,\"existingSuppliersAfterSourceDeletion\":true,"
                + "\"freshDiscoveryAfterSourceDeletion\":\"empty\",\"unrelatedConstructorsPassedThrough\":3,"
                + "\"directBridgeSpoofRefused\":true,\"orderingRouted\":4,\"minecraftMainInvoked\":false,"
                + "\"worldOpened\":false,\"fullFmlLifecycle\":false,\"emptyMinecraftStubs\":false}\n";
        Files.write(root.resolve("result.json"), result.getBytes(StandardCharsets.UTF_8));
        System.out.println("PASS: genuine Paxi discovery, order and resource selection");
    }

    private static Class<?> type(String name) throws ClassNotFoundException { return Class.forName(name, true, loader); }

    private static void constructorBoundaries(Path base) throws Exception {
        var constructor = sourceType.getConstructor(Path.class, packType, File.class);
        File original = base.resolve("datapack_load_order.json").toFile();
        Field stored = sourceType.getDeclaredField("orderingFile");
        stored.setAccessible(true);
        Object resources = constructor.newInstance(base.resolve("datapacks"), packType.getField("CLIENT_RESOURCES").get(null), original);
        Object folder = constructor.newInstance(base.resolve("other"), serverData, original);
        File other = base.resolve("other-order.json").toFile();
        Object ordering = constructor.newInstance(base.resolve("datapacks"), serverData, other);
        require(stored.get(resources) == original && stored.get(folder) == original && stored.get(ordering) == other, "unrelated constructor argument identity");
        Class<?> bridge = Class.forName("blockharbor.execution.datapack.bridge.DatapackBridge", false, null);
        try {
            bridge.getMethod("routeOrder", Path.class, Object.class, File.class).invoke(null, base.resolve("datapacks"), serverData, original);
            throw new AssertionError("direct order bridge spoof accepted");
        } catch (InvocationTargetException expected) {
            require(expected.getCause() instanceof IllegalStateException, "direct spoof rejection type");
        }
    }

    private static Object discover() throws Exception {
        Class<?> eventType = type("net.neoforged.neoforge.event.AddPackFindersEvent");
        var sources = new ArrayList<Object>();
        Object event = eventType.getConstructor(packType, Consumer.class, boolean.class)
                .newInstance(serverData, (Consumer<Object>) sources::add, false);
        Method handler = type("com.yungnickyoung.minecraft.paxi.PaxiNeoForge").getDeclaredMethod("addPaxiPackSource", eventType);
        handler.setAccessible(true);
        handler.invoke(null, event);
        require(sources.size() == 1 && sources.getFirst().getClass() == sourceType, "actual Paxi event source");
        Class<?> accessor = type("com.yungnickyoung.minecraft.paxi.mixin.accessor.FolderRepositorySourceAccessor");
        require(accessor.isInstance(sources.getFirst()) && accessor.getMethod("getPackType").invoke(sources.getFirst()) == serverData,
                "actual accessor Mixin SERVER_DATA");
        Class<?> api = type("net.minecraft.server.packs.repository.RepositorySource");
        Object array = Array.newInstance(api, 1);
        Array.set(array, 0, sources.getFirst());
        Object repository = repositoryType.getConstructor(array.getClass()).newInstance(array);
        repositoryType.getMethod("reload").invoke(repository);
        repositoryLoads++;
        return repository;
    }

    private static void checkSelection(Object repository, boolean populated) throws Exception {
        Collection<?> available = (Collection<?>) repositoryType.getMethod("getAvailableIds").invoke(repository);
        List<?> selected = new ArrayList<>((Collection<?>) repositoryType.getMethod("getSelectedIds").invoke(repository));
        if (!populated) {
            require(available.isEmpty() && selected.isEmpty(), "fresh discovery follows live source directory");
            return;
        }
        require(available.size() == 2 && available.containsAll(expectedOrder), "two genuine discovered packs");
        require(selected.equals(expectedOrder), "exact Mixin-selected repository order");
        Object opened = repositoryType.getMethod("openAllSelected").invoke(repository);
        Object manager = managerType.getConstructor(packType, List.class).newInstance(serverData, opened);
        try {
            Object winner = ((Optional<?>) managerType.getMethod("getResource", locationType).invoke(manager, location)).orElseThrow();
            require(Arrays.equals(read(winner), expectedWinner), "actual winning bytes");
            require(resourceType.getMethod("sourcePackId").invoke(winner).equals(expectedOrder.getLast()), "actual winning pack identity");
            List<?> stack = (List<?>) managerType.getMethod("getResourceStack", locationType).invoke(manager, location);
            require(stack.size() == 2, "actual complete resource stack");
            for (int index = 0; index < stack.size(); index++) {
                Object resource = stack.get(index);
                String id = expectedOrder.get(index);
                require(resourceType.getMethod("sourcePackId").invoke(resource).equals(id), "ordered resource stack identity");
                require(Arrays.equals(read(resource), id.equals("alpha.zip") ? expectedAlpha : expectedBeta), "actual stack bytes");
            }
        } finally { managerType.getMethod("close").invoke(manager); }
    }

    private static byte[] read(Object resource) throws Exception {
        try (InputStream stream = (InputStream) resourceType.getMethod("open").invoke(resource)) {
            byte[] data = stream.readNBytes(1024);
            require(data.length < 1024 && stream.read() == -1, "bounded marker read");
            resourceReads++;
            return data;
        }
    }

    private static void checkpoint(String reached, String proceed) throws Exception {
        Files.writeString(root.resolve(reached), "ready", StandardCharsets.US_ASCII);
        long deadline = System.nanoTime() + 120_000_000_000L;
        while (!Files.isRegularFile(root.resolve(proceed))) {
            if (System.nanoTime() > deadline) throw new IllegalStateException("Owned controller checkpoint timed out");
            Thread.sleep(25L);
        }
    }

    private static void require(boolean value, String message) { if (!value) throw new AssertionError(message); }
}
