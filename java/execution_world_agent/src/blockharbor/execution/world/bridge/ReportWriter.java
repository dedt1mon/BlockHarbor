package blockharbor.execution.world.bridge;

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
public final class ReportWriter {
    public static final long HEARTBEAT_NANOS = 1_000_000_000L;
    public static final int MAX_REPORT = 4096;
    private final WorldDescriptor descriptor;
    private final BasicFileAttributes parent;
    private final long pid;
    private long sequence;
    private long lastNanos;
    private WorldState.Snapshot previous;
    private byte[] previousBytes;
    private BasicFileAttributes previousIdentity;

    public ReportWriter(WorldDescriptor descriptor) throws Exception {
        this.descriptor = descriptor;
        this.parent = WorldBridge.ordinary(descriptor.lease(), true);
        this.pid = ProcessHandle.current().pid();
        if (pid <= 0 || Files.exists(descriptor.report(), LinkOption.NOFOLLOW_LINKS)) throw invalid();
    }

    public synchronized boolean publish(WorldState.Snapshot value, long now, boolean force) throws Exception {
        validate(descriptor, value);
        boolean same = value.equals(previous);
        if (!force && same && now - lastNanos < HEARTBEAT_NANOS) return false;
        if (sequence >= 9_007_199_254_740_991L) throw invalid();
        checkParent();
        checkPrevious();
        byte[] data = encode(descriptor, pid, sequence + 1, value);
        Path temporary = descriptor.report().resolveSibling(descriptor.report().getFileName() + ".tmp");
        try (FileChannel channel = FileChannel.open(temporary, StandardOpenOption.CREATE_NEW,
                StandardOpenOption.WRITE, LinkOption.NOFOLLOW_LINKS)) {
            ByteBuffer buffer = ByteBuffer.wrap(data);
            while (buffer.hasRemaining()) channel.write(buffer);
        }
        BasicFileAttributes temporaryIdentity = WorldBridge.ordinary(temporary, false);
        checkParent();
        if (!Arrays.equals(data, WorldBridge.read(temporary, MAX_REPORT))) throw invalid();
        // Windows can briefly refuse replacement while a reader owns the old
        // report. Retry only the atomic operation, retaining both identities;
        // a changed file or deadline failure preserves the bounded temporary.
        boolean windows = System.getProperty("os.name", "").startsWith("Windows");
        long deadline = System.nanoTime() + HEARTBEAT_NANOS;
        for (;;) {
            checkParent(); checkPrevious();
            if (!sameIdentity(temporaryIdentity, WorldBridge.ordinary(temporary, false))
                    || !Arrays.equals(data, WorldBridge.read(temporary, MAX_REPORT))) throw invalid();
            try {
                Files.move(temporary, descriptor.report(), StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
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
        previousIdentity = WorldBridge.ordinary(descriptor.report(), false);
        if (!sameIdentity(temporaryIdentity, previousIdentity)
                || !Arrays.equals(data, WorldBridge.read(descriptor.report(), MAX_REPORT))) throw invalid();
        previousBytes = data; previous = value; sequence++; lastNanos = now;
        return true;
    }

    private static void validate(WorldDescriptor descriptor, WorldState.Snapshot value) {
        if (value == null || !Set.of("menu", "open", "closed", "unavailable").contains(value.state())
                || value.state().equals("open") != (value.worldSessionId() != null)
                || value.worldSessionId() != null && !value.worldSessionId().matches("[0-9a-f]{32}")
                || !ResourceState.valid(value.appliedResources())
                || descriptor.protocolVersion() < 3 && !SelectedInputs.UNAVAILABLE.equals(value.appliedResources().selectedInputs())
                || descriptor.protocolVersion() < 5 && !EffectiveResources.UNAVAILABLE.equals(value.appliedResources().effectiveResources())
                || (!value.state().equals("open") || descriptor.protocolVersion() == 1)
                    && !ResourceState.UNAVAILABLE.equals(value.appliedResources())
                || !ServerConfigState.valid(value.serverConfig())
                || (!value.state().equals("open") || descriptor.protocolVersion() < 4)
                    && !ServerConfigState.UNAVAILABLE.equals(value.serverConfig())) throw invalid();
    }

    private void checkPrevious() throws Exception {
        if (previousBytes == null) {
            if (Files.exists(descriptor.report(), LinkOption.NOFOLLOW_LINKS)) throw invalid();
        } else if (!sameIdentity(previousIdentity, WorldBridge.ordinary(descriptor.report(), false))
                || !Arrays.equals(previousBytes, WorldBridge.read(descriptor.report(), MAX_REPORT))) throw invalid();
    }

    private static boolean sameIdentity(BasicFileAttributes before, BasicFileAttributes after) {
        Object oldKey = before.fileKey(), newKey = after.fileKey();
        return before.creationTime().equals(after.creationTime()) && before.lastModifiedTime().equals(after.lastModifiedTime())
                && before.size() == after.size() && ((oldKey == null && newKey == null)
                || oldKey != null && oldKey.equals(newKey));
    }

    private void checkParent() throws Exception {
        BasicFileAttributes current = WorldBridge.ordinary(descriptor.lease(), true);
        Object beforeKey = parent.fileKey(), nowKey = current.fileKey();
        if (!parent.creationTime().equals(current.creationTime())
                || (beforeKey != null || nowKey != null) && (beforeKey == null || !beforeKey.equals(nowKey))) throw invalid();
    }

    public static byte[] encode(WorldDescriptor d, long pid, long sequence, WorldState.Snapshot state) {
        validate(d, state);
        String session = state.worldSessionId() == null ? "null" : "\"" + state.worldSessionId() + "\"";
        String text = "{\"format\":\"BlockHarborWorldObservation/" + d.protocolVersion() + "\",\"runId\":\"" + d.runId()
                + "\",\"profileId\":\"" + d.profileId() + "\",\"slot\":" + d.slot()
                + ",\"snapshotId\":\"" + d.snapshotId() + "\",\"nonce\":\"" + d.nonce()
                + "\",\"pid\":" + pid + ",\"sequence\":" + sequence + ",\"state\":\"" + state.state()
                + "\",\"worldSessionId\":" + session;
        if (d.protocolVersion() >= 2 && d.protocolVersion() <= 5) {
            ResourceState.Snapshot resources = state.appliedResources();
            if (!ResourceState.valid(resources) || !state.state().equals("open")
                    && !ResourceState.UNAVAILABLE.equals(resources)) throw invalid();
            if (d.protocolVersion() == 2 && !SelectedInputs.UNAVAILABLE.equals(resources.selectedInputs())) throw invalid();
            text += ",\"appliedResources\":{\"status\":\"" + resources.status()
                    + "\",\"generation\":" + resources.generation();
            if (d.protocolVersion() >= 3) text += ",\"selectedInputs\":{\"status\":\"" + resources.selectedInputs().status()
                    + "\",\"indices\":" + resources.selectedInputs().indices() + "}";
            if (d.protocolVersion() >= 5) {
                EffectiveResources effective = resources.effectiveResources();
                String hash = effective.digest() == null ? "null" : "\"" + effective.digest() + "\"";
                text += ",\"effectiveResources\":{\"status\":\"" + effective.status()
                        + "\",\"digest\":" + hash + ",\"resourceCount\":" + effective.resourceCount()
                        + ",\"stackCount\":" + effective.stackCount() + ",\"providerCount\":" + effective.providerCount()
                        + ",\"unknownProviders\":" + effective.unknownProviders() + "}";
            }
            text += "}";
        } else if (d.protocolVersion() != 1) throw invalid();
        if (d.protocolVersion() >= 4) {
            ServerConfigState.Snapshot config = state.serverConfig();
            String digest = config.digest() == null ? "null" : "\"" + config.digest() + "\"";
            text += ",\"serverConfig\":{\"status\":\"" + config.status()
                    + "\",\"generation\":" + config.generation() + ",\"digest\":" + digest + "}";
        }
        text += "}\n";
        byte[] bytes = text.getBytes(StandardCharsets.US_ASCII);
        if (bytes.length > MAX_REPORT) throw invalid();
        return bytes;
    }

    public synchronized long sequence() { return sequence; }
    private static IllegalStateException invalid() { return new IllegalStateException("World-observer status unavailable"); }
}
