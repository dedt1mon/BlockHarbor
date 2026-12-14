package blockharbor.tcpworld.bridge;

import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.channels.FileChannel;
import java.nio.file.FileSystems;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.OpenOption;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.nio.file.StandardOpenOption;
import java.nio.file.attribute.BasicFileAttributes;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.HexFormat;
import java.util.List;
import java.util.Set;
import java.util.UUID;

/** Retained Windows no-write/no-delete inputs and bounded atomic status IO. */
final class ObserverFiles implements AutoCloseable {
    private final Descriptor descriptor;
    private final List<Guard> guards = new ArrayList<>();
    private final List<Parent> parents = new ArrayList<>();
    private byte[] previous;
    private BasicFileAttributes previousIdentity;
    record Parent(Path path, BasicFileAttributes identity) { }

    ObserverFiles(Descriptor descriptor) throws Exception {
        this.descriptor = descriptor;
        try {
            for (Path path : List.of(descriptor.path().getParent(), descriptor.report().getParent())) {
                for (Path current = path; current != null && current.getParent() != null; current = current.getParent()) {
                    parents.add(new Parent(current, ordinary(current, true)));
                }
            }
            guards.add(Guard.verified(descriptor.path(), descriptor.bytes().length, hash(descriptor.bytes())));
            for (Descriptor.Input input : descriptor.inputs()) guards.add(Guard.verified(input.path(), input.size(), input.sha256()));
            if (Files.exists(descriptor.report(), LinkOption.NOFOLLOW_LINKS)
                    || Files.exists(descriptor.report().resolveSibling("revoked"), LinkOption.NOFOLLOW_LINKS)) throw bad();
            check();
        } catch (Exception | Error error) { close(); throw error; }
    }

    void check() throws Exception {
        for (Parent parent : parents) if (!sameDirectory(parent.identity(), ordinary(parent.path(), true))) throw bad();
        for (Guard guard : guards) guard.check();
    }

    void publish(byte[] raw) throws Exception {
        if (raw.length == 0 || raw.length > 8192) throw bad();
        check(); previous();
        Path target = descriptor.report();
        Path temporary = target.resolveSibling(".status-" + UUID.randomUUID().toString().replace("-", "") + ".tmp");
        BasicFileAttributes created = null;
        try {
            try (FileChannel channel = FileChannel.open(temporary, Set.of(StandardOpenOption.WRITE, StandardOpenOption.CREATE_NEW, LinkOption.NOFOLLOW_LINKS))) {
                created = ordinary(temporary, false);
                ByteBuffer bytes = ByteBuffer.wrap(raw); while (bytes.hasRemaining()) channel.write(bytes);
            }
            BasicFileAttributes finished = ordinary(temporary, false);
            long until = System.nanoTime() + 1_000_000_000L;
            while (true) {
                check(); previous();
                if (!sameFile(finished, ordinary(temporary, false), windows()) || !Arrays.equals(raw, read(temporary, 8192))) throw bad();
                try { Files.move(temporary, target, StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING); break; }
                catch (java.nio.file.AtomicMoveNotSupportedException unsupported) { throw unsupported; }
                catch (java.nio.file.FileSystemException busy) {
                    if (!windows() || System.nanoTime() > until) throw busy;
                    Thread.sleep(10);
                }
            }
            previousIdentity = ordinary(target, false);
            if (!sameFile(finished, previousIdentity, windows()) || !Arrays.equals(raw, read(target, 8192))) throw bad();
            previous = raw.clone();
        } finally {
            if (created != null) try {
                check();
                BasicFileAttributes current = ordinary(temporary, false);
                if (sameIdentity(created, current, windows())) Files.delete(temporary);
            } catch (Exception absentOrReplaced) { /* No cleanup follows an unowned replacement. */ }
        }
    }

    private void previous() throws Exception {
        Path path = descriptor.report();
        if (previous == null) { if (Files.exists(path, LinkOption.NOFOLLOW_LINKS)) throw bad(); }
        else if (!sameFile(previousIdentity, ordinary(path, false), windows()) || !Arrays.equals(previous, read(path, 8192))) throw bad();
    }

    void invalidate() {
        // Do not require unchanged inputs here: a broken input guard is itself
        // a reason to revoke. The separate terminal marker also covers a last
        // publication that failed after its atomic replacement had completed.
        try {
            for (Parent parent : parents) if (!sameDirectory(parent.identity(), ordinary(parent.path(), true))) throw bad();
            Path marker = descriptor.report().resolveSibling("revoked");
            try (FileChannel channel = FileChannel.open(marker, Set.of(StandardOpenOption.WRITE, StandardOpenOption.CREATE_NEW, LinkOption.NOFOLLOW_LINKS))) {
                channel.write(ByteBuffer.wrap(new byte[]{1})); channel.force(true);
            } catch (java.nio.file.FileAlreadyExistsException alreadyRevoked) { /* Any marker is a terminal refusal. */ }
        } catch (Exception unavailable) { /* Still try to remove only the verified owned status below. */ }
        try {
            for (Parent parent : parents) if (!sameDirectory(parent.identity(), ordinary(parent.path(), true))) throw bad();
            previous();
            if (previous != null) Files.delete(descriptor.report());
            previous = null; previousIdentity = null;
        } catch (Exception unavailableOrReplaced) { /* IO failure also remains subject to the finite reader expiry. */ }
    }

    static byte[] read(Path path, int maximum) throws Exception {
        try (Guard guard = Guard.open(path)) {
            if (guard.identity.size() <= 0 || guard.identity.size() > maximum) throw bad();
            ByteBuffer bytes = ByteBuffer.allocate((int) guard.identity.size() + 1);
            while (bytes.hasRemaining() && guard.channel.read(bytes) != -1) { }
            guard.check();
            if (bytes.position() != guard.identity.size()) throw bad();
            return Arrays.copyOf(bytes.array(), bytes.position());
        }
    }

    static BasicFileAttributes ordinary(Path path, boolean directory) throws Exception {
        Path current = path.getRoot();
        if (current == null || path.getFileSystem() != FileSystems.getDefault() || !path.normalize().equals(path)) throw bad();
        BasicFileAttributes result = null;
        for (Path part : path) {
            current = current.resolve(part); result = Files.readAttributes(current, BasicFileAttributes.class, LinkOption.NOFOLLOW_LINKS);
            boolean last = current.equals(path);
            if (result.isSymbolicLink() || result.isOther() || (last && !directory ? !result.isRegularFile() : !result.isDirectory())
                    || !current.toRealPath().equals(current.toRealPath(LinkOption.NOFOLLOW_LINKS))) throw bad();
        }
        if (result == null || !path.toRealPath().equals(path)) throw bad();
        if (!directory && !windows() && Files.getFileStore(path).supportsFileAttributeView("unix")) {
            Object links = Files.getAttribute(path, "unix:nlink", LinkOption.NOFOLLOW_LINKS);
            if (!(links instanceof Number number) || number.longValue() != 1) throw bad();
        }
        return result;
    }

    static boolean windows() { return FileSystems.getDefault().provider().getClass().getName().equals("sun.nio.fs.WindowsFileSystemProvider"); }
    static boolean sameIdentity(BasicFileAttributes first, BasicFileAttributes second, boolean guarded) {
        if (first == null || second == null || !first.creationTime().equals(second.creationTime())
                || first.isDirectory() != second.isDirectory() || first.isRegularFile() != second.isRegularFile()) return false;
        Object a = first.fileKey(), b = second.fileKey();
        return a != null && a.equals(b) || guarded && a == null && b == null;
    }
    static boolean sameDirectory(BasicFileAttributes a, BasicFileAttributes b) { return a.isDirectory() && b.isDirectory() && sameIdentity(a, b, windows()); }
    static boolean sameFile(BasicFileAttributes a, BasicFileAttributes b, boolean guarded) {
        return a != null && b != null && a.isRegularFile() && b.isRegularFile() && sameIdentity(a, b, guarded)
                && a.size() == b.size() && a.lastModifiedTime().equals(b.lastModifiedTime());
    }
    static String hash(byte[] raw) throws Exception { return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(raw)); }
    private static IOException bad() { return new IOException("Private Vanilla observer files unavailable"); }

    static final class Guard implements AutoCloseable {
        private final Path path;
        private final FileChannel channel;
        private final BasicFileAttributes identity;
        private final boolean guardedWindows;
        private Guard(Path path, FileChannel channel, BasicFileAttributes identity, boolean windows) {
            this.path = path; this.channel = channel; this.identity = identity; this.guardedWindows = windows;
        }
        static Guard open(Path path) throws Exception {
            BasicFileAttributes before = ordinary(path, false);
            boolean windows = windows();
            Set<OpenOption> options = new HashSet<>(Set.of(StandardOpenOption.READ, LinkOption.NOFOLLOW_LINKS));
            if (windows) {
                Class<?> type = Class.forName("com.sun.nio.file.ExtendedOpenOption", true, null);
                if (!type.isEnum() || type.getModule() != ModuleLayer.boot().findModule("jdk.unsupported").orElseThrow()) throw bad();
                for (String name : List.of("NOSHARE_WRITE", "NOSHARE_DELETE")) {
                    Object item = type.getField(name).get(null);
                    if (!(item instanceof OpenOption option)) throw bad();
                    options.add(option);
                }
            }
            FileChannel channel = FileChannel.open(path, options);
            try {
                BasicFileAttributes opened = ordinary(path, false);
                if (!sameFile(before, opened, windows) || channel.size() != opened.size()) throw bad();
                return new Guard(path, channel, opened, windows);
            } catch (Exception | Error error) { channel.close(); throw error; }
        }
        static Guard verified(Path path, long size, String expected) throws Exception {
            Guard guard = open(path);
            try {
                if (size <= 0 || size > 512L * 1024 * 1024 || guard.identity.size() != size) throw bad();
                MessageDigest digest = MessageDigest.getInstance("SHA-256");
                ByteBuffer buffer = ByteBuffer.allocate(65536); long read = 0;
                while (true) {
                    int amount = guard.channel.read(buffer); if (amount == -1) break;
                    read += amount; if (read > size) throw bad();
                    buffer.flip(); digest.update(buffer); buffer.clear();
                }
                guard.check();
                if (read != size || !HexFormat.of().formatHex(digest.digest()).equals(expected)) throw bad();
                return guard;
            } catch (Exception | Error error) { guard.close(); throw error; }
        }
        void check() throws Exception {
            if (!channel.isOpen()) throw bad();
            // Native Windows handles deny both writes and replacement; Linux
            // is a verification host and additionally checks retained stamps.
            if (!guardedWindows && (!sameFile(identity, ordinary(path, false), false) || channel.size() != identity.size())) throw bad();
        }
        @Override public void close() throws IOException { channel.close(); }
    }

    @Override public void close() {
        for (Guard guard : guards) try { guard.close(); } catch (IOException ignored) { }
    }
}
