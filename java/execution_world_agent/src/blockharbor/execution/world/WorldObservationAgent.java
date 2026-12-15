package blockharbor.execution.world;

import java.lang.instrument.Instrumentation;
import java.lang.management.ManagementFactory;
import java.lang.reflect.InvocationTargetException;
import java.net.URI;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.jar.JarFile;
import java.util.List;

/** Startup-only entry point. The bridge has a separate bootstrap package. */
public final class WorldObservationAgent {
    private static final AtomicBoolean STARTED = new AtomicBoolean();
    private static JarFile retained;

    private WorldObservationAgent() { }

    @SuppressWarnings("removal")
    public static void premain(String options, Instrumentation instrumentation) {
        try {
            if (!STARTED.compareAndSet(false, true)) { refuse("DUPLICATE"); return; }
            if (instrumentation == null || System.getSecurityManager() != null) throw new IllegalStateException();
            URI uri = WorldObservationAgent.class.getProtectionDomain().getCodeSource().getLocation().toURI();
            if (!"file".equals(uri.getScheme())) throw new IllegalStateException();
            Path source = Path.of(uri).toRealPath();
            if (!Files.isRegularFile(source, LinkOption.NOFOLLOW_LINKS)) throw new IllegalStateException();
            Path nativeSource = nativeJar(source, options, ManagementFactory.getRuntimeMXBean().getInputArguments(),
                    System.getProperty("os.name", "").startsWith("Windows"));
            // The bridge is JDK-only and lives in a distinct package. Do not
            // link its types from this system-loader entry point: FML is loaded
            // by a named SecureModuleClassLoader and must see one bridge copy.
            retained = new JarFile(nativeSource.toFile(), true);
            instrumentation.appendToBootstrapClassLoaderSearch(retained);
            Class<?> bridge = Class.forName("blockharbor.execution.world.bridge.WorldBridge", true, null);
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
        // JPLIS converts JarFile.getName using the user locale's ANSI code page,
        // which need not equal GetACP. Preserve the exact ASCII native argv
        // spelling already selected by Python; never infer an alias by text.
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
            if (result != null) throw new IllegalStateException("Duplicate world-observer native path");
            result = candidate;
        }
        if (result == null) throw new IllegalStateException("Missing world-observer native path");
        return result;
    }

    private static void refuse(String reason) {
        try { System.err.println("BlockHarbor world observation unavailable (" + reason + ")."); } catch (Throwable ignored) { }

    }
}
