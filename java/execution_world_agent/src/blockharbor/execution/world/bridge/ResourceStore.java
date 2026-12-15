package blockharbor.execution.world.bridge;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.nio.ByteBuffer;
import java.nio.channels.FileChannel;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.FileVisitResult;
import java.nio.file.FileSystems;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.SimpleFileVisitor;
import java.nio.file.StandardOpenOption;
import java.nio.file.attribute.BasicFileAttributes;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;

/** Private bounded content store. No source path, save name, or account field is published. */
final class ResourceStore implements AutoCloseable {
    static final int MAX_FILES = 65536, MAX_PACK_FILES = 32768, MAX_DIRECTORIES = 4096;
    static final long MAX_PACK = 128L * 1024 * 1024, MAX_PACK_TOTAL = 512L * 1024 * 1024;
    static final long MAX_CATALOG_TOTAL = 64L * 1024 * 1024;
    private final Path root, packs, containers, catalogs;
    private final Map<Path, BasicFileAttributes> directories = new LinkedHashMap<>();
    private final Map<Path, GuardedRead> guarded = new LinkedHashMap<>();
    private final Map<String, Pack> captured = new HashMap<>();
    private final Map<String, BlobLocation> contents = new HashMap<>();
    private final Map<String, Container> sealed = new HashMap<>();
    private final ByteArrayOutputStream pending = new ByteArrayOutputStream(EffectiveResources.MAX_CONTAINER_BYTES);
    private final List<String> pendingDigests = new ArrayList<>();
    private long contentBytes, containerBytes, packBytes, catalogBytes;
    private int catalogCount;

    record Pack(Path path, String kind, String digest) { }
    record Blob(String sha256, int size) { }
    record BlobLocation(String sha256, int size, String containerSha256, int offset) { }
    record Container(String sha256, int size) { }
    record CatalogContents(List<BlobLocation> blobs, List<Container> containers) { }
    private record FileState(String name, long size, String hash, BasicFileAttributes identity) { }
    private record Inventory(Map<String, BasicFileAttributes> files, Map<String, BasicFileAttributes> directories) { }

    ResourceStore(Path lease) throws Exception {
        WorldBridge.ordinary(lease, true);
        root = lease.resolve("resources");
        if (Files.exists(root, LinkOption.NOFOLLOW_LINKS)) throw invalid();
        mkdir(root); packs = root.resolve("packs"); containers = root.resolve("containers"); catalogs = root.resolve("catalogs");
        mkdir(packs); mkdir(containers); mkdir(catalogs); refreshDirectories();
    }

    synchronized Pack copy(Path original, boolean directory) throws Exception {
        if (original == null || original.getFileSystem() != FileSystems.getDefault() || !original.isAbsolute()
                || !original.normalize().equals(original) || original.startsWith(root)) throw invalid();
        return directory ? directory(original) : archive(original);
    }

    private Pack archive(Path original) throws Exception {
        byte[] raw = readSource(original, MAX_PACK);
        String digest = WorldBridge.sha256(raw), key = "zip:" + digest;
        Pack prior = captured.get(key);
        if (prior != null) { health(); return prior; }
        if (packBytes + raw.length > MAX_PACK_TOTAL) throw invalid();
        // ZIP is opened by the exact original consumer. Do not repair malformed input.
        Path target = packs.resolve(digest + ".zip");
        write(target, raw); packBytes += raw.length;
        Pack result = new Pack(target, "copied-zip", digest); captured.put(key, result);
        refreshDirectories(); return result;
    }

    private Pack directory(Path original) throws Exception {
        Inventory before = inventory(original);
        BasicFileAttributes metadata = before.files().get("pack.mcmeta");
        if (metadata == null || metadata.size() <= 0 || metadata.size() > 1024 * 1024) throw invalid();
        Map<String, byte[]> contents = new TreeMap<>(); List<FileState> rows = new ArrayList<>();
        long total = 0;
        for (Map.Entry<String, BasicFileAttributes> entry : before.files().entrySet()) {
            long size = entry.getValue().size();
            if (size > MAX_PACK || total + size > MAX_PACK) throw invalid();
            Path path = original.resolve(entry.getKey());
            if (!same(entry.getValue(), WorldBridge.ordinary(path, false))) throw invalid();
            byte[] raw = readSource(path, size);
            if (!same(entry.getValue(), WorldBridge.ordinary(path, false))) throw invalid();
            total += raw.length; contents.put(entry.getKey(), raw);
            rows.add(new FileState(entry.getKey(), raw.length, WorldBridge.sha256(raw), entry.getValue()));
        }
        Inventory after = inventory(original);
        if (!sameInventory(before, after)) throw invalid();
        StringBuilder text = new StringBuilder("BlockHarborPackDirectory/1\n");
        for (String directory : before.directories().keySet()) text.append("D\t").append(directory).append('\n');
        for (FileState row : rows) text.append(row.name()).append('\t').append(row.size()).append('\t').append(row.hash()).append('\n');
        String digest = WorldBridge.sha256(text.toString().getBytes(StandardCharsets.US_ASCII)), key = "directory:" + digest;
        Pack prior = captured.get(key);
        if (prior != null) { health(); return prior; }
        if (packBytes + total > MAX_PACK_TOTAL) throw invalid();
        Path target = packs.resolve(String.format(java.util.Locale.ROOT, "d%08x", captured.size())); mkdir(target);
        for (String relative : before.directories().keySet()) if (!relative.isEmpty()) mkdir(target.resolve(relative));
        for (Map.Entry<String, byte[]> entry : contents.entrySet()) write(target.resolve(entry.getKey()), entry.getValue());
        packBytes += total; refreshDirectories();
        Pack result = new Pack(target, "copied-directory", digest); captured.put(key, result); return result;
    }

    static Inventory inventory(Path root) throws Exception {
        WorldBridge.ordinary(root, true);
        Map<String, BasicFileAttributes> files = new TreeMap<>(), folders = new TreeMap<>();
        long[] bytes = {0};
        Files.walkFileTree(root, Set.of(), 64, new SimpleFileVisitor<>() {
            @Override public FileVisitResult preVisitDirectory(Path dir, BasicFileAttributes attrs) throws java.io.IOException {
                try {
                    String relative = root.equals(dir) ? "" : portable(root.relativize(dir));
                    if (folders.size() >= MAX_DIRECTORIES) throw invalid();
                    folders.put(relative, WorldBridge.ordinary(dir, true)); return FileVisitResult.CONTINUE;
                } catch (Exception error) { throw new java.io.IOException("Pack directory unavailable", error); }
            }
            @Override public FileVisitResult visitFile(Path file, BasicFileAttributes attrs) throws java.io.IOException {
                try {
                    String relative = portable(root.relativize(file));
                    BasicFileAttributes value = WorldBridge.ordinary(file, false);
                    if (files.size() >= MAX_PACK_FILES || value.size() < 0 || value.size() > MAX_PACK
                            || (bytes[0] += value.size()) > MAX_PACK) throw invalid();
                    if (files.put(relative, value) != null) throw invalid(); return FileVisitResult.CONTINUE;
                } catch (Exception error) { throw new java.io.IOException("Pack input unavailable", error); }
            }
        });
        return new Inventory(java.util.Collections.unmodifiableMap(new TreeMap<>(files)), java.util.Collections.unmodifiableMap(new TreeMap<>(folders)));
    }

    private static String portable(Path path) {
        String value = path.toString().replace(java.io.File.separatorChar, '/');
        if (value.isEmpty() || value.length() > 1024 || !value.matches("[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*")) throw invalid();
        for (String part : value.split("/", -1)) if (part.equals(".") || part.equals("..") || part.endsWith(".")
                || part.matches("(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\\..*)?")) throw invalid();
        return value;
    }

    private static boolean sameInventory(Inventory before, Inventory after) {
        if (!before.files().keySet().equals(after.files().keySet()) || !before.directories().keySet().equals(after.directories().keySet())) return false;
        for (String name : before.files().keySet()) if (!same(before.files().get(name), after.files().get(name))) return false;
        for (String name : before.directories().keySet()) if (!same(before.directories().get(name), after.directories().get(name))) return false;
        return true;
    }

    private static boolean same(BasicFileAttributes before, BasicFileAttributes after) {
        return before.size() == after.size() && before.creationTime().equals(after.creationTime())
                && before.lastModifiedTime().equals(after.lastModifiedTime())
                && (before.fileKey() == null && after.fileKey() == null || before.fileKey() != null && before.fileKey().equals(after.fileKey()));
    }

    private static byte[] readSource(Path source, long maximum) throws Exception {
        try (GuardedRead guard = GuardedRead.open(source)) {
            long length = guard.before().size();
            if (length < 0 || length > maximum || length > Integer.MAX_VALUE - 1) throw invalid();
            byte[] raw = guard.input().readNBytes((int) length + 1);
            guard.verifyUnchanged();
            if (raw.length != length) throw invalid(); return raw;
        }
    }

    synchronized Blob blob(InputStream stream) throws Exception {
        byte[] raw = stream.readNBytes(EffectiveResources.MAX_RESOURCE_BYTES + 1);
        if (raw.length > EffectiveResources.MAX_RESOURCE_BYTES) throw invalid();
        String digest = WorldBridge.sha256(raw); BlobLocation prior = contents.get(digest);
        if (prior != null) {
            if (prior.size() != raw.length) throw invalid();
            return new Blob(digest, raw.length);
        }
        if (contents.size() >= EffectiveResources.MAX_BLOBS
                || contentBytes + raw.length > EffectiveResources.MAX_CONTENT_BYTES) throw invalid();
        if (pending.size() + raw.length > EffectiveResources.MAX_CONTAINER_BYTES) seal();
        int offset = pending.size(); pending.writeBytes(raw);
        contents.put(digest, new BlobLocation(digest, raw.length, null, offset));
        pendingDigests.add(digest); contentBytes += raw.length;
        return new Blob(digest, raw.length);
    }

    /** Seal accepted bytes before their exact locations enter a catalog. */
    private void seal() throws Exception {
        if (pendingDigests.isEmpty()) return;
        byte[] raw = pending.toByteArray(); String digest = WorldBridge.sha256(raw);
        Container prior = sealed.get(digest);
        if (prior == null) {
            if (containerBytes + raw.length > EffectiveResources.MAX_CONTENT_BYTES) throw invalid();
            write(containers.resolve(digest + ".bin"), raw);
            sealed.put(digest, new Container(digest, raw.length)); containerBytes += raw.length;
        } else if (prior.size() != raw.length) throw invalid();
        for (String hash : pendingDigests) {
            BlobLocation value = contents.get(hash);
            contents.put(hash, new BlobLocation(hash, value.size(), digest, value.offset()));
        }
        pending.reset(); pendingDigests.clear();
    }

    synchronized CatalogContents catalogContents(Set<String> references) throws Exception {
        seal();
        Map<String, BlobLocation> blobs = new TreeMap<>(); Map<String, Container> carriers = new TreeMap<>();
        for (String hash : references) {
            BlobLocation value = contents.get(hash);
            if (value == null || value.containerSha256() == null) throw invalid();
            Container carrier = sealed.get(value.containerSha256());
            if (carrier == null || value.offset() < 0 || value.offset() + value.size() > carrier.size()) throw invalid();
            blobs.put(hash, value); carriers.put(carrier.sha256(), carrier);
        }
        return new CatalogContents(List.copyOf(blobs.values()), List.copyOf(carriers.values()));
    }

    synchronized String catalog(byte[] raw) throws Exception {
        if (raw.length == 0 || raw.length > EffectiveResources.MAX_CATALOG_BYTES) throw invalid();
        seal();
        String digest = WorldBridge.sha256(raw); Path target = catalogs.resolve(digest + ".json");
        if (guarded.containsKey(target)) { refreshDirectories(); return digest; }
        if (catalogCount >= 64 || catalogBytes + raw.length > MAX_CATALOG_TOTAL) throw invalid();
        write(target, raw); catalogCount++; catalogBytes += raw.length; refreshDirectories(); return digest;
    }

    private void write(Path target, byte[] raw) throws Exception {
        if (guarded.size() >= MAX_FILES || !target.startsWith(root)) throw invalid();
        WorldBridge.ordinary(target.getParent(), true);
        try (FileChannel out = FileChannel.open(target, StandardOpenOption.CREATE_NEW, StandardOpenOption.WRITE, LinkOption.NOFOLLOW_LINKS)) {
            ByteBuffer bytes = ByteBuffer.wrap(raw); while (bytes.hasRemaining()) out.write(bytes);
        }
        GuardedRead guard = GuardedRead.open(target); boolean retained = false;
        try {
            if (guard.before().size() != raw.length || !java.util.Arrays.equals(raw, guard.input().readNBytes(raw.length + 1))) throw invalid();
            guard.verifyUnchanged(); guarded.put(target, guard); retained = true;
        } finally { if (!retained) guard.close(); }
    }

    private void mkdir(Path path) throws Exception {
        if (directories.size() >= MAX_DIRECTORIES + 8) throw invalid();
        Files.createDirectory(path); directories.put(path, WorldBridge.ordinary(path, true));
    }

    synchronized void refreshDirectories() throws Exception {
        // Our own writes change directory metadata. Before accepting that new
        // metadata, enumerate the exact owned children, so unrelated additions
        // cannot be silently adopted along with a legitimate container/catalog.
        Map<Path, Integer> counts = new HashMap<>();
        for (Path path : directories.keySet()) if (!path.equals(root)) counts.merge(path.getParent(), 1, Integer::sum);
        for (Path path : guarded.keySet()) counts.merge(path.getParent(), 1, Integer::sum);
        Map<Path, BasicFileAttributes> current = new LinkedHashMap<>();
        for (Map.Entry<Path, BasicFileAttributes> entry : directories.entrySet()) {
            Path path = entry.getKey(); BasicFileAttributes before = entry.getValue(), after = WorldBridge.ordinary(path, true);
            if (!before.creationTime().equals(after.creationTime()) || before.fileKey() != null && !before.fileKey().equals(after.fileKey())) throw invalid();
            int count = 0;
            try (var children = Files.newDirectoryStream(path)) {
                for (Path child : children) {
                    if (!directories.containsKey(child) && !guarded.containsKey(child)) throw invalid();
                    count++;
                }
            }
            if (count != counts.getOrDefault(path, 0)) throw invalid();
            current.put(path, after);
        }
        directories.putAll(current);
    }

    synchronized void health() throws Exception {
        for (Map.Entry<Path, BasicFileAttributes> entry : directories.entrySet()) {
            BasicFileAttributes now = WorldBridge.ordinary(entry.getKey(), true);
            if (!same(entry.getValue(), now)) throw invalid();
        }
        for (GuardedRead guard : guarded.values()) guard.verifyRetainedHandle();
    }
    @Override public synchronized void close() {
        for (GuardedRead guard : guarded.values()) try { guard.close(); } catch (Exception ignored) { }
        guarded.clear(); contents.clear(); sealed.clear(); pending.reset(); pendingDigests.clear();
    }
    private static IllegalStateException invalid() { return new IllegalStateException("Effective resource store unavailable"); }
}
