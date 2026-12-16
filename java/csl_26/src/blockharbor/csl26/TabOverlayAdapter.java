package blockharbor.csl26;

import java.io.IOException;
import java.io.InputStream;
import java.lang.instrument.ClassFileTransformer;
import java.lang.instrument.Instrumentation;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.security.ProtectionDomain;
import java.util.Arrays;
import java.util.HexFormat;

/**
 * Bind the existing CSL Universal 15.1 tab-overlay rule to the new owner of
 * its unchanged descriptor in Minecraft 26.4. No game classes are replaced.
 */
public final class TabOverlayAdapter implements ClassFileTransformer {
    private static final String TARGET = "customskinloader/bootstrap/transformer/patch/RenderPatch";
    private static final String MC_METADATA = "2b2f7f5a8501e839775f3e65aa09cf7ff532601c48c7c041212a81568cc805a0";
    private static final String ORIGINAL = "8a572c50d63c633029fdc11b48c93a1563ff097ed8caae736dc43d8b95e6320d";
    private static final String ADAPTED = "e70f38f85de25baf32f906f9e3ff7c6f42d6fe792dc81485f2ad379aa21ee00a";

    public static void premain(String argument, Instrumentation instrumentation) {
        if ("26.4".equals(argument)) {
            instrumentation.addTransformer(new TabOverlayAdapter(), false);
        }
    }

    private static boolean matches(byte[] data, String pin) throws NoSuchAlgorithmException {
        byte[] digest = MessageDigest.getInstance("SHA-256").digest(data);
        return pin.equals(HexFormat.of().formatHex(digest));
    }

    private static boolean targetRelease(ClassLoader loader) throws IOException, NoSuchAlgorithmException {
        // Match CSL's VersionMetadataReader at transform time, after loader setup.
        InputStream metadata = ClassLoader.getSystemClassLoader().getResourceAsStream("version.json");
        if (metadata == null && loader != null) {
            metadata = loader.getResourceAsStream("version.json");
        }
        try (InputStream input = metadata) {
            return input != null && matches(input.readNBytes(1024), MC_METADATA);
        }
    }

    @Override
    public byte[] transform(ClassLoader loader, String name, Class<?> redefined,
                            ProtectionDomain domain, byte[] bytes) {
        if (!TARGET.equals(name) || redefined != null || bytes == null || bytes.length != 9176) return null;
        try {
            if (!matches(bytes, ORIGINAL) || !targetRelease(loader)) return null;
            // Single CONSTANT_Utf8 in this exact class. Its descriptor, version
            // selector, transformation rules and failure checks stay intact.
            final int offset = 3830;
            byte[] from = "extractRenderState".getBytes(StandardCharsets.US_ASCII);
            byte[] to = "extractContents".getBytes(StandardCharsets.US_ASCII);
            if (bytes[offset - 3] != 1 || bytes[offset - 2] != 0 || bytes[offset - 1] != from.length
                    || !Arrays.equals(bytes, offset, offset + from.length, from, 0, from.length)) return null;
            byte[] result = new byte[bytes.length - from.length + to.length];
            System.arraycopy(bytes, 0, result, 0, offset);
            result[offset - 1] = (byte) to.length;
            System.arraycopy(to, 0, result, offset, to.length);
            System.arraycopy(bytes, offset + from.length, result, offset + to.length, bytes.length - offset - from.length);
            return matches(result, ADAPTED) ? result : null;
        } catch (IOException | NoSuchAlgorithmException | RuntimeException unavailable) {
            return null; // Never interfere with another version or a loader with unavailable metadata.
        }
    }
}
