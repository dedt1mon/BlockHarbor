package blockharbor.join.bridge;

import java.awt.image.BufferedImage;
import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.DataOutputStream;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.zip.CRC32;
import java.util.zip.DeflaterOutputStream;
import java.util.zip.Inflater;
import javax.imageio.ImageIO;
import javax.imageio.ImageReader;
import javax.imageio.stream.MemoryCacheImageInputStream;

/** Only bounded static 64x64 RGBA PNG enters the private cache or native decoder. */
final class AppearancePng {
    private static final byte[] SIGNATURE = {(byte)137,80,78,71,13,10,26,10};
    private AppearancePng() { }
    static void validate(byte[] bytes) throws Exception {
        header(bytes, 32768); ByteArrayOutputStream compressed = new ByteArrayOutputStream(); int at = 8, chunks = 0; boolean ihdr = false, idat = false, end = false;
        while (at < bytes.length) {
            if (++chunks > 64 || bytes.length - at < 12) throw bad(); int n = ByteBuffer.wrap(bytes, at, 4).getInt();
            if (n < 0 || n > bytes.length - at - 12) throw bad(); String kind = new String(bytes, at + 4, 4, StandardCharsets.US_ASCII);
            CRC32 crc = new CRC32(); crc.update(bytes, at + 4, n + 4);
            if (crc.getValue() != Integer.toUnsignedLong(ByteBuffer.wrap(bytes, at + 8 + n, 4).getInt())) throw bad();
            switch (kind) {
                case "IHDR" -> { if (ihdr || at != 8 || n != 13) throw bad(); ihdr = true;
                    if (bytes[24] != 8 || bytes[25] != 6 || bytes[26] != 0 || bytes[27] != 0 || bytes[28] != 0) throw bad(); }
                case "IDAT" -> { if (!ihdr || end) throw bad(); idat = true; compressed.write(bytes, at + 8, n); }
                case "IEND" -> { if (!idat || end || n != 0 || at + 12 != bytes.length) throw bad(); end = true; }
                default -> throw bad();
            }
            at += n + 12;
        }
        if (!end) throw bad(); byte[] pixels = new byte[64 * 257 + 1]; Inflater inflater = new Inflater();
        try {
            inflater.setInput(compressed.toByteArray()); int size = 0;
            while (!inflater.finished() && size < pixels.length) { int n = inflater.inflate(pixels, size, pixels.length - size); if (n == 0) break; size += n; }
            if (size != 64 * 257 || !inflater.finished() || inflater.getRemaining() != 0) throw bad();
            for (int y = 0; y < 64; y++) if ((pixels[y * 257] & 255) > 4) throw bad();
        } finally { inflater.end(); }
    }
    static byte[] normalize(byte[] input) throws Exception {
        source(input); ImageReader reader = null;
        var readers = ImageIO.getImageReadersByFormatName("png");
        while (readers.hasNext()) { ImageReader candidate = readers.next();
            if (candidate.getClass().getModule() == BufferedImage.class.getModule() && candidate.getClass().getName().equals("com.sun.imageio.plugins.png.PNGImageReader")) { reader = candidate; break; }
            candidate.dispose();
        }
        if (reader == null) throw bad(); BufferedImage image;
        try (MemoryCacheImageInputStream stream = new MemoryCacheImageInputStream(new ByteArrayInputStream(input))) {
            reader.setInput(stream, true, true); if (reader.getWidth(0) != 64 || reader.getHeight(0) != 64) throw bad(); image = reader.read(0);
        } finally { reader.dispose(); }
        ByteArrayOutputStream compressed = new ByteArrayOutputStream();
        try (DeflaterOutputStream zip = new DeflaterOutputStream(compressed)) {
            for (int y = 0; y < 64; y++) { zip.write(0); for (int x = 0; x < 64; x++) {
                int p = image.getRGB(x, y); zip.write(p >>> 16 & 255); zip.write(p >>> 8 & 255); zip.write(p & 255); zip.write(p >>> 24 & 255);
            } }
        }
        ByteArrayOutputStream output = new ByteArrayOutputStream(); output.write(SIGNATURE);
        chunk(output, "IHDR", new byte[]{0,0,0,64,0,0,0,64,8,6,0,0,0}); chunk(output, "IDAT", compressed.toByteArray()); chunk(output, "IEND", new byte[0]);
        byte[] result = output.toByteArray(); validate(result); return result;
    }
    private static void header(byte[] b, int maximum) {
        if (b == null || b.length < 45 || b.length > maximum || !Arrays.equals(SIGNATURE, Arrays.copyOf(b, 8))
                || ByteBuffer.wrap(b, 8, 4).getInt() != 13 || !new String(b, 12, 4, StandardCharsets.US_ASCII).equals("IHDR")
                || ByteBuffer.wrap(b, 16, 4).getInt() != 64 || ByteBuffer.wrap(b, 20, 4).getInt() != 64) throw bad();
    }
    private static void source(byte[] bytes) throws Exception {
        header(bytes, 1024 * 1024); ByteArrayOutputStream compressed = new ByteArrayOutputStream(); int at = 8, chunks = 0; boolean data = false, end = false;
        while (at < bytes.length) {
            if (++chunks > 512 || bytes.length - at < 12) throw bad(); int n = ByteBuffer.wrap(bytes, at, 4).getInt();
            if (n < 0 || n > bytes.length - at - 12) throw bad(); String kind = new String(bytes, at + 4, 4, StandardCharsets.US_ASCII);
            CRC32 crc = new CRC32(); crc.update(bytes, at + 4, n + 4);
            if (crc.getValue() != Integer.toUnsignedLong(ByteBuffer.wrap(bytes, at + 8 + n, 4).getInt()) || !kind.matches("[A-Za-z]{4}")) throw bad();
            if (kind.equals("IHDR")) { if (at != 8 || n != 13) throw bad(); }
            else if (kind.equals("IDAT")) { data = true; compressed.write(bytes, at + 8, n); }
            else if (kind.equals("IEND")) { if (!data || n != 0 || at + 12 != bytes.length) throw bad(); end = true; }
            else if (SetHolder.ANIMATION.contains(kind) || Character.isUpperCase(kind.charAt(0)) && !kind.equals("PLTE")) throw bad();
            at += n + 12;
        }
        if (!end) throw bad(); Inflater inflater = new Inflater(); byte[] scanlines = new byte[33793];
        try {
            inflater.setInput(compressed.toByteArray()); int count = 0;
            while (!inflater.finished() && count < scanlines.length) { int n = inflater.inflate(scanlines, count, scanlines.length - count); if (n == 0) break; count += n; }
            if (count < 1 || count > 33792 || !inflater.finished() || inflater.getRemaining() != 0) throw bad();
        } finally { inflater.end(); }
    }
    private static final class SetHolder { static final java.util.Set<String> ANIMATION = java.util.Set.of("acTL", "fcTL", "fdAT"); private SetHolder() { } }
    private static void chunk(ByteArrayOutputStream target, String type, byte[] bytes) throws Exception {
        DataOutputStream out = new DataOutputStream(target); byte[] tag = type.getBytes(StandardCharsets.US_ASCII); out.writeInt(bytes.length); out.write(tag); out.write(bytes);
        CRC32 crc = new CRC32(); crc.update(tag); crc.update(bytes); out.writeInt((int) crc.getValue());
    }
    private static IllegalArgumentException bad() { return new IllegalArgumentException("Unsupported private skin PNG"); }
}
