package blockharbor.execution.config.bridge;

import java.nio.ByteBuffer;
import java.nio.channels.FileChannel;
import java.nio.file.AtomicMoveNotSupportedException;
import java.nio.file.FileSystemException;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.NoSuchFileException;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.nio.file.StandardOpenOption;
import java.nio.file.attribute.BasicFileAttributes;
import java.util.Arrays;

/** One owned atomic receipt; replacement contention never changes its meaning. */
final class SelectedConfigWriter {
    private static final long RETRY_NANOS = 1_000_000_000L;
    private final Path receipt, temporary;
    private final BasicFileAttributes parent;
    private final boolean windows;
    private BasicFileAttributes previousIdentity;
    private byte[] previousBytes;
    private boolean failed;
    private volatile long refusedAttempts;

    private record Snapshot(BasicFileAttributes identity, byte[] bytes) { }

    SelectedConfigWriter(Path receipt) throws Exception {
        if (receipt == null || !receipt.isAbsolute() || receipt.getParent() == null) throw invalid();
        this.receipt = receipt;
        this.temporary = receipt.resolveSibling(receipt.getFileName() + ".tmp");
        this.parent = ConfigBridge.ordinary(receipt.getParent(), true);
        this.windows = GuardedRead.windowsProvider();
        absent(receipt);
    }

    // The owned native harness can observe an actual failed move without
    // blocking on the publication monitor or injecting a substitute mover.
    long refusedAttempts() { return refusedAttempts; }

    synchronized void publish(byte[] raw) throws Exception {
        if (failed) throw invalid();
        try {
            if (raw == null || raw.length == 0 || raw.length > SelectedConfigDescriptor.MAX_REPORT) throw invalid();
            if (Thread.currentThread().isInterrupted()) throw new InterruptedException("Selected config publication interrupted");
            byte[] data = raw.clone();
            checkParent();
            checkPrevious();
            try (FileChannel channel = FileChannel.open(temporary, StandardOpenOption.CREATE_NEW,
                    StandardOpenOption.WRITE, LinkOption.NOFOLLOW_LINKS)) {
                ByteBuffer buffer = ByteBuffer.wrap(data);
                while (buffer.hasRemaining()) channel.write(buffer);
                channel.force(true);
            }
            Snapshot candidate = read(temporary);
            if (!Arrays.equals(data, candidate.bytes())) throw invalid();
            long deadline = System.nanoTime() + RETRY_NANOS;
            FileSystemException lastRefusal = null;
            for (;;) {
                if (lastRefusal != null && System.nanoTime() - deadline >= 0) throw lastRefusal;
                checkParent();
                checkPrevious();
                Snapshot current = read(temporary);
                if (!sameIdentity(candidate.identity(), current.identity()) || !Arrays.equals(data, current.bytes())) throw invalid();
                // Every native read guard above is already closed. Keeping a
                // NOSHARE_DELETE handle here would block our own replacement.
                if (lastRefusal != null && System.nanoTime() - deadline >= 0) throw lastRefusal;
                try {
                    Files.move(temporary, receipt, StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
                    break;
                } catch (AtomicMoveNotSupportedException error) {
                    throw error;
                } catch (FileSystemException error) {
                    refusedAttempts++;
                    lastRefusal = error;
                    if (!windows || System.nanoTime() - deadline >= 0) throw error;
                    try { Thread.sleep(10); }
                    catch (InterruptedException interrupted) {
                        Thread.currentThread().interrupt();
                        throw interrupted;
                    }
                }
            }
            checkParent();
            Snapshot installed = read(receipt);
            if (!sameIdentity(candidate.identity(), installed.identity()) || !Arrays.equals(data, installed.bytes())) throw invalid();
            previousIdentity = installed.identity();
            previousBytes = data;
        } catch (Exception | Error error) {
            failed = true;
            // Preserve the fixed candidate on failure. In particular, never
            // delete a path that may now name a substituted file or parent.
            // A terminal writer and one CREATE_NEW name bound retained work.
            throw error;
        }
    }

    private static Snapshot read(Path path) throws Exception {
        try (GuardedRead guard = GuardedRead.open(path)) {
            BasicFileAttributes identity = guard.before();
            if (identity.size() <= 0 || identity.size() > SelectedConfigDescriptor.MAX_REPORT) throw invalid();
            byte[] bytes = guard.input().readNBytes(SelectedConfigDescriptor.MAX_REPORT + 1);
            guard.verifyUnchanged();
            if (bytes.length != identity.size()) throw invalid();
            return new Snapshot(identity, bytes);
        }
    }

    private void checkPrevious() throws Exception {
        if (previousBytes == null) {
            absent(receipt);
            return;
        }
        Snapshot current = read(receipt);
        if (!sameIdentity(previousIdentity, current.identity()) || !Arrays.equals(previousBytes, current.bytes())) throw invalid();
    }

    private boolean sameIdentity(BasicFileAttributes before, BasicFileAttributes after) {
        // Both identities and their complete bytes came from GuardedRead;
        // its required Windows sharing options have no weaker fallback.
        return GuardedRead.same(before, after, windows);
    }

    private void checkParent() throws Exception {
        BasicFileAttributes current = ConfigBridge.ordinary(receipt.getParent(), true);
        Object beforeKey = parent.fileKey(), nowKey = current.fileKey();
        if (!parent.creationTime().equals(current.creationTime())
                || (beforeKey != null || nowKey != null) && (beforeKey == null || !beforeKey.equals(nowKey))) throw invalid();
    }

    private static void absent(Path path) throws Exception {
        try { Files.readAttributes(path, BasicFileAttributes.class, LinkOption.NOFOLLOW_LINKS); }
        catch (NoSuchFileException missing) { return; }
        throw invalid();
    }

    private static IllegalArgumentException invalid() { return SelectedConfigDescriptor.invalid(); }
}
