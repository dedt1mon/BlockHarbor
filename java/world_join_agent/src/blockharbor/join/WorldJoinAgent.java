package blockharbor.join;

import java.lang.instrument.Instrumentation;
import java.lang.management.ManagementFactory;
import java.net.URI;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.jar.JarFile;

/** Startup-only optional adapter. A refusal never changes an ordinary game launch. */
public final class WorldJoinAgent {
    private static final AtomicBoolean STARTED = new AtomicBoolean();
    private static JarFile retained;
    private WorldJoinAgent() { }

    @SuppressWarnings("removal")
    public static void premain(String option, Instrumentation instrumentation) {
        try {
            if (!STARTED.compareAndSet(false, true) || instrumentation == null || System.getSecurityManager() != null) throw new IllegalStateException();
            URI location = WorldJoinAgent.class.getProtectionDomain().getCodeSource().getLocation().toURI();
            if (!"file".equals(location.getScheme())) throw new IllegalStateException();
            Path source = Path.of(location).toRealPath();
            if (!Files.isRegularFile(source, LinkOption.NOFOLLOW_LINKS)) throw new IllegalStateException();
            Path nativeSource = source;
            if (System.getProperty("os.name", "").startsWith("Windows")) {
                nativeSource = null;
                for (String arg : ManagementFactory.getRuntimeMXBean().getInputArguments()) {
                    String suffix = "=" + option;
                    if (!arg.startsWith("-javaagent:") || !arg.endsWith(suffix)) continue;
                    String spelling = arg.substring(11, arg.length() - suffix.length());
                    if (spelling.isEmpty() || !spelling.chars().allMatch(c -> c >= 32 && c < 127)) continue;
                    Path path = Path.of(spelling);
                    if (!path.isAbsolute() || !path.normalize().equals(path) || !path.toRealPath().equals(source)
                            || !Files.isSameFile(path, source)) continue;
                    if (nativeSource != null) throw new IllegalStateException();
                    nativeSource = path;
                }
                if (nativeSource == null) throw new IllegalStateException();
            }
            retained = new JarFile(nativeSource.toFile(), true);
            instrumentation.appendToBootstrapClassLoaderSearch(retained);
            Class<?> helper = Class.forName("blockharbor.join.bridge.JoinBridge", true, null);
            helper.getMethod("start", String.class, Instrumentation.class, Path.class).invoke(null, option, instrumentation, source);
        } catch (Throwable ignored) { refuse(); }
    }

    public static void agentmain(String option, Instrumentation instrumentation) { refuse(); }
    private static void refuse() {
        try { System.err.println("BlockHarbor world join adapter unavailable."); } catch (Throwable ignored) { }
    }
}
