package blockharbor.execution.world.bridge;

import java.io.ByteArrayInputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Arrays;
import java.util.List;
import java.util.Set;
import java.util.concurrent.CompletableFuture;

/** Owned filesystem/state contracts. Genuine game suppliers and manager semantics are tested separately. */
public final class EffectiveResourceHarness {
    private static int checks;
    private EffectiveResourceHarness() { }
    public static int run(Path root) throws Exception {
        values(); candidates(); lifecycle(); stores(root); packedStores(root); wire(root); return checks;
    }
    private static EffectiveResources observed(String hash) { return new EffectiveResources("observed", hash.repeat(64), 1, 2, 2, 0); }
    private static void values() {
        check(EffectiveResources.valid(EffectiveResources.UNAVAILABLE), "unavailable");
        check(EffectiveResources.valid(observed("a")), "observed catalog");
        check(EffectiveResources.valid(new EffectiveResources("partial", "b".repeat(64), 0, 0, 2, 1)), "partial catalog");
        for (EffectiveResources invalid : List.of(
                new EffectiveResources("observed", "a".repeat(64), 0, 0, 2, 1),
                new EffectiveResources("partial", "a".repeat(64), 0, 0, 2, 0),
                new EffectiveResources("unavailable", "a".repeat(64), 0, 0, 0, 0),
                new EffectiveResources("observed", "A".repeat(64), 1, 1, 1, 0),
                new EffectiveResources("observed", "a".repeat(64), 2, 1, 1, 0),
                new EffectiveResources("observed", "a".repeat(64), 1, 1, 0, 0),
                new EffectiveResources("observed", "a".repeat(64), null, 1, 1, 0),
                new EffectiveResources("observed", "a".repeat(64), -1, 1, 1, 0),
                new EffectiveResources("observed", "a".repeat(64), EffectiveResources.MAX_RESOURCES + 1, 1, 1, 0))) {
            check(!EffectiveResources.valid(invalid), "invalid catalog promoted");
        }
        check(!EffectiveResources.valid(null), "null catalog");
        check(!ResourceState.valid(new ResourceState.Snapshot("pending", 1L, SelectedInputs.UNAVAILABLE, observed("a"))), "pending catalog");
        check(!ResourceState.valid(new ResourceState.Snapshot("failed", 1L, SelectedInputs.UNAVAILABLE, observed("a"))), "failed catalog");
        check(ResourceState.valid(new ResourceState.Snapshot("applied", 1L, SelectedInputs.UNAVAILABLE, observed("a"))), "applied catalog");
    }
    private static void lifecycle() {
        ResourceState state = new ResourceState(); Object server = new Object(), manager = new Object(), loaded = new Object(), bundle = new Object();
        EffectiveResources a = observed("a"), b = observed("b");
        state.loaded(manager, loaded, SelectedInputs.UNAVAILABLE, a, 1);
        check(state.snapshot().equals(ResourceState.UNAVAILABLE), "load without world");
        state.started(server, bundle, manager, loaded, 2);
        state.bind(new WorldState.Binding(server, "a".repeat(32)), 3);
        check(state.snapshot().effectiveResources().equals(a), "initial actual load attached");
        ResourceState.Snapshot initial = state.snapshot();
        ResourceState.AppliedIdentity identity = state.appliedIdentity(initial);
        check(identity != null && identity.server() == server && identity.managers() == loaded
                && identity.session().equals("a".repeat(32)) && identity.generation() == 1, "script binding uses applied object identities");
        ResourceState.Token failed = state.begin(server);
        check(state.snapshot().effectiveResources().equals(EffectiveResources.UNAVAILABLE), "pending discards old catalog");
        check(state.appliedIdentity(initial) == null && state.appliedIdentity(state.snapshot()) == null, "pending revokes exact script tuple");
        state.thrown(failed);
        check(state.snapshot().effectiveResources().equals(EffectiveResources.UNAVAILABLE), "failed discards old catalog");
        ResourceState.Token good = state.begin(server); CompletableFuture<Void> actual = new CompletableFuture<>();
        Object nextManager = new Object(), nextLoaded = new Object(), nextBundle = new Object();
        state.future(good, actual); state.returned(good, actual); state.applying(good);
        state.applied(good, nextBundle, nextManager, nextLoaded, 5); state.completed(good, null);
        check(state.snapshot().effectiveResources().equals(EffectiveResources.UNAVAILABLE), "missing successful producer");
        state.loaded(nextManager, nextLoaded, SelectedInputs.UNAVAILABLE, b, 6);
        check(state.snapshot().effectiveResources().equals(b), "next generation attached");
        check(state.appliedIdentity(initial) == null && state.appliedIdentity(state.snapshot()).managers() == nextLoaded,
                "new script tuple cannot inherit a prior generation");
        state.bind(new WorldState.Binding(null, null), 7);
        check(state.snapshot().equals(ResourceState.UNAVAILABLE), "menu loses catalog");
        check(state.appliedIdentity(state.snapshot()) == null, "menu revokes script tuple");
        state.bind(new WorldState.Binding(server, "a".repeat(32)), 8);
        check(state.snapshot().effectiveResources().equals(EffectiveResources.UNAVAILABLE), "old session cannot resurrect");
        ResourceState other = new ResourceState();
        other.loaded(manager, loaded, SelectedInputs.UNAVAILABLE, a, 1); other.started(server, bundle, manager, loaded, 2);
        other.bind(new WorldState.Binding(server, "b".repeat(32)), 3); other.effectiveUnavailable();
        check(other.snapshot().status().equals("applied") && other.snapshot().effectiveResources().equals(EffectiveResources.UNAVAILABLE),
                "optional store failure preserves base apply and removes only catalog");
    }
    private static void candidates() throws Exception {
        java.util.Set<String> keys = new java.util.TreeSet<>();
        EffectiveResourceObservation.candidate(keys, "owned/a/../b");
        EffectiveResourceObservation.candidate(keys, "owned/a//b");
        check(keys.equals(java.util.Set.of("owned:a/../b", "owned:a//b")), "actual manager must decide valid unusual resource paths");
        EffectiveResourceObservation.candidate(keys, "owned/INVALID");
        check(keys.size() == 2, "invalid ResourceLocation grammar does not become resource key");
        rejects(() -> EffectiveResourceObservation.candidate(keys, "owned/" + "a".repeat(1024)), "valid over-limit keys cannot truncate observed catalog");
        rejects(() -> EffectiveResourceObservation.candidate(keys, "/empty-namespace"), "unrepresented namespace cannot truncate observed catalog");
        rejects(() -> EffectiveResourceObservation.candidate(keys, "owned/"), "unrepresented empty path cannot truncate observed catalog");
    }
    private static void stores(Path root) throws Exception {
        Path lease = Files.createDirectory(root.resolve("effective-store"));
        Path original = Files.write(root.resolve("author-pack.zip"), "original-pack".getBytes(StandardCharsets.US_ASCII));
        Path folder = Files.createDirectory(root.resolve("author-directory"));
        Files.writeString(folder.resolve("pack.mcmeta"), "{}\n", StandardCharsets.US_ASCII);
        Files.createDirectories(folder.resolve("data/owned/function"));
        Path script = folder.resolve("data/owned/function/demo.mcfunction"); Files.writeString(script, "say BEFORE\n", StandardCharsets.US_ASCII);
        try (ResourceStore store = new ResourceStore(lease)) {
            ResourceStore.Pack zip = store.copy(original, false);
            check(!zip.path().equals(original) && zip.kind().equals("copied-zip"), "independent file path");
            Files.writeString(original, "new-author-bytes", StandardCharsets.US_ASCII);
            check(Files.readString(zip.path(), StandardCharsets.US_ASCII).equals("original-pack"), "late archive replacement changes consumer");
            ResourceStore.Pack directory = store.copy(folder, true);
            Files.writeString(script, "say AFTER\n", StandardCharsets.US_ASCII);
            check(Files.readString(directory.path().resolve("data/owned/function/demo.mcfunction"), StandardCharsets.US_ASCII).equals("say BEFORE\n"),
                    "late directory edit changes consumer");
            ResourceStore.Pack next = store.copy(folder, true);
            check(!next.digest().equals(directory.digest()) && !next.path().equals(directory.path()), "new directory generation independent");
            ResourceStore.Pack same = store.copy(folder, true);
            check(same.equals(next), "identical directory content reused");
            ResourceStore.Blob empty = store.blob(new ByteArrayInputStream(new byte[0]));
            check(empty.size() == 0 && empty.sha256().equals(WorldBridge.sha256(new byte[0])), "zero-byte genuine resource preserved");
            ResourceStore.Blob content = store.blob(new ByteArrayInputStream(new byte[] {1, 2, 3}));
            check(content.equals(store.blob(new ByteArrayInputStream(new byte[] {1, 2, 3}))), "content-addressed deduplication");
            ResourceStore.CatalogContents index = store.catalogContents(Set.of(empty.sha256(), content.sha256()));
            check(index.blobs().size() == 2 && index.containers().size() == 1, "logical blobs share one sealed carrier");
            check(index.blobs().get(0).sha256().compareTo(index.blobs().get(1).sha256()) < 0, "blob inventory is sorted by digest");
            byte[] catalog = "{\"owned\":true}\n".getBytes(StandardCharsets.US_ASCII);
            String hash = store.catalog(catalog);
            check(hash.equals(WorldBridge.sha256(catalog)), "catalog hash covers exact canonical bytes");
            check(Files.readAllBytes(lease.resolve("resources/catalogs/" + hash + ".json")).length == catalog.length, "private catalog exists");
            check(store.catalog(catalog).equals(hash), "catalog reuse"); store.health();
            if (GuardedRead.windowsProvider()) {
                rejects(() -> Files.writeString(zip.path(), "mutated"), "native active copy guard");
            } else {
                Files.writeString(zip.path(), "mutated");
                rejects(store::health, "changed private copy invalidates Linux fixture");
            }
        }
        Path other = Files.createDirectory(root.resolve("effective-store-links"));
        try (ResourceStore store = new ResourceStore(other)) {
            Path external = Files.writeString(root.resolve("outside-pack.txt"), "private", StandardCharsets.US_ASCII);
            Path link = folder.resolve("linked.txt");
            try {
                Files.createSymbolicLink(link, external);
                rejects(() -> store.copy(folder, true), "directory link must not escape pack");
            } catch (UnsupportedOperationException | java.nio.file.FileSystemException ignored) {
                // The native read guard is separately mandatory on Windows; link permission is optional here.
            } finally { Files.deleteIfExists(link); }
            Path hard = folder.resolve("hardlink.txt");
            try {
                Files.createLink(hard, external);
                if (Files.getFileStore(hard).supportsFileAttributeView("unix")) rejects(() -> store.copy(folder, true), "hardlink input refused");
            } catch (UnsupportedOperationException | java.nio.file.FileSystemException ignored) { }
            finally { Files.deleteIfExists(hard); }
        }
        Path unexpected = Files.createDirectory(root.resolve("effective-store-unexpected"));
        try (ResourceStore store = new ResourceStore(unexpected)) {
            Files.writeString(unexpected.resolve("resources/containers/unregistered"), "not owned", StandardCharsets.US_ASCII);
            rejects(() -> store.catalog("{}\n".getBytes(StandardCharsets.US_ASCII)), "own catalog write cannot adopt an unrelated directory entry");
        }
    }
    private static void packedStores(Path root) throws Exception {
        Path emptyLease = Files.createDirectory(root.resolve("effective-empty-carrier"));
        try (ResourceStore store = new ResourceStore(emptyLease)) {
            ResourceStore.Blob empty = store.blob(new ByteArrayInputStream(new byte[0]));
            ResourceStore.CatalogContents index = store.catalogContents(Set.of(empty.sha256()));
            check(index.containers().equals(List.of(new ResourceStore.Container(empty.sha256(), 0)))
                    && index.blobs().equals(List.of(new ResourceStore.BlobLocation(empty.sha256(), 0, empty.sha256(), 0))),
                    "zero-byte resource has a real sealed zero-byte carrier");
            check(Files.size(emptyLease.resolve("resources/containers/" + empty.sha256() + ".bin")) == 0, "empty carrier exists");
            store.catalog("{}\n".getBytes(StandardCharsets.US_ASCII)); store.health();
        }
        Path segmentedLease = Files.createDirectory(root.resolve("effective-segmented-carrier"));
        try (ResourceStore store = new ResourceStore(segmentedLease)) {
            ResourceStore.Blob a = store.blob(new ByteArrayInputStream(new byte[] {'a'}));
            ResourceStore.Blob b = store.blob(new ByteArrayInputStream(new byte[] {'b'}));
            ResourceStore.CatalogContents first = store.catalogContents(Set.of(a.sha256(), b.sha256()));
            String carrier = WorldBridge.sha256(new byte[] {'a', 'b'});
            check(first.containers().equals(List.of(new ResourceStore.Container(carrier, 2))), "small accepted reads concatenate exactly");
            store.catalog("{\"first\":true}\n".getBytes(StandardCharsets.US_ASCII));
            ResourceStore.Blob ab = store.blob(new ByteArrayInputStream(new byte[] {'a', 'b'}));
            ResourceStore.CatalogContents second = store.catalogContents(Set.of(a.sha256(), b.sha256(), ab.sha256()));
            check(second.containers().equals(first.containers()) && second.blobs().size() == 3,
                    "identical carrier bytes may serve differently segmented logical resources");
            byte[] raw = Files.readAllBytes(segmentedLease.resolve("resources/containers/" + carrier + ".bin"));
            for (ResourceStore.BlobLocation blob : second.blobs()) {
                check(blob.containerSha256().equals(carrier)
                        && WorldBridge.sha256(Arrays.copyOfRange(raw, blob.offset(), blob.offset() + blob.size())).equals(blob.sha256()),
                        "each overlapping slice retains its own byte identity");
            }
            ResourceStore.CatalogContents subset = store.catalogContents(Set.of(b.sha256()));
            check(subset.blobs().size() == 1 && subset.blobs().get(0).sha256().equals(b.sha256())
                    && subset.blobs().get(0).offset() == 1 && subset.containers().equals(first.containers()),
                    "current inventory contains only referenced blobs and their exact carrier, with gaps allowed");
            check(store.catalogContents(Set.of()).equals(new ResourceStore.CatalogContents(List.of(), List.of())),
                    "partial catalog cannot carry unrelated prior contents");
            rejects(() -> store.catalogContents(Set.of("0".repeat(64))), "unknown logical digest cannot enter catalog");
            store.catalog("{\"second\":true}\n".getBytes(StandardCharsets.US_ASCII)); store.health();
            Path file = segmentedLease.resolve("resources/containers/" + carrier + ".bin");
            if (GuardedRead.windowsProvider()) rejects(() -> Files.write(file, new byte[] {'x'}), "native carrier write exclusion");
            else { Files.write(file, new byte[] {'x'}); rejects(store::health, "changed carrier revokes Linux fixture"); }
        }
        Path splitLease = Files.createDirectory(root.resolve("effective-full-carrier"));
        try (ResourceStore store = new ResourceStore(splitLease)) {
            byte[] maximum = new byte[EffectiveResources.MAX_CONTAINER_BYTES];
            ResourceStore.Blob large = store.blob(new ByteArrayInputStream(maximum));
            ResourceStore.Blob small = store.blob(new ByteArrayInputStream(new byte[] {42}));
            ResourceStore.CatalogContents index = store.catalogContents(Set.of(large.sha256(), small.sha256()));
            check(index.containers().size() == 2
                    && index.containers().stream().allMatch(value -> value.size() <= EffectiveResources.MAX_CONTAINER_BYTES)
                    && index.containers().stream().mapToLong(ResourceStore.Container::size).sum() == maximum.length + 1L,
                    "full carrier seals before the next accepted byte without exceeding the bound");
            check(index.containers().get(0).sha256().compareTo(index.containers().get(1).sha256()) < 0, "carrier inventory is sorted by digest");
            rejects(() -> store.blob(new ByteArrayInputStream(new byte[EffectiveResources.MAX_RESOURCE_BYTES + 1])),
                    "oversize genuine read cannot create truncated logical content");
            store.catalog("{}\n".getBytes(StandardCharsets.US_ASCII)); store.health();
        }
    }
    private static void wire(Path root) {
        WorldDescriptor d = new WorldDescriptor(root, root, root, "a".repeat(32), "b".repeat(32), 0,
                "c".repeat(64), "d".repeat(64), root, "e".repeat(64), root, "f".repeat(64), root, "1".repeat(64),
                root, "2".repeat(64), root, 5, null, null, root, WorldDescriptor.FML_SHA, root, "3".repeat(64));
        WorldState.Snapshot snapshot = new WorldState.Snapshot("open", "a".repeat(32),
                new ResourceState.Snapshot("applied", 7L, SelectedInputs.UNAVAILABLE, observed("a")), ServerConfigState.UNAVAILABLE);
        String raw = new String(ReportWriter.encode(d, 1, 2, snapshot), StandardCharsets.US_ASCII);
        check(raw.contains("BlockHarborWorldObservation/5") && raw.contains("\"effectiveResources\":{\"status\":\"observed\""), "versioned effective report");
        check(!raw.contains(root.toString()), "no private paths in heartbeat");
        check(EffectiveHooks.route(new Object()) != null, "uninstalled optional callback preserves source");
    }
    private static void check(boolean value, String message) { checks++; if (!value) throw new AssertionError(message); }
    private static void rejects(Checked task, String message) throws Exception {
        checks++; try { task.run(); } catch (Exception expected) { return; } throw new AssertionError(message);
    }
    @FunctionalInterface private interface Checked { void run() throws Exception; }
}
