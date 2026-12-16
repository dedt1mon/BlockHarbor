package blockharbor.join.bridge;

import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.nio.file.StandardOpenOption;
import java.nio.file.FileSystemException;
import java.nio.file.attribute.BasicFileAttributes;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.List;
import java.util.UUID;

/** Reuses the pinned M1 native Windows read guards; no second filesystem authority. */
final class JoinFiles {
    private final Class<?> world;
    private final Method read, ordinary, retain;
    private final List<AutoCloseable> handles = new ArrayList<>();
    private Path directory;
    private BasicFileAttributes directoryIdentity, previousIdentity;
    private byte[] descriptor;
    private byte[] previousStatus;

    JoinFiles() throws Exception {
        world = Class.forName("blockharbor.execution.world.bridge.WorldBridge", false, null);
        if (world.getClassLoader() != null || world.getModule().isNamed()) throw bad();
        read = declared(world, "read", Path.class, int.class);
        ordinary = declared(world, "ordinary", Path.class, boolean.class);
        retain = declared(world, "retainVerified", Path.class, String.class, long.class);
    }
    byte[] read(Path path, int maximum) throws Exception { return (byte[]) invoke(read, null, path, maximum); }
    BasicFileAttributes ordinary(Path path, boolean folder) throws Exception { return (BasicFileAttributes) invoke(ordinary, null, path, folder); }
    void hold(Path path, String sha, long maximum) throws Exception { handles.add((AutoCloseable) retain.invoke(null, path, sha, maximum)); }
    void bind(Path path, byte[] raw) throws Exception {
        directory = path.getParent(); directoryIdentity = ordinary(directory, true); descriptor = raw.clone();
        if (Files.exists(directory.resolve("status.json"), LinkOption.NOFOLLOW_LINKS)) throw bad();
        hold(path, hash(raw), 32768);
        hold(directory.getParent().resolve("inputs/a/world-join.json"), hash(raw), 32768);
    }
    void check() throws Exception {
        if (!sameParent(directoryIdentity, ordinary(directory, true))) throw bad();
        if (!java.util.Arrays.equals(descriptor, read(directory.resolve("descriptor.json"), 32768))) throw bad();
    }
    byte[] commands() throws Exception {
        Path path = directory.resolve("commands.json");
        for (int attempt = 0; ; attempt++) {
            check();
            BasicFileAttributes before;
            try { before = ordinary(path, false); } catch (java.nio.file.NoSuchFileException absent) { return null; }
            try { byte[] bytes = read(path, 32768); check(); return bytes; }
            catch (Exception failure) {
                check(); // Immutable descriptor and directory anchors are never retryable.
                BasicFileAttributes after;
                try { after = ordinary(path, false); } catch (java.nio.file.NoSuchFileException absent) { after = null; }
                if (attempt >= 7 || !retryable(before, after, failure, windows())) throw failure;
                Thread.sleep(5);
            }
        }
    }
    void publish(byte[] bytes) throws Exception {
        check(); if (bytes.length > 32768) throw bad();
        Path target = directory.resolve("status.json");
        previous(target);
        Path temporary = directory.resolve(".status-" + UUID.randomUUID().toString().replace("-", "") + ".tmp");
        BasicFileAttributes created = null;
        try {
            try (var channel = Files.newByteChannel(temporary, java.util.Set.of(StandardOpenOption.CREATE_NEW, StandardOpenOption.WRITE, LinkOption.NOFOLLOW_LINKS))) {
                created = ordinary(temporary, false); java.nio.ByteBuffer buffer = java.nio.ByteBuffer.wrap(bytes);
                while (buffer.hasRemaining()) channel.write(buffer);
            }
            BasicFileAttributes temporaryIdentity = ordinary(temporary, false); check();
            long deadline = System.nanoTime() + 1_000_000_000L;
            while (true) {
                check(); previous(target);
                if (!sameFile(temporaryIdentity, ordinary(temporary, false)) || !java.util.Arrays.equals(bytes, read(temporary, 32768))) throw bad();
                try { Files.move(temporary, target, StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING); break; }
                catch (java.nio.file.AtomicMoveNotSupportedException unsupported) { throw unsupported; }
                catch (FileSystemException busy) { if (!windows() || System.nanoTime() >= deadline) throw busy; Thread.sleep(10); }
            }
            previousIdentity = ordinary(target, false);
            if (!sameFile(temporaryIdentity, previousIdentity) || !java.util.Arrays.equals(bytes, read(target, 32768))) throw bad();
            previousStatus = bytes.clone();
        } finally {
            if (created != null) try {
                check(); if (sameIdentity(created, ordinary(temporary, false))) Files.delete(temporary);
            } catch (Exception absentOrReplaced) { /* Cleanup never follows an unowned replacement. */ }
        }
    }
    private void previous(Path target) throws Exception {
        if (previousStatus == null) { if (Files.exists(target, LinkOption.NOFOLLOW_LINKS)) throw bad(); }
        else if (!sameFile(previousIdentity, ordinary(target, false)) || !java.util.Arrays.equals(previousStatus, read(target, 32768))) throw bad();
    }
    static boolean sameParent(BasicFileAttributes before, BasicFileAttributes after) {
        if (before == null || after == null || !before.isDirectory() || !after.isDirectory() || before.isSymbolicLink() || after.isSymbolicLink()
                || !before.creationTime().equals(after.creationTime())) return false;
        Object left = before.fileKey(), right = after.fileKey();
        return left == null && right == null || left != null && left.equals(right);
    }
    static boolean sameFile(BasicFileAttributes before, BasicFileAttributes after) {
        return sameIdentity(before, after) && before.size() == after.size() && before.lastModifiedTime().equals(after.lastModifiedTime());
    }
    static boolean sameIdentity(BasicFileAttributes before, BasicFileAttributes after) {
        if (before == null || after == null || !before.isRegularFile() || !after.isRegularFile() || before.isSymbolicLink() || after.isSymbolicLink()
                || !before.creationTime().equals(after.creationTime())) return false;
        Object left = before.fileKey(), right = after.fileKey();
        return left == null && right == null || left != null && left.equals(right);
    }
    static boolean retryable(BasicFileAttributes before, BasicFileAttributes after, Exception failure, boolean windows) {
        if (before == null || after == null || !before.isRegularFile() || !after.isRegularFile()
                || before.isSymbolicLink() || after.isSymbolicLink() || after.size() <= 0 || after.size() > 32768) return false;
        // Parsing is outside this read path. Only an observed ordinary-file
        // replacement or a Windows sharing failure can enter the bounded retry.
        if (!sameFile(before, after)) return failure instanceof java.io.IOException;
        return windows && failure instanceof FileSystemException
                && !(failure instanceof java.nio.file.AtomicMoveNotSupportedException)
                && !(failure instanceof java.nio.file.NoSuchFileException);
    }
    static boolean windows() { return java.nio.file.FileSystems.getDefault().provider().getClass().getName().equals("sun.nio.fs.WindowsFileSystemProvider"); }
    Object world(JoinDescriptor d) throws Exception {
        Object active = field(world, "active").get(null); if (active == null || Boolean.TRUE.equals(field(world, "disabled").get(active))) throw bad();
        Object actual = field(world, "descriptor").get(active);
        for (String key : List.of("runId", "profileId", "snapshotId", "slot")) {
            Object value = actual.getClass().getMethod(key).invoke(actual);
            Object expected = switch (key) { case "runId" -> d.runId(); case "profileId" -> d.profileId(); case "snapshotId" -> d.snapshotId(); default -> d.slot(); };
            if (!expected.equals(value)) throw bad();
        }
        if (!d.worldAgent().equals(((Path) actual.getClass().getMethod("file").invoke(actual)).getParent().resolve("world-observer.jar"))) throw bad();
        return active;
    }
    Path origin(Object active, Module module, java.security.ProtectionDomain domain) throws Exception {
        return archive(active, module, domain, "e4steam");
    }
    Path archive(Object active, Module module, java.security.ProtectionDomain domain, String moduleName) throws Exception {
        Object origins = field(world, "origins").get(active);
        Method method = declared(origins.getClass(), "singleArchive", Module.class, String.class, java.security.ProtectionDomain.class);
        return (Path) method.invoke(origins, module, moduleName, domain);
    }
    void clientOrigin(Object active, Module module, java.security.ProtectionDomain domain) throws Exception {
        Object origins = field(world, "origins").get(active);
        declared(origins.getClass(), "client", Module.class, java.security.ProtectionDomain.class).invoke(origins, module, domain);
    }
    Class<?> worldClass() { return world; }
    void loader(Object active, ClassLoader candidate) throws Exception {
        declared(world, "loaderShape", ClassLoader.class).invoke(null, candidate);
        // A transformer may run while the game thread owns WorldBridge's
        // monitor. Use its existing volatile compatibility query to avoid a
        // class-loader-lock -> world-monitor reverse order.
        if (!Boolean.TRUE.equals(declared(world, "serverConfigLoaderCompatible", ClassLoader.class).invoke(active, candidate))) throw bad();
    }
    static Field field(Class<?> type, String name) throws Exception { Field f = type.getDeclaredField(name); if (!f.trySetAccessible()) throw bad(); return f; }
    static Method declared(Class<?> type, String name, Class<?>... parameters) throws Exception { Method m = type.getDeclaredMethod(name, parameters); if (!m.trySetAccessible()) throw bad(); return m; }
    static String hash(byte[] bytes) throws Exception { return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes)); }
    private static Object invoke(Method method, Object owner, Object... args) throws Exception {
        try { return method.invoke(owner, args); }
        catch (java.lang.reflect.InvocationTargetException wrapper) {
            if (wrapper.getCause() instanceof Exception failure) throw failure;
            if (wrapper.getCause() instanceof Error failure) throw failure;
            throw wrapper;
        }
    }
    void close() { for (AutoCloseable handle : handles) try { handle.close(); } catch (Exception ignored) { } }
    private static IllegalStateException bad() { return new IllegalStateException("Private join files unavailable"); }
}
