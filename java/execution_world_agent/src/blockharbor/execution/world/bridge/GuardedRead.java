package blockharbor.execution.world.bridge;

import java.io.IOException;
import java.io.InputStream;
import java.nio.channels.Channels;
import java.nio.channels.FileChannel;
import java.nio.file.FileSystems;
import java.nio.file.LinkOption;
import java.nio.file.OpenOption;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.nio.file.attribute.BasicFileAttributes;
import java.util.HashSet;
import java.util.Set;

/** A bounded read whose Windows handle denies writes and replacement. */
final class GuardedRead implements AutoCloseable {
    private final Path path;
    private final FileChannel channel;
    private final BasicFileAttributes before;
    private final boolean windowsGuard;

    private GuardedRead(Path path, FileChannel channel, BasicFileAttributes before, boolean windowsGuard) {
        this.path = path;
        this.channel = channel;
        this.before = before;
        this.windowsGuard = windowsGuard;
    }

    static boolean windowsProvider() {
        return FileSystems.getDefault().provider().getClass().getName().equals("sun.nio.fs.WindowsFileSystemProvider");
    }

    static GuardedRead open(Path path) throws Exception {
        BasicFileAttributes prior = WorldBridge.ordinary(path, false);
        boolean windows = windowsProvider();
        Set<OpenOption> options = new HashSet<>(Set.of(StandardOpenOption.READ, LinkOption.NOFOLLOW_LINKS));
        if (windows) {
            // WindowsFileAttributes.fileKey() is always null in the pinned JDK.
            // These options remove FILE_SHARE_WRITE and FILE_SHARE_DELETE from
            // CreateFile. Unsupported options are fatal, never a weak fallback.
            options.add(windowsOption("NOSHARE_WRITE"));
            options.add(windowsOption("NOSHARE_DELETE"));
        }
        FileChannel channel = FileChannel.open(path, options);
        try {
            BasicFileAttributes opened = WorldBridge.ordinary(path, false);
            if (!same(prior, opened, windows) || channel.size() != opened.size()) throw changed();
            return new GuardedRead(path, channel, opened, windows);
        } catch (Exception | Error error) {
            channel.close();
            throw error;
        }
    }

    BasicFileAttributes before() { return before; }
    InputStream input() { return Channels.newInputStream(channel); }

    void verifyUnchanged() throws Exception {
        // Both observations and the complete read/hash happen while the same
        // no-write/no-delete native handle is still held on Windows.
        BasicFileAttributes after = WorldBridge.ordinary(path, false);
        if (!channel.isOpen() || channel.size() != before.size() || !same(before, after, windowsGuard)) throw changed();
    }

    void verifyRetainedHandle() throws Exception {
        // The supported Windows handle itself denies writes and replacement.
        // Parent/directory identities are checked separately by the content store.
        if (!channel.isOpen()) throw changed();
        if (!windowsGuard) verifyUnchanged();
    }

    static boolean same(BasicFileAttributes left, BasicFileAttributes right, boolean guardedWindows) {
        if (left.size() != right.size() || !left.lastModifiedTime().equals(right.lastModifiedTime())
                || !left.creationTime().equals(right.creationTime())) return false;
        Object a = left.fileKey(), b = right.fileKey();
        if (a != null || b != null) return a != null && a.equals(b);
        return guardedWindows;
    }

    private static IOException changed() { return new IOException("Selected input changed during verification"); }

    private static OpenOption windowsOption(String name) throws Exception {
        // This public JDK-specific enum is intentionally resolved from the
        // pinned bootstrap module rather than compiled as a Java SE API.
        Class<?> type = Class.forName("com.sun.nio.file.ExtendedOpenOption", true, null);
        if (!type.isEnum() || type.getModule() != ModuleLayer.boot().findModule("jdk.unsupported").orElseThrow()) {
            throw new IOException("Required Windows sharing guard is unavailable");
        }
        Object value = type.getField(name).get(null);
        if (!(value instanceof OpenOption option)) throw new IOException("Invalid Windows sharing guard");
        return option;
    }

    @Override public void close() throws IOException { channel.close(); }
}
