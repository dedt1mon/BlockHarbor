package blockharbor.execution.script.bridge;

import java.io.InputStream;
import java.net.JarURLConnection;
import java.nio.file.LinkOption;
import java.nio.file.Path;

/** Bootstrap classes have no CodeSource: admit their actual definition and exact retained resource. */
final class ScriptWorldOrigin {
    static final String NAME = "blockharbor/execution/world/bridge/WorldBridge";
    private static final String ENTRY = NAME + ".class";
    private static final int MAX_CLASS = 1024 * 1024;
    private final Path source;
    private final String expected;
    private volatile Module admitted;
    private boolean attempted;

    ScriptWorldOrigin(Path source) throws Exception {
        this.source = source;
        this.expected = source == null ? null : ScriptBridge.sha256(OriginGuard.entry(source, ENTRY, MAX_CLASS));
    }

    synchronized void definition(Module module, ClassLoader loader, Class<?> redefined, byte[] bytes) throws Exception {
        if (source == null || attempted || module != ScriptBridge.class.getModule() || module.isNamed()
                || loader != null || redefined != null || bytes == null || !expected.equals(ScriptBridge.sha256(bytes))) throw invalid();
        attempted = true;
        admitted = module;
    }

    boolean accepts(Class<?> type) throws Exception {
        if (source == null || admitted == null || type.getClassLoader() != null || type.getModule() != admitted
                || !type.getName().equals(NAME.replace('/', '.'))) return false;
        var resource = type.getResource("/" + ENTRY);
        if (resource == null || !resource.getProtocol().equals("jar")) return false;
        var connection = resource.openConnection();
        if (!(connection instanceof JarURLConnection jar) || !ENTRY.equals(jar.getEntryName())) return false;
        jar.setUseCaches(false);
        var uri = jar.getJarFileURL().toURI();
        if (!"file".equals(uri.getScheme())) return false;
        Path path = Path.of(uri);
        if (!path.isAbsolute() || !path.normalize().equals(path)
                || !path.toRealPath().equals(path.toRealPath(LinkOption.NOFOLLOW_LINKS))) return false;
        Path canonical = path.toRealPath();
        if (!source.equals(canonical)) return false;
        ScriptBridge.ordinary(canonical, false);
        try (InputStream input = jar.getInputStream()) {
            byte[] bytes = input.readNBytes(MAX_CLASS + 1);
            return bytes.length <= MAX_CLASS && expected.equals(ScriptBridge.sha256(bytes));
        }
    }

    private static IllegalStateException invalid() { return new IllegalStateException("World callback origin unavailable"); }
}
