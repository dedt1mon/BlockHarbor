package blockharbor.execution.datapack;

import java.lang.instrument.Instrumentation;
import java.lang.management.ManagementFactory;
import java.lang.reflect.InvocationTargetException;
import java.net.URI;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.util.List;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.jar.JarFile;

/** Startup-only entry point for the explicitly selected Paxi ZIP supplier route. */
public final class DatapackRouteAgent {
    private static final AtomicBoolean STARTED = new AtomicBoolean();
    private static JarFile retained;

    private DatapackRouteAgent() { }

    @SuppressWarnings("removal")
    public static void premain(String options, Instrumentation instrumentation) {
        try {
            if (!STARTED.compareAndSet(false, true)) refuse("DUPLICATE");
            if (instrumentation == null || System.getSecurityManager() != null) refuse("BOOTSTRAP");
            URI uri = DatapackRouteAgent.class.getProtectionDomain().getCodeSource().getLocation().toURI();
            if (!"file".equals(uri.getScheme())) refuse("SOURCE");
            Path source = Path.of(uri).toRealPath();
            if (!Files.isRegularFile(source, LinkOption.NOFOLLOW_LINKS)) refuse("SOURCE");
            Path nativeSource = nativeJar(source, options, ManagementFactory.getRuntimeMXBean().getInputArguments(),
                    System.getProperty("os.name", "").startsWith("Windows"));
            // FML uses named module class loaders. One JDK-only bootstrap
            // bridge is shared with the transformed, genuine Paxi class.
            retained = new JarFile(nativeSource.toFile(), true);
            instrumentation.appendToBootstrapClassLoaderSearch(retained);
            Class<?> bridge = Class.forName("blockharbor.execution.datapack.bridge.DatapackBridge", true, null);
            bridge.getMethod("start", String.class, Instrumentation.class, Path.class)
                    .invoke(null, options, instrumentation, source);
        } catch (InvocationTargetException error) {
            refuse("BOOTSTRAP");
        } catch (Throwable error) {
            refuse("BOOTSTRAP");
        }
    }

    public static void agentmain(String options, Instrumentation instrumentation) {
        refuse("LATE");
    }

    static Path nativeJar(Path source, String options, List<String> arguments, boolean windows) throws Exception {
        if (!windows) return source;
        String prefix = "-javaagent:", suffix = "=" + options;
        Path result = null;
        for (String argument : arguments) {
            if (!argument.startsWith(prefix) || !argument.endsWith(suffix)) continue;
            String raw = argument.substring(prefix.length(), argument.length() - suffix.length());
            if (raw.isEmpty() || !raw.chars().allMatch(value -> value >= 32 && value < 127)) continue;
            Path candidate = Path.of(raw);
            if (!candidate.isAbsolute() || !candidate.normalize().equals(candidate)
                    || !candidate.toRealPath().equals(source) || !Files.isSameFile(candidate, source)) continue;
            if (result != null) throw new IllegalStateException("Duplicate datapack-agent native path");
            result = candidate;
        }
        if (result == null) throw new IllegalStateException("Missing datapack-agent native path");
        return result;
    }

    private static void refuse(String reason) {
        System.err.println("BlockHarbor datapack route refused (" + reason + ").");
        Runtime.getRuntime().halt(88);
        throw new IllegalStateException("BlockHarbor datapack route refused");
    }
}
