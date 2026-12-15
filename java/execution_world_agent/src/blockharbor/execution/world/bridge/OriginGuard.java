package blockharbor.execution.world.bridge;

import java.io.InputStream;
import java.lang.instrument.Instrumentation;
import java.lang.reflect.Method;
import java.net.URI;
import java.nio.file.FileSystem;
import java.nio.file.FileSystems;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.attribute.BasicFileAttributes;
import java.security.CodeSource;
import java.security.ProtectionDomain;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.function.Predicate;
import java.util.zip.ZipFile;

/** Exact NeoForge single-JAR and Minecraft three-JAR union provenance. */
final class OriginGuard {
    static final String SECURE_SHA = "945c63d6deafc821616b0380c23867d9b8c2852438f8a6df72732ab933fc587d";
    static final String SECURE_MODULE = "cpw.mods.securejarhandler";
    static final String UNION_PACKAGE = "cpw.mods.niofs.union";
    static final String RESOURCE = "net/minecraft/client/Minecraft.class";
    private static final int MAX_ARCHIVE_ENTRIES = 32768;
    private final WorldDescriptor descriptor;
    private final Instrumentation instrumentation;
    private final Predicate<Class<?>> accepted;
    private final List<GuardedRead> guards;
    private Path secureSource;
    private Module secureModule;
    private boolean opened;

    OriginGuard(WorldDescriptor descriptor, Instrumentation instrumentation,
                Predicate<Class<?>> accepted, List<GuardedRead> guards) {
        this.descriptor = descriptor; this.instrumentation = instrumentation;
        this.accepted = accepted; this.guards = guards;
    }

    synchronized void secure(Module module, ProtectionDomain domain) throws Exception {
        if (module == null || !SECURE_MODULE.equals(module.getName())) throw invalid();
        URI location = location(domain);
        if (!"file".equals(location.getScheme())) throw invalid();
        Path path = canonical(Path.of(location));
        // SecureJarHandler is an ordinary selected classpath/module input,
        // not one of execution_neoforge's selected Maven loader inputs. The
        // real private recipe places it under j/<classpath index>/<basename>.
        if (!privateSecurePath(path, descriptor.inputs())) throw invalid();
        if (secureSource == null) {
            guards.add(WorldBridge.retainVerified(path, SECURE_SHA, 1024 * 1024));
            secureSource = path; secureModule = module;
        } else if (!secureSource.equals(path) || secureModule != module) throw invalid();
    }

    static boolean privateSecurePath(Path path, Path inputs) {
        if (!path.startsWith(inputs)) return false;
        Path relative = inputs.relativize(path);
        return relative.getNameCount() == 3 && relative.getName(0).toString().equals("j")
                && relative.getName(1).toString().matches("[0-9]{4}")
                && relative.getName(2).toString().equals("securejarhandler-3.0.8.jar");
    }

    void producer(Module module, ProtectionDomain domain) throws Exception {
        if (module == null || !"neoforge".equals(module.getName())) throw invalid();
        Path union = unionPath(domain);
        verifyUnion(union, List.of(descriptor.producer()), descriptor.producer());
    }

    /** The caller must additionally bind this exact archive to its private inventory. */
    Path singleArchive(Module module, String expectedModule, ProtectionDomain domain) throws Exception {
        if (module == null || !expectedModule.equals(module.getName())) throw invalid();
        Path union = unionPath(domain);
        List<Path> paths = resourcePaths(union);
        if (paths.size() != 1) throw invalid();
        Path archive = paths.getFirst();
        verifyUnion(union, List.of(archive), archive);
        return archive;
    }

    /** A bootstrap library may use an ordinary module URL or one trusted union. */
    Path libraryArchive(Module module, String expectedModule, ProtectionDomain domain) throws Exception {
        if (module == null || !expectedModule.equals(module.getName())) throw invalid();
        URI location = location(domain);
        if ("file".equals(location.getScheme())) return canonical(Path.of(location));
        return singleArchive(module, expectedModule, domain);
    }

    /** FML is a distinct bootstrap module and never selects the game loader. */
    void fml(Module module, ProtectionDomain domain) throws Exception {
        if (descriptor.protocolVersion() < 4 || descriptor.fml() == null
                || module == null || !"fml_loader".equals(module.getName())) throw invalid();
        Path union = unionPath(domain);
        verifyUnion(union, List.of(descriptor.fml()), descriptor.fml());
    }

    void client(Module module, ProtectionDomain domain) throws Exception {
        if (module == null || !"minecraft".equals(module.getName())) throw invalid();
        Path union = unionPath(domain);
        verifyUnion(union, descriptor.clientSearchOrder(), descriptor.clientSrg());
        // ProtectionDomain points at the whole union, whose primary is SRG.
        // Resolve the raw resource through that actual union; transformed MC
        // class bytes are deliberately not compared, preserving legal transforms.
        Path resource = union.getFileSystem().getPath("/" + RESOURCE);
        byte[] expected = entry(descriptor.client(), RESOURCE, 2 * 1024 * 1024);
        byte[] actual;
        try (InputStream input = Files.newInputStream(resource)) { actual = input.readNBytes(2 * 1024 * 1024 + 1); }
        if (!Arrays.equals(actual, expected)) throw invalid();
    }

    private synchronized void verifyUnion(Path union, List<Path> expected, Path primary) throws Exception {
        FileSystem fs = union.getFileSystem();
        Class<?> type = fs.getClass(), provider = fs.provider().getClass(), pathType = union.getClass();
        if (!type.getName().equals(UNION_PACKAGE + ".UnionFileSystem")
                || !provider.getName().equals(UNION_PACKAGE + ".UnionFileSystemProvider")
                || !pathType.getName().equals(UNION_PACKAGE + ".UnionPath")
                || secureModule == null || type.getModule() != secureModule || provider.getModule() != secureModule
                || pathType.getModule() != secureModule || !accepted.test(type) || !accepted.test(provider)
                || !accepted.test(pathType)) throw invalid();
        if (!opened) {
            Module helper = OriginGuard.class.getModule();
            instrumentation.redefineModule(secureModule, Set.of(helper), Map.of(UNION_PACKAGE, Set.of(helper)),
                    Map.of(UNION_PACKAGE, Set.of(helper)), Set.of(), Map.of());
            opened = true;
        }
        Object first = type.getMethod("getPrimaryPath").invoke(fs);
        if (!(first instanceof Path primaryPath) || !canonical(primaryPath).equals(primary)) throw invalid();
        Method method = type.getDeclaredMethod("getBasePaths");
        if (!method.trySetAccessible()) throw invalid();
        Object raw = method.invoke(fs);
        if (!(raw instanceof List<?> paths) || paths.size() != expected.size()) throw invalid();
        List<Path> actual = new ArrayList<>();
        for (Object element : paths) {
            if (!(element instanceof Path memberPath)) throw invalid();
            actual.add(canonical(memberPath));
        }
        if (!actual.equals(expected)) throw invalid();
    }

    synchronized List<Path> resourcePaths(Path root) throws Exception {
        FileSystem fs = root.getFileSystem();
        Class<?> type = fs.getClass(), provider = fs.provider().getClass(), pathType = root.getClass();
        if (!type.getName().equals(UNION_PACKAGE + ".UnionFileSystem")
                || !provider.getName().equals(UNION_PACKAGE + ".UnionFileSystemProvider")
                || !pathType.getName().equals(UNION_PACKAGE + ".UnionPath")
                || secureModule == null || type.getModule() != secureModule || provider.getModule() != secureModule
                || pathType.getModule() != secureModule || !accepted.test(type) || !accepted.test(provider)
                || !accepted.test(pathType)) throw invalid();
        if (!opened) {
            Module helper = OriginGuard.class.getModule();
            instrumentation.redefineModule(secureModule, Set.of(helper), Map.of(UNION_PACKAGE, Set.of(helper)),
                    Map.of(UNION_PACKAGE, Set.of(helper)), Set.of(), Map.of());
            opened = true;
        }
        Method method = type.getDeclaredMethod("getBasePaths");
        if (!method.trySetAccessible()) throw invalid();
        Object raw = method.invoke(fs);
        if (!(raw instanceof List<?> paths) || paths.isEmpty() || paths.size() > 64) throw invalid();
        List<Path> result = new ArrayList<>();
        for (Object value : paths) {
            if (!(value instanceof Path path)) throw invalid();
            result.add(canonical(path));
        }
        return List.copyOf(result);
    }

    private static Path unionPath(ProtectionDomain domain) throws Exception {
        URI location = location(domain);
        if (!"union".equals(location.getScheme())) throw invalid();
        Path path = Path.of(location);
        if (!path.isAbsolute() || !path.normalize().equals(path)) throw invalid();
        return path;
    }

    private static URI location(ProtectionDomain domain) throws Exception {
        CodeSource source = domain == null ? null : domain.getCodeSource();
        if (source == null || source.getLocation() == null) throw invalid();
        return source.getLocation().toURI();
    }

    private static Path canonical(Path path) throws Exception {
        if (path.getFileSystem() != FileSystems.getDefault() || !path.isAbsolute()
                || !path.normalize().equals(path)) throw invalid();
        // Inspect the spelling supplied by the real union before resolving it.
        // Otherwise a symlink/junction to the selected JAR loses its redirect
        // evidence. A native Windows DOS alias is allowed only when following
        // links makes no difference to its canonical, non-link spelling.
        for (Path current = path; current != null; current = current.getParent()) {
            BasicFileAttributes attributes = Files.readAttributes(current, BasicFileAttributes.class,
                    LinkOption.NOFOLLOW_LINKS);
            if (attributes.isSymbolicLink() || attributes.isOther()
                    || (current.equals(path) ? !attributes.isRegularFile() : !attributes.isDirectory())) throw invalid();
        }
        Path withoutLinks = path.toRealPath(LinkOption.NOFOLLOW_LINKS);
        Path result = path.toRealPath();
        if (!withoutLinks.equals(result)) throw invalid();
        WorldBridge.ordinary(result, false);
        return result;
    }

    static byte[] entry(Path jar, String name, int maximum) throws Exception {
        try (ZipFile archive = new ZipFile(jar.toFile())) {
            java.util.zip.ZipEntry entry = null;
            var entries = archive.entries();
            int count = 0;
            while (entries.hasMoreElements()) {
                var candidate = entries.nextElement();
                if (++count > MAX_ARCHIVE_ENTRIES) throw invalid();
                if (candidate.getName().equals(name)) {
                    if (entry != null) throw invalid();
                    entry = candidate;
                }
            }
            if (entry == null || entry.isDirectory() || entry.getSize() <= 0 || entry.getSize() > maximum) throw invalid();
            byte[] data;
            try (InputStream input = archive.getInputStream(entry)) { data = input.readNBytes(maximum + 1); }
            if (data.length != entry.getSize()) throw invalid();
            return data;
        }
    }
    private static IllegalStateException invalid() { return new IllegalStateException("World-observer origin unavailable"); }
}
