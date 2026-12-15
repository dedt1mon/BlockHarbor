package blockharbor.modfixture.nested;

/** Loaded through the real JarJar child SecureJar, never through the host parent. */
public final class NestedMod {
    private NestedMod() {}
    public static String value() { return "ORIGINAL-JARJAR-BYTES"; }
}
