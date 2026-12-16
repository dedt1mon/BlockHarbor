package blockharbor.execution.script.bridge;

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
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.function.Predicate;
import java.util.zip.ZipFile;

/** Proves the actual named-module and single selected-JAR union origin. */
final class OriginGuard {
    static final String SECURE_SHA = "945c63d6deafc821616b0380c23867d9b8c2852438f8a6df72732ab933fc587d";
    static final long SECURE_SIZE = 103765;
    static final String LAUNCHER_SHA = "fd9b9fc7cf043d2264ea0113eac6b258f0a71fece5b00e831bfbdf9726c78a24";
    static final long LAUNCHER_SIZE = 116486;
    static final String SECURE_MODULE = "cpw.mods.securejarhandler", LAUNCHER_MODULE = "cpw.mods.modlauncher";
    static final String UNION_PACKAGE = "cpw.mods.niofs.union";
    private final ScriptDescriptor descriptor;
    private final Instrumentation instrumentation;
    private final Predicate<Class<?>> accepted;
    private Module secureModule, launcherModule;
    private boolean opened;

    OriginGuard(ScriptDescriptor descriptor, Instrumentation instrumentation, Predicate<Class<?>> accepted) {
        this.descriptor = descriptor; this.instrumentation = instrumentation; this.accepted = accepted;
    }

    synchronized void secure(Module module, ProtectionDomain domain) throws Exception {
        if (module == null || !SECURE_MODULE.equals(module.getName())) throw invalid();
        URI location = location(domain);
        if (!"file".equals(location.getScheme()) || !canonical(Path.of(location)).equals(descriptor.secure())) throw invalid();
        if (secureModule == null) secureModule = module;
        else if (secureModule != module) throw invalid();
    }

    synchronized void modlauncher(Module module, ProtectionDomain domain) throws Exception {
        if (module == null || !LAUNCHER_MODULE.equals(module.getName())) throw invalid();
        URI location = location(domain);
        if ("file".equals(location.getScheme())) {
            if (!canonical(Path.of(location)).equals(descriptor.modlauncher())) throw invalid();
        } else {
            verifyUnion(unionPath(domain), descriptor.modlauncher());
        }
        if (launcherModule == null) launcherModule = module;
        else if (launcherModule != module) throw invalid();
    }

    void producer(Module module, ClassLoader loader, ProtectionDomain domain, boolean dependency) throws Exception {
        if (module == null || !(dependency ? "rhino" : "kubejs").equals(module.getName()) || loader == null) throw invalid();
        Class<?> type = loader.getClass();
        boolean secure = type.getName().equals("cpw.mods.cl.ModuleClassLoader") && type.getModule() == secureModule;
        boolean transforming = type.getName().equals("cpw.mods.modlauncher.TransformingClassLoader")
                && launcherModule != null && type.getModule() == launcherModule;
        if ((!secure && !transforming) || !accepted.test(type)) throw invalid();
        verifyUnion(unionPath(domain), dependency ? descriptor.dependency() : descriptor.producer());
    }

    private synchronized void verifyUnion(Path union, Path expected) throws Exception {
        FileSystem filesystem = union.getFileSystem();
        Class<?> type = filesystem.getClass(), provider = filesystem.provider().getClass(), pathType = union.getClass();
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
        Object first = type.getMethod("getPrimaryPath").invoke(filesystem);
        if (!(first instanceof Path primary) || !canonical(primary).equals(expected)) throw invalid();
        Method method = type.getDeclaredMethod("getBasePaths");
        if (!method.trySetAccessible()) throw invalid();
        Object raw = method.invoke(filesystem);
        if (!(raw instanceof List<?> paths) || paths.size() != 1) throw invalid();
        Object only = paths.get(0);
        if (!(only instanceof Path member) || !canonical(member).equals(expected)) throw invalid();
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
        // Inspect the supplied spelling before resolving native DOS aliases.
        // A symlink/junction must not disappear as an apparent trusted origin.
        for (Path current = path; current != null; current = current.getParent()) {
            BasicFileAttributes attributes = Files.readAttributes(current, BasicFileAttributes.class, LinkOption.NOFOLLOW_LINKS);
            if (attributes.isSymbolicLink() || attributes.isOther()
                    || (current.equals(path) ? !attributes.isRegularFile() : !attributes.isDirectory())) throw invalid();
        }
        Path withoutLinks = path.toRealPath(LinkOption.NOFOLLOW_LINKS), result = path.toRealPath();
        if (!withoutLinks.equals(result)) throw invalid();
        ScriptBridge.ordinary(result, false);
        return result;
    }

    static byte[] entry(Path jar, String name, int maximum) throws Exception {
        try (ZipFile archive = new ZipFile(jar.toFile())) {
            java.util.zip.ZipEntry entry = null;
            var entries = archive.entries();
            int count = 0;
            while (entries.hasMoreElements()) {
                var candidate = entries.nextElement();
                if (++count > 4096) throw invalid();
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

    private static IllegalStateException invalid() { return new IllegalStateException("Selected KubeJS origin refused"); }
}
