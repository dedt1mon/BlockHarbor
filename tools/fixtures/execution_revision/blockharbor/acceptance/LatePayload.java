/* Owned test payload. The smoke also compiles a distinct replacement variant. */
package blockharbor.acceptance;

public final class LatePayload {
    private LatePayload() { }

    public static String value() {
        return "ORIGINAL-INPUTS";
    }
}
