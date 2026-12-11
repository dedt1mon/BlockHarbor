package blockharbor.execution.world;

import blockharbor.execution.world.bridge.ClassPatcher;
import blockharbor.execution.world.bridge.EffectiveResourceHarness;
import blockharbor.execution.world.bridge.ReadGuardHarness;
import blockharbor.execution.world.bridge.DefinitionPinHarness;
import blockharbor.execution.world.bridge.ReportWriter;
import blockharbor.execution.world.bridge.ResourceState;
import blockharbor.execution.world.bridge.SelectedInputs;
import blockharbor.execution.world.bridge.ServerConfigState;
import blockharbor.execution.world.bridge.InputOriginHarness;
import blockharbor.execution.world.bridge.WorldBridge;
import blockharbor.execution.world.bridge.WorldDescriptor;
import blockharbor.execution.world.bridge.WorldState;
import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.lang.instrument.Instrumentation;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.Arrays;
import java.util.ArrayList;
import java.util.Base64;
import java.util.HexFormat;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.atomic.AtomicInteger;

/** Owned state and synthetic classfile contracts, not Minecraft implementation stubs or a game launch. */
public final class WorldObserverHarness {
    private static final String EVENTS = "net/neoforged/neoforge/client/event/";
    private static final String PLAYER = "(Lnet/minecraft/client/multiplayer/MultiPlayerGameMode;"
            + "Lnet/minecraft/client/player/LocalPlayer;Lnet/minecraft/network/Connection;)V";
    private static int checks;

    private WorldObserverHarness() { }

    public static void main(String[] args) throws Exception {
        if (args.length != 2) throw new AssertionError("Expected a temporary root and the bundled owned JAR");
        Path root = Path.of(args[0]).toRealPath(), artifact = Path.of(args[1]).toRealPath();
        stateContracts();
        checks += ResourceContractHarness.run();
        checks += ServerConfigHarness.run();
        checks += EffectiveResourceHarness.run(root);
        checks += DefinitionPinHarness.run();
        patcherContracts();
        nativePathContracts(root, artifact);
        descriptorContracts(root);
        writerContracts(root);
        deferredPublicationContracts(root);
        resourceWriterContracts(root);
        inputWriterContracts(root);
        serverDescriptorContracts(root);
        serverWriterContracts(root);
        checks += InputOriginHarness.run(root, WorldDescriptor.read(descriptor(root.resolve("input-authority-shape")).option()));
        transformerBoundaryContracts(root);
        var guard = ReadGuardHarness.run(root);
        checks += guard.checks();
        System.out.println("PASS: " + checks + " owned world-observer contracts; nativeWindowsReadGuard="
                + guard.nativeWindowsReadGuard());
    }

    private static void deferredPublicationContracts(Path root) throws Exception {
        DescriptorFixture fixture = descriptor(root.resolve("deferred-status-writer"));
        WorldDescriptor descriptor = WorldDescriptor.read(fixture.option());
        var constructor = WorldBridge.class.getDeclaredConstructor(WorldDescriptor.class, Instrumentation.class, List.class);
        constructor.setAccessible(true);
        WorldBridge bridge = constructor.newInstance(descriptor, null, List.of());
        var field = WorldBridge.class.getDeclaredField("writer"); field.setAccessible(true);
        ReportWriter writer = (ReportWriter) field.get(bridge);
        var publish = WorldBridge.class.getDeclaredMethod("publishObservation", WorldState.Snapshot.class, long.class, boolean.class);
        publish.setAccessible(true);
        long now = 1_000_000_000L;
        publish.invoke(bridge, null, now, true);
        check(writer.sequence() == 0 && !Files.exists(descriptor.report()), "deferred initial heartbeat published a state");
        WorldState.Snapshot menu = new WorldState.Snapshot("menu", null);
        publish.invoke(bridge, menu, now, true);
        check(writer.sequence() == 1, "ready heartbeat did not publish");
        byte[] before = Files.readAllBytes(descriptor.report());
        var identity = Files.getLastModifiedTime(descriptor.report());
        publish.invoke(bridge, null, now + 5 * ReportWriter.HEARTBEAT_NANOS, false);
        publish.invoke(bridge, null, now + 6 * ReportWriter.HEARTBEAT_NANOS, true);
        check(writer.sequence() == 1 && Arrays.equals(before, Files.readAllBytes(descriptor.report()))
                && identity.equals(Files.getLastModifiedTime(descriptor.report())), "deferred heartbeat refreshed file or sequence");
        reject(() -> writer.publish(null, now, true), "null became a valid public world state");
        reject(() -> publish.invoke(bridge, new WorldState.Snapshot("invalid", null), now, true), "defer helper bypassed report validation");
        check(writer.sequence() == 1, "invalid public state refreshed a deferred heartbeat");
        publish.invoke(bridge, menu, now + 7 * ReportWriter.HEARTBEAT_NANOS, false);
        check(writer.sequence() == 2 && !Arrays.equals(before, Files.readAllBytes(descriptor.report())),
                "new verified heartbeat failed to resume after a polling gap");
    }

    private static void stateContracts() throws Exception {
        AtomicInteger generated = new AtomicInteger();
        WorldState observer = new WorldState(() -> String.format(Locale.ROOT, "%032x", generated.incrementAndGet()));
        Object connection = new Object(), server = new Object(), level = new Object();
        WorldState.View actual = view(connection, server, level);
        expect(observer, "unavailable", null);
        observer.observe(menu()); expect(observer, "menu", null);
        observer.observe(new WorldState.View(false, null, null, null, null, null, null, null, false, false));
        expect(observer, "unavailable", null);
        observer.observe(actual); expect(observer, "unavailable", null);
        check(generated.get() == 0, "An observed player without a validated login gained a session");
        observer.login(connection); observer.observe(actual);
        String first = identifier(1);
        expect(observer, "open", first);

        // Dimension travel and player respawn can replace level/player/listener
        // objects. The connection and integrated server own the world session.
        observer.observe(view(connection, server, new Object())); expect(observer, "open", first);
        observer.observe(view(connection, server, level)); expect(observer, "open", first);
        WorldState.View[] ambiguous = {
            new WorldState.View(true, actual.level(), actual.player(), actual.playerLevel(), actual.listener(),
                    actual.playerListener(), connection, server, true, true),
            new WorldState.View(false, null, actual.player(), null, actual.listener(), actual.playerListener(), connection, server, true, true),
            new WorldState.View(false, level, null, level, actual.listener(), actual.playerListener(), connection, server, true, true),
            new WorldState.View(false, level, actual.player(), new Object(), actual.listener(), actual.playerListener(), connection, server, true, true),
            new WorldState.View(false, level, actual.player(), level, null, null, connection, server, true, true),
            new WorldState.View(false, level, actual.player(), level, actual.listener(), new Object(), connection, server, true, true),
            new WorldState.View(false, level, actual.player(), level, actual.listener(), actual.playerListener(), null, server, true, true),
            new WorldState.View(false, level, actual.player(), level, actual.listener(), actual.playerListener(), connection, null, true, true),
            new WorldState.View(false, level, actual.player(), level, actual.listener(), actual.playerListener(), connection, server, false, true),
            new WorldState.View(false, level, actual.player(), level, actual.listener(), actual.playerListener(), connection, server, true, false),
            view(new Object(), server, level),
        };
        for (WorldState.View invalid : ambiguous) {
            observer.observe(invalid); expect(observer, "unavailable", null);
            observer.observe(actual); expect(observer, "open", first);
        }
        check(generated.get() == 1, "Transient ambiguity or respawn changed the world session");
        observer.unavailable(); expect(observer, "unavailable", null);
        observer.observe(actual); expect(observer, "open", first);
        observer.login(connection); expect(observer, "unavailable", null);
        observer.observe(actual); expect(observer, "open", first);

        observer.logout(); expect(observer, "closed", null);
        observer.observe(actual); expect(observer, "unavailable", null);
        check(generated.get() == 1, "A stale connection reopened after logout");
        observer.observe(menu()); expect(observer, "closed", null);
        observer.login(connection); observer.observe(actual); expect(observer, "open", identifier(2));
        Object nextConnection = new Object();
        observer.login(nextConnection); observer.observe(view(nextConnection, server, level));
        expect(observer, "open", identifier(3));
        Object nextServer = new Object();
        observer.observe(view(nextConnection, nextServer, level)); expect(observer, "open", identifier(4));
        observer.observe(view(nextConnection, nextServer, new Object())); expect(observer, "open", identifier(4));
        observer.logout(); observer.login(null);
        observer.observe(view(nextConnection, nextServer, level)); expect(observer, "unavailable", null);

        WorldState unused = new WorldState();
        unused.logout(); expect(unused, "unavailable", null);
        unused.observe(menu()); expect(unused, "menu", null);
        unused.login(connection); unused.observe(actual);
        String randomFirst = unused.snapshot().worldSessionId();
        check(randomFirst != null && randomFirst.matches("[a-f0-9]{32}"), "Production session format is not opaque hex32");
        unused.logout(); unused.login(connection); unused.observe(actual);
        check(!randomFirst.equals(unused.snapshot().worldSessionId()), "Production reopen reused a session identifier");
        for (String invalid : new String[] {null, "short", "A".repeat(32), "a".repeat(31), "a".repeat(33)}) {
            WorldState bad = new WorldState(() -> invalid);
            bad.login(connection);
            reject(() -> bad.observe(actual), "Invalid generated session identifier");
            expect(bad, "unavailable", null);
        }
    }

    private static WorldState.View menu() {
        return new WorldState.View(true, null, null, null, null, null, null, null, false, false);
    }

    private static WorldState.View view(Object connection, Object server, Object level) {
        Object player = new Object(), listener = new Object();
        return new WorldState.View(false, level, player, level, listener, listener, connection, server, true, true);
    }

    private static void expect(WorldState observer, String state, String session) {
        WorldState.Snapshot value = observer.snapshot();
        check(state.equals(value.state()), "Unexpected world state: " + value.state() + ", wanted " + state);
        check(java.util.Objects.equals(session, value.worldSessionId()), "World session identity changed or leaked");
    }

    private static String identifier(int value) { return String.format(Locale.ROOT, "%032x", value); }

    private static void nativePathContracts(Path root, Path artifact) throws Exception {
        Path source = root.resolve("owned-world-observer.jar");
        Files.copy(artifact, source);
        String option = "config64/1:YWJj", argument = "-javaagent:" + source + "=" + option;
        check(WorldObservationAgent.nativeJar(source, option, List.of(argument), true).equals(source), "ASCII native argv path rejected");
        check(WorldObservationAgent.nativeJar(source, "unused", List.of(), false).equals(source), "Non-Windows native path changed");
        reject(() -> WorldObservationAgent.nativeJar(source, "wrong", List.of(argument), true), "Wrong native option");
        reject(() -> WorldObservationAgent.nativeJar(source, option, List.of(argument, argument), true), "Ambiguous native arguments");
        reject(() -> WorldObservationAgent.nativeJar(source, option, List.of(), true), "Missing native argument");
        reject(() -> WorldObservationAgent.nativeJar(source, option, List.of("-javaagent:relative.jar=" + option), true), "Relative native argument");
        reject(() -> WorldObservationAgent.nativeJar(source, option, List.of("-javaagent:" + source + "\n=" + option), true), "Control byte in native argument");
        Path different = root.resolve("another-owned.jar");
        Files.copy(source, different);
        reject(() -> WorldObservationAgent.nativeJar(source, option, List.of("-javaagent:" + different + "=" + option), true), "Foreign native source");
        Path unicode = root.resolve("наблюдатель 😀.jar");
        Files.copy(source, unicode);
        reject(() -> WorldObservationAgent.nativeJar(unicode, option, List.of("-javaagent:" + unicode + "=" + option), true), "Unicode native spelling without an ASCII alias");
    }

    private static void descriptorContracts(Path root) throws Exception {
        DescriptorFixture fixture = descriptor(root.resolve("мир 😀"));
        DescriptorFixture adjacent = descriptor(root.resolve("мир 😀x"));
        WorldDescriptor value = WorldDescriptor.read(fixture.option());
        check(value.file().equals(fixture.file()), "Descriptor file identity changed");
        check(value.runId().equals("a".repeat(32)) && value.profileId().equals("b".repeat(32))
                && value.slot() == 0 && value.snapshotId().equals("c".repeat(64)), "Descriptor launch binding changed");
        check(value.nonce().equals("d".repeat(64)) && value.report().equals(fixture.report()), "Descriptor nonce/report binding changed");
        check(value.clientSearchOrder().equals(List.of(value.client(), value.clientExtra(), value.clientSrg())), "Minecraft union search order changed");
        check(WorldDescriptor.read(adjacent.option()).file().equals(adjacent.file()), "Adjacent UTF-8 descriptor path rejected");
        check(fixture.option().chars().allMatch(character -> character < 128), "Descriptor option is not ASCII");
        check(!Files.exists(fixture.report()), "Reading a descriptor wrote a world report");
        String padded = fixture.option().endsWith("=") ? fixture.option() : adjacent.option();
        check(padded.endsWith("="), "Canonical Base64 padding case is missing");
        reject(() -> WorldDescriptor.read(padded.replace("=", "")), "Non-canonical Base64 padding");
        for (String option : new String[] {null, "", fixture.file().toString(), "config64/2:" + encode(fixture.file()),
                "config64/1:", "config64/1:?", fixture.option() + "=", fixture.option() + "\n",
                "config64/1:" + "A".repeat(WorldDescriptor.MAX_CONFIG),
                "config64/1:" + Base64.getEncoder().encodeToString(new byte[] {(byte) 0xc3, 0x28}),
                "config64/1:" + Base64.getEncoder().encodeToString("relative".getBytes(StandardCharsets.UTF_8))}) {
            reject(() -> WorldDescriptor.read(option), "Invalid descriptor option");
        }
        String original = fixture.text();
        String[] invalid = {
            original + "unknown=value\n", original + "run=" + "a".repeat(32) + "\n", original + "\n",
            original.substring(0, original.length() - 1), original.replace("\n", "\r\n"),
            original.replace("BlockHarborExecutionWorld/1", "BlockHarborExecutionWorld/3"),
            original.replace("run=" + "a".repeat(32), "run=" + "A".repeat(32)),
            original.replace("profile=" + "b".repeat(32), "profile=" + "b".repeat(31)),
            original.replace("slot=0", "slot=00"), original.replace("slot=0", "slot=-1"),
            original.replace("slot=0", "slot=128"), original.replace("slot=0", "slot=true"),
            original.replace("snapshot=" + "c".repeat(64), "snapshot=" + "c".repeat(63)),
            original.replace("nonce=" + "d".repeat(64), "nonce=" + "D".repeat(64)),
            original.replace("producerSHA=" + WorldDescriptor.PRODUCER_SHA, "producerSHA=" + "0".repeat(64)),
            original.replace("clientSHA=" + value.clientSHA(), "clientSHA=not-a-hash"),
            original.replace("clientSrgSHA=" + value.clientSrgSHA(), "clientSrgSHA=" + "F".repeat(64)),
            original.replace("clientExtraSHA=" + value.clientExtraSHA(), "clientExtraSHA=" + "f".repeat(63)),
            original.replace("report=" + encode(fixture.report()), "report=" + encode(root.resolve("outside.json"))),
            original.replace("client=" + encode(value.client()), "client=" + encode(root.resolve(value.client().getFileName()))),
            original.replace("producer=" + encode(value.producer()), "producer=" + encode(value.producer().resolveSibling("wrong.jar"))),
            original.replace("nonce=" + "d".repeat(64), "nonce=личное-имя"),
            original.replace("slot=0", "slot=0\0"), "x".repeat(WorldDescriptor.MAX_CONFIG + 1),
        };
        for (String text : invalid) {
            Files.writeString(fixture.file(), text, StandardCharsets.UTF_8);
            reject(() -> WorldDescriptor.read(fixture.option()), "Malformed or escaped descriptor field");
        }
        Files.writeString(fixture.file(), original, StandardCharsets.US_ASCII);
        Path foreign = root.resolve("world-observer.conf");
        Files.copy(fixture.file(), foreign);
        reject(() -> WorldDescriptor.read("config64/1:" + encode(foreign)), "Descriptor outside private inputs/a");
        Files.writeString(fixture.report(), "unknown existing report", StandardCharsets.US_ASCII);
        reject(() -> WorldDescriptor.read(fixture.option()), "Existing report must not be adopted");
        check(Files.readString(fixture.report()).equals("unknown existing report"), "Unknown report was altered");
        Files.delete(fixture.report());
        check(WorldDescriptor.read(fixture.option()).nonce().equals(value.nonce()), "Restored descriptor did not validate");
        check(value.protocolVersion() == 1, "Legacy descriptor version changed");
        Files.writeString(fixture.file(), original.replace("BlockHarborExecutionWorld/1", "BlockHarborExecutionWorld/2"), StandardCharsets.US_ASCII);
        check(WorldDescriptor.read(fixture.option()).protocolVersion() == 2, "Explicit semantic /2 with existing encoding was rejected");
        String third = original.replace("BlockHarborExecutionWorld/1", "BlockHarborExecutionWorld/3")
                + "datapackAgentSHA=none\ndatapackConfigSHA=none\n";
        Files.writeString(fixture.file(), third, StandardCharsets.US_ASCII);
        WorldDescriptor version3 = WorldDescriptor.read(fixture.option());
        check(version3.protocolVersion() == 3 && version3.datapackAgentSHA() == null && version3.datapackConfigSHA() == null,
                "Optional absent /3 datapack authority rejected");
        String bound = third.replace("datapackAgentSHA=none", "datapackAgentSHA=" + "e".repeat(64))
                .replace("datapackConfigSHA=none", "datapackConfigSHA=" + "f".repeat(64));
        Files.writeString(fixture.file(), bound, StandardCharsets.US_ASCII);
        WorldDescriptor paired = WorldDescriptor.read(fixture.option());
        check(paired.datapackAgentSHA().equals("e".repeat(64)) && paired.datapackConfigSHA().equals("f".repeat(64)),
                "Exact paired /3 hashes were not retained");
        check(paired.datapackAgent().equals(paired.inputs().resolve("a/datapack-route.jar"))
                && paired.datapackConfig().equals(paired.inputs().resolve("a/datapack-route.conf")),
                "Optional datapack authority allowed an external path");
        for (String text : List.of(bound.replace("/3\n", "/2\n"), bound.replace("/3\n", "/1\n"),
                bound.replace("/3\n", "/4\n"), third.replace("datapackAgentSHA=none", "datapackAgentSHA=" + "e".repeat(64)),
                third.replace("datapackConfigSHA=none", "datapackConfigSHA=" + "f".repeat(64)),
                bound.replace("datapackAgentSHA=" + "e".repeat(64), "datapackAgentSHA=" + "E".repeat(64)),
                bound.replace("datapackConfigSHA=" + "f".repeat(64), "datapackConfigSHA=" + "f".repeat(63)),
                third.replace("datapackAgentSHA=none", "datapackAgentSHA=null"),
                third.replace("datapackAgentSHA=none\ndatapackConfigSHA=none", "datapackConfigSHA=none\ndatapackAgentSHA=none"),
                third + "\n", third.substring(0, third.length() - 1), third + "extra=none\n")) {
            Files.writeString(fixture.file(), text, StandardCharsets.US_ASCII);
            reject(() -> WorldDescriptor.read(fixture.option()), "Malformed or unpaired /3 authority was accepted");
        }
        Files.writeString(fixture.file(), third, StandardCharsets.US_ASCII);
    }

    private static DescriptorFixture descriptor(Path lease) throws Exception {
        Path file = lease.resolve("inputs/a/world-observer.conf"), libraries = lease.resolve("inputs/l");
        Files.createDirectories(file.getParent());
        Files.createDirectories(libraries);
        Path producer = libraries.resolve("net/neoforged/neoforge/21.1.267/neoforge-21.1.267-universal.jar");
        Path client = libraries.resolve("net/neoforged/neoforge/21.1.267/neoforge-21.1.267-client.jar");
        Path srg = libraries.resolve("net/minecraft/client/1.21.1-20240808.144430/client-1.21.1-20240808.144430-srg.jar");
        Path extra = libraries.resolve("net/minecraft/client/1.21.1-20240808.144430/client-1.21.1-20240808.144430-extra.jar");
        for (Path path : List.of(producer, client, srg, extra)) {
            Files.createDirectories(path.getParent());
            Files.writeString(path, "owned non-executable descriptor fixture " + path.getFileName(), StandardCharsets.US_ASCII);
        }
        Path report = lease.resolve("world-observation.json");
        String text = "BlockHarborExecutionWorld/1\nrun=" + "a".repeat(32) + "\nprofile=" + "b".repeat(32)
                + "\nslot=0\nsnapshot=" + "c".repeat(64) + "\nnonce=" + "d".repeat(64)
                + "\nproducer=" + encode(producer) + "\nproducerSHA=" + WorldDescriptor.PRODUCER_SHA
                + "\nclient=" + encode(client) + "\nclientSHA=" + hash(client)
                + "\nclientSrg=" + encode(srg) + "\nclientSrgSHA=" + hash(srg)
                + "\nclientExtra=" + encode(extra) + "\nclientExtraSHA=" + hash(extra)
                + "\nreport=" + encode(report) + "\n";
        Files.writeString(file, text, StandardCharsets.US_ASCII);
        return new DescriptorFixture(file, report, "config64/1:" + encode(file), text);
    }

    private static DescriptorFixture serverDescriptor(Path lease) throws Exception {
        DescriptorFixture original = descriptor(lease);
        Path fml = lease.resolve("inputs/j/0042/loader-4.0.45.jar");
        Files.createDirectories(fml.getParent());
        Files.writeString(fml, "owned non-executable FML descriptor fixture", StandardCharsets.US_ASCII);
        String text = original.text().replace("BlockHarborExecutionWorld/1", "BlockHarborExecutionWorld/4")
                + "datapackAgentSHA=none\ndatapackConfigSHA=none\nfml=" + encode(fml)
                + "\nfmlSHA=" + WorldDescriptor.FML_SHA + "\n";
        Files.writeString(original.file(), text, StandardCharsets.US_ASCII);
        return new DescriptorFixture(original.file(), original.report(), original.option(), text);
    }

    private static void serverDescriptorContracts(Path root) throws Exception {
        DescriptorFixture fixture = serverDescriptor(root.resolve("server-authority"));
        WorldDescriptor fourth = WorldDescriptor.read(fixture.option());
        check(fourth.protocolVersion() == 4 && fourth.fmlSHA().equals(WorldDescriptor.FML_SHA),
                "Exact SERVER consumer descriptor version/hash absent");
        check(fourth.fml().equals(fourth.inputs().resolve("j/0042/loader-4.0.45.jar")),
                "SERVER consumer authority was not the selected private FML input");
        check(fourth.datapackAgentSHA() == null && fourth.datapackConfigSHA() == null,
                "SERVER consumer incorrectly requires a selected datapack route");
        for (String text : List.of(
                fixture.text().replace("/4\n", "/3\n"), fixture.text().replace("/4\n", "/2\n"),
                fixture.text().replace("/4\n", "/1\n"), fixture.text().replace("/4\n", "/5\n"),
                fixture.text().replace("fmlSHA=" + WorldDescriptor.FML_SHA, "fmlSHA=" + "0".repeat(64)),
                fixture.text().replace("fmlSHA=" + WorldDescriptor.FML_SHA, "fmlSHA=" + WorldDescriptor.FML_SHA.toUpperCase(Locale.ROOT)),
                fixture.text().replace("fml=" + encode(fourth.fml()), "fml=" + encode(root.resolve("loader-4.0.45.jar"))),
                fixture.text().replace("fml=" + encode(fourth.fml()), "fml=" + encode(fourth.inputs().resolve("l/loader-4.0.45.jar"))),
                fixture.text().replace("fml=" + encode(fourth.fml()), "fml=" + encode(fourth.inputs().resolve("j/004x/loader-4.0.45.jar"))),
                fixture.text().replace("fml=" + encode(fourth.fml()), "fml=" + encode(fourth.inputs().resolve("j/0042/loader-4.0.44.jar"))),
                fixture.text().replace("fml=" + encode(fourth.fml()), "fml=none"),
                fixture.text().replace("fmlSHA=" + WorldDescriptor.FML_SHA + "\n", ""),
                fixture.text() + "unknown=none\n", fixture.text() + "\n")) {
            Files.writeString(fixture.file(), text, StandardCharsets.US_ASCII);
            reject(() -> WorldDescriptor.read(fixture.option()), "Malformed or unbound SERVER descriptor accepted");
        }
        Files.writeString(fixture.file(), fixture.text(), StandardCharsets.US_ASCII);
        check(WorldDescriptor.read(fixture.option()).fml().equals(fourth.fml()), "Restored SERVER descriptor was not readable");
        for (int version = 1; version <= 3; version++) {
            DescriptorFixture old = descriptor(root.resolve("legacy-without-server-" + version));
            String text = old.text().replace("/1\n", "/" + version + "\n");
            if (version == 3) text += "datapackAgentSHA=none\ndatapackConfigSHA=none\n";
            Files.writeString(old.file(), text, StandardCharsets.US_ASCII);
            WorldDescriptor legacy = WorldDescriptor.read(old.option());
            check(legacy.fml() == null && legacy.fmlSHA() == null && legacy.protocolVersion() == version,
                    "Legacy descriptor gained SERVER authority");
        }
    }

    private static void serverWriterContracts(Path root) throws Exception {
        DescriptorFixture fixture = serverDescriptor(root.resolve("server-status-writer"));
        WorldDescriptor descriptor = WorldDescriptor.read(fixture.option());
        ReportWriter writer = new ReportWriter(descriptor);
        long now = 1_000_000_000L;
        check(writer.publish(new WorldState.Snapshot("menu", null), now, true), "Version 4 initial state absent");
        String initial = Files.readString(fixture.report(), StandardCharsets.US_ASCII);
        check(initial.contains("\"format\":\"BlockHarborWorldObservation/4\"")
                && initial.contains("\"serverConfig\":{\"status\":\"unavailable\",\"generation\":null,\"digest\":null}"),
                "Version 4 absence differs from its strict SERVER projection schema");
        String session = identifier(19);
        ServerConfigState.Snapshot accepted = new ServerConfigState.Snapshot("observed", 17L, "e".repeat(64));
        for (ResourceState.Snapshot resources : List.of(ResourceState.UNAVAILABLE,
                new ResourceState.Snapshot("pending", 3L), new ResourceState.Snapshot("failed", 4L),
                new ResourceState.Snapshot("applied", 5L, new SelectedInputs("observed", List.of(-1, 0, 0))))) {
            WorldState.Snapshot observed = new WorldState.Snapshot("open", session, resources, accepted);
            check(writer.publish(observed, ++now, false), "SERVER projection was coupled to resource generation/status");
            String text = Files.readString(fixture.report(), StandardCharsets.US_ASCII);
            check(text.contains("\"serverConfig\":{\"status\":\"observed\",\"generation\":17,\"digest\":\"" + "e".repeat(64) + "\"}"),
                    "Accepted SERVER projection changed its independent generation or digest");
            check(text.contains("\"worldSessionId\":\"" + session + "\"")
                    && !text.contains("permissionHandler") && !text.contains("serverconfig") && !text.contains(root.toString()),
                    "SERVER report leaked values/paths or lost the current world binding");
        }
        check(writer.publish(new WorldState.Snapshot("open", session, new ResourceState.Snapshot("applied", 5L)), ++now, false),
                "Lost SERVER proof was not published immediately");
        check(Files.readString(fixture.report()).contains("\"serverConfig\":{\"status\":\"unavailable\",\"generation\":null,\"digest\":null}"),
                "Unavailable SERVER proof retained a positive value");
        long unchanged = writer.sequence(), later = now + ReportWriter.HEARTBEAT_NANOS;
        for (ServerConfigState.Snapshot bad : new ServerConfigState.Snapshot[] {null,
                new ServerConfigState.Snapshot("accepted", 1L, "a".repeat(64)),
                new ServerConfigState.Snapshot("observed", null, "a".repeat(64)),
                new ServerConfigState.Snapshot("observed", 0L, "a".repeat(64)),
                new ServerConfigState.Snapshot("observed", ServerConfigState.MAX_GENERATION + 1, "a".repeat(64)),
                new ServerConfigState.Snapshot("observed", 1L, "A".repeat(64)),
                new ServerConfigState.Snapshot("observed", 1L, "PRIVATE_WORLD_<img>"),
                new ServerConfigState.Snapshot("observed", 1L, null),
                new ServerConfigState.Snapshot("unavailable", 1L, "a".repeat(64))}) {
            WorldState.Snapshot badState = new WorldState.Snapshot("open", session, ResourceState.UNAVAILABLE, bad);
            reject(() -> writer.publish(badState, later, true), "Malformed SERVER projection serialized");
            reject(() -> ReportWriter.encode(descriptor, 1, 1, badState), "Direct encoding bypassed SERVER validation");
        }
        for (String state : List.of("menu", "closed", "unavailable")) {
            reject(() -> writer.publish(new WorldState.Snapshot(state, null, ResourceState.UNAVAILABLE, accepted), later, true),
                    "SERVER projection escaped an open current world");
        }
        check(writer.sequence() == unchanged, "Rejected SERVER observations advanced sequence");
        for (int version = 1; version <= 3; version++) {
            DescriptorFixture old = descriptor(root.resolve("legacy-server-writer-" + version));
            String text = old.text().replace("/1\n", "/" + version + "\n");
            if (version == 3) text += "datapackAgentSHA=none\ndatapackConfigSHA=none\n";
            Files.writeString(old.file(), text, StandardCharsets.US_ASCII);
            WorldDescriptor legacy = WorldDescriptor.read(old.option());
            WorldState.Snapshot ordinary = new WorldState.Snapshot("open", session);
            check(!new String(ReportWriter.encode(legacy, 1, 1, ordinary), StandardCharsets.US_ASCII).contains("serverConfig"),
                    "Legacy producer shape changed");
            reject(() -> ReportWriter.encode(legacy, 1, 1,
                    new WorldState.Snapshot("open", session, ResourceState.UNAVAILABLE, accepted)),
                    "Legacy protocol gained SERVER proof");
        }
    }

    private static void writerContracts(Path root) throws Exception {
        DescriptorFixture fixture = descriptor(root.resolve("status-writer"));
        WorldDescriptor descriptor = WorldDescriptor.read(fixture.option());
        ReportWriter writer = new ReportWriter(descriptor);
        check(writer.sequence() == 0, "New report writer already has a sequence");
        WorldState.Snapshot menu = new WorldState.Snapshot("menu", null);
        long start = 1_000_000_000L;
        check(writer.publish(menu, start, true), "Initial observed menu was not published");
        byte[] original = Files.readAllBytes(fixture.report());
        String raw = new String(original, StandardCharsets.US_ASCII);
        check(raw.contains("\"sequence\":1") && raw.contains("\"state\":\"menu\"")
                && raw.contains("\"worldSessionId\":null") && raw.contains("\"pid\":" + ProcessHandle.current().pid()),
                "Initial status lacks exact process/state evidence");
        check(original.length <= ReportWriter.MAX_REPORT && !raw.contains("worldName") && !raw.contains("player")
                && !raw.contains("address") && !raw.contains("seed") && !raw.contains(root.toString()),
                "World metadata or a private path leaked into the report");
        check(!writer.publish(menu, start + 100, false), "Duplicate observation published an early heartbeat");
        check(Arrays.equals(original, Files.readAllBytes(fixture.report())), "Throttled observation modified the status");
        WorldState.Snapshot open = new WorldState.Snapshot("open", identifier(1));
        check(writer.publish(open, start + 200, false) && writer.sequence() == 2, "World-open transition was throttled");
        check(!writer.publish(open, start + ReportWriter.HEARTBEAT_NANOS + 199, false), "Heartbeat advanced before its interval");
        check(writer.publish(open, start + ReportWriter.HEARTBEAT_NANOS + 200, false)
                && writer.sequence() == 3, "Fresh observed heartbeat did not advance sequence");
        check(writer.publish(new WorldState.Snapshot("closed", null), start + ReportWriter.HEARTBEAT_NANOS + 201, false)
                && writer.sequence() == 4, "Explicit close was not published immediately");
        for (WorldState.Snapshot invalid : new WorldState.Snapshot[] {null, new WorldState.Snapshot("ACTIVE", null),
                new WorldState.Snapshot("open", null), new WorldState.Snapshot("menu", identifier(1)),
                new WorldState.Snapshot("open", "WORLD_SECRET_<img>")}) {
            reject(() -> writer.publish(invalid, start + 5 * ReportWriter.HEARTBEAT_NANOS, true), "Invalid public report state");
        }
        check(writer.sequence() == 4, "Rejected observations advanced sequence");
        reject(() -> new ReportWriter(descriptor), "Existing status adopted by a new writer");
        try (var files = Files.list(descriptor.lease())) {
            check(files.noneMatch(path -> path.getFileName().toString().endsWith(".part")), "Successful publication left staging files");
        }
        Files.writeString(fixture.report(), "unknown external change", StandardCharsets.US_ASCII);
        reject(() -> writer.publish(menu, start + 10 * ReportWriter.HEARTBEAT_NANOS, true), "Modified report overwritten");
        check(Files.readString(fixture.report()).equals("unknown external change"), "Unknown status data was not preserved");
        check(writer.sequence() == 4, "Failed publication advanced sequence");

        DescriptorFixture replaced = descriptor(root.resolve("replaced-parent"));
        WorldDescriptor before = WorldDescriptor.read(replaced.option());
        ReportWriter foreign = new ReportWriter(before);
        Files.move(before.lease(), root.resolve("preserved-parent"));
        Files.createDirectory(before.lease());
        reject(() -> foreign.publish(menu, start, true), "Replaced lease directory acquired publication authority");
        check(!Files.exists(replaced.report()), "A replaced parent received a report");
    }

    private static void patcherContracts() throws Exception {
        for (String kind : new String[] {"Post", "LoggingIn", "LoggingOut"}) {
            boolean tick = kind.equals("Post"), login = kind.equals("LoggingIn");
            String parent = EVENTS + (tick ? "ClientTickEvent" : "ClientPlayerNetworkEvent");
            String target = parent + "$" + kind, descriptor = tick ? "()V" : PLAYER;
            byte[] code = tick ? new byte[] {42, (byte) 183, 0, 9, (byte) 177}
                    : new byte[] {42, 43, 44, 45, (byte) 183, 0, 9, (byte) 177};
            byte[] original = syntheticClass(target, parent, descriptor, code, 1, 1), copy = original.clone();
            byte[] rewritten = ClassPatcher.rewrite(original, target);
            ClassData result = classData(rewritten);
            int callback = code.length - 1 + (login ? 1 : 0);
            check(result.code().length == code.length + (login ? 4 : 3), "Wrong patched constructor length");
            check(Arrays.equals(Arrays.copyOf(result.code(), code.length - 1), Arrays.copyOf(code, code.length - 1)),
                    "Original super constructor sequence changed");
            check((!login || result.code()[code.length - 1] == 45) && result.code()[callback] == (byte) 184
                    && result.code()[result.code().length - 1] == (byte) 177, "Observer callback is not after the original super call");
            int method = (result.code()[callback + 1] & 255) << 8 | (result.code()[callback + 2] & 255);
            check(result.owner(method).equals("blockharbor/execution/world/bridge/WorldBridge")
                    && result.name(method).equals(tick ? "tick" : login ? "login" : "logout")
                    && result.descriptor(method).equals(login ? "(Ljava/lang/Object;)V" : "()V"), "Wrong injected bridge call");
            check(Arrays.equals(original, copy), "Class patcher mutated source bytes");
            check(Arrays.equals(Arrays.copyOfRange(original, original.length - 10, original.length),
                    Arrays.copyOfRange(rewritten, rewritten.length - 10, rewritten.length)), "Unrelated owned marker changed");
            reject(() -> ClassPatcher.rewrite(rewritten, target), "Second patch accepted");
            reject(() -> ClassPatcher.rewrite(original, EVENTS + "Unknown"), "Unknown target accepted");
            reject(() -> ClassPatcher.rewrite(syntheticClass(target, "wrong/Parent", descriptor, code, 1, 1), target), "Wrong parent accepted");
            reject(() -> ClassPatcher.rewrite(syntheticClass(target, parent, descriptor, code, 2, 1), target), "Private constructor accepted");
            reject(() -> ClassPatcher.rewrite(syntheticClass(target, parent, descriptor, code, 1, 2), target), "Duplicate target constructor accepted");
            ClassData source = classData(original);
            for (int position : new int[] {0, 4, 7, 10, source.offset(), source.offset() + (tick ? 1 : 4),
                    source.offset() + code.length - 1, source.offset() + code.length + 1}) {
                byte[] invalid = original.clone(); invalid[position] = (byte) 99;
                reject(() -> ClassPatcher.rewrite(invalid, target), "Tampered class header or branchless constructor accepted");
            }
            for (int length : new int[] {0, 8, 20, source.offset() + code.length - 1}) {
                reject(() -> ClassPatcher.rewrite(Arrays.copyOf(original, length), target), "Truncated target accepted");
            }
            // The actual upstream constructors include a this-variable range
            // through code_length. Keeping its old end after insertion would
            // leave the range inside the injected invokestatic operand, which
            // the JVM rejects even though the instruction stream is correct.
            byte[] debugOriginal = syntheticClass(target, parent, descriptor, code, 1, 1, true);
            ClassData debugSource = classData(debugOriginal);
            ClassData debugResult = classData(ClassPatcher.rewrite(debugOriginal, target));
            check(debugResult.attributes().size() == 3, "Constructor debug tables were dropped");
            for (CodeAttribute attribute : debugResult.attributes()) {
                try (DataInputStream table = new DataInputStream(new ByteArrayInputStream(attribute.data()))) {
                    if (attribute.name().equals("LineNumberTable")) {
                        check(table.readUnsignedShort() == 2 && table.readUnsignedShort() == 0
                                && table.readUnsignedShort() == 31, "Original first source line moved");
                        check(table.readUnsignedShort() == debugResult.code().length - 1
                                && table.readUnsignedShort() == 32 && table.available() == 0,
                                "Return source line was not relocated to the return opcode");
                    } else {
                        check((attribute.name().equals("LocalVariableTable") || attribute.name().equals("LocalVariableTypeTable"))
                                && table.readUnsignedShort() == 1 && table.readUnsignedShort() == 0
                                && table.readUnsignedShort() == debugResult.code().length,
                                "Constructor this-variable range ended inside the injected call");
                        check(table.readUnsignedShort() == 14 && table.readUnsignedShort() == 15
                                && table.readUnsignedShort() == 0 && table.available() == 0,
                                "Local-variable identity or slot changed during relocation");
                    }
                }
            }
            CodeAttribute lines = debugSource.attributes().get(0), variables = debugSource.attributes().get(1);
            byte[] outsideLine = debugOriginal.clone();
            outsideLine[lines.offset() + 3] = (byte) code.length;
            reject(() -> ClassPatcher.rewrite(outsideLine, target), "Out-of-code source line accepted");
            byte[] outsideVariable = debugOriginal.clone();
            outsideVariable[variables.offset() + 5] = (byte) (code.length + 1);
            reject(() -> ClassPatcher.rewrite(outsideVariable, target), "Out-of-code local-variable range accepted");
            byte[] unknownOffsets = debugOriginal.clone();
            unknownOffsets[lines.offset() - 5] = 10;
            reject(() -> ClassPatcher.rewrite(unknownOffsets, target), "Unknown constructor offsets copied without relocation");
        }
    }

    private static void transformerBoundaryContracts(Path root) throws Exception {
        DescriptorFixture fixture = descriptor(root.resolve("transformer-boundary"));
        WorldDescriptor descriptor = WorldDescriptor.read(fixture.option());
        var constructor = WorldBridge.class.getDeclaredConstructor(WorldDescriptor.class, Instrumentation.class, List.class);
        constructor.setAccessible(true);
        // The owned transformer is deliberately not registered with a JVM and
        // has no Instrumentation authority. JVM callback edge cases must still
        // stay non-throwing before any producer/client proof can be considered.
        WorldBridge bridge = constructor.newInstance(descriptor, null, List.of());
        check(bridge.transform(null, null, null, null, null, new byte[] {0}) == null,
                "Unnamed JVM class callback escaped the non-throwing boundary");
        check(bridge.transform(null, null, "owned/unrelated/Type", null, null, null) == null,
                "Unrelated class callback attempted observation");
        check(!Files.exists(fixture.report()), "Ignored class callbacks wrote status");
        check(bridge.transform(null, null, WorldBridge.POST, null, null, new byte[] {0, 1, 2}) == null,
                "Malformed producer escaped the non-throwing boundary");
        check(Files.exists(fixture.report()) && Files.readString(fixture.report()).contains("\"state\":\"unavailable\""),
                "Rejected producer did not disable observation");
        check(bridge.transform(null, null, WorldBridge.POST, null, null, null) == null,
                "Disabled observer accepted another transform");

        DescriptorFixture optional = descriptor(root.resolve("resource-transformer-boundary"));
        Files.writeString(optional.file(), optional.text().replace("BlockHarborExecutionWorld/1", "BlockHarborExecutionWorld/2"),
                StandardCharsets.US_ASCII);
        WorldBridge retained = constructor.newInstance(WorldDescriptor.read(optional.option()), null, List.of());
        check(retained.transform(null, null, "net/minecraft/server/MinecraftServer", null, null, new byte[] {0}) == null,
                "Unsupported resource class escaped its optional boundary");
        var disabled = WorldBridge.class.getDeclaredField("disabled"); disabled.setAccessible(true);
        check(!disabled.getBoolean(retained) && !Files.exists(optional.report()),
                "Resource-only failure disabled or refreshed the existing world observer");
        var stateField = WorldBridge.class.getDeclaredField("state"); stateField.setAccessible(true);
        WorldState world = (WorldState) stateField.get(retained);
        Object connection = new Object(); world.login(connection); world.observe(view(connection, new Object(), new Object()));
        var observation = WorldBridge.class.getDeclaredMethod("observation", long.class); observation.setAccessible(true);
        WorldState.Snapshot preserved = (WorldState.Snapshot) observation.invoke(retained, System.nanoTime());
        check(preserved.state().equals("open") && preserved.worldSessionId() != null
                && preserved.appliedResources().equals(ResourceState.UNAVAILABLE),
                "Resource-only rejection removed the M1j world state");

        DescriptorFixture serverOptional = serverDescriptor(root.resolve("server-transformer-boundary"));
        WorldBridge configRetained = constructor.newInstance(WorldDescriptor.read(serverOptional.option()), null, List.of());
        check(configRetained.transform(null, null, "net/neoforged/fml/config/ModConfig", null, null, new byte[] {0}) == null,
                "Unsupported optional config class escaped its boundary");
        check(!disabled.getBoolean(configRetained) && !Files.exists(serverOptional.report()),
                "SERVER-only authority failure disabled or refreshed the world observer");
        WorldState configWorld = (WorldState) stateField.get(configRetained);
        Object configConnection = new Object();
        configWorld.login(configConnection); configWorld.observe(view(configConnection, new Object(), new Object()));
        WorldState.Snapshot configPreserved = (WorldState.Snapshot) observation.invoke(configRetained, System.nanoTime());
        check(configPreserved.state().equals("open") && configPreserved.worldSessionId() != null
                && configPreserved.serverConfig().equals(ServerConfigState.UNAVAILABLE),
                "SERVER-only rejection removed the existing world state or claimed config proof");
    }

    private static void resourceWriterContracts(Path root) throws Exception {
        DescriptorFixture fixture = descriptor(root.resolve("resource-status-writer"));
        Files.writeString(fixture.file(), fixture.text().replace("BlockHarborExecutionWorld/1", "BlockHarborExecutionWorld/2"),
                StandardCharsets.US_ASCII);
        WorldDescriptor descriptor = WorldDescriptor.read(fixture.option());
        ReportWriter writer = new ReportWriter(descriptor);
        long now = 1_000_000_000L;
        check(writer.publish(new WorldState.Snapshot("menu", null), now, true), "Version 2 initial state absent");
        String initial = Files.readString(fixture.report(), StandardCharsets.US_ASCII);
        check(initial.contains("\"format\":\"BlockHarborWorldObservation/2\"")
                && initial.contains("\"appliedResources\":{\"status\":\"unavailable\",\"generation\":null}"),
                "Version 2 output differs from its explicit bounded schema");
        String session = identifier(8);
        for (ResourceState.Snapshot value : List.of(new ResourceState.Snapshot("applied", 1L),
                new ResourceState.Snapshot("pending", 2L), new ResourceState.Snapshot("failed", 2L),
                ResourceState.UNAVAILABLE, new ResourceState.Snapshot("applied", 3L))) {
            check(writer.publish(new WorldState.Snapshot("open", session, value), ++now, false),
                    "Resource-state transition was hidden by heartbeat throttling");
            String text = Files.readString(fixture.report(), StandardCharsets.US_ASCII);
            check(text.contains("\"worldSessionId\":\"" + session + "\"")
                    && text.contains("\"appliedResources\":{\"status\":\"" + value.status()
                            + "\",\"generation\":" + value.generation() + "}"),
                    "Resource observation changed its world session or bounded values");
            check(Files.size(fixture.report()) <= ReportWriter.MAX_REPORT, "Version 2 report exceeded the existing byte cap");
        }
        long sequence = writer.sequence(), later = now + ReportWriter.HEARTBEAT_NANOS;
        for (ResourceState.Snapshot invalid : new ResourceState.Snapshot[] {null,
                new ResourceState.Snapshot("unavailable", 1L), new ResourceState.Snapshot("applied", null),
                new ResourceState.Snapshot("pending", 0L), new ResourceState.Snapshot("failed", -1L),
                new ResourceState.Snapshot("applied", ResourceState.MAX_GENERATION + 1),
                new ResourceState.Snapshot("save-name\"", 1L)}) {
            reject(() -> writer.publish(new WorldState.Snapshot("open", session, invalid), later, true),
                    "Malformed resource report escaped strict encoding");
        }
        for (String closed : List.of("menu", "closed", "unavailable")) {
            reject(() -> writer.publish(new WorldState.Snapshot(closed, null, new ResourceState.Snapshot("applied", 1L)), later, true),
                    "A non-open world retained an applied-resource claim");
        }
        check(writer.sequence() == sequence, "Invalid resource report refreshed sequence");
        DescriptorFixture old = descriptor(root.resolve("legacy-resource-status"));
        ReportWriter legacy = new ReportWriter(WorldDescriptor.read(old.option()));
        reject(() -> legacy.publish(new WorldState.Snapshot("open", session, new ResourceState.Snapshot("applied", 1L)), later, true),
                "Legacy report silently acquired version 2 fields");
        check(!Files.exists(old.report()), "Version 1 rejection wrote an unsolicited report");
        reject(() -> writer.publish(new WorldState.Snapshot("open", session,
                        new ResourceState.Snapshot("applied", 1L, new SelectedInputs("observed", List.of(0)))), later, true),
                "Version 2 silently acquired version 3 inputs");
    }

    private static void inputWriterContracts(Path root) throws Exception {
        DescriptorFixture fixture = descriptor(root.resolve("input-status-writer"));
        Files.writeString(fixture.file(), fixture.text().replace("BlockHarborExecutionWorld/1", "BlockHarborExecutionWorld/3")
                + "datapackAgentSHA=none\ndatapackConfigSHA=none\n", StandardCharsets.US_ASCII);
        WorldDescriptor descriptor = WorldDescriptor.read(fixture.option()); ReportWriter writer = new ReportWriter(descriptor);
        long now = 1_000_000_000L; String session = identifier(9);
        check(writer.publish(new WorldState.Snapshot("menu", null), now, true), "Version 3 initial state absent");
        String initial = Files.readString(fixture.report(), StandardCharsets.US_ASCII);
        check(initial.contains("\"format\":\"BlockHarborWorldObservation/3\"")
                && initial.contains("\"selectedInputs\":{\"status\":\"unavailable\",\"indices\":null}"),
                "Version 3 absence differs from the explicit nested schema");
        for (SelectedInputs proof : List.of(new SelectedInputs("observed", List.of(-1, 1, 0, 1)),
                new SelectedInputs("observed", List.of()),
                new SelectedInputs("observed", java.util.Collections.nCopies(128, 31)), SelectedInputs.UNAVAILABLE)) {
            WorldState.Snapshot value = new WorldState.Snapshot("open", session, new ResourceState.Snapshot("applied", 1L, proof));
            check(writer.publish(value, ++now, false), "Input-proof change did not refresh the bounded report");
            String text = Files.readString(fixture.report(), StandardCharsets.US_ASCII);
            check(text.contains("\"selectedInputs\":{\"status\":\"" + proof.status() + "\",\"indices\":" + proof.indices() + "}"),
                    "Private ordered occurrences lost duplicates, unknown positions, or explicit null");
            check(text.contains("\"worldSessionId\":\"" + session + "\"") && text.contains("\"generation\":1"),
                    "Selected input output changed the live session or applied generation");
            check(Files.size(fixture.report()) <= ReportWriter.MAX_REPORT && !text.contains("sha256")
                    && !text.contains("packId") && !text.contains("retainedPath"), "Private proof exceeded bounds or leaked unnecessary data");
        }
        long saved = writer.sequence(), later = now + ReportWriter.HEARTBEAT_NANOS;
        SelectedInputs proof = new SelectedInputs("observed", List.of(0));
        for (String state : List.of("pending", "failed", "unavailable")) {
            reject(() -> writer.publish(new WorldState.Snapshot("open", session,
                    new ResourceState.Snapshot(state, state.equals("unavailable") ? null : 1L, proof)), later, true),
                    "A non-applied generation published retained-input proof");
        }
        for (String state : List.of("menu", "closed", "unavailable")) {
            reject(() -> writer.publish(new WorldState.Snapshot(state, null, new ResourceState.Snapshot("applied", 1L, proof)), later, true),
                    "Input proof leaked outside a live world");
        }
        for (SelectedInputs invalid : new SelectedInputs[] {null, new SelectedInputs("observed", null),
                new SelectedInputs("observed", List.of(-2)), new SelectedInputs("observed", List.of(32)),
                new SelectedInputs("observed", java.util.Collections.nCopies(129, 0)), new SelectedInputs("unavailable", List.of()),
                new SelectedInputs("injected\"", List.of(0))}) {
            reject(() -> writer.publish(new WorldState.Snapshot("open", session, new ResourceState.Snapshot("applied", 1L, invalid)), later, true),
                    "Malformed selected-input proof escaped report validation");
        }
        check(writer.sequence() == saved, "Rejected input proof refreshed the report sequence");
    }

    // Minimal synthetic bytes are deliberately assembled in the owned harness;
    // no upstream class implementation or compiled Minecraft fixture is shipped.
    private static byte[] syntheticClass(String target, String parent, String descriptor, byte[] code,
                                         int methodFlags, int methods) throws Exception {
        return syntheticClass(target, parent, descriptor, code, methodFlags, methods, false);
    }

    private static byte[] syntheticClass(String target, String parent, String descriptor, byte[] code,
                                         int methodFlags, int methods, boolean debug) throws Exception {
        try (ByteArrayOutputStream bytes = new ByteArrayOutputStream(); DataOutputStream out = new DataOutputStream(bytes)) {
            out.writeInt(0xcafebabe); out.writeShort(0); out.writeShort(65); out.writeShort(debug ? 16 : 11);
            utf(out, target); out.writeByte(7); out.writeShort(1);
            utf(out, parent); out.writeByte(7); out.writeShort(3);
            utf(out, "<init>"); utf(out, descriptor); utf(out, "Code");
            out.writeByte(12); out.writeShort(5); out.writeShort(6);
            out.writeByte(10); out.writeShort(4); out.writeShort(8); utf(out, "OwnedSyntheticMarker");
            if (debug) {
                utf(out, "LineNumberTable"); utf(out, "LocalVariableTable"); utf(out, "LocalVariableTypeTable");
                utf(out, "this"); utf(out, "L" + target + ";");
            }
            out.writeShort(0x21); out.writeShort(2); out.writeShort(4); out.writeShort(0); out.writeShort(0);
            out.writeShort(methods);
            for (int i = 0; i < methods; i++) {
                out.writeShort(methodFlags); out.writeShort(5); out.writeShort(6); out.writeShort(1);
                out.writeShort(7); out.writeInt(12 + code.length + (debug ? 52 : 0));
                out.writeShort(descriptor.equals("()V") ? 1 : 4); out.writeShort(descriptor.equals("()V") ? 1 : 4);
                out.writeInt(code.length); out.write(code); out.writeShort(0); out.writeShort(debug ? 3 : 0);
                if (debug) {
                    out.writeShort(11); out.writeInt(10); out.writeShort(2);
                    out.writeShort(0); out.writeShort(31); out.writeShort(code.length - 1); out.writeShort(32);
                    for (int attribute : new int[] {12, 13}) {
                        out.writeShort(attribute); out.writeInt(12); out.writeShort(1);
                        out.writeShort(0); out.writeShort(code.length); out.writeShort(14); out.writeShort(15); out.writeShort(0);
                    }
                }
            }
            out.writeShort(1); out.writeShort(10); out.writeInt(4); out.writeInt(0x12345678);
            return bytes.toByteArray();
        }
    }

    private static ClassData classData(byte[] bytes) throws Exception {
        try (DataInputStream in = new DataInputStream(new ByteArrayInputStream(bytes))) {
            in.skipNBytes(8); int count = in.readUnsignedShort();
            String[] strings = new String[count]; int[] left = new int[count], right = new int[count];
            for (int i = 1; i < count; i++) {
                switch (in.readUnsignedByte()) {
                    case 1 -> strings[i] = in.readUTF();
                    case 7 -> left[i] = in.readUnsignedShort();
                    case 10, 12 -> { left[i] = in.readUnsignedShort(); right[i] = in.readUnsignedShort(); }
                    default -> throw new AssertionError("Unexpected owned fixture constant");
                }
            }
            in.skipNBytes(6);
            if (in.readUnsignedShort() != 0 || in.readUnsignedShort() != 0 || in.readUnsignedShort() != 1)
                throw new AssertionError("Unexpected owned fixture structure");
            in.skipNBytes(6);
            if (in.readUnsignedShort() != 1 || !"Code".equals(strings[in.readUnsignedShort()]))
                throw new AssertionError("Missing owned fixture constructor code");
            in.readInt(); in.readUnsignedShort(); in.readUnsignedShort();
            int size = in.readInt(), offset = bytes.length - in.available();
            byte[] code = in.readNBytes(size);
            if (in.readUnsignedShort() != 0) throw new AssertionError("Unexpected owned fixture exception table");
            int attributes = in.readUnsignedShort();
            List<CodeAttribute> tables = new ArrayList<>();
            for (int i = 0; i < attributes; i++) {
                String name = strings[in.readUnsignedShort()];
                int length = in.readInt(), start = bytes.length - in.available();
                tables.add(new CodeAttribute(name, in.readNBytes(length), start));
            }
            return new ClassData(strings, left, right, code, offset, List.copyOf(tables));
        }
    }

    private static void utf(DataOutputStream out, String text) throws Exception { out.writeByte(1); out.writeUTF(text); }
    private static String encode(Path path) { return Base64.getEncoder().encodeToString(path.toString().getBytes(StandardCharsets.UTF_8)); }
    private static String hash(Path path) throws Exception { return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(Files.readAllBytes(path))); }
    private static void check(boolean value, String message) { if (!value) throw new AssertionError(message); checks++; }
    private static void reject(Throwing action, String message) throws Exception {
        try { action.run(); } catch (Exception expected) { checks++; return; }
        throw new AssertionError(message);
    }
    @FunctionalInterface private interface Throwing { void run() throws Exception; }
    private record DescriptorFixture(Path file, Path report, String option, String text) { }
    private record CodeAttribute(String name, byte[] data, int offset) { }
    private record ClassData(String[] strings, int[] left, int[] right, byte[] code, int offset, List<CodeAttribute> attributes) {
        String owner(int index) { return strings[left[left[index]]]; }
        String name(int index) { return strings[left[right[index]]]; }
        String descriptor(int index) { return strings[right[right[index]]]; }
    }
}
