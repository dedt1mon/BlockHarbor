package blockharbor.modfixture.probe;

import com.google.gson.Gson;
import cpw.mods.cl.ModuleClassLoader;
import cpw.mods.jarhandling.JarContents;
import cpw.mods.cl.JarModuleFinder;
import cpw.mods.jarhandling.SecureJar;
import cpw.mods.modlauncher.api.ITransformationService;
import cpw.mods.modlauncher.api.NamedPath;
import java.lang.module.ModuleFinder;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.time.Duration;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.ServiceLoader;
import net.neoforged.fml.ModLoadingIssue;
import net.neoforged.fml.loading.FMLPaths;
import net.neoforged.fml.loading.ModDirTransformerDiscoverer;
import net.neoforged.fml.loading.moddiscovery.ModFile;
import net.neoforged.fml.loading.moddiscovery.locators.JarInJarDependencyLocator;
import net.neoforged.fml.loading.moddiscovery.locators.ModsFolderLocator;
import net.neoforged.fml.loading.moddiscovery.readers.JarModsDotTomlModFileReader;
import net.neoforged.fml.loading.moddiscovery.readers.NestedLibraryModReader;
import net.neoforged.neoforgespi.locating.IDiscoveryPipeline;
import net.neoforged.neoforgespi.locating.IModFile;
import net.neoforged.neoforgespi.locating.IncompatibleFileReporting;
import net.neoforged.neoforgespi.locating.ModFileDiscoveryAttributes;

/**
 * Exercises upstream scanners/readers, with an owned pipeline that records their
 * genuine IModFile objects. It is intentionally not a Minecraft game bootstrap.
 */
public final class RouteProbe {
    private RouteProbe() {}

    private static void require(boolean condition, String text) {
        if (!condition) throw new IllegalStateException(text);
    }

    private static void write(Path target, Map<String, Object> fields) throws Exception {
        Path temporary = target.resolveSibling(target.getFileName() + ".part");
        Files.writeString(temporary, new Gson().toJson(fields) + "\n");
        Files.move(temporary, target, StandardCopyOption.ATOMIC_MOVE);
    }

    private static void waitFor(Path signal) throws Exception {
        long deadline = System.nanoTime() + Duration.ofSeconds(60).toNanos();
        while (!Files.exists(signal)) {
            if (System.nanoTime() >= deadline) throw new IllegalStateException("Parent did not release read gate");
            Thread.sleep(20);
        }
    }

    private static ModuleLayer layer(List<SecureJar> jars, String name) {
        ModuleLayer parent = RouteProbe.class.getModule().getLayer();
        var configuration = parent.configuration().resolveAndBind(
                JarModuleFinder.of(jars.toArray(SecureJar[]::new)), ModuleFinder.of(),
                jars.stream().map(SecureJar::name).toList());
        var loader = new ModuleClassLoader(name, configuration, List.of(parent), RouteProbe.class.getClassLoader());
        return ModuleLayer.defineModules(configuration, List.of(parent), ignored -> loader).layer();
    }

    private static String origin(Class<?> type) {
        return type.getProtectionDomain().getCodeSource().getLocation().toExternalForm();
    }

    public static void run(String[] args) throws Exception {
        Path control = Path.of(args[0]).toRealPath();
        Path game = Path.of(args[1]).toRealPath();
        Path privateMods = Path.of(args[2]).toRealPath();
        boolean empty = args[3].equals("empty");
        Map<String, Object> ready = new LinkedHashMap<>();
        // The transformer must run before this upstream class initializer. The
        // scanner itself calls FMLPaths.loadAbsolutePaths + FMLConfig.load.
        var discoverer = new ModDirTransformerDiscoverer();
        List<NamedPath> early = discoverer.candidates(game, "forgeclient");
        require(FMLPaths.MODSDIR.get().equals(privateMods), "Wrong FML MODSDIR");
        require(FMLPaths.MODSDIR.relative().equals(privateMods), "Wrong early FML MODSDIR");
        require(FMLPaths.GAMEDIR.get().equals(game), "Game directory was relocated");
        require(FMLPaths.CONFIGDIR.get().equals(game.resolve("config")), "Config was relocated");
        require("fml_loader".equals(FMLPaths.class.getModule().getName()), "FML module identity differs");
        require("MC-BOOTSTRAP".equals(FMLPaths.class.getClassLoader().getName()), "FML loader identity differs");
        require(origin(FMLPaths.class).startsWith("union:"), "FML did not use a union CodeSource");
        ready.put("fmlOrigin", origin(FMLPaths.class));
        ready.put("fmlModule", FMLPaths.class.getModule().getName());
        ready.put("fmlClassLoader", FMLPaths.class.getClassLoader().getName());
        ready.put("javaHome", System.getProperty("java.home"));
        ready.put("processCommand", ProcessHandle.current().info().command().orElseThrow());
        ready.put("mods", privateMods.toString());
        ready.put("game", FMLPaths.GAMEDIR.get().toString());
        ready.put("config", FMLPaths.CONFIGDIR.get().toString());
        ready.put("early", early.stream().map(named -> named.paths()[0].toString()).toList());
        require(early.size() == (empty ? 0 : 1), "Unexpected early candidates");
        for (NamedPath candidate : early) {
            require(candidate.paths().length == 1 && candidate.paths()[0].equals(privateMods.resolve("early-service.jar")),
                    "Early discovery escaped private inputs");
        }

        Pipeline pipeline = new Pipeline(privateMods);
        new ModsFolderLocator().findCandidates(null, pipeline);
        require(pipeline.mods.size() == (empty ? 0 : 2), "Unexpected normal mod candidates");
        ready.put("topLevel", pipeline.mods.stream().map(mod -> mod.getFilePath().toString()).toList());
        ready.put("actualModFileClasses", pipeline.mods.stream().map(mod -> mod.getClass().getName()).toList());
        write(control.resolve("ready.json"), ready);
        waitFor(control.resolve("read-now"));

        Map<String, Object> result = new LinkedHashMap<>(ready);
        if (empty) {
            Pipeline after = new Pipeline(privateMods);
            new ModsFolderLocator().findCandidates(null, after);
            require(after.mods.isEmpty() && discoverer.candidates(game).isEmpty(), "Late original mod was discovered");
            result.put("emptyAfterOriginalAddition", true);
        } else {
            var serviceLayer = layer(List.of(SecureJar.from(early.getFirst().paths())), "MC-SERVICE");
            var service = ServiceLoader.load(serviceLayer, ITransformationService.class).stream()
                    .filter(provider -> provider.type().getName().equals("blockharbor.modfixture.service.EarlyService"))
                    .findFirst().orElseThrow().get();
            require(service.name().equals("blockharbor_owned_early"), "Wrong early provider");
            require(service.getClass().getClassLoader().getName().equals("MC-SERVICE"), "Provider not in service layer");
            result.put("serviceOrigin", origin(service.getClass()));
            result.put("serviceName", service.name());

            IModFile parent = pipeline.mods.stream().filter(mod -> mod.getFileName().equals("selected-mod.jar")).findFirst().orElseThrow();
            require(parent.getClass() == ModFile.class, "Normal reader did not produce actual ModFile");
            List<IModFile> topLevel = List.copyOf(pipeline.mods);
            new JarInJarDependencyLocator().scanMods(topLevel, pipeline);
            require(pipeline.mods.size() == 3, "Real JarJar did not add exactly one nested child");
            IModFile child = pipeline.mods.stream().filter(mod -> mod.getDiscoveryAttributes().parent() != null).findFirst().orElseThrow();
            require(child.getDiscoveryAttributes().parent() == parent, "JarJar child lost its private parent");
            require(child.getClass() == ModFile.class, "Nested reader did not create actual ModFile");
            require(!child.getFilePath().getFileSystem().equals(Path.of(".").getFileSystem()), "JarJar child uses host filesystem");
            result.put("nestedPath", child.getFilePath().toUri().toString());
            result.put("nestedParent", child.getDiscoveryAttributes().parent().getFilePath().toString());
            result.put("nestedModFileClass", child.getClass().getName());
            result.put("nestedFileSystem", child.getFilePath().getFileSystem().getClass().getName());

            var gameLayer = layer(List.of(parent.getSecureJar(), child.getSecureJar()), "MC-GAME");
            ClassLoader gameLoader = gameLayer.findLoader(parent.getSecureJar().name());
            Class<?> late = Class.forName("blockharbor.modfixture.payload.LateMod", true, gameLoader);
            Class<?> nested = Class.forName("blockharbor.modfixture.nested.NestedMod", true, gameLoader);
            result.put("classValue", late.getMethod("value").invoke(null));
            result.put("nestedClassValue", nested.getMethod("value").invoke(null));
            result.put("payloadOrigin", origin(late));
            result.put("nestedOrigin", origin(nested));
            result.put("resourceValue", Files.readString(parent.findResource("blockharbor/modfixture/payload/value.txt")));
            result.put("nestedResourceValue", Files.readString(child.findResource("blockharbor/modfixture/nested/value.txt")));
            result.put("gameClassLoader", gameLoader.getName());

            // All these strings must stay on the exact parent union/ZipFS even
            // when they describe a host file that really exists outside it.
            Path outside = game.resolve("outside-marker.txt");
            require(Files.readString(outside).equals("HOST-ONLY\n"), "Missing outside sentinel");
            List<String> attempts = List.of("../outside-marker.txt", "../../outside-marker.txt",
                    outside.toString().replace('\\', '/'), outside.toString().replace('/', '\\'), "/outside-marker.txt");
            for (String attempt : attempts) {
                Path resolved = parent.findResource(attempt);
                require(resolved.getFileSystem() == parent.getSecureJar().getRootPath().getFileSystem(), "Parent resource switched filesystem");
                if (Files.isRegularFile(resolved)) require(!Files.readString(resolved).equals("HOST-ONLY\n"), "Parent archive escaped to host");
            }
            result.put("parentPathConfinementProbes", attempts.size());
        }
        write(control.resolve("result.json"), result);
    }

    private static final class Pipeline implements IDiscoveryPipeline {
        private final Path root;
        private final List<IModFile> mods = new ArrayList<>();
        private final JarModsDotTomlModFileReader ordinary = new JarModsDotTomlModFileReader();
        private final NestedLibraryModReader nested = new NestedLibraryModReader();

        Pipeline(Path root) { this.root = root; }

        @Override public Optional<IModFile> addPath(List<Path> paths, ModFileDiscoveryAttributes attributes,
                                                   IncompatibleFileReporting reporting) {
            require(paths.size() == 1 && paths.getFirst().getParent().equals(root), "Normal locator escaped private inputs");
            return addJarContent(JarContents.of(paths), attributes, reporting);
        }

        @Override public Optional<IModFile> addJarContent(JarContents contents, ModFileDiscoveryAttributes attributes,
                                                         IncompatibleFileReporting reporting) {
            IModFile file = readModFile(contents, attributes);
            require(file != null, "Upstream reader rejected owned fixture");
            addModFile(file);
            return Optional.of(file);
        }

        @Override public boolean addModFile(IModFile modFile) {
            require(modFile.getClass() == ModFile.class, "Fake IModFile is forbidden");
            mods.add(modFile);
            return true;
        }

        @Override public IModFile readModFile(JarContents contents, ModFileDiscoveryAttributes attributes) {
            IModFile file = ordinary.read(contents, attributes);
            if (file == null) file = nested.read(contents, attributes);
            return file;
        }

        @Override public void addIssue(ModLoadingIssue issue) {
            throw new IllegalStateException("Upstream discovery reported an issue: " + issue);
        }
    }
}
