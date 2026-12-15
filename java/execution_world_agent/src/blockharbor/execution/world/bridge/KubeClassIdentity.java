package blockharbor.execution.world.bridge;

import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Map;
import java.util.regex.Pattern;

/** Exact measured KubeJS definitions, with only Sponge session names normalized.
 *
 * The complete byte stream remains authenticated. The sole variable constant
 * is Sponge's per-JVM UUID, plus two compiler-generated names containing its
 * last six characters. We do not strip annotations, debug attributes, methods,
 * access flags, instructions or unknown Mixin changes. Original archive member
 * authority and the genuine transforming loader are still checked by callers.
 */
final class KubeClassIdentity {
    static final String KUBE = "07d8cb7ac1f7ef81f17ae00bfd84c92c18ac0398e83e64a27d91717969316bc0";
    static final String RHINO = "c79f19d9acea367adc1a8631ffc04c300a6e2b4902994a0111bd283b5e7f19fb";
    private static final Pattern SESSION = Pattern.compile("[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}");
    private static final byte[] ZERO_SESSION = "00000000-0000-0000-0000-000000000000".getBytes(StandardCharsets.US_ASCII);
    private static final String SERVER = "net/minecraft/server/MinecraftServer";
    private static final List<String> LAMBDAS = List.of("lambda$kjs$init$0$1", "lambda$kjs$endResourceReload$1$0");
    private record Pin(int size, List<String> digests) { }
    private record Text(int offset, int length, String value) { }
    private static final Map<String, Pin> PINS = Map.of(
        SERVER, new Pin(111487, List.of("673c2e1753db1e5ca7b8fb2b88161398867b29878872dbdd86de5ef932a05ad0",
                "a3f8bac93ff65fac41d815b61c18ea728b6a0c6ccd1bdfd9d2cc5cbe843c3613")),
        "net/minecraft/server/ReloadableServerResources", new Pin(18748, List.of("a777f0eece29b8abb8e29e37e29e1396b338f45c0bf7e41018319624d464370e",
                "e27d688d3a923ed9b7ef56ff8f142dc2d7d620694c4f4099dbd19ef2fa16741f")),
        "net/minecraft/server/WorldLoader", new Pin(11683, List.of("144a64c3dbe84df3fb7dbd71316f8bfb11d76984e3c29d9751df68e55adf18e6",
                "cc6e9877ad30b1613ae3d226beee10b69a5f2a519aba38b135a7ba58bc572a0e")),
        "net/minecraft/server/WorldLoader$PackConfig", new Pin(4450, List.of("9ee91ddfc369a0a7f36d32cd07628b0c45a9da1ae6685d00c473b6bd5d3bea57",
                "118844b0d62652901c5a7f997db2d664cf6238895be1f0bc9f42091e43659585")),
        "net/minecraft/resources/ResourceLocation", new Pin(12828, List.of("16d5406742885f829a298205da1d5d07113ab312a6b4b97b2df2a19b077bdb78")));

    private KubeClassIdentity() { }

    static boolean accepts(WorldBridge bridge, String name, byte[] input) {
        try {
            Pin pin = PINS.get(name);
            return pin != null && bridge != null && input != null && input.length == pin.size()
                    && pin.digests().contains(normalizedDigest(name, input))
                    && bridge.effectiveSourcesBound(KUBE, RHINO);
        } catch (Exception failure) { return false; }
    }

    /** Package-private audit seam; never grants producer/loader authority. */
    static String normalizedDigest(String name, byte[] input) {
        try {
            Pin pin = PINS.get(name);
            if (pin == null || input == null || input.length != pin.size()
                    || u2(input, 0) != 0xcafe || u2(input, 2) != 0xbabe
                    || u2(input, 4) != 0 || u2(input, 6) != 65) return null;
            int count = u2(input, 8), offset = 10;
            if (count < 2) return null;
            List<Text> text = new ArrayList<>();
            String session = null;
            for (int index = 1; index < count; index++) {
                int tag = input[offset++] & 255;
                switch (tag) {
                    case 1 -> {
                        int size = u2(input, offset); offset += 2;
                        if (offset > input.length - size) return null;
                        // Only ASCII constants are candidates for mutation.
                        // Other modified-UTF8 bytes are hashed verbatim.
                        String value = new String(input, offset, size, StandardCharsets.ISO_8859_1);
                        text.add(new Text(offset, size, value));
                        if (SESSION.matcher(value).matches()) {
                            if (session != null) return null;
                            session = value;
                        }
                        offset += size;
                    }
                    case 3, 4, 9, 10, 11, 12, 17, 18 -> offset += 4;
                    case 5, 6 -> { offset += 8; if (++index >= count) return null; }
                    case 7, 8, 16, 19, 20 -> offset += 2;
                    case 15 -> offset += 3;
                    default -> { return null; }
                }
                if (offset >= input.length) return null;
            }
            if (session == null) return null;
            byte[] normalized = Arrays.copyOf(input, input.length);
            String prefix = "md" + session.substring(session.length() - 6) + "$";
            int lambdaMask = 0;
            for (Text entry : text) {
                byte[] replacement = null;
                if (entry.value().equals(session)) replacement = ZERO_SESSION;
                else if (entry.value().startsWith(prefix)) {
                    String suffix = entry.value().substring(prefix.length());
                    int index = LAMBDAS.indexOf(suffix);
                    if (!SERVER.equals(name) || index < 0 || (lambdaMask & (1 << index)) != 0) return null;
                    lambdaMask |= 1 << index;
                    replacement = ("md000000$" + suffix).getBytes(StandardCharsets.US_ASCII);
                }
                if (replacement != null) {
                    if (replacement.length != entry.length()) return null;
                    System.arraycopy(replacement, 0, normalized, entry.offset(), replacement.length);
                }
            }
            if (lambdaMask != (SERVER.equals(name) ? 3 : 0)) return null;
            return WorldBridge.sha256(normalized);
        } catch (Exception malformed) { return null; }
    }

    private static int u2(byte[] bytes, int offset) {
        return (bytes[offset] & 255) << 8 | bytes[offset + 1] & 255;
    }
}
