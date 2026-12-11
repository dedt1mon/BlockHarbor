package blockharbor.execution;

import java.lang.instrument.Instrumentation;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.security.CodeSource;
import java.security.SecureClassLoader;
import java.security.cert.Certificate;
import java.util.Base64;
import java.util.jar.JarFile;

/** Real JVM startup/definition guards. Never included in the shipped agent. */
public final class ModRouteGuardHarness {
    private static Class<?> preloaded;

    private ModRouteGuardHarness() { }

    public static void main(String[] arguments) throws Exception {
        if (arguments.length == 1 && arguments[0].equals("late")) {
            ModRouteAgent.agentmain("", null);
        } else if (arguments.length == 2 && arguments[0].equals("duplicate")) {
            Path jar = Path.of(arguments[1]);
            new NamedLoader().define(jar);
            System.out.println("FIRST_TARGET_DEFINED");
            new NamedLoader().define(jar);
        }
        System.out.println("UNEXPECTED_APPLICATION_CONTINUATION");
    }

    private static final class NamedLoader extends SecureClassLoader {
        NamedLoader() { super(ClassLoader.getPlatformClassLoader()); }

        Class<?> define(Path jar) throws Exception {
            byte[] bytes;
            try (JarFile archive = new JarFile(jar.toFile());
                 var input = archive.getInputStream(archive.getJarEntry("net/neoforged/fml/loading/FMLPaths.class"))) {
                bytes = input.readAllBytes();
            }
            return defineClass("net.neoforged.fml.loading.FMLPaths", bytes, 0, bytes.length,
                    new CodeSource(jar.toUri().toURL(), (Certificate[]) null));
        }
    }

    public static final class EarlyAgent {
        private EarlyAgent() { }

        public static void premain(String options, Instrumentation instrumentation) throws Exception {
            String path = new String(Base64.getDecoder().decode(options), StandardCharsets.UTF_8);
            preloaded = new NamedLoader().define(Path.of(path));
        }
    }
}
