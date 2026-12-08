package blockharbor.execution;

import java.io.InputStream;
import java.nio.file.Path;
import java.util.Arrays;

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
        System.out.println("PASS: owned agent classfile and path contracts");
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
