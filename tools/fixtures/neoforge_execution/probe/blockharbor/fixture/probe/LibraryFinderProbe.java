package blockharbor.fixture.probe;

import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.util.jar.JarFile;
import net.neoforged.fml.loading.LibraryFinder;

/** Calls the real pinned FML implementation; no Minecraft classes are loaded. */
public final class LibraryFinderProbe {
    private LibraryFinderProbe() {}

    public static void main(String[] arguments) throws Exception {
        if (arguments.length != 0) throw new IllegalArgumentException("No arguments expected");
        System.out.println("FML_ORIGIN=" + LibraryFinder.class.getProtectionDomain().getCodeSource().getLocation());
        inspect("net.minecraft", "client", "srg", "1.21.1-20240808.144430");
        inspect("net.minecraft", "client", "extra", "1.21.1-20240808.144430");
        inspect("net.neoforged", "neoforge", "client", "21.1.267");
        inspect("net.neoforged", "neoforge", "universal", "21.1.267");
    }

    private static void inspect(String group, String artifact, String classifier, String version) throws Exception {
        Path path = LibraryFinder.findPathForMaven(group, artifact, "jar", classifier, version).toRealPath();
        try (JarFile jar = new JarFile(path.toFile())) {
            var entry = jar.getJarEntry("blockharbor/fixture/maven.txt");
            if (entry == null) throw new IllegalStateException("Missing owned Maven fixture resource");
            String value;
            try (var stream = jar.getInputStream(entry)) {
                value = new String(stream.readAllBytes(), StandardCharsets.US_ASCII).strip();
            }
            if (!"ORIGINAL-INPUTS".equals(value)) throw new IllegalStateException("FML resolved changed source bytes");
            System.out.println("MAVEN=" + path);
        }
    }
}
