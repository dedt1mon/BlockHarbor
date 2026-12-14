package blockharbor.join.bridge;

import java.nio.file.FileSystemException;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.nio.file.StandardOpenOption;
import java.nio.file.attribute.BasicFileAttributes;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.UUID;

/** M5 uses the existing native no-follow run guard and its own bounded IPC files. */
final class AppearanceFiles {
    private final AppearanceDescriptor descriptor;
    private final JoinFiles guard;
    private final Path directory, events, blobs;
    private final BasicFileAttributes directoryIdentity, eventIdentity, blobIdentity;
    private final byte[] authority;
    private record EventFile(byte[] bytes, BasicFileAttributes identity) { }
    private final Map<String, EventFile> publishedEvents = new LinkedHashMap<>();
    private BasicFileAttributes statusIdentity;
    private byte[] previousStatus;
    AppearanceFiles(AppearanceDescriptor d, JoinFiles guard) throws Exception {
        descriptor = d; this.guard = guard; directory = d.file().getParent(); events = directory.resolve("events"); blobs = directory.resolve("blobs");
        directoryIdentity = guard.ordinary(directory, true); eventIdentity = guard.ordinary(events, true); blobIdentity = guard.ordinary(blobs, true);
        authority = guard.read(d.file(), 32768);
        if (Files.exists(directory.resolve("status.json"), LinkOption.NOFOLLOW_LINKS)) throw bad();
    }
    void check() throws Exception {
        guard.check();
        if (!JoinFiles.sameParent(directoryIdentity, guard.ordinary(directory, true))
                || !JoinFiles.sameParent(eventIdentity, guard.ordinary(events, true)) || !JoinFiles.sameParent(blobIdentity, guard.ordinary(blobs, true))
                || !Arrays.equals(authority, guard.read(descriptor.file(), 32768))) throw bad();
    }
    byte[] commands() throws Exception {
        Path path = directory.resolve("commands.json");
        for (int attempt = 0; ; attempt++) {
            check(); BasicFileAttributes before;
            try { before = guard.ordinary(path, false); } catch (java.nio.file.NoSuchFileException absent) { return null; }
            try { byte[] bytes = guard.read(path, 65536); check(); return bytes; }
            catch (Exception failure) {
                check(); BasicFileAttributes after;
                try { after = guard.ordinary(path, false); } catch (java.nio.file.NoSuchFileException absent) { after = null; }
                boolean ordinary = before.isRegularFile() && after != null && after.isRegularFile() && !after.isSymbolicLink() && after.size() > 0 && after.size() <= 65536;
                if (attempt >= 7 || !ordinary || !(failure instanceof java.io.IOException)
                        || JoinFiles.sameFile(before, after) && !(JoinFiles.windows() && failure instanceof FileSystemException)) throw failure;
                Thread.sleep(5);
            }
        }
    }
    byte[] blob(AppearanceCommands.Skin skin) throws Exception {
        if (skin.sha256() == null) return null; check(); Path path = blobs.resolve(skin.sha256() + ".png");
        byte[] raw = guard.read(path, 32768); check();
        if (raw.length != skin.size() || !skin.sha256().equals(JoinFiles.hash(raw))) throw bad(); AppearancePng.validate(raw); return raw;
    }
    synchronized AppearanceCommands.Skin event(byte[] raw, String model) throws Exception {
        if (raw == null) return new AppearanceCommands.Skin(null, 0, "classic");
        AppearancePng.validate(raw); String sha = JoinFiles.hash(raw); check(); Path path = events.resolve(sha + ".png");
        if (!publishedEvents.containsKey(sha) && publishedEvents.size() >= 128) throw bad();
        if (Files.exists(path, LinkOption.NOFOLLOW_LINKS)) {
            EventFile owned = publishedEvents.get(sha);
            if (owned == null || !JoinFiles.sameFile(owned.identity(), guard.ordinary(path, false)) || !Arrays.equals(raw, guard.read(path, 32768))) throw bad();
        } else {
            Files.write(path, raw, StandardOpenOption.CREATE_NEW, StandardOpenOption.WRITE, LinkOption.NOFOLLOW_LINKS);
            check(); if (!Arrays.equals(raw, guard.read(path, 32768))) throw bad();
            publishedEvents.put(sha, new EventFile(raw.clone(), guard.ordinary(path, false)));
        }
        return new AppearanceCommands.Skin(sha, raw.length, model);
    }
    synchronized void acknowledge(String sha) throws Exception {
        // Keep the latest event available until a newer status has been published. Bound retained
        // history prevents a rapid wardrobe scan from growing the private run without limit.
        if (publishedEvents.size() <= 32) return;
        var iterator = publishedEvents.entrySet().iterator();
        while (iterator.hasNext() && publishedEvents.size() > 32) {
            var entry = iterator.next(); if (entry.getKey().equals(sha)) continue;
            Path path = events.resolve(entry.getKey() + ".png"); check();
            if (JoinFiles.sameFile(entry.getValue().identity(), guard.ordinary(path, false)) && Arrays.equals(entry.getValue().bytes(), guard.read(path, 32768))) Files.delete(path); else throw bad(); iterator.remove();
        }
    }
    synchronized void publish(byte[] bytes) throws Exception {
        check(); if (bytes.length > 65536) throw bad(); Path target = directory.resolve("status.json"); previous(target);
        Path temp = directory.resolve(".status-" + UUID.randomUUID().toString().replace("-", "") + ".tmp");
        BasicFileAttributes created = null;
        try {
            try (var channel = Files.newByteChannel(temp, java.util.Set.of(StandardOpenOption.CREATE_NEW, StandardOpenOption.WRITE, LinkOption.NOFOLLOW_LINKS))) {
                created = guard.ordinary(temp, false); java.nio.ByteBuffer buffer = java.nio.ByteBuffer.wrap(bytes);
                while (buffer.hasRemaining()) channel.write(buffer);
            }
            BasicFileAttributes identity = guard.ordinary(temp, false); long until = System.nanoTime() + 1_000_000_000L;
            while (true) {
                check(); previous(target);
                if (!JoinFiles.sameFile(identity, guard.ordinary(temp, false)) || !Arrays.equals(bytes, guard.read(temp, 65536))) throw bad();
                try { Files.move(temp, target, StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING); break; }
                catch (java.nio.file.AtomicMoveNotSupportedException unsupported) { throw unsupported; }
                catch (FileSystemException busy) { if (!JoinFiles.windows() || System.nanoTime() >= until) throw busy; Thread.sleep(10); }
            }
            statusIdentity = guard.ordinary(target, false);
            if (!JoinFiles.sameFile(identity, statusIdentity) || !Arrays.equals(bytes, guard.read(target, 65536))) throw bad(); previousStatus = bytes.clone();
        } finally {
            if (created != null) try {
                check(); if (JoinFiles.sameIdentity(created, guard.ordinary(temp, false))) Files.delete(temp);
            } catch (Exception absentOrReplaced) { /* Never follow a replaced parent or remove a foreign file. */ }
        }
    }
    private void previous(Path target) throws Exception {
        if (previousStatus == null) { if (Files.exists(target, LinkOption.NOFOLLOW_LINKS)) throw bad(); }
        else if (!JoinFiles.sameFile(statusIdentity, guard.ordinary(target, false)) || !Arrays.equals(previousStatus, guard.read(target, 65536))) throw bad();
    }
    private static IllegalStateException bad() { return new IllegalStateException("Private appearance files unavailable"); }
}
