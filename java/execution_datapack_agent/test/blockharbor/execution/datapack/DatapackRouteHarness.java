package blockharbor.execution.datapack;

import blockharbor.execution.datapack.bridge.ClassPatcher;
import blockharbor.execution.datapack.bridge.DatapackBridge;
import blockharbor.execution.datapack.bridge.DatapackDescriptor;
import blockharbor.execution.datapack.bridge.OrderInput;
import blockharbor.execution.datapack.bridge.ReadGuardHarness;
import blockharbor.execution.datapack.bridge.RetainedOriginHarness;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Base64;
import java.util.List;
import java.util.concurrent.TimeUnit;
import java.util.zip.ZipFile;

/** Owned descriptor and guard contracts; genuine Minecraft proof is separate. */
public final class DatapackRouteHarness {
    private static final String RUN = "a".repeat(32), PROFILE = "b".repeat(32), SNAPSHOT = "c".repeat(64);
    private static final String RELATIVE = "config/paxi/datapacks/selected.zip";
    private static int checks;

    private DatapackRouteHarness() { }

    public static void main(String[] args) throws Exception {
        if (args.length == 1 && args[0].equals("--late")) {
            DatapackRouteAgent.agentmain("unused", null); throw new AssertionError("Late agent did not refuse");
        }
        if (args.length < 2 || args.length > 3) throw new AssertionError("Expected temporary root, owned JAR and optional pinned Paxi JAR");
        Path root = Path.of(args[0]).toRealPath(), artifact = Path.of(args[1]).toRealPath();
        selectedPaths();
        descriptorContracts(root);
        orderContracts(root);
        nativePaths(artifact);
        patcher(args.length == 3 ? Path.of(args[2]) : null);
        startupRefusals(artifact);
        reject(() -> DatapackBridge.route(new Object(), root), "Direct route call was accepted");
        reject(() -> DatapackBridge.routeOrder(root, new Object(), root.toFile()), "Direct order route call was accepted");
        check(Boolean.FALSE.equals(DatapackBridge.orderingDiagnostics().get("configured")), "Contract harness gained ordering authority");
        check(Boolean.FALSE.equals(DatapackBridge.diagnostics().get("started")), "Contract harness gained production authority");
        var guard = ReadGuardHarness.run(root);
        checks += guard.checks();
        checks += RetainedOriginHarness.run(root, artifact);
        System.out.println("PASS: " + checks + " owned datapack-agent contracts; nativeWindowsReadGuard="
                + guard.nativeWindowsReadGuard());
    }

    private static void selectedPaths() {
        for (String value : new String[] {RELATIVE, "config/paxi/datapacks/Блок пакет.zip", "config/paxi/datapacks/" + "😀".repeat(100) + ".zip"}) {
            check(DatapackDescriptor.selectedPath(value), "Valid selected path rejected");
        }
        for (String value : new String[] {null, "", "datapacks/a.zip", "saves/world/datapacks/a.zip", "config/paxi/resourcepacks/a.zip",
                "config/paxi/datapacks/a/b.zip", "config/paxi/datapacks/../a.zip", "config/paxi/datapacks/.a.zip",
                "config/paxi/datapacks/a.ZIP", "config/paxi/datapacks/CON.zip", "config/paxi/datapacks/com¹.zip",
                "config/paxi/datapacks/LPT9.zip", "config/paxi/datapacks/a:b.zip", "config/paxi/datapacks/a\\b.zip",
                "config/paxi/datapacks/a\n.zip", "config/paxi/datapacks/a.zip ", "config/paxi/datapacks/a.zip.",
                "config/paxi/datapacks/" + "x".repeat(177) + ".zip"}) {
            check(!DatapackDescriptor.selectedPath(value), "Unreviewed source path accepted");
        }
    }

    private record Fixture(Path config, Path inputs, Path instance, List<String> lines) {
        String option() { return "v1:" + encode(config.toString()); }
        String raw() { return String.join("\n", lines) + "\n"; }
    }

    private static Fixture fixture(Path root) throws Exception {
        Path instance = Files.createDirectory(root.resolve("source-instance"));
        Path inputs = root.resolve("execution-revisions").resolve(PROFILE + ".0." + RUN + "." + "d".repeat(16)).resolve("inputs");
        Path agent = Files.createDirectories(inputs.resolve("a"));
        Path producer = Files.createDirectories(inputs.resolve("m")).resolve("Paxi-1.21.1-NeoForge-5.1.3.jar");
        Path secure = Files.createDirectories(inputs.resolve("j/0001")).resolve("securejarhandler-3.0.8.jar");
        Path launcher = Files.createDirectories(inputs.resolve("j/0011")).resolve("modlauncher-11.0.5.jar");
        for (Path path : List.of(producer, secure, launcher)) Files.write(path, new byte[] {1});
        Files.createDirectory(inputs.resolve("p"));
        for (int i = 0; i < 32; i++) Files.write(inputs.resolve(String.format(java.util.Locale.ROOT, "p/%04d.zip", i)), new byte[] {1});
        List<String> lines = List.of(DatapackDescriptor.FORMAT, "run=" + RUN, "profile=" + PROFILE, "slot=0", "snapshot=" + SNAPSHOT,
                "instance=" + encode(instance.toString()), "producer=" + encode(producer.toString()),
                "producer-sha256=" + DatapackDescriptor.PRODUCER_SHA, "secure=" + encode(secure.toString()),
                "modlauncher=" + encode(launcher.toString()), "count=1", pack(RELATIVE, 1));
        Fixture fixture = new Fixture(agent.resolve("datapack-route.conf"), inputs, instance, lines);
        Files.writeString(fixture.config(), fixture.raw(), StandardCharsets.US_ASCII);
        return fixture;
    }

    private static void descriptorContracts(Path root) throws Exception {
        Fixture fixture = fixture(root);
        DatapackDescriptor descriptor = DatapackDescriptor.read(fixture.option());
        check(descriptor.runId().equals(RUN) && descriptor.profileId().equals(PROFILE) && descriptor.slot() == 0
                && descriptor.snapshotId().equals(SNAPSHOT), "Run binding was not preserved");
        check(descriptor.packs().size() == 1 && descriptor.packs().get(0).source().equals(fixture.instance().resolve(RELATIVE))
                && descriptor.packs().get(0).retained().equals(fixture.inputs().resolve("p/0000.zip")), "Selected path mapping changed");
        check(!Files.exists(descriptor.packs().get(0).source()), "Fixture unexpectedly read an original source");
        reject(() -> descriptor.packs().clear(), "Descriptor pack list is mutable");
        for (String option : new String[] {null, "", "config64/1:" + encode(fixture.config().toString()),
                "v1:%%%", "v1:" + encode("relative/path"), "v1:" + encode(fixture.config() + "\n"), "v1:/w=="}) {
            reject(() -> DatapackDescriptor.read(option), "Noncanonical descriptor argument accepted");
        }
        for (String raw : new String[] {fixture.raw().stripTrailing(), fixture.raw().replace("\n", "\r\n"),
                fixture.raw() + "extra=true\n", fixture.raw().replace(DatapackDescriptor.FORMAT, "Не ASCII"),
                fixture.raw() + "x".repeat(DatapackDescriptor.MAX_CONFIG)}) {
            rejectedRaw(fixture, raw);
        }
        Object[][] replacements = {
            {0, "BlockHarborExecutionDatapacks/2"}, {1, "run=" + "A".repeat(32)}, {1, "run=" + "e".repeat(32)},
            {2, "profile=" + "e".repeat(32)}, {3, "slot=00"}, {3, "slot=-1"}, {3, "slot=128"}, {3, "slot=1"},
            {4, "snapshot=" + "C".repeat(64)}, {4, "snapshot=" + "c".repeat(63)},
            {5, "instance=" + encode(fixture.inputs().toString())}, {6, "producer=" + encode(fixture.config().toString())},
            {7, "producer-sha256=" + "0".repeat(64)}, {8, "secure=" + encode(fixture.inputs().resolve("l/securejarhandler-3.0.8.jar").toString())},
            {9, fixture.lines().get(8).replace("secure=", "modlauncher=")}, {10, "count=0"}, {10, "count=01"}, {10, "count=33"},
            {10, "count=2"}, {11, pack("datapacks/a.zip", 1)}, {11, pack("config/paxi/datapacks/a/../b.zip", 1)},
            {11, pack(RELATIVE, 0)}, {11, pack(RELATIVE, DatapackDescriptor.MAX_FILE + 1)},
            {11, pack(RELATIVE, 1).replace("|1|", "|01|")}, {11, pack(RELATIVE, 1) + "|extra"},
            {11, "pack=" + encode(RELATIVE) + "|1|" + "A".repeat(64)}, {11, "pack=%%%|1|" + "a".repeat(64)}
        };
        for (Object[] replacement : replacements) {
            List<String> lines = new ArrayList<>(fixture.lines());
            lines.set((Integer) replacement[0], (String) replacement[1]);
            rejectedRaw(fixture, String.join("\n", lines) + "\n");
        }
        for (List<String> entries : List.of(
                List.of(pack(RELATIVE, 1), pack(RELATIVE, 1)),
                List.of(pack("config/paxi/datapacks/Z.zip", 1), pack("config/paxi/datapacks/z.zip", 1)),
                List.of(pack("config/paxi/datapacks/z.zip", 1), pack("config/paxi/datapacks/a.zip", 1)),
                List.of(pack("config/paxi/datapacks/é.zip", 1), pack("config/paxi/datapacks/é.zip", 1)))) {
            rejectedRaw(fixture, withPacks(fixture, entries));
        }
        List<String> tooLarge = new ArrayList<>();
        for (int i = 0; i < 5; i++) tooLarge.add(pack("config/paxi/datapacks/" + i + ".zip", DatapackDescriptor.MAX_FILE));
        rejectedRaw(fixture, withPacks(fixture, tooLarge));
        String unicode = withPacks(fixture, List.of(pack("config/paxi/datapacks/\uE000.zip", 1), pack("config/paxi/datapacks/😀.zip", 1)));
        Files.writeString(fixture.config(), unicode, StandardCharsets.US_ASCII);
        check(DatapackDescriptor.read(fixture.option()).packs().size() == 2, "Unicode sort did not match Python codepoint order");
        List<String> maximum = new ArrayList<>();
        for (int i = 0; i < 32; i++) maximum.add(pack("config/paxi/datapacks/" + String.format(java.util.Locale.ROOT, "%02d", i) + "😀".repeat(174) + ".zip", 1));
        String large = withPacks(fixture, maximum);
        check(large.length() > 32768 && large.length() < DatapackDescriptor.MAX_CONFIG, "Large descriptor did not exercise the bounded Unicode envelope");
        Files.writeString(fixture.config(), large, StandardCharsets.US_ASCII);
        check(DatapackDescriptor.read(fixture.option()).packs().size() == 32, "Maximum selected count rejected");
        Files.writeString(fixture.config(), fixture.raw(), StandardCharsets.US_ASCII);
    }

    private static String withPacks(Fixture fixture, List<String> entries) {
        List<String> lines = new ArrayList<>(fixture.lines().subList(0, 10));
        lines.add("count=" + entries.size()); lines.addAll(entries);
        return String.join("\n", lines) + "\n";
    }

    private static void orderContracts(Path root) throws Exception {
        Fixture fixture = fixture(Files.createDirectory(root.resolve("ordering-contracts")));
        byte[] raw = "{\r\n\t\"loadOrder\": [\"selected.zip\"]\r\n}\r\n".getBytes(StandardCharsets.UTF_8);
        Path retained = fixture.inputs().resolve(DatapackDescriptor.ORDER_RETAINED);
        Files.createDirectories(retained.getParent()); Files.write(retained, raw);
        String row = "order=" + raw.length + "|" + DatapackBridge.sha256(raw);
        String config = fixture.raw().replace(DatapackDescriptor.FORMAT, DatapackDescriptor.ORDER_FORMAT) + row + "\n";
        String option = "v2:" + encode(fixture.config().toString());
        Files.writeString(fixture.config(), config, StandardCharsets.US_ASCII);
        DatapackDescriptor descriptor = DatapackDescriptor.read(option);
        check(descriptor.order() != null && descriptor.order().retained().equals(retained)
                && descriptor.order().source().equals(fixture.instance().resolve(DatapackDescriptor.ORDER_SOURCE))
                && descriptor.order().size() == raw.length && descriptor.order().sha256().equals(DatapackBridge.sha256(raw)),
                "Optional ordering authority lost its fixed source/retained binding");
        check(!Files.exists(descriptor.order().source()), "Ordering descriptor inspected the original input");
        check(OrderInput.names(raw, descriptor.packs()).equals(List.of("selected.zip")), "CRLF ordering JSON changed meaning");
        check(OrderInput.names("{\"loadOrder\":[]}".getBytes(StandardCharsets.UTF_8), descriptor.packs()).isEmpty(),
                "An explicit empty ordering input was rejected");
        check(OrderInput.names(" { \"load\\u004frder\" : [\"selec\\u0074ed.zip\"] } \n".getBytes(StandardCharsets.UTF_8),
                descriptor.packs()).equals(List.of("selected.zip")), "Standard JSON string escapes were rejected");
        reject(() -> OrderInput.names(raw, descriptor.packs()).clear(), "Qualified order list is mutable");
        reject(() -> DatapackDescriptor.read(fixture.option()), "Version-one argument accepted version-two descriptor");
        Files.writeString(fixture.config(), fixture.raw(), StandardCharsets.US_ASCII);
        check(DatapackDescriptor.read(fixture.option()).order() == null, "Legacy descriptor gained an ordering authority");
        reject(() -> DatapackDescriptor.read(option), "Version-two argument accepted legacy descriptor");
        for (String value : new String[] {
                config.replace(row + "\n", ""), config + row + "\n", config.replace(row, "order=0|" + "a".repeat(64)),
                config.replace(row, "order=01|" + "a".repeat(64)), config.replace(row, "order=65537|" + "a".repeat(64)),
                config.replace(row, "order=1|" + "A".repeat(64)), config.replace(row, row + "|o/foreign.json"),
                config.replace(row, "order=1|short"), config.replace("\n", "\r\n")}) {
            Files.writeString(fixture.config(), value, StandardCharsets.US_ASCII);
            reject(() -> DatapackDescriptor.read(option), "Invalid ordering descriptor accepted");
        }
        Files.writeString(fixture.config(), config, StandardCharsets.US_ASCII);
        Files.delete(retained);
        reject(() -> DatapackDescriptor.read(option), "Missing private ordering input accepted");
        Files.write(retained, raw);
        for (String value : new String[] {
                "", "[]", "{}", "null", "{\"loadOrder\":null}", "{\"loadOrder\":true}", "{\"loadOrder\":1}",
                "{\"loadOrder\":\"selected.zip\"}", "{\"loadOrder\":[null]}", "{\"loadOrder\":[{}]}",
                "{\"loadOrder\":[\"selected.zip\"],\"extra\":true}", "{\"loadOrder\":[],\"loadOrder\":[]}",
                "{\"loadOrder\":[\"selected.zip\",\"selected.zip\"]}",
                "{\"loadOrder\":[\"selected.zip\",\"selec\\u0074ed.zip\"]}",
                "{\"loadOrder\":[\"unknown.zip\"]}", "{\"loadOrder\":[\"SELECTED.zip\"]}",
                "{\"loadOrder\":[\"config/paxi/datapacks/selected.zip\"]}",
                "{\"loadOrder\":[\"..\\/selected.zip\"]}", "{\"loadOrder\":[\"C:\\\\selected.zip\"]}",
                "{\"loadOrder\":[\"selected.zip\",]}", "{\"loadOrder\":[],}", "{\"loadOrder\":[]}{}",
                "{\"loadOrder\":[]} trailing", "{/*comment*/\"loadOrder\":[]}", "{\"loadOrder\":[]}//comment",
                "\uFEFF{\"loadOrder\":[]}", "{\"loadOrder\":[\"\\uD800.zip\"]}", "{\"loadOrder\":[\"\\uDC00.zip\"]}",
                "{\"loadOrder\":[\"\\uZZZZ\"]}", "{\"loadOrder\":[\"\\x61.zip\"]}",
                "{\"loadOrder\":[\"selected\n.zip\"]}", "{\"loadOrder\":[\"unterminated]}",
                "{\"loadOrder\":[\"" + "x".repeat(1025) + "\"]}", " ".repeat(DatapackDescriptor.MAX_ORDER + 1)}) {
            reject(() -> OrderInput.names(value.getBytes(StandardCharsets.UTF_8), descriptor.packs()), "Unqualified ordering JSON accepted");
        }
        reject(() -> OrderInput.names(new byte[] {(byte) 0xC3, 0x28}, descriptor.packs()), "Malformed UTF-8 ordering accepted");
        var emoji = new DatapackDescriptor.Pack("config/paxi/datapacks/😀.zip", fixture.instance().resolve("😀.zip"),
                fixture.inputs().resolve("p/0000.zip"), 1, "a".repeat(64));
        check(OrderInput.names("{\"loadOrder\":[\"\\uD83D\\uDE00.zip\"]}".getBytes(StandardCharsets.UTF_8), List.of(emoji))
                .equals(List.of("😀.zip")), "Valid JSON surrogate pair changed its selected basename");
        var second = new DatapackDescriptor.Pack("config/paxi/datapacks/second.zip", fixture.instance().resolve("second.zip"),
                fixture.inputs().resolve("p/0001.zip"), 1, "b".repeat(64));
        var packs = List.of(descriptor.packs().get(0), second);
        check(OrderInput.names(raw, packs).equals(List.of("selected.zip")), "Selected subset ordering was rejected");
        check(OrderInput.names("{\"loadOrder\":[\"second.zip\",\"selected.zip\"]}".getBytes(StandardCharsets.UTF_8), packs)
                .equals(List.of("second.zip", "selected.zip")), "Author ordering was sorted or rewritten");
    }

    private static void rejectedRaw(Fixture fixture, String raw) throws Exception {
        Files.write(fixture.config(), raw.getBytes(StandardCharsets.UTF_8));
        reject(() -> DatapackDescriptor.read(fixture.option()), "Invalid descriptor accepted");
        Files.writeString(fixture.config(), fixture.raw(), StandardCharsets.US_ASCII);
    }

    private static String pack(String relative, long size) throws Exception {
        return "pack=" + encode(relative) + "|" + size + "|" + DatapackBridge.sha256(new byte[] {1});
    }

    private static void nativePaths(Path artifact) throws Exception {
        String options = "v1:ZGVzY3JpcHRvcg==", exact = "-javaagent:" + artifact + "=" + options;
        check(DatapackRouteAgent.nativeJar(artifact, options, List.of(), false).equals(artifact), "Portable agent origin changed");
        if (artifact.toString().chars().allMatch(c -> c >= 32 && c < 127)) {
            check(DatapackRouteAgent.nativeJar(artifact, options, List.of(exact), true).equals(artifact), "Exact native path rejected");
            reject(() -> DatapackRouteAgent.nativeJar(artifact, options, List.of(exact, exact), true), "Duplicate native agent accepted");
        }
        reject(() -> DatapackRouteAgent.nativeJar(artifact, options, List.of(), true), "Missing native agent accepted");
        reject(() -> DatapackRouteAgent.nativeJar(artifact, options, List.of(exact + "other"), true), "Wrong native options accepted");
        reject(() -> DatapackRouteAgent.nativeJar(artifact, options, List.of("-javaagent:relative.jar=" + options), true), "Relative native agent accepted");
        String ordered = "v2:ZGVzY3JpcHRvcg==", orderedArgument = "-javaagent:" + artifact + "=" + ordered;
        check(DatapackRouteAgent.nativeJar(artifact, ordered, List.of(), false).equals(artifact), "Portable ordered-agent origin changed");
        if (artifact.toString().chars().allMatch(c -> c >= 32 && c < 127)) {
            check(DatapackRouteAgent.nativeJar(artifact, ordered, List.of(orderedArgument), true).equals(artifact),
                    "Version-two native argument rejected");
            reject(() -> DatapackRouteAgent.nativeJar(artifact, ordered, List.of(exact), true),
                    "Legacy native argument impersonated version-two startup");
        }
    }

    private static void patcher(Path paxi) throws Exception {
        reject(() -> ClassPatcher.rewrite(null), "Null class accepted");
        reject(() -> ClassPatcher.rewrite(new byte[ClassPatcher.SIZE]), "Wrong class accepted");
        reject(() -> ClassPatcher.rewrite(new byte[] {(byte) 0xca, (byte) 0xfe, (byte) 0xba, (byte) 0xbe}), "Short class accepted");
        reject(() -> ClassPatcher.rewrite(null, true), "Null ordering class accepted");
        reject(() -> ClassPatcher.rewrite(new byte[ClassPatcher.SIZE], true), "Wrong ordering class accepted");
        if (paxi != null) {
            byte[] raw;
            try (ZipFile archive = new ZipFile(paxi.toFile()); var input = archive.getInputStream(archive.getEntry(ClassPatcher.TARGET + ".class"))) {
                raw = input.readNBytes(ClassPatcher.SIZE + 1);
            }
            byte[] rewritten = ClassPatcher.rewrite(raw);
            check(rewritten.length > raw.length && !Arrays.equals(raw, rewritten), "Genuine Paxi factory was not rewritten");
            byte[] ordered = ClassPatcher.rewrite(raw, true);
            check(ordered.length > rewritten.length && !Arrays.equals(ordered, rewritten), "Genuine Paxi ordering constructor was not rewritten");
            reject(() -> ClassPatcher.rewrite(ordered, true), "Double ordering patch accepted");
            reject(() -> ClassPatcher.rewrite(rewritten), "Double patch accepted");
            raw[raw.length - 1] ^= 1;
            reject(() -> ClassPatcher.rewrite(raw), "Changed producer bytes accepted");
        }
    }

    private static void startupRefusals(Path artifact) throws Exception {
        Path java = Path.of(System.getProperty("java.home"), "bin", System.getProperty("os.name", "").startsWith("Windows") ? "java.exe" : "java");
        refused(new ProcessBuilder(java.toString(), "-javaagent:" + artifact + "=v1:invalid", "-version"));
        refused(new ProcessBuilder(java.toString(), "-javaagent:" + artifact + "=v2:invalid", "-version"));
        refused(new ProcessBuilder(java.toString(), "-cp", System.getProperty("java.class.path"), DatapackRouteHarness.class.getName(), "--late"));
    }

    private static void refused(ProcessBuilder builder) throws Exception {
        Process child = builder.redirectErrorStream(true).start();
        if (!child.waitFor(15, TimeUnit.SECONDS)) {
            child.destroyForcibly(); child.waitFor(5, TimeUnit.SECONDS); throw new AssertionError("Agent refusal timed out");
        }
        String output = new String(child.getInputStream().readAllBytes(), StandardCharsets.UTF_8);
        check(child.exitValue() == 88 && output.contains("BlockHarbor datapack route refused"), "Activated agent failed open: " + output);
    }

    private static String encode(String text) { return Base64.getEncoder().encodeToString(text.getBytes(StandardCharsets.UTF_8)); }
    private static void check(boolean value, String message) { if (!value) throw new AssertionError(message); checks++; }
    private static void reject(Operation operation, String message) throws Exception {
        try { operation.run(); } catch (Exception expected) { checks++; return; }
        throw new AssertionError(message);
    }
    @FunctionalInterface private interface Operation { void run() throws Exception; }
}
