package blockharbor.scriptfixture;

import cpw.mods.cl.JarModuleFinder;
import cpw.mods.cl.ModuleClassLoader;
import cpw.mods.jarhandling.JarContents;
import cpw.mods.jarhandling.JarMetadata;
import cpw.mods.jarhandling.SecureJar;
import java.lang.module.ModuleDescriptor;
import java.lang.module.ModuleFinder;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;

/** Original released ScriptFile + Rhino evaluator in an isolated genuine module layer. */
public final class ScriptConsumerBoot {
    private static final String SCRIPT = "dev.latvian.mods.kubejs.script.";
    private static final String LIB = "net/minecraft/client/1.21.1-20240808.144430/client-1.21.1-20240808.144430-";
    private ScriptConsumerBoot() { }

    public static void main(String[] args) throws Exception {
        if (args.length != 3) throw new AssertionError("Expected lease, result and mode");
        Path root = Path.of(args[0]).toRealPath(), result = Path.of(args[1]);
        String mode = args[2];
        Path inputs = root.resolve("inputs"), libraries = inputs.resolve("l");
        var jars = new ArrayList<SecureJar>();
        Path provider = mode.equals("foreign-provider") ? root.resolve("foreign-KubeJS.jar")
                : inputs.resolve("m/kubejs-neoforge-2101.7.2-build.381.jar");
        jars.add(named(JarContents.of(provider), mode.equals("wrong-module") ? "owned_wrong_kubejs" : "kubejs"));
        jars.add(named(JarContents.of(inputs.resolve("m/rhino-2101.2.7-build.81.jar")), "rhino"));
        for (String relative : Files.readAllLines(root.resolve("nested.list"), StandardCharsets.US_ASCII)) {
            jars.add(SecureJar.from(inputs.resolve(relative)));
        }
        jars.add(named(JarContents.of(libraries.resolve("net/neoforged/neoforge/21.1.267/neoforge-21.1.267-universal.jar")), "neoforge"));
        jars.add(named(JarContents.of(List.of(libraries.resolve(LIB + "srg.jar"), libraries.resolve(LIB + "extra.jar"),
                libraries.resolve("net/neoforged/neoforge/21.1.267/neoforge-21.1.267-client.jar"))), "minecraft"));
        for (String relative : Files.readAllLines(root.resolve("layer.list"), StandardCharsets.UTF_8)) {
            jars.add(SecureJar.from(inputs.resolve(relative)));
        }
        var finder = JarModuleFinder.of(jars.toArray(SecureJar[]::new));
        var configuration = ModuleLayer.boot().configuration().resolveAndBind(
                finder, ModuleFinder.ofSystem(), jars.stream().map(SecureJar::name).toList());
        var loader = new ModuleClassLoader("SCRIPT-CONSUMER-ACCEPTANCE", configuration,
                List.of(ModuleLayer.boot()), ClassLoader.getSystemClassLoader());
        var controller = ModuleLayer.defineModules(configuration, List.of(ModuleLayer.boot()), ignored -> loader);
        Thread.currentThread().setContextClassLoader(loader);
        Path source = Path.of(Files.readString(root.resolve("source.path"), StandardCharsets.UTF_8));
        Path instance = source.getParent().getParent().getParent();
        Class.forName("net.neoforged.fml.loading.FMLPaths", true, loader).getMethod("loadAbsolutePaths", Path.class).invoke(null, instance);
        Files.writeString(root.resolve("consumer-provider-attempt"), "defining genuine KubeJS", StandardCharsets.US_ASCII);
        Class<?> fileType = Class.forName(SCRIPT + "ScriptFile", true, loader);
        if (mode.equals("foreign-provider") || mode.equals("wrong-module")) {
            Class<?> bridge = Class.forName("blockharbor.execution.script.bridge.ScriptBridge", false, null);
            Map<?, ?> diagnostics = (Map<?, ?>) bridge.getMethod("diagnostics").invoke(null);
            require(Boolean.TRUE.equals(diagnostics.get("disabled")), "Foreign engine origin did not revoke observer authority");
            Files.writeString(root.resolve("negative-proof.json"), "{\"originRejected\":true}\n", StandardCharsets.US_ASCII);
            throw new IllegalStateException("Rejected engine origin confirmed");
        }
        Class<?> infoType = Class.forName(SCRIPT + "ScriptFileInfo", true, loader);
        Class<?> packType = Class.forName(SCRIPT + "ScriptPack", true, loader);
        Class<?> packInfoType = Class.forName(SCRIPT + "ScriptPackInfo", true, loader);
        Class<?> managerType = Class.forName(SCRIPT + "ScriptManager", true, loader);
        Class<?> scopeType = Class.forName(SCRIPT + "ScriptType", true, loader);
        Object manager = managerType.getConstructor(scopeType).newInstance(scopeType.getField("STARTUP").get(null));
        Object packInfo = packInfoType.getConstructor(String.class, String.class).newInstance("kubejs", "startup_scripts");
        Object pack = packType.getConstructor(managerType, packInfoType).newInstance(manager, packInfo);
        Object info = infoType.getConstructor(packInfoType, Path.class, String.class).newInstance(packInfo, source, "selected.js");
        require(fileType.getModule().getName().equals("kubejs") && fileType.getClassLoader() == loader
                && fileType.getModule().getLayer() == controller.layer(), "Consumer lost genuine named-loader binding");
        String expected = Files.readString(root.resolve("expected.txt"), StandardCharsets.UTF_8);
        Object first = fileType.getConstructor(packType, infoType).newInstance(pack, info);
        require(text(fileType, first).equals(expected), "Actual ScriptFile did not consume selected processed lines");
        require(fileType.getMethod("getPriority").invoke(first).equals(12), "Genuine constructor did not parse selected script directives");
        require(fileType.getMethod("skipLoading").invoke(first).equals(""), "Genuine skipLoading unexpectedly rejected selected script");
        Class<?> factoryType = Class.forName(SCRIPT + "KubeJSContextFactory", true, loader);
        Class<?> contextType = Class.forName(SCRIPT + "KubeJSContext", true, loader);
        Object factory = factoryType.getConstructor(managerType).newInstance(manager);
        Object context = contextType.getConstructor(factoryType).newInstance(factory);
        Method load = fileType.getMethod("load", contextType);
        load.invoke(first, context);
        require(((String[]) fileType.getField("lines").get(first)).length == 0, "Genuine evaluation did not clear consumed lines");
        Class<?> scriptable = Class.forName("dev.latvian.mods.rhino.Scriptable", true, loader);
        Object scope = contextType.getField("topLevelScope").get(context);
        Object marker = contextType.getMethod("evaluateString", scriptable, String.class, String.class, int.class, Object.class)
                .invoke(context, scope, "marker", "owned-confirmation", 1, null);
        String expectedMarker = Files.readString(root.resolve("marker.txt"), StandardCharsets.US_ASCII);
        require(expectedMarker.equals(marker), "Actual Rhino evaluator did not execute selected source bytes");
        require(contextType.getSuperclass().getModule().getName().equals("rhino"), "Evaluator lost its genuine Rhino module");
        int reads = 1, evaluations = 1;
        if (mode.equals("wait")) {
            Class<?> bridge = Class.forName("blockharbor.execution.script.bridge.ScriptBridge", false, null);
            try {
                bridge.getMethod("readLines", Path.class).invoke(null, source);
                throw new AssertionError("A direct bridge call impersonated the genuine ScriptFile constructor");
            } catch (InvocationTargetException error) {
                require(error.getCause() instanceof java.io.IOException, "Unexpected spoof-call failure");
            }
            checkpoint(root, "consumer-ready", "consumer-go");
            Object changed = fileType.getConstructor(packType, infoType).newInstance(pack, info);
            require(text(fileType, changed).equals(expected), "Fresh actual ScriptFile read replaced original bytes");
            load.invoke(changed, context);
            reads++; evaluations++;
            checkpoint(root, "consumer-reloaded", "consumer-deleted");
            require(!Files.exists(source), "Original source was not removed before delayed read");
            Object deleted = fileType.getConstructor(packType, infoType).newInstance(pack, info);
            require(text(fileType, deleted).equals(expected), "Fresh actual ScriptFile lost private bytes after source deletion");
            load.invoke(deleted, context);
            reads++; evaluations++;
            Path unselected = source.resolveSibling("unselected.js");
            Object unselectedInfo = infoType.getConstructor(packInfoType, Path.class, String.class).newInstance(packInfo, unselected, "unselected.js");
            Object unselectedFile = fileType.getConstructor(packType, infoType).newInstance(pack, unselectedInfo);
            require(text(fileType, unselectedFile).equals("var unselectedMarker = 'UNCHANGED';"), "Unselected source was substituted");
            Map<?, ?> diagnostics = (Map<?, ?>) bridge.getMethod("diagnostics").invoke(null);
            require(Boolean.TRUE.equals(diagnostics.get("started")) && Boolean.FALSE.equals(diagnostics.get("disabled"))
                    && ((Number) diagnostics.get("routed")).intValue() == 3 && ((Number) diagnostics.get("ignored")).intValue() == 1,
                    "Production bridge rejected the actual original consumer");
        } else require(mode.equals("once"), "Unknown consumer mode");
        String json = "{\"status\":\"passed\",\"genuineScriptFile\":true,\"genuineRhinoEvaluation\":true,"
                + "\"selectedReads\":" + reads + ",\"evaluations\":" + evaluations + ",\"kubejsModule\":\"kubejs\","
                + "\"rhinoModule\":\"rhino\",\"sameGenuineModuleClassLoader\":true,\"stockPluginDiscovery\":false,"
                + "\"stockManagerReload\":false,\"mixinsBootstrapped\":false,\"minecraftMainInvoked\":false,"
                + "\"worldOpened\":false,\"emptyMinecraftStubs\":false}\n";
        Files.writeString(result, json, StandardCharsets.US_ASCII);
        System.out.println("PASS: genuine KubeJS ScriptFile and Rhino evaluated selected bytes " + evaluations + " times");
    }

    private static String text(Class<?> type, Object file) throws Exception {
        return String.join("\n", (String[]) type.getField("lines").get(file));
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
