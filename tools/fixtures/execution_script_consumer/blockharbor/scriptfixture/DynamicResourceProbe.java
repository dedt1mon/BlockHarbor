package blockharbor.scriptfixture;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import cpw.mods.modlauncher.api.ServiceRunner;
import java.io.InputStream;
import java.lang.invoke.MethodHandles;
import java.lang.reflect.Field;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.lang.reflect.Proxy;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.Executor;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.function.Predicate;
import java.util.function.Supplier;

/** Original KubeJS providers and Minecraft consumers under the real launch pipeline. */
public final class DynamicResourceProbe {
    private static final Gson JSON = new GsonBuilder().disableHtmlEscaping().serializeNulls().create();
    private static final String PREFIX = "blockharbor_dynamic:";
    private static final String KEY = PREFIX + "function/probe.mcfunction";
    private static final String FILE_KEY = PREFIX + "function/file.mcfunction", CONTROL_KEY = "kubejs:__internal.reload";
    private static final int BULK_SIZE = 256;
    private static ClassLoader loader;
    private static Path root, instance;
    private static Object serverData, activeWorld;
    private static Method capture;
    private static final List<Map<String, Object>> reads = new ArrayList<>();

    private DynamicResourceProbe() { }
    public static ServiceRunner supplier() { return DynamicResourceProbe::run; }

    private static void run() throws Throwable {
        bootstrap();
        if (Boolean.getBoolean("proof.foreign.carrier")) { foreignCarrier(); return; }
        Map<String, Object> output = new LinkedHashMap<>();
        output.put("bulkScaling", bulkScaling());
        output.put("emptyVirtual", emptyVirtual());
        output.put("virtualAccepted", accepted());
        output.put("unread", unread());
        output.put("outOfContext", outOfContext());
        output.put("substitutedStream", substitutedStream());
        output.put("supplierFailures", failures());
        Map<String, Object> mutations = new LinkedHashMap<>();
        for (String kind : List.of("add", "reset", "locationMap", "pathMap", "namespaces")) {
            mutations.put(kind, mutation(kind));
        }
        output.put("virtualMutations", mutations);
        output.put("managerIsolation", isolation());
        output.put("malformedProvider", malformed());
        output.put("throwingClose", throwingClose());
        output.put("fileBoundary", files());
        output.put("controlProof", controlProof());
        output.put("controlRouting", controlRouting());
        output.put("pipelineLoad", pipelineLoad());
        output.put("retention", retention());
        output.put("reads", reads);
        Map<?, ?> diagnostics = (Map<?, ?>) typeBootstrap("WorldBridge").getMethod("diagnostics").invoke(null);
        require(Boolean.FALSE.equals(diagnostics.get("disabled")), "World observer remains enabled");
        require(Boolean.TRUE.equals(diagnostics.get("effectiveResourcesEnabled")), "Effective observer remains enabled");
        require(Boolean.TRUE.equals(diagnostics.get("dynamicResourcesEnabled"))
                && Integer.valueOf(5).equals(diagnostics.get("dynamicAcceptedClasses"))
                && Boolean.TRUE.equals(diagnostics.get("dynamicControlRecipeBound"))
                && ((Number) diagnostics.get("dynamicResourceReads")).longValue() > 0
                && ((Number) diagnostics.get("dynamicResourceRevocations")).longValue() > 0,
                "Exact five dynamic definitions remain active after all malformed and mutation boundaries");
        output.put("diagnostics", diagnostics);
        output.put("status", "passed");
        output.put("actualModLauncher", true); output.put("actualSpongeMixins", true);
        output.put("primaryWorldAuthorityDefined", true);
        output.put("officialNeoForgeAT", Boolean.getBoolean("proof.official.at.loaded"));
        output.put("manualFmlEnvironment", true); output.put("controlledObserverCapture", true);
        output.put("stockPluginDiscovery", false); output.put("minecraftRegistryBootstrap", true);
        output.put("minecraftMainInvoked", false); output.put("worldOpened", false);
        output.put("fullServerApply", false); output.put("processLeaseExercised", false);
        output.put("liveWorldAcceptance", "NOT_RUN");
        Files.writeString(root.resolve("dynamic-resource-result.json"), JSON.toJson(output) + "\n", StandardCharsets.UTF_8);
        System.out.println("PASS: original KubeJS dynamic suppliers and Minecraft resource reads");
    }

    private static void bootstrap() throws Throwable {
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
        Files.createDirectories(instance.resolve("kubejs/data"));
        Files.createDirectories(instance.resolve("kubejs/assets"));
        serverData = type("net.minecraft.server.packs.PackType").getField("SERVER_DATA").get(null);
        for (String name : List.of("GeneratedData", "VirtualResourcePack", "VirtualDataPack", "KubeFileResourcePack")) {
            Class<?> actual = kube(name);
            require(actual.getClassLoader() == loader && "kubejs".equals(actual.getModule().getName()), "Original KubeJS definition: " + name);
        }
        Class<?> bridge = typeBootstrap("WorldBridge");
        Field active = bridge.getDeclaredField("active");
        capture = bridge.getDeclaredMethod("effectiveResources", Object.class);
        require(active.trySetAccessible() && capture.trySetAccessible(), "Owned capture observation entry");
        activeWorld = active.get(null);
        require(activeWorld != null && bridge.getClassLoader() == null && bridge.getProtectionDomain().getCodeSource() == null,
                "Authenticated bootstrap observer");
        // A provider cannot select the producer's game loader. Define the
        // exact pinned original authority first, without initializing it or
        // invoking any lifecycle callback, client main, world or server.
        Class.forName("net.neoforged.neoforge.client.ClientHooks", false, loader);
        Map<?, ?> diagnostics = (Map<?, ?>) bridge.getMethod("diagnostics").invoke(null);
        require(Boolean.TRUE.equals(diagnostics.get("producerBound")) && Boolean.FALSE.equals(diagnostics.get("disabled")),
                "Exact primary producer authority selects this genuine game loader before reads");
    }

    private static Map<String, Object> accepted() throws Throwable {
        AtomicInteger leftCalls = new AtomicInteger(), rightCalls = new AtomicInteger();
        byte[] leftBytes = bytes("LEFT"), rightBytes = bytes("RIGHT"), original = leftBytes.clone();
        Object left = pack(), right = pack();
        add(left, KEY, () -> { leftCalls.incrementAndGet(); return leftBytes; });
        add(right, KEY, () -> { rightCalls.incrementAndGet(); return rightBytes; });
        Object manager = manager(left, right);
        List<?> stack = stack(manager, KEY);
        require(stack.size() == 2, "Original two-provider fallback stack");
        InputStream opened = open(stack.getFirst());
        require(leftCalls.get() == 1, "Exactly one original supplier call before reading");
        Arrays.fill(leftBytes, (byte) 'X');
        byte[] returned;
        try (opened) { returned = opened.readAllBytes(); }
        require(Arrays.equals(returned, original), "Captured stream owns bytes independently of mutable supplier array");
        record("mutableArray", KEY, returned);
        System.arraycopy(original, 0, leftBytes, 0, original.length);
        consume(stack.getLast(), "stackRight", KEY, rightBytes);
        consume(resource(manager, KEY), "winner", KEY, rightBytes);
        Map<?, ?> listed = (Map<?, ?>) invoke(managerType().getMethod("listResources", String.class, Predicate.class),
                manager, "function", (Predicate<Object>) ignored -> true);
        require(listed.size() == 1, "Original winner listing");
        consume(listed.values().iterator().next(), "listedWinner", KEY, rightBytes);
        Map<?, ?> listedStacks = (Map<?, ?>) invoke(managerType().getMethod("listResourceStacks", String.class, Predicate.class),
                manager, "function", (Predicate<Object>) ignored -> true);
        require(listedStacks.size() == 1, "Original stack listing");
        List<?> list = (List<?>) listedStacks.values().iterator().next();
        require(list.size() == 2, "Original listed fallback stack");
        consume(list.getFirst(), "listedLeft", KEY, leftBytes);
        consume(list.getLast(), "listedRight", KEY, rightBytes);
        require(leftCalls.get() == 2 && rightCalls.get() == 4, "Each original open invokes its supplier once");
        Map<String, Object> first = snapshot(manager), second = snapshot(manager);
        observed(first, 1, 2, 2); require(first.equals(second), "Repeated catalog capture retains accepted bytes");
        require(leftCalls.get() == 2 && rightCalls.get() == 4, "Catalog never replays suppliers");
        return row("snapshot", first, "repeat", second, "leftCalls", leftCalls.get(), "rightCalls", rightCalls.get(),
                "mutableArrayIsolated", true, "lookupMethods", List.of("getResource", "getResourceStack", "listResources", "listResourceStacks"));
    }

    private static Map<String, Object> emptyVirtual() throws Throwable {
        AtomicInteger calls = new AtomicInteger(); Object pack = pack(), manager = manager(pack);
        Map<String, Object> first = snapshot(manager), repeat = snapshot(manager);
        observed(first, 0, 0, 1); require(first.equals(repeat), "Exact empty inventory has a stable verified recipe");
        add(pack, KEY, () -> { calls.incrementAndGet(); return bytes("EMPTY-ADDED"); });
        Map<String, Object> added = snapshot(manager); unavailable(added);
        invoke(kube("VirtualResourcePack").getMethod("reset"), pack);
        Map<String, Object> restored = snapshot(manager); unavailable(restored);
        Object next = manager(pack); Map<String, Object> recovered = snapshot(next); observed(recovered, 0, 0, 1);
        require(calls.get() == 0, "Empty proof never invokes an added or unread supplier");
        invoke(managerType().getMethod("close"), next);
        return row("snapshot", first, "repeat", repeat, "added", added, "restored", restored, "recovered", recovered,
                "supplierCalls", calls.get(), "actualEmptyInventory", true);
    }

    private static void foreignCarrier() throws Throwable {
        AtomicInteger calls = new AtomicInteger();
        Object pack = pack(); add(pack, KEY, () -> { calls.incrementAndGet(); return bytes("FOREIGN-CARRIER"); });
        Object manager = manager(pack);
        List<?> selected = stack(manager, KEY);
        require(selected.size() == 1 && selected.getClass().getName().equals("com.google.common.collect.Lists$RandomAccessReverseList"),
                "Original Minecraft lookup returns its real Guava reverse carrier");
        String origin = selected.getClass().getProtectionDomain().getCodeSource().getLocation().toExternalForm();
        require(origin.contains("foreign-boot"), "Actual carrier definition came from deliberately unretained copy");
        consume(selected.getFirst(), "foreignCarrier", KEY, bytes("FOREIGN-CARRIER"));
        require(calls.get() == 1, "Rejected carrier preserves exactly one original supplier call");
        Map<String, Object> value = snapshot(manager); partial(value, 1);
        Map<?, ?> diagnostics = (Map<?, ?>) typeBootstrap("WorldBridge").getMethod("diagnostics").invoke(null);
        String reason = String.valueOf(diagnostics.get("dynamicResourceFailure"));
        require(Boolean.FALSE.equals(diagnostics.get("dynamicResourcesEnabled"))
                && Set.of("carrier-origin:com/google/common/collect/Lists", "carrier-origin:com/google/common/collect/Lists$ReverseList",
                          "carrier-origin:com/google/common/collect/Lists$RandomAccessReverseList",
                          "carrier-origin:com/google/common/collect/Lists$ReverseList$1").contains(reason),
                "Only the precise foreign pinned-carrier origin failure authorizes this negative proof");
        require(Boolean.FALSE.equals(diagnostics.get("disabled")), "Foreign optional carrier does not disable original world observer");
        Map<String, Object> result = row("status", "passed", "case", "same-guava-bytes-outside-source-authority",
                "supplierCalls", calls.get(), "carrierClass", selected.getClass().getName(), "carrierSource", origin,
                "snapshot", value, "reads", reads, "failureReason", reason,
                "originalLookupAndOpenSucceeded", true, "primaryWorldAuthorityDefined", true,
                "minecraftMainInvoked", false, "worldOpened", false, "liveWorldAcceptance", "NOT_RUN");
        Files.writeString(root.resolve("dynamic-resource-result.json"), JSON.toJson(result) + "\n", StandardCharsets.UTF_8);
        System.out.println("PASS: original foreign-carrier consumer survives while optional dynamic proof refuses origin");
    }

    private static Map<String, Object> unread() throws Throwable {
        AtomicInteger calls = new AtomicInteger();
        Object pack = pack(); add(pack, KEY, () -> { calls.incrementAndGet(); return bytes("UNREAD"); });
        Object manager = manager(pack);
        Object selected = resource(manager, KEY);
        Map<String, Object> initial = snapshot(manager); partial(initial, 1);
        require(calls.get() == 0, "Unread lazy provider must not be evaluated by audit");
        consume(selected, "lateUnread", KEY, bytes("UNREAD"));
        Map<String, Object> late = snapshot(manager);
        require(!"observed".equals(late.get("status")), "Late read cannot promote the sealed old manager");
        Object next = manager(pack); consume(resource(next, KEY), "newUnreadManager", KEY, bytes("UNREAD"));
        Map<String, Object> recovered = snapshot(next); observed(recovered, 1, 1, 1);
        require(calls.get() == 2, "Only genuine late/new-manager reads evaluate supplier");
        return row("initial", initial, "late", late, "recovered", recovered, "calls", calls.get());
    }

    private static Map<String, Object> outOfContext() throws Throwable {
        AtomicInteger calls = new AtomicInteger();
        Object pack = pack(), generated = add(pack, KEY, () -> { calls.incrementAndGet(); return bytes("DIRECT"); });
        try (InputStream stream = (InputStream) invoke(kube("GeneratedData").getMethod("get"), generated)) {
            require(Arrays.equals(stream.readAllBytes(), bytes("DIRECT")), "Direct original supplier bytes");
        }
        Map<String, Object> result = snapshot(manager(pack)); partial(result, 1);
        require(calls.get() == 1, "Out-of-context supplier is passed through once without capture reuse");
        return row("snapshot", result, "calls", calls.get());
    }

    private static Map<String, Object> failures() throws Throwable {
        Map<String, Object> result = new LinkedHashMap<>();
        RuntimeException marker = new IllegalStateException("owned original supplier failure");
        for (String kind : List.of("throw", "null", "wrongType")) {
            AtomicInteger calls = new AtomicInteger();
            Supplier<?> supplier = () -> {
                calls.incrementAndGet();
                if (kind.equals("throw")) throw marker;
                return kind.equals("null") ? null : "not byte[]";
            };
            Object pack = pack(); addRaw(pack, KEY, supplier); Object manager = manager(pack);
            Throwable thrown;
            try { open(resource(manager, KEY)); throw new AssertionError("Original invalid supplier unexpectedly succeeded"); }
            catch (RuntimeException error) { thrown = error; }
            require(kind.equals("throw") ? thrown == marker : kind.equals("null") ? thrown instanceof NullPointerException
                    : thrown instanceof ClassCastException, "Original supplier exception identity/type: " + kind);
            Map<String, Object> value = snapshot(manager);
            require(!"observed".equals(value.get("status")) && calls.get() == 1, "Failed supplier must not be audited or retried");
            result.put(kind, row("snapshot", value, "calls", calls.get(), "exception", thrown.getClass().getName(),
                    "sameException", kind.equals("throw") ? thrown == marker : null));
        }
        return result;
    }

    private static Map<String, Object> substitutedStream() throws Throwable {
        AtomicInteger calls = new AtomicInteger();
        Object pack = pack(), data = add(pack, KEY, () -> { calls.incrementAndGet(); return bytes("SIDE-EFFECT"); });
        Object manager = manager(pack), selected = resource(manager, KEY);
        Object substitute = Proxy.newProxyInstance(loader, new Class<?>[] { type("net.minecraft.server.packs.resources.IoSupplier") },
                (proxy, method, args) -> {
                    require(method.getName().equals("get"), "Only original IoSupplier.get is invoked");
                    try (InputStream ignored = (InputStream) invoke(kube("GeneratedData").getMethod("get"), data)) {
                        require(ignored != null, "Original generated side-effect stream");
                    }
                    return new java.io.ByteArrayInputStream(bytes("RETURNED"));
                });
        field(type("net.minecraft.server.packs.resources.Resource"), "streamSupplier").set(selected, substitute);
        consume(selected, "substitutedStream", KEY, bytes("RETURNED"));
        Map<String, Object> refused = snapshot(manager); unavailable(refused);
        Object next = manager(pack); consume(resource(next, KEY), "substitutionRecovery", KEY, bytes("SIDE-EFFECT"));
        Map<String, Object> recovered = snapshot(next); observed(recovered, 1, 1, 1);
        require(calls.get() == 2, "Only actual original side-effect/new-manager supplier calls");
        return row("snapshot", refused, "recovered", recovered, "calls", calls.get(),
                "manualResourceSupplierSubstitution", true, "differentReturnedStreamPreserved", true);
    }

    private static Map<String, Object> mutation(String kind) throws Throwable {
        AtomicInteger calls = new AtomicInteger();
        Object pack = pack(); Object original = add(pack, KEY, () -> { calls.incrementAndGet(); return bytes("MUTATION-" + kind); });
        Object manager = manager(pack);
        consume(resource(manager, KEY), "before-" + kind, KEY, bytes("MUTATION-" + kind));
        Map<String, Object> before = snapshot(manager); observed(before, 1, 1, 1);
        Object late = resource(manager, KEY);
        Map<Object, Object> locations = map(pack, "locationToData"), paths = map(pack, "pathToData");
        Set<Object> namespaces = namespaces(pack);
        Map<Object, Object> locationsBefore = new LinkedHashMap<>(locations), pathsBefore = new LinkedHashMap<>(paths);
        Set<Object> namespacesBefore = Set.copyOf(namespaces);
        switch (kind) {
            case "add" -> add(pack, PREFIX + "function/added.mcfunction", () -> bytes("ADDED"));
            case "reset" -> invoke(kube("VirtualDataPack").getMethod("reset"), pack);
            case "locationMap" -> locations.put(id(KEY), generated(KEY, () -> bytes("REPLACEMENT")));
            case "pathMap" -> paths.put("data/blockharbor_dynamic/function/probe.mcfunction", generated(KEY, () -> bytes("REPLACEMENT")));
            case "namespaces" -> namespaces.add("foreign_namespace");
            default -> throw new AssertionError("Unknown owned mutation");
        }
        Map<String, Object> changed = snapshot(manager); unavailable(changed);
        locations.clear(); locations.putAll(locationsBefore);
        paths.clear(); paths.putAll(pathsBefore); namespaces.clear(); namespaces.addAll(namespacesBefore);
        require(locations.get(id(KEY)) == original, "Restore exact original generated object");
        consume(late, "late-" + kind, KEY, bytes("MUTATION-" + kind));
        Map<String, Object> restored = snapshot(manager); unavailable(restored);
        Object next = manager(pack); consume(resource(next, KEY), "recovered-" + kind, KEY, bytes("MUTATION-" + kind));
        Map<String, Object> recovered = snapshot(next); observed(recovered, 1, 1, 1);
        require(calls.get() == 3, "Mutation auditing must not replay old/new suppliers");
        return row("before", before, "changed", changed, "restored", restored, "recovered", recovered, "calls", calls.get());
    }

    private static Map<String, Object> isolation() throws Throwable {
        AtomicInteger firstCalls = new AtomicInteger(), secondCalls = new AtomicInteger();
        Object firstPack = pack(), secondPack = pack();
        add(firstPack, KEY, () -> { firstCalls.incrementAndGet(); return bytes("ISOLATED-FIRST"); });
        add(secondPack, KEY, () -> { secondCalls.incrementAndGet(); return bytes("ISOLATED-SECOND"); });
        Object first = manager(firstPack), second = manager(secondPack);
        consume(resource(first, KEY), "isolatedFirst", KEY, bytes("ISOLATED-FIRST"));
        consume(resource(second, KEY), "isolatedSecond", KEY, bytes("ISOLATED-SECOND"));
        Map<String, Object> beforeFirst = snapshot(first), beforeSecond = snapshot(second);
        observed(beforeFirst, 1, 1, 1); observed(beforeSecond, 1, 1, 1);
        Object late = resource(first, KEY);
        invoke(kube("VirtualDataPack").getMethod("reset"), firstPack);
        Map<String, Object> afterFirst = snapshot(first), afterSecond = snapshot(second);
        unavailable(afterFirst); require(beforeSecond.equals(afterSecond), "Another manager retains its own accepted evidence");
        consume(late, "isolatedLate", KEY, bytes("ISOLATED-FIRST"));
        unavailable(snapshot(first));
        require(firstCalls.get() == 2 && secondCalls.get() == 1, "Late read belongs only to its original manager");
        return row("beforeFirst", beforeFirst, "beforeSecond", beforeSecond, "afterFirst", afterFirst,
                "afterSecond", afterSecond, "firstCalls", firstCalls.get(), "secondCalls", secondCalls.get());
    }

    private static Map<String, Object> files() throws Throwable {
        Path source = instance.resolve("kubejs/data/blockharbor_dynamic/function/file.mcfunction");
        Files.createDirectories(source.getParent()); Files.write(source, bytes("FILE-ORIGINAL"));
        long fileBefore = diagnostic("dynamicFileOriginalReads"), controlBefore = diagnostic("dynamicControlOriginalReads");
        Object pack = filePack(), manager = manager(pack), selected = resource(manager, FILE_KEY);
        Field generated = field(kube("KubeFileResourcePack"), "generated"); Object firstMap = generated.get(pack);
        require(firstMap instanceof Map<?, ?>, "Original file provider lazily created immutable member map");
        InputStream stream = open(selected);
        Map<String, Object> first = snapshot(manager), repeat = snapshot(manager); observed(first, 2, 2, 1);
        require(first.equals(repeat) && generated.get(pack) == firstMap, "Catalog retains raw control without invoking its closing getter");
        require(diagnostic("dynamicFileOriginalReads") == fileBefore + 1 && diagnostic("dynamicControlOriginalReads") == controlBefore,
                "Both complete catalogs execute neither file nor control supplier");
        Files.write(source, bytes("FILE-EDITED"));
        try (stream) { byte[] actual = stream.readAllBytes(); require(Arrays.equals(actual, bytes("FILE-ORIGINAL")), "Already returned file stream remains immutable"); record("fileOriginal", FILE_KEY, actual); }
        consume(resource(manager, FILE_KEY), "fileEdited", FILE_KEY, bytes("FILE-EDITED"));
        Map<String, Object> edited = snapshot(manager); unavailable(edited);
        Object internal = kube("GeneratedData").getField("INTERNAL_RELOAD").get(null);
        Object controlKey = kube("GeneratedData").getMethod("id").invoke(internal);
        require(((Map<?, ?>) firstMap).get(controlKey) == internal, "Original control marker remains present in provider");
        Object controlPack = filePack(), controlManager = manager(controlPack);
        consume(resource(controlManager, FILE_KEY), "fileBeforeControl", FILE_KEY, bytes("FILE-EDITED"));
        Map<String, Object> beforeControl = snapshot(controlManager); observed(beforeControl, 2, 2, 1);
        Object controlResource = resource(controlManager, CONTROL_KEY);
        require(generated.get(controlPack) == null, "Only genuine INTERNAL_RELOAD lookup invokes original close side effect");
        consume(controlResource, "controlOriginal", CONTROL_KEY, new byte[0]);
        Map<String, Object> controlResult = snapshot(controlManager); unavailable(controlResult);
        Object closePack = filePack(), closeManager = manager(closePack);
        consume(resource(closeManager, FILE_KEY), "fileAfterControl", FILE_KEY, bytes("FILE-EDITED"));
        Map<String, Object> afterControl = snapshot(closeManager); observed(afterControl, 2, 2, 1);
        invoke(kube("KubeFileResourcePack").getMethod("close"), closePack);
        require(generated.get(closePack) == null, "Original close clears provider state");
        Map<String, Object> closed = snapshot(closeManager); unavailable(closed);
        Object deletePack = filePack(), deleteManager = manager(deletePack);
        consume(resource(deleteManager, FILE_KEY), "fileBeforeDelete", FILE_KEY, bytes("FILE-EDITED"));
        Map<String, Object> beforeDelete = snapshot(deleteManager); observed(beforeDelete, 2, 2, 1);
        Files.delete(source); Map<String, Object> deleted = snapshot(deleteManager); unavailable(deleted);
        Object emptyFileManager = manager(filePack()); Map<String, Object> emptyFile = snapshot(emptyFileManager); observed(emptyFile, 1, 1, 1);
        invoke(managerType().getMethod("close"), emptyFileManager);
        Files.write(source, bytes("FILE-EDITED")); Map<String, Object> restored = snapshot(deleteManager); unavailable(restored);
        Object deleteRecoveryManager = manager(filePack());
        consume(resource(deleteRecoveryManager, FILE_KEY), "fileDeleteRecovery", FILE_KEY, bytes("FILE-EDITED"));
        Map<String, Object> deleteRecovery = snapshot(deleteRecoveryManager); observed(deleteRecovery, 2, 2, 1);
        invoke(managerType().getMethod("close"), deleteRecoveryManager);
        Object unreadPack = filePack(), unreadManager = manager(unreadPack), unreadResource = resource(unreadManager, FILE_KEY);
        Map<String, Object> unread = snapshot(unreadManager); partial(unread, 1);
        consume(unreadResource, "fileUnreadLate", FILE_KEY, bytes("FILE-EDITED"));
        Map<String, Object> unreadLate = snapshot(unreadManager); unavailable(unreadLate);
        Object unreadRecoveryManager = manager(filePack());
        consume(resource(unreadRecoveryManager, FILE_KEY), "fileUnreadRecovery", FILE_KEY, bytes("FILE-EDITED"));
        Map<String, Object> unreadRecovery = snapshot(unreadRecoveryManager); observed(unreadRecovery, 2, 2, 1);
        invoke(managerType().getMethod("close"), unreadRecoveryManager);
        require(diagnostic("dynamicFileOriginalReads") == fileBefore + 8 && diagnostic("dynamicControlOriginalReads") == controlBefore + 1,
                "Exactly eight real file opens and one real control open; catalog adds no supplier call");
        return row("first", first, "repeat", repeat, "edited", edited, "beforeControl", beforeControl, "control", controlResult,
                "afterControlRecovery", afterControl, "closed", closed, "beforeDelete", beforeDelete, "deleted", deleted, "emptyFile", emptyFile,
                "restoredOld", restored, "deleteRecovery", deleteRecovery, "unread", unread, "unreadLate", unreadLate,
                "unreadRecovery", unreadRecovery, "controlKey", CONTROL_KEY, "controlMemberRetained", true,
                "captureDidNotCloseProvider", true, "genuineControlLookupClosedProvider", true,
                "genuineCloseClearedProvider", true, "returnedFileStreamIsolated", true,
                "fileSupplierCalls", 8, "controlSupplierCalls", 1, "catalogSupplierCalls", 0);
    }

    private static Map<String, Object> controlProof() throws Throwable {
        Object control = kube("GeneratedData").getField("INTERNAL_RELOAD").get(null);
        Object lazy = kube("GeneratedData").getMethod("data").invoke(control);
        Class<?> lazyType = type("dev.latvian.mods.kubejs.util.Lazy");
        Map<String, Object> results = new LinkedHashMap<>(); AtomicInteger forgedCalls = new AtomicInteger();
        for (String kind : List.of("factory", "expiresAfter", "expires", "cachedValue", "uncachedValue", "missingControl", "replacedControl")) {
            Object pack = filePack(), manager = manager(pack);
            consume(resource(manager, FILE_KEY), "proofBefore-" + kind, FILE_KEY, bytes("FILE-EDITED"));
            Map<String, Object> before = snapshot(manager); observed(before, 2, 2, 1);
            Field generated = field(kube("KubeFileResourcePack"), "generated"); Object originalMap = generated.get(pack);
            Map<String, Object> saved = new LinkedHashMap<>();
            for (String field : List.of("factory", "expiresAfter", "expires", "value", "cached")) saved.put(field, field(lazyType, field).get(lazy));
            Map<String, Object> changed;
            try {
                switch (kind) {
                    case "factory" -> field(lazyType, "factory").set(lazy, (Supplier<byte[]>) () -> { forgedCalls.incrementAndGet(); return new byte[0]; });
                    case "expiresAfter", "expires" -> field(lazyType, kind).set(lazy, 1L);
                    case "cachedValue" -> { field(lazyType, "cached").set(lazy, true); field(lazyType, "value").set(lazy, bytes("FORGED")); }
                    case "uncachedValue" -> { field(lazyType, "cached").set(lazy, false); field(lazyType, "value").set(lazy, new byte[0]); }
                    default -> {
                        Map<Object, Object> replacement = new java.util.HashMap<>((Map<?, ?>) originalMap);
                        if (kind.equals("missingControl")) replacement.remove(id(CONTROL_KEY));
                        else replacement.put(id(CONTROL_KEY), generated(CONTROL_KEY, () -> { forgedCalls.incrementAndGet(); return new byte[0]; }));
                        generated.set(pack, Map.copyOf(replacement));
                    }
                }
                changed = snapshot(manager); unavailable(changed);
            } finally {
                for (Map.Entry<String, Object> entry : saved.entrySet()) field(lazyType, entry.getKey()).set(lazy, entry.getValue());
                generated.set(pack, originalMap);
            }
            Map<String, Object> restored = snapshot(manager); unavailable(restored);
            Object next = manager(filePack());
            consume(resource(next, FILE_KEY), "proofRecovery-" + kind, FILE_KEY, bytes("FILE-EDITED"));
            Map<String, Object> recovered = snapshot(next); observed(recovered, 2, 2, 1);
            invoke(managerType().getMethod("close"), next);
            results.put(kind, row("before", before, "changed", changed, "restored", restored, "recovered", recovered));
        }
        require(forgedCalls.get() == 0, "Neither fake control supplier nor replaced Lazy factory is evaluated by audit");
        return row("cases", results, "forgedSupplierCalls", forgedCalls.get(), "exactControlIdentityAndLazyFields", true);
    }

    private static Map<String, Object> controlRouting() throws Throwable {
        Map<String, Object> results = new LinkedHashMap<>();
        Field generated = field(kube("KubeFileResourcePack"), "generated");
        for (String kind : List.of("override", "filteredOverride", "filterOnly", "reverse")) {
            Object file = filePack(), ordinary = controlDirectoryPack(kind, !kind.equals("filterOnly"), !kind.equals("override"));
            Object manager = kind.equals("reverse") ? manager(ordinary, file) : manager(file, ordinary);
            consume(resource(manager, FILE_KEY), "routingFile-" + kind, FILE_KEY, bytes("FILE-EDITED"));
            Object map = generated.get(file); long controlBefore = diagnostic("dynamicControlOriginalReads");
            Map<String, Object> first = snapshot(manager), repeat = snapshot(manager);
            int resourceCount = kind.equals("filterOnly") ? 1 : 2;
            int stackCount = kind.equals("filterOnly") ? 1 : kind.equals("filteredOverride") ? 2 : 3;
            observed(first, resourceCount, stackCount, 2);
            require(first.equals(repeat) && generated.get(file) == map && diagnostic("dynamicControlOriginalReads") == controlBefore,
                    "Projected routing neither closes the file provider nor evaluates its control supplier");
            Optional<?> actual = (Optional<?>) invoke(managerType().getMethod("getResource", type("net.minecraft.resources.ResourceLocation")), manager, id(CONTROL_KEY));
            boolean filtered = kind.equals("filterOnly"), closes = kind.equals("reverse");
            require(actual.isEmpty() == filtered, "Original manager agrees with projected control filter membership");
            if (actual.isPresent()) consume(actual.get(), "routingWinner-" + kind, CONTROL_KEY, closes ? new byte[0] : bytes("WORLD-CONTROL"));
            require((generated.get(file) == null) == closes, "Only a real KubeFile winning control lookup closes its provider");
            Map<String, Object> after = snapshot(manager);
            if (closes) unavailable(after); else require(first.equals(after), "Ordinary winner/filter leaves accepted KubeFile evidence intact");
            results.put(kind, row("snapshot", first, "repeat", repeat, "afterOriginalLookup", after,
                    "actualWinnerPresent", !filtered, "actualLookupClosedFile", closes, "catalogControlSupplierCalls", 0));
            invoke(managerType().getMethod("close"), manager);
        }
        Object file = filePack(), manager = manager(file);
        consume(resource(manager, FILE_KEY), "routeMutationBefore", FILE_KEY, bytes("FILE-EDITED"));
        Map<String, Object> before = snapshot(manager); observed(before, 2, 2, 1);
        Map<?, ?> namespaces = (Map<?, ?>) field(managerType(), "namespacedManagers").get(manager);
        Object fallback = namespaces.get("kubejs");
        @SuppressWarnings("unchecked") List<Object> entries = (List<Object>) field(fallback.getClass(), "fallbacks").get(fallback);
        List<Object> saved = new ArrayList<>(entries); entries.clear();
        Map<String, Object> changed = snapshot(manager); unavailable(changed);
        entries.addAll(saved); Map<String, Object> restored = snapshot(manager); unavailable(restored);
        Object next = manager(filePack()); consume(resource(next, FILE_KEY), "routeMutationRecovery", FILE_KEY, bytes("FILE-EDITED"));
        Map<String, Object> recovered = snapshot(next); observed(recovered, 2, 2, 1); invoke(managerType().getMethod("close"), next);
        results.put("membershipMutation", row("before", before, "changed", changed, "restored", restored, "recovered", recovered));
        return results;
    }

    private static Object filePack() throws Exception {
        return kube("KubeFileResourcePack").getConstructor(type("net.minecraft.server.packs.PackType")).newInstance(serverData);
    }
    private static long diagnostic(String key) throws Exception {
        Map<?, ?> diagnostics = (Map<?, ?>) typeBootstrap("WorldBridge").getMethod("diagnostics").invoke(null);
        return ((Number) diagnostics.get(key)).longValue();
    }
    private static Object controlDirectoryPack(String name, boolean resource, boolean filter) throws Exception {
        Path directory = Files.createDirectory(root.resolve("owned-control-" + name));
        String metadata = "{\"pack\":{\"pack_format\":48,\"description\":\"Control routing fixture\"}"
                + (filter ? ",\"filter\":{\"block\":[{\"namespace\":\"kubejs\",\"path\":\"__internal[.]reload\"}]}" : "") + "}\n";
        Files.writeString(directory.resolve("pack.mcmeta"), metadata, StandardCharsets.US_ASCII);
        if (resource) {
            Path path = directory.resolve("data/kubejs/__internal.reload"); Files.createDirectories(path.getParent());
            Files.write(path, bytes("WORLD-CONTROL"));
        }
        Class<?> component = type("net.minecraft.network.chat.Component"), source = type("net.minecraft.server.packs.repository.PackSource"),
                compatibility = type("net.minecraft.server.packs.repository.PackCompatibility"), flags = type("net.minecraft.world.flag.FeatureFlagSet");
        Object title = component.getMethod("literal", String.class).invoke(null, "Control routing fixture");
        Class<?> locationType = type("net.minecraft.server.packs.PackLocationInfo"), metadataType = type("net.minecraft.server.packs.repository.Pack$Metadata");
        Object location = locationType.getConstructor(String.class, component, source, Optional.class)
                .newInstance("owned-control-" + name, title, source.getField("BUILT_IN").get(null), Optional.empty());
        Object packMetadata = metadataType.getConstructor(component, compatibility, flags, List.class)
                .newInstance(title, compatibility.getField("COMPATIBLE").get(null), flags.getMethod("of").invoke(null), List.of());
        Class<?> supplier = type("net.minecraft.server.packs.PathPackResources$PathResourcesSupplier");
        Object value = supplier.getConstructor(Path.class).newInstance(directory);
        Object pack = supplier.getMethod("openFull", locationType, metadataType).invoke(value, location, packMetadata);
        require(pack.getClass() == type("net.minecraft.server.packs.PathPackResources"), "Original ordinary directory source");
        return pack;
    }

    private static Map<String, Object> pipelineLoad() throws Throwable {
        AtomicInteger calls = new AtomicInteger();
        Object pack = pack(); add(pack, KEY, () -> { calls.incrementAndGet(); return bytes("PIPELINE"); });
        Object manager = manager(pack);
        Class<?> serverScripts = type("dev.latvian.mods.kubejs.server.ServerScriptManager");
        var scriptsConstructor = serverScripts.getDeclaredConstructor();
        require(scriptsConstructor.trySetAccessible(), "Original server script manager constructor");
        Object scripts = scriptsConstructor.newInstance();
        invoke(serverScripts.getMethod("reloadAndCapture"), scripts);
        Object bus = type("net.neoforged.neoforge.common.NeoForge").getField("EVENT_BUS").get(null);
        invoke(type("net.neoforged.bus.api.IEventBus").getMethod("start"), bus);
        Class<?> layer = type("net.minecraft.server.RegistryLayer"), layered = type("net.minecraft.core.LayeredRegistryAccess");
        Object registries = layer.getMethod("createRegistryAccess").invoke(null);
        registries = layered.getMethod("replaceFrom", Object.class, List.class)
                .invoke(registries, layer.getField("STATIC").get(null), List.of(constructorRegistries()));
        Class<?> resourcesType = type("net.minecraft.server.ReloadableServerResources");
        ExecutorService preparation = Executors.newSingleThreadExecutor(), application = Executors.newSingleThreadExecutor();
        Map<String, Object> result;
        try {
            CompletableFuture<?> future = (CompletableFuture<?>) invoke(resourcesType.getMethod("loadResources",
                    type("net.minecraft.server.packs.resources.ResourceManager"), layered,
                    type("net.minecraft.world.flag.FeatureFlagSet"), type("net.minecraft.commands.Commands$CommandSelection"),
                    int.class, Executor.class, Executor.class), null, manager, registries,
                    type("net.minecraft.world.flag.FeatureFlags").getField("DEFAULT_FLAGS").get(null),
                    type("net.minecraft.commands.Commands$CommandSelection").getField("INTEGRATED").get(null),
                    2, preparation, application);
            Object resources = future.get(60, TimeUnit.SECONDS);
            require(resourcesType.isInstance(resources) && resourcesType.getMethod("kjs$getServerScriptManager").invoke(resources) == scripts,
                    "Original load completion retains captured KubeJS server manager");
            Object library = resourcesType.getMethod("getFunctionLibrary").invoke(resources);
            Object function = ((Optional<?>) library.getClass().getMethod("getFunction", type("net.minecraft.resources.ResourceLocation"))
                    .invoke(library, id(PREFIX + "probe"))).orElseThrow();
            require(function.getClass().getName().equals("net.minecraft.commands.functions.PlainTextFunction"), "Actual compiled function consumer");
            List<?> entries = (List<?>) function.getClass().getMethod("entries").invoke(function);
            List<String> commands = entries.stream().map(Object::toString).toList();
            require(commands.equals(new String(bytes("PIPELINE"), StandardCharsets.UTF_8).lines().toList()), "Original semantic function commands");
            long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(30);
            Map<?, ?> diagnostics;
            do {
                diagnostics = (Map<?, ?>) typeBootstrap("WorldBridge").getMethod("diagnostics").invoke(null);
                if (Long.valueOf(1).equals(diagnostics.get("successfulLoads"))) break;
                require(System.nanoTime() < deadline, "Original load callback completed within its bounded deadline");
                Thread.sleep(5);
            } while (true);
            require(Long.valueOf(0).equals(diagnostics.get("failedLoads")) && Long.valueOf(0).equals(diagnostics.get("cancelledLoads")),
                    "One successful original load without synthetic completion");
            Object effective = diagnostics.get("lastSuccessfulLoadEffectiveResources");
            require(effective instanceof Map<?, ?>, "Automatic load callback supplies effective receipt");
            Map<String, Object> accepted = new LinkedHashMap<>();
            ((Map<?, ?>) effective).forEach((key, value) -> accepted.put((String) key, value));
            observed(accepted, 1, 1, 1);
            require(calls.get() == 1, "Actual function consumer calls supplier once; automatic capture never replays it");
            Object applied = diagnostics.get("appliedResources");
            require(applied instanceof Map<?, ?> value && "unavailable".equals(value.get("status")) && value.get("generation") == null,
                    "Resource loading does not invent a world/server applied generation");
            result = row("snapshot", accepted, "supplierCalls", calls.get(), "functionCommands", commands,
                    "successfulLoads", 1, "failedLoads", 0, "cancelledLoads", 0,
                    "actualResourceLoadCompletion", true, "observerAutomaticCapture", true,
                    "sameCapturedServerManager", true, "manualEmptyDynamicRegistries", true,
                    "manualEventBusStarted", true, "appliedResources", applied);
        } finally {
            preparation.shutdownNow(); application.shutdownNow();
            require(preparation.awaitTermination(10, TimeUnit.SECONDS) && application.awaitTermination(10, TimeUnit.SECONDS),
                    "Owned genuine resource-load executors exited");
        }
        invoke(managerType().getMethod("close"), manager);
        Map<?, ?> afterClose = (Map<?, ?>) typeBootstrap("WorldBridge").getMethod("diagnostics").invoke(null);
        Object effective = afterClose.get("lastSuccessfulLoadEffectiveResources");
        require(effective instanceof Map<?, ?> value && "unavailable".equals(value.get("status")),
                "Closing manager revokes its automatically stored load evidence");
        result.put("closed", effective);
        return result;
    }

    private static Object constructorRegistries() throws Exception {
        Class<?> registry = type("net.minecraft.core.Registry"), key = type("net.minecraft.resources.ResourceKey");
        Map<Object, Object> values = new LinkedHashMap<>();
        for (Object value : (Iterable<?>) type("net.minecraft.core.registries.BuiltInRegistries").getField("REGISTRY").get(null)) {
            values.put(registry.getMethod("key").invoke(value), value);
        }
        // Original loadResources creates these reloadable registries itself.
        // Explicit empty dynamic registries only supply constructor lookups;
        // no WorldLoader, dimension, save or server identity is fabricated.
        Set<Object> reloaded = new java.util.HashSet<>();
        Class<?> loot = type("net.minecraft.world.level.storage.loot.LootDataType");
        try (var types = (java.util.stream.Stream<?>) loot.getMethod("values").invoke(null)) {
            for (Object value : types.toList()) reloaded.add(loot.getMethod("registryKey").invoke(value));
        }
        Class<?> lifecycle = type("com.mojang.serialization.Lifecycle");
        Object stable = lifecycle.getMethod("stable").invoke(null);
        var empty = type("net.minecraft.core.MappedRegistry").getConstructor(key, lifecycle);
        for (var field : type("net.minecraft.core.registries.Registries").getFields()) {
            if (field.getType() == key && java.lang.reflect.Modifier.isStatic(field.getModifiers())) {
                Object registryKey = field.get(null);
                if (!values.containsKey(registryKey) && !reloaded.contains(registryKey)) values.put(registryKey, empty.newInstance(registryKey, stable));
            }
        }
        Object access = type("net.minecraft.core.RegistryAccess$ImmutableRegistryAccess").getConstructor(Map.class).newInstance(values);
        return type("net.minecraft.core.RegistryAccess").getMethod("freeze").invoke(access);
    }

    private static Map<String, Object> malformed() throws Throwable {
        AtomicInteger calls = new AtomicInteger();
        Object pack = pack(); add(pack, KEY, () -> { calls.incrementAndGet(); return bytes("MALFORMED"); });
        map(pack, "pathToData").clear();
        Map<String, Object> value = snapshot(manager(pack)); partial(value, 1);
        require(calls.get() == 0, "Inconsistent original provider maps cannot trigger lazy evaluation");
        return row("snapshot", value, "calls", calls.get());
    }

    private static Map<String, Object> retention() throws Throwable {
        Map<String, Object> baseline = retainedCounts();
        AtomicInteger calls = new AtomicInteger();
        Object pack = pack(); add(pack, KEY, () -> { calls.incrementAndGet(); return bytes("RETENTION"); });
        Object first = manager(pack), late = resource(first, KEY);
        consume(late, "retentionFirst", KEY, bytes("RETENTION"));
        Map<String, Object> accepted = snapshot(first); observed(accepted, 1, 1, 1);
        Map<String, Object> active = retainedCounts(); countDelta(baseline, active, 1);
        invoke(managerType().getMethod("close"), first);
        Map<String, Object> closed = retainedCounts(); countDelta(baseline, closed, 0);
        consume(late, "retentionLate", KEY, bytes("RETENTION"));
        Map<String, Object> rejected = snapshot(first); unavailable(rejected);
        Map<String, Object> afterLate = retainedCounts(); countDelta(baseline, afterLate, 0);
        Object next = manager(pack), fresh = resource(next, KEY);
        consume(fresh, "retentionFresh", KEY, bytes("RETENTION"));
        Map<String, Object> recovered = snapshot(next); observed(recovered, 1, 1, 1);
        Map<String, Object> freshCounts = retainedCounts(); countDelta(baseline, freshCounts, 1);
        invoke(managerType().getMethod("close"), next);
        Map<String, Object> finalCounts = retainedCounts(); countDelta(baseline, finalCounts, 0);
        require(calls.get() == 3, "Close/recovery diagnostics never invoke a supplier");
        // Keep all original game objects alive across the exact release checks.
        // These assertions require synchronous graph cleanup, not timely GC.
        java.lang.ref.Reference.reachabilityFence(List.of(pack, first, next, late, fresh));
        return row("snapshot", accepted, "revoked", rejected, "recovered", recovered, "calls", calls.get(),
                "counts", row("baseline", baseline, "active", active, "closed", closed, "afterLate", afterLate,
                        "fresh", freshCounts, "final", finalCounts), "strongFixtureReferencesHeld", true, "gcTimingAssumed", false);
    }

    private static Map<String, Object> retainedCounts() throws Exception {
        Map<?, ?> diagnostics = (Map<?, ?>) typeBootstrap("WorldBridge").getMethod("diagnostics").invoke(null);
        Map<String, Object> counts = new LinkedHashMap<>();
        for (String key : List.of("dynamicManagers", "dynamicBindings", "dynamicCaptures", "dynamicPacks")) {
            Object value = diagnostics.get(key);
            require(value instanceof Number && ((Number) value).longValue() >= 0, "Bounded retained graph diagnostic: " + key);
            counts.put(key, ((Number) value).longValue());
        }
        return counts;
    }

    private static Map<String, Object> bulkScaling() throws Throwable {
        AtomicInteger calls = new AtomicInteger();
        Object pack = pack();
        for (int index = 0; index < BULK_SIZE; index++) {
            byte[] data = bytes(bulkMarker(index));
            add(pack, bulkKey(index), () -> { calls.incrementAndGet(); return data; });
        }
        Object manager = manager(pack);
        Map<String, Object> before = scaleCounts();
        require(calls.get() == 0, "Building the original bulk provider does not invoke its suppliers");
        for (String key : retainedCounts().keySet()) {
            require(number(before, key) == 0, "Bulk case begins before any actual provider reads: " + key);
        }
        MessageDigest aggregate = MessageDigest.getInstance("SHA-256");
        for (int index = 0; index < BULK_SIZE; index++) {
            String key = bulkKey(index);
            byte[] actual;
            try (InputStream stream = open(resource(manager, key))) { actual = stream.readAllBytes(); }
            require(Arrays.equals(actual, bytes(bulkMarker(index))), "Every original bulk stream returns its own bytes: " + key);
            aggregate.update((key + "\n").getBytes(StandardCharsets.US_ASCII)); aggregate.update(actual);
        }
        Map<String, Object> afterReads = scaleCounts();
        require(number(afterReads, "dynamicFullInventoryScans") - number(before, "dynamicFullInventoryScans") == 1
                && number(afterReads, "dynamicInventoryEntryComparisons") - number(before, "dynamicInventoryEntryComparisons") == BULK_SIZE,
                "A genuine read burst performs one coherent inventory scan, not one per key");
        Map<String, Object> accepted = snapshot(manager); observed(accepted, BULK_SIZE, BULK_SIZE, 1);
        Map<String, Object> afterCapture = scaleCounts(); scaleCapture(afterReads, afterCapture);
        Map<String, Object> repeated = snapshot(manager); observed(repeated, BULK_SIZE, BULK_SIZE, 1);
        Map<String, Object> afterRepeat = scaleCounts(); scaleCapture(afterCapture, afterRepeat);
        require(accepted.equals(repeated) && calls.get() == BULK_SIZE, "Both complete catalog passes preserve every original bulk supplier count");
        for (Map<String, Object> value : List.of(afterReads, afterCapture, afterRepeat)) {
            require(number(value, "dynamicManagers") == 1 && number(value, "dynamicPacks") == 1
                    && number(value, "dynamicBindings") == BULK_SIZE && number(value, "dynamicCaptures") == BULK_SIZE
                    && number(value, "dynamicArrayPruneScans") == number(before, "dynamicArrayPruneScans"),
                    "Catalog lookups add no retained consumer bindings or repeated array sweeps");
        }
        String lastKey = bulkKey(BULK_SIZE - 1);
        Map<Object, Object> locations = map(pack, "locationToData");
        Object lastId = id(lastKey), original = locations.get(lastId);
        locations.put(lastId, generated(lastKey, () -> { calls.incrementAndGet(); return bytes("BULK-FAKE"); }));
        require(locations.size() == BULK_SIZE, "Last-key replacement preserves the original map identity and size");
        Map<String, Object> changed = snapshot(manager); unavailable(changed);
        locations.put(lastId, original);
        Map<String, Object> restored = snapshot(manager); unavailable(restored);
        invoke(managerType().getMethod("close"), manager);
        Map<String, Object> afterRevoke = scaleCounts();
        for (String key : retainedCounts().keySet()) require(number(afterRevoke, key) == 0, "Bulk revocation releases every retained graph: " + key);
        require(calls.get() == BULK_SIZE, "Full validation catches a tail mutation without evaluating its supplier");
        java.lang.ref.Reference.reachabilityFence(List.of(pack, manager, original));
        return row("size", BULK_SIZE, "calls", calls.get(), "aggregateSha256", java.util.HexFormat.of().formatHex(aggregate.digest()),
                "snapshot", accepted, "repeat", repeated, "changed", changed, "restored", restored,
                "lastKey", lastKey, "mapSizeUnchanged", true, "timingThresholdUsed", false,
                "counts", row("before", before, "afterReads", afterReads, "afterCapture", afterCapture,
                        "afterRepeat", afterRepeat, "afterRevoke", afterRevoke));
    }

    private static Map<String, Object> scaleCounts() throws Exception {
        Map<String, Object> values = retainedCounts();
        Map<?, ?> diagnostics = (Map<?, ?>) typeBootstrap("WorldBridge").getMethod("diagnostics").invoke(null);
        for (String key : List.of("dynamicFullInventoryScans", "dynamicInventoryEntryComparisons", "dynamicArrayPruneScans")) {
            Object value = diagnostics.get(key);
            require(value instanceof Number && ((Number) value).longValue() >= 0, "Actual bounded traversal counter: " + key);
            values.put(key, ((Number) value).longValue());
        }
        return values;
    }
    private static void scaleCapture(Map<String, Object> before, Map<String, Object> after) {
        long scans = number(after, "dynamicFullInventoryScans") - number(before, "dynamicFullInventoryScans");
        long compared = number(after, "dynamicInventoryEntryComparisons") - number(before, "dynamicInventoryEntryComparisons");
        require(scans >= 1 && scans <= 2 && compared >= BULK_SIZE && compared <= 6L * BULK_SIZE,
                "Full seal and validation remain bounded through original stack/winner catalog lookups: " + before + " -> " + after);
    }
    private static long number(Map<String, Object> value, String key) { return ((Number) value.get(key)).longValue(); }
    private static String bulkMarker(int index) { return "BULK-" + String.format(java.util.Locale.ROOT, "%04d", index); }
    private static String bulkKey(int index) { return PREFIX + "function/bulk_" + String.format(java.util.Locale.ROOT, "%04d", index) + ".mcfunction"; }

    private static void countDelta(Map<String, Object> before, Map<String, Object> after, long delta) {
        for (String key : before.keySet()) {
            require(((Number) after.get(key)).longValue() - ((Number) before.get(key)).longValue() == delta,
                    "Exact synchronous manager graph release: " + key + " before=" + before + " after=" + after);
        }
    }

    private static Map<String, Object> throwingClose() throws Throwable {
        RuntimeException marker = new IllegalStateException("owned unknown provider close failure");
        AtomicInteger calls = new AtomicInteger(), closes = new AtomicInteger();
        Object unknown = Proxy.newProxyInstance(loader, new Class<?>[] { type("net.minecraft.server.packs.PackResources") },
                (proxy, method, args) -> switch (method.getName()) {
                    case "close" -> { closes.incrementAndGet(); throw marker; }
                    case "getNamespaces" -> Set.of();
                    case "packId", "toString" -> "owned-throwing-close";
                    case "hashCode" -> System.identityHashCode(proxy);
                    case "equals" -> proxy == args[0];
                    case "isBuiltin" -> false;
                    default -> null;
                });
        Object pack = pack(); add(pack, KEY, () -> { calls.incrementAndGet(); return bytes("CLOSE"); });
        Object manager = manager(unknown, pack), resource = resource(manager, KEY);
        consume(resource, "beforeThrowingClose", KEY, bytes("CLOSE"));
        Map<String, Object> before = snapshot(manager); partial(before, 1);
        require(Integer.valueOf(2).equals(before.get("providerCount")), "Unknown pack remains in complete provider inventory");
        try { invoke(managerType().getMethod("close"), manager); throw new AssertionError("Original close did not fail"); }
        catch (RuntimeException error) { require(error == marker, "Original close exception instance remains identical"); }
        Map<String, Object> after = snapshot(manager); unavailable(after);
        consume(resource, "afterThrowingClose", KEY, bytes("CLOSE"));
        Map<String, Object> late = snapshot(manager); unavailable(late);
        Object next = manager(pack); consume(resource(next, KEY), "newAfterThrowingClose", KEY, bytes("CLOSE"));
        Map<String, Object> recovered = snapshot(next); observed(recovered, 1, 1, 1);
        require(calls.get() == 3 && closes.get() == 1, "Original throw/late-read call counts");
        return row("before", before, "after", after, "late", late, "recovered", recovered,
                "supplierCalls", calls.get(), "closeCalls", closes.get(), "sameException", true);
    }

    private static Object pack() throws Exception {
        Class<?> stage = kube("GeneratedDataStage");
        return kube("VirtualDataPack").getConstructor(stage, Supplier.class)
                .newInstance(stage.getField("AFTER_MODS").get(null), (Supplier<Object>) () -> null);
    }
    private static Object generated(String key, Supplier<?> supplier) throws Exception {
        return kube("GeneratedData").getConstructor(type("net.minecraft.resources.ResourceLocation"), Supplier.class).newInstance(id(key), supplier);
    }
    private static Object add(Object pack, String key, Supplier<byte[]> supplier) throws Throwable { return addRaw(pack, key, supplier); }
    private static Object addRaw(Object pack, String key, Supplier<?> supplier) throws Throwable {
        Object value = generated(key, supplier); invoke(kube("VirtualResourcePack").getMethod("add", kube("GeneratedData")), pack, value); return value;
    }
    private static Object manager(Object... packs) throws Exception {
        Class<?> manager = managerType();
        require(manager.getClassLoader() == loader && "minecraft".equals(manager.getModule().getName()), "Original Minecraft resource manager");
        return manager.getConstructor(type("net.minecraft.server.packs.PackType"), List.class).newInstance(serverData, List.of(packs));
    }
    private static Object resource(Object manager, String key) throws Throwable {
        Optional<?> value = (Optional<?>) invoke(managerType().getMethod("getResource", type("net.minecraft.resources.ResourceLocation")), manager, id(key));
        require(value.isPresent(), "Original resource lookup: " + key); return value.orElseThrow();
    }
    private static List<?> stack(Object manager, String key) throws Throwable {
        return (List<?>) invoke(managerType().getMethod("getResourceStack", type("net.minecraft.resources.ResourceLocation")), manager, id(key));
    }
    private static InputStream open(Object resource) throws Throwable {
        return (InputStream) invoke(type("net.minecraft.server.packs.resources.Resource").getMethod("open"), resource);
    }
    private static void consume(Object resource, String label, String key, byte[] expected) throws Throwable {
        byte[] actual; try (InputStream stream = open(resource)) { actual = stream.readAllBytes(); }
        require(Arrays.equals(actual, expected), "Original stream returned exact bytes: " + label); record(label, key, actual);
    }
    private static void record(String label, String key, byte[] data) throws Exception {
        reads.add(row("label", label, "key", key, "size", data.length,
                "sha256", java.util.HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(data)),
                "text", new String(data, StandardCharsets.UTF_8)));
    }
    private static Map<String, Object> snapshot(Object manager) throws Throwable {
        Object result = invoke(capture, activeWorld, manager);
        Map<String, Object> value = new LinkedHashMap<>();
        for (String key : List.of("status", "digest", "resourceCount", "stackCount", "providerCount", "unknownProviders")) {
            value.put(key, result.getClass().getMethod(key).invoke(result));
        }
        return value;
    }
    private static void observed(Map<String, Object> value, int resources, int stacks, int providers) {
        require("observed".equals(value.get("status")) && Integer.valueOf(resources).equals(value.get("resourceCount"))
                && Integer.valueOf(stacks).equals(value.get("stackCount")) && Integer.valueOf(providers).equals(value.get("providerCount"))
                && Integer.valueOf(0).equals(value.get("unknownProviders")), "Exact captured provider receipt: " + value);
    }
    private static void partial(Map<String, Object> value, int unknown) {
        require("partial".equals(value.get("status")) && Integer.valueOf(unknown).equals(value.get("unknownProviders"))
                && Integer.valueOf(0).equals(value.get("resourceCount")) && Integer.valueOf(0).equals(value.get("stackCount")),
                "Incomplete provider exposes no resource rows: " + value);
    }
    private static void unavailable(Map<String, Object> value) {
        require("unavailable".equals(value.get("status")) && value.entrySet().stream()
                .filter(row -> !row.getKey().equals("status")).allMatch(row -> row.getValue() == null), "Revoked manager remains terminal: " + value);
    }
    @SuppressWarnings("unchecked")
    private static Map<Object, Object> map(Object pack, String name) throws Exception { return (Map<Object, Object>) field(kube("VirtualResourcePack"), name).get(pack); }
    @SuppressWarnings("unchecked")
    private static Set<Object> namespaces(Object pack) throws Exception { return (Set<Object>) field(kube("VirtualResourcePack"), "namespaces").get(pack); }
    private static Field field(Class<?> owner, String name) throws Exception {
        Field field = owner.getDeclaredField(name); require(field.trySetAccessible(), "Controlled fixture field: " + name); return field;
    }
    private static Object id(String value) throws Exception { return type("net.minecraft.resources.ResourceLocation").getMethod("parse", String.class).invoke(null, value); }
    private static byte[] bytes(String marker) { return ("say " + marker + " " + System.getProperty("proof.dynamic.slot") + "\n").getBytes(StandardCharsets.UTF_8); }
    private static Class<?> managerType() throws Exception { return type("net.minecraft.server.packs.resources.MultiPackResourceManager"); }
    private static Class<?> kube(String name) throws Exception { return type("dev.latvian.mods.kubejs.script.data." + name); }
    private static Class<?> type(String name) throws Exception { return Class.forName(name, true, loader); }
    private static Class<?> typeBootstrap(String name) throws Exception { return Class.forName("blockharbor.execution.world.bridge." + name, false, null); }
    private static Object invoke(Method method, Object owner, Object... args) throws Throwable {
        try { return method.invoke(owner, args); } catch (InvocationTargetException failure) { throw failure.getCause(); }
    }
    private static Map<String, Object> row(Object... pairs) {
        Map<String, Object> row = new LinkedHashMap<>();
        for (int i = 0; i < pairs.length; i += 2) row.put((String) pairs[i], pairs[i + 1]);
        return row;
    }
    private static void require(boolean value, String message) {
        if (value) return;
        if (activeWorld != null) {
            try { message += "\n" + JSON.toJson(typeBootstrap("WorldBridge").getMethod("diagnostics").invoke(null)); }
            catch (Exception unavailable) { message += "\nObserver diagnostics: " + unavailable.getClass().getName(); }
        }
        throw new AssertionError(message);
    }
}
