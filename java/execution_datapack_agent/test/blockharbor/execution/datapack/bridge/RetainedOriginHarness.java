package blockharbor.execution.datapack.bridge;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.util.Base64;
import java.util.List;
import java.util.Map;
import java.util.concurrent.TimeUnit;

/** Sealed authority and lifetime contracts, without a Minecraft/world claim. */
public final class RetainedOriginHarness {
    private static final String RUN = "a".repeat(32), PROFILE = "b".repeat(32), SNAPSHOT = "c".repeat(64);
    private static final byte[] ZIP_BYTES = "owned retained ZIP fixture".getBytes(StandardCharsets.US_ASCII);
    private static int checks;
    private RetainedOriginHarness() { }

    public static int run(Path root, Path artifact) throws Exception {
        Path own = Files.createDirectory(root.resolve("o"));
        Path instance = Files.createDirectory(own.resolve("source-instance"));
        Path inputs = own.resolve("execution-revisions").resolve(PROFILE + ".0." + RUN + "." + "d".repeat(16)).resolve("inputs");
        Path folder = Files.createDirectories(inputs.resolve("a"));
        Path agent = Files.copy(artifact, folder.resolve("datapack-route.jar"));
        Path config = folder.resolve("datapack-route.conf");
        Path producer = Files.createDirectories(inputs.resolve("m")).resolve("Paxi-1.21.1-NeoForge-5.1.3.jar");
        Path secure = Files.createDirectories(inputs.resolve("j/0001")).resolve("securejarhandler-3.0.8.jar");
        Path launcher = Files.createDirectories(inputs.resolve("j/0011")).resolve("modlauncher-11.0.5.jar");
        for (Path path : List.of(producer, secure, launcher)) Files.write(path, new byte[] {1});
        Path zip = Files.createDirectories(inputs.resolve("p")).resolve("0000.zip");
        Files.write(zip, ZIP_BYTES);
        String packSHA = DatapackBridge.sha256(ZIP_BYTES), agentSHA = DatapackBridge.sha256(Files.readAllBytes(agent));
        List<String> lines = List.of(DatapackDescriptor.FORMAT, "run=" + RUN, "profile=" + PROFILE, "slot=0",
                "snapshot=" + SNAPSHOT, "instance=" + encode(instance.toString()), "producer=" + encode(producer.toString()),
                "producer-sha256=" + DatapackDescriptor.PRODUCER_SHA, "secure=" + encode(secure.toString()),
                "modlauncher=" + encode(launcher.toString()), "count=1",
                "pack=" + encode("config/paxi/datapacks/selected.zip") + "|" + ZIP_BYTES.length + "|" + packSHA);
        byte[] raw = (String.join("\n", lines) + "\n").getBytes(StandardCharsets.US_ASCII);
        Files.write(config, raw);
        String configSHA = DatapackBridge.sha256(raw), option = "v1:" + encode(config.toString());
        DatapackDescriptor descriptor = DatapackDescriptor.read(option);
        reject(() -> DatapackBridge.retainedOrigin(RUN, PROFILE, 0, SNAPSHOT, inputs, zip, agentSHA, configSHA));
        try (GuardedRead pack = DatapackBridge.retainVerified(zip, packSHA, ZIP_BYTES.length);
             GuardedRead source = GuardedRead.open(producer)) {
            RetainedOrigins origins = RetainedOrigins.capture(descriptor, agent, option, List.of(source), Map.of(zip, pack));
            try {
                Map<String, Object> match = origins.lookup(RUN, PROFILE, 0, SNAPSHOT, inputs, zip, agentSHA, configSHA);
                check(match.equals(Map.of("ordinal", 0, "size", (long) ZIP_BYTES.length, "sha256", packSHA)));
                reject(match::clear);
                check(origins.lookup(RUN, PROFILE, 0, SNAPSHOT, inputs, null, agentSHA, configSHA).isEmpty());
                Path author = descriptor.packs().getFirst().source();
                check(!Files.exists(author));
                Path foreign = Files.copy(zip, own.resolve("0000.zip"));
                for (Path unknown : List.of(author, foreign, Path.of("0000.zip"), inputs.resolve("p/../p/0000.zip"))) {
                    check(origins.lookup(RUN, PROFILE, 0, SNAPSHOT, inputs, unknown, agentSHA, configSHA).isEmpty());
                }
                Files.createDirectories(author.getParent()); Files.writeString(author, "changed author bytes");
                check(origins.lookup(RUN, PROFILE, 0, SNAPSHOT, inputs, author, agentSHA, configSHA).isEmpty());
                Files.delete(author);
                check(origins.lookup(RUN, PROFILE, 0, SNAPSHOT, inputs, zip, agentSHA, configSHA).equals(match));
                reject(() -> origins.lookup("0".repeat(32), PROFILE, 0, SNAPSHOT, inputs, zip, agentSHA, configSHA));
                reject(() -> origins.lookup(RUN, "0".repeat(32), 0, SNAPSHOT, inputs, zip, agentSHA, configSHA));
                reject(() -> origins.lookup(RUN, PROFILE, 1, SNAPSHOT, inputs, zip, agentSHA, configSHA));
                reject(() -> origins.lookup(RUN, PROFILE, 0, "0".repeat(64), inputs, zip, agentSHA, configSHA));
                reject(() -> origins.lookup(RUN, PROFILE, 0, SNAPSHOT, own, zip, agentSHA, configSHA));
                reject(() -> origins.lookup(RUN, PROFILE, 0, SNAPSHOT, null, zip, agentSHA, configSHA));
                reject(() -> origins.lookup(RUN, PROFILE, 0, SNAPSHOT, inputs, zip, "0".repeat(64), configSHA));
                reject(() -> origins.lookup(RUN, PROFILE, 0, SNAPSHOT, inputs, zip, agentSHA, "0".repeat(64)));
                reject(() -> origins.lookup(RUN, PROFILE, 0, SNAPSHOT, inputs, null, agentSHA, "0".repeat(64)));
                if (GuardedRead.windowsProvider()) {
                    Path replacement = Files.write(own.resolve("replacement.bin"), new byte[] {2});
                    for (Path guarded : List.of(agent, config)) externalGuard(guarded, replacement);
                }
                check(Boolean.FALSE.equals(DatapackBridge.diagnostics().get("started")));
            } finally { origins.close(); }
            reject(() -> origins.lookup(RUN, PROFILE, 0, SNAPSHOT, inputs, zip, agentSHA, configSHA));
            reject(() -> origins.lookup(RUN, PROFILE, 0, SNAPSHOT, inputs, null, agentSHA, configSHA));
            Files.write(config, raw); Files.write(agent, Files.readAllBytes(artifact)); checks += 2;

            // A changed descriptor between the original parse and persistent
            // capture cannot lend its hash to the old route authority.
            Files.writeString(config, new String(raw, StandardCharsets.US_ASCII).replace(SNAPSHOT, "e".repeat(64)), StandardCharsets.US_ASCII);
            reject(() -> RetainedOrigins.capture(descriptor, agent, option, List.of(source), Map.of(zip, pack)));
            Files.write(config, raw); Files.write(agent, Files.readAllBytes(artifact)); checks += 2;
            reject(() -> RetainedOrigins.capture(descriptor, foreignAgent(own), option, List.of(source), Map.of(zip, pack)));
            reject(() -> RetainedOrigins.capture(descriptor, agent, option, List.of(source), Map.of()));
            Files.write(config, raw); Files.write(agent, Files.readAllBytes(artifact)); checks += 2;
            RetainedOrigins closedPack = RetainedOrigins.capture(descriptor, agent, option, List.of(source), Map.of(zip, pack));
            try {
                expire(pack);
                reject(() -> closedPack.lookup(RUN, PROFILE, 0, SNAPSHOT, inputs, zip, agentSHA, configSHA));
                reject(() -> closedPack.lookup(RUN, PROFILE, 0, SNAPSHOT, inputs, null, agentSHA, configSHA));
            } finally { closedPack.close(); }
        }
        try (GuardedRead pack = DatapackBridge.retainVerified(zip, packSHA, ZIP_BYTES.length);
             GuardedRead source = GuardedRead.open(producer)) {
            RetainedOrigins closedProducer = RetainedOrigins.capture(descriptor, agent, option, List.of(source), Map.of(zip, pack));
            try {
                expire(source);
                reject(() -> closedProducer.lookup(RUN, PROFILE, 0, SNAPSHOT, inputs, zip, agentSHA, configSHA));
                reject(() -> closedProducer.lookup(RUN, PROFILE, 0, SNAPSHOT, inputs, null, agentSHA, configSHA));
            } finally { closedProducer.close(); }
        }
        return checks;
    }

    private static Path foreignAgent(Path root) { return root.resolve("datapack-route.jar"); }
    /** Simulate the borrowed route guard expiring before the authority query. */
    private static void expire(GuardedRead guard) throws IOException { guard.close(); }

    private static void externalGuard(Path source, Path replacement) throws Exception {
        Path java = Path.of(System.getProperty("java.home"), "bin/java.exe");
        Process child = new ProcessBuilder(java.toString(), "-cp", System.getProperty("java.class.path"),
                RetainedOriginHarness.class.getName(), source.toString(), replacement.toString(),
                DatapackBridge.sha256(Files.readAllBytes(source))).redirectErrorStream(true).start();
        if (!child.waitFor(15, TimeUnit.SECONDS)) {
            child.destroyForcibly(); child.waitFor(5, TimeUnit.SECONDS);
            throw new AssertionError("Retained-origin guard probe timed out");
        }
        String output = new String(child.getInputStream().readAllBytes(), StandardCharsets.UTF_8).trim();
        check(child.exitValue() == 0 && output.equals("PASS: retained-origin authority read-only guard"));
    }

    public static void main(String[] args) throws Exception {
        Path source = Path.of(args[0]), replacement = Path.of(args[1]);
        check(DatapackBridge.sha256(Files.readAllBytes(source)).equals(args[2]));
        denied(() -> Files.writeString(source, "unexpected mutation"));
        denied(() -> Files.move(replacement, source, StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING));
        System.out.println("PASS: retained-origin authority read-only guard");
    }
    private static void denied(Operation operation) throws Exception {
        try { operation.run(); } catch (IOException expected) { return; }
        throw new AssertionError("Retained authority was writable or replaceable");
    }
    private static String encode(String text) { return Base64.getEncoder().encodeToString(text.getBytes(StandardCharsets.UTF_8)); }
    private static void check(boolean value) { if (!value) throw new AssertionError("Retained-origin contract failed"); checks++; }
    private static void reject(Operation operation) throws Exception {
        try { operation.run(); } catch (Exception expected) { checks++; return; }
        throw new AssertionError("Unqualified retained-origin authority accepted");
    }
    @FunctionalInterface private interface Operation { void run() throws Exception; }
}
