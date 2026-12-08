package blockharbor.modfixture.payload;

/** Its first class definition must happen only after the original JAR changed. */
public final class LateMod {
    private LateMod() {}
    public static String value() { return "ORIGINAL-MOD-BYTES"; }
}
