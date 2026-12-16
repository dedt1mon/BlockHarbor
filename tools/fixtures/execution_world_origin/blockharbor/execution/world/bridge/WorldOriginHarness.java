package blockharbor.execution.world.bridge;

import cpw.mods.jarhandling.JarContents;
import cpw.mods.jarhandling.JarContentsBuilder;
import java.io.InputStream;
import java.lang.instrument.ClassFileTransformer;
import java.lang.instrument.Instrumentation;
import java.lang.module.ModuleDescriptor;
import java.lang.module.ModuleFinder;
import java.lang.module.ModuleReader;
import java.lang.module.ModuleReference;
import java.net.URI;
import java.net.URL;
import java.net.URLConnection;
import java.net.URLStreamHandler;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.CodeSource;
import java.security.MessageDigest;
import java.security.ProtectionDomain;
import java.security.cert.Certificate;
import java.util.ArrayList;
import java.util.Base64;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.function.Predicate;
import java.util.stream.Stream;
import java.util.zip.ZipEntry;
import java.util.zip.ZipOutputStream;

/** Real pinned union filesystem and production guard; module/PD inputs are owned fixtures. */
public final class WorldOriginHarness {
    private static final Map<String, String> PINS = Map.of(
            "cpw/mods/niofs/union/UnionFileSystem", "f08bb177b6950b7a6c47a8db5a0a814293d180b01bfbbdf28eeffe546f66645f",
            "cpw/mods/niofs/union/UnionFileSystemProvider", "7d007396baf8b4576d281926451dcf540d7c452997483d340d2c8ecaa5020bb1",
            "cpw/mods/niofs/union/UnionPath", "dcf7c552e2f3a59ad0d3bab64ed5d91717a49087ea7042f859415b2bbf8fcdcf");
    private static final Map<String, Proof> PROOFS = new ConcurrentHashMap<>();
    private static final List<String> CHECKS = new ArrayList<>();
    private static Instrumentation instrumentation;
    private static Path securePath;
    private static final byte[] PATCHED = "OWNED-NON-EXECUTABLE-PATCHED-MINECRAFT-RESOURCE".getBytes(StandardCharsets.US_ASCII);

    private WorldOriginHarness() { }

    public static void premain(String options, Instrumentation value) throws Exception {
        instrumentation = value;
        securePath = Path.of(new String(Base64.getDecoder().decode(options), StandardCharsets.UTF_8)).toRealPath();
        if (!sha(Files.readAllBytes(securePath)).equals(OriginGuard.SECURE_SHA)) throw new AssertionError("Wrong pinned secure JAR");
        value.addTransformer(new ClassFileTransformer() {
            @Override public byte[] transform(Module module, ClassLoader loader, String name, Class<?> loaded,
                                               ProtectionDomain domain, byte[] bytes) {
                if (name == null || !PINS.containsKey(name)) return null;
                try {
                    if (loaded == null && module != null && OriginGuard.SECURE_MODULE.equals(module.getName())
                            && domain != null && domain.getCodeSource() != null
                            && Path.of(domain.getCodeSource().getLocation().toURI()).toRealPath().equals(securePath)
                            && sha(bytes).equals(PINS.get(name))) PROOFS.put(name, new Proof(module, loader));
                } catch (Exception ignored) { }
                return null;
            }
        }, false);
    }

    private static boolean accepted(Class<?> type) {
        Proof proof = PROOFS.get(type.getName().replace('.', '/'));
        return proof != null && proof.module() == type.getModule() && proof.loader() == type.getClassLoader();
    }

    public static void main(String[] arguments) throws Exception {
        if (instrumentation == null || arguments.length != 2) throw new AssertionError("Missing test-only instrumentation");
        Path root = Path.of(arguments[0]).toRealPath(), result = Path.of(arguments[1]);
        Path inputs = root.resolve("inputs"), config = inputs.resolve("a/world-observer.conf");
        Path producer = inputs.resolve("l/net/neoforged/neoforge/21.1.267/neoforge-21.1.267-universal.jar");
        Path client = inputs.resolve("l/net/neoforged/neoforge/21.1.267/neoforge-21.1.267-client.jar");
        Path srg = inputs.resolve("l/net/minecraft/client/1.21.1-20240808.144430/client-1.21.1-20240808.144430-srg.jar");
        Path extra = inputs.resolve("l/net/minecraft/client/1.21.1-20240808.144430/client-1.21.1-20240808.144430-extra.jar");
        jar(client, OriginGuard.RESOURCE, PATCHED);
        jar(srg, OriginGuard.RESOURCE, "OWNED-BASE-MINECRAFT-RESOURCE".getBytes(StandardCharsets.US_ASCII));
        jar(extra, "fixture/resource.txt", "OWNED-RESOURCE-ONLY".getBytes(StandardCharsets.US_ASCII));
        Files.createDirectories(config.getParent());
        String descriptor = "BlockHarborExecutionWorld/1\nrun=" + "a".repeat(32) + "\nprofile=" + "b".repeat(32)
                + "\nslot=0\nsnapshot=" + "c".repeat(64) + "\nnonce=" + "d".repeat(64)
                + "\nproducer=" + encoded(producer) + "\nproducerSHA=" + WorldDescriptor.PRODUCER_SHA
                + "\nclient=" + encoded(client) + "\nclientSHA=" + digest(client)
                + "\nclientSrg=" + encoded(srg) + "\nclientSrgSHA=" + digest(srg)
                + "\nclientExtra=" + encoded(extra) + "\nclientExtraSHA=" + digest(extra)
                + "\nreport=" + encoded(root.resolve("world-observation.json")) + "\n";
        Files.writeString(config, descriptor, StandardCharsets.US_ASCII);
        WorldDescriptor selected = WorldDescriptor.read("config64/1:" + encoded(config));
        Module minecraft = module("minecraft"), neoforge = module("neoforge");
        List<GuardedRead> retained = new ArrayList<>();
        try {
            retained.add(WorldBridge.retainVerified(producer, WorldDescriptor.PRODUCER_SHA, 4 * 1024 * 1024));
            for (Path path : List.of(client, srg, extra)) retained.add(WorldBridge.retainVerified(path, digest(path), WorldDescriptor.MAX_CLIENT));
            OriginGuard guard = new OriginGuard(selected, instrumentation, WorldOriginHarness::accepted, retained);
            Class<?> unionType = Class.forName("cpw.mods.niofs.union.UnionFileSystem");
            guard.secure(unionType.getModule(), unionType.getProtectionDomain());
            require(securePath.equals(inputs.resolve("j/0001/securejarhandler-3.0.8.jar")),
                    "The actual SecureJarHandler module must use the production j layout");
            passed("production-private-module-layout-accepted");
            rejectedSecure(selected, retained, unionType.getModule(), root.resolve("foreign-secure.jar"),
                    "external-secure-provider-refused", false);
            rejectedSecure(selected, retained, unionType.getModule(),
                    inputs.resolve("l/cpw/mods/securejarhandler/3.0.8/securejarhandler-3.0.8.jar"),
                    "legacy-loader-layout-refused", false);
            rejectedSecure(selected, retained, unionType.getModule(), inputs.resolve("j/0042/other.jar"),
                    "wrong-secure-basename-refused", false);
            rejectedSecure(selected, retained, unionType.getModule(), inputs.resolve("j/000x/securejarhandler-3.0.8.jar"),
                    "wrong-secure-index-refused", false);
            rejectedSecure(selected, retained, unionType.getModule(), inputs.resolve("j/0043/securejarhandler-3.0.8.jar"),
                    "wrong-secure-bytes-refused", true);
            try (JarContents union = JarContents.of(List.of(srg, extra, client));
                 JarContents neo = JarContents.of(producer)) {
                ProtectionDomain clientDomain = domain(union, OriginGuard.RESOURCE);
                ProtectionDomain producerDomain = domain(neo, "net/neoforged/neoforge/client/ClientHooks.class");
                require(PROOFS.size() == PINS.size(), "All three genuine union classes were observed and byte-pinned");
                guard.producer(neoforge, producerDomain); passed("single-producer-union-accepted");
                guard.client(minecraft, clientDomain); passed("exact-client-union-accepted");
                require(union.getPrimaryPath().toRealPath().equals(srg), "The actual union primary must be SRG");
                passed("production-primary-is-srg");
                byte[] resource;
                try (InputStream input = Files.newInputStream(Path.of(union.findFile(OriginGuard.RESOURCE).orElseThrow()))) {
                    resource = input.readAllBytes();
                }
                require(java.util.Arrays.equals(resource, PATCHED), "The patched input must win real union lookup");
                passed("patched-resource-wins-union-lookup");
                refused("wrong-client-module-refused", () -> guard.client(neoforge, clientDomain));
                refused("wrong-producer-module-refused", () -> guard.producer(minecraft, producerDomain));
                refused("plain-file-origin-refused", () -> guard.client(minecraft, direct(client)));
                OriginGuard untrusted = new OriginGuard(selected, instrumentation, ignored -> false, retained);
                untrusted.secure(unionType.getModule(), unionType.getProtectionDomain());
                refused("unobserved-provider-classes-refused", () -> untrusted.client(minecraft, clientDomain));
            }
            rejectedUnion(guard, minecraft, List.of(srg, client, extra), "wrong-overlay-order-refused");
            rejectedUnion(guard, minecraft, List.of(extra, srg, client), "wrong-primary-refused");
            rejectedUnion(guard, minecraft, List.of(srg, client), "missing-union-member-refused");
            Path foreign = root.resolve("foreign-client.jar");
            Files.copy(client, foreign);
            rejectedUnion(guard, minecraft, List.of(srg, extra, foreign), "foreign-same-bytes-member-refused");
            try (JarContents filtered = new JarContentsBuilder().paths(srg, extra, client)
                    .pathFilter((name, base) -> !base.equals(client) || !name.equals(OriginGuard.RESOURCE)).build()) {
                refused("filtered-resource-fallback-refused", () -> guard.client(minecraft, domain(filtered, OriginGuard.RESOURCE)));
            }
            Path alias = root.resolve("redirected-client-folder");
            redirect(alias, client.getParent());
            rejectedUnion(guard, minecraft, List.of(srg, extra, alias.resolve(client.getFileName())),
                          "redirected-original-member-refused");
            refused("duplicate-resource-refused", () -> OriginGuard.entry(root.resolve("duplicate-resource.jar"), OriginGuard.RESOURCE, 1024));
            refused("oversized-resource-refused", () -> OriginGuard.entry(root.resolve("oversized-resource.jar"), OriginGuard.RESOURCE, 1024));
            fmlContracts(root, config, descriptor, selected, retained, unionType, producer);
            overlap(selected, root);
            String report = "{\"schema\":1,\"status\":\"passed\",\"checks\":" + CHECKS.size()
                    + ",\"secureClassProofs\":" + PROOFS.size() + ",\"cases\":[\"" + String.join("\",\"", CHECKS)
                    + "\"],\"controlledModulesAndProtectionDomains\":true,\"minecraft\":\"NOT_RUN\"}\n";
            Files.writeString(result, report, StandardCharsets.US_ASCII);
            System.out.println("PASS: " + CHECKS.size() + " production world-origin contracts");
        } finally {
            for (int i = retained.size() - 1; i >= 0; i--) retained.get(i).close();
        }
    }

    private static void fmlContracts(Path root, Path config, String original, WorldDescriptor legacy,
                                     List<GuardedRead> retained, Class<?> unionType, Path producer) throws Exception {
        Path fml = root.resolve("inputs/j/0002/loader-4.0.45.jar");
        retained.add(WorldBridge.retainVerified(fml, WorldDescriptor.FML_SHA, 4L * 1024 * 1024));
        String text = original.replace("BlockHarborExecutionWorld/1", "BlockHarborExecutionWorld/4")
                + "datapackAgentSHA=none\ndatapackConfigSHA=none\nfml=" + encoded(fml)
                + "\nfmlSHA=" + WorldDescriptor.FML_SHA + "\n";
        Files.writeString(config, text, StandardCharsets.US_ASCII);
        WorldDescriptor descriptor = WorldDescriptor.read("config64/1:" + encoded(config));
        OriginGuard guard = new OriginGuard(descriptor, instrumentation, WorldOriginHarness::accepted, retained);
        guard.secure(unionType.getModule(), unionType.getProtectionDomain());
        Module fmlModule = module("fml_loader"), wrong = module("neoforge");
        String resource = "net/neoforged/fml/config/ModConfig.class";
        try (JarContents actual = JarContents.of(fml)) {
            ProtectionDomain domain = domain(actual, resource);
            guard.fml(fmlModule, domain); passed("single-fml-union-accepted");
            refused("wrong-fml-module-refused", () -> guard.fml(wrong, domain));
            refused("plain-fml-file-origin-refused", () -> guard.fml(fmlModule, direct(fml)));
        }
        Path foreign = root.resolve("foreign-same-fml.jar");
        Files.copy(fml, foreign);
        try (JarContents other = JarContents.of(foreign)) {
            refused("foreign-same-bytes-fml-refused", () -> guard.fml(fmlModule, domain(other, resource)));
        }
        try (JarContents extra = JarContents.of(List.of(fml, producer))) {
            refused("additional-fml-union-member-refused", () -> guard.fml(fmlModule, domain(extra, resource)));
        }
        OriginGuard untrusted = new OriginGuard(descriptor, instrumentation, ignored -> false, retained);
        untrusted.secure(unionType.getModule(), unionType.getProtectionDomain());
        try (JarContents actual = JarContents.of(fml)) {
            refused("unobserved-fml-union-provider-refused", () -> untrusted.fml(fmlModule, domain(actual, resource)));
        }
        Path alias = root.resolve("redirected-fml-folder");
        redirect(alias, fml.getParent());
        try (JarContents redirected = JarContents.of(alias.resolve(fml.getFileName()))) {
            refused("redirected-fml-member-refused", () -> guard.fml(fmlModule, domain(redirected, resource)));
        }
        OriginGuard old = new OriginGuard(legacy, instrumentation, WorldOriginHarness::accepted, retained);
        old.secure(unionType.getModule(), unionType.getProtectionDomain());
        try (JarContents actual = JarContents.of(fml)) {
            refused("legacy-fml-authority-refused", () -> old.fml(fmlModule, domain(actual, resource)));
        }
    }

    private static void rejectedSecure(WorldDescriptor descriptor, List<GuardedRead> retained, Module module,
                                       Path path, String name, boolean corrupt) throws Exception {
        Files.createDirectories(path.getParent());
        byte[] bytes = Files.readAllBytes(securePath);
        if (corrupt) bytes[bytes.length - 1] ^= 1;
        Files.write(path, bytes);
        // A fresh guard ensures rejection proves the layout/hash check, not
        // merely disagreement with an already bound first provider path.
        OriginGuard guard = new OriginGuard(descriptor, instrumentation, WorldOriginHarness::accepted, retained);
        refused(name, () -> guard.secure(module, direct(path)));
    }

    private static void overlap(WorldDescriptor descriptor, Path root) throws Exception {
        ReportWriter writer = new ReportWriter(descriptor);
        writer.publish(new WorldState.Snapshot("menu", null), System.nanoTime(), true);
        Files.writeString(root.resolve("overlap-ready"), "ready");
        long deadline = System.nanoTime() + 10_000_000_000L;
        while (!Files.exists(root.resolve("overlap-go"))) {
            if (System.nanoTime() > deadline) throw new AssertionError("No Python reader overlap command");
            Thread.sleep(5);
        }
        writer.publish(new WorldState.Snapshot("open", "e".repeat(32)), System.nanoTime(), true);
        require(writer.sequence() == 2 && !Files.exists(descriptor.report().resolveSibling("world-observation.json.tmp")),
                "Atomic publication did not complete after the Python reader closed");
        passed("python-reader-atomic-writer-overlap");
    }

    private static void rejectedUnion(OriginGuard guard, Module module, List<Path> paths, String name) throws Exception {
        try (JarContents union = JarContents.of(paths)) {
            refused(name, () -> guard.client(module, domain(union, OriginGuard.RESOURCE)));
        }
    }

    private static void redirect(Path alias, Path target) throws Exception {
        if (GuardedRead.windowsProvider()) {
            Process child = new ProcessBuilder("cmd.exe", "/d", "/c", "mklink", "/J", alias.toString(), target.toString())
                    .redirectErrorStream(true).start();
            byte[] output = child.getInputStream().readNBytes(4096);
            if (!child.waitFor(5, java.util.concurrent.TimeUnit.SECONDS) || child.exitValue() != 0) {
                child.destroyForcibly();
                throw new AssertionError("Cannot create owned junction fixture: " + new String(output, StandardCharsets.UTF_8));
            }
        } else Files.createSymbolicLink(alias, target);
    }

    private static ProtectionDomain domain(JarContents contents, String resource) throws Exception {
        Path member = Path.of(contents.findFile(resource).orElseThrow());
        URI location = member.getFileSystem().getPath("/").toUri();
        URL url = URL.of(location, new URLStreamHandler() {
            @Override protected URLConnection openConnection(URL ignored) { throw new UnsupportedOperationException("No URL I/O in fixture"); }
        });
        return new ProtectionDomain(new CodeSource(url, (Certificate[]) null), null);
    }

    private static ProtectionDomain direct(Path path) throws Exception {
        return new ProtectionDomain(new CodeSource(path.toUri().toURL(), (Certificate[]) null), null);
    }

    private static Module module(String name) {
        ModuleReference reference = new ModuleReference(ModuleDescriptor.newModule(name).build(), URI.create("owned-fixture:" + name)) {
            @Override public ModuleReader open() {
                return new ModuleReader() {
                    @Override public Optional<URI> find(String entry) { return Optional.empty(); }
                    @Override public Stream<String> list() { return Stream.empty(); }
                    @Override public void close() { }
                };
            }
        };
        ModuleFinder finder = new ModuleFinder() {
            @Override public Optional<ModuleReference> find(String selected) { return selected.equals(name) ? Optional.of(reference) : Optional.empty(); }
            @Override public Set<ModuleReference> findAll() { return Set.of(reference); }
        };
        var configuration = ModuleLayer.boot().configuration().resolve(finder, ModuleFinder.of(), Set.of(name));
        return ModuleLayer.boot().defineModulesWithOneLoader(configuration, ClassLoader.getPlatformClassLoader()).findModule(name).orElseThrow();
    }

    private static void jar(Path file, String name, byte[] bytes) throws Exception {
        Files.createDirectories(file.getParent());
        try (ZipOutputStream out = new ZipOutputStream(Files.newOutputStream(file))) {
            out.putNextEntry(new ZipEntry(name)); out.write(bytes); out.closeEntry();
        }
    }

    private static String encoded(Path path) { return Base64.getEncoder().encodeToString(path.toString().getBytes(StandardCharsets.UTF_8)); }
    private static String digest(Path path) throws Exception { return sha(Files.readAllBytes(path)); }
    private static String sha(byte[] data) throws Exception { return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(data)); }
    private static void require(boolean value, String message) { if (!value) throw new AssertionError(message); }
    private static void passed(String name) { CHECKS.add(name); }
    private static void refused(String name, Action action) throws Exception {
        try { action.run(); } catch (Exception expected) { passed(name); return; }
        throw new AssertionError("Origin guard unexpectedly accepted: " + name);
    }
    @FunctionalInterface private interface Action { void run() throws Exception; }
    private record Proof(Module module, ClassLoader loader) { }
}
