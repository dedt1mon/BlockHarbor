package blockharbor.fixture.boot;

import java.io.InputStream;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.time.Duration;
import java.time.Instant;
import java.util.HexFormat;
import java.util.function.Consumer;

/** Owned acceptance service loaded by the unmodified official BootstrapLauncher. */
public final class LaunchConsumer implements Consumer<String[]> {
    private static final String PAYLOAD = "blockharbor.fixture.late.LatePayload";
    private static final String RESOURCE = "blockharbor/fixture/late/payload.txt";

    @Override
    public void accept(String[] arguments) {
        try {
            Path control = null;
            for (int i = 0; i + 1 < arguments.length; i++) {
                if ("--bh-fixture-dir".equals(arguments[i])) {
                    if (control != null) throw new IllegalArgumentException("Repeated fixture directory");
                    control = Path.of(arguments[++i]).toRealPath();
                }
            }
            if (control == null) throw new IllegalArgumentException("Missing fixture directory");
            ClassLoader loader = Thread.currentThread().getContextClassLoader();
            if (!"MC-BOOTSTRAP".equals(loader.getName())
                    || !"blockharbor.fixture.boot".equals(getClass().getModule().getName())) {
                throw new IllegalStateException("The official modular bootstrap did not load the owned service");
            }
            if (getClass().getModule().getLayer().findModule("blockharbor.fixture.client").isPresent()) {
                throw new IllegalStateException("The original client alias filename was not ignored");
            }
            Class<?> bootstrap = Class.forName("cpw.mods.bootstraplauncher.BootstrapLauncher", false, loader);
            Class<?> secureJar = Class.forName("cpw.mods.jarhandling.SecureJar", false, loader);
            write(control.resolve("ready.json"), "{\"state\":\"waiting-before-payload-read\","+
                    "\"classLoader\":" + quote(loader.getName()) + ",\"serviceModule\":"+
                    quote(getClass().getModule().getName()) + ",\"clientAliasIgnored\":true}");
            waitFor(control.resolve("read.gate"));
            Class<?> nashorn = Class.forName("org.openjdk.nashorn.api.scripting.NashornScriptEngineFactory", false, loader);
            Class<?> payload = Class.forName(PAYLOAD, true, loader);
            String value = (String) payload.getMethod("value").invoke(null);
            URL resource = loader.getResource(RESOURCE);
            if (resource == null) throw new IllegalStateException("Missing delayed resource");
            byte[] bytes;
            try (InputStream stream = resource.openStream()) {
                bytes = stream.readAllBytes();
            }
            String resourceValue = new String(bytes, StandardCharsets.US_ASCII);
            write(control.resolve("result.json"), "{\"classValue\":" + quote(value)
                    + ",\"resourceValue\":" + quote(resourceValue)
                    + ",\"resourceSha256\":" + quote(HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes)))
                    + ",\"bootstrapOrigin\":" + quote(origin(bootstrap))
                    + ",\"secureJarOrigin\":" + quote(origin(secureJar))
                    + ",\"nashornOrigin\":" + quote(origin(nashorn))
                    + ",\"serviceOrigin\":" + quote(origin(getClass()))
                    + ",\"payloadOrigin\":" + quote(origin(payload))
                    + ",\"payloadModuleLocation\":" + quote(payload.getModule().getLayer().configuration()
                            .findModule(payload.getModule().getName()).orElseThrow().reference().location().orElseThrow().toString())
                    + ",\"resourceOrigin\":" + quote(resource.toExternalForm())
                    + ",\"libraryDirectory\":" + quote(System.getProperty("libraryDirectory"))
                    + ",\"classLoader\":" + quote(loader.getName()) + "}");
            waitFor(control.resolve("exit.gate"));
        } catch (Exception failure) {
            throw new IllegalStateException("Owned NeoForge bootstrap acceptance failed", failure);
        }
    }

    private static String origin(Class<?> type) {
        return type.getProtectionDomain().getCodeSource().getLocation().toExternalForm();
    }

    private static void waitFor(Path gate) throws Exception {
        Instant deadline = Instant.now().plus(Duration.ofSeconds(120));
        while (!Files.isRegularFile(gate)) {
            if (Instant.now().isAfter(deadline)) throw new IllegalStateException("Fixture gate timed out");
            Thread.sleep(25);
        }
    }

    private static void write(Path file, String value) throws Exception {
        Path temporary = file.resolveSibling(file.getFileName() + ".tmp");
        Files.writeString(temporary, value + "\n", StandardCharsets.UTF_8);
        Files.move(temporary, file, java.nio.file.StandardCopyOption.REPLACE_EXISTING);
    }

    private static String quote(String value) {
        if (value == null) throw new IllegalArgumentException("Null evidence");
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
