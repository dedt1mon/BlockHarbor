/* Owned acceptance fixture, not Fabric or Minecraft implementation code.
 * The entrypoint name exercises the launcher's supported Fabric command shape.
 * The payload class and resource live in a different JAR and are first requested
 * only after the controlling test has replaced the original cache JAR.
 */
package net.fabricmc.loader.impl.launch.knot;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.URL;
import java.net.JarURLConnection;
import java.net.URLConnection;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.nio.file.StandardCopyOption;
import java.security.MessageDigest;

public final class KnotClient {
    private KnotClient() { }

    private static String json(String value) {
        StringBuilder result = new StringBuilder("\"");
        for (int i = 0; i < value.length(); i++) {
            char character = value.charAt(i);
            if (character == '\\' || character == '"') {
                result.append('\\').append(character);
            } else if (character < 32) {
                String hex = Integer.toHexString(character);
                result.append("\\u");
                for (int n = hex.length(); n < 4; n++) result.append('0');
                result.append(hex);
            } else {
                result.append(character);
            }
        }
        return result.append('"').toString();
    }

    private static String sha256(byte[] data) throws Exception {
        StringBuilder result = new StringBuilder();
        for (byte value : MessageDigest.getInstance("SHA-256").digest(data)) {
            int unsigned = value & 255;
            result.append("0123456789abcdef".charAt(unsigned >>> 4));
            result.append("0123456789abcdef".charAt(unsigned & 15));
        }
        return result.toString();
    }

    private static void waitFor(Path gate) throws Exception {
        long deadline = System.nanoTime() + 120_000_000_000L;
        while (!Files.isRegularFile(gate)) {
            if (System.nanoTime() >= deadline) throw new IllegalStateException("Fixture gate timed out: " + gate.getFileName());
            Thread.sleep(20);
        }
    }

    private static void writeResult(Path path, String value) throws Exception {
        Path temporary = path.resolveSibling(path.getFileName().toString() + ".tmp");
        Files.write(temporary, value.getBytes(StandardCharsets.UTF_8));
        Files.move(temporary, path, StandardCopyOption.ATOMIC_MOVE);
    }

    public static void main(String[] arguments) throws Exception {
        if (arguments.length != 1) throw new IllegalArgumentException("Expected an owned control directory");
        Path control = Paths.get(arguments[0]);
        if (!Files.isDirectory(control)) throw new IllegalArgumentException("Missing control directory");
        writeResult(control.resolve("ready.json"), "{\"state\":\"waiting-before-payload-read\"}\n");
        waitFor(control.resolve("read.gate"));

        ClassLoader loader = Thread.currentThread().getContextClassLoader();
        Class<?> payload = Class.forName("blockharbor.acceptance.LatePayload", true, loader);
        Object value = payload.getMethod("value").invoke(null);
        if (!(value instanceof String)) throw new IllegalStateException("Unexpected payload result");
        URL resource = loader.getResource("blockharbor/acceptance/payload.txt");
        if (resource == null) throw new IllegalStateException("Payload resource is absent");
        URLConnection connection = resource.openConnection();
        if (!(connection instanceof JarURLConnection)) throw new IllegalStateException("Resource was not loaded from a JAR");
        Path resourceJar = Paths.get(((JarURLConnection) connection).getJarFileURL().toURI()).toRealPath();
        Path classJar = Paths.get(payload.getProtectionDomain().getCodeSource().getLocation().toURI()).toRealPath();
        Path bootJar = Paths.get(KnotClient.class.getProtectionDomain().getCodeSource().getLocation().toURI()).toRealPath();
        byte[] bytes;
        try (InputStream input = connection.getInputStream(); ByteArrayOutputStream output = new ByteArrayOutputStream()) {
            byte[] buffer = new byte[1024];
            int count;
            while ((count = input.read(buffer)) != -1) {
                output.write(buffer, 0, count);
                if (output.size() > 4096) throw new IllegalStateException("Fixture resource is too large");
            }
            bytes = output.toByteArray();
        }
        String result = "{\"classValue\":" + json((String) value)
            + ",\"resourceValue\":" + json(new String(bytes, StandardCharsets.UTF_8))
            + ",\"resourceSha256\":" + json(sha256(bytes))
            + ",\"bootJar\":" + json(bootJar.toString())
            + ",\"classJar\":" + json(classJar.toString())
            + ",\"resourceJar\":" + json(resourceJar.toString())
            + ",\"classOrigin\":" + json(payload.getProtectionDomain().getCodeSource().getLocation().toURI().toString())
            + ",\"resourceOrigin\":" + json(resource.toExternalForm()) + "}\n";
        writeResult(control.resolve("result.json"), result);
        waitFor(control.resolve("exit.gate"));
    }
}
