package blockharbor.tcpworld;

import java.lang.instrument.Instrumentation;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.jar.JarFile;

/** An optional startup-only observer. A refusal never prevents ordinary Play. */
public final class TcpWorldAgent {
    private static final AtomicBoolean STARTED = new AtomicBoolean();
    private static JarFile retained;
    private TcpWorldAgent() { }

    @SuppressWarnings("removal")
    public static void premain(String option, Instrumentation instrumentation) {
        try {
            if (!STARTED.compareAndSet(false, true) || instrumentation == null
                    || Runtime.version().feature() != 21 || System.getSecurityManager() != null) throw new IllegalStateException();
            Path source = Path.of(TcpWorldAgent.class.getProtectionDomain().getCodeSource().getLocation().toURI());
            if (!source.isAbsolute() || !source.normalize().equals(source) || !source.toRealPath().equals(source)
                    || !Files.isRegularFile(source, LinkOption.NOFOLLOW_LINKS)) throw new IllegalStateException();
            retained = new JarFile(source.toFile(), true);
            instrumentation.appendToBootstrapClassLoaderSearch(retained);
            Class<?> bridge = Class.forName("blockharbor.tcpworld.bridge.TcpWorldBridge", true, null);
            bridge.getMethod("start", String.class, Instrumentation.class, Path.class).invoke(null, option, instrumentation, source);
        } catch (Throwable ignored) { refuse(); }
    }

    public static void agentmain(String option, Instrumentation instrumentation) { refuse(); }
    private static void refuse() {
        try { System.err.println("BlockHarbor Vanilla world observer unavailable."); } catch (Throwable ignored) { }
    }
}
