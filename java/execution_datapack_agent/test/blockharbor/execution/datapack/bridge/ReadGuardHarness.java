package blockharbor.execution.datapack.bridge;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.nio.file.attribute.BasicFileAttributes;
import java.nio.file.attribute.FileTime;
import java.util.Arrays;
import java.util.List;
import java.util.concurrent.TimeUnit;

/** Null-key semantics and actual cross-process Windows sharing denial. */
public final class ReadGuardHarness {
    private static final byte[] ORIGINAL = "owned original input".getBytes(StandardCharsets.US_ASCII);
    private static final byte[] ORDER = "{\r\n\t\"loadOrder\": [\"selected.zip\"]\r\n}\r\n".getBytes(StandardCharsets.UTF_8);
    private ReadGuardHarness() { }

    public static Result run(Path root) throws Exception {
        var stable = new Attributes(20, 100, 90, null);
        require(GuardedRead.same(stable, stable, true));
        require(!GuardedRead.same(stable, stable, false));
        require(!GuardedRead.same(stable, new Attributes(20, 101, 90, null), true));
        require(!GuardedRead.same(stable, new Attributes(20, 100, 91, null), true));
        require(!GuardedRead.same(stable, new Attributes(21, 100, 90, null), true));
        require(!GuardedRead.same(stable, new Attributes(20, 100, 90, "key"), true));
        require(!GuardedRead.same(new Attributes(20, 100, 90, "one"), new Attributes(20, 100, 90, "two"), true));
        require(GuardedRead.same(new Attributes(20, 100, 90, "key"), new Attributes(20, 100, 90, "key"), false));
        int checks = 8;
        Path source = root.resolve("guarded-input.bin"), replacement = root.resolve("replacement-input.bin");
        Files.write(source, ORIGINAL);
        Files.write(replacement, "replacement".getBytes(StandardCharsets.US_ASCII));
        boolean windows = GuardedRead.windowsProvider();
        try (GuardedRead guard = GuardedRead.open(source)) {
            require(Arrays.equals(ORIGINAL, guard.input().readAllBytes()));
            guard.verifyUnchanged();
            checks++;
            if (windows) {
                // A separate JVM must still read the file, but must not write
                // or replace it while the parent's native handle is held.
                Path java = Path.of(System.getProperty("java.home")).resolve("bin/java.exe");
                Process child = new ProcessBuilder(java.toString(), "-cp", System.getProperty("java.class.path"),
                        ReadGuardHarness.class.getName(), source.toString(), replacement.toString())
                        .redirectErrorStream(true).start();
                if (!child.waitFor(15, TimeUnit.SECONDS)) {
                    child.destroyForcibly();
                    child.waitFor(5, TimeUnit.SECONDS);
                    throw new AssertionError("Native read-guard probe timed out");
                }
                String text = new String(child.getInputStream().readAllBytes(), StandardCharsets.UTF_8).trim();
                if (child.exitValue() != 0 || !text.equals("PASS: external read allowed; write and replacement denied")) {
                    throw new AssertionError("Native read-guard probe failed: " + text);
                }
                guard.verifyUnchanged();
                require(Arrays.equals(ORIGINAL, Files.readAllBytes(source)));
                checks += 3;
            }
        }
        if (windows) {
            Files.write(source, "after close".getBytes(StandardCharsets.US_ASCII));
            Files.move(replacement, source, StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
            require(Files.readString(source).equals("replacement"));
            checks += 2;
        }
        Path verified = root.resolve("verified-input.bin");
        Files.write(verified, ORIGINAL);
        String digest = DatapackBridge.sha256(ORIGINAL);
        try (GuardedRead guard = DatapackBridge.retainVerified(verified, digest, ORIGINAL.length)) {
            guard.verifyUnchanged();
            require(Arrays.equals(ORIGINAL, Files.readAllBytes(verified)));
            checks++;
        }
        reject(() -> DatapackBridge.retainVerified(verified, "0".repeat(64), ORIGINAL.length));
        Files.write(verified, ORIGINAL); // Failed verification must close its guarded handle.
        reject(() -> DatapackBridge.retainVerified(verified, digest, ORIGINAL.length + 1));
        Files.write(verified, ORIGINAL);
        checks += 4;
        checks += ordering(root, windows);
        return new Result(checks, windows ? "passed" : "not-applicable");
    }

    private static int ordering(Path root, boolean windows) throws Exception {
        Path retained = root.resolve("guarded-order.json"), source = root.resolve("absent-original-order.json");
        Path replacement = root.resolve("replacement-order.json");
        Files.write(retained, ORDER);
        Files.write(replacement, "{\"loadOrder\":[]}".getBytes(StandardCharsets.UTF_8));
        var pack = new DatapackDescriptor.Pack("config/paxi/datapacks/selected.zip",
                root.resolve("absent-selected.zip"), root.resolve("retained-selected.zip"), 1, "a".repeat(64));
        var order = new DatapackDescriptor.Order(source, retained, ORDER.length, DatapackBridge.sha256(ORDER));
        int checks = 0;
        try (GuardedRead guard = DatapackBridge.retainOrder(order, List.of(pack))) {
            guard.verifyUnchanged();
            require(!Files.exists(source) && Arrays.equals(ORDER, Files.readAllBytes(retained)));
            checks++;
            if (windows) {
                Path java = Path.of(System.getProperty("java.home"), "bin/java.exe");
                Process child = new ProcessBuilder(java.toString(), "-cp", System.getProperty("java.class.path"),
                        ReadGuardHarness.class.getName(), retained.toString(), replacement.toString(), "order")
                        .redirectErrorStream(true).start();
                if (!child.waitFor(15, TimeUnit.SECONDS)) {
                    child.destroyForcibly(); child.waitFor(5, TimeUnit.SECONDS);
                    throw new AssertionError("Native ordering guard probe timed out");
                }
                String text = new String(child.getInputStream().readAllBytes(), StandardCharsets.UTF_8).trim();
                require(child.exitValue() == 0 && text.equals("PASS: external read allowed; write and replacement denied"));
                guard.verifyUnchanged();
                require(Arrays.equals(ORDER, Files.readAllBytes(retained)));
                checks += 3;
            }
        }
        // Both normal exit and every rejected content path must release the
        // handle. These writes are observable Windows sharing checks as well.
        Files.write(retained, ORDER);
        Files.move(replacement, retained, StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
        require(Files.readString(retained).equals("{\"loadOrder\":[]}"));
        Files.write(retained, ORDER);
        checks += 2;
        for (DatapackDescriptor.Order invalid : List.of(
                new DatapackDescriptor.Order(source, retained, 0, order.sha256()),
                new DatapackDescriptor.Order(source, retained, DatapackDescriptor.MAX_ORDER + 1L, order.sha256()),
                new DatapackDescriptor.Order(source, retained, ORDER.length + 1L, order.sha256()),
                new DatapackDescriptor.Order(source, retained, ORDER.length, "0".repeat(64)))) {
            rejectedOrder(invalid, List.of(pack));
            Files.write(retained, ORDER);
            checks += 2;
        }
        for (byte[] invalid : List.of("{\"loadOrder\":[\"foreign.zip\"]}".getBytes(StandardCharsets.UTF_8),
                "{\"loadOrder\":[],\"loadOrder\":[]}".getBytes(StandardCharsets.UTF_8),
                new byte[] {(byte) 0xC3, 0x28})) {
            Files.write(retained, invalid);
            rejectedOrder(new DatapackDescriptor.Order(source, retained, invalid.length, DatapackBridge.sha256(invalid)),
                    List.of(pack));
            Files.write(retained, ORDER);
            checks += 2;
        }
        return checks;
    }

    private static void rejectedOrder(DatapackDescriptor.Order order, List<DatapackDescriptor.Pack> packs) throws Exception {
        try (GuardedRead unexpected = DatapackBridge.retainOrder(order, packs)) {
            unexpected.verifyUnchanged();
        } catch (IllegalStateException | IllegalArgumentException | java.nio.charset.CharacterCodingException expected) { return; }
        throw new AssertionError("Unqualified retained ordering input was accepted");
    }

    public static void main(String[] args) throws Exception {
        Path source = Path.of(args[0]), replacement = Path.of(args[1]);
        require(Arrays.equals(args.length == 3 && args[2].equals("order") ? ORDER : ORIGINAL, Files.readAllBytes(source)));
        denied(() -> Files.writeString(source, "unexpected write"));
        denied(() -> Files.move(replacement, source, StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING));
        System.out.println("PASS: external read allowed; write and replacement denied");
    }

    private static void denied(Operation operation) throws Exception {
        try { operation.run(); } catch (IOException expected) { return; }
        throw new AssertionError("Native sharing denial was not enforced");
    }
    private static void reject(Operation operation) throws Exception {
        try { operation.run(); } catch (IllegalStateException expected) { return; }
        throw new AssertionError("Invalid retained input was accepted");
    }
    private static void require(boolean value) { if (!value) throw new AssertionError("Read-guard contract failed"); }
    @FunctionalInterface private interface Operation { void run() throws Exception; }
    public record Result(int checks, String nativeWindowsReadGuard) { }

    private record Attributes(long size, long modified, long created, Object fileKey) implements BasicFileAttributes {
        @Override public FileTime lastModifiedTime() { return FileTime.fromMillis(modified); }
        @Override public FileTime lastAccessTime() { return FileTime.fromMillis(modified); }
        @Override public FileTime creationTime() { return FileTime.fromMillis(created); }
        @Override public boolean isRegularFile() { return true; }
        @Override public boolean isDirectory() { return false; }
        @Override public boolean isSymbolicLink() { return false; }
        @Override public boolean isOther() { return false; }
    }
}
