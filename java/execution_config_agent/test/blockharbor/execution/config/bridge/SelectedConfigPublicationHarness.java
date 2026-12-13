package blockharbor.execution.config.bridge;

import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.channels.ClosedByInterruptException;
import java.nio.channels.FileChannel;
import java.nio.charset.StandardCharsets;
import java.nio.file.FileSystemException;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.OpenOption;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.nio.file.StandardOpenOption;
import java.nio.file.attribute.BasicFileAttributeView;
import java.nio.file.attribute.BasicFileAttributes;
import java.nio.file.attribute.FileTime;
import java.util.Arrays;
import java.util.Set;
import java.util.concurrent.TimeUnit;

/** Actual shipped atomic writer, including native contention without a substitute mover. */
public final class SelectedConfigPublicationHarness {
    private static final byte[] OLD = "{\"sequence\":1}".getBytes(StandardCharsets.US_ASCII);
    private static final byte[] NEXT = "{\"sequence\":2}".getBytes(StandardCharsets.US_ASCII);
    private static final byte[] FOREIGN = "foreign-owned-by-test".getBytes(StandardCharsets.US_ASCII);
    private SelectedConfigPublicationHarness() { }

    public static Result run(Path root) throws Exception {
        Path base = Files.createDirectory(root.resolve("selected-publication"));
        Path receipt = receipt(base, "normal");
        SelectedConfigWriter writer = new SelectedConfigWriter(receipt);
        writer.publish(OLD);
        equal(receipt, OLD);
        writer.publish(NEXT);
        equal(receipt, NEXT);
        require(writer.refusedAttempts() == 0 && !Files.exists(temporary(receipt)), "Ordinary publication was not atomic");

        reject(() -> new SelectedConfigWriter(receipt), "Existing receipt was adopted");
        equal(receipt, NEXT);

        Path changed = receipt(base, "changed");
        SelectedConfigWriter changedWriter = new SelectedConfigWriter(changed);
        changedWriter.publish(OLD);
        Files.write(changed, FOREIGN);
        reject(() -> changedWriter.publish(NEXT), "Changed old receipt was overwritten");
        equal(changed, FOREIGN);
        Files.write(changed, OLD);
        reject(() -> changedWriter.publish(NEXT), "Reversion revived a terminal writer");
        equal(changed, OLD);

        Path collision = receipt(base, "collision");
        SelectedConfigWriter collisionWriter = new SelectedConfigWriter(collision);
        Files.write(temporary(collision), FOREIGN);
        reject(() -> collisionWriter.publish(NEXT), "Foreign temporary file was adopted");
        equal(temporary(collision), FOREIGN);
        require(!Files.exists(collision), "Foreign temporary failure published a receipt");
        Files.delete(temporary(collision));
        reject(() -> collisionWriter.publish(NEXT), "Temporary cleanup revived a terminal writer");

        Path replaced = receipt(base, "parent");
        SelectedConfigWriter parentWriter = new SelectedConfigWriter(replaced);
        Path parent = replaced.getParent();
        BasicFileAttributes originalParent = Files.readAttributes(parent, BasicFileAttributes.class);
        Files.move(parent, parent.resolveSibling("parent-original"), StandardCopyOption.ATOMIC_MOVE);
        Files.createDirectory(parent);
        BasicFileAttributes replacementParent = Files.readAttributes(parent, BasicFileAttributes.class);
        if (replacementParent.fileKey() == null && replacementParent.creationTime().equals(originalParent.creationTime())) {
            Files.getFileAttributeView(parent, BasicFileAttributeView.class).setTimes(null, null,
                    FileTime.from(originalParent.creationTime().toInstant().plusSeconds(1)));
            replacementParent = Files.readAttributes(parent, BasicFileAttributes.class);
        }
        require(replacementParent.fileKey() != null || !replacementParent.creationTime().equals(originalParent.creationTime()),
                "Controlled parent replacement did not establish distinct identity");
        reject(() -> parentWriter.publish(NEXT), "Substituted parent acquired publication authority");
        require(!Files.exists(replaced) && !Files.exists(temporary(replaced)), "Substituted empty parent was modified");
        Files.write(replaced, FOREIGN);
        reject(() -> parentWriter.publish(NEXT), "Parent substitution did not stay terminal");
        equal(replaced, FOREIGN);

        Path oversized = receipt(base, "oversized");
        SelectedConfigWriter oversizedWriter = new SelectedConfigWriter(oversized);
        reject(() -> oversizedWriter.publish(new byte[SelectedConfigDescriptor.MAX_REPORT + 1]), "Oversized receipt accepted");
        reject(() -> oversizedWriter.publish(NEXT), "Oversize failure revived a terminal writer");
        require(!Files.exists(oversized) && !Files.exists(temporary(oversized)), "Invalid bytes touched disk");

        boolean windows = GuardedRead.windowsProvider();
        if (windows) {
            recover(base, "ordinary", "NOSHARE_DELETE", false);
            recover(base, "shared-delete", "NOSHARE_WRITE", true);
            persistent(base);
            interrupted(base);
            tampered(base);
        }
        return new Result(windows ? 11 : 6, windows ? "passed" : "not-applicable");
    }

    private static void recover(Path base, String name, String option, boolean mutateCaller) throws Exception {
        Path receipt = receipt(base, name);
        SelectedConfigWriter writer = new SelectedConfigWriter(receipt);
        writer.publish(OLD);
        Attempt attempt;
        byte[] supplied = NEXT.clone();
        try (FileChannel held = held(receipt, option)) {
            attempt = new Attempt(writer, supplied);
            awaitRefusal(writer, attempt);
            readOld(held);
            require(attempt.thread.isAlive(), "Retry deadline elapsed before controlled release");
            if (mutateCaller) Arrays.fill(supplied, (byte) 'X');
        }
        attempt.finish();
        require(attempt.failure == null, "Brief held reader permanently disabled publication: " + attempt.failure);
        equal(receipt, NEXT);
        require(!Files.exists(temporary(receipt)) && writer.refusedAttempts() > 0, "Successful retry did not consume its candidate");
        writer.publish(OLD);
        equal(receipt, OLD);
    }

    private static void persistent(Path base) throws Exception {
        Path receipt = receipt(base, "persistent");
        SelectedConfigWriter writer = new SelectedConfigWriter(receipt);
        writer.publish(OLD);
        try (FileChannel held = held(receipt, "NOSHARE_WRITE")) {
            Attempt attempt = new Attempt(writer, NEXT);
            awaitRefusal(writer, attempt);
            attempt.finish();
            require(attempt.failure instanceof FileSystemException, "Persistent refusal did not exhaust the real native operation");
            readOld(held);
        }
        equal(receipt, OLD);
        equal(temporary(receipt), NEXT);
        reject(() -> writer.publish(NEXT), "Deadline failure revived the writer");
        equal(receipt, OLD);
    }

    private static void interrupted(Path base) throws Exception {
        Path receipt = receipt(base, "interrupted");
        SelectedConfigWriter writer = new SelectedConfigWriter(receipt);
        writer.publish(OLD);
        try (FileChannel held = held(receipt, "NOSHARE_DELETE")) {
            Attempt attempt = new Attempt(writer, NEXT);
            awaitRefusal(writer, attempt);
            attempt.thread.interrupt();
            attempt.finish();
            require((attempt.failure instanceof InterruptedException || attempt.failure instanceof ClosedByInterruptException)
                    && attempt.interrupted, "Retry lost interruption or continued after it");
            readOld(held);
        }
        equal(receipt, OLD);
        equal(temporary(receipt), NEXT);
        reject(() -> writer.publish(NEXT), "Interrupted writer recovered without new ownership");
    }

    private static void tampered(Path base) throws Exception {
        Path receipt = receipt(base, "tampered");
        SelectedConfigWriter writer = new SelectedConfigWriter(receipt);
        writer.publish(OLD);
        Attempt attempt;
        try (FileChannel held = held(receipt, "NOSHARE_DELETE")) {
            attempt = new Attempt(writer, NEXT);
            awaitRefusal(writer, attempt);
            mutateTemporary(temporary(receipt), attempt);
            readOld(held);
        }
        // Remove the independent lock obstruction: only the candidate fence
        // may now reject this write and preserve the foreign bytes.
        attempt.finish();
        candidateFailure(attempt, receipt);
        equal(receipt, OLD);
        equal(temporary(receipt), FOREIGN);
        reject(() -> writer.publish(NEXT), "Tampered candidate revived the writer");
        equal(temporary(receipt), FOREIGN);
    }

    private static void mutateTemporary(Path temporary, Attempt attempt) throws Exception {
        long deadline = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(500);
        for (;;) {
            require(attempt.thread.isAlive(), "Writer ended before controlled temporary mutation");
            try (FileChannel channel = FileChannel.open(temporary, StandardOpenOption.WRITE,
                    StandardOpenOption.TRUNCATE_EXISTING, LinkOption.NOFOLLOW_LINKS)) {
                ByteBuffer buffer = ByteBuffer.wrap(FOREIGN);
                while (buffer.hasRemaining()) channel.write(buffer);
                channel.force(true);
                return;
            } catch (FileSystemException sharing) {
                // Only fixture setup waits for the writer's brief read guard;
                // no semantic result or invalid receipt is retried.
                if (System.nanoTime() - deadline >= 0) throw sharing;
                Thread.sleep(1);
            }
        }
    }

    private static FileChannel held(Path receipt, String option) throws Exception {
        Class<?> type = Class.forName("com.sun.nio.file.ExtendedOpenOption", true, null);
        Object value = type.getField(option).get(null);
        require(value instanceof OpenOption, "Required native open option unavailable");
        return FileChannel.open(receipt, Set.of(StandardOpenOption.READ, LinkOption.NOFOLLOW_LINKS, (OpenOption) value));
    }

    private static void readOld(FileChannel held) throws Exception {
        ByteBuffer bytes = ByteBuffer.allocate(OLD.length + 1);
        held.position(0);
        while (held.read(bytes) > 0) { }
        require(bytes.position() == OLD.length && Arrays.equals(Arrays.copyOf(bytes.array(), OLD.length), OLD),
                "Held snapshot changed during failed publication");
    }

    private static void awaitRefusal(SelectedConfigWriter writer, Attempt attempt) throws Exception {
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(5);
        while (writer.refusedAttempts() == 0 && attempt.thread.isAlive() && System.nanoTime() - deadline < 0) Thread.sleep(1);
        require(writer.refusedAttempts() > 0, "No actual native atomic move refusal was observed: " + attempt.failure);
    }

    private static void candidateFailure(Attempt attempt, Path receipt) {
        Throwable failure = attempt.failure;
        boolean invalid = failure != null && failure.getClass() == IllegalArgumentException.class
                && "Unsupported selected config evidence".equals(failure.getMessage());
        boolean changed = failure != null && failure.getClass() == IOException.class
                && "Selected input changed during verification".equals(failure.getMessage());
        boolean guarded = failure instanceof FileSystemException filesystem && filesystem.getOtherFile() == null
                && temporary(receipt).toString().equals(filesystem.getFile());
        require(invalid || changed || guarded, "No candidate-specific rejection: " + failure);
        // The real retry budget starts after this attempt has created and
        // checked its candidate. A rejection before 900ms cannot be its 1s
        // native replacement deadline, even if the holder releases slowly.
        require(attempt.finished - attempt.started < TimeUnit.MILLISECONDS.toNanos(900),
                "Candidate rejection was not distinct from retry exhaustion");
    }

    private static final class Attempt {
        final Thread thread;
        final long started;
        volatile long finished;
        volatile Throwable failure;
        volatile boolean interrupted;
        Attempt(SelectedConfigWriter writer, byte[] raw) {
            started = System.nanoTime();
            thread = Thread.ofPlatform().daemon().unstarted(() -> {
                try { writer.publish(raw); }
                catch (Throwable error) { failure = error; }
                finally { interrupted = Thread.currentThread().isInterrupted(); finished = System.nanoTime(); }
            });
            thread.start();
        }
        void finish() throws Exception {
            thread.join(5000);
            if (thread.isAlive()) { thread.interrupt(); throw new AssertionError("Bounded writer did not terminate"); }
        }
    }

    /** Child protocol for real Python-held ordinary/shared receipt handles. */
    public static void main(String[] args) throws Exception {
        require(args.length == 2 && Set.of("recover", "persistent", "tamper").contains(args[1]), "Invalid owned publication probe");
        Path root = Path.of(args[0]).toRealPath(), receipt = root.resolve("selected.receipt");
        SelectedConfigWriter writer = new SelectedConfigWriter(receipt);
        writer.publish(OLD);
        Files.createDirectory(root.resolve("ready"));
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(10);
        while (!Files.exists(root.resolve("start")) && System.nanoTime() - deadline < 0) Thread.sleep(1);
        require(Files.exists(root.resolve("start")), "Python holder did not start the controlled write");
        Attempt attempt = new Attempt(writer, NEXT);
        awaitRefusal(writer, attempt);
        Files.createDirectory(root.resolve("refused"));
        attempt.finish();
        if (args[1].equals("recover")) {
            require(attempt.failure == null, "Actual writer did not recover after Python closed its handle: " + attempt.failure);
            equal(receipt, NEXT);
            require(!Files.exists(temporary(receipt)), "Successful writer retained its candidate");
        } else {
            if (args[1].equals("persistent")) require(attempt.failure instanceof FileSystemException, "Persistent denial did not reach native deadline");
            else candidateFailure(attempt, receipt);
            equal(receipt, OLD);
            equal(temporary(receipt), args[1].equals("tamper") ? FOREIGN : NEXT);
            reject(() -> writer.publish(NEXT), "Terminal writer recovered after controlled failure");
        }
        System.out.println("PASS: actual selected publication " + args[1] + "; refused=" + writer.refusedAttempts());
    }

    private static Path receipt(Path base, String name) throws Exception {
        return Files.createDirectory(base.resolve(name)).resolve("selected.receipt");
    }
    private static Path temporary(Path receipt) { return receipt.resolveSibling(receipt.getFileName() + ".tmp"); }
    private static void equal(Path path, byte[] expected) throws Exception {
        require(Arrays.equals(Files.readAllBytes(path), expected), "Unexpected owned receipt/candidate bytes: " + path);
    }
    private static void require(boolean value, String message) { if (!value) throw new AssertionError(message); }
    private static void reject(Operation operation, String message) throws Exception {
        try { operation.run(); } catch (Exception expected) { return; }
        throw new AssertionError(message);
    }
    @FunctionalInterface private interface Operation { void run() throws Exception; }
    public record Result(int checks, String nativeWindowsPublication) { }
}
