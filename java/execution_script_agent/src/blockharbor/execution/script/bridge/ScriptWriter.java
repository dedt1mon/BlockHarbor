package blockharbor.execution.script.bridge;

import java.nio.ByteBuffer;
import java.nio.channels.FileChannel;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.AtomicMoveNotSupportedException;
import java.nio.file.FileSystemException;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.nio.file.StandardOpenOption;
import java.nio.file.attribute.BasicFileAttributes;
import java.util.Arrays;
import java.util.Set;

/** One bounded atomic status. Sequence advances only when an accepted caller supplies an observation. */
public final class ScriptWriter {
    public static final long HEARTBEAT_NANOS = 1_000_000_000L;
    public static final int MAX_REPORT = 16384;
    private final ScriptDescriptor descriptor;
    private final BasicFileAttributes parent;
    private final long pid;
    private long sequence;
    private long lastNanos;
    private java.util.Map<String, ScriptState.Snapshot> previous;
    private byte[] previousBytes;
    private BasicFileAttributes previousIdentity;

    public ScriptWriter(ScriptDescriptor descriptor) throws Exception {
        this.descriptor = descriptor;
        this.parent = ScriptBridge.ordinary(descriptor.lease(), true);
        this.pid = ProcessHandle.current().pid();
        if (pid <= 0 || Files.exists(descriptor.lease().resolve("script-route.receipt.json"), LinkOption.NOFOLLOW_LINKS)) throw invalid();
    }

    public synchronized boolean publish(long generation, java.util.Map<String, ScriptState.Snapshot> value, ScriptWorldState.Snapshot world) throws Exception {
        long now = System.nanoTime();
        if (sequence >= 9_007_199_254_740_991L) throw invalid();
        checkParent();
        checkPrevious();
        byte[] data = encode(descriptor, pid, sequence + 1, generation, value, world);
        Path temporary = descriptor.lease().resolve("script-route.receipt.json").resolveSibling(descriptor.lease().resolve("script-route.receipt.json").getFileName() + ".tmp");
        try (FileChannel channel = FileChannel.open(temporary, StandardOpenOption.CREATE_NEW,
                StandardOpenOption.WRITE, LinkOption.NOFOLLOW_LINKS)) {
            ByteBuffer buffer = ByteBuffer.wrap(data);
            while (buffer.hasRemaining()) channel.write(buffer);
        }
        BasicFileAttributes temporaryIdentity = ScriptBridge.ordinary(temporary, false);
        checkParent();
        if (!Arrays.equals(data, ScriptBridge.read(temporary, MAX_REPORT))) throw invalid();
        // Windows can briefly refuse replacement while a reader owns the old
        // report. Retry only the atomic operation, retaining both identities;
        // a changed file or deadline failure preserves the bounded temporary.
        boolean windows = System.getProperty("os.name", "").startsWith("Windows");
        long deadline = System.nanoTime() + HEARTBEAT_NANOS;
        for (;;) {
            checkParent(); checkPrevious();
            if (!sameIdentity(temporaryIdentity, ScriptBridge.ordinary(temporary, false))
                    || !Arrays.equals(data, ScriptBridge.read(temporary, MAX_REPORT))) throw invalid();
            try {
                Files.move(temporary, descriptor.lease().resolve("script-route.receipt.json"), StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
                break;
            } catch (AtomicMoveNotSupportedException error) { throw error; }
            catch (FileSystemException error) {
                if (!windows || System.nanoTime() - deadline >= 0) throw error;
                try { Thread.sleep(10); }
                catch (InterruptedException interrupted) {
                    Thread.currentThread().interrupt(); throw interrupted;
                }
            }
        }
        previousIdentity = ScriptBridge.ordinary(descriptor.lease().resolve("script-route.receipt.json"), false);
        if (!sameIdentity(temporaryIdentity, previousIdentity)
                || !Arrays.equals(data, ScriptBridge.read(descriptor.lease().resolve("script-route.receipt.json"), MAX_REPORT))) throw invalid();
        previousBytes = data; previous = value; sequence++; lastNanos = now;
        return true;
    }

    private void checkPrevious() throws Exception {
        if (previousBytes == null) {
            if (Files.exists(descriptor.lease().resolve("script-route.receipt.json"), LinkOption.NOFOLLOW_LINKS)) throw invalid();
        } else if (!sameIdentity(previousIdentity, ScriptBridge.ordinary(descriptor.lease().resolve("script-route.receipt.json"), false))
                || !Arrays.equals(previousBytes, ScriptBridge.read(descriptor.lease().resolve("script-route.receipt.json"), MAX_REPORT))) throw invalid();
    }

    private static boolean sameIdentity(BasicFileAttributes before, BasicFileAttributes after) {
        Object oldKey = before.fileKey(), newKey = after.fileKey();
        return before.creationTime().equals(after.creationTime()) && before.lastModifiedTime().equals(after.lastModifiedTime())
                && before.size() == after.size() && ((oldKey == null && newKey == null)
                || oldKey != null && oldKey.equals(newKey));
    }

    private void checkParent() throws Exception {
        BasicFileAttributes current = ScriptBridge.ordinary(descriptor.lease(), true);
        Object beforeKey = parent.fileKey(), nowKey = current.fileKey();
        if (!parent.creationTime().equals(current.creationTime())
                || (beforeKey != null || nowKey != null) && (beforeKey == null || !beforeKey.equals(nowKey))) throw invalid();
    }

    static byte[] encode(ScriptDescriptor d, long pid, long sequence, long generation, java.util.Map<String, ScriptState.Snapshot> scopes, ScriptWorldState.Snapshot world) {
        if (pid <= 0 || sequence < 1 || sequence > 9_007_199_254_740_991L || generation < 0 || generation > 9_007_199_254_740_991L
                || !scopes.keySet().equals(Set.copyOf(ScriptDescriptor.SCOPES))) throw invalid();
        StringBuilder text = new StringBuilder("{\"format\":\"BlockHarborSelectedScriptReceipt/1\",\"policy\":\"")
                .append(ScriptDescriptor.POLICY).append("\",\"descriptorSha256\":\"").append(d.sha256())
                .append("\",\"runId\":\"").append(d.runId()).append("\",\"profileId\":\"").append(d.profileId())
                .append("\",\"slot\":").append(d.slot()).append(",\"snapshotId\":\"").append(d.snapshotId())
                .append("\",\"nonce\":\"").append(d.nonce()).append("\",\"pid\":").append(pid)
                .append(",\"sequence\":").append(sequence).append(",\"generation\":").append(generation)
                .append(",\"unsupportedCount\":").append(d.unsupported()).append(",\"scopes\":{");
        boolean first = true;
        for (String name : ScriptDescriptor.SCOPES) {
            ScriptState.Snapshot scope = scopes.get(name);
            if (!Set.of("pending", "observed", "partial", "unavailable").contains(scope.status()) || scope.generation() < 0
                    || scope.digest() != null && !scope.digest().matches("[a-f0-9]{64}")) throw invalid();
            if (!first) text.append(','); first = false;
            text.append('"').append(name).append("\":{\"status\":\"").append(scope.status())
                    .append("\",\"generation\":").append(scope.generation()).append(",\"selectedCount\":").append(scope.selectedCount())
                    .append(",\"readCount\":").append(scope.readCount()).append(",\"evaluatedCount\":").append(scope.evaluatedCount())
                    .append(",\"ignoredCount\":").append(scope.ignoredCount()).append(",\"unknownCount\":").append(scope.unknownCount())
                    .append(",\"failedCount\":").append(scope.failedCount()).append(",\"digest\":");
            if (scope.digest() == null) text.append("null"); else text.append('"').append(scope.digest()).append('"');
            text.append('}');
        }
        text.append("},\"worldBinding\":{\"status\":\"").append(world.status()).append("\",\"worldSessionId\":");
        if (world.worldSessionId() == null) text.append("null"); else text.append('"').append(world.worldSessionId()).append('"');
        byte[] bytes = text.append(",\"resourceGeneration\":").append(world.resourceGeneration())
                .append(",\"serverGeneration\":").append(world.serverGeneration()).append("}}\n").toString().getBytes(StandardCharsets.US_ASCII);
        if (bytes.length > MAX_REPORT) throw invalid(); return bytes;
    }

    public synchronized long sequence() { return sequence; }
    private static IllegalStateException invalid() { return new IllegalStateException("Script-observer status unavailable"); }
}
