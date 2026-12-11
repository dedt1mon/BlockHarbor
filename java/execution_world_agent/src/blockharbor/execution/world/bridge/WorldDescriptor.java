package blockharbor.execution.world.bridge;

import java.nio.ByteBuffer;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.nio.file.FileSystems;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.util.Base64;
import java.util.HashSet;
import java.util.List;

/** Immutable, private, exact-recipe authority supplied by the execution lease. */
public record WorldDescriptor(Path file, Path inputs, Path lease, String runId, String profileId, int slot,
                              String snapshotId, String nonce, Path producer, String producerSHA,
                              Path client, String clientSHA, Path clientSrg, String clientSrgSHA,
                              Path clientExtra, String clientExtraSHA, Path report, int protocolVersion,
                              String datapackAgentSHA, String datapackConfigSHA, Path fml, String fmlSHA,
                              Path resourceSources, String resourceSourcesSHA) {
    public WorldDescriptor(Path file, Path inputs, Path lease, String runId, String profileId, int slot,
                           String snapshotId, String nonce, Path producer, String producerSHA,
                           Path client, String clientSHA, Path clientSrg, String clientSrgSHA,
                           Path clientExtra, String clientExtraSHA, Path report, int protocolVersion,
                           String datapackAgentSHA, String datapackConfigSHA, Path fml, String fmlSHA) {
        this(file, inputs, lease, runId, profileId, slot, snapshotId, nonce, producer, producerSHA,
                client, clientSHA, clientSrg, clientSrgSHA, clientExtra, clientExtraSHA, report,
                protocolVersion, datapackAgentSHA, datapackConfigSHA, fml, fmlSHA, null, null);
    }

    public static final String PRODUCER_SHA = "db3e0033ba1375f15f322b7a386a41f414441567e593d03e917080a427410121";
    public static final String FML_SHA = "8390398e67df23e72d85ed809685be2752c8ec545b7cbb6ad4b70fdc81e4dcd4";
    public static final int MAX_CONFIG = 32768;
    public static final long MAX_CLIENT = 128L * 1024 * 1024;

    public static WorldDescriptor read(String option) throws Exception {
        if (option == null || option.length() > MAX_CONFIG) throw invalid();
        Path file = path(option, "config64/1:");
        byte[] bytes = WorldBridge.read(file, MAX_CONFIG);
        for (byte value : bytes) if (value < 0 || value == 13 || value == 0) throw invalid();
        String[] lines = new String(bytes, StandardCharsets.US_ASCII).split("\n", -1);
        if (lines.length < 1 || !List.of("BlockHarborExecutionWorld/1", "BlockHarborExecutionWorld/2", "BlockHarborExecutionWorld/3",
                "BlockHarborExecutionWorld/4", "BlockHarborExecutionWorld/5")
                .contains(lines[0])) throw invalid();
        int version = Integer.parseInt(lines[0].substring(lines[0].length() - 1));
        if (lines.length != (version == 5 ? 22 : version == 4 ? 20 : version == 3 ? 18 : 16) || !lines[lines.length - 1].isEmpty()) throw invalid();
        String datapackAgentSHA = version >= 3 ? optionalHash(lines[15], "datapackAgentSHA=") : null;
        String datapackConfigSHA = version >= 3 ? optionalHash(lines[16], "datapackConfigSHA=") : null;
        if ((datapackAgentSHA == null) != (datapackConfigSHA == null)) throw invalid();
        String run = hex(lines[1], "run=", 32), profile = hex(lines[2], "profile=", 32);
        if (!lines[3].matches("slot=(0|[1-9][0-9]{0,2})")) throw invalid();
        int slot = Integer.parseInt(lines[3].substring(5));
        if (slot > 127) throw invalid();
        String snapshot = hex(lines[4], "snapshot=", 64), nonce = hex(lines[5], "nonce=", 64);
        Path producer = path(lines[6], "producer="); String producerSHA = hex(lines[7], "producerSHA=", 64);
        Path client = path(lines[8], "client="); String clientSHA = hex(lines[9], "clientSHA=", 64);
        Path srg = path(lines[10], "clientSrg="); String srgSHA = hex(lines[11], "clientSrgSHA=", 64);
        Path extra = path(lines[12], "clientExtra="); String extraSHA = hex(lines[13], "clientExtraSHA=", 64);
        Path report = path(lines[14], "report=");
        Path fml = version >= 4 ? path(lines[17], "fml=") : null;
        String fmlSHA = version >= 4 ? hex(lines[18], "fmlSHA=", 64) : null;
        Path sources = version == 5 ? path(lines[19], "resourceSources=") : null;
        String sourcesSHA = version == 5 ? hex(lines[20], "resourceSourcesSHA=", 64) : null;
        Path agent = file.getParent(), inputs = agent == null ? null : agent.getParent();
        Path lease = inputs == null ? null : inputs.getParent();
        if (lease == null || !file.getFileName().toString().equals("world-observer.conf")
                || !agent.getFileName().toString().equals("a") || !inputs.getFileName().toString().equals("inputs")
                || !report.equals(lease.resolve("world-observation.json")) || !producerSHA.equals(PRODUCER_SHA)
                || !library(producer, inputs, "neoforge-21.1.267-universal.jar")
                || !library(client, inputs, "neoforge-21.1.267-client.jar")
                || !library(srg, inputs, "client-1.21.1-20240808.144430-srg.jar")
                || !library(extra, inputs, "client-1.21.1-20240808.144430-extra.jar")
                || new HashSet<>(List.of(producer, client, srg, extra)).size() != 4
                || version >= 4 && (!FML_SHA.equals(fmlSHA) || !fmlLibrary(fml, inputs))
                || version == 5 && !sources.equals(inputs.resolve("a/resource-sources.conf"))) throw invalid();
        WorldBridge.ordinary(lease, true);
        WorldBridge.ordinary(inputs, true);
        for (Path input : List.of(producer, client, srg, extra)) WorldBridge.ordinary(input, false);
        if (fml != null) WorldBridge.ordinary(fml, false);
        if (sources != null) WorldBridge.ordinary(sources, false);
        if (Files.exists(report, LinkOption.NOFOLLOW_LINKS)) throw invalid();
        return new WorldDescriptor(file, inputs, lease, run, profile, slot, snapshot, nonce,
                producer, producerSHA, client, clientSHA, srg, srgSHA, extra, extraSHA, report, version,
                datapackAgentSHA, datapackConfigSHA, fml, fmlSHA, sources, sourcesSHA);
    }

    public List<Path> clientSearchOrder() { return List.of(client, clientExtra, clientSrg); }
    public Path datapackAgent() { return inputs.resolve("a/datapack-route.jar"); }
    public Path datapackConfig() { return inputs.resolve("a/datapack-route.conf"); }

    private static String optionalHash(String line, String prefix) {
        return line.equals(prefix + "none") ? null : hex(line, prefix, 64);
    }

    private static boolean library(Path path, Path inputs, String name) {
        String folder = name.startsWith("neoforge-")
                ? "l/net/neoforged/neoforge/21.1.267/"
                : "l/net/minecraft/client/1.21.1-20240808.144430/";
        return path.equals(inputs.resolve(folder + name));
    }

    private static boolean fmlLibrary(Path path, Path inputs) {
        if (path == null || !path.startsWith(inputs)) return false;
        Path relative = inputs.relativize(path);
        return relative.getNameCount() == 3 && relative.getName(0).toString().equals("j")
                && relative.getName(1).toString().matches("[0-9]{4}")
                && relative.getName(2).toString().equals("loader-4.0.45.jar");
    }

    private static Path path(String line, String prefix) throws Exception {
        if (!line.startsWith(prefix)) throw invalid();
        String encoded = line.substring(prefix.length());
        byte[] bytes = Base64.getDecoder().decode(encoded);
        if (!Base64.getEncoder().encodeToString(bytes).equals(encoded)) throw invalid();
        String text = StandardCharsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT)
                .onUnmappableCharacter(CodingErrorAction.REPORT).decode(ByteBuffer.wrap(bytes)).toString();
        if (text.isEmpty() || text.codePoints().anyMatch(value -> value < 32 || value == 127)) throw invalid();
        Path path = Path.of(text);
        if (path.getFileSystem() != FileSystems.getDefault() || !path.isAbsolute()
                || !path.normalize().equals(path) || !path.toString().equals(text)) throw invalid();
        return path;
    }

    private static String hex(String line, String prefix, int length) {
        if (!line.startsWith(prefix) || !line.substring(prefix.length()).matches("[0-9a-f]{" + length + "}")) throw invalid();
        return line.substring(prefix.length());
    }
    private static IllegalArgumentException invalid() { return new IllegalArgumentException("Invalid world-observer authority"); }
}
