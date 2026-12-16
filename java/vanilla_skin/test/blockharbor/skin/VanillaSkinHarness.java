package blockharbor.skin;

import java.lang.classfile.ClassFile;
import java.lang.classfile.ClassHierarchyResolver;
import java.net.URL;
import java.net.URLClassLoader;
import java.nio.file.Path;
import java.util.Arrays;
import java.util.UUID;
import java.util.zip.ZipFile;

/** JDK 25 developer verification. No Minecraft game class is executed. */
public final class VanillaSkinHarness {
    public static void main(String[] args) throws Exception {
        int count = 0;
        for (String spec : Arrays.copyOfRange(args, 1, args.length)) {
            String[] fields = spec.split(":");
            String target = fields[1];
            SkinAgent agent = new SkinAgent(UUID.randomUUID() + ":slim:" + "a".repeat(64) + ":" + target + ":" + fields[2]);
            Path file = Path.of(args[0], fields[0] + ".jar");
            try (ZipFile jar = new ZipFile(file.toFile());
                 URLClassLoader loader = new URLClassLoader(new URL[]{file.toUri().toURL()})) {
                byte[] original = jar.getInputStream(jar.getEntry(target + ".class")).readAllBytes();
                byte[] patched = agent.transform(loader, target, null, null, original);
                if (patched == null || Arrays.equals(original, patched)
                        || agent.transform(loader, target + "X", null, null, original) != null
                        || agent.transform(loader, target, null, null, patched) != null) {
                    throw new AssertionError("Unexpected transform " + spec);
                }
                var resolver = ClassHierarchyResolver.ofResourceParsing(loader);
                var verifier = ClassFile.of(ClassFile.ClassHierarchyResolverOption.of(resolver));
                if (verifier.parse(patched).majorVersion() < 51) {
                    // The JDK 25 ClassFile API cannot check inference-era
                    // classes. Ask the JVM verifier directly (-Xverify:all).
                    class ClassicVerifier extends ClassLoader {
                        ClassicVerifier() { super(loader); }
                        void check() {
                            Class<?> candidate = defineClass(target, patched, 0, patched.length);
                            resolveClass(candidate);
                            candidate.getDeclaredMethods();
                        }
                    }
                    new ClassicVerifier().check();
                } else {
                    var errors = verifier.verify(patched);
                    if (!errors.isEmpty()) throw new AssertionError(fields[0] + " " + errors);
                }
                System.out.println("verified " + fields[0] + " " + target);
                count++;
            }
        }
        System.out.println("Verified " + count + " original renderer adapters.");
    }
}
