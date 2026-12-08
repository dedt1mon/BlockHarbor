package blockharbor.fixture.runtime;

import java.awt.Color;
import java.awt.Font;
import java.awt.Graphics2D;
import java.awt.GraphicsEnvironment;
import java.awt.image.BufferedImage;
import java.io.InputStream;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.security.KeyStore;
import java.security.MessageDigest;
import java.time.Instant;
import java.time.ZoneId;
import java.util.Arrays;
import java.util.HexFormat;
import java.util.Locale;
import java.util.function.Consumer;
import java.util.zip.ZipFile;
import javax.net.ssl.SSLContext;
import javax.net.ssl.TrustManager;
import javax.net.ssl.TrustManagerFactory;
import javax.net.ssl.X509TrustManager;

/** Owned delayed runtime probe loaded by the unmodified NeoForge bootstrap. */
public final class RuntimeConsumer implements Consumer<String[]> {
    @Override
    public void accept(String[] arguments) {
        try {
            Path control = null;
            for (int i = 0; i + 1 < arguments.length; i++) {
                if ("--bh-fixture-dir".equals(arguments[i])) {
                    if (control != null) throw new IllegalArgumentException("Repeated control directory");
                    control = Path.of(arguments[++i]).toRealPath();
                }
            }
            if (control == null) throw new IllegalArgumentException("Missing control directory");
            ClassLoader loader = Thread.currentThread().getContextClassLoader();
            if (!"MC-BOOTSTRAP".equals(loader.getName())
                    || !"blockharbor.fixture.boot".equals(getClass().getModule().getName())) {
                throw new IllegalStateException("Official bootstrap did not load the owned runtime probe");
            }
            Path javaHome = Path.of(System.getProperty("java.home")).toRealPath();
            String executable = ProcessHandle.current().info().command().orElseThrow();
            write(control.resolve("ready.json"), "{\"state\":\"waiting-before-runtime-read\""
                    + ",\"javaHome\":" + quote(javaHome.toString())
                    + ",\"processCommand\":" + quote(executable)
                    + ",\"javaVersion\":" + quote(System.getProperty("java.version"))
                    + ",\"runtimeVersion\":" + quote(System.getProperty("java.runtime.version"))
                    + ",\"architecture\":" + quote(System.getProperty("os.arch"))
                    + ",\"classLoader\":" + quote(loader.getName()) + "}");
            waitFor(control.resolve("read.gate"));

            byte[] zipBytes;
            try (ZipFile archive = new ZipFile(control.resolve("late.zip").toFile())) {
                try (InputStream stream = archive.getInputStream(archive.getEntry("runtime-payload.txt"))) {
                    zipBytes = stream.readAllBytes();
                }
            }

            Path trustStorePath = javaHome.resolve("lib/security/cacerts").toRealPath();
            KeyStore trustStore = KeyStore.getInstance(trustStorePath.toFile(), "changeit".toCharArray());
            TrustManagerFactory factory = TrustManagerFactory.getInstance(TrustManagerFactory.getDefaultAlgorithm());
            factory.init(trustStore);
            TrustManager[] managers = factory.getTrustManagers();
            int issuers = 0;
            for (TrustManager manager : managers) {
                if (manager instanceof X509TrustManager x509) issuers += x509.getAcceptedIssuers().length;
            }
            SSLContext tls = SSLContext.getInstance("TLS");
            tls.init(null, managers, null);
            boolean tls13 = Arrays.asList(tls.createSSLEngine().getEnabledProtocols()).contains("TLSv1.3");
            if (issuers <= 0 || !tls13) throw new IllegalStateException("Private trust store or TLS is unavailable");

            Path timezonePath = javaHome.resolve("lib/tzdb.dat").toRealPath();
            int offset = ZoneId.of("Europe/Moscow").getRules()
                    .getOffset(Instant.parse("2020-01-15T00:00:00Z")).getTotalSeconds();
            if (offset != 10800) throw new IllegalStateException("Unexpected pinned timezone result");

            String[] fonts = GraphicsEnvironment.getLocalGraphicsEnvironment().getAvailableFontFamilyNames(Locale.ROOT);
            if (fonts.length == 0) throw new IllegalStateException("Headless font discovery is empty");
            BufferedImage image = new BufferedImage(240, 48, BufferedImage.TYPE_INT_ARGB);
            Graphics2D graphics = image.createGraphics();
            try {
                graphics.setColor(Color.WHITE);
                graphics.fillRect(0, 0, image.getWidth(), image.getHeight());
                graphics.setFont(new Font("Dialog", Font.PLAIN, 16));
                graphics.setColor(Color.BLACK);
                graphics.drawString("BlockHarbor runtime", 4, 28);
            } finally {
                graphics.dispose();
            }
            int[] pixels = image.getRGB(0, 0, image.getWidth(), image.getHeight(), null, 0, image.getWidth());
            int changedPixels = 0;
            ByteBuffer rendered = ByteBuffer.allocate(pixels.length * Integer.BYTES);
            for (int pixel : pixels) {
                if (pixel != Color.WHITE.getRGB()) changedPixels++;
                rendered.putInt(pixel);
            }
            if (changedPixels == 0) throw new IllegalStateException("Headless font rendering produced no glyphs");

            write(control.resolve("result.json"), "{\"javaHome\":" + quote(javaHome.toString())
                    + ",\"processCommand\":" + quote(executable)
                    + ",\"zipValue\":" + quote(new String(zipBytes, StandardCharsets.UTF_8))
                    + ",\"zipSha256\":" + quote(sha256(zipBytes))
                    + ",\"trustStorePath\":" + quote(trustStorePath.toString())
                    + ",\"trustStoreSha256\":" + quote(sha256(Files.readAllBytes(trustStorePath)))
                    + ",\"acceptedIssuers\":" + issuers + ",\"tls13\":" + tls13
                    + ",\"timezonePath\":" + quote(timezonePath.toString())
                    + ",\"timezoneSha256\":" + quote(sha256(Files.readAllBytes(timezonePath)))
                    + ",\"moscowOffsetSeconds\":" + offset
                    + ",\"headless\":" + GraphicsEnvironment.isHeadless()
                    + ",\"fontFamilies\":" + fonts.length
                    + ",\"renderedPixels\":" + changedPixels
                    + ",\"renderSha256\":" + quote(sha256(rendered.array())) + "}");
            waitFor(control.resolve("exit.gate"));
        } catch (Exception failure) {
            throw new IllegalStateException("Owned private-runtime acceptance failed", failure);
        }
    }

    private static String sha256(byte[] bytes) throws Exception {
        return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes));
    }

    private static void waitFor(Path gate) throws Exception {
        long deadline = System.nanoTime() + 180_000_000_000L;
        while (!Files.isRegularFile(gate)) {
            if (System.nanoTime() >= deadline) throw new IllegalStateException("Runtime fixture gate timed out");
            Thread.sleep(25);
        }
    }

    private static void write(Path file, String value) throws Exception {
        Path temporary = file.resolveSibling(file.getFileName() + ".tmp");
        Files.writeString(temporary, value + "\n", StandardCharsets.UTF_8);
        Files.move(temporary, file, StandardCopyOption.REPLACE_EXISTING);
    }

    private static String quote(String value) {
        if (value == null) throw new IllegalArgumentException("Null runtime evidence");
        StringBuilder result = new StringBuilder("\"");
        for (char c : value.toCharArray()) {
            switch (c) {
                case '\\' -> result.append("\\\\");
                case '"' -> result.append("\\\"");
                case '\n' -> result.append("\\n");
                case '\r' -> result.append("\\r");
                case '\t' -> result.append("\\t");
                default -> {
                    if (c < 32) result.append(String.format("\\u%04x", (int) c));
                    else result.append(c);
                }
            }
        }
        return result.append('"').toString();
    }
}
