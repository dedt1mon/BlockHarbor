package blockharbor.execution.world.bridge;

import java.nio.ByteBuffer;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.nio.file.FileSystems;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Base64;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/** Exact retained source inventory; archives are guarded only when a real provider uses them. */
final class ResourceSources implements AutoCloseable {
    static final int MAX_BYTES = 1024 * 1024, MAX_SOURCES = 4096;
    static final long MAX_ARCHIVE = 256L * 1024 * 1024;
    private final Map<Path, Source> sources;
    private final Map<Path, GuardedRead> guarded = new HashMap<>();
    private final GuardedRead descriptorGuard;
    private final WorldBridge bridge;
    private record Source(long size, String digest) { }

    ResourceSources(WorldBridge bridge, WorldDescriptor descriptor) throws Exception {
        this.bridge = bridge;
        descriptorGuard = WorldBridge.retainVerified(descriptor.resourceSources(), descriptor.resourceSourcesSHA(), MAX_BYTES);
        Map<Path, Source> selected = new HashMap<>();
        try {
        byte[] raw = WorldBridge.read(descriptor.resourceSources(), MAX_BYTES);
        String text = new String(raw, StandardCharsets.US_ASCII);
        for (byte value : raw) if (value < 0 || value == 0 || value == 13) throw invalid();
        String[] lines = text.split("\n", -1);
        if (lines.length < 3 || lines.length > MAX_SOURCES + 2 || !lines[0].equals("BlockHarborResourceSources/1")
                || !lines[lines.length - 1].isEmpty()) throw invalid();
        String previous = null;
        for (int i = 1; i < lines.length - 1; i++) {
            String[] parts = lines[i].split("\\|", -1);
            if (parts.length != 3 || !parts[1].matches("[1-9][0-9]{0,9}") || !parts[2].matches("[0-9a-f]{64}")) throw invalid();
            byte[] bytes = Base64.getDecoder().decode(parts[0]);
            if (!Base64.getEncoder().encodeToString(bytes).equals(parts[0])) throw invalid();
            String relative = StandardCharsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT)
                    .onUnmappableCharacter(CodingErrorAction.REPORT).decode(ByteBuffer.wrap(bytes)).toString();
            if (relative.length() > 512 || !relative.endsWith(".jar") || !(relative.startsWith("m/") || relative.startsWith("j/")
                    || relative.startsWith("l/")) || relative.contains("\\") || relative.codePoints().anyMatch(value -> value < 32 || value == 127)
                    || previous != null && comparePaths(previous, relative) >= 0) throw invalid();
            Path child = Path.of(relative);
            if (child.isAbsolute() || !child.normalize().equals(child)) throw invalid();
            for (Path part : child) if (part.toString().isBlank() || part.toString().equals(".") || part.toString().equals("..")) throw invalid();
            Path source = descriptor.inputs().resolve(child);
            long length = Long.parseLong(parts[1]);
            if (!source.startsWith(descriptor.inputs()) || length > MAX_ARCHIVE || selected.put(source, new Source(length, parts[2])) != null) throw invalid();
            previous = relative;
        }
        sources = Map.copyOf(selected);
        } catch (Exception | Error failure) {
            descriptorGuard.close(); throw failure;
        }
    }

    private static int comparePaths(String left, String right) {
        int[] a = left.codePoints().toArray(), b = right.codePoints().toArray();
        for (int i = 0; i < Math.min(a.length, b.length); i++) if (a[i] != b[i]) return Integer.compare(a[i], b[i]);
        return Integer.compare(a.length, b.length);
    }

    synchronized boolean guardDigests(String... hashes) {
        try {
            if (hashes.length == 0 || hashes.length > 8) return false;
            descriptorGuard.verifyRetainedHandle();
            for (String hash : hashes) {
                Path path = null;
                for (Map.Entry<Path, Source> entry : sources.entrySet()) if (entry.getValue().digest().equals(hash)) {
                    path = entry.getKey(); break;
                }
                if (path == null) return false;
                Source expected = sources.get(path);
                GuardedRead guard = guarded.get(path);
                if (guard == null) {
                    guard = WorldBridge.retainVerified(path, expected.digest(), expected.size());
                    if (guard.before().size() != expected.size()) { guard.close(); return false; }
                    guarded.put(path, guard);
                }
                guard.verifyRetainedHandle();
            }
            return true;
        } catch (Throwable ignored) { return false; }
    }

    synchronized boolean guardArchive(Path path, String hash) {
        try {
            descriptorGuard.verifyRetainedHandle();
            Source expected = sources.get(path);
            if (expected == null || !expected.digest().equals(hash)) return false;
            GuardedRead guard = guarded.get(path);
            if (guard == null) {
                guard = WorldBridge.retainVerified(path, expected.digest(), expected.size());
                if (guard.before().size() != expected.size()) { guard.close(); return false; }
                guarded.put(path, guard);
            }
            guard.verifyRetainedHandle();
            return true;
        } catch (Throwable ignored) { return false; }
    }

    synchronized String paths(List<Path> roots) throws Exception {
        descriptorGuard.verifyRetainedHandle();
        if (roots.isEmpty() || roots.size() > 64) throw invalid();
        StringBuilder text = new StringBuilder("BlockHarborResourceArchivePaths/1\n");
        for (Path root : roots) {
            if (root == null || root.getFileSystem() == FileSystems.getDefault() || !root.isAbsolute()
                    || !root.normalize().equals(root) || root.toString().length() > 1024
                    || root.toString().codePoints().anyMatch(value -> value < 32 || value > 126)) throw invalid();
            List<Path> actual = bridge.resourceBasePaths(root);
            if (actual.isEmpty() || actual.size() > 64) throw invalid();
            text.append(root.toString()).append('\n');
            for (Path path : actual) {
                Source expected = sources.get(path);
                if (expected == null) throw invalid();
                GuardedRead guard = guarded.get(path);
                if (guard == null) {
                    guard = WorldBridge.retainVerified(path, expected.digest(), Math.min(MAX_ARCHIVE, expected.size()));
                    if (guard.before().size() != expected.size()) { guard.close(); throw invalid(); }
                    guarded.put(path, guard);
                }
                guard.verifyRetainedHandle();
                text.append(expected.size()).append(':').append(expected.digest()).append('\n');
            }
        }
        return WorldBridge.sha256(text.toString().getBytes(StandardCharsets.US_ASCII));
    }

    synchronized void health() throws Exception {
        descriptorGuard.verifyRetainedHandle();
        for (GuardedRead guard : guarded.values()) guard.verifyRetainedHandle();
    }
    @Override public synchronized void close() {
        try { descriptorGuard.close(); } catch (Exception ignored) { }
        for (GuardedRead guard : guarded.values()) try { guard.close(); } catch (Exception ignored) { }
        guarded.clear();
    }
    private static IllegalStateException invalid() { return new IllegalStateException("Resource source authority unavailable"); }
}
