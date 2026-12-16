package blockharbor.execution.script.bridge;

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
        String digest = ScriptBridge.sha256(ORIGINAL);
        try (GuardedRead guard = ScriptBridge.retainVerified(verified, digest, ORIGINAL.length)) {
            guard.verifyUnchanged();
            require(Arrays.equals(ORIGINAL, Files.readAllBytes(verified)));
            checks++;
        }
        reject(() -> ScriptBridge.retainVerified(verified, "0".repeat(64), ORIGINAL.length));
        Files.write(verified, ORIGINAL); // Failed verification must close its guarded handle.
        reject(() -> ScriptBridge.retainVerified(verified, digest, ORIGINAL.length + 1));
        Files.write(verified, ORIGINAL);
        checks += 4;
        return new Result(checks, windows ? "passed" : "not-applicable");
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
