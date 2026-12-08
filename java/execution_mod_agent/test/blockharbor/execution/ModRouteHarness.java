package blockharbor.execution;

import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Arrays;
import java.util.Base64;

/** Own-code contract tests; the FML/union smoke exercises the official pin. */
public final class ModRouteHarness {
    private ModRouteHarness() { }

    public static void main(String[] arguments) throws Exception {
        byte[] original;
        try (InputStream input = ModRouteHarness.class.getResourceAsStream("ModRouteHarness$Literal.class")) {
            if (input == null) throw new AssertionError("Missing fixture class");
            original = input.readAllBytes();
        }
        byte[] unchanged = original.clone();
        for (String replacement : new String[] {"C:\\private mods\\m", "/private/моды/😀/m"}) {
            byte[] rewritten = ModRouteAgent.rewrite(original, replacement);
            Class<?> type = new BytesLoader().define(rewritten);
            require(replacement.equals(type.getMethod("folder").invoke(null)), "Modified constant was not used");
            require("config".equals(type.getMethod("config").invoke(null)), "Unrelated constant changed");
            require(Arrays.equals(original, unchanged), "Input byte array mutated");
        }
        rejects(() -> ModRouteAgent.rewrite(new byte[0], "/private/mods"));
        rejects(() -> ModRouteAgent.rewrite(Arrays.copyOf(original, 20), "/private/mods"));
        byte[] badVersion = original.clone();
        badVersion[7] = 64;
        rejects(() -> ModRouteAgent.rewrite(badVersion, "/private/mods"));
        rejects(() -> ModRouteAgent.rewrite(original, "x".repeat(65536)));
        rejects(() -> ModRouteAgent.rewrite(ModRouteAgent.rewrite(original, "other"), "/private/mods"));
        for (String invalid : new String[] {"", "relative", "../mods", "/a/../mods", "/bad\nmods", "/bad\0mods"}) {
            rejects(() -> ModRouteAgent.canonicalPath(invalid));
        }
        String absolute = Path.of("owned-path").toAbsolutePath().normalize().toString();
        require(ModRouteAgent.canonicalPath(absolute).equals(Path.of(absolute)), "Canonical path changed");
        if (arguments.length != 1) throw new AssertionError("Missing config fixture directory");
        configContracts(Path.of(arguments[0]));
        System.out.println("PASS: owned agent classfile, path and ASCII config option contracts");
    }

    private static void configContracts(Path root) throws Exception {
        boolean checkedPadding = false;
        // Adjacent UTF-8 lengths guarantee a padded case on every host path.
        for (String name : new String[] {"моды 😀 space", "моды 😀 spacex"}) {
            Path lease = root.resolve(name);
            Path file = lease.resolve("inputs/a/route.conf");
            Path mods = lease.resolve("inputs/m");
            Path loader = lease.resolve("inputs/j/loader-4.0.45.jar");
            Path receipt = lease.resolve("mod-route.receipt");
            Files.createDirectories(file.getParent());
            Files.createDirectories(mods);
            Files.createDirectories(loader.getParent());
            Files.writeString(loader, "config fixture; no class loading", StandardCharsets.US_ASCII);
            Files.writeString(file, "BlockHarborExecutionMods/1\nmods=" + encode(mods)
                    + "\nloader=" + encode(loader) + "\nreceipt=" + encode(receipt) + "\n",
                    StandardCharsets.US_ASCII);
            String encoded = encode(file);
            String options = "config64/1:" + encoded;
            require(options.codePoints().allMatch(code -> code < 128), "Options must be ASCII");
            ModRouteAgent.Config config = ModRouteAgent.readConfig(options);
            require(config.file().equals(file) && config.mods().equals(mods)
                    && config.loader().equals(loader) && config.receipt().equals(receipt),
                    "Unicode config path or owner layout changed");
            require(!Files.exists(receipt), "Reading config wrote a receipt");
            for (String invalid : new String[] {null, "", file.toString(), "config=" + encoded,
                    "config64/2:" + encoded, "config64/1:", "config64/1:?", options + "=", options + "\n",
                    "config64/1:" + "A".repeat(ModRouteAgent.MAX_CONFIG),
                    "config64/1:" + Base64.getEncoder().encodeToString(new byte[] {(byte) 0xc3, 0x28}),
                    "config64/1:" + Base64.getEncoder().encodeToString("relative".getBytes(StandardCharsets.UTF_8))}) {
                rejects(() -> ModRouteAgent.readConfig(invalid));
            }
            if (encoded.endsWith("=")) {
                rejects(() -> ModRouteAgent.readConfig("config64/1:" + encoded.replace("=", "")));
                checkedPadding = true;
            }
            Path foreign = lease.resolve("route.conf");
            Files.copy(file, foreign);
            rejects(() -> ModRouteAgent.readConfig("config64/1:" + encode(foreign)));
        }
        require(checkedPadding, "Canonical Base64 padding was not checked");
    }

    private static String encode(Path path) {
        return Base64.getEncoder().encodeToString(path.toString().getBytes(StandardCharsets.UTF_8));
    }

    private static void rejects(Check action) throws Exception {
        try {
            action.run();
        } catch (Exception expected) {
            return;
        }
        throw new AssertionError("Invalid fixture was accepted");
    }

    private static void require(boolean condition, String message) {
        if (!condition) throw new AssertionError(message);
    }

    @FunctionalInterface
    interface Check { void run() throws Exception; }

    private static final class BytesLoader extends ClassLoader {
        BytesLoader() { super(null); }
        Class<?> define(byte[] bytes) { return defineClass(null, bytes, 0, bytes.length); }
    }

    public static final class Literal {
        private Literal() { }
        public static String folder() { return "mods"; }
        public static String config() { return "config"; }
    }
}
