package blockharbor.modfixture.boot;

import java.nio.file.Files;
import java.nio.file.Path;
import java.security.CodeSource;
import java.security.SecureClassLoader;
import java.security.cert.Certificate;

/** Supplies exact/changed target bytes and an explicit origin for refusal tests. */
public final class TargetBoot extends SecureClassLoader {
    private TargetBoot() { super(ClassLoader.getSystemClassLoader()); }

    public static void main(String[] args) throws Exception {
        byte[] bytes = Files.readAllBytes(Path.of(args[0]));
        var source = new CodeSource(Path.of(args[1]).toUri().toURL(), (Certificate[]) null);
        new TargetBoot().defineClass("net.neoforged.fml.loading.FMLPaths", bytes, 0, bytes.length, source);
        Files.writeString(Path.of(args[2]), "ORIGINAL TARGET WAS ALLOWED\n");
    }
}
