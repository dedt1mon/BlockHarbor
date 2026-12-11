package blockharbor.worldfixture.boot;

import cpw.mods.cl.JarModuleFinder;
import cpw.mods.cl.ModuleClassLoader;
import cpw.mods.jarhandling.JarContents;
import cpw.mods.jarhandling.JarMetadata;
import cpw.mods.jarhandling.SecureJar;
import java.lang.module.ModuleDescriptor;
import java.lang.module.ModuleFinder;
import java.lang.management.ManagementFactory;
import java.lang.reflect.Constructor;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicReference;

/** Genuine pinned event definitions and module loader; no positive Minecraft behavior is supplied. */
public final class WorldProducerBoot {
    private static final String EVENTS = "net.neoforged.neoforge.client.event.";
    private WorldProducerBoot() { }

    public static void main(String[] args) throws Exception {
        if (args.length != 3) throw new AssertionError("Expected a private lease, result path and acceptance mode");
        Path root = Path.of(args[0]).toRealPath(), result = Path.of(args[1]);
        Class<?> bridge = Class.forName("blockharbor.execution.world.bridge.WorldBridge", true, null);
        if (args[2].equals("refused")) {
            Map<?, ?> refused = diagnostics(bridge);
            require(Boolean.FALSE.equals(refused.get("started")) || Boolean.TRUE.equals(refused.get("disabled")),
                    "Changed startup input retained an enabled observer");
            require(!Files.exists(root.resolve("world-observation.json")), "Refused startup wrote a status");
            Files.writeString(result, "{\"status\":\"passed\",\"mode\":\"refused\",\"gameContinued\":true}\n", StandardCharsets.US_ASCII);
            return;
        }
        require(args[2].equals("producer"), "Unknown acceptance mode");
        companions();
        Map<?, ?> initial = diagnostics(bridge);
        require(Boolean.TRUE.equals(initial.get("started")) && Boolean.FALSE.equals(initial.get("disabled"))
                && number(initial, "sequence") == 1, "The real startup agent did not bind its immutable descriptor");
        Path libs = root.resolve("inputs/l");
        Path producer = libs.resolve("net/neoforged/neoforge/21.1.267/neoforge-21.1.267-universal.jar");
        Path patched = libs.resolve("net/neoforged/neoforge/21.1.267/neoforge-21.1.267-client.jar");
        Path srg = libs.resolve("net/minecraft/client/1.21.1-20240808.144430/client-1.21.1-20240808.144430-srg.jar");
        Path extra = libs.resolve("net/minecraft/client/1.21.1-20240808.144430/client-1.21.1-20240808.144430-extra.jar");
        var jars = new ArrayList<SecureJar>();
        jars.add(named(JarContents.of(producer), "neoforge"));
        jars.add(named(JarContents.of(List.of(srg, extra, patched)), "minecraft"));
        for (String dependency : Files.readAllLines(root.resolve("layer.list"), StandardCharsets.UTF_8)) {
            jars.add(SecureJar.from(libs.resolve(dependency)));
        }
        var finder = JarModuleFinder.of(jars.toArray(SecureJar[]::new));
        var configuration = ModuleLayer.boot().configuration().resolveAndBind(
                finder, ModuleFinder.ofSystem(), jars.stream().map(SecureJar::name).toList());
        var loader = new ModuleClassLoader("WORLD-ACCEPTANCE", configuration,
                List.of(ModuleLayer.boot()), ClassLoader.getSystemClassLoader());
        var controller = ModuleLayer.defineModules(configuration, List.of(ModuleLayer.boot()), ignored -> loader);
        Thread.currentThread().setContextClassLoader(loader);
        Class<?> minecraft = Class.forName("net.minecraft.client.Minecraft", false, loader);
        Class<?> hooks = Class.forName("net.neoforged.neoforge.client.ClientHooks", false, loader);
        require(minecraft.getModule().getName().equals("minecraft") && hooks.getModule().getName().equals("neoforge")
                && hooks.getClassLoader() == minecraft.getClassLoader()
                && hooks.getModule().getLayer() == controller.layer(), "Actual producer class definitions lost their named module binding");
        Class<?> post = Class.forName(EVENTS + "ClientTickEvent$Post", true, loader);
        Class<?> login = Class.forName(EVENTS + "ClientPlayerNetworkEvent$LoggingIn", true, loader);
        Class<?> logout = Class.forName(EVENTS + "ClientPlayerNetworkEvent$LoggingOut", true, loader);
        Constructor<?> postConstructor = post.getConstructor();
        Class<?>[] signature = {Class.forName("net.minecraft.client.multiplayer.MultiPlayerGameMode", false, loader),
                Class.forName("net.minecraft.client.player.LocalPlayer", false, loader),
                Class.forName("net.minecraft.network.Connection", false, loader)};
        Constructor<?> loginConstructor = login.getConstructor(signature), logoutConstructor = logout.getConstructor(signature);
        Map<?, ?> bound = diagnostics(bridge);
        require(Boolean.TRUE.equals(bound.get("producerBound")) && Boolean.TRUE.equals(bound.get("clientBound"))
                && number(bound, "secureClasses") == 3 && number(bound, "patchedClasses") == 3
                && Boolean.FALSE.equals(bound.get("disabled")), "Pinned event rewrite or genuine union proof was not executed");
        byte[] previous = Files.readAllBytes(root.resolve("world-observation.json"));
        Object tickObject = postConstructor.newInstance();
        Object loginObject = loginConstructor.newInstance(new Object[] {null, null, null});
        Object logoutObject = logoutConstructor.newInstance(new Object[] {null, null, null});
        require(tickObject.getClass() == post && loginObject.getClass() == login && logoutObject.getClass() == logout,
                "The event constructors did not preserve their original return behavior");
        require(login.getMethod("getConnection").invoke(loginObject) == null
                && logout.getMethod("getConnection").invoke(logoutObject) == null,
                "The event constructor rewrite changed original stored fields");
        // A direct bridge call and an unrelated thread's real Post constructor
        // must never be confused with ClientHooks -> actual Minecraft.tick.
        bridge.getMethod("tick").invoke(null);
        bridge.getMethod("login", Object.class).invoke(null, new Object());
        bridge.getMethod("logout").invoke(null);
        AtomicReference<Throwable> error = new AtomicReference<>();
        Thread background = new Thread(() -> {
            try { Thread.sleep(1100); postConstructor.newInstance(); }
            catch (Throwable failure) { error.set(failure); }
        }, "owned-untrusted-event-thread");
        background.start(); background.join(5000);
        require(!background.isAlive() && error.get() == null, "An observer callback interrupted an unrelated caller");
        Map<?, ?> finalState = diagnostics(bridge);
        require(Boolean.FALSE.equals(finalState.get("disabled")) && number(finalState, "acceptedCallbacks") == 0
                && number(finalState, "rejectedCallbacks") == 7 && number(finalState, "sequence") == 1,
                "Untrusted constructors or direct callbacks advanced observation freshness");
        require(Arrays.equals(previous, Files.readAllBytes(root.resolve("world-observation.json"))),
                "An untrusted event modified the atomic report");
        String json = "{\"status\":\"passed\",\"mode\":\"producer\",\"actualPinnedEventDefinitions\":3,"
                + "\"actualClientHooksDefinedWithoutInitialization\":true,\"secureClassProofs\":3,"
                + "\"producerModule\":\"neoforge\",\"clientModule\":\"minecraft\",\"sameGenuineModuleClassLoader\":true,"
                + "\"startupAgentOrder\":[\"world\",\"config\",\"mod\"],\"configCompanionActive\":true,\"modCompanionStarted\":true,"
                + "\"companionConsumerTransitions\":\"NOT_RUN\","
                + "\"constructorsPreserved\":true,\"acceptedCallbacks\":0,\"rejectedCallbacks\":7,\"sequence\":1,"
                + "\"backgroundCannotRefresh\":true,\"minecraft\":\"NOT_RUN\",\"clientBodies\":\"owned-link-only\"}\n";
        Files.writeString(result, json, StandardCharsets.US_ASCII);
        System.out.println("PASS: actual pinned NeoForge event constructors preserve behavior and reject untrusted callers");
    }

    private static SecureJar named(JarContents contents, String name) {
        ModuleDescriptor descriptor = ModuleDescriptor.newAutomaticModule(name).packages(contents.getPackages()).build();
        return SecureJar.from(contents, new JarMetadata() {
            @Override public String name() { return name; }
            @Override public String version() { return null; }
            @Override public ModuleDescriptor descriptor() { return descriptor; }
        });
    }
    private static void companions() throws Exception {
        List<String> arguments = ManagementFactory.getRuntimeMXBean().getInputArguments().stream()
                .filter(value -> value.startsWith("-javaagent:")).toList();
        require(arguments.size() == 3 && arguments.get(0).contains("world-observer.jar=")
                && arguments.get(1).contains("config-route.jar=") && arguments.get(2).contains("mod-route.jar="),
                "Owned startup-agent order differs from the product recipe");
        Class<?> config = Class.forName("blockharbor.execution.config.bridge.ConfigBridge", false, null);
        var active = config.getDeclaredField("active");
        require(active.trySetAccessible() && active.get(null) != null,
                "The config companion did not finish descriptor verification and transformer startup");
        Class<?> mods = Class.forName("blockharbor.execution.ModRouteAgent", false, ClassLoader.getSystemClassLoader());
        var started = mods.getDeclaredField("STARTED");
        require(started.trySetAccessible() && ((java.util.concurrent.atomic.AtomicBoolean) started.get(null)).get(),
                "The mod companion did not execute its non-returning-on-failure premain");
    }
    private static Map<?, ?> diagnostics(Class<?> bridge) throws Exception {
        return (Map<?, ?>) bridge.getMethod("diagnostics").invoke(null);
    }
    private static long number(Map<?, ?> value, String name) { return ((Number) value.get(name)).longValue(); }
    private static void require(boolean value, String message) { if (!value) throw new AssertionError(message); }
}
